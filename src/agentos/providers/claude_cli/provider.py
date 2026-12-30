from __future__ import annotations

import atexit
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from typing import Any, Callable, Iterable, Iterator, Literal, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

from agentos.agentic.provider_stream import (
    MALFORMED_TEXT_TOOL_CALL,
    NormalizedStreamItem,
    StreamKind,
)
from agentos.providers.claude_cli.command import (
    IDLE_TIMEOUT_SECONDS,
    VALIDATED_CLI_RANGE,
    build_claude_command,
    build_isolated_claude_env,
    claude_cli_version,
    create_process_cwd,
    ensure_isolated_cwd,
    is_version_validated,
    merge_with_system_env,
    redact_argv,
    remove_process_cwd,
    resolve_claude_binary,
    write_owner_only_temp,
)
from agentos.providers.claude_cli.adapter import ClaudeCliAdapter
from agentos.providers.claude_cli.errors import (
    CliSecurityAbort,
    NativeLoopUnavailable,
    ProviderTransportError,
    RateLimitState,
    classify_result_error,
    error_info_to_transport_error,
)
from agentos.providers.cli_adapter import CliAgentAdapter, CliErrorKind, CliTurnRequest
from agentos.providers.cli_queue import CliSlotQueue, CliSlotTicket, cli_slot_queue
from agentos.providers.claude_cli.stream import (
    CliEvent,
    CliEventKind,
    CliInit,
    CliResult,
    StreamJsonParser,
)
from agentos.providers.claude_cli.text_protocol import (
    TextProtocolEvent,
    ToolCallStreamParser,
    TranscriptState,
    build_system_prompt,
    extract_tool_declarations,
    resolve_native_tool_call,
)
from agentos.providers.models import (
    FinishReason,
    ProviderError,
    ProviderErrorCategory,
    Retryability,
)

_LOGGER = logging.getLogger("agentos.providers.claude_cli")

DEFAULT_CLAUDE_CLI_BRIDGE_URL = "http://127.0.0.1:18447"
CLAUDE_CODE_LOCAL_BASE_URL = DEFAULT_CLAUDE_CLI_BRIDGE_URL
ANTHROPIC_CLOUD_BASE_URL = "https://api.anthropic.com"
DEFAULT_ANTHROPIC_BASE_URL = ANTHROPIC_CLOUD_BASE_URL

_CLOUD_HOSTS = frozenset({"api.anthropic.com", "anthropic.com"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

TEXT_CACHE_OK: bool = True
NATIVE_LOOP_VALIDATED: bool = True
NATIVE_MODES: frozenset[str] = frozenset({"code", "chat", "friend"})
_FALLBACK_TEXT_BUDGET = 200_000
_MIN_TEXT_BUDGET = 50_000
_CIRCUIT_BREAKER_SECONDS: float = 600.0
_CIRCUIT_LOCK = threading.Lock()
_CIRCUIT_BREAKER_UNTIL: dict[str, float] = {}
_WARNED_INVALID_NATIVE_FLAGS: set[str] = set()
_WARNED_OUTDATED_VERSIONS: set[tuple[int, int, int]] = set()


def _circuit_breaker_key(binary: str, scope_key: str | None = None) -> str:
    base = str(binary or "claude")
    cleaned_scope = str(scope_key or "").strip()
    if cleaned_scope:
        return f"{base}::{cleaned_scope}"
    return base


def clear_circuit_breaker() -> None:
    """Reset the native loop circuit breaker state (used in tests)."""
    with _CIRCUIT_LOCK:
        _CIRCUIT_BREAKER_UNTIL.clear()
        _WARNED_INVALID_NATIVE_FLAGS.clear()


def record_native_unavailable(
    binary: str,
    *,
    now: float | None = None,
    reason: object = "",
    scope_key: str | None = None,
) -> None:
    """Open the circuit breaker for `binary` (optionally scoped per CLI account/route) for 10 minutes."""
    key = _circuit_breaker_key(binary, scope_key)
    ts = time.monotonic() if now is None else float(now)
    until = ts + _CIRCUIT_BREAKER_SECONDS
    already_open = False
    with _CIRCUIT_LOCK:
        prev_until = _CIRCUIT_BREAKER_UNTIL.get(key, 0.0)
        if prev_until > ts:
            already_open = True
        else:
            _CIRCUIT_BREAKER_UNTIL[key] = until
    if not already_open:
        _LOGGER.warning(
            "claude_cli native loop circuit breaker opened for %.0fs on key=%s: %s",
            _CIRCUIT_BREAKER_SECONDS,
            key,
            reason,
        )


def _is_circuit_open(
    binary: str,
    *,
    now: float | None = None,
    scope_key: str | None = None,
) -> bool:
    key = _circuit_breaker_key(binary, scope_key)
    ts = time.monotonic() if now is None else float(now)
    with _CIRCUIT_LOCK:
        until = _CIRCUIT_BREAKER_UNTIL.get(key)
        if until is None:
            return False
        if ts >= until:
            _CIRCUIT_BREAKER_UNTIL.pop(key, None)
            return False
        return True


def _encode_turn_bytes(
    content_blocks: list[dict[str, Any]],
    encode_fn: Callable[[list[dict[str, Any]]], bytes] | None,
) -> bytes:
    if callable(encode_fn):
        return encode_fn(content_blocks)
    user_envelope = {
        "type": "user",
        "message": {
            "role": "user",
            "content": content_blocks,
        },
    }
    return (json.dumps(user_envelope, ensure_ascii=False) + "\n").encode("utf-8")


def _offload_oversized_stdin_to_system_prompt(
    system_prompt: str,
    content_blocks: list[dict[str, Any]],
    *,
    encode_fn: Callable[[list[dict[str, Any]]], bytes] | None,
    cap_bytes: int,
) -> tuple[str, list[dict[str, Any]]]:
    """Keep stream-json stdin under `cap_bytes` by moving oversized payloads to the system prompt.

    Used for CLIs such as `agy` whose `--input-format stream-json` `USER_INPUT` is capped (~190 KB)
    while the agent system prompt file (`.agents/agents/orin.md`) is read whole. This prevents silent
    truncation on compaction summaries, `/btw`, `WebFetch`, and non-native fallback turns.
    """
    safe_stdin_bytes = max(1_024, int(cap_bytes * 0.85))
    hard_limit = max(256, min(safe_stdin_bytes, cap_bytes - 256))
    if len(_encode_turn_bytes(content_blocks, encode_fn)) <= hard_limit:
        return system_prompt, content_blocks

    text_parts: list[str] = []
    non_text_blocks: list[dict[str, Any]] = []
    for block in content_blocks:
        if isinstance(block, Mapping) and str(block.get("type") or "text").strip().lower() in {
            "text",
            "input_text",
        }:
            raw_text = str(block.get("text") or "")
            if raw_text:
                text_parts.append(raw_text)
        elif isinstance(block, Mapping):
            non_text_blocks.append(dict(block))

    if not text_parts:
        return system_prompt, content_blocks

    full_text = "\n\n".join(text_parts)
    escaped = re.sub(
        r"<\s*(/?)\s*orin_user_request\b",
        r"<\1orin_user_request_",
        full_text,
        flags=re.IGNORECASE,
    )
    user_req_section = (
        "# Full current user request\n"
        "The current user message exceeded the CLI stdin size limit, so its complete, untruncated text "
        "is provided in the `orin_user_request` block below. Follow this request in full.\n\n"
        f"<orin_user_request>\n{escaped}\n</orin_user_request>"
    )
    updated_system = (
        f"{system_prompt.rstrip()}\n\n{user_req_section}"
        if system_prompt.strip()
        else user_req_section
    )

    full_bytes = len(full_text.encode("utf-8"))
    preview_head = full_text[:1500]
    preview_tail = full_text[-1500:] if len(full_text) > 3000 else ""
    pointer = (
        f"[Conteúdo extenso ({full_bytes:,} bytes) movido integralmente para o system prompt em "
        "<orin_user_request>...</orin_user_request> para evitar truncamento no stdin. "
        "Leia e siga o conteúdo completo naquela seção.]\n\n"
        f"Início:\n{preview_head}"
        + (f"\n\n...\n\nFim:\n{preview_tail}" if preview_tail else "")
    )

    new_blocks: list[dict[str, Any]] = [{"type": "text", "text": pointer}, *non_text_blocks]
    if len(_encode_turn_bytes(new_blocks, encode_fn)) > hard_limit:
        short_pointer = (
            f"[Conteúdo extenso ({full_bytes:,} bytes) movido integralmente para o system prompt em "
            "<orin_user_request>...</orin_user_request>. Leia e siga o conteúdo completo naquela seção.]"
        )
        lo, hi = 0, len(short_pointer)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            cand = [{"type": "text", "text": short_pointer[:mid]}, *non_text_blocks]
            if len(_encode_turn_bytes(cand, encode_fn)) <= hard_limit:
                lo = mid
            else:
                hi = mid - 1
        new_blocks = [{"type": "text", "text": short_pointer[:lo]}, *non_text_blocks]

    return updated_system, new_blocks


def text_context_budget(env: Mapping[str, str] | None = None) -> int | None:
    """Return an explicit context token budget for the text protocol only when configured or cache is unverified."""
    source = os.environ if env is None else env
    raw = str(source.get("ORIN_CLAUDE_CLI_TEXT_CONTEXT_BUDGET") or "").strip()
    if raw:
        try:
            parsed = int(raw)
            if parsed > 0:
                return max(_MIN_TEXT_BUDGET, parsed)
        except ValueError:
            pass
    if not TEXT_CACHE_OK:
        return _FALLBACK_TEXT_BUDGET
    return None


def text_protocol_context_cap(env: Mapping[str, str] | None = None) -> int:
    """Context ceiling of a turn that runs on the text protocol (the native tool loop is off).

    The text protocol resends the whole transcript in one user message every step and its prefix cache only
    half-holds (measured: ~45% hit against ~97% native), so a 1M window there means 680k fresh tokens per call.
    The ceiling forces compaction early; `ORIN_CLAUDE_CLI_TEXT_CONTEXT_BUDGET` still overrides it.
    """
    return text_context_budget(env) or _FALLBACK_TEXT_BUDGET


def is_code_mode_value(value: object) -> bool:
    """Return True only when `value` is boolean `True` or string `'code'` (never `'off'` or `'chat'`)."""
    if value is True:
        return True
    if value is False or value is None:
        return False
    return str(value).strip().lower() == "code"


def native_tools_enabled(
    *,
    conversation_mode: str | None = None,
    code_mode: bool | str = False,
    mode: str | None = None,
    env: Mapping[str, str] | None = None,
    version: tuple[int, int, int] | None = None,
) -> bool:
    """Return True when the native MCP tool loop is enabled for the given mode and CLI version."""
    source = os.environ if env is None else env
    raw_flag = str(source.get("ORIN_CLAUDE_CLI_NATIVE_TOOLS") or "").strip().lower()
    if raw_flag in {"off", "0", "false", "no", "disabled"}:
        return False
    if raw_flag not in {"", "auto", "on", "1", "true", "yes"}:
        with _CIRCUIT_LOCK:
            should_warn = raw_flag not in _WARNED_INVALID_NATIVE_FLAGS
            if should_warn:
                _WARNED_INVALID_NATIVE_FLAGS.add(raw_flag)
        if should_warn:
            _LOGGER.warning(
                "Invalid ORIN_CLAUDE_CLI_NATIVE_TOOLS=%r; defaulting to 'auto'",
                raw_flag,
            )

    if not NATIVE_LOOP_VALIDATED:
        return False
    if not is_version_validated(version):
        if version is not None:
            with _CIRCUIT_LOCK:
                warn_outdated = version not in _WARNED_OUTDATED_VERSIONS
                _WARNED_OUTDATED_VERSIONS.add(version)
            if warn_outdated:
                _LOGGER.warning(
                    "Claude CLI %s is outside the validated range %s: turns run on the text protocol "
                    "(no native tools, weak prompt cache). Run 'claude update'.",
                    ".".join(str(part) for part in version),
                    ", ".join(VALIDATED_CLI_RANGE),
                )
        return False

    if is_code_mode_value(code_mode):
        effective_mode = "code"
    elif mode is not None and str(mode).strip():
        effective_mode = str(mode).strip().lower()
    else:
        effective_mode = str(conversation_mode or "").strip().lower()
    return effective_mode in NATIVE_MODES


def normalize_anthropic_base_url(value: str) -> str:
    """Validate and normalize an Anthropic Local CLI Bridge or Cloud API URL."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Anthropic base URL is required")
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Anthropic base URL must be an HTTP(S) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError(
            "Anthropic base URL must not contain credentials, query, or fragment"
        )
    try:
        _ = parsed.port
    except ValueError as exc:
        raise ValueError("Anthropic base URL has an invalid port") from exc

    host = (parsed.hostname or "").lower()
    is_cloud = host in _CLOUD_HOSTS
    is_loopback = host in _LOOPBACK_HOSTS
    if not is_cloud and not is_loopback:
        raise ValueError(
            "Anthropic base URL must be a local loopback address or api.anthropic.com"
        )
    if is_cloud:
        if parsed.scheme != "https":
            raise ValueError("Anthropic Cloud base URL must use HTTPS")
        return ANTHROPIC_CLOUD_BASE_URL

    path = parsed.path.rstrip("/")
    for suffix in ("/v1/models", "/v1/messages", "/v1", "/api"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def is_claude_cli_bridge_url(base_url: str | None) -> bool:
    """Return True when the URL points to the local Claude Code CLI bridge."""
    if not isinstance(base_url, str) or not base_url.strip():
        return False
    try:
        normalized = normalize_anthropic_base_url(base_url)
    except ValueError:
        return False
    host = (urlsplit(normalized).hostname or "").lower()
    return host in _LOOPBACK_HOSTS


def is_anthropic_cloud(base_url: str | None) -> bool:
    """Return True when the URL points to the hosted Anthropic Console API."""
    return not is_claude_cli_bridge_url(base_url)


CliSlots = CliSlotQueue


def kill_process_tree(proc: Any) -> None:
    """Terminate the subprocess and any child processes without leaving orphans."""
    facade = sys.modules.get("agentos.provider_catalog.claude_code")
    patched_kill = (
        getattr(facade, "_kill_process_tree", None) if facade is not None else None
    )
    if callable(patched_kill) and patched_kill is not kill_process_tree:
        patched_kill(proc)
        return

    pid = getattr(proc, "pid", None)
    if os.name == "nt" and isinstance(pid, int) and pid > 0:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                creationflags=creationflags,
                check=False,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        try:
            proc.terminate()
        except Exception:
            pass


def log_cli_run(
    *,
    argv: Sequence[str],
    requested_model: str,
    init: CliInit | None,
    result: CliResult | None,
    exit_code: int | None,
    duration_s: float,
    stderr_tail: str,
    mode: Literal["text", "native"],
    usage: Any = None,
    loggable_command: Callable[[Sequence[str]], Sequence[str]] | None = None,
    end_reason: str | None = None,
) -> None:
    """Log one structured diagnostic line per CLI execution with redacted paths and secrets."""
    pre_redacted: Sequence[str] = argv
    if callable(loggable_command):
        try:
            pre_redacted = loggable_command(argv)
        except Exception:
            pre_redacted = argv
    redacted_argv = redact_argv(pre_redacted)
    actual_model = (
        (init.model if init is not None and init.model else None)
        or requested_model
        or "default"
    )
    effective_usage = usage if usage is not None else (result.usage if result is not None else None)
    in_tok = effective_usage.input_tokens if effective_usage is not None else 0
    out_tok = effective_usage.output_tokens if effective_usage is not None else 0
    cache_read = effective_usage.cache_read_input_tokens if effective_usage is not None else 0
    cache_creation = effective_usage.cache_creation_input_tokens if effective_usage is not None else 0

    lines = (stderr_tail or "").splitlines()[-20:]
    tail = "\n".join(lines)
    if len(tail) > 4096:
        tail = tail[-4096:]

    resolved_reason = end_reason or (
        "error_result" if (result is not None and result.is_error) else "ok"
    )

    _LOGGER.info(
        "claude_cli run mode=%s argv=%s requested=%s actual=%s exit=%s end_reason=%s duration=%.1fs in=%d out=%d cache_read=%d cache_creation=%d stderr_tail=%r",
        mode,
        redacted_argv,
        requested_model or "default",
        actual_model,
        exit_code,
        resolved_reason,
        duration_s,
        in_tok,
        out_tok,
        cache_read,
        cache_creation,
        tail,
    )


def _resolve_binary_for_provider(
    explicit_binary: str | None, env: Mapping[str, str] | None
) -> str | None:
    if explicit_binary:
        return explicit_binary
    facade = sys.modules.get("agentos.provider_catalog.claude_code")
    patched = (
        getattr(facade, "_resolve_claude_binary", None) if facade is not None else None
    )
    if callable(patched) and patched is not resolve_claude_binary:
        return patched(env)
    return resolve_claude_binary(env)


def _extract_stable_system_text(messages: Sequence[Mapping[str, Any]]) -> str:
    if not messages:
        return "You are a helpful assistant."
    first = messages[0]
    if str(first.get("role") or "").strip().lower() != "system":
        return "You are a helpful assistant."
    raw = first.get("content")
    if isinstance(raw, str):
        return raw.strip() or "You are a helpful assistant."
    if isinstance(raw, list):
        parts = [
            str(p.get("text") or p.get("content") or "")
            for p in raw
            if isinstance(p, Mapping) and (p.get("text") or p.get("content"))
        ]
        joined = "\n".join(parts).strip()
        return joined or "You are a helpful assistant."
    return str(raw or "").strip() or "You are a helpful assistant."


def _cleanup_prompt_holder(holder: list[Path | None]) -> None:
    path = holder[0]
    holder[0] = None
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass


class ClaudeCliProvider:
    """First-class Orin provider for local subscription CLI adapters."""

    provider = "anthropic"

    def __init__(
        self,
        *,
        base_url: str | None = DEFAULT_CLAUDE_CLI_BRIDGE_URL,
        model: str = "",
        binary: str | None = None,
        popen_factory: Callable[..., Any] | None = None,
        env: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.monotonic,
        slots: CliSlots | None = None,
        adapter: CliAgentAdapter | None = None,
        cli_account_service: Any | None = None,
        account_user_id: str | None = None,
        account_provider_id: str | None = None,
    ) -> None:
        self.adapter: CliAgentAdapter = (
            adapter if adapter is not None else ClaudeCliAdapter()
        )
        self.base_url = normalize_anthropic_base_url(
            base_url or DEFAULT_CLAUDE_CLI_BRIDGE_URL
        )
        self.model = str(model or "")
        self._binary = binary
        self._popen_factory = popen_factory
        self._env = dict(env) if env is not None else None
        self._clock = clock
        self._slots = slots
        self._cli_account_service = cli_account_service
        self._account_user_id = str(account_user_id or "").strip() or None
        self._account_provider_id = str(account_provider_id or "").strip().lower() or None
        self._transcript = TranscriptState()
        self._union_declarations: list[dict[str, Any]] = []
        self._union_tool_names: set[str] = set()
        self._prompt_holder: list[Path | None] = [None]
        self._last_system_prompt: str | None = None
        self._finalizer = weakref.finalize(self, _cleanup_prompt_holder, self._prompt_holder)

    @property
    def _prompt_file_path(self) -> Path | None:
        return self._prompt_holder[0]

    @_prompt_file_path.setter
    def _prompt_file_path(self, value: Path | None) -> None:
        self._prompt_holder[0] = value

    def _ensure_prompt_file(self, system_prompt: str) -> Path:
        content = system_prompt or "You are a helpful assistant."
        if (
            self._prompt_file_path is not None
            and self._prompt_file_path.exists()
        ):
            if content != self._last_system_prompt:
                self._prompt_file_path.write_text(content, encoding="utf-8")
                self._last_system_prompt = content
            return self._prompt_file_path

        self._prompt_file_path = write_owner_only_temp(
            content,
            prefix="orin-claude-sys-",
            suffix=".prompt.txt",
        )
        self._last_system_prompt = content
        return self._prompt_file_path

    def _resolve_binary(self) -> str | None:
        if self._binary:
            return self._binary
        facade = sys.modules.get("agentos.provider_catalog.claude_code")
        patched = (
            getattr(facade, "_resolve_claude_binary", None)
            if facade is not None
            else None
        )
        if callable(patched) and patched is not resolve_claude_binary:
            return patched(self._env)
        binary, _ = self.adapter.resolve_binary(self._env)
        return binary

    def _effective_slots(self) -> CliSlotQueue:
        return self._slots if self._slots is not None else cli_slot_queue()

    def record_native_unavailable(
        self,
        reason: object = "",
        *,
        scope_key: str | None = None,
        binary: str | None = None,
    ) -> None:
        if getattr(reason, "status_code", None) == 499:
            return
        effective_scope = scope_key or getattr(reason, "circuit_scope_key", None)
        effective_binary = (
            binary
            or getattr(reason, "circuit_binary", None)
            or self._resolve_binary()
            or self._binary
            or "claude"
        )
        record_native_unavailable(
            effective_binary,
            now=self._clock(),
            reason=reason,
            scope_key=effective_scope,
        )

    def _is_turn_circuit_open(
        self,
        turn: Mapping[str, object],
        local_binary: str | None,
    ) -> bool:
        now = self._clock()
        svc = self._cli_account_service
        if svc is not None and self._account_user_id and self._account_provider_id:
            try:
                if svc.store.has_tables():
                    accounts = svc.store.list_accounts(
                        self._account_user_id, self._account_provider_id
                    )
                    enabled = [acc for acc in accounts if acc.enabled]
                    if enabled:
                        from agentos.cli_accounts.routing import resolve_account_decision

                        prefs = svc.store.get_routing_prefs(
                            self._account_user_id, self._account_provider_id
                        )
                        conv_id = str(turn.get("conversation_id") or "").strip() or None
                        binding = svc.store.get_conversation_binding(
                            self._account_user_id, self._account_provider_id, conv_id
                        )
                        model_hint = str(turn.get("model") or self.model or "").strip() or None
                        decision = resolve_account_decision(
                            accounts, prefs, binding, model=model_hint
                        )
                        candidates = decision.ordered_candidates or (
                            (decision.account,) if decision.account is not None else ()
                        )
                        if candidates:
                            has_remote_candidate = False
                            has_local_default_candidate = False
                            for cand in candidates:
                                cand_scope = f"account:{cand.id}"
                                if cand.is_remote:
                                    has_remote_candidate = True
                                    if not _is_circuit_open(
                                        "ssh-remote:agy",
                                        now=now,
                                        scope_key=cand_scope,
                                    ):
                                        return False
                                else:
                                    if cand.account_kind == "local_default":
                                        has_local_default_candidate = True
                                    if (
                                        local_binary
                                        and not _is_circuit_open(
                                            local_binary,
                                            now=now,
                                            scope_key=cand_scope,
                                        )
                                        and not _is_circuit_open(local_binary, now=now)
                                    ):
                                        return False
                            if (
                                prefs.fallback_to_local
                                and has_remote_candidate
                                and not has_local_default_candidate
                                and local_binary
                                and not _is_circuit_open(local_binary, now=now)
                            ):
                                local_login_fn = getattr(svc, "has_local_login", None) or getattr(
                                    svc, "_local_login_check_fn", None
                                )
                                if callable(local_login_fn) and local_login_fn():
                                    return False
                            return True
            except Exception:  # noqa: BLE001 - fall back to local binary check
                pass
        if not local_binary:
            return False
        return _is_circuit_open(local_binary, now=now)

    def _has_remote_cli_account(self) -> bool:
        svc = self._cli_account_service
        if svc is None or not self._account_user_id or not self._account_provider_id:
            return False
        try:
            if not svc.store.has_tables():
                return False
            accounts = svc.store.list_accounts(
                self._account_user_id, self._account_provider_id
            )
            return any(acc.enabled and acc.is_remote for acc in accounts)
        except Exception:  # noqa: BLE001
            return False

    def native_turn_available(self, turn: Mapping[str, object]) -> bool:
        if not self.adapter.capabilities.native_tool_loop:
            return False
        is_claude = getattr(self.adapter, "name", "claude") == "claude"
        if self._binary:
            binary: str | None = self._binary
            if is_claude:
                version: Any = claude_cli_version(binary, env=self._env)
            else:
                _, version = self.adapter.resolve_binary(self._env)
        else:
            binary, version = self.adapter.resolve_binary(self._env)
        if not binary:
            if not is_claude and self._has_remote_cli_account():
                if self._is_turn_circuit_open(turn, None):
                    return False
                if is_code_mode_value(turn.get("code_mode")):
                    effective_mode = "code"
                else:
                    effective_mode = str(turn.get("conversation_mode") or "").strip().lower()
                return bool(NATIVE_LOOP_VALIDATED and effective_mode in NATIVE_MODES)
            return False
        if self._is_turn_circuit_open(turn, binary):
            return False
        if not self.adapter.version_supported(version):
            return False
        if not is_claude:
            if is_code_mode_value(turn.get("code_mode")):
                effective_mode = "code"
            else:
                effective_mode = str(turn.get("conversation_mode") or "").strip().lower()
            return bool(NATIVE_LOOP_VALIDATED and effective_mode in NATIVE_MODES)
        return native_tools_enabled(
            conversation_mode=str(turn.get("conversation_mode") or ""),
            code_mode=is_code_mode_value(turn.get("code_mode")),
            env=self._env,
            version=version,
        )

    def start_native_turn(self, request: Any) -> Any:
        from agentos.providers.claude_cli.native_loop import (
            start_native_turn_for_provider,
        )

        try:
            return start_native_turn_for_provider(self, request)
        except NativeLoopUnavailable as exc:
            if getattr(exc, "status_code", None) != 499:
                self.record_native_unavailable(exc)
            raise

    def close(self) -> None:
        try:
            self._finalizer.detach()
        except Exception:
            pass
        _cleanup_prompt_holder(self._prompt_holder)
        self._last_system_prompt = None
        self._union_declarations.clear()
        self._union_tool_names.clear()
        self._transcript = TranscriptState()

    def stream(
        self,
        request: Mapping[str, object],
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> Iterator[NormalizedStreamItem]:
        req_model = str(request.get("model") or self.model or "").strip()
        raw_messages = request.get("messages")
        messages: list[Mapping[str, Any]] = (
            [m for m in raw_messages if isinstance(m, Mapping)]
            if isinstance(raw_messages, Iterable)
            else []
        )
        raw_tools = request.get("tools")
        tools: list[Mapping[str, Any]] = (
            [t for t in raw_tools if isinstance(t, Mapping)]
            if isinstance(raw_tools, Iterable)
            else []
        )
        tool_choice = request.get("tool_choice")
        effort = (
            str(request["effort"]).strip()
            if request.get("effort") is not None and str(request.get("effort")).strip()
            else None
        )
        max_output_tokens_raw = request.get("max_output_tokens")
        max_output_tokens: int | None = None
        if (
            isinstance(max_output_tokens_raw, int)
            and not isinstance(max_output_tokens_raw, bool)
            and max_output_tokens_raw > 0
        ):
            max_output_tokens = max_output_tokens_raw

        effective_cancel = cancel_check or (
            request.get("cancel_check")
            if callable(request.get("cancel_check"))
            else None
        )

        idle_timeout_raw = (
            request.get("idle_timeout_seconds")
            if request.get("idle_timeout_seconds") is not None
            else (
                request.get("timeout")
                if request.get("timeout") is not None
                else request.get("timeout_seconds")
            )
        )
        effective_timeout = (
            float(idle_timeout_raw)  # type: ignore[arg-type]
            if isinstance(idle_timeout_raw, (int, float))
            and not isinstance(idle_timeout_raw, bool)
            else float(IDLE_TIMEOUT_SECONDS)
        )
        max_wall_raw = request.get("max_wall_clock_seconds")
        max_wall_clock = (
            float(max_wall_raw)  # type: ignore[arg-type]
            if isinstance(max_wall_raw, (int, float))
            and not isinstance(max_wall_raw, bool)
            else max(effective_timeout * 10.0, 1800.0)
        )

        resolved_binary = self._resolve_binary()
        if not resolved_binary:
            raise ProviderTransportError(
                "Claude Code CLI executable ('claude') was not found on this machine."
            )

        withheld = isinstance(tool_choice, str) and tool_choice.lower() == "none"
        all_decls, all_names = extract_tool_declarations(tools)
        for decl in all_decls:
            d_name = str(decl.get("name") or "")
            if d_name and d_name not in self._union_tool_names:
                self._union_tool_names.add(d_name)
                self._union_declarations.append(decl)

        allowed_now: set[str] = set() if withheld else set(all_names)
        stable_system = _extract_stable_system_text(messages)
        system_prompt = build_system_prompt(stable_system, self._union_declarations)

        has_tools_in_turn = bool(self._union_declarations)
        content_blocks = self._transcript.blocks_for(
            messages,
            allowed_now=allowed_now if (has_tools_in_turn and not withheld) else None,
            closing=withheld and has_tools_in_turn,
        )

        adapter_caps = getattr(self.adapter, "capabilities", None)
        cap_bytes = getattr(adapter_caps, "max_user_message_bytes", None)
        if (
            getattr(adapter_caps, "history_in_system_prompt", False) is True
            and isinstance(cap_bytes, int)
            and not isinstance(cap_bytes, bool)
            and cap_bytes > 0
        ):
            system_prompt, content_blocks = _offload_oversized_stdin_to_system_prompt(
                system_prompt,
                content_blocks,
                encode_fn=getattr(self.adapter, "encode_user_turn", None),
                cap_bytes=cap_bytes,
            )

        slots = self._effective_slots()
        conv_id = str(request.get("conversation_id") or request.get("turn_id") or "")
        ticket: CliSlotTicket | None = None
        proc: Any = None
        win_job: Any = None
        cmd: list[str] = []
        stderr_chunks: list[str] = []
        stdout_thread: threading.Thread | None = None
        stderr_thread: threading.Thread | None = None
        fallback_wiring = None
        process_cwd: Path | None = None
        parser = self.adapter.stream_translator()
        mono_started = time.monotonic()
        _ = self._clock()
        sequence = 0

        slot_wait_raw = request.get("slot_wait_timeout_seconds")
        slot_wait_timeout = (
            float(slot_wait_raw)
            if isinstance(slot_wait_raw, (int, float))
            and not isinstance(slot_wait_raw, bool)
            and float(slot_wait_raw) > 0
            else None
        )
        slot_wait_deadline = (
            time.monotonic() + slot_wait_timeout
            if slot_wait_timeout is not None
            else None
        )

        try:
            if effective_cancel is not None and effective_cancel():
                return
            ticket = slots.enqueue(conv_id)
            while not ticket.wait(0.0):
                if effective_cancel is not None and effective_cancel():
                    ticket.release()
                    ticket = None
                    return
                if slot_wait_deadline is not None and time.monotonic() >= slot_wait_deadline:
                    ticket.release()
                    ticket = None
                    sequence += 1
                    yield NormalizedStreamItem(
                        StreamKind.ERROR,
                        sequence,
                        error=ProviderError(
                            ProviderErrorCategory.RATE_LIMITED,
                            "BTW_SLOT_TIMEOUT",
                            "Todos os slots de CLI estão ocupados pelo turno principal. Tente novamente em instantes.",
                            Retryability.SAFE,
                        ),
                    )
                    return
                sequence += 1
                yield NormalizedStreamItem(
                    StreamKind.WAITING,
                    sequence,
                    queue_position=ticket.position(),
                    queue_limit=slots.limit,
                    wait_reason=ticket.wait_reason(),
                )
                granted = False
                for _ in range(10):
                    if effective_cancel is not None and effective_cancel():
                        ticket.release()
                        ticket = None
                        return
                    if slot_wait_deadline is not None and time.monotonic() >= slot_wait_deadline:
                        ticket.release()
                        ticket = None
                        sequence += 1
                        yield NormalizedStreamItem(
                            StreamKind.ERROR,
                            sequence,
                            error=ProviderError(
                                ProviderErrorCategory.RATE_LIMITED,
                                "BTW_SLOT_TIMEOUT",
                                "Todos os slots de CLI estão ocupados pelo turno principal. Tente novamente em instantes.",
                                Retryability.SAFE,
                            ),
                        )
                        return
                    if ticket.wait(0.05):
                        granted = True
                        break
                if granted:
                    break
            mono_started = time.monotonic()

            prompt_file = self._ensure_prompt_file(system_prompt)
            safe_cwd_path = ensure_isolated_cwd()
            wire_no_tools_fn = getattr(self.adapter, "wire_no_tools", None)
            if callable(wire_no_tools_fn) or getattr(
                self.adapter.capabilities, "per_process_cwd", False
            ):
                # The wiring (agy: `.agents/agents/orin.md` with this call's system prompt) lives in the
                # working folder, so two concurrent calls must not share it.
                process_cwd = create_process_cwd(safe_cwd_path)
                safe_cwd_path = process_cwd
            safe_cwd = str(safe_cwd_path)
            fallback_wiring = (
                wire_no_tools_fn(safe_cwd_path, system_prompt_file=prompt_file)
                if callable(wire_no_tools_fn)
                else None
            )
            facade = sys.modules.get("agentos.provider_catalog.claude_code")
            patched_build = (
                getattr(facade, "_build_claude_cli_command", None)
                if facade is not None
                else None
            )
            if callable(patched_build) and patched_build is not build_claude_command:
                cmd = list(
                    patched_build(
                        binary=resolved_binary,
                        system_prompt_file=prompt_file,
                        model=req_model or None,
                        effort=effort,
                        max_turns=1,
                    )
                )
            else:
                turn_req = CliTurnRequest(
                    binary=resolved_binary,
                    system_prompt_file=prompt_file,
                    model=req_model or None,
                    effort=effort,
                    max_turns=1,
                    tool_server_wiring=fallback_wiring,
                    capabilities=self.adapter.capabilities,
                )
                cmd = self.adapter.build_command(turn_req)
                if turn_req.effort_adjustment is not None:
                    notify_adj = request.get("on_effort_adjusted") if isinstance(request, Mapping) else None
                    if callable(notify_adj):
                        try:
                            notify_adj(turn_req.effort_adjustment, req_model or self.model)
                        except Exception:  # noqa: BLE001
                            pass
            isolated_env = self.adapter.environment(
                merge_with_system_env(self._env),
                max_output_tokens=max_output_tokens,
                tool_timeout_ms=None,
            )
            if (
                getattr(self.adapter, "name", "") == "antigravity"
                and self._popen_factory is None
                and cmd
                and not str(cmd[0]).lower().endswith(".py")
            ):
                from agentos.providers.antigravity_cli.command import (
                    check_antigravity_login_status,
                )

                agy_authed, _ = check_antigravity_login_status(
                    str(cmd[0]),
                    isolated_env,
                    timeout=5.0,
                )
                if not agy_authed:
                    raise ProviderTransportError(
                        "Google Antigravity CLI não está autenticado (auth_required). "
                        "Execute `agy login` no terminal ou conecte sua conta em Configurações → Contas CLI.",
                        status_code=401,
                        exhausted=True,
                        error_kind=CliErrorKind.AUTH,
                    )
            creationflags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            )

            encode_fn = getattr(self.adapter, "encode_user_turn", None)
            if callable(encode_fn):
                encoded_turn = encode_fn(content_blocks).decode("utf-8")
            else:
                user_envelope = {
                    "type": "user",
                    "message": {
                        "role": "user",
                        "content": content_blocks,
                    },
                }
                encoded_turn = json.dumps(user_envelope, ensure_ascii=False) + "\n"

            if self._popen_factory is not None:
                try:
                    proc = self._popen_factory(
                        cmd,
                        cwd=safe_cwd,
                        env=isolated_env,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
                except TypeError:
                    proc = self._popen_factory(
                        cmd,
                        env=isolated_env,
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                    )
            else:
                proc = subprocess.Popen(
                    cmd,
                    cwd=safe_cwd,
                    env=isolated_env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                )
                if os.name == "nt" and isinstance(getattr(proc, "pid", None), int) and proc.pid > 0:
                    try:
                        from agentos.hooks.processes import _WindowsJob

                        win_job = _WindowsJob(kill_on_close=True)
                        raw_handle = getattr(proc, "_handle", None)
                        win_job.assign(
                            proc.pid,
                            root_handle=int(raw_handle) if raw_handle is not None else None,
                        )
                    except Exception:
                        if win_job is not None:
                            try:
                                win_job.close()
                            except Exception:
                                pass
                            win_job = None

            line_queue: queue.Queue[str | None] = queue.Queue()

            def _read_stdout() -> None:
                try:
                    stdout_stream = getattr(proc, "stdout", None)
                    if stdout_stream is not None:
                        for raw_line in stdout_stream:
                            line_queue.put(str(raw_line))
                except Exception:
                    pass
                finally:
                    line_queue.put(None)

            is_antigravity_adapter = getattr(self.adapter, "name", "") == "antigravity"

            def _read_stderr() -> None:
                try:
                    stderr_stream = getattr(proc, "stderr", None)
                    if stderr_stream is not None:
                        lines_iter = (
                            iter(stderr_stream.readline, "")
                            if hasattr(stderr_stream, "readline")
                            else (stderr_stream.read() or "").splitlines(keepends=True)
                        )
                        for raw_err_line in lines_iter:
                            if not raw_err_line:
                                break
                            text_line = str(raw_err_line)
                            stderr_chunks.append(text_line)
                            if is_antigravity_adapter:
                                from agentos.providers.antigravity_cli.command import (
                                    invalidate_antigravity_login_cache,
                                    is_antigravity_auth_prompt_text,
                                )

                                if is_antigravity_auth_prompt_text(text_line):
                                    invalidate_antigravity_login_cache()
                                    kill_process_tree(proc)
                                    break
                except Exception:
                    pass

            stdout_thread = threading.Thread(target=_read_stdout, daemon=True)
            stderr_thread = threading.Thread(target=_read_stderr, daemon=True)
            stdout_thread.start()
            stderr_thread.start()

            if getattr(proc, "stdin", None) is not None:
                try:
                    proc.stdin.write(encoded_turn)
                    proc.stdin.flush()
                except Exception:
                    pass
                try:
                    proc.stdin.close()
                except Exception:
                    pass

            saw_stream_thinking = False
            saw_stream_text = False
            emitted_any_tool_call = False
            last_empty_thinking_at: float | None = None
            tool_parser = ToolCallStreamParser(allowed_names=allowed_now)

            hard_deadline = mono_started + max_wall_clock
            deadline = min(hard_deadline, mono_started + effective_timeout)

            def _handle_tp_events(
                tp_events: Sequence[TextProtocolEvent],
            ) -> Iterator[NormalizedStreamItem]:
                nonlocal sequence, emitted_any_tool_call
                for tp_ev in tp_events:
                    if tp_ev.kind == "text" and tp_ev.text:
                        sequence += 1
                        yield NormalizedStreamItem(
                            StreamKind.TEXT, sequence, text=tp_ev.text
                        )
                    elif tp_ev.kind == "tool_call":
                        emitted_any_tool_call = True
                        sequence += 1
                        yield NormalizedStreamItem(
                            StreamKind.TOOL_CALL,
                            sequence,
                            tool_call_id=tp_ev.call_id,
                            tool_name=tp_ev.name,
                            arguments_delta=tp_ev.arguments,
                        )
                    elif tp_ev.kind == "stop":
                        kill_process_tree(proc)

            while True:
                if effective_cancel is not None and effective_cancel():
                    kill_process_tree(proc)
                    return

                if time.monotonic() >= deadline:
                    kill_process_tree(proc)
                    raise ProviderTransportError(
                        f"Claude Code CLI timed out after {effective_timeout:.1f}s"
                    )

                try:
                    raw_line = line_queue.get(timeout=0.05)
                except queue.Empty:
                    continue

                if raw_line is None:
                    break

                deadline = min(
                    hard_deadline, time.monotonic() + effective_timeout
                )
                from agentos.providers.claude_cli.native_loop import (
                    find_forbidden_item_kind,
                )

                bad_raw_kind = find_forbidden_item_kind(
                    self.adapter.capabilities.forbidden_item_kinds,
                    raw_line=raw_line,
                )
                if bad_raw_kind is not None:
                    kill_process_tree(proc)
                    raise CliSecurityAbort(
                        f"CLI emitted forbidden item kind '{bad_raw_kind}' (native tools must remain disabled)."
                    )
                cli_events = parser.feed_line(raw_line)
                should_break = False

                for ev in cli_events:
                    bad_ev_kind = find_forbidden_item_kind(
                        self.adapter.capabilities.forbidden_item_kinds,
                        raw=ev.raw if isinstance(ev.raw, Mapping) else None,
                        tool_name=ev.tool_name,
                    )
                    if bad_ev_kind is not None:
                        kill_process_tree(proc)
                        raise CliSecurityAbort(
                            f"CLI emitted forbidden item kind '{bad_ev_kind}' (native tools must remain disabled)."
                        )
                    if ev.kind == CliEventKind.INIT:
                        if parser.init is not None:
                            api_key_source = parser.init.api_key_source.strip()
                            if api_key_source.lower() != "none":
                                kill_process_tree(proc)
                                raise CliSecurityAbort(
                                    f"Security abort: Claude CLI reported apiKeySource={api_key_source!r} instead of 'none'. "
                                    "Refusing to run to prevent unexpected API token charges; only OAuth subscription is permitted."
                                )
                    elif ev.kind == CliEventKind.ERROR:
                        kill_process_tree(proc)
                        raise ProviderTransportError(
                            ev.text or "Claude CLI error"
                        )
                    elif parser.init is None and not (
                        ev.kind == CliEventKind.RATE_LIMIT
                        or (
                            ev.kind == CliEventKind.RESULT
                            and parser.result is not None
                            and parser.result.is_error
                        )
                    ):
                        # Nothing visible (text, thinking, tools, usage or a successful result) counts before
                        # the init proved the run is on the subscription; an error result is classified below.
                        kill_process_tree(proc)
                        raise CliSecurityAbort(
                            f"Security abort: Claude CLI emitted {ev.kind.value!r} before system/init packet."
                        )
                    elif ev.kind == CliEventKind.THINKING_DELTA:
                        if ev.text:
                            saw_stream_thinking = True
                            sequence += 1
                            yield NormalizedStreamItem(
                                StreamKind.THINKING,
                                sequence,
                                thinking=ev.text,
                            )
                        else:
                            now_th = self._clock()
                            if (
                                last_empty_thinking_at is None
                                or (now_th - last_empty_thinking_at) >= 2.0
                            ):
                                last_empty_thinking_at = now_th
                                sequence += 1
                                yield NormalizedStreamItem(
                                    StreamKind.THINKING,
                                    sequence,
                                    thinking="",
                                )
                    elif ev.kind == CliEventKind.THINKING_SIGNATURE:
                        if ev.text:
                            sequence += 1
                            yield NormalizedStreamItem(
                                StreamKind.THINKING,
                                sequence,
                                signature=ev.text,
                            )
                    elif ev.kind == CliEventKind.TEXT_DELTA:
                        if ev.text:
                            saw_stream_text = True
                            yield from _handle_tp_events(
                                tool_parser.feed(ev.text)
                            )
                            if tool_parser.stopped:
                                should_break = True
                                break
                    elif ev.kind == CliEventKind.TOOL_USE_END and not withheld:
                        resolved = resolve_native_tool_call(
                            ev.tool_name or "",
                            ev.tool_input or {},
                            allowed_now,
                        )
                        if resolved is not None:
                            mapped_name, args_json = resolved
                            emitted_any_tool_call = True
                            sequence += 1
                            yield NormalizedStreamItem(
                                StreamKind.TOOL_CALL,
                                sequence,
                                tool_call_id=ev.tool_use_id or "",
                                tool_name=mapped_name,
                                arguments_delta=args_json,
                            )
                    elif ev.kind == CliEventKind.RESULT:
                        if parser.result is not None and parser.result.is_error:
                            err_info = self.adapter.classify_error(
                                parser.result, parser.rate_limit
                            )
                            raise error_info_to_transport_error(err_info)
                        if (
                            not saw_stream_text
                            and parser.result is not None
                            and parser.result.result_text.strip()
                        ):
                            saw_stream_text = True
                            yield from _handle_tp_events(
                                tool_parser.feed(parser.result.result_text)
                            )
                        should_break = True
                        break

                if should_break:
                    break

            for pending_ev in parser.flush_pending():
                if pending_ev.kind == CliEventKind.TOOL_USE_END and not withheld:
                    resolved = resolve_native_tool_call(
                        pending_ev.tool_name or "",
                        pending_ev.tool_input or {},
                        allowed_now,
                    )
                    if resolved is not None:
                        mapped_name, args_json = resolved
                        emitted_any_tool_call = True
                        sequence += 1
                        yield NormalizedStreamItem(
                            StreamKind.TOOL_CALL,
                            sequence,
                            tool_call_id=pending_ev.tool_use_id or "",
                            tool_name=mapped_name,
                            arguments_delta=args_json,
                        )

            yield from _handle_tp_events(tool_parser.finish())

            if effective_cancel is not None and effective_cancel():
                kill_process_tree(proc)
                return

            if parser.result is None and not tool_parser.stopped:
                if stderr_thread is not None:
                    stderr_thread.join(timeout=0.2)
                exit_code = proc.poll()
                stderr_text = "".join(stderr_chunks).strip()
                if (exit_code is not None and exit_code != 0) or (
                    not saw_stream_text
                    and not saw_stream_thinking
                    and not emitted_any_tool_call
                    and stderr_text
                ):
                    if is_antigravity_adapter:
                        from agentos.providers.antigravity_cli.command import (
                            invalidate_antigravity_login_cache,
                            is_antigravity_auth_prompt_text,
                        )

                        if is_antigravity_auth_prompt_text(stderr_text):
                            invalidate_antigravity_login_cache()
                            raise ProviderTransportError(
                                "Google Antigravity CLI requer autenticação (auth_required). "
                                "Execute `agy login` no terminal ou conecte sua conta em Configurações → Contas CLI.",
                                status_code=401,
                                exhausted=True,
                                error_kind=CliErrorKind.AUTH,
                            )
                    raise ProviderTransportError(
                        f"Claude Code CLI exited unexpectedly (code={exit_code}): {stderr_text or 'no output'}"
                    )

            final_usage = parser.latest_usage().to_stream_usage()
            zero_cost = Decimal("0.0")
            sequence += 1
            yield NormalizedStreamItem(
                StreamKind.USAGE,
                sequence,
                usage=final_usage,
                cost=zero_cost,
            )

            sequence += 1
            if emitted_any_tool_call:
                finish_reason = FinishReason.TOOL_CALLS
            elif (
                parser.stop_reason == "max_tokens"
                or tool_parser.saw_unclosed_tool_call
            ):
                finish_reason = FinishReason.LENGTH
            else:
                finish_reason = FinishReason.STOP
            malformed = (
                tool_parser.malformed_calls
                if not emitted_any_tool_call and finish_reason is FinishReason.STOP
                else []
            )
            if malformed:
                _LOGGER.warning(
                    "claude_cli text protocol dropped %d malformed tool call block(s): %s",
                    len(malformed),
                    "; ".join(malformed[:3]),
                )
            yield NormalizedStreamItem(
                StreamKind.FINISH,
                sequence,
                finish_reason=finish_reason,
                usage=final_usage,
                cost=zero_cost,
                error_code=MALFORMED_TEXT_TOOL_CALL if malformed else None,
                text="; ".join(dict.fromkeys(malformed[:3])) if malformed else None,
            )
        finally:
            if fallback_wiring is not None:
                for fpath in getattr(fallback_wiring, "files", ()) or ():
                    try:
                        Path(fpath).unlink(missing_ok=True)
                    except Exception:
                        pass
            exit_code_final: int | None = None
            if proc is not None:
                if proc.poll() is None:
                    kill_process_tree(proc)
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
                for s_attr in ("stdout", "stderr"):
                    s_obj = getattr(proc, s_attr, None)
                    if s_obj is not None:
                        try:
                            s_obj.close()
                        except Exception:
                            pass
                exit_code_final = proc.poll()
            if win_job is not None:
                try:
                    win_job.terminate()
                except Exception:
                    pass
                try:
                    win_job.close()
                except Exception:
                    pass
                win_job = None
            if stdout_thread is not None:
                try:
                    stdout_thread.join(timeout=0.5)
                except Exception:
                    pass
            if stderr_thread is not None:
                try:
                    stderr_thread.join(timeout=0.5)
                except Exception:
                    pass
            if process_cwd is not None:
                try:
                    remove_process_cwd(process_cwd)
                except Exception:
                    pass
            if cmd:
                log_cli_run(
                    argv=cmd,
                    requested_model=req_model,
                    init=parser.init,
                    result=parser.result,
                    exit_code=exit_code_final,
                    duration_s=max(0.0, time.monotonic() - mono_started),
                    stderr_tail="".join(stderr_chunks),
                    mode="text",
                    loggable_command=getattr(self.adapter, "loggable_command", None),
                )
            if ticket is not None:
                ticket.release()


def stream_claude_code_bridge(
    request: Mapping[str, Any] | None = None,
    *,
    base_url: str = DEFAULT_CLAUDE_CLI_BRIDGE_URL,
    model: str = "",
    messages: Iterable[Mapping[str, Any]] = (),
    tools: Iterable[Mapping[str, Any]] = (),
    tool_choice: object = None,
    effort: str | None = None,
    timeout_seconds: float = float(IDLE_TIMEOUT_SECONDS),
    timeout: float | None = None,
    idle_timeout_seconds: float | None = None,
    max_wall_clock_seconds: float | None = None,
    cancel_check: Callable[[], bool] | None = None,
    binary: str | None = None,
    popen_factory: Callable[..., Any] | None = None,
) -> Iterator[NormalizedStreamItem]:
    """Compatibility wrapper around `ClaudeCliProvider(...).stream(...)`."""
    req: dict[str, Any] = dict(request) if isinstance(request, Mapping) else {}
    effective_model = str(model or req.get("model") or "")
    req["model"] = effective_model
    if not req.get("messages"):
        req["messages"] = list(messages)
    if not req.get("tools"):
        req["tools"] = list(tools)
    if tool_choice is not None:
        req["tool_choice"] = tool_choice
    if effort is not None:
        req["effort"] = effort
    if idle_timeout_seconds is not None:
        req["idle_timeout_seconds"] = idle_timeout_seconds
    elif timeout is not None:
        req["timeout"] = timeout
    elif "idle_timeout_seconds" not in req and "timeout" not in req:
        req["timeout_seconds"] = timeout_seconds
    if max_wall_clock_seconds is not None:
        req["max_wall_clock_seconds"] = max_wall_clock_seconds

    provider = ClaudeCliProvider(
        base_url=base_url,
        model=effective_model,
        binary=binary,
        popen_factory=popen_factory,
    )
    try:
        yield from provider.stream(req, cancel_check=cancel_check)
    finally:
        provider.close()
