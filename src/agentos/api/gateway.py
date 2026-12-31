from __future__ import annotations

import asyncio
import html
import os
import threading
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime
from hashlib import sha256
from ipaddress import ip_address
from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Mapping
from uuid import uuid4

from fastapi import Body, Depends, FastAPI, File, Request, UploadFile, WebSocket
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from agentos import fast_json
from agentos.accounts.errors import AccountError
from agentos.fast_json import OrinORJSONResponse
from agentos.code_mode.cli_options import CliTurnOptions
from agentos.configuration.capabilities import CapabilityUnavailable, InstanceCapabilities
from agentos.configuration.mode import RuntimeMode
from agentos.local_workspace.paths import FolderInspection
from agentos.profile_files.archive import ArchiveRejected
from agentos.profile_files.binding import files_root, inspect_profile_folder, relative_display, resolve_inside

from .contracts import (
    ApplicationConflictError,
    ApplicationIndeterminateError,
    ApplicationNotFoundError,
    ApplicationValidationError,
    ProviderCredentialRejectedError,
    ExecutionApplication,
    ProviderApiKeyApplication,
    ProviderConfigurationApplication,
    ProviderModelCatalogApplication,
    ConversationApplication,
    ResourceApplication,
    SecurityService,
)
from agentos.provider_catalog.models import (
    is_custom_provider,
    key_is_optional,
    SUBSCRIPTION_CLI_PROVIDERS,
    ProviderCatalogContext,
)
from agentos.provider_catalog.claude_code import is_claude_cli_bridge_url
from agentos.provider_catalog.service import ProviderCatalogUnavailable
from .events import CursorError, InMemoryClientEventStream
from .conversation_routes import register_conversation_routes
from .preview_proxy_routes import register_preview_proxy_routes
from .settings_routes import register_settings_routes
from .security import (
    AdminRequiredError, AuthenticationError, AuthorizationError, AuthenticatedPrincipal, InMemorySecurityService,
    PasswordChangeRequiredError, RateLimitError,
)
from agentos.agentic.file_preview import media_type_for, open_in_default_application
from agentos.installation.autostart import autostart_for
from agentos.installation.update_job import update_job
from agentos.installation import orin_paths, read_installation_status, remove_installed_version, runtime_profile
from agentos.agentic.workspace import ConversationWorkspace, WorkspaceError, resolve_workspace
from agentos.local_workspace import FolderRejected, choose_folder, inspect_folder
from agentos.uploads.media import MAX_FILES_PER_MESSAGE, MAX_MEDIA_UPLOAD_BYTES, MAX_UPLOAD_BYTES, UploadRejected
from agentos.uploads.promotion import discard_promoted, promote_uploads
from agentos.mcp.catalog import search_catalog
from agentos.mcp.auth import McpOAuthCallbackError, McpOAuthClientIdRequired, McpOAuthUnreachable, McpOAuthUnsupported
from agentos.mcp.service import McpAuthorizationRequired, McpConnectionFailed, McpServerNotFound, McpServiceError
from agentos.skills.proposals import SkillProposalStore
from agentos.skills.registry import SkillNotFound
from agentos.mcp.toolset import connector_for
from agentos.plugins.service import PluginServiceError
from agentos.code_mode import (
    FileCheckpointStore,
    ToolPermissionBroker,
    WorktreeError,
    WorktreeManager,
    list_workspace_files,
)
from agentos.code_mode.file_history import FileHistory
from agentos.code_mode.workspace_lock import WorkspaceBusy, exclusive_folder
from agentos.agentic.directories import DirectoryError
from agentos.code_mode.models import CodeAutonomy, normalize_permission_mode


# Conversation SSE pacing. The active poll is fast enough to feel like token
# streaming; the idle poll keeps a quiet conversation from busy-looping, and the
# max lifetime bounds a stream that a client abandoned without closing.
_SSE_ACTIVE_POLL_SECONDS = 0.08
_SSE_IDLE_POLL_SECONDS = 0.35
_SSE_HEARTBEAT_SECONDS = 10.0
_SSE_MAX_SECONDS = 900.0


class _RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _trust_workspace(user_id: str, root: Path) -> None:
    from agentos.permissions.trust import WorkspaceTrustStore

    WorkspaceTrustStore().trust(user_id, root)


def _cli_options_for(principal: AuthenticatedPrincipal, options: CliTurnOptions | None) -> str | None:
    """The turn's CLI options as stored JSON; only `orin code`, holding this run's token, may set them (W6)."""
    if options is None:
        return None
    if principal.credential_kind != "cli_token":
        raise AuthorizationError("cli options need the orin code token")
    return options.dumps()


class CreateExecutionRequest(_RequestModel):
    agent_id: str = Field(min_length=1, max_length=255)
    task_ref: str = Field(min_length=1, max_length=255)
    workspace_id: str | None = Field(default=None, min_length=1, max_length=255)
    limits: dict[str, int | float | None] = Field(default_factory=dict)
    expected_agent_version: int | None = Field(default=None, ge=1)
    purpose: str = Field(default="execution.create", min_length=1, max_length=128)


class ControlExecutionRequest(_RequestModel):
    action: str = Field(pattern="^(PAUSE|RESUME|CANCEL)$")
    expected_state_version: int | None = Field(default=None, ge=1)
    reason: str = Field(default="user_requested", min_length=1, max_length=128)
    purpose: str = Field(default="execution.control", min_length=1, max_length=128)


class ExecutionInputRequest(_RequestModel):
    input_ref: str = Field(min_length=1, max_length=4096)
    expected_state_version: int = Field(ge=1)
    purpose: str = Field(default="execution.input", min_length=1, max_length=128)


class OpenStreamRequest(_RequestModel):
    execution_ids: list[str] = Field(min_length=1, max_length=64)
    event_types: list[str] = Field(default_factory=list, max_length=32)
    purpose: str = Field(default="execution.observe", min_length=1, max_length=128)

    @field_validator("execution_ids")
    @classmethod
    def _unique_ids(cls, values: list[str]) -> list[str]:
        if any(not item.strip() or len(item) > 255 for item in values) or len(set(values)) != len(values):
            raise ValueError("execution_ids must be unique bounded identifiers")
        return values


class ReadStreamRequest(_RequestModel):
    cursor: str = Field(min_length=3, max_length=4096)
    maximum_events: int = Field(default=100, ge=1, le=100)


class ProviderSetupRequest(_RequestModel):
    api_key: SecretStr | None = Field(default=None)
    base_url: str | None = Field(default=None, min_length=8, max_length=2048)
    # Only custom providers have a name of their own.
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    enabled: bool = True
    purpose: str = Field(default="provider.configure", min_length=1, max_length=128)
    risk_acknowledged: bool | None = None
    risk_acknowledged_at: datetime | str | None = None


class CustomProviderCreateRequest(_RequestModel):
    display_name: str = Field(min_length=1, max_length=80)
    base_url: str = Field(min_length=8, max_length=2048)
    api_key: SecretStr | None = Field(default=None)
    enabled: bool = True


class CustomProviderTestRequest(_RequestModel):
    base_url: str = Field(min_length=8, max_length=2048)
    api_key: SecretStr | None = Field(default=None)
    # Set when testing a saved provider without retyping its key.
    provider: str | None = Field(default=None, min_length=1, max_length=32)


class ProviderApiKeyCreateRequest(_RequestModel):
    api_key: SecretStr = Field(min_length=4, max_length=4096)
    label: str | None = Field(default=None, max_length=255)


class ProviderApiKeyRenameRequest(_RequestModel):
    label: str | None = Field(default=None, max_length=255)


class ProviderApiKeyReorderRequest(_RequestModel):
    ordered_ids: list[int] = Field(min_length=1, max_length=64)


class ProviderKeyCooldownRequest(_RequestModel):
    seconds: int = Field(ge=1, le=86400)


class ProviderCustomModelRequest(_RequestModel):
    model_id: str = Field(min_length=1, max_length=512)
    display_name: str | None = Field(default=None, min_length=1, max_length=512)
    output_modalities: list[str] | None = Field(default=None, max_length=4)


class ConversationSelectionRequest(_RequestModel):
    provider: str = Field(min_length=1, max_length=32)
    model_id: str = Field(min_length=1, max_length=512)


class CreateConversationGoal(_RequestModel):
    """`/goal <objetivo>` typed on the home screen: the conversation is born with the goal already running (G1)."""
    # The goal module's ceiling (100,000): a detailed brief is a normal /goal; the first message carries what fits.
    objective: str = Field(min_length=1, max_length=100_000)
    max_tokens: int | None = None


class CreateConversationRequest(_RequestModel):
    message: str = Field(default="", max_length=16000)
    selection: ConversationSelectionRequest
    workspace_id: str | None = Field(default=None, min_length=1, max_length=255)
    project_id: str | None = Field(default=None, min_length=1, max_length=255)
    workspace_path: str | None = Field(default=None, max_length=4096)
    workspace_acknowledged_risk: bool = False
    attachments: list[str] = Field(default_factory=list, max_length=MAX_FILES_PER_MESSAGE)
    code_mode: str = Field(default="chat", pattern="^(auto|code|chat|friend|pulse)$")
    permission_mode: str | None = Field(default=None, pattern="^(accept_edits|plan_mode|ask_permissions|full_autonomy|auto|dont_ask|default|acceptEdits|plan|bypassPermissions|dontAsk|manual)$")
    live_mode: bool = False
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max|ultra)$")
    boost: bool = False
    # W6: what `orin code` attaches to the turn; accepted only with this run's CLI token.
    cli: CliTurnOptions | None = None
    # The goal is created with the conversation and bound to its first turn, whose message is the objective.
    goal: CreateConversationGoal | None = None


class _GoalRefused(Exception):
    """The goal of a create-conversation request was refused: unwind like any failure, then answer with this."""

    def __init__(self, response: JSONResponse) -> None:
        super().__init__("goal refused")
        self.response = response


class HostRequestAnswer(_RequestModel):
    """`orin code`'s answer to a question its turn asked the SDK host (W6)."""
    response: dict[str, Any]


class UpdateConversationPermissionModeRequest(_RequestModel):
    permission_mode: str = Field(pattern="^(accept_edits|plan_mode|ask_permissions|full_autonomy|auto|dont_ask|default|acceptEdits|plan|bypassPermissions|dontAsk|manual)$")


class UpdateConversationProjectRequest(_RequestModel):
    project_id: str | None = Field(default=None, min_length=1, max_length=255)


class InspectNewWorkspaceFolderRequest(_RequestModel):
    path: str | None = Field(default=None, max_length=4096)
    project_id: str | None = Field(default=None, min_length=1, max_length=255)


class RewindMessageRequest(_RequestModel):
    # W7: "code" restores the files, "conversation" forks the conversation before the message, "both" does both.
    mode: str = Field(default="code", pattern="^(code|conversation|both)$")
    # W7: files too large for an undo copy that the person chose to rewind anyway (the 409 named them).
    force_unbacked: list[Annotated[str, Field(min_length=1, max_length=4096)]] = Field(default_factory=list, max_length=50)


class AddDirectoryRequest(_RequestModel):
    path: str = Field(min_length=1, max_length=1024)


# A turn in one of these states may still be writing files: a rewind now would race it (W4).
_TURN_BUSY_STATES = frozenset({"queued", "running", "cancelling"})
_COMPACT_BUSY_STATES = _TURN_BUSY_STATES | frozenset({"starting", "streaming", "waiting_user"})


def _turn_in_flight(conversation: Mapping[str, object]) -> bool:
    if str(conversation.get("state") or "") in _TURN_BUSY_STATES:
        return True
    turns = conversation.get("turns")
    return isinstance(turns, list) and any(isinstance(turn, Mapping) and str(turn.get("state") or "") in _TURN_BUSY_STATES for turn in turns)


def _turn_busy_for_compact(conversation: Mapping[str, object]) -> bool:
    if str(conversation.get("state") or "") in _COMPACT_BUSY_STATES:
        return True
    turns = conversation.get("turns")
    return isinstance(turns, list) and any(
        isinstance(turn, Mapping) and str(turn.get("state") or "") in _COMPACT_BUSY_STATES
        for turn in turns
    )


class InspectWorkspaceFolderRequest(_RequestModel):
    path: str | None = Field(default=None, max_length=4096)


class AttachWorkspaceFolderRequest(_RequestModel):
    path: str = Field(min_length=1, max_length=4096)
    acknowledged_risk: bool = False


class CreateProjectRequest(_RequestModel):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    workspace_path: str | None = Field(default=None, max_length=4096)
    workspace_acknowledged_risk: bool = False
    source_conversation_id: str | None = Field(default=None, min_length=1, max_length=255)


class UpdateProjectRequest(_RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)


class UpdateMemoryRequest(_RequestModel):
    fact: str = Field(min_length=1, max_length=4000)


class QueueConversationInputRequest(_RequestModel):
    message: str = Field(default="", max_length=16000)
    attachments: list[str] = Field(default_factory=list, max_length=MAX_FILES_PER_MESSAGE)


class SendConversationAgentMessageRequest(_RequestModel):
    message: str = Field(min_length=1, max_length=8000)


class UpdateSubagentModeRequest(_RequestModel):
    mode: str = Field(pattern="^(background|inline)$")
    release_waiting: bool | None = None


class CompactConversationRequest(_RequestModel):
    instructions: str | None = Field(default=None, max_length=4000)


class SendConversationMessageRequest(_RequestModel):
    message: str = Field(default="", max_length=16000)
    attachments: list[str] = Field(default_factory=list, max_length=MAX_FILES_PER_MESSAGE)
    selection: ConversationSelectionRequest | None = None
    code_mode: str = Field(default="chat", pattern="^(auto|code|chat|friend|pulse)$")
    permission_mode: str | None = Field(default=None, pattern="^(accept_edits|plan_mode|ask_permissions|full_autonomy|auto|dont_ask|default|acceptEdits|plan|bypassPermissions|dontAsk|manual)$")
    live_mode: bool = False
    effort: str | None = Field(default=None, pattern="^(low|medium|high|xhigh|max|ultra)$")
    boost: bool = False
    # W6: what `orin code` attaches to the turn; accepted only with this run's CLI token.
    cli: CliTurnOptions | None = None


class SkillDependenciesRequest(_RequestModel):
    skills: list[str] = Field(default_factory=list, max_length=24)
    tools: list[str] = Field(default_factory=list, max_length=24)


class CreateSkillRequest(_RequestModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=2000)
    version: str = Field(default="1.0.0", min_length=5, max_length=64)
    tags: list[str] = Field(default_factory=list, max_length=24)
    capabilities: list[str] = Field(default_factory=list, max_length=24)
    when_to_use: list[str] = Field(default_factory=list, max_length=24)
    when_not_to_use: list[str] = Field(default_factory=list, max_length=24)
    requires_tools: list[str] = Field(default_factory=list, max_length=24)
    dependencies: SkillDependenciesRequest = Field(default_factory=SkillDependenciesRequest)
    instructions: str = Field(min_length=1, max_length=32000)


class UpdateSkillRequest(_RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, min_length=1, max_length=2000)
    version: str | None = Field(default=None, min_length=5, max_length=64)
    tags: list[str] | None = Field(default=None, max_length=24)
    capabilities: list[str] | None = Field(default=None, max_length=24)
    when_to_use: list[str] | None = Field(default=None, max_length=24)
    when_not_to_use: list[str] | None = Field(default=None, max_length=24)
    requires_tools: list[str] | None = Field(default=None, max_length=24)
    dependencies: SkillDependenciesRequest | None = None
    instructions: str | None = Field(default=None, min_length=1, max_length=32000)


class UpdateSkillProposalRequest(_RequestModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    description: str | None = Field(default=None, min_length=1, max_length=2000)
    when_to_use: list[str] | None = Field(default=None, max_length=24)
    when_not_to_use: list[str] | None = Field(default=None, max_length=24)
    requires_tools: list[str] | None = Field(default=None, max_length=24)
    tags: list[str] | None = Field(default=None, max_length=24)
    instructions: str | None = Field(default=None, min_length=1, max_length=32000)


class AgentSkillsRequest(_RequestModel):
    mode: str = Field(pattern="^(auto|pinned)$")
    skill_ids: list[str] = Field(default_factory=list, max_length=100)


class McpProposeServerRequest(_RequestModel):
    display_name: str = Field(min_length=1, max_length=255)
    catalog_id: str | None = Field(default=None, max_length=64)
    slug: str | None = Field(default=None, max_length=32)
    transport: str | None = Field(default=None, pattern="^(stdio|http)$")
    command: str | None = Field(default=None, max_length=512)
    args: list[str] = Field(default_factory=list, max_length=32)
    url: str | None = Field(default=None, max_length=2048)
    secret_names: list[str] = Field(default_factory=list, max_length=16)


class McpApproveServerRequest(_RequestModel):
    secrets: dict[str, SecretStr] = Field(default_factory=dict)


class McpEnabledRequest(_RequestModel):
    enabled: bool


class PluginReferenceRequest(_RequestModel):
    reference: str = Field(min_length=1, max_length=1024)


class PluginInferMcpRequest(_RequestModel):
    source_url: str = Field(min_length=1, max_length=2048)


class PluginEnabledRequest(_RequestModel):
    enabled: bool


class PluginConfigRequest(_RequestModel):
    values: dict[str, Any]


class OmniRouteRuntimeRequest(_RequestModel):
    auto_start: bool


class AutostartRequest(_RequestModel):
    enabled: bool


class OmniRouteRuntimeActionRequest(_RequestModel):
    action: str = Field(pattern="^(start|stop|restart)$")


class AgentRuntimeSettingsRequest(_RequestModel):
    max_iterations: int | None = Field(default=None, ge=1)
    subagent_max_iterations: int | None = Field(default=None, ge=1)
    cli_max_processes: int | None = Field(default=None, ge=1)


class CodeModeSettingsRequest(_RequestModel):
    autonomy: str = Field(
        pattern="^(approval_required|code_autonomy|full_autonomy|ask_permissions|accept_edits|plan_mode|auto|dont_ask)$"
    )
    system_notifications: bool = False
    monitoring_enabled: bool = True
    notify_permissions: bool = True
    notify_completion: bool = True
    notification_sound: bool = True


class ToolPermissionDecisionRequest(_RequestModel):
    request_id: str = Field(min_length=1, max_length=128)
    decision: str = Field(pattern="^(allow_once|allow_conversation|allow_always|deny)$")
    reason: str | None = Field(default=None, max_length=512)


class ConversationWorktreeRequest(_RequestModel):
    action: str = Field(default="enter", pattern="^(enter|exit|create|remove|status|list)$")
    name: str | None = Field(default=None, max_length=64)
    base_branch: str | None = Field(default=None, max_length=128)
    cleanup: str = Field(default="keep", pattern="^(keep|remove)$")
    force: bool = False
    enabled: bool | None = None



class VisionModelRequest(_RequestModel):
    provider: str | None = Field(default=None, max_length=32)
    model_id: str | None = Field(default=None, max_length=512)


class ApiServices:
    """Dependency container. All dependencies are application/security ports."""

    def __init__(
        self,
        *,
        security: SecurityService | None = None,
        execution_application: ExecutionApplication | None = None,
        execution_query: ResourceApplication | None = None,
        resource_services: dict[str, ResourceApplication] | None = None,
        provider_configuration: ProviderConfigurationApplication | None = None,
        provider_api_keys: ProviderApiKeyApplication | None = None,
        cli_accounts: object | None = None,
        provider_catalog: ProviderModelCatalogApplication | None = None,
        conversation_application: ConversationApplication | None = None,
        projects: object | None = None,
        skills: object | None = None,
        mcp: object | None = None,
        mcp_oauth: object | None = None,
        plugins: object | None = None,
        omniroute_runtime: object | None = None,
        agentic_runtime: object | None = None,
        events: InMemoryClientEventStream | None = None,
        workspace_root: str | Path | None = None,
        local_workspaces: object | None = None,
        uploads: object | None = None,
        vision_model_settings: object | None = None,
        media_model_settings: object | None = None,
        scheduled_chats: object | None = None,
        accounts: object | None = None,
        capabilities: InstanceCapabilities | None = None,
        public_origin: str | None = None,
        file_history_root: str | Path | None = None,
        conversation_directories: object | None = None,
        friend_persona: object | None = None,
        friend_memory_factory: object | None = None,
        skill_proposals: SkillProposalStore | None = None,
        discord_store: object | None = None,
        discord_bridge: object | None = None,
        quota_service: object | None = None,
        quota_poller: object | None = None,
        context_observations: object | None = None,
        verification_reviews: object | None = None,
        memory_consolidation_runner: Callable[[str], Any] | None = None,
        memory_consolidation_state: object | None = None,
        sandbox_manager: Any | None = None,
        sandbox_self_test: Any | None = None,
        preview_servers: Any | None = None,
        pulse_store: Any | None = None,
        pulse_soul_sync: Any | None = None,
        pulse_engine: Any | None = None,
        notification_router: Any | None = None,
        presence_store: Any | None = None,
        mobile_push_dispatcher: Any | None = None,
        remote_access: Any | None = None,
        orin_pc: Any | None = None,
    ) -> None:
        self.security = security or InMemorySecurityService()
        self.accounts = accounts
        self.capabilities = capabilities or InstanceCapabilities.for_mode(RuntimeMode.LOCAL)
        self.public_origin = public_origin
        self.execution_application = execution_application
        self.execution_query = execution_query
        self.resource_services = resource_services or {}
        self.provider_configuration = provider_configuration
        self.provider_api_keys = provider_api_keys
        self.cli_accounts = cli_accounts
        self.provider_catalog = provider_catalog
        self.conversation_application = conversation_application
        self.projects = projects
        self.skills = skills
        self.mcp = mcp
        self.mcp_oauth = mcp_oauth
        self.plugins = plugins
        self.local_workspaces = local_workspaces
        self.omniroute_runtime = omniroute_runtime
        self.agentic_runtime = agentic_runtime
        self.events = events or InMemoryClientEventStream()
        self.workspace_root = Path(workspace_root) if workspace_root is not None else None
        if skill_proposals is not None:
            self.skill_proposals = skill_proposals
        elif self.workspace_root is not None and not os.getenv("ORIN_DATA_DIR"):
            self.skill_proposals = SkillProposalStore(base_dir=self.workspace_root / ".orin-skill-proposals")
        else:
            self.skill_proposals = SkillProposalStore()
        self.uploads = uploads
        self.vision_model_settings = vision_model_settings
        self.media_model_settings = media_model_settings
        self.scheduled_chats = scheduled_chats
        self.file_history_root = Path(file_history_root) if file_history_root is not None else None
        # W4 /add-dir: ConversationDirectoryStore (host folders only: closed with capabilities.host_folders).
        self.conversation_directories = conversation_directories
        self.friend_persona = friend_persona
        self.friend_memory_factory = friend_memory_factory
        self.discord_store = discord_store
        self.discord_bridge = discord_bridge
        self.quota_service = quota_service
        self.quota_poller = quota_poller
        self.context_observations = context_observations
        self.verification_reviews = verification_reviews
        self.memory_consolidation_runner = memory_consolidation_runner
        self.memory_consolidation_state = memory_consolidation_state
        self.sandbox_manager = sandbox_manager
        self.sandbox_self_test = sandbox_self_test
        self.preview_servers = preview_servers
        self.pulse_store = pulse_store
        self.pulse_soul_sync = pulse_soul_sync
        self.pulse_engine = pulse_engine
        self.notification_router = notification_router
        self.presence_store = presence_store
        self.mobile_push_dispatcher = mobile_push_dispatcher
        self.remote_access = remote_access
        self.orin_pc = orin_pc

    def managed_root_for(self, user_id: str) -> Path:
        """Where a profile's managed workspaces live; an explicit root (tests) wins."""
        return self.workspace_root if self.workspace_root is not None else orin_paths().user_workspaces(user_id)

    def history_root(self) -> Path:
        """Where per-message file history lives; an explicit root (tests) wins."""
        return self.file_history_root if self.file_history_root is not None else orin_paths().data / "file-history"


def deliver_to_waiting_question(
    app_port: object, user_id: str, conversation_id: str, payload: Any, idempotency_key: str,
) -> dict[str, object] | None:
    """A plain message for a turn stopped inside ask_user is its answer: it goes to the queue that turn reads.

    Sent as a normal follow-up it would become a new turn queued behind the asking one, which would then wait
    for its answer until the deadline while the session looked busy (chat_7dcd6dde, 25/11/2026). Commands,
    attachments and CLI options keep the normal path. The result keeps the message receipt fields.
    """
    if getattr(payload, "attachments", None) or getattr(payload, "cli", None) is not None:
        return None
    text = str(getattr(payload, "message", "") or "").strip()
    if not text or text.startswith(("/", "!")):
        return None
    finder = getattr(app_port, "live_question_turn", None)
    enqueue = getattr(app_port, "enqueue", None)
    if not callable(finder) or not callable(enqueue):
        return None
    live = finder(conversation_id, user_id)
    if not live:
        return None
    queued = enqueue(user_id, conversation_id, str(payload.message), idempotency_key)
    if not queued.get("queued"):
        # The turn ended in between and enqueue already sent the text as a new turn: report that turn.
        return {**live, "turn_id": queued.get("turn_id"), "message_id": queued.get("message_id"), "state": queued.get("state"), "queued": False}
    return {**live, "queued": True, "queue_id": queued.get("queue_id")}


class StartMcpOAuthRequest(BaseModel):
    client_id: str | None = Field(default=None, max_length=512)
    client_secret: str | None = Field(default=None, max_length=2048)


def create_app(services: ApiServices) -> FastAPI:
    app = FastAPI(title="AgentOS API", version="1.0", default_response_class=OrinORJSONResponse)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, __: RequestValidationError) -> JSONResponse:
        return _error(422, "VALIDATION", "invalid_request", retryable=False)

    @app.exception_handler(AuthenticationError)
    async def authentication_error(_: Request, __: AuthenticationError) -> JSONResponse:
        return _error(401, "AUTHENTICATION", "authentication_required", retryable=False)

    @app.exception_handler(AuthorizationError)
    async def authorization_error(_: Request, __: Exception) -> JSONResponse:
        return _error(403, "AUTHORIZATION", "access_denied", retryable=False)

    @app.exception_handler(PermissionError)
    async def permission_error(_: Request, __: Exception) -> JSONResponse:
        return _error(403, "AUTHORIZATION", "access_denied", retryable=False)

    @app.exception_handler(RateLimitError)
    async def rate_limit_error(_: Request, __: RateLimitError) -> JSONResponse:
        return _error(429, "RATE_LIMITED", "rate_limited", retryable=True, retry_after=60)

    @app.exception_handler(AccountError)
    async def account_error(_: Request, exc: AccountError) -> JSONResponse:
        return _error(exc.status, exc.category, exc.code, retryable=exc.retryable, retry_after=exc.retry_after)

    @app.exception_handler(AdminRequiredError)
    async def admin_required(_: Request, __: AdminRequiredError) -> JSONResponse:
        return _error(403, "AUTHORIZATION", "admin_required", retryable=False)

    @app.exception_handler(PasswordChangeRequiredError)
    async def password_change_required(_: Request, __: PasswordChangeRequiredError) -> JSONResponse:
        return _error(403, "AUTHORIZATION", "password_change_required", retryable=False)

    @app.exception_handler(CapabilityUnavailable)
    async def capability_unavailable(_: Request, __: CapabilityUnavailable) -> JSONResponse:
        return _error(404, "NOT_FOUND", "capability_unavailable", retryable=False)

    @app.exception_handler(ArchiveRejected)
    async def archive_rejected(_: Request, __: ArchiveRejected) -> JSONResponse:
        return _error(422, "VALIDATION", "archive_rejected", retryable=False)

    @app.exception_handler(ApplicationConflictError)
    async def conflict_error(_: Request, exc: ApplicationConflictError) -> JSONResponse:
        message = getattr(exc, "message", None)
        return _error(
            409,
            "CONFLICT",
            getattr(exc, "code", "execution_conflict") or "execution_conflict",
            retryable=bool(getattr(exc, "retryable", True)),
            details={"message": message} if message else None,
        )

    @app.exception_handler(ApplicationIndeterminateError)
    async def indeterminate_error(_: Request, __: ApplicationIndeterminateError) -> JSONResponse:
        return _error(409, "INDETERMINATE", "execution_indeterminate", retryable=True, retry_after=2)

    @app.exception_handler(ApplicationValidationError)
    async def application_validation_error(_: Request, __: ApplicationValidationError) -> JSONResponse:
        return _error(422, "VALIDATION", "invalid_request", retryable=False)

    @app.exception_handler(ProviderCredentialRejectedError)
    async def provider_credential_rejected(_: Request, __: ProviderCredentialRejectedError) -> JSONResponse:
        return _error(422, "VALIDATION", "provider_credentials_rejected", retryable=False)

    @app.exception_handler(UploadRejected)
    async def upload_rejected(_: Request, __: UploadRejected) -> JSONResponse:
        return _error(422, "VALIDATION", "upload_rejected", retryable=False)

    @app.exception_handler(ApplicationNotFoundError)
    async def not_found_error(_: Request, __: ApplicationNotFoundError) -> JSONResponse:
        return _error(404, "NOT_FOUND", "resource_not_found", retryable=False)

    from agentos.shared_pool.budget import SharedPoolDailyLimitReached

    @app.exception_handler(SharedPoolDailyLimitReached)
    async def shared_pool_limit_reached(_: Request, exc: SharedPoolDailyLimitReached) -> JSONResponse:
        return _error(
            429,
            "RATE_LIMITED",
            exc.code,
            retryable=False,
            details=exc.to_dict(),
        )

    @app.exception_handler(LookupError)
    async def lookup_error(_: Request, __: LookupError) -> JSONResponse:
        return _error(422, "VALIDATION", "selection_not_available", retryable=False)

    @app.exception_handler(ProviderCatalogUnavailable)
    async def provider_catalog_unavailable(_: Request, __: ProviderCatalogUnavailable) -> JSONResponse:
        return _error(503, "PROVIDER", "provider_catalog_unavailable", retryable=True)

    @app.exception_handler(CursorError)
    async def cursor_error(_: Request, __: CursorError) -> JSONResponse:
        # code "cursor_invalid" is one of the frontend's RESYNC_CODES
        # (frontend/src/api/errors.ts): the client already knows to drop its
        # cursor and open a fresh stream binding on this response.
        return _error(409, "CONFLICT", "cursor_invalid", retryable=True)

    @app.exception_handler(SkillNotFound)
    async def skill_not_found(_: Request, __: SkillNotFound) -> JSONResponse:
        # Skills resolve inside the caller's own scope, so another profile's
        # skill and one that never existed are the same answer.
        return _error(404, "NOT_FOUND", "resource_not_found", retryable=False)

    @app.exception_handler(McpServerNotFound)
    async def mcp_server_not_found(_: Request, __: McpServerNotFound) -> JSONResponse:
        return _error(404, "NOT_FOUND", "resource_not_found", retryable=False)

    @app.exception_handler(McpConnectionFailed)
    async def mcp_connection_failed(_: Request, __: McpConnectionFailed) -> JSONResponse:
        return _error(502, "MCP", "mcp_connection_failed", retryable=True)

    @app.exception_handler(McpAuthorizationRequired)
    async def mcp_authorization_required(_: Request, __: McpAuthorizationRequired) -> JSONResponse:
        return _error(409, "MCP", "mcp_authorization_required", retryable=False)

    @app.exception_handler(McpOAuthUnsupported)
    async def mcp_oauth_unsupported(_: Request, __: McpOAuthUnsupported) -> JSONResponse:
        return _error(422, "MCP", "mcp_oauth_unsupported", retryable=False)

    @app.exception_handler(McpOAuthUnreachable)
    async def mcp_oauth_unreachable(_: Request, __: McpOAuthUnreachable) -> JSONResponse:
        return _error(502, "MCP", "mcp_oauth_unreachable", retryable=True)

    @app.exception_handler(McpOAuthClientIdRequired)
    async def mcp_oauth_client_id_required(_: Request, exc: McpOAuthClientIdRequired) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"error": {"code": "MCP_OAUTH_CLIENT_ID_REQUIRED", "message": str(exc), "retryable": False}},
        )

    @app.exception_handler(McpServiceError)
    async def mcp_service_error(_: Request, __: McpServiceError) -> JSONResponse:
        return _error(422, "VALIDATION", "invalid_request", retryable=False)

    @app.exception_handler(PluginServiceError)
    async def plugin_service_error(_: Request, exc: PluginServiceError) -> JSONResponse:
        return _error(409, "CONFLICT", exc.code, retryable=False)

    @app.exception_handler(Exception)
    async def internal_error(_: Request, __: Exception) -> JSONResponse:
        return _error(500, "INTERNAL", "internal_error", retryable=False)

    def _is_remote_boundary(conn: Request | WebSocket) -> bool:
        if bool(conn.scope.get("orin_remote_boundary", False)):
            return True
        if getattr(services.security, "requires_loopback_client", False):
            client_host = conn.client.host if conn.client is not None else None
            if not _is_loopback_client(client_host):
                return True
            if conn.headers.get("cf-connecting-ip") or conn.headers.get("x-forwarded-for"):
                return True
        return False

    def _remote_access_running() -> bool:
        manager = getattr(services, "remote_access", None)
        return manager is not None and bool(getattr(manager, "is_running", False))

    def principal_for(request: Request, *, mutable: bool = False, allow_pending_password: bool = False) -> AuthenticatedPrincipal:
        authorization = request.headers.get("authorization", "")
        bearer = authorization[7:] if authorization.lower().startswith("bearer ") else None
        session_cookie = request.cookies.get("agentos_session")
        if getattr(services.security, "requires_loopback_client", False) and _is_remote_boundary(request):
            if not _remote_access_running():
                raise AuthenticationError("loopback access is required")
            auth_remote = getattr(services.security, "authenticate_remote", None)
            if not callable(auth_remote):
                raise AuthenticationError("loopback access is required")
            principal = auth_remote(bearer_token=bearer, session_id=session_cookie)
        else:
            principal = services.security.authenticate(bearer_token=bearer, session_id=session_cookie)
        scopes = getattr(principal, "scopes", frozenset())
        # Checked here rather than only in authorize(): a route that forgets to
        # call authorize() must still not serve a profile holding a temporary
        # password.
        if "password_change" in scopes and "api" not in scopes and not allow_pending_password:
            raise PasswordChangeRequiredError("password change required")
        if mutable:
            services.security.validate_csrf(principal, request.headers.get("x-csrf-token"), request.headers.get("origin"))
        return principal

    def _is_ws_server_mode() -> bool:
        # R2-B04: derive runtime mode from services.capabilities (single source of truth
        # shared with the rest of the API), never falling back to LOCAL via env absence.
        caps = getattr(services, "capabilities", None)
        if caps is not None and (
            bool(getattr(caps, "user_admin", False))
            or bool(getattr(caps, "profile_files", False))
        ):
            return True
        mode_raw = getattr(services, "mode", None)
        if mode_raw is not None:
            return str(getattr(mode_raw, "value", mode_raw)).strip().lower() == "server"
        return False

    def _ws_public_origin(websocket: WebSocket | None = None) -> str:
        direct = str(getattr(services, "public_origin", None) or "").strip().rstrip("/")
        if direct:
            return direct
        if websocket is not None and _is_remote_boundary(websocket) and _remote_access_running():
            manager = getattr(services, "remote_access", None)
            origin = manager.active_public_origin() if manager is not None else None
            return str(origin or "").strip().rstrip("/")
        return ""

    def _is_allowed_ws_origin(origin: str, websocket: WebSocket) -> bool:
        from urllib.parse import urlsplit
        clean = str(origin or "").strip()
        if not clean:
            return False
        is_server_mode = _is_ws_server_mode()
        public_origin = _ws_public_origin(websocket)

        try:
            got = urlsplit(clean)
        except Exception:
            return False

        # An HTTP Origin header never carries a path, query, fragment or userinfo.
        if got.path or got.query or got.fragment or got.username is not None or got.password is not None:
            return False

        # B-09 / R2-B04: In RuntimeMode.SERVER or whenever public_origin is configured,
        # ONLY the exact configured public_origin is allowed; SERVER without public_origin fails closed.
        if is_server_mode or public_origin:
            if not public_origin:
                return False
            try:
                pub = urlsplit(public_origin)
            except Exception:
                return False
            if pub.path or pub.query or pub.fragment or pub.username is not None or pub.password is not None:
                return False
            return (
                pub.scheme.lower() == got.scheme.lower()
                and pub.netloc.lower() == got.netloc.lower()
            )

        # Local mode: app:// is ONLY allowed inside packaged Electron with an explicit Orin host.
        if got.scheme.lower() == "app":
            packaged = str(
                os.getenv("ORIN_ELECTRON_PACKAGED")
                or os.getenv("ORIN_DESKTOP_PACKAGED")
                or ""
            ).strip().lower()
            return packaged in {"1", "true", "yes"} and got.netloc.lower() in {"orin", "-"}

        if got.scheme.lower() not in {"http", "https"}:
            return False

        # Local mode: accept ONLY the exact origin of the backend serving this WebSocket
        # (exact host + exact port, preventing cross-port CSWSH from other localhost servers).
        ws_scheme = str(getattr(websocket.url, "scheme", "") or "").lower()
        expected_http_scheme = "https" if ws_scheme == "wss" else "http"
        host_header = str(websocket.headers.get("host") or "").strip().lower()
        if host_header:
            if got.scheme.lower() == expected_http_scheme and got.netloc.lower() == host_header:
                return True
        backend_host = str(os.getenv("ORIN_BACKEND_HOST") or "").strip().lower()
        backend_port = str(os.getenv("ORIN_BACKEND_PORT") or "").strip()
        if backend_host and backend_port.isdigit():
            expected_netloc = f"{backend_host}:{backend_port}"
            if got.scheme.lower() == expected_http_scheme and got.netloc.lower() == expected_netloc:
                return True
            if (
                backend_host == "127.0.0.1"
                and got.scheme.lower() == expected_http_scheme
                and got.netloc.lower() == f"localhost:{backend_port}"
            ):
                return True
        return False

    def principal_for_websocket(
        websocket: WebSocket,
        *,
        expected_purpose: str | None = None,
    ) -> tuple[AuthenticatedPrincipal, str | None]:
        from .browser_control_routes import WebSocketAuthError
        remote_ws = getattr(services.security, "requires_loopback_client", False) and _is_remote_boundary(websocket)
        if remote_ws and not _remote_access_running():
            raise WebSocketAuthError(4403, "loopback access is required")

        stream_ticket = (websocket.query_params.get("ticket") or "").strip() or None
        authorization = websocket.headers.get("authorization", "")
        bearer = authorization[7:] if authorization.lower().startswith("bearer ") else None
        chosen_subprotocol: str | None = None
        if bearer is None and stream_ticket is None:
            raw_proto = websocket.headers.get("sec-websocket-protocol", "")
            for item in (part.strip() for part in raw_proto.split(",") if part.strip()):
                if item.startswith("orin.bearer.") and len(item) > len("orin.bearer."):
                    bearer = item[len("orin.bearer."):]
                    chosen_subprotocol = item
                    break
                if item.startswith("bearer.") and len(item) > len("bearer."):
                    bearer = item[len("bearer."):]
                    chosen_subprotocol = item
                    break

        session_cookie = websocket.cookies.get("agentos_session")
        raw_origin = websocket.headers.get("origin")
        is_server_mode = _is_ws_server_mode()
        public_origin = _ws_public_origin(websocket)

        # R2-B04: SERVER mode without public_origin fails closed regardless of Origin or auth method.
        if is_server_mode and not public_origin:
            raise WebSocketAuthError(4403, "origin not allowed")

        if raw_origin is not None:
            # Any supplied Origin header (including empty or whitespace-only) must match strictly.
            if not _is_allowed_ws_origin(raw_origin, websocket):
                raise WebSocketAuthError(4403, "origin not allowed")
        elif session_cookie and not bearer and not stream_ticket:
            # Cookie-authenticated WebSockets MUST provide a valid Origin header in every mode.
            raise WebSocketAuthError(4403, "origin required for cookie authentication")

        try:
            if stream_ticket is not None:
                auth_ticket = getattr(services.security, "authenticate_stream_ticket", None)
                if not callable(auth_ticket) or not expected_purpose:
                    raise AuthenticationError("stream ticket authentication unavailable")
                principal = auth_ticket(stream_ticket, expected_purpose=expected_purpose)
            elif remote_ws:
                auth_remote = getattr(services.security, "authenticate_remote", None)
                if not callable(auth_remote):
                    raise AuthenticationError("loopback access is required")
                principal = auth_remote(
                    bearer_token=bearer,
                    session_id=session_cookie,
                )
            else:
                principal = services.security.authenticate(
                    bearer_token=bearer,
                    session_id=session_cookie,
                )
        except Exception as exc:
            raise WebSocketAuthError(4401, "unauthorized") from exc
        scopes = getattr(principal, "scopes", frozenset())
        if "password_change" in scopes and "api" not in scopes:
            raise WebSocketAuthError(4403, "password change required")
        return principal, chosen_subprotocol

    def capability(name: str):
        """Route dependency: FastAPI calls dependencies before validating the
        body, so a closed capability answers 404 even for a malformed request."""
        def check() -> None:
            services.capabilities.require(name)
        return Depends(check)

    def context(principal: AuthenticatedPrincipal, *, agent_id: str, execution_id: str, workspace_id: str | None, purpose: str) -> dict[str, str | None]:
        # correlation_id is derived deterministically from execution_id (not a fresh
        # value per request): the real persistence adapter scopes every read/write to
        # the exact context an execution record was created with, so create/control/
        # input/get on the same execution must agree on this value or later calls
        # silently miss the record.
        return {
            "user_id": principal.user_id,
            "workspace_id": workspace_id,
            "agent_id": agent_id,
            "execution_id": execution_id,
            "correlation_id": f"corr_{execution_id}",
            "purpose": purpose,
            "credential_ref": principal.credential_ref,
        }

    def require_port(port: object | None) -> object:
        if port is None:
            raise RuntimeError("application service is unavailable")
        return port

    @app.post("/v1/executions", status_code=202)
    def create_execution(payload: CreateExecutionRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="execution.create", origin=request.headers.get("origin"))
        idempotency_key = _idempotency(request)
        # execution_id is derived from (credential, idempotency_key) rather than a
        # fresh random value: a random id assigned before idempotency is even
        # considered means retries of the same create request would each build a
        # *different* execution record instead of resolving to the one already
        # committed, defeating the idempotency contract this endpoint documents.
        execution_id = f"exe_{sha256(f'{principal.credential_ref}|{idempotency_key}'.encode()).hexdigest()}"
        services.security.authorize(principal, action="execution.create", resource_id=payload.agent_id, purpose=payload.purpose)
        command = {
            "operation_id": f"op_{uuid4().hex}",
            "context": context(principal, agent_id=payload.agent_id, execution_id=execution_id, workspace_id=payload.workspace_id, purpose=payload.purpose),
            "task_ref": payload.task_ref,
            "limits": payload.limits,
            "expected_agent_version": payload.expected_agent_version,
            "idempotency_key": idempotency_key,
            "requested_at": datetime.now(UTC),
        }
        result = require_port(services.execution_application).create(command)  # type: ignore[union-attr]
        return JSONResponse(_receipt(result, execution_id), status_code=202)

    @app.post("/v1/uploads", status_code=201)
    async def create_upload(request: Request, file: UploadFile = File(...)) -> JSONResponse:
        def _auth() -> AuthenticatedPrincipal:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=None, purpose="conversation.upload")
            return principal

        principal = await run_in_threadpool(_auth)
        # The staging area applies the per-kind limit once the content is classified (audio and video get a higher one).
        data = await file.read(max(MAX_UPLOAD_BYTES, MAX_MEDIA_UPLOAD_BYTES) + 1)
        staged = await run_in_threadpool(
            require_port(services.uploads).store,  # type: ignore[union-attr]
            principal.user_id,
            file.filename or "arquivo",
            data,
        )
        return JSONResponse({
            "upload_id": staged.upload_id, "filename": staged.filename,
            "media_type": staged.media_type, "kind": staged.kind, "bytes": staged.bytes,
        }, status_code=201)

    @app.delete("/v1/uploads/{upload_id}", status_code=204)
    async def delete_upload(upload_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=None, purpose="conversation.upload")
            if not require_port(services.uploads).discard(principal.user_id, upload_id):  # type: ignore[union-attr]
                raise ApplicationNotFoundError(upload_id)
            return JSONResponse(status_code=204, content=None)

        return await run_in_threadpool(_sync)

    def workspace_for(workspace_id: str, principal: AuthenticatedPrincipal) -> ConversationWorkspace:
        return resolve_workspace(workspace_id, managed_root=services.managed_root_for(principal.user_id), local_root=local_root_for(workspace_id, principal))

    def promote(workspace_id: str, principal: AuthenticatedPrincipal, upload_ids: list[str]) -> list[dict[str, object]]:
        if not upload_ids:
            return []
        return promote_uploads(require_port(services.uploads), workspace_for(workspace_id, principal), principal.user_id, upload_ids)

    def require_content(message: str, attachments: list[str]) -> None:
        """A turn needs text, an attachment, or both — never neither.

        The store itself raises a plain ``ValueError`` for this, which no
        exception handler maps to a client error, so the check happens here
        where ``ApplicationValidationError`` is already mapped to a 422.
        """
        if not message.strip() and not attachments:
            raise ApplicationValidationError("message must include text or at least one attachment")

    @app.post("/v1/workspaces/inspect")
    async def inspect_new_workspace(payload: InspectNewWorkspaceFolderRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            if payload.project_id is not None:
                project = require_port(services.projects).get(payload.project_id, principal.user_id)
                if project is None:
                    raise ApplicationNotFoundError(payload.project_id)
                resource_id = payload.project_id
            else:
                resource_id = None
            services.security.authorize(principal, action="conversation.create", resource_id=resource_id, purpose="conversation.workspace.inspect")
            chosen = payload.path
            if chosen is None:
                client_host = request.client.host if request.client is not None else None
                if not services.capabilities.host_folders or not _is_loopback_client(client_host):
                    return JSONResponse({"dialog_unavailable": True}, status_code=200)
                result = choose_folder()
                if not result.available:
                    return JSONResponse({"dialog_unavailable": True}, status_code=200)
                if result.cancelled or not result.path:
                    return JSONResponse({"cancelled": True}, status_code=200)
                chosen = result.path
            try:
                inspection = inspect_for(principal, chosen)
            except FolderRejected as error:
                raise ApplicationValidationError("invalid workspace folder") from error
            return JSONResponse(asdict(inspection))

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations", status_code=201)
    async def create_conversation(payload: CreateConversationRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            cli_options = _cli_options_for(principal, payload.cli)
            provider = _provider_name(payload.selection.provider, allow_auto=True)
            services.security.check_rate_limit(principal, action="conversation.create", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="conversation.create", resource_id=provider, purpose="conversation.create")
            message = payload.message
            if payload.goal is not None:
                services.security.authorize(principal, action="pipeline.run", resource_id=None, purpose="goal.start")
                # The first message is the objective; the rules of the goal reach the turn as context, not as text.
                # A brief longer than one message goes as its beginning plus a pointer to GetGoal (the client sends a
                # long one as a prompt file instead, with a short message).
                if not message.strip():
                    from agentos.i18n.language import normalize_ui_locale
                    from agentos.pipelines.goal_directive import first_message_for

                    header_locale = str(request.headers.get("accept-language") or "").split(",")[0]
                    message = first_message_for(payload.goal.objective, locale=normalize_ui_locale(header_locale))
            require_content(message, payload.attachments)
            application = require_port(services.conversation_application)
            conversation_id = application.allocate_conversation_id()  # type: ignore[union-attr]
            project = None
            if payload.project_id is not None:
                project = require_port(services.projects).get(payload.project_id, principal.user_id)
                if project is None:
                    raise ApplicationNotFoundError(payload.project_id)
            workspace_root_id = project.workspace_id if project is not None else conversation_id
            attachment_workspace_id = workspace_root_id
            previous_root = stored_root_for(workspace_root_id, principal) if payload.workspace_path else None
            if payload.workspace_path:
                try:
                    inspection = inspect_for(principal, payload.workspace_path)
                except FolderRejected as error:
                    raise ApplicationValidationError("invalid workspace folder") from error
                if not inspection.is_directory:
                    raise ApplicationValidationError("workspace folder does not exist")
                if not inspection.writable:
                    raise ApplicationValidationError("workspace folder is not writable")
                if inspection.risk != "none" and not payload.workspace_acknowledged_risk:
                    return _error(409, "CONFLICT", "workspace_risk_acknowledgement_required", retryable=False)
                _require_port(services.local_workspaces).set_root(workspace_root_id, principal.user_id, bind_path_for(principal, inspection))
                if payload.cli is not None and payload.cli.trust_workspace:
                    # `orin code --trust` (W6): before the turn is queued, so the worker already sees a trusted folder.
                    _trust_workspace(principal.user_id, Path(bind_path_for(principal, inspection)))
            attachments: list[dict[str, object]] = []
            goal = None
            try:
                if payload.goal is not None:
                    from .conversation_goal import ConversationGoal

                    goal = ConversationGoal.for_store(
                        getattr(application, "store", None), quota_service=getattr(services, "quota_service", None),
                        user_id=principal.user_id, conversation_id=conversation_id, objective=payload.goal.objective,
                        max_tokens=payload.goal.max_tokens,
                        root=Path(bind_path_for(principal, inspection)) if payload.workspace_path else None,
                    )
                    if goal is None:
                        raise ApplicationValidationError("goals are not available here")
                    refused = goal.open()  # before the turn is queued: the first turn already reads the directive
                    if refused is not None:
                        goal = None
                        raise _GoalRefused(refused)
                attachments = promote(attachment_workspace_id, principal, payload.attachments)
                create_kwargs: dict[str, object] = {
                    "message": message,
                    "provider": provider,
                    "model_id": payload.selection.model_id,
                    "workspace_id": payload.workspace_id,
                    "project_id": payload.project_id,
                    "idempotency_key": _idempotency(request),
                    "attachments": attachments,
                    "new_conversation_id": conversation_id,
                    "code_mode": payload.code_mode,
                }
                if payload.permission_mode is not None:
                    create_kwargs["permission_mode"] = normalize_permission_mode(payload.permission_mode).value
                if cli_options is not None:
                    create_kwargs["cli_options"] = cli_options
                if payload.live_mode:
                    create_kwargs["live_mode"] = True
                if payload.effort is not None:
                    create_kwargs["effort"] = payload.effort
                if payload.boost:
                    create_kwargs["boost"] = True
                result = application.create(  # type: ignore[union-attr]
                    ProviderCatalogContext(principal.user_id, "conversation.create"),
                    **create_kwargs,
                )
            except Exception as failure:
                if goal is not None:
                    goal.discard()
                discard_promoted(workspace_for(attachment_workspace_id, principal), attachments)
                if payload.workspace_path:
                    if previous_root:
                        _require_port(services.local_workspaces).set_root(workspace_root_id, principal.user_id, previous_root)
                    else:
                        _require_port(services.local_workspaces).clear_root(workspace_root_id, principal.user_id)
                if isinstance(failure, _GoalRefused):
                    return failure.response
                raise
            data = _jsonable(result)
            if not isinstance(data, dict):
                raise ValueError("conversation response is invalid")
            response_payload = {key: data.get(key) for key in ("conversation_id", "title", "turn_id", "message_id", "state")}
            if "mode" in data:
                response_payload["mode"] = data["mode"]
            if "permission_mode" in data:
                response_payload["permission_mode"] = data["permission_mode"]
            if goal is not None:
                response_payload["goal"] = goal.settle(data)  # a replayed request gets the first attempt's goal back
            return JSONResponse(response_payload, status_code=201)

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations")
    async def list_conversations(request: Request, mode: str | None = None) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.check_rate_limit(principal, action="conversations.list", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="conversation.list", resource_id=None, purpose="conversation.read")
            conv_port = require_port(services.conversation_application)
            if mode is not None and str(mode).strip():
                norm_mode = str(mode).strip().lower()
                try:
                    raw_result = conv_port.list(principal.user_id, mode=norm_mode)  # type: ignore[union-attr]
                except TypeError:
                    raw_result = conv_port.list(principal.user_id)  # type: ignore[union-attr]
                    data = _jsonable(raw_result)
                    if isinstance(data, dict) and isinstance(data.get("items"), list):
                        data = {
                            **data,
                            "items": [item for item in data["items"] if isinstance(item, dict) and item.get("mode") == norm_mode],
                        }
                    return OrinORJSONResponse(data)
                return OrinORJSONResponse(_jsonable(raw_result))
            return OrinORJSONResponse(_jsonable(conv_port.list(principal.user_id)))  # type: ignore[union-attr]

        return await run_in_threadpool(_sync)

    @app.patch("/v1/conversations/{conversation_id}/permission-mode")
    def update_conversation_permission_mode(
        conversation_id: str,
        payload: UpdateConversationPermissionModeRequest,
        request: Request,
    ) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(
            principal,
            action="conversation.send",
            resource_id=conversation_id,
            purpose="conversation.permission_mode",
        )
        app_service = require_port(services.conversation_application)
        setter = getattr(app_service, "set_permission_mode", None)
        if not callable(setter):
            raise ApplicationValidationError("permission_mode update not supported")
        result = setter(conversation_id, principal.user_id, normalize_permission_mode(payload.permission_mode).value)
        return JSONResponse(_jsonable(result))

    @app.patch("/v1/conversations/{conversation_id}/project")
    def update_conversation_project(
        conversation_id: str,
        payload: UpdateConversationProjectRequest,
        request: Request,
    ) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(
            principal,
            action="conversation.send",
            resource_id=conversation_id,
            purpose="conversation.project",
        )
        app_service = require_port(services.conversation_application)
        setter = getattr(app_service, "set_project", None)
        if not callable(setter):
            raise ApplicationValidationError("project assignment not supported")
        result = setter(
            conversation_id,
            principal.user_id,
            payload.project_id,
            managed_root=services.managed_root_for(principal.user_id),
        )
        conversation = conversation_record(conversation_id, principal)
        return JSONResponse({**_jsonable(result), "workspace": workspace_state(conversation, principal)})

    from .schedule_routes import register_schedule_routes
    register_schedule_routes(app, services, principal_for, require_port, _jsonable, _provider_name, _idempotency, _error)

    @app.post("/v1/projects", status_code=201)
    def create_project(payload: CreateProjectRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="project.create", resource_id=None, purpose="project.create")
        store = require_port(services.projects)
        inspection = None
        if payload.workspace_path:
            try:
                inspection = inspect_for(principal, payload.workspace_path)
            except FolderRejected as error:
                raise ApplicationValidationError("invalid workspace folder") from error
            if not inspection.is_directory:
                raise ApplicationValidationError("workspace folder does not exist")
            if not inspection.writable:
                raise ApplicationValidationError("workspace folder is not writable")
            if inspection.risk != "none" and not payload.workspace_acknowledged_risk:
                return _error(409, "CONFLICT", "workspace_risk_acknowledgement_required", retryable=False)
        if payload.source_conversation_id:
            conversation_record(payload.source_conversation_id, principal)
        project = store.create(user_id=principal.user_id, name=payload.name, description=payload.description)
        if inspection is not None:
            local_workspaces_port().set_root(project.workspace_id, principal.user_id, bind_path_for(principal, inspection))
        if payload.source_conversation_id:
            app_service = require_port(services.conversation_application)
            setter = getattr(app_service, "set_project", None)
            if not callable(setter):
                raise ApplicationValidationError("project assignment not supported")
            setter(
                payload.source_conversation_id,
                principal.user_id,
                project.project_id,
                managed_root=services.managed_root_for(principal.user_id),
            )
        return JSONResponse({**_project_public(project), "workspace": project_workspace_state(project, principal)}, status_code=201)

    @app.get("/v1/projects")
    async def list_projects(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            store = require_port(services.projects)
            return JSONResponse({"items": [{**_project_public(item), "workspace": project_workspace_state(item, principal)} for item in store.list_active(principal.user_id)]})

        return await run_in_threadpool(_sync)

    @app.get("/v1/projects/sidebar")
    async def project_sidebar(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            store = require_port(services.projects)
            return JSONResponse({"items": [{**_project_sidebar_public(item), "workspace": project_workspace_state(item, principal)} for item in store.sidebar(principal.user_id)]})

        return await run_in_threadpool(_sync)

    @app.get("/v1/projects/{project_id}")
    async def get_project(project_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            store = require_port(services.projects)
            project = store.get(project_id, principal.user_id)
            if project is None:
                raise ApplicationNotFoundError(project_id)
            return JSONResponse({**_project_public(project), "workspace": project_workspace_state(project, principal)})

        return await run_in_threadpool(_sync)

    @app.patch("/v1/projects/{project_id}")
    def update_project(project_id: str, payload: UpdateProjectRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        store = require_port(services.projects)
        project = store.update(project_id, principal.user_id, name=payload.name, description=payload.description)
        if project is None: raise ApplicationNotFoundError(project_id)
        return JSONResponse({**_project_public(project), "workspace": project_workspace_state(project, principal)})

    @app.put("/v1/projects/{project_id}/workspace")
    def attach_project_workspace(project_id: str, payload: AttachWorkspaceFolderRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="conversation.send", resource_id=project_id, purpose="project.workspace.attach")
        store = require_port(services.projects)
        project = store.get(project_id, principal.user_id)
        if project is None:
            raise ApplicationNotFoundError(project_id)
        try:
            inspection = inspect_for(principal, payload.path)
        except FolderRejected as error:
            raise ApplicationValidationError("invalid workspace folder") from error
        if not inspection.is_directory:
            raise ApplicationValidationError("workspace folder does not exist")
        if not inspection.writable:
            raise ApplicationValidationError("workspace folder is not writable")
        if inspection.risk != "none" and not payload.acknowledged_risk:
            return _error(409, "CONFLICT", "workspace_risk_acknowledgement_required", retryable=False)
        local_workspaces_port().set_root(project.workspace_id, principal.user_id, bind_path_for(principal, inspection))
        return JSONResponse(project_workspace_state(project, principal))

    @app.delete("/v1/projects/{project_id}/workspace")
    def detach_project_workspace(project_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="conversation.send", resource_id=project_id, purpose="project.workspace.detach")
        store = require_port(services.projects)
        project = store.get(project_id, principal.user_id)
        if project is None:
            raise ApplicationNotFoundError(project_id)
        local_workspaces_port().clear_root(project.workspace_id, principal.user_id)
        return JSONResponse(project_workspace_state(project, principal))

    @app.post("/v1/projects/{project_id}/archive")
    def archive_project(project_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        if not require_port(services.projects).archive(project_id, principal.user_id): raise ApplicationNotFoundError(project_id)
        return JSONResponse({"project_id": project_id, "archived": True})

    @app.post("/v1/projects/{project_id}/conversations", status_code=201)
    def create_project_conversation(project_id: str, payload: CreateConversationRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        project = require_port(services.projects).get(project_id, principal.user_id)
        if project is None: raise ApplicationNotFoundError(project_id)
        provider = _provider_name(payload.selection.provider, allow_auto=True)
        require_content(payload.message, payload.attachments)
        application = require_port(services.conversation_application)
        conversation_id = application.allocate_conversation_id()  # type: ignore[union-attr]
        attachments = promote(project.workspace_id, principal, payload.attachments)
        try:
            create_kwargs: dict[str, object] = {}
            if payload.permission_mode is not None:
                create_kwargs["permission_mode"] = normalize_permission_mode(payload.permission_mode).value
            result = application.create(  # type: ignore[union-attr]
                ProviderCatalogContext(principal.user_id, "project.conversation.create"),
                message=payload.message, provider=provider, model_id=payload.selection.model_id,
                workspace_id=project.workspace_id, idempotency_key=_idempotency(request), project_id=project_id,
                attachments=attachments, new_conversation_id=conversation_id, code_mode=payload.code_mode,
                **create_kwargs,
            )
        except Exception:
            discard_promoted(workspace_for(project.workspace_id, principal), attachments)
            raise
        data = _jsonable(result)
        if not isinstance(data, dict): raise ValueError("conversation response is invalid")
        data["project_id"] = project_id
        return JSONResponse(data, status_code=201)

    @app.get("/v1/projects/{project_id}/memories")
    def list_project_memories(project_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request)
        store = require_port(services.projects)
        if store.get(project_id, principal.user_id) is None: raise ApplicationNotFoundError(project_id)
        return JSONResponse({"items": store.list_memories(project_id, principal.user_id)})

    @app.delete("/v1/projects/{project_id}/memories/{memory_id}", status_code=204)
    def delete_project_memory(project_id: str, memory_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        store = require_port(services.projects)
        if not store.delete_memory(project_id, principal.user_id, memory_id): raise ApplicationNotFoundError(memory_id)
        return JSONResponse(status_code=204, content=None)

    @app.get("/v1/memories")
    def list_managed_memories(request: Request, scope: str = "user", project_id: str | None = None, query: str = "", cursor: str | None = None, limit: int = 50) -> JSONResponse:
        if scope not in {"user", "project"} or (scope == "project" and not project_id):
            raise ApplicationValidationError("invalid memory scope")
        principal = principal_for(request)
        services.security.authorize(principal, action="memory.list", resource_id=project_id, purpose="memory.read")
        result = _require_port(services.projects).list_memories(project_id, principal.user_id, scope=scope, query=query, cursor=cursor, limit=min(max(limit, 1), 100))
        return JSONResponse(_jsonable(result))

    @app.delete("/v1/memories/{memory_id}", status_code=204)
    def delete_managed_memory(memory_id: str, request: Request, scope: str = "user", project_id: str | None = None) -> JSONResponse:
        if scope not in {"user", "project"} or (scope == "project" and not project_id):
            raise ApplicationValidationError("invalid memory scope")
        principal = principal_for(request, mutable=True)
        if not _require_port(services.projects).delete_memory(project_id, principal.user_id, memory_id, scope=scope):
            raise ApplicationNotFoundError(memory_id)
        return JSONResponse(status_code=204, content=None)

    @app.patch("/v1/memories/{memory_id}")
    def update_managed_memory(memory_id: str, payload: UpdateMemoryRequest, request: Request, scope: str = "user", project_id: str | None = None) -> JSONResponse:
        if scope not in {"user", "project"} or (scope == "project" and not project_id):
            raise ApplicationValidationError("invalid memory scope")
        principal = principal_for(request, mutable=True)
        try:
            updated = _require_port(services.projects).update_memory(project_id, principal.user_id, memory_id, payload.fact, scope=scope)
        except ValueError as error:
            raise ApplicationValidationError(str(error)) from error
        if updated is None:
            raise ApplicationNotFoundError(memory_id)
        return JSONResponse(_jsonable(updated))

    def effective_workspace_id(conversation: dict[str, object], principal: AuthenticatedPrincipal) -> tuple[str, str | None]:
        """The workspace id a chat actually resolves to, plus the project's name.

        A chat inside a project shares the project's workspace, so attaching a
        folder there attaches it for every chat of that project. The name comes
        back so the interface can say so before confirming.
        """
        project_id = conversation.get("project_id")
        if not isinstance(project_id, str) or not project_id:
            return str(conversation.get("conversation_id") or ""), None
        if services.projects is None:
            fallback_name = conversation.get("project_name")
            return f"workspace:{project_id}", fallback_name if isinstance(fallback_name, str) else None
        project = require_port(services.projects).get(project_id, principal.user_id)
        data = project if isinstance(project, dict) else {"workspace_id": getattr(project, "workspace_id", None), "name": getattr(project, "name", None)}
        workspace_id = data.get("workspace_id")
        if not isinstance(workspace_id, str) or not workspace_id:
            raise ApplicationNotFoundError(str(conversation.get("conversation_id") or ""))
        name = data.get("name")
        return workspace_id, name if isinstance(name, str) else None

    def inspect_for(principal: AuthenticatedPrincipal, raw: str) -> FolderInspection:
        if services.capabilities.profile_files:
            return inspect_profile_folder(files_root(principal.user_id), raw)
        return inspect_folder(raw, home=Path.home(), orin_data=orin_paths().data)

    def bind_path_for(principal: AuthenticatedPrincipal, inspection: FolderInspection) -> str:
        if services.capabilities.profile_files:
            return str(resolve_inside(files_root(principal.user_id), inspection.path))
        return inspection.path

    def local_workspaces_port() -> Any:
        if services.local_workspaces is not None:
            return services.local_workspaces
        engine = getattr(services.projects, "_engine", None) or getattr(
            getattr(services.conversation_application, "store", services.conversation_application),
            "_engine",
            None,
        )
        if engine is not None:
            from agentos.local_workspace.store import PostgresLocalWorkspaceStore
            return PostgresLocalWorkspaceStore(engine)
        raise RuntimeError("application service is unavailable")

    def stored_root_for(workspace_id: str, principal: AuthenticatedPrincipal) -> str | None:
        store = services.local_workspaces
        if store is None:
            engine = getattr(services.projects, "_engine", None) or getattr(
                getattr(services.conversation_application, "store", services.conversation_application),
                "_engine",
                None,
            )
            if engine is not None:
                from agentos.local_workspace.store import PostgresLocalWorkspaceStore
                store = PostgresLocalWorkspaceStore(engine)
        return store.root_for(workspace_id, principal.user_id) if store is not None else None

    def local_root_for(workspace_id: str, principal: AuthenticatedPrincipal) -> str | None:
        root = stored_root_for(workspace_id, principal)
        if root and services.capabilities.profile_files and relative_display(files_root(principal.user_id), root) is None:
            # A host folder bound before this instance became a server is never
            # served; the conversation falls back to its managed workspace.
            return None
        return root

    def _workspace_scope(project_name: str | None) -> dict[str, object]:
        return {"scope": "project" if project_name is not None else "chat", "project_name": project_name}

    def workspace_state(conversation: dict[str, object], principal: AuthenticatedPrincipal) -> dict[str, object]:
        workspace_id, project_name = effective_workspace_id(conversation, principal)
        stored = stored_root_for(workspace_id, principal)
        if stored and services.capabilities.profile_files:
            shown = relative_display(files_root(principal.user_id), stored)
            if shown is None:
                return {"kind": "unavailable", "path": None, "folder_name": Path(stored).name, **_workspace_scope(project_name)}
            return {"kind": "local", "path": shown, "folder_name": Path(stored).name, **_workspace_scope(project_name)}
        root = local_root_for(workspace_id, principal)
        return {
            "kind": "local" if root else "managed",
            "path": root,
            "folder_name": Path(root).name if root else None,
            **_workspace_scope(project_name),
        }

    def project_workspace_state(project: object, principal: AuthenticatedPrincipal) -> dict[str, object]:
        data = project if isinstance(project, Mapping) else _jsonable(project)
        if not isinstance(data, Mapping):
            raise ValueError("project response is invalid")
        project_id = str(data.get("project_id") or "")
        workspace_id = str(data.get("workspace_id") or (f"workspace:{project_id}" if project_id else ""))
        project_name = str(data.get("name") or "") or None
        stored = stored_root_for(workspace_id, principal)
        if stored and services.capabilities.profile_files:
            shown = relative_display(files_root(principal.user_id), stored)
            if shown is None:
                return {"kind": "unavailable", "path": None, "folder_name": Path(stored).name, "scope": "project", "project_name": project_name}
            return {"kind": "local", "path": shown, "folder_name": Path(stored).name, "scope": "project", "project_name": project_name}
        root = local_root_for(workspace_id, principal)
        return {
            "kind": "local" if root else "managed",
            "path": root,
            "folder_name": Path(root).name if root else None,
            "scope": "project",
            "project_name": project_name,
        }

    def conversation_record(
        conversation_id: str,
        principal: AuthenticatedPrincipal,
        *,
        message_limit: int | None = None,
    ) -> dict[str, object]:
        app_port = require_port(services.conversation_application)
        if message_limit is not None:
            try:
                raw = app_port.get(conversation_id, principal.user_id, message_limit=message_limit)  # type: ignore[call-arg]
            except TypeError:
                raw = app_port.get(conversation_id, principal.user_id)
        else:
            raw = app_port.get(conversation_id, principal.user_id)
        conversation = _jsonable(raw)
        if not isinstance(conversation, dict):
            raise ApplicationNotFoundError(conversation_id)
        return conversation

    def conversation_header(conversation_id: str, principal: AuthenticatedPrincipal) -> dict[str, object]:
        app_port = require_port(services.conversation_application)
        if hasattr(app_port, "get_header"):
            header = _jsonable(app_port.get_header(conversation_id, principal.user_id))  # type: ignore[union-attr]
            if isinstance(header, dict):
                return header
        return conversation_record(conversation_id, principal, message_limit=1)

    @app.get("/v1/conversations/{conversation_id}")
    async def get_conversation(
        conversation_id: str,
        request: Request,
        message_limit: int | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.read")
            effective_limit = 80 if message_limit is None else (None if message_limit <= 0 else min(message_limit, 500))
            conversation = conversation_record(conversation_id, principal, message_limit=effective_limit)
            return OrinORJSONResponse({**conversation, "workspace": workspace_state(conversation, principal)})

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/messages")
    async def get_conversation_older_messages(
        conversation_id: str,
        request: Request,
        before_sequence: int = 0,
        limit: int = 50,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.read")
            app_port = require_port(services.conversation_application)
            if not hasattr(app_port, "list_older_messages"):
                return OrinORJSONResponse({"messages": [], "turns": [], "has_older_messages": False, "oldest_message_sequence": None}, headers={"Deprecation": "true"})
            result = app_port.list_older_messages(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                before_sequence=before_sequence,
                limit=min(max(limit, 1), 200),
            )
            return OrinORJSONResponse(_jsonable(result), headers={"Deprecation": "true"})

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/activities")
    async def get_conversation_older_activities(
        conversation_id: str,
        request: Request,
        before_id: int = 0,
        limit: int = 100,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.read")
            app_port = require_port(services.conversation_application)
            if not hasattr(app_port, "list_older_activities"):
                return OrinORJSONResponse({"activities": [], "has_older_activities": False, "oldest_activity_id": None}, headers={"Deprecation": "true"})
            result = app_port.list_older_activities(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                before_id=before_id,
                limit=min(max(limit, 1), 300),
            )
            return OrinORJSONResponse(_jsonable(result), headers={"Deprecation": "true"})

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/turns")
    async def get_conversation_turns_page(
        conversation_id: str,
        request: Request,
        limit: int = 15,
        before_turn_id: str | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.read")
            parsed_cursor: int | None = None
            if before_turn_id is not None and str(before_turn_id).strip() != "":
                try:
                    parsed_cursor = int(str(before_turn_id).strip())
                except ValueError:
                    return _error(400, "VALIDATION", "invalid_cursor", retryable=False)
                if parsed_cursor <= 0:
                    return _error(400, "VALIDATION", "invalid_cursor", retryable=False)
            app_port = require_port(services.conversation_application)
            if not hasattr(app_port, "list_turns_page"):
                return OrinORJSONResponse({"turns": [], "messages": [], "activities": [], "unclaimedEvents": [], "has_more": False, "oldest_turn_cursor": None})
            result = app_port.list_turns_page(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                before_turn_id=parsed_cursor,
                limit=min(max(limit, 1), 100),
            )
            return OrinORJSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/workspace/inspect")
    async def inspect_conversation_workspace(conversation_id: str, payload: InspectWorkspaceFolderRequest, request: Request) -> JSONResponse:
        def _precheck() -> AuthenticatedPrincipal:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.workspace.inspect")
            conversation_header(conversation_id, principal)
            return principal

        principal = await run_in_threadpool(_precheck)
        chosen = payload.path
        if chosen is None:
            client_host = request.client.host if request.client is not None else None
            if not services.capabilities.host_folders or not _is_loopback_client(client_host):
                return JSONResponse({"dialog_unavailable": True}, status_code=200)
            result = await run_in_threadpool(choose_folder)
            if not result.available:
                return JSONResponse({"dialog_unavailable": True}, status_code=200)
            if result.cancelled or not result.path:
                return JSONResponse({"cancelled": True}, status_code=200)
            chosen = result.path

        def _inspect() -> JSONResponse:
            try:
                inspection = inspect_for(principal, chosen)
            except FolderRejected as error:
                raise ApplicationValidationError("invalid workspace folder") from error
            return JSONResponse(asdict(inspection))

        return await run_in_threadpool(_inspect)

    @app.put("/v1/conversations/{conversation_id}/workspace")
    def attach_conversation_workspace(conversation_id: str, payload: AttachWorkspaceFolderRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.workspace.attach")
        conversation = conversation_header(conversation_id, principal)
        try:
            inspection = inspect_for(principal, payload.path)
        except FolderRejected as error:
            raise ApplicationValidationError("invalid workspace folder") from error
        if not inspection.is_directory:
            raise ApplicationValidationError("workspace folder does not exist")
        if not inspection.writable:
            raise ApplicationValidationError("workspace folder is not writable")
        if inspection.risk != "none" and not payload.acknowledged_risk:
            return _error(409, "CONFLICT", "workspace_risk_acknowledgement_required", retryable=False)
        workspace_id, _ = effective_workspace_id(conversation, principal)
        _require_port(services.local_workspaces).set_root(workspace_id, principal.user_id, bind_path_for(principal, inspection))
        return JSONResponse(workspace_state(conversation, principal))

    @app.delete("/v1/conversations/{conversation_id}/workspace")
    def detach_conversation_workspace(conversation_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.workspace.detach")
        conversation = conversation_header(conversation_id, principal)
        workspace_id, _ = effective_workspace_id(conversation, principal)
        _require_port(services.local_workspaces).clear_root(workspace_id, principal.user_id)
        return JSONResponse(workspace_state(conversation, principal))

    def conversation_workspace(conversation_id: str, principal: AuthenticatedPrincipal) -> ConversationWorkspace:
        conversation = conversation_header(conversation_id, principal)
        workspace_id, _ = effective_workspace_id(conversation, principal)
        return resolve_workspace(workspace_id, managed_root=services.managed_root_for(principal.user_id), local_root=local_root_for(workspace_id, principal))

    @app.get("/v1/conversations/{conversation_id}/files/{path:path}")
    def get_conversation_file(conversation_id: str, path: str, request: Request, disposition: str = "inline") -> FileResponse:
        principal = principal_for(request)
        services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.file.read")
        if disposition not in {"inline", "attachment"}: raise ApplicationValidationError("invalid disposition")
        try:
            target = conversation_workspace(conversation_id, principal).resolve(path)
        except WorkspaceError as error:
            raise ApplicationNotFoundError(conversation_id) from error
        if not target.is_file(): raise ApplicationNotFoundError(conversation_id)
        from .file_download import resolve_safe_download
        eff_media, _eff_disp, headers = resolve_safe_download(
            target.name,
            media_type_for(target),
            disposition=disposition,
        )
        return FileResponse(target, media_type=eff_media, headers=headers)

    @app.post("/v1/conversations/{conversation_id}/files/{path:path}/open", dependencies=[capability("open_in_desktop_app")])
    def open_conversation_file(conversation_id: str, path: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="conversation.open_file", resource_id=conversation_id, purpose="conversation.file.open")
        try:
            target = conversation_workspace(conversation_id, principal).resolve(path)
            if not target.is_file(): raise WorkspaceError("not a file")
            open_in_default_application(target)
        except (OSError, WorkspaceError) as error:
            raise ApplicationNotFoundError(conversation_id) from error
        return JSONResponse({"opened": True})

    @app.get("/v1/conversations/{conversation_id}/workspace-files")
    async def get_conversation_workspace_files(
        conversation_id: str,
        request: Request,
        query: str = "",
        q: str = "",
        limit: int = 20,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.workspace.files",
            )
            workspace = conversation_workspace(conversation_id, principal)
            effective_query = query if query.strip() else q
            bounded_limit = min(max(int(limit), 1), 100)
            items = list_workspace_files(workspace, effective_query, limit=bounded_limit)
            return JSONResponse({"items": items, "files": items, "query": effective_query})

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/worktree")
    async def get_conversation_worktree(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.worktree.read",
            )
            workspace = conversation_workspace(conversation_id, principal)
            manager = WorktreeManager(workspace.root)
            if not manager.is_git_repo():
                return JSONResponse({"is_git_repo": False, "active": False, "worktree": None, "worktrees": []})
            worktrees = manager.list_worktrees()
            active = manager.active_worktree()
            return JSONResponse({
                "is_git_repo": True,
                "active": active is not None,
                "worktree": active.as_dict() if active is not None else None,
                "worktrees": [wt.as_dict() for wt in worktrees],
            })

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/worktree")
    async def manage_conversation_worktree(
        conversation_id: str,
        payload: ConversationWorktreeRequest,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.worktree.manage",
            )
            workspace = conversation_workspace(conversation_id, principal)
            manager = WorktreeManager(workspace.root)
            action = payload.action
            if payload.enabled is True:
                action = "enter"
            elif payload.enabled is False:
                action = "exit"

            is_git = manager.is_git_repo()
            if action in {"status", "list"}:
                if not is_git:
                    return JSONResponse({"is_git_repo": False, "active": False, "worktree": None, "worktrees": []})
                worktrees = manager.list_worktrees()
                active = manager.active_worktree()
                return JSONResponse({
                    "is_git_repo": True,
                    "active": active is not None,
                    "worktree": active.as_dict() if active is not None else None,
                    "worktrees": [wt.as_dict() for wt in worktrees],
                })

            if not is_git:
                raise ApplicationValidationError("workspace is not a Git repository")

            try:
                if action in {"enter", "create"}:
                    slug = payload.name or f"chat-{conversation_id[:8]}"
                    info = manager.create_worktree(slug, payload.base_branch)
                    return JSONResponse({
                        "active": True,
                        "is_git_repo": True,
                        "worktree": info.as_dict(),
                        **info.as_dict(),
                    })

                main_root = manager.main_worktree_root()
                active = manager.active_worktree()
                target_ref: Path | str | None = payload.name or (active.path if active is not None else None)
                if action == "remove" or payload.cleanup == "remove":
                    if target_ref is None:
                        raise WorktreeError("no active worktree to remove")
                    removed = manager.remove_worktree(target_ref, force=payload.force)
                    return JSONResponse({
                        "active": False,
                        "is_git_repo": True,
                        "worktree": None,
                        "action": "remove",
                        **removed,
                    })

                meta_path = main_root / ".orin" / "active_worktree.json"
                if meta_path.is_file():
                    meta_path.unlink(missing_ok=True)
                return JSONResponse({
                    "active": False,
                    "is_git_repo": True,
                    "worktree": None,
                    "action": "keep",
                    "kept_path": str(active.path) if active is not None else None,
                })
            except WorktreeError as error:
                raise ApplicationValidationError(str(error)) from error

        return await run_in_threadpool(_sync)

    def _deliver_to_waiting_question(
        user_id: str, conversation_id: str, payload: SendConversationMessageRequest, request: Request,
    ) -> dict[str, object] | None:
        return deliver_to_waiting_question(
            require_port(services.conversation_application), user_id, conversation_id, payload, _idempotency(request),
        )

    @app.post("/v1/conversations/{conversation_id}/messages", status_code=201)
    async def send_conversation_message(conversation_id: str, payload: SendConversationMessageRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            conv_mode = ""
            conv_orin_pc_linked = False
            if services.conversation_application is not None and (
                hasattr(services.conversation_application, "get_header")
                or hasattr(services.conversation_application, "get")
            ):
                try:
                    conv_hdr = conversation_header(conversation_id, principal)
                    conv_mode = str(conv_hdr.get("mode") or "").strip().lower()
                    conv_orin_pc_linked = bool(conv_hdr.get("orin_pc_linked"))
                except ApplicationNotFoundError:
                    conv_mode = ""
                    conv_orin_pc_linked = False
            auth_purpose = "pulse.interact" if conv_mode in {"pulse", "friend"} else "conversation.send"
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose=auth_purpose,
            )
            if conv_mode in {"pulse", "friend"} and payload.permission_mode is not None:
                services.security.authorize(
                    principal,
                    action="conversation.send",
                    resource_id=conversation_id,
                    purpose="conversation.permission_mode",
                )
            cli_options = _cli_options_for(principal, payload.cli)
            if payload.cli is not None and payload.cli.trust_workspace:
                # `orin code --trust` (W6): before the turn is queued, and only for a folder of the person's own that the
                # conversation is bound to; a managed workspace has nothing to trust.
                bound = local_root_for(effective_workspace_id(conversation_record(conversation_id, principal), principal)[0], principal)
                if bound:
                    _trust_workspace(principal.user_id, Path(bound))
            require_content(payload.message, payload.attachments)
            redirected = _deliver_to_waiting_question(principal.user_id, conversation_id, payload, request)
            if redirected is not None:
                return JSONResponse(_jsonable(redirected), status_code=201)
            provider = ""
            model_id = ""
            if payload.selection is not None:
                provider = _provider_name(payload.selection.provider, allow_auto=True)
                model_id = payload.selection.model_id
                if provider != "auto" and str(model_id or "").strip().lower() != "auto":
                    if services.provider_catalog is not None:
                        available = _require_port(services.provider_catalog).list(
                            ProviderCatalogContext(principal.user_id, "conversation.send"), provider,
                        )
                        if not any(_catalog_model_id(item) == model_id for item in available):
                            raise ApplicationValidationError("model is not authorized for this conversation")
            attachments: list[dict[str, object]] = []
            workspace_id = conversation_id
            if payload.attachments:
                workspace_id, _ = effective_workspace_id(conversation_record(conversation_id, principal), principal)
                attachments = promote(workspace_id, principal, payload.attachments)
            orin_pc_context: str | None = None
            orin_pc_skipped: str | None = None
            if conv_orin_pc_linked:
                from .orin_pc_conversation_routes import capture_orin_pc_for_message, record_orin_pc_skipped_event

                if not payload.attachments:
                    try:
                        workspace_id, _ = effective_workspace_id(conversation_record(conversation_id, principal), principal)
                    except Exception:
                        workspace_id = conversation_id
                orin_pc_context, pc_attachments, orin_pc_skipped = capture_orin_pc_for_message(
                    services,
                    user_id=principal.user_id,
                    workspace=workspace_for(workspace_id, principal),
                    existing_attachments=attachments,
                )
                if pc_attachments:
                    attachments = [*attachments, *pc_attachments]
            try:
                send_kwargs: dict[str, object] = {}
                if payload.permission_mode is not None:
                    send_kwargs["permission_mode"] = normalize_permission_mode(payload.permission_mode).value
                if cli_options is not None:
                    send_kwargs["cli_options"] = cli_options
                if payload.live_mode:
                    send_kwargs["live_mode"] = True
                if payload.effort is not None:
                    send_kwargs["effort"] = payload.effort
                if payload.boost:
                    send_kwargs["boost"] = True
                if orin_pc_context is not None:
                    send_kwargs["orin_pc_context"] = orin_pc_context
                result = require_port(services.conversation_application).send(
                    principal.user_id, conversation_id, payload.message, _idempotency(request),
                    attachments=attachments, provider=provider, model_id=model_id, code_mode=payload.code_mode,
                    **send_kwargs,
                )  # type: ignore[union-attr]
            except Exception:
                discard_promoted(workspace_for(workspace_id, principal), attachments)
                raise
            if conv_orin_pc_linked and orin_pc_skipped:
                record_orin_pc_skipped_event(
                    services,
                    result=result,
                    user_id=principal.user_id,
                    conversation_id=conversation_id,
                    reason=orin_pc_skipped,
                )
            return JSONResponse(_jsonable(result), status_code=201)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/cancel", status_code=202)
    async def cancel_conversation(conversation_id: str, request: Request) -> JSONResponse:
        keep_subagents = False
        try:
            raw_body = await request.json()
            if isinstance(raw_body, Mapping):
                keep_subagents = bool(raw_body.get("keep_subagents"))
        except Exception:
            pass

        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.cancel", resource_id=conversation_id, purpose="conversation.cancel")
            app_port = require_port(services.conversation_application)
            try:
                result = app_port.cancel(conversation_id, principal.user_id, keep_subagents=keep_subagents)  # type: ignore[union-attr]
            except TypeError:
                result = app_port.cancel(conversation_id, principal.user_id)  # type: ignore[union-attr]
            return JSONResponse(_jsonable(result), status_code=202)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/turns/{turn_id}/resume", status_code=202)
    async def resume_conversation_turn(
        conversation_id: str,
        turn_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.resume",
            )
            app_port = require_port(services.conversation_application)
            result = app_port.resume_turn(  # type: ignore[union-attr]
                conversation_id,
                turn_id,
                principal.user_id,
            )
            return JSONResponse(_jsonable(result), status_code=202)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/agents/{agent_id}/stop", status_code=202)
    async def stop_conversation_agent(conversation_id: str, agent_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.cancel",
                resource_id=conversation_id,
                purpose="conversation.cancel",
            )
            app_port = require_port(services.conversation_application)
            result = app_port.request_agent_stop(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                agent_id,
            )
            return JSONResponse(_jsonable(result), status_code=202)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/agents/{agent_id}/messages", status_code=202)
    async def send_conversation_agent_message(
        conversation_id: str,
        agent_id: str,
        payload: SendConversationAgentMessageRequest,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.send",
            )
            app_port = require_port(services.conversation_application)
            result = app_port.send_agent_message(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                agent_id,
                payload.message,
            )
            return JSONResponse(_jsonable(result), status_code=202)

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/subagents/mode")
    async def get_conversation_subagents_mode(
        conversation_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            from agentos.agentic.background_watchdog import build_subagent_mode_status, get_subagent_mode

            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.read",
            )
            conversation_header(conversation_id, principal)
            app_port = require_port(services.conversation_application)
            engine = getattr(getattr(app_port, "store", app_port), "_engine", None)
            mode = get_subagent_mode(conversation_id, engine=engine)
            return JSONResponse(
                _jsonable(build_subagent_mode_status(conversation_id, mode=mode, engine=engine)),
                status_code=200,
            )

        return await run_in_threadpool(_sync)

    @app.put("/v1/conversations/{conversation_id}/subagents/mode")
    async def put_conversation_subagents_mode(
        conversation_id: str,
        payload: UpdateSubagentModeRequest,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            from agentos.agentic.background_agents import BACKGROUND_AGENTS
            from agentos.agentic.background_watchdog import build_subagent_mode_status, set_subagent_mode

            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.send",
            )
            conversation_header(conversation_id, principal)
            app_port = require_port(services.conversation_application)
            engine = getattr(getattr(app_port, "store", app_port), "_engine", None)
            mode = set_subagent_mode(conversation_id, payload.mode, engine=engine)
            should_release = (
                payload.release_waiting is True
                or (payload.release_waiting is None and mode == "background")
            )
            released_wait = False
            if mode == "inline" and payload.release_waiting is not True:
                BACKGROUND_AGENTS.clear_release_request(conversation_id)
            elif should_release:
                released_wait = BACKGROUND_AGENTS.request_release_to_background(conversation_id)
            return JSONResponse(
                _jsonable(
                    build_subagent_mode_status(
                        conversation_id,
                        mode=mode,
                        released_wait=released_wait,
                        engine=engine,
                    )
                ),
                status_code=200,
            )

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/subagents/check-health")
    async def check_conversation_subagents_health(
        conversation_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            from agentos.agentic.background_watchdog import check_conversation_now

            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.send",
            )
            conversation_header(conversation_id, principal)
            app_port = require_port(services.conversation_application)
            engine = getattr(getattr(app_port, "store", app_port), "_engine", None)
            report = check_conversation_now(conversation_id, engine=engine)
            return JSONResponse(_jsonable(report), status_code=200)

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/agents/{agent_id}/transcript")
    async def get_conversation_agent_transcript(
        conversation_id: str,
        agent_id: str,
        request: Request,
        limit: int = 60,
        before_id: int | None = None,
        after_id: int | None = None,
        event_id: int | None = None,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.read",
            )
            app_port = require_port(services.conversation_application)
            ws_base = services.managed_root_for(principal.user_id)
            result = app_port.get_agent_transcript(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                agent_id,
                limit=max(1, min(200, int(limit))),
                before_id=before_id,
                after_id=after_id,
                event_id=event_id,
                workspace_root=ws_base,
            )
            return JSONResponse(_jsonable(result), status_code=200)

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/background-tasks")
    async def list_conversation_background_tasks(
        conversation_id: str,
        request: Request,
        include_tails: bool = True,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.read",
            )
            app_port = require_port(services.conversation_application)
            ws_base = services.managed_root_for(principal.user_id)
            result = app_port.list_background_tasks(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                workspace_root=ws_base,
                include_tails=include_tails,
            )
            return JSONResponse(_jsonable(result), status_code=200)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/background-tasks/{pid}/stop")
    async def stop_conversation_background_task(
        conversation_id: str,
        pid: int,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.cancel",
                resource_id=conversation_id,
                purpose="conversation.cancel",
            )
            app_port = require_port(services.conversation_application)
            ws_base = services.managed_root_for(principal.user_id)
            result = app_port.stop_background_task(  # type: ignore[union-attr]
                conversation_id,
                principal.user_id,
                pid,
                workspace_root=ws_base,
            )
            return JSONResponse(_jsonable(result), status_code=200)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/preview/start", status_code=202)
    async def start_conversation_preview(conversation_id: str, request: Request) -> JSONResponse:
        try:
            raw_body = await request.json()
        except Exception:
            raw_body = {}
        if raw_body is None:
            body_map: Mapping[str, Any] = {}
        elif isinstance(raw_body, Mapping):
            body_map = raw_body
        else:
            raise ApplicationValidationError("request body must be a JSON object")

        def _parse_strict_bool(field_name: str) -> bool:
            if field_name not in body_map or body_map[field_name] is None:
                return False
            value = body_map[field_name]
            if type(value) is bool:
                return value
            raise ApplicationValidationError(f"'{field_name}' must be a JSON boolean (true or false)")

        def _parse_optional_str(field_name: str) -> str | None:
            if field_name not in body_map or body_map[field_name] is None:
                return None
            value = body_map[field_name]
            if isinstance(value, str):
                cleaned = value.strip()
                return cleaned or None
            raise ApplicationValidationError(f"'{field_name}' must be a string")

        def _start_and_record() -> JSONResponse:
            from agentos.agentic.tools.orin.preview import _has_hmr
            from agentos.code_mode.preview_server import PreviewServerError, PreviewServerManager, PreviewSpecChangedError
            from agentos.permissions.trust import WorkspaceTrustStore

            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.preview.start",
            )
            server_name = _parse_optional_str("name")
            confirm_untrusted = _parse_strict_bool("confirm_untrusted")
            confirm_fingerprint = _parse_optional_str("confirm_fingerprint") or ""
            trust_workspace = _parse_strict_bool("trust_workspace")

            app_port = require_port(services.conversation_application)
            workspace = conversation_workspace(conversation_id, principal)
            workspace_root = Path(getattr(workspace, "root", workspace))
            manager = PreviewServerManager(workspace_root)
            try:
                spec = manager.resolve_spec(server_name)
            except PreviewServerError as exc:
                raise ApplicationValidationError(str(exc)) from exc
            trust_store = WorkspaceTrustStore()
            user_id = str(principal.user_id or "").strip()
            if not user_id:
                trusted = False
            else:
                try:
                    trusted = trust_store.is_trusted(user_id, workspace_root)
                except Exception:  # noqa: BLE001 - unknown trust fails closed
                    trusted = False
            should_persist_trust = False
            if not trusted:
                if confirm_untrusted and confirm_fingerprint and confirm_fingerprint == spec.fingerprint:
                    if trust_workspace and user_id:
                        should_persist_trust = True
                else:
                    return _error(
                        409,
                        "CONFLICT",
                        "WORKSPACE_TRUST_REQUIRED",
                        retryable=False,
                        details=spec.confirmation_details(workspace_root),
                    )
            try:
                result = manager.start_server(spec=spec)
            except PreviewSpecChangedError as exc:
                try:
                    refreshed = manager.resolve_spec(server_name)
                    changed_details = refreshed.confirmation_details(workspace_root, detail=str(exc))
                except PreviewServerError:
                    changed_details = {
                        **spec.confirmation_details(workspace_root, detail=str(exc)),
                        "changed": True,
                    }
                return _error(
                    409,
                    "CONFLICT",
                    "WORKSPACE_TRUST_REQUIRED",
                    retryable=False,
                    details=changed_details,
                )
            except PreviewServerError as exc:
                raise ApplicationValidationError(str(exc)) from exc
            if should_persist_trust and user_id:
                trust_store.trust(user_id, workspace_root)
            preview: dict[str, object] = {
                **{k: v for k, v in result.items() if k not in {"logs_tail", "browser"}},
                "hmr": _has_hmr(str(result.get("command")) if result.get("command") is not None else None),
            }
            if hasattr(app_port, "record_preview_event"):
                payload = app_port.record_preview_event(  # type: ignore[union-attr]
                    conversation_id,
                    principal.user_id,
                    result=result,
                    preview=preview,
                )
            else:
                payload = {
                    "conversation_id": conversation_id,
                    "preview": preview,
                    "preview_server": result,
                }
            return JSONResponse(_jsonable(payload), status_code=202)

        return await run_in_threadpool(_start_and_record)

    @app.post("/v1/conversations/{conversation_id}/queue", status_code=201)
    async def queue_conversation_input(conversation_id: str, payload: QueueConversationInputRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.queue")
            require_content(payload.message, payload.attachments)
            idempotency = _idempotency(request)
            attachments: list[dict[str, object]] = []
            workspace_id = conversation_id
            if payload.attachments:
                workspace_id, _ = effective_workspace_id(conversation_record(conversation_id, principal), principal)
                attachments = promote(workspace_id, principal, payload.attachments)
            conv_orin_pc_linked = False
            if services.conversation_application is not None and (
                hasattr(services.conversation_application, "get_header")
                or hasattr(services.conversation_application, "get")
            ):
                try:
                    conv_orin_pc_linked = bool(conversation_header(conversation_id, principal).get("orin_pc_linked"))
                except ApplicationNotFoundError:
                    conv_orin_pc_linked = False
            orin_pc_context: str | None = None
            if conv_orin_pc_linked:
                from .orin_pc_conversation_routes import capture_orin_pc_for_message

                if not payload.attachments:
                    try:
                        workspace_id, _ = effective_workspace_id(conversation_record(conversation_id, principal), principal)
                    except Exception:
                        workspace_id = conversation_id
                orin_pc_context, pc_attachments, _ = capture_orin_pc_for_message(
                    services,
                    user_id=principal.user_id,
                    workspace=workspace_for(workspace_id, principal),
                    existing_attachments=attachments,
                )
                if pc_attachments:
                    attachments = [*attachments, *pc_attachments]
            app_port = require_port(services.conversation_application)
            try:
                enqueue_kwargs: dict[str, object] = {}
                if attachments:
                    enqueue_kwargs["attachments"] = attachments
                if orin_pc_context is not None:
                    enqueue_kwargs["orin_pc_context"] = orin_pc_context
                try:
                    result = app_port.enqueue(  # type: ignore[union-attr]
                        principal.user_id, conversation_id, payload.message, idempotency,
                        **enqueue_kwargs,
                    )
                except TypeError:
                    enqueue_kwargs.pop("orin_pc_context", None)
                    result = app_port.enqueue(  # type: ignore[union-attr]
                        principal.user_id, conversation_id, payload.message, idempotency,
                        **enqueue_kwargs,
                    )
            except Exception:
                if attachments:
                    discard_promoted(workspace_for(workspace_id, principal), attachments)
                raise
            if conv_orin_pc_linked and orin_pc_context and isinstance(result, Mapping) and result.get("queued") and result.get("queue_id"):
                from agentos.orin_pc.capture import save_queued_context

                save_queued_context(workspace_for(workspace_id, principal).root, str(result["queue_id"]), orin_pc_context)
            return JSONResponse(_jsonable(result), status_code=201)

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/queue")
    async def list_conversation_queue(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.queue")
            items = require_port(services.conversation_application).queued_inputs(conversation_id, principal.user_id)  # type: ignore[union-attr]
            return JSONResponse({"items": _jsonable(items)})

        return await run_in_threadpool(_sync)

    @app.delete("/v1/conversations/{conversation_id}/queue/{queue_id}")
    async def cancel_conversation_queue_item(conversation_id: str, queue_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.queue")
            if not queue_id or len(queue_id) > 255:
                raise ApplicationNotFoundError(queue_id)
            cancelled = require_port(services.conversation_application).cancel_queued_input(  # type: ignore[union-attr]
                conversation_id, principal.user_id, queue_id,
            )
            if not cancelled:
                raise ApplicationNotFoundError(queue_id)
            try:
                from agentos.orin_pc.capture import delete_queued_context

                workspace_id = conversation_id
                try:
                    workspace_id, _ = effective_workspace_id(conversation_record(conversation_id, principal), principal)
                except Exception:
                    workspace_id = conversation_id
                delete_queued_context(workspace_for(workspace_id, principal).root, queue_id)
            except Exception:
                pass
            return JSONResponse({"queue_id": queue_id, "cancelled": True})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/compact", status_code=202)
    async def compact_conversation(conversation_id: str, payload: CompactConversationRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.compact")
            if _turn_busy_for_compact(conversation_record(conversation_id, principal)):
                return _error(409, "CONFLICT", "turn_running", retryable=True)
            idempotency = _idempotency(request)
            receipt = require_port(services.conversation_application).request_compaction(  # type: ignore[union-attr]
                principal.user_id, conversation_id, payload.instructions or "", idempotency,
            )
            return JSONResponse(_jsonable(receipt), status_code=202)

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/context")
    async def conversation_context(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.context")
            usage = require_port(services.conversation_application).context_usage(conversation_id, principal.user_id)  # type: ignore[union-attr]
            return JSONResponse(_jsonable(usage))

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/workspace-trust")
    async def get_workspace_trust(conversation_id: str, request: Request) -> JSONResponse:
        from agentos.permissions.trust import WorkspaceTrustStore

        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.workspace_trust")
            workspace = conversation_workspace(conversation_id, principal)
            root = Path(getattr(workspace, "root", workspace))
            trusted = WorkspaceTrustStore().is_trusted(principal.user_id, root)
            return JSONResponse({"trusted": bool(trusted), "path": str(root)})

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/transcript/{entry_id}")
    async def read_cli_transcript(conversation_id: str, entry_id: str, request: Request) -> JSONResponse:
        """A CLI turn's tool input or result (W6), for `orin code` only: it is the unsanitized transcript."""
        from agentos.agentic.cli_transcript import TranscriptStore

        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.transcript")
            conversation_record(conversation_id, principal)
            if principal.credential_kind != "cli_token":
                raise AuthorizationError("the transcript is for orin code")
            entry = TranscriptStore(conversation_id).read(entry_id)
            if entry is None:
                raise ApplicationNotFoundError(entry_id)
            return JSONResponse(entry)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/turns/{turn_id}/cli-lease", status_code=204)
    async def renew_cli_lease(conversation_id: str, turn_id: str, request: Request) -> Response:
        """`orin code` says it still follows this turn (W6-R2); a turn it stops following is cancelled after the lease."""
        from agentos.agentic import cli_lease

        def _sync() -> Response:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.cli_lease")
            if principal.credential_kind != "cli_token":
                raise AuthorizationError("the turn lease is for orin code")
            conversation = conversation_record(conversation_id, principal)
            turns = conversation.get("turns") if isinstance(conversation.get("turns"), list) else []
            if not any(isinstance(item, dict) and item.get("turn_id") == turn_id for item in turns):
                raise ApplicationNotFoundError(turn_id)
            try:
                cli_lease.renew(turn_id)
            except (OSError, ValueError) as error:
                raise ApplicationNotFoundError(turn_id) from error
            return Response(status_code=204)

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/host-requests/{request_id}")
    async def answer_host_request(conversation_id: str, request_id: str, payload: HostRequestAnswer, request: Request) -> JSONResponse:
        """The SDK host's answer, relayed by `orin code` (W6): only its token may write it."""
        from agentos.agentic.host_requests import HostRequests

        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.host_request")
            conversation_record(conversation_id, principal)
            if principal.credential_kind != "cli_token":
                raise AuthorizationError("only orin code answers its host's requests")
            answered = HostRequests(conversation_id).answer(request_id, payload.response)
            if not answered:
                raise ApplicationNotFoundError(request_id)
            return JSONResponse({"request_id": request_id, "answered": True})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/workspace-trust")
    async def trust_workspace(conversation_id: str, request: Request) -> JSONResponse:
        from agentos.permissions.trust import WorkspaceTrustStore

        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.workspace_trust")
            _idempotency(request)
            workspace = conversation_workspace(conversation_id, principal)
            root = Path(getattr(workspace, "root", workspace))
            WorkspaceTrustStore().trust(principal.user_id, root)
            return JSONResponse({"trusted": True, "path": str(root)})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/turns/{turn_id}/tool-permission")
    async def submit_turn_tool_permission(
        conversation_id: str,
        turn_id: str,
        payload: ToolPermissionDecisionRequest,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.tool_permission",
            )
            from agentos.code_mode.permissions import (
                PermissionDecisionNotAllowedError,
                PermissionRequestScopeError,
            )

            workspace = conversation_workspace(conversation_id, principal)
            broker = ToolPermissionBroker(workspace)
            chat_store = getattr(services.conversation_application, "store", services.conversation_application)
            try:
                result = broker.submit_decision(
                    payload.request_id,
                    decision=payload.decision,
                    reason=payload.reason,
                    expected_conversation_id=conversation_id,
                    expected_turn_id=turn_id,
                )
            except PermissionDecisionNotAllowedError as err:
                return _error(400, "VALIDATION", str(err), retryable=False)
            except PermissionRequestScopeError:
                return _error(404, "NOT_FOUND", "Permission request not found", retryable=False)
            except LookupError:
                settled_code = _settled_permission_error_code(
                    chat_store, conversation_id, turn_id, payload.request_id
                )
                if settled_code is not None:
                    return _error(409, "CONFLICT", settled_code, retryable=False)
                return _error(404, "NOT_FOUND", "Permission request not found", retryable=False)
            if payload.decision == "allow_conversation":
                _grant_engine = getattr(chat_store, "_engine", None)
                if _grant_engine is not None:
                    from agentos.persistence.postgres.conversation_grants import PostgresConversationGrantStore

                    try:
                        PostgresConversationGrantStore(_grant_engine).grant(
                            user_id=principal.user_id,
                            conversation_id=conversation_id,
                            tool_name=str(result.get("tool_name") or ""),
                            rule_text=result.get("persisted_rule") or result.get("suggested_rule"),
                            workspace_root=workspace.root,
                        )
                    except Exception:
                        pass
            if hasattr(chat_store, "record_permission_resolved"):
                try:
                    chat_store.record_permission_resolved(
                        conversation_id=conversation_id,
                        turn_id=turn_id,
                        request_id=str(result.get("request_id") or payload.request_id),
                        tool_name=str(result.get("tool_name") or ""),
                        decision=str(result.get("decision") or payload.decision),
                        channel="web",
                        actor_id=principal.user_id,
                        actor_kind="user",
                        rule=result.get("persisted_rule") or result.get("rule"),
                        layer="human_approval",
                        attempt_id=result.get("attempt_id"),
                        initiator_kind=str(result.get("initiator_kind") or "person"),
                        reason=payload.reason or result.get("reason"),
                        user_id=principal.user_id,
                    )
                except Exception:
                    pass
            return JSONResponse(_jsonable({**result, "turn_id": turn_id}))

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/permission-grants")
    async def list_conversation_permission_grants(
        conversation_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="conversation.read",
                resource_id=conversation_id,
                purpose="conversation.permission_grants.list",
            )
            conversation_header(conversation_id, principal)
            chat_store = getattr(services.conversation_application, "store", services.conversation_application)
            engine = getattr(chat_store, "_engine", None)
            if engine is None:
                return JSONResponse({"grants": []})
            from agentos.persistence.postgres.conversation_grants import PostgresConversationGrantStore

            grants = PostgresConversationGrantStore(engine).list_for_conversation(
                conversation_id,
                user_id=principal.user_id,
            )
            return JSONResponse(_jsonable({
                "grants": [
                    {
                        "grant_id": g.grant_id,
                        "tool_name": g.tool_name,
                        "specifier": g.specifier,
                        "rule_text": g.rule_text,
                        "workspace_root": g.workspace_root,
                        "mcp_server": g.mcp_server,
                        "created_at": g.created_at.isoformat() if hasattr(g.created_at, "isoformat") else str(g.created_at),
                    }
                    for g in grants
                ]
            }))

        return await run_in_threadpool(_sync)

    @app.delete("/v1/conversations/{conversation_id}/permission-grants/{grant_id}")
    async def revoke_conversation_permission_grant(
        conversation_id: str,
        grant_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.permission_grants.revoke",
            )
            conversation_header(conversation_id, principal)
            chat_store = getattr(services.conversation_application, "store", services.conversation_application)
            engine = getattr(chat_store, "_engine", None)
            if engine is None:
                return _error(404, "NOT_FOUND", "Permission grant not found", retryable=False)
            from agentos.persistence.postgres.conversation_grants import PostgresConversationGrantStore

            revoked = PostgresConversationGrantStore(engine).revoke(
                conversation_id,
                grant_id,
                user_id=principal.user_id,
            )
            if not revoked:
                return _error(404, "NOT_FOUND", "Permission grant not found", retryable=False)
            return JSONResponse({"revoked": True, "grant_id": grant_id})

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/turns/{turn_id}/rewind")
    async def rewind_conversation_turn(
        conversation_id: str,
        turn_id: str,
        request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="conversation.send",
                resource_id=conversation_id,
                purpose="conversation.rewind",
            )
            workspace = conversation_workspace(conversation_id, principal)
            store = FileCheckpointStore(workspace)
            try:
                # The busy check and the rewind run under the folder's lock, so no turn of the folder starts in between
                # and a sibling chat's turn in the same folder counts too (W4-R11).
                with exclusive_folder(workspace.root):
                    if _turn_in_flight(conversation_record(conversation_id, principal)):
                        return _error(409, "CONFLICT", "turn_running", retryable=True)
                    result = store.rewind_turn(turn_id)
            except WorkspaceBusy:
                return _error(409, "CONFLICT", "turn_running", retryable=True)
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/messages/{message_id}/rewind")
    async def rewind_conversation_message(
        conversation_id: str, message_id: str, payload: RewindMessageRequest, request: Request,
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.rewind")
            if payload.mode == "conversation":
                # The conversation goes back to before the message in a new conversation (the original stays as it was).
                from .conversation_routes import fork_conversation

                conversation_record(conversation_id, principal)
                fork = fork_conversation(services, principal.user_id, conversation_id, before_message_id=message_id)
                return JSONResponse(_jsonable({"message_id": message_id, "mode": "conversation", "fork": fork}))
            workspace = conversation_workspace(conversation_id, principal)
            history = FileHistory(services.history_root(), conversation_id)
            roots = [Path(workspace.root)]
            directories = services.conversation_directories
            if directories is not None and services.capabilities.host_folders:
                # Folders added with /add-dir are working directories too: their files are restored, nothing else is.
                roots += [Path(path) for path in directories.paths(principal.user_id, conversation_id)]  # type: ignore[union-attr]
            try:
                # The busy check and the rewind run under the folder's lock (W4-R11): see the per-turn route.
                with exclusive_folder(workspace.root):
                    if _turn_in_flight(conversation_record(conversation_id, principal)):
                        return _error(409, "CONFLICT", "turn_running", retryable=True)
                    result = history.rewind(message_id, roots=roots, force_unbacked=payload.force_unbacked)
            except WorkspaceBusy:
                return _error(409, "CONFLICT", "turn_running", retryable=True)
            except LookupError as error:
                raise ApplicationNotFoundError(message_id) from error
            if result["blocked"]:
                # Nothing was changed: the response names the files that blocked the rewind (W4-R10).
                return _error(409, "CONFLICT", "rewind_blocked", retryable=False, details={"files": result["skipped"]})
            if payload.mode == "both":
                from .conversation_routes import fork_conversation

                result = {
                    **result,
                    "mode": "both",
                    "fork": fork_conversation(services, principal.user_id, conversation_id, before_message_id=message_id),
                }
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/directories", dependencies=[capability("host_folders")])
    async def list_conversation_directories(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.directories")
            conversation_record(conversation_id, principal)
            store = require_port(services.conversation_directories)
            try:
                items = store.list(principal.user_id, conversation_id)  # type: ignore[union-attr]
            except LookupError as error:
                raise ApplicationNotFoundError(conversation_id) from error
            return JSONResponse(_jsonable({"items": items}))

        return await run_in_threadpool(_sync)

    @app.post("/v1/conversations/{conversation_id}/directories", dependencies=[capability("host_folders")])
    async def add_conversation_directory(conversation_id: str, payload: AddDirectoryRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.directories")
            workspace = conversation_workspace(conversation_id, principal)
            store = require_port(services.conversation_directories)
            try:
                directory, created = store.add(principal.user_id, conversation_id, payload.path, workspace_root=Path(workspace.root))  # type: ignore[union-attr]
            except LookupError as error:
                raise ApplicationNotFoundError(conversation_id) from error
            except DirectoryError as error:
                raise ApplicationValidationError(str(error)) from error
            return JSONResponse(_jsonable(directory), status_code=201 if created else 200)

        return await run_in_threadpool(_sync)

    @app.delete("/v1/conversations/{conversation_id}/directories/{directory_id}", status_code=204, dependencies=[capability("host_folders")])
    async def remove_conversation_directory(conversation_id: str, directory_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="conversation.send", resource_id=conversation_id, purpose="conversation.directories")
            conversation_record(conversation_id, principal)
            store = require_port(services.conversation_directories)
            try:
                removed = store.remove(principal.user_id, conversation_id, directory_id)  # type: ignore[union-attr]
            except LookupError as error:
                raise ApplicationNotFoundError(conversation_id) from error
            if not removed:
                raise ApplicationNotFoundError(directory_id)
            return JSONResponse(status_code=204, content=None)

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/file-history")
    async def conversation_file_history(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.file_history")
            conversation_record(conversation_id, principal)  # the conversation must be this person's
            history = FileHistory(services.history_root(), conversation_id)
            return JSONResponse(_jsonable({"items": history.messages()}))

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/overview")
    async def conversation_overview(conversation_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.overview")
            return JSONResponse(_jsonable(require_port(services.conversation_application).overview(conversation_id, principal.user_id)))  # type: ignore[union-attr]

        return await run_in_threadpool(_sync)

    @app.get("/v1/conversations/{conversation_id}/events")
    async def conversation_events(conversation_id: str, request: Request, after: str = "0") -> StreamingResponse:
        def _prepare() -> tuple[AuthenticatedPrincipal, Any]:
            principal = principal_for(request)
            if not after or len(after) > 512:
                raise CursorError("invalid cursor")
            services.security.authorize(principal, action="conversation.read", resource_id=conversation_id, purpose="conversation.observe")
            app_service = require_port(services.conversation_application)
            # Resolve ownership before the stream opens: another profile's id must
            # be a 404, not an empty stream that stays open for minutes.
            conversation_header(conversation_id, principal)
            return principal, app_service

        principal, app_service = await run_in_threadpool(_prepare)

        async def body() -> Any:
            # A long-lived stream: the client attaches once per conversation and
            # receives activity as the worker produces it. Polling the durable
            # log here (rather than in the browser) keeps the client free of a
            # reconnect storm while the turn is running.
            poller = getattr(services, "quota_poller", None)
            if poller is not None and hasattr(poller, "client_connected"):
                poller.client_connected(principal.user_id)
            try:
                cursor = after
                deadline = monotonic() + _SSE_MAX_SECONDS
                idle_heartbeat = 0.0
                while monotonic() < deadline:
                    if await request.is_disconnected():
                        return
                    try:
                        events, cursor = await run_in_threadpool(app_service.events, conversation_id, principal.user_id, cursor)  # type: ignore[union-attr]
                    except CursorError:
                        yield f"event: resync\ndata: {json_dumps({'code': 'cursor_invalid'})}\n\n"
                        return
                    except Exception:
                        import logging

                        logging.getLogger("agentos.api.gateway").warning(
                            "SSE events poll error for conversation %s", conversation_id, exc_info=True
                        )
                        await asyncio.sleep(_SSE_IDLE_POLL_SECONDS)
                        continue
                    for event in events:
                        yield f"id: {event['event_id']}\nevent: {event['event_type']}\ndata: {json_dumps(event)}\n\n"
                    if events:
                        idle_heartbeat = 0.0
                        await asyncio.sleep(_SSE_ACTIVE_POLL_SECONDS)
                        continue
                    idle_heartbeat += _SSE_IDLE_POLL_SECONDS
                    if idle_heartbeat >= _SSE_HEARTBEAT_SECONDS:
                        idle_heartbeat = 0.0
                        yield f"event: heartbeat\ndata: {json_dumps({'cursor': cursor})}\n\n"
                    await asyncio.sleep(_SSE_IDLE_POLL_SECONDS)
                yield f"event: heartbeat\ndata: {json_dumps({'cursor': cursor})}\n\n"
            finally:
                if poller is not None and hasattr(poller, "client_disconnected"):
                    poller.client_disconnected(principal.user_id)

        return StreamingResponse(body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})

    @app.post("/v1/executions/{execution_id}/control", status_code=202)
    def control_execution(execution_id: str, payload: ControlExecutionRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="execution.control", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="execution.control", resource_id=execution_id, purpose=payload.purpose)
        command = {"operation_id": f"op_{uuid4().hex}", "context": context(principal, agent_id="unknown", execution_id=execution_id, workspace_id=None, purpose=payload.purpose), "action": payload.action, "expected_state_version": payload.expected_state_version, "reason": payload.reason, "idempotency_key": _idempotency(request), "requested_at": datetime.now(UTC)}
        result = require_port(services.execution_application).control(command)  # type: ignore[union-attr]
        return JSONResponse(_receipt(result, execution_id), status_code=202)

    @app.post("/v1/executions/{execution_id}/input", status_code=202)
    def provide_execution_input(execution_id: str, payload: ExecutionInputRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="execution.input", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="execution.input", resource_id=execution_id, purpose=payload.purpose)
        command = {"operation_id": f"op_{uuid4().hex}", "context": context(principal, agent_id="unknown", execution_id=execution_id, workspace_id=None, purpose=payload.purpose), "input_ref": payload.input_ref, "expected_state_version": payload.expected_state_version, "idempotency_key": _idempotency(request), "requested_at": datetime.now(UTC)}
        result = require_port(services.execution_application).provide_input(command)  # type: ignore[union-attr]
        return JSONResponse(_receipt(result, execution_id), status_code=202)

    @app.get("/v1/executions/{execution_id}")
    def get_execution(execution_id: str, request: Request) -> JSONResponse:
        return _get_resource("executions", execution_id, request, services, principal_for)

    @app.get("/v1/executions")
    def list_executions(request: Request) -> JSONResponse:
        return _list_resource("executions", request, services, principal_for)

    for resource in ("agents", "capabilities", "tools", "workspaces", "artifacts"):
        _register_resource_routes(app, resource, services, principal_for)

    @app.get("/v1/skills")
    def list_skills(request: Request, query: str = "", source: str | None = None, limit: int = 100, cursor: str | None = None) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="skills.list", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.list", resource_id=None, purpose="skills.read")
        result = _require_port(services.skills).list({"user_id": principal.user_id, "query": query, "source": source, "limit": min(max(limit, 1), 200), "cursor": cursor, "purpose": "skills.read"})
        return JSONResponse(_jsonable(result))

    @app.get("/v1/skills/{skill_id}")
    def get_skill(skill_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="skills.get", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.get", resource_id=skill_id, purpose="skills.read")
        result = _require_port(services.skills).get({"user_id": principal.user_id, "skill_id": skill_id, "purpose": "skills.read"})
        return JSONResponse(_jsonable(result))

    @app.post("/v1/skills", status_code=201)
    def create_skill(payload: CreateSkillRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="skills.create", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.create", resource_id=None, purpose="skills.create")
        try:
            result = _require_port(services.skills).create({"user_id": principal.user_id, **payload.model_dump(), "idempotency_key": _idempotency(request), "purpose": "skills.create"})
        except ValueError as error:
            raise ApplicationValidationError(str(error)) from error
        return JSONResponse(_jsonable(result), status_code=201)

    @app.put("/v1/skills/{skill_id}")
    def update_skill(skill_id: str, payload: UpdateSkillRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="skills.update", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.update", resource_id=skill_id, purpose="skills.update")
        fields = payload.model_dump(exclude_none=True)
        try:
            result = _require_port(services.skills).update({"user_id": principal.user_id, "skill_id": skill_id, **fields, "idempotency_key": _idempotency(request), "purpose": "skills.update"})
        except ValueError as error:
            raise ApplicationValidationError(str(error)) from error
        return JSONResponse(_jsonable(result))

    @app.delete("/v1/skills/{skill_id}/versions/{version}")
    def remove_skill_version(skill_id: str, version: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="skills.version.remove", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.update", resource_id=f"{skill_id}@{version}", purpose="skills.version.remove")
        try:
            result = _require_port(services.skills).remove_version({
                "user_id": principal.user_id, "skill_id": skill_id, "version": version,
                "idempotency_key": _idempotency(request), "purpose": "skills.version.remove",
            })
        except ValueError as error:
            raise ApplicationValidationError(str(error)) from error
        return JSONResponse(_jsonable(result))

    @app.get("/v1/skills/{skill_id}/agents")
    def agents_for_skill(skill_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="skills.agents", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.get", resource_id=skill_id, purpose="skills.read")
        return JSONResponse(_jsonable(_require_port(services.skills).agents_for_skill({"user_id": principal.user_id, "skill_id": skill_id})))

    @app.get("/v1/skill-proposals")
    def list_skill_proposals(request: Request, status: str = "pending") -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="skills.list", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.list", resource_id=None, purpose="skills.read")
        store = services.skill_proposals or SkillProposalStore()
        items = store.list_proposals(principal.user_id, status=status)
        return JSONResponse(_jsonable({"items": items}))

    @app.patch("/v1/skill-proposals/{proposal_id}")
    def update_skill_proposal(proposal_id: str, payload: UpdateSkillProposalRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="skills.update", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.update", resource_id=proposal_id, purpose="skills.update")
        store = services.skill_proposals or SkillProposalStore()
        fields = payload.model_dump(exclude_none=True)
        skill_lib = services.skills if services.skills is not None and not services.skills.__class__.__name__.startswith("_Unavailable") else None
        try:
            updated = store.update_proposal(
                principal.user_id,
                proposal_id,
                fields,
                skill_library=skill_lib,
            )
        except ValueError as error:
            raise ApplicationValidationError(str(error)) from error
        return JSONResponse(_jsonable(updated))

    @app.post("/v1/skill-proposals/{proposal_id}/approve")
    def approve_skill_proposal(
        proposal_id: str,
        request: Request,
        payload: UpdateSkillProposalRequest | None = None,
    ) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="skills.create", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.create", resource_id=proposal_id, purpose="skills.create")
        skill_lib = _require_port(services.skills)
        store = services.skill_proposals or SkillProposalStore()
        fields = payload.model_dump(exclude_none=True) if payload is not None else None
        try:
            result = store.approve_proposal(
                principal.user_id,
                proposal_id,
                patch=fields,
                skill_library=skill_lib,
                idempotency_key=_idempotency(request),
            )
        except ValueError as error:
            raise ApplicationValidationError(str(error)) from error
        return JSONResponse(_jsonable(result))

    @app.delete("/v1/skill-proposals/{proposal_id}")
    def dismiss_skill_proposal(proposal_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="skills.update", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="skills.update", resource_id=proposal_id, purpose="skills.update")
        store = services.skill_proposals or SkillProposalStore()
        result = store.dismiss_proposal(principal.user_id, proposal_id)
        return JSONResponse(_jsonable(result))

    @app.get("/v1/agents/{agent_id}/skills")
    def get_agent_skills(agent_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="agents.skills.get", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="agents.get", resource_id=agent_id, purpose="agents.read")
        return JSONResponse(_jsonable(_require_port(services.skills).agent_skills({"user_id": principal.user_id, "agent_id": agent_id})))

    @app.put("/v1/agents/{agent_id}/skills")
    def set_agent_skills(agent_id: str, payload: AgentSkillsRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="agents.skills.set", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="agents.update", resource_id=agent_id, purpose="agents.update")
        result = _require_port(services.skills).set_agent_skills({"user_id": principal.user_id, "agent_id": agent_id, "mode": payload.mode, "skill_ids": payload.skill_ids, "idempotency_key": _idempotency(request)})
        return JSONResponse(_jsonable(result))

    @app.get("/v1/plugins")
    def list_plugins(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="plugins.list", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.list", resource_id=None, purpose="plugins.read")
        return JSONResponse(_jsonable(_require_port(services.plugins).list(principal.user_id)))

    @app.get("/v1/plugins/library")
    async def get_plugin_library(request: Request, refresh: bool = False, q: str = "") -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.check_rate_limit(principal, action="plugins.library", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="plugins.library", resource_id=None, purpose="plugins.read")
            # Web search is blocking I/O just like plugin inspection, so keep it off the event loop.
            result = _require_port(services.plugins).discover_library(user_id=principal.user_id, refresh=refresh, query=q.strip() or None)
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.get("/v1/plugins/commands")
    def list_plugin_commands(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="plugins.commands", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.commands", resource_id=None, purpose="plugins.read")
        return JSONResponse(_jsonable(_require_port(services.plugins).list_commands(principal.user_id)))

    @app.post("/v1/plugins/inspect")
    async def inspect_plugin(payload: PluginReferenceRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="plugins.inspect", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="plugins.inspect", resource_id=None, purpose="plugins.inspect")
            # Fetching a plugin package (git clone) is blocking I/O that can take up to
            # PluginFetcher's own timeout; keeping it off the event loop matters here
            # because otherwise it stalls every other request and open SSE stream.
            result = _require_port(services.plugins).inspect(user_id=principal.user_id, reference=payload.reference)
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/plugins/library/infer-mcp")
    async def infer_mcp_from_repository(payload: PluginInferMcpRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="plugins.library.infer_mcp", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="plugins.library.infer_mcp", resource_id=None, purpose="plugins.inspect")
            # Cloning a repository to read its config files is blocking I/O, same as plugin inspection.
            result = _require_port(services.plugins).infer_mcp_launch(source_url=payload.source_url)
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/plugins/{plugin_id}/approve")
    async def approve_plugin(plugin_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="plugins.approve", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="plugins.approve", resource_id=plugin_id, purpose="plugins.configure")
            # Activation parses and registers every contribution (and may propose
            # MCP servers), so it is blocking work just like inspection.
            result = _require_port(services.plugins).approve(
                user_id=principal.user_id,
                plugin_id=plugin_id,
            )
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.put("/v1/plugins/{plugin_id}/enabled")
    def set_plugin_enabled(plugin_id: str, payload: PluginEnabledRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="plugins.enable", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.enable", resource_id=plugin_id, purpose="plugins.configure")
        return JSONResponse(_jsonable(_require_port(services.plugins).set_enabled(user_id=principal.user_id, plugin_id=plugin_id, enabled=payload.enabled)))

    @app.put("/v1/plugins/{plugin_id}/hooks-enabled")
    def set_plugin_hooks_enabled(plugin_id: str, payload: PluginEnabledRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="plugins.hooks_enabled", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.hooks_enabled", resource_id=plugin_id, purpose="plugins.configure")
        return JSONResponse(_jsonable(_require_port(services.plugins).set_hooks_enabled(
            user_id=principal.user_id, plugin_id=plugin_id, enabled=payload.enabled
        )))

    @app.get("/v1/plugins/{plugin_id}/config")
    def get_plugin_config(plugin_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="plugins.config.read", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.config.read", resource_id=plugin_id, purpose="plugins.read")
        return JSONResponse(_jsonable(_require_port(services.plugins).user_config(user_id=principal.user_id, plugin_id=plugin_id)))

    @app.put("/v1/plugins/{plugin_id}/config")
    def set_plugin_config(plugin_id: str, payload: PluginConfigRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="plugins.config", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.config", resource_id=plugin_id, purpose="plugins.configure")
        return JSONResponse(_jsonable(_require_port(services.plugins).set_user_config(
            user_id=principal.user_id, plugin_id=plugin_id, values=payload.values,
        )))

    @app.delete("/v1/plugins/{plugin_id}", status_code=204)
    def remove_plugin(plugin_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="plugins.remove", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.remove", resource_id=plugin_id, purpose="plugins.configure")
        _require_port(services.plugins).remove(user_id=principal.user_id, plugin_id=plugin_id)
        return JSONResponse(None, status_code=204)

    @app.get("/v1/plugins/marketplaces")
    def list_plugin_marketplaces(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="plugins.marketplaces.list", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.marketplaces.list", resource_id=None, purpose="plugins.read")
        return JSONResponse(_jsonable(_require_port(services.plugins).list_marketplaces(principal.user_id)))

    @app.post("/v1/plugins/marketplaces", status_code=201)
    def add_plugin_marketplace(payload: PluginReferenceRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="plugins.marketplaces.add", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="plugins.marketplaces.add", resource_id=None, purpose="plugins.configure")
        return JSONResponse(_jsonable(_require_port(services.plugins).add_marketplace(user_id=principal.user_id, reference=payload.reference)), status_code=201)

    @app.get("/v1/mcp/catalog")
    def get_mcp_catalog(request: Request, query: str = "") -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="mcp.catalog", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="mcp.catalog", resource_id=None, purpose="mcp.read")
        entries = [{
            "catalog_id": entry.catalog_id, "display_name": entry.display_name, "summary": entry.summary,
            "transport": entry.transport.value, "setup_instructions": entry.setup_instructions,
            "arguments": list(entry.arguments),
            "secrets": [{"name": item.name, "label": item.label, "how_to_obtain": item.how_to_obtain} for item in entry.secrets],
        } for entry in search_catalog(query)]
        return JSONResponse({"entries": entries})

    @app.get("/v1/mcp/servers")
    def list_mcp_servers(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="mcp.servers.list", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="mcp.servers.list", resource_id=None, purpose="mcp.read")
        return JSONResponse(_jsonable(_require_port(services.mcp).list(principal.user_id)))

    @app.post("/v1/mcp/servers", status_code=201)
    def propose_mcp_server(payload: McpProposeServerRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="mcp.servers.propose", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="mcp.servers.propose", resource_id=None, purpose="mcp.configure")
        command = {"user_id": principal.user_id, **payload.model_dump(exclude_none=True)}
        result = _require_port(services.mcp).propose(command)
        return JSONResponse(_jsonable(result), status_code=201)

    @app.get("/v1/mcp/servers/{server_id}")
    def get_mcp_server(server_id: str, request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="mcp.servers.get", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="mcp.servers.get", resource_id=server_id, purpose="mcp.read")
        return JSONResponse(_jsonable(_require_port(services.mcp).get(principal.user_id, server_id)))

    @app.post("/v1/mcp/servers/{server_id}/approve")
    async def approve_mcp_server(server_id: str, payload: McpApproveServerRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="mcp.servers.approve", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="mcp.servers.approve", resource_id=server_id, purpose="mcp.configure")
            secrets = {name: value.get_secret_value() for name, value in payload.secrets.items()}
            # Approving a server opens a real MCP connection (subprocess launch or HTTP
            # handshake), which is blocking I/O that can take seconds; run it off the
            # event loop so it doesn't stall every other request and open SSE stream.
            sandbox_runner = (
                services.sandbox_manager.for_user(principal.user_id)
                if services.sandbox_manager is not None
                and services.capabilities.profile_files
                and services.capabilities.mcp_stdio
                else None
            )
            result = _require_port(services.mcp).approve(
                user_id=principal.user_id,
                server_id=server_id,
                secrets=secrets,
                connect=connector_for(services.mcp_oauth, sandbox_runner=sandbox_runner),
            )
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/mcp/servers/{server_id}/test")
    async def test_mcp_server(server_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="mcp.servers.test", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="mcp.servers.test", resource_id=server_id, purpose="mcp.configure")
            server = _require_port(services.mcp).get(principal.user_id, server_id)
            sandbox_runner = (
                services.sandbox_manager.for_user(principal.user_id)
                if services.sandbox_manager is not None
                and services.capabilities.profile_files
                and services.capabilities.mcp_stdio
                else None
            )
            result = _require_port(services.mcp).test(
                principal.user_id, str(server["slug"]), connector_for(services.mcp_oauth, sandbox_runner=sandbox_runner)
            )
            return JSONResponse(_jsonable(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/mcp/servers/{server_id}/oauth/start")
    async def start_mcp_oauth(
        server_id: str,
        request: Request,
        payload: StartMcpOAuthRequest | None = Body(default=None),
    ) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="mcp.servers.oauth.start", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="mcp.servers.oauth.start", resource_id=server_id, purpose="mcp.configure")
            public_origin = getattr(services, "public_origin", None) or os.getenv("ORIN_PUBLIC_URL")
            redirect_uri = _oauth_redirect_uri(request, public_origin=public_origin)
            oauth_port = _require_port(services.mcp_oauth)
            start_kwargs: dict[str, Any] = {
                "user_id": principal.user_id,
                "server_id": server_id,
                "redirect_uri": redirect_uri,
            }
            if payload is not None and payload.client_id:
                start_kwargs["client_id"] = payload.client_id
                if payload.client_secret:
                    start_kwargs["client_secret"] = payload.client_secret
            if public_origin:
                start_kwargs["allowed_public_origin"] = str(public_origin)
            try:
                started = oauth_port.start(**start_kwargs)
            except TypeError:
                started = oauth_port.start(
                    user_id=principal.user_id, server_id=server_id, redirect_uri=redirect_uri,
                )
            return JSONResponse({"authorization_url": started.authorization_url, "expires_at": started.expires_at.isoformat()})

        return await run_in_threadpool(_sync)

    @app.post("/v1/mcp/servers/{server_id}/oauth/cancel", status_code=204)
    async def cancel_mcp_oauth(server_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="mcp.servers.oauth.cancel", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="mcp.servers.oauth.cancel", resource_id=server_id, purpose="mcp.configure")
            _require_port(services.mcp_oauth).cancel(user_id=principal.user_id, server_id=server_id)
            return JSONResponse(status_code=204, content=None)

        return await run_in_threadpool(_sync)

    @app.get("/v1/mcp/oauth/callback")
    async def complete_mcp_oauth(request: Request, state: str = "", code: str = "", error: str = "", iss: str = "") -> HTMLResponse:
        def _sync() -> HTMLResponse:
            # A plain GET from the system browser: no CSRF header can exist here, and
            # the single-use `state` bound to this user is what protects it.
            principal = principal_for(request)
            services.security.check_rate_limit(principal, action="mcp.oauth.callback", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="mcp.oauth.callback", resource_id=None, purpose="mcp.configure")
            oauth = _require_port(services.mcp_oauth)
            try:
                try:
                    server_id = oauth.complete(
                        user_id=principal.user_id,
                        state=state[:128],
                        code=code[:2048],
                        error=error[:64],
                        iss=iss[:2048],
                    )
                except TypeError:
                    server_id = oauth.complete(
                        user_id=principal.user_id, state=state[:128], code=code[:2048], error=error[:64]
                    )
                sandbox_runner = (
                    services.sandbox_manager.for_user(principal.user_id)
                    if services.sandbox_manager is not None
                    and services.capabilities.profile_files
                    and services.capabilities.mcp_stdio
                    else None
                )
                _require_port(services.mcp).activate_after_authorization(
                    principal.user_id, server_id, connector_for(oauth, sandbox_runner=sandbox_runner)
                )
            except McpOAuthCallbackError as failure:
                return _oauth_page("Não foi possível conectar", str(failure), status_code=400)
            except McpConnectionFailed:
                return _oauth_page(
                    "Login concluído, conexão falhou",
                    "O Orin recebeu a autorização, mas não conseguiu conversar com o servidor. Veja o motivo em Configurações → MCP.",
                    status_code=502,
                )
            return _oauth_page("Conectado", "Pode fechar esta aba e voltar ao Orin.")

        return await run_in_threadpool(_sync)

    @app.put("/v1/mcp/servers/{server_id}/enabled")
    def set_mcp_server_enabled(server_id: str, payload: McpEnabledRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="mcp.servers.enable", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="mcp.servers.enable", resource_id=server_id, purpose="mcp.configure")
        result = _require_port(services.mcp).set_enabled(principal.user_id, server_id, enabled=payload.enabled)
        return JSONResponse(_jsonable(result))

    @app.put("/v1/mcp/servers/{server_id}/tools/{tool_name}/enabled")
    def set_mcp_tool_enabled(server_id: str, tool_name: str, payload: McpEnabledRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="mcp.tools.enable", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="mcp.tools.enable", resource_id=server_id, purpose="mcp.configure")
        result = _require_port(services.mcp).set_tool_enabled(principal.user_id, server_id, tool_name, enabled=payload.enabled)
        return JSONResponse(_jsonable(result))

    @app.delete("/v1/mcp/servers/{server_id}", status_code=204)
    async def remove_mcp_server(server_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="mcp.servers.remove", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="mcp.servers.remove", resource_id=server_id, purpose="mcp.configure")
            server = _require_port(services.mcp).get(principal.user_id, server_id)
            if server.get("auth_kind") == "oauth" and services.mcp_oauth is not None:
                services.mcp_oauth.revoke(user_id=principal.user_id, server_id=server_id)
            _require_port(services.mcp).remove(principal.user_id, server_id)
            return JSONResponse(status_code=204, content=None)

        return await run_in_threadpool(_sync)

    @app.get("/v1/custom-providers")
    async def list_custom_providers(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.check_rate_limit(principal, action="provider.custom.list", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.inspect", resource_id="custom", purpose="provider.inspect")
            items = _require_port(services.provider_configuration).list_custom({"user_id": principal.user_id})
            return JSONResponse({"items": [_provider_public(item) for item in items]})

        return await run_in_threadpool(_sync)

    @app.post("/v1/custom-providers", status_code=201)
    async def create_custom_provider(payload: CustomProviderCreateRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.configure", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.configure", resource_id="custom", purpose="provider.configure")
            _idempotency(request)
            result = _require_port(services.provider_configuration).create_custom({
                "user_id": principal.user_id, "display_name": payload.display_name, "base_url": payload.base_url,
                "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "", "enabled": payload.enabled,
            })
            return JSONResponse(_provider_public(result), status_code=201)

        return await run_in_threadpool(_sync)

    @app.post("/v1/custom-providers/test")
    async def test_custom_provider(payload: CustomProviderTestRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.test", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.test", resource_id=payload.provider or "custom", purpose="provider.test")
            result = _require_port(services.provider_configuration).test_custom({
                "user_id": principal.user_id, "base_url": payload.base_url, "provider": payload.provider,
                "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "",
            })
            keys = ("status", "reachable", "authenticated", "model_count", "http_status", "base_url")
            return JSONResponse({key: result.get(key) for key in keys})

        return await run_in_threadpool(_sync)

    @app.delete("/v1/custom-providers/{provider}", status_code=204)
    async def delete_custom_provider(provider: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            provider_name = _provider_name(provider)
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.revoke", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.revoke", resource_id=provider_name, purpose="provider.revoke")
            _idempotency(request)
            _require_port(services.provider_configuration).delete_custom({"provider": provider_name, "user_id": principal.user_id})
            return JSONResponse(status_code=204, content=None)

        return await run_in_threadpool(_sync)

    @app.put("/v1/providers/{provider}")
    def configure_provider(provider: str, payload: ProviderSetupRequest, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        if provider_name not in SUBSCRIPTION_CLI_PROVIDERS and not key_is_optional(provider_name) and payload.api_key is None:
            raise ApplicationValidationError("API key is required for this provider")
        if provider_name == "anthropic" and not (payload.base_url and is_claude_cli_bridge_url(payload.base_url)) and payload.api_key is None:
            raise ApplicationValidationError("API key is required for this provider")
        if provider_name == "google-antigravity" and payload.enabled:
            has_valid_ack_at = (
                isinstance(payload.risk_acknowledged_at, datetime)
                or (
                    isinstance(payload.risk_acknowledged_at, str)
                    and bool(payload.risk_acknowledged_at.strip())
                    and __import__("agentos.providers.cli_registry", fromlist=["_is_valid_risk_acknowledgement"])._is_valid_risk_acknowledgement(payload.risk_acknowledged_at)
                )
            )
            if payload.risk_acknowledged is False or (not payload.risk_acknowledged and not has_valid_ack_at):
                raise ApplicationValidationError("É necessário aceitar o aviso de risco dos Termos de Uso para ativar o Antigravity.")
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.configure", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.configure", resource_id=provider_name, purpose=payload.purpose)
        command = {
            "operation_id": f"op_{uuid4().hex}", "provider": provider_name,
            "user_id": principal.user_id, "credential_ref": principal.credential_ref,
            "purpose": payload.purpose, "enabled": payload.enabled,
            "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "", "idempotency_key": _idempotency(request),
            "base_url": payload.base_url,
            **({"display_name": payload.display_name} if payload.display_name is not None else {}),
            **({"risk_acknowledged": payload.risk_acknowledged} if payload.risk_acknowledged is not None else {}),
            **({"risk_acknowledged_at": payload.risk_acknowledged_at} if payload.risk_acknowledged_at is not None else {}),
        }
        result = _require_port(services.provider_configuration).configure(command)
        return JSONResponse(_provider_public(result))

    @app.get("/v1/providers/{provider}")
    def inspect_provider(provider: str, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="provider.inspect", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.inspect", resource_id=provider_name, purpose="provider.inspect")
        result = _require_port(services.provider_configuration).inspect({"provider": provider_name, "user_id": principal.user_id, "purpose": "provider.inspect"})
        return JSONResponse(_provider_public(result))

    @app.delete("/v1/providers/{provider}")
    def revoke_provider(provider: str, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.revoke", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.revoke", resource_id=provider_name, purpose="provider.revoke")
        result = _require_port(services.provider_configuration).revoke({"operation_id": f"op_{uuid4().hex}", "provider": provider_name, "user_id": principal.user_id, "purpose": "provider.revoke", "idempotency_key": _idempotency(request)})
        return JSONResponse(_provider_public(result))

    @app.get("/v1/providers/{provider}/keys")
    def list_provider_keys(provider: str, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="provider.keys.list", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.keys.list", resource_id=provider_name, purpose="provider.keys.list")
        result = _require_port(services.provider_api_keys).list_keys({"provider": provider_name, "user_id": principal.user_id})
        return JSONResponse([_provider_key_public(item) for item in result])

    @app.post("/v1/providers/{provider}/keys", status_code=201)
    def add_provider_key(provider: str, payload: ProviderApiKeyCreateRequest, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.keys.add", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.keys.add", resource_id=provider_name, purpose="provider.keys.add")
        result = _require_port(services.provider_api_keys).add_key({
            "provider": provider_name, "user_id": principal.user_id,
            "api_key": payload.api_key.get_secret_value(), "label": payload.label,
            "idempotency_key": _idempotency(request),
        })
        return JSONResponse(_provider_key_public(result), status_code=201)

    @app.patch("/v1/providers/{provider}/keys/{key_id}")
    def rename_provider_key(provider: str, key_id: int, payload: ProviderApiKeyRenameRequest, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.keys.rename", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.keys.rename", resource_id=provider_name, purpose="provider.keys.rename")
        result = _require_port(services.provider_api_keys).rename_key({
            "provider": provider_name, "user_id": principal.user_id, "key_id": key_id, "label": payload.label,
            "idempotency_key": _idempotency(request),
        })
        return JSONResponse(_provider_key_public(result))

    @app.delete("/v1/providers/{provider}/keys/{key_id}", status_code=204)
    def remove_provider_key(provider: str, key_id: int, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.keys.remove", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.keys.remove", resource_id=provider_name, purpose="provider.keys.remove")
        _require_port(services.provider_api_keys).remove_key({
            "provider": provider_name, "user_id": principal.user_id, "key_id": key_id,
            "idempotency_key": _idempotency(request),
        })
        return JSONResponse(status_code=204, content=None)

    @app.post("/v1/providers/{provider}/keys/{key_id}:activate")
    def activate_provider_key(provider: str, key_id: int, request: Request) -> JSONResponse:
        try:
            provider_name = _provider_name(provider)
        except ApplicationValidationError as exc:
            raise ValueError(str(exc)) from exc
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.keys.activate", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.keys.activate", resource_id=provider_name, purpose="provider.keys.activate")
        result = _require_port(services.provider_api_keys).activate_key({
            "provider": provider_name, "user_id": principal.user_id, "key_id": key_id,
        })
        return JSONResponse(_provider_key_public(result))

    @app.put("/v1/providers/{provider}/keys:reorder")
    def reorder_provider_keys(provider: str, payload: ProviderApiKeyReorderRequest, request: Request) -> JSONResponse:
        try:
            provider_name = _provider_name(provider)
        except ApplicationValidationError as exc:
            raise ValueError(str(exc)) from exc
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.keys.reorder", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.keys.reorder", resource_id=provider_name, purpose="provider.keys.reorder")
        result = _require_port(services.provider_api_keys).reorder_keys({
            "provider": provider_name, "user_id": principal.user_id,
            "ordered_ids": payload.ordered_ids, "idempotency_key": _idempotency(request),
        })
        return JSONResponse([_provider_key_public(item) for item in result])

    @app.put("/v1/providers/{provider}/keys:cooldown")
    def set_provider_key_cooldown(provider: str, payload: ProviderKeyCooldownRequest, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.configure", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.configure", resource_id=provider_name, purpose="provider.configure")
        result = _require_port(services.provider_configuration).set_key_cooldown_seconds({
            "provider": provider_name, "user_id": principal.user_id, "seconds": payload.seconds,
            "idempotency_key": _idempotency(request),
        })
        return JSONResponse(_provider_public(result))

    @app.post("/v1/providers/omniroute/test", dependencies=[capability("omniroute")])
    def test_omniroute_connection(payload: ProviderSetupRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.test", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.test", resource_id="omniroute", purpose=payload.purpose)
        _idempotency(request)
        result = _require_port(services.provider_configuration).test_connection({
            "provider": "omniroute", "user_id": principal.user_id, "purpose": payload.purpose,
            "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "", "base_url": payload.base_url,
        })
        return JSONResponse(_connection_test_public(result))

    @app.post("/v1/providers/ollama/test")
    async def test_ollama_connection(payload: ProviderSetupRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.test", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.test", resource_id="ollama", purpose=payload.purpose)
            _idempotency(request)
            # Reaching a local daemon is blocking I/O; keeping it off the event
            # loop matters more here than for a hosted gateway, because an Ollama
            # that is simply not running takes the full connect timeout to fail.
            result = _require_port(services.provider_configuration).test_connection(
                {"provider": "ollama", "user_id": principal.user_id, "purpose": payload.purpose,
                 "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "",
                 "base_url": payload.base_url},
            )
            return JSONResponse(_connection_test_public(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/providers/anthropic/test")
    async def test_anthropic_connection(payload: ProviderSetupRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.test", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.test", resource_id="anthropic", purpose=payload.purpose)
            _idempotency(request)
            result = _require_port(services.provider_configuration).test_connection(
                {"provider": "anthropic", "user_id": principal.user_id, "purpose": payload.purpose,
                 "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "",
                 "base_url": payload.base_url},
            )
            return JSONResponse(_connection_test_public(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/providers/opencode/test")
    async def test_opencode_connection(payload: ProviderSetupRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.test", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.test", resource_id="opencode", purpose=payload.purpose)
            _idempotency(request)
            result = _require_port(services.provider_configuration).test_connection(
                {"provider": "opencode", "user_id": principal.user_id, "purpose": payload.purpose,
                 "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "",
                 "base_url": payload.base_url},
            )
            return JSONResponse(_connection_test_public(result))

        return await run_in_threadpool(_sync)

    @app.get("/v1/providers/openai-codex/status")
    @app.get("/v1/providers/codex-cli/status")
    async def codex_cli_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="provider.inspect", resource_id="openai-codex", purpose="provider.inspect")
            return JSONResponse(_inspect_codex_cli_status())

        return await run_in_threadpool(_sync)

    @app.get("/v1/providers/google-antigravity/status")
    @app.get("/v1/providers/antigravity-cli/status")
    async def antigravity_cli_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="provider.inspect", resource_id="google-antigravity", purpose="provider.inspect")
            return JSONResponse(_inspect_antigravity_cli_status())

        return await run_in_threadpool(_sync)

    @app.get("/v1/providers/claude-cli/status")
    async def claude_cli_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="provider.inspect", resource_id="anthropic", purpose="provider.inspect")
            return JSONResponse(_inspect_claude_cli_status())

        return await run_in_threadpool(_sync)

    @app.post("/v1/providers/claude-cli/update")
    async def update_claude_cli(request: Request) -> JSONResponse:
        """Run `claude update`: a CLI below the validated range drops every turn to the text protocol."""
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.install", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.install", resource_id="anthropic", purpose="provider.install")
            from agentos.providers.claude_cli import command as claude_command

            try:
                result = claude_command.update_claude_cli()
            except Exception as exc:  # the message is ours (not found, timeout, spawn failure)
                return JSONResponse({"error": {"code": "CLAUDE_CLI_UPDATE_FAILED", "message": str(exc)[:400], "retryable": False}}, status_code=502)
            _reset_cli_status_cache()
            return JSONResponse({**result, "status": _inspect_claude_cli_status()})

        return await run_in_threadpool(_sync)

    @app.post("/v1/providers/nvidia/test")
    async def test_nvidia_connection(payload: ProviderSetupRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.test", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.test", resource_id="nvidia", purpose=payload.purpose)
            result = _require_port(services.provider_configuration).test_connection(
                {"provider": "nvidia", "user_id": principal.user_id, "purpose": payload.purpose,
                 "api_key": payload.api_key.get_secret_value() if payload.api_key is not None else "",
                 "base_url": payload.base_url},
            )
            return JSONResponse(_connection_test_public(result))

        return await run_in_threadpool(_sync)

    @app.post("/v1/providers/omniroute/install", dependencies=[capability("omniroute")])
    async def install_omniroute(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.install", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.install", resource_id="omniroute", purpose="provider.install")
            _idempotency(request)
            result = _require_port(services.provider_configuration).install(
                {"provider": "omniroute", "user_id": principal.user_id, "purpose": "provider.install"},
            )
            data = _jsonable(result)
            if not isinstance(data, dict) or data.get("installed") is not True or data.get("next_step") != "omniroute":
                raise ValueError("OmniRoute installation response is invalid")
            return JSONResponse({"installed": True, "next_step": "omniroute"})

        return await run_in_threadpool(_sync)

    @app.get("/v1/providers/omniroute/install", dependencies=[capability("omniroute")])
    async def omniroute_installation_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.check_rate_limit(principal, action="provider.install.status", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.install.status", resource_id="omniroute", purpose="provider.install.status")
            result = _require_port(services.provider_configuration).installation_status({
                "provider": "omniroute", "user_id": principal.user_id, "purpose": "provider.install.status",
            })
            data = _jsonable(result)
            if not isinstance(data, dict) or not isinstance(data.get("installed"), bool):
                raise ValueError("OmniRoute installation status response is invalid")
            return JSONResponse({"installed": data["installed"]})

        return await run_in_threadpool(_sync)

    @app.get("/v1/providers/omniroute/runtime", dependencies=[capability("omniroute")])
    async def omniroute_runtime_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="provider.inspect", resource_id="omniroute", purpose="provider.inspect")
            manager = _require_port(services.omniroute_runtime)
            return JSONResponse({**manager.status(), "auto_start": manager.auto_start(principal.user_id)})

        return await run_in_threadpool(_sync)

    @app.put("/v1/providers/omniroute/runtime", dependencies=[capability("omniroute")])
    async def update_omniroute_runtime(payload: OmniRouteRuntimeRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="provider.configure", resource_id="omniroute", purpose="provider.configure")
            manager = _require_port(services.omniroute_runtime)
            return JSONResponse({**manager.status(), **manager.set_auto_start(principal.user_id, payload.auto_start)})

        return await run_in_threadpool(_sync)

    @app.post("/v1/providers/omniroute/runtime/actions", dependencies=[capability("omniroute")])
    async def control_omniroute_runtime(payload: OmniRouteRuntimeActionRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="provider.configure", resource_id="omniroute", purpose="provider.configure")
            manager = _require_port(services.omniroute_runtime)
            outcome = getattr(manager, payload.action)()
            return JSONResponse({**outcome, "auto_start": manager.auto_start(principal.user_id)})

        return await run_in_threadpool(_sync)

    @app.get("/v1/runtime/settings")
    def get_agent_runtime_settings(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.authorize(principal, action="runtime.inspect", resource_id="agentic", purpose="runtime.inspect")
        port = _require_port(services.agentic_runtime)
        result = dict(port.get(principal.user_id))
        if hasattr(port, "effective_cli_max_processes"):
            result["effective_cli_max_processes"] = port.effective_cli_max_processes(principal.user_id)
        return JSONResponse(result)

    @app.put("/v1/runtime/settings")
    def update_agent_runtime_settings(payload: AgentRuntimeSettingsRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="runtime.configure", resource_id="agentic", purpose="runtime.configure")
        _idempotency(request)
        port = _require_port(services.agentic_runtime)
        extra_kwargs: dict[str, int | None] = {}
        if "subagent_max_iterations" in payload.model_fields_set:
            extra_kwargs["subagent_max_iterations"] = payload.subagent_max_iterations
        if "cli_max_processes" in payload.model_fields_set:
            extra_kwargs["cli_max_processes"] = payload.cli_max_processes
        saved: dict[str, int | None] | None = None
        if extra_kwargs:
            try:
                saved = dict(port.set_max_iterations(principal.user_id, payload.max_iterations, **extra_kwargs))
            except TypeError:
                if "subagent_max_iterations" in extra_kwargs:
                    try:
                        saved = dict(
                            port.set_max_iterations(
                                principal.user_id,
                                payload.max_iterations,
                                subagent_max_iterations=extra_kwargs["subagent_max_iterations"],
                            )
                        )
                    except TypeError:
                        saved = None
        if saved is None:
            saved = dict(port.set_max_iterations(principal.user_id, payload.max_iterations))
        if "cli_max_processes" in payload.model_fields_set:
            from agentos.providers.cli_queue import sync_cli_slot_limit

            effective_cli = (
                port.effective_cli_max_processes(principal.user_id)
                if hasattr(port, "effective_cli_max_processes")
                else payload.cli_max_processes
            )
            sync_cli_slot_limit(
                effective_cli,
                settings_path=getattr(port, "_path", None),
                user_id=principal.user_id,
            )
        if hasattr(port, "effective_cli_max_processes"):
            saved["effective_cli_max_processes"] = port.effective_cli_max_processes(principal.user_id)
        return JSONResponse(saved)

    @app.get("/v1/code-mode/settings")
    def get_code_mode_settings(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.authorize(principal, action="runtime.inspect", resource_id="code-mode", purpose="code_mode.inspect")
        settings = _require_port(services.agentic_runtime).get_code_mode(principal.user_id)
        return JSONResponse(settings.as_dict())

    @app.put("/v1/code-mode/settings")
    def update_code_mode_settings(payload: CodeModeSettingsRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="runtime.configure", resource_id="code-mode", purpose="code_mode.configure")
        _idempotency(request)
        port = _require_port(services.agentic_runtime)
        try:
            settings = port.set_code_mode(
                principal.user_id,
                autonomy=CodeAutonomy(payload.autonomy),
                system_notifications=payload.system_notifications,
                monitoring_enabled=payload.monitoring_enabled,
                notify_permissions=payload.notify_permissions,
                notify_completion=payload.notify_completion,
                notification_sound=payload.notification_sound,
            )
        except TypeError:
            settings = port.set_code_mode(
                principal.user_id,
                autonomy=CodeAutonomy(payload.autonomy),
                system_notifications=payload.system_notifications,
                monitoring_enabled=payload.monitoring_enabled,
            )
        return JSONResponse(settings.as_dict())

    @app.get("/v1/runtime/quality")
    async def get_agent_runtime_quality(request: Request, days: int = 30) -> JSONResponse:
        """How efficiently recent turns spent their tool calls, per model.

        This is the measurement a change to the turn loop is judged against,
        so it is a read of durable history and never derives anything live.
        """
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="runtime.inspect", resource_id="agentic", purpose="runtime.inspect")
            summary = require_port(services.conversation_application).quality_summary(principal.user_id, days=days)  # type: ignore[union-attr]
            return JSONResponse(_jsonable(summary))

        return await run_in_threadpool(_sync)

    @app.get("/v1/instance")
    def get_instance(request: Request) -> JSONResponse:
        """What `orin code` checks before it drives this Orin (W6): its version, mode and capabilities."""
        from agentos.configuration.mode import current_mode
        from agentos.version import __version__

        principal = principal_for(request)
        services.security.authorize(principal, action="instance.read", resource_id=None, purpose="instance.read")
        return JSONResponse({
            "version": __version__,
            "mode": current_mode().value,
            "capabilities": services.capabilities.as_dict(),
            "credential": principal.credential_kind,
        })

    @app.get("/v1/installation/status")
    async def get_installation_status(request: Request, refresh: bool = False) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="installation.inspect", resource_id=None, purpose="installation.inspect")
            profile = runtime_profile()
            data = read_installation_status(profile, refresh=True) if refresh else read_installation_status(profile)
            return JSONResponse(data)

        return await run_in_threadpool(_sync)

    @app.delete("/v1/installation/versions/{version}", dependencies=[capability("ui_updater")])
    async def delete_installation_version(version: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="installation.configure", resource_id=version, purpose="installation.version.remove")
            _idempotency(request)
            return JSONResponse(remove_installed_version(version, runtime_profile()))

        return await run_in_threadpool(_sync)

    @app.post("/v1/installation/rollback", dependencies=[capability("ui_updater")])
    async def trigger_installation_rollback(request: Request) -> JSONResponse:
        """Schedule an out-of-process rollback via `orin update --rollback [--restore-db --yes] --restart --detach`."""
        try:
            body = await request.json()
        except Exception:
            body = {}
        payload = body if isinstance(body, Mapping) else {}
        restore_db = bool(payload.get("restore_db", False))
        confirm_data_loss = bool(payload.get("confirm_data_loss", False))

        def _sync() -> JSONResponse:
            from agentos.installation import orin_paths
            from agentos.installation.updater import Updater
            from agentos.installation.versions import installation_root
            from agentos.launcher.cli import _spawn_detached_apply
            from agentos.persistence.db_maintenance import get_db_size_status

            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="installation.configure", resource_id=None, purpose="installation.rollback")
            _idempotency(request)
            profile = runtime_profile()
            root = installation_root(profile)
            if getattr(profile, "is_development", False) or root is None:
                return _error(409, "CONFLICT", "rollback_unavailable_in_dev", retryable=False)

            updater = Updater(versions_root=root, current_version=profile.version)
            prev_version = updater.previous_version()
            if not prev_version:
                return _error(409, "CONFLICT", "no_previous_version", retryable=False)

            if restore_db and not confirm_data_loss:
                return _error(400, "VALIDATION", "confirm_data_loss_required", retryable=False)

            paths = orin_paths()
            if restore_db:
                db_status = get_db_size_status(paths.data / "orin.db")
                if db_status["total_bytes"] > 0 and not db_status["has_enough_space"]:
                    return _error(409, "CONFLICT", "insufficient_disk_space", retryable=False)

            argv = [*profile.launcher_command(), "update", "--rollback"]
            if restore_db:
                argv.extend(["--restore-db", "--yes"])
            argv.extend(["--restart", "--detach"])

            _spawn_detached_apply(argv, lock_path=paths.run / "update-apply.lock")
            return JSONResponse(
                {
                    "scheduled": True,
                    "target_version": prev_version,
                    "restore_db": restore_db,
                    "command": argv,
                },
                status_code=202,
            )

        return await run_in_threadpool(_sync)

    @app.get("/v1/installation/db/status", dependencies=[capability("ui_updater")])
    async def get_installation_db_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            from agentos.installation import orin_paths
            from agentos.persistence.db_maintenance import get_db_size_status

            principal = principal_for(request)
            services.security.authorize(principal, action="installation.inspect", resource_id=None, purpose="installation.db.inspect")
            return JSONResponse(get_db_size_status(orin_paths().data / "orin.db"))

        return await run_in_threadpool(_sync)

    @app.post("/v1/installation/db/compact", dependencies=[capability("ui_updater")])
    async def compact_installation_db(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            body = {}
        payload = body if isinstance(body, Mapping) else {}
        prune_days_raw = payload.get("prune_days")

        def _sync() -> JSONResponse:
            from datetime import timedelta
            from agentos.installation import orin_paths
            from agentos.persistence.db_maintenance import (
                DatabaseBusyError,
                DatabaseMaintenanceError,
                InsufficientDiskSpaceError,
                compact_database,
            )

            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="installation.configure", resource_id=None, purpose="installation.db.compact")
            _idempotency(request)
            prune_before = None
            if isinstance(prune_days_raw, int) and not isinstance(prune_days_raw, bool) and prune_days_raw > 0:
                prune_before = datetime.now(UTC) - timedelta(days=prune_days_raw)
            try:
                result = compact_database(orin_paths().data / "orin.db", prune_activity_before=prune_before)
            except FileNotFoundError:
                return _error(404, "NOT_FOUND", "database_not_found", retryable=False)
            except DatabaseBusyError as exc:
                return JSONResponse(
                    {
                        "error": {
                            "code": "database_busy",
                            "message": str(exc),
                            "hint": "Feche o Orin e execute `orin db compact` no terminal.",
                        }
                    },
                    status_code=409,
                )
            except InsufficientDiskSpaceError as exc:
                return JSONResponse(
                    {"error": {"code": "insufficient_disk_space", "message": str(exc)}},
                    status_code=409,
                )
            except DatabaseMaintenanceError as exc:
                return JSONResponse(
                    {"error": {"code": "database_compact_failed", "message": str(exc)}},
                    status_code=500,
                )
            return JSONResponse(result)

        return await run_in_threadpool(_sync)

    @app.get("/v1/installation/update/status")
    async def get_update_status(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="installation.inspect", resource_id=None, purpose="installation.update.inspect")
            return JSONResponse(update_job(runtime_profile()).status())

        return await run_in_threadpool(_sync)

    @app.post("/v1/installation/update/prepare", dependencies=[capability("ui_updater")])
    async def prepare_update(request: Request) -> JSONResponse:
        """Starts downloading and verifying the latest release in the background; poll the GET above."""
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="installation.configure", resource_id=None, purpose="installation.update.prepare")
            _idempotency(request)
            return JSONResponse(update_job(runtime_profile()).start(), status_code=202)

        return await run_in_threadpool(_sync)

    @app.get("/v1/installation/autostart")
    async def get_autostart(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request)
            services.security.authorize(principal, action="installation.inspect", resource_id=None, purpose="installation.autostart.inspect")
            return JSONResponse(autostart_for(runtime_profile()).status().as_dict())

        return await run_in_threadpool(_sync)

    @app.put("/v1/installation/autostart", dependencies=[capability("ui_updater")])
    async def set_autostart(payload: AutostartRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = principal_for(request, mutable=True)
            services.security.authorize(principal, action="installation.configure", resource_id=None, purpose="installation.autostart")
            _idempotency(request)
            try:
                status = autostart_for(runtime_profile()).set(payload.enabled)
            except RuntimeError:
                return _error(409, "CONFLICT", "autostart_unavailable", retryable=False)
            except OSError:
                return _error(500, "INTERNAL", "autostart_failed", retryable=True)
            return JSONResponse(status.as_dict())

        return await run_in_threadpool(_sync)

    @app.get("/v1/settings/vision-model")
    def get_vision_model_setting(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.authorize(principal, action="settings.vision_model.read", resource_id=None, purpose="settings.vision_model.read")
        selection = _require_port(services.vision_model_settings).get(principal.user_id)
        if selection is None:
            return JSONResponse({"provider": None, "model_id": None, "mode": "automatic"})
        return JSONResponse({"provider": selection.provider, "model_id": selection.model_id, "mode": "manual"})

    @app.put("/v1/settings/vision-model")
    def set_vision_model_setting(payload: VisionModelRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="settings.vision_model.configure", resource_id=None, purpose="settings.vision_model.configure")
        if (payload.provider is None) != (payload.model_id is None):
            raise ApplicationValidationError("provider and model_id must both be present or both be absent")
        store = _require_port(services.vision_model_settings)
        if payload.provider is None:
            store.clear(principal.user_id)
            return JSONResponse({"provider": None, "model_id": None, "mode": "automatic"})
        store.set(principal.user_id, payload.provider, payload.model_id)
        return JSONResponse({"provider": payload.provider, "model_id": payload.model_id, "mode": "manual"})

    @app.get("/v1/settings/media-models")
    def get_media_model_settings(request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.authorize(principal, action="settings.vision_model.read", resource_id=None, purpose="settings.vision_model.read")
        store = services.media_model_settings or services.vision_model_settings
        if store is None:
            raise ApplicationNotFoundError("media_model_settings is not available")
        selections = store.get_all(principal.user_id) if hasattr(store, "get_all") else {}
        response_body: dict[str, dict[str, str | None]] = {}
        modalities: tuple[str, ...] = (
            ("image", "audio", "video", "stt")
            if ("stt" in selections or request.query_params.get("include_stt"))
            else ("image", "audio", "video")
        )
        for mod in modalities:
            sel = selections.get(mod)
            if sel is None:
                response_body[mod] = {"provider": None, "model_id": None, "mode": "automatic"}
            else:
                response_body[mod] = {"provider": sel.provider, "model_id": sel.model_id, "mode": "manual"}
        return JSONResponse(response_body)

    @app.put("/v1/settings/media-models/{modality}")
    def set_media_model_setting(modality: str, payload: VisionModelRequest, request: Request) -> JSONResponse:
        principal = principal_for(request, mutable=True)
        services.security.authorize(principal, action="settings.vision_model.configure", resource_id=None, purpose="settings.vision_model.configure")
        norm_modality = str(modality or "").strip().lower()
        if norm_modality not in {"image", "audio", "video", "stt"}:
            raise ApplicationValidationError("modality must be image, audio, video, or stt")
        if (payload.provider is None) != (payload.model_id is None):
            raise ApplicationValidationError("provider and model_id must both be present or both be absent")
        store = _require_port(services.media_model_settings)
        if payload.provider is None:
            store.clear(principal.user_id, norm_modality)
            return JSONResponse({"modality": norm_modality, "provider": None, "model_id": None, "mode": "automatic"})
        raw_provider = str(payload.provider or "").strip().lower()
        voice_providers = {"local_sidecar", "elevenlabs", "cartesia", "deepgram", "groq"}
        if norm_modality in {"audio", "stt"} and raw_provider in voice_providers:
            provider_name = raw_provider
        else:
            try:
                provider_name = _provider_name(payload.provider)
            except ValueError as exc:
                raise ApplicationValidationError("unsupported provider") from exc
        clean_model_id = str(payload.model_id or "").strip()
        if not clean_model_id:
            raise ApplicationValidationError("model_id cannot be blank")
        store.set(principal.user_id, norm_modality, provider_name, clean_model_id)
        return JSONResponse({
            "modality": norm_modality,
            "provider": provider_name,
            "model_id": clean_model_id,
            "mode": "manual",
        })

    @app.post("/v1/providers/{provider}/models:refresh")
    async def refresh_provider_models(provider: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            provider_name = _provider_name(provider)
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.catalog.refresh", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.catalog.refresh", resource_id=provider_name, purpose="provider.catalog.refresh")
            _idempotency(request)
            result = _require_port(services.provider_catalog).refresh(ProviderCatalogContext(principal.user_id, "provider.catalog.refresh"), provider_name)
            return JSONResponse(_catalog_refresh_public(result))

        return await run_in_threadpool(_sync)

    @app.get("/v1/providers/{provider}/models")
    async def list_provider_models(provider: str, request: Request, favorites_only: bool = False) -> JSONResponse:
        def _sync() -> JSONResponse:
            provider_name = _provider_name(provider)
            principal = principal_for(request)
            services.security.check_rate_limit(principal, action="provider.custom.catalog" if is_custom_provider(provider_name) else "provider.catalog.list", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.catalog.list", resource_id=provider_name, purpose="provider.catalog.list")
            items = _require_port(services.provider_catalog).list(ProviderCatalogContext(principal.user_id, "provider.catalog.list"), provider_name, favorites_only)
            public_items = [_catalog_model_public(item) for item in items]
            refreshed_at = public_items[0]["refreshed_at"] if public_items else None
            return JSONResponse({"items": public_items, "refreshed_at": refreshed_at})

        return await run_in_threadpool(_sync)

    @app.post("/v1/providers/{provider}/models", status_code=201)
    async def add_provider_custom_model(provider: str, payload: ProviderCustomModelRequest, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            provider_name = _provider_name(provider)
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.catalog.custom.add", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.catalog.custom.add", resource_id=provider_name, purpose="provider.catalog.custom.add")
            _idempotency(request)
            catalog = _require_port(services.provider_catalog)
            ctx = ProviderCatalogContext(principal.user_id, "provider.catalog.custom.add")
            if payload.output_modalities is not None:
                try:
                    result = catalog.add_custom(ctx, provider_name, payload.model_id, payload.display_name, payload.output_modalities)
                except TypeError:
                    result = catalog.add_custom(ctx, provider_name, payload.model_id, payload.display_name)
            else:
                result = catalog.add_custom(ctx, provider_name, payload.model_id, payload.display_name)
            return JSONResponse(_catalog_model_public(result), status_code=201)

        return await run_in_threadpool(_sync)

    @app.delete("/v1/providers/{provider}/custom-models/{model_id:path}", status_code=204)
    async def remove_provider_custom_model(provider: str, model_id: str, request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            provider_name = _provider_name(provider)
            principal = principal_for(request, mutable=True)
            services.security.check_rate_limit(principal, action="provider.catalog.custom.remove", origin=request.headers.get("origin"))
            services.security.authorize(principal, action="provider.catalog.custom.remove", resource_id=provider_name, purpose="provider.catalog.custom.remove")
            _idempotency(request)
            _require_port(services.provider_catalog).remove_custom(
                ProviderCatalogContext(principal.user_id, "provider.catalog.custom.remove"), provider_name, model_id,
            )
            return JSONResponse(status_code=204, content=None)

        return await run_in_threadpool(_sync)

    @app.put("/v1/providers/{provider}/favorites/{model_id:path}")
    async def favorite_provider_model(provider: str, model_id: str, request: Request) -> JSONResponse:
        return await run_in_threadpool(_set_provider_favorite, provider, model_id, True, request)

    @app.delete("/v1/providers/{provider}/favorites/{model_id:path}")
    async def unfavorite_provider_model(provider: str, model_id: str, request: Request) -> JSONResponse:
        return await run_in_threadpool(_set_provider_favorite, provider, model_id, False, request)

    def _set_provider_favorite(provider: str, model_id: str, favorite: bool, request: Request) -> JSONResponse:
        provider_name = _provider_name(provider)
        principal = principal_for(request, mutable=True)
        services.security.check_rate_limit(principal, action="provider.catalog.favorite", origin=request.headers.get("origin"))
        services.security.authorize(principal, action="provider.catalog.favorite", resource_id=provider_name, purpose="provider.catalog.favorite")
        _idempotency(request)
        result = _require_port(services.provider_catalog).favorite(
            ProviderCatalogContext(principal.user_id, "provider.catalog.favorite"), provider_name, model_id, favorite,
        )
        return JSONResponse(_catalog_model_public(result))

    @app.post("/v1/events/streams", status_code=201)
    def open_event_stream(payload: OpenStreamRequest, request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="events.open", origin=request.headers.get("origin"))
        for execution_id in payload.execution_ids:
            services.security.authorize(principal, action="execution.observe", resource_id=execution_id, purpose=payload.purpose)
        binding, cursor = services.events.open(principal, payload.execution_ids, services.security.revocation_epoch(principal))
        return JSONResponse({"stream_id": binding.stream_id, "cursor": cursor, "stream_binding_digest": binding.digest, "revocation_epoch": binding.epoch}, status_code=201)

    @app.post("/v1/events/streams/{stream_id}/read")
    def read_event_stream(stream_id: str, payload: ReadStreamRequest, request: Request) -> JSONResponse:
        principal = principal_for(request)
        services.security.check_rate_limit(principal, action="events.read", origin=request.headers.get("origin"))
        events, cursor = services.events.read(principal, stream_id, payload.cursor, services.security.revocation_epoch(principal), payload.maximum_events)
        return JSONResponse({"events": [_event_json(event) for event in events], "cursor": cursor})

    def _authenticate_sse_request(request: Request, *, ticket: str | None, expected_purpose: str) -> AuthenticatedPrincipal:
        clean_ticket = (ticket or "").strip()
        if clean_ticket:
            auth_ticket = getattr(services.security, "authenticate_stream_ticket", None)
            if not callable(auth_ticket):
                raise AuthenticationError("stream ticket authentication unavailable")
            return auth_ticket(clean_ticket, expected_purpose=expected_purpose)
        return principal_for(request)

    @app.get("/v1/events/streams/{stream_id}")
    async def sse(
        stream_id: str,
        request: Request,
        cursor: str | None = None,
        heartbeat_seconds: float = 15.0,
        max_ticks: int | None = None,
        ticket: str | None = None,
    ) -> StreamingResponse:
        from agentos.events.signal_bus import get_activity_signal_bus

        explicit_cursor = cursor.strip() if cursor is not None and cursor.strip() != "" else None
        last_event_id = (request.headers.get("last-event-id") or "").strip() or None
        hb_timeout = max(0.05, min(float(heartbeat_seconds), 60.0))

        def _prepare() -> tuple[AuthenticatedPrincipal, list[Any], str, int]:
            principal = _authenticate_sse_request(request, ticket=ticket, expected_purpose="sse.stream")
            services.security.authorize(principal, action="events.read", resource_id=stream_id, purpose="events.stream")
            epoch = services.security.revocation_epoch(principal)
            if explicit_cursor is not None:
                resolved_cursor = explicit_cursor
            else:
                resolver = getattr(services.events, "resolve_sse_cursor", None)
                if callable(resolver):
                    resolved_cursor = resolver(principal, stream_id, last_event_id, epoch)
                else:
                    resolved_cursor = last_event_id or "0"
            bus_gen = get_activity_signal_bus().generation(f"user:{principal.user_id}")
            events, next_cursor = services.events.read(principal, stream_id, resolved_cursor, epoch)
            return principal, list(events), next_cursor, bus_gen

        principal, initial_events, initial_cursor, initial_gen = await run_in_threadpool(_prepare)

        def _delivery_permitted() -> bool:
            active_fn = getattr(services.security, "is_credential_active", None)
            if callable(active_fn) and not bool(active_fn(principal)):
                return False
            return bool(
                services.events.delivery_permitted(
                    principal, stream_id, services.security.revocation_epoch(principal)
                )
            )

        async def body() -> Any:
            bus = get_activity_signal_bus()
            user_key = f"user:{principal.user_id}"
            current_cursor = initial_cursor
            batch = initial_events
            last_gen = initial_gen
            ticks = 0
            while True:
                for event in batch:
                    permitted = await run_in_threadpool(_delivery_permitted)
                    if not permitted:
                        return
                    yield f"id: {event.event_id}\nevent: {event.event_type}\ndata: {json_dumps(_event_json(event))}\n\n"
                if ticks > 0:
                    permitted = await run_in_threadpool(_delivery_permitted)
                    if not permitted:
                        return
                yield f"event: heartbeat\ndata: {json_dumps({'cursor': current_cursor})}\n\n"
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    return
                if await request.is_disconnected():
                    return
                await bus.wait(user_key, timeout=hb_timeout, since_generation=last_gen)
                if await request.is_disconnected():
                    return
                permitted = await run_in_threadpool(_delivery_permitted)
                if not permitted:
                    return
                last_gen = bus.generation(user_key)
                try:
                    next_events, current_cursor = await run_in_threadpool(
                        lambda c=current_cursor: services.events.read(
                            principal, stream_id, c, services.security.revocation_epoch(principal)
                        )
                    )
                except Exception:
                    return
                batch = list(next_events)

        return StreamingResponse(
            body(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/v1/events/global")
    async def global_events_sse(
        request: Request,
        last_activity_id: int | None = None,
        last_lint_report_id: int | None = None,
        last_pulse_event_id: int | None = None,
        last_theme_revision: int | None = None,
        heartbeat_seconds: float = 15.0,
        max_ticks: int | None = None,
        ticket: str | None = None,
    ) -> StreamingResponse:
        from agentos.api.global_events import initial_global_cursors, poll_global_events_batch
        from agentos.events.signal_bus import get_activity_signal_bus

        def _parse_global_last_event_id(
            raw: str,
            explicit_act: int | None,
            explicit_lint: int | None,
            explicit_pulse: int | None,
            explicit_theme: int | None,
        ) -> tuple[int | None, int | None, int | None, int | None]:
            act_id = explicit_act
            lint_id = explicit_lint
            pulse_id = explicit_pulse
            theme_rev = explicit_theme
            clean = raw.strip()
            if clean.startswith("act:") and act_id is None:
                try:
                    act_id = max(0, int(clean[4:]))
                except ValueError:
                    pass
            elif clean.startswith("lint:") and lint_id is None:
                try:
                    lint_id = max(0, int(clean[5:]))
                except ValueError:
                    pass
            elif clean.startswith("pulse:") and pulse_id is None:
                try:
                    pulse_id = max(0, int(clean[6:]))
                except ValueError:
                    pass
            elif clean.startswith("theme:") and theme_rev is None:
                try:
                    theme_rev = max(0, int(clean[6:]))
                except ValueError:
                    pass
            return act_id, lint_id, pulse_id, theme_rev

        eff_act_id, eff_lint_id, eff_pulse_id, eff_theme_rev = _parse_global_last_event_id(
            request.headers.get("last-event-id") or "",
            last_activity_id,
            last_lint_report_id,
            last_pulse_event_id,
            last_theme_revision,
        )

        def _prepare_global() -> tuple[AuthenticatedPrincipal, int]:
            p = _authenticate_sse_request(request, ticket=ticket, expected_purpose="sse.global")
            services.security.authorize(p, action="events.read", resource_id=None, purpose="events.global")
            epoch_fn = getattr(services.security, "revocation_epoch", None)
            epoch = int(epoch_fn(p)) if callable(epoch_fn) else 0
            return p, epoch

        principal, initial_epoch = await run_in_threadpool(_prepare_global)
        hb_timeout = max(0.05, min(float(heartbeat_seconds), 60.0))
        engine = (
            getattr(services, "engine", None)
            or getattr(getattr(services, "pulse_store", None), "_engine", None)
            or getattr(getattr(services, "conversation_application", None), "_engine", None)
            or getattr(getattr(getattr(services, "conversation_application", None), "store", None), "_engine", None)
            or getattr(getattr(services, "events", None), "_engine", None)
            or getattr(getattr(services, "conversations", None), "_engine", None)
        )

        if engine is not None:
            cursors = await run_in_threadpool(
                lambda: initial_global_cursors(
                    engine,
                    principal.user_id,
                    last_activity_id=eff_act_id,
                    last_lint_report_id=eff_lint_id,
                    last_pulse_event_id=eff_pulse_id,
                    last_theme_revision=eff_theme_rev,
                )
            )
        else:
            cursors = None

        def _still_authorized() -> bool:
            epoch_fn = getattr(services.security, "revocation_epoch", None)
            if callable(epoch_fn):
                try:
                    if int(epoch_fn(principal)) != initial_epoch:
                        return False
                except Exception:
                    return False
            if principal.credential_kind == "stream_ticket":
                try:
                    active_fn = getattr(services.security, "is_credential_active", None)
                    if callable(active_fn) and not bool(active_fn(principal)):
                        return False
                    services.security.authorize(
                        principal,
                        action="events.read",
                        resource_id=None,
                        purpose="events.global",
                    )
                    return True
                except Exception:
                    return False
            try:
                refreshed = principal_for(request)
                if refreshed.user_id != principal.user_id:
                    return False
                services.security.authorize(refreshed, action="events.read", resource_id=None, purpose="events.global")
                return True
            except Exception:
                return False

        async def body() -> Any:
            bus = get_activity_signal_bus()
            user_key = f"user:{principal.user_id}"
            ticks = 0
            while True:
                if ticks > 0:
                    ok = await run_in_threadpool(_still_authorized)
                    if not ok:
                        return
                poll_gen = bus.generation(user_key)
                if engine is not None and cursors is not None:
                    events = await run_in_threadpool(
                        lambda: poll_global_events_batch(engine, principal.user_id, cursors)
                    )
                    if events:
                        ok = await run_in_threadpool(_still_authorized)
                        if not ok:
                            return
                        for item in events:
                            yield f"id: {item['id']}\nevent: {item['event']}\ndata: {json_dumps(item['data'])}\n\n"
                hb_payload = {
                    "last_activity_id": cursors.last_activity_id if cursors is not None else 0,
                    "last_lint_report_id": cursors.last_lint_report_id if cursors is not None else 0,
                    "last_pulse_event_id": cursors.last_pulse_event_id if cursors is not None else 0,
                    "last_theme_revision": cursors.last_theme_revision if cursors is not None else 0,
                }
                yield f"event: heartbeat\ndata: {json_dumps(hb_payload)}\n\n"
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    return
                if await request.is_disconnected():
                    return
                await bus.wait(user_key, timeout=hb_timeout, since_generation=poll_gen)
                if await request.is_disconnected():
                    return

        return StreamingResponse(
            body(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    from .auth_routes import register_auth_routes
    register_auth_routes(app, services, principal_for)
    from .device_routes import register_device_routes
    register_device_routes(app, services, principal_for)
    from .invite_routes import register_invite_routes
    register_invite_routes(app, services, principal_for)
    from .shared_pool_routes import register_shared_pool_routes
    register_shared_pool_routes(app, services, principal_for)
    from .files_routes import register_files_routes
    register_files_routes(app, services, principal_for)
    # W7: settings the interface edits (host files: local profile only).
    def conversation_root(conversation_id: str, principal: AuthenticatedPrincipal) -> Path:
        workspace = conversation_workspace(conversation_id, principal)
        return Path(getattr(workspace, "root", workspace))

    def conversation_workspace_display(conversation_id: str, principal: AuthenticatedPrincipal) -> str | None:
        if not services.capabilities.host_folders:
            return None
        conv = conversation_record(conversation_id, principal)
        state = workspace_state(conv, principal)
        if state.get("kind") != "local":
            return None
        shown = state.get("path")
        return str(shown) if isinstance(shown, str) and shown.strip() else None

    register_settings_routes(app, services, principal_for, conversation_root)
    from .activity_routes import register_activity_routes
    register_activity_routes(app, services, principal_for)
    from .orchestration_settings_routes import register_orchestration_settings_routes
    register_orchestration_settings_routes(app, services, principal_for, conversation_root)
    from .verifier_metrics_routes import register_verifier_metrics_routes
    register_verifier_metrics_routes(app, services, principal_for)
    register_conversation_routes(
        app,
        services,
        principal_for,
        conversation_root,
        conversation_workspace_display=conversation_workspace_display,
    )
    register_preview_proxy_routes(app, services, principal_for)
    from .pulse_routes import register_pulse_routes
    register_pulse_routes(app, services, principal_for)
    from .pulse_library_routes import register_pulse_library_routes
    register_pulse_library_routes(app, services, principal_for)
    from .friend_routes import register_friend_routes
    register_friend_routes(app, services, principal_for)
    from .friend_delivery_routes import register_friend_delivery_routes
    register_friend_delivery_routes(app, services, principal_for)
    from .discord_routes import register_discord_routes
    register_discord_routes(app, services, principal_for)
    from .mobile_push_routes import register_mobile_push_routes
    register_mobile_push_routes(
        app,
        services,
        principal_for,
        authenticate_sse_request=_authenticate_sse_request,
    )
    from .custom_agent_routes import register_custom_agent_routes
    register_custom_agent_routes(app, services, principal_for)
    from .scene_character_routes import register_scene_character_routes
    register_scene_character_routes(app, services, principal_for)
    from .theme_routes import register_theme_routes
    register_theme_routes(app, services, principal_for)
    from .quota_routes import register_quota_routes
    register_quota_routes(app, services, principal_for)
    from .cli_accounts_routes import register_cli_accounts_routes
    register_cli_accounts_routes(app, services, principal_for)
    from .context_window_routes import register_context_window_routes
    register_context_window_routes(app, services, principal_for)
    from .memory_lint_routes import register_memory_lint_routes
    register_memory_lint_routes(app, services, principal_for)
    from .memory_consolidation_routes import register_memory_consolidation_routes
    register_memory_consolidation_routes(app, services, principal_for)

    from .onboarding_routes import register_onboarding_routes
    register_onboarding_routes(app, services, principal_for)
    from .cli_setup_routes import register_cli_setup_routes
    register_cli_setup_routes(app, services, principal_for)
    from .web_browser_routes import register_web_browser_routes
    register_web_browser_routes(app, services, principal_for, _error)
    from .browser_control_routes import register_browser_control_routes
    register_browser_control_routes(app, services, principal_for, principal_for_websocket)
    if getattr(services, "remote_access", None) is not None and callable(getattr(services.remote_access, "bind_app", None)):
        services.remote_access.bind_app(app)
    from .remote_access_routes import register_remote_access_routes
    register_remote_access_routes(app, services, principal_for, _is_remote_boundary)
    from .orin_pc_routes import register_orin_pc_routes
    register_orin_pc_routes(app, services, principal_for, principal_for_websocket, _is_remote_boundary)
    from .orin_pc_conversation_routes import register_orin_pc_conversation_routes
    register_orin_pc_conversation_routes(app, services, principal_for, _is_remote_boundary)
    from .installation_update_routes import register_installation_update_routes
    register_installation_update_routes(
        app,
        services,
        principal_for,
        require_ui_updater=lambda: services.capabilities.require("ui_updater"),
        idempotency=_idempotency,
        runtime_profile_fn=lambda: runtime_profile(),
        error_response=_error,
    )

    @app.post("/v1/installation/diagnostics")
    async def export_installation_diagnostics(request: Request):
        from datetime import UTC, datetime
        import shutil
        import tempfile
        from starlette.background import BackgroundTask
        from starlette.responses import FileResponse
        from agentos.installation import orin_paths, runtime_profile
        from agentos.launcher.diagnostics import collect_diagnostics, export_diagnostics_zip

        def _sync():
            services.capabilities.require("host_folders")
            principal = principal_for(request, mutable=False)
            services.security.authorize(
                principal,
                action="installation.inspect",
                resource_id=None,
                purpose="installation.diagnostics",
            )
            accept = str(request.headers.get("accept") or "").lower()
            paths = orin_paths()
            profile = runtime_profile()
            if "application/json" in accept and "application/zip" not in accept and "*/*" not in accept:
                bundle = collect_diagnostics(paths, profile)
                return JSONResponse(bundle["summary"])
            temp_dir = Path(tempfile.mkdtemp(prefix="orin-diag-"))
            ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            zip_path = temp_dir / f"orin-diagnostics-{ts}.zip"
            try:
                export_diagnostics_zip(zip_path, paths, profile)
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
            return FileResponse(
                zip_path,
                media_type="application/zip",
                filename=zip_path.name,
                background=BackgroundTask(shutil.rmtree, temp_dir, ignore_errors=True),
            )

        return await run_in_threadpool(_sync)
    from .memory_review_routes import register_memory_review_routes
    register_memory_review_routes(app, services, principal_for)
    from .agent_message_routes import register_agent_message_routes
    register_agent_message_routes(app, services, principal_for, require_port, _jsonable)
    from .agent_worktree_routes import register_agent_worktree_routes
    register_agent_worktree_routes(app, services, principal_for, conversation_root)
    from .agent_run_routes import register_agent_run_routes
    register_agent_run_routes(app, services, principal_for, require_port, _jsonable)
    from .pipeline_routes import register_pipeline_routes
    register_pipeline_routes(app, services, principal_for, conversation_root)
    from agentos.live_voice.session import register_live_voice_routes
    register_live_voice_routes(app, services, principal_for, principal_for_websocket=principal_for_websocket)

    @app.on_event("startup")
    async def _start_quota_poller() -> None:
        poller = getattr(services, "quota_poller", None)
        if poller is not None and hasattr(poller, "start"):
            try:
                poller.start()
            except Exception:
                return

    @app.on_event("shutdown")
    async def _stop_quota_poller() -> None:
        poller = getattr(services, "quota_poller", None)
        if poller is not None and hasattr(poller, "stop"):
            try:
                poller.stop()
            except Exception:
                return

    @app.on_event("startup")
    async def _start_discord_bridge() -> None:
        bridge = getattr(services, "discord_bridge", None)
        if bridge is None or bridge.__class__.__name__.startswith("_Unavailable"):
            return
        try:
            await bridge.start()
        except Exception:
            return

    @app.on_event("shutdown")
    async def _stop_discord_bridge() -> None:
        bridge = getattr(services, "discord_bridge", None)
        if bridge is None or bridge.__class__.__name__.startswith("_Unavailable"):
            return
        try:
            await bridge.stop()
        except Exception:
            return

    @app.on_event("shutdown")
    async def _stop_orin_pc() -> None:
        manager = getattr(services, "orin_pc", None)
        if manager is None or not callable(getattr(manager, "shutdown", None)):
            return
        try:
            await run_in_threadpool(manager.shutdown)
        except Exception:
            return

    return app


def _register_resource_routes(app: FastAPI, resource: str, services: ApiServices, principal_for: Any) -> None:
    @app.get(f"/v1/{resource}/{{resource_id}}", name=f"get_{resource}")
    def get_resource(resource_id: str, request: Request) -> JSONResponse:
        return _get_resource(resource, resource_id, request, services, principal_for)

    @app.get(f"/v1/{resource}", name=f"list_{resource}")
    def list_resource(request: Request) -> JSONResponse:
        return _list_resource(resource, request, services, principal_for)


def _get_resource(resource: str, resource_id: str, request: Request, services: ApiServices, principal_for: Any) -> JSONResponse:
    principal = principal_for(request)
    services.security.check_rate_limit(principal, action=f"{resource}.get", origin=request.headers.get("origin"))
    services.security.authorize(principal, action=f"{resource}.get", resource_id=resource_id, purpose=f"{resource}.read")
    port = services.execution_query if resource == "executions" else services.resource_services.get(resource)
    result = _require_port(port).get({"resource_id": resource_id, "user_id": principal.user_id, "purpose": f"{resource}.read"})
    return JSONResponse(_jsonable(result))


def _list_resource(resource: str, request: Request, services: ApiServices, principal_for: Any) -> JSONResponse:
    principal = principal_for(request)
    services.security.check_rate_limit(principal, action=f"{resource}.list", origin=request.headers.get("origin"))
    services.security.authorize(principal, action=f"{resource}.list", resource_id=None, purpose=f"{resource}.read")
    port = services.execution_query if resource == "executions" else services.resource_services.get(resource)
    result = _require_port(port).list({"user_id": principal.user_id, "purpose": f"{resource}.read", "cursor": request.query_params.get("cursor")})
    return JSONResponse(_jsonable(result))


def _require_port(port: object | None) -> Any:
    if port is None:
        raise RuntimeError("application service is unavailable")
    return port


def _idempotency(request: Request) -> str:
    value = request.headers.get("idempotency-key")
    if not value or len(value) > 255:
        raise AuthorizationError("idempotency key is required")
    return value


_OAUTH_PAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def _oauth_redirect_uri(request: Request, *, public_origin: str | None = None) -> str:
    """The callback on the loopback API or configured HTTPS public origin (ORIN_PUBLIC_URL in server mode)."""
    origin = str(public_origin or "").strip().rstrip("/")
    if origin:
        if not origin.lower().startswith("https://"):
            raise McpServiceError("ORIN_PUBLIC_URL must use https:// for OAuth callbacks")
        return f"{origin}/v1/mcp/oauth/callback"
    base = request.base_url
    if base.scheme != "http" or (base.hostname or "").lower() not in {"127.0.0.1", "localhost"} or base.port is None:
        raise McpServiceError("OAuth sign-in needs the Orin API on a loopback address")
    return f"http://{base.hostname}:{base.port}/v1/mcp/oauth/callback"


def _oauth_page(title: str, message: str, *, status_code: int = 200) -> HTMLResponse:
    body = (
        '<!doctype html><html lang="pt-BR"><head><meta charset="utf-8"><title>{title} · Orin</title>'
        "<style>body{{font-family:system-ui,sans-serif;max-width:32rem;margin:15vh auto;padding:0 1rem;"
        "color:#1f2328;background:#fff}}@media (prefers-color-scheme:dark){{body{{background:#0d1117;color:#e6edf3}}}}"
        "</style></head><body><h1>{title}</h1><p>{message}</p></body></html>"
    ).format(title=html.escape(title), message=html.escape(message))
    return HTMLResponse(body, status_code=status_code, headers=_OAUTH_PAGE_HEADERS)


def _is_loopback_client(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _inspect_codex_cli_status(*, include_email: bool = False) -> dict[str, object]:
    from agentos.providers.cli_setup import extract_codex_email_safe
    from agentos.providers.codex_cli import catalog as codex_catalog, command as codex_command

    binary = codex_command.resolve_codex_binary()
    installed = binary is not None
    ver_tuple = codex_command.codex_version(binary) if binary is not None else None
    version_str = ".".join(str(part) for part in ver_tuple) if ver_tuple is not None else None
    supported = codex_command.is_codex_version_supported(ver_tuple)
    codex_home = Path(codex_catalog.resolve_codex_home())
    auth_path = codex_home / "auth.json"
    try:
        is_junc_home = bool(getattr(codex_home, "is_junction", lambda: False)())
        is_junc_auth = bool(getattr(auth_path, "is_junction", lambda: False)())
        authenticated = bool(
            not codex_home.is_symlink()
            and not is_junc_home
            and not auth_path.is_symlink()
            and not is_junc_auth
            and auth_path.is_file()
        )
    except OSError:
        authenticated = False
    result: dict[str, object] = {
        "installed": installed,
        "version": version_str,
        "supported": supported,
        "authenticated": authenticated,
        "login_command": "codex login",
    }
    if include_email:
        result["email"] = extract_codex_email_safe(auth_path) if authenticated else None
    return result


# The provider status routes spawn the CLI (``agy --version``, ``claude auth status``): 200-400 ms of
# process start-up on Windows, paid on every settings/onboarding render. A version only changes with the
# binary, so it is cached by (path, mtime, size). A *positive* auth check is reused for a short window;
# a negative one is never cached, so the UI sees a fresh ``claude auth login`` immediately.
_CLI_STATUS_AUTH_TTL_SECONDS = 15.0
_cli_status_lock = threading.Lock()
_cli_version_cache: dict[tuple[str, str, int, int], tuple[int, int, int] | None] = {}
_cli_auth_ok_until: dict[tuple[str, int, int], float] = {}
_cli_auth_email: dict[tuple[str, int, int], str | None] = {}


def _cli_binary_identity(binary: str) -> tuple[str, int, int] | None:
    try:
        stat = os.stat(binary)
    except OSError:
        return None
    return (str(binary), int(stat.st_mtime_ns), int(stat.st_size))


def _cached_cli_version(kind: str, binary: str, probe) -> tuple[int, int, int] | None:
    identity = _cli_binary_identity(binary)
    if identity is None:
        return probe(binary)
    key = (kind, *identity)
    with _cli_status_lock:
        if key in _cli_version_cache:
            return _cli_version_cache[key]
    version = probe(binary)
    if version is not None:
        with _cli_status_lock:
            _cli_version_cache[key] = version
    return version


def _reset_cli_status_cache() -> None:
    with _cli_status_lock:
        _cli_version_cache.clear()
        _cli_auth_ok_until.clear()
        _cli_auth_email.clear()


def _inspect_antigravity_cli_status(*, include_email: bool = False) -> dict[str, object]:
    from agentos.cli_accounts.auth_and_probe import parse_signed_in_email
    from agentos.providers.antigravity_cli import command as antigravity_command

    binary = antigravity_command.resolve_antigravity_binary()
    installed = binary is not None
    ver_tuple = (
        _cached_cli_version("antigravity", binary, antigravity_command.antigravity_version)
        if binary is not None
        else None
    )
    version_str = ".".join(str(part) for part in ver_tuple) if ver_tuple is not None else None
    supported = antigravity_command.is_antigravity_version_supported(ver_tuple)

    email: str | None = None
    is_real_binary = False
    if binary is not None and not str(binary).lower().endswith(".py"):
        try:
            is_real_binary = Path(binary).is_file()
        except OSError:
            is_real_binary = False

    if is_real_binary and binary is not None:
        try:
            agy_env = antigravity_command.build_isolated_antigravity_env(os.environ)
            authenticated, detail = antigravity_command.check_antigravity_login_status(
                binary,
                agy_env,
                timeout=5.0,
            )
            if authenticated:
                email = parse_signed_in_email(detail)
        except Exception:
            authenticated = False
            email = None
    else:
        home_path = Path(antigravity_command.resolve_antigravity_home())
        state_path = home_path / "jetski_state.pbtxt"
        try:
            is_junc_home = bool(getattr(home_path, "is_junction", lambda: False)())
            is_junc_state = bool(getattr(state_path, "is_junction", lambda: False)())
            authenticated = bool(
                not home_path.is_symlink()
                and not is_junc_home
                and not state_path.is_symlink()
                and not is_junc_state
                and state_path.is_file()
            )
        except OSError:
            authenticated = False

    result: dict[str, object] = {
        "installed": installed,
        "version": version_str,
        "supported": supported,
        "authenticated": authenticated,
        "login_command": "agy",
    }
    if include_email or email is not None:
        result["email"] = email
    return result


def _inspect_claude_cli_status(*, include_email: bool = False) -> dict[str, object]:
    from agentos.providers.claude_cli import command as claude_command
    from agentos.providers.cli_setup import extract_claude_email_safe

    binary = claude_command.resolve_claude_binary()
    installed = binary is not None
    ver_tuple = claude_command.claude_cli_version(binary) if binary is not None else None
    version_str = ".".join(str(part) for part in ver_tuple) if ver_tuple is not None else None
    supported = claude_command.is_version_validated(ver_tuple)
    authenticated = False
    email: str | None = None
    if binary is not None:
        identity = _cli_binary_identity(binary)
        now = monotonic()
        with _cli_status_lock:
            authenticated = identity is not None and _cli_auth_ok_until.get(identity, 0.0) > now
            if authenticated and identity is not None:
                email = _cli_auth_email.get(identity)
        if not authenticated:
            try:
                status_payload = claude_command.check_claude_cli_status(binary=binary)
                authenticated = True
                email = extract_claude_email_safe(status_payload)
            except Exception:
                authenticated = False
                email = None
            with _cli_status_lock:
                if identity is not None and authenticated:
                    _cli_auth_ok_until[identity] = now + _CLI_STATUS_AUTH_TTL_SECONDS
                    _cli_auth_email[identity] = email
                elif identity is not None:
                    _cli_auth_ok_until.pop(identity, None)
                    _cli_auth_email.pop(identity, None)
    result: dict[str, object] = {
        "installed": installed,
        "version": version_str,
        "supported": supported,
        "authenticated": authenticated,
        "login_command": "claude auth login",
        "update_command": "claude update",
        "validated_range": claude_command.validated_range_label(),
    }
    if include_email or email is not None:
        result["email"] = email
    return result


def _provider_name(value: str, *, allow_auto: bool = False) -> str:
    normalized = value.strip().lower()
    allowed = {
        "openai",
        "anthropic",
        "openrouter",
        "opencode",
        "omniroute",
        "ollama",
        "nvidia",
        "openai-codex",
        "google-antigravity",
    }
    if allow_auto:
        allowed.add("auto")
    if normalized not in allowed and not is_custom_provider(normalized):
        raise ApplicationValidationError("unsupported provider")
    return normalized


def _catalog_model_id(item: object) -> object:
    if isinstance(item, Mapping):
        return item.get("model_id")
    return getattr(item, "model_id", None)


def _provider_public(value: object) -> dict[str, object]:
    data = _jsonable(value)
    if not isinstance(data, dict):
        raise ValueError("provider configuration response is invalid")
    public: dict[str, object] = {}
    for key, item in data.items():
        key_text = str(key)
        if any(term in key_text.lower() for term in ("api_key", "secret", "token", "password", "credential")):
            continue
        public[key_text] = item.isoformat() if isinstance(item, datetime) else item
    return public


def _provider_key_public(value: object) -> dict[str, object]:
    data = _jsonable(value)
    if not isinstance(data, dict) or not isinstance(data.get("id"), int):
        raise ValueError("provider key response is invalid")
    cooldown_until = data.get("cooldown_until")
    return {
        "id": data["id"],
        "label": data.get("label"),
        "position": data.get("position"),
        "status": data.get("status"),
        "cooldown_until": cooldown_until.isoformat() if isinstance(cooldown_until, datetime) else None,
    }


def _catalog_refresh_public(value: object) -> dict[str, object]:
    data = _jsonable(value)
    if not isinstance(data, dict) or not isinstance(data.get("count"), int):
        raise ValueError("provider catalog refresh response is invalid")
    refreshed_at = data.get("refreshed_at")
    return {"count": data["count"], "refreshed_at": refreshed_at.isoformat() if isinstance(refreshed_at, datetime) else None}


def _connection_test_public(value: object) -> dict[str, object]:
    data = _jsonable(value)
    if not isinstance(data, dict):
        raise ValueError("provider connection response is invalid")
    if isinstance(data.get("reachable"), bool):
        count = data.get("model_count")
        model_count = count if isinstance(count, int) and count >= 0 else 0
        return {
            "reachable": data["reachable"],
            "model_count": model_count,
            "authenticated": bool(data.get("authenticated", True)),
        }
    if data.get("connected") is not True:
        raise ValueError("provider connection response is invalid")
    count = data.get("models_available")
    return {
        "connected": True,
        "models_available": count if isinstance(count, int) and count >= 0 else None,
        "base_url": data.get("base_url") if isinstance(data.get("base_url"), str) else None,
    }


def _catalog_model_public(value: object) -> dict[str, object]:
    data = _jsonable(value)
    if not isinstance(data, dict):
        raise ValueError("provider catalog model response is invalid")
    pricing = data.get("pricing")
    public_pricing = None
    if isinstance(pricing, dict):
        public_pricing = {"input_per_million": pricing.get("input_per_million"), "output_per_million": pricing.get("output_per_million")}
    refreshed_at = data.get("refreshed_at")
    return {
        "provider": data.get("provider"), "model_id": data.get("model_id"), "display_name": data.get("display_name"),
        "context_window": data.get("context_window"), "capabilities": data.get("capabilities", []),
        "input_modalities": data.get("input_modalities", []), "output_modalities": data.get("output_modalities", []),
        "pricing": public_pricing, "is_favorite": bool(data.get("is_favorite")), "is_custom": bool(data.get("is_custom")),
        "refreshed_at": refreshed_at.isoformat() if isinstance(refreshed_at, datetime) else None,
        "route_kind": data.get("route_kind") if data.get("route_kind") in {"model", "auto"} else "model",
        "supported_efforts": list(data.get("supported_efforts") or []),
        "default_effort": data.get("default_effort"),
    }


def _receipt(result: object, fallback_execution_id: str) -> dict[str, object]:
    data = _jsonable(result)
    if not isinstance(data, dict):
        data = {"outcome": "accepted"}
    data.setdefault("execution_id", fallback_execution_id)
    data.setdefault("state_version", 1)
    return data


def _project_public(project: object) -> dict[str, object]:
    data = _jsonable(project)
    if not isinstance(data, dict):
        raise ValueError("project response is invalid")
    return {
        "project_id": data.get("project_id"), "name": data.get("name"), "description": data.get("description"),
        "workspace_id": data.get("workspace_id"),
        "created_at": data["created_at"].isoformat() if isinstance(data.get("created_at"), datetime) else None,
        "updated_at": data["updated_at"].isoformat() if isinstance(data.get("updated_at"), datetime) else None,
        "archived_at": data["archived_at"].isoformat() if isinstance(data.get("archived_at"), datetime) else None,
    }


def _project_sidebar_public(item: object) -> dict[str, object]:
    data = _jsonable(item)
    if not isinstance(data, dict):
        raise ValueError("project sidebar response is invalid")
    return {"project_id": data.get("project_id"), "name": data.get("name"), "description": data.get("description"), "chats": [
        {"conversation_id": chat.get("conversation_id"), "title": chat.get("title"), "state": chat.get("state"), "mode": chat.get("mode") if chat.get("mode") in {"chat", "code"} else "chat", "updated_at": chat["updated_at"].isoformat() if isinstance(chat.get("updated_at"), datetime) else None}
        for chat in data.get("chats", []) if isinstance(chat, dict)
    ]}


def _event_json(event: object) -> dict[str, object]:
    return {"event_id": event.event_id, "event_type": event.event_type, "execution_id": event.execution_id, "sequence": event.sequence, "occurred_at": event.occurred_at.isoformat(), "payload": event.payload}


def _jsonable(value: object) -> Any:
    if is_dataclass(value):
        return asdict(value)
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def json_dumps(value: object) -> str:
    return fast_json.dumps_str(value)


def _settled_permission_error_code(
    chat_store: object,
    conversation_id: str,
    turn_id: str,
    request_id: str,
) -> str | None:
    """Return a conflict code only if ``request_id`` belonged to ``(conversation_id, turn_id)`` and already settled."""
    engine = getattr(chat_store, "_engine", None)
    clean_req_id = str(request_id or "").strip()
    if engine is None or not clean_req_id:
        return None
    try:
        import json as _json
        from sqlalchemy import select as _select
        from agentos.persistence.postgres.schema import conversation_activity_events as _act_tbl

        with engine.connect() as conn:
            rows = conn.execute(
                _select(_act_tbl.c.event_type, _act_tbl.c.payload)
                .where(
                    _act_tbl.c.conversation_id == str(conversation_id),
                    _act_tbl.c.turn_id == str(turn_id),
                    _act_tbl.c.event_type.in_(
                        (
                            "tool.permission_resolved",
                            "code_mode.permission_resolved",
                            "code_mode.decision_required",
                            "tool.permission_required",
                            "tool.finished",
                        )
                    ),
                )
                .order_by(_act_tbl.c.id.desc())
                .limit(200)
            ).all()
    except Exception:
        return None

    saw_request = False
    for ev_type, raw_payload in rows:
        if isinstance(raw_payload, str):
            try:
                payload = _json.loads(raw_payload)
            except Exception:
                continue
        elif isinstance(raw_payload, Mapping):
            payload = raw_payload
        else:
            continue
        if not isinstance(payload, Mapping):
            continue
        nested = payload.get("permission_request")
        nested_req_id = str(nested.get("request_id") or "").strip() if isinstance(nested, Mapping) else ""
        row_req_id = str(
            payload.get("request_id")
            or payload.get("permission_request_id")
            or nested_req_id
            or ""
        ).strip()
        if row_req_id != clean_req_id:
            continue
        if ev_type in {"tool.permission_resolved", "code_mode.permission_resolved"}:
            channel = str(payload.get("channel") or "").strip().lower()
            status = str(payload.get("status") or "").strip().lower()
            if channel in {"timeout", "cancelled"} or status in {"timed_out", "cancelled"}:
                return "permission_request_expired"
            return "permission_request_already_resolved"
        saw_request = True
    return "permission_request_expired" if saw_request else None


def _error(status: int, category: str, code: str, *, retryable: bool, retry_after: int | None = None, details: object | None = None) -> JSONResponse:
    correlation_id = f"corr_{uuid4().hex}"
    content = {"error": {"code": code, "category": category, "message_key": code, "correlation_id": correlation_id, "retryable": retryable, "retry_after": retry_after}}
    if details is not None:
        content["error"]["details"] = details
    headers = {"Retry-After": str(retry_after)} if retry_after is not None else None
    return JSONResponse(content, status_code=status, headers=headers)
