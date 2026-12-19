"""Fail-closed local composition for the AgentOS HTTP boundary."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import logging
from pathlib import Path
import secrets
import os
import sys
import threading
import time
from typing import Callable
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import SecretStr, model_validator
from pydantic_settings import SettingsConfigDict

from sqlalchemy.engine import Engine

from agentos.accounts.devices import DeviceSessionStore
from agentos.accounts.invites import InviteStore
from agentos.accounts.login_guard import LoginGuard
from agentos.accounts.pats import PatManagementService
from agentos.accounts.services import AccountServices
from agentos.accounts.session_security import SessionSecurityService, derive_csrf_secret
from agentos.accounts.setup import SetupTokens
from agentos.accounts.store import UserStore
from agentos.accounts.stream_tickets import StreamTicketStore
from agentos.api.gateway import ApiServices, create_app
from agentos.api.security import AuthenticationError, LoopbackSecurityService
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.local_workspace.store import PostgresLocalWorkspaceStore
from agentos.scheduler.scheduled_chats import ScheduledChatService
from agentos.conversations.directories import ConversationDirectoryStore
from agentos.projects import PostgresProjectStore
from agentos.configuration import AgentOSSettings
from agentos.configuration.capabilities import InstanceCapabilities
from agentos.configuration.mode import RuntimeMode
from agentos.installation import orin_paths
from agentos.launcher.state import lock_is_free, stop_requested
from agentos.persistence.postgres.event_stream import PostgresClientEventStream
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.tool_activity import PostgresToolActivitySink
from agentos.persistence.postgres.tool_invocations import PostgresToolInvocationStore
from agentos.persistence.postgres.execution_adapters import ExecutionApplicationAdapter, ExecutionQueryAdapter
from agentos.persistence.postgres.provider_configuration import PostgresProviderConfigurationAdapter
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.cli_accounts.service import CliAccountService
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.postgres.provider_models import PostgresProviderCatalogRepository
from agentos.persistence.postgres.security import PostgresSecurityService
from agentos.provider_catalog.context_reference import OpenRouterContextReference
from agentos.provider_catalog.http import AnthropicModelCatalogClient, OpenAIModelCatalogClient, OpenCodeModelCatalogClient, OpenRouterModelCatalogClient
from agentos.provider_catalog.nvidia import NvidiaModelCatalogClient
from agentos.provider_catalog.ollama import OllamaCatalogClient
from agentos.provider_catalog.omniroute import OmniRouteCatalogClient
from agentos.provider_catalog.service import ProviderModelCatalogService
from agentos.reading.store import PostgresMediaModelSettingsStore, PostgresVisionModelSettingsStore
from agentos.resources.service import ResourceManagerService
from agentos.filesystem.local import LocalFilesystemAdapter, LocalWorkspaceRootResolver
from agentos.filesystem.service import FilesystemService
from agentos.terminal.local import LocalTerminalAdapter
from agentos.terminal.service import TerminalService
from agentos.browser.reference import ReferenceBrowserAdapter
from agentos.browser.service import BrowserService
from agentos.tool_runtime.adapters import BrowserNavigateAtomicTool, FilesystemAtomicTool, TerminalCommandAtomicTool
from agentos.tool_runtime.production import ProductionToolRuntime
from agentos.persistence.postgres.skills import PostgresSkillLibraryService
from agentos.mcp.auth import McpOAuth
from agentos.mcp.service import McpServerService
from agentos.plugins.command_library import CommandLibrary
from agentos.plugins.rehydrate import rehydrate_commands
from agentos.plugins.fetcher import PluginFetcher
from agentos.plugins.hook_engine import HookEngine
from agentos.plugins.github_search import GithubRepositorySearchClient
from agentos.plugins.manifest_probe import GithubManifestProbe
from agentos.plugins.service import PluginService
from agentos.omniroute import OmniRouteProcessManager, OmniRouteRuntimeSettingsStore
from agentos.discord import DiscordBridgeService, PostgresDiscordStore
from agentos.agentic.settings import AgentRuntimeSettingsStore
from agentos.filesystem.models import FilesystemOperationContext, WorkspacePath
from agentos.uploads.staging import UploadStaging
from agentos.bootstrap.settings import ProductionSettings, activity_cursor_fallback
from agentos.persistence.sqlite import create_local_engine


@dataclass(frozen=True, slots=True)
class DependencyProbe:
    postgres: Callable[[], bool]
    redis: Callable[[], bool] | None = None
    extra_checks: tuple[Callable[[], bool], ...] = ()

    @classmethod
    def from_engine(
        cls,
        engine: Engine,
        *,
        extra_checks: tuple[Callable[[], bool], ...] = (),
    ) -> "DependencyProbe":
        def database_ready() -> bool:
            try:
                from sqlalchemy import text

                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                return True
            except Exception:
                return False

        return cls(database_ready, extra_checks=tuple(extra_checks))

    @classmethod
    def from_settings(
        cls,
        settings: ProductionSettings,
        *,
        extra_checks: tuple[Callable[[], bool], ...] = (),
    ) -> "DependencyProbe":
        shared_engine: Engine | None = None
        lock = threading.Lock()

        def database_ready() -> bool:
            nonlocal shared_engine
            engine: Engine | None = None
            try:
                from sqlalchemy import text

                with lock:
                    if shared_engine is None:
                        shared_engine = create_local_engine(settings.DATABASE_URL)
                    engine = shared_engine
                with engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
                return True
            except Exception:
                with lock:
                    if shared_engine is engine:
                        shared_engine = None
                if engine is not None:
                    try:
                        engine.dispose()
                    except Exception:
                        pass
                return False

        return cls(database_ready, extra_checks=tuple(extra_checks))

    def ready(self) -> bool:
        try:
            if not bool(self.postgres()):
                return False
            for check in self.extra_checks:
                if not bool(check()):
                    return False
            return True
        except Exception:
            return False


class _UnavailableProductionSecurity:
    """Blocks all protected traffic until a real security adapter is composed."""

    def authenticate(self, *, bearer_token: str | None, session_id: str | None) -> object:
        raise AuthenticationError("production security adapter is unavailable")

    def validate_csrf(self, principal: object, token: str | None, origin: str | None) -> None:
        raise AuthenticationError("production security adapter is unavailable")

    def authorize(self, principal: object, *, action: str, resource_id: str | None, purpose: str) -> None:
        raise AuthenticationError("production security adapter is unavailable")

    def check_rate_limit(self, principal: object, *, action: str, origin: str | None) -> None:
        raise AuthenticationError("production security adapter is unavailable")

    def revocation_epoch(self, principal: object) -> int:
        raise AuthenticationError("production security adapter is unavailable")


class _UnavailableApplicationPort:
    def __getattr__(self, _: str) -> Callable[..., object]:
        def unavailable(*args: object, **kwargs: object) -> object:
            raise RuntimeError("production application adapter is unavailable")
        return unavailable


class _LocalTerminalCwd:
    """Translate terminal context/path values into a canonical local cwd."""

    def __init__(self, resolver: LocalWorkspaceRootResolver) -> None:
        self.resolver = resolver

    @staticmethod
    def _context(context):
        workspace_id = getattr(context, "workspace_id", None) or "workspace-default"
        return FilesystemOperationContext(
            str(getattr(context, "user_id", "system")), workspace_id,
            str(getattr(context, "agent_id", "terminal")), str(getattr(context, "execution_id", "terminal")),
            str(getattr(context, "correlation_id", "terminal")), "terminal.cwd", str(getattr(context, "actor", "system")),
        )

    def resolve(self, context, path: WorkspacePath) -> str | None:
        fs_context = self._context(context)
        root = self.resolver.root_for(fs_context)
        location = self.resolver.location_for(root.workspace_id)
        candidate = location.joinpath(*path.segments)
        try:
            candidate.resolve().relative_to(location)
        except (OSError, RuntimeError, ValueError):
            return None
        return str(candidate)

    def revalidate(self, context, path: WorkspacePath) -> bool:
        fs_context = self._context(context)
        root = self.resolver.root_for(fs_context)
        return self.resolver.revalidate(root, fs_context) and self.resolve(context, path) is not None


def compose_agentic_tool_runtime(*, workspace_root: str | Path | None = None, engine: Engine | None = None, sandbox_runner=None) -> tuple[ResourceManagerService, ProductionToolRuntime]:
    """Compose real local filesystem, terminal and browser tool bindings."""
    resource_manager = ResourceManagerService()
    resolver = LocalWorkspaceRootResolver(Path(workspace_root) if workspace_root is not None else orin_paths().workspaces)
    filesystem = FilesystemService(
        LocalFilesystemAdapter(resolver), resolver,
        handle_validator=resource_manager.validate_filesystem_handle,
    )
    resource_manager.bind_filesystem_port(filesystem)
    terminal = TerminalService(
        resource_manager=resource_manager,
        adapter=LocalTerminalAdapter(
            _LocalTerminalCwd(resolver),
            allowed_executables=("echo", "printf", "pwd", "dir", "type", "rg"),
            sandbox_runner=sandbox_runner,
        ),
    )
    browser = BrowserService(
        resource_manager=resource_manager,
        adapter=ReferenceBrowserAdapter(),
    )
    bindings = {
        "filesystem.read": FilesystemAtomicTool(filesystem, "read"),
        "filesystem.write": FilesystemAtomicTool(filesystem, "write"),
        "terminal.execute": TerminalCommandAtomicTool(terminal),
        "browser.navigate": BrowserNavigateAtomicTool(browser),
    }
    from agentos.tool_runtime.runtime import ToolRuntimeService
    runtime = None
    if engine is not None:
        runtime = ToolRuntimeService(registry=__import__("agentos.tool_runtime.registry", fromlist=["InMemoryToolRegistry"]).InMemoryToolRegistry(), resource_manager=resource_manager, sink=PostgresToolActivitySink(engine), state_store=PostgresToolInvocationStore(engine))
    return resource_manager, ProductionToolRuntime(resource_manager=resource_manager, runtime=runtime, tool_bindings=bindings)


def unavailable_production_services() -> ApiServices:
    """A fail-closed composition, never an in-memory runtime fallback."""
    unavailable = _UnavailableApplicationPort()
    return ApiServices(
        security=_UnavailableProductionSecurity(),
        execution_application=unavailable,
        execution_query=unavailable,
        resource_services={name: unavailable for name in ("agents", "capabilities", "tools", "workspaces", "artifacts", "memories")},
        skills=unavailable,
        omniroute_runtime=unavailable,
        events=unavailable,  # type: ignore[arg-type]
    )


def _require_sandbox_enabled() -> bool:
    """Return True when server startup must abort if sandbox self-test fails."""
    raw = os.getenv("ORIN_REQUIRE_SANDBOX")
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return os.getenv("AGENTOS_ENV", "").strip().lower() == "production"


def _resolved_backend_port(backend_port: int | None) -> int:
    if isinstance(backend_port, int) and not isinstance(backend_port, bool) and 1 <= backend_port <= 65535:
        return backend_port
    raw = str(os.getenv("ORIN_BACKEND_PORT") or "").strip()
    if raw.isdigit():
        parsed = int(raw)
        if 1 <= parsed <= 65535:
            return parsed
    return 49200


def compose_production_services(engine: Engine, *, localhost_trust_enabled: bool = False, activity_cursor_secret: str | None = None, multi_agent_coordinator=None, mode: RuntimeMode = RuntimeMode.LOCAL, public_origin: str | None = None, sandbox_manager=None, backend_port: int | None = None) -> ApiServices:
    """Durable composition for the frontend-facing surface (Fase 0/D).

    Executions and their public event stream are backed by the real
    PostgreSQL outbox/persistence; `resource_services` for agents,
    capabilities, tools, workspaces, artifacts and memories stay unavailable
    because Fase 0 does not establish a public DTO/permission for them (see
    docs/frontend/BACKEND_CAPABILITY_MATRIX.md). `provider_configuration` is
    backed by `PostgresProviderConfigurationAdapter` over a dedicated
    `provider_configurations` table (frontend Fase D; see docs/frontend/
    IMPLEMENTATION_PLAN.md, Fase D "Decisões locais").
    """
    unavailable = _UnavailableApplicationPort()
    active_sandbox_manager = None
    sandbox_self_test = None
    if mode is RuntimeMode.SERVER:
        from agentos.sandbox import ProfileSandboxManager, SandboxVerificationError

        active_sandbox_manager = sandbox_manager if sandbox_manager is not None else ProfileSandboxManager(paths=orin_paths())
        sandbox_self_test = active_sandbox_manager.self_test(backend_port=_resolved_backend_port(backend_port))
        if sandbox_self_test.ok:
            capabilities = InstanceCapabilities.for_mode(mode, sandbox_verified=True)
        else:
            diagnostics_text = "; ".join(sandbox_self_test.diagnostics) or "sandbox self-test failed"
            remediation_text = sandbox_self_test.remediation or "Install and configure bubblewrap/passt or rootless podman."
            if _require_sandbox_enabled():
                raise SandboxVerificationError(
                    f"Per-profile sandbox verification failed (mode={sandbox_self_test.mode.value}): "
                    f"{diagnostics_text}. Remediation: {remediation_text}"
                )
            logging.getLogger("orin.sandbox").warning(
                "Per-profile sandbox self-test failed (mode=%s); running fail-closed with shell=False and mcp_stdio=False. "
                "Diagnostics: %s | Remediation: %s",
                sandbox_self_test.mode.value,
                diagnostics_text,
                remediation_text,
            )
            active_sandbox_manager = None
            capabilities = InstanceCapabilities.for_mode(mode, sandbox_verified=False)
    else:
        capabilities = InstanceCapabilities.for_mode(mode)
    # Optional Postgres integration tests use a process-scoped ephemeral key;
    # deployed profiles must provide a stable key through the environment.
    provider_cipher = ProviderSecretCipher.from_environment(required=not bool(os.getenv("AGENTOS_TEST_POSTGRES_DSN")))
    # A random per-process cursor key would invalidate every client cursor on
    # restart and force a full resync, so fall back to a value derived from the
    # installation's own database URL rather than to fresh entropy.
    cursor_secret = activity_cursor_secret or activity_cursor_fallback(engine)
    provider_repository = PostgresProviderCatalogRepository(engine, cipher=provider_cipher)
    skill_library = PostgresSkillLibraryService(engine, sync_personal_disk_skills=capabilities.plugin_hooks)
    mcp_service = McpServerService(engine, allow_stdio=capabilities.mcp_stdio)
    mcp_oauth = McpOAuth(engine)
    command_library = CommandLibrary()
    hook_engine = HookEngine(enabled=capabilities.plugin_hooks)
    omniroute_runtime = OmniRouteProcessManager(OmniRouteRuntimeSettingsStore())
    staging = UploadStaging(orin_paths().data / "uploads" / "staging")
    try:
        staging.purge()
    except Exception:
        # Staging cleanup is best-effort: a failure here must never block the
        # API from starting, it just leaves stale uploads for the next purge.
        pass
    accounts: AccountServices | None = None
    remote_access: object | None = None
    orin_pc: object | None = None
    if mode is RuntimeMode.SERVER:
        if not public_origin:
            raise ValueError("server mode requires the public origin")
        users = UserStore(engine)
        from agentos.persistence.master_key import resolve_instance_master_secret

        encryption_key = resolve_instance_master_secret(required=True)
        assert encryption_key is not None
        devices = DeviceSessionStore(engine, cipher=provider_cipher)
        invites = InviteStore(engine)
        pats = PatManagementService(engine)
        stream_tickets = StreamTicketStore(engine)
        sessions = SessionSecurityService(
            engine,
            users=users,
            public_origin=public_origin,
            csrf_secret=derive_csrf_secret(encryption_key),
            devices=devices,
            stream_tickets=stream_tickets,
        )
        accounts = AccountServices(
            users=users,
            setup=SetupTokens(engine),
            guard=LoginGuard(engine),
            sessions=sessions,
            devices=devices,
            invites=invites,
            pats=pats,
            stream_tickets=stream_tickets,
        )
        security = sessions
    else:
        if localhost_trust_enabled:
            from agentos.remote_access import RemoteAccessManager

            local_users = UserStore(engine)
            local_devices = DeviceSessionStore(engine, cipher=provider_cipher)
            local_invites = InviteStore(engine)
            local_pats = PatManagementService(engine)
            local_stream_tickets = StreamTicketStore(engine)
            origin_holder: dict[str, Callable[[], str | None]] = {"fn": lambda: None}
            local_sessions = SessionSecurityService(
                engine,
                users=local_users,
                public_origin="",
                public_origin_provider=lambda: origin_holder["fn"](),
                csrf_secret=derive_csrf_secret(cursor_secret),
                devices=local_devices,
                stream_tickets=local_stream_tickets,
            )
            accounts = AccountServices(
                users=local_users,
                setup=SetupTokens(engine),
                guard=LoginGuard(engine),
                sessions=local_sessions,
                devices=local_devices,
                invites=local_invites,
                pats=local_pats,
                stream_tickets=local_stream_tickets,
            )
            remote_access = RemoteAccessManager(accounts=accounts)
            origin_holder["fn"] = remote_access.active_public_origin
            security = LoopbackSecurityService(remote_security=local_sessions)
        else:
            security = PostgresSecurityService(engine)
        if sys.platform == "win32":
            from agentos.orin_pc import OrinPcManager

            orin_pc = OrinPcManager()
    plugin_service = PluginService(engine, plugin_root=orin_paths().data / "plugins", fetcher=PluginFetcher(orin_paths().data / "plugins", remote_only=not capabilities.host_folders), skill_library=skill_library, mcp_service=mcp_service, search_client=GithubRepositorySearchClient(), manifest_probe=GithubManifestProbe(), command_library=command_library, hook_engine=hook_engine)
    # W5: plugin commands survive a restart: each person's index is rebuilt from the installed plugins on first use.
    command_library.set_rehydrator(lambda user_id: rehydrate_commands(plugin_service, command_library, user_id=user_id))
    chat_store = PostgresChatStore(engine, PostgresAgenticActivityStore(engine, cursor_secret), command_library=command_library, skill_library=skill_library)
    chat_application = ChatApplication(chat_store, ExecutionApplicationAdapter(engine))
    project_store = PostgresProjectStore(engine)
    local_workspaces = PostgresLocalWorkspaceStore(engine)
    provider_catalog_service = ProviderModelCatalogService(provider_repository, {
        "anthropic": AnthropicModelCatalogClient(),
        "nvidia": NvidiaModelCatalogClient(),
        "ollama": OllamaCatalogClient(),
        "omniroute": OmniRouteCatalogClient(),
        "openai": OpenAIModelCatalogClient(),
        "opencode": OpenCodeModelCatalogClient(),
        "openrouter": OpenRouterModelCatalogClient(),
    }, context_reference=OpenRouterContextReference())
    discord_store = PostgresDiscordStore(engine, provider_cipher)
    discord_bridge = DiscordBridgeService(
        discord_store=discord_store,
        chat_application=chat_application,
        uploads=staging,
        local_workspaces=local_workspaces,
        project_store=project_store,
        provider_catalog=provider_catalog_service,
    )
    from agentos.persistence.postgres.context_observations import ContextObservationStore
    from agentos.persistence.postgres.quota import QuotaSnapshotStore
    from agentos.persistence.postgres.verification_reviews import VerificationReviewStore
    from agentos.quota.poller import QuotaPoller
    from agentos.quota.service import QuotaService

    context_observations = ContextObservationStore(engine)
    verification_reviews = VerificationReviewStore(engine)
    quota_store = QuotaSnapshotStore(engine)
    from agentos.quota.active_probe import default_active_probes

    quota_service = QuotaService(quota_store, active_probes=default_active_probes())
    quota_poller = QuotaPoller(quota_service)
    from agentos.mobile_push.dispatcher import MobilePushDispatcher
    from agentos.mobile_push.presence import PresenceStore
    from agentos.pulse.engine import PulseEngine
    from agentos.pulse.notification_router import PulseNotificationRouter
    from agentos.pulse.soul_sync import PulseSoulSync
    from agentos.pulse.store import PulseStore

    presence_store = PresenceStore(engine)
    mobile_push_dispatcher = MobilePushDispatcher(
        engine,
        device_store=accounts.devices if accounts is not None else None,
        cipher=provider_cipher,
    )
    pulse_store = PulseStore(engine)
    pulse_soul_sync = PulseSoulSync(profile_files=capabilities.profile_files)
    notification_router = PulseNotificationRouter(
        engine,
        discord_store=discord_store,
        discord_bridge=discord_bridge,
        push_dispatcher=mobile_push_dispatcher,
        presence_store=presence_store,
        pulse_store=pulse_store,
        cipher=provider_cipher,
    )
    pulse_engine = PulseEngine(
        engine,
        store=pulse_store,
        soul_sync=pulse_soul_sync,
        profile_files=capabilities.profile_files,
        sandbox_manager=active_sandbox_manager,
        notification_router=notification_router,
    )
    discord_bridge.pulse_store = pulse_store
    discord_bridge.pulse_engine = pulse_engine
    discord_bridge.notification_router = notification_router
    services = ApiServices(
        security=security,
        accounts=accounts,
        capabilities=capabilities,
        public_origin=public_origin,
        execution_application=ExecutionApplicationAdapter(engine),
        execution_query=ExecutionQueryAdapter(engine),
        resource_services={**{name: unavailable for name in ("agents", "capabilities", "tools", "workspaces", "artifacts", "memories")}, "multi_agent": multi_agent_coordinator or unavailable},
        skills=skill_library,
        mcp=mcp_service,
        mcp_oauth=mcp_oauth,
        plugins=plugin_service,
        provider_configuration=PostgresProviderConfigurationAdapter(engine, cipher=provider_cipher),
        provider_api_keys=PostgresProviderApiKeyAdapter(engine, cipher=provider_cipher),
        cli_accounts=CliAccountService(engine, cipher=provider_cipher),
        provider_catalog=provider_catalog_service,
        conversation_application=chat_application,
        projects=project_store,
        omniroute_runtime=omniroute_runtime,
        agentic_runtime=AgentRuntimeSettingsStore(),
        events=PostgresClientEventStream(engine),  # type: ignore[arg-type]
        local_workspaces=local_workspaces,
        uploads=staging,
        vision_model_settings=PostgresVisionModelSettingsStore(engine),
        media_model_settings=PostgresMediaModelSettingsStore(engine),
        scheduled_chats=ScheduledChatService(engine),
        conversation_directories=ConversationDirectoryStore(engine),
        discord_store=discord_store,
        discord_bridge=discord_bridge,
        quota_service=quota_service,
        quota_poller=quota_poller,
        context_observations=context_observations,
        verification_reviews=verification_reviews,
        pulse_store=pulse_store,
        pulse_soul_sync=pulse_soul_sync,
        pulse_engine=pulse_engine,
        notification_router=notification_router,
        presence_store=presence_store,
        mobile_push_dispatcher=mobile_push_dispatcher,
        remote_access=remote_access,
        orin_pc=orin_pc,
    )
    services.sandbox_manager = active_sandbox_manager
    services.sandbox_self_test = sandbox_self_test
    return services


class _EventLoopLagMonitor:
    """Periodic lightweight monitor measuring asyncio event-loop scheduling lag (Onda 2 / R-30)."""

    def __init__(self, *, interval_seconds: float = 1.0, window_seconds: float = 60.0) -> None:
        self._interval = max(0.05, float(interval_seconds))
        self._window = max(self._interval, float(window_seconds))
        self._task: asyncio.Task[None] | None = None
        self._samples: deque[tuple[float, float]] = deque()
        self.last_loop_lag_ms: float = 0.0
        self.max_loop_lag_ms_60s: float = 0.0
        self.last_tick_at: float | None = None

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self.last_tick_at = time.perf_counter()
        self._task = asyncio.create_task(self._run(), name="orin-event-loop-lag-monitor")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def record_sample(self, lag_ms: float, *, now: float | None = None) -> None:
        ts = time.perf_counter() if now is None else float(now)
        clamped = max(0.0, float(lag_ms))
        self.last_loop_lag_ms = clamped
        self.last_tick_at = ts
        self._samples.append((ts, clamped))
        cutoff = ts - self._window
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()
        self.max_loop_lag_ms_60s = max((v for _, v in self._samples), default=clamped)

    async def _run(self) -> None:
        expected = time.perf_counter() + self._interval
        while True:
            await asyncio.sleep(self._interval)
            now = time.perf_counter()
            lag_ms = max(0.0, (now - expected) * 1000.0)
            self.record_sample(lag_ms, now=now)
            expected = now + self._interval

    def snapshot(self) -> tuple[bool, dict[str, object]]:
        now = time.perf_counter()
        stale = self.last_tick_at is not None and (now - self.last_tick_at) > 5.0
        overloaded = self.last_loop_lag_ms > 2000.0
        ok = not stale and not overloaded
        return ok, {
            "status": "ok" if ok else "degraded",
            "loop_lag_ms": round(self.last_loop_lag_ms, 2),
            "max_loop_lag_ms_60s": round(self.max_loop_lag_ms_60s, 2),
        }


def create_production_app(settings: ProductionSettings, *, services: ApiServices | None = None, probe: DependencyProbe | None = None) -> FastAPI:
    """Create production HTTP surface with real ports supplied by composition.

    Supplying no services creates an explicitly unavailable application; it does
    not silently select any test adapter. The outer bootstrap must inject only
    durable/authorized implementations of the public application ports.
    """
    if services is not None and any(
        component.__class__.__name__.startswith("InMemory")
        or component.__class__.__module__.endswith(".in_memory")
        for component in (services.security, services.events)
    ):
        raise ValueError("production composition cannot use in-memory security or event adapters")
    app = create_app(services or unavailable_production_services())
    dependency_probe = probe or DependencyProbe.from_settings(settings)
    lag_monitor = _EventLoopLagMonitor()
    app.state.event_loop_lag_monitor = lag_monitor

    @app.on_event("startup")
    async def _start_event_loop_lag_monitor() -> None:
        lag_monitor.start()

    @app.on_event("shutdown")
    async def _stop_event_loop_lag_monitor() -> None:
        await lag_monitor.stop()

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        ok, payload = lag_monitor.snapshot()
        return JSONResponse(payload, status_code=200 if ok else 503)

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> JSONResponse:
        if await run_in_threadpool(dependency_probe.ready):
            return JSONResponse({"status": "ready"})
        return JSONResponse({"status": "unavailable"}, status_code=503)

    if settings.ORIN_MODE is RuntimeMode.SERVER:
        _mount_frontend(app, settings.WEB_DIST_DIR, auth_mode="session")
    elif settings.LOCALHOST_TRUST_ENABLED:
        _mount_frontend(app, settings.WEB_DIST_DIR, auth_mode="loopback")

    @app.on_event("startup")
    async def _announce_setup_token() -> None:
        if settings.ORIN_MODE is not RuntimeMode.SERVER:
            return
        accounts = getattr(services, "accounts", None) if services is not None else None
        if accounts is None:
            return
        token = await run_in_threadpool(accounts.setup.issue_if_needed, accounts.users)
        if token is None:
            return
        # The only place the raw token exists. The operator reads it from the
        # container log and pastes it into /setup to create the first admin.
        logger = logging.getLogger("orin.setup")
        lines = ("ORIN SETUP TOKEN", f"token: {token}", "Abra /setup na URL pública e cole este token para criar o primeiro admin.")
        for line in lines:
            logger.warning(line)
        # With no logging configured, Python's last-resort handler already put
        # these lines on stderr. Echo them only when a handler may be sending
        # the log somewhere the operator is not looking (a file, a collector).
        if logger.hasHandlers():
            sys.stderr.write("\n" + "\n".join(lines) + "\n\n")
            sys.stderr.flush()

    def _omniroute_manager() -> object | None:
        manager = getattr(services, "omniroute_runtime", None) if services is not None else None
        if manager is None or isinstance(manager, _UnavailableApplicationPort):
            return None
        return manager

    @app.on_event("startup")
    async def _start_configured_omniroute() -> None:
        if services is not None and not services.capabilities.omniroute:
            return
        manager = _omniroute_manager()
        if manager is None:
            return
        try:
            # OmniRoute is optional and may take tens of seconds to expose its
            # model endpoint on a cold desktop. Starting it synchronously here
            # blocks Uvicorn before /healthz exists, so launch it without making
            # AgentOS readiness depend on that gateway.
            start_in_background = getattr(manager, "start_if_any_enabled_in_background", None)
            if callable(start_in_background):
                await run_in_threadpool(start_in_background)
            else:
                await run_in_threadpool(manager.start_if_any_enabled)
        except Exception:
            # OmniRoute is optional: a failed local gateway must never make
            # AgentOS unavailable.
            return

    @app.on_event("shutdown")
    async def _stop_owned_omniroute() -> None:
        # Only the gateway this process spawned is stopped; `stop()` is a no-op
        # for an external instance. Without this, exiting AgentOS left the child
        # it started running with nothing supervising it.
        manager = _omniroute_manager()
        if manager is None:
            return
        try:
            paths = orin_paths()
            if not lock_is_free(paths) and not stop_requested(paths):
                return
        except Exception:
            pass
        try:
            await run_in_threadpool(manager.stop)
        except Exception:
            return

    @app.on_event("startup")
    async def _start_cli_account_quota_refresh() -> None:
        cli_accounts_svc = getattr(services, "cli_accounts", None) if services is not None else None
        starter = getattr(cli_accounts_svc, "start_background_quota_refresh", None)
        if callable(starter):
            try:
                starter()
            except Exception:
                return

    @app.on_event("shutdown")
    async def _stop_cli_accounts() -> None:
        cli_accounts_svc = getattr(services, "cli_accounts", None) if services is not None else None
        stopper = getattr(cli_accounts_svc, "shutdown", None)
        if callable(stopper):
            await run_in_threadpool(stopper)

    @app.on_event("shutdown")
    async def _stop_remote_access() -> None:
        manager = getattr(services, "remote_access", None) if services is not None else None
        if manager is not None and callable(getattr(manager, "shutdown", None)):
            await run_in_threadpool(manager.shutdown)

    return app


def _mount_frontend(app: FastAPI, directory: str | None, *, auth_mode: str) -> None:
    """Serve the built SPA, stamped with how this instance authenticates the browser."""
    root = Path(directory or "").resolve()
    index = root / "index.html"
    assets = root / "assets"
    if not index.is_file() or not assets.is_dir():
        raise ValueError("WEB_DIST_DIR must contain a Vite build with index.html and assets/")
    def document(effective_auth_mode: str = auth_mode) -> str:
        # Read per request rather than once at startup. Rebuilding the client
        # changes the hashed asset names, and a cached document would keep
        # pointing at files that no longer exist until the API is restarted.
        # The cost is one small local file read on a personal installation.
        return index.read_text(encoding="utf-8").replace(
            # The local profile is authenticated by the loopback TCP peer, not a
            # browser cookie. Stamping the HTML at serving time keeps an
            # otherwise-valid static build from locking its own composer behind
            # a CSRF token it can never obtain.
            'name="agentos-auth-mode" content=""',
            f'name="agentos-auth-mode" content="{effective_auth_mode}"',
            1,
        )

    document()  # Fail fast at boot if the build is unreadable.
    app.mount("/assets", StaticFiles(directory=assets), name="local-web-assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def local_spa(path: str, request: Request) -> Response:
        # API routes are registered before this fallback.  Unknown API paths
        # must still return API-style 404 responses rather than HTML.
        if path == "v1" or path.startswith("v1/"):
            return JSONResponse({
                "error": {
                    "code": "resource_not_found", "category": "NOT_FOUND",
                    "message_key": "resource_not_found", "correlation_id": f"corr_{uuid4().hex}",
                    "retryable": False, "retry_after": None,
                },
            }, status_code=404)
        effective_mode = "session" if bool(request.scope.get("orin_remote_boundary", False)) else auth_mode
        return HTMLResponse(await run_in_threadpool(document, effective_mode), headers={"Cache-Control": "no-store"})
