"""Unified backend for CLI subscription provider detection, safe installation and guided login."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

SUPPORTED_CLI_PROVIDERS: tuple[str, ...] = (
    "claude-cli",
    "openai-codex",
    "google-antigravity",
)

_CLI_PROVIDER_ALIASES: dict[str, str] = {
    "codex-cli": "openai-codex",
    "antigravity-cli": "google-antigravity",
}

CLI_PROVIDER_METADATA: dict[str, dict[str, Any]] = {
    "claude-cli": {
        "orin_provider": "anthropic",
        "can_auto_install": True,
        "install_method": "npm",
        "npm_package": "@anthropic-ai/claude-code",
        "requires_code_paste": False,
        "requires_risk_ack": False,
        "login_command": "claude auth login",
        "manual_install_command": "npm install -g @anthropic-ai/claude-code",
        "download_url": "https://docs.anthropic.com/en/docs/claude-code/setup",
    },
    "openai-codex": {
        "orin_provider": "openai-codex",
        "can_auto_install": True,
        "install_method": "npm",
        "npm_package": "@openai/codex",
        "requires_code_paste": False,
        "requires_risk_ack": False,
        "login_command": "codex login",
        "manual_install_command": "npm install -g @openai/codex",
        "download_url": "https://developers.openai.com/codex/cli",
    },
    "google-antigravity": {
        "orin_provider": "google-antigravity",
        "can_auto_install": False,
        "install_method": "manual_download",
        "npm_package": None,
        "requires_code_paste": True,
        "requires_risk_ack": True,
        "login_command": "agy login",
        "manual_install_command": "https://antigravity.google",
        "download_url": "https://antigravity.google",
    },
}

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_URL_RE = re.compile(r"""https://[^\s"'<>]+""")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-~+/=]+")
_RAW_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_\-]{8,}|ghp_[A-Za-z0-9]{10,}|AIza[A-Za-z0-9_\-]{10,}"
    r"|ya29\.[A-Za-z0-9_\-.]{10,}"
    r"|eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,})"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(access_token|refresh_token|id_token|api_key|apikey|token|secret|password|authorization)"
    r"(\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
_PERMISSION_ERROR_RE = re.compile(
    r"(?i)\b(EACCES|EPERM)\b|permission denied|access is denied|operation not permitted"
)

_ANTIGRAVITY_FORBIDDEN_API_KEYS: frozenset[str] = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE",
    }
)


def normalize_cli_provider(provider: str) -> str:
    """Validate and canonicalize a CLI provider slug against the strict allowlist."""
    if not isinstance(provider, str):
        raise ValueError("unsupported cli provider")
    cleaned = provider.strip().lower()
    canonical = _CLI_PROVIDER_ALIASES.get(cleaned, cleaned)
    if canonical not in SUPPORTED_CLI_PROVIDERS:
        raise ValueError("unsupported cli provider")
    return canonical


def get_cli_provider_metadata(provider: str) -> dict[str, Any]:
    """Return fixed allowlisted metadata for ``provider``."""
    canonical = normalize_cli_provider(provider)
    return dict(CLI_PROVIDER_METADATA[canonical])


def _env_lookup_ci(env: Mapping[str, str], key: str) -> str | None:
    if key in env:
        val = env.get(key)
        return str(val) if val else None
    target = key.upper()
    for k, v in env.items():
        if str(k).upper() == target and v:
            return str(v)
    return None


def _is_windows() -> bool:
    return os.name == "nt"


def resolve_npm_binary(env: Mapping[str, str] | None = None) -> str | None:
    """Locate the `npm` executable safely across Windows, macOS and Linux."""
    source_env: Mapping[str, str] = os.environ if env is None else env
    path_arg = (
        os.environ.get("PATH")
        if env is None
        else (_env_lookup_ci(source_env, "PATH") or "")
    )

    if _is_windows():
        for name in ("npm.cmd", "npm.exe", "npm"):
            found = shutil.which(name, path=path_arg)
            if found:
                return str(Path(found))

        node_bin = shutil.which("node", path=path_arg)
        if node_bin:
            node_dir = Path(node_bin).parent
            for name in ("npm.cmd", "npm.exe", "npm"):
                cand = node_dir / name
                if cand.is_file():
                    return str(cand)

        candidates: list[Path] = []
        for env_key, sub in (
            ("PROGRAMFILES", ("nodejs", "npm.cmd")),
            ("PROGRAMFILES(X86)", ("nodejs", "npm.cmd")),
            ("LOCALAPPDATA", ("Programs", "nodejs", "npm.cmd")),
        ):
            base = _env_lookup_ci(source_env, env_key)
            if base:
                candidates.append(Path(base).joinpath(*sub))

        for cand in candidates:
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                continue
        return None

    found = shutil.which("npm", path=path_arg)
    if found:
        return str(Path(found))

    home_val = _env_lookup_ci(source_env, "HOME")
    home_path = Path(home_val) if home_val else Path.home()
    for cand in (
        Path("/opt/homebrew/bin/npm"),
        Path("/usr/local/bin/npm"),
        home_path / ".nvm" / "current" / "bin" / "npm",
    ):
        try:
            if cand.is_file():
                return str(cand)
        except OSError:
            continue
    return None


def _sanitize_cli_output(text: str | None, *, max_lines: int = 4) -> str | None:
    """Strip ANSI codes, redact secrets/tokens and return at most ``max_lines`` lines."""
    if not text:
        return None
    cleaned = _ANSI_ESCAPE_RE.sub("", str(text))
    cleaned = _BEARER_RE.sub("Bearer [redacted]", cleaned)
    cleaned = _RAW_SECRET_RE.sub("[redacted]", cleaned)
    cleaned = _KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[redacted]", cleaned)
    lines = [line.strip() for line in cleaned.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    non_empty = [line for line in lines if line]
    if not non_empty:
        return None
    selected = non_empty[-max(1, max_lines) :]
    joined = "\n".join(selected)
    if len(joined) > 600:
        joined = joined[:597] + "..."
    return joined


def _is_safe_email_value(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if (
        not cleaned
        or len(cleaned) > 254
        or "@" not in cleaned
        or any(ch.isspace() or ord(ch) < 32 for ch in cleaned)
    ):
        return None
    local_part, _, domain = cleaned.partition("@")
    if not local_part or not domain or "." not in domain:
        return None
    return cleaned


def _extract_email_from_jwt_payload(token: object) -> str | None:
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) < 2:
        return None
    try:
        import base64
        import json

        segment = parts[1]
        padded = segment + "=" * (-len(segment) % 4)
        decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(decoded.decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(payload, Mapping):
        return None
    profile_claim = payload.get("https://api.openai.com/profile")
    for candidate in (
        payload.get("email"),
        profile_claim.get("email") if isinstance(profile_claim, Mapping) else None,
    ):
        safe = _is_safe_email_value(candidate)
        if safe is not None:
            return safe
    return None


def extract_codex_email_safe(auth_path: Path) -> str | None:
    """Safely extract a non-secret email hint from Codex `auth.json` without exposing tokens."""
    try:
        import json

        if auth_path.stat().st_size > 1_048_576:
            return None
        raw = json.loads(auth_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(raw, Mapping):
        return None
    direct = _is_safe_email_value(raw.get("email"))
    if direct is not None:
        return direct
    tokens = raw.get("tokens")
    if isinstance(tokens, Mapping):
        safe_token_email = _is_safe_email_value(tokens.get("email"))
        if safe_token_email is not None:
            return safe_token_email
        for key in ("id_token", "access_token"):
            safe = _extract_email_from_jwt_payload(tokens.get(key))
            if safe is not None:
                return safe
    for key in ("id_token", "access_token"):
        safe = _extract_email_from_jwt_payload(raw.get(key))
        if safe is not None:
            return safe
    return None


def extract_claude_email_safe(payload: object) -> str | None:
    """Safely extract a non-secret email hint from `claude auth status` JSON output."""
    if not isinstance(payload, Mapping):
        return None
    for key in ("email", "accountEmail", "userEmail"):
        safe = _is_safe_email_value(payload.get(key))
        if safe is not None:
            return safe
    account = payload.get("account")
    if isinstance(account, Mapping):
        for key in ("email", "accountEmail"):
            safe = _is_safe_email_value(account.get(key))
            if safe is not None:
                return safe
    return None


def reset_all_cli_caches() -> None:
    """Invalidate all in-memory CLI status and onboarding probe caches."""
    try:
        from agentos.api.gateway import _reset_cli_status_cache

        _reset_cli_status_cache()
    except Exception:
        pass
    try:
        from agentos.providers.antigravity_cli.command import clear_antigravity_auth_caches

        clear_antigravity_auth_caches()
    except Exception:
        pass
    try:
        from agentos.api.onboarding_routes import invalidate_onboarding_cli_cache

        invalidate_onboarding_cli_cache()
    except Exception:
        pass


def _call_inspector(fn: Callable[..., dict[str, Any]]) -> dict[str, Any]:
    try:
        return dict(fn(include_email=True))
    except TypeError:
        return dict(fn())


def inspect_cli_setup_status(provider: str, *, refresh: bool = False) -> dict[str, Any]:
    """Passively inspect a CLI provider's installation and authentication status.

    Never launches an interactive browser OAuth flow.
    """
    canonical = normalize_cli_provider(provider)
    if refresh:
        reset_all_cli_caches()

    from agentos.api import gateway

    inspector_map: dict[str, Callable[..., dict[str, Any]]] = {
        "claude-cli": gateway._inspect_claude_cli_status,
        "openai-codex": gateway._inspect_codex_cli_status,
        "google-antigravity": gateway._inspect_antigravity_cli_status,
    }
    raw = _call_inspector(inspector_map[canonical])
    meta = CLI_PROVIDER_METADATA[canonical]
    raw_version = raw.get("version")
    raw_email = raw.get("email")

    return {
        "provider": canonical,
        "orin_provider": str(meta["orin_provider"]),
        "installed": bool(raw.get("installed", False)),
        "version": str(raw_version) if isinstance(raw_version, str) and raw_version else None,
        "supported": bool(raw.get("supported", False)),
        "authenticated": bool(raw.get("authenticated", False)),
        "email": str(raw_email) if isinstance(raw_email, str) and raw_email else None,
        "can_auto_install": bool(meta["can_auto_install"]),
        "install_method": str(meta["install_method"]),
        "requires_code_paste": bool(meta["requires_code_paste"]),
        "requires_risk_ack": bool(meta["requires_risk_ack"]),
        "login_command": str(meta["login_command"]),
        "manual_install_command": str(meta["manual_install_command"]),
        "download_url": str(meta["download_url"]),
        "npm_available": bool(resolve_npm_binary() is not None),
    }


def list_all_cli_setup_statuses(*, refresh: bool = False) -> dict[str, Any]:
    """Return passive status descriptors for every allowlisted CLI provider."""
    if refresh:
        reset_all_cli_caches()
    return {
        "items": [
            inspect_cli_setup_status(provider, refresh=False)
            for provider in SUPPORTED_CLI_PROVIDERS
        ]
    }


def install_cli_provider(
    provider: str,
    *,
    run_fn: Callable[..., Any] = subprocess.run,
    timeout: int = 240,
) -> dict[str, Any]:
    """Safely install an allowlisted CLI provider via `npm install -g` (never `shell=True`)."""
    canonical = normalize_cli_provider(provider)
    meta = CLI_PROVIDER_METADATA[canonical]
    current = inspect_cli_setup_status(canonical, refresh=False)

    if current["installed"] and current["supported"]:
        return {
            "ok": True,
            "provider": canonical,
            "already_installed": True,
            "detected_after": True,
            "requires_manual_download": False,
            "error_code": None,
            "message": "A ferramenta já está instalada e pronta neste computador.",
            "detail": None,
            "fallback_url": meta["download_url"],
            "manual_command": meta["manual_install_command"],
            "status": current,
        }

    if canonical == "google-antigravity" or not meta["can_auto_install"]:
        return {
            "ok": False,
            "provider": canonical,
            "already_installed": False,
            "detected_after": False,
            "requires_manual_download": True,
            "error_code": "manual_download_required",
            "message": (
                "O Antigravity CLI precisa ser baixado pelo instalador oficial "
                "no site do Google Antigravity."
            ),
            "detail": None,
            "fallback_url": "https://antigravity.google",
            "manual_command": "https://antigravity.google",
            "status": current,
        }

    npm_bin = resolve_npm_binary()
    if npm_bin is None:
        return {
            "ok": False,
            "provider": canonical,
            "already_installed": False,
            "detected_after": False,
            "requires_manual_download": False,
            "error_code": "npm_not_found",
            "message": (
                "Node.js (npm) não foi encontrado neste computador. "
                "Instale o Node.js oficial e tente novamente."
            ),
            "detail": None,
            "fallback_url": "https://nodejs.org/en/download",
            "manual_command": meta["manual_install_command"],
            "status": current,
        }

    npm_package = str(meta["npm_package"])
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    cmd = [npm_bin, "install", "-g", npm_package]

    try:
        completed = run_fn(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=False,
            creationflags=creationflags,
        )
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "provider": canonical,
            "already_installed": False,
            "detected_after": False,
            "requires_manual_download": False,
            "error_code": "install_timeout",
            "message": (
                "A instalação demorou mais do que o esperado e foi interrompida. "
                "Verifique sua conexão ou tente instalar manualmente."
            ),
            "detail": None,
            "fallback_url": meta["download_url"],
            "manual_command": meta["manual_install_command"],
            "status": current,
        }
    except OSError as exc:
        return {
            "ok": False,
            "provider": canonical,
            "already_installed": False,
            "detected_after": False,
            "requires_manual_download": False,
            "error_code": "install_failed",
            "message": (
                "Não foi possível iniciar o instalador npm. "
                "Tente executar o comando manual ou reinstalar o Node.js."
            ),
            "detail": _sanitize_cli_output(str(exc), max_lines=4),
            "fallback_url": meta["download_url"],
            "manual_command": meta["manual_install_command"],
            "status": current,
        }

    returncode = getattr(completed, "returncode", 1)
    if returncode != 0:
        raw_err = "\n".join(
            part
            for part in (
                getattr(completed, "stderr", None) or "",
                getattr(completed, "stdout", None) or "",
            )
            if part
        )
        detail = _sanitize_cli_output(raw_err, max_lines=4)
        if _PERMISSION_ERROR_RE.search(raw_err):
            message = (
                "A instalação falhou por falta de permissão na pasta global do npm. "
                "Execute o comando em um terminal com permissão ou ajuste o prefixo global do npm."
            )
        else:
            message = (
                "A instalação automática falhou. "
                "Você pode tentar novamente ou executar o comando de instalação manual."
            )
        return {
            "ok": False,
            "provider": canonical,
            "already_installed": False,
            "detected_after": False,
            "requires_manual_download": False,
            "error_code": "install_failed",
            "message": message,
            "detail": detail,
            "fallback_url": meta["download_url"],
            "manual_command": meta["manual_install_command"],
            "status": current,
        }

    reset_all_cli_caches()
    after = inspect_cli_setup_status(canonical, refresh=True)
    if after["installed"]:
        return {
            "ok": True,
            "provider": canonical,
            "already_installed": False,
            "detected_after": True,
            "requires_manual_download": False,
            "error_code": None,
            "message": "Ferramenta instalada com sucesso!",
            "detail": None,
            "fallback_url": meta["download_url"],
            "manual_command": meta["manual_install_command"],
            "status": after,
        }

    return {
        "ok": True,
        "provider": canonical,
        "already_installed": False,
        "detected_after": False,
        "requires_manual_download": False,
        "error_code": "binary_not_detected",
        "message": (
            "A instalação terminou, mas a ferramenta ainda não foi detectada neste computador. "
            "Clique em Verificar novamente."
        ),
        "detail": None,
        "fallback_url": meta["download_url"],
        "manual_command": meta["manual_install_command"],
        "status": after,
    }


def test_cli_provider(provider: str) -> dict[str, Any]:
    """Run a strictly passive diagnostic check on a CLI provider (never opens a browser)."""
    canonical = normalize_cli_provider(provider)
    status = inspect_cli_setup_status(canonical, refresh=True)

    if not status["installed"]:
        ok = False
        connected = False
        diagnosis_code = "not_installed"
        message = "A ferramenta ainda não está instalada neste computador."
    elif not status["supported"]:
        ok = False
        connected = False
        diagnosis_code = "unsupported_version"
        message = "A versão instalada precisa ser atualizada para funcionar com o Orin."
    elif not status["authenticated"]:
        ok = False
        connected = False
        diagnosis_code = "not_authenticated"
        message = "A ferramenta está instalada, mas você ainda precisa entrar na sua conta."
    else:
        ok = True
        connected = True
        diagnosis_code = "ready"
        message = "Tudo certo! Sua conta está conectada e pronta para uso."

    return {
        "ok": ok,
        "connected": connected,
        "provider": canonical,
        "diagnosis_code": diagnosis_code,
        "message": message,
        "status": status,
    }


# Prevent pytest from misidentifying this helper as a test function when imported directly.
test_cli_provider.__test__ = False  # type: ignore[attr-defined]


def _extract_safe_https_url(text: str) -> str | None:
    cleaned = _ANSI_ESCAPE_RE.sub("", text)
    match = _URL_RE.search(cleaned)
    if not match:
        return None
    url = match.group(0).rstrip(").,;]")
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return None
    return url


def _terminate_process_safely(proc: Any) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is not None:
            return
    except Exception:
        return
    try:
        proc.terminate()
    except Exception:
        pass
    try:
        proc.wait(timeout=2.0)
        return
    except Exception:
        pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def _resolve_provider_binary(provider: str) -> str | None:
    if provider == "claude-cli":
        from agentos.providers.claude_cli.command import resolve_claude_binary

        return resolve_claude_binary()
    if provider == "openai-codex":
        from agentos.providers.codex_cli.command import resolve_codex_binary

        return resolve_codex_binary()
    if provider == "google-antigravity":
        from agentos.providers.antigravity_cli.command import resolve_antigravity_binary

        return resolve_antigravity_binary()
    return None


def _build_login_command_and_env(provider: str, binary: str) -> tuple[list[str], dict[str, str], bool]:
    """Build the fixed, safe login argv and environment for an allowlisted CLI provider."""
    low = str(binary).lower()
    use_cmd_wrapper = os.name == "nt" and low.endswith((".cmd", ".bat"))
    comspec = os.environ.get("COMSPEC") or "cmd.exe"

    def _wrap(args: list[str]) -> list[str]:
        if use_cmd_wrapper:
            return [comspec, "/d", "/s", "/c", *args]
        return args

    if provider == "claude-cli":
        from agentos.providers.claude_cli.command import build_isolated_claude_env

        env = build_isolated_claude_env(os.environ)
        for key in list(env.keys()):
            if key.upper() in {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_API_KEY"}:
                env.pop(key, None)
        env["NO_COLOR"] = "1"
        return _wrap([binary, "auth", "login", "--claudeai"]), env, False

    if provider == "openai-codex":
        from agentos.providers.codex_cli.command import build_isolated_codex_env

        env = build_isolated_codex_env(os.environ)
        for key in list(env.keys()):
            if key.upper() in {"OPENAI_API_KEY", "CODEX_API_KEY"}:
                env.pop(key, None)
        env["NO_COLOR"] = "1"
        return _wrap([binary, "login"]), env, False

    if provider == "google-antigravity":
        # Preserve real host USERPROFILE/HOME and never force file token storage or quiet_profile.
        env = dict(os.environ)
        for key in list(env.keys()):
            if key.upper() in _ANTIGRAVITY_FORBIDDEN_API_KEYS:
                env.pop(key, None)
        env["NO_COLOR"] = "1"
        return _wrap([binary, "login", "--no-browser"]), env, True

    raise ValueError("unsupported cli provider")


@dataclass
class _CliLoginSession:
    session_id: str
    user_id: str
    provider: str
    proc: Any
    requires_code: bool
    created_monotonic: float
    expires_monotonic: float
    expires_at: datetime
    auth_url: str | None = None
    output_lines: list[str] = field(default_factory=list)
    line_lock: threading.Lock = field(default_factory=threading.Lock)

    def append_line(self, line: str) -> None:
        with self.line_lock:
            self.output_lines.append(line)
            if len(self.output_lines) > 200:
                del self.output_lines[: len(self.output_lines) - 200]
            if self.auth_url is None:
                found = _extract_safe_https_url(line)
                if found is not None:
                    self.auth_url = found

    def joined_output(self) -> str:
        with self.line_lock:
            return "".join(self.output_lines)

    def current_auth_url(self) -> str | None:
        with self.line_lock:
            return self.auth_url


class CliSetupLoginManager:
    """Thread-safe manager for explicit user-triggered CLI OAuth login sessions."""

    def __init__(
        self,
        *,
        ttl_seconds: float = 300.0,
        popen_factory: Callable[..., Any] | None = None,
        status_fn: Callable[..., dict[str, Any]] | None = None,
        resolve_binary_fn: Callable[[str], str | None] | None = None,
    ) -> None:
        self._ttl_seconds = float(ttl_seconds)
        self._popen_factory = popen_factory or subprocess.Popen
        self._status_fn = status_fn or inspect_cli_setup_status
        self._resolve_binary_fn = resolve_binary_fn or _resolve_provider_binary
        self._lock = threading.Lock()
        self._sessions: dict[str, _CliLoginSession] = {}

    def _check_status(self, provider: str, *, refresh: bool = False) -> dict[str, Any]:
        try:
            return dict(self._status_fn(provider, refresh=refresh))
        except TypeError:
            return dict(self._status_fn(provider))

    def _reap_expired_locked(self) -> list[_CliLoginSession]:
        now = time.monotonic()
        expired_ids = [
            sid
            for sid, sess in self._sessions.items()
            if now >= sess.expires_monotonic
        ]
        expired: list[_CliLoginSession] = []
        for sid in expired_ids:
            sess = self._sessions.pop(sid, None)
            if sess is not None:
                expired.append(sess)
        return expired

    def _terminate_sessions(self, sessions: list[_CliLoginSession]) -> None:
        for sess in sessions:
            _terminate_process_safely(sess.proc)

    def start_login(self, *, user_id: str, provider: str) -> dict[str, Any]:
        """Start an explicit interactive login process for ``provider``."""
        canonical = normalize_cli_provider(provider)
        status = self._check_status(canonical, refresh=True)

        if status.get("installed") and status.get("supported") and status.get("authenticated"):
            return {
                "session_id": "",
                "provider": canonical,
                "state": "completed",
                "auth_url": None,
                "requires_code": False,
                "authenticated": True,
                "expires_at": datetime.now(UTC).isoformat(),
                "message": "Conta já conectada.",
                "status": status,
            }

        if not status.get("installed"):
            raise ValueError("CLI is not installed on this machine")

        binary = self._resolve_binary_fn(canonical)
        if not binary:
            raise ValueError("CLI is not installed on this machine")

        cmd, env, requires_code = _build_login_command_and_env(canonical, binary)

        with self._lock:
            to_terminate = self._reap_expired_locked()
            # Close any previous session for the same (user_id, provider)
            for sid in list(self._sessions.keys()):
                existing = self._sessions[sid]
                if existing.user_id == user_id and existing.provider == canonical:
                    to_terminate.append(self._sessions.pop(sid))
        self._terminate_sessions(to_terminate)

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = self._popen_factory(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
            shell=False,
            creationflags=creationflags,
        )

        now_mono = time.monotonic()
        expires_at = datetime.fromtimestamp(time.time() + self._ttl_seconds, tz=UTC)
        session_id = f"clisetup_{uuid4().hex[:16]}"
        session = _CliLoginSession(
            session_id=session_id,
            user_id=user_id,
            provider=canonical,
            proc=proc,
            requires_code=requires_code,
            created_monotonic=now_mono,
            expires_monotonic=now_mono + self._ttl_seconds,
            expires_at=expires_at,
        )

        def _reader() -> None:
            stdout = getattr(proc, "stdout", None)
            if stdout is None:
                return
            try:
                while True:
                    chunk = stdout.readline()
                    if not chunk:
                        break
                    if isinstance(chunk, bytes):
                        decoded = chunk.decode("utf-8", errors="replace")
                    else:
                        decoded = str(chunk)
                    session.append_line(decoded)
            except Exception:
                pass

        threading.Thread(target=_reader, daemon=True).start()

        wait_seconds = 8.0 if requires_code else 2.0
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if session.current_auth_url() is not None:
                break
            if proc.poll() is not None:
                # Give reader thread a brief moment to drain buffered output.
                time.sleep(0.05)
                break
            time.sleep(0.1)

        auth_url = session.current_auth_url()
        rc = proc.poll()
        if rc is not None:
            reset_all_cli_caches()
            after_status = self._check_status(canonical, refresh=True)
            if after_status.get("authenticated"):
                return {
                    "session_id": session_id,
                    "provider": canonical,
                    "state": "completed",
                    "auth_url": auth_url,
                    "requires_code": requires_code,
                    "authenticated": True,
                    "expires_at": expires_at.isoformat(),
                    "message": "Conta conectada com sucesso!",
                    "status": after_status,
                }
            if rc != 0:
                err_detail = _sanitize_cli_output(session.joined_output(), max_lines=4)
                return {
                    "session_id": session_id,
                    "provider": canonical,
                    "state": "failed",
                    "auth_url": auth_url,
                    "requires_code": requires_code,
                    "authenticated": False,
                    "expires_at": expires_at.isoformat(),
                    "error": err_detail or f"Login exited with code {rc}",
                    "message": "Não foi possível iniciar o login. Tente novamente.",
                    "status": after_status,
                }

        with self._lock:
            self._sessions[session_id] = session

        state = "waiting_code" if requires_code else "waiting_browser"
        message = (
            "Abra o link de login e cole o código de autorização abaixo."
            if requires_code
            else "Complete o login no navegador para continuar."
        )
        return {
            "session_id": session_id,
            "provider": canonical,
            "state": state,
            "auth_url": auth_url,
            "requires_code": requires_code,
            "authenticated": False,
            "expires_at": expires_at.isoformat(),
            "message": message,
            "status": status,
        }

    def _get_owned_session_locked(
        self,
        *,
        user_id: str,
        provider: str,
        session_id: str,
    ) -> _CliLoginSession:
        sess = self._sessions.get(str(session_id or "").strip())
        if sess is None or sess.user_id != user_id or sess.provider != provider:
            raise KeyError("login session not found")
        return sess

    def poll_login(self, *, user_id: str, provider: str, session_id: str) -> dict[str, Any]:
        """Poll an active guided login session without ever launching a new OAuth flow."""
        canonical = normalize_cli_provider(provider)
        with self._lock:
            sess = self._get_owned_session_locked(
                user_id=user_id,
                provider=canonical,
                session_id=session_id,
            )
            expired = time.monotonic() >= sess.expires_monotonic
            if expired:
                self._sessions.pop(sess.session_id, None)

        if expired:
            _terminate_process_safely(sess.proc)
            status = self._check_status(canonical, refresh=False)
            return {
                "session_id": sess.session_id,
                "provider": canonical,
                "state": "expired",
                "auth_url": sess.current_auth_url(),
                "requires_code": sess.requires_code,
                "authenticated": False,
                "expires_at": sess.expires_at.isoformat(),
                "error": "Login session expired",
                "status": status,
            }

        status = self._check_status(canonical, refresh=True)
        if status.get("authenticated"):
            reset_all_cli_caches()
            with self._lock:
                self._sessions.pop(sess.session_id, None)
            _terminate_process_safely(sess.proc)
            return {
                "session_id": sess.session_id,
                "provider": canonical,
                "state": "completed",
                "auth_url": sess.current_auth_url(),
                "requires_code": sess.requires_code,
                "authenticated": True,
                "expires_at": sess.expires_at.isoformat(),
                "error": None,
                "status": status,
            }

        rc = sess.proc.poll()
        if rc is not None:
            with self._lock:
                self._sessions.pop(sess.session_id, None)
            if rc == 0:
                reset_all_cli_caches()
                rechecked = self._check_status(canonical, refresh=True)
                if rechecked.get("authenticated"):
                    return {
                        "session_id": sess.session_id,
                        "provider": canonical,
                        "state": "completed",
                        "auth_url": sess.current_auth_url(),
                        "requires_code": sess.requires_code,
                        "authenticated": True,
                        "expires_at": sess.expires_at.isoformat(),
                        "error": None,
                        "status": rechecked,
                    }
                return {
                    "session_id": sess.session_id,
                    "provider": canonical,
                    "state": "failed",
                    "auth_url": sess.current_auth_url(),
                    "requires_code": sess.requires_code,
                    "authenticated": False,
                    "expires_at": sess.expires_at.isoformat(),
                    "error": _sanitize_cli_output(sess.joined_output(), max_lines=4)
                    or "Login finished without authenticating.",
                    "status": rechecked,
                }
            return {
                "session_id": sess.session_id,
                "provider": canonical,
                "state": "failed",
                "auth_url": sess.current_auth_url(),
                "requires_code": sess.requires_code,
                "authenticated": False,
                "expires_at": sess.expires_at.isoformat(),
                "error": _sanitize_cli_output(sess.joined_output(), max_lines=4)
                or f"Login exited with code {rc}",
                "status": status,
            }

        return {
            "session_id": sess.session_id,
            "provider": canonical,
            "state": "waiting_code" if sess.requires_code else "waiting_browser",
            "auth_url": sess.current_auth_url(),
            "requires_code": sess.requires_code,
            "authenticated": False,
            "expires_at": sess.expires_at.isoformat(),
            "error": None,
            "status": status,
        }

    def complete_login(
        self,
        *,
        user_id: str,
        provider: str,
        session_id: str,
        code_or_url: str,
    ) -> dict[str, Any]:
        """Submit an authorization code or callback URL to an active login session's stdin."""
        canonical = normalize_cli_provider(provider)
        if not isinstance(code_or_url, str):
            raise ValueError("code_or_url must be a non-empty string")
        if "\r" in code_or_url or "\n" in code_or_url or "\x00" in code_or_url:
            raise ValueError("code_or_url must not contain line breaks or control characters")
        cleaned = code_or_url.strip()
        if not cleaned:
            raise ValueError("code_or_url must not be empty")

        # For callback URLs containing ?code=..., extract the code for CLIs expecting the code.
        to_write = cleaned
        if canonical == "google-antigravity" and cleaned.startswith(("http://", "https://")):
            parsed = urlparse(cleaned)
            codes = parse_qs(parsed.query).get("code")
            if codes and codes[0].strip():
                to_write = codes[0].strip()

        with self._lock:
            sess = self._get_owned_session_locked(
                user_id=user_id,
                provider=canonical,
                session_id=session_id,
            )

        stdin = getattr(sess.proc, "stdin", None)
        if stdin is None:
            raise ValueError("login session does not accept stdin input")

        line_bytes = (to_write + "\n").encode("utf-8")
        try:
            try:
                stdin.write(line_bytes)
            except TypeError:
                stdin.write(to_write + "\n")
            stdin.flush()
        except Exception as exc:
            with self._lock:
                self._sessions.pop(sess.session_id, None)
            _terminate_process_safely(sess.proc)
            status = self._check_status(canonical, refresh=True)
            return {
                "session_id": sess.session_id,
                "provider": canonical,
                "state": "failed",
                "authenticated": bool(status.get("authenticated")),
                "error": _sanitize_cli_output(str(exc), max_lines=4)
                or "Failed to send authorization code.",
                "status": status,
            }

        deadline = time.monotonic() + 15.0
        authenticated = False
        status: dict[str, Any] = {}
        while time.monotonic() < deadline:
            rc = sess.proc.poll()
            if rc is not None:
                break
            status = self._check_status(canonical, refresh=True)
            if status.get("authenticated"):
                authenticated = True
                break
            time.sleep(0.25)

        reset_all_cli_caches()
        status = self._check_status(canonical, refresh=True)
        authenticated = bool(status.get("authenticated"))

        with self._lock:
            self._sessions.pop(sess.session_id, None)
        _terminate_process_safely(sess.proc)

        if authenticated:
            return {
                "session_id": sess.session_id,
                "provider": canonical,
                "state": "completed",
                "authenticated": True,
                "error": None,
                "status": status,
            }

        error = _sanitize_cli_output(sess.joined_output(), max_lines=4)
        if not error:
            rc = sess.proc.poll()
            error = (
                f"Login exited with code {rc}"
                if rc is not None and rc != 0
                else "Não foi possível confirmar a autenticação com o código informado."
            )
        return {
            "session_id": sess.session_id,
            "provider": canonical,
            "state": "failed",
            "authenticated": False,
            "error": error,
            "status": status,
        }

    def cancel_login(self, *, user_id: str, provider: str, session_id: str) -> bool:
        """Cancel and terminate an active login session owned by ``user_id``."""
        canonical = normalize_cli_provider(provider)
        with self._lock:
            sess = self._get_owned_session_locked(
                user_id=user_id,
                provider=canonical,
                session_id=session_id,
            )
            self._sessions.pop(sess.session_id, None)
        _terminate_process_safely(sess.proc)
        return True

    def shutdown(self) -> None:
        """Terminate all active login child processes."""
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        self._terminate_sessions(sessions)


_CLI_SETUP_LOGIN_MANAGER = CliSetupLoginManager()


def get_cli_setup_login_manager() -> CliSetupLoginManager:
    """Return the process-wide guided CLI login manager singleton."""
    return _CLI_SETUP_LOGIN_MANAGER


__all__ = [
    "CLI_PROVIDER_METADATA",
    "SUPPORTED_CLI_PROVIDERS",
    "CliSetupLoginManager",
    "get_cli_provider_metadata",
    "get_cli_setup_login_manager",
    "inspect_cli_setup_status",
    "install_cli_provider",
    "list_all_cli_setup_statuses",
    "normalize_cli_provider",
    "reset_all_cli_caches",
    "resolve_npm_binary",
    "test_cli_provider",
]
