"""Agent-facing tools for the conversational runtime.

These are deliberately separate from ``agentos.tool_runtime``: that catalog is
built so no adapter output ever crosses the provider boundary, which is exactly
the wrong contract for a chat agent that must *read* what its tools returned.
Here the tool result is the point, so each tool returns bounded, sanitized
content back to the model and, in parallel, emits a public activity event that
the UI renders as a human-readable summary.

Everything the model can touch is confined to one conversation workspace; the
network tool is HTTP(S) only and refuses private address literals.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import base64
from datetime import UTC, datetime
import difflib
import hashlib
from html.parser import HTMLParser
import itertools
from ipaddress import ip_address
import json
import logging
import os
from pathlib import Path
import shlex
import shutil
import socket
import signal
import subprocess
import tempfile
import threading
import time
from uuid import uuid4
from contextlib import contextmanager, nullcontext
from typing import Any, Callable, Collection, Iterable, Iterator, Literal, Mapping
from urllib.parse import urljoin, urlparse, urlsplit, urlunsplit

import httpx

from agentos.reading.extract import extract_text
from agentos.reading.render import ImageTooLarge, normalize_image, render_pdf_pages
from agentos.reading.vision import VisionUnavailable
from .diagnostics import (
    STEP_ORDER,
    changed_line_ranges,
    detect_recipe,
    file_diagnostic_command,
    parse_file_diagnostics,
    summarize_diagnostics,
)
from .agent_context import bind_agent_id, get_current_agent_id
from .call_context import ActiveInvocation
from .workspace import MAX_LIST_DEPTH, MAX_SEARCH_RESULTS, ConversationWorkspace, WorkspaceError
from .models import MAX_USER_QUESTION_ITEMS
from .file_preview import media_type_for
from .lifecycle import HookEvent, LifecycleBus, LifecycleDecision
from .reminders import system_reminder
from .tool_deferral import ALWAYS_LOADED_CODE_TOOLS, CODE_MODE_CORE_TOOLS, FOLLOW_UP_TOOLS
from .tools.public_names import (
    PublicToolNames,
    arguments_in as _public_arguments_in,
    arguments_out as _public_arguments_out,
    canonical_tool_name as _canonical_tool_name,
    classify_tool_name as _classify_tool_name,
    internal_name as _internal_tool_name,
    public_name as _public_tool_name,
    public_text,
)


from agentos.agentic.tools.files import UNREWINDABLE_NOTE
from agentos.agentic.tools.files.read import ReadTools
from agentos.agentic.tools.files.write import WriteTools
from agentos.agentic.tools.files.edit import EditTools
from agentos.agentic.tools.files.notebook import NotebookTools
from agentos.agentic.tools.search.glob import GlobTools
from agentos.agentic.tools.search.grep import GrepTools
from agentos.agentic.tools.orin.search_code import CodeSearchTools
from agentos.agentic.tools.shell.bash import BashTools
from agentos.agentic.tools.shell.confirmation import guard_sensitive_command, needs_confirmation, parse_answer_blocks
from agentos.agentic.tools.shell.publish import publish_actions  # noqa: F401 - re-exported for callers and tests
from agentos.agentic.tools.shell.powershell import PowerShellTools
from agentos.agentic.tools.shell.tasks import ShellTaskTools
from agentos.agentic.tools.orin.working_state import WorkingStateTools
from agentos.agentic.tools.orin.verify import VerifyTools
from agentos.agentic.tools.orin.resolve_findings import ResolveFindingsTools
from agentos.agentic.tools.orin.pipelines import PipelineTools
from agentos.agentic.tools.web.fetch import FetchTools
from agentos.agentic.tools.web.search import WebSearchTools
from agentos.agentic.tools.orin.memory import MemoryTools
from agentos.agentic.tools.orin.skills_admin import SkillTools
from agentos.agentic.tools.orin.disk_skills import DiskSkillTools
from agentos.agentic.tools.mcp.admin import McpTools
from agentos.agentic.tools.orin.plugins_admin import PluginTools
from agentos.agentic.tools.orin.projects import ProjectTools
from agentos.agentic.tools.orin.models_catalog import ModelCatalogTools
from agentos.agentic.tools.planning.todo import TodoTools
from agentos.agentic.tools.planning.tasks import TaskTools
from agentos.agentic.tools.planning.task_claim import TaskClaimTools
from agentos.agentic.tools.planning.plan_mode import PlanModeTools
from agentos.agentic.tools.interaction.ask_user import AskUserTools
from agentos.agentic.tools.agents.agent import AgentTools
from agentos.agentic.tools.agents.team import TeamTools
from agentos.agentic.tools.git.worktree import WorktreeTools
from agentos.agentic.tools.orin.preview import PreviewTools
from agentos.agentic.tools.orin.media import MediaTools
from agentos.agentic.tools.scheduling.cron import CronTools
from agentos.agentic.tools.scheduling.wakeup import WakeupTools
from agentos.agentic.tools.scheduling.monitor import MonitorTools
from agentos.agentic.tools.interaction.notify import NotificationBudget, NotifyTools
from agentos.agentic.tools._shared import (  # noqa: F401 - re-exported for callers and tests
    _netloc, _safe_display_url, sanitize_page_text, _READ_ORDER, ReadFileRecord, TOOLKITS, _checked,
    VERIFICATION_MODES, ContractError, parse_contract, image_block, logger, MAX_TOOL_RESULT_CHARS,
    EXTERNAL_CHANGE_HASH_LIMIT_BYTES, PERMISSION_DENIAL_CODES, _ORIN_AUTHORED_CODES,
    DEFAULT_COMMAND_TIMEOUT_SECONDS, CANCEL_CHECK_SECONDS, MAX_COMMAND_TIMEOUT_SECONDS,
    MAX_COMMAND_OUTPUT_CHARS, FETCH_TIMEOUT_SECONDS, MAX_FETCH_REDIRECTS, _PROCESS_LOG_DIR,
    _PROCESS_MANIFEST_PATH, MAX_PROCESS_LOG_TAIL_CHARS, MAX_TRACKED_PROCESSES,
    DIAGNOSTIC_TIMEOUT_SECONDS, DIAGNOSTIC_DEBOUNCE_SECONDS, MAX_FILE_DIAGNOSTIC_CHARS,
    VERIFY_STEP_TIMEOUT_SECONDS, MAX_VERIFY_STEP_CHARS, SCAFFOLD_RECIPES, _BLOCKED_COMMAND,
    _VERIFICATION_CMD_RE, is_verification_command, _DEV_SERVER_CMD_RE, _SERVER_READY_RE,
    _URL_EXTRACT_RE, _GLOB_IGNORED_DIRS, AgentToolError, _HUNK_HEADER_RE, _MAX_PATCH_HUNKS,
    _MAX_PATCH_LINES, _MAX_PATCH_LINE_CHARS, compute_structured_patch, _PARAM_ALIASES,
    _broker_arguments, coerce_tool_arguments, ToolDefinition, ToolPolicyHints, _safe_public_input, ToolOutcome,
    _schema, _TEXT, _QUESTION_ID, _TextExtractor, _bounded, _bounded_output, _public_url,
    _terminate_pid, _terminate_process_tree, _process_is_running, _append_reminder,
    TRUNCATED_ARGUMENTS_MESSAGE, MALFORMED_ARGUMENTS_MESSAGE, parse_arguments,
    _RepairBudgetExhausted, _ToolArgumentReader,
)

# The most any single tool result may return when its handler asks for more (Read with allow_large).
LARGE_RESULT_CHARS = 100_000
MAX_HOOK_FIELD_CHARS = 50_000
READ_ONLY_FILE_TOOLS: frozenset[str] = frozenset(
    {
        "read_file",
        "view_file",
        "transcribe_pdf",
        "list_files",
        "glob_files",
        "search_files",
        "search_code",
        "project_map",
    }
)
VALID_ACCESS_MODES: frozenset[str] = frozenset({"prompt_only", "read_only", "full"})


def _is_trusted_read_only_mcp(definition: ToolDefinition) -> bool:
    """True only for remote `mcp__*` tools from trusted servers declaring readOnlyHint=True and not destructive."""
    return (
        definition.kind == "mcp"
        and definition.name.startswith("mcp__")
        and definition.read_only
        and not definition.destructive
        and bool(definition.policy_hints and definition.policy_hints.mcp_trusted)
    )


def _bounded_value(value: Any, depth: int = 0) -> Any:
    """A JSON-like value with long strings cut and lists capped, so one tool result cannot flood a hook."""
    if depth > 6:
        return None
    if isinstance(value, str):
        return value if len(value) <= MAX_HOOK_FIELD_CHARS else value[:MAX_HOOK_FIELD_CHARS] + "\n[truncated]"
    if isinstance(value, Mapping):
        return {str(key): _bounded_value(item, depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_bounded_value(item, depth + 1) for item in list(value)[:500]]
    return value


def _tool_response(outcome: ToolOutcome) -> dict[str, Any]:
    """What PostToolUse hooks receive: Orin's summary plus the tool's Claude Code output when it has one."""
    response: dict[str, Any] = {"status": outcome.status, "summary": outcome.summary, "content": outcome.content[:4000]}
    structured = outcome.data.get("tool_output") if isinstance(outcome.data, Mapping) else None
    if isinstance(structured, Mapping):
        response.update(_bounded_value(structured))
    return response


class AgentToolset(
    ActiveInvocation, ReadTools, WriteTools, EditTools, NotebookTools, GlobTools, GrepTools, CodeSearchTools,
    BashTools, PowerShellTools, ShellTaskTools, WorkingStateTools, VerifyTools, ResolveFindingsTools, PipelineTools, FetchTools, WebSearchTools,
    MemoryTools, SkillTools, DiskSkillTools, McpTools, PluginTools, ProjectTools, ModelCatalogTools, TodoTools,
    TaskTools, TaskClaimTools, PlanModeTools, AskUserTools, AgentTools, TeamTools, WorktreeTools, PreviewTools, MediaTools,
    CronTools, WakeupTools, MonitorTools, NotifyTools,
):
    """Builds the tool schemas and executes the model's calls.

    ``delegate`` is injected by the runtime because creating and running a
    subagent needs the whole turn loop, which lives one layer above this class.
    """

    def __init__(
        self,
        workspace: ConversationWorkspace,
        *,
        memory=None,
        delegate: Callable[[str, str], ToolOutcome] | None = None,
        delegate_batch: Callable[[list[Mapping[str, Any]]], ToolOutcome] | None = None,
        create_agent: Callable[[str, str, str | None], ToolOutcome] | None = None,
        run_subagent: Callable[..., ToolOutcome] | None = None,
        check_subagent: Callable[..., ToolOutcome] | None = None,
        on_close: Callable[[], None] | None = None,
        on_tool_progress: Callable[[str, str, Mapping[str, Any]], None] | None = None,
        http_client: httpx.Client | None = None,
        search_client: object | None = None,
        retrieval: object | None = None,
        retrieval_reindex: Callable[[list[str]], None] | None = None,
        browser: object | None = None,
        enable_terminal: bool = True,
        skills=None,
        skill_library=None,
        skill_user_id: str | None = None,
        skill_agent_id: str | None = None,
        skill_load_recorder: Callable[[object], None] | None = None,
        policy: object | None = None,
        model_sees_images: bool = False,
        visual_reader: object | None = None,
        cli_native_media: bool = False, native_media_hears: bool = False, media_transcriber_factory: Callable[[], object | None] | None = None,
        browser_capability: str = "interact",
        mcp_provider: object | None = None,
        mcp_service: object | None = None,
        mcp_user_id: str | None = None,
        plugin_service: object | None = None,
        plugin_user_id: str | None = None,
        code_mode_active: bool = False,
        code_mode_permits_push: bool = False,
        code_mode_permits_pr: bool = False,
        code_mode_requires_approval: bool = False,
        code_mode_autonomy: str | None = None,
        code_mode_work_kind: str | None = None,
        permission_mode: str | None = None,
        permission_broker: object | None = None,
        interactive_permissions: bool | None = None,
        on_permission_request: Callable[[dict[str, Any]], None] | None = None,
        checkpoint_store: object | None = None,
        turn_id: str | None = None,
        conversation_id: str | None = None,
        user_id: str | None = None,
        read_file_state: dict[str, ReadFileRecord] | None = None,
        read_files_state: dict[str, Any] | None = None,
        todos_state: list[dict[str, Any]] | None = None,
        on_todo_update: Callable[[list[dict[str, Any]]], None] | None = None,
        task_board: object | None = None, task_board_enabled: bool = False, task_board_agent_id: str | None = None,
        background_shells: dict[str, dict[str, Any]] | None = None,
        read_only_mode: bool = False, host_folders: bool = False,
        access_mode: Literal["prompt_only", "read_only", "full"] = "full",
        default_provider: str | None = None,
        default_model_id: str | None = None,
        default_workspace_path: str | None = None,
        project_id: str | None = None,
        project_store: object | None = None,
        chat_store: object | None = None,
        local_workspaces: object | None = None,
        project_user_id: str | None = None,
        provider_catalog: object | None = None,
        on_session_watch: Callable[..., Any] | None = None,
        media_policy: object | None = None,
        media_client: object | None = None,
        public_tool_names: bool = False,
        lifecycle: LifecycleBus | None = None,
        extra_env: Mapping[str, str] | None = None,
        lifecycle_context: Mapping[str, str] | None = None,
        reminders: object | None = None,
        memory_tracker: object | None = None,
        non_interactive_ask: str = "allow",
        cancel_check: Callable[[], bool] | None = None,
        file_history: object | None = None,
        user_message_id: str | None = None,
        web_answerer: Callable[[str, str], str | None] | None = None,
        scheduler: object | None = None,
        schedule_context: Mapping[str, str] | None = None,
        on_notification: Callable[[str], None] | None = None,
        notification_budget: NotificationBudget | None = None,
        max_tool_call_seconds: int | float | None = None,
        tool_activity_sink: Any | None = None,
        execution_id: str | None = None,
        agent_id: str | None = None,
        correlation_id: str | None = None,
        initiator_kind: str = "person",
        on_permission_resolved: Callable[[dict[str, Any]], None] | None = None,
        conversation_grant_store: Any | None = None,
    ) -> None:
        from agentos.code_mode.checkpoints import FileCheckpointStore
        from agentos.code_mode.models import CodePermissionMode, normalize_permission_mode
        from agentos.code_mode.permissions import ToolPermissionBroker

        self.workspace = workspace
        self._tls = threading.local()
        # Asked while a foreground command runs: True stops the command (the turn was interrupted).
        self._cancel_check = cancel_check
        self._call_abandoned_check: Callable[[], bool] | None = None
        self.set_max_tool_call_seconds(max_tool_call_seconds)
        # Per-message file history (W4): what each file held before this user message's turn first changed it.
        self._file_history = file_history
        self._history_message_id = str(user_message_id or turn_id or "") or None
        # WebFetch's prompt is answered by the turn's own model through this callable (W4); None answers nothing.
        self._web_answerer = web_answerer
        # Orin's scheduler and who/what a job made here runs as (W4: CronCreate, ScheduleWakeup, Monitor).
        # Bound by the trusted turn, never by a tool argument; None publishes none of those tools.
        self._scheduler = scheduler
        # PushNotification's transport (W4): records a notification.pushed activity event. None hides the tool.
        self._on_notification = on_notification
        # One budget per turn, shared by every toolset the turn builds (W4-R14).
        self._notification_budget = NotificationBudget() if notification_budget is None else notification_budget
        self._schedule_context: dict[str, str] = {str(k): str(v) for k, v in dict(schedule_context or {}).items() if v}
        self._read_file_lock = threading.Lock()
        self._reported_changes: set[tuple[str, str, str]] = set()
        # (mtime_ns, size) of each path at its last external-change examination; an unchanged stamp is not re-hashed.
        self._external_stamps: dict[str, tuple[int, int]] = {}
        self.turn_id = str(turn_id) if turn_id else None
        self.conversation_id = str(conversation_id) if conversation_id else None
        self._conversation_id = self.conversation_id
        self._user_id = str(user_id).strip() or None if user_id is not None else None
        self._tool_activity_sink = tool_activity_sink
        self._execution_id = str(execution_id).strip() or None if execution_id else None
        self._agent_id = str(agent_id).strip() or None if agent_id else None
        self._correlation_id = str(correlation_id).strip() or None if correlation_id else None
        self._initiator_kind = str(initiator_kind or "person").strip() or "person"
        self._on_permission_resolved = on_permission_resolved
        if conversation_grant_store is None and chat_store is not None:
            _cg_engine = getattr(chat_store, "_engine", None)
            if _cg_engine is not None:
                from agentos.persistence.postgres.conversation_grants import PostgresConversationGrantStore

                conversation_grant_store = PostgresConversationGrantStore(_cg_engine)
        self._conversation_grant_store = conversation_grant_store
        self._default_provider = str(default_provider).strip() or None if default_provider is not None else None
        self._default_model_id = str(default_model_id).strip() or None if default_model_id is not None else None
        self._default_workspace_path = str(default_workspace_path).strip() or None if default_workspace_path is not None else None
        self._project_id = str(project_id).strip() or None if project_id is not None else None
        self._project_store = project_store
        self._chat_store = chat_store
        self._local_workspaces = local_workspaces
        self._project_user_id = str(project_user_id).strip() or None if project_user_id is not None else None
        self._provider_catalog = provider_catalog
        self._on_session_watch = on_session_watch
        self._media_policy = media_policy
        self._media_client = media_client
        self.memory = memory
        self.model_sees_images = bool(model_sees_images)
        self._visual_reader = visual_reader
        self.cli_native_media, self.native_media_hears = bool(cli_native_media), bool(native_media_hears)  # see files/read.py
        self._media_transcriber_factory = media_transcriber_factory
        clean_access_mode = str(access_mode or "full").strip().lower()
        if clean_access_mode not in VALID_ACCESS_MODES:
            raise ValueError(f"Invalid access_mode: {access_mode!r}")
        self._access_mode: str = clean_access_mode
        restricted_access = clean_access_mode in {"prompt_only", "read_only"}
        self._delegate = None if restricted_access else delegate
        self._delegate_batch = None if restricted_access else delegate_batch
        self._create_agent = None if restricted_access else create_agent
        self._run_subagent = None if restricted_access else run_subagent
        self._check_subagent = None if restricted_access else check_subagent
        self._on_close = on_close
        self._on_tool_progress = on_tool_progress
        self._http_client = None if restricted_access else http_client
        self._search_client = None if restricted_access else search_client
        self._retrieval = None if clean_access_mode == "prompt_only" else retrieval
        self._retrieval_reindex = None if restricted_access else retrieval_reindex
        self._browser = None if restricted_access else browser
        self.browser_capability = browser_capability
        self._last_browser_navigation_url: str | None = None
        self._last_browser_navigation_outcome: ToolOutcome | None = None
        self._enable_terminal = enable_terminal and not bool(read_only_mode) and not restricted_access
        self._read_only_mode: bool = bool(read_only_mode or clean_access_mode == "read_only")
        self._host_folders: bool = bool(host_folders)  # full_autonomy opens the host only where the instance has host folders
        self.skills = None if restricted_access else skills
        # The registry is intentionally read-only.  Publishing must go through
        # the application service, with the user identity bound by the trusted
        # turn rather than supplied by a model tool argument.
        self._skill_library = None if restricted_access else skill_library
        self._skill_user_id = skill_user_id
        self._skill_agent_id = skill_agent_id
        self._skill_load_recorder = skill_load_recorder
        self._policy = policy
        self._loaded_skills: set[tuple[str, str]] = set()
        self._mcp_provider = None if clean_access_mode == "prompt_only" else mcp_provider
        self._mcp_service = None if restricted_access else mcp_service
        self._mcp_user_id = mcp_user_id
        self._plugin_service = None if restricted_access else plugin_service
        self._plugin_user_id = plugin_user_id
        self._code_mode_active = bool(code_mode_active)
        self._code_mode_permits_push = bool(code_mode_permits_push)
        self._code_mode_permits_pr = bool(code_mode_permits_pr)
        self._code_mode_requires_approval = bool(code_mode_requires_approval)
        self._code_mode_work_kind: str = str(code_mode_work_kind or "implementation")
        raw_mode = permission_mode or code_mode_autonomy
        if raw_mode:
            resolved_mode = normalize_permission_mode(raw_mode)
        elif self._code_mode_requires_approval:
            resolved_mode = CodePermissionMode.ASK_PERMISSIONS
        elif self._code_mode_permits_push and self._code_mode_permits_pr:
            resolved_mode = CodePermissionMode.FULL_AUTONOMY
        else:
            resolved_mode = CodePermissionMode.ACCEPT_EDITS
        self._permission_mode: CodePermissionMode = resolved_mode
        self._previous_permission_mode: CodePermissionMode = (
            CodePermissionMode.ACCEPT_EDITS if resolved_mode is CodePermissionMode.PLAN_MODE else resolved_mode
        )
        self._plan_mode_active: bool = resolved_mode is CodePermissionMode.PLAN_MODE
        self._sync_workspace_restriction()
        self._permission_broker: ToolPermissionBroker = (
            permission_broker if isinstance(permission_broker, ToolPermissionBroker) else ToolPermissionBroker(self.workspace)
        )
        self._on_permission_request: Callable[[dict[str, Any]], None] | None = on_permission_request
        self._interactive_permissions: bool = (
            False
            if interactive_permissions is False
            else bool(interactive_permissions or permission_broker is not None or on_permission_request is not None)
        )
        self._checkpoint_store: FileCheckpointStore = (
            checkpoint_store if isinstance(checkpoint_store, FileCheckpointStore) else FileCheckpointStore(self.workspace)
        )
        resolved_read_state = read_file_state if read_file_state is not None else read_files_state
        self._read_file_state: dict[str, ReadFileRecord] = resolved_read_state if resolved_read_state is not None else {}
        self._read_files_state = self._read_file_state
        self._read_files = self._read_file_state
        self._dedup_after_non_code_edit: bool = bool(code_mode_active or resolved_read_state is not None)
        self._non_code_edited_paths: set[str] = set()
        self._todos: list[dict[str, Any]] = todos_state if todos_state is not None else []
        self._todos_state = self._todos
        self._task_board: Any = task_board
        self._task_board_enabled: bool = bool(task_board_enabled and task_board is not None)
        self._task_board_agent_id: str | None = str(task_board_agent_id).strip() or None if task_board_agent_id else None
        self._on_todo_update: Callable[[list[dict[str, Any]]], None] | None = on_todo_update
        self._background_shells: dict[str, dict[str, Any]] = background_shells if background_shells is not None else {}
        self._current_cwd: Path = self.workspace.root
        self._restore_session_cwd()
        self._original_workspace_root: Path = self.workspace.root
        self._active_worktree_name: str | None = None
        self._notified_exited_pids: set[int] = set()
        self._turn_background_pids: set[int] = set()  # this turn's jobs: the turn waits for these
        # Tracked unconditionally (see _observe_mutation_outcome): the general
        # verify-before-responding gate in the runtime applies to every turn,
        # not only Code mode.
        self._changed_paths: set[str] = set()
        self._recent_actions: list[str] = []  # for the compaction summary's working state
        self._turn_tool_history: list[dict[str, Any]] = []  # WS-D4: runtime provenance tracking for Remember
        self._change_events = 0
        self._tool_calls_count = 0
        # A Code-mode completion is evidence-led. A command string containing
        # "test" is not evidence (``echo test`` used to satisfy this gate).
        self._code_mode_verified = False
        self._code_mode_visual_check = False
        self._frontend_verify_attempts: int = 0
        self._frontend_verify_infra_failed: bool = False
        self._diagnosed_at: dict[str, float] = {}
        self._definitions: tuple[ToolDefinition, ...] | None = None
        self._by_name: dict[str, ToolDefinition] = {}
        self._spellings: dict[str, str] = {}
        self._active_mcp_tool_names: set[str] = set()
        self._call_mcp_dispatch_tls = threading.local()
        self._discovered_tool_names: set[str] = set()
        self._offered_tools: frozenset[str] | None = None
        self._withheld_tools: frozenset[str] = frozenset()
        self._allow_deferral: bool = True
        self.on_queued_input_claimed: Callable[..., None] | None = None
        # Claude Code-compatible names/arguments at the model boundary (experimental.claudeToolNames).
        self.name_translator: PublicToolNames | None = PublicToolNames() if public_tool_names else None
        self._lifecycle: LifecycleBus | None = lifecycle
        # Fields merged into every lifecycle payload this toolset emits (e.g. the subagent's id).
        self._lifecycle_context: dict[str, str] = {str(k): str(v) for k, v in dict(lifecycle_context or {}).items()}
        # Environment added to run_command (a SessionStart hook's env file).
        self._extra_env: dict[str, str] = {str(k): str(v) for k, v in dict(extra_env or {}).items()}
        # Set when a hook asked to stop the turn; the runtime ends the turn after this tool batch.
        self.stop_requested: str | None = None
        # Shared with the runtime: tools queue <system-reminder> notes for the next model request.
        self.reminders = reminders
        self.memory_tracker = memory_tracker
        # W1-R9: an explicitly non-interactive Code run may not turn an ordinary "ask" into a silent allow.
        self._non_interactive_ask_allowed = str(non_interactive_ask or "allow").strip().lower() != "deny"
        # Production confirmations: answers the person gave in this turn, a reader of the turn's dialogue (set by the
        # session) and the commands already approved in this turn (tools/shell/confirmation.py).
        self._user_answers: list[tuple[str, str]] = []
        self._approval_dialogue: Callable[[], list[tuple[str, str]]] | None = None
        self._sensitive_approvals: set[str] = set()

    def note_user_answer(self, questions_json: str, answer: str) -> None:
        """Record the person's in-turn answer to an AskUserQuestion, so a production action it approves may run."""
        pairs = parse_answer_blocks(answer)
        if pairs and all(not question for question, _ in pairs):
            try:
                raw = json.loads(questions_json or "{}")
            except ValueError:
                raw = {}
            items = raw.get("questions") if isinstance(raw, Mapping) else None
            asked = " ".join(str(item.get("question") or "") for item in items if isinstance(item, Mapping)) if isinstance(items, list) else ""
            pairs = [(asked, text) for _, text in pairs]
        self._user_answers.extend(pairs)

    @property
    def active_mcp_tool_names(self) -> frozenset[str]:
        return frozenset(self._active_mcp_tool_names)

    @property
    def discovered_tool_names(self) -> frozenset[str]:
        return frozenset(self._discovered_tool_names)

    def set_allow_deferral(self, allowed: bool) -> None:
        self._allow_deferral = bool(allowed)

    def set_native_tool_dispatcher(self, enabled: bool) -> None:
        if bool(getattr(self, "_native_tool_dispatcher", False)) != bool(enabled):
            self._native_tool_dispatcher = bool(enabled)
            # Prompts may already have materialized definitions before the native runner starts.
            self._definitions = None

    def _normalize_restriction_name(self, name: str) -> str:
        ref = _classify_tool_name(name)
        if not ref.canonical or ref.is_mcp_surface:
            return ref.canonical
        if self._definitions is not None:
            if ref.canonical in self._by_name:
                return ref.canonical
            return self._spellings.get(ref.canonical) or self._spellings.get(ref.canonical.lower()) or ref.canonical
        return ref.canonical

    def set_tool_restrictions(
        self,
        *,
        offered_tools: Iterable[str] | None = None,
        withheld_tools: Iterable[str] | None = None,
    ) -> None:
        self._offered_tools = (
            frozenset(self._normalize_restriction_name(str(name)) for name in offered_tools if str(name).strip())
            if offered_tools is not None
            else None
        )
        self._withheld_tools = (
            frozenset(self._normalize_restriction_name(str(name)) for name in withheld_tools if str(name).strip())
            if withheld_tools is not None
            else frozenset()
        )
        if self._withheld_tools:
            self._discovered_tool_names -= self._withheld_tools
        if self._offered_tools is not None:
            self._discovered_tool_names &= self._offered_tools

    def _is_tool_permitted(self, key: str) -> bool:
        resolved = self.key_for(key)
        if resolved in self._withheld_tools or key in self._withheld_tools:
            return False
        if (
            self._offered_tools is not None
            and not resolved.startswith("mcp__")
            and resolved not in self._offered_tools
            and key not in self._offered_tools
        ):
            return False
        return True

    @property
    def deferred_tool_names(self) -> frozenset[str]:
        if not self._code_mode_active or not self._allow_deferral:
            return frozenset()
        defined = {
            item.name
            for item in self.definitions()
            if self._is_tool_permitted(item.name)
        }
        return frozenset((defined & CODE_MODE_CORE_TOOLS) - ALWAYS_LOADED_CODE_TOOLS - self._discovered_tool_names)

    def discover(self, names: Iterable[str]) -> list[str]:
        defined = {
            item.name
            for item in self.definitions()
            if self._is_tool_permitted(item.name)
        }
        eligible = (defined & CODE_MODE_CORE_TOOLS) - ALWAYS_LOADED_CODE_TOOLS
        added: list[str] = []
        for raw in names:
            key = self.key_for(raw)
            if key in eligible and key not in self._discovered_tool_names:
                self._discovered_tool_names.add(key)
                added.append(key)
        return added

    def mcp_server_summaries(self) -> tuple[dict[str, Any], ...]:
        if self._mcp_provider is None:
            return ()
        summaries_fn = getattr(self._mcp_provider, "server_summaries", None)
        if callable(summaries_fn):
            try:
                return tuple(summaries_fn())
            except Exception:
                return ()
        counts: dict[str, int] = {}
        for item in getattr(self._mcp_provider, "definitions", lambda: ())():
            name = getattr(item, "name", "")
            if isinstance(name, str) and name.startswith("mcp__"):
                parts = name.split("__", 2)
                if len(parts) == 3 and parts[1]:
                    counts[parts[1]] = counts.get(parts[1], 0) + 1
        return tuple(
            {"slug": slug, "display_name": slug, "tool_count": count}
            for slug, count in counts.items()
        )

    @property
    def _verified_since_last_edit(self) -> bool:
        return self._code_mode_verified

    @_verified_since_last_edit.setter
    def _verified_since_last_edit(self, value: bool) -> None:
        self._code_mode_verified = bool(value)

    # -- definitions ----------------------------------------------------

    def _build_definitions(self) -> tuple[ToolDefinition, ...]:
        from agentos.agentic.tools.registry import default_registry

        items: list[ToolDefinition] = [spec.bind(self) for spec in default_registry().specs() if spec.available(self)]
        if self._mcp_provider is not None:
            # Remote tools come last so a server can never shadow a native tool
            # name, and the namespace prefix already makes collision impossible.
            native = {item.name for item in items}
            items.extend(item for item in self._mcp_provider.definitions() if item.name not in native)
        return tuple(items)

    def refresh_definitions(self) -> None:
        """Invalidate cached tool definitions when dynamic availability (children/team) changes."""
        self._definitions = None

    def definitions(self) -> tuple[ToolDefinition, ...]:
        """The tool set is fixed for the lifetime of a turn, so build it once."""
        if self._definitions is None:
            if self._access_mode == "prompt_only":
                built: tuple[ToolDefinition, ...] = ()
            else:
                built = self._build_definitions()
                has_trusted_ro_mcp = any(_is_trusted_read_only_mcp(x) for x in built)
                if self._access_mode == "read_only":
                    built = tuple(
                        item for item in built
                        if (
                            item.name in READ_ONLY_FILE_TOOLS
                            or _is_trusted_read_only_mcp(item)
                            or (item.name == "call_mcp_tool" and has_trusted_ro_mcp)
                        )
                    )
                elif self._read_only_mode:
                    built = tuple(
                        item for item in built
                        if (
                            _is_trusted_read_only_mcp(item)
                            if item.name.startswith("mcp__")
                            else (
                                has_trusted_ro_mcp
                                if item.name == "call_mcp_tool"
                                else (
                                    item.read_only and item.name not in {
                                        "write_file", "edit_file", "notebook_edit", "run_command", "powershell", "stop_process",
                                        "verify_project", "create_agent", "ask_agent", "ask_agents", "run_subagent", "check_subagent",
                                        "generate_image", "generate_audio", "generate_video",
                                    }
                                )
                            )
                        )
                    )
                if self._policy is not None:
                    built = tuple(item for item in built if self._policy.allows(item.name, item.policy_tags))
            self._definitions = built
            self._by_name = {item.name: item for item in self._definitions}
            # Canonical names and aliases, exact and lower-case, resolve to the stable key in every mode.
            self._spellings = {}
            for item in self._definitions:
                for spelling in (item.public_name, *item.aliases):
                    if spelling and spelling != item.name:
                        self._spellings.setdefault(spelling, item.name)
                        self._spellings.setdefault(spelling.lower(), item.name)
        return self._definitions

    def key_for(self, name: str) -> str:
        """The stable key of the tool ``name`` spells (key, canonical name or alias, any case); else ``name``."""
        self.definitions()
        if not isinstance(name, str) or not name:
            return name
        ref = _classify_tool_name(name)
        if ref.canonical in self._by_name or ref.is_mcp_surface:
            return ref.canonical
        return self._spellings.get(ref.canonical) or self._spellings.get(ref.canonical.lower()) or ref.canonical

    def _is_mcp_schema_published(self, item: ToolDefinition) -> bool:
        if item.kind == "mcp" and item.name.startswith("mcp__"):
            return item.name in self._active_mcp_tool_names
        return True

    def schemas(self, allowed: Collection[str] | None = None, kinds: Collection[str] | None = None) -> list[dict[str, Any]]:
        """Provider-facing schemas, optionally narrowed to one phase's tools.

        Remote ``mcp__<slug>__<tool>`` definitions are lazy-loaded: only tools
        activated via ``search_mcp_tools`` / ``inspect_mcp_server`` / ``call_mcp_tool``
        in the current turn are published as individual tool schemas.
        """
        if allowed is None:
            return [item.schema() for item in self.definitions() if self._is_mcp_schema_published(item)]
        names, families = set(allowed), set(kinds or ())
        return [
            item.schema()
            for item in self.definitions()
            if (item.name in names or item.kind in families) and self._is_mcp_schema_published(item)
        ]

    def resolve(self, name: str) -> ToolDefinition:
        key = self.key_for(name)  # builds the definitions first: `_by_name` is rebound there
        definition = self._by_name.get(key)
        if definition is None:
            raise AgentToolError(f"Unknown tool '{name}'.")
        return definition

    def is_read_only(self, name: str) -> bool:
        try:
            return self.resolve(name).read_only
        except AgentToolError:
            return False

    def is_concurrency_safe(self, name: str) -> bool:
        try:
            return bool(self.resolve(name).concurrency_safe)
        except AgentToolError:
            return False

    def is_parallel_delegation(self, name: str) -> bool:
        try:
            defn = self.resolve(name)
            return defn.kind == "agent" and bool(defn.concurrency_safe)
        except AgentToolError:
            return False

    def set_call_abandoned_check(self, check: Callable[[], bool] | None) -> None:
        """Install how a running tool learns that the model's client stopped waiting for it."""
        self._call_abandoned_check = check

    def _call_abandoned(self) -> bool:
        """Whether the client gave up on the call running now (CLI tool timeout)."""
        return _checked(self._call_abandoned_check)

    def _cancel_requested(self) -> bool:
        """Whether the person stopped the turn or the client abandoned this call."""
        return self._call_abandoned() or _checked(self._cancel_check)

    def is_mutating(self, name: str) -> bool:
        """Whether a failed call could have changed an external effect.

        A tool can be neither read-only nor mutating: planning and user-input
        tools, for example, coordinate the turn without changing a workspace
        or an external system. Their validation failures are safe for the
        model to correct in the same turn.
        """
        try:
            return "mutates" in self.resolve(name).policy_tags
        except AgentToolError:
            return False

    def argument_names(self, name: str) -> frozenset[str] | None:
        """The argument names a tool declares, or None when the tool is unknown."""
        try:
            definition = self.resolve(name)
        except AgentToolError:
            return None
        properties = definition.parameters.get("properties")
        return frozenset(properties) if isinstance(properties, Mapping) else None

    # -- execution ------------------------------------------------------

    def execute(
        self,
        name: str,
        arguments: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Execute a tool by name and return a flat dictionary result."""
        merged_args = dict(arguments or {})
        merged_args.update(kwargs)
        outcome = self.invoke(name, merged_args)
        out: dict[str, Any] = {
            "ok": outcome.status == "succeeded",
            "status": outcome.status,
            "summary": outcome.summary,
            "content": outcome.content,
            "payload": dict(outcome.payload),
        }
        if outcome.error_code:
            out["error_code"] = outcome.error_code
        if outcome.data:
            out.update(outcome.data)
        for key, val in outcome.payload.items():
            out.setdefault(key, val)
        return out

    def _speak_public(self, outcome: ToolOutcome) -> ToolOutcome:
        """With Claude Code names on, Orin's own error text names tools the way the model sees them."""
        if self.name_translator is not None and outcome.status != "succeeded" and outcome.error_code in _ORIN_AUTHORED_CODES:
            outcome.content = public_text(outcome.content)
            outcome.summary = public_text(outcome.summary)
        return outcome

    def _task_hook_block(self, bus: LifecycleBus, internal: str, arguments: Mapping[str, Any]) -> ToolOutcome | None:
        """TaskCreated/TaskCompleted run before the change; a block leaves the task list exactly as it was."""
        if internal == "task_create":
            # Mirrors the tool's refusals: a blank subject or an unknown status creates nothing, so no event.
            subject_text = str(arguments.get("subject") or arguments.get("content") or "").strip()
            clean_status = str(arguments.get("status") or "pending").strip().lower()
            if not subject_text or clean_status not in {"pending", "in_progress", "completed"}:
                return None
            event = HookEvent.TASK_CREATED
            payload = {
                "task_id": self._next_task_id(),
                "task_subject": str(arguments.get("subject") or arguments.get("content") or arguments.get("title") or ""),
                "task_description": str(arguments.get("description") or ""),
            }
        elif internal == "task_update" and str(arguments.get("status") or "").strip().lower() == "completed":
            event = HookEvent.TASK_COMPLETED
            task_id = str(arguments.get("taskId") or arguments.get("task_id") or arguments.get("id") or "")
            found = next(
                (item for item in self._todos if str(item.get("id")) == task_id or (task_id.isdigit() and str(item.get("id")) == f"todo_{task_id}")),
                None,
            )
            if found is None:
                return None  # the tool refuses an unknown id: nothing is completed, so no event
            payload = {
                "task_id": task_id,
                "task_subject": str(found.get("subject") or found.get("content") or ""),
                "task_description": str(found.get("description") or ""),
            }
        else:
            return None
        decision = self._emit_lifecycle(bus, event, **payload)
        if decision is None or not (decision.blocked or decision.permission_decision == "deny"):
            return None
        reason = decision.reason or "blocked by hook"
        return ToolOutcome(
            "failed", "Bloqueado por hook",
            f"A {event.value} hook refused this change: {reason}",
            {"tool_kind": "planning"}, "HOOK_BLOCKED_TASK",
        )

    def _maybe_promote_mcp_tool(self, internal: str, outcome: ToolOutcome) -> None:
        if (
            internal.startswith("mcp__")
            and internal in self._by_name
            and outcome.error_code
            not in (PERMISSION_DENIAL_CODES | {"HOOK_DENIED", "HOOK_STOPPED", "PROMPT_ONLY_SUBAGENT", "UNKNOWN_TOOL"})
        ):
            self._active_mcp_tool_names.add(internal)

    def _dispatch_call_mcp_tool(
        self,
        arguments: Mapping[str, Any],
        *,
        call_id: str | None = None,
        invocation_id: str | None = None,
    ) -> ToolOutcome:
        from .tools.mcp.admin import resolve_external_mcp_call_with_policy

        restricted = self._call_mcp_tool_restricted_outcome()
        if restricted is not None:
            self._note_recent_action("call_mcp_tool", restricted)
            return self._speak_public(restricted)
        try:
            resolved_name, parsed_args, wrapper_ask = resolve_external_mcp_call_with_policy(self, arguments)
        except AgentToolError as err:
            outcome = ToolOutcome(
                "failed",
                str(err)[:240],
                str(err),
                {"tool_kind": "mcp"},
                getattr(err, "error_code", "TOOL_REFUSED"),
            )
            self._note_recent_action("call_mcp_tool", outcome)
            return self._speak_public(outcome)
        with self._with_wrapper_ask(wrapper_ask):
            return self.invoke(
                resolved_name,
                parsed_args,
                call_id=call_id,
                invocation_id=invocation_id,
            )

    def invoke(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        call_id: str | None = None,
        invocation_id: str | None = None,
    ) -> ToolOutcome:
        tool_ref = _classify_tool_name(name)
        if tool_ref.is_call_mcp_tool:
            return self._dispatch_call_mcp_tool(arguments, call_id=call_id, invocation_id=invocation_id)
        if tool_ref.is_external_mcp:
            restricted = self._call_mcp_tool_restricted_outcome(tool_name=tool_ref.canonical)
            if restricted is not None:
                self._note_recent_action(tool_ref.canonical, restricted)
                return self._speak_public(restricted)
        internal = self.key_for(tool_ref.canonical if tool_ref.canonical else name)
        if internal == "call_mcp_tool":
            return self._dispatch_call_mcp_tool(arguments, call_id=call_id, invocation_id=invocation_id)
        if internal in self.deferred_tool_names:
            self.discover([internal])
        bus = self._lifecycle
        if bus is None:
            outcome = self._invoke_unobserved(name, arguments, call_id=call_id, invocation_id=invocation_id)
            if outcome.status == "succeeded":
                self.discover(FOLLOW_UP_TOOLS.get(internal, ()))
            self._maybe_promote_mcp_tool(internal, outcome)
            self._note_recent_action(internal, outcome)
            return self._speak_public(outcome)
        try:
            # Idempotent: an Orin-shaped call passes through, a Claude Code-shaped one is mapped, in every mode.
            arguments = _public_arguments_in(internal, dict(arguments or {}))
        except Exception:  # noqa: BLE001 - a model-chosen value must never crash the turn
            return ToolOutcome("failed", "Argumentos inválidos"[:240], f"Invalid arguments for {name}.", {}, "INVALID_ARGUMENTS")
        tool_name = _public_tool_name(internal)
        tool_input = _safe_public_input(internal, arguments)
        tool_use_id = str(call_id or invocation_id or getattr(self, "_active_invocation_id", None) or "")
        kind = self._tool_kind_for_hooks(internal)
        pre = self._emit_lifecycle(bus, HookEvent.PRE_TOOL_USE, tool_name=tool_name, tool_input=tool_input, tool_use_id=tool_use_id)
        reminders: list[str] = []
        if pre is not None:
            reminders.extend(pre.additional_context)
            if pre.stop:
                reason = pre.stop_reason or pre.reason or "sem motivo informado"
                self.stop_requested = pre.stop_reason or pre.reason or "stopped by hook"
                return ToolOutcome("failed", "Interrompido por hook", reason[:2000], {"tool_kind": kind}, "HOOK_STOPPED")
            if pre.blocked or pre.permission_decision == "deny":
                reason = pre.reason or "sem motivo informado"
                self._emit_lifecycle(
                    bus, HookEvent.PERMISSION_DENIED,
                    tool_name=tool_name, tool_input=tool_input, tool_use_id=tool_use_id, reason=reason[:2000],
                )
                return ToolOutcome(
                    "failed", "Bloqueado por hook",
                    f"Um hook PreToolUse bloqueou `{tool_name}`: {reason}",
                    {"tool_kind": kind}, "HOOK_DENIED",
                )
            if isinstance(pre.updated_input, Mapping):
                try:
                    arguments = _public_arguments_in(internal, dict(pre.updated_input))
                    tool_input = _safe_public_input(internal, arguments)
                except Exception:  # noqa: BLE001 - a hook's malformed input must never crash the turn
                    logger.warning("PreToolUse hook returned input that cannot be applied to %s", internal)
        blocked_task = self._task_hook_block(bus, internal, arguments)
        if blocked_task is not None:
            return self._speak_public(blocked_task)
        cwd_before = self._current_cwd
        hook_permission = pre.permission_decision if pre is not None else None
        outcome = self._invoke_unobserved(
            internal, arguments, call_id=call_id, invocation_id=invocation_id, hook_permission=hook_permission,
        )
        try:
            defn = self.resolve(internal)
            base_limit = max(int(getattr(defn, "max_result_size_chars", 0) or 0), int(getattr(defn, "max_result_chars", 0) or 0))
        except Exception:
            base_limit = 0
        data_limit = int((outcome.data or {}).get("max_result_chars") or 0) if isinstance(outcome.data, Mapping) else 0
        result_char_limit = max(MAX_TOOL_RESULT_CHARS, base_limit, data_limit, len(outcome.content))
        common = {"tool_name": tool_name, "tool_input": tool_input, "tool_use_id": tool_use_id}
        if outcome.error_code in PERMISSION_DENIAL_CODES:
            self._emit_lifecycle(bus, HookEvent.PERMISSION_DENIED, **common, reason=outcome.content[:2000])
        elif outcome.status == "succeeded":
            self.discover(FOLLOW_UP_TOOLS.get(internal, ()))
            post = self._emit_lifecycle(
                bus,
                HookEvent.POST_TOOL_USE,
                **common,
                tool_response=_tool_response(outcome),
            )
            if post is not None:
                if post.stop:
                    self.stop_requested = post.stop_reason or post.reason or "stopped by hook"
                if post.updated_tool_output is not None and internal.startswith("mcp__"):
                    replaced = post.updated_tool_output
                    if not isinstance(replaced, str):
                        try:
                            replaced = json.dumps(replaced, ensure_ascii=False, default=str)
                        except (TypeError, ValueError):
                            replaced = str(replaced)
                    outcome.content = replaced[:result_char_limit]
                reminders.extend(post.additional_context)
                if post.blocked:
                    reminders.append(f"PostToolUse hook: {post.reason or 'feedback from hook'}")
            _append_reminder(outcome, reminders, result_char_limit)
            self._emit_tool_side_events(bus, internal, dict(arguments or {}), outcome, cwd_before)
        else:
            failure = self._emit_lifecycle(
                bus,
                HookEvent.POST_TOOL_USE_FAILURE,
                **common,
                error=outcome.content[:2000] or outcome.summary,
                error_code=outcome.error_code,
            )
            if failure is not None:
                reminders.extend(failure.additional_context)
            _append_reminder(outcome, reminders, result_char_limit)
        self._maybe_promote_mcp_tool(internal, outcome)
        self._note_recent_action(internal, outcome)
        return self._speak_public(outcome)

    def _tool_kind_for_hooks(self, internal: str) -> str:
        try:
            return self.resolve(internal).kind
        except Exception:  # noqa: BLE001 - an unknown tool still needs a payload
            return ""

    def _emit_lifecycle(self, bus: LifecycleBus, event: HookEvent, **payload: Any) -> LifecycleDecision | None:
        """Emit a lifecycle event and return the merged decision.

        A failing payload or subscriber never breaks the tool call: the result is None.
        """
        try:
            return bus.emit(event, **{**self._lifecycle_context, **payload})
        except Exception:  # noqa: BLE001 - lifecycle never breaks a turn
            logger.exception("lifecycle emit failed for %s", getattr(event, "value", event))
            return None

    def _emit_tool_side_events(
        self,
        bus: LifecycleBus,
        internal: str,
        arguments: Mapping[str, Any],
        outcome: ToolOutcome,
        cwd_before: Path,
    ) -> None:
        payload = outcome.payload or {}
        if internal == "enter_worktree":
            self._emit_lifecycle(bus, HookEvent.WORKTREE_CREATE, worktree=dict(payload.get("worktree") or {}))
        elif internal == "exit_worktree" and str(arguments.get("action") or "keep") == "remove":
            # exit_worktree clears the active name before this runs, so the outcome carries it
            self._emit_lifecycle(bus, HookEvent.WORKTREE_REMOVE, worktree_name=str(payload.get("worktree_name") or ""))
        if self._current_cwd != cwd_before:
            self._emit_lifecycle(bus, HookEvent.CWD_CHANGED, old_cwd=str(cwd_before), new_cwd=str(self._current_cwd))

    def _invoke_unobserved(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        call_id: str | None = None,
        invocation_id: str | None = None,
        hook_permission: str | None = None,
    ) -> ToolOutcome:
        prev_inv_id = getattr(self, "_active_invocation_id", None)
        self._active_invocation_id = call_id or invocation_id
        try:
            return self._invoke_unobserved_inner(
                name,
                arguments,
                call_id=call_id,
                invocation_id=invocation_id,
                hook_permission=hook_permission,
            )
        finally:
            self._active_invocation_id = prev_inv_id

    def _active_conversation_grants(self) -> tuple[Any, ...]:
        store = getattr(self, "_conversation_grant_store", None)
        if store is None or not self.conversation_id or not hasattr(store, "list_for_conversation"):
            return ()
        try:
            return tuple(store.list_for_conversation(self.conversation_id))
        except Exception:
            return ()

    def _record_attempt_decision(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        decision: str,
        layer: str = "",
        rule: str | None = None,
        reason: str = "",
        channel: str | None = None,
        actor_id: str | None = None,
        actor_kind: str | None = None,
        request_id: str | None = None,
        invocation_id: str | None = None,
    ) -> None:
        sink = getattr(self, "_tool_activity_sink", None)
        if sink is None or not hasattr(sink, "record_attempt_decision"):
            return
        try:
            ctx_agent = self._agent_id or str(self._lifecycle_context.get("agent_id") or "").strip() or "main"
            sink.record_attempt_decision(
                attempt_id=attempt_id,
                tool_name=tool_name,
                decision=decision,
                layer=layer,
                rule=rule,
                reason=reason,
                channel=channel,
                actor_id=actor_id,
                actor_kind=actor_kind,
                request_id=request_id,
                conversation_id=self.conversation_id,
                turn_id=self.turn_id,
                initiator_kind=self._initiator_kind,
                user_id=self._user_id,
                workspace_id=str(getattr(self.workspace, "workspace_id", None) or "") or None,
                agent_id=ctx_agent,
                execution_id=self._execution_id,
                correlation_id=self._correlation_id,
                invocation_id=invocation_id,
            )
        except Exception:
            pass

    def _record_attempt_outcome(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        outcome: str,
        error_code: str | None = None,
        summary: str | None = None,
        duration_ms: int | None = None,
        invocation_id: str | None = None,
    ) -> None:
        sink = getattr(self, "_tool_activity_sink", None)
        if sink is None or not hasattr(sink, "record_attempt_outcome"):
            return
        try:
            ctx_agent = self._agent_id or str(self._lifecycle_context.get("agent_id") or "").strip() or "main"
            sink.record_attempt_outcome(
                attempt_id=attempt_id,
                tool_name=tool_name,
                outcome=outcome,
                error_code=error_code,
                summary=summary,
                duration_ms=duration_ms,
                conversation_id=self.conversation_id,
                turn_id=self.turn_id,
                initiator_kind=self._initiator_kind,
                user_id=self._user_id,
                workspace_id=str(getattr(self.workspace, "workspace_id", None) or "") or None,
                agent_id=ctx_agent,
                execution_id=self._execution_id,
                correlation_id=self._correlation_id,
                invocation_id=invocation_id,
            )
        except Exception:
            pass

    def _emit_permission_resolved(
        self,
        *,
        attempt_id: str,
        tool_name: str,
        decision: str,
        channel: str,
        layer: str = "",
        rule: str | None = None,
        reason: str = "",
        actor_id: str | None = None,
        actor_kind: str = "system",
        request_id: str | None = None,
    ) -> None:
        payload = {
            "request_id": request_id,
            "tool_name": tool_name,
            "decision": decision,
            "channel": channel,
            "actor_id": actor_id,
            "actor_kind": actor_kind,
            "rule": rule,
            "layer": layer,
            "attempt_id": attempt_id,
            "initiator_kind": self._initiator_kind,
            "reason": reason,
        }
        cb = getattr(self, "_on_permission_resolved", None)
        if callable(cb):
            try:
                cb(payload)
                return
            except Exception:
                pass
        chat_store = getattr(self, "_chat_store", None)
        if chat_store is not None and hasattr(chat_store, "record_permission_resolved") and self.conversation_id:
            try:
                chat_store.record_permission_resolved(
                    conversation_id=self.conversation_id,
                    turn_id=self.turn_id,
                    request_id=request_id,
                    tool_name=tool_name,
                    decision=decision,
                    channel=channel,
                    actor_id=actor_id,
                    actor_kind=actor_kind,
                    rule=rule,
                    layer=layer,
                    attempt_id=attempt_id,
                    initiator_kind=self._initiator_kind,
                    reason=reason,
                    user_id=self._user_id,
                    execution_id=self._execution_id,
                    agent_id=self._agent_id,
                )
            except Exception:
                pass

    def _invoke_unobserved_inner(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        call_id: str | None = None,
        invocation_id: str | None = None,
        hook_permission: str | None = None,
    ) -> ToolOutcome:
        attempt_id = f"att_{uuid4().hex[:16]}"
        attempt_started = time.monotonic()
        inv_id = str(invocation_id or call_id or getattr(self, "_active_invocation_id", None) or attempt_id)
        decision_meta: dict[str, Any] = {
            "decision": "allow",
            "layer": "policy",
            "rule": None,
            "reason": "",
            "channel": "policy",
            "actor_id": None,
            "actor_kind": "system",
            "request_id": None,
            "emit_resolved": False,
        }

        def _finish_refused(outcome: ToolOutcome, *, layer: str = "", reason: str = "", rule: str | None = None, channel: str = "policy", request_id: str | None = None) -> ToolOutcome:
            outcome.payload.setdefault("attempt_id", attempt_id)
            outcome.payload.setdefault("initiator_kind", self._initiator_kind)
            self._record_attempt_decision(
                attempt_id=attempt_id,
                tool_name=name,
                decision="deny",
                layer=layer or str(decision_meta["layer"] or "policy"),
                rule=rule if rule is not None else decision_meta["rule"],
                reason=reason or str(decision_meta["reason"] or outcome.summary),
                channel=channel,
                request_id=request_id or decision_meta["request_id"],
                invocation_id=inv_id,
            )
            self._record_attempt_outcome(
                attempt_id=attempt_id,
                tool_name=name,
                outcome="refused",
                error_code=outcome.error_code,
                summary=outcome.summary,
                duration_ms=int((time.monotonic() - attempt_started) * 1000),
                invocation_id=inv_id,
            )
            return outcome

        requested_name = name
        name = self.key_for(name)
        try:
            arguments = _public_arguments_in(name, dict(arguments or {}))
        except Exception:  # noqa: BLE001 - a model-chosen value must never crash the turn
            return ToolOutcome("failed", "Argumentos inválidos"[:240], f"Invalid arguments for {requested_name}.", {}, "INVALID_ARGUMENTS")
        # A model can hallucinate a tool name, so an unknown tool is a result the
        # model reads and corrects, never an exception that kills the turn.
        if self._access_mode == "prompt_only":
            return ToolOutcome(
                "failed",
                "Bloqueado em modo somente pergunta",
                f"Tool '{name}' is not allowed in prompt_only subagent mode.",
                {"tool_kind": "agent"},
                "PROMPT_ONLY_SUBAGENT",
            )
        if self._access_mode == "read_only" and name not in READ_ONLY_FILE_TOOLS:
            allowed_ro_mcp = False
            if name.startswith("mcp__"):
                try:
                    allowed_ro_mcp = _is_trusted_read_only_mcp(self.resolve(name))
                except AgentToolError:
                    allowed_ro_mcp = False
            if not allowed_ro_mcp:
                return ToolOutcome(
                    "failed",
                    "Bloqueado em subagente somente-leitura",
                    f"Tool '{name}' is not allowed in read-only subagent mode.",
                    {"tool_kind": "mcp" if name.startswith("mcp__") else "filesystem"},
                    "READ_ONLY_SUBAGENT",
                )
        if self._read_only_mode and (
            name.startswith("mcp__")
            or name in {
                "write_file", "edit_file", "notebook_edit", "run_command", "powershell", "monitor", "stop_process", "verify_project",
                "generate_image", "generate_audio", "generate_video",
            }
        ):
            allowed_ro_mcp = False
            if name.startswith("mcp__"):
                try:
                    allowed_ro_mcp = _is_trusted_read_only_mcp(self.resolve(name))
                except AgentToolError:
                    allowed_ro_mcp = False
            if not allowed_ro_mcp:
                return ToolOutcome(
                    "failed",
                    "Bloqueado em subagente somente-leitura",
                    f"Tool '{name}' is not allowed in read-only subagent mode.",
                    {"tool_kind": "mcp" if name.startswith("mcp__") else "filesystem"},
                    "READ_ONLY_SUBAGENT",
                )
        try:
            definition = self.resolve(name)
        except AgentToolError as error:
            return ToolOutcome("failed", f"Ferramenta desconhecida: {name}"[:240], str(error), {}, "UNKNOWN_TOOL")
        arguments, coercion_note = coerce_tool_arguments(name, arguments)
        broker_tool_name = name
        broker_args: Mapping[str, Any] = arguments
        if name == "notebook_edit":
            broker_args = {**arguments, "path": str(arguments.get("notebook_path") or arguments.get("path") or "")}
        if self._plan_mode_active or self._permission_mode.value == "plan_mode":
            plan_decision = self._permission_broker.evaluate(
                broker_tool_name,
                broker_args,
                self._permission_mode,
                plan_mode_active=True,
                tool_hints=definition.policy_hints,
                initiator_kind=self._initiator_kind,
            )
            if plan_decision == "deny":
                return _finish_refused(
                    ToolOutcome(
                        "failed",
                        "Bloqueado no Modo Plano",
                        "No Modo Plano (plan_mode), apenas ferramentas de leitura e escrita de planos em `.orin/plans/` são permitidas. Use `exit_plan_mode` quando o plano estiver concluído.",
                        {"tool_kind": definition.kind, "code_mode": True, "plan_mode": True},
                        "CODE_PLAN_MODE_READONLY",
                    ),
                    layer="plan",
                    reason="plan mode is read-only",
                )
        wrapper_ask = self._current_wrapper_ask() if name.startswith("mcp__") else None
        preview_gate_info: dict[str, Any] | None = None
        if (
            hook_permission == "ask"
            or wrapper_ask is not None
            or self._code_mode_active
            or self._interactive_permissions
            or self._permission_broker.has_rules()
            or self._permission_mode.value == "dont_ask"
            or name.startswith("mcp__")
            or definition.destructive
            or not self._non_interactive_ask_allowed
        ):
            decision = self._permission_broker.decide(
                broker_tool_name,
                broker_args,
                self._permission_mode,
                plan_mode_active=self._plan_mode_active,
                extra_allow=self.skill_grants(),
                tool_hints=definition.policy_hints,
                initiator_kind=self._initiator_kind,
                conversation_grants=self._active_conversation_grants(),
                conversation_id=self.conversation_id,
            )
            from agentos.permissions.engine import PermissionDecision
            from .tools.mcp.admin import apply_wrapper_ask_decision

            decision = apply_wrapper_ask_decision(decision, wrapper_ask)
            decision_meta["layer"] = str(getattr(decision, "layer", "") or decision.source or "policy")
            decision_meta["rule"] = decision.rule
            decision_meta["reason"] = str(decision.reason or "")
            # A PreToolUse hook's verdict wins over the engine's ask/allow; deny rules still stand.
            # W2-R5: a hook may skip an ordinary prompt, never one that only a person may approve (protected paths, ask rules).
            if hook_permission == "allow" and decision.behavior == "ask" and not decision.requires_human:
                decision = PermissionDecision("allow", "approved by a PreToolUse hook", layer="hook")
                decision_meta["layer"] = "hook"
                decision_meta["reason"] = decision.reason
            elif hook_permission == "ask" and decision.behavior == "allow":
                decision = PermissionDecision("ask", "a PreToolUse hook asked for confirmation", requires_human=True, layer="hook")
                decision_meta["layer"] = "hook"
                decision_meta["reason"] = decision.reason
            perm_decision = decision.behavior
            if perm_decision == "allow":
                decision_meta["decision"] = "allow"
                decision_meta["channel"] = "auto_mode" if decision_meta["layer"] == "auto_mode" else "policy"
                decision_meta["actor_kind"] = "classifier" if decision_meta["layer"] == "auto_mode" else "policy"
                decision_meta["emit_resolved"] = bool(
                    decision_meta["layer"] == "auto_mode" or decision.rule is not None
                )
            if perm_decision == "deny":
                reason_suffix = f" ({decision.reason})" if decision.reason else ""
                return _finish_refused(
                    ToolOutcome(
                        "failed",
                        "Permissão negada por regra do projeto",
                        f"A execução de `{name}` foi bloqueada pelas regras de permissão (settings){reason_suffix}.",
                        {"tool_kind": definition.kind, "code_mode": True},
                        "CODE_PERMISSION_DENIED",
                    ),
                    layer=str(decision_meta["layer"]),
                    reason=str(decision.reason or ""),
                    rule=decision.rule,
                    channel="auto_mode" if decision_meta["layer"] == "auto_mode" else "policy",
                )
            if (
                perm_decision == "ask" and self._code_mode_active and name in {"run_command", "powershell", "monitor"}
                and needs_confirmation(self, name, arguments)
            ):
                # The production guard below asks, naming what the command does; a second, generic prompt is noise.
                perm_decision = "allow"
            if perm_decision == "ask" and self._lifecycle is not None:
                request = self._emit_lifecycle(
                    self._lifecycle,
                    HookEvent.PERMISSION_REQUEST,
                    tool_name=_public_tool_name(name),
                    tool_input=_safe_public_input(name, arguments),
                    permission_suggestions=[],
                )
                if request is not None:
                    if request.stop:
                        self.stop_requested = request.stop_reason or request.reason or "stopped by hook"
                        return ToolOutcome(
                            "failed", "Permissão interrompida por hook",
                            f"Um hook PermissionRequest interrompeu a execução de `{name}`: {request.reason or request.stop_reason or 'sem motivo informado'}",
                            {"tool_kind": definition.kind, "code_mode": True}, "CODE_PERMISSION_DENIED",
                        )
                    if request.permission_decision == "deny":
                        return ToolOutcome(
                            "failed", "Permissão negada por hook",
                            f"Um hook PermissionRequest negou `{name}`: {request.reason or 'sem motivo informado'}",
                            {"tool_kind": definition.kind, "code_mode": True}, "CODE_PERMISSION_DENIED",
                        )
                    if request.permission_decision == "allow":
                        if isinstance(request.updated_input, Mapping):
                            # W2-R4: a rewritten input is a new request. It is coerced and checked by the plan mode and
                            # the permission engine exactly as the original was; a deny rule always stands.
                            try:
                                candidate, _ = coerce_tool_arguments(name, _public_arguments_in(name, dict(request.updated_input)))
                            except Exception:  # noqa: BLE001 - a hook's malformed input must never crash the turn
                                return ToolOutcome(
                                    "failed", "Argumentos inválidos", f"Invalid arguments for {name}.",
                                    {"tool_kind": definition.kind, "code_mode": True}, "INVALID_ARGUMENTS",
                                )
                            candidate_broker_args = _broker_arguments(name, candidate)
                            if self._plan_mode_active or self._permission_mode.value == "plan_mode":
                                if self._permission_broker.evaluate(
                                    broker_tool_name,
                                    candidate_broker_args,
                                    self._permission_mode,
                                    plan_mode_active=True,
                                    tool_hints=definition.policy_hints,
                                    initiator_kind=self._initiator_kind,
                                ) == "deny":
                                    return ToolOutcome(
                                        "failed",
                                        "Bloqueado no Modo Plano",
                                        "No Modo Plano (plan_mode), apenas ferramentas de leitura e escrita de planos em `.orin/plans/` são permitidas. Use `exit_plan_mode` quando o plano estiver concluído.",
                                        {"tool_kind": definition.kind, "code_mode": True, "plan_mode": True},
                                        "CODE_PLAN_MODE_READONLY",
                                    )
                            recheck = self._permission_broker.decide(
                                broker_tool_name,
                                candidate_broker_args,
                                self._permission_mode,
                                plan_mode_active=self._plan_mode_active,
                                extra_allow=self.skill_grants(),
                                tool_hints=definition.policy_hints,
                                initiator_kind=self._initiator_kind,
                                conversation_grants=self._active_conversation_grants(),
                                conversation_id=self.conversation_id,
                            )
                            if recheck.behavior == "deny":
                                return ToolOutcome(
                                    "failed",
                                    "Permissão negada por regra do projeto",
                                    f"A execução de `{name}` foi bloqueada pelas regras de permissão (settings).",
                                    {"tool_kind": definition.kind, "code_mode": True},
                                    "CODE_PERMISSION_DENIED",
                                )
                            arguments = candidate
                            decision = apply_wrapper_ask_decision(recheck, wrapper_ask)
                        # The hook's allow never overrides a decision that only a person may make.
                        if not decision.requires_human:
                            perm_decision = "allow"
            if perm_decision == "ask":
                if name == "preview_start":
                    # Delegate permission prompt to PreviewTools.preview_start so a single card is
                    # emitted with the full ResolvedLaunchSpec and no loose suggested_rule (B-03).
                    preview_gate_info = {
                        "ask": True,
                        "requires_human": bool(decision.requires_human),
                        "reason": str(decision.reason or ""),
                    }
                elif self._interactive_permissions:
                    perm_result = self._permission_broker.request_and_wait(
                        tool_name=name,
                        arguments=arguments,
                        turn_id=self.turn_id,
                        conversation_id=self.conversation_id,
                        permission_mode=self._permission_mode,
                        emit_request=self._on_permission_request,
                        allow_rule_suggestion=not definition.destructive,
                        attempt_id=attempt_id,
                        initiator_kind=self._initiator_kind,
                        requires_human=bool(decision.requires_human),
                        protected_path=(decision_meta["layer"] == "protected_path"),
                        destructive=bool(definition.destructive),
                        interactive=bool(self._interactive_permissions),
                    )
                    decision_meta["request_id"] = perm_result.get("request_id")
                    decision_meta["channel"] = str(perm_result.get("channel") or "human")
                    decision_meta["actor_kind"] = "user"
                    decision_meta["rule"] = perm_result.get("persisted_rule") or perm_result.get("rule") or decision_meta["rule"]
                    decision_meta["decision"] = str(perm_result.get("decision") or "deny")
                    decision_meta["emit_resolved"] = False
                    if perm_result.get("decision") == "allow_conversation":
                        decision_meta["layer"] = "allow_conversation"
                        cg_store = getattr(self, "_conversation_grant_store", None)
                        if cg_store is not None and self.conversation_id and hasattr(cg_store, "grant"):
                            try:
                                cg_store.grant(
                                    user_id=self._user_id or "local-user",
                                    conversation_id=self.conversation_id,
                                    tool_name=name,
                                    rule_text=perm_result.get("persisted_rule") or perm_result.get("suggested_rule"),
                                    arguments=arguments,
                                    workspace_root=self.workspace.root,
                                )
                            except Exception:
                                pass
                    if perm_result.get("decision") not in {"allow_once", "allow_conversation", "allow_always"}:
                        reason_text = str(perm_result.get("reason") or "").strip()
                        output_text = (
                            f"O usuário negou a permissão para executar `{name}` e orientou: {reason_text}"
                            if reason_text
                            else f"O usuário negou a permissão para executar `{name}`."
                        )
                        return _finish_refused(
                            ToolOutcome(
                                "failed",
                                "Permissão negada pelo usuário",
                                output_text,
                                {
                                    "tool_kind": definition.kind,
                                    "code_mode": True,
                                    "permission_request_id": perm_result.get("request_id"),
                                    **({"reason": reason_text} if reason_text else {}),
                                },
                                "CODE_PERMISSION_DENIED",
                            ),
                            layer="human_approval",
                            reason=reason_text or "denied by user",
                            channel=str(perm_result.get("channel") or "human"),
                            request_id=perm_result.get("request_id"),
                        )
                elif decision.requires_human:
                    return _finish_refused(
                        ToolOutcome(
                            "failed",
                            "Confirmação necessária",
                            f"`{name}` precisa da confirmação de uma pessoa ({decision.reason}), e esta execução não tem como pedir.",
                            {"tool_kind": definition.kind, "code_mode": True},
                            "CODE_PERMISSION_DENIED",
                        ),
                        layer=str(decision_meta["layer"]),
                        reason=str(decision.reason or "requires human confirmation"),
                    )
                elif not self._non_interactive_ask_allowed:
                    return _finish_refused(
                        ToolOutcome(
                            "failed",
                            "Confirmação necessária",
                            f"`{name}` needs a person's confirmation ({decision.reason}) and this run cannot ask. Allow it with a "
                            "permissions.allow rule, or set permissions.nonInteractiveAsk to \"allow\" in your user settings.",
                            {"tool_kind": definition.kind, "code_mode": True},
                            "CODE_PERMISSION_DENIED",
                        ),
                        layer=str(decision_meta["layer"]),
                        reason=str(decision.reason or "non-interactive ask denied"),
                    )
                elif self._code_mode_requires_approval and name in {"write_file", "edit_file", "notebook_edit", "run_command", "powershell", "monitor", "verify_project"}:
                    path = str(arguments.get("path") or arguments.get("notebook_path") or "")
                    if not (name in {"write_file", "edit_file", "notebook_edit"} and path.replace("\\", "/").lstrip("./").startswith(".orin/plans/")):
                        return ToolOutcome(
                            "failed",
                            "Aguardando aprovação do plano",
                            "No Modo Code, registre o contrato e aguarde a aprovação do plano antes de alterar código ou executar comandos.",
                            {"tool_kind": definition.kind, "code_mode": True},
                            "CODE_PLAN_APPROVAL_REQUIRED",
                        )
        if self._code_mode_active and name in {"run_command", "powershell", "monitor"}:
            # Decided by what the command does (deploy, publish, production DB write, push, PR), never by a word in it;
            # approvable from the conversation or an approval card (see tools/shell/confirmation.py).
            sensitive = guard_sensitive_command(self, name, arguments, definition.kind)
            if sensitive is not None:
                return _finish_refused(sensitive, layer="sensitive_guard", reason=sensitive.summary)
        limit = definition.max_result_size_chars
        err_payload: dict[str, Any] = {
            "tool_kind": definition.kind,
            "attempt_id": attempt_id,
            "initiator_kind": self._initiator_kind,
        }
        if name in {"run_command", "powershell", "monitor"}:
            cmd_arg = str(arguments.get("command") or "")[:400]
            if cmd_arg:
                err_payload["command"] = cmd_arg

        # Line 1 of durable two-line audit: persisted BEFORE running the handler (R-21).
        self._record_attempt_decision(
            attempt_id=attempt_id,
            tool_name=name,
            decision=str(decision_meta["decision"] or "allow"),
            layer=str(decision_meta["layer"] or "policy"),
            rule=decision_meta["rule"],
            reason=str(decision_meta["reason"] or ""),
            channel=str(decision_meta["channel"] or "policy"),
            actor_id=decision_meta["actor_id"],
            actor_kind=str(decision_meta["actor_kind"] or "system"),
            request_id=decision_meta["request_id"],
            invocation_id=inv_id,
        )
        if decision_meta.get("emit_resolved"):
            self._emit_permission_resolved(
                attempt_id=attempt_id,
                tool_name=name,
                decision=str(decision_meta["decision"] or "allow"),
                channel=str(decision_meta["channel"] or "policy"),
                layer=str(decision_meta["layer"] or "policy"),
                rule=decision_meta["rule"],
                reason=str(decision_meta["reason"] or ""),
                actor_id=decision_meta["actor_id"],
                actor_kind=str(decision_meta["actor_kind"] or "system"),
                request_id=decision_meta["request_id"],
            )

        audit_outcome_label = "failed"
        audit_error_code: str | None = None
        audit_summary: str | None = None
        try:
            from .tools.orin.preview import _PREVIEW_PERMISSION_GATE

            ctx_agent_id = str(self._lifecycle_context.get("agent_id") or "").strip() or None
            preview_gate_token = (
                _PREVIEW_PERMISSION_GATE.set(preview_gate_info) if name == "preview_start" else None
            )
            try:
                with (
                    bind_agent_id(ctx_agent_id) if ctx_agent_id and get_current_agent_id() is None else nullcontext(),
                    self._with_wrapper_ask(None),
                ):
                    result = definition.handler(**dict(arguments))
            finally:
                if preview_gate_token is not None:
                    _PREVIEW_PERMISSION_GATE.reset(preview_gate_token)
            self._touch_task_board_lease()
        except (AgentToolError, WorkspaceError) as error:
            error_code = getattr(error, "error_code", "TOOL_REFUSED") or "TOOL_REFUSED"
            audit_outcome_label = "refused" if error_code in {"TOOL_REFUSED", "CODE_PERMISSION_DENIED", "READ_ONLY_SUBAGENT", "PROMPT_ONLY_SUBAGENT"} else "failed"
            audit_error_code = error_code
            audit_summary = str(error)[:240]
            return ToolOutcome("failed", str(error)[:240], str(error), err_payload, error_code)
        except TypeError as error:
            message = f"Invalid arguments for {name}: {error}"
            if name in {"write_file", "edit_file"} or "'path'" in str(error) or "'content'" in str(error):
                message += (
                    " Hint: Ensure 'path' is provided first; if you are writing a large file, "
                    "your output may have been truncated at max_tokens — write smaller modular "
                    "files or use edit_file in chunks."
                )
            audit_outcome_label = "failed"
            audit_error_code = "INVALID_ARGUMENTS"
            audit_summary = message[:240]
            return ToolOutcome("failed", message[:240], message, err_payload, "INVALID_ARGUMENTS")
        except Exception as error:  # noqa: BLE001 - the model must see why a tool failed
            message = f"{type(error).__name__}: {error}"
            audit_outcome_label = "failed"
            audit_error_code = "TOOL_FAILED"
            audit_summary = f"{name} falhou"
            return ToolOutcome("failed", f"{name} falhou", message[:limit], err_payload, "TOOL_FAILED")
        except BaseException as error:
            audit_outcome_label = "stopped"
            audit_error_code = type(error).__name__
            audit_summary = f"{name} interrompido"
            raise
        else:
            if isinstance(result, ToolOutcome):
                audit_outcome_label = "succeeded" if result.status == "succeeded" else "failed"
                audit_error_code = result.error_code
                audit_summary = result.summary
            else:
                audit_outcome_label = "succeeded"
                audit_summary = str(result.get("summary", f"{name} concluído"))[:240] if isinstance(result, Mapping) else f"{name} concluído"
        finally:
            # Line 2 of durable two-line audit: persisted AFTER handler finishes or aborts (R-21).
            self._record_attempt_outcome(
                attempt_id=attempt_id,
                tool_name=name,
                outcome=audit_outcome_label,
                error_code=audit_error_code,
                summary=audit_summary,
                duration_ms=int((time.monotonic() - attempt_started) * 1000),
                invocation_id=inv_id,
            )
        if isinstance(result, ToolOutcome):
            outcome = self._finalize_outcome(result, definition.kind, limit=limit, tool_name=name)
        else:
            requested = result.pop("max_result_chars", None) if isinstance(result, dict) else None
            if isinstance(requested, int) and not isinstance(requested, bool) and requested > limit:
                limit = min(requested, LARGE_RESULT_CHARS)
            raw_content = str(result.get("content", ""))
            content, truncated = _bounded(raw_content, limit)
            payload = dict(result.get("payload") or {})
            payload.setdefault("tool_kind", definition.kind)
            if truncated:
                payload["truncated"] = True
                saved_path = self._persist_truncated_output(name, raw_content)
                if saved_path:
                    payload["full_output_path"] = saved_path
                saved_hint = f" Full output saved to {saved_path}." if saved_path else ""
                notice = (
                    f"\n\n[output truncated at {limit} characters —{saved_hint} "
                    "narrow the request instead of repeating it: use read_file with offset/limit, "
                    "search_files with a tighter pattern, or a command that prints less]"
                )
                if self.name_translator is not None:
                    notice = public_text(notice)
                # The notice itself counts against the budget, so make room for it
                # rather than growing content past the tool result limit.
                content, _ = _bounded(raw_content, max(0, limit - len(notice)))
                content += notice
            images = [dict(item) for item in (result.get("images") or ()) if isinstance(item, Mapping)]
            extra_data = {k: v for k, v in result.items() if k not in {"summary", "content", "payload", "images"}}
            outcome = ToolOutcome(
                "succeeded",
                str(result.get("summary", f"{name} concluído"))[:240],
                content,
                payload,
                images=images,
                data=extra_data,
            )
        if coercion_note and outcome.status == "succeeded":
            if len(outcome.content) + len(coercion_note) <= limit:
                outcome.content += coercion_note
        if name in {"write_file", "edit_file"} and outcome.status == "succeeded":
            outcome = self._with_file_diagnostic(outcome, arguments)
        if not (name in {"run_command", "powershell"} and bool(arguments.get("background"))) and name not in {"stop_process", "list_files"}:
            bg_notice = self._check_exited_background_processes()
            if bg_notice and len(outcome.content) + len(bg_notice) <= limit:
                outcome.content += bg_notice
        self._observe_mutation_outcome(name, arguments, outcome)
        outcome.payload.setdefault("attempt_id", attempt_id)
        outcome.payload.setdefault("initiator_kind", self._initiator_kind)
        return outcome

    def _with_file_diagnostic(self, outcome: ToolOutcome, arguments: Mapping[str, Any]) -> ToolOutcome:
        """Append a fast, single-file lint/typecheck result to a write's own output.

        This is the mechanical feedback loop a weak model needs most: it never
        has to think to ask for it, and the error is right there in the same
        result it is already reading. Debounced per path so a file rewritten
        across several ``write_file``/``append`` calls is not re-linted on
        every one of them.
        """
        if not self._enable_terminal:
            # Linters configured by the project (eslint, ruff plugins) are code
            # execution. Without a terminal capability nothing runs at all.
            return outcome
        path = str(outcome.payload.get("path") or arguments.get("path") or "")
        if not path:
            return outcome
        spec = file_diagnostic_command(path, project_root=self.workspace.root)
        if spec is None:
            return outcome
        now = time.monotonic()
        last = self._diagnosed_at.get(path)
        if last is not None and now - last < DIAGNOSTIC_DEBOUNCE_SECONDS:
            return outcome
        self._diagnosed_at[path] = now
        argv = getattr(spec, "argv", ())
        if argv:
            cmd_arg: list[str] = list(argv)
        else:
            cmd_str = spec.command if hasattr(spec, "command") else str(spec)
            cmd_arg = shlex.split(cmd_str, posix=(os.name != "nt"))
        from agentos.agentic.tools.shell.env import agent_process_environment

        fmt = getattr(spec, "format", "ruff_json")
        try:
            completed = subprocess.run(
                cmd_arg, shell=False, cwd=str(self.workspace.root), capture_output=True, text=True,
                timeout=DIAGNOSTIC_TIMEOUT_SECONDS, encoding="utf-8", errors="replace",
                env=agent_process_environment(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
        except (OSError, subprocess.SubprocessError):
            return outcome
        diags = parse_file_diagnostics(fmt, completed.stdout or "")
        if diags is None:
            return outcome
        summary = summarize_diagnostics(diags, changed_line_ranges(outcome.payload))
        if summary is None:
            return outcome
        return ToolOutcome(
            outcome.status, outcome.summary,
            f"{outcome.content}\n\n{summary[:MAX_FILE_DIAGNOSTIC_CHARS]}",
            outcome.payload, outcome.error_code, outcome.images, outcome.data,
        )

    @staticmethod
    def _is_verification_command(command_str: str) -> bool:
        return is_verification_command(command_str)

    def _normalize_tracked_path(self, raw_path: str) -> str:
        text = str(raw_path or "").strip()
        if not text:
            return ""
        root = getattr(getattr(self, "workspace", None), "root", None)
        if root is not None:
            try:
                root_resolved = Path(root).resolve()
                cand = Path(text)
                if cand.is_absolute():
                    return cand.resolve().relative_to(root_resolved).as_posix()
                if ".." in cand.parts:
                    return (root_resolved / cand).resolve().relative_to(root_resolved).as_posix()
            except ValueError:
                pass
        clean = text.replace("\\", "/")
        while clean.startswith(("./", "/")):
            clean = clean[2:] if clean.startswith("./") else clean[1:]
        return clean

    def _record_changed_paths(self, artifacts: Any) -> bool:
        ignored_prefixes = (
            ".orin/", ".git/", "uploads/", "shots/", "screenshots/",
            "test-results/", "playwright-report/", "coverage/", "browser-captures/",
        )
        changed_any = False
        if isinstance(artifacts, (list, tuple, set)):
            for item in artifacts:
                raw = item.get("path") if isinstance(item, Mapping) else item if isinstance(item, str) else None
                path = self._normalize_tracked_path(raw) if isinstance(raw, str) else ""
                if path and not path.startswith(ignored_prefixes):
                    self._changed_paths.add(path)
                    changed_any = True
        return changed_any

    def _observe_mutation_outcome(self, name: str, arguments: Mapping[str, Any], outcome: ToolOutcome) -> None:
        """Track workspace changes, and, in Code mode, the checks run against them.

        Change tracking runs unconditionally: a plain chat turn that edits a
        file is subject to the same verify-before-responding gate the runtime
        enforces for every turn (see ``change_events``/``has_unverified_changes``
        in the runtime), not only Code mode. Code mode's verification status
        (``code_verification_status``) is reported at the end of the turn.
        """
        if outcome.status != "succeeded":
            return
        self._tool_calls_count += 1
        self._turn_tool_history.append({
            "tool_name": name,
            "url": arguments.get("url"),
            "query": arguments.get("query"),
            "path": arguments.get("path") or arguments.get("file_path") or arguments.get("notebook_path"),
            "command": arguments.get("command"),
        })
        payload = outcome.payload or {}
        if name in {"write_file", "edit_file", "notebook_edit"}:
            artifacts = payload.get("artifacts")
            art_path = (
                artifacts[0].get("path")
                if isinstance(artifacts, (list, tuple)) and artifacts and isinstance(artifacts[0], Mapping)
                else None
            )
            raw_p = str(art_path or payload.get("path") or arguments.get("path") or arguments.get("file_path") or arguments.get("notebook_path") or "")
            path = self._normalize_tracked_path(raw_p)
            if path and not path.startswith((".orin/", "uploads/")):
                self._changed_paths.add(path)
                self._change_events += 1
                self._code_mode_verified = False
            return
        if name == "verify_project":
            if self._code_mode_active and not payload.get("scaffold"):
                steps = payload.get("steps")
                if (
                    payload.get("all_passed") is True
                    and isinstance(steps, list)
                    and any(item.get("ran") for item in steps if isinstance(item, Mapping))
                ):
                    self._code_mode_verified = True
            # A scaffold can create files but is not a verification result.
            artifacts = payload.get("artifacts")
            if self._record_changed_paths(artifacts):
                self._change_events += 1
                self._code_mode_verified = False
            return
        if name not in {"run_command", "powershell"}:
            return
        artifacts = payload.get("artifacts")
        changed_any = self._record_changed_paths(artifacts)
        if bool(payload.get("failed")) or payload.get("exit_code") != 0:
            if changed_any:
                self._change_events += 1
                self._code_mode_verified = False
            return
        command_str = str(arguments.get("command") or payload.get("command") or "").strip()
        is_verif = self._is_verification_command(command_str)
        if is_verif and payload.get("exit_code") == 0:
            self._code_mode_verified = True
        elif changed_any:
            self._change_events += 1
            self._code_mode_verified = False

    def change_events(self) -> int:
        """How many times a workspace-changing tool call has succeeded this turn.

        The runtime compares this to the value recorded the last time
        verification concluded to decide whether a new one is owed before the
        turn may respond.
        """
        return self._change_events

    def changed_paths(self) -> tuple[str, ...]:
        """Workspace-relative paths modified during this turn (sorted)."""
        return tuple(sorted(self._changed_paths))

    def code_verification_status(self) -> Literal["verified", "unverified", "not_applicable"]:
        """Report whether workspace changes in Code mode have been verified this turn."""
        if not self._code_mode_active or not self._changed_paths:
            return "not_applicable"
        return "verified" if self._code_mode_verified else "unverified"

    def _finalize_outcome(self, outcome: ToolOutcome, kind: str, *, limit: int = MAX_TOOL_RESULT_CHARS, tool_name: str = "tool") -> ToolOutcome:
        payload = dict(outcome.payload or {})
        payload.setdefault("tool_kind", kind)
        raw_content = str(outcome.content or "")
        content, truncated = _bounded(raw_content, limit)
        if truncated:
            saved_path = self._persist_truncated_output(tool_name, raw_content)
            if saved_path:
                payload["full_output_path"] = saved_path
            saved_hint = f" Full output saved to {saved_path}." if saved_path else ""
            notice = (
                f"\n\n[output truncated at {limit} characters —{saved_hint} "
                "narrow the request instead of repeating it: use read_file with offset/limit, "
                "search_files with a tighter pattern, or a command that prints less]"
            )
            content, _ = _bounded(raw_content, max(0, limit - len(notice)))
            content += notice
            payload["truncated"] = True
        return ToolOutcome(
            outcome.status,
            str(outcome.summary or "tool completed")[:240],
            content,
            payload,
            outcome.error_code,
            list(outcome.images or []),
            dict(outcome.data or {}),
        )

    # -- handlers -------------------------------------------------------

    def _snapshot_before_write(self, path: str) -> str:
        """Keep the file as it is now: in the per-turn checkpoint (today's UI rewind) and the per-message history.

        Returns a note for the tool result when this write cannot be rewound (W4-R10), else "".
        """
        self._checkpoint_store.snapshot_before_write(self.turn_id or "turn-default", path)
        history = self._file_history
        if history is None or not self._history_message_id:
            return ""
        try:
            target = self.workspace.resolve(path)
        except Exception:  # noqa: BLE001 - the edit itself reports a bad path
            return ""
        entry = history.snapshot_before_write(self._history_message_id, target, turn_id=self.turn_id or "")
        if entry is None:
            # No copy, no change: a write the history cannot record must not happen unrecorded (W4-R20).
            raise AgentToolError("this file could not be copied to its file history, so nothing was changed; try again.")
        if entry.get("too_large"):
            return UNREWINDABLE_NOTE
        return ""

    @contextmanager
    def _recorded_write(self, path: str) -> Iterator[str]:
        """Snapshot ``path`` for the write inside the block. When the block raises, the entry this call added is dropped,
        so the history never records a change that did not happen (W4-R20). Yields the note for the tool result."""
        history = self._file_history
        target: Path | None = None
        if history is not None and self._history_message_id:
            try:
                target = self.workspace.resolve(path)
            except Exception:  # noqa: BLE001 - the write reports a bad path itself
                target = None
        added = target is not None and history is not None and not history.has_snapshot(self._history_message_id, target)
        note = self._snapshot_before_write(path)
        try:
            yield note
        except BaseException:
            if added and history is not None and target is not None:
                history.forget_snapshot(self._history_message_id, target)
            raise

    def rewind_turn(self, turn_id: str | None = None) -> dict[str, Any]:
        """Restore workspace files modified during ``turn_id`` back to their pre-turn state."""
        return self._checkpoint_store.rewind_turn(str(turn_id or self.turn_id or "turn-default"))


    def close(self) -> None:
        self._detach_monitors()
        if callable(self._on_close):
            try:
                self._on_close()
            except Exception:
                pass
        if self._mcp_provider is not None:
            subagent_id = str(self._lifecycle_context.get("agent_id") or "").strip()
            if not subagent_id or subagent_id == "main":
                self._mcp_provider.close()
            elif callable(release_agent := getattr(self._mcp_provider, "release_agent", None)):
                release_agent(subagent_id)  # a subagent closes only its own browser sessions

    # -- skills --------------------------------------------------------

    def _available_tool_names(self) -> tuple[str, ...]:
        """Report actual tools; a Skill declaration never creates a tool."""
        return tuple(item.name for item in self.definitions() if item.kind != "skill")

    def post_compact_enrichment(self) -> str:
        """Build a re-hydration markdown block after context compaction (top-5 recent files, todos, and active plan)."""
        sections: list[str] = []
        with self._read_file_lock:
            read_items = list(self._read_file_state.items())
        if read_items:
            recent = sorted(
                read_items,
                key=lambda item: (item[1].read_seq, item[1].mtime_ns),
                reverse=True,
            )[:5]
            file_blocks: list[str] = []
            for rel_path, _record in recent:
                try:
                    content, _ = self.workspace.read_text(rel_path)
                except Exception:
                    continue
                snippet = content[:3000]
                if len(content) > 3000:
                    snippet += "\n... [truncated for post-compact re-hydration]"
                file_blocks.append(f"#### `{rel_path}`\n```\n{snippet}\n```")
            if file_blocks:
                sections.append("### Recently Accessed Files (Re-hydrated)\n" + "\n\n".join(file_blocks))
        if self._todos:
            todo_lines: list[str] = []
            for item in self._todos:
                status = item.get("status", "pending")
                marker = "[x]" if status == "completed" else "[~]" if status == "in_progress" else "[ ]"
                active = f" ({item['active_form']})" if status == "in_progress" and item.get("active_form") else ""
                todo_lines.append(f"- {marker} {item.get('id', '')}: {item.get('content', '')}{active}")
            sections.append("### Current Todo List\n" + "\n".join(todo_lines))
        working_state = self._working_state_section()
        if working_state:
            sections.append(working_state)
        try:
            plans_dir = self.workspace.root / ".orin" / "plans"
            plan_files = (
                sorted(f".orin/plans/{p.name}" for p in plans_dir.glob("*.md") if p.is_file())
                if plans_dir.is_dir()
                else []
            )
        except Exception:
            plan_files = []
        if plan_files:
            plan_path = max(plan_files, key=lambda rel: (self.workspace.root / rel).stat().st_mtime_ns)
            try:
                plan_text, _ = self.workspace.read_text(plan_path)
                if plan_text.strip():
                    sections.append(f"### Active Plan (`{plan_path}`)\n{plan_text[:2000]}")
            except Exception:
                pass
        return "\n\n".join(sections)



__all__ = [
    "AgentToolError",
    "AgentToolset",
    "DEFAULT_COMMAND_TIMEOUT_SECONDS",
    "MAX_COMMAND_TIMEOUT_SECONDS",
    "MAX_TOOL_RESULT_CHARS",
    "ReadFileRecord",
    "ToolDefinition",
    "ToolOutcome",
    "coerce_tool_arguments",
    "compute_structured_patch",
    "parse_arguments",
    "shlex",
]
