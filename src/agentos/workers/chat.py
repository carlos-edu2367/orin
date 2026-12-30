"""Durable chat-turn worker implementation.

It is run by the local polling worker process. The queue carries only a turn
identifier; credentials and prompt history are looked up after the worker has
acquired the durable turn.
"""
from __future__ import annotations

import asyncio
from functools import lru_cache
import inspect
import logging
import os
import threading
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import uuid4
from typing import Any, Callable

from sqlalchemy import select, update

from agentos.api.contracts import ApplicationConflictError
from agentos.bootstrap.settings import ProductionSettings, activity_cursor_fallback
from agentos.agentic.provider_stream import HTTPProviderStreamTransport
from agentos.agentic.provider_key_fallback import MultiKeyProviderStreamTransport
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.provider_models import PostgresProviderCatalogRepository
from agentos.provider_catalog.models import PROVIDERS_WITH_BASE_URL
from agentos.provider_catalog.claude_code import (
    DEFAULT_CLAUDE_CLI_BRIDGE_URL,
    is_claude_cli_bridge_url,
    normalize_anthropic_base_url,
)
from agentos.provider_catalog.nvidia import DEFAULT_NVIDIA_BASE_URL, normalize_nvidia_base_url
from agentos.provider_catalog.ollama import DEFAULT_OLLAMA_BASE_URL, normalize_ollama_base_url
from agentos.provider_catalog.omniroute import DEFAULT_OMNIROUTE_BASE_URL, normalize_omniroute_base_url
from agentos.provider_catalog.opencode import (
    DEFAULT_OPENCODE_LOCAL_BASE_URL,
    OPENCODE_CLOUD_BASE_URL,
    normalize_opencode_base_url,
)
from agentos.agentic.read_state import ConversationReadStates
from agentos.agentic.runtime import AgenticLimits, AgenticRunResult, AgenticTurnRuntime
from agentos.agentic.settings import AgentRuntimeSettingsStore
from agentos.agentic.events import AgentActivityEventType
from agentos.code_mode.models import (
    CodePermissionMode,
    CodeStage,
    explicitly_authorizes_git_push,
    normalize_code_autonomy,
    normalize_permission_mode,
)
from agentos.agentic.transcript import REHYDRATION_BUDGET_FRACTION
from agentos.agentic.session import (
    TurnSession,
    build_retrieval_for_turn,
    resolve_child_model_id,
    resolve_effective_workspace_id,
)
from agentos.agentic.web_search import create_search_client_for_user, search_client_from_environment
from agentos.retrieval.factory import build_embedder
from agentos.retrieval.registry import RetrievalRegistry
from agentos.accounts.store import UserStore
from agentos.configuration.capabilities import InstanceCapabilities
from agentos.configuration.mode import current_mode
from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.resume import WORKER_AUTO_RESUME_REASON
from agentos.agentic.workspace import resolve_workspace
from pathlib import Path
from agentos.installation import orin_paths
from agentos.code_mode.workspace_lock import enter_turn, exit_turn
from agentos.permissions.authority import schedule_grants_full_autonomy
from agentos.local_workspace import PostgresLocalWorkspaceStore
from agentos.mcp.auth import McpOAuth
from agentos.projects.store import PostgresProjectStore
from agentos.mcp.service import McpServerService
from agentos.mcp.session_pool import McpSessionPool
from agentos.mcp.toolset import McpToolProvider
from agentos.plugins.hook_engine import HookEngine
from agentos.plugins.fetcher import PluginFetcher
from agentos.plugins.service import PluginService
from agentos.profile_files.binding import relative_display
from agentos.memory.friend_persona import FriendPersonaStore
from agentos.memory.conflict_adjudicator import ConflictAdjudicator
from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.conversation_agents import ConversationAgentStore
from agentos.persistence.postgres.verification_reviews import VerificationReviewStore
from agentos.persistence.postgres.execution_adapters import ExecutionApplicationAdapter, ExecutionQueryAdapter
from agentos.persistence.postgres.execution_journal import PostgresExecutionJournal
from agentos.execution.journal import (
    ExecutionCheckpoint,
    ExecutionEffect,
    ExecutionEffectKind,
    ExecutionEffectRetryability,
    ExecutionEffectState,
    ExecutionJournalScope,
)
from agentos.execution.models import CancellationReason, CancellationReasonCode, ExecutionState
from agentos.runtime.models import (
    ContextSnapshot,
    ModelSelection,
    ProviderCancelled,
    ProviderFailed,
    ProviderFinal,
    ProviderIndeterminate,
    ProviderUserInputRequest,
    CompletedOutcome,
    CancelledOutcome,
    FailedOutcome,
    WaitingOutcome,
    RuntimeErrorCategory,
    RuntimeErrorInfo,
    RuntimeRequest,
)
from agentos.runtime.service import RuntimeService
from agentos.persistence.postgres.schema import (
    code_mode_runs,
    conversation_dispatches,
    conversation_turns,
    media_model_selections,
    pipeline_runs,
    provider_configurations,
    provider_model_catalog,
    provider_model_favorites,
    runtime_heartbeats,
    schedules,
    vision_model_selections,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.postgres.skills import PostgresSkillLibraryService
from agentos.reading.selection import (
    PROVIDERS_WITHOUT_INLINE_IMAGES,
    VisionModel,
    choose_vision_model,
)
from agentos.agentic.transport_factory import (
    CONTEXT_WINDOW_RESERVE_TOKENS,
    DEFAULT_MAX_CONTEXT_TOKENS,
    MIN_MAX_CONTEXT_TOKENS,
    OLLAMA_DEFAULT_MAX_NUM_CTX as OLLAMA_DEFAULT_MAX_NUM_CTX,
    OLLAMA_FALLBACK_NUM_CTX,
    PROVIDER_BASE_URLS,
    build_provider_transport,
    configured_ollama_num_ctx,
    resolve_ollama_num_ctx,
    resolve_provider_base_url,
)
from agentos.reading.vision import VisionReader
from agentos.persistence.sqlite import create_local_engine


_LOGGER = logging.getLogger("agentos.workers.chat")


@lru_cache(maxsize=256)
def _cached_callable_accepts_kwarg(fn: object, kwarg: str) -> bool:
    try:
        sig = inspect.signature(fn)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    if kwarg in sig.parameters:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())


def _callable_accepts_kwarg(fn: object, kwarg: str) -> bool:
    target = getattr(fn, "__func__", fn)
    try:
        return _cached_callable_accepts_kwarg(target, kwarg)
    except TypeError:
        try:
            sig = inspect.signature(target)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return False
        return kwarg in sig.parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )

CONTEXT_WINDOW_RESERVE_FRACTION = 0.10
# A million-token window does not need to reserve a hundred thousand tokens.
CONTEXT_WINDOW_RESERVE_CEILING = 64_000

# A turn is allowed to continue until the worker's job timeout.  The old
# five-minute deadline cut off ordinary multi-step file work mid-task.
TURN_DEADLINE = timedelta(seconds=3600)
HEARTBEAT_REFRESH_SECONDS = 10.0
HEARTBEAT_RETRY_BACKOFF_SECONDS = 2.0
HEARTBEAT_RETRY_BACKOFF_MAX_SECONDS = 8.0


def _retry_limits(turn: Mapping[str, object]) -> dict[str, object]:
    """Code turns retry a failing provider 8 times with exponential backoff; Chat keeps one immediate retry."""
    from agentos.agentic.session import CODE_MAX_PROVIDER_RETRIES, CODE_RETRY_BASE_DELAY_SECONDS

    if turn.get("code_mode") == "code":
        return {"max_provider_retries": CODE_MAX_PROVIDER_RETRIES, "retry_base_delay_seconds": CODE_RETRY_BASE_DELAY_SECONDS}
    return {"max_provider_retries": 1, "retry_base_delay_seconds": 0.0}


def _is_pulse_dispatch(turn: Mapping[str, object]) -> bool:
    """A turn that runs a Pulse suggestion: started by the Pulse, or approved by the person and run as theirs."""
    from agentos.conversations.internal_messages import PULSE_DISPATCH_KEY_PREFIX

    return (
        str(turn.get("initiator_kind") or "").strip().lower() == "pulse"
        or str(turn.get("idempotency_key") or "").startswith(PULSE_DISPATCH_KEY_PREFIX)
    )


class _RuntimeStore:
    """Worker-scoped view that keeps the chat store outside the runtime API.

    It is also the seam where a runtime lifecycle callback becomes the
    canonical execution transition alongside the public activity event the UI
    renders.
    """

    def __init__(self, worker: "ChatWorker", turn: dict[str, object]) -> None:
        self._worker, self._store, self._turn = worker, worker.store, turn
        self._cached_history_key: str | None = None
        self._cached_history: list[dict[str, object]] | None = None

    # -- runtime contract ------------------------------------------------

    def load(self, turn_id: str) -> dict[str, object]:
        if turn_id != self._turn["turn_id"]:
            raise KeyError("turn not found")
        return self._turn

    def history_for_turn(self, turn: dict[str, object]):
        # Cache within a single turn so TurnSession.build_runtime() and AgenticTurnRuntime._run()
        # do not repeat SQLite + rehydration queries twice for the same turn_id.
        turn_key = str(turn.get("turn_id") or "")
        if turn_key and self._cached_history is not None and self._cached_history_key == turn_key:
            return [dict(item) for item in self._cached_history]

        from agentos.agentic.effort import is_voice_call_turn
        from agentos.agentic.voice_context import (
            VOICE_REHYDRATION_BUDGET_TOKENS,
            compact_voice_history,
        )

        voice_call = is_voice_call_turn(turn)
        # The trajectory of earlier turns is replayed into the history, bounded
        # by a fraction of this turn's context budget so a long conversation
        # cannot spend the whole window on what already happened.
        budget = int(self._worker._max_context_tokens_for(turn) * REHYDRATION_BUDGET_FRACTION)
        if voice_call:
            budget = min(budget, VOICE_REHYDRATION_BUDGET_TOKENS)
        history = list(self._store.history_for_turn(turn, rehydration_budget_tokens=budget))
        if voice_call:
            history = compact_voice_history(history)
        if turn_key:
            self._cached_history_key = turn_key
            self._cached_history = [dict(item) for item in history]
        return history

    def attachments_for_turn(self, turn: dict[str, object]):
        return self._store.attachments_for_turn(turn)

    def delta(self, turn: dict[str, object], text: str, *, segment_id: str | None = None) -> None:
        self._worker._refresh_heartbeat_if_due()
        if segment_id is not None and _callable_accepts_kwarg(self._store.delta, "segment_id"):
            self._store.delta(turn, text, segment_id=segment_id)
        else:
            self._store.delta(turn, text)

    def reset_assistant_message(self, turn: dict[str, object], *, content: str = "") -> None:
        resetter = getattr(self._store, "reset_assistant_message", None)
        if callable(resetter):
            if content:
                try:
                    resetter(turn, content=content)
                except TypeError:
                    resetter(turn)
            else:
                resetter(turn)

    def finish(
        self,
        turn: dict[str, object],
        *,
        failed: bool = False,
        code: str | None = None,
        error_message: str | None = None,
        segments: Sequence[Mapping[str, object]] | None = None,
    ) -> None:
        if segments:
            turn["_finalized_segments"] = list(segments)
        if not self._worker._kernel_manages(turn):
            self._worker._finish_store(turn, failed=failed, code=code, error_message=error_message, segments=segments)

    def exclude_from_context(self, turn: dict[str, object]) -> None:
        # Not gated on kernel management: the erasure must happen on every path that blocked the prompt.
        excluder = getattr(self._store, "exclude_from_context", None)
        if callable(excluder):
            excluder(turn)

    def heartbeat(self, turn: dict[str, object]) -> None:
        self._worker._refresh_heartbeat_if_due()

    def lifecycle(self, turn: dict[str, object], state: str, **payload: object) -> None:
        self._worker._refresh_heartbeat_if_due()
        # Public activity is published by the session before this is called;
        # this is the authoritative lifecycle commit for the current turn.
        if self._worker._kernel_manages(turn):
            return
        target = {
            "running": "RUNNING", "waiting_tool": "WAITING_TOOL", "retrying": "RUNNING",
            "waiting_user": "WAITING_USER",
        }.get(state)
        if target is not None:
            self._worker._transition(
                turn, target, f"agentic_{state}",
                result_ref=str(payload["result_ref"]) if payload.get("result_ref") else None,
            )

    def effect_started(self, turn: dict[str, object], *, kind: str, invocation_ref: str, request_ref: str) -> str:
        return self._worker._effect_started(turn, kind=kind, invocation_ref=invocation_ref, request_ref=request_ref)

    def effect_finished(self, turn: dict[str, object], *, effect_id: str, state: str, result_ref: str | None = None, error_code: str | None = None, private_result=None) -> None:
        self._worker._effect_finished(
            turn, effect_id=effect_id, state=state, result_ref=result_ref,
            error_code=error_code, private_result=private_result,
        )

    def has_unresolved_tool_effects(self, turn: Mapping[str, object]) -> bool:
        return self._worker.has_unresolved_tool_effects(turn)

    def record_quality(self, turn: dict[str, object], **values: object) -> None:
        self._store.record_quality(turn, **values)

    def record_step(self, turn: dict[str, object], **values: object) -> None:
        self._store.record_step(turn, **values)

    def latest_contract(self, conversation_id: str):
        return self._store.latest_contract(conversation_id)

    def claim_queued_inputs(self, turn: dict[str, object], **kwargs):
        if kwargs:
            return self._store.claim_queued_inputs(turn, **kwargs)
        return self._store.claim_queued_inputs(turn)

    def confirm_queued_input_injected(self, turn: dict[str, object], item: dict[str, object]) -> None:
        fn = getattr(self._store, "confirm_queued_input_injected", None)
        if callable(fn):
            fn(turn, item)

    def has_queued_inputs(self, turn: dict[str, object]) -> bool:
        return self._store.has_queued_inputs(turn)

    def mark_queued_input_blocked(self, queue_id: str, **kwargs) -> None:
        if kwargs:
            self._store.mark_queued_input_blocked(queue_id, **kwargs)
        else:
            self._store.mark_queued_input_blocked(queue_id)

    def prompt_snapshot(self, conversation_id: str):
        return self._store.prompt_snapshot(conversation_id)

    def save_prompt_snapshot(self, conversation_id: str, **values) -> None:
        self._store.save_prompt_snapshot(conversation_id, **values)

    def clear_prompt_snapshot(self, conversation_id: str) -> None:
        self._store.clear_prompt_snapshot(conversation_id)

    def record_compact_boundary(self, turn: dict[str, object], **values: object):
        return self._store.record_compact_boundary(turn, **values)

    def mark_command_turn(self, turn: dict[str, object]) -> None:
        self._store.mark_command_turn(turn)

    # -- session seams ---------------------------------------------------

    def session_state(self, conversation_id: str):
        return self._store.session_state(conversation_id)

    def record_session_start(self, conversation_id: str, **values) -> None:
        self._store.record_session_start(conversation_id, **values)

    def record(self, *args, **kwargs) -> None:
        self._store.record(*args, **kwargs)

    def main_agent_id(self, turn) -> str:
        return self._store.main_agent_id(turn)

    def tool_ledger(self, turn: dict[str, object], limit: int = 200):
        reader = getattr(self._store, "tool_ledger", None)
        if not callable(reader):
            return ()
        try:
            return reader(turn, limit=limit)
        except TypeError:
            return reader(turn)

    def has_external_tool_calls(self, conversation_id: str) -> bool:
        checker = getattr(self._store, "has_external_tool_calls", None)
        return bool(checker(conversation_id)) if callable(checker) else False

    def list_completed_conversations_since(self, user_id: str, since: Any, *, limit: int = 50):
        lister = getattr(self._store, "list_completed_conversations_since", None)
        if not callable(lister):
            return []
        return lister(user_id, since, limit=limit)


class _ConversationContextManager:
    """Reference-only context adapter for the conversational Kernel boundary."""

    def __init__(self, turn: dict[str, object]) -> None:
        self._turn = turn

    def assemble(self, request):
        ref = f"conversation-turn:{self._turn['turn_id']}:transcript"
        return ContextSnapshot(ref, ref)

    def apply_turn(self, request):
        return ContextSnapshot(request.context_ref, request.manifest_ref or request.context_ref)

    def finalize(self, execution_id, disposition) -> None:
        return None


class _ConversationModelResolver:
    def __init__(self, turn: dict[str, object]) -> None:
        self._turn = turn

    def resolve(self, request):
        ref = f"conversation-model:{self._turn['provider']}:{self._turn['model_id']}"
        return ModelSelection(ref, ref)


class _ConversationCheckpointPort:
    """Adapts the durable journal to the generic Kernel checkpoint port."""

    def __init__(self, worker: "ChatWorker", turn: dict[str, object]) -> None:
        self._worker, self._turn = worker, turn

    def load(self, checkpoint_ref, context):
        scope = self._worker._journal_scope(self._turn)
        checkpoint = self._worker._journal.latest_safe(scope)
        if checkpoint is None or checkpoint.checkpoint_id != checkpoint_ref:
            raise LookupError("checkpoint not found or not safe")
        from agentos.runtime.models import CheckpointSnapshot

        return CheckpointSnapshot(
            checkpoint.checkpoint_id, checkpoint.scope.execution_id,
            checkpoint.execution_state_version, checkpoint.sequence,
            checkpoint.context_manifest_ref,
            checkpoint.pending_effect_id,
        )

    def latest_safe(self, execution_id, context):
        scope = self._worker._journal_scope(self._turn)
        checkpoint = self._worker._journal.latest_safe(scope)
        if checkpoint is None:
            return None
        from agentos.runtime.models import CheckpointSnapshot

        return CheckpointSnapshot(
            checkpoint.checkpoint_id, checkpoint.scope.execution_id,
            checkpoint.execution_state_version, checkpoint.sequence,
            checkpoint.context_manifest_ref, checkpoint.pending_effect_id,
        )


class _ConversationBudgetPolicy:
    def evaluate(self, request):
        from agentos.runtime.models import BudgetDecision, BudgetEvaluation

        return BudgetEvaluation(BudgetDecision.CONTINUE)


class _ConversationClock:
    def now(self):
        return datetime.now(UTC)

    def monotonic(self):
        import time

        return time.monotonic()


class _UnusedActionPort:
    def invoke(self, request):
        raise AssertionError("the conversational provider owns tool dispatch")


class _ConversationProviderPort:
    """Compatibility adapter: stream/tool formatting stays in AgenticTurnRuntime.

    It deliberately has no lifecycle authority. RuntimeService owns acquisition,
    running/waiting/terminal states and outbox commits around this adapter.
    """

    def __init__(self, runtime: AgenticTurnRuntime, turn: dict[str, object]) -> None:
        self._runtime, self._turn = runtime, turn
        self.reconciliation_required = False
        self.completed_with_caveats = False
        self.error_code: str | None = None
        self.queued_turn_count = 0
        self.verification: str | None = None
        self.end_reason: str | None = None
        self.message: str | None = None

    def generate(self, request):
        result = self._runtime.run(str(self._turn["turn_id"]))
        self.error_code = result.error_code
        self.queued_turn_count = int(getattr(result, "queued_turn_count", 0) or 0)
        self.verification = getattr(result, "verification", None)
        self.end_reason = getattr(result, "end_reason", None)
        self.message = getattr(result, "message", None)
        if result.state == "completed":
            return ProviderFinal(f"conversation-message:{self._turn['assistant_message_id']}")
        if result.state == "completed_with_caveats":
            self.completed_with_caveats = True
            return ProviderFinal(f"conversation-message:{self._turn['assistant_message_id']}")
        if result.state == "waiting_user":
            return ProviderUserInputRequest(f"conversation-turn:{self._turn['turn_id']}:input")
        if result.state == "cancelled":
            return ProviderCancelled(CancellationReason(CancellationReasonCode.USER_REQUESTED))
        if result.state == "reconciliation_required":
            self.reconciliation_required = True
            # The generic Kernel has a first-class WAITING_USER transition but
            # not a dedicated reconciliation state. It commits that durable
            # stop first; the chat adapter immediately projects it to PAUSED,
            # preserving the no-retry invariant without changing the generic
            # ProviderIndeterminate contract used by other runtimes.
            return ProviderUserInputRequest(f"conversation-turn:{self._turn['turn_id']}:reconciliation")
        return ProviderFailed(RuntimeErrorInfo(
            RuntimeErrorCategory.PROVIDER, result.error_code or "CONVERSATION_RUNTIME_FAILED"
        ))


class ChatWorker:
    def __init__(
        self,
        store: PostgresChatStore,
        runtime_factory: Callable[[dict[str, object]], AgenticTurnRuntime] | None = None,
        *,
        workspace_root: str | None = None,
        enable_subagents: bool = True,
        runtime_settings: AgentRuntimeSettingsStore | None = None,
        retrieval_registry: RetrievalRegistry | None = None,
        capabilities: InstanceCapabilities | None = None,
        quota_service: object | None = None,
        mcp_pool: McpSessionPool | None = None,
        sandbox_manager: Any | None = None,
    ) -> None:
        self.store, self._executions, self._queries = store, ExecutionApplicationAdapter(store._engine), ExecutionQueryAdapter(store._engine)
        try:
            eng = getattr(store, "_engine", None)
            if eng is not None:
                from agentos.agentic.background_agents import BACKGROUND_AGENTS

                BACKGROUND_AGENTS.set_pulse_engine(eng)
        except Exception:
            pass
        if (
            isinstance(store, PostgresChatStore)
            and getattr(store, "activity_store", None) is None
            and getattr(getattr(store, "_engine", None), "url", None) is not None
        ):
            store.activity_store = PostgresAgenticActivityStore(
                store._engine,
                activity_cursor_fallback(store._engine),
            )
        self._journal = PostgresExecutionJournal(store._engine)
        self._reconciliation_turns: set[str] = set()
        self._kernel_turns: set[str] = set()
        self._runtime_factory = runtime_factory
        self._workspace_root = workspace_root
        self._enable_subagents = enable_subagents
        self._runtime_settings = runtime_settings or AgentRuntimeSettingsStore()
        self._quota_service = quota_service
        # A project's retrieval index survives across turns (and
        # across every conversation about that project): building it fresh per
        # turn would open a new sqlite connection, a new embedder HTTP client
        # and a new background indexing thread every single time with nothing
        # ever closing the previous one.
        self._retrieval_registry = retrieval_registry or RetrievalRegistry(
            factory=lambda workspace_id, local_root: build_retrieval_for_turn(workspace_id=workspace_id, local_root=local_root)
        )
        # Kept for the whole worker process (unlike skill_library/plugin_service,
        # which are cheap DB-backed rebuilds per turn): registrations here are an
        # in-process index, and are refreshed per-user before each turn below.
        self._capabilities = capabilities or InstanceCapabilities.for_mode(current_mode())
        if sandbox_manager is not None:
            self._sandbox_manager: Any | None = sandbox_manager
        elif self._capabilities.shell and self._capabilities.profile_files:
            from agentos.installation import orin_paths
            from agentos.sandbox import ProfileSandboxManager

            self._sandbox_manager = ProfileSandboxManager(paths=orin_paths())
        else:
            self._sandbox_manager = None
        self._hook_engine = HookEngine(enabled=self._capabilities.plugin_hooks)
        self._state_lock = threading.Lock()
        self._last_heartbeat_mono: float | None = None
        self._heartbeat_consecutive_failures: int = 0
        self._read_states = ConversationReadStates()
        self._scheduled_chats = None
        if mcp_pool is not None:
            self._mcp_pool: McpSessionPool | None = mcp_pool
            self._owns_mcp_pool = False
        elif str(os.environ.get("ORIN_MCP_POOL_ENABLED", "1")).strip().lower() not in {"0", "false", "no", "off"}:
            self._mcp_pool = McpSessionPool()
            self._owns_mcp_pool = True
        else:
            self._mcp_pool = None
            self._owns_mcp_pool = False
        if hasattr(store, "_on_scheduled_turn_finished") and getattr(store, "_on_scheduled_turn_finished", None) is None:
            store._on_scheduled_turn_finished = self._on_scheduled_turn_finished

    def close(self) -> None:
        """Close worker-owned shared resources such as the MCP session pool."""
        pool = getattr(self, "_mcp_pool", None)
        if pool is not None and getattr(self, "_owns_mcp_pool", False):
            try:
                pool.close()
            except Exception:
                _LOGGER.debug("could not close MCP session pool cleanly", exc_info=True)

    def _get_scheduled_chats(self):
        if self._scheduled_chats is None:
            from agentos.scheduler.scheduled_chats import ScheduledChatService

            self._scheduled_chats = ScheduledChatService(self.store._engine)
        return self._scheduled_chats

    def _finish_store(
        self,
        turn: dict[str, object],
        *,
        failed: bool = False,
        code: str | None = None,
        error_message: str | None = None,
        segments: Sequence[Mapping[str, object]] | None = None,
    ) -> None:
        kwargs: dict[str, object] = {}
        if failed:
            kwargs["failed"] = True
        if code is not None:
            kwargs["code"] = code
        if error_message is not None and _callable_accepts_kwarg(self.store.finish, "error_message"):
            kwargs["error_message"] = error_message
        effective_segments = segments if segments is not None else turn.get("_finalized_segments")
        if effective_segments is not None and _callable_accepts_kwarg(self.store.finish, "segments"):
            kwargs["segments"] = effective_segments
        self.store.finish(turn, **kwargs)
        # P1-3: Close out Pulse-orchestrated turns (including external objective check runs).
        # A question to the person is not the end: the turn that answers it closes the suggestion.
        if code != "WAITING_USER" and (_is_pulse_dispatch(turn) or self._suggestion_state(turn) == "running"):
            try:
                from agentos.pulse.orchestrator import PulseOrchestrator
                from agentos.pulse.store import PulseStore

                eng = getattr(self.store, "_engine", None)
                if eng is not None:
                    PulseOrchestrator(eng, PulseStore(eng), chat_store=self.store).handle_orchestrated_turn_finished(
                        str(turn["user_id"]),
                        conversation_id=str(turn["conversation_id"]),
                        turn_id=str(turn.get("turn_id") or "") or None,
                        failed=bool(failed),
                        error_message=error_message or code,
                        turn_tainted=bool(turn.get("initial_turn_tainted") or turn.get("tainted")),
                    )
            except Exception:
                _LOGGER.debug(
                    "could not finalize Pulse orchestrated turn for %s",
                    turn.get("conversation_id"),
                    exc_info=True,
                )

    def _suggestion_state(self, turn: Mapping[str, object]) -> str | None:
        """The state of the Pulse suggestion this session runs, when the person is the one writing in it; else None."""
        if not turn.get("conversation_id") or not turn.get("user_id"):
            return None
        if turn.get("scheduled_by_schedule_id") or str(turn.get("initiator_kind") or "person") != "person":
            return None
        engine = getattr(self.store, "_engine", None)
        if engine is None:
            return None
        from agentos.persistence.postgres.schema import pulse_initiatives

        try:
            with engine.connect() as connection:
                state = connection.execute(
                    select(pulse_initiatives.c.state)
                    .where(
                        pulse_initiatives.c.user_id == str(turn["user_id"]),
                        pulse_initiatives.c.orchestrated_conversation_id == str(turn["conversation_id"]),
                    )
                    .order_by(pulse_initiatives.c.updated_at.desc())
                    .limit(1)
                ).scalar()
            return str(state) if state else None
        except Exception:  # noqa: BLE001 - the turn must not depend on this lookup
            _LOGGER.debug("could not look up the Pulse suggestion of %s", turn.get("conversation_id"), exc_info=True)
            return None

    def _pause_store_for_reconciliation(
        self,
        turn: Mapping[str, object],
        *,
        code: str,
        end_reason: str | None = None,
        message: str | None = None,
    ) -> None:
        scheduled_id: str | None = str(turn.get("scheduled_by_schedule_id") or "").strip() or None
        already_paused = False
        eng = getattr(self.store, "_engine", None)
        turn_id = turn.get("turn_id")
        if eng is not None and turn_id:
            try:
                with eng.connect() as conn:
                    existing = conn.execute(
                        select(
                            conversation_turns.c.state,
                            conversation_turns.c.scheduled_by_schedule_id,
                        ).where(conversation_turns.c.turn_id == turn_id)
                    ).mappings().first()
                if existing is not None:
                    if existing.get("scheduled_by_schedule_id"):
                        scheduled_id = str(existing["scheduled_by_schedule_id"]).strip() or scheduled_id
                    if str(existing.get("state") or "") == "paused":
                        already_paused = True
            except Exception:
                _LOGGER.debug("could not inspect turn state before pause_for_reconciliation", exc_info=True)
        kwargs: dict[str, object] = {"code": code}
        if end_reason is not None and _callable_accepts_kwarg(self.store.pause_for_reconciliation, "end_reason"):
            kwargs["end_reason"] = end_reason
        if message is not None and _callable_accepts_kwarg(self.store.pause_for_reconciliation, "message"):
            kwargs["message"] = message
        self.store.pause_for_reconciliation(turn, **kwargs)
        if scheduled_id and not already_paused:
            turn_view = dict(turn)
            turn_view.setdefault("scheduled_by_schedule_id", scheduled_id)
            try:
                self._on_scheduled_turn_finished(turn_view, "paused", code, message)
            except Exception:
                _LOGGER.warning(
                    "on_scheduled_turn_finished callback failed on pause for schedule=%s turn=%s",
                    scheduled_id,
                    turn_id,
                    exc_info=True,
                )

    def _on_scheduled_turn_finished(
        self,
        turn: Mapping[str, object],
        status: str,
        code: str | None,
        error_message: str | None,
    ) -> None:
        schedule_id = str(turn.get("scheduled_by_schedule_id") or "").strip()
        if not schedule_id:
            return
        svc = self._get_scheduled_chats()
        err = (error_message or code or "").strip() or None
        result = svc.record_turn_outcome(
            schedule_id,
            turn_id=str(turn.get("turn_id") or ""),
            status=status,  # type: ignore[arg-type]
            error=err,
        )
        if not result:
            return
        notify_kind = result.get("notify_kind")
        # Emit structured pulse.task.finished event (Zero-LLM in chat worker) and wake a lightweight Pulse cycle.
        pulse_event_ids: list[int] = []
        try:
            eng = getattr(self.store, "_engine", None)
            uid = str(result.get("user_id") or turn.get("user_id") or "").strip()
            if eng is not None and uid:
                from agentos.pulse.task_events import emit_pulse_task_finished

                rule_kind = str(result.get("rule_kind") or "once").strip().lower()
                sched_source = str(result.get("source") or "user").strip().lower()
                is_user_schedule = sched_source not in {"wakeup", "monitor", "subagent"}
                explicit_opt_out = result.get("report_to_pulse") is False
                effective_report_requested = bool(result.get("report_requested")) or (
                    is_user_schedule and not explicit_opt_out
                )
                effective_urgent = is_user_schedule and not explicit_opt_out
                sched_title = str(result.get("message") or "").strip().splitlines()[0][:100] if str(result.get("message") or "").strip() else schedule_id
                pulse_event_ids = emit_pulse_task_finished(
                    eng,
                    user_id=uid,
                    source="schedule",
                    title=sched_title,
                    status=str(result.get("status") or status),
                    conversation_id=str(result.get("conversation_id") or turn.get("conversation_id") or "") or None,
                    turn_id=str(turn.get("turn_id") or "") or None,
                    schedule_id=schedule_id,
                    error=str(result.get("error") or err or "") or None,
                    schedule_source=sched_source,
                    is_recurring=(rule_kind != "once"),
                    report_requested=effective_report_requested,
                    urgent=effective_urgent,
                    auto_paused=(notify_kind == "auto_paused" or bool(result.get("auto_paused_reason"))),
                    consecutive_failures=int(result.get("consecutive_failures") or 0),
                    ensure_primary_if_missing=is_user_schedule and not explicit_opt_out,
                )
        except Exception:
            _LOGGER.warning(
                "could not emit pulse.task.finished for schedule %s",
                schedule_id,
                exc_info=True,
            )

        if notify_kind in {"first_failure", "auto_paused"}:
            activity_fn = getattr(self.store, "_activity", None)
            is_auto_pause = notify_kind == "auto_paused"
            title = (
                "Agenda pausada automaticamente após falhas seguidas"
                if is_auto_pause
                else "Falha na execução de agenda"
            )
            safe_err = str(result.get("error") or "").strip()
            summary = (
                f"A agenda foi pausada após {result.get('consecutive_failures', 10)} falhas seguidas."
                if is_auto_pause
                else f"Uma execução agendada falhou ({safe_err or 'erro desconhecido'})."
            )
            if callable(activity_fn):
                from agentos.agentic.events import AgentActivityEventType

                activity_fn(
                    turn,
                    AgentActivityEventType.NOTIFICATION_PUSHED,
                    title,
                    {
                        "title": title,
                        "message": summary,
                        "schedule_id": schedule_id,
                        "notify_kind": notify_kind,
                        "consecutive_failures": result.get("consecutive_failures"),
                        "auto_paused_reason": result.get("auto_paused_reason"),
                        "error": result.get("error"),
                    },
                )
            # Only send direct REST Discord fallback when Pulse did not pick up the event (e.g. Pulse paused/off)
            # so active Pulse does not double-post to Discord.
            user_id = str(turn.get("user_id") or "").strip()
            if user_id and not pulse_event_ids:
                self._notify_schedule_failure_discord(
                    user_id=user_id,
                    title=title,
                    summary=summary,
                    schedule_id=schedule_id,
                    notify_kind=str(notify_kind),
                )

    def _notify_schedule_failure_discord(
        self,
        *,
        user_id: str,
        title: str,
        summary: str,
        schedule_id: str,
        notify_kind: str,
    ) -> bool:
        """Optionally push schedule failure/auto-pause notifications to Discord via REST (cross-process, non-blocking)."""
        from agentos.discord.notify_user import send_discord_notice

        sent = send_discord_notice(getattr(self.store, "_engine", None), user_id, f"**{title}**\n{summary}")
        if not sent:
            _LOGGER.debug("discord failure notification not sent for schedule %s (%s)", schedule_id, notify_kind)
        return sent

    def _refresh_heartbeat_if_due(self) -> None:
        now_mono = time.monotonic()
        with self._state_lock:
            due = (
                self._last_heartbeat_mono is None
                or now_mono - self._last_heartbeat_mono >= HEARTBEAT_REFRESH_SECONDS
            )
            if due:
                self._last_heartbeat_mono = now_mono
        if due:
            try:
                if _callable_accepts_kwarg(self.store.heartbeat, "fast"):
                    self.store.heartbeat("chat-worker", fast=True)
                else:
                    self.store.heartbeat("chat-worker")
            except Exception as exc:
                failed_mono = time.monotonic()
                with self._state_lock:
                    self._heartbeat_consecutive_failures += 1
                    failures = self._heartbeat_consecutive_failures
                    backoff = min(
                        HEARTBEAT_RETRY_BACKOFF_SECONDS * (2 ** (failures - 1)),
                        HEARTBEAT_RETRY_BACKOFF_MAX_SECONDS,
                    )
                    if self._last_heartbeat_mono == now_mono:
                        self._last_heartbeat_mono = (
                            failed_mono - HEARTBEAT_REFRESH_SECONDS + backoff
                        )
                if failures == 1:
                    _LOGGER.warning(
                        "chat-worker heartbeat write failed; will retry in %.1fs",
                        backoff,
                        exc_info=True,
                    )
                else:
                    _LOGGER.warning(
                        "chat-worker heartbeat write failed (attempt %d): %s; will retry in %.1fs",
                        failures,
                        exc,
                        backoff,
                    )
            else:
                with self._state_lock:
                    self._heartbeat_consecutive_failures = 0
                    if self._last_heartbeat_mono == now_mono:
                        self._last_heartbeat_mono = time.monotonic()

    def _is_turn_cancelled(self, current: Mapping[str, object]) -> bool:
        self._refresh_heartbeat_if_due()
        return bool(self.store.cancel_requested(str(current["turn_id"])))

    def run(self, turn_id: str) -> None:
        self.store.heartbeat("chat-worker")
        with self._state_lock:
            self._last_heartbeat_mono = time.monotonic()
            self._heartbeat_consecutive_failures = 0
        turn = self.store.claim(turn_id)
        if turn is None:
            return
        # W4-R11: while this turn runs, a rewind of its folder is refused; a rewind in progress holds the turn back.
        folder = self._turn_folder(turn)
        key = enter_turn(folder) if folder is not None else None
        try:
            self._run_claimed(turn)
        finally:
            if key is not None:
                exit_turn(key)

    def _turn_folder(self, turn: Mapping[str, object]) -> Path | None:
        """The folder TurnSession writes into for this turn, resolved the same way (W4-R11); None when it does not resolve."""
        local_root = turn.get("workspace_root_path")
        try:
            workspace = resolve_workspace(
                resolve_effective_workspace_id(turn),
                managed_root=self._workspace_root or orin_paths().user_workspaces(str(turn.get("user_id") or "")),
                local_root=local_root if isinstance(local_root, str) else None,
            )
        except Exception:  # noqa: BLE001 - a turn whose folder does not resolve fails before it writes anything
            return None
        return Path(workspace.root)

    def _run_claimed(self, turn: dict[str, object]) -> None:
        try:
            self._run_claimed_turn(turn)
        finally:
            if turn.get("cli_options") is not None:
                # W6-R2: the `orin code` lease of a turn ends with the turn, however the turn ended.
                from agentos.agentic import cli_lease

                cli_lease.drop(str(turn["turn_id"]))

    def _run_claimed_turn(self, turn: dict[str, object]) -> None:
        turn_id = str(turn["turn_id"])
        refusal = self._preflight_refusal(turn)
        if refusal is not None:
            self._refuse(turn, refusal)
            return
        kernel_managed = self._runtime_factory is None
        if not kernel_managed:
            try:
                self._project(turn, "STARTING", "worker_acquired")
                self._project(turn, "RUNNING", "provider_started")
            except Exception:
                # Compatibility factories exist for tests and integrations
                # still exercising the old seam. Production never enters it.
                _LOGGER.exception("execution lifecycle could not start for chat turn %s", turn_id)
                self.store.finish(turn, failed=True, code="execution_lifecycle_unavailable")
                return
        if kernel_managed:
            with self._state_lock:
                self._kernel_turns.add(str(turn_id))
        runtime = None
        try:
            runtime = self._runtime_for(turn)
            if kernel_managed:
                control, context = self._executions.trusted_control_context(
                    execution_id=str(turn["execution_id"]), user_id=str(turn["user_id"]),
                )
                provider_port = _ConversationProviderPort(runtime, turn)
                outcome = RuntimeService(
                    control=control,
                    context_manager=_ConversationContextManager(turn),
                    model_resolver=_ConversationModelResolver(turn),
                    provider=provider_port,
                    action_port=_UnusedActionPort(),
                    checkpoint_port=_ConversationCheckpointPort(self, turn),
                    clock=_ConversationClock(), budget_policy=_ConversationBudgetPolicy(),
                ).execute(RuntimeRequest(
                    execution_id=context.execution_id, user_id=context.user_id,
                    workspace_id=context.workspace_id, agent_id=context.agent_id,
                    actor_ref="chat-worker", worker_ref="chat-worker",
                    correlation_id=context.correlation_id, purpose=context.purpose,
                    model_requirements_ref=f"conversation-model:{turn['provider']}:{turn['model_id']}",
                ))
                if isinstance(outcome, CompletedOutcome):
                    result = AgenticRunResult(
                        "completed_with_caveats" if provider_port.completed_with_caveats else "completed",
                        error_code=provider_port.error_code,
                        queued_turn_count=provider_port.queued_turn_count,
                        verification=provider_port.verification,
                    )
                elif isinstance(outcome, WaitingOutcome):
                    is_reconcile = provider_port.reconciliation_required or outcome.state is ExecutionState.PAUSED
                    result = AgenticRunResult(
                        "reconciliation_required" if is_reconcile else "waiting_user",
                        # a waiting_user may be only the tool-round ceiling (SAFETY_TOOL_ROUNDS): a /goal carries on past it
                        error_code=(provider_port.error_code or "EFFECT_RECONCILIATION_REQUIRED") if is_reconcile else provider_port.error_code,
                        queued_turn_count=provider_port.queued_turn_count,
                        end_reason=provider_port.end_reason,
                        message=provider_port.message,
                    )
                elif isinstance(outcome, CancelledOutcome):
                    result = AgenticRunResult("cancelled", queued_turn_count=provider_port.queued_turn_count)
                elif isinstance(outcome, FailedOutcome):
                    result = AgenticRunResult("failed", error_code=outcome.error.code, queued_turn_count=provider_port.queued_turn_count)
                else:
                    raise AssertionError("unknown conversational Kernel outcome")
            else:
                result = runtime.run(str(turn_id))
        except Exception as exc:
            from agentos.shared_pool.budget import SharedPoolDailyLimitReached

            if isinstance(exc, SharedPoolDailyLimitReached):
                _LOGGER.info("chat turn %s stopped by shared pool fair-use budget", turn_id)
                try:
                    self._project(turn, "FAILED", exc.code)
                except Exception:
                    _LOGGER.exception("execution failure transition could not be committed for chat turn %s", turn_id)
                self._finish_store(turn, failed=True, code=exc.code, error_message=str(exc)[:512])
                self._run_after_failed_turn(turn, exc.code, message=str(exc))
                return
            # A newly created turn always has its Execution now.  Do not run
            # A turn that dies silently is the single worst failure mode for a
            # local install: the UI shows "failed" with no way to learn why.
            _LOGGER.exception("chat turn %s failed", turn_id)
            try:
                self._project(turn, "FAILED", "provider_failed")
            except Exception:
                _LOGGER.exception("execution failure transition could not be committed for chat turn %s", turn_id)
            self._finish_store(turn, failed=True, code="provider_unavailable", error_message=str(exc)[:512] or "provider_unavailable")
            self._run_after_failed_turn(turn, "provider_unavailable", message=str(exc))
            return
        finally:
            with self._state_lock:
                self._kernel_turns.discard(str(turn_id))
                self._reconciliation_turns.discard(str(turn_id))
            closer = getattr(runtime, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    _LOGGER.exception("chat runtime cleanup for turn %s failed", turn_id)
        result_state = result.state
        error_code = result.error_code
        if result_state not in {"completed", "completed_with_caveats", "waiting_user", "cancelled", "reconciliation_required"}:
            cancel_req = getattr(self.store, "cancel_requested", None)
            if callable(cancel_req) and cancel_req(turn["turn_id"]):
                result_state = "cancelled"
                error_code = "TURN_CANCELLED"
        result_err_msg = getattr(result, "message", None) or error_code
        try:
            if result_state in {"completed", "completed_with_caveats"}:
                self._project(turn, "COMPLETED", "provider_completed", result_ref=f"conversation-message:{turn['assistant_message_id']}")
                if kernel_managed:
                    self._finish_store(turn)
            elif result_state == "waiting_user":
                self._project(turn, "WAITING_USER", "agent_requested_user_input")
                if kernel_managed:
                    self._finish_store(turn, code="WAITING_USER")
            elif result_state == "cancelled":
                self._project(turn, "CANCELLED", "user_cancelled")
                if kernel_managed:
                    self._finish_store(turn, failed=True, code="TURN_CANCELLED")
            elif result_state == "reconciliation_required":
                self._project(turn, "PAUSED", "effect_reconciliation_required")
                self._pause_store_for_reconciliation(
                    turn,
                    code=error_code or "EFFECT_RECONCILIATION_REQUIRED",
                    end_reason=getattr(result, "end_reason", None) or (str(turn.get("end_reason")) if turn.get("end_reason") else None),
                    message=getattr(result, "message", None) or (str(turn.get("pause_message")) if turn.get("pause_message") else None),
                )
            else:
                self._project(turn, "FAILED", error_code or "agentic_runtime_failed")
                if kernel_managed:
                    self._finish_store(turn, failed=True, code=error_code or "agentic_runtime_failed", error_message=str(result_err_msg)[:512] if result_err_msg else None)
        except ApplicationConflictError:
            _LOGGER.info("execution %s already transitioned concurrently for turn %s", turn.get("execution_id"), turn_id)
            if kernel_managed:
                if result_state == "cancelled":
                    self._finish_store(turn, failed=True, code="TURN_CANCELLED")
                elif result_state in {"completed", "completed_with_caveats"}:
                    self._finish_store(turn)
                elif result_state == "waiting_user":
                    self._finish_store(turn, code="WAITING_USER")
                elif result_state != "reconciliation_required":
                    self._finish_store(turn, failed=True, code=error_code or "agentic_runtime_failed", error_message=str(result_err_msg)[:512] if result_err_msg else None)
        finally:
            self._settle_code_mode(turn, result_state, error_code=error_code, verification=getattr(result, "verification", None))
        self._promote_queued_inputs(turn, result_state)
        if result_state in {"completed", "completed_with_caveats"}:
            self._run_after_turn(turn, result_state)
        else:
            self._run_after_failed_turn(turn, error_code, result_state=result_state, message=str(result_err_msg or ""))

    def _settle_code_mode(
        self,
        turn: dict[str, object],
        result_state: str,
        *,
        error_code: str | None,
        verification: str | None = None,
    ) -> None:
        if turn.get("code_mode") != "code":
            return
        target = {
            "completed": CodeStage.COMPLETED,
            "completed_with_caveats": CodeStage.COMPLETED_WITH_CAVEATS,
            "waiting_user": CodeStage.WAITING_DECISION,
            "reconciliation_required": CodeStage.BLOCKED,
            "cancelled": CodeStage.BLOCKED,
        }.get(result_state, CodeStage.BLOCKED)
        try:
            plan = turn.get("code_mode_plan_path") or turn.get("plan_path") or turn.get("plan")
            begin = getattr(getattr(self.store, "_engine", None), "begin", None)
            if callable(begin):
                with begin() as connection:
                    run = connection.execute(select(code_mode_runs).where(
                        code_mode_runs.c.execution_id == turn["execution_id"],
                    )).mappings().first()
                    if run is not None and not plan:
                        plan = run.get("plan_path")
                    if run is not None:
                        connection.execute(update(code_mode_runs).where(
                            code_mode_runs.c.execution_id == turn["execution_id"],
                        ).values(
                            stage=target.value,
                            completion_kind=(
                                "unverified"
                                if target is CodeStage.COMPLETED and verification == "unverified"
                                else "verified"
                                if target is CodeStage.COMPLETED and verification in {None, "verified"}
                                else "with_caveats"
                                if target is CodeStage.COMPLETED_WITH_CAVEATS
                                else None
                            ),
                            caveats=error_code if target in {CodeStage.BLOCKED, CodeStage.COMPLETED_WITH_CAVEATS} and error_code else None,
                            updated_at=datetime.now(UTC),
                        ))
            if not plan:
                return
            event = (
                AgentActivityEventType.CODE_MODE_COMPLETED if target is CodeStage.COMPLETED else
                AgentActivityEventType.CODE_MODE_COMPLETED_WITH_CAVEATS if target is CodeStage.COMPLETED_WITH_CAVEATS else
                AgentActivityEventType.CODE_MODE_DECISION_REQUIRED if target is CodeStage.WAITING_DECISION else
                AgentActivityEventType.CODE_MODE_BLOCKED
            )
            summary = "Entrega de código concluída" if target is CodeStage.COMPLETED else (
                "Entrega de código concluída com ressalvas" if target is CodeStage.COMPLETED_WITH_CAVEATS else
                "Modo Code aguarda uma decisão" if target is CodeStage.WAITING_DECISION else "Modo Code bloqueado"
            )
            self.store._activity(
                turn,
                event,
                summary,
                {"stage": target.value, "plan_path": plan, "error_code": error_code}
                if error_code
                else {"stage": target.value, "plan_path": plan},
            )
        except Exception:
            _LOGGER.exception("could not settle Code mode for turn %s", turn.get("turn_id"))

    def _promote_queued_inputs(self, turn: dict[str, object], result_state: str) -> None:
        """Queued text the turn never read becomes the next turn, but only after a turn that finished.

        A turn that ends ``waiting_user`` (a question, or a safety pause) leaves the queue to the person: queued
        text written before the question existed would otherwise answer it. A cancelled or failed turn leaves it too.
        A ``/goal`` idle nudge the turn never read is dropped whatever the end: it was meant for this turn only.
        """
        cancel_nudges = getattr(self.store, "cancel_goal_nudges", None)
        if callable(cancel_nudges):
            try:
                cancel_nudges(str(turn["conversation_id"]), str(turn["user_id"]))
            except Exception:
                _LOGGER.exception("could not drop the goal nudges of turn %s", turn.get("turn_id"))
        from agentos.permissions.wake_origin import turn_acts_for_person

        promotable = {"completed", "completed_with_caveats"}
        # ``turn`` is the claimed row; only the hydration can say a schedule-started wake acts for the person.
        subject = self._hydrate_scheduled_turn(turn) if turn.get("scheduled_by_schedule_id") else turn
        if not turn_acts_for_person(subject):
            # An automatic turn never read the person's text (claim_queued_inputs keeps it out); it was not a question
            # to them either, so their text becomes their own turn however this one ended, cancelled or interrupted too
            # (rodada 2 do red team): stopping an automatic turn is not a reason to drop what the person wrote.
            # take_queued_inputs claims the rows atomically, so the text is promoted once.
            promotable = promotable | {"failed", "waiting_user", "cancelled", "interrupted"}
        if result_state not in promotable:
            return
        if not callable(getattr(self.store, "take_queued_inputs", None)):
            return
        from agentos.conversations.chat import ChatApplication

        try:
            ChatApplication(self.store).promote_queued_inputs(
                str(turn["conversation_id"]), str(turn["user_id"]), source_turn_id=str(turn["turn_id"]),
            )
        except Exception:
            _LOGGER.exception("could not promote the queued input of turn %s", turn.get("turn_id"))

    def _run_after_failed_turn(
        self, turn: Mapping[str, object], error_code: str | None, *, result_state: str = "failed", message: str | None = None
    ) -> None:
        """The post-turn hook for a turn that did not complete, with the error code the handlers classify; never raises.

        Every path that ends a turn must reach the hook (a ``/goal`` waits for it): a worker exception, a refusal, a
        fair-use stop, an expired paused turn and a watchdog failure end here, the same as a runtime that reports ``failed``.
        """
        try:
            enriched = {**turn, "error_code": str(error_code or ""), "error_message": str(message or "")[:512]}
            self._run_after_turn(enriched, result_state)  # type: ignore[arg-type]
        except Exception:
            _LOGGER.exception("after-turn hook failed for turn %s", turn.get("turn_id"))

    def _run_after_turn(self, turn: dict[str, object], result_state: str) -> None:
        """The pipeline package's single post-turn hook (``/goal`` continuation, runs a tool asked for); never raises."""
        try:
            from agentos.pipelines.after_turn import AfterTurnContext, run_after_turn

            run_after_turn(
                self.store, turn, result_state,
                context=AfterTurnContext(
                    provider_transport=self._provider_transport,
                    favorite_models=lambda item: self._child_routing_catalog(item)[0],
                ),
            )
        except Exception:
            _LOGGER.exception("after-turn hook failed for turn %s", turn.get("turn_id"))

    def _kernel_manages(self, turn: dict[str, object]) -> bool:
        with self._state_lock:
            return str(turn["turn_id"]) in self._kernel_turns

    def _plugin_service(self, engine, *, skill_library, mcp_service, hook_engine: HookEngine | None = None) -> PluginService:
        # The agent can install plugins from a turn, so the worker's service
        # must refuse host paths on a server exactly like the API's does.
        plugin_root = orin_paths().data / "plugins"
        return PluginService(
            engine, plugin_root=plugin_root, skill_library=skill_library, mcp_service=mcp_service,
            fetcher=PluginFetcher(plugin_root, remote_only=not self._capabilities.host_folders),
            hook_engine=hook_engine or self._hook_engine,
        )

    def _preflight_refusal(self, turn: dict[str, object]) -> str | None:
        """Why this turn must not run at all on this instance, if anything."""
        user_id = str(turn.get("user_id") or "")
        if self._capabilities.user_admin and not UserStore(self.store._engine).is_active(user_id):
            return "owner_inactive"
        local_root = turn.get("workspace_root_path")
        if self._capabilities.profile_files and isinstance(local_root, str) and local_root.strip():
            try:
                outside = relative_display(orin_paths().user_files(user_id), local_root) is None
            except ValueError:
                outside = True
            if outside:
                return "workspace_unavailable"
        return None

    def _refuse(self, turn: dict[str, object], code: str) -> None:
        # Close the canonical execution too, so a refused turn never stays
        # QUEUED for a sweeper to pick up again. QUEUED only reaches FAILED
        # through STARTING. Best-effort: the chat read model is what the user
        # sees, and it is finished regardless.
        try:
            self._project(turn, "STARTING", "worker_acquired")
            self._project(turn, "FAILED", code)
        except Exception:
            _LOGGER.exception("execution for refused chat turn %s could not be closed", turn.get("turn_id"))
        self.store.finish(turn, failed=True, code=code)
        self._run_after_failed_turn(turn, code)

    def _project(self, turn: dict[str, object], target: str, reason: str, result_ref: str | None = None) -> None:
        """Commit the canonical execution lifecycle before the provider runs.

        The method name is retained temporarily for test and call-site
        compatibility.  It is no longer a lossy best-effort projection: the
        initial transitions gate provider execution and terminal transition
        failures surface to the worker for recovery/alerting.
        """
        self._transition(turn, target, reason, result_ref=result_ref)

    def _transition(self, turn: dict[str, object], target: str, reason: str, result_ref: str | None = None) -> None:
        view = self._queries.get({"resource_id": turn["execution_id"], "user_id": turn["user_id"], "purpose": "execution.read"})
        if view["state"] == target:
            return
        attempt = max(1, int(turn.get("dispatch_attempts") or 1))
        idem_key = (
            f"chat-worker:{turn['turn_id']}:{target}"
            if attempt == 1
            else f"chat-worker:{turn['turn_id']}:{target}:a{attempt}:v{view['state_version']}"
        )
        self._executions.transition({"execution_id": turn["execution_id"], "user_id": turn["user_id"], "target_state": target, "reason_code": reason, "result_ref": result_ref, "expected_state_version": view["state_version"], "idempotency_key": idem_key, "requested_at": datetime.now(UTC)})

    def _journal_scope(self, turn: dict[str, object]) -> ExecutionJournalScope:
        return ExecutionJournalScope(
            execution_id=str(turn["execution_id"]), user_id=str(turn["user_id"]),
            workspace_id=(str(turn["project_workspace_id"]) if turn.get("project_workspace_id") else None),
            agent_id=str(self.store.main_agent_id(turn)), correlation_id=f"corr_{turn['execution_id']}",
        )

    def _effect_started(self, turn: dict[str, object], *, kind: str, invocation_ref: str, request_ref: str) -> str:
        scope = self._journal_scope(turn)
        now = datetime.now(UTC)
        effect_id = f"eff_{uuid4().hex}"
        attempt = max(1, int(turn.get("dispatch_attempts") or 1))
        idem_key = (
            f"{turn['execution_id']}:{invocation_ref}"
            if attempt == 1
            else f"{turn['execution_id']}:attempt:{attempt}:{invocation_ref}"
        )
        effect = self._journal.prepare(ExecutionEffect(
            effect_id=effect_id, scope=scope, kind=ExecutionEffectKind(kind.upper()),
            invocation_ref=invocation_ref, request_ref=request_ref,
            idempotency_key=idem_key,
            state=ExecutionEffectState.PREPARED, retryability=ExecutionEffectRetryability.NEVER,
            attempt=attempt, prepared_at=now,
        ))
        self._checkpoint(turn, scope, next_decision=kind, is_safe=False, pending_effect_id=effect.effect_id)
        # This write is deliberately immediately before handing control to the
        # gateway. A crash after it is not retried automatically; recovery
        # classifies it as UNKNOWN unless a reconciler supplies a receipt.
        self._journal.mark_in_flight(effect.effect_id, scope, now=now)
        return effect.effect_id

    def has_unresolved_tool_effects(self, turn: Mapping[str, object]) -> bool:
        scope = self._journal_scope(turn)
        return any(
            effect.kind is ExecutionEffectKind.TOOL
            for effect in self._journal.unresolved(scope)
        )

    def _effect_finished(self, turn: dict[str, object], *, effect_id: str, state: str, result_ref: str | None, error_code: str | None, private_result) -> None:
        scope = self._journal_scope(turn)
        resolved = self._journal.resolve(
            effect_id, scope, state=ExecutionEffectState(state), now=datetime.now(UTC),
            result_ref=result_ref, error_code=error_code,
            private_result=private_result if isinstance(private_result, dict) else None,
        )
        if resolved.state is ExecutionEffectState.UNKNOWN:
            with self._state_lock:
                self._reconciliation_turns.add(str(turn["turn_id"]))
            return
        self._checkpoint(turn, scope, next_decision="continue", is_safe=True, pending_effect_id=None)

    def _checkpoint(self, turn: dict[str, object], scope: ExecutionJournalScope, *, next_decision: str, is_safe: bool, pending_effect_id: str | None) -> None:
        # Querying the canonical version makes a checkpoint auditable against
        # the exact lifecycle decision it can resume from. The journal itself
        # only stores references, never prompt, credentials or raw tool args.
        view = self._queries.get({"resource_id": turn["execution_id"], "user_id": turn["user_id"], "purpose": "execution.read"})
        sequence = self._journal.next_checkpoint_sequence(scope)
        self._journal.save_checkpoint(ExecutionCheckpoint(
            checkpoint_id=f"chk_{uuid4().hex}", scope=scope, sequence=sequence,
            execution_state_version=int(view["state_version"]),
            context_manifest_ref=f"conversation-turn:{turn['turn_id']}:transcript",
            next_decision=next_decision, is_safe=is_safe, pending_effect_id=pending_effect_id,
            snapshot={"turn_id": str(turn["turn_id"]), "assistant_message_id": str(turn["assistant_message_id"])},
            created_at=datetime.now(UTC),
        ))

    def _reconciliation_required(self, turn: dict[str, object]) -> bool:
        with self._state_lock:
            return str(turn["turn_id"]) in self._reconciliation_turns

    def watchdog(self, *, maximum_age: timedelta = timedelta(seconds=30)) -> tuple[str, ...]:
        """Mark unacquired jobs terminal so the UI never waits indefinitely."""
        now = datetime.now(UTC)
        expired: list[str] = []
        with self.store._engine.connect() as c:
            active_convs = {
                str(cid)
                for cid in c.execute(
                    select(conversation_turns.c.conversation_id)
                    .outerjoin(
                        conversation_dispatches,
                        conversation_dispatches.c.turn_id == conversation_turns.c.turn_id,
                    )
                    .where(
                        conversation_turns.c.state.in_(("running", "starting", "waiting_user"))
                        | (
                            (conversation_dispatches.c.state == "active")
                            & conversation_turns.c.state.in_(("queued", "starting", "running"))
                        )
                    )
                ).scalars()
            }
            hb_updated = c.execute(
                select(runtime_heartbeats.c.updated_at).where(runtime_heartbeats.c.component == "chat-worker")
            ).scalar_one_or_none()
            if isinstance(hb_updated, datetime) and hb_updated.tzinfo is None:
                hb_updated = hb_updated.replace(tzinfo=UTC)
            worker_alive_and_busy = bool(
                active_convs
                and isinstance(hb_updated, datetime)
                and (now - hb_updated) < maximum_age
            )
            rows = c.execute(
                select(
                    conversation_dispatches.c.turn_id,
                    conversation_dispatches.c.queued_at,
                    conversation_turns.c.conversation_id,
                )
                .join(
                    conversation_turns,
                    conversation_turns.c.turn_id == conversation_dispatches.c.turn_id,
                )
                .where(conversation_dispatches.c.state.in_(("pending", "enqueued")))
            ).mappings().all()
        for row in rows:
            if str(row["conversation_id"]) in active_convs or worker_alive_and_busy:
                continue
            queued_at = row["queued_at"]
            if isinstance(queued_at, datetime) and queued_at.tzinfo is None:
                queued_at = queued_at.replace(tzinfo=UTC)
            if now - queued_at >= maximum_age:
                turn = self.store.claim(row["turn_id"])
                if turn is not None:
                    self.store.finish(turn, failed=True, code="worker_unavailable")
                    expired.append(str(row["turn_id"]))
                    self._run_after_failed_turn(turn, "worker_unavailable")
        return tuple(expired)

    def recover_stale(self, *, maximum_age: timedelta = timedelta(seconds=120)) -> tuple[str, ...]:
        """Recover only executions whose journal proves no effect is in doubt."""
        recovered: list[str] = []
        for turn in self.store.stale_turns(maximum_age=maximum_age):
            scope = self._journal_scope(turn)
            if str(turn.get("turn_kind") or "") == "pipeline":
                # S2: the effects of a pipeline turn (gate commands) are not the turn's to reconcile: the pipeline journal
                # (``input_hash``) does, so the turn is requeued and ``PipelineDriver`` resumes the same run.
                self._transition(turn, "QUEUED", "worker_recovered_pipeline")
                if self.store.requeue_recovered(turn, reason="worker_recovered_pipeline"):
                    recovered.append(str(turn["turn_id"]))
                continue
            effects = self._journal.mark_unresolved_unknown(scope, now=datetime.now(UTC))
            if any(effect.state is ExecutionEffectState.UNKNOWN for effect in effects):
                self._transition(turn, "PAUSED", "effect_reconciliation_required")
                self._pause_store_for_reconciliation(turn, code="EFFECT_RECONCILIATION_REQUIRED")
                continue
            # With no recorded external boundary, restarting from the durable
            # conversation input is safe. Once an effect has a terminal record,
            # a future resume adapter must consume its result reference; it is
            # never sent through the old fresh-turn loop.
            if self._journal.next_checkpoint_sequence(scope) == 1:
                self._transition(turn, "QUEUED", "worker_recovered_before_effect")
                if self.store.requeue_recovered(turn, reason="worker_recovered_before_effect"):
                    recovered.append(str(turn["turn_id"]))
            else:
                self._transition(turn, "PAUSED", "checkpoint_resume_required")
                self._pause_store_for_reconciliation(turn, code="CHECKPOINT_RESUME_REQUIRED")
        recent_interrupted_fn = getattr(self.store, "recent_interrupted_paused_turns", None)
        resume_turn_fn = getattr(self.store, "resume_turn", None)
        if callable(recent_interrupted_fn) and callable(resume_turn_fn):
            for paused_turn in recent_interrupted_fn(maximum_age=timedelta(minutes=30)):
                if not self.has_unresolved_tool_effects(paused_turn):
                    try:
                        resume_turn_fn(
                            str(paused_turn["conversation_id"]),
                            str(paused_turn["turn_id"]),
                            str(paused_turn["user_id"]),
                            reason=WORKER_AUTO_RESUME_REASON,
                        )
                        recovered.append(str(paused_turn["turn_id"]))
                    except Exception:
                        _LOGGER.exception("failed to auto-resume interrupted paused turn %s", paused_turn.get("turn_id"))
        expire_paused_fn = getattr(self.store, "expire_abandoned_paused_turns", None)
        if callable(expire_paused_fn):
            try:
                expired_paused = expire_paused_fn(older_than=timedelta(hours=2))
                if expired_paused:
                    recovered.extend(str(tid) for tid in expired_paused)
                    for expired_id in expired_paused:
                        self._after_expired_paused_turn(str(expired_id))
            except Exception:
                _LOGGER.exception("failed to expire abandoned paused turns")
        return tuple(recovered)

    def _after_expired_paused_turn(self, turn_id: str) -> None:
        """An expired paused turn ended ``failed``: the post-turn hook must hear about it (a ``/goal`` waits for it)."""
        try:
            with self.store._engine.connect() as connection:
                row = connection.execute(select(conversation_turns).where(conversation_turns.c.turn_id == turn_id)).mappings().first()
            if row is not None:
                self._run_after_failed_turn(dict(row), "ABANDONED_PAUSED_TURN_EXPIRED")
        except Exception:
            _LOGGER.exception("could not run the after-turn hook for the expired paused turn %s", turn_id)

    def sweep_exited_processes(self) -> tuple[dict[str, object], ...]:
        """Record ``process.exited`` activity events and fire ``wake_on_pid`` wakeups for idle conversations."""
        from agentos.workers.process_watch import sweep_exited_processes

        return sweep_exited_processes(self.store, workspace_root=self._workspace_root)

    def _catalog_row_for(self, turn: dict[str, object]) -> dict[str, object] | None:
        """The turn model's provider-catalog row, or None if it is unknown.

        Best-effort only: any failure here (catalog not yet refreshed for
        this model, or -- in unit tests -- a store whose engine is a bare
        stub) reports None rather than blocking turn construction over a
        sizing or capability refinement.
        """
        try:
            with self.store._engine.connect() as c:
                row = c.execute(
                    select(provider_model_catalog).where(
                        provider_model_catalog.c.user_id == turn["user_id"],
                        provider_model_catalog.c.provider == turn["provider"],
                        provider_model_catalog.c.model_id == turn["model_id"],
                    )
                ).mappings().first()
        except Exception:
            return None
        return dict(row) if row else None

    def _catalog_pricing_for(self, turn: dict[str, object]) -> dict[str, object] | None:
        """The turn model's catalog prices, used to estimate cost when the provider reports none."""
        row = self._catalog_row_for(turn) or {}
        pricing = {key: row.get(key) for key in ("input_per_million", "output_per_million") if row.get(key) is not None}
        return pricing or None

    def _catalog_capabilities_for(self, turn: dict[str, object]) -> tuple[str, ...]:
        """The turn model's catalog capability names (reasoning, tools, thinking, ...); empty when unknown."""
        row = self._catalog_row_for(turn) or {}
        capabilities = row.get("capabilities") or ()
        if isinstance(capabilities, str):
            capabilities = [item.strip() for item in capabilities.split(",")]
        return tuple(str(item) for item in capabilities if str(item).strip())

    def _load_turn_settings(self, turn: dict[str, object]):
        from agentos.permissions.trust import WorkspaceTrustStore
        from agentos.settings.loader import load_effective_settings

        raw_root = turn.get("workspace_root_path")
        root_path: Path | None = None
        if isinstance(raw_root, str) and raw_root.strip():
            root_path = Path(raw_root.strip())
        user_id = str(turn.get("user_id") or "")
        trusted = (
            WorkspaceTrustStore().is_trusted(user_id, root_path)
            if root_path is not None and user_id
            else False
        )
        return load_effective_settings(root_path, trusted=trusted)

    def _context_window_settings(
        self, turn: dict[str, object]
    ) -> tuple[dict[str, int], bool, dict[str, int], dict[str, int]]:
        try:
            from agentos.settings.registry import resolve, resolve_window_overrides_split

            settings = self._load_turn_settings(turn)
            operator_ov, project_ov, managed_ov = resolve_window_overrides_split(settings)
            long_ctx = bool(resolve(settings, "claudeCli.longContextWithCredits").value)
            return operator_ov, long_ctx, project_ov, managed_ov
        except Exception:
            return {}, False, {}, {}

    def _claude_account_state(self):
        try:
            reader = getattr(self, "_claude_account_reader", None)
            if reader is None:
                from agentos.quota.claude_account import ClaudeAccountReader

                reader = ClaudeAccountReader()
                self._claude_account_reader = reader
            return reader.read()
        except Exception:
            return None

    def _context_observation_store(self):
        injected = getattr(self, "_context_observations", None)
        if injected is not None:
            return injected
        store = getattr(self, "store", None)
        engine = getattr(store, "_engine", None)
        if engine is None:
            return None
        try:
            from agentos.persistence.postgres.context_observations import ContextObservationStore

            return ContextObservationStore(engine)
        except Exception:
            return None

    def _effective_window_for(self, turn: dict[str, object]):
        """Resolve the effective context window for ``turn`` using E-RF28 rules (never ``max``)."""
        from dataclasses import replace as _dc_replace
        from agentos.providers.claude_cli.effective_window import (
            EffectiveWindow,
            account_credits_enabled,
            effective_window_for,
        )

        row = self._catalog_row_for(turn) or {}
        context_window = row.get("context_window")
        row_window = int(context_window) if context_window else None
        provider = str(turn.get("provider") or "").strip()
        model_id = str(turn.get("model_id") or "").strip()
        user_id = str(turn.get("user_id") or "").strip()
        loaded_cw = self._context_window_settings(turn)
        if len(loaded_cw) == 4:
            overrides, long_ctx_with_credits, project_overrides, managed_overrides = loaded_cw
        else:
            overrides, long_ctx_with_credits = loaded_cw  # type: ignore[misc]
            project_overrides, managed_overrides = {}, {}

        is_claude_cli = False
        if provider == "anthropic":
            base_url = str(row.get("base_url") or "") or self._provider_base_url("anthropic", user_id=user_id)
            is_claude_cli = is_claude_cli_bridge_url(base_url)
        elif provider == "anthropic-cli":
            is_claude_cli = True

        account_state = self._claude_account_state() if is_claude_cli else None
        credits_on = account_credits_enabled(account_state) if is_claude_cli else None

        learned_limit: int | None = None
        learned_source: str | None = None
        learned_observed_at = None
        obs_store = self._context_observation_store()
        if obs_store is not None and user_id and provider and model_id:
            try:
                obs = obs_store.get(user_id, provider, model_id)
                if obs is not None:
                    cli_version_str: str | None = None
                    if is_claude_cli and obs.cli_version:
                        try:
                            from agentos.providers.claude_cli.command import claude_cli_version as _claude_cli_version

                            ver = _claude_cli_version()
                            if ver is not None:
                                cli_version_str = (
                                    ".".join(str(part) for part in ver)
                                    if isinstance(ver, tuple)
                                    else str(ver)
                                )
                        except Exception:
                            cli_version_str = None
                    invalidated = obs_store.invalidate_if_environment_changed(
                        user_id,
                        provider,
                        model_id,
                        cli_version=cli_version_str,
                        account_credits_on=credits_on,
                    )
                    if not invalidated:
                        learned_limit = obs.observed_limit_tokens
                        learned_source = obs.source
                        learned_observed_at = obs.observed_at
            except Exception:
                pass

        if is_claude_cli:
            from agentos.providers.claude_cli.catalog import (
                cached_cli_context_window_for,
                fixed_context_window_for,
            )
            from agentos.providers.claude_cli.command import claude_cli_version as _claude_cli_version
            import agentos.providers.claude_cli.provider as _cli_provider_mod

            cli_catalog_window = cached_cli_context_window_for(model_id)
            fixed_catalog_window = fixed_context_window_for(model_id)
            if cli_catalog_window is None and row_window is not None:
                is_stale_200k = (
                    row_window == 200_000
                    and fixed_catalog_window is not None
                    and fixed_catalog_window > row_window
                )
                if not is_stale_200k:
                    cli_catalog_window = row_window

            ew = effective_window_for(
                provider,
                model_id,
                window_overrides=overrides,
                project_window_overrides=project_overrides,
                managed_window_overrides=managed_overrides,
                learned_limit=learned_limit,
                learned_source=learned_source,
                learned_observed_at=learned_observed_at,
                account_state=account_state,
                long_context_with_credits=long_ctx_with_credits,
                cli_catalog_window=cli_catalog_window,
                fixed_catalog_window=fixed_catalog_window,
            )
            # A turn on the text protocol (CLI older than the validated range, or a mode without native tools)
            # always gets a ceiling: its cache barely holds, so the full window would be paid fresh every step.
            # A turn without a mode cannot tell which protocol it will run on; it keeps the old rule (cap only
            # when configured or when the text cache is not trusted).
            knows_protocol = bool(
                str(turn.get("conversation_mode") or "").strip()
                or _cli_provider_mod.is_code_mode_value(turn.get("code_mode"))
            )
            budget = (
                _cli_provider_mod.text_protocol_context_cap()
                if knows_protocol
                else _cli_provider_mod.text_context_budget()
            )
            if budget is not None and ew.tokens > budget:
                is_native = _cli_provider_mod.native_tools_enabled(
                    conversation_mode=str(turn.get("conversation_mode") or ""),
                    code_mode=_cli_provider_mod.is_code_mode_value(turn.get("code_mode")),
                    version=_claude_cli_version(),
                )
                if not is_native:
                    ew = _dc_replace(ew, tokens=budget)
            return ew

        if provider == "google-antigravity" and model_id and not row.get("is_custom"):
            from agentos.providers.antigravity_cli.catalog import (
                context_window_for as _antigravity_context_window_for,
            )

            row_window = _antigravity_context_window_for(model_id)

        if overrides or project_overrides or managed_overrides or learned_limit is not None or row_window is not None:
            ew = effective_window_for(
                provider,
                model_id,
                window_overrides=overrides,
                project_window_overrides=project_overrides,
                managed_window_overrides=managed_overrides,
                learned_limit=learned_limit,
                learned_source=learned_source,
                learned_observed_at=learned_observed_at,
                account_state=None,
                long_context_with_credits=False,
                cli_catalog_window=None,
                fixed_catalog_window=row_window,
            )
            if ew.rule_index == 6 and row_window is None:
                return None
            return ew
        return None

    def _context_window_for(self, turn: dict[str, object]) -> int | None:
        """The turn model's effective context window, or None if it is unknown."""
        ew = self._effective_window_for(turn)
        return ew.tokens if ew is not None else None

    def _model_sees_images(self, turn: dict[str, object]) -> bool:
        row = self._catalog_row_for(turn) or {}
        modalities = row.get("input_modalities") or ()
        if isinstance(modalities, str):
            modalities = [item.strip() for item in modalities.split(",") if item.strip()]
        names = {str(item).strip().lower() for item in modalities if str(item).strip()}
        provider = str(turn.get("provider") or "").strip().lower()
        if provider == "openai-codex":
            from agentos.providers.codex_cli.catalog import codex_input_modalities

            names.update(codex_input_modalities(str(turn.get("model_id") or "")))
        # An unrefreshed catalog must not silently disable image reading (a
        # browser screenshot, an attached photo): only an explicit modality
        # list that omits "image" counts as "cannot see images". Mirrors
        # _model_calls_tools below for the same reason.
        return not names or "image" in names

    def _model_hears_audio(self, turn: dict[str, object]) -> bool:
        """True only when the catalog lists ``audio`` among the model's input modalities (unknown: it does not)."""
        row = self._catalog_row_for(turn) or {}
        modalities = row.get("input_modalities") or ()
        if isinstance(modalities, str):
            modalities = [item.strip() for item in modalities.split(",")]
        return "audio" in {str(item).lower() for item in modalities}

    def _media_transcriber_factory(self, turn: dict[str, object]) -> Callable[[], object | None]:
        """Builds the audio/video transcriber (agy with Gemini Flash, on the subscription) when the person enabled it.

        Cheap until called: it only checks that Antigravity is configured and acknowledged for this user.
        """

        def build() -> object | None:
            from agentos.agentic.media_transcriber import AgyMediaTranscriber
            from agentos.providers.cli_registry import _is_valid_risk_acknowledgement

            user_id = str(turn.get("user_id") or "").strip()
            if not user_id:
                return None
            try:
                with self.store._engine.connect() as c:
                    credential = c.execute(
                        select(
                            provider_configurations.c.enabled,
                            provider_configurations.c.risk_acknowledged_at,
                        ).where(
                            provider_configurations.c.user_id == user_id,
                            provider_configurations.c.provider == "google-antigravity",
                        )
                    ).mappings().first()
            except Exception:
                return None
            if credential is None or not credential["enabled"]:
                return None
            if not _is_valid_risk_acknowledgement(credential.get("risk_acknowledged_at")):
                return None
            transcriber = AgyMediaTranscriber(cancel_check=lambda: bool(self._is_turn_cancelled(turn)))
            return transcriber if transcriber.available() else None

        return build

    def _model_calls_tools(self, turn: dict[str, object]) -> bool:
        row = self._catalog_row_for(turn) or {}
        capabilities = row.get("capabilities") or ()
        if isinstance(capabilities, str):
            capabilities = [item.strip() for item in capabilities.split(",")]
        names = {str(item).lower() for item in capabilities}
        # An unrefreshed catalog must not silently disable tools: only an
        # explicit capability list that omits tools counts as "cannot".
        return not names or "tools" in names or "tool_use" in names or "function_calling" in names

    def _vision_candidates(self, user_id: str) -> list[VisionModel]:
        """Every catalog model this user has that lists ``image`` as an input modality."""
        try:
            with self.store._engine.connect() as c:
                rows = c.execute(
                    select(provider_model_catalog.c.provider, provider_model_catalog.c.model_id, provider_model_catalog.c.input_modalities)
                    .where(provider_model_catalog.c.user_id == user_id)
                ).mappings().all()
        except Exception:
            return []
        candidates: list[VisionModel] = []
        for row in rows:
            modalities = row.get("input_modalities") or ()
            if isinstance(modalities, str):
                modalities = [item.strip() for item in modalities.split(",")]
            if "image" in {str(item).lower() for item in modalities}:
                candidates.append(VisionModel(str(row["provider"]), str(row["model_id"])))
        return candidates

    def _vision_override(self, user_id: str) -> VisionModel | None:
        """The model the person explicitly picked for visual reading, if any."""
        try:
            with self.store._engine.connect() as c:
                row = c.execute(
                    select(vision_model_selections.c.provider, vision_model_selections.c.model_id)
                    .where(vision_model_selections.c.user_id == user_id)
                ).mappings().first()
        except Exception:
            return None
        return VisionModel(str(row["provider"]), str(row["model_id"])) if row else None

    def _vision_reader_factory(self, turn: dict[str, object]) -> Callable[[], VisionReader | None]:
        """A cheap closure the session calls only once a visual read is actually needed.

        Nothing here touches the database -- or even reads ``turn``'s own
        fields -- until the returned callable runs: most turns carry no visual
        attachment and must not pay for a catalog query and a model-selection
        pass they will never use.
        """

        def build() -> VisionReader | None:
            user_id = str(turn["user_id"])
            turn_provider = str(turn["provider"])
            candidates = [
                item for item in self._vision_candidates(user_id)
                if item.provider.strip().lower() not in PROVIDERS_WITHOUT_INLINE_IMAGES
            ]
            if not candidates:
                return None
            override = self._vision_override(user_id)
            if override is not None and override.provider.strip().lower() in PROVIDERS_WITHOUT_INLINE_IMAGES:
                override = None
            chosen = choose_vision_model(candidates, turn_provider=turn_provider, override=override)
            if chosen is None:
                return None

            def transport_factory(model: VisionModel) -> HTTPProviderStreamTransport | None:
                # A model chosen for visual reading may belong to a different
                # provider than the turn's own model, so its transport is built
                # from *its* credential, never the turn's.
                vision_turn = {"user_id": user_id, "provider": model.provider, "model_id": model.model_id}
                num_ctx = self._num_ctx_for(vision_turn) if model.provider == "ollama" else None
                try:
                    return self._transport_for(user_id, model.provider, model.model_id, num_ctx=num_ctx)
                except Exception:
                    return None

            return VisionReader(transport_factory, model=chosen)

        return build

    @staticmethod
    def _context_reserve_for(context_window: int) -> int:
        """Tokens held outside the trimmed message window.

        The system prompt, the tool schemas and the model's own reply all
        live there. A flat 12k is right for a small model and far too little
        for a large one carrying thirty schemas, so a big window reserves a
        proportion instead -- bounded, because ten percent of a million is
        a hundred thousand tokens spent on nothing.
        """
        proportional = -(-context_window * 10 // 100)  # ceil without importing math
        return min(CONTEXT_WINDOW_RESERVE_CEILING, max(CONTEXT_WINDOW_RESERVE_TOKENS, proportional))

    def _configured_ollama_num_ctx(self, turn: dict[str, object]) -> int | None:
        try:
            settings = self._load_turn_settings(turn)
        except Exception:
            settings = None
        return configured_ollama_num_ctx(settings)

    def _context_limits_for(self, turn: dict[str, object]) -> tuple[int, int | None]:
        """(max_context_tokens, context_window_tokens) for the turn's model, as the main turn derives them."""
        if str(turn.get("provider") or "").strip().lower() == "ollama":
            num_ctx = self._num_ctx_for(turn)
            return self._max_context_tokens_for(turn), num_ctx
        return self._max_context_tokens_for(turn), self._context_window_for(turn)

    def _max_context_tokens_for(self, turn: dict[str, object]) -> int:
        """Derive the context-trim budget from the turn's actual model window.

        The provider catalog knows each model's real context window, and this
        budget now follows it. It used to be capped at a flat 60k for every
        model: a 200k model was trimmed to 60k and started compacting at
        ~49k, which is what made the agent lose what it had already read and
        re-run searches it had already run. A model with no catalogued window
        still falls back to the safe flat default rather than risking an
        oversized request.

        For Ollama, the real active context window is ``num_ctx`` (the KV cache
        allocated for this turn), so the trim budget aligns to ``num_ctx``
        rather than the model's theoretical catalog ceiling.
        """
        if str(turn.get("provider") or "").strip().lower() == "ollama":
            num_ctx = self._num_ctx_for(turn)
            return max(MIN_MAX_CONTEXT_TOKENS, num_ctx - self._context_reserve_for(num_ctx))
        context_window = self._context_window_for(turn)
        if context_window is None:
            return DEFAULT_MAX_CONTEXT_TOKENS
        return max(MIN_MAX_CONTEXT_TOKENS, context_window - self._context_reserve_for(context_window))

    def _num_ctx_for(self, turn: dict[str, object]) -> int:
        """The KV cache Ollama should allocate for this turn.

        Respects the user's ``context.ollamaNumCtx`` setting (or an explicit
        per-model ``context.windowOverrides`` entry) when configured;
        otherwise caps local KV allocation at ``OLLAMA_DEFAULT_MAX_NUM_CTX``
        so consumer GPUs do not spill into system RAM and time out on
        large-window models.
        """
        ew = self._effective_window_for(turn)
        context_window = ew.tokens if ew is not None else None
        configured = self._configured_ollama_num_ctx(turn)
        if configured is None and ew is not None and ew.source == "override":
            configured = ew.tokens
        return resolve_ollama_num_ctx(context_window, configured_num_ctx=configured)

    def _provider_base_url(self, provider: str, *, user_id: str | None = None) -> str:
        try:
            with self.store._engine.connect() as c:
                stmt = select(provider_configurations.c.base_url).where(provider_configurations.c.provider == provider)
                if user_id:
                    stmt = stmt.where(provider_configurations.c.user_id == user_id)
                row = c.execute(stmt).mappings().first()
                if row and row.get("base_url"):
                    return str(row["base_url"])
        except Exception:
            pass
        return ""

    def _base_url_for(self, provider: str, credential) -> str:
        return resolve_provider_base_url(provider, credential)

    def _detect_task_tier(self, turn: Mapping[str, object]) -> str:
        raw_attachments = turn.get("attachments")
        if isinstance(raw_attachments, (list, tuple)):
            for att in raw_attachments:
                if isinstance(att, Mapping) and str(att.get("kind") or "").strip().lower() in {"image", "pdf"}:
                    return "vision"
        user_message_id = str(turn.get("user_message_id") or "").strip()
        engine = getattr(self.store, "_engine", None)
        if user_message_id and engine is not None:
            try:
                from agentos.persistence.postgres.schema import conversation_message_attachments

                with engine.connect() as conn:
                    has_visual = conn.execute(
                        select(conversation_message_attachments.c.kind)
                        .where(
                            conversation_message_attachments.c.message_id == user_message_id,
                            conversation_message_attachments.c.kind.in_(("image", "pdf")),
                        )
                        .limit(1)
                    ).first()
                if has_visual is not None:
                    return "vision"
            except Exception:
                pass
        return "smart"

    def _sandbox_runner_for(self, user_id: str) -> Any | None:
        """Resolve the per-profile sandbox runner in server mode with verified sandbox; None in local mode."""
        capabilities = getattr(self, "_capabilities", None)
        if capabilities is None or not (capabilities.profile_files and capabilities.shell):
            return None
        manager = getattr(self, "_sandbox_manager", None)
        if manager is None:
            return None
        return manager.for_user(str(user_id))

    def _bind_transport_sandbox(self, transport: Any, user_id: str) -> Any:
        sandbox_runner = self._sandbox_runner_for(user_id)
        if transport is None or sandbox_runner is None:
            return transport
        try:
            transport.sandbox_runner = sandbox_runner
            if not getattr(transport, "user_id", None):
                transport.user_id = str(user_id)
        except Exception:
            pass
        return transport

    def _transport_for(
        self,
        user_id: str | Mapping[str, object],
        provider: str,
        model_id: str = "",
        num_ctx: int | None = None,
        *,
        task_tier: str = "smart",
    ) -> object:
        """Build a multi-key rotating or shared-pool metered transport for any (user, provider, model)."""
        if isinstance(user_id, Mapping):
            resolved_model_id = str(model_id or user_id.get("model_id") or "")
            resolved_user_id = str(user_id["user_id"])
            effective_tier = task_tier if task_tier != "smart" else self._detect_task_tier(user_id)
        else:
            resolved_user_id = str(user_id)
            resolved_model_id = str(model_id or "")
            effective_tier = task_tier
        transport = build_provider_transport(
            self.store._engine,
            user_id=resolved_user_id,
            provider=provider,
            model_id=resolved_model_id,
            num_ctx=num_ctx,
            task_tier=effective_tier,
            cipher_required=True,
            require_existing_key=True,
            require_model_id=False,
            key_adapter_cls=PostgresProviderApiKeyAdapter,
            http_transport_cls=HTTPProviderStreamTransport,
        )
        return self._bind_transport_sandbox(transport, resolved_user_id)

    def _provider_transport(self, turn: dict[str, object]) -> object:
        provider = str(turn["provider"])
        user_id = str(turn["user_id"])
        num_ctx = self._num_ctx_for(turn) if provider == "ollama" else None
        model_id = str(turn["model_id"])
        task_tier = self._detect_task_tier(turn)
        transport = build_provider_transport(
            self.store._engine,
            user_id=user_id,
            provider=provider,
            model_id=model_id,
            num_ctx=num_ctx,
            task_tier=task_tier,
            cipher_required=True,
            require_existing_key=False,
            key_adapter_cls=PostgresProviderApiKeyAdapter,
            http_transport_cls=HTTPProviderStreamTransport,
        )
        return self._bind_transport_sandbox(transport, user_id)

    def _allowed_child_providers(self, connection, turn: dict[str, object]) -> set[str]:
        allowed = {str(turn.get("provider") or "")}
        try:
            enabled_rows = connection.execute(
                select(
                    provider_configurations.c.provider,
                    provider_configurations.c.risk_acknowledged_at,
                ).where(
                    provider_configurations.c.user_id == turn["user_id"],
                    provider_configurations.c.enabled.is_(True),
                )
            ).all()
            for row in enabled_rows:
                prov = str(getattr(row, "provider", "") or "")
                if prov == "google-antigravity" and getattr(row, "risk_acknowledged_at", None) is None:
                    continue
                if prov:
                    allowed.add(prov)
        except Exception:
            pass
        try:
            from agentos.persistence.postgres.schema import instance_shared_providers
            from agentos.shared_pool.store import SHARED_CHAT_PROVIDERS

            shared_rows = connection.execute(
                select(instance_shared_providers.c.provider).where(
                    instance_shared_providers.c.enabled.is_(True)
                )
            ).scalars().all()
            for prov in shared_rows:
                clean = str(prov or "").strip().lower()
                if clean in SHARED_CHAT_PROVIDERS:
                    allowed.add(clean)
        except Exception:
            pass
        allowed.discard("")
        allowed.discard("auto")
        return allowed

    def _child_routing_catalog(self, turn: dict[str, object]) -> tuple[dict[str, tuple[str, ...]], tuple[str, ...]]:
        """Return ``(favorites_by_provider, configured_providers)`` for per-call child provider routing (WS-A1)."""
        try:
            with self.store._engine.connect() as connection:
                allowed_providers = sorted(self._allowed_child_providers(connection, turn))
                if not allowed_providers:
                    return {}, ()
                rows = connection.execute(
                    select(
                        provider_model_catalog.c.provider,
                        provider_model_catalog.c.model_id,
                    )
                    .join(
                        provider_model_favorites,
                        (provider_model_favorites.c.user_id == provider_model_catalog.c.user_id)
                        & (provider_model_favorites.c.provider == provider_model_catalog.c.provider)
                        & (provider_model_favorites.c.model_id == provider_model_catalog.c.model_id),
                    )
                    .where(
                        provider_model_catalog.c.user_id == turn["user_id"],
                        provider_model_catalog.c.provider.in_(allowed_providers),
                    )
                    .order_by(provider_model_catalog.c.display_name, provider_model_catalog.c.model_id)
                ).all()
        except Exception:
            return {}, ()
        grouped: dict[str, list[str]] = {prov: [] for prov in allowed_providers}
        for row in rows:
            prov = str(row.provider or "").strip()
            mid = str(row.model_id or "").strip()
            if not prov or not mid or mid.lower().endswith(":batch"):
                continue
            bucket = grouped.setdefault(prov, [])
            if mid not in bucket:
                bucket.append(mid)
        return {prov: tuple(models) for prov, models in grouped.items()}, tuple(allowed_providers)

    def _favorite_child_model_ids(self, turn: dict[str, object]) -> tuple[str, ...]:
        """Return this user's non-batch favorites across the active turn provider and enabled providers."""
        try:
            with self.store._engine.connect() as connection:
                allowed_providers = self._allowed_child_providers(connection, turn)
                if not allowed_providers:
                    return ()
                rows = connection.execute(
                    select(
                        provider_model_catalog.c.model_id,
                        provider_model_catalog.c.provider,
                    )
                    .join(
                        provider_model_favorites,
                        (provider_model_favorites.c.user_id == provider_model_catalog.c.user_id)
                        & (provider_model_favorites.c.provider == provider_model_catalog.c.provider)
                        & (provider_model_favorites.c.model_id == provider_model_catalog.c.model_id),
                    )
                    .where(
                        provider_model_catalog.c.user_id == turn["user_id"],
                        provider_model_catalog.c.provider.in_(sorted(allowed_providers)),
                    )
                    .order_by(provider_model_catalog.c.display_name, provider_model_catalog.c.model_id)
                ).all()
        except Exception:
            return ()
        active_provider = str(turn.get("provider") or "")
        ordered_rows = sorted(
            rows,
            key=lambda r: (0 if str(r.provider) == active_provider else 1),
        )
        seen: list[str] = []
        for row in ordered_rows:
            mid = str(row.model_id or "").strip()
            if not mid or mid.lower().endswith(":batch"):
                continue
            if mid not in seen:
                seen.append(mid)
        return tuple(seen)

    def _is_favorite_child_model(self, turn: dict[str, object], model_id: str) -> bool:
        """Authorize a model at execution time against the durable user catalog."""
        raw = str(model_id or "").strip()
        if not raw or raw.lower().endswith(":batch"):
            return False
        favorites = self._favorite_child_model_ids(turn)
        resolved = resolve_child_model_id(raw, str(turn.get("model_id") or ""), favorites) or raw
        if resolved.lower().endswith(":batch"):
            return False
        if resolved in favorites:
            return True
        try:
            with self.store._engine.connect() as connection:
                allowed_providers = self._allowed_child_providers(connection, turn)
                if not allowed_providers:
                    return False
                return connection.execute(
                    select(provider_model_catalog.c.id)
                    .join(
                        provider_model_favorites,
                        (provider_model_favorites.c.user_id == provider_model_catalog.c.user_id)
                        & (provider_model_favorites.c.provider == provider_model_catalog.c.provider)
                        & (provider_model_favorites.c.model_id == provider_model_catalog.c.model_id),
                    )
                    .where(
                        provider_model_catalog.c.user_id == turn["user_id"],
                        provider_model_catalog.c.provider.in_(sorted(allowed_providers)),
                        provider_model_catalog.c.model_id == resolved,
                    )
                ).scalar_one_or_none() is not None
        except Exception:
            return False

    def _is_agent_model_allowed(self, turn: dict[str, object], model_id: str, provider: str) -> bool:
        """Authorize a pinned agent's model: its provider is enabled for this person (Antigravity once its risk was
        acknowledged) and the model is in that provider's catalog, or is the turn's own model there. No favorite needed."""
        raw = str(model_id or "").strip()
        clean_provider = str(provider or "").strip()
        if not raw or not clean_provider or raw.lower().endswith(":batch"):
            return False
        if clean_provider == str(turn.get("provider") or "") and raw == str(turn.get("model_id") or "").strip():
            return True
        try:
            with self.store._engine.connect() as connection:
                if clean_provider not in self._allowed_child_providers(connection, turn):
                    return False
                return connection.execute(
                    select(provider_model_catalog.c.id).where(
                        provider_model_catalog.c.user_id == turn["user_id"],
                        provider_model_catalog.c.provider == clean_provider,
                        provider_model_catalog.c.model_id == raw,
                    )
                ).first() is not None
        except Exception:
            return False

    def _child_provider_for_turn(self, turn: dict[str, object], model_id: str, provider: str | None = None) -> object:
        explicit_provider = str(provider or "").strip() or None
        raw_model_id = str(model_id or "").strip()
        if explicit_provider is not None:
            # A pinned agent names its provider: never guess it from favorites (the same id may exist in two).
            favorites: tuple[str, ...] = ()
            resolved_model_id = raw_model_id
        else:
            favorites = self._favorite_child_model_ids(turn)
            resolved_model_id = (
                resolve_child_model_id(
                    raw_model_id,
                    str(turn.get("model_id") or ""),
                    favorites,
                )
                or raw_model_id
            )
        target_provider = explicit_provider or str(turn["provider"])
        normalized_child = resolved_model_id.split("/", 1)[-1].strip().lower()
        keep_cli_subscription = (
            target_provider == "anthropic"
            and is_claude_cli_bridge_url(self._provider_base_url("anthropic", user_id=str(turn.get("user_id") or "")))
            and (normalized_child.startswith("claude-") or normalized_child in {"haiku", "sonnet", "opus", "fable"})
        )
        if keep_cli_subscription:
            from agentos.providers.claude_cli.catalog import (
                FAMILY_DEFAULTS,
                discover_cached_models,
                resolve_family_alias,
            )

            default_to_family = {val.lower(): fam for fam, val in FAMILY_DEFAULTS.items()}
            raw_slug = raw_model_id.split("/", 1)[-1].strip().lower()
            family = (
                raw_slug
                if raw_slug in FAMILY_DEFAULTS
                else default_to_family.get(
                    normalized_child,
                    normalized_child if normalized_child in FAMILY_DEFAULTS else None,
                )
            )
            if family is not None:
                alias_resolved = resolve_family_alias(family, discover_cached_models())
                if alias_resolved:
                    resolved_model_id = alias_resolved
        if explicit_provider is not None:
            with self.store._engine.connect() as connection:
                if explicit_provider not in self._allowed_child_providers(connection, turn):
                    raise PermissionError(f"provider {explicit_provider} is not enabled for this person")
            return self._transport_for(
                str(turn["user_id"]),
                explicit_provider,
                resolved_model_id,
                num_ctx=self._num_ctx_for({**turn, "provider": explicit_provider, "model_id": resolved_model_id})
                if explicit_provider == "ollama"
                else None,
            )
        try:
            with self.store._engine.connect() as connection:
                allowed_providers = self._allowed_child_providers(connection, turn)
                rows = connection.execute(
                    select(provider_model_favorites.c.provider)
                    .where(
                        provider_model_favorites.c.user_id == turn["user_id"],
                        provider_model_favorites.c.model_id == resolved_model_id,
                        provider_model_favorites.c.provider.in_(sorted(allowed_providers)),
                    )
                ).all()
                matching_providers = [str(r.provider) for r in rows if r.provider]
                if not keep_cli_subscription and matching_providers and target_provider not in matching_providers:
                    target_provider = matching_providers[0]
        except Exception:
            pass
        return self._transport_for(
            str(turn["user_id"]),
            target_provider,
            resolved_model_id,
            num_ctx=self._num_ctx_for({**turn, "provider": target_provider, "model_id": resolved_model_id})
            if target_provider == "ollama"
            else None,
        )

    def _media_policy_for_turn(self, turn: dict[str, object]):
        from agentos.provider_catalog.modalities import SameProviderMediaModelPolicy

        active_provider = str(turn.get("provider") or "").strip().lower()
        user_id = str(turn.get("user_id") or "").strip()
        if not active_provider or not user_id:
            return SameProviderMediaModelPolicy.from_catalog_models(turn_provider="", favorite_models=())
        enabled_providers: set[str] = {active_provider}
        defaults: dict[str, tuple[str, str]] = {}
        try:
            with self.store._engine.connect() as connection:
                enabled_rows = connection.execute(
                    select(
                        provider_configurations.c.provider,
                        provider_configurations.c.risk_acknowledged_at,
                    ).where(
                        provider_configurations.c.user_id == user_id,
                        provider_configurations.c.enabled.is_(True),
                    )
                ).all()
                for erow in enabled_rows:
                    if erow.provider:
                        prov = str(erow.provider).strip().lower()
                        if prov == "google-antigravity" and getattr(erow, "risk_acknowledged_at", None) is None:
                            continue
                        enabled_providers.add(prov)

                try:
                    default_rows = connection.execute(
                        select(
                            media_model_selections.c.modality,
                            media_model_selections.c.provider,
                            media_model_selections.c.model_id,
                        ).where(media_model_selections.c.user_id == user_id)
                    ).all()
                    for drow in default_rows:
                        mod = str(drow.modality or "").strip().lower()
                        prov = str(drow.provider or "").strip().lower()
                        mid = str(drow.model_id or "").strip()
                        if mod and prov in enabled_providers and mid:
                            defaults[mod] = (prov, mid)
                except Exception:
                    pass

                rows = connection.execute(
                    select(
                        provider_model_catalog.c.provider,
                        provider_model_catalog.c.model_id,
                        provider_model_catalog.c.output_modalities,
                    )
                    .join(
                        provider_model_favorites,
                        (provider_model_favorites.c.user_id == provider_model_catalog.c.user_id)
                        & (provider_model_favorites.c.provider == provider_model_catalog.c.provider)
                        & (provider_model_favorites.c.model_id == provider_model_catalog.c.model_id),
                    )
                    .where(
                        provider_model_catalog.c.user_id == user_id,
                        provider_model_catalog.c.provider.in_(sorted(enabled_providers)),
                    )
                    .order_by(provider_model_catalog.c.display_name, provider_model_catalog.c.model_id)
                ).all()
        except Exception:
            rows = []
        favorites: list[tuple[str, str, tuple[str, ...]]] = []
        for row in rows:
            mid = str(row.model_id or "").strip()
            if not mid or mid.lower().endswith(":batch"):
                continue
            raw_mods = row.output_modalities or ()
            if isinstance(raw_mods, str):
                mods = tuple(part.strip() for part in raw_mods.split(",") if part.strip())
            else:
                mods = tuple(str(part).strip() for part in raw_mods if str(part).strip())
            favorites.append((str(row.provider or active_provider), mid, mods))
        return SameProviderMediaModelPolicy.from_catalog_models(
            turn_provider=active_provider,
            favorite_models=favorites,
            defaults_by_modality=defaults if defaults else None,
            enabled_providers=enabled_providers,
        )

    def _media_client_for_turn(self, turn: dict[str, object]):
        from agentos.agentic.cli_media_client import CliImageGenerationClient
        from agentos.agentic.media_client import MediaGenerationClient
        from agentos.providers.cli_registry import _is_valid_risk_acknowledgement

        def build(
            target_provider: str | None = None, *, transport=None
        ) -> MediaGenerationClient | CliImageGenerationClient | None:
            provider = str(target_provider or turn.get("provider") or "").strip().lower()
            user_id = str(turn.get("user_id") or "").strip()
            if not provider or not user_id:
                return None
            with self.store._engine.connect() as c:
                credential = c.execute(
                    select(
                        provider_configurations.c.base_url,
                        provider_configurations.c.enabled,
                        provider_configurations.c.key_cooldown_seconds,
                        provider_configurations.c.risk_acknowledged_at,
                    )
                    .where(
                        provider_configurations.c.user_id == user_id,
                        provider_configurations.c.provider == provider,
                    )
                ).mappings().first()
            if credential is None or not credential["enabled"]:
                return None
            if provider in {"openai-codex", "google-antigravity"}:
                if provider == "google-antigravity" and not _is_valid_risk_acknowledgement(
                    credential.get("risk_acknowledged_at")
                ):
                    return None
                return CliImageGenerationClient(provider=provider)
            key_pool = PostgresProviderApiKeyAdapter(
                self.store._engine,
                cipher=ProviderSecretCipher.from_environment(required=True),
            )
            chosen = key_pool.next_available_key(user_id, provider)
            if chosen is None:
                if provider not in PROVIDERS_WITH_BASE_URL or (
                    provider == "anthropic" and not is_claude_cli_bridge_url(str(credential["base_url"] or ""))
                ):
                    return None
                api_key = ""
            else:
                api_key = chosen.plaintext
            base_url = self._base_url_for(provider, {"base_url": credential["base_url"], "api_key": api_key})
            return MediaGenerationClient(
                provider=provider,
                base_url=base_url,
                api_key=api_key,
                transport=transport,
                key_pool=key_pool,
                user_id=user_id,
                cooldown_seconds=int(credential.get("key_cooldown_seconds") or 60),
            )

        return build

    def _build_session_for(self, turn: dict[str, object]) -> TurnSession:
        engine = self.store._engine
        skill_library = PostgresSkillLibraryService(engine)
        if hasattr(skill_library, "_sync_personal_disk_skills"):
            skill_library._sync_personal_disk_skills = bool(self._capabilities.plugin_hooks)
        configured_limits = self._runtime_settings.get(str(turn["user_id"]))
        if hasattr(self._runtime_settings, "effective_cli_max_processes"):
            from agentos.providers.cli_queue import sync_cli_slot_limit

            sync_cli_slot_limit(
                self._runtime_settings.effective_cli_max_processes(str(turn["user_id"])),
                settings_path=getattr(self._runtime_settings, "_path", None),
                user_id=str(turn["user_id"]),
            )
        turn = self._hydrate_scheduled_turn(turn)
        turn = self._hydrate_code_mode(turn)
        turn = self._hydrate_language_and_pulse(turn)
        local_root = turn.get("workspace_root_path")
        try:
            retrieval_bundle = self._retrieval_registry.acquire(
                workspace_id=resolve_effective_workspace_id(turn),
                local_root=local_root if isinstance(local_root, str) else None,
            )
        except Exception:
            # A malformed turn record must not cost the turn its code search
            # any more loudly than it already costs everything else below.
            _LOGGER.exception("could not acquire the retrieval index for %s", turn.get("conversation_id"))
            retrieval_bundle = None
        mcp_service = McpServerService(engine, allow_stdio=self._capabilities.mcp_stdio)
        turn_hook_engine = HookEngine(enabled=self._capabilities.plugin_hooks)
        plugin_service = self._plugin_service(
            engine,
            skill_library=skill_library,
            mcp_service=mcp_service,
            hook_engine=turn_hook_engine,
        )
        # W5: plugin hooks run in the session's hook dispatcher (plugin_hooks below); the turn-local HookEngine
        # stays empty, so the older plugin-hook path never runs a hook twice.
        # A broken MCP configuration must never stop a turn from running.
        try:
            mcp_bundles = mcp_service.active_servers(str(turn["user_id"]))
        except Exception:
            _LOGGER.exception("could not load the MCP servers for %s", turn["user_id"])
            mcp_bundles = []
        try:
            from agentos.browser.handoff_store import PostgresBrowserHandoffStore

            browser_handoff_store = PostgresBrowserHandoffStore(engine)
        except Exception:
            _LOGGER.debug("could not create browser handoff store for %s", turn.get("conversation_id"), exc_info=True)
            browser_handoff_store = None
        sandbox_runner = self._sandbox_runner_for(str(turn["user_id"]))
        mcp_provider = (
            McpToolProvider(
                mcp_bundles,
                oauth=McpOAuth(engine),
                user_id=str(turn["user_id"]),
                conversation_id=str(turn["conversation_id"]),
                handoff_store=browser_handoff_store,
                session_pool=self._mcp_pool,
                sandbox_runner=sandbox_runner,
            )
            if mcp_bundles
            else None
        )
        try:
            memory_embedder = build_embedder()
        except Exception:
            _LOGGER.exception("could not build memory embedder for %s", turn.get("user_id"))
            memory_embedder = None
        quota_kwargs = self._quota_session_kwargs(engine, turn)
        turn = self._apply_quota_fallback_before_runtime(engine, turn, quota_kwargs)
        effective_window = self._effective_window_for(turn)
        effective_window_tokens = effective_window.tokens if effective_window is not None else None
        try:
            web_search_client = create_search_client_for_user(engine, str(turn["user_id"]))
        except Exception:
            _LOGGER.debug("could not build web search client for %s", turn.get("user_id"), exc_info=True)
            web_search_client = None
        return TurnSession(
            turn=turn,
            store=_RuntimeStore(self, turn),
            browser_handoff_store=browser_handoff_store,
            agents_store=ConversationAgentStore(engine, conversation_id=str(turn["conversation_id"]), user_id=str(turn["user_id"])),
            memory_store=PostgresAgentMemoryStore(
                engine, str(turn["user_id"]), conversation_id=str(turn["conversation_id"]),
                project_id=str(turn["project_id"]) if turn.get("project_id") else None,
                execution_id=str(turn["execution_id"]),
                embedder=memory_embedder,
                conflict_adjudicator=ConflictAdjudicator(
                    provider_factory=lambda: self._provider_transport(turn),
                    provider_name=str(turn.get("provider") or ""),
                    model_id=str(turn.get("model_id") or ""),
                ),
            ),
            friend_persona_store=FriendPersonaStore(engine),
            conversation_mode=str(turn.get("conversation_mode") or "chat"),
            effective_response_language=str(turn.get("effective_response_language") or "auto"),
            response_language_auto_match=bool(turn.get("response_language_auto_match", True)),
            provider_factory=lambda: self._provider_transport(turn),
            workspace_root=self._workspace_root,
            enable_terminal=self._capabilities.shell,
            host_folders=self._capabilities.host_folders,
            sandbox_runner=sandbox_runner,
            cancelled=self._is_turn_cancelled,
            file_history_root=orin_paths().data / "file-history",
            reconciliation_required=self._reconciliation_required,
            limits=AgenticLimits(
                deadline=TURN_DEADLINE,
                max_iterations=configured_limits["max_iterations"],
                max_actions=None if configured_limits["max_iterations"] is None else max(24, configured_limits["max_iterations"] * 2),
                max_context_tokens=self._max_context_tokens_for(turn),
                context_window_tokens=effective_window_tokens,
                subagent_max_iterations=configured_limits.get("subagent_max_iterations", configured_limits["max_iterations"]),
                subagent_max_actions=(
                    None
                    if configured_limits.get("subagent_max_iterations", configured_limits["max_iterations"]) is None
                    else max(24, int(configured_limits.get("subagent_max_iterations", configured_limits["max_iterations"]) or 12) * 2)
                ),
                **_retry_limits(turn),
            ),
            skills=skill_library.registry_for(str(turn["user_id"]), agent_id=str(self.store.main_agent_id(turn))),
            skill_library=skill_library,
            skill_load_recorder=lambda loaded: skill_library.record_load(
                user_id=str(turn["user_id"]), execution_id=str(turn["execution_id"]),
                agent_id=str(self.store.main_agent_id(turn)), loaded=loaded,
            ),
            search_client=web_search_client,
            retrieval_bundle=retrieval_bundle,
            browser=None,
            enable_subagents=self._enable_subagents,
            model_sees_images=self._model_sees_images(turn),
            model_sees_images_for=lambda model_id, provider=None: self._model_sees_images(
                {**turn, "model_id": model_id, "provider": provider or turn["provider"]}
            ),
            model_hears_audio=self._model_hears_audio(turn),
            model_hears_audio_for=lambda model_id, provider=None: self._model_hears_audio(
                {**turn, "model_id": model_id, "provider": provider or turn["provider"]}
            ),
            media_transcriber_factory=self._media_transcriber_factory(turn),
            model_calls_tools=self._model_calls_tools(turn),
            vision_reader_factory=self._vision_reader_factory(turn),
            child_model_ids=self._favorite_child_model_ids(turn),
            child_model_authorizer=lambda model_id: self._is_favorite_child_model(turn, model_id),
            agent_model_authorizer=lambda model_id, provider: self._is_agent_model_allowed(turn, model_id, provider),
            favorites_by_provider=lambda: self._child_routing_catalog(turn)[0],
            configured_providers=lambda: self._child_routing_catalog(turn)[1],
            quota_service=getattr(self, "_quota_service", None),
            review_recorder=VerificationReviewStore(engine),
            subagent_context_limits=lambda model_id, provider: self._context_limits_for(
                {**turn, "model_id": model_id, "provider": provider or turn["provider"]}
            ),
            child_provider_factory=lambda model_id, provider=None: self._child_provider_for_turn(turn, model_id, provider=provider),
            mcp_provider=mcp_provider,
            mcp_service=mcp_service,
            plugin_service=plugin_service,
            hook_engine=turn_hook_engine,
            plugin_hooks=self._capabilities.plugin_hooks,
            project_store=PostgresProjectStore(engine),
            chat_store=self.store,
            tool_activity_sink=(
                __import__("agentos.persistence.postgres.tool_activity", fromlist=["PostgresToolActivitySink"]).PostgresToolActivitySink(engine)
                if engine is not None
                else None
            ),
            local_workspaces=PostgresLocalWorkspaceStore(engine),
            provider_catalog=PostgresProviderCatalogRepository(engine),
            on_session_watch=self._record_session_watch,
            media_policy=self._media_policy_for_turn(turn),
            media_client=self._media_client_for_turn(turn),
            catalog_pricing=self._catalog_pricing_for(turn),
            model_capabilities=self._catalog_capabilities_for(turn),
            fallback_provider_factory=lambda model_id: self._provider_transport({**turn, "model_id": model_id}),
            read_file_state=self._read_states.state_for(str(turn["user_id"]), str(turn["conversation_id"])),
            **quota_kwargs,
            **self._context_window_session_kwargs(engine, turn, effective_window),
        )

    def _runtime_for(self, turn: dict[str, object]) -> AgenticTurnRuntime:
        if self._runtime_factory is not None:
            return self._runtime_factory(turn)
        return self._build_session_for(turn).build_runtime()

    def resume_subagent(self, agent_id: str, *, runs_dir: Path | None = None) -> bool:
        """Directly resume a queued/interrupted background subagent via ``TurnSession.resume_interrupted_subagent`` (RT-B-05)."""
        from agentos.agentic.agent_run_persistence import AgentRunRecorder
        from agentos.agentic.background_agents import BACKGROUND_AGENTS
        from agentos.persistence.postgres.schema import conversation_agents, conversations

        engine = getattr(self.store, "_engine", None)
        if engine is None:
            return False
        recorder = AgentRunRecorder(engine, runs_dir=runs_dir)
        run = recorder.get(agent_id)
        if run is None or run.state not in {"queued", "interrupted"}:
            return False
        if run.pipeline_run_id:
            return False  # the child of a pipeline step belongs to the engine, which reruns the step on resume
        live = BACKGROUND_AGENTS.get(run.conversation_id, run.agent_id)
        if live is not None and live.status in {"running", "stalled"}:
            return True

        turn: dict[str, object] | None = None
        if hasattr(self.store, "load"):
            try:
                loaded = self.store.load(run.turn_id)
                if isinstance(loaded, dict):
                    turn = dict(loaded)
            except Exception:
                turn = None
        if turn is None:
            with engine.connect() as conn:
                conv_row = conn.execute(
                    select(conversations).where(conversations.c.conversation_id == run.conversation_id)
                ).mappings().first()
            turn = {
                "turn_id": run.turn_id,
                "execution_id": f"resume_{uuid4().hex}",
                "conversation_id": run.conversation_id,
                "user_id": run.user_id,
                "provider": run.provider or (str(conv_row["provider"]) if conv_row and conv_row.get("provider") else ""),
                "model_id": run.model_id or (str(conv_row["model_id"]) if conv_row and conv_row.get("model_id") else ""),
                "conversation_mode": str(conv_row["mode"]) if conv_row and conv_row.get("mode") else "chat",
                "project_id": str(conv_row["project_id"]) if conv_row and conv_row.get("project_id") else None,
                "user_message": "",
                "message_id": f"resume_msg_{uuid4().hex[:12]}",
                "assistant_message_id": f"resume_asst_{uuid4().hex[:12]}",
            }
        try:
            session = self._build_session_for(turn)
            if runs_dir is not None:
                session._agent_runs_dir = runs_dir
            outcome = session.resume_interrupted_subagent(run.agent_id, run_in_background=True)
            if outcome.status != "succeeded":
                raise RuntimeError(outcome.content or outcome.summary)
            return True
        except Exception:
            _LOGGER.warning("direct subagent resume failed for %s; reverting to interrupted", agent_id, exc_info=True)
            now = datetime.now(UTC)
            recorder.store.touch(agent_id, state="interrupted", last_activity_at=now)
            try:
                with engine.begin() as conn:
                    conn.execute(
                        update(conversation_agents)
                        .where(conversation_agents.c.agent_id == agent_id)
                        .values(state="interrupted", updated_at=now)
                    )
            except Exception:
                pass
            return False

    def resume_queued_subagents(self, *, runs_dir: Path | None = None) -> list[str]:
        """Drain ``agent_runs`` in ``queued`` state and resume them directly without fake user messages (RT-B-05)."""
        from agentos.agentic.background_agents import BACKGROUND_AGENTS
        from agentos.persistence.postgres.schema import agent_runs

        engine = getattr(self.store, "_engine", None)
        if engine is None:
            return []
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    select(agent_runs.c.agent_id, agent_runs.c.conversation_id).where(
                        agent_runs.c.state == "queued", agent_runs.c.pipeline_run_id.is_(None),
                    )
                ).all()
        except Exception:
            return []
        started: list[str] = []
        for row in rows:
            aid = str(row[0] or "")
            cid = str(row[1] or "")
            if not aid:
                continue
            live = BACKGROUND_AGENTS.get(cid, aid)
            if live is not None and live.status in {"running", "stalled"}:
                continue
            if self.resume_subagent(aid, runs_dir=runs_dir):
                started.append(aid)
        return started

    def _context_window_session_kwargs(self, engine, turn: dict[str, object], effective_window) -> dict[str, object]:
        kwargs: dict[str, object] = {}
        if effective_window is not None:
            kwargs["window_source"] = effective_window.source
            kwargs["window_detail"] = effective_window.detail
            kwargs["window_rule_index"] = effective_window.rule_index
            kwargs["cli_model_arg"] = effective_window.cli_model_arg
            if effective_window.source == "learned":
                kwargs["learned_window_tokens"] = effective_window.tokens
        try:
            from agentos.persistence.postgres.context_observations import ContextObservationStore
            from agentos.providers.claude_cli.command import claude_cli_version as _claude_cli_version
            from agentos.providers.claude_cli.effective_window import account_credits_enabled

            obs_store = ContextObservationStore(engine)
            user_id = str(turn.get("user_id") or "")
            if user_id:
                def _sink(
                    provider_name: str,
                    model_id: str,
                    observed_limit_tokens: int,
                    source: str,
                    *,
                    first_message_tokens: int | None = None,
                    catalog_window_tokens: int | None = None,
                ) -> None:
                    cli_ver_str: str | None = None
                    credits_on: bool | None = None
                    if str(provider_name or "").strip().lower() in {"anthropic", "anthropic-cli"}:
                        try:
                            ver = _claude_cli_version()
                            if ver is not None:
                                cli_ver_str = ".".join(str(p) for p in ver) if isinstance(ver, tuple) else str(ver)
                        except Exception:
                            cli_ver_str = None
                        credits_on = account_credits_enabled(self._claude_account_state())
                    obs_store.learn(
                        user_id,
                        provider_name,
                        model_id,
                        observed_limit_tokens,
                        source,
                        first_message_tokens=first_message_tokens,
                        cli_version=cli_ver_str,
                        account_credits_on=credits_on,
                        catalog_window_tokens=catalog_window_tokens,
                    )

                def _invalidate(provider_name: str, model_id: str) -> bool:
                    return obs_store.invalidate(user_id, provider_name, model_id)

                kwargs["context_observation_sink"] = _sink
                kwargs["context_observation_invalidator"] = _invalidate
        except Exception:
            _LOGGER.debug("context observation wiring unavailable for turn %s", turn.get("turn_id"), exc_info=True)
        return kwargs

    def _apply_quota_fallback_before_runtime(
        self,
        engine,
        turn: dict[str, object],
        quota_kwargs: Mapping[str, object],
    ) -> dict[str, object]:
        """Run between-turn quota fallback BEFORE computing window limits, capabilities, or cli_model_arg."""
        gate = quota_kwargs.get("quota_gate")
        select_fn = getattr(gate, "select_fallback", None)
        if not callable(select_fn):
            return turn
        user_id = str(turn.get("user_id") or "")
        provider = str(turn.get("provider") or "")
        model_id = str(turn.get("model_id") or "")
        if not user_id or not provider or not model_id:
            return turn
        try:
            settings = self._load_turn_settings(turn)
        except Exception:
            settings = None

        def _emit(event_type: str, payload: dict[str, object]) -> None:
            if event_type == AgentActivityEventType.QUOTA_FALLBACK_APPLIED.value:
                try:
                    self.store.record(
                        turn,
                        AgentActivityEventType.QUOTA_FALLBACK_APPLIED,
                        f"Assinatura esgotada em {payload.get('from_provider')}; iniciando turno em {payload.get('to_provider')}/{payload.get('to_model')}",
                        payload,
                    )
                except Exception:  # noqa: BLE001
                    pass

        try:
            has_pending = bool(self.has_unresolved_tool_effects(turn))
        except Exception:
            has_pending = False

        try:
            decision = select_fn(
                user_id,
                provider,
                model_id,
                settings=settings,
                has_pending_tool_effects=has_pending,
                emit_event=_emit,
            )
        except Exception:
            _LOGGER.debug("pre-runtime quota fallback check failed for turn %s", turn.get("turn_id"), exc_info=True)
            return turn

        if decision is None:
            return turn

        updated = {
            **turn,
            "provider": decision.to_provider,
            "model_id": decision.to_model,
            "_quota_fallback_applied": True,
        }
        turn_id = turn.get("turn_id")
        if turn_id and engine is not None:
            try:
                with engine.begin() as conn:
                    conn.execute(
                        update(conversation_turns)
                        .where(conversation_turns.c.turn_id == str(turn_id))
                        .values(
                            provider=str(decision.to_provider),
                            model_id=str(decision.to_model),
                        )
                    )
            except Exception:
                _LOGGER.debug("could not persist fallback provider/model on turn %s", turn_id, exc_info=True)
        return updated

    def _quota_session_kwargs(self, engine, turn: dict[str, object]) -> dict[str, object]:
        try:
            from agentos.persistence.postgres.quota import QuotaSnapshotStore
            from agentos.quota.policy import QuotaPolicy
            from agentos.quota.service import QuotaService

            qservice = getattr(self, "_quota_service", None)
            if qservice is None:
                # One service per engine for the worker's lifetime: its probe throttle (60 s per subscription)
                # and in-flight lock live in the service, so a fresh one per turn would defeat them.
                cached = getattr(self, "_quota_service_cache", None)
                if cached is not None and cached[0] is engine:
                    qservice = cached[1]
                else:
                    from agentos.quota.active_probe import default_active_probes

                    qservice = QuotaService(QuotaSnapshotStore(engine), active_probes=default_active_probes())
                    self._quota_service_cache = (engine, qservice)
            user_id = str(turn.get("user_id") or "")
            turn_provider = str(turn.get("provider") or "")

            def _quota_after_turn() -> None:
                # End of a completed turn: reread the files and probe only the subscription this turn used.
                after_turn = getattr(qservice, "after_turn", None)
                if callable(after_turn):
                    after_turn(user_id, turn_provider or None)
                else:
                    qservice.refresh_from_files(user_id)

            def _quota_sink(provider_name: str, state) -> None:
                qservice.record_rate_limit_state(user_id, provider_name, state)

            def _quota_error_sink(
                provider_name: str,
                *,
                retry_after_seconds: float | None = None,
                message: str | None = None,
                resets_at=None,
            ) -> None:
                qservice.record_quota_error(
                    user_id,
                    provider_name,
                    retry_after_seconds=retry_after_seconds,
                    message=message,
                    resets_at=resets_at,
                )

            return {
                "quota_gate": QuotaPolicy(qservice),
                "quota_sink": _quota_sink,
                "quota_error_sink": _quota_error_sink,
                "quota_after_turn": _quota_after_turn,
            }
        except Exception:
            _LOGGER.debug("quota wiring unavailable for turn %s", turn.get("turn_id"), exc_info=True)
            return {}

    def _record_session_watch(
        self,
        *,
        user_id: str,
        target_conversation_id: str,
        target_turn_id: str,
        friend_conversation_id: str | None = None,
        origin: str = "friend",
    ) -> None:
        try:
            discord_store = getattr(self, "_discord_store", None)
            if discord_store is None or getattr(discord_store, "_engine", None) is not self.store._engine:
                from agentos.discord.store import PostgresDiscordStore

                discord_store = PostgresDiscordStore(self.store._engine)
                self._discord_store = discord_store
            cfg = discord_store.get_config(user_id)
            notify_channel = cfg.default_notify_channel_id if cfg is not None else None
            discord_store.upsert_watch(
                user_id,
                target_conversation_id,
                target_turn_id,
                friend_conversation_id=friend_conversation_id,
                origin=origin,
                discord_channel_id=notify_channel,
            )
        except Exception:
            _LOGGER.debug("could not record session watch for %s", target_conversation_id, exc_info=True)

    def _hydrate_language_and_pulse(self, turn: dict[str, object]) -> dict[str, object]:
        """Resolve effective response language for all modes and attach Pulse persona metadata when applicable."""
        engine = self.store._engine
        uid = str(turn.get("user_id") or "").strip()
        conv_id = str(turn.get("conversation_id") or "").strip()
        conv_mode = str(turn.get("conversation_mode") or turn.get("mode") or "chat").strip().lower()
        initiator = str(turn.get("initiator_kind") or "person").strip().lower()
        is_background = bool(turn.get("scheduled_by_schedule_id")) or initiator != "person" or _is_pulse_dispatch(turn)

        pulse_instance = None
        pulse_language: str | None = None
        if uid and conv_mode in {"pulse", "friend"}:
            try:
                from agentos.pulse.store import PulseStore

                pstore = PulseStore(engine)
                if conv_id:
                    pulse_instance = pstore.get_pulse_by_conversation(uid, conv_id)
                if pulse_instance is None:
                    pulse_instance = pstore.get_primary(uid)
                if pulse_instance is not None:
                    pulse_language = pulse_instance.response_language
            except Exception:
                _LOGGER.debug("could not load pulse instance for conversation %s", conv_id, exc_info=True)

        user_pref_lang: str | None = None
        user_ui_locale: str | None = None
        if uid:
            try:
                from agentos.i18n.store import UserLanguageStore

                prefs = UserLanguageStore(engine).get(uid)
                user_pref_lang = prefs.preferred_language
                user_ui_locale = prefs.ui_locale
            except Exception:
                _LOGGER.debug("could not load user language preferences for %s", uid, exc_info=True)

        from agentos.i18n.language import (
            DEFAULT_RESPONSE_LANGUAGE,
            normalize_response_language,
            resolve_effective_response_language,
        )

        inferred_hint: str | None = None
        if (
            is_background
            and uid
            and normalize_response_language(pulse_language) == DEFAULT_RESPONSE_LANGUAGE
            and normalize_response_language(user_pref_lang) == DEFAULT_RESPONSE_LANGUAGE
        ):
            try:
                from agentos.i18n.store import infer_recent_user_language_hint

                extra_texts: list[str] = []
                prompt_text = str(turn.get("user_message") or turn.get("message") or "").strip()
                if prompt_text:
                    extra_texts.append(prompt_text)
                inferred_hint = infer_recent_user_language_hint(
                    engine,
                    uid,
                    conversation_id=conv_id or None,
                    extra_texts=extra_texts,
                )
            except Exception:
                _LOGGER.debug("could not infer recent user language hint for %s", uid, exc_info=True)

        eff_lang, auto_match = resolve_effective_response_language(
            pulse_language=pulse_language,
            user_preferred_language=user_pref_lang,
            message_language_hint=inferred_hint,
            ui_locale=user_ui_locale,
            background=is_background,
        )
        enriched = dict(turn)
        enriched["effective_response_language"] = eff_lang
        enriched["response_language_auto_match"] = auto_match
        if pulse_instance is not None:
            enriched["pulse_id"] = pulse_instance.pulse_id
            if pulse_instance.compiled_rubric:
                enriched["pulse_compiled_rubric"] = pulse_instance.compiled_rubric
            if pulse_instance.current_mood:
                enriched["pulse_current_mood"] = pulse_instance.current_mood
        return enriched

    def _hydrate_scheduled_turn(self, turn: dict[str, object]) -> dict[str, object]:
        """Attach schedule/pulse initiator security policy, taint defense-in-depth, and goal marker."""
        from agentos.permissions.wake_origin import WAKE_TURN_KEYS

        # Only this hydration may say a turn carries a wake origin or schedule autonomy flags.
        _strip_keys = (*WAKE_TURN_KEYS, "schedule_full_autonomy", "schedule_session_full_autonomy")
        if any(key in turn for key in _strip_keys):
            turn = {key: value for key, value in turn.items() if key not in _strip_keys}
        schedule_id = turn.get("scheduled_by_schedule_id")
        raw_initiator = str(turn.get("initiator_kind") or "").strip().lower()
        effective_initiator = raw_initiator or ("schedule" if schedule_id else "person")
        is_non_person = bool(schedule_id) or effective_initiator != "person"
        tainted = bool(turn.get("initial_turn_tainted"))

        # Defense in depth: verify pulse_initiatives.tainted for Pulse-orchestrated conversations.
        if effective_initiator == "pulse" and not tainted and turn.get("conversation_id") and turn.get("user_id"):
            try:
                from agentos.persistence.postgres.schema import pulse_initiatives

                with self.store._engine.connect() as connection:
                    init_tainted = connection.execute(
                        select(pulse_initiatives.c.tainted)
                        .where(
                            pulse_initiatives.c.user_id == str(turn["user_id"]),
                            pulse_initiatives.c.orchestrated_conversation_id == str(turn["conversation_id"]),
                        )
                        .limit(1)
                    ).scalar_one_or_none()
                    if init_tainted:
                        tainted = True
            except Exception:
                _LOGGER.debug("could not verify pulse initiative taint for %s", turn.get("conversation_id"), exc_info=True)

        if not schedule_id:
            if not is_non_person and tainted == bool(turn.get("initial_turn_tainted")):
                return {**turn, "initial_turn_tainted": tainted}
            updated = {
                **turn,
                "initiator_kind": effective_initiator,
                "initial_turn_tainted": tainted,
            }
            if is_non_person:
                updated["interactive_permissions"] = False
                updated["code_mode_push_authorized"] = False
                updated["code_mode_permits_pr"] = False
            return updated

        schedule_source = "user"
        is_goal_turn = False
        schedule_full_autonomy = False
        schedule_session_full_autonomy = False
        subagent_session_full_autonomy = False
        explicit_sched_mode: str | None = None
        wake_origin: dict[str, object] | None = None
        current_mode: str | None = None
        conv_orin_pc_linked = False
        try:
            with self.store._engine.connect() as connection:
                schedule_row = connection.execute(
                    select(schedules.c.rule, schedules.c.policies).where(
                        schedules.c.schedule_id == str(schedule_id),
                        schedules.c.user_id == turn["user_id"],
                    )
                ).first()
                rule = schedule_row[0] if schedule_row is not None else None
                policies = schedule_row[1] if schedule_row is not None and isinstance(schedule_row[1], dict) else {}
                if isinstance(rule, dict):
                    schedule_source = str(rule.get("source") or "user")
                # "Rodar com autonomia total": only a schedule the person made (source "user") with the policy flag; one
                # a model made (CronCreate, wakeup, monitor, subagent) never inherits it, and neither does a tainted run.
                schedule_full_autonomy = (
                    schedule_row is not None
                    and schedule_grants_full_autonomy(rule, schedule_row[1])
                    and not tainted
                )
                raw_sched_mode = (
                    (rule.get("permission_mode") if isinstance(rule, dict) else None)
                    or policies.get("permission_mode")
                )
                if isinstance(raw_sched_mode, str) and raw_sched_mode.strip():
                    from agentos.code_mode.models import INTERNAL_PERMISSION_MODES, known_permission_mode

                    candidate_mode = known_permission_mode(raw_sched_mode)
                    if candidate_mode in INTERNAL_PERMISSION_MODES:
                        explicit_sched_mode = candidate_mode
                if schedule_row is not None and schedule_source == "subagent" and isinstance(schedule_row[1], dict):
                    from agentos.permissions.wake_origin import clean_wake_origin

                    wake_origin = clean_wake_origin(schedule_row[1].get("wake_origin"))
                if turn.get("conversation_id"):
                    from agentos.persistence.postgres.schema import conversations

                    # The mode the conversation has now: the person may have lowered it (wake B3) or set it to full_autonomy.
                    conv_row = connection.execute(
                        select(conversations.c.permission_mode, conversations.c.orin_pc_linked).where(
                            conversations.c.conversation_id == str(turn["conversation_id"]),
                            conversations.c.user_id == turn["user_id"],
                        )
                    ).first()
                    if conv_row is not None:
                        current_mode = conv_row[0]
                        conv_orin_pc_linked = bool(conv_row[1])
                # A schedule bound to a conversation the person placed in full_autonomy runs in full_autonomy mode for
                # ordinary tools (writes, shell, non-destructive MCPs), while keeping person_authority=False unless the
                # schedule itself carries the person's explicit schedule_full_autonomy opt-in. Follow-up subagent wakes
                # (2nd+ wave after one-generation person_authority expires) opt in explicitly via the server-only
                # ``subagent_session_full_autonomy`` policy flag so Pulse, pipeline steps, and edited schedules stay restricted.
                subagent_session_full_autonomy = (
                    schedule_row is not None
                    and schedule_source == "subagent"
                    and wake_origin is None
                    and policies.get("subagent_session_full_autonomy") is True
                    and not tainted
                    and not conv_orin_pc_linked
                    and explicit_sched_mode is None
                    and current_mode == CodePermissionMode.FULL_AUTONOMY.value
                )
                schedule_session_full_autonomy = (
                    schedule_row is not None
                    and schedule_source != "subagent"
                    and wake_origin is None
                    and not tainted
                    and not conv_orin_pc_linked
                    and explicit_sched_mode is None
                    and current_mode == CodePermissionMode.FULL_AUTONOMY.value
                ) or subagent_session_full_autonomy
                turn_id = str(turn.get("turn_id") or "")
                if turn_id:
                    goal_row = connection.execute(
                        select(pipeline_runs.c.run_id)
                        .where(
                            pipeline_runs.c.pipeline_id == "goal",
                            pipeline_runs.c.turn_id == turn_id,
                        )
                        .limit(1)
                    ).first()
                    is_goal_turn = goal_row is not None
        except Exception:
            _LOGGER.debug("could not hydrate scheduled turn metadata for %s", turn.get("turn_id"), exc_info=True)
        hydrated = {
            **turn,
            "initiator_kind": "schedule",
            "initial_turn_tainted": tainted,
            "interactive_permissions": False,
            "code_mode_push_authorized": False,
            "code_mode_permits_pr": False,
            "scheduled_source": schedule_source,
            "is_goal_turn": is_goal_turn,
            "schedule_full_autonomy": schedule_full_autonomy,
            "schedule_session_full_autonomy": schedule_session_full_autonomy,
            "subagent_session_full_autonomy": subagent_session_full_autonomy,
        }
        if schedule_full_autonomy:
            hydrated["permission_mode"] = CodePermissionMode.FULL_AUTONOMY.value
        elif explicit_sched_mode is not None:
            hydrated["permission_mode"] = explicit_sched_mode
        elif schedule_session_full_autonomy:
            hydrated["permission_mode"] = CodePermissionMode.FULL_AUTONOMY.value
        if subagent_session_full_autonomy:
            hydrated["initial_turn_tainted"] = True
        if wake_origin is not None:
            hydrated.update(self._wake_origin_fields(wake_origin, current_mode))
        return hydrated

    @staticmethod
    def _wake_origin_fields(wake_origin: Mapping[str, object], current_mode: str | None = None) -> dict[str, object]:
        """What a verified wake origin gives the turn the session's own waker scheduled (permissions/wake_origin.py).

        ``current_mode`` is the conversation's mode now. The wake never reopens what the person closed after the subagent
        started (rodada 2 do red team, B3): the person's message runs in the lower of the two modes, and a finished
        subagent's report keeps the authority only while the conversation is still in full autonomy.
        """
        from agentos.code_mode.models import CodePermissionMode
        from agentos.permissions.wake_origin import WAKE_PERSON_MESSAGE, lower_mode

        mode = str(wake_origin["permission_mode"])
        if wake_origin["kind"] == WAKE_PERSON_MESSAGE:
            # The person's own text: their turn, in the mode the turn that started the subagent had (or lower).
            return {
                "initiator_kind": "person",
                "wake_person_message": True,
                "interactive_permissions": True,
                "permission_mode": lower_mode(mode, current_mode),
            }
        if current_mode != CodePermissionMode.FULL_AUTONOMY.value:
            return {}  # the person left full autonomy: the report wakes a restricted schedule turn, as before
        # A subagent of the person's turn finished: the authority it inherited comes back with its report. The report is
        # untrusted data (framed by the waker), so the turn starts tainted: under the default ``audit`` policy nothing
        # changes for the person; under ``enforce`` it asks like a tainted turn of their own would.
        return {
            "wake_person_authority": True,
            "interactive_permissions": True,
            "permission_mode": mode,
            "code_mode_push_authorized": bool(wake_origin.get("push_authorized")),
            "code_mode_permits_pr": True,
            "initial_turn_tainted": True,
        }

    def _hydrate_code_mode(self, turn: dict[str, object]) -> dict[str, object]:
        """Attach durable Code run policy to the otherwise generic chat turn."""
        if turn.get("code_mode") != "code":
            if str(turn.get("initiator_kind") or "person").strip().lower() == "pulse":
                return {**turn, "interactive_permissions": False}
            if _is_pulse_dispatch(turn) or self._suggestion_state(turn) is not None:
                # The work was written by the model: in the whole session a mode that asks must ask, which an ordinary
                # chat turn does not.
                return {**turn, "interactive_permissions": True}
            return turn
        try:
            with self.store._engine.begin() as connection:
                run = connection.execute(select(code_mode_runs).where(
                    code_mode_runs.c.execution_id == turn["execution_id"],
                    code_mode_runs.c.user_id == turn["user_id"],
                )).mappings().first()
                from agentos.permissions.wake_origin import turn_acts_for_person

                raw_initiator = str(turn.get("initiator_kind") or "person").strip().lower()
                is_scheduled = bool(turn.get("scheduled_by_schedule_id"))
                is_non_person = not turn_acts_for_person(turn)
                is_wake = is_scheduled and not is_non_person
                if run is None:
                    return {
                        **turn,
                        "interactive_permissions": False if is_non_person else bool(turn.get("interactive_permissions", True)),
                        "code_mode_push_authorized": False if is_non_person else bool(turn.get("code_mode_push_authorized", False)),
                        "code_mode_permits_pr": False if is_non_person else bool(turn.get("code_mode_permits_pr", False)),
                    }
                schedule_row = None
                if is_scheduled:
                    schedule_row = connection.execute(
                        select(schedules.c.rule, schedules.c.policies).where(
                            schedules.c.schedule_id == str(turn["scheduled_by_schedule_id"]),
                            schedules.c.user_id == turn["user_id"],
                        )
                    ).mappings().first()
                if is_scheduled:
                    sched_rule = schedule_row.get("rule") if schedule_row is not None else None
                    sched_policies = schedule_row.get("policies") if schedule_row is not None else None
                    explicit_mode = (
                        (str(turn.get("permission_mode") or "") or None if is_wake else None)
                        or (CodePermissionMode.FULL_AUTONOMY.value if turn.get("schedule_full_autonomy") else None)
                        or (sched_rule.get("permission_mode") if isinstance(sched_rule, dict) else None)
                        or (sched_policies.get("permission_mode") if isinstance(sched_policies, dict) else None)
                        or (CodePermissionMode.FULL_AUTONOMY.value if turn.get("schedule_session_full_autonomy") else None)
                    )
                    raw_perm = explicit_mode or CodePermissionMode.ASK_PERMISSIONS.value
                elif is_non_person:
                    raw_perm = (
                        turn.get("permission_mode")
                        or turn.get("code_mode_permission_mode")
                        or CodePermissionMode.ASK_PERMISSIONS.value
                    )
                else:
                    raw_perm = (
                        turn.get("permission_mode")
                        or turn.get("code_mode_permission_mode")
                        or run.get("autonomy")
                        or "accept_edits"
                    )
                resolved_perm = normalize_permission_mode(str(raw_perm))
                resolved_autonomy = normalize_code_autonomy(resolved_perm)
                history = self.store.history_for_turn(turn)
                request_text = next((str(item.get("content") or "") for item in reversed(history) if item.get("role") == "user"), "")
                if _is_pulse_dispatch(turn):
                    request_text = ""  # written by the model: a "git push" in it authorizes nothing
                if turn.get("wake_person_authority") is True:
                    push_authorized = bool(turn.get("code_mode_push_authorized"))
                elif turn.get("wake_person_message") is True and is_wake:
                    push_authorized = explicitly_authorizes_git_push(request_text)
                elif is_scheduled:
                    rule = schedule_row.get("rule") if schedule_row is not None else None
                    is_user_schedule = (
                        raw_initiator in {"", "person", "schedule"}
                        and not bool(turn.get("initial_turn_tainted"))
                        and isinstance(rule, dict)
                        and str(rule.get("source") or "user") == "user"
                    )
                    push_authorized = is_user_schedule and explicitly_authorizes_git_push(request_text)
                else:
                    push_authorized = False if is_non_person else explicitly_authorizes_git_push(request_text)
                existing_plan = str(turn.get("code_mode_plan_path") or run.get("plan_path") or "").strip() or None
                if existing_plan is None and turn.get("conversation_id"):
                    prev_plan = connection.execute(
                        select(code_mode_runs.c.plan_path)
                        .where(
                            code_mode_runs.c.conversation_id == turn["conversation_id"],
                            code_mode_runs.c.user_id == turn["user_id"],
                            code_mode_runs.c.plan_path.is_not(None),
                        )
                        .order_by(code_mode_runs.c.created_at.desc())
                    ).scalar_one_or_none()
                    if isinstance(prev_plan, str) and prev_plan.strip():
                        existing_plan = prev_plan.strip()
                plan_path: str | None = (
                    existing_plan or f".orin/plans/{turn['turn_id']}-plan.md"
                    if resolved_perm is CodePermissionMode.PLAN_MODE
                    else existing_plan
                )
                stage = (
                    CodeStage.PLANNING
                    if resolved_perm is CodePermissionMode.PLAN_MODE or plan_path is not None
                    else CodeStage.IMPLEMENTING
                )
                if not is_non_person and not is_scheduled:
                    connection.execute(update(code_mode_runs).where(code_mode_runs.c.run_id == run["run_id"]).values(
                        autonomy=resolved_autonomy.value,
                        stage=stage.value,
                        plan_path=plan_path,
                        updated_at=datetime.now(UTC),
                    ))
            enriched = dict(turn)
            enriched.update({
                "permission_mode": resolved_perm.value,
                "code_mode_permission_mode": resolved_perm.value,
                "code_mode_work_kind": str(run["work_kind"]),
                "code_mode_autonomy": resolved_autonomy.value,
                "code_mode_push_authorized": push_authorized,
                "code_mode_permits_pr": False if is_non_person else bool(turn.get("code_mode_permits_pr", False)),
                "code_mode_plan_path": plan_path,
                "interactive_permissions": False if is_non_person else bool(turn.get("interactive_permissions", True)),
            })
            if stage is CodeStage.PLANNING:
                self.store._activity(enriched, AgentActivityEventType.CODE_MODE_STAGE_CHANGED, "Planning code delivery", {
                    "stage": CodeStage.PLANNING.value, "work_kind": str(run["work_kind"]),
                    "autonomy": resolved_autonomy.value, "push_authorized": push_authorized,
                })
            return enriched
        except Exception:
            _LOGGER.exception("could not hydrate Code mode for turn %s", turn.get("turn_id"))
            return turn


async def agentos_agent(ctx: dict, turn_id: str) -> None:
    """Compatibility helper for integrations that schedule a worker thread."""
    await asyncio.to_thread(ctx["chat_worker"].run, turn_id)


def create_chat_worker(*, engine: Engine | None = None) -> ChatWorker:
    """Build the synchronous worker used by the local durable poller."""
    # ``run`` is synchronous throughout: it streams from the provider over a
    # blocking HTTP client and talks to PostgreSQL between chunks. arq drives
    # every job on one event loop, so calling it inline would hold that loop for
    # the entire turn — ``max_jobs`` would be meaningless, no further turn could
    # be acquired, and ``ChatWorker.watchdog`` would fail each waiting turn as
    # ``worker_unavailable`` after 30s. A slow route (OmniRoute's free providers
    # routinely stream keepalives for tens of seconds) makes that the norm.
    settings = ProductionSettings()
    if engine is None:
        engine = create_local_engine(settings.DATABASE_URL)
    secret = settings.AGENTOS_ACTIVITY_CURSOR_SECRET.get_secret_value() if settings.AGENTOS_ACTIVITY_CURSOR_SECRET else None
    # The worker and the API must sign activity cursors identically, otherwise a
    # cursor issued by one is rejected by the other and every stream resyncs.
    worker = ChatWorker(PostgresChatStore(engine, PostgresAgenticActivityStore(engine, secret or activity_cursor_fallback(engine))))
    # Report on startup, not only when a turn arrives. A worker that has claimed
    # nothing yet is still a worker that is up, and the launcher needs to be able
    # to tell "ready" from "never started" without waiting for a first message.
    worker.store.heartbeat("chat-worker")
    return worker


__all__ = ["ChatWorker", "PROVIDER_BASE_URLS", "agentos_agent", "create_chat_worker"]
