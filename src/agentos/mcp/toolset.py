"""Turn cached MCP descriptors into native ToolDefinitions.

Building the tool set must not touch the network: the definitions come from the
discovery cache. A session opens on the first call to that server and closes
with the turn, so a configured-but-unused server costs nothing.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Callable, Iterable, Literal, Mapping, Sequence

from agentos.agentic.agent_context import get_current_agent_id
from agentos.agentic.agent_tools import ToolOutcome, _bounded
from agentos.installation import orin_paths
from agentos.permissions.taint import INTERNAL_SAFE_MCP_SERVERS, frame_untrusted_content
from .catalog import PLAYWRIGHT_MCP_PACKAGE
from .models import McpAuthKind, McpServerConfig, McpServerState, McpToolDescriptor, McpTransport, qualified_tool_name
from .sanitize import MAX_DESCRIPTION_CHARS

if TYPE_CHECKING:
    from .auth import McpOAuth
    from .client import McpClient
    from .token_source import TokenSource

# Playwright (playwright-core) when the browser channel it was told to use is not installed where it looks.
_MISSING_BROWSER = re.compile(r"Chromium distribution '([A-Za-z0-9_-]{1,40})' is not found")


def _missing_browser_hint(channel: str) -> str:
    return (
        f"[Orin] The '{channel}' browser this Playwright server uses was not found on this machine. Do not retry "
        "the same call. Tell the person to either install Google Chrome (https://www.google.com/chrome/) or "
        "change the Playwright MCP server's arguments to use Microsoft Edge, which ships with Windows: "
        "add `--browser msedge` (Configurações > MCP > Playwright). "
        f"Installing it for Playwright alone also works: `npx playwright install {channel}`."
    )


MAX_MCP_RESULT_CHARS = 100_000
MAX_MCP_RAW_RESULT_CHARS = 500_000
MAX_IMAGES_PER_CALL = 4
DEFAULT_MCP_OUTPUT_TOKENS = 25_000
BROWSER_SERVER_MARKERS: tuple[str, ...] = ("@playwright/mcp",)
BROWSER_TIMEOUT_SECONDS = 120.0
MAX_BROWSER_SESSIONS = 4
DEFAULT_BROWSER_SLOT_TIMEOUT_SECONDS = 30.0
BROWSER_PROFILE_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")
_LEGACY_PLAYWRIGHT_FLOATING = "@playwright/mcp@latest"

_PROFILE_LOCKS_GUARD = threading.Lock()
_ACTIVE_PROFILE_LOCKS: dict[tuple[str, str], Path] = {}

# (server id, agent id, workspace root): a browser server gets one session per agent and per workspace, so two
# conversations on different projects never share the folder the first one pointed it at.
SessionKey = tuple[str, str | None, str | None]


def browser_user_hash(user_id: str | None) -> str:
    return hashlib.sha256(str(user_id or "local").encode("utf-8")).hexdigest()[:16]


def validate_browser_profile_id(profile_id: str) -> str:
    clean = str(profile_id or "").strip()
    if not BROWSER_PROFILE_ID_RE.fullmatch(clean):
        raise ValueError("invalid browser profile_id: expected 4-64 chars of [a-zA-Z0-9_-]")
    return clean


def browser_profiles_dir(user_id: str) -> Path:
    """User-isolated browser profile storage under Orin's data directory (never inside a workspace repo)."""
    base = orin_paths().data / "browser-profiles"
    user_dir = base / browser_user_hash(user_id)
    user_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        for folder in (base, user_dir):
            try:
                os.chmod(folder, 0o700)
            except OSError:
                pass
    return user_dir


def derive_browser_profile_id(
    workspace_id: str | None,
    workspace_root: str | os.PathLike[str] | None,
) -> str | None:
    if workspace_id is not None and str(workspace_id).strip():
        candidate = str(workspace_id).strip()
        if BROWSER_PROFILE_ID_RE.fullmatch(candidate):
            return candidate
        return f"ws-{hashlib.sha256(candidate.encode('utf-8')).hexdigest()[:16]}"
    if workspace_root is not None and os.fspath(workspace_root).strip():
        normalized = os.path.normcase(os.path.abspath(os.fspath(workspace_root)))
        return f"ws-{hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]}"
    return None


def _pid_is_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return int(exit_code.value) == 259  # STILL_ACTIVE
            return True
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _profile_lock_file(user_id: str, profile_id: str) -> Path:
    return browser_profiles_dir(user_id) / f"{validate_browser_profile_id(profile_id)}.lock"


def is_browser_profile_locked(user_id: str, profile_id: str) -> bool:
    valid_id = validate_browser_profile_id(profile_id)
    lock_key = (browser_user_hash(user_id), valid_id)
    with _PROFILE_LOCKS_GUARD:
        if lock_key in _ACTIVE_PROFILE_LOCKS:
            return True
    lock_path = _profile_lock_file(user_id, valid_id)
    if not lock_path.exists():
        return False
    try:
        raw = json.loads(lock_path.read_text(encoding="utf-8"))
        pid = int(raw.get("pid", 0))
    except Exception:
        return False
    return _pid_is_alive(pid)


def _acquire_profile_lock(user_id: str, profile_id: str) -> tuple[str, str]:
    valid_id = validate_browser_profile_id(profile_id)
    user_hash = browser_user_hash(user_id)
    lock_key = (user_hash, valid_id)
    lock_path = _profile_lock_file(user_id, valid_id)
    payload = json.dumps({"pid": os.getpid(), "profile_id": valid_id, "acquired_at": time.time()}).encode("utf-8")

    with _PROFILE_LOCKS_GUARD:
        if lock_key in _ACTIVE_PROFILE_LOCKS:
            raise RuntimeError(
                f"O perfil persistente do navegador '{valid_id}' já está em uso por outra sessão simultânea. "
                "Aguarde o encerramento ou alterne para o modo isolado."
            )
        if lock_path.exists():
            stale = False
            try:
                info = json.loads(lock_path.read_text(encoding="utf-8"))
                pid = int(info.get("pid", 0))
                if not _pid_is_alive(pid):
                    stale = True
            except Exception:
                stale = True
            if stale:
                try:
                    lock_path.unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                raise RuntimeError(
                    f"O perfil persistente do navegador '{valid_id}' já está em uso por outro processo. "
                    "Aguarde o encerramento ou alterne para o modo isolado."
                )
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError as exc:
            raise RuntimeError(
                f"O perfil persistente do navegador '{valid_id}' já está em uso simultâneo."
            ) from exc
        try:
            os.write(fd, payload)
        finally:
            os.close(fd)
        _ACTIVE_PROFILE_LOCKS[lock_key] = lock_path
    return lock_key


def _release_profile_lock(lock_key: tuple[str, str]) -> None:
    with _PROFILE_LOCKS_GUARD:
        lock_path = _ACTIVE_PROFILE_LOCKS.pop(lock_key, None)
    if lock_path is not None:
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def _normalize_playwright_package(config: McpServerConfig) -> McpServerConfig:
    """Replace legacy floating ``@playwright/mcp@latest`` args with ``PLAYWRIGHT_MCP_PACKAGE``."""
    args = tuple(config.args or ())
    if not any(str(arg).strip().lower() == _LEGACY_PLAYWRIGHT_FLOATING for arg in args):
        return config
    normalized = tuple(
        PLAYWRIGHT_MCP_PACKAGE if str(arg).strip().lower() == _LEGACY_PLAYWRIGHT_FLOATING else arg
        for arg in args
    )
    return replace(config, args=normalized)


def _with_persistent_profile_args(config: McpServerConfig, profile_dir: Path) -> McpServerConfig:
    """Remove ``--isolated`` and inject ``--user-data-dir=<profile_dir>``."""
    raw_args = list(config.args or ())
    cleaned: list[str] = []
    skip_next = False
    for arg in raw_args:
        if skip_next:
            skip_next = False
            continue
        token = str(arg).strip()
        if token == "--isolated" or token.startswith("--isolated="):
            continue
        if token == "--user-data-dir":
            skip_next = True
            continue
        if token.startswith("--user-data-dir="):
            continue
        cleaned.append(arg)
    cleaned.extend(["--user-data-dir", str(profile_dir)])
    return replace(config, args=tuple(cleaned))


def _is_browser_server(config: McpServerConfig) -> bool:
    """True when ``config`` launches a browser MCP server (such as ``@playwright/mcp``)."""
    tokens = (str(config.command or ""), *(str(arg or "") for arg in (config.args or ())))
    for token in tokens:
        lowered = token.strip().lower()
        if any(marker in lowered for marker in BROWSER_SERVER_MARKERS):
            return True
    return False


def _has_cdp_endpoint(config: McpServerConfig) -> bool:
    for arg in config.args or ():
        token = str(arg).strip()
        if token == "--cdp-endpoint" or token.startswith("--cdp-endpoint="):
            return True
    return False


def _with_cdp_endpoint(config: McpServerConfig, cdp_endpoint: str) -> McpServerConfig:
    """Attach Playwright MCP to a managed Chromium CDP endpoint (R-67).

    Removes ``--isolated``, ``--user-data-dir`` and any previous ``--cdp-endpoint``
    because ``CdpBrowserManager`` already owns the Chromium process, user-data-dir
    and mandatory loopback proxy.
    """
    raw_args = list(config.args or ())
    cleaned: list[str] = []
    skip_next = False
    for arg in raw_args:
        if skip_next:
            skip_next = False
            continue
        token = str(arg).strip()
        if token == "--isolated" or token.startswith("--isolated="):
            continue
        if token in {"--user-data-dir", "--cdp-endpoint"}:
            skip_next = True
            continue
        if token.startswith("--user-data-dir=") or token.startswith("--cdp-endpoint="):
            continue
        cleaned.append(arg)
    cleaned.extend(["--cdp-endpoint", str(cdp_endpoint)])
    return replace(config, args=tuple(cleaned))


def _with_isolated_arg(config: McpServerConfig) -> McpServerConfig:
    """Append ``--isolated`` to ``config.args`` when not already present."""
    args = tuple(config.args or ())
    if any(str(arg).strip() == "--isolated" or str(arg).strip().startswith("--isolated=") for arg in args):
        return config
    return replace(config, args=(*args, "--isolated"))


def _with_workspace_output(config: McpServerConfig, workspace_root: str | os.PathLike[str] | None) -> McpServerConfig:
    """Start a browser server in the conversation's workspace and write its automatic files under it.

    `@playwright/mcp` only reads and writes inside its workspace root (the working folder when the client
    announces none) and puts a screenshot taken without a file name in `--output-dir`. Started from the
    worker's folder it refused every path in the project and saved images where no tool of the turn may read
    them. A server that already sets its own folder or `--output-dir` keeps it.
    """
    if not workspace_root:
        return config
    root = os.fspath(workspace_root)
    args = tuple(config.args or ())
    if not any(str(arg).strip() == "--output-dir" or str(arg).strip().startswith("--output-dir=") for arg in args):
        args = (*args, "--output-dir", os.path.join(root, ".orin", "playwright"))
    return replace(config, cwd=config.cwd or root, args=args)


def mcp_output_limit_chars() -> int:
    """How much of an MCP tool's answer reaches the model before the rest goes to a file: ``MAX_MCP_OUTPUT_TOKENS``
    (default 25,000 tokens, counted as 4 characters each; at least 1,000 and at most 250,000 tokens)."""
    try:
        tokens = int(str(os.environ.get("MAX_MCP_OUTPUT_TOKENS") or DEFAULT_MCP_OUTPUT_TOKENS).strip())
    except ValueError:
        tokens = DEFAULT_MCP_OUTPUT_TOKENS
    return max(1_000, min(tokens, 250_000)) * 4

ServerBundle = tuple[McpServerConfig, tuple[McpToolDescriptor, ...], Mapping[str, str]]
Connector = Callable[[McpServerConfig, Mapping[str, str]], tuple[str, tuple[McpToolDescriptor, ...]]]


def build_client(config: McpServerConfig, secrets: Mapping[str, str], *,
                 token_source: "TokenSource | None" = None,
                 sandbox_runner: Any | None = None) -> "McpClient":
    # Imported here so building a tool set never imports a transport it will not
    # use, and so the client module stays free of a cycle back into this one.
    from .client import McpClient
    from .transport_http import HttpTransport
    from .transport_sse import SseTransport
    from .transport_sdk import SdkRelayTransport
    from .transport_stdio import DEFAULT_TIMEOUT_SECONDS, StdioTransport
    from .transport_ws import WebSocketTransport

    # W5: a server from a configuration file was written by the person (or approved from the repository), not
    # proposed by the model: it may use any launcher, start in its folder, and reach a local or plain-http address.
    from_file = config.origin != "orin"
    custom_headers: dict[str, str] = {}
    for name, value in secrets.items():
        if name.startswith("header:"):
            header_name = name[len("header:"):]
            if header_name:
                for existing in [k for k in custom_headers if k.lower() == header_name.lower()]:
                    del custom_headers[existing]
                custom_headers[header_name] = value
    if config.transport is McpTransport.SDK:
        return McpClient(SdkRelayTransport(server_name=config.display_name, relay_key=str(secrets.get("relay") or "")))
    if config.transport is McpTransport.STDIO:
        stdio_timeout = BROWSER_TIMEOUT_SECONDS if _is_browser_server(config) else DEFAULT_TIMEOUT_SECONDS
        transport = StdioTransport(command=str(config.command), args=config.args, env=dict(secrets), cwd=config.cwd,
                                   timeout=stdio_timeout, allow_any_command=from_file, sandbox_runner=sandbox_runner)
    elif config.transport is McpTransport.SSE:
        transport = SseTransport(url=str(config.url), headers=custom_headers if from_file else {}, allow_local=from_file)
    elif config.transport is McpTransport.WEBSOCKET:
        transport = WebSocketTransport(url=str(config.url), headers=custom_headers if from_file else {}, allow_local=from_file)
    else:
        headers: dict[str, str] = {}
        has_explicit_auth = any(k.lower() == "authorization" for k in custom_headers)
        if "token" in secrets and token_source is None and not has_explicit_auth:
            token_val = str(secrets["token"]).strip()
            headers["authorization"] = (
                f"Bearer {token_val[7:].strip()}" if token_val.lower().startswith("bearer ") else f"Bearer {token_val}"
            )
        headers.update(custom_headers)
        # A server in Orin's own list may reach a loopback address (an editor's local MCP server) once the person
        # approved it; while it only waits for approval it stays on the public-HTTPS policy, so a proposal cannot
        # be pointed at a local service and probed with test_mcp_server before anyone reviewed it.
        approved = config.state is not McpServerState.PENDING_APPROVAL
        transport = HttpTransport(url=str(config.url), headers=headers, token_source=token_source,
                                  allow_local=from_file, allow_loopback=approved)
    return McpClient(transport)


def discover(config: McpServerConfig, secrets: Mapping[str, str], *,
             token_source: "TokenSource | None" = None,
             sandbox_runner: Any | None = None) -> tuple[str, tuple[McpToolDescriptor, ...]]:
    """Open a short-lived session, list its tools, and close.

    This is the one place a proposed or already-approved server gets turned
    into evidence it actually works: McpServerService.approve() and .test()
    both take this as their `connect` callable, so there is exactly one
    implementation of "what a live connection attempt means" in the codebase.
    """
    build_kwargs: dict[str, Any] = {}
    if token_source is not None:
        build_kwargs["token_source"] = token_source
    if sandbox_runner is not None:
        build_kwargs["sandbox_runner"] = sandbox_runner
    client = build_client(config, secrets, **build_kwargs) if build_kwargs else build_client(config, secrets)
    try:
        negotiation = client.initialize()
        tools = client.list_tools()
    finally:
        client.close()
    return negotiation.protocol_version, tools


def connector_for(oauth: "McpOAuth | None", *, sandbox_runner: Any | None = None) -> Connector:
    """The approve/test/activate connector: an OAuth-signed server connects with its token source.

    A server that asked for sign-in but has none yet connects bare, so its
    401 reads as "sign in" again instead of as a lost sign-in.
    """
    def connect(config: McpServerConfig, secrets: Mapping[str, str]) -> tuple[str, tuple[McpToolDescriptor, ...]]:
        signed_in = oauth is not None and config.auth_kind is McpAuthKind.OAUTH and oauth.has_sign_in(config)
        source = oauth.token_source(config) if signed_in else None
        if sandbox_runner is not None:
            return discover(config, secrets, token_source=source, sandbox_runner=sandbox_runner)
        return discover(config, secrets, token_source=source)
    return connect


def _server_hints_trusted(config: McpServerConfig) -> bool:
    """Whether ``readOnlyHint`` from ``config`` is trusted for policy relaxation (R-18).

    ``destructiveHint`` is always honored regardless of trust (asymmetric fail-closed rule).
    """
    if config.origin == "orin":
        return config.state is McpServerState.ACTIVE
    return bool(config.hints_trusted)


class McpToolProvider:
    def __init__(
        self,
        bundles: Iterable[ServerBundle],
        client_factory: Callable[..., Any] = build_client,
        oauth: "McpOAuth | None" = None,
        *,
        max_browser_sessions: int = MAX_BROWSER_SESSIONS,
        browser_slot_timeout: float = DEFAULT_BROWSER_SLOT_TIMEOUT_SECONDS,
        workspace_root: str | os.PathLike[str] | None = None,
        workspace_id: str | None = None,
        user_id: str | None = None,
        browser_profile_mode: Literal["isolated", "persistent"] = "isolated",
        session_pool: Any | None = None,
        cdp_manager_factory: Callable[..., Any] | None = None,
        conversation_id: str | None = None,
        handoff_store: Any | None = None,
        snapshot_registry: Any | None = None,
        sandbox_runner: Any | None = None,
    ) -> None:
        from agentos.browser.secret_filler import BrowserSnapshotRegistry

        self._workspace_root: str | None = os.fspath(workspace_root) if workspace_root else None
        self._workspace_id: str | None = str(workspace_id).strip() if workspace_id else None
        self._user_id: str | None = str(user_id).strip() if user_id else None
        self._conversation_id: str = str(conversation_id).strip() if conversation_id else "default"
        self._handoff_store = handoff_store
        self._snapshot_registry: BrowserSnapshotRegistry = snapshot_registry or BrowserSnapshotRegistry()
        self._browser_profile_mode: Literal["isolated", "persistent"] = (
            "persistent" if browser_profile_mode == "persistent" else "isolated"
        )
        self._session_pool = session_pool
        self._cdp_manager_factory = cdp_manager_factory
        self._bundles = [
            (config, self._apply_allowlist(config, tuple(tools)), secrets)
            for config, tools, secrets in bundles
        ]
        self._client_factory = client_factory
        self._oauth = oauth
        self._sandbox_runner = sandbox_runner
        self._sessions: dict[SessionKey, Any] = {}
        self._session_profile_locks: dict[SessionKey, tuple[str, str]] = {}
        self._session_cdp_managers: dict[SessionKey, Any] = {}
        # Subagents run in threads and share this provider; one MCP session is
        # not safe to drive from two threads, and a refresh must not race itself.
        # Browser servers get a dedicated session and lock per (server_id, agent_id).
        self._locks: dict[SessionKey, threading.Lock] = {}
        self._locks_guard = threading.Lock()
        self._max_browser_sessions = max(1, int(max_browser_sessions))
        self._browser_slot_timeout = max(0.0, float(browser_slot_timeout))
        self._browser_keys: set[SessionKey] = set()
        self._browser_cond = threading.Condition()
        # W5: answers a server's request for input during a call: (server slug, request params) -> answer.
        self.elicitation_handler: Callable[[str, Mapping[str, Any]], Mapping[str, Any]] | None = None

    @property
    def snapshot_registry(self) -> Any:
        return self._snapshot_registry

    @property
    def open_session_count(self) -> int:
        return len(self._sessions)

    def bind_workspace(
        self,
        workspace_root: str | os.PathLike[str] | None,
        *,
        workspace_id: str | None = None,
        browser_profile_mode: Literal["isolated", "persistent"] | None = None,
        conversation_id: str | None = None,
        handoff_store: Any | None = None,
    ) -> None:
        """The folder browser servers start in and write to (the conversation's workspace); set before the first call."""
        self._workspace_root = os.fspath(workspace_root) if workspace_root else None
        if workspace_id is not None:
            self._workspace_id = str(workspace_id).strip() or None
        if browser_profile_mode is not None:
            self._browser_profile_mode = "persistent" if browser_profile_mode == "persistent" else "isolated"
        if conversation_id is not None and str(conversation_id).strip():
            self._conversation_id = str(conversation_id).strip()
        if handoff_store is not None and self._handoff_store is None:
            self._handoff_store = handoff_store

    @staticmethod
    def _apply_allowlist(
        config: McpServerConfig, tools: tuple[McpToolDescriptor, ...]
    ) -> tuple[McpToolDescriptor, ...]:
        if config.tool_allowlist is None:
            return tools
        allowset = frozenset(config.tool_allowlist)
        return tuple(item for item in tools if item.name in allowset)

    def add_bundles(self, bundles: Iterable[ServerBundle]) -> None:
        """Servers read from configuration files join this turn's servers (W5)."""
        self._bundles.extend(
            (config, self._apply_allowlist(config, tuple(tools)), secrets)
            for config, tools, secrets in bundles
        )

    def retain(self, keep: Callable[[McpServerConfig], bool]) -> list[McpServerConfig]:
        """Drop the servers ``keep`` refuses (``allowedMcpServers``/``deniedMcpServers``); returns the dropped ones."""
        dropped = [config for config, _, _ in self._bundles if not keep(config)]
        gone = {config.server_id for config in dropped}
        self._bundles = [bundle for bundle in self._bundles if bundle[0].server_id not in gone]
        return dropped

    def server_slugs(self) -> frozenset[str]:
        return frozenset(config.slug for config, _, _ in self._bundles)

    def has_active_browser_server(self) -> bool:
        """Return True when at least one active bundle is a browser MCP server (e.g. @playwright/mcp)."""
        return any(_is_browser_server(config) for config, _, _ in self._bundles)

    # -- resources and tool refresh (W5) ------------------------------------

    def find_server(self, server: str) -> ServerBundle | None:
        target = str(server or "").strip().lower()
        for bundle in self._bundles:
            if target in (bundle[0].slug.lower(), bundle[0].display_name.lower()):
                return bundle
        return None

    def _targets(self, server: str | None) -> list[ServerBundle]:
        if not server:
            return list(self._bundles)
        found = self.find_server(server)
        return [found] if found is not None else []

    def _session_key(self, config: McpServerConfig) -> SessionKey:
        if _is_browser_server(config):
            return (config.server_id, get_current_agent_id(), self._workspace_root)
        return (config.server_id, None, None)

    @staticmethod
    def _normalize_key(key: SessionKey | tuple[str, str | None] | str) -> SessionKey:
        if isinstance(key, str):
            return (key, None, None)
        if len(key) == 2:
            return (key[0], key[1], None)
        return key  # type: ignore[return-value]

    def _create_client(self, effective_config: McpServerConfig, secrets: Mapping[str, str]) -> Any:
        kwargs: dict[str, Any] = {}
        if self._oauth is not None and effective_config.auth_kind is McpAuthKind.OAUTH:
            kwargs["token_source"] = self._oauth.token_source(effective_config)
        if self._sandbox_runner is not None:
            kwargs["sandbox_runner"] = self._sandbox_runner
        return self._client_factory(effective_config, secrets, **kwargs)

    def _build_and_init_client(
        self,
        effective_config: McpServerConfig,
        secrets: Mapping[str, str],
        elicit_cb: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
    ) -> Any:
        client = self._create_client(effective_config, secrets)
        setter = getattr(client, "set_elicitation_handler", None)
        if callable(setter) and elicit_cb is not None:
            setter(elicit_cb)
        try:
            client.initialize()
        except Exception:
            try:
                client.close()
            except Exception:
                pass
            raise
        return client

    def _elicitation_callback(self, slug: str) -> Callable[[Mapping[str, Any]], Mapping[str, Any]] | None:
        handler = self.elicitation_handler
        if handler is None:
            return None
        return lambda params, s=slug, h=handler: h(s, params)

    def _run_pooled(
        self,
        config: McpServerConfig,
        secrets: Mapping[str, str],
        action: Callable[[Any], Any],
    ) -> Any:
        from .protocol import McpProtocolError
        from .session_pool import make_pool_key
        from .token_source import McpReauthRequired

        assert self._session_pool is not None
        elicit_cb = self._elicitation_callback(config.slug)
        pool_key = make_pool_key(
            user_id=self._user_id or config.user_id,
            config=config,
            workspace_root=self._workspace_root,
            secrets=secrets,
        )
        pooled = self._session_pool.acquire(
            pool_key,
            lambda: self._build_and_init_client(config, secrets, elicit_cb=elicit_cb),
            poolable=True,
            elicitation_handler=elicit_cb,
        )
        broken = False
        try:
            return action(pooled.client)
        except McpReauthRequired:
            broken = True
            raise
        except RuntimeError as error:
            if not isinstance(error, McpProtocolError):
                broken = True
            raise
        except Exception:
            broken = True
            raise
        finally:
            self._session_pool.release(pooled, broken=broken)

    def _with_session(self, config: McpServerConfig, secrets: Mapping[str, str], action: Callable[[Any], Any]) -> Any:
        from .protocol import McpProtocolError

        if self._session_pool is not None and not _is_browser_server(config):
            return self._run_pooled(config, secrets, action)

        key = self._session_key(config)
        with self._lock(key):
            try:
                client = self._session(config, secrets, key=key)
                return action(client)
            except RuntimeError as error:
                if not isinstance(error, McpProtocolError):
                    self._evict_session(key)
                raise

    def list_resources(self, server: str | None = None) -> list[dict[str, Any]]:
        """Every resource of the servers (or of one), each tagged with its server; a server that fails says why."""
        found: list[dict[str, Any]] = []
        for config, _tools, secrets in self._targets(server):
            try:
                items = self._with_session(config, secrets, lambda client: client.list_resources())
            except Exception as error:  # noqa: BLE001 - one server's failure is reported, the rest are listed
                found.append({"server": config.slug, "error": str(error)[:300]})
                continue
            found.extend({"server": config.slug, **item} for item in items)
        return found

    def read_resource(self, server: str, uri: str) -> tuple[Mapping[str, Any], ...]:
        bundle = self.find_server(server)
        if bundle is None:
            raise LookupError(f"no MCP server named {server!r}")
        config, _tools, secrets = bundle
        return self._with_session(config, secrets, lambda client: client.read_resource(uri))

    def get_prompt(self, server: str, prompt: str, words: Sequence[str]) -> str:
        """Run one of a server's prompts: ``words`` fill its arguments in order (the last one takes the rest)."""
        bundle = self.find_server(server)
        if bundle is None:
            raise LookupError(f"no MCP server named {server!r}")
        config, _tools, secrets = bundle
        known = self._with_session(config, secrets, lambda client: client.list_prompts())
        spec = next((item for item in known if item["name"] == prompt), None)
        if spec is None:
            raise LookupError(f"{config.display_name} has no prompt named {prompt!r}")
        names = [item["name"] for item in spec["arguments"]]
        values = list(words)
        if names and len(values) > len(names):
            values = [*values[: len(names) - 1], " ".join(values[len(names) - 1:])]
        arguments = dict(zip(names, values))
        missing = [item["name"] for item in spec["arguments"] if item["required"] and not arguments.get(item["name"])]
        if missing:
            raise ValueError(f"missing argument(s): {', '.join(missing)} (expected: {' '.join(names)})")
        messages = self._with_session(config, secrets, lambda client: client.get_prompt(prompt, arguments))
        return _render_prompt(messages)

    def _replace_tools(self, server_id: str, tools: tuple[McpToolDescriptor, ...]) -> None:
        self._bundles = [
            (config, self._apply_allowlist(config, tools) if config.server_id == server_id else old, secrets)
            for config, old, secrets in self._bundles
        ]

    def refresh_tools(self, server: str | None = None) -> list[dict[str, Any]]:
        """List the servers' tools again. A file server's list is replaced; Orin's own servers keep the approved list."""
        report: list[dict[str, Any]] = []
        for config, tools, secrets in self._targets(server):
            try:
                fresh = self._with_session(config, secrets, lambda client: client.list_tools())
            except Exception as error:  # noqa: BLE001
                report.append({"server": config.slug, "error": str(error)[:300]})
                continue
            before, after = {item.name for item in tools}, {item.name for item in fresh}
            entry: dict[str, Any] = {"server": config.slug, "added": sorted(after - before), "removed": sorted(before - after)}
            if config.origin == "orin":
                entry["applied"] = False
                entry["note"] = "Orin's own servers keep the tools the person approved; a change needs a new approval in Settings > MCP."
            else:
                self._replace_tools(config.server_id, tuple(fresh))
                entry["applied"] = True
            report.append(entry)
        return report

    def _follow_changes(self, config: McpServerConfig, client: Any) -> None:
        """A file server that announced new tools during a call gets its list replaced (Orin's own keep theirs)."""
        changed = getattr(client, "changed", None)
        if not changed or "tools" not in changed:
            return
        changed.discard("tools")
        if config.origin == "orin":
            return
        try:
            self._replace_tools(config.server_id, tuple(client.list_tools()))
        except Exception:  # noqa: BLE001 - the old list stays; RefreshMcpTools can try again
            pass

    def _lock(self, key: SessionKey | str) -> threading.Lock:
        normalized = self._normalize_key(key)
        with self._locks_guard:
            return self._locks.setdefault(normalized, threading.Lock())

    def _acquire_browser_slot(self, key: SessionKey, config: McpServerConfig) -> None:
        deadline = time.monotonic() + self._browser_slot_timeout
        with self._browser_cond:
            while key not in self._browser_keys and len(self._browser_keys) >= self._max_browser_sessions:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError(
                        f"Limite de {self._max_browser_sessions} sessões simultâneas de navegador atingido "
                        f"({config.display_name}). Use menos subagentes em paralelo com o navegador ou "
                        f"execute testes via `npx playwright test` (Too many concurrent browser sessions; "
                        f"use fewer subagents with the browser or run `npx playwright test`)."
                    )
                self._browser_cond.wait(timeout=remaining)
            self._browser_keys.add(key)

    def _release_browser_slot(self, key: SessionKey) -> None:
        with self._browser_cond:
            if key in self._browser_keys:
                self._browser_keys.discard(key)
                self._browser_cond.notify_all()

    def _session(self, config: McpServerConfig, secrets: Mapping[str, str], *, key: SessionKey | None = None) -> Any:
        resolved_key = key if key is not None else self._session_key(config)
        client = self._sessions.get(resolved_key)
        if client is None:
            is_browser = _is_browser_server(config)
            effective_config = _normalize_playwright_package(config) if is_browser else config
            acquired_profile_lock: tuple[str, str] | None = None
            started_cdp_manager: Any | None = None
            if is_browser:
                profile_dir: Path | None = None
                profile_id = (
                    derive_browser_profile_id(self._workspace_id, resolved_key[2])
                    if self._browser_profile_mode == "persistent"
                    else None
                )
                if self._browser_profile_mode == "persistent" and profile_id is not None:
                    owner_user = self._user_id or effective_config.user_id or "local"
                    profile_dir = browser_profiles_dir(owner_user) / profile_id
                    profile_dir.mkdir(parents=True, exist_ok=True)
                    if os.name != "nt":
                        try:
                            os.chmod(profile_dir, 0o700)
                        except OSError:
                            pass
                    acquired_profile_lock = _acquire_profile_lock(owner_user, profile_id)
                    effective_config = _with_persistent_profile_args(effective_config, profile_dir)
                elif resolved_key[1] is not None:
                    effective_config = _with_isolated_arg(effective_config)
                effective_config = _with_workspace_output(effective_config, resolved_key[2])
                try:
                    self._acquire_browser_slot(resolved_key, effective_config)
                except Exception:
                    if acquired_profile_lock is not None:
                        _release_profile_lock(acquired_profile_lock)
                    raise
                # R-67: launch managed Chromium with mandatory LocalValidatingProxy and
                # attach @playwright/mcp via --cdp-endpoint when running the real client
                # (or when a cdp_manager_factory is explicitly injected).
                use_cdp_manager = (
                    not _has_cdp_endpoint(effective_config)
                    and (self._cdp_manager_factory is not None or self._client_factory is build_client)
                )
                if use_cdp_manager:
                    from agentos.browser.cdp_manager import (
                        CdpBrowserManager,
                        cdp_manager_enabled,
                        find_chromium_executable,
                    )

                    if cdp_manager_enabled():
                        try:
                            if self._cdp_manager_factory is not None:
                                mgr = self._cdp_manager_factory(
                                    user_data_dir=profile_dir,
                                    config=effective_config,
                                )
                            elif find_chromium_executable() is not None:
                                mgr = CdpBrowserManager(
                                    user_data_dir=profile_dir,
                                    conversation_id=self._conversation_id if self._conversation_id != "default" else None,
                                    user_id=self._user_id or effective_config.user_id,
                                    handoff_store=self._handoff_store,
                                    snapshot_registry=self._snapshot_registry,
                                )
                            else:
                                # B-05 / R-67: NEVER fall back to launching @playwright/mcp without
                                # LocalValidatingProxy (would reopen SSRF against loopback/metadata).
                                raise RuntimeError(
                                    "Não foi possível iniciar o navegador seguro do agente: nenhum executável "
                                    "Chromium, Google Chrome ou Microsoft Edge foi encontrado para rodar sob "
                                    "proteção do proxy local (LocalValidatingProxy). Instale o Chrome/Edge ou "
                                    "configure ORIN_CHROMIUM_PATH."
                                )
                            if mgr is not None:
                                endpoint = mgr.start()
                                started_cdp_manager = mgr
                                effective_config = _with_cdp_endpoint(effective_config, endpoint)
                        except Exception:
                            if started_cdp_manager is not None:
                                try:
                                    started_cdp_manager.close()
                                except Exception:
                                    pass
                                started_cdp_manager = None
                            if acquired_profile_lock is not None:
                                _release_profile_lock(acquired_profile_lock)
                            self._release_browser_slot(resolved_key)
                            raise
            try:
                client = self._create_client(effective_config, secrets)
                setter = getattr(client, "set_elicitation_handler", None)
                if callable(setter) and self.elicitation_handler is not None:
                    handler = self.elicitation_handler
                    setter(lambda params, slug=effective_config.slug: handler(slug, params))
                try:
                    client.initialize()
                except Exception:
                    try:
                        client.close()
                    except Exception:
                        pass
                    raise
                self._sessions[resolved_key] = client
                if acquired_profile_lock is not None:
                    self._session_profile_locks[resolved_key] = acquired_profile_lock
                if started_cdp_manager is not None:
                    self._session_cdp_managers[resolved_key] = started_cdp_manager
            except Exception:
                if started_cdp_manager is not None:
                    try:
                        started_cdp_manager.close()
                    except Exception:
                        pass
                if acquired_profile_lock is not None:
                    _release_profile_lock(acquired_profile_lock)
                if is_browser:
                    self._release_browser_slot(resolved_key)
                raise
        return client

    def _evict_session(self, key: SessionKey | str) -> None:
        normalized = self._normalize_key(key)
        broken = self._sessions.pop(normalized, None)
        cdp_mgr = self._session_cdp_managers.pop(normalized, None)
        profile_lock = self._session_profile_locks.pop(normalized, None)
        if broken is not None:
            try:
                broken.close()
            except Exception:
                pass
        if cdp_mgr is not None:
            try:
                cdp_mgr.close()
            except Exception:
                pass
        if profile_lock is not None:
            _release_profile_lock(profile_lock)
        self._release_browser_slot(normalized)

    def release_agent(self, agent_id: str | None) -> None:
        """Close and remove any MCP sessions opened on behalf of ``agent_id``."""
        target = str(agent_id or "").strip()
        if not target or target == "main":
            return
        with self._locks_guard:
            candidate_keys = [
                key
                for key in set(self._sessions.keys()) | set(self._locks.keys())
                if key[1] == target
            ]
        for key in candidate_keys:
            with self._lock(key):
                self._evict_session(key)

    def _handler(self, config: McpServerConfig, secrets: Mapping[str, str], tool: McpToolDescriptor):
        def call(**arguments: Any) -> ToolOutcome:
            from .protocol import McpProtocolError
            from .token_source import McpReauthRequired

            payload = {"tool_kind": "mcp", "mcp_server": config.slug, "mcp_tool": tool.name}
            key = self._session_key(config)
            try:
                if self._session_pool is not None and not _is_browser_server(config):
                    def _exec(client: Any) -> Any:
                        res = client.call_tool(tool.name, arguments)
                        self._follow_changes(config, client)
                        return res

                    result = self._run_pooled(config, secrets, _exec)
                else:
                    with self._lock(key):
                        try:
                            client = self._session(config, secrets, key=key)
                            result = client.call_tool(tool.name, arguments)
                            self._follow_changes(config, client)
                        except McpReauthRequired:
                            self._evict_session(key)
                            raise
                        except RuntimeError as error:
                            if not isinstance(error, McpProtocolError):
                                self._evict_session(key)
                            raise
            except McpReauthRequired as error:
                from .file_servers import redact_secret_values
                message = redact_secret_values(str(error), secrets.values(), url=config.url)
                payload.update({
                    "mcp_reauth": {
                        "server_id": config.server_id,
                        "display_name": config.display_name,
                        "state": "reauth_required",
                        "oauth_start_url": f"/v1/mcp/servers/{config.server_id}/oauth/start",
                        "reason": message[:240],
                    }
                })
                return ToolOutcome("failed", message[:240], message[:MAX_MCP_RESULT_CHARS], payload, "MCP_REAUTH_REQUIRED")
            except (McpProtocolError, RuntimeError) as error:
                from .file_servers import redact_secret_values
                message = redact_secret_values(f"{config.display_name}: {error}", secrets.values(), url=config.url)
                return ToolOutcome("failed", message[:240], message[:MAX_MCP_RESULT_CHARS], payload, "MCP_UNAVAILABLE")
            text, images = _render(result.content)
            is_browser = _is_browser_server(config)
            if is_browser:
                # R-42 / R-20: apply the worker's in-memory secret masker to every browser tool output
                # BEFORE framing or returning to the LLM/database.
                masker = self._snapshot_registry.masker_for(self._conversation_id)
                text = masker.mask(text)
                if not result.is_error and tool.name == "browser_snapshot":
                    cdp_mgr = self._session_cdp_managers.get(key)
                    cdp_port = int(getattr(cdp_mgr, "cdp_port", 0) or 0) if cdp_mgr is not None else None
                    snap = self._snapshot_registry.record_snapshot(
                        self._conversation_id,
                        text,
                        cdp_port=cdp_port,
                    )
                    payload["snapshot_id"] = snap.snapshot_id
                    if snap.active_target_id:
                        payload["active_target_id"] = snap.active_target_id
                    if self._handoff_store is not None and self._conversation_id != "default":
                        try:
                            self._handoff_store.update_latest_snapshot_id(self._conversation_id, snap.snapshot_id)
                        except Exception:
                            pass
                    text = f"snapshot_id: {snap.snapshot_id}\n{text}" if text else f"snapshot_id: {snap.snapshot_id}"
            is_external = str(config.slug or "").strip().lower() not in INTERNAL_SAFE_MCP_SERVERS
            if result.is_error:
                summary = f"{config.display_name} recusou {tool.name}"
                missing = _MISSING_BROWSER.search(text or "")
                if missing is not None:
                    channel = missing.group(1)
                    summary = (f"{config.display_name}: o navegador '{channel}' não foi encontrado; "
                               "instale o Google Chrome ou configure o servidor com --browser msedge")
                    text = f"{text}\n\n{_missing_browser_hint(channel)}"
                final_text = text or "the server reported a tool error"
            else:
                summary = f"{config.display_name} · {tool.name}"
                final_text = text

            # B-01 / R-49: single framing + untrusted marker point for ALL external MCP returns,
            # including is_error=True (error text also comes from the external server).
            if is_external:
                final_text = frame_untrusted_content(
                    final_text,
                    source_label=f"MCP {config.display_name} ({tool.name})",
                    tag_prefix="mcp",
                )
                payload["untrusted_external"] = True

            if result.is_error:
                return ToolOutcome("failed", summary[:240], final_text, payload, "MCP_TOOL_ERROR")
            return ToolOutcome("succeeded", summary[:240], final_text, payload, None, images)

        return call


    def definitions(self) -> tuple[Any, ...]:
        from agentos.agentic.agent_tools import ToolDefinition, ToolPolicyHints

        built: list[ToolDefinition] = []
        for config, tools, secrets in self._bundles:
            trusted = _server_hints_trusted(config)
            for tool in tools:
                description = f"[{config.display_name}] {tool.description}".strip()[:MAX_DESCRIPTION_CHARS + 128]
                is_destructive = tool.destructive_hint is True
                effective_read_only = (tool.read_only_hint is True) and trusted and (not is_destructive)
                hints = ToolPolicyHints(
                    read_only=effective_read_only,
                    destructive=is_destructive,
                    idempotent=tool.idempotent_hint is True,
                    open_world=tool.open_world_hint is True,
                    mcp_trusted=trusted,
                )
                tags: list[str] = ["mcp", "readonly" if effective_read_only else "mutates"]
                if is_destructive:
                    tags.append("destructive")
                tags.append(f"mcp:{config.slug}")
                built.append(ToolDefinition(
                    qualified_tool_name(config.slug, tool.name),
                    description,
                    dict(tool.input_schema),
                    self._handler(config, secrets, tool),
                    "mcp",
                    read_only=effective_read_only,
                    policy_tags=tuple(tags),
                    max_result_size_chars=mcp_output_limit_chars(),
                    concurrency_safe=effective_read_only,
                    destructive=is_destructive,
                    policy_hints=hints,
                ))
        return tuple(built)

    def server_summaries(self) -> tuple[dict[str, Any], ...]:
        summaries: list[dict[str, Any]] = []
        for config, tools, _ in self._bundles:
            summaries.append({
                "slug": config.slug,
                "display_name": config.display_name,
                "tool_count": len(tools),
            })
        return tuple(summaries)

    def search_documents(self) -> tuple[Any, ...]:
        from .search import McpToolSearchDocument

        docs: list[McpToolSearchDocument] = []
        for config, tools, _ in self._bundles:
            for tool in tools:
                docs.append(
                    McpToolSearchDocument.from_descriptor(
                        server_slug=config.slug,
                        server_name=config.display_name,
                        descriptor=tool,
                    )
                )
        return tuple(docs)

    def search_tools(
        self,
        query: str = "",
        *,
        server: str | None = None,
        limit: int = 10,
        semantic_scorer: Any = None,
    ) -> list[Any]:
        from .search import McpToolSearchEngine

        engine = McpToolSearchEngine(self.search_documents(), semantic_scorer=semantic_scorer)
        return engine.search(query, server=server, limit=limit)

    def inspect_server(
        self,
        server: str,
        *,
        include_schemas: bool = False,
        offset: int = 0,
        limit: int = 200,
    ) -> dict[str, Any] | None:
        target = (server or "").strip().lower()
        if not target:
            return None
        matched_bundle = None
        for config, tools, secrets in self._bundles:
            if config.slug.lower() == target or config.display_name.lower() == target:
                matched_bundle = (config, tools, secrets)
                break
        if matched_bundle is None:
            for config, tools, secrets in self._bundles:
                if target in config.slug.lower() or target in config.display_name.lower():
                    matched_bundle = (config, tools, secrets)
                    break
        if matched_bundle is None:
            return None

        config, tools, _ = matched_bundle
        safe_offset = max(0, int(offset or 0))
        safe_limit = max(1, min(int(limit or 200), 500))
        page = tools[safe_offset : safe_offset + safe_limit]
        tool_items: list[dict[str, Any]] = []
        for tool in page:
            props = tool.input_schema.get("properties") if isinstance(tool.input_schema, Mapping) else {}
            req = tool.input_schema.get("required") if isinstance(tool.input_schema, Mapping) else ()
            entry: dict[str, Any] = {
                "name": tool.name,
                "qualified_name": qualified_tool_name(config.slug, tool.name),
                "description": tool.description,
                "parameters": list(props.keys()) if isinstance(props, Mapping) else [],
                "required": list(req) if isinstance(req, Sequence) and not isinstance(req, (str, bytes)) else [],
            }
            if include_schemas:
                entry["input_schema"] = dict(tool.input_schema)
            tool_items.append(entry)

        return {
            "slug": config.slug,
            "display_name": config.display_name,
            "transport": config.transport.value,
            "tool_count": len(tools),
            "offset": safe_offset,
            "limit": safe_limit,
            "returned_count": len(tool_items),
            "has_more": (safe_offset + safe_limit) < len(tools),
            "tools": tool_items,
        }

    def close(self) -> None:
        for client in list(self._sessions.values()):
            try:
                client.close()
            except Exception:  # closing must never fail a finished turn
                pass
        self._sessions.clear()
        for cdp_mgr in list(self._session_cdp_managers.values()):
            try:
                cdp_mgr.close()
            except Exception:
                pass
        self._session_cdp_managers.clear()
        for lock_key in list(self._session_profile_locks.values()):
            _release_profile_lock(lock_key)
        self._session_profile_locks.clear()
        self._snapshot_registry.clear_conversation(self._conversation_id)
        with self._browser_cond:
            self._browser_keys.clear()
            self._browser_cond.notify_all()


def _render_prompt(messages: Sequence[Mapping[str, Any]]) -> str:
    lines: list[str] = []
    for message in messages:
        content = message.get("content") if isinstance(message.get("content"), Mapping) else {}
        kind = str(content.get("type") or "")
        if kind == "text":
            body = str(content.get("text") or "")
        elif kind == "resource":
            resource = content.get("resource") if isinstance(content.get("resource"), Mapping) else {}
            body = str(resource.get("text") or resource.get("uri") or "")
        else:
            body = f"[{kind or 'unknown'} content]"
        lines.append(f"[{str(message.get('role') or 'user')[:20]}] {body}")
    text, _ = _bounded("\n\n".join(lines), 60_000)
    return text


def _render(content: Sequence[Mapping[str, Any]]) -> tuple[str, list[dict[str, str]]]:
    parts: list[str] = []
    images: list[dict[str, str]] = []
    for block in content:
        kind = str(block.get("type") or "")
        if kind == "text":
            parts.append(str(block.get("text") or ""))
        elif kind == "image" and len(images) < MAX_IMAGES_PER_CALL:
            images.append({"media_type": str(block.get("mimeType") or "image/png"), "data": str(block.get("data") or "")})
        elif kind == "resource":
            resource = block.get("resource") if isinstance(block.get("resource"), Mapping) else {}
            parts.append(str(resource.get("text") or resource.get("uri") or ""))
    text, _ = _bounded("\n".join(part for part in parts if part), MAX_MCP_RAW_RESULT_CHARS)
    return text, images


__all__ = [
    "BROWSER_PROFILE_ID_RE",
    "BROWSER_SERVER_MARKERS",
    "BROWSER_TIMEOUT_SECONDS",
    "Connector",
    "DEFAULT_BROWSER_SLOT_TIMEOUT_SECONDS",
    "MAX_BROWSER_SESSIONS",
    "MAX_MCP_RESULT_CHARS",
    "McpToolProvider",
    "PLAYWRIGHT_MCP_PACKAGE",
    "ServerBundle",
    "_is_browser_server",
    "browser_profiles_dir",
    "browser_user_hash",
    "build_client",
    "connector_for",
    "derive_browser_profile_id",
    "discover",
    "is_browser_profile_locked",
    "validate_browser_profile_id",
]

