"""Strict input validation, secret redaction and safe SSH argv construction for CLI accounts."""
from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse

from .models import (
    ACCOUNT_KINDS,
    DEFAULT_CONNECT_TIMEOUT_S,
    SUPPORTED_CLI_ACCOUNT_PROVIDERS,
    SshRouteSpec,
)

_SAFE_SSH_HOST_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._:\-]{0,254}\Z")
_SAFE_SSH_USER_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._\-]{0,63}\Z")
_SAFE_ROUTE_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._\-]{0,63}\Z")
_SAFE_ACCOUNT_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{1,64}\Z")
_ALLOWED_PROXY_SCHEMES: frozenset[str] = frozenset({"http", "https", "socks5", "socks5h"})
_FORBIDDEN_SHELL_CHARS: frozenset[str] = frozenset({"\n", "\r", "\x00", ";", "&", "|", "`", "$"})
_PROXY_URL_WITH_CREDS_RE = re.compile(
    r"(?i)\b(?:https?|socks5h?)://[^\s\"'<>@]+@[^\s\"'<>]+"
)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def normalize_cli_account_provider(value: object) -> str:
    cleaned = str(value or "").strip().lower()
    if cleaned not in SUPPORTED_CLI_ACCOUNT_PROVIDERS:
        raise ValueError(f"unsupported CLI account provider: {cleaned or '<empty>'}")
    return cleaned


def validate_account_kind(value: object) -> str:
    cleaned = str(value or "").strip().lower()
    if cleaned not in ACCOUNT_KINDS:
        raise ValueError(
            f"invalid account_kind {cleaned!r}; expected one of {sorted(ACCOUNT_KINDS)}"
        )
    return cleaned


def validate_label(value: object) -> str:
    cleaned = str(value or "").strip()
    if not cleaned or len(cleaned) > 120 or _has_control_chars(cleaned):
        raise ValueError("account label must be 1..120 printable characters")
    return cleaned


def validate_ssh_host(value: object, *, field_name: str = "ssh_host") -> str:
    raw = str(value or "").strip()
    if not raw or raw.startswith("-") or not _SAFE_SSH_HOST_RE.fullmatch(raw):
        raise ValueError(f"invalid {field_name}: must be a hostname, IP, or SSH config alias")
    return raw


def validate_ssh_user(value: object) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if raw.startswith("-") or not _SAFE_SSH_USER_RE.fullmatch(raw):
        raise ValueError("invalid ssh_user")
    return raw


def validate_ssh_port(value: object) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("invalid ssh_port")
    try:
        port = int(str(value).strip())
    except ValueError as exc:
        raise ValueError("invalid ssh_port") from exc
    if port < 1 or port > 65535:
        raise ValueError("ssh_port must be between 1 and 65535")
    return port


def validate_connect_timeout(value: object, *, default: int = DEFAULT_CONNECT_TIMEOUT_S) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError("invalid connect_timeout_s")
    try:
        timeout = int(str(value).strip())
    except ValueError as exc:
        raise ValueError("invalid connect_timeout_s") from exc
    return max(2, min(30, timeout))


def validate_remote_path(value: object, *, field_name: str, required: bool = False) -> str | None:
    if value is None:
        if required:
            raise ValueError(f"{field_name} is required")
        return None
    raw = str(value).strip()
    if not raw:
        if required:
            raise ValueError(f"{field_name} is required")
        return None
    if (
        len(raw) > 512
        or raw.startswith("-")
        or _has_control_chars(raw)
        or any(ch in _FORBIDDEN_SHELL_CHARS for ch in raw)
    ):
        raise ValueError(f"invalid {field_name}")
    return raw


def validate_proxy_url(value: object) -> str | None:
    """Validate an optional HTTP/HTTPS/SOCKS5 proxy URL."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    if len(raw) > 1024 or _has_control_chars(raw) or any(ch.isspace() for ch in raw):
        raise ValueError("invalid proxy_url")
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in _ALLOWED_PROXY_SCHEMES:
        raise ValueError("proxy_url scheme must be http, https, socks5, or socks5h")
    if not parsed.hostname:
        raise ValueError("proxy_url must include a host")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("proxy_url has an invalid port") from exc
    return raw


def mask_proxy_url(value: str | None) -> str | None:
    """Mask proxy credentials so passwords are never returned in API responses or logs."""
    if not value:
        return None
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.hostname:
        return "***"
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    port = f":{parsed.port}" if parsed.port is not None else ""
    if parsed.username is not None or parsed.password is not None:
        return f"{parsed.scheme}://***@{host}{port}"
    return f"{parsed.scheme}://{host}{port}"


def redact_proxy_urls_in_text(value: str | None) -> str | None:
    """Redact credentials inside any proxy URLs embedded in error or health strings."""
    if value is None:
        return None
    text = str(value)
    if not text:
        return text
    return _PROXY_URL_WITH_CREDS_RE.sub(
        lambda m: mask_proxy_url(m.group(0)) or "***",
        text,
    )


def redact_proxy_urls_in_data(value: Any) -> Any:
    """Recursively redact embedded proxy URL credentials in JSON-serializable structures."""
    if isinstance(value, str):
        return redact_proxy_urls_in_text(value)
    if isinstance(value, dict):
        return {k: redact_proxy_urls_in_data(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_proxy_urls_in_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_proxy_urls_in_data(item) for item in value)
    return value


def _orin_data_dir() -> Path:
    env_dir = str(os.getenv("ORIN_DATA_DIR") or "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    try:
        from agentos.installation import orin_paths

        paths = orin_paths()
        data = getattr(paths, "data", None) or getattr(paths, "data_dir", None)
        if data is not None:
            return Path(data)
    except Exception:  # noqa: BLE001 - safe fallback in isolated unit tests
        pass
    return Path.home() / ".orin"


def _legacy_isolated_profile_dir(provider: str, account_id: str) -> Path:
    """Return the legacy profile dir derived by PR #6 before `orin_paths().data` was fixed."""
    norm_provider = normalize_cli_account_provider(provider)
    clean_id = str(account_id or "").strip()
    if not clean_id or not _SAFE_ACCOUNT_ID_RE.fullmatch(clean_id):
        raise ValueError("invalid account_id for isolated profile_dir")
    return Path.home() / ".orin" / "cli-accounts" / norm_provider / clean_id


def _check_no_symlinks_under(base: Path, target: Path) -> None:
    """Reject symlinks on `target` itself or any path component strictly below `base`."""
    if target.is_symlink():
        raise ValueError("local_isolated profile_dir must not be a symlink")
    base_norm = os.path.normcase(os.path.abspath(str(base)))
    base_resolved_norm = os.path.normcase(os.path.abspath(str(base.resolve())))
    cur = target
    seen: set[str] = set()
    while True:
        cur_abs = os.path.normcase(os.path.abspath(str(cur)))
        if cur_abs in seen or cur_abs in {base_norm, base_resolved_norm}:
            break
        seen.add(cur_abs)
        if cur.is_symlink():
            raise ValueError("local_isolated profile_dir must not traverse a symlink")
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def default_isolated_profile_dir(provider: str, account_id: str) -> Path:
    """Return a dedicated isolated profile directory inside Orin's data directory."""
    norm_provider = normalize_cli_account_provider(provider)
    clean_id = str(account_id or "").strip()
    if not clean_id or not _SAFE_ACCOUNT_ID_RE.fullmatch(clean_id):
        raise ValueError("invalid account_id for isolated profile_dir")
    base = _orin_data_dir()
    return base / "cli-accounts" / norm_provider / clean_id


def validate_isolated_profile_dir(
    value: object,
    *,
    provider: str | None = None,
    account_id: str | None = None,
    require_exact: bool = False,
    allow_legacy: bool = False,
) -> str:
    """Ensure an isolated local profile path is not a symlink and stays within its managed folder."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 512 or raw.startswith("-") or _has_control_chars(raw):
        raise ValueError("invalid profile_dir")
    raw_path = Path(raw).expanduser()
    if raw_path.is_symlink():
        raise ValueError("local_isolated profile_dir must not be a symlink")
    resolved = raw_path.resolve()
    home_resolved = Path.home().resolve()
    if resolved == home_resolved:
        raise ValueError(
            "local_isolated profile_dir must be a dedicated folder, not the default user home directory"
        )
    if resolved == (home_resolved / ".gemini") or resolved == (home_resolved / ".gemini" / "antigravity-cli"):
        raise ValueError(
            "local_isolated profile_dir must not overlap the default ~/.gemini directory"
        )
    if provider is not None or account_id is not None:
        if not provider or not account_id:
            raise ValueError("both provider and account_id are required to validate a managed profile_dir")
        expected = default_isolated_profile_dir(provider, account_id)
        base = _orin_data_dir()
        candidates: list[tuple[Path, Path]] = [(base, expected)]
        if allow_legacy:
            legacy_expected = _legacy_isolated_profile_dir(provider, account_id)
            legacy_base = Path.home() / ".orin"
            if legacy_expected.resolve() != expected.resolve():
                candidates.append((legacy_base, legacy_expected))

        matched_base: Path | None = None
        matched_expected: Path | None = None
        relative_match = False
        for cand_base, cand_expected in candidates:
            cand_expected_resolved = cand_expected.resolve()
            if resolved.is_relative_to(cand_expected_resolved):
                relative_match = True
                if not require_exact or resolved == cand_expected_resolved:
                    matched_base = cand_base
                    matched_expected = cand_expected
                    break

        if matched_base is not None and matched_expected is not None:
            _check_no_symlinks_under(matched_base, matched_expected)
            _check_no_symlinks_under(matched_base, raw_path)
            return str(resolved)

        _check_no_symlinks_under(base, expected)
        _check_no_symlinks_under(base, raw_path)
        if require_exact and relative_match:
            raise ValueError(
                "local_isolated profile_dir must exactly match the managed account directory"
            )
        raise ValueError(
            "local_isolated profile_dir must stay within the managed account directory"
        )
    return str(resolved)


def validate_account_config(
    account_kind: str,
    raw_config: dict[str, Any] | None,
    *,
    provider: str,
    account_id: str,
) -> dict[str, Any]:
    """Validate and normalize the non-secret JSON configuration for an account kind."""
    cfg = dict(raw_config or {})
    if account_kind == "local_default":
        return {}

    if account_kind == "local_isolated":
        # Always ignore any client-supplied profile_dir and derive strictly from (provider, account_id).
        derived = default_isolated_profile_dir(provider, account_id)
        profile_dir = validate_isolated_profile_dir(
            str(derived),
            provider=provider,
            account_id=account_id,
            require_exact=True,
        )
        return {"profile_dir": profile_dir}

    if account_kind == "ssh_remote":
        ssh_host = validate_ssh_host(cfg.get("ssh_host"), field_name="ssh_host")
        ssh_user = validate_ssh_user(cfg.get("ssh_user"))
        ssh_port = validate_ssh_port(cfg.get("ssh_port"))
        connect_timeout_s = validate_connect_timeout(cfg.get("connect_timeout_s"))
        route_label = str(cfg.get("route_label") or ssh_host).strip()[:120] or ssh_host
        remote_home = validate_remote_path(
            cfg.get("remote_home") or "~/.orin-cli-accounts/antigravity",
            field_name="remote_home",
            required=True,
        )
        remote_binary = validate_remote_path(
            cfg.get("remote_binary") or "agy",
            field_name="remote_binary",
            required=True,
        )
        raw_fallbacks = cfg.get("fallback_routes") or []
        if not isinstance(raw_fallbacks, list) or len(raw_fallbacks) > 5:
            raise ValueError("fallback_routes must be a list of at most 5 SSH routes")
        fallbacks: list[dict[str, Any]] = []
        for idx, item in enumerate(raw_fallbacks):
            if not isinstance(item, dict):
                raise ValueError("each fallback route must be an object")
            fb_host = validate_ssh_host(item.get("ssh_host"), field_name="fallback_routes.ssh_host")
            fb_user = validate_ssh_user(item.get("ssh_user"))
            fb_port = validate_ssh_port(item.get("ssh_port"))
            fb_timeout = validate_connect_timeout(item.get("connect_timeout_s"), default=8)
            raw_name = str(item.get("name") or f"fallback-{idx + 1}").strip()
            if not _SAFE_ROUTE_NAME_RE.fullmatch(raw_name):
                raw_name = f"fallback-{idx + 1}"
            fb_label = str(item.get("label") or fb_host).strip()[:120] or fb_host
            fallbacks.append(
                {
                    "name": raw_name,
                    "label": fb_label,
                    "ssh_host": fb_host,
                    "ssh_port": fb_port,
                    "ssh_user": fb_user,
                    "connect_timeout_s": fb_timeout,
                }
            )
        return {
            "ssh_host": ssh_host,
            "ssh_user": ssh_user,
            "ssh_port": ssh_port,
            "route_label": route_label,
            "connect_timeout_s": connect_timeout_s,
            "remote_home": remote_home,
            "remote_binary": remote_binary,
            "fallback_routes": fallbacks,
        }

    raise ValueError(f"unsupported account_kind: {account_kind}")


def build_ssh_base_argv(
    route: SshRouteSpec,
    *,
    reverse_forwards: tuple[tuple[int, int], ...] = (),
    batch_mode: bool = True,
) -> list[str]:
    """Construct a safe ``ssh`` argv list (never uses a shell, rejects option injection)."""
    host = validate_ssh_host(route.ssh_host)
    user = validate_ssh_user(route.ssh_user)
    port = validate_ssh_port(route.ssh_port)
    timeout = validate_connect_timeout(route.connect_timeout_s)

    argv: list[str] = [
        "ssh",
        "-T",
        "-o",
        f"BatchMode={'yes' if batch_mode else 'no'}",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f"ConnectTimeout={timeout}",
        "-o",
        "ServerAliveInterval=30",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "TCPKeepAlive=yes",
    ]
    if port is not None:
        argv.extend(["-p", str(port)])
    if reverse_forwards:
        argv.extend(["-o", "ExitOnForwardFailure=yes"])
        for remote_port, local_port in reverse_forwards:
            if not (1024 <= remote_port <= 65535 and 1 <= local_port <= 65535):
                raise ValueError("invalid reverse port forwarding range")
            argv.extend(["-R", f"127.0.0.1:{remote_port}:127.0.0.1:{local_port}"])

    target = f"{user}@{host}" if user else host
    argv.append(target)
    return argv


def extract_oauth_code(code_or_url: str) -> str:
    """Accept either a raw OAuth authorization code or the full callback URL."""
    raw = str(code_or_url or "").strip()
    if not raw or _has_control_chars(raw):
        raise ValueError("authorization code is required")
    if raw.startswith(("http://", "https://")):
        parsed = urlparse(raw)
        from urllib.parse import parse_qs

        codes = parse_qs(parsed.query).get("code")
        if codes and codes[0].strip():
            return codes[0].strip()
        raise ValueError("callback URL does not contain a 'code' query parameter")
    return raw
