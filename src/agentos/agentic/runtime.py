"""Durable provider/action turn loop."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import contextvars
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import count
import hashlib
from functools import lru_cache
import inspect
import json
import logging
import os
import re
import threading
import time
from typing import Callable, Iterable, Mapping

from agentos.providers.models import ProviderError, ProviderErrorCategory, Retryability

from .action_loop import ActionLoop, MalformedToolCall
from .events import AgentActivityEventType
from .provider_errors import describe_provider_failure, is_tools_unsupported_error
from .provider_stream import (
    ANTHROPIC_REQUIRED_MAX_TOKENS,
    MALFORMED_TEXT_TOOL_CALL,
    NormalizedStreamItem,
    StreamKind,
)
from .speak_stream import SpeakParseResult, SpeakStreamParser
from .text_sanitize import new_assistant_text_stream
from .contract import ContractError, TaskContract, parse as parse_contract, synthesize as synthesize_contract
from .quality import TurnQualityCounters
from .learning import LearnedMemory, TurnLearningLedger
from . import phases, transcript
from .phases import DEFAULT_PHASE_BUDGETS, Phase, PhaseBudget, PhaseController
from .lifecycle import HookEvent, LifecycleBus
from .loop_settings import BudgetMeter
from .tools.public_names import public_name as _public_tool_name
from .reminders import VOLATILE_REMINDER_CHARS, ReminderQueue, render_reminders, system_reminder
from .retry import backoff_delay, is_retryable, retry_after_of, status_code_of
from .compaction import (
    COMPACT_RETAINED_USER_TOKENS,
    COMPACTION_HEADER,
    COMPACTION_HEADING,
    COMPACTION_INSTRUCTION,
    COMPACTION_SECTIONS,
    MICROCOMPACT_MARKER,
    RETAINED_USER_REQUESTS_HEADING,
    attach_retained_user_requests,
    build_compact_source_partitioned,
    compaction_message,
    compress_tool_output_head_tail,
    dedupe_stale_reads_in_messages,
    shrink_compaction_source_for_retry,
    strip_retained_user_requests_section,
)

CODE_COMPACTION_SECTIONS = COMPACTION_SECTIONS
CODE_COMPACTION_INSTRUCTION = COMPACTION_INSTRUCTION

from agentos.permissions.outcomes import PERMISSION_REFUSAL_OUTCOME_CODES

POLICY_REFUSAL_CODES = frozenset({
    "CODE_DEPLOY_CONFIRMATION_REQUIRED", "CODE_PUSH_CONFIRMATION_REQUIRED", "CODE_PERMISSION_DENIED",
    "CODE_PLAN_MODE_READONLY", "CODE_PLAN_APPROVAL_REQUIRED",
    "PHASE_TOOL_NOT_ALLOWED", "TOOL_NOT_ALLOWED",
    "STOPPED_BY_USER",
}) | PERMISSION_REFUSAL_OUTCOME_CODES

MAX_PARALLEL_TOOLS = 8
MAX_PARALLEL_SUBAGENT_TOOLS = max(8, int(os.environ.get("ORIN_MAX_CONCURRENT_SUBAGENTS", "16") or "16"))
_DELEGATION_TOOLS: frozenset[str] = frozenset(
    {"run_subagent", "ask_agent", "ask_agents", "check_subagent"}
)
AGED_TOOL_RESULT_CHARS = 1600
RECENT_UNAGED_TOOL_RESULTS = 8
MAX_STREAM_KEEPALIVE_STALL_SECONDS = 180.0
MICROCOMPACT_TOOL_RESULT_CHARS = 3_000
MICROCOMPACT_THRESHOLD = 0.65
MICROCOMPACT_KEEP_RECENT = 10
MICROCOMPACT_CLEAR_AT_LEAST_TOKENS = 20_000
MICROCOMPACT_NEVER_CLEARED: frozenset[str] = frozenset({"search_mcp_tools", "recall_earlier_results"})
CHARS_PER_TOKEN = 2.3
MICROCOMPACT_PRUNING_STAGES: tuple[int, ...] = (10, 3, 1, 0)
MICROCOMPACT_MIN_CHARS = 200
AUTOCOMPACT_OUTPUT_RESERVE_TOKENS = 20_000
AUTOCOMPACT_MARGIN_TOKENS = 13_000
AUTOCOMPACT_WINDOW_FRACTION = 0.90
AUTOCOMPACT_MAX_TOKENS = 400_000
COMPACTION_TRIGGERS = frozenset({"char_cap", "threshold", "pre85", "overflow", "manual", "cli", "auto"})

#
PREFIX_CACHING_PROVIDERS = frozenset({"anthropic"})
CONTEXT_COMPACTION_THRESHOLD = 0.82
CONTEXT_COMPACTION_KEEP_UNITS = 6
PLAN_MODE_REMINDER_EVERY = 5
TODO_REMINDER_EVERY = 8
STATUS_NUDGE_MIN_TOOL_ROUNDS = 5
STATUS_NUDGE_WINDOW_SECONDS = 180.0
STATUS_NUDGE_REMINDER = (
    "You have run several tool rounds without updating the user. "
    "Write one brief status line on your current phase and progress."
)
LAST_STEP_NOTICE = (
    "You are on the penultimate step of this turn's budget. "
    "Avoid starting new exploratory work; wrap up and prepare a clear final response."
)
PROMISE_NUDGE_REMINDER = (
    "Your previous reply promised a next action instead of executing it. "
    "Either invoke the needed tool right now or provide the concrete final answer directly."
)
MALFORMED_TOOL_CALL_RETRIES = 2
MALFORMED_TOOL_CALL_REMINDER = (
    "Your previous reply tried to call a tool, but the call block could not be read, so no tool ran: {reason}. "
    "Emit the call again, outside any code fence, in the exact format "
    '<orin_tool_call>{{"name": "<tool_name>", "arguments": {{...}}}}</orin_tool_call>, '
    "using only a tool that is available now and a valid JSON object for arguments. "
    "If no tool is needed, answer the user directly."
)
NATIVE_COMPLETION_CHECKLIST_REMINDER = (
    "Before concluding this native turn, verify your completion checklist: "
    "(1) all requested changes are actually written and verified, "
    "(2) no promised steps were left unexecuted, and "
    "(3) report exact files and test results concisely."
)
_PROMISE_PATTERNS = (
    "vou verificar",
    "vou checar",
    "vou analisar",
    "vou rodar",
    "vou executar",
    "vou inspecionar",
    "vou procurar",
    "deixe-me verificar",
    "deixa eu verificar",
    "aguarde enquanto",
    "i will check",
    "i'll check",
    "let me check",
    "let me inspect",
    "i will run",
    "i'll run",
    "i will verify",
    "i'll verify",
    "i'll look into",
)


def looks_like_unfulfilled_promise(text: str) -> bool:
    """Detect a short reply that promises future tool work instead of doing it (R-48)."""
    clean = " ".join(str(text or "").strip().split())
    if not clean or len(clean) > 600 or "```" in str(text or ""):
        return False
    lowered = clean.lower()
    return any(pat in lowered for pat in _PROMISE_PATTERNS)


def build_native_completion_checklist(action_count: int, writes_count: int = 0) -> str | None:
    """Return the native-runtime completion checklist reminder when work was performed (R-48)."""
    if action_count <= 0 and writes_count <= 0:
        return None
    return NATIVE_COMPLETION_CHECKLIST_REMINDER
PLAN_MODE_REMINDER = (
    "Plan mode is on: explore and read only, change nothing, and finish by presenting the plan with ExitPlanMode "
    "(exit_plan_mode) when it is ready."
)
BROWSER_TOOL_NAMES: frozenset[str] = frozenset()
from .tool_deferral import (
    ALWAYS_LOADED_CODE_TOOLS,
    GOAL_TOOL_NAMES,
    ORIN_PC_TOOL_NAMES,
    CODE_MODE_CORE_TOOLS,
    resolve_provider_tool_cap,
    select_tools_for_request,
    tool_search_enabled,
)

_PIN_UNSET = object()



def strip_analysis_block(text: str) -> str:
    """Strip internal <analysis>...</analysis> scratchpad blocks from a compaction summary."""
    if not text:
        return ""
    cleaned = re.sub(r"<analysis>[\s\S]*?</analysis>", "", text, flags=re.IGNORECASE)
    open_match = re.search(r"<analysis\b[^>]*>", cleaned, flags=re.IGNORECASE)
    if open_match is not None:
        after_open = cleaned[open_match.end() :]
        heading_match = re.search(
            r"(?:^|\n)(###\s+Primary Request and Intent\b|###\s+\S)",
            after_open,
            flags=re.IGNORECASE,
        )
        if heading_match is not None:
            heading_start = open_match.end() + heading_match.start(1)
            cleaned = (cleaned[: open_match.start()] + cleaned[heading_start:]).strip()
        else:
            return ""
    return cleaned.strip()

CLOSING_INSTRUCTION = (
    "You have reached this turn's action budget. Do not request any more tools. "
    "Answer now with what you already accomplished, state plainly what is still missing, "
    "and say what the next step would be."
)

MAX_VERIFY_REPAIR_ROUNDS = 3
MAX_STOP_CONTINUATIONS = 5
# Multi-agent turns wake once per finishing subagent or auto-backgrounded command;
# 12 was easily exhausted mid-turn in multi-phase runs, ending the turn while jobs were still running.
MAX_BACKGROUND_CONTINUATIONS = 100
MAX_OUTPUT_RECOVERIES = 3
MAX_ESCALATED_OUTPUT_TOKENS = 32_000
MAX_STREAM_RESUMES = 2
STREAM_RESUME_BACKOFF_SECONDS: tuple[float, ...] = (2.0, 5.0)
STREAM_RESUME_REMINDER = (
    "The previous model connection was interrupted before completion. "
    "Your partial output and all completed tool results above are already saved. "
    "Continue from where you stopped without repeating tool actions that were already applied."
)
CONTINUE_AFTER_OUTPUT_LIMIT = (
    "Your previous reply was cut off by the output length limit. Continue exactly where it stopped: "
    "do not repeat what you already wrote, do not apologize and do not summarize."
)
INTERRUPTED_TOOL_RESULT = "Interrupted by user: this tool call was not run."
SAME_BATCH_READ_MESSAGE = (
    "You read this file in the same batch; look at the read result before editing it. "
    "Wait for the read result, then edit in your next tool call. "
    "Do not re-read the file and do not write it through the shell."
)

VERIFY_REQUIRED_MESSAGE = (
    "[Sistema] Você alterou o workspace nesta tarefa e ainda não verificou o resultado. Antes de responder, "
    "confira o que mudou com as ferramentas desta etapa e conclua com `report_verification`."
)


def _repair_message(findings: str) -> str:
    detail = findings.strip() or "nenhum detalhe foi informado."
    return (
        f"[Sistema] A verificação não passou: {detail}\n"
        "Corrija o problema descrito e, quando terminar, a verificação roda de novo."
    )


def _elastic_execute_budget(contract: TaskContract, base: PhaseBudget) -> PhaseBudget:
    """Scale the EXECUTE budget with how much the contract actually asks for.

    ``base`` must be the fixed default, not a previously-adjusted budget: the
    result is recomputed from scratch whenever the contract changes (a
    rewrite can raise or lower its deliverable count), so basing it on
    anything but the true floor would compound on repeated calls.

    The default budget assumes an ordinary task; a contract with several
    declared deliverables is not one, and a fixed 20-iteration ceiling would
    force it into VERIFY (or past it) before the work is even done. The
    budget still exists to catch flailing, not to promise unlimited runway,
    hence the caps.
    """
    deliverables = len(contract.deliverables) or 1
    iterations = min(base.iterations + 3 * deliverables, 60)
    actions = min(base.actions + 8 * deliverables, 160)
    return PhaseBudget(iterations=iterations, actions=actions)


@dataclass(slots=True)
class _SpeakState:
    iteration_had_speak: bool = False
    pending_retraction: bool = False


@dataclass(frozen=True, slots=True)
class AgenticLimits:
    max_actions: int | None = 8
    max_iterations: int | None = 8
    deadline: timedelta = timedelta(seconds=120)
    max_provider_retries: int = 1
    max_provider_tokens: int | None = None
    max_cost: Decimal | None = None
    max_output_tokens: int | None = None
    max_context_tokens: int = 60_000
    context_window_tokens: int | None = None
    subagent_max_iterations: int | None = None
    subagent_max_actions: int | None = None
    max_turns: int | None = None
    max_budget_usd: Decimal | None = None
    safety_max_tool_rounds: int | None = None
    retry_base_delay_seconds: float = 0.0
    retry_max_delay_seconds: float = 32.0
    max_retry_after_seconds: float = 60.0

    def __post_init__(self) -> None:
        if (self.max_actions is not None and self.max_actions < 0) or (self.max_iterations is not None and self.max_iterations < 1) or self.max_provider_retries < 0 or self.deadline <= timedelta(0):
            raise ValueError("agentic limits are invalid")
        if (self.subagent_max_actions is not None and self.subagent_max_actions < 0) or (self.subagent_max_iterations is not None and self.subagent_max_iterations < 1):
            raise ValueError("agentic limits are invalid")
        if (self.max_output_tokens is not None and self.max_output_tokens < 1) or self.max_context_tokens < 1_000 or (self.context_window_tokens is not None and self.context_window_tokens < 1_000):
            raise ValueError("agentic limits are invalid")
        if (self.max_turns is not None and self.max_turns < 1) or (self.safety_max_tool_rounds is not None and self.safety_max_tool_rounds < 1):
            raise ValueError("agentic limits are invalid")
        if self.max_budget_usd is not None and self.max_budget_usd < 0:
            raise ValueError("agentic limits are invalid")
        if self.retry_base_delay_seconds < 0 or self.retry_max_delay_seconds < 0 or self.max_retry_after_seconds < 0:
            raise ValueError("agentic limits are invalid")


@dataclass(frozen=True, slots=True)
class AgenticRunResult:
    state: str
    iterations: int = 0
    actions: int = 0
    error_code: str | None = None
    budget_exhausted: bool = False
    queued_turn_count: int = 0
    verification: str | None = None
    end_reason: str | None = None
    message: str | None = None
    caveats: tuple[dict[str, object], ...] = ()


_LOGGER = logging.getLogger("agentos.agentic.runtime")
_EXIT_CODE_RE = re.compile(r"\bcode=(-?\d+)\b")


def infer_stream_end_reason(exc: BaseException) -> tuple[str, int | None]:
    """Return (end_reason, exit_code) for an interrupted provider stream."""
    raw_reason = getattr(exc, "end_reason", None)
    exit_code = getattr(exc, "exit_code", None)
    text = str(exc or "")
    if exit_code is None:
        match = _EXIT_CODE_RE.search(text)
        if match:
            try:
                exit_code = int(match.group(1))
            except ValueError:
                exit_code = None
    if isinstance(raw_reason, str) and raw_reason in {
        "idle_timeout",
        "stdout_eof",
        "error_result",
        "stream_error",
        "deadline",
        "cancelled",
    }:
        return raw_reason, exit_code
    lower = text.lower()
    if (
        (isinstance(exc, ProviderError) and exc.category is ProviderErrorCategory.TIMEOUT)
        or "sem saída por" in lower
        or "stalled without tokens" in lower
        or "idle timeout" in lower
    ):
        return "idle_timeout", exit_code
    if "turn_deadline_exceeded" in lower or "exceeded deadline" in lower:
        return "deadline", exit_code
    if "exited without result packet" in lower or "exited before initialization" in lower:
        return "stdout_eof", exit_code
    return "stream_error", exit_code


def format_stream_interrupted_message(
    end_reason: str | None,
    *,
    exit_code: int | None = None,
    idle_seconds: int = 180,
) -> str:
    """Human-readable pt-BR message explaining why the model stream stopped."""
    if end_reason == "idle_timeout":
        return (
            f"O modelo ficou sem responder por {idle_seconds} s e o processo foi encerrado. "
            "O trabalho feito até aqui está salvo."
        )
    if end_reason == "stdout_eof":
        if exit_code is not None:
            return (
                f"O processo do modelo terminou sem concluir a resposta (código {exit_code}). "
                "O trabalho feito até aqui está salvo."
            )
        return (
            "O processo do modelo terminou sem concluir a resposta. "
            "O trabalho feito até aqui está salvo."
        )
    if end_reason == "error_result":
        return (
            "O modelo encerrou a execução com erro antes de concluir a resposta. "
            "O trabalho feito até aqui está salvo."
        )
    if end_reason == "deadline":
        return (
            "O tempo limite do turno foi atingido antes da conclusão da resposta. "
            "O trabalho feito até aqui está salvo."
        )
    if end_reason == "cancelled":
        return "A execução foi cancelada antes de concluir a resposta."
    return (
        "A conexão com o modelo foi interrompida antes de concluir a resposta. "
        "O trabalho feito até aqui está salvo."
    )


def _exists_in_workspace(toolset: object, path: str) -> bool:
    try:
        return bool(toolset.workspace.resolve(path).is_file())  # type: ignore[attr-defined]
    except Exception:
        return False


def _accepts_call_id(invoke: Callable[..., object]) -> bool:
    """Whether a toolset's invoke takes ``call_id``; older adapters do not."""
    try:
        parameters = inspect.signature(invoke).parameters
    except (TypeError, ValueError):
        return False
    return "call_id" in parameters or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values())


@lru_cache(maxsize=256)
def _cached_callable_accepts_kwarg(fn: object, kwarg: str) -> bool:
    try:
        sig = inspect.signature(fn)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    return kwarg in sig.parameters or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
    )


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


def _emit_store_delta(store: Any, turn: dict[str, object], text: str, *, segment_id: str | None = None) -> None:
    if segment_id is not None and _callable_accepts_kwarg(store.delta, "segment_id"):
        store.delta(turn, text, segment_id=segment_id)
    else:
        store.delta(turn, text)


def _finish_store(
    store: Any,
    turn: dict[str, object],
    *,
    failed: bool = False,
    code: str | None = None,
    segments: Sequence[Mapping[str, object]] | None = None,
) -> None:
    kwargs: dict[str, object] = {}
    if failed:
        kwargs["failed"] = True
    if code is not None:
        kwargs["code"] = code
    if segments is not None and _callable_accepts_kwarg(store.finish, "segments"):
        kwargs["segments"] = list(segments)
    store.finish(turn, **kwargs)


class AgenticTurnRuntime:
    offered_tools: frozenset[str] | None = None
    withheld_tools: frozenset[str] = frozenset()
    provider_timeout_seconds: float | None = None

    def __init__(
        self,
        *,
        store: object,
        provider: object,
        actions: ActionLoop | None = None,
        limits: AgenticLimits | None = None,
        clock: Callable[[], datetime] | None = None,
        cancelled: Callable[[Mapping[str, object]], bool] | None = None,
        reconciliation_required: Callable[[Mapping[str, object]], bool] | None = None,
        toolset: object | None = None,
        system_prompt: str | None = None,
        volatile_prompt: str = "",
        tool_kinds: Mapping[str, str] | None = None,
        skill_prompt_tokens: int = 0,
        memory_prompt_tokens: int = 0,
        context_reporting: bool = False,
        hook_engine=None,
        phase_controller: PhaseController | None = None,
        model_calls_tools: bool = True,
        learning_sink: Callable[[tuple[LearnedMemory, ...]], None] | None = None,
        lifecycle: LifecycleBus | None = None,
        prompt_block_reason: str | None = None,
        on_close: Callable[[], None] | None = None,
        reminders: ReminderQueue | None = None,
        cost_estimator: Callable[[int | None, int | None], object] | None = None,
        sleep: Callable[[float], None] | None = None,
        fallback_models: tuple[str, ...] | list[str] = (),
        fallback_provider_factory: Callable[[str], object] | None = None,
        first_user_context: str = "",
        memory_user_context: str = "",
        autocompact: object = "auto",
        prompt_renderer: Callable[[], str] | None = None,
        compact_request: str | None = None,
        shell_command: str | None = None,
        pipeline_request: object | None = None,
        pipeline_host: object | None = None,
        effort: str | None = None,
        effort_supported: Callable[[str], bool] | None = None,
        model_switched: Callable[[str], None] | None = None,
        budget_meter: BudgetMeter | None = None,
        on_completed: Callable[[], None] | None = None,
        on_queued_input_claimed: Callable[..., None] | None = None,
        config_block_reason: str | None = None,
        provider_timeout_seconds: float | None = None,
        quota_sink: Callable[[str, Any], None] | None = None,
        quota_error_sink: Callable[..., None] | None = None,
        window_source: str | None = None,
        window_detail: str | None = None,
        window_rule_index: int | None = None,
        cli_model_arg: str | None = None,
        learned_window_tokens: int | None = None,
        context_observation_sink: Callable[..., None] | None = None,
        context_observation_invalidator: Callable[[str, str], bool] | None = None,
        on_reminder_ack: Callable[[str], Any] | None = None,
        control_watcher: Any | None = None,
        continue_on_unread: bool = True,
        on_verification: Callable[[bool], None] | None = None,
        verification_gate: object | None = None,
        effective_settings: object | None = None,
    ) -> None:
        self.store, self.provider = store, provider
        if provider_timeout_seconds is not None:
            self.provider_timeout_seconds = float(provider_timeout_seconds)
        self.compact_request = compact_request
        self.shell_command = shell_command
        self.pipeline_request, self.pipeline_host = pipeline_request, pipeline_host  # `/pipeline` turn (WS-C7)
        self.effort = effort
        self._effort_supported = effort_supported
        self._model_switched = model_switched
        self._on_completed = on_completed
        self.on_queued_input_claimed = on_queued_input_claimed
        self.quota_sink = quota_sink
        self.quota_error_sink = quota_error_sink
        self.window_source = window_source
        self.window_detail = window_detail
        self.window_rule_index = window_rule_index
        self.cli_model_arg = cli_model_arg
        self.learned_window_tokens = learned_window_tokens
        self.context_observation_sink = context_observation_sink
        self.context_observation_invalidator = context_observation_invalidator
        self.on_reminder_ack = on_reminder_ack
        self.control_watcher = control_watcher
        self.continue_on_unread = bool(continue_on_unread)
        self._on_verification = on_verification
        self._last_verification_passed: bool | None = None
        self._last_verification_payload: Mapping[str, object] | None = None
        self.verification_gate = verification_gate
        self.effective_settings = effective_settings
        self._verification_gate_state: object | None = None
        self.lifecycle = lifecycle
        self.prompt_block_reason = prompt_block_reason
        self.config_block_reason = config_block_reason
        self._on_close = on_close
        self.reminders = reminders if reminders is not None else ReminderQueue()
        self._cost_estimator = cost_estimator
        self._budget_meter = budget_meter
        self._summary_spent = Decimal("0")
        self._sleep = sleep or time.sleep
        self._fallback_models: list[str] = [str(model).strip() for model in fallback_models if str(model or "").strip()]
        self._fallback_provider_factory = fallback_provider_factory
        self.first_user_context = str(first_user_context or "")
        self.memory_user_context = str(memory_user_context or "")
        self.autocompact = autocompact
        self._prompt_renderer = prompt_renderer
        self._stop_hook_active = False
        self._stop_continuations = 0
        self._bg_continuations = 0
        self._started_mono = time.monotonic()
        self._last_visible_text_at: datetime | None = None
        self._silent_tool_rounds = 0
        self._progress_nudge_sent_in_streak = False
        self._last_status_nudge_at: datetime | None = None
        self._max_tokens_recoveries = 0
        self._stream_resumes_used = 0
        self._last_lifecycle_state: str | None = None
        self._tool_effects_lock = threading.Lock()
        self._in_flight_tool_effects: dict[str, str] = {}
        self._unknown_tool_effects: dict[str, str] = {}
        self._local_effect_seq = 0
        self._reminder_requests = 0
        self._output_cap: int | None = None
        self._queued_turn_count = 0
        self.hook_engine = hook_engine
        self.toolset = toolset
        self._names = getattr(toolset, "name_translator", None)
        self.actions = actions or ActionLoop(None, None)
        self.limits = limits or AgenticLimits()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.cancelled = cancelled or (lambda _turn: False)
        self.reconciliation_required = reconciliation_required or (lambda _turn: False)
        self.system_prompt = system_prompt
        self.volatile_prompt = volatile_prompt or ""
        self.tool_kinds = dict(tool_kinds or {})
        self.skill_prompt_tokens = max(0, int(skill_prompt_tokens))
        self.memory_prompt_tokens = max(0, int(memory_prompt_tokens))
        self.context_reporting = bool(context_reporting)
        self._compaction_count = 0
        self._last_compaction: dict[str, int] | None = None
        self._last_compaction_block: str | None = None
        self._closed = False
        self.counters = TurnQualityCounters()
        self.ledger = TurnLearningLedger()
        self._learning_sink = learning_sink
        self._learning_committed = False
        self._started_at: datetime | None = None
        self._quality_recorded = False
        self.contract: TaskContract | None = None
        self._rejected_contracts = 0
        self.phases = phase_controller
        self.phase_controller = phase_controller
        self.model_calls_tools = bool(model_calls_tools)
        self._phase_transition_note: str | None = None
        self._first_request_text = ""
        self._failed_signatures: dict[str, str] = {}
        self._consecutive_tool_failures: dict[str, int] = {}
        self._succeeded_reads: dict[str, tuple[str, int]] = {}
        self._writes = 0
        self._verified_at_change_events = 0
        self._verify_repair_rounds = 0
        self._pending_verification: Mapping[str, object] | None = None
        self._pinned_index: object = _PIN_UNSET
        self._toolset_state_lock = threading.RLock()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        closer = getattr(self.toolset, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass
        provider_closer = getattr(self.provider, "close", None)
        if callable(provider_closer):
            try:
                provider_closer()
            except Exception:
                pass
        if callable(self._on_close):
            try:
                self._on_close()
            except Exception:
                pass

    def _note_visible_text(self) -> None:
        self._last_visible_text_at = self.clock()
        self._silent_tool_rounds = 0
        self._progress_nudge_sent_in_streak = False

    def _note_tool_round(self) -> None:
        if self._last_visible_text_at is None:
            self._last_visible_text_at = self._started_at or self.clock()
        self._silent_tool_rounds += 1
        self._maybe_add_status_nudge()

    def _maybe_add_status_nudge(self) -> None:
        if (
            self.reminders is None
            or self._progress_nudge_sent_in_streak
            or self._silent_tool_rounds < STATUS_NUDGE_MIN_TOOL_ROUNDS
        ):
            return
        now = self.clock()
        anchor = self._last_visible_text_at or self._started_at or now
        if (now - anchor).total_seconds() < STATUS_NUDGE_WINDOW_SECONDS:
            return
        if (
            self._last_status_nudge_at is not None
            and (now - self._last_status_nudge_at).total_seconds() < STATUS_NUDGE_WINDOW_SECONDS
        ):
            return
        if self.reminders.add("status_nudge", STATUS_NUDGE_REMINDER, key="status_nudge"):
            self._last_status_nudge_at = now
            self._progress_nudge_sent_in_streak = True

    def _add_periodic_reminders(self) -> None:
        """Plan mode and an open todo list are restated every few model requests, as Claude Code does."""
        queue = self.reminders
        self._maybe_add_status_nudge()
        if queue is None or self.toolset is None:
            return
        self._reminder_requests += 1
        count = self._reminder_requests
        if getattr(self.toolset, "_plan_mode_active", False) and count % PLAN_MODE_REMINDER_EVERY == 1:
            queue.add("plan_mode", PLAN_MODE_REMINDER, key=f"plan_mode:{count}")
        todos = getattr(self.toolset, "_todos", None)
        if isinstance(todos, list) and count % TODO_REMINDER_EVERY == 0:
            open_items = [item for item in todos if isinstance(item, dict) and str(item.get("status") or "") != "completed"]
            if open_items:
                lines = "\n".join(f"- [{item.get('status')}] {str(item.get('content') or item.get('subject') or '')[:200]}" for item in open_items[:20])
                queue.add("todo", f"Your todo list still has open items; keep it current with TodoWrite:\n{lines}", key=f"todo:{count}")

    def _inject_reminders(self, messages: list[dict[str, object]]) -> None:
        """Pending reminders become one user message at the end of the history (append-only, cache-safe)."""
        self._add_periodic_reminders()
        try:
            pending = self.reminders.drain()
        except Exception:  # noqa: BLE001 - a reminder never breaks a turn
            return
        body = render_reminders(pending)
        if body:
            messages.append({"role": "user", "content": body, "_reminder": True})
            from .message_ack import ack_delivered_reminders

            ack_delivered_reminders(pending, getattr(self, "on_reminder_ack", None))

    def _label(self, internal: str) -> str:
        """A tool as the model knows it (Claude Code name when the translator is on)."""
        return _public_tool_name(internal) if self._names is not None else internal

    def _labels(self, *internals: str) -> str:
        return ", ".join(self._label(name) for name in internals)

    def _has_queued_inputs(self, turn: Mapping[str, object]) -> bool:
        checker = getattr(self.store, "has_queued_inputs", None)
        if callable(checker):
            try:
                return bool(checker(turn))
            except Exception:  # noqa: BLE001
                return False
        queued = getattr(self.store, "queued_inputs", None)
        if callable(queued):
            try:
                return bool(queued(str(turn.get("conversation_id") or ""), str(turn.get("user_id") or "")))
            except Exception:  # noqa: BLE001
                return False
        if isinstance(queued, (list, tuple)):
            return bool(queued)
        return False

    def _inject_queued_inputs(self, turn: dict[str, object], messages: list[dict[str, object]]) -> None:
        """Text and optional attachments queued while tools ran join the conversation now, through UserPromptSubmit."""
        from agentos.agentic.tools.orin.session_delivery import format_friend_injected_text
        from agentos.conversations.chat import _normalize_queue_attachments, format_queued_attachments_note

        claim = getattr(self.store, "claim_queued_inputs", None)
        if not callable(claim):
            return
        deferred_friend_ack = False
        try:
            try:
                items = list(claim(turn, notify_friend=False) or ())
                deferred_friend_ack = True
            except TypeError:
                items = list(claim(turn) or ())
        except Exception:  # noqa: BLE001 - the queue never breaks a turn
            return
        ws_root = turn.get("workspace_root_path") or getattr(
            getattr(self.toolset, "workspace", None), "root", None
        )
        provider_name = str(turn.get("provider") or "")
        model_name = str(turn.get("model_id") or "")
        claimed_texts: list[str] = []
        for item in items:
            text = str((item or {}).get("content") or "").strip()
            attachments = _normalize_queue_attachments((item or {}).get("attachments"))
            queue_id = str((item or {}).get("queue_id") or "")
            origin = str((item or {}).get("origin") or "user").strip().lower() or "user"
            origin_cid = (item or {}).get("origin_conversation_id") or None
            if not text and not attachments:
                continue
            hook_prompt = text or ", ".join(str(a["original_name"]) for a in attachments)
            decision = self._emit(HookEvent.USER_PROMPT_SUBMIT, prompt=hook_prompt)
            if decision is not None and (decision.blocked or decision.stop):
                reason = decision.reason or decision.stop_reason or "blocked by hook"
                if queue_id:
                    from agentos.orin_pc.capture import delete_queued_context

                    delete_queued_context(ws_root, queue_id)
                marker = getattr(self.store, "mark_queued_input_blocked", None)
                if callable(marker):
                    try:
                        try:
                            marker(queue_id, reason=reason)
                        except TypeError:
                            marker(queue_id)
                    except Exception:  # noqa: BLE001
                        pass
                self.store.delta(turn, f"\n\n⚠️ Mensagem da fila bloqueada por um hook: {reason}\n\n")
                continue
            extra = [entry for entry in (decision.additional_context if decision is not None else []) if entry]
            base_injected = format_friend_injected_text(text) if origin in {"friend", "pulse"} else text
            attachment_note = (
                format_queued_attachments_note(
                    attachments,
                    workspace_root=ws_root,
                    provider=provider_name,
                    model_id=model_name,
                )
                if attachments
                else ""
            )
            injected_text = f"{base_injected}{attachment_note}" if base_injected else attachment_note.lstrip()
            content = f"{injected_text}\n\n{system_reminder(chr(10).join(extra))}" if extra else injected_text
            messages.append({"role": "user", "content": content})
            self._queued_turn_count += 1
            step_payload: dict[str, object] = {"content": injected_text}
            life_kwargs: dict[str, object] = {"queued_text": text[:16000], "queue_id": queue_id}
            if attachments:
                step_payload["attachments"] = attachments
                life_kwargs["attachments"] = attachments
            if origin in {"friend", "pulse"}:
                step_payload["origin"] = origin
                if origin_cid:
                    step_payload["origin_conversation_id"] = origin_cid
                life_kwargs["origin"] = origin
                life_kwargs["origin_conversation_id"] = origin_cid
            self._record_step(turn, kind=transcript.STEP_QUEUED_INPUT, payload=step_payload)
            self._life(turn, "queued_input", **life_kwargs)
            if deferred_friend_ack and origin in {"friend", "pulse"}:
                confirm = getattr(self.store, "confirm_queued_input_injected", None)
                if callable(confirm):
                    try:
                        confirm(turn, item)
                    except Exception:  # noqa: BLE001
                        pass
            claimed_texts.append(content)
        if claimed_texts:
            self._notify_queued_input_claimed(claimed_texts)

    def _notify_queued_input_claimed(self, claimed: list[str]) -> None:
        if not claimed:
            return
        for target in (self, getattr(self, "toolset", None), getattr(self, "store", None)):
            hook = getattr(target, "on_queued_input_claimed", None) if target is not None else None
            if callable(hook):
                try:
                    hook(claimed)
                except TypeError:
                    try:
                        hook()
                    except Exception:  # noqa: BLE001
                        pass
                except Exception:  # noqa: BLE001
                    pass
                break

    def _check_external_changes(self, turn: dict[str, object]) -> None:
        """FileChanged for files the turn read that changed outside it; the model hears about it in a reminder."""
        detector = getattr(self.toolset, "detect_external_changes", None)
        if not callable(detector):
            return
        try:
            changes = list(detector())[:20]
        except Exception:  # noqa: BLE001
            return
        for relative, absolute, event in changes:
            self._emit(HookEvent.FILE_CHANGED, file_path=absolute, event=event)
            if event == "unlink":
                note = f"{relative} was deleted since you read it."
            else:
                note = f"{relative} changed on disk since you last read it (not through your file tools). Read it again before you edit it."
            self.reminders.add("file_changed", note, key=f"file_changed:{relative}:{event}")

    def _wait(self, turn: dict[str, object], seconds: float) -> bool:
        """Sleep in short slices so a cancel is noticed; False when the turn was cancelled meanwhile."""
        remaining = max(0.0, float(seconds))
        while remaining > 1e-9:
            if self.cancelled(turn):
                return False
            step = min(0.25, remaining)
            self._sleep(step)
            remaining -= step
        return not self.cancelled(turn)

    def _retry_wait(self, turn: dict[str, object], attempt: int, error: object | None) -> str:
        """"retry" after waiting, "cancelled", or "exhausted" when the server asks for longer than allowed."""
        retry_after = retry_after_of(error) if isinstance(error, BaseException) else None
        if retry_after is not None and retry_after > self.limits.max_retry_after_seconds:
            return "exhausted"
        base = self.limits.retry_base_delay_seconds
        if base <= 0:
            if retry_after is not None and retry_after > 0:
                return "retry" if self._wait(turn, retry_after) else "cancelled"
            return "retry"
        delay = backoff_delay(attempt, base=base, maximum=self.limits.retry_max_delay_seconds, retry_after=retry_after)
        return "retry" if self._wait(turn, delay) else "cancelled"

    def _recover_provider_failure(self, turn: dict[str, object], error: object | None, *, retries_used: int, deadline: datetime, code: str) -> str:
        """Retry with backoff, then the fallback chain, then give up: "retry", "fallback", "cancel" or "fail"."""
        retryable = not isinstance(error, BaseException) or is_retryable(error)
        if retryable and retries_used < self.limits.max_provider_retries and self.clock() < deadline:
            self._life(turn, "retrying", attempt=retries_used + 1)
            waited = self._retry_wait(turn, retries_used + 1, error)
            if waited == "cancelled":
                return "cancel"
            if waited == "retry":
                return "retry"
        model_missing = isinstance(error, BaseException) and status_code_of(error) == 404
        if (retryable or model_missing) and self._switch_to_fallback(turn, reason=code):
            return "fallback"
        return "fail"

    def _add_spending(self, amount: object) -> None:
        if self._budget_meter is not None:
            self._budget_meter.add(amount)

    def _spent_usd(self, local_total: Decimal) -> Decimal:
        """The turn's spending so far: the shared meter when there is one, else this runtime's own calls and summaries."""
        return self._budget_meter.total if self._budget_meter is not None else local_total + self._summary_spent

    def _charge_summary(self, reported: Decimal | None, input_tokens: int | None, output_tokens: int | None) -> None:
        """Bill one summarizer call: the provider's reported cost, else the estimate, as the main loop does."""
        cost = reported
        if cost is None and self._cost_estimator is not None and (input_tokens is not None or output_tokens is not None):
            try:
                cost = self._cost_estimator(input_tokens, output_tokens)
            except Exception:  # noqa: BLE001 - pricing never breaks a compaction
                cost = None
        if cost is None:
            return
        try:
            amount = Decimal(str(cost))
        except (ArithmeticError, ValueError):
            return
        if not amount.is_finite() or amount <= 0:
            return
        if self._budget_meter is not None:
            self._budget_meter.add(amount)
        else:
            self._summary_spent += amount

    def _emit_effort_adjusted(
        self,
        turn: dict[str, object],
        *,
        requested: str,
        applied: str | None,
        reason: str,
        model: str,
    ) -> None:
        recorder = getattr(self.store, "record", None)
        if not callable(recorder):
            return
        try:
            target = applied if applied is not None else "padrão"
            recorder(
                turn,
                AgentActivityEventType.EFFORT_ADJUSTED,
                f"Esforço ajustado de '{requested}' para '{target}' ({model})",
                {
                    "requested": requested,
                    "applied": applied,
                    "reason": reason,
                    "model": model,
                },
            )
        except Exception:  # noqa: BLE001 - adjustment notice never stops a turn
            pass

    def _model_accepts_effort(self, model: str) -> bool:
        if self._effort_supported is None:
            return True
        try:
            return bool(self._effort_supported(model))
        except Exception:  # noqa: BLE001 - a model that cannot be checked gets no reasoning control
            return False

    def _switch_to_fallback(self, turn: dict[str, object], *, reason: str) -> bool:
        """Move to the next fallback model of the same provider. A PreModelSwitch block keeps the current one."""
        factory = self._fallback_provider_factory
        if factory is None:
            return False
        while self._fallback_models:
            candidate = self._fallback_models.pop(0)
            current = str(turn.get("model_id") or "")
            if not candidate or candidate == current:
                continue
            try:
                provider = factory(candidate)
            except Exception:  # noqa: BLE001 - an unbuildable fallback is skipped, the next one is tried
                provider = None
            if provider is None:
                continue
            decision = self._emit(HookEvent.PRE_MODEL_SWITCH, from_model=current, to_model=candidate, reason="fallback", error_code=reason)
            if decision is not None and (decision.blocked or decision.stop or decision.permission_decision == "deny"):
                closer = getattr(provider, "close", None)
                if callable(closer):
                    try:
                        closer()
                    except Exception:  # noqa: BLE001
                        pass
                return False
            previous, self.provider = self.provider, provider
            closer = getattr(previous, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:  # noqa: BLE001
                    pass
            turn["model_id"] = candidate
            if self.effort:
                from .effort_levels import clamp as _clamp_effort, levels_for as _effort_levels_for

                provider_name = str(turn.get("provider") or "")
                if self._effort_supported is not None and not self._model_accepts_effort(candidate):
                    prev_effort = self.effort
                    self.effort = None
                    self._emit_effort_adjusted(
                        turn,
                        requested=prev_effort,
                        applied=None,
                        reason="unsupported_model",
                        model=candidate,
                    )
                else:
                    model_effort_info = _effort_levels_for(provider_name, candidate)
                    if (
                        self._effort_supported is not None
                        and not model_effort_info.levels
                        and model_effort_info.source == "unknown"
                    ):
                        # Caller explicitly confirmed effort support for a model outside static tables.
                        pass
                    else:
                        clamped, adj = _clamp_effort(
                            provider_name, candidate, self.effort, info=model_effort_info
                        )
                        self.effort = clamped
                        if adj is not None:
                            self._emit_effort_adjusted(
                                turn,
                                requested=adj.requested,
                                applied=adj.applied,
                                reason=adj.reason,
                                model=candidate,
                            )
            if self._model_switched is not None:
                try:
                    self._model_switched(candidate)
                except Exception:  # noqa: BLE001 - pricing never breaks a turn
                    pass
            self._life(turn, "model_switched", from_model=current, to_model=candidate, reason=reason)
            self._emit(HookEvent.POST_MODEL_SWITCH, from_model=current, to_model=candidate, reason="fallback", error_code=reason)
            return True
        return False

    def _recover_from_output_limit(
        self,
        turn: dict[str, object],
        effect_id: str | None,
        finish: object,
        text_parts: list[str],
        calls: Mapping[str, Mapping[str, str]],
        messages: list[dict[str, object]],
        request: Mapping[str, object],
        final_iteration: bool,
    ) -> bool:
        """A reply cut by max_tokens: a cut tool call is never run, a cut answer is continued. At most three times."""
        if final_iteration or finish is None or str(getattr(finish, "value", finish)).upper() != "LENGTH":
            return False
        if self._max_tokens_recoveries >= MAX_OUTPUT_RECOVERIES:
            return False
        text = "".join(text_parts)
        truncated_call = bool(calls) and any(not self._arguments_complete(call) for call in calls.values())
        if not truncated_call and (calls or not text.strip()):
            return False
        self._max_tokens_recoveries += 1
        self._effect_finished(turn, effect_id, state="APPLIED", private_result={"outcome": "max_tokens"})
        if text.strip():
            messages.append({"role": "assistant", "content": text})
        if truncated_call:
            raised = self._raise_output_cap(turn, request)
            cap_note = f" The output limit for this turn is now {raised} tokens." if raised else ""
            messages.append({"role": "user", "content": system_reminder(
                "Your last tool call was cut off by the output length limit before its arguments were complete, "
                f"so it was not run.{cap_note} Make the call again; if it carries a lot of content, split it into "
                "several smaller calls (write a long file in parts, or edit it in pieces)."
            )})
        else:
            messages.append({"role": "user", "content": system_reminder(CONTINUE_AFTER_OUTPUT_LIMIT)})
        return True

    @staticmethod
    def _arguments_complete(call: Mapping[str, str]) -> bool:
        try:
            return isinstance(json.loads(call.get("arguments") or "{}"), dict)
        except (TypeError, ValueError):
            return False

    def _raise_output_cap(self, turn: Mapping[str, object], request: Mapping[str, object]) -> int | None:
        """Double the reply cap (up to 32k) when the provider had one and the person set none."""
        if self.limits.max_output_tokens is not None:
            return None
        current = request.get("max_output_tokens")
        if current is None and str(turn.get("provider") or "").lower() == "anthropic":
            current = ANTHROPIC_REQUIRED_MAX_TOKENS
        if not isinstance(current, int) or isinstance(current, bool) or current <= 0:
            return None
        raised = min(MAX_ESCALATED_OUTPUT_TOKENS, current * 2)
        if raised <= current:
            return None
        self._output_cap = raised
        return raised

    def run(self, turn_id: str, *, turn: dict[str, object] | None = None) -> AgenticRunResult:
        resolved_turn = turn or self._load(turn_id)
        is_sub = bool(resolved_turn.get("is_subagent")) or (hasattr(self.store, "text") and hasattr(self.store, "agent_id"))
        conv_id = str(resolved_turn.get("conversation_id") or "") if not is_sub else ""
        if conv_id:
            from .background_agents import BACKGROUND_AGENTS

            BACKGROUND_AGENTS.begin_turn(conv_id)
        try:
            return self._run_with_queued_count(turn_id, turn=resolved_turn)
        finally:
            self._close_turn_browser_handoffs(
                resolved_turn,
                new_status="cancelled" if self.cancelled(resolved_turn) else "interrupted",
            )
            if conv_id:
                from .background_agents import BACKGROUND_AGENTS

                BACKGROUND_AGENTS.end_turn(conv_id)

    def _close_turn_browser_handoffs(
        self,
        turn: Mapping[str, object],
        *,
        new_status: str = "interrupted",
    ) -> int:
        """Mark any pending/taken handoff for ``turn`` as cancelled/interrupted on turn end (R3-B01)."""
        turn_id = str(turn.get("turn_id") or "").strip()
        if not turn_id:
            return 0
        conv_id = str(turn.get("conversation_id") or "").strip() or None
        hstore = getattr(self.toolset, "_browser_handoff_store", None)
        if hstore is None:
            eng = (
                getattr(getattr(self.toolset, "_chat_store", None), "engine", None)
                or getattr(getattr(self.toolset, "_chat_store", None), "_engine", None)
                or getattr(self.store, "engine", None)
                or getattr(self.store, "_engine", None)
            )
            if eng is not None:
                from agentos.browser.handoff_store import PostgresBrowserHandoffStore

                hstore = PostgresBrowserHandoffStore(eng)
        close_fn = getattr(hstore, "close_turn_handoffs", None)
        if callable(close_fn):
            try:
                return int(close_fn(turn_id=turn_id, conversation_id=conv_id, new_status=new_status) or 0)
            except Exception:
                return 0
        return 0

    def _run_with_queued_count(self, turn_id: str, *, turn: dict[str, object] | None = None) -> AgenticRunResult:
        try:
            result = self._run(turn_id, turn=turn)
        except BaseException:
            self._emit(HookEvent.STOP_FAILURE, error_code="RUNTIME_EXCEPTION")
            raise
        if self._queued_turn_count:
            result = replace(result, queued_turn_count=self._queued_turn_count)
        return result

    def _run(self, turn_id: str, *, turn: dict[str, object] | None = None) -> AgenticRunResult:
        turn = turn or self._load(turn_id)
        self._succeeded_reads: dict[str, tuple[str, int]] = {}
        self._writes = 0
        self._verified_at_change_events = 0
        self._verify_repair_rounds = 0
        self._pending_verification: Mapping[str, object] | None = None
        self._phase_transition_note: str | None = None
        self._started_at = self.clock()
        deadline = self._started_at + self.limits.deadline
        self._life(turn, "running")
        self._stop_hook_active = False
        self._stop_continuations = 0
        self._bg_continuations = 0
        self._started_mono = time.monotonic()
        self._last_visible_text_at: datetime | None = None
        self._silent_tool_rounds = 0
        self._progress_nudge_sent_in_streak = False
        self._last_status_nudge_at: datetime | None = None
        self._max_tokens_recoveries = 0
        self._output_cap = None
        self._queued_turn_count = 0
        if self.prompt_block_reason:
            self.store.delta(turn, f"⚠️ Mensagem bloqueada por um hook: {self.prompt_block_reason}")
            excluder = getattr(self.store, "exclude_from_context", None)
            if callable(excluder):
                excluder(turn)
            self._life(turn, "completed")
            self.store.finish(turn, code="HOOK_BLOCKED_PROMPT")
            self._settle_quality(turn, "completed")
            return AgenticRunResult("completed", 0, 0, "HOOK_BLOCKED_PROMPT")
        if self.config_block_reason:
            self.store.delta(
                turn,
                "⚠️ Uma mudança de configuração foi bloqueada por um hook, então esta mensagem não foi executada: "
                f"{self.config_block_reason}. Desfaça a mudança ou ajuste o hook e envie a mensagem de novo.",
            )
            self._life(turn, "completed")
            self.store.finish(turn, code="HOOK_BLOCKED_CONFIG")
            self._settle_quality(turn, "completed")
            return AgenticRunResult("completed", 0, 0, "HOOK_BLOCKED_CONFIG")
        if self.compact_request is not None:
            return self._run_manual_compaction(turn)
        if self.shell_command is not None:
            return self._run_shell_command(turn)
        if self.pipeline_request is not None:
            return self._run_pipeline(turn)
        messages = list(self.store.history_for_turn(turn))
        action_count = 0
        self._failed_signatures: dict[str, str] = {}
        self._consecutive_tool_failures: dict[str, int] = {}
        self._pinned_index = self._last_user_index(messages)
        pinned_message = messages[self._pinned_index] if self._pinned_index is not None else None
        self._first_request_text = str((pinned_message or {}).get("content") or "")[:2_000]
        provider_retries = 0
        reactive_compacted = False
        empty_response_retries = 0
        promise_nudge_retries = 0
        malformed_call_retries = 0
        total_tokens = 0
        total_cost = Decimal("0")
        model_turns = 0
        tool_rounds = 0
        emitted_text_in_turn = False
        last_emitted_text_ended_with_newline = True
        continuing_text = False
        is_live_or_friend = self._is_live_or_friend(turn)
        self._active_turn_live_or_friend = is_live_or_friend
        self._active_turn_live_voice = self._is_live_voice(turn)
        speak_state = _SpeakState()

        native = self._native_provider(turn)
        if native is not None:
            from .native_turn import NativeTurnRunner

            outcome = NativeTurnRunner(
                self,
                native,
                turn,
                turn_id=turn_id,
                messages=messages,
                deadline=deadline,
            ).run()
            if outcome is not None:
                return outcome

        _text_segment_index = 0
        _text_segment_has_content = False
        _thought_segment_index = 0
        _thought_segment_has_content = False
        _segments_by_id: dict[str, list[str]] = {}
        _segment_order: list[str] = []

        def _emit_text_seg(chunk: str) -> None:
            nonlocal _text_segment_has_content
            if not chunk:
                return
            msg_id = str(turn.get("assistant_message_id") or turn_id or "msg")
            seg_id = f"text:{msg_id}:{_text_segment_index}"
            _text_segment_has_content = True
            if seg_id not in _segments_by_id:
                _segments_by_id[seg_id] = []
                _segment_order.append(seg_id)
            _segments_by_id[seg_id].append(chunk)
            _emit_store_delta(self.store, turn, chunk, segment_id=seg_id)

        def _advance_segments() -> None:
            nonlocal _text_segment_index, _text_segment_has_content, _thought_segment_index, _thought_segment_has_content
            if _text_segment_has_content:
                _text_segment_index += 1
                _text_segment_has_content = False
            if _thought_segment_has_content:
                _thought_segment_index += 1
                _thought_segment_has_content = False

        def _finalized_segments() -> list[dict[str, object]] | None:
            out = [
                {"segment_id": sid, "kind": "text", "text": "".join(_segments_by_id[sid])}
                for sid in _segment_order
                if "".join(_segments_by_id.get(sid, ()))
            ]
            return out or None

        iterations = range(1, self.limits.max_iterations + 1) if self.limits.max_iterations is not None else count(1)
        for iteration in iterations:
            if iteration > 1:
                _advance_segments()
            self.counters.note_iteration()
            if self.cancelled(turn):
                return self._cancel(turn, iteration, action_count)
            if self.clock() >= deadline:
                return self._fail(turn, "TURN_DEADLINE_EXCEEDED", iteration, action_count)
            remaining_tokens = None if self.limits.max_provider_tokens is None else self.limits.max_provider_tokens - total_tokens
            if remaining_tokens is not None and remaining_tokens <= 0:
                return self._fail(turn, "PROVIDER_TOKEN_LIMIT", iteration, action_count)
            if self.limits.max_turns is not None and model_turns >= self.limits.max_turns:
                return self._fail(turn, "MAX_TURNS", iteration, action_count)
            if self.limits.max_budget_usd is not None and self._spent_usd(total_cost) >= self.limits.max_budget_usd:
                return self._fail(turn, "MAX_BUDGET_USD", iteration, action_count)
            final_iteration = (
                (self.limits.max_iterations is not None and iteration == self.limits.max_iterations)
                or (self.phases is not None and self.phases.is_final)
            )
            penultimate_iteration = (
                (self.limits.max_iterations is not None and self.limits.max_iterations >= 2 and iteration == self.limits.max_iterations - 1)
                or (
                    self.limits.safety_max_tool_rounds is not None
                    and self.limits.safety_max_tool_rounds >= 2
                    and tool_rounds == self.limits.safety_max_tool_rounds - 1
                )
            )
            if penultimate_iteration and self.reminders is not None:
                self.reminders.add("last_step_notice", LAST_STEP_NOTICE, key="last_step_notice")
            self._check_external_changes(turn)
            self._inject_reminders(messages)
            self._sync_recall_tool_for_markers(messages)
            tool_schemas = self._tool_schemas(turn)
            if self._names is not None:
                tool_schemas = self._names.schemas_out(tool_schemas)
            recall_before = bool(getattr(self, "_recall_earlier_results_needed", False))
            self._dedupe_stale_reads(messages)
            self._maybe_compact(messages, turn, tool_schemas)
            if not recall_before and bool(getattr(self, "_recall_earlier_results_needed", False)):
                tool_schemas = self._tool_schemas(turn)
                if self._names is not None:
                    tool_schemas = self._names.schemas_out(tool_schemas)
            if self.cancelled(turn):
                return self._cancel(turn, iteration, action_count)
            window = self._request_messages(messages)
            if self._names is not None:
                window = self._names.messages_out(window)
            if self.phases is not None:
                # callable when the request does not offer it.
                published = ", ".join(sorted(str(item.get("function", {}).get("name", "")) for item in tool_schemas)) or "nenhuma"
                phase_note = f"{phases.PHASE_INSTRUCTIONS[self.phases.current]}\nFerramentas disponíveis agora: {published}."
                window = [*window, {"role": "system", "content": phase_note}]
            if final_iteration:
                window = [*window, {"role": "system", "content": CLOSING_INSTRUCTION}]
            context = self._context_usage(messages, window, tool_schemas)
            if self.context_reporting:
                self._life(turn, "context_updated", **context)
            request = {
                "turn_id": turn_id, "conversation_id": str(turn.get("conversation_id") or ""),
                "provider": str(turn.get("provider", "")), "model": str(turn.get("model_id", "")),
                "messages": window, "tools": tool_schemas,
                "max_output_tokens": min([value for value in (self._output_cap or self.limits.max_output_tokens, remaining_tokens) if value is not None], default=None),
            }
            if self.effort:
                request["effort"] = self.effort
                request["on_effort_adjusted"] = lambda adj, mdl=None: self._emit_effort_adjusted(
                    turn,
                    requested=str(getattr(adj, "requested", "")),
                    applied=getattr(adj, "applied", None),
                    reason=str(getattr(adj, "reason", "")),
                    model=str(mdl or turn.get("model_id") or ""),
                )
            if final_iteration:
                request["tool_choice"] = "none"
            if str(turn.get("provider", "")).lower() == "anthropic":
                from agentos.provider_catalog.claude_code import is_claude_cli_bridge_url

                if is_claude_cli_bridge_url(getattr(self.provider, "base_url", None)):
                    request["cancel_check"] = lambda: self.cancelled(turn)
            provider_effect_id = self._effect_started(
                turn,
                kind="provider",
                invocation_ref=f"provider:{iteration}:{provider_retries + 1}",
                request_ref=f"conversation-turn:{turn_id}:provider:{iteration}",
            )
            # A failure while opening a stream is safe to retry because no
            # provider event has reached the runtime yet.  Keep this flag in
            # scope before calling ``stream``: some transports can raise while
            # constructing their iterator, before the loop below exists.
            provider_yielded = False
            try:
                events = self.provider.stream(request)
            except Exception as exc:
                self._report_quota_error(turn, exc)
                failure_detail = describe_provider_failure(
                    exc,
                    provider=str(turn.get("provider") or ""),
                    model=str(turn.get("model_id") or ""),
                )
                _LOGGER.warning(
                    "provider_stream_start_failed turn_id=%s provider=%s model=%s exc_type=%s status=%s detail=%s",
                    turn_id,
                    turn.get("provider"),
                    turn.get("model_id"),
                    type(exc).__name__,
                    status_code_of(exc),
                    failure_detail,
                )
                if (
                    self.model_calls_tools
                    and bool(request.get("tools"))
                    and is_tools_unsupported_error(exc)
                    and self.clock() < deadline
                ):
                    self._effect_finished(
                        turn, provider_effect_id, state="NOT_APPLIED", error_code="PROVIDER_TOOLS_UNSUPPORTED"
                    )
                    self.model_calls_tools = False
                    continue
                self._effect_finished(
                    turn, provider_effect_id, state="NOT_APPLIED", error_code="PROVIDER_STREAM_NOT_STARTED"
                )
                if not reactive_compacted and self._is_context_length_error(exc) and self.clock() < deadline:
                    reactive_compacted = True
                    if self._force_compact(messages, turn, tool_schemas):
                        continue
                recovery = self._recover_provider_failure(turn, exc, retries_used=provider_retries, deadline=deadline, code="PROVIDER_STREAM_FAILED")
                if recovery == "retry":
                    provider_retries += 1
                    continue
                if recovery == "fallback":
                    provider_retries = 0
                    continue
                if recovery == "cancel":
                    return self._cancel(turn, iteration, action_count)
                return self._fail(turn, "PROVIDER_STREAM_FAILED", iteration, action_count, detail=failure_detail)
            text_parts: list[str] = []
            thinking_parts: list[str] = []
            thinking_signature: str | None = None
            redacted_blocks: list[str] = []
            thinking_buffer: list[str] = []
            saw_thinking_kind = False
            last_thinking_flush = time.monotonic()
            tool_gen_last_emit: dict[str, float] = {}
            calls: dict[str, dict[str, str]] = {}
            input_tokens: int | None = None
            output_tokens: int | None = None
            reported_total_tokens: int | None = None
            call_cached_input_tokens = 0
            call_cache_in_input = True  # the Anthropic API reports the cache reads outside ``input_tokens``
            finish = None
            malformed_call_reason: str | None = None
            retryable_error = False
            rate_limited = False
            context_overflow_error = False
            last_stream_error: str | None = None
            call_cost_reported = False
            live_fallback_enabled = bool(turn.get("live_mode")) or (
                is_live_or_friend and turn.get("live_mode") is not False
            )
            speak_parser = (
                SpeakStreamParser(
                    live_voice_enabled=live_fallback_enabled and not speak_state.pending_retraction,
                    preserve_libra_tags=live_fallback_enabled,
                    fast_first_chunk=bool(turn.get("live_mode")),
                )
                if is_live_or_friend
                else None
            )
            speak_state.iteration_had_speak = False

            # A model that writes a tool call as text must not have it saved: same rule as native turns.
            text_filter = new_assistant_text_stream()

            def emit_speak_parse_result(parse_result: SpeakParseResult) -> str:
                return self._emit_speak_events(
                    turn,
                    speak_parser,
                    parse_result,
                    iteration=iteration,
                    state=speak_state,
                )

            def flush_thinking_buffer() -> None:
                nonlocal last_thinking_flush, _thought_segment_has_content
                if not thinking_buffer:
                    return
                delta_text = "".join(thinking_buffer)
                thinking_buffer.clear()
                last_thinking_flush = time.monotonic()
                main_fn = getattr(self.store, "main_agent_id", None)
                agent_id = str(main_fn(turn)) if callable(main_fn) else "main"
                thought_seg_id = f"thought:{turn_id}:{agent_id}:{_thought_segment_index}"
                _thought_segment_has_content = True
                self._life(turn, "thinking_delta", delta=delta_text, segment_id=thought_seg_id, iteration=iteration)

            last_empty_thinking_flush: float | None = None
            last_progress_at = self.clock()
            last_waiting_state: tuple[int, str | None] | None = None
            try:
                for raw_event in events:
                    if self.cancelled(turn):
                        self._effect_finished(turn, provider_effect_id, state="UNKNOWN", error_code="PROVIDER_CANCELLED_DURING_EFFECT")
                        return self._cancel(turn, iteration, action_count)
                    now_clock = self.clock()
                    if now_clock >= deadline:
                        self._effect_finished(turn, provider_effect_id, state="UNKNOWN", error_code="PROVIDER_DEADLINE_DURING_EFFECT")
                        return self._fail(turn, "TURN_DEADLINE_EXCEEDED", iteration, action_count)
                    event = self._coerce(raw_event)
                    if event.kind is StreamKind.WAITING:
                        last_progress_at = now_clock
                        pos = event.queue_position
                        wait_reason = event.wait_reason or ("limit" if event.queue_limit is not None else "memory")
                        if pos is not None and (pos, wait_reason) != last_waiting_state:
                            last_waiting_state = (pos, wait_reason)
                            self._life(
                                turn,
                                "provider_waiting",
                                position=pos,
                                limit=event.queue_limit,
                                reason=wait_reason,
                            )
                        continue
                    if event.kind is StreamKind.KEEPALIVE:
                        diff = now_clock - last_progress_at
                        elapsed_s = float(diff.total_seconds()) if hasattr(diff, "total_seconds") else float(diff)
                        if elapsed_s >= MAX_STREAM_KEEPALIVE_STALL_SECONDS:
                            raise ProviderError(
                                ProviderErrorCategory.TIMEOUT,
                                "PROVIDER_TIMEOUT",
                                "Provider stream stalled without tokens for over 180s",
                                Retryability.SAFE,
                            )
                        continue
                    provider_yielded = True
                    if event.kind in {StreamKind.TEXT, StreamKind.THINKING, StreamKind.TOOL_CALL, StreamKind.FINISH}:
                        last_progress_at = now_clock
                        stall_window = (
                            timedelta(seconds=float(self.provider_timeout_seconds))
                            if self.provider_timeout_seconds is not None and self.provider_timeout_seconds > 0
                            else self.limits.deadline
                        )
                        refreshed_deadline = now_clock + stall_window
                        if refreshed_deadline > deadline:
                            deadline = refreshed_deadline
                    if event.kind is StreamKind.THINKING:
                        saw_thinking_kind = True
                        if getattr(event, "signature", None):
                            thinking_signature = str(event.signature)
                        if getattr(event, "redacted_thinking", None):
                            redacted_blocks.append(str(event.redacted_thinking))
                        if event.thinking:
                            thinking_parts.append(event.thinking)
                            thinking_buffer.append(event.thinking)
                            buffered_chars = sum(len(part) for part in thinking_buffer)
                            if buffered_chars >= 60 or (time.monotonic() - last_thinking_flush) >= 0.12:
                                flush_thinking_buffer()
                        elif not getattr(event, "signature", None) and not getattr(event, "redacted_thinking", None):
                            now_empty = time.monotonic()
                            if last_empty_thinking_flush is None or (now_empty - last_empty_thinking_flush) >= 2.0:
                                last_empty_thinking_flush = now_empty
                                self._life(turn, "thinking_delta", delta="", iteration=iteration)
                        continue
                    if event.thinking and not saw_thinking_kind:
                        thinking_parts.append(event.thinking)
                        if self.toolset is not None:
                            thinking_buffer.append(event.thinking)
                            buffered_chars = sum(len(part) for part in thinking_buffer)
                            if buffered_chars >= 60 or (time.monotonic() - last_thinking_flush) >= 0.12:
                                flush_thinking_buffer()
                    if event.kind is StreamKind.TEXT and event.text:
                        flush_thinking_buffer()
                        chunk_text = text_filter.feed(event.text)
                        if speak_parser is not None and chunk_text:
                            chunk_text = emit_speak_parse_result(speak_parser.feed(chunk_text))
                        if chunk_text:
                            if (
                                not text_parts
                                and emitted_text_in_turn
                                and not last_emitted_text_ended_with_newline
                                and not chunk_text.startswith("\n")
                                and not continuing_text
                            ):
                                chunk_text = "\n\n" + chunk_text
                            text_parts.append(chunk_text)
                            continuing_text = False
                            _emit_text_seg(chunk_text)
                            if chunk_text.strip():
                                self._note_visible_text()
                            emitted_text_in_turn = True
                            last_emitted_text_ended_with_newline = chunk_text.endswith("\n")
                    elif event.kind is StreamKind.TOOL_CALL and event.tool_call_id:
                        flush_thinking_buffer()
                        if speak_parser is not None:
                            tail_text = emit_speak_parse_result(speak_parser.on_non_text_boundary("tool_call"))
                            if tail_text:
                                text_parts.append(tail_text)
                                _emit_text_seg(tail_text)
                                if tail_text.strip():
                                    self._note_visible_text()
                                emitted_text_in_turn = True
                                last_emitted_text_ended_with_newline = tail_text.endswith("\n")
                        call_id = (
                            f"iter{iteration}-{event.tool_call_id}"
                            if event.tool_call_id.startswith("tool-call:") and iteration > 1
                            else event.tool_call_id
                        )
                        incoming_name = event.tool_name or ""
                        if incoming_name and self._names is not None:
                            incoming_name = self._names.name_in(incoming_name)
                        key_for = getattr(self.toolset, "key_for", None)
                        if incoming_name and callable(key_for):
                            # Every spelling the model may use becomes the stable key the rest of the loop compares.
                            incoming_name = key_for(incoming_name)
                        current = calls.setdefault(call_id, {"id": call_id, "name": incoming_name, "arguments": ""})
                        if incoming_name:
                            current["name"] = incoming_name
                        current["arguments"] += event.arguments_delta or ""
                        if self.toolset is not None and current["name"]:
                            now_mono = time.monotonic()
                            if call_id not in tool_gen_last_emit or (now_mono - tool_gen_last_emit[call_id]) >= 1.5:
                                tool_gen_last_emit[call_id] = now_mono
                                self._life(
                                    turn,
                                    "generating_tool_call",
                                    tool_name=current["name"],
                                    call_id=call_id,
                                    bytes_received=len(current["arguments"]),
                                    iteration=iteration,
                                )
                    elif event.kind is StreamKind.USAGE:
                        total_cost += event.cost or Decimal("0")
                        self._add_spending(event.cost)
                        if event.cost:
                            call_cost_reported = True
                        if event.usage:
                            # Some streaming protocols send input usage at the
                            # start and output usage at the end. Keep the latest
                            # known value per field and persist one provider-call
                            # total instead of adding cumulative snapshots.
                            input_tokens = event.usage.input_tokens if event.usage.input_tokens is not None else input_tokens
                            output_tokens = event.usage.output_tokens if event.usage.output_tokens is not None else output_tokens
                            reported_total_tokens = event.usage.total_tokens if event.usage.total_tokens is not None else reported_total_tokens
                            if isinstance(event.usage.cached_input_tokens, int) and not isinstance(event.usage.cached_input_tokens, bool):
                                call_cached_input_tokens = max(0, event.usage.cached_input_tokens)
                                call_cache_in_input = bool(getattr(event.usage, "cache_in_input", True))
                            self.counters.note_usage(
                                input_tokens=event.usage.input_tokens,
                                output_tokens=event.usage.output_tokens,
                                cached_input_tokens=event.usage.cached_input_tokens,
                                cache_creation_input_tokens=getattr(event.usage, "cache_creation_input_tokens", None),
                            )
                    elif event.kind is StreamKind.FINISH:
                        flush_thinking_buffer()
                        finish = event.finish_reason
                        if event.error_code == MALFORMED_TEXT_TOOL_CALL:
                            malformed_call_reason = str(event.text or "").strip() or "invalid call block"
                    elif event.kind is StreamKind.RATE_LIMIT:
                        rate_limited = True
                    elif event.kind is StreamKind.ERROR and event.error:
                        err_desc = f"{getattr(event.error, 'code', '')} {getattr(event.error, 'message', '')}"
                        last_stream_error = describe_provider_failure(
                            event.error,
                            provider=str(turn.get("provider") or ""),
                            model=str(turn.get("model_id") or ""),
                        )
                        if self._is_context_length_error(err_desc):
                            context_overflow_error = True
                        retryable_error = event.error.retryability.value == "SAFE"
                flush_thinking_buffer()
                filter_tail = text_filter.finish()
                if speak_parser is not None and filter_tail:
                    filter_tail = emit_speak_parse_result(speak_parser.feed(filter_tail))
                if filter_tail:
                    text_parts.append(filter_tail)
                    _emit_text_seg(filter_tail)
                    if filter_tail.strip():
                        self._note_visible_text()
                    emitted_text_in_turn = True
                    last_emitted_text_ended_with_newline = filter_tail.endswith("\n")
                if speak_parser is not None:
                    allow_fallback = live_fallback_enabled and not calls and not speak_state.pending_retraction
                    fin_res = speak_parser.finish(live_voice_enabled=allow_fallback)
                    fin_tail = emit_speak_parse_result(fin_res)
                    if fin_tail:
                        text_parts.append(fin_tail)
                        _emit_text_seg(fin_tail)
                        if fin_tail.strip():
                            self._note_visible_text()
                        emitted_text_in_turn = True
                        last_emitted_text_ended_with_newline = fin_tail.endswith("\n")
            except Exception as exc:
                self._report_quota_error(turn, exc)
                failure_detail = describe_provider_failure(
                    exc,
                    provider=str(turn.get("provider") or ""),
                    model=str(turn.get("model_id") or ""),
                )
                _LOGGER.warning(
                    "provider_stream_failed turn_id=%s provider=%s model=%s yielded=%s exc_type=%s status=%s detail=%s",
                    turn_id,
                    turn.get("provider"),
                    turn.get("model_id"),
                    provider_yielded,
                    type(exc).__name__,
                    status_code_of(exc),
                    failure_detail,
                )
                if (
                    self.model_calls_tools
                    and bool(request.get("tools"))
                    and not provider_yielded
                    and is_tools_unsupported_error(exc)
                    and self.clock() < deadline
                ):
                    self._effect_finished(
                        turn,
                        provider_effect_id,
                        state="NOT_APPLIED",
                        error_code="PROVIDER_TOOLS_UNSUPPORTED",
                    )
                    self.model_calls_tools = False
                    continue
                if not reactive_compacted and not text_parts and not calls and self._is_context_length_error(exc) and self.clock() < deadline:
                    self._effect_finished(
                        turn, provider_effect_id,
                        state="NOT_APPLIED",
                        error_code="CONTEXT_LENGTH_EXCEEDED_COMPACTING",
                    )
                    reactive_compacted = True
                    if self._force_compact(messages, turn, tool_schemas):
                        continue
                is_keepalive_stall = (
                    not text_parts
                    and not calls
                    and (
                        (isinstance(exc, ProviderError) and exc.category is ProviderErrorCategory.TIMEOUT)
                        or type(exc).__name__ == "ProviderTransportError"
                    )
                )
                effective_yielded = provider_yielded and not is_keepalive_stall
                if effective_yielded:
                    end_reason, exit_code = infer_stream_end_reason(exc)
                    human_message = format_stream_interrupted_message(
                        end_reason, exit_code=exit_code
                    )
                    turn["end_reason"] = end_reason
                    turn["pause_message"] = human_message
                    is_sub = bool(turn.get("is_subagent")) or (
                        hasattr(self.store, "text") and hasattr(self.store, "agent_id")
                    )
                    max_resumes = 1 if is_sub else MAX_STREAM_RESUMES
                    can_auto_resume = (
                        not self._has_unresolved_tool_effects(turn)
                        and self._stream_resumes_used < max_resumes
                        and self.clock() < deadline
                        and not self.cancelled(turn)
                        and not final_iteration
                    )
                    if can_auto_resume:
                        self._stream_resumes_used += 1
                        attempt = self._stream_resumes_used
                        self._effect_finished(
                            turn,
                            provider_effect_id,
                            state="NOT_APPLIED",
                            error_code="PROVIDER_STREAM_INTERRUPTED",
                        )
                        self._emit_stream_resuming(
                            turn,
                            attempt=attempt,
                            max_attempts=max_resumes,
                            end_reason=end_reason,
                        )
                        delay = STREAM_RESUME_BACKOFF_SECONDS[
                            min(attempt - 1, len(STREAM_RESUME_BACKOFF_SECONDS) - 1)
                        ]
                        if not self._wait(turn, delay):
                            return self._cancel(turn, iteration, action_count)
                        partial_text = "".join(text_parts).strip()
                        if partial_text:
                            messages.append({"role": "assistant", "content": partial_text})
                        messages.append(
                            {
                                "role": "user",
                                "content": system_reminder(STREAM_RESUME_REMINDER),
                            }
                        )
                        continuing_text = True
                        self._life(turn, "running")
                        continue
                    self._effect_finished(
                        turn,
                        provider_effect_id,
                        state="UNKNOWN",
                        error_code="PROVIDER_STREAM_INTERRUPTED",
                    )
                    self._emit(
                        HookEvent.STOP_FAILURE,
                        error_code="PROVIDER_STREAM_INTERRUPTED",
                        end_reason=end_reason,
                        message=human_message,
                    )
                    self._settle_quality(
                        turn,
                        "reconciliation_required",
                        "PROVIDER_STREAM_INTERRUPTED",
                    )
                    self._life(
                        turn,
                        "reconciliation_required",
                        error_code="PROVIDER_STREAM_INTERRUPTED",
                        end_reason=end_reason,
                        message=human_message,
                    )
                    return AgenticRunResult(
                        "reconciliation_required",
                        iteration,
                        action_count,
                        "PROVIDER_STREAM_INTERRUPTED",
                        end_reason=end_reason,
                        message=human_message,
                    )
                self._effect_finished(
                    turn,
                    provider_effect_id,
                    state="NOT_APPLIED",
                    error_code="PROVIDER_STREAM_INTERRUPTED",
                )
                recovery = self._recover_provider_failure(turn, exc, retries_used=provider_retries, deadline=deadline, code="PROVIDER_STREAM_FAILED")
                if recovery == "retry":
                    provider_retries += 1
                    continue
                if recovery == "fallback":
                    provider_retries = 0
                    continue
                if recovery == "cancel":
                    return self._cancel(turn, iteration, action_count)
                return self._fail(turn, "PROVIDER_STREAM_FAILED", iteration, action_count, detail=failure_detail)
            # One provider call is over; fold its usage into the turn total
            # before the next call starts reporting its own.
            self.counters.settle_provider_call()
            model_turns += 1
            provider_total_tokens = reported_total_tokens
            if provider_total_tokens is None and input_tokens is not None and output_tokens is not None:
                provider_total_tokens = input_tokens + output_tokens
            usage_is_plausible = input_tokens is None or input_tokens <= self._maximum_plausible_input_tokens(request)
            if usage_is_plausible:
                total_tokens += provider_total_tokens or 0
                reporter = getattr(self.store, "record_usage", None)
                if callable(reporter) and any(value is not None for value in (input_tokens, output_tokens, provider_total_tokens)):
                    # ``cached_input_tokens`` of the usage row is the part of ``input_tokens`` served from the cache (what
                    # /goal subtracts): recorded only when the provider counted it inside the input.
                    cache_kwargs = (
                        {"cached_input_tokens": call_cached_input_tokens} if call_cached_input_tokens and call_cache_in_input else {}
                    )
                    reporter(
                        turn, input_tokens=input_tokens, output_tokens=output_tokens, total_tokens=provider_total_tokens,
                        **cache_kwargs,
                    )
                if not call_cost_reported and self._cost_estimator is not None and (input_tokens is not None or output_tokens is not None):
                    try:
                        estimated = self._cost_estimator(input_tokens, output_tokens)
                        if estimated is not None:
                            total_cost += Decimal(str(estimated))
                            self._add_spending(estimated)
                    except Exception:  # noqa: BLE001 - pricing never breaks a turn
                        pass
            if self.limits.max_provider_tokens is not None and total_tokens > self.limits.max_provider_tokens:
                self._effect_finished(turn, provider_effect_id, state="APPLIED", error_code="PROVIDER_TOKEN_LIMIT")
                return self._fail(turn, "PROVIDER_TOKEN_LIMIT", iteration, action_count)
            if self.limits.max_cost is not None and total_cost > self.limits.max_cost:
                self._effect_finished(turn, provider_effect_id, state="APPLIED", error_code="PROVIDER_COST_LIMIT")
                return self._fail(turn, "PROVIDER_COST_LIMIT", iteration, action_count)
            if context_overflow_error and not text_parts and not calls and not reactive_compacted and self.clock() < deadline:
                self._effect_finished(turn, provider_effect_id, state="NOT_APPLIED", error_code="CONTEXT_LENGTH_EXCEEDED_COMPACTING")
                reactive_compacted = True
                if self._force_compact(messages, turn, tool_schemas):
                    continue
            if (retryable_error or rate_limited) and not text_parts and not calls:
                can_retry = provider_retries < self.limits.max_provider_retries and self.clock() < deadline
                self._effect_finished(
                    turn, provider_effect_id, state="NOT_APPLIED",
                    error_code="PROVIDER_RETRY" if can_retry else "PROVIDER_RETRY_EXHAUSTED",
                )
                recovery = self._recover_provider_failure(turn, None, retries_used=provider_retries, deadline=deadline, code="PROVIDER_RETRY_EXHAUSTED")
                if recovery == "retry":
                    provider_retries += 1
                    continue
                if recovery == "fallback":
                    provider_retries = 0
                    continue
                if recovery == "cancel":
                    return self._cancel(turn, iteration, action_count)
                return self._fail(turn, "PROVIDER_RETRY_EXHAUSTED", iteration, action_count, detail=last_stream_error)
            if self._recover_from_output_limit(turn, provider_effect_id, finish, text_parts, calls, messages, request, final_iteration):
                continuing_text = not calls
                self._life(turn, "running")
                continue
            if (calls or (finish is not None and finish.value == "TOOL_CALLS")) and not final_iteration:
                self._effect_finished(
                    turn, provider_effect_id, state="APPLIED",
                    result_ref=f"conversation-turn:{turn_id}:provider:{iteration}",
                    private_result={"outcome": "tool_calls"},
                )
                self._life(turn, "waiting_tool", count=len(calls))
                if self.toolset is not None:
                    if self.limits.max_actions is not None and action_count + len(calls) > self.limits.max_actions:
                        return self._fail(turn, "ACTION_LIMIT", iteration, action_count)
                    results = self._run_toolset(turn, list(calls.values()))
                    if finish is not None and str(getattr(finish, "value", finish)).lower() == "length":
                        for result in results:
                            if str(result.get("status")) == "failed" and "truncated at max_tokens" not in str(result.get("content") or ""):
                                result["content"] = (
                                    f"{result.get('content') or ''} "
                                    "Hint: Ensure 'path' is provided first; if you are writing a large file, "
                                    "your output may have been truncated at max_tokens — write smaller modular "
                                    f"files or use {self._label('edit_file')} in chunks."
                                ).strip()
                    action_count += len(results)
                    self._advance_phase(turn, results)
                    tool_rounds += 1
                    if not "".join(text_parts).strip():
                        self._note_tool_round()
                else:
                    try:
                        for _ in calls.values():
                            self._life(turn, "tool_started")
                        batch = self.actions.execute(list(calls.values()), turn, action_count=action_count, max_actions=self.limits.max_actions)
                    except MalformedToolCall:
                        self._life(turn, "tool_failed", code="MALFORMED_OR_DUPLICATE_TOOL_CALL")
                        return self._fail(turn, "MALFORMED_OR_DUPLICATE_TOOL_CALL", iteration, action_count)
                    action_count = batch.count
                    results = list(batch.results)
                    for call, result in zip(calls.values(), results):
                        try:
                            arguments = json.loads(call.get("arguments") or "{}")
                        except (TypeError, json.JSONDecodeError):
                            arguments = {}
                        if not isinstance(arguments, Mapping):
                            arguments = {}
                        name = str(call.get("name") or "tool")
                        status = str(result.get("status") or "failed")
                        self._life(
                            turn, "tool_finished", tool_name=name, invocation_id=str(call.get("id") or ""),
                            status=status, summary=str(result.get("summary") or f"{name} {status}"),
                            error_code=result.get("error_code"), result_ref=result.get("result_ref"),
                            tool_arguments=dict(arguments),
                        )
                messages.append(self._assistant_tool_message(
                    turn, text_parts, calls, thinking_parts,
                    thinking_signature=thinking_signature, redacted_thinking=redacted_blocks,
                ))
                # Record the trajectory so the *next* turn of this conversation
                # starts knowing what this one already read and wrote, instead
                # of rediscovering it.
                self._record_step(
                    turn, kind=transcript.STEP_ASSISTANT_TOOL_CALL,
                    payload=transcript.assistant_tool_call_payload("".join(text_parts), calls.values()),
                )
                for result in results:
                    self._record_step(
                        turn, kind=transcript.STEP_TOOL_RESULT,
                        payload=transcript.tool_result_payload(
                            call_id=str(result.get("id") or ""), name=str(result.get("name") or ""),
                            status=str(result.get("status") or ""), content=str(result.get("content") or ""),
                        ),
                        tool_name=str(result.get("name") or ""), tool_call_id=str(result.get("id") or ""),
                    )
                    messages.extend(self._tool_result_messages(turn, result))
                if is_live_or_friend and speak_state.iteration_had_speak:
                    if any(
                        str(res.get("status") or "").lower() == "failed"
                        and self._is_mutating_tool_name(str(res.get("name") or ""))
                        for res in results
                    ):
                        speak_state.pending_retraction = True
                if self.cancelled(turn):
                    return self._cancel(turn, iteration, action_count)
                stop_reason = getattr(self.toolset, "stop_requested", None)
                if stop_reason:
                    _emit_text_seg(f"\n\n⏹ Interrompido por hook: {stop_reason}")
                    self._life(turn, "completed")
                    _finish_store(self.store, turn, code="HOOK_STOPPED", segments=_finalized_segments())
                    self._settle_quality(turn, "completed")
                    return AgenticRunResult("completed", iteration, action_count, "HOOK_STOPPED")
                if max(self._consecutive_tool_failures.values(), default=0) >= 3:
                    return self._fail(turn, "REPEATED_TOOL_FAILURE", iteration, action_count)
                if self._phase_transition_note:
                    # Appended after every tool result this iteration produced,
                    # so it reads as a reaction to what the model just saw
                    # rather than preceding (and appearing to predict) it.
                    messages.append({"role": "user", "content": self._phase_transition_note})
                    self._phase_transition_note = None
                # Shrinking an already-sent result rewrites the prefix, which
                # is exactly what a prompt cache cannot survive. Where the
                # provider has a cache, this is deferred to compaction, whose
                # rewrite is unavoidable anyway; where it has none, shrinking
                # every iteration is still the cheapest thing to do -- once the window is
                # near full: below that, shrinking only made the model re-read what it had.
                if not self._prefix_caching(turn) and self._over_context_trigger(messages, tool_schemas):
                    self._age_tool_results(messages, keep_recent=max(RECENT_UNAGED_TOOL_RESULTS, len(results)))
                    self._release_read_stubs(messages)
                # ``ask_user`` deliberately ends this provider run.  A worker
                # must never stay blocked while a person considers a form, and
                # the next authenticated chat message starts the follow-up turn.
                if any(bool(result.get("wait_for_user")) for result in results):
                    self._life(turn, "waiting_user")
                    self._emit(HookEvent.STOP, stop_hook_active=False, stop_reason="waiting_user", last_assistant_message="".join(text_parts)[:4000])
                    _finish_store(self.store, turn, code="WAITING_USER", segments=_finalized_segments())
                    self._settle_quality(turn, "waiting_user")
                    return AgenticRunResult("waiting_user", iteration, action_count)
                if self.reconciliation_required(turn):
                    self._emit(HookEvent.STOP_FAILURE, error_code="EFFECT_RECONCILIATION_REQUIRED")
                    self._settle_quality(turn, "reconciliation_required", "EFFECT_RECONCILIATION_REQUIRED")
                    return AgenticRunResult("reconciliation_required", iteration, action_count, "EFFECT_RECONCILIATION_REQUIRED")
                if self.limits.safety_max_tool_rounds is not None and tool_rounds >= self.limits.safety_max_tool_rounds:
                    return self._pause_for_safety(turn, iteration, action_count)
                self._inject_queued_inputs(turn, messages)
                self._life(turn, "running")
                continue
            has_text = bool("".join(text_parts).strip())
            is_subagent = hasattr(self.store, "text") and hasattr(self.store, "agent_id")
            if (
                malformed_call_reason
                and not final_iteration
                and malformed_call_retries < MALFORMED_TOOL_CALL_RETRIES
            ):
                # A text-protocol call block that could not be read used to vanish, ending the turn empty.
                # Tell the model what was wrong so it can issue the call again.
                malformed_call_retries += 1
                self._effect_finished(
                    turn, provider_effect_id, state="APPLIED",
                    private_result={"outcome": "malformed_tool_call"},
                )
                if has_text:
                    messages.append({"role": "assistant", "content": "".join(text_parts)})
                messages.append({
                    "role": "user",
                    "content": system_reminder(MALFORMED_TOOL_CALL_REMINDER.format(reason=malformed_call_reason[:400])),
                    "_reminder": True,
                })
                self._life(turn, "running")
                continue
            if not has_text and (not is_subagent or bool(thinking_parts) or (action_count > 0 and empty_response_retries < 2)):
                empty_response_retries += 1
                self._effect_finished(turn, provider_effect_id, state="APPLIED", private_result={"outcome": "empty"})
                if not final_iteration:
                    if thinking_parts and str(turn.get("provider", "")).lower() == "ollama":
                        messages.append({"role": "assistant", "content": "", "thinking": "".join(thinking_parts)})
                    messages.append({
                        "role": "user",
                        "content": (
                            "[Sistema] Sua resposta anterior veio sem texto e sem chamadas de ferramentas. "
                            f"Use as ferramentas disponíveis (como {self._labels('list_files', 'read_file', 'write_file', 'edit_file', 'run_command', 'verify_project')}) "
                            "para executar a tarefa ou responda diretamente ao usuário."
                        ),
                    })
                    self._life(turn, "running")
                continue
            if (
                has_text
                and not is_subagent
                and not final_iteration
                and promise_nudge_retries < 1
                and looks_like_unfulfilled_promise("".join(text_parts))
            ):
                promise_nudge_retries += 1
                self._effect_finished(turn, provider_effect_id, state="APPLIED", private_result={"outcome": "promise_nudge"})
                messages.append({"role": "assistant", "content": "".join(text_parts)})
                messages.append({"role": "user", "content": system_reminder(PROMISE_NUDGE_REMINDER), "_reminder": True})
                self._life(turn, "running")
                continue
            if (finish is not None or has_text) and not (final_iteration and not has_text):
                gate_action = self._get_verification_gate().evaluate_turn_end(
                    turn, self, allow_continuation=not final_iteration,
                )
                if gate_action.action == "continue" and gate_action.system_message:
                    self._effect_finished(
                        turn, provider_effect_id, state="APPLIED",
                        result_ref=f"conversation-turn:{turn_id}:verify-gate:{iteration}",
                        private_result={"outcome": gate_action.reason or "verification_findings"},
                    )
                    if has_text:
                        messages.append({"role": "assistant", "content": "".join(text_parts)})
                    messages.append({"role": "user", "content": gate_action.system_message})
                    self._life(turn, "running")
                    continue
                if gate_action.action == "self_verify":
                    # Legacy self-verify gate (A-RF8): active only when orchestration.selfVerify.enabled=True
                    # and independent verification did not run for this turn.
                    self._effect_finished(
                        turn, provider_effect_id, state="APPLIED",
                        result_ref=f"conversation-turn:{turn_id}:verify-gate:{iteration}",
                        private_result={"outcome": "verification_required"},
                    )
                    if self.phases is not None:
                        previous_phase = self.phases.current
                        self.phases.force_verify()
                        self._life(turn, "phase_changed", phase=str(self.phases.current), previous_phase=str(previous_phase))
                    if has_text:
                        messages.append({"role": "assistant", "content": "".join(text_parts)})
                    messages.append({"role": "user", "content": VERIFY_REQUIRED_MESSAGE})
                    self._life(turn, "running")
                    continue
                stop_decision = self._emit(
                    HookEvent.STOP, stop_hook_active=self._stop_hook_active, stop_reason="completed",
                    last_assistant_message="".join(text_parts)[:4000],
                )
                if stop_decision is not None and stop_decision.blocked and not stop_decision.stop and self._stop_continuations < MAX_STOP_CONTINUATIONS:
                    # A Stop hook refused the answer: the model gets its reason and the turn goes on.
                    self._effect_finished(
                        turn, provider_effect_id, state="APPLIED",
                        result_ref=f"conversation-turn:{turn_id}:stop-hook:{iteration}",
                        private_result={"outcome": "stop_hook_blocked"},
                    )
                    self._stop_continuations += 1
                    self._stop_hook_active = True
                    if has_text:
                        messages.append({"role": "assistant", "content": "".join(text_parts)})
                    messages.append({"role": "user", "content": f"[Hook Stop] {stop_decision.reason or 'continue working'}"})
                    self._life(turn, "running")
                    continue
                from .background_wait import (
                    background_wait_timeout,
                    has_pending_awaited_processes,
                    has_pending_background_work,
                    should_wake_for_queued_turn,
                    take_background_notifications,
                    wait_for_background_work,
                    waiting_labels,
                )

                conv_id = str(turn.get("conversation_id") or "")
                since_mono = getattr(self, "_started_mono", None)
                main_turn = bool(not is_subagent and not bool(turn.get("is_subagent")) and conv_id)
                pending_background = bool(
                    main_turn
                    and not final_iteration
                    and has_pending_background_work(conv_id, self.toolset, since_monotonic=since_mono)
                )
                if main_turn:
                    from .background_agents import BACKGROUND_AGENTS
                    from .background_watchdog import get_subagent_mode
                    from .person_request import stops_for_person

                    needs_person = stops_for_person(turn, "".join(text_parts))
                    BACKGROUND_AGENTS.hold_for_person(conv_id, held=needs_person)
                    if needs_person:
                        # The question stays last on the screen; what is still running reports on the next turn.
                        pending_background = False
                    elif BACKGROUND_AGENTS.consume_release_to_background(conv_id):
                        pending_background = False
                    elif (
                        pending_background
                        and get_subagent_mode(conv_id, engine=getattr(self.store, "_engine", None)) == "background"
                        and not has_pending_awaited_processes(self.toolset)
                        and bool(BACKGROUND_AGENTS.running(conv_id))
                    ):
                        # VS Code-style background mode: release turn cleanly while subagents run.
                        pending_background = False
                if pending_background and self._bg_continuations < MAX_BACKGROUND_CONTINUATIONS:
                    from .background_agents import BACKGROUND_AGENTS

                    self._bg_continuations += 1
                    self._life(
                        turn,
                        "waiting_subagents",
                        agents=waiting_labels(conv_id, self.toolset),
                    )
                    rem_sec = max(0.1, (deadline - self.clock()).total_seconds())
                    wait_sec = background_wait_timeout(
                        conv_id,
                        self.toolset,
                        remaining_deadline_seconds=rem_sec,
                    )
                    wait_for_background_work(
                        conv_id,
                        self.toolset,
                        timeout=wait_sec,
                        cancelled=lambda: self.cancelled(turn),
                        extra_wake=lambda _conv_id=conv_id, _bg=BACKGROUND_AGENTS: (
                            self._has_queued_inputs(turn)
                            or should_wake_for_queued_turn(_conv_id, self.store, turn)
                            or _bg.is_release_requested(_conv_id)
                        ),
                    )
                    if self.cancelled(turn):
                        return self._cancel(turn, iteration, action_count)
                    if BACKGROUND_AGENTS.consume_release_to_background(conv_id):
                        BACKGROUND_AGENTS.hold_for_person(conv_id, held=False)
                    else:
                        notif_text = take_background_notifications(conv_id, self.toolset, since_monotonic=since_mono)
                        if notif_text or self._has_queued_inputs(turn):
                            self._effect_finished(
                                turn, provider_effect_id, state="APPLIED",
                                result_ref=f"conversation-turn:{turn_id}:bg-subagent:{iteration}",
                                private_result={"outcome": "background_subagent_continuation"},
                            )
                            if has_text:
                                messages.append({"role": "assistant", "content": "".join(text_parts)})
                            if notif_text:
                                messages.append({"role": "user", "content": notif_text})
                            self._inject_queued_inputs(turn, messages)
                            self._life(turn, "running")
                            continue
                elif pending_background:
                    _LOGGER.warning(
                        "turn %s reached MAX_BACKGROUND_CONTINUATIONS=%d with pending background work: %s",
                        turn_id,
                        MAX_BACKGROUND_CONTINUATIONS,
                        waiting_labels(conv_id, self.toolset),
                    )
                self._effect_finished(
                    turn, provider_effect_id, state="APPLIED",
                    result_ref=f"conversation-message:{turn['assistant_message_id']}",
                    private_result={"outcome": "final"},
                )
                self._emit_optimistic_lie_retraction(turn, speak_state)
                verification = self._code_verification(turn)
                gate_rejected_or_caveats = (
                    gate_action.action == "complete_with_caveats"
                    or (gate_action.outcome is not None and gate_action.outcome.verdict != "pass")
                )
                if verification is not None:
                    self._life(turn, "code_verification", status=verification)
                    if (
                        verification == "verified"
                        and not gate_rejected_or_caveats
                        and gate_action.outcome is None
                        and callable(self._on_verification)
                    ):
                        self._last_verification_passed = True
                        try:
                            self._on_verification(True)
                        except Exception:  # noqa: BLE001 - memory promotion hook never breaks a turn
                            pass
                if gate_action.action == "complete_with_caveats":
                    from .verification_gate import format_caveats_summary

                    caveats_payload = tuple(item.to_dict() for item in gate_action.open_findings)
                    caveat_summary = format_caveats_summary(gate_action.open_findings)
                    self._life(
                        turn, "completed_with_caveats",
                        summary=caveat_summary, open_findings=list(caveats_payload),
                    )
                    _finish_store(self.store, turn, code="COMPLETED_WITH_CAVEATS", segments=_finalized_segments())
                    self._settle_quality(turn, "completed_with_caveats")
                    return AgenticRunResult(
                        "completed_with_caveats", iteration, action_count,
                        budget_exhausted=final_iteration and (iteration > 1 or bool(calls)),
                        verification="completed_with_caveats",
                        message=caveat_summary,
                        caveats=caveats_payload,
                    )
                self._life(turn, "completed")
                _finish_store(self.store, turn, segments=_finalized_segments())
                self._settle_quality(turn, "completed")
                return AgenticRunResult("completed", iteration, action_count, budget_exhausted=final_iteration and (iteration > 1 or bool(calls)), verification=verification)
            self._effect_finished(turn, provider_effect_id, state="APPLIED", private_result={"outcome": "empty"})
        # Reaching this point means the loop ended without any provider answer
        # that carried text; a turn that produced text has already returned
        # "completed" above. This also covers a final iteration where the
        # provider ignored tool_choice="none" and returned only tool calls: the
        # model's requested tools are discarded rather than silently reported
        # as a completed turn.
        return self._fail(turn, "ITERATION_LIMIT", self.limits.max_iterations or 0, action_count)

    def _native_provider(self, turn: Mapping[str, object]) -> object | None:
        if (
            self.toolset is None
            or self.compact_request is not None
            or self.shell_command is not None
            or self.pipeline_request is not None
        ):
            return None
        provider = self.provider
        avail = getattr(provider, "native_turn_available", None)
        starter = getattr(provider, "start_native_turn", None)
        if not (callable(avail) and callable(starter)):
            return None
        try:
            if not avail(turn):
                return None
        except Exception:
            return None
        return provider

    def _tool_schemas(self, turn: Mapping[str, object], *, allow_deferral: bool = True) -> list[dict[str, object]]:
        if not self.model_calls_tools:
            return []
        if self.toolset is None:
            return self.actions.tool_schemas(turn)
        sync_restrictions = getattr(self.toolset, "set_tool_restrictions", None)
        if callable(sync_restrictions):
            sync_restrictions(
                offered_tools=self.offered_tools,
                withheld_tools=self.withheld_tools,
            )
        if self.phases is None:
            if getattr(self.toolset, "_code_mode_active", False) or turn.get("code_mode") == "code":
                if allow_deferral and tool_search_enabled() and self.offered_tools is None:
                    discovered = set(getattr(self.toolset, "discovered_tool_names", ()))
                    allowed = set(CODE_MODE_CORE_TOOLS) & (ALWAYS_LOADED_CODE_TOOLS | discovered)
                    if getattr(self.toolset, "_plan_mode_active", False):
                        allowed.add("exit_plan_mode")
                else:
                    allowed = set(CODE_MODE_CORE_TOOLS)
                if getattr(self.toolset, "_open_verification_findings", None):
                    allowed.add("resolve_findings")
                # Published by the toolset only while a goal runs / on a conversation linked to Orin PC.
                allowed |= GOAL_TOOL_NAMES | ORIN_PC_TOOL_NAMES
                if not self._browser_handoff_active():
                    allowed.discard("browser_request_help")
                    allowed.discard("browser_request_secret")
                if self.offered_tools is not None:
                    allowed &= self.offered_tools
                allowed -= self.withheld_tools
                active_mcp = getattr(self.toolset, "active_mcp_tool_names", ())
                if active_mcp:
                    allowed.update(active_mcp)
                try:
                    schemas = self.toolset.schemas(allowed)
                except TypeError:
                    schemas = self.toolset.schemas()
                return self._apply_provider_tool_cap(turn, schemas)
            if self._is_live_or_friend(turn):
                from .effort import is_voice_call_turn
                from .tool_deferral import VOICE_CALL_CORE_TOOLS

                if is_voice_call_turn(turn) and allow_deferral and tool_search_enabled() and self.offered_tools is None:
                    discovered = set(getattr(self.toolset, "discovered_tool_names", ()))
                    active_mcp = set(getattr(self.toolset, "active_mcp_tool_names", ()))
                    allowed = set(VOICE_CALL_CORE_TOOLS) | discovered | active_mcp | GOAL_TOOL_NAMES | ORIN_PC_TOOL_NAMES
                    allowed -= self.withheld_tools
                    try:
                        schemas = self.toolset.schemas(allowed)
                    except TypeError:
                        schemas = self.toolset.schemas()
                else:
                    schemas = self.toolset.schemas()
                schemas = [
                    s for s in schemas
                    if str((s.get("function") or {}).get("name") or "") not in {"write_contract", "report_verification"}
                ]
                return self._apply_provider_tool_cap(turn, schemas)
            schemas = self.toolset.schemas()
            return self._apply_provider_tool_cap(turn, schemas)
        toolkits = self.contract.toolkits if self.contract is not None else None
        allowed = phases.tools_for(self.phases.current, toolkits)
        if getattr(self.toolset, "_open_verification_findings", None):
            allowed = allowed | frozenset({"resolve_findings"})
        discovered_names = set(getattr(self.toolset, "discovered_tool_names", ()))
        if (
            self.phases.current is not phases.Phase.RESPOND
            and (
                "recall_earlier_results" in discovered_names
                or getattr(self, "_recall_earlier_results_needed", False)
            )
        ):
            allowed = allowed | frozenset({"recall_earlier_results"})
        if self.phases.current is not phases.Phase.RESPOND:
            allowed = allowed | GOAL_TOOL_NAMES | ORIN_PC_TOOL_NAMES  # dynamic: published only when active on the toolset
        if (
            self.phases.current in (phases.Phase.ORIENT, phases.Phase.EXECUTE)
            and self._browser_handoff_active()
        ):
            allowed = allowed | frozenset({"browser_request_help", "browser_request_secret"})
        if not allowed:
            return []
        try:
            schemas = self.toolset.schemas(allowed, phases.kinds_for(toolkits, phase=self.phases.current))
        except TypeError:
            # A toolset that predates phase-aware publication still works; it
            # simply publishes everything, as it did before.
            schemas = self.toolset.schemas()
        return self._apply_provider_tool_cap(turn, schemas)

    def _browser_handoff_active(self) -> bool:
        """True only when browser.humanHandoff.enabled, browser_handoff_store and an active browser MCP server exist."""
        from agentos.settings.keys_web_browser import is_browser_human_handoff_enabled

        toolset = self.toolset
        if toolset is None or getattr(toolset, "_browser_handoff_store", None) is None:
            return False
        eff = getattr(toolset, "_effective_settings", None) or getattr(self, "effective_settings", None)
        if not is_browser_human_handoff_enabled(eff):
            return False
        mcp_provider = getattr(toolset, "_mcp_provider", None)
        if mcp_provider is None:
            return False
        checker = getattr(mcp_provider, "has_active_browser_server", None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                return False
        return False

    def _apply_provider_tool_cap(
        self,
        turn: Mapping[str, object],
        schemas: list[dict[str, object]],
    ) -> list[dict[str, object]]:
        if not schemas:
            return schemas
        provider_name = str(turn.get("provider") or getattr(self.provider, "provider", "") or "").strip().lower()
        eff_settings = getattr(self.toolset, "_effective_settings", None)
        cap = resolve_provider_tool_cap(provider_name, settings=eff_settings)
        if len(schemas) <= cap:
            return schemas
        discovered = set(getattr(self.toolset, "discovered_tool_names", ()))
        active_mcp = set(getattr(self.toolset, "active_mcp_tool_names", ()))
        recent = list(getattr(self.toolset, "_recent_action_tools", ()))
        kept, pruned = select_tools_for_request(
            schemas,
            cap=cap,
            core_tools=ALWAYS_LOADED_CODE_TOOLS | GOAL_TOOL_NAMES | ORIN_PC_TOOL_NAMES,
            active_tools=discovered | active_mcp,
            recent_tools=recent,
        )
        if pruned:
            try:
                self._activity(
                    turn,
                    AgentActivityEventType.TOOLS_PRUNED_TO_CAP,
                    f"{len(pruned)} ferramenta(s) ocultada(s) pelo limite de {cap} do provedor",
                    payload={
                        "provider": provider_name or "default",
                        "cap": cap,
                        "total_before": len(schemas),
                        "kept_count": len(kept),
                        "pruned_count": len(pruned),
                        "pruned_tools": pruned[:25],
                    },
                )
            except Exception:
                pass
        return kept

    def _context_usage(
        self,
        messages: list[dict[str, object]],
        window: list[dict[str, object]],
        tool_schemas: list[dict[str, object]],
    ) -> dict[str, object]:
        """Return bounded, provider-neutral context accounting for the UI.

        The counts use the same conservative four-characters-per-token estimate
        used by the trim algorithm. Provider-reported usage is intentionally not
        substituted here: it arrives after a request and cannot explain which
        local prompt component consumed the window.
        """
        full_system = self._estimated_tokens({"role": "system", "content": self.system_prompt}) if self.system_prompt else 0
        skills = self.skill_prompt_tokens
        tools = 0
        mcps = 0
        for schema in tool_schemas:
            name = str(((schema.get("function") or {}).get("name") if isinstance(schema.get("function"), Mapping) else "") or "")
            tokens = self._estimated_tokens(schema)
            kind = self.tool_kinds.get(name, "tool")
            if kind == "mcp":
                mcps += tokens
            elif kind == "skill":
                skills += tokens
            else:
                tools += tokens
        system_extras = sum(
            self._estimated_tokens(item) for item in window
            if item.get("role") == "system" and item.get("content") != self.system_prompt
        )
        system = max(0, full_system - self.skill_prompt_tokens) + system_extras
        # Instruction files and remembered facts live inside the system prompt; report them on their own.
        memory = min(self.memory_prompt_tokens, system)
        system -= memory
        pinned = getattr(self, "_pinned_index", None)
        pinned_message = messages[pinned] if isinstance(pinned, int) and 0 <= pinned < len(messages) else None
        input_tokens = 0
        history = 0
        for item in window:
            if item.get("role") == "system":
                continue
            tokens = self._estimated_tokens(item)
            if pinned_message is not None and item is pinned_message:
                input_tokens += tokens
            else:
                history += tokens
        used = system + memory + history + input_tokens + tools + skills + mcps
        limit = self.limits.context_window_tokens or self.limits.max_context_tokens
        kept_message_ids = {id(item) for item in window if item.get("role") != "system"}
        omitted = getattr(self, "_last_omitted_messages", None)
        if not isinstance(omitted, int):
            omitted = max(0, len(messages) - sum(1 for item in messages if id(item) in kept_message_ids))
        usage_payload: dict[str, object] = {
            "used_tokens": used,
            "limit_tokens": limit,
            "percentage": min(100, round(used / limit * 100)) if limit else 0,
            "system_prompt_tokens": system,
            "history_tokens": history,
            "input_tokens": input_tokens,
            "tools_tokens": tools,
            "skills_tokens": skills,
            "mcps_tokens": mcps,
            "memory_tokens": memory,
            "free_tokens": max(0, limit - used),
            "omitted_messages": omitted,
            "compaction_count": self._compaction_count,
            "compaction_enabled": True,
        }
        if self.window_source:
            usage_payload["window_source"] = self.window_source
        if self.window_detail:
            usage_payload["window_detail"] = self.window_detail
        return usage_payload

    def _prefix_caching(self, turn: Mapping[str, object]) -> bool:
        """Whether this turn's provider has a prompt cache worth protecting.

        A provider that reported cached input tokens at any point this turn
        counts as supporting it, which covers gateways that pass Anthropic's
        caching through under their own name.
        """
        provider_name = str(turn.get("provider", "")).lower()
        if provider_name == "anthropic":
            from agentos.provider_catalog.claude_code import is_claude_cli_bridge_url
            import agentos.providers.claude_cli.provider as _cli_provider_mod

            if is_claude_cli_bridge_url(getattr(self.provider, "base_url", None)):
                return bool(
                    _cli_provider_mod.native_tools_enabled(
                        conversation_mode=str(turn.get("conversation_mode") or ""),
                        code_mode=_cli_provider_mod.is_code_mode_value(turn.get("code_mode")),
                    )
                    or _cli_provider_mod.TEXT_CACHE_OK
                )
        if self.counters.cached_input_tokens:
            return True
        return provider_name in PREFIX_CACHING_PROVIDERS

    @staticmethod
    def _is_context_length_error(error: object) -> bool:
        text = str(error or "").lower()
        return any(
            needle in text
            for needle in (
                "context_length_exceeded",
                "prompt is too long",
                "maximum context length",
                "too many tokens",
                "context window",
                "request too large",
                "input is too long",
            )
        )

    def _is_code_compaction(self, turn: Mapping[str, object]) -> bool:
        if str(turn.get("code_mode") or "").strip().lower() == "code":
            return True
        return callable(getattr(self.toolset, "post_compact_enrichment", None))

    @staticmethod
    def _tool_call_meta_map(messages: Sequence[Mapping[str, object]]) -> dict[str, tuple[str, str]]:
        """Map tool_call_id -> (canonical_tool_name, arguments_summary) from prior assistant messages."""
        from agentos.agentic.tools.public_names import internal_name

        meta: dict[str, tuple[str, str]] = {}
        for msg in messages:
            if msg.get("role") != "assistant":
                continue
            tool_calls = msg.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, Mapping):
                        continue
                    cid = str(tc.get("id") or "").strip()
                    fn = tc.get("function")
                    if not cid or not isinstance(fn, Mapping):
                        continue
                    raw_name = str(fn.get("name") or "").strip()
                    canon = raw_name if raw_name.startswith("mcp__") else internal_name(raw_name)
                    args_str = str(fn.get("arguments") or "")[:300]
                    meta[cid] = (canon, args_str)
            content = msg.get("content")
            if isinstance(content, list):
                for blk in content:
                    if isinstance(blk, Mapping) and blk.get("type") == "tool_use":
                        cid = str(blk.get("id") or "").strip()
                        raw_name = str(blk.get("name") or "").strip()
                        if cid and raw_name:
                            canon = raw_name if raw_name.startswith("mcp__") else internal_name(raw_name)
                            args_str = str(blk.get("input") or "")[:300]
                            meta[cid] = (canon, args_str)
        return meta

    def _ensure_recall_earlier_results_discovered(self) -> None:
        """Make ``recall_earlier_results`` immediately available in tool schemas once any pruned marker exists (R-19)."""
        self._recall_earlier_results_needed = True
        discover_fn = getattr(self.toolset, "discover", None) if self.toolset is not None else None
        if callable(discover_fn):
            try:
                discover_fn(["recall_earlier_results"])
            except Exception:
                pass

    def _sync_recall_tool_for_markers(self, messages: list[dict[str, object]]) -> bool:
        """Detect pre-existing microcompaction markers (e.g. rehydrated history) and surface recall_earlier_results."""
        from agentos.agentic.compaction import is_microcompact_marker

        for message in messages:
            if not self._is_tool_result(message):
                continue
            content = message.get("content")
            if isinstance(content, str) and is_microcompact_marker(content):
                self._ensure_recall_earlier_results_discovered()
                return True
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, Mapping) and block.get("type") == "tool_result":
                        if is_microcompact_marker(str(block.get("content", ""))):
                            self._ensure_recall_earlier_results_discovered()
                            return True
        return False

    def _microcompact(
        self,
        messages: list[dict[str, object]],
        *,
        keep_recent: int = MICROCOMPACT_KEEP_RECENT,
        keep_recent_units: int | None = None,
        max_chars: int | None = None,
        min_tokens_to_clear: int = MICROCOMPACT_CLEAR_AT_LEAST_TOKENS,
    ) -> int:
        """Level 1, no model call: reversibly clear old tool results except the ``keep_recent`` newest (R-19)."""
        from agentos.agentic.compaction import format_microcompact_marker, is_microcompact_marker
        from agentos.agentic.tools.orin.working_state import persist_pruned_tool_output

        keep = max(0, int(keep_recent_units if keep_recent_units is not None else keep_recent))
        floor = int(max_chars) if max_chars is not None else MICROCOMPACT_MIN_CHARS
        min_tokens = max(0, int(min_tokens_to_clear))
        pinned = getattr(self, "_pinned_index", _PIN_UNSET)
        protected: set[int] = set()
        if isinstance(pinned, int):
            protected = set(next((unit for unit in self._group_tool_units(messages) if pinned in unit), [pinned]))
        indexes = [index for index, message in enumerate(messages) if index not in protected and self._is_tool_result(message)]
        # Results after the last tool-call message are the batch the model has not read yet: never cleared.
        last_call = max((index for index, message in enumerate(messages) if self._is_tool_call_message(message)), default=-1)
        call_meta = self._tool_call_meta_map(messages)

        # Pass 1: identify eligible targets and estimate freed tokens BEFORE mutating (preserves prompt cache).
        # Each target: (msg_index, kind, block_index_or_None, call_id, tool_name, args_summary, old_text)
        targets: list[tuple[int, str, int | None, str, str, str, str]] = []
        estimated_chars = 0
        for index in indexes[: max(0, len(indexes) - keep)]:
            if index > last_call:
                continue
            message = messages[index]
            if bool(message.get("_tool_image_result")):
                if message.get("content") != "[earlier tool image omitted]":
                    targets.append((index, "image", None, str(message.get("tool_call_id") or f"img_{index}"), "", "", ""))
                    estimated_chars += max(len(str(message.get("content") or "")), 4_000)
                continue
            content = message.get("content")
            if isinstance(content, str):
                cid = str(message.get("tool_call_id") or f"call_{index}")
                t_name, t_args = call_meta.get(cid, ("", ""))
                if t_name in MICROCOMPACT_NEVER_CLEARED:
                    continue
                if not is_microcompact_marker(content) and len(content) > floor:
                    targets.append((index, "str", None, cid, t_name, t_args, content))
                    estimated_chars += len(content)
            elif isinstance(content, list):
                for b_idx, block in enumerate(content):
                    if not (isinstance(block, Mapping) and block.get("type") == "tool_result"):
                        continue
                    cid = str(block.get("tool_use_id") or message.get("tool_call_id") or f"call_{index}_{b_idx}")
                    t_name, t_args = call_meta.get(cid, ("", ""))
                    if t_name in MICROCOMPACT_NEVER_CLEARED:
                        continue
                    text = str(block.get("content", ""))
                    if not is_microcompact_marker(text) and len(text) > floor:
                        targets.append((index, "block", b_idx, cid, t_name, t_args, text))
                        estimated_chars += len(text)

        if not targets:
            return 0
        estimated_tokens = estimated_chars / CHARS_PER_TOKEN
        if min_tokens > 0 and estimated_tokens < min_tokens:
            return 0

        ws_obj = getattr(self.toolset, "workspace", None) if self.toolset is not None else None
        workspace_root = getattr(self.toolset, "workspace_root", None) if self.toolset is not None else None
        if workspace_root is None and ws_obj is not None:
            workspace_root = getattr(ws_obj, "root", None)
        conversation_id = (
            getattr(self.toolset, "conversation_id", None) if self.toolset is not None else None
        ) or str(getattr(self, "conversation_id", "") or "")

        cleared_msg_indexes: set[int] = set()
        block_replacements: dict[int, dict[int, str]] = {}
        for index, kind, b_idx, cid, t_name, t_args, old_text in targets:
            message = messages[index]
            if kind == "image":
                message["content"] = "[earlier tool image omitted]"
                message["_content_shrunk"] = True
                cleared_msg_indexes.add(index)
                continue
            saved_path: str | None = None
            if workspace_root is not None and conversation_id:
                try:
                    saved = persist_pruned_tool_output(
                        workspace_root,
                        conversation_id,
                        cid,
                        t_name,
                        t_args,
                        old_text,
                    )
                    saved_path = str(saved)
                except Exception:
                    saved_path = None
            marker = format_microcompact_marker(cid, output_path=saved_path)
            if kind == "str":
                message["content"] = marker
                message["_content_shrunk"] = True
                cleared_msg_indexes.add(index)
            elif kind == "block" and b_idx is not None:
                block_replacements.setdefault(index, {})[b_idx] = marker

        for index, repls in block_replacements.items():
            message = messages[index]
            content = message.get("content")
            if isinstance(content, list):
                new_blocks: list[object] = []
                for b_idx, block in enumerate(content):
                    if b_idx in repls and isinstance(block, Mapping):
                        new_blocks.append({**block, "content": repls[b_idx]})
                    else:
                        new_blocks.append(block)
                message["content"] = new_blocks
                message["_content_shrunk"] = True
                cleared_msg_indexes.add(index)
        if cleared_msg_indexes:
            self._ensure_recall_earlier_results_discovered()
        else:
            self._sync_recall_tool_for_markers(messages)
        return len(cleared_msg_indexes)

    def _dedupe_stale_reads(self, messages: list[dict[str, object]]) -> int:
        """Elide duplicate or post-mutation stale read_file results in the active window."""
        pinned = getattr(self, "_pinned_index", _PIN_UNSET)
        protected = {pinned} if isinstance(pinned, int) else set()
        last_call = max((i for i, m in enumerate(messages) if self._is_tool_call_message(m)), default=-1)
        elided = dedupe_stale_reads_in_messages(
            messages,
            protected_indices=protected,
            last_call=last_call,
            min_chars=MICROCOMPACT_MIN_CHARS,
        )
        if elided > 0:
            self._release_read_stubs(messages)
        return elided

    def _force_compact(
        self,
        messages: list[dict[str, object]],
        turn: Mapping[str, object],
        tool_schemas: list[dict[str, object]],
    ) -> bool:
        """Level 3 reactive compaction: force immediate microcompaction + summary compaction on context overflow."""
        deduped = self._dedupe_stale_reads(messages)
        stage = int(getattr(self, "_pruning_stage", 0))
        stage_keep = MICROCOMPACT_PRUNING_STAGES[min(stage, len(MICROCOMPACT_PRUNING_STAGES) - 1)]
        self._pruning_stage = min(stage + 1, len(MICROCOMPACT_PRUNING_STAGES) - 1)
        shrunk = self._microcompact(
            messages,
            keep_recent_units=min(1, stage_keep),
            max_chars=AGED_TOOL_RESULT_CHARS,
            min_tokens_to_clear=0,
        )
        before_len = len(messages)
        self._run_compaction(
            messages,
            turn,
            keep_units=min(2, CONTEXT_COMPACTION_KEEP_UNITS),
            allow_block=False,
            trigger="overflow",
            char_cap=None,
        )
        self._age_tool_results(messages, keep_recent=1)
        self._release_read_stubs(messages)
        return deduped > 0 or shrunk > 0 or len(messages) < before_len

    def _maybe_compact(self, messages: list[dict[str, object]], turn: Mapping[str, object], tool_schemas: list[dict[str, object]]) -> None:
        """Clear old tool results first; summarize only when that is not enough."""
        if self._compaction_count >= 8 or len(messages) < 2:
            return
        self._dedupe_stale_reads(messages)
        # Measured as the request is sent: the system prompt, the per-turn reminders and the contract ride
        # with every call, so leaving them out let the meter read ~100% while autocompact never fired.
        overhead = self._prompt_overhead_tokens()
        estimate = self._estimated_tokens({"messages": messages, "tools": tool_schemas}) + overhead
        threshold = self._autocompact_threshold()
        # Clearing old results is the first step at the threshold, not a cost paid long before it: below it
        # the model keeps everything it read. With autoCompact off it still guards the window.
        trigger = threshold if threshold is not None else self._context_trigger_tokens()
        if estimate >= trigger:
            before = estimate
            eff_min_tokens = MICROCOMPACT_CLEAR_AT_LEAST_TOKENS if trigger >= MICROCOMPACT_CLEAR_AT_LEAST_TOKENS * 2 else 0
            if self._microcompact(messages, keep_recent=MICROCOMPACT_KEEP_RECENT, min_tokens_to_clear=eff_min_tokens):
                self._release_read_stubs(messages)
                estimate = self._estimated_tokens({"messages": messages, "tools": tool_schemas}) + overhead
                self._persist_compact_boundary(
                    turn,
                    kind="microcompact",
                    trigger="threshold",
                    pre_tokens=before,
                    post_tokens=estimate,
                    context_window_tokens=self.limits.context_window_tokens,
                    max_context_tokens=self.limits.max_context_tokens,
                    char_cap=None,
                )
                if self.context_reporting:
                    self._life(turn, "context_microcompacted", pre_tokens=before, post_tokens=estimate)
        if threshold is None or estimate < threshold:
            return
        self._compact_keeping_recent(messages, turn, trigger="threshold", char_cap=None)

    def _compact_keeping_recent(
        self,
        messages: list[dict[str, object]],
        turn: Mapping[str, object],
        *,
        trigger: str = "threshold",
        char_cap: int | None = None,
    ) -> bool:
        """Summarize keeping the usual recent units; with too few units for that, keep only the last two.

        A window filled by a handful of large units (big tool results, a small local model) has no more
        than ``CONTEXT_COMPACTION_KEEP_UNITS`` units, so the first attempt folds nothing and the old units
        would only be dropped by the trim, with no summary.
        """
        if self._run_compaction(
            messages,
            turn,
            keep_units=CONTEXT_COMPACTION_KEEP_UNITS,
            trigger=trigger,
            char_cap=char_cap,
        ):
            return True
        if self._last_compaction_block is not None:
            return False
        return self._run_compaction(messages, turn, keep_units=2, trigger=trigger, char_cap=char_cap)

    def _prompt_overhead_tokens(self) -> int:
        """Tokens every request carries outside ``messages``: system prompt, volatile prompt, contract, first-user context."""
        parts: list[str] = [str(self.system_prompt or ""), str(self.volatile_prompt or "")]
        if self.contract is not None:
            try:
                parts.append(self.contract.render())
            except Exception:  # noqa: BLE001 - an estimate never breaks the turn
                pass
        if self.first_user_context:
            parts.append(str(self.first_user_context))
        if self.memory_user_context:
            parts.append(str(self.memory_user_context))
        return sum(self._estimated_tokens({"role": "system", "content": part}) for part in parts if part)

    def _autocompact_threshold(self) -> int | None:
        """Tokens at which the conversation is summarized; None when ``autoCompact`` is off."""
        setting = self.autocompact
        if setting is False:
            return None
        limit = self.limits.max_context_tokens
        if isinstance(setting, int) and not isinstance(setting, bool) and setting > 0:
            # Floored at a quarter of the context: a tiny threshold would summarize on nearly every request.
            return max(limit // 4, min(int(setting), limit))
        return self._context_trigger_tokens()

    def _context_trigger_tokens(self) -> int:
        """Where the window is considered full: ``min(90% of window, window - reply - 13k, 400k)``.

        Floored at half the window so a small window with a large reply reserve still works; never past 400k nor
        ``max_context_tokens``. Without a known window, 82% of ``max_context_tokens``, under the same 400k cap.
        """
        limit = self.limits.max_context_tokens
        window = self.limits.context_window_tokens
        if not window:
            return min(int(limit * CONTEXT_COMPACTION_THRESHOLD), AUTOCOMPACT_MAX_TOKENS)
        reserve = (self.limits.max_output_tokens or AUTOCOMPACT_OUTPUT_RESERVE_TOKENS) + AUTOCOMPACT_MARGIN_TOKENS
        threshold = max(min(int(window * AUTOCOMPACT_WINDOW_FRACTION), window - reserve), window // 2)
        return max(1_000, min(limit, threshold, AUTOCOMPACT_MAX_TOKENS))

    def _over_context_trigger(self, messages: list[dict[str, object]], tool_schemas: list[dict[str, object]]) -> bool:
        estimate = self._estimated_tokens({"messages": messages, "tools": tool_schemas}) + self._prompt_overhead_tokens()
        return estimate >= self._context_trigger_tokens()

    def _run_compaction(
        self,
        messages: list[dict[str, object]],
        turn: Mapping[str, object],
        *,
        keep_units: int = CONTEXT_COMPACTION_KEEP_UNITS,
        allow_block: bool = True,
        trigger: str = "auto",
        custom_instructions: str = "",
        char_cap: int | None = None,
    ) -> bool:
        self._last_compaction = None
        self._last_compaction_block = None
        units = self._group_tool_units(messages)
        pinned = getattr(self, "_pinned_index", _PIN_UNSET)
        eligible = [unit for unit in units if pinned is _PIN_UNSET or pinned not in unit]
        if len(eligible) <= keep_units:
            return False
        compact_units = eligible[:-keep_units] if keep_units > 0 else list(eligible)
        compact_indices = {index for unit in compact_units for index in unit}
        if not compact_indices:
            return False
        # The stored boundary must cover exactly what was folded: the retained units
        # stay verbatim, so their messages must not be treated as summarized.
        folded_through = max(
            (
                int(messages[index]["_sequence"])
                for index in compact_indices
                if isinstance(messages[index].get("_sequence"), int) and not isinstance(messages[index].get("_sequence"), bool)
            ),
            default=None,
        )
        pre = self._emit(HookEvent.PRE_COMPACT, trigger=trigger, custom_instructions=custom_instructions)
        if pre is not None and pre.blocked and allow_block:
            self._last_compaction_block = pre.reason or "blocked by hook"
            return False
        pre_tokens = self._estimated_tokens({"messages": messages})
        if self.context_reporting:
            self._life(turn, "context_compacting", removed_messages=len(compact_indices), compaction_count=self._compaction_count + 1)
        source = self._compact_source(messages, compact_indices)
        instructions = [item for item in ([custom_instructions.strip()] if custom_instructions.strip() else []) if item]
        if pre is not None:
            instructions.extend(item for item in pre.additional_context if item)
        if instructions:
            source = "Instruções adicionais para o resumo:\n" + "\n".join(instructions) + "\n\n" + source
        summary = strip_analysis_block(self._request_compaction_summary(source, turn, code_mode=self._is_code_compaction(turn)))
        if not self._has_sections(summary):
            summary = self._fallback_compaction_summary(messages, compact_indices)
        enrichment = ""
        enricher = getattr(self.toolset, "post_compact_enrichment", None)
        if callable(enricher):
            try:
                enrichment = str(enricher() or "").strip()
            except Exception:
                enrichment = ""
        body = strip_retained_user_requests_section(summary)[:24_000]
        if enrichment:
            body = f"{body}\n\n{enrichment[:20_000]}"
        folded_messages = [messages[idx] for idx in sorted(compact_indices) if 0 <= idx < len(messages)]
        retained_budget = COMPACT_RETAINED_USER_TOKENS
        max_single = 8_000
        if not any(m.get("role") in {"assistant", "tool"} for m in folded_messages):
            folded_tokens = sum(self._estimated_tokens(m) for m in folded_messages)
            summary_base_tokens = self._estimated_tokens(compaction_message(body))
            room = max(64, folded_tokens - summary_base_tokens - 64)
            retained_budget = min(COMPACT_RETAINED_USER_TOKENS, room)
            max_single = min(8_000, max(120, room * 2))
        body = attach_retained_user_requests(
            body,
            folded_messages,
            max_tokens=retained_budget,
            max_single_chars=max_single,
        )
        insert_at = min(compact_indices)
        pinned_item = messages[pinned] if isinstance(pinned, int) and 0 <= pinned < len(messages) else None
        replacement = compaction_message(body)
        retained = [item for index, item in enumerate(messages) if index not in compact_indices]
        original_to_retained = [(index, item) for index, item in enumerate(messages) if index not in compact_indices]
        position = next((offset for offset, (index, _item) in enumerate(original_to_retained) if index > insert_at), len(retained))
        retained.insert(position, replacement)
        self._release_read_stubs((messages[i] for i in compact_indices), folded=True)
        messages[:] = retained
        # This rewrite already invalidates the cache, so it is the one place
        # where shrinking surviving results is free. Doing it here instead of
        # every iteration is what keeps the prefix append-only in between.
        self._age_tool_results(messages, keep_recent=keep_units)
        self._release_read_stubs(messages)
        if pinned_item is not None:
            self._pinned_index = next((index for index, item in enumerate(messages) if item is pinned_item), None)
        self._compaction_count += 1
        post_tokens = self._estimated_tokens({"messages": messages})
        self._last_compaction = {"pre_tokens": pre_tokens, "post_tokens": post_tokens}
        window_tokens = self.limits.context_window_tokens
        max_ctx = self.limits.max_context_tokens
        if folded_through is not None:
            # No sequenced message was folded (only this turn's own steps): nothing
            # in the stored history is summarized, so no boundary is written.
            self._persist_compact_boundary(
                turn,
                kind="compact",
                trigger=trigger,
                pre_tokens=pre_tokens,
                post_tokens=post_tokens,
                summary=body,
                through_sequence=folded_through,
                context_window_tokens=window_tokens,
                max_context_tokens=max_ctx,
                char_cap=char_cap,
            )
        if self.context_reporting:
            self._life(
                turn,
                "context_compacted",
                removed_messages=len(compact_indices),
                summary_tokens=self._estimated_tokens(replacement),
                compaction_count=self._compaction_count,
                boundary="compact",
                trigger=trigger,
                pre_tokens=pre_tokens,
                post_tokens=post_tokens,
                context_window_tokens=window_tokens,
                max_context_tokens=max_ctx,
                char_cap=char_cap,
                provider=turn.get("provider"),
                model_id=turn.get("model_id"),
            )
        self._hooks(turn, "PostCompact", compaction_count=self._compaction_count)
        self._emit(HookEvent.POST_COMPACT, trigger=trigger, compaction_count=self._compaction_count, pre_tokens=pre_tokens, post_tokens=post_tokens)
        self._after_compaction(turn)
        return True

    def _persist_compact_boundary(self, turn: Mapping[str, object], **values: object) -> None:
        """Record the boundary so the next turn starts from the summary. A lost boundary costs a re-summary, never the turn."""
        recorder = getattr(self.store, "record_compact_boundary", None)
        if not callable(recorder):
            return
        try:
            recorder(turn, **values)
        except Exception:  # noqa: BLE001
            pass

    def _after_compaction(self, turn: Mapping[str, object]) -> None:
        """A compaction ends the prompt snapshot and opens a new session segment (SessionStart source=compact)."""
        conversation_id = str(turn.get("conversation_id") or "")
        clearer = getattr(self.store, "clear_prompt_snapshot", None)
        if callable(clearer) and conversation_id:
            try:
                clearer(conversation_id)
            except Exception:  # noqa: BLE001
                pass
        if self._prompt_renderer is not None:
            try:
                rendered = self._prompt_renderer()
                if isinstance(rendered, str) and rendered.strip():
                    self.system_prompt = rendered
            except Exception:  # noqa: BLE001 - the old prompt is still a valid prompt
                pass
        decision = self._emit(HookEvent.SESSION_START, source="compact")
        if decision is not None:
            for item in decision.additional_context:
                self.reminders.add("session_start", item)

    def _compact_source(self, messages: list[dict[str, object]], indices: set[int]) -> str:
        window_tokens = self.limits.context_window_tokens or self.limits.max_context_tokens
        budget_chars = min(240_000, max(32_000, int(window_tokens * 1.6)))
        return build_compact_source_partitioned(
            messages,
            indices,
            budget_chars=budget_chars,
            is_tool_result=self._is_tool_result,
            compress_tool_message=self._compress_tool_message,
        )

    def _request_compaction_summary(self, source: str, turn: Mapping[str, object], *, code_mode: bool = False) -> str:
        instruction = COMPACTION_INSTRUCTION
        reported: Decimal | None = None
        input_tokens: int | None = None
        output_tokens: int | None = None
        max_out = min(6_000, max(2_048, (getattr(self.limits, "max_output_tokens", None) or 8_192) // 2))
        current_source = source
        try:
            for attempt in range(2):
                parts: list[str] = []
                attempt_in: int | None = None
                attempt_out: int | None = None
                overflow_err = False
                try:
                    events = self.provider.stream({
                        "turn_id": str(turn.get("turn_id") or "") + ":context-compaction",
                        "provider": str(turn.get("provider") or ""),
                        "model": str(turn.get("model_id") or ""),
                        "messages": [{"role": "system", "content": instruction}, {"role": "user", "content": current_source}],
                        "tools": [],
                        "max_output_tokens": max_out,
                    })
                    for raw in events:
                        event = self._coerce(raw)
                        if event.kind is StreamKind.TEXT and event.text:
                            parts.append(event.text)
                        elif event.kind is StreamKind.USAGE:
                            if event.cost:
                                reported = (reported or Decimal("0")) + Decimal(str(event.cost))
                            if event.usage is not None:
                                if event.usage.input_tokens is not None:
                                    attempt_in = event.usage.input_tokens
                                if event.usage.output_tokens is not None:
                                    attempt_out = event.usage.output_tokens
                        elif event.kind is StreamKind.ERROR and event.error is not None:
                            if self._is_context_length_error(event.error):
                                overflow_err = True
                except Exception as exc:
                    if attempt == 0 and self._is_context_length_error(exc):
                        overflow_err = True
                    else:
                        return ""
                finally:
                    if attempt_in is not None:
                        input_tokens = (input_tokens or 0) + attempt_in
                    if attempt_out is not None:
                        output_tokens = (output_tokens or 0) + attempt_out
                result_text = "".join(parts).strip()
                if overflow_err and not result_text and attempt == 0:
                    current_source = shrink_compaction_source_for_retry(current_source)
                    continue
                return result_text
            return ""
        finally:
            self._charge_summary(reported, input_tokens, output_tokens)

    @staticmethod
    def _has_sections(summary: str) -> bool:
        """Whether a provider reply is usable as a structured summary (all nine headings)."""
        if not summary:
            return False
        return all(
            re.search(rf"(?:^|\n)#{{2,4}}\s+{re.escape(section)}\b", summary, flags=re.IGNORECASE) is not None
            for section in COMPACTION_SECTIONS
        )

    _has_code_sections = _has_sections

    @classmethod
    def _fallback_compaction_summary(cls, messages: list[dict[str, object]], indices: set[int]) -> str:
        """Build the nine Claude Code compaction sections locally when the provider cannot."""
        touched: list[str] = []
        user_messages: list[str] = []
        errors: list[str] = []
        earlier: list[str] = []
        for index in sorted(indices):
            item = messages[index]
            if item.get("role") == "system":
                # An earlier summary folded again: dropping it would lose everything it already recorded.
                raw = item.get("content")
                if isinstance(raw, list):
                    raw = "\n".join(str(block.get("text") or "") for block in raw if isinstance(block, Mapping))
                text = strip_retained_user_requests_section(str(raw or "").replace(COMPACTION_HEADER, "").strip())
                earlier.extend(f"- {line.strip()}" if not line.lstrip().startswith(("-", "#")) else line.rstrip() for line in text.splitlines() if line.strip())
                continue
            for call in item.get("tool_calls") or ():
                if not isinstance(call, Mapping):
                    continue
                function = call.get("function") if isinstance(call.get("function"), Mapping) else {}
                name = str(function.get("name") or "")
                arguments = str(function.get("arguments") or "")[:160]
                if name:
                    touched.append(f"- {name}({arguments})")
            content = item.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, Mapping) and block.get("type") == "tool_use":
                        touched.append(f"- {block.get('name')}({json.dumps(block.get('input') or {}, ensure_ascii=False)[:160]})")
            elif isinstance(content, str) and content.strip():
                role = str(item.get("role") or "")
                if role == "user":
                    user_messages.append(f"- {content.strip()[:200]}")
                elif role == "tool" and ("error" in content.lower() or "failed" in content.lower()):
                    errors.append(f"- {content.strip()[:200]}")
        sections = {
            CODE_COMPACTION_SECTIONS[0]: user_messages[:2] or ["- none"],
            CODE_COMPACTION_SECTIONS[1]: cls._bounded_lines([line.replace("### ", "#### ", 1) for line in earlier], 3_500)
            or ["- preserved from workspace trajectory"],
            CODE_COMPACTION_SECTIONS[2]: touched[-12:] or ["- none"],
            CODE_COMPACTION_SECTIONS[3]: errors[-6:] or ["- none"],
            CODE_COMPACTION_SECTIONS[4]: touched[-6:] or ["- none"],
            CODE_COMPACTION_SECTIONS[5]: user_messages[-8:] or ["- none"],
            CODE_COMPACTION_SECTIONS[6]: user_messages[-2:] or ["- none"],
            CODE_COMPACTION_SECTIONS[7]: touched[-3:] or ["- none"],
            CODE_COMPACTION_SECTIONS[8]: ["- continue with the active request"],
        }
        return "\n".join(f"### {name}\n" + "\n".join(lines) for name, lines in sections.items())

    _fallback_code_compaction_summary = _fallback_compaction_summary

    @staticmethod
    def _bounded_lines(lines: list[str], budget: int) -> list[str]:
        """The first lines that fit in ``budget`` characters (each cut to 300), so later sections survive the 8k cap."""
        kept: list[str] = []
        for line in lines:
            piece = line[:300]
            if len(piece) + 1 > budget:
                break
            kept.append(piece)
            budget -= len(piece) + 1
        return kept

    @classmethod
    def _estimated_tokens(cls, message: Mapping[str, object] | object) -> int:
        """Cheap upper-bound estimate; four characters per token is the usual rule, with fixed image block cost."""
        if isinstance(message, Mapping):
            content = message.get("content")
            if isinstance(content, list):
                total = 4
                for block in content:
                    if isinstance(block, Mapping):
                        btype = str(block.get("type") or "")
                        if btype in {"image_url", "image", "input_image"}:
                            total += 1200
                            continue
                        if btype == "tool_result" and isinstance(block.get("content"), list):
                            for sub in block.get("content") or ():
                                if isinstance(sub, Mapping) and str(sub.get("type") or "") in {"image_url", "image", "input_image"}:
                                    total += 1200
                                else:
                                    try:
                                        sub_payload = json.dumps(sub, ensure_ascii=False, default=str)
                                    except (TypeError, ValueError):
                                        sub_payload = str(sub)
                                    total += max(1, len(sub_payload) // 4)
                            continue
                    try:
                        block_payload = json.dumps(block, ensure_ascii=False, default=str)
                    except (TypeError, ValueError):
                        block_payload = str(block)
                    total += max(1, len(block_payload) // 4)
                return max(1, total)
        try:
            payload = json.dumps(message, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            payload = str(message)
        return max(1, len(payload) // 4)

    def _request_messages(self, messages: list[dict[str, object]]) -> list[dict[str, object]]:
        """Keep the most recent exchange within budget without losing the ask.

        Dropping by message count loses the user's current request first, which
        is exactly the message the agent needs to still be working on. The pin
        is normally resolved once by ``run`` (see ``self._pinned_index``) before
        the loop starts, so it can never drift onto a later tool-result message
        that also carries ``role: "user"`` (the Anthropic shape) as ``messages``
        grows. When called without ``run`` having set it -- e.g. directly in a
        test -- the pin falls back to the last real user message in the list
        given, still excluding tool-result-shaped ones.

        A tool-calling assistant message and the tool-result messages that
        answer it are packed as one atomic unit: either both survive the cut or
        both are dropped, so a trim can never orphan a tool result whose call
        was evicted (both providers reject that shape).
        """
        budget = self.limits.max_context_tokens
        pinned_index = getattr(self, "_pinned_index", _PIN_UNSET)
        if pinned_index is _PIN_UNSET:
            pinned_index = self._last_user_index(messages)
        pinned = messages[pinned_index] if pinned_index is not None else None
        available = budget - (self._estimated_tokens(pinned) if pinned is not None else 0)
        kept: set[int] = {pinned_index} if pinned_index is not None else set()
        for idx, item in enumerate(messages):
            if item.get("role") == "system":
                cost = self._estimated_tokens(item)
                if cost <= available:
                    available -= cost
                    kept.add(idx)
                else:
                    break
            else:
                break
        for unit in reversed(self._group_tool_units(messages)):
            if any(idx in kept for idx in unit):
                continue
            cost = sum(self._estimated_tokens(messages[index]) for index in unit)
            if cost > available:
                break
            available -= cost
            kept.update(unit)
        ordered_kept = sorted(kept)
        omitted = len(messages) - len(ordered_kept)
        self._last_omitted_messages = omitted
        marker = None
        if omitted > 0:
            # Naming the tools whose results left the window turns re-reading
            # into an informed choice. The previous wording ("re-read files or
            # re-run searches if you need their content") made it a reflex,
            # and re-running work already done is precisely what the loop is
            # being changed to stop doing.
            dropped = self._dropped_tool_names(messages, kept)
            detail = f" Saíram resultados de: {', '.join(dropped)}." if dropped else ""
            has_summary_above = bool(0 in kept and messages and messages[0].get("role") == "system")
            summary_tail = " O que já foi decidido e apurado está resumido acima." if has_summary_above else ""
            marker = {
                "role": "system",
                "content": (
                    f"[{omitted} mensagens anteriores foram omitidas para caber no orçamento de contexto."
                    f"{detail}{summary_tail}]"
                ),
            }
        window: list[dict[str, object]] = []
        previous = -1
        marker_inserted = False
        rehydrate_speak = bool(
            getattr(self, "_active_turn_live_voice", getattr(self, "_active_turn_live_or_friend", False))
        )
        for index in ordered_kept:
            if marker is not None and not marker_inserted and index != previous + 1:
                window.append(marker)
                marker_inserted = True
            msg_item = messages[index]
            if rehydrate_speak and msg_item.get("role") == "assistant":
                msg_item = self._rehydrate_assistant_speak(msg_item)
            window.append(msg_item)
            previous = index
        if marker is not None and not marker_inserted:
            window.append(marker)
        if self.first_user_context:
            # excludeDynamicSystemPromptSections: per-machine context rides with the first message, not the system prompt.
            position = next((offset for offset, item in enumerate(window) if item.get("role") in {"user", "assistant"}), len(window))
            window.insert(
                position,
                {
                    "role": "user",
                    "content": system_reminder(self.first_user_context, limit=VOLATILE_REMINDER_CHARS),
                    "_first_user_context": True,
                },
            )
        if self.memory_user_context:
            from .reminders import MAX_MEMORY_SECTION_CHARS

            mem_pos = next((offset for offset, item in enumerate(window) if item.get("role") in {"user", "assistant"}), len(window))
            window.insert(
                mem_pos,
                {
                    "role": "user",
                    "content": system_reminder(self.memory_user_context, limit=MAX_MEMORY_SECTION_CHARS + 1024),
                    "_memory_user_context": True,
                },
            )
        # The contract is rebuilt into every request instead of living in
        # ``messages``: a message can be trimmed away or folded into a
        # compaction summary, and the definition of the task must outlive
        # both. It stays out of the cached system prefix because it changes
        # whenever the agent revises it.
        preamble: list[dict[str, object]] = []
        if self.system_prompt:
            preamble.append({"role": "system", "content": self.system_prompt})
        if self.volatile_prompt:
            preamble.append({"role": "system", "content": self.volatile_prompt})
        if self.contract is not None:
            preamble.append({"role": "system", "content": self.contract.render()})
        return [*preamble, *window] if preamble else window

    @staticmethod
    def _dropped_tool_names(messages: list[dict[str, object]], kept: set[int]) -> list[str]:
        """Names of the tools whose calls fell outside the request window."""
        names: list[str] = []
        for index, message in enumerate(messages):
            if index in kept or message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or ():
                if isinstance(call, Mapping):
                    function = call.get("function") if isinstance(call.get("function"), Mapping) else {}
                    name = str(function.get("name") or "")
                    if name and name not in names:
                        names.append(name)
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, Mapping) and block.get("type") == "tool_use":
                        name = str(block.get("name") or "")
                        if name and name not in names:
                            names.append(name)
        return names[:8]

    @classmethod
    def _last_user_index(cls, messages: list[dict[str, object]]) -> int | None:
        """Index of the most recent real user request, ignoring tool results.

        Anthropic tool-result messages also carry ``role: "user"``; a naive
        "last user message" search would match those as the loop appends them.
        """
        return next(
            (
                index for index in range(len(messages) - 1, -1, -1)
                if messages[index].get("role") == "user"
                and not messages[index].get("_first_user_context")
                and not messages[index].get("_memory_user_context")
                and not cls._is_tool_result_message(messages[index])
            ),
            None,
        )

    @classmethod
    def _group_tool_units(cls, messages: list[dict[str, object]]) -> list[list[int]]:
        """Group each tool-calling assistant message with the results answering it.

        Covers both provider shapes: OpenAI's assistant message carries
        ``tool_calls`` and results are ``role: "tool"``; Anthropic's assistant
        message has list content with ``tool_use`` blocks and results are
        ``role: "user"`` messages with list content carrying ``tool_result``
        blocks. Every other message is its own single-message unit.
        """
        units: list[list[int]] = []
        index = 0
        total = len(messages)
        while index < total:
            unit = [index]
            if cls._is_tool_call_message(messages[index]):
                follow = index + 1
                while follow < total and cls._is_tool_result_message(messages[follow]):
                    unit.append(follow)
                    follow += 1
                index = follow
            else:
                index += 1
            units.append(unit)
        return units

    @staticmethod
    def _is_tool_call_message(message: Mapping[str, object]) -> bool:
        if message.get("role") != "assistant":
            return False
        if message.get("tool_calls"):
            return True
        content = message.get("content")
        if isinstance(content, list):
            return any(isinstance(block, Mapping) and block.get("type") == "tool_use" for block in content)
        return False

    @staticmethod
    def _is_tool_result_message(message: Mapping[str, object]) -> bool:
        if message.get("role") == "tool" or bool(message.get("_tool_image_result")):
            return True
        if message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                return any(isinstance(block, Mapping) and block.get("type") == "tool_result" for block in content)
        return False

    @staticmethod
    def _is_tool_result(message: Mapping[str, object]) -> bool:
        if message.get("role") == "tool" or bool(message.get("_tool_image_result")):
            return True
        content = message.get("content")
        return isinstance(content, list) and any(isinstance(block, Mapping) and block.get("type") == "tool_result" for block in content)

    @classmethod
    def _compress(cls, text: str) -> str:
        return compress_tool_output_head_tail(text, max_chars=AGED_TOOL_RESULT_CHARS)

    @classmethod
    def _compress_tool_message(cls, message: Mapping[str, object]) -> dict[str, object]:
        if bool(message.get("_tool_image_result")):
            if message.get("content") != "[earlier tool image omitted]":
                return {**message, "content": "[earlier tool image omitted]", "_content_shrunk": True}
            return dict(message)
        content = message.get("content")
        if isinstance(content, str):
            compressed = cls._compress(content)
            if compressed != content:
                return {**message, "content": compressed, "_content_shrunk": True}
            return dict(message)
        if isinstance(content, list):
            changed = False
            blocks: list[object] = []
            for block in content:
                if isinstance(block, Mapping) and block.get("type") == "tool_result":
                    old_text = str(block.get("content", ""))
                    new_text = cls._compress(old_text)
                    if new_text != old_text:
                        blocks.append({**block, "content": new_text})
                        changed = True
                    else:
                        blocks.append(block)
                else:
                    blocks.append(block)
            if changed:
                return {**message, "content": blocks, "_content_shrunk": True}
        return dict(message)

    @classmethod
    def _age_tool_results(cls, messages: list[dict[str, object]], keep_recent: int = RECENT_UNAGED_TOOL_RESULTS) -> list[dict[str, object]]:
        """Shrink tool output the model has already had a chance to read.

        The full result is what the model needed on the iteration right after
        the call. Re-sending it on every later iteration is pure cost, so older
        results keep only their head plus a pointer back to the tool.
        """
        indexes = [index for index, message in enumerate(messages) if cls._is_tool_result(message)]
        for index in indexes[: max(0, len(indexes) - max(0, int(keep_recent)))]:
            message = messages[index]
            if bool(message.get("_tool_image_result")):
                if message.get("content") != "[earlier tool image omitted]":
                    message["content"] = "[earlier tool image omitted]"
                    message["_content_shrunk"] = True
                continue
            content = message.get("content")
            if isinstance(content, str):
                compressed = cls._compress(content)
                if compressed != content:
                    message["content"] = compressed
                    message["_content_shrunk"] = True
            elif isinstance(content, list):
                changed = False
                blocks: list[object] = []
                for block in content:
                    if isinstance(block, Mapping) and block.get("type") == "tool_result":
                        old_text = str(block.get("content", ""))
                        new_text = cls._compress(old_text)
                        if new_text != old_text:
                            blocks.append({**block, "content": new_text})
                            changed = True
                        else:
                            blocks.append(block)
                    else:
                        blocks.append(block)
                if changed:
                    message["content"] = blocks
                    message["_content_shrunk"] = True
        return messages

    def _release_read_stubs(self, messages: Iterable[dict[str, object]], *, folded: bool = False) -> int:
        """Once a read's text is shrunk or folded away, a later Read must return the file again instead of the stub."""
        forget = getattr(self.toolset, "forget_read_content", None)
        released = 0
        for message in messages:
            if not isinstance(message, dict) or message.get("_read_released"):
                continue
            path = message.get("_read_path")
            if not isinstance(path, str) or not path:
                continue
            if not (folded or message.get("_content_shrunk")):
                continue
            if callable(forget):
                forget(path)
            message["_read_released"] = True
            released += 1
        return released

    @staticmethod
    def _maximum_plausible_input_tokens(request: Mapping[str, object]) -> int:
        """Reject provider telemetry that cannot describe the submitted prompt.

        A token can expand to a few encoded bytes, hence the intentionally wide
        four-token-per-character allowance. This catches fixed context-window
        values returned as usage without rejecting a genuinely large prompt.
        """
        payload = {"messages": request.get("messages", []), "tools": request.get("tools", [])}
        characters = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
        return max(512, characters * 4)

    @staticmethod
    def _signature(name: str, arguments: Mapping[str, object]) -> str:
        try:
            return f"{name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)}"
        except (TypeError, ValueError):
            return f"{name}:{arguments!r}"

    def _run_toolset(self, turn: dict[str, object], calls: list[dict[str, str]]) -> list[dict[str, object]]:
        """Execute the model's calls and return results it can actually read.

        Consecutive read-only calls run concurrently; anything that can write
        to the workspace, or a read-only call that isn't adjacent to another
        one, stays sequential so two calls never race on the same file and no
        call runs out of the order the model requested. Results are emitted
        in the order the model requested them.
        """
        from .agent_tools import AgentToolError, ToolOutcome, parse_arguments
        from .tools.mcp.admin import CALL_MCP_TOOL_ALLOWED_KEYS, resolve_and_gate_tool_call
        from .tools.public_names import classify_tool_name

        is_read_only = getattr(self.toolset, "is_read_only", None)
        is_mutating = getattr(self.toolset, "is_mutating", None)
        is_concurrency_safe_fn = getattr(self.toolset, "is_concurrency_safe", None)
        is_parallel_delegation_fn = getattr(self.toolset, "is_parallel_delegation", None)

        def is_concurrency_safe(tool_name: str) -> bool:
            if callable(is_read_only) and is_read_only(tool_name):
                return True
            if callable(is_concurrency_safe_fn):
                try:
                    if is_concurrency_safe_fn(tool_name):
                        return True
                except Exception:
                    pass
            return tool_name in _DELEGATION_TOOLS

        def is_subagent_delegation(tool_name: str) -> bool:
            if callable(is_parallel_delegation_fn):
                try:
                    if is_parallel_delegation_fn(tool_name):
                        return True
                except Exception:
                    pass
            return tool_name in _DELEGATION_TOOLS

        def cached_read(name: str, arguments: Mapping[str, object]) -> ToolOutcome | None:
            """The earlier result of this exact read, if nothing can have changed it.

            Two conditions, and the second is what makes this correct: the
            tool must be read-only, and no write-capable tool may have run
            since. A write to any path counts, because the runtime has no way
            to know which file a tool touched. ``run_command`` is not
            read-only, so a command that only reads is never served from here.
            """
            if name in {"check_subagent", "read_process_output", "preview_logs", "preview_open"}:
                return None
            if not (callable(is_read_only) and is_read_only(name)):
                return None
            remembered = self._succeeded_reads.get(self._signature(name, arguments))
            if remembered is None or remembered[1] != self._writes:
                return None
            content = (
                f"{remembered[0]}\n\n[resultado da chamada anterior a {self._label(name)} neste mesmo turno; "
                "nada foi escrito desde então, então o conteúdo não mudou]"
            )
            return ToolOutcome("succeeded", f"{name} reaproveitado da chamada anterior", content, {})

        with self._toolset_state_lock:
            sync_restrictions = getattr(self.toolset, "set_tool_restrictions", None)
            if callable(sync_restrictions):
                sync_restrictions(
                    offered_tools=self.offered_tools,
                    withheld_tools=self.withheld_tools,
                )
            prepared: list[tuple[str, str, dict[str, object] | None, str | None]] = []
            preflight_outcomes: list[ToolOutcome | None] = []
            wrapper_asks: list[object | None] = []
            batch_phase_allowed: set[str] | None = None
            native_wrapper_asks = getattr(self, "_native_dispatched_mcp_wrapper_asks", None) or {}
            for call in calls:
                raw_name = str(call.get("name") or "")
                tool_ref = classify_tool_name(raw_name)
                internal_name = tool_ref.canonical
                name = tool_ref.canonical if tool_ref.is_mcp_surface else raw_name
                call_id = str(call.get("id") or "")
                dispatched_ids = getattr(self, "_native_dispatched_mcp_call_ids", None) or ()
                is_dispatched_mcp = (
                    bool(call_id)
                    and call_id in dispatched_ids
                    and tool_ref.is_external_mcp
                )
                argument_names = getattr(self.toolset, "argument_names", None)
                parsed_args: dict[str, object] | None = None
                parse_err: str | None = None
                names_translator = getattr(self, "_names", None)
                if tool_ref.is_call_mcp_tool:
                    known_keys = CALL_MCP_TOOL_ALLOWED_KEYS
                elif tool_ref.is_external_mcp:
                    # Avoid materializing MCP provider definitions before visibility/phase/subagent gates.
                    known_keys = (
                        argument_names(name)
                        if callable(argument_names) and getattr(self.toolset, "_definitions", None) is not None
                        else None
                    )
                else:
                    known_keys = names_translator.argument_names(name) if names_translator is not None else None
                    if known_keys is None and callable(argument_names):
                        known_keys = argument_names(name)
                try:
                    parsed_args = parse_arguments(call.get("arguments") or "{}", known_keys)
                    if names_translator is not None and isinstance(parsed_args, dict) and not tool_ref.is_mcp_surface:
                        parsed_args = names_translator.arguments_in(name, parsed_args)
                except AgentToolError as error:
                    parse_err = str(error)
                    if name in {"write_file", "edit_file"} and "truncated at max_tokens" not in parse_err:
                        parse_err = (
                            f"{parse_err} Hint: Ensure 'path' is provided first; if you are writing a large file, "
                            "your output may have been truncated at max_tokens — write smaller modular "
                            f"files or use {self._label('edit_file')} in chunks."
                        )
                except Exception as error:  # noqa: BLE001 - model-chosen values must never crash the turn
                    parsed_args = None
                    parse_err = f"Invalid arguments for {name}: {type(error).__name__}"

                preflight: ToolOutcome | None = None
                wrapper_ask: object | None = None
                if parse_err is None:
                    name, parsed_args, preflight, batch_phase_allowed, wrapper_ask = resolve_and_gate_tool_call(
                        self,
                        turn,
                        raw_name,
                        internal_name,
                        parsed_args,
                        is_dispatched_mcp=is_dispatched_mcp,
                        phase_allowed=batch_phase_allowed,
                        tool_ref=tool_ref,
                    )
                    if wrapper_ask is None and is_dispatched_mcp and isinstance(native_wrapper_asks, Mapping):
                        wrapper_ask = native_wrapper_asks.get(call_id)

                started_meta: dict[str, object] = {}
                if isinstance(parsed_args, Mapping):
                    desc = parsed_args.get("description") or parsed_args.get("subject")
                    if isinstance(desc, str) and desc.strip():
                        started_meta["description"] = desc.strip()[:200]
                    t_path = (
                        parsed_args.get("path")
                        or parsed_args.get("file_path")
                        or parsed_args.get("notebook_path")
                        or parsed_args.get("plan_path")
                        or parsed_args.get("pattern")
                    )
                    if isinstance(t_path, str) and t_path.strip():
                        started_meta["target_path"] = t_path.strip()[:240]
                        started_meta["path"] = t_path.strip()[:240]
                    cmd_val = parsed_args.get("command")
                    if isinstance(cmd_val, str) and cmd_val.strip():
                        started_meta["command"] = cmd_val.strip()[:240]
                self._life(
                    turn, "tool_started", tool_name=name, invocation_id=call_id,
                    tool_input=dict(parsed_args) if isinstance(parsed_args, Mapping) else {}, **started_meta,
                )
                prepared.append((call_id, name, parsed_args, parse_err))
                preflight_outcomes.append(preflight)
                wrapper_asks.append(wrapper_ask)

            # A call whose exact (name, arguments) signature already failed
            # earlier in this turn is never invoked again — neither in the pool
            # nor sequentially — it is short-circuited with the earlier error.
            duplicate_prev: list[str | None] = [
                self._failed_signatures.get(self._signature(name, arguments))
                if error is None and preflight_outcomes[i] is None and arguments is not None
                else None
                for i, (_, name, arguments, error) in enumerate(prepared)
            ]
            duplicate = [prev is not None for prev in duplicate_prev]

            repeated: list[ToolOutcome | None] = [
                None
                if error is not None or preflight_outcomes[i] is not None or wrapper_asks[i] is not None or duplicate[i]
                else cached_read(name, arguments)
                for i, (_, name, arguments, error) in enumerate(prepared)
            ]

            # A remembered read was valid when the batch started; once a
            # write-capable call precedes it in this batch, it may be stale.
            write_seen = False
            for i, (_, name, _, error) in enumerate(prepared):
                if write_seen:
                    repeated[i] = None
                if error is None and preflight_outcomes[i] is None and not (callable(is_read_only) and is_read_only(name)):
                    write_seen = True

            # An identical call later in the same batch runs once: the later copy
            # shares the first one's result. Polling tools are never merged.
            first_index: list[int | None] = [None] * len(prepared)
            first_seen: dict[str, int] = {}
            for i, (_, name, arguments, error) in enumerate(prepared):
                if error is not None or preflight_outcomes[i] is not None or wrapper_asks[i] is not None or arguments is None:
                    continue
                sig = self._signature(name, arguments)
                if name in {"check_subagent", "read_process_output", "preview_logs", "preview_open"}:
                    continue
                if sig in first_seen and not duplicate[i] and repeated[i] is None:
                    first_index[i] = first_seen[sig]
                    continue
                if not (callable(is_read_only) and is_read_only(name)):
                    # Write barrier: nothing before a write-capable call may be reused after it.
                    first_seen.clear()
                first_seen[sig] = i

            # An edit of a file that was only read earlier in this same batch
            # would run blind (the model has not seen the read result yet).
            # Decided before anything runs, from the state at the start of the batch.
            same_batch_read = [False] * len(prepared)
            read_key = getattr(self.toolset, "read_key", None)
            has_read = getattr(self.toolset, "has_read", None)
            if callable(read_key) and callable(has_read):
                native_msg_keys = getattr(self, "_native_message_first_read_keys", None)
                batch_read_keys: set[str] = (
                    set(native_msg_keys) if isinstance(native_msg_keys, set) else set()
                )
                for i, (_, name, arguments, error) in enumerate(prepared):
                    if error is not None or preflight_outcomes[i] is not None or not isinstance(arguments, Mapping):
                        continue
                    path = arguments.get("path")
                    if not isinstance(path, str) or not path:
                        continue
                    if name == "read_file":
                        key = read_key(path)
                        if key is not None and not has_read(path) and _exists_in_workspace(self.toolset, path):
                            batch_read_keys.add(key)
                            if isinstance(native_msg_keys, set):
                                native_msg_keys.add(key)
                    elif name in {"edit_file", "notebook_edit"} or (name == "write_file" and arguments.get("mode") != "append"):
                        key = read_key(path)
                        if key is not None and key in batch_read_keys:
                            same_batch_read[i] = True

            eligible = [
                error is None
                and preflight_outcomes[i] is None
                and wrapper_asks[i] is None
                and not duplicate[i]
                and repeated[i] is None
                and first_index[i] is None
                and not same_batch_read[i]
                and is_concurrency_safe(name)
                for i, (_, name, _, error) in enumerate(prepared)
            ]

        def duplicate_outcome(idx: int) -> ToolOutcome:
            previous = duplicate_prev[idx] or ""
            content = (
                f"{previous}\n\n[this exact call already failed in this turn and nothing has changed since, "
                "so it was not run again. Change the arguments (path, pattern, old_string...), fix the cause "
                "named in the error above, or run any other successful tool call first (e.g. Read the file, "
                "list the directory) — an identical retry is allowed once something has succeeded in between]"
            )
            return ToolOutcome("failed", "Chamada repetida ignorada", content, {}, "DUPLICATE_TOOL_CALL")

        # Walk the batch once, in the model's order. Each maximal run of
        # consecutive read-only calls is dispatched to the pool together;
        # everything else (a write-capable call, a duplicate of an already
        # failed call, or a run of exactly one read-only call) is invoked (or
        # short-circuited) in place before moving on. This keeps a write from
        # ever starting before an earlier call finishes, or from blocking a
        # later independent read.
        outcomes: dict[int, object] = {}
        checkpoint_lock = self._toolset_state_lock

        def is_persistence_error(exc: BaseException) -> bool:
            raw = f"{type(exc).__module__}.{type(exc).__name__}: {exc}".lower()
            return any(
                marker in raw
                for marker in (
                    "sqlite3",
                    "integrityerror",
                    "operationalerror",
                    "[sql:",
                    "unique constraint failed",
                    "database is locked",
                    "sqlalchemy.exc",
                )
            )

        def transient_persistence_outcome(tool_name: str) -> ToolOutcome:
            return ToolOutcome(
                "failed",
                f"{tool_name} falhou temporariamente",
                "Tool execution encountered a transient internal persistence error; you may retry the call.",
                {"transient": True},
                "TOOL_TRANSIENT_ERROR",
            )

        def interrupted_outcome() -> ToolOutcome:
            return ToolOutcome("failed", "Interrompido pelo usuário", INTERRUPTED_TOOL_RESULT, {}, "INTERRUPTED_BY_USER")

        def invoke(index: int) -> object:
            call_id, name, arguments, _ = prepared[index]
            assert arguments is not None
            read_only = bool(callable(is_read_only) and is_read_only(name))
            # Older toolset adapters only expose is_read_only. Preserve their
            # conservative behaviour, while native toolsets distinguish
            # coordination/planning tools from calls that can mutate state.
            mutating = (
                bool(is_mutating(name))
                if callable(is_mutating)
                else (not read_only and name not in _DELEGATION_TOOLS)
            )
            with checkpoint_lock:
                effect_id = self._effect_started(
                    turn,
                    kind="tool",
                    invocation_ref=f"tool:{call_id}",
                    request_ref=f"conversation-turn:{turn['turn_id']}:tool:{call_id}",
                )
                if mutating:
                    # Counted before the call, not after: a write that fails may
                    # still have changed something, so a later read must not be
                    # served from a result taken before it.
                    self._writes += 1
                writes_at_start = self._writes
            try:
                try:
                    setattr(self.toolset, "_active_invocation_id", call_id)
                except Exception:
                    pass
                # Passed explicitly: the shared _active_invocation_id is not safe under the parallel pool.
                with_wrapper_ask = getattr(self.toolset, "_with_wrapper_ask", None)
                wrapper_ask_ctx = (
                    with_wrapper_ask(wrapper_asks[index])
                    if wrapper_asks[index] is not None and callable(with_wrapper_ask)
                    else nullcontext()
                )
                with wrapper_ask_ctx:
                    if _accepts_call_id(self.toolset.invoke):
                        outcome = self.toolset.invoke(name, arguments, call_id=call_id)
                    else:
                        outcome = self.toolset.invoke(name, arguments)
                if (
                    isinstance(outcome.payload, Mapping)
                    and outcome.payload.get("waiting_human_handoff")
                    and not getattr(self, "_native_handles_browser_handoff", False)
                ):
                    from .tools.browser_control import await_browser_handoff_if_needed
                    _hstore = getattr(self.toolset, "_browser_handoff_store", None)
                    _heng = getattr(getattr(self.toolset, "_chat_store", None), "engine", None) or getattr(self.store, "engine", None) or getattr(self.store, "_engine", None)
                    _ts_cancel = getattr(self.toolset, "_cancel_check", None)
                    self._life(turn, "waiting_browser_handoff", tool_name=name, invocation_id=call_id, tool_payload=dict(outcome.payload))
                    outcome = await_browser_handoff_if_needed(
                        outcome,
                        handoff_store=_hstore,
                        engine=_heng,
                        is_cancelled=lambda: bool(self.cancelled(turn)) or bool(callable(_ts_cancel) and _ts_cancel()),
                        on_heartbeat=lambda: self._call_turn_heartbeat(self.store, turn),
                    )
                    if not self.cancelled(turn):
                        self._life(turn, "running")
            except Exception as exc:
                if is_persistence_error(exc):
                    with checkpoint_lock:
                        if mutating:
                            self._writes += 1
                        try:
                            self._effect_finished(
                                turn,
                                effect_id,
                                state="NOT_APPLIED",
                                error_code="TOOL_TRANSIENT_ERROR",
                            )
                        except Exception:
                            pass
                    return transient_persistence_outcome(name)
                with checkpoint_lock:
                    if mutating:
                        self._writes += 1
                    self._effect_finished(turn, effect_id, state="UNKNOWN", error_code="TOOL_INTERRUPTED")
                raise
            with checkpoint_lock:
                if mutating:
                    self._writes += 1
                # The "unchanged" stub points at an earlier result that aging may
                # have shrunk since, so serving it again could hide the content.
                if (
                    read_only
                    and self._writes == writes_at_start
                    and outcome.status == "succeeded"
                    and not outcome.images
                    and not outcome.payload.get("unchanged")
                ):
                    self._succeeded_reads[self._signature(name, arguments)] = (outcome.content, writes_at_start)
                state = "APPLIED" if outcome.status == "succeeded" else "NOT_APPLIED"
                # A normal failed ToolOutcome is a definite response from the
                # adapter: the model can read it and choose a different action.
                # Only an unexpected adapter failure is indeterminate for a
                # mutating call, because it might have crossed the effect boundary
                # without returning a receipt. Handlers may also opt in to that
                # treatment explicitly for a known exceptional integration.
                effect_unknown = outcome.error_code == "TOOL_FAILED" or outcome.payload.get("effect_state") == "unknown"
                if outcome.status != "succeeded" and mutating and effect_unknown:
                    state = "UNKNOWN"
                self._effect_finished(
                    turn, effect_id, state=state,
                    result_ref=f"conversation-turn:{turn['turn_id']}:tool-result:{call_id}",
                    error_code=outcome.error_code,
                    private_result={"status": outcome.status, "content": outcome.content[:12_000]},
                )
            return outcome

        index = 0
        while index < len(prepared):
            if self.cancelled(turn):
                # Calls not started yet still get a result: a call without one is a shape every provider rejects.
                for rest in range(index, len(prepared)):
                    if prepared[rest][3] is None and rest not in outcomes:
                        outcomes[rest] = interrupted_outcome()
                break
            if not eligible[index]:
                _, name, arguments, error = prepared[index]
                if preflight_outcomes[index] is not None:
                    outcomes[index] = preflight_outcomes[index]
                elif same_batch_read[index]:
                    outcomes[index] = ToolOutcome(
                        "failed", "Edição recusada: arquivo lido neste mesmo lote",
                        SAME_BATCH_READ_MESSAGE, {}, "READ_IN_SAME_BATCH",
                    )
                elif first_index[index] is not None:
                    first = outcomes.get(first_index[index])
                    if first is None:
                        outcomes[index] = interrupted_outcome()
                    else:
                        outcomes[index] = ToolOutcome(
                            first.status, first.summary,
                            f"{first.content}\n\n[identical to an earlier call in this batch; it ran once]",
                            dict(first.payload), first.error_code,
                        )
                elif duplicate[index]:
                    outcomes[index] = duplicate_outcome(index)
                elif repeated[index] is not None:
                    outcomes[index] = repeated[index]
                elif error is None:
                    outcomes[index] = invoke(index)
                index += 1
                continue
            run_end = index
            while run_end < len(prepared) and eligible[run_end]:
                run_end += 1
            run_indexes = list(range(index, run_end))
            if len(run_indexes) > 1:
                has_subagent_calls = any(
                    is_subagent_delegation(prepared[i][1])
                    or (
                        not (callable(is_read_only) and is_read_only(prepared[i][1]))
                        and is_concurrency_safe(prepared[i][1])
                    )
                    for i in run_indexes
                )
                batch_max_workers = MAX_PARALLEL_SUBAGENT_TOOLS if has_subagent_calls else MAX_PARALLEL_TOOLS
                with ThreadPoolExecutor(max_workers=min(len(run_indexes), batch_max_workers)) as pool:
                    futures = {
                        i: pool.submit(contextvars.copy_context().run, invoke, i)
                        for i in run_indexes
                    }
                    for i, future in futures.items():
                        try:
                            outcomes[i] = future.result()
                        except Exception as error:  # noqa: BLE001 - preserve per-tool failure parity
                            if is_persistence_error(error):
                                outcomes[i] = transient_persistence_outcome(prepared[i][1])
                            else:
                                message = f"{type(error).__name__}: {error}"
                                outcomes[i] = ToolOutcome("failed", f"{prepared[i][1]} falhou", message[:12_000], {}, "TOOL_FAILED")
            else:
                outcomes[index] = invoke(index)
            index = run_end

        with self._toolset_state_lock:
            results: list[dict[str, object]] = []
            for index, (call_id, name, arguments, error) in enumerate(prepared):
                if error is not None:
                    self.counters.note_call(name, {}, "failed")
                    sig = f"{name}:<invalid_json>"
                    self._consecutive_tool_failures[sig] = self._consecutive_tool_failures.get(sig, 0) + 1
                    self._life(turn, "tool_finished", tool_name=name, invocation_id=call_id, status="failed", summary=error, error_code="INVALID_ARGUMENTS", tool_arguments={})
                    results.append({"id": call_id, "name": name, "status": "failed", "content": error, "error_code": "INVALID_ARGUMENTS"})
                    continue
                outcome = outcomes[index]
                self.counters.note_call(name, arguments, outcome.status)
                try:
                    self.ledger.note_tool_outcome(name, arguments, outcome.status)
                except Exception:  # noqa: BLE001 - observation never breaks a turn
                    pass
                self._absorb_contract(outcome)
                self._absorb_verification(name, outcome)
                sig = self._signature(name, arguments)
                if outcome.status == "succeeded":
                    self._consecutive_tool_failures.clear()
                elif first_index[index] is None and outcome.error_code not in POLICY_REFUSAL_CODES:
                    # A refusal that waits on a person (production confirmation, a denied permission, plan mode) is not a
                    # broken tool: counting it ended the turn and took every tool away from the model mid-answer.
                    self._consecutive_tool_failures[sig] = self._consecutive_tool_failures.get(sig, 0) + 1
                if outcome.status == "succeeded":
                    # Any successful call (a Read of the path, a write, a command...)
                    # changes the state the earlier failure depended on, so an
                    # identical retry is allowed again; only back-to-back repeats of
                    # a failing call are short-circuited.
                    self._failed_signatures.clear()
                elif (
                    outcome.status == "failed"
                    and not duplicate[index]
                    and not outcome.payload.get("transient")
                    and outcome.error_code != "READ_IN_SAME_BATCH"
                    and outcome.error_code not in POLICY_REFUSAL_CODES
                ):
                    self._failed_signatures[sig] = outcome.content
                _defer_native_handoff_finish = bool(
                    getattr(self, "_native_handles_browser_handoff", False)
                    and isinstance(outcome.payload, Mapping)
                    and outcome.payload.get("waiting_human_handoff")
                )
                if not _defer_native_handoff_finish:
                    self._life(
                        turn, "tool_finished", tool_name=name, invocation_id=call_id, status=outcome.status,
                        summary=outcome.summary, error_code=outcome.error_code, tool_payload=dict(outcome.payload),
                        tool_arguments=dict(arguments) if isinstance(arguments, Mapping) else {}, tool_content=outcome.content,
                    )
                if preflight_outcomes[index] is None:
                    self._hooks(turn, "PostToolUse", tool_name=name, status=outcome.status)
                outcome_data = getattr(outcome, "data", None)
                read_path = (
                    str(outcome_data["path"])
                    if name == "read_file"
                    and outcome.status == "succeeded"
                    and isinstance(outcome_data, Mapping)
                    and not outcome_data.get("unchanged")
                    and outcome_data.get("path")
                    else None
                )
                read_key_meta: tuple[object, object, object] | None = None
                read_full_meta: bool | None = None
                read_sha_meta: str | None = None
                mutated_path_meta: str | None = None
                if name == "read_file" and outcome.status == "succeeded":
                    raw_r_path = str(
                        read_path
                        or (outcome_data.get("path") if isinstance(outcome_data, Mapping) else None)
                        or outcome.payload.get("path")
                        or arguments.get("path")
                        or arguments.get("file_path")
                        or ""
                    )
                    norm_fn = getattr(self.toolset, "read_key", None)
                    norm_r_path = (norm_fn(raw_r_path) if callable(norm_fn) and raw_r_path else None) or raw_r_path
                    norm_r_path = str(norm_r_path).replace("\\", "/")
                    if norm_r_path:
                        if not read_path and not (isinstance(outcome_data, Mapping) and outcome_data.get("unchanged")):
                            read_path = norm_r_path
                        arg_off = arguments.get("offset")
                        arg_lim = arguments.get("limit")
                        eff_off = (
                            int(arg_off)
                            if isinstance(arg_off, int) and not isinstance(arg_off, bool)
                            else int(outcome.payload.get("first_line") or 1)
                        )
                        eff_lim = (
                            int(arg_lim)
                            if isinstance(arg_lim, int) and not isinstance(arg_lim, bool)
                            else (int(outcome.payload.get("returned_lines") or outcome.payload.get("lines_read") or 0) or None)
                        )
                        read_key_meta = (norm_r_path, eff_off, eff_lim)
                        first_ln = int(outcome.payload.get("first_line") or outcome.payload.get("start_line") or eff_off or 1)
                        last_ln = int(outcome.payload.get("end_line") or outcome.payload.get("last_line") or 0)
                        total_ln = int(outcome.payload.get("total_lines") or outcome.payload.get("line_count") or 0)
                        trunc = bool(outcome.payload.get("truncated") or outcome.payload.get("truncated_by_chars"))
                        if not trunc and first_ln <= 1 and (total_ln <= 0 or last_ln >= total_ln) and arg_lim is None:
                            read_full_meta = True
                        elif not trunc and first_ln <= 1 and total_ln > 0 and last_ln >= total_ln and isinstance(arg_lim, int) and arg_lim >= total_ln:
                            read_full_meta = True
                        else:
                            read_full_meta = False
                        read_sha_meta = hashlib.sha256(str(outcome.content or "").encode("utf-8")).hexdigest()
                elif name in {"edit_file", "write_file", "notebook_edit"} and outcome.status == "succeeded":
                    raw_m_path = str(
                        outcome.payload.get("path")
                        or arguments.get("path")
                        or arguments.get("file_path")
                        or arguments.get("notebook_path")
                        or ""
                    )
                    norm_fn = getattr(self.toolset, "read_key", None)
                    norm_m_path = (norm_fn(raw_m_path) if callable(norm_fn) and raw_m_path else None) or raw_m_path
                    norm_m_path = str(norm_m_path).replace("\\", "/")
                    if norm_m_path:
                        mutated_path_meta = norm_m_path
                res_entry: dict[str, object] = {
                    "id": call_id, "name": name, "status": outcome.status,
                    "content": outcome.content, "images": list(outcome.images or []),
                    "wait_for_user": bool(outcome.payload.get("wait_for_user")),
                    "waiting_human_handoff": bool(outcome.payload.get("waiting_human_handoff")),
                    "handoff_request_id": outcome.payload.get("handoff_request_id"),
                    "handoff_kind": outcome.payload.get("handoff_kind"),
                    "error_code": outcome.error_code,
                    "read_path": read_path,
                }
                if outcome.payload.get("waiting_human_handoff"):
                    res_entry["tool_payload"] = dict(outcome.payload)
                if read_key_meta is not None:
                    res_entry["read_key"] = read_key_meta
                    res_entry["read_full"] = bool(read_full_meta)
                    res_entry["read_sha"] = read_sha_meta
                if mutated_path_meta is not None:
                    res_entry["mutated_path"] = mutated_path_meta
                results.append(res_entry)
            self._emit(
                HookEvent.POST_TOOL_BATCH,
                tool_calls=[
                    {"tool_name": _public_tool_name(str(item.get("name") or "")), "tool_use_id": str(item.get("id") or ""), "status": str(item.get("status") or "")}
                    for item in results
                ],
            )
            return results

    def _report_quota_error(self, turn: Mapping[str, object], exc: BaseException) -> None:
        if not callable(self.quota_error_sink):
            return
        err_status = getattr(exc, "status_code", None)
        err_kind = getattr(exc, "error_kind", None)
        if not (
            err_status == 429
            or str(getattr(err_kind, "value", err_kind) or "").lower() == "rate_limited"
        ):
            return
        try:
            self.quota_error_sink(
                str(turn.get("provider") or ""),
                retry_after_seconds=getattr(exc, "retry_after_seconds", None),
                message=str(exc),
                resets_at=getattr(exc, "resets_at", None),
            )
        except TypeError:
            try:
                self.quota_error_sink(
                    str(turn.get("provider") or ""),
                    retry_after_seconds=getattr(exc, "retry_after_seconds", None),
                    message=str(exc),
                )
            except Exception:  # noqa: BLE001
                pass
        except Exception:  # noqa: BLE001
            pass

    def _load(self, turn_id: str) -> dict[str, object]:
        if hasattr(self.store, "load"):
            return self.store.load(turn_id)
        if hasattr(self.store, "get_turn"):
            return self.store.get_turn(turn_id)
        raise LookupError("turn store cannot load a turn")

    @staticmethod
    def _is_live_or_friend(turn: Mapping[str, object]) -> bool:
        if bool(turn.get("live_mode")):
            return True
        if str(turn.get("initiator_kind") or "person").strip().lower() == "pulse":
            return False
        mode = str(turn.get("conversation_mode") or turn.get("mode") or "").strip().lower()
        return mode in {"friend", "pulse"}

    @staticmethod
    def _is_live_voice(turn: Mapping[str, object]) -> bool:
        if turn.get("live_mode") is False:
            return False
        if bool(turn.get("live_mode")):
            return True
        if str(turn.get("initiator_kind") or "person").strip().lower() == "pulse":
            return False
        mode = str(turn.get("conversation_mode") or turn.get("mode") or "").strip().lower()
        return mode in {"friend", "pulse"}

    def _is_mutating_tool_name(self, name: str) -> bool:
        if self.toolset is None:
            return True
        is_mutating_fn = getattr(self.toolset, "is_mutating", None)
        if callable(is_mutating_fn):
            return bool(is_mutating_fn(name))
        is_ro_fn = getattr(self.toolset, "is_read_only", None)
        if callable(is_ro_fn):
            return not bool(is_ro_fn(name)) and name not in {"run_subagent", "ask_agent", "check_subagent"}
        return True

    @staticmethod
    def _rehydrate_assistant_speak(message: dict[str, object]) -> dict[str, object]:
        if message.get("role") != "assistant":
            return message
        content = message.get("content")
        if not isinstance(content, str) or not content.strip() or "<speak>" in content:
            return message
        stripped = content.lstrip()
        leading_ws = content[: len(content) - len(stripped)]
        paragraphs = stripped.split("\n\n")
        speakable_paras: list[str] = []
        remainder_paras: list[str] = []
        for idx, para in enumerate(paragraphs):
            p_strip = para.strip()
            if not p_strip:
                continue
            if p_strip.startswith(("```", "#", "|", "- ", "* ", "• ")):
                remainder_paras = paragraphs[idx:]
                break
            speakable_paras.append(p_strip)
        if not speakable_paras:
            return message
        spoken_block = "\n\n".join(speakable_paras)
        rehydrated = f"{leading_ws}<speak>{spoken_block}</speak>"
        if remainder_paras:
            tail = "\n\n".join(remainder_paras)
            rehydrated = f"{rehydrated}\n\n{tail}"
        return {**message, "content": rehydrated}

    def _emit_speak_events(
        self,
        turn: dict[str, object],
        parser: SpeakStreamParser | None,
        result: SpeakParseResult,
        *,
        iteration: int,
        state: _SpeakState,
    ) -> str:
        if result.speak_opened:
            state.iteration_had_speak = True
            state.pending_retraction = False
            self._record_speak_event(
                turn,
                AgentActivityEventType.SPEAK_BLOCK_STARTED,
                "Iniciando fala em voz alta",
                {
                    "iteration": iteration,
                    "block_index": max(0, (parser.speak_blocks_count - 1) if parser else 0),
                },
            )
        if result.speak_delta:
            state.iteration_had_speak = True
            self._record_speak_event(
                turn,
                AgentActivityEventType.SPEAK_DELTA,
                "Delta de fala",
                {"delta": result.speak_delta, "iteration": iteration},
            )
        for chunk in result.chunks:
            state.iteration_had_speak = True
            if not result.used_zero_speak_fallback:
                state.pending_retraction = False
            self._record_speak_event(
                turn,
                AgentActivityEventType.SPEAK_CHUNK_READY,
                chunk.clean_text[:120] or "Chunk de fala pronta",
                {
                    "chunk_index": chunk.chunk_index,
                    "block_index": chunk.block_index,
                    "text": chunk.clean_text,
                    "raw_text": chunk.raw_tts_text,
                    "clean_text": chunk.clean_text,
                    "tts_text": chunk.tts_text,
                    "raw_tts_text": chunk.raw_tts_text,
                    "normalized_text": chunk.normalized_text,
                    "boundary_kind": chunk.boundary_kind,
                    "is_first_in_block": chunk.is_first_in_block,
                    "is_last_in_block": chunk.is_last_in_block,
                    "inline_markers": list(chunk.inline_markers),
                    "used_zero_speak_fallback": result.used_zero_speak_fallback,
                    "iteration": iteration,
                },
            )
        if result.speak_closed:
            self._record_speak_event(
                turn,
                AgentActivityEventType.SPEAK_FINISHED,
                "Fala concluída",
                {
                    "iteration": iteration,
                    "blocks_count": parser.speak_blocks_count if parser else 0,
                    "used_zero_speak_fallback": result.used_zero_speak_fallback,
                },
            )
        return result.visual_delta

    def _emit_optimistic_lie_retraction(
        self,
        turn: dict[str, object],
        state: _SpeakState,
    ) -> None:
        if not state.pending_retraction:
            return
        state.pending_retraction = False
        retraction_text = "Atenção: houve uma falha ao executar a ação. Veja o detalhe na tela."
        self._record_speak_event(
            turn,
            AgentActivityEventType.SPEAK_CHUNK_READY,
            retraction_text,
            {
                "chunk_index": 0,
                "block_index": 999,
                "clean_text": retraction_text,
                "tts_text": retraction_text,
                "raw_tts_text": retraction_text,
                "normalized_text": retraction_text,
                "boundary_kind": "retraction",
                "is_first_in_block": True,
                "is_last_in_block": True,
                "inline_markers": [],
                "optimistic_lie_retraction": True,
            },
        )
        self._record_speak_event(
            turn,
            AgentActivityEventType.SPEAK_FINISHED,
            "Retratação de falha concluída",
            {"optimistic_lie_retraction": True},
        )

    def _record_speak_event(
        self,
        turn: dict[str, object],
        event_type: AgentActivityEventType,
        summary: str,
        payload: dict[str, object],
    ) -> None:
        recorder = getattr(self.store, "record", None)
        if callable(recorder):
            try:
                recorder(turn, event_type, summary, payload)
                return
            except Exception:  # noqa: BLE001
                pass
        self._life(turn, event_type.value, summary=summary, **payload)

    _TRANSITION_LIFECYCLE_STATES = frozenset({
        "waiting_tool",
        "waiting_model",
        "waiting_subagents",
        "waiting_user",
        "waiting_user_in_turn",
        "waiting_browser_handoff",
        "retrying",
        "provider_waiting",
        "thinking",
        "finalizing",
        "completed",
        "failed",
        "cancelled",
    })

    @staticmethod
    def _call_turn_heartbeat(store: object, turn: dict[str, object]) -> bool:
        hb = getattr(store, "heartbeat", None)
        if not callable(hb):
            return False
        # Avoid calling PostgresChatStore.heartbeat(component: str) or proxies wrapping it.
        code = getattr(hb, "__code__", None)
        if code is not None:
            arg_names = code.co_varnames[: code.co_argcount]
            param_names = arg_names[1:] if getattr(hb, "__self__", None) is not None else arg_names
            if param_names and param_names[0] == "component":
                return False
        hb(turn)
        return True

    def _life(self, turn: dict[str, object], state: str, **payload: object) -> None:
        last_state = getattr(self, "_last_lifecycle_state", None)
        if state == "running" and not payload:
            if last_state == "running":
                self._call_turn_heartbeat(self.store, turn)
                return
            self._last_lifecycle_state = "running"
        elif state == "running":
            self._last_lifecycle_state = "running"
        elif state in self._TRANSITION_LIFECYCLE_STATES:
            self._last_lifecycle_state = state
        if hasattr(self.store, "lifecycle"):
            self.store.lifecycle(turn, state, **payload)

    def _emit_stream_resuming(
        self,
        turn: dict[str, object],
        *,
        attempt: int,
        max_attempts: int,
        end_reason: str | None,
    ) -> None:
        resume_summary = f"Conexão com o modelo caiu; retomando ({attempt}/{max_attempts})"
        payload: dict[str, object] = {
            "state": "stream_resuming",
            "stream_resuming": True,
            "attempt": attempt,
            "max_attempts": max_attempts,
            "end_reason": end_reason,
        }
        self._life(
            turn,
            "stream_resuming",
            attempt=attempt,
            max_attempts=max_attempts,
            end_reason=end_reason,
            summary=resume_summary,
        )
        session = getattr(self.store, "_session", None)
        is_subagent = bool(turn.get("is_subagent")) or (
            hasattr(self.store, "text") and hasattr(self.store, "agent_id")
        )
        if session is not None and hasattr(session, "_record"):
            try:
                actor = getattr(self.store, "agent_id", None) or getattr(session, "main_agent_id", "main")
                event_type = (
                    AgentActivityEventType.TOOL_PROGRESSED
                    if is_subagent
                    else AgentActivityEventType.TURN_STARTED
                )
                parent_of = getattr(session, "_parent_of", None)
                parent_id = parent_of(actor) if is_subagent and callable(parent_of) else None
                session._record(
                    event_type,
                    resume_summary,
                    payload,
                    agent_id=actor,
                    parent_agent_id=parent_id,
                )
                return
            except Exception:  # noqa: BLE001
                pass
        recorder = getattr(self.store, "record", None)
        if callable(recorder):
            try:
                recorder(turn, AgentActivityEventType.TURN_STARTED, resume_summary, payload)
            except Exception:  # noqa: BLE001
                pass

    def _effect_started(self, turn: dict[str, object], *, kind: str, invocation_ref: str, request_ref: str) -> str | None:
        recorder = getattr(self.store, "effect_started", None)
        effect_id: str | None = None
        if callable(recorder):
            effect_id = recorder(turn, kind=kind, invocation_ref=invocation_ref, request_ref=request_ref)
        if str(kind).upper() == "TOOL":
            with self._tool_effects_lock:
                if effect_id is None:
                    self._local_effect_seq += 1
                    effect_id = f"_local_effect:{self._local_effect_seq}"
                self._in_flight_tool_effects[str(effect_id)] = invocation_ref
        return effect_id

    def _effect_finished(
        self,
        turn: dict[str, object],
        effect_id: str | None,
        *,
        state: str,
        result_ref: str | None = None,
        error_code: str | None = None,
        private_result: Mapping[str, object] | None = None,
    ) -> None:
        if effect_id is not None:
            with self._tool_effects_lock:
                inv_ref = self._in_flight_tool_effects.pop(str(effect_id), None)
                if str(state).upper() == "UNKNOWN":
                    self._unknown_tool_effects[str(effect_id)] = inv_ref or str(effect_id)
                else:
                    self._unknown_tool_effects.pop(str(effect_id), None)
        recorder = getattr(self.store, "effect_finished", None)
        if callable(recorder) and effect_id is not None and not str(effect_id).startswith("_local_effect:"):
            recorder(
                turn, effect_id=effect_id, state=state, result_ref=result_ref,
                error_code=error_code, private_result=private_result,
            )

    def _has_unresolved_tool_effects(self, turn: Mapping[str, object]) -> bool:
        with self._tool_effects_lock:
            if self._in_flight_tool_effects or self._unknown_tool_effects:
                return True
        checker = getattr(self.store, "has_unresolved_tool_effects", None)
        if callable(checker):
            try:
                if bool(checker(turn)):
                    return True
            except Exception:
                return True
        if self.reconciliation_required(turn):
            return True
        return False

    def _emit(self, name: HookEvent, **payload: object):
        bus = getattr(self, "lifecycle", None)
        if bus is None:
            return None
        try:
            return bus.emit(name, **payload)
        except Exception:  # noqa: BLE001 - lifecycle never breaks a turn
            return None

    def _hooks(self, turn: Mapping[str, object], event: str, **payload: object) -> None:
        """Notify plugin hooks and surface their result. Never raises, never influences the turn."""
        if self.hook_engine is None:
            return
        try:
            outcomes = self.hook_engine.dispatch(user_id=str(turn.get("user_id") or ""), event=event, payload=dict(payload))
        except Exception:  # noqa: BLE001 - a hook never breaks the turn
            return
        for outcome in outcomes or ():
            summary = (getattr(outcome, "stdout", "") or "").strip() or getattr(outcome, "detail", "") or (getattr(outcome, "stderr", "") or "").strip()
            self._life(
                turn, "plugin_hook", hook_id=getattr(outcome, "hook_id", ""), hook_event=event,
                status=getattr(outcome, "status", ""), summary=summary[:2000],
            )

    def _advance_phase(self, turn: dict[str, object], results: list[dict[str, object]]) -> None:
        """Move the turn along, on evidence rather than on the model's say-so.

        Three things advance a phase: the agent committed to a contract, it
        reported a verification result, or the phase ran out of budget.
        Running out of budget never fails the turn -- it hands what exists to
        the next stage, which is the difference between an agent that stops
        usefully and one that stops at ITERATION_LIMIT with nothing to show.
        """
        if self.phases is None:
            return
        previous = self.phases.current
        wrote_contract = any(
            str(result.get("name")) == "write_contract" and str(result.get("status")) == "succeeded"
            for result in results
        )
        verification = self._pending_verification
        self._pending_verification = None
        if verification is not None and self.phases.current is Phase.VERIFY:
            # An explicit verification result is never "flailing": it is
            # exactly the work this phase exists to produce.
            self.phases.note_iteration(len(results), productive=True)
            if bool(verification.get("passed")):
                self._verified_at_change_events = self._toolset_change_events()
                self.phases.force_respond()
            elif self._verify_repair_rounds < MAX_VERIFY_REPAIR_ROUNDS:
                self._verify_repair_rounds += 1
                self.phases.force_execute()
                self._phase_transition_note = _repair_message(str(verification.get("findings") or ""))
            else:
                # Out of repair rounds: stop asking the model to fix it again
                # and let it answer, with whatever it last reported broken.
                self._verified_at_change_events = self._toolset_change_events()
                self.phases.force_respond()
                self._phase_transition_note = (
                    "[Sistema] O limite de rodadas de correção foi atingido. Responda agora informando "
                    "claramente o que permanece quebrado ou não verificado."
                )
            if self.phases.current is not previous:
                self._failed_signatures.clear()
                self._life(turn, "phase_changed", phase=str(self.phases.current), previous_phase=str(previous))
            return
        is_mutating = getattr(self.toolset, "is_mutating", None)
        productive = wrote_contract or any(
            str(result.get("status")) == "succeeded" and callable(is_mutating) and is_mutating(str(result.get("name")))
            for result in results
        )
        self.phases.note_iteration(len(results), productive=productive)
        self.phases.observe(wrote_contract=wrote_contract)
        if self.phases.current is Phase.EXECUTE and self.contract is None:
            # PLAN ended without a usable contract. A model too weak to fill
            # the schema still has to be able to work, so the request itself
            # becomes the contract rather than the turn stalling.
            self.contract = synthesize_contract(self._first_request_text)
        if self.phases.current is Phase.EXECUTE and self.contract is not None:
            self._apply_elastic_execute_budget()
        if self.phases.current is not previous:
            self._failed_signatures.clear()
            self._life(turn, "phase_changed", phase=str(self.phases.current), previous_phase=str(previous))

    def _apply_elastic_execute_budget(self) -> None:
        """Recomputed from the fixed default every time: see ``_elastic_execute_budget``."""
        if self.phases is None or self.contract is None:
            return
        self.phases.budgets[Phase.EXECUTE] = _elastic_execute_budget(self.contract, DEFAULT_PHASE_BUDGETS[Phase.EXECUTE])

    def _toolset_change_events(self) -> int:
        getter = getattr(self.toolset, "change_events", None)
        return getter() if callable(getter) else 0

    def _get_verification_gate(self):
        if self.verification_gate is None:
            from .verification_gate import VerificationGate

            self.verification_gate = VerificationGate(settings=self.effective_settings)
        return self.verification_gate

    def _code_verification(self, turn: Mapping[str, object]) -> str | None:
        if turn.get("is_subagent"):
            from .verification_gate import should_include_subagent_in_gate

            if not should_include_subagent_in_gate(turn, self.effective_settings):
                return None
        if not (getattr(self.toolset, "_code_mode_active", False) or turn.get("code_mode") == "code"):
            return None
        status_fn = getattr(self.toolset, "code_verification_status", None)
        if not callable(status_fn):
            return None
        try:
            return status_fn()
        except Exception:
            return None

    def _needs_verification(self) -> bool:
        """Whether the turn owes a VERIFY pass before it may answer.

        Independent of Code mode: any turn that changed the workspace and has
        not yet had those changes checked is subject to this, which is what
        makes the contract's acceptance criteria mean something in the
        ordinary case, not only when Code mode is explicitly on.
        """
        if self.toolset is None or self.phases is None:
            return False
        if self.phases.current in (Phase.VERIFY, Phase.RESPOND):
            return False
        return self._toolset_change_events() > self._verified_at_change_events

    def _absorb_verification(self, name: str, outcome: object) -> None:
        """Capture a verification result the moment the tool produces it.

        Mirrors ``_absorb_contract``: ``report_verification`` knows nothing
        about phases, it only returns whether things hold; this is where that
        takes effect, consumed once by ``_advance_phase``.
        """
        if name != "report_verification" or getattr(outcome, "status", None) != "succeeded":
            return
        payload = getattr(outcome, "payload", None)
        if isinstance(payload, Mapping):
            self._pending_verification = payload
            self._last_verification_payload = dict(payload)
            passed = bool(payload.get("passed"))
            self._last_verification_passed = passed
            if callable(self._on_verification):
                try:
                    self._on_verification(passed)
                except Exception:  # noqa: BLE001 - memory promotion hook never breaks a turn
                    pass

    def _absorb_contract(self, outcome: object) -> None:
        """Adopt a contract the planning tool just produced, or count a refusal.

        ``write_contract`` deliberately knows nothing about the runtime; it
        returns the parsed contract on its payload and this is where it takes
        effect. Repeated rejections are counted so a model that cannot fill
        the schema still ends up with a workable contract instead of looping
        on the same validation error.
        """
        if getattr(outcome, "error_code", None) == "INVALID_CONTRACT":
            self._rejected_contracts += 1
            return
        payload = getattr(outcome, "payload", None)
        if not isinstance(payload, Mapping):
            return
        raw = payload.get("contract")
        if not isinstance(raw, Mapping):
            return
        try:
            self.contract = parse_contract(raw)
        except ContractError:
            return
        self._rejected_contracts = 0

    def _record_step(self, turn: dict[str, object], *, kind: str, payload: Mapping[str, object], **fields: object) -> None:
        """Append one step to the durable transcript, if the store keeps one.

        A store without the method (every in-memory test double, and the
        subagent view, whose trajectory is not the conversation's) simply
        records nothing, and a failure costs the next turn some context
        rather than costing this turn its run.
        """
        recorder = getattr(self.store, "record_step", None)
        if not callable(recorder):
            return
        try:
            recorder(turn, kind=kind, payload=payload, **fields)
        except Exception:  # noqa: BLE001 - the transcript never breaks a turn
            pass

    def _settle_quality(self, turn: Mapping[str, object], outcome: str, error_code: str | None = None) -> None:
        """Settle this turn exactly once, at its terminal: efficiency row and learning.

        Recovery can drive a turn to a terminal state more than once, and the
        row must describe the turn rather than the number of attempts, so the
        first terminal wins. Committing what the turn learned shares that same
        exactly-once gate deliberately: both are terminal-settlement side
        effects, and neither must depend on whether the store implements
        ``record_quality`` -- a test double without one still learns.
        """
        if self._quality_recorded:
            return
        self._quality_recorded = True
        if outcome in {"completed", "completed_with_caveats"}:
            self._commit_learning("project" if turn.get("project_id") else "user")
            if callable(self._on_completed):
                try:
                    self._on_completed()
                except Exception:  # noqa: BLE001 - after-turn work never changes the turn
                    pass
        recorder = getattr(self.store, "record_quality", None)
        if not callable(recorder):
            return
        started = self._started_at or self.clock()
        try:
            recorder(
                turn,
                counters=self.counters.as_row(),
                outcome=outcome,
                error_code=error_code,
                duration_ms=int((self.clock() - started).total_seconds() * 1000),
            )
        except Exception:  # noqa: BLE001 - telemetry never breaks a turn
            pass

    def _commit_learning(self, scope: str) -> None:
        """Hand what this turn taught to whoever knows how to store it.

        Runs once, after the answer has already been delivered, and only for
        a turn that actually reached a terminal state. The runtime deliberately
        does not know what a memory store is: the sink is supplied by the
        session, which owns that dependency.
        """
        if self._learning_committed or self._learning_sink is None:
            return
        self._learning_committed = True
        try:
            learned = self.ledger.mechanical_memories(scope)
            if learned:
                self._learning_sink(learned)
        except Exception:  # noqa: BLE001 - learning never breaks a turn
            pass

    def _run_shell_command(self, turn: dict[str, object]) -> AgenticRunResult:
        """`!command` (W7): one Bash call through the ordinary tool path (hooks, permissions, checkpoints, the tool's
        card), then the turn ends with the output as the answer, so later turns see it in the history."""
        import json as _json

        from .tools.public_names import public_name

        command = str(self.shell_command or "").strip()
        if not command:
            self.store.delta(turn, "Nenhum comando para executar.")
            self._life(turn, "completed")
            self.store.finish(turn)
            self._settle_quality(turn, "completed")
            return AgenticRunResult("completed", 0, 0, "EMPTY_SHELL_COMMAND")
        if self.cancelled(turn):
            return self._cancel(turn, 0, 0)
        name = public_name("run_command") if self._names is not None else "run_command"
        call_id = f"shell_{str(turn.get('turn_id') or '')[-12:]}"
        results = self._run_toolset(turn, [{"id": call_id, "name": name, "arguments": _json.dumps({"command": command})}])
        result = results[0] if results else {"status": "failed", "content": "", "error_code": "TOOL_FAILED"}
        output = str(result.get("content") or "").strip()
        if len(output) > 12_000:
            output = output[:12_000] + "\n[saída truncada]"
        fence = "````" if "```" in output else "```"
        if result.get("status") == "succeeded":
            self.store.delta(turn, f"{fence}\n{output or '(sem saída)'}\n{fence}")
        else:
            self.store.delta(turn, f"O comando não rodou: {output[:2_000] or result.get('error_code') or 'falhou'}")
        if self.cancelled(turn):
            return self._cancel(turn, 1, 1)
        self._life(turn, "completed")
        self.store.finish(turn)
        self._settle_quality(turn, "completed")
        return AgenticRunResult("completed", 1, 1, None if result.get("status") == "succeeded" else str(result.get("error_code") or "TOOL_FAILED"))

    def _run_pipeline(self, turn: dict[str, object]) -> AgenticRunResult:
        """`/pipeline <run>`: the engine of agentos.pipelines runs the journal run through the ports the host builds;
        this turn only answers with the summary (no model runs, so no step output enters the history)."""
        from agentos.pipelines.session_adapter import run_pipeline_turn

        from .tools.public_names import public_name

        tool = public_name("run_command") if self._names is not None else "run_command"

        def run_tool(calls: list[dict[str, str]]) -> list[dict[str, object]]:
            self._failed_signatures.clear()  # the same gate command twice in a loop is not a "repeated failed call"
            return self._run_toolset(turn, calls)

        done = run_pipeline_turn(
            self.pipeline_host, self.pipeline_request, turn, run_tool=run_tool, tool_name=tool,
            cancelled=lambda: bool(self.cancelled(turn)), changed_paths=getattr(self.toolset, "changed_paths", None),
        )
        self.store.delta(turn, done.markdown)
        if done.state == "cancelled" or self.cancelled(turn):
            return self._cancel(turn, 0, 0)
        if done.state == "failed":
            return self._fail(turn, done.error_code or "PIPELINE_FAILED", 0, 0)
        self._life(turn, "completed")
        self.store.finish(turn)
        self._settle_quality(turn, "completed")
        return AgenticRunResult(done.state, 0, 0, done.error_code)

    def _run_manual_compaction(self, turn: dict[str, object]) -> AgenticRunResult:
        """/compact: summarize the whole conversation into a boundary, then end the turn."""
        marker = getattr(self.store, "mark_command_turn", None)
        if callable(marker):
            try:
                marker(turn)
            except Exception:  # noqa: BLE001 - an unmarked command turn only costs history space
                pass
        messages = [dict(item) for item in self.store.history_for_turn(turn)]
        if messages and str(messages[-1].get("content") or "").startswith("/compact"):
            messages = messages[:-1]
        self._pinned_index = None
        instructions = str(self.compact_request or "").strip()
        compacted = len(messages) >= 2 and self._run_compaction(
            messages, turn, keep_units=0, trigger="manual", custom_instructions=instructions,
        )
        if compacted:
            info = self._last_compaction or {}
            self.store.delta(turn, f"Conversa compactada: cerca de {info.get('pre_tokens', 0)} → {info.get('post_tokens', 0)} tokens.")
            if self.context_reporting:
                # Without a fresh measurement the meter keeps the pre-compaction figure until the next message.
                try:
                    schemas = self._tool_schemas(turn)
                    if self._names is not None:
                        schemas = self._names.schemas_out(schemas)
                except Exception:  # noqa: BLE001 - the meter is best effort
                    schemas = []
                self._life(turn, "context_updated", **self._context_usage(messages, self._request_messages(messages), schemas))
        elif self._last_compaction_block:
            self.store.delta(turn, f"⚠️ A compactação foi bloqueada por um hook: {self._last_compaction_block}")
        else:
            self.store.delta(turn, "Ainda não há histórico suficiente para compactar.")
        self._life(turn, "completed")
        self.store.finish(turn)
        self._settle_quality(turn, "completed")
        return AgenticRunResult("completed", 0, 0, None if compacted else "NOTHING_TO_COMPACT")

    def _pause_for_safety(self, turn: dict[str, object], iteration: int, actions: int) -> AgenticRunResult:
        """The safety ceiling ends the turn the way a question does: the person decides whether it goes on."""
        limit = self.limits.safety_max_tool_rounds
        self.store.delta(
            turn,
            f"\n\n⏸ Pausei depois de {limit} rodadas de ferramentas (limite de segurança `safetyMaxToolRounds`). "
            "Responda \"continuar\" para eu seguir de onde parei.",
        )
        self._life(turn, "waiting_user")
        self._emit(HookEvent.STOP, stop_hook_active=False, stop_reason="safety_max_tool_rounds", last_assistant_message="")
        # The stored turn must read waiting_user (only that code maps to it in the store); the
        # result keeps SAFETY_TOOL_ROUNDS as the reason.
        self.store.finish(turn, code="WAITING_USER")
        self._settle_quality(turn, "waiting_user", "SAFETY_TOOL_ROUNDS")
        return AgenticRunResult("waiting_user", iteration, actions, "SAFETY_TOOL_ROUNDS")

    def _fail(
        self,
        turn: dict[str, object],
        code: str,
        iteration: int,
        actions: int,
        *,
        message: str | None = None,
        detail: str | None = None,
    ) -> AgenticRunResult:
        self._close_turn_browser_handoffs(turn, new_status="interrupted")
        self._emit(HookEvent.STOP_FAILURE, error_code=code)
        failure_info = detail or message
        if failure_info:
            self._life(turn, "failed", code=code, message=failure_info)
        else:
            self._life(turn, "failed", code=code)
        if message:
            append_fn = getattr(self.store, "append_delta", None)
            if callable(append_fn):
                try:
                    append_fn(turn, message)
                except Exception:
                    pass
        self.store.finish(turn, failed=True, code=code)
        self._settle_quality(turn, "failed", code)
        return AgenticRunResult("failed", iteration, actions, code, message=failure_info)

    def _cancel(self, turn: dict[str, object], iteration: int, actions: int) -> AgenticRunResult:
        self._close_turn_browser_handoffs(turn, new_status="cancelled")
        cancel = getattr(self.provider, "cancel", None)
        if callable(cancel):
            try:
                cancel({"turn_id": turn.get("turn_id"), "execution_id": turn.get("execution_id"), "reason": "turn_cancelled"})
            except Exception:
                pass
        self._life(turn, "cancelled", code="TURN_CANCELLED")
        self.store.finish(turn, failed=True, code="TURN_CANCELLED")
        self._settle_quality(turn, "cancelled", "TURN_CANCELLED")
        return AgenticRunResult("cancelled", iteration, actions, "TURN_CANCELLED")

    @staticmethod
    def _redacted_result(result: Mapping[str, object]) -> str:
        safe = {"status": result.get("status"), "summary": result.get("summary"), "result_ref": result.get("result_ref"), "error_code": result.get("error_code")}
        return str(safe)

    @classmethod
    def _assistant_tool_message(
        cls,
        turn: Mapping[str, object],
        text_parts: list[str],
        calls: Mapping[str, Mapping[str, str]],
        thinking_parts: list[str] | None = None,
        *,
        thinking_signature: str | None = None,
        redacted_thinking: list[str] | None = None,
    ) -> dict[str, object]:
        provider = str(turn.get("provider", "")).lower()
        if provider == "anthropic":
            blocks: list[dict[str, object]] = []
            # With extended thinking on, the signed thinking block must precede the tool calls it led to.
            if thinking_signature:
                blocks.append({"type": "thinking", "thinking": "".join(thinking_parts or []), "signature": thinking_signature})
            for data in redacted_thinking or ():
                blocks.append({"type": "redacted_thinking", "data": data})
            if text_parts:
                blocks.append({"type": "text", "text": "".join(text_parts)})
            for call in calls.values():
                try:
                    arguments = json.loads(call["arguments"])
                except (TypeError, json.JSONDecodeError):
                    arguments = {}
                blocks.append({"type": "tool_use", "id": call["id"], "name": call["name"], "input": arguments})
            return {"role": "assistant", "content": blocks}
        message: dict[str, object] = {
            "role": "assistant",
            "content": "".join(text_parts) or None,
            "tool_calls": [
                {"id": call["id"], "type": "function", "function": {"name": call["name"], "arguments": call["arguments"]}}
                for call in calls.values()
            ],
        }
        if provider == "ollama" and thinking_parts:
            message["thinking"] = "".join(thinking_parts)
        return message

    @classmethod
    def _tool_result_messages(cls, turn: Mapping[str, object], result: Mapping[str, object]) -> list[dict[str, object]]:
        """The tool's result, plus a user message when it carried images.

        Only Anthropic accepts an image inside a tool result, so the image is
        appended as an ordinary user message instead: that is understood by
        every provider this runtime speaks to.
        """
        # A toolset result carries the content the model asked for; the policy
        # path carries only a summary, which is the whole point of that path.
        content = str(result["content"]) if "content" in result else cls._redacted_result(result)
        if str(turn.get("provider", "")).lower() == "anthropic":
            messages: list[dict[str, object]] = [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": str(result.get("id", "")), "content": content}]}]
        else:
            messages = [{"role": "tool", "tool_call_id": str(result.get("id", "")), "content": content}]
        if result.get("read_path"):
            messages[0]["_read_path"] = str(result["read_path"])
        if result.get("read_key") is not None:
            messages[0]["_read_key"] = result["read_key"]
        if "read_full" in result and result.get("read_full") is not None:
            messages[0]["_read_full"] = bool(result["read_full"])
        if result.get("read_sha"):
            messages[0]["_read_sha"] = str(result["read_sha"])
        if result.get("mutated_path"):
            messages[0]["_mutated_path"] = str(result["mutated_path"])
        images = [dict(item) for item in (result.get("images") or ()) if isinstance(item, Mapping)]
        if images:
            messages.append({"role": "user", "_tool_image_result": True, "content": [{"type": "text", "text": cls._image_caption(result, content)}, *images]})
        return messages

    @staticmethod
    def _image_caption(result: Mapping[str, object], content: str) -> str:
        """A browser screenshot is not "a file the user requested"; say what it actually is."""
        if str(result.get("name") or "") not in BROWSER_TOOL_NAMES:
            return "Conteúdo visual do arquivo solicitado:"
        first_line = content.split("\n", 1)[0].strip()
        return f"Captura da página atual ({first_line}):" if first_line else "Captura da página atual:"

    @staticmethod
    def _coerce(event: object) -> NormalizedStreamItem:
        if isinstance(event, NormalizedStreamItem):
            return event
        if isinstance(event, Mapping):
            kind_val = str(event.get("kind") or event.get("type") or "").lower()
            if kind_val == "keepalive":
                return NormalizedStreamItem(StreamKind.KEEPALIVE, int(event.get("sequence") or 1))
            if kind_val == "waiting":
                return NormalizedStreamItem(
                    StreamKind.WAITING,
                    int(event.get("sequence") or 1),
                    queue_position=event.get("queue_position"),
                    queue_limit=event.get("queue_limit"),
                    wait_reason=event.get("wait_reason"),
                )
        event_type = type(event).__name__
        if event_type == "ContentDelta":
            return NormalizedStreamItem(StreamKind.TEXT, int(getattr(event, "sequence", 1)), text=str(getattr(event, "delta", "")))
        if event_type == "ToolCallDelta":
            delta = getattr(event, "delta", "")
            arguments = delta if isinstance(delta, str) else str(getattr(delta, "arguments", delta or ""))
            return NormalizedStreamItem(StreamKind.TOOL_CALL, int(getattr(event, "sequence", 1)), tool_call_id=str(getattr(event, "tool_call_id", "")), arguments_delta=arguments)
        if event_type == "UsageUpdated":
            cost = getattr(getattr(event, "cost", None), "amount", None)
            return NormalizedStreamItem(StreamKind.USAGE, int(getattr(event, "sequence", 1)), usage=getattr(event, "usage", None), cost=cost)
        if event_type == "StreamCompleted":
            outcome = getattr(event, "outcome", None)
            reason = "tool_calls" if type(outcome).__name__ == "ToolCallsRequested" else "stop"
            return NormalizedStreamItem(StreamKind.FINISH, int(getattr(event, "sequence", 1)), finish_reason=reason)
        if event_type == "StreamFailed":
            return NormalizedStreamItem(StreamKind.ERROR, int(getattr(event, "sequence", 1)), error=getattr(event, "error", None))
        if event_type == "StreamCancelled":
            return NormalizedStreamItem(StreamKind.ERROR, int(getattr(event, "sequence", 1)))
        kind = getattr(event, "delta", None)
        if kind is not None:
            return NormalizedStreamItem(StreamKind.TEXT, int(getattr(event, "sequence", 1)), text=str(kind))
        usage = getattr(event, "usage", None)
        if usage is not None:
            return NormalizedStreamItem(StreamKind.USAGE, int(getattr(event, "sequence", 1)), usage=usage)
        raise ValueError("provider returned an unsupported stream event")


__all__ = ["AgenticLimits", "AgenticRunResult", "AgenticTurnRuntime"]


_orig_emit_speak_events = AgenticTurnRuntime._emit_speak_events


def _emit_speak_events_guarded(
    self: AgenticTurnRuntime,
    turn: dict[str, object],
    parser: SpeakStreamParser | None,
    result: SpeakParseResult,
    *,
    iteration: int,
    state: _SpeakState,
) -> str:
    if not self._is_live_voice(turn):
        return result.visual_delta
    return _orig_emit_speak_events(
        self,
        turn,
        parser,
        result,
        iteration=iteration,
        state=state,
    )


AgenticTurnRuntime._emit_speak_events = _emit_speak_events_guarded  # type: ignore[method-assign]
