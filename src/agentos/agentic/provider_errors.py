"""Helpers for classifying and describing provider stream failures safely."""
from __future__ import annotations

from collections.abc import Mapping
import json
import re

from .provider_stream import _redact_secrets
from .retry import status_code_of

_TOOLS_UNSUPPORTED_MARKERS: tuple[str, ...] = (
    "does not support tools",
    "doesn't support tools",
    "tool use is not supported",
    "tools are not supported",
    "does not support function",
    "function calling is not supported",
)


def extract_http_error_detail(exc: BaseException) -> tuple[int | None, str]:
    """Extract ``(status_code, clean_body_snippet)`` from an httpx-like exception chain."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        response = getattr(cur, "response", None)
        if response is not None:
            status_code = getattr(response, "status_code", None)
            raw_text = ""
            try:
                raw_text = response.text or ""
            except Exception:
                try:
                    raw_text = (response.content or b"").decode("utf-8", "replace")
                except Exception:
                    raw_text = ""
            detail = ""
            if raw_text.strip():
                try:
                    parsed = json.loads(raw_text)
                except Exception:
                    parsed = None
                if isinstance(parsed, Mapping):
                    err = parsed.get("error")
                    if isinstance(err, str) and err.strip():
                        detail = err.strip()
                    elif isinstance(err, Mapping) and isinstance(err.get("message"), str) and err["message"].strip():
                        detail = err["message"].strip()
                    elif isinstance(parsed.get("message"), str) and parsed["message"].strip():
                        detail = parsed["message"].strip()
                if not detail:
                    detail = raw_text.strip()
            return (int(status_code) if isinstance(status_code, int) else None), detail
        cur = cur.__cause__ or cur.__context__
    return status_code_of(exc), ""


def is_tools_unsupported_error(exc: BaseException) -> bool:
    """Return True when the provider explicitly rejected tool declarations (e.g. Ollama HTTP 400)."""
    status_code, body_detail = extract_http_error_detail(exc)
    if status_code not in {None, 400, 422}:
        return False
    parts = [body_detail, str(exc)]
    cause = exc.__cause__ or exc.__context__
    if cause is not None:
        parts.append(str(cause))
    haystack = " ".join(part for part in parts if part).lower()
    return any(marker in haystack for marker in _TOOLS_UNSUPPORTED_MARKERS)


def describe_provider_failure(
    exc: BaseException | None,
    *,
    provider: str = "",
    model: str = "",
) -> str | None:
    """Build a short, secret-redacted diagnostic message suitable for logs and UI failure cards."""
    if exc is None:
        return None
    prov = str(provider or "").strip().lower()
    seen: set[int] = set()
    chain: list[BaseException] = []
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__

    is_timeout = any(
        isinstance(item, TimeoutError)
        or "Timeout" in type(item).__name__
        or "timed out" in str(item).lower()
        for item in chain
    )
    if is_timeout:
        if prov == "ollama":
            return (
                "O Ollama demorou demais para responder (timeout). "
                "Reduza a janela de contexto (num_ctx) nas configurações do Ollama ou use um modelo mais leve."
            )
        return "Tempo limite esgotado aguardando resposta do provedor."

    is_connect = any(
        isinstance(item, ConnectionError)
        or "ConnectError" in type(item).__name__
        or "connection refused" in str(item).lower()
        for item in chain
    )
    if is_connect:
        if prov == "ollama":
            return (
                "Não foi possível conectar ao servidor Ollama. "
                "Verifique se o Ollama está em execução e se a URL configurada está correta."
            )
        return "Não foi possível conectar ao provedor."

    status_code, body_detail = extract_http_error_detail(exc)
    if status_code is not None:
        clean_body = re.sub(r"\s+", " ", _redact_secrets(body_detail)).strip()[:200]
        if clean_body:
            return f"Erro HTTP {status_code} do provedor: {clean_body}"
        return f"Erro HTTP {status_code} do provedor."

    raw_msg = re.sub(r"\s+", " ", _redact_secrets(str(exc))).strip()[:240]
    if raw_msg:
        return raw_msg
    return f"Falha na comunicação com {prov or 'o provedor'}" + (f" ({model})" if model else "")


__all__ = [
    "describe_provider_failure",
    "extract_http_error_detail",
    "is_tools_unsupported_error",
]
