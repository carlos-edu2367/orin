"""Isolated process environment builder for agent shell, verification, diagnostics and preview servers (R-04)."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from fnmatch import fnmatchcase
import os
from pathlib import Path
import re
from typing import Literal

ShellEnvPolicy = Literal["denylist", "allowlist", "inherit"]

VALID_SHELL_ENV_POLICIES: tuple[ShellEnvPolicy, ...] = ("denylist", "allowlist", "inherit")
DEFAULT_SHELL_ENV_POLICY: ShellEnvPolicy = "denylist"

# Explicit allowlist of ORIN_* variables that an agent shell genuinely needs.
# All other ORIN_* variables (tokens, user/data dirs, encryption keys, internal flags) are stripped.
ALLOWED_ORIN_SHELL_VARS: frozenset[str] = frozenset({"ORIN_PROJECT_DIR"})

# Built-in exception for the `auth` segment rule: socket path needed by git over SSH, never a credential.
ALLOWED_AUTH_SHELL_VARS: frozenset[str] = frozenset({"SSH_AUTH_SOCK"})

# Built-in exact non-secret variable names exempted from single-segment name rules (e.g. POSIX `PWD` working dir).
_BUILTIN_NON_SECRET_EXACT_UPPER: frozenset[str] = frozenset(
    {
        *ALLOWED_ORIN_SHELL_VARS,
        *ALLOWED_AUTH_SHELL_VARS,
        "PWD",
    }
)

# Exact lowercase segments (split by _, -, ., :, /) that identify credential/secret variable names.
# Similar but distinct words (author, tokens, tokenizers, passthrough, pathext, bypass) do NOT match.
SECRET_ENV_SEGMENTS: frozenset[str] = frozenset(
    {
        "secret",
        "secrets",
        "token",
        "password",
        "passwd",
        "passphrase",
        "pat",
        "pwd",
        "pass",
        "pgpass",
        "pgpassword",
        "pgpassfile",
        "credential",
        "credentials",
        "apikey",
        "auth",
        "oauth",
        "authorization",
        "authtoken",
        "bearer",
        "jwt",
        "cookie",
        "cookies",
        "dsn",
        "privatekey",
        "sessionkey",
    }
)

# Adjacent lowercase segment pairs that identify credential/secret variable names.
SECRET_ENV_SEGMENT_PAIRS: frozenset[tuple[str, str]] = frozenset(
    {
        ("api", "key"),
        ("access", "key"),
        ("secret", "key"),
        ("private", "key"),
        ("master", "key"),
        ("encryption", "key"),
        ("signing", "key"),
        ("hmac", "key"),
        ("session", "key"),
        ("license", "key"),
        ("ssh", "key"),
        ("service", "role"),
        ("client", "secret"),
        ("connection", "string"),
        ("webhook", "url"),
        ("database", "url"),
        ("database", "uri"),
        ("redis", "url"),
        ("redis", "uri"),
        ("mongodb", "uri"),
        ("mongodb", "url"),
        ("mongo", "url"),
        ("mongo", "uri"),
        ("amqp", "url"),
        ("amqp", "uri"),
        ("rabbitmq", "url"),
        ("rabbitmq", "uri"),
        ("mysql", "url"),
        ("mysql", "uri"),
        ("postgres", "url"),
        ("postgres", "uri"),
        ("postgresql", "url"),
        ("postgresql", "uri"),
        ("broker", "url"),
        ("broker", "uri"),
    }
)

# Case-insensitive prefixes stripped by default (ORIN_* respects ALLOWED_ORIN_SHELL_VARS).
SECRET_ENV_PREFIXES: tuple[str, ...] = (
    "ANTHROPIC_",
    "OPENAI_",
    "AGENTOS_",
    "ORIN_",
)

SECRET_ENV_EXACT_UPPER: frozenset[str] = frozenset({"APP_MASTER_KEY"})

# Known credential/token prefixes checked against any variable value regardless of variable name.
# Short prefixes (`sk-`, `AKIA`, `ASIA`, `SG.`, `npm_`, `pypi-`, `hf_`, `gsk_`, `sbp_`) use structured
# regexes below with realistic minimum lengths to avoid false positives on benign values such as
# `LANG=sk-SK.UTF-8`, `REGION=ASIA`, or `npm_package_name=npm_starter`.
SECRET_VALUE_PREFIXES: tuple[str, ...] = (
    "sk-ant-",
    "sk_live_",
    "sk_test_",
    "rk_live_",
    "rk_test_",
    "whsec_",
    "ghp_",
    "gho_",
    "ghs_",
    "ghu_",
    "ghr_",
    "github_pat_",
    "glpat-",
    "dckr_pat_",
    "xoxb-",
    "xoxp-",
    "xapp-",
    "AIza",
    "AGE-SECRET-KEY-",
)

_ENV_SEGMENT_SPLIT_RE = re.compile(r"[_.\-:/]+")
_PEM_HEADER_RE = re.compile(r"-----BEGIN\b", re.IGNORECASE)
_AUTH_HEADER_RE = re.compile(
    r"^(?:authorization:\s*)?(?:basic|bearer|token)\s+[A-Za-z0-9+/=._~-]{16,}$",
    re.IGNORECASE,
)
_URL_PASSWORD_CREDENTIAL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s/@:]*:[^\s/@]+@")
_HTTP_TOKEN_USERINFO_RE = re.compile(r"https?://[^\s/@:]{20,}@", re.IGNORECASE)
_SK_TOKEN_VALUE_RE = re.compile(r"^sk-[A-Za-z0-9_-]{12,}$")
_SHORT_PREFIX_TOKEN_VALUE_RE = re.compile(
    r"^(?:npm_[A-Za-z0-9]{16,}|pypi-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{16,}|gsk_[A-Za-z0-9]{16,}|sbp_[A-Za-z0-9]{16,})$"
)
_AWS_KEY_VALUE_RE = re.compile(r"^(?:AKIA|ASIA)[0-9A-Z]{16}\b")
_SENDGRID_VALUE_RE = re.compile(r"^SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}")
_JWT_VALUE_RE = re.compile(r"^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")

# Retained for inspection/documentation of default provider/internal denylist prefixes.
SECRET_ENV_PATTERNS: tuple[str, ...] = (
    "ANTHROPIC_*",
    "OPENAI_*",
    "AGENTOS_*",
    "ORIN_*",
    "APP_MASTER_KEY",
    "PGPASSWORD",
    "PGPASS",
    "PGPASSFILE",
    "MYSQL_PWD",
    "DATABASE_URL",
    "DATABASE_URI",
    "REDIS_URL",
    "REDIS_URI",
    "MONGODB_URI",
    "MONGO_URL",
    "AMQP_URL",
    "RABBITMQ_URL",
    "MYSQL_URL",
)

WINDOWS_PLATFORM_EXACT_UPPER: frozenset[str] = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "COMSPEC",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMFILES(ARM)",
        "PROGRAMW6432",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "COMMONPROGRAMW6432",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_ARCHITEW6432",
        "PROCESSOR_IDENTIFIER",
        "PROCESSOR_LEVEL",
        "PROCESSOR_REVISION",
        "OS",
    }
)

# Essential platform variables (exact names) and built-in Orin/user path variables that MUST NEVER
# pass through built-in secret name or value filters (so directory names like `Basic Tools` in
# PATH/USERPROFILE/TEMP/ORIN_PROJECT_DIR can never break CLIs).
_EXEMPT_PLATFORM_AND_PATH_UPPER: frozenset[str] = frozenset(
    {
        *WINDOWS_PLATFORM_EXACT_UPPER,
        "HOME",
        "TMPDIR",
        "PWD",
        "OLDPWD",
        *_BUILTIN_NON_SECRET_EXACT_UPPER,
    }
)


class _EnvMap:
    """Case-aware environment map preserving first-seen key spelling without duplicates on Windows."""

    __slots__ = ("_ci", "_entries")

    def __init__(self, *, case_insensitive: bool) -> None:
        self._ci = case_insensitive
        self._entries: dict[str, tuple[str, str]] = {}

    def _norm(self, key: str) -> str:
        return key.upper() if self._ci else key

    def has(self, key: str) -> bool:
        return self._norm(key) in self._entries

    def set(self, key: str, value: str) -> None:
        norm = self._norm(key)
        existing = self._entries.get(norm)
        orig_key = existing[0] if existing is not None else key
        self._entries[norm] = (orig_key, value)

    def set_if_absent(self, key: str, value: str) -> None:
        norm = self._norm(key)
        if norm not in self._entries:
            self._entries[norm] = (key, value)

    def remove_where(self, predicate) -> None:
        to_remove = [norm for norm, (orig_key, val) in self._entries.items() if predicate(orig_key, val)]
        for norm in to_remove:
            self._entries.pop(norm, None)

    def to_dict(self) -> dict[str, str]:
        return {orig_key: val for orig_key, val in self._entries.values()}


def merge_env_case_aware(
    base: Mapping[str, str],
    *overlays: Mapping[str, str],
    case_insensitive: bool | None = None,
) -> dict[str, str]:
    """Merge environment mappings, deduplicating case-insensitively on Windows while keeping first-seen spelling."""
    ci = (os.name == "nt") if case_insensitive is None else bool(case_insensitive)
    env_map = _EnvMap(case_insensitive=ci)
    for k, v in base.items():
        env_map.set_if_absent(str(k), str(v))
    for overlay in overlays:
        for k, v in overlay.items():
            env_map.set(str(k), str(v))
    return env_map.to_dict()


def _matches_any(name: str, patterns: Iterable[str]) -> bool:
    upper_name = name.upper()
    for raw_pattern in patterns:
        pattern = str(raw_pattern or "").strip()
        if not pattern:
            continue
        if fnmatchcase(upper_name, pattern.upper()):
            return True
    return False


def _is_exact_passthrough(name: str, passthrough: Iterable[str]) -> bool:
    upper_name = str(name or "").strip().upper()
    if not upper_name:
        return False
    for raw_entry in passthrough:
        entry = str(raw_entry or "").strip().upper()
        if entry and entry == upper_name:
            return True
    return False


def _split_env_segments(name: str) -> tuple[str, ...]:
    """Split an environment variable name into lowercase segments on _, -, ., :, /."""
    return tuple(seg for seg in _ENV_SEGMENT_SPLIT_RE.split(name.lower()) if seg)


def is_secret_env_name(name: str, extra_denylist: Iterable[str] = ()) -> bool:
    """Return True if ``name`` matches the segment-based secret classifier, prefix/exact rules, or ``extra_denylist``."""
    cleaned = str(name or "").strip()
    if not cleaned:
        return False
    upper = cleaned.upper()
    if extra_denylist and _matches_any(upper, extra_denylist):
        return True
    if upper in _EXEMPT_PLATFORM_AND_PATH_UPPER:
        return False
    if upper in SECRET_ENV_EXACT_UPPER:
        return True
    if upper.startswith(SECRET_ENV_PREFIXES):
        return True
    segments = _split_env_segments(cleaned)
    if segments and segments[-1] == "key":
        return True
    if any(seg in SECRET_ENV_SEGMENTS for seg in segments):
        return True
    for index in range(len(segments) - 1):
        if (segments[index], segments[index + 1]) in SECRET_ENV_SEGMENT_PAIRS:
            return True
    return False


def is_secret_env_value(value: str | None) -> bool:
    """Return True if ``value`` contains PEM blocks, token-shaped auth headers, URL credentials, known token prefixes, or a JWT."""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped:
        return False
    if _PEM_HEADER_RE.search(stripped):
        return True
    if _AUTH_HEADER_RE.match(stripped):
        return True
    if _URL_PASSWORD_CREDENTIAL_RE.search(stripped):
        return True
    if _HTTP_TOKEN_USERINFO_RE.search(stripped):
        return True
    if stripped.startswith(SECRET_VALUE_PREFIXES):
        return True
    if _SK_TOKEN_VALUE_RE.match(stripped):
        return True
    if _SHORT_PREFIX_TOKEN_VALUE_RE.match(stripped):
        return True
    if _AWS_KEY_VALUE_RE.match(stripped):
        return True
    if _SENDGRID_VALUE_RE.match(stripped):
        return True
    if _JWT_VALUE_RE.match(stripped):
        return True
    return False


def is_secret_env_var(name: str, value: str | None = None, extra_denylist: Iterable[str] = ()) -> bool:
    """Classify an environment variable as secret by name (segment/prefix/extra_denylist) OR by value.

    Essential platform variables and built-in Orin/user path variables are never subjected to built-in
    name or value filtering (only explicit user ``extra_denylist`` entries can block them).
    """
    cleaned = str(name or "").strip()
    upper = cleaned.upper()
    if cleaned and extra_denylist and _matches_any(upper, extra_denylist):
        return True
    if upper in _EXEMPT_PLATFORM_AND_PATH_UPPER:
        return False
    if is_secret_env_name(cleaned):
        return True
    if value is not None:
        if is_secret_env_value(value):
            return True
        if isinstance(value, str) and value.strip().startswith("pk_live_"):
            if "key" in _split_env_segments(cleaned):
                return True
    return False


def _is_preserved_platform_key(key: str, *, is_windows: bool) -> bool:
    if is_windows:
        return key.upper() in WINDOWS_PLATFORM_EXACT_UPPER
    return key in {"PATH", "HOME", "TMPDIR"}


def _load_user_env_settings() -> tuple[ShellEnvPolicy, tuple[str, ...], tuple[str, ...]]:
    try:
        from agentos.settings.loader import load_effective_settings
        from agentos.settings.registry import resolve

        effective = load_effective_settings(project_root=None)
        raw_policy = str(resolve(effective, "shell.env.policy").value or "").strip().lower()
        resolved_policy: ShellEnvPolicy = (
            raw_policy  # type: ignore[assignment]
            if raw_policy in VALID_SHELL_ENV_POLICIES
            else DEFAULT_SHELL_ENV_POLICY
        )
        raw_passthrough = resolve(effective, "shell.env.passthrough").value
        resolved_passthrough = (
            tuple(str(item).strip() for item in raw_passthrough if isinstance(item, str) and item.strip())
            if isinstance(raw_passthrough, Iterable) and not isinstance(raw_passthrough, (str, bytes))
            else ()
        )
        raw_extra_denylist = resolve(effective, "shell.env.extraDenylist").value
        resolved_extra_denylist = (
            tuple(str(item).strip() for item in raw_extra_denylist if isinstance(item, str) and item.strip())
            if isinstance(raw_extra_denylist, Iterable) and not isinstance(raw_extra_denylist, (str, bytes))
            else ()
        )
        return resolved_policy, resolved_passthrough, resolved_extra_denylist
    except Exception:  # noqa: BLE001 - corrupt user settings fall back to safe default
        return DEFAULT_SHELL_ENV_POLICY, (), ()


def sanitize_untrusted_child_env(
    base_env: Mapping[str, str] | None = None,
    *,
    extra_allow: Iterable[str] = (),
) -> dict[str, str]:
    """Strip daemon secrets (``ORIN_*``, ``AGENTOS_*``, ``APP_MASTER_KEY``, ``DATABASE_URL``),
    cloud/provider API keys and secret-named/secret-valued entries before spawning untrusted child
    processes (hooks, CLIs, shell, MCP stdio) (B5).

    Variables listed in ``extra_allow`` (e.g. ``("ORIN_PROJECT_DIR",)``) are preserved verbatim
    when present in ``base_env``.
    """
    source: Mapping[str, str] = os.environ if base_env is None else base_env
    allow_upper = frozenset(
        str(entry or "").strip().upper()
        for entry in extra_allow
        if str(entry or "").strip()
    )
    env_map = _EnvMap(case_insensitive=(os.name == "nt"))
    for raw_key, raw_value in source.items():
        key = str(raw_key)
        value = str(raw_value)
        upper = key.upper()
        if upper in allow_upper:
            env_map.set_if_absent(key, value)
            continue
        if upper.startswith("ORIN_"):
            continue
        if is_secret_env_var(key, value):
            continue
        env_map.set_if_absent(key, value)
    return env_map.to_dict()


BACKGROUND_BROWSER_PRELOAD = Path(__file__).with_name("background_browser.cjs")


def with_background_browser(environment: Mapping[str, str]) -> dict[str, str]:
    """Make browsers driven by automation (Playwright, Puppeteer) open without a window in this environment.

    A window that opens while an agent works covers what the person is doing and takes the focus from a game. The
    preload reaches every Node program below, the driver of Python's Playwright included; ``ORIN_BROWSER_VISIBLE=1``
    on the command keeps the window.
    """
    result = dict(environment)
    if not BACKGROUND_BROWSER_PRELOAD.is_file():
        return result
    key = next((name for name in result if name.upper() == "NODE_OPTIONS"), "NODE_OPTIONS")
    current = result.get(key, "").strip()
    if BACKGROUND_BROWSER_PRELOAD.name in current:
        return result
    # Quoted, with forward slashes: Node reads a backslash inside the quotes as an escape.
    preload = f'--require "{BACKGROUND_BROWSER_PRELOAD.as_posix()}"'
    result[key] = f"{current} {preload}" if current else preload
    return result


def agent_process_environment(
    source: Mapping[str, str] | None = None,
    *,
    policy: ShellEnvPolicy | None = None,
    passthrough: Iterable[str] | None = None,
    extra_denylist: Iterable[str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build a child process environment respecting the user's shell.env policy.

    Policies:
    - ``denylist`` (default): inherit ``source`` minus secret names/values and ``extra_denylist``,
      unless explicitly allowed by exact name via ``passthrough``, keeping essential platform keys.
    - ``allowlist``: keep ONLY essential platform keys by exact name + exact-name user ``passthrough``
      variables (no prefix families); secret names/values and ``extra_denylist`` are always enforced
      unless explicitly allowed by exact name via ``passthrough``.
    - ``inherit``: copy ``source`` unchanged (only mode that disables the secret filter).

    On Windows, keys are deduplicated case-insensitively (preserving the first-seen spelling),
    and ``extra_env`` overwrites using the same case-insensitive normalization.
    """
    from agentos.mcp.transport_stdio import platform_environment

    env_source: Mapping[str, str] = os.environ if source is None else source
    is_windows = os.name == "nt"

    if policy is None or passthrough is None or extra_denylist is None:
        settings_policy, settings_passthrough, settings_extra_denylist = _load_user_env_settings()
    else:
        settings_policy, settings_passthrough, settings_extra_denylist = DEFAULT_SHELL_ENV_POLICY, (), ()

    if policy is None:
        resolved_policy: ShellEnvPolicy = settings_policy
    else:
        cleaned_policy = str(policy).strip().lower()
        resolved_policy = (
            cleaned_policy  # type: ignore[assignment]
            if cleaned_policy in VALID_SHELL_ENV_POLICIES
            else DEFAULT_SHELL_ENV_POLICY
        )

    resolved_passthrough: tuple[str, ...] = (
        settings_passthrough
        if passthrough is None
        else tuple(str(item).strip() for item in passthrough if str(item or "").strip())
    )
    resolved_extra_denylist: tuple[str, ...] = (
        settings_extra_denylist
        if extra_denylist is None
        else tuple(str(item).strip() for item in extra_denylist if str(item or "").strip())
    )

    env_map = _EnvMap(case_insensitive=is_windows)

    if resolved_policy == "inherit":
        for raw_key, raw_value in env_source.items():
            env_map.set_if_absent(str(raw_key), str(raw_value))
    elif resolved_policy == "allowlist":
        # 1. Preserve ONLY essential platform variables by exact name (preserving original spelling).
        for raw_key, raw_value in env_source.items():
            key = str(raw_key)
            if _is_preserved_platform_key(key, is_windows=is_windows):
                env_map.set_if_absent(key, str(raw_value))
        for plat_key, plat_value in platform_environment(env_source).items():
            if plat_value or plat_key == "PATH":
                env_map.set_if_absent(plat_key, plat_value)
        # 2. Add ONLY exact-name user passthrough variables (no prefix families).
        for raw_key, raw_value in env_source.items():
            key = str(raw_key)
            if _is_exact_passthrough(key, resolved_passthrough):
                env_map.set_if_absent(key, str(raw_value))
        # 3. Secret filter (name + value) runs AFTER preservation and overrides everything except exact user passthrough.
        env_map.remove_where(
            lambda k, v: is_secret_env_var(k, v, resolved_extra_denylist)
            and not _is_exact_passthrough(k, resolved_passthrough)
        )
    else:
        # "denylist" (default): start with source + essential platform vars, then apply secret filter LAST.
        for raw_key, raw_value in env_source.items():
            env_map.set_if_absent(str(raw_key), str(raw_value))
        for plat_key, plat_value in platform_environment(env_source).items():
            if plat_value or plat_key == "PATH":
                env_map.set_if_absent(plat_key, plat_value)
        # Secret filter (name + value) runs AFTER preservation and overrides everything except exact user passthrough.
        env_map.remove_where(
            lambda k, v: is_secret_env_var(k, v, resolved_extra_denylist)
            and not _is_exact_passthrough(k, resolved_passthrough)
        )

    if extra_env:
        for raw_key, raw_value in extra_env.items():
            env_map.set(str(raw_key), str(raw_value))

    return with_background_browser(env_map.to_dict())


__all__ = [
    "ALLOWED_AUTH_SHELL_VARS",
    "ALLOWED_ORIN_SHELL_VARS",
    "DEFAULT_SHELL_ENV_POLICY",
    "SECRET_ENV_EXACT_UPPER",
    "SECRET_ENV_PATTERNS",
    "SECRET_ENV_PREFIXES",
    "SECRET_ENV_SEGMENTS",
    "SECRET_ENV_SEGMENT_PAIRS",
    "SECRET_VALUE_PREFIXES",
    "ShellEnvPolicy",
    "VALID_SHELL_ENV_POLICIES",
    "WINDOWS_PLATFORM_EXACT_UPPER",
    "agent_process_environment",
    "with_background_browser",
    "is_secret_env_name",
    "is_secret_env_value",
    "is_secret_env_var",
    "merge_env_case_aware",
    "sanitize_untrusted_child_env",
]
