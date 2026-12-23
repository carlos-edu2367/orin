"""``/v1/themes`` and ``/v1/theme-presets`` HTTP routes for custom themes."""

from __future__ import annotations

import io
import json
import re
import unicodedata
import urllib.parse
import zipfile
from collections.abc import Callable
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from agentos.themes.assets import MAX_IMAGE_BYTES
from agentos.themes.models import (
    MAX_THEME_CSS_BYTES,
    MAX_THEME_JSON_BYTES,
    ThemeAssetError,
    ThemeConflict,
    ThemeCorrupted,
    ThemeError,
    ThemeLimitError,
    ThemeLockTimeoutError,
    ThemeNotFoundError,
    ThemePackageError,
    ThemeValidationError,
    canonical_theme_json,
    normalize_etag,
    validate_theme,
)
from agentos.themes.package import (
    MAX_PACKAGE_COMPRESSED_BYTES,
    export_theme_package,
    import_theme_package,
)
from agentos.themes.presets import PresetStore
from agentos.themes.state import (
    THEME_SCOPES,
    UNSET,
    InvalidThemeReferenceError,
    ThemeState,
    ThemeStateRepository,
    validate_css_sha256,
    validate_theme_ref,
)
from agentos.themes.store import MAX_THEMES_PER_USER, ThemeStore, user_themes_root

from .security import AuthenticatedPrincipal

THEME_CLIENT_HEADER_NAME = "x-orin-theme-client"
THEME_CLIENT_HEADER_VALUE = "1"

# Streaming body limits enforced BEFORE accumulating in memory:
# - Theme JSON + CSS + small envelope/escaping overhead (32 KB)
MAX_THEME_PAYLOAD_BYTES = MAX_THEME_JSON_BYTES + MAX_THEME_CSS_BYTES + 32 * 1024
MAX_CSS_CHECK_BODY_BYTES = MAX_THEME_CSS_BYTES + 32 * 1024
MAX_SMALL_JSON_BYTES = 16 * 1024
MAX_ASSET_BODY_BYTES = MAX_IMAGE_BYTES
MAX_IMPORT_BODY_BYTES = MAX_PACKAGE_COMPRESSED_BYTES

_ASSET_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "private, max-age=31536000, immutable",
}
_CSS_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "private, no-cache",
}

_CTRL_AND_BIDI_RE = re.compile(
    r"[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_FILENAME_FORBIDDEN_RE = re.compile(r'[/\\:*?"<>|;]')
_ASCII_SAFE_RUN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_WINDOWS_RESERVED_STEMS = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


class _PayloadTooLargeError(Exception):
    def __init__(self, max_bytes: int) -> None:
        super().__init__(f"Request body exceeds maximum size of {max_bytes} bytes")
        self.max_bytes = max_bytes


def _normalize_message(message: str, *, max_len: int = 300) -> str:
    text = " ".join(str(message or "").splitlines()).strip()
    if len(text) > max_len:
        text = text[: max_len - 3].rstrip() + "..."
    return text


def _error_response(
    status_code: int,
    code: str,
    message: str,
    *,
    problems: list[dict[str, str]] | None = None,
    extra_error: dict[str, Any] | None = None,
    extra_top: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    sanitized_problems = [
        {
            "path": str(item.get("path", "")),
            "message": _normalize_message(str(item.get("message", ""))),
        }
        for item in (problems or [])
    ]
    error_obj: dict[str, Any] = {
        "code": code,
        "message": _normalize_message(message),
        "problems": sanitized_problems,
    }
    if extra_error:
        error_obj.update(extra_error)
    payload: dict[str, Any] = {"error": error_obj}
    if extra_top:
        payload.update(extra_top)
    return JSONResponse(payload, status_code=status_code, headers=headers)


def _format_etag_header(etag: str) -> str:
    return f'"{normalize_etag(etag)}"'


def _theme_error_response(exc: ThemeError, *, status_override: int | None = None) -> JSONResponse:
    if status_override is not None:
        status = status_override
    elif isinstance(exc, ThemeNotFoundError):
        status = 404
    elif isinstance(exc, ThemeConflict):
        status = 409
    elif isinstance(exc, ThemeCorrupted) or exc.code == "theme_storage_error":
        status = 500
    elif isinstance(exc, ThemeLockTimeoutError):
        status = 503
    elif isinstance(exc, (ThemePackageError, ThemeAssetError)):
        status = 400
    elif isinstance(exc, (ThemeValidationError, ThemeLimitError)):
        status = 422
    else:
        status = 400
    return _error_response(status, exc.code, exc.message, problems=exc.problems)


def _unexpected_error_response(
    exc: Exception,
    *,
    default_code: str = "theme_storage_error",
    default_message: str = "Theme storage operation failed",
) -> JSONResponse:
    """Return a fixed error message by exception class for any non-ThemeError exception."""
    if isinstance(exc, ThemeError):
        return _theme_error_response(exc)
    if isinstance(exc, PermissionError):
        return _error_response(503, "theme_locked", "Theme resource is currently in use")
    if isinstance(exc, OSError):
        return _error_response(500, "theme_storage_error", "Theme storage operation failed")
    return _error_response(500, default_code, default_message)


def _conflict_response(
    exc: ThemeConflict,
    store: ThemeStore,
    theme_id: str,
    *,
    prefer_draft: bool = False,
) -> JSONResponse:
    current_etag: str | None = None
    msg_lower = (exc.message or "").lower()
    want_published = (not prefer_draft) or ("published etag" in msg_lower) or ("base_etag" in msg_lower)
    try:
        if want_published:
            current_etag = store.get_theme(theme_id)["etag"]
        else:
            draft = store.get_draft(theme_id)
            if draft is not None:
                current_etag = draft["etag"]
            else:
                current_etag = store.get_theme(theme_id)["etag"]
    except Exception:
        current_etag = None

    extra_error = {"current_etag": current_etag} if current_etag else None
    extra_top = {"etag": current_etag, "current_etag": current_etag} if current_etag else None
    headers = {"ETag": _format_etag_header(current_etag)} if current_etag else None
    return _error_response(
        409,
        exc.code,
        exc.message,
        problems=exc.problems,
        extra_error=extra_error,
        extra_top=extra_top,
        headers=headers,
    )


def _require_theme_client_header(request: Request) -> JSONResponse | None:
    raw = request.headers.get(THEME_CLIENT_HEADER_NAME)
    if (raw or "").strip() != THEME_CLIENT_HEADER_VALUE:
        return _error_response(
            403,
            "theme_client_header_required",
            "Missing or invalid X-Orin-Theme-Client header",
        )
    return None


def _require_if_match(request: Request) -> tuple[str | None, JSONResponse | None]:
    raw = (request.headers.get("if-match") or "").strip()
    if not raw or not normalize_etag(raw):
        return None, _error_response(
            428,
            "theme_precondition_required",
            "If-Match header with theme ETag is required",
        )
    return raw, None


async def _read_limited_body(request: Request, max_bytes: int) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length.strip())
        except ValueError:
            declared = -1
        if declared > max_bytes:
            raise _PayloadTooLargeError(max_bytes)

    total = 0
    chunks: list[bytes] = []
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > max_bytes:
            raise _PayloadTooLargeError(max_bytes)
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_json_strict(raw_bytes: bytes) -> Any:
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ThemeValidationError(
            [{"path": "", "message": "Request body must be valid UTF-8"}],
            message="Request body must be valid UTF-8",
            code="theme_invalid_json",
        ) from exc

    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Non-standard JSON constant {token!r} is not allowed")

    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate JSON key {key!r}")
            result[key] = value
        return result

    try:
        return json.loads(
            text,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except ValueError as exc:
        raise ThemeValidationError(
            [{"path": "", "message": "Request body must be valid JSON"}],
            message="Request body must be valid JSON",
            code="theme_invalid_json",
        ) from exc


def _parse_theme_mutation_body(
    raw_bytes: bytes,
    *,
    allow_base_etag: bool = False,
    omit_css_as_none: bool = False,
) -> tuple[dict[str, Any], str | None, str | None]:
    parsed = _parse_json_strict(raw_bytes)
    if not isinstance(parsed, dict):
        raise ThemeValidationError(
            [{"path": "", "message": "Request body must be a JSON object"}],
            message="Request body must be a JSON object",
        )

    base_etag: str | None = None
    if "theme" in parsed:
        allowed_keys = {"theme", "css"} | ({"base_etag"} if allow_base_etag else set())
        unknown = sorted(k for k in parsed.keys() if k not in allowed_keys)
        if unknown:
            raise ThemeValidationError(
                [{"path": k, "message": f"Unknown field {k!r}"} for k in unknown],
                message="Unknown fields in request body",
            )
        theme_obj = parsed["theme"]
        if not isinstance(theme_obj, dict):
            raise ThemeValidationError(
                [{"path": "theme", "message": "'theme' must be a JSON object"}],
                message="'theme' must be a JSON object",
            )
        if "css" in parsed:
            raw_css = parsed["css"]
            if raw_css is None:
                css_val: str | None = ""
            elif isinstance(raw_css, str):
                css_val = raw_css
            else:
                raise ThemeValidationError(
                    [{"path": "css", "message": "'css' must be a string or null"}],
                    message="'css' must be a string or null",
                )
        else:
            css_val = None if omit_css_as_none else ""

        if allow_base_etag and "base_etag" in parsed:
            raw_base = parsed["base_etag"]
            if raw_base is not None and not isinstance(raw_base, str):
                raise ThemeValidationError(
                    [{"path": "base_etag", "message": "'base_etag' must be a string or null"}],
                    message="'base_etag' must be a string or null",
                )
            base_etag = raw_base
    elif "schemaVersion" in parsed:
        theme_obj = parsed
        css_val = None if omit_css_as_none else ""
    else:
        raise ThemeValidationError(
            [{"path": "theme", "message": "Request body must include 'theme' object"}],
            message="Request body must include 'theme' object",
        )

    try:
        serialized = canonical_theme_json(theme_obj)
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        # Delegate to validate_theme so unpaired surrogates / non-finite floats (e.g. 1e400)
        # return structured 422 ThemeValidationError with exact paths.
        validate_theme(theme_obj)
        raise ThemeValidationError(
            [{"path": "theme", "message": "Theme contains non-finite number or invalid UTF-8 surrogate"}],
            message="Theme validation failed",
        ) from exc

    if len(serialized) > MAX_THEME_JSON_BYTES:
        raise ThemeValidationError(
            [{"path": "theme", "message": f"theme.json exceeds {MAX_THEME_JSON_BYTES} bytes limit"}],
            message=f"theme.json exceeds {MAX_THEME_JSON_BYTES} bytes limit",
        )

    return theme_obj, css_val, base_etag


def _parse_optional_duplicate_name(raw_bytes: bytes) -> str | None:
    if not raw_bytes.strip():
        return None
    parsed = _parse_json_strict(raw_bytes)
    if not isinstance(parsed, dict):
        raise ThemeValidationError(
            [{"path": "", "message": "Request body must be a JSON object"}],
            message="Request body must be a JSON object",
        )
    unknown = sorted(k for k in parsed.keys() if k != "name")
    if unknown:
        raise ThemeValidationError(
            [{"path": k, "message": f"Unknown field {k!r}"} for k in unknown],
            message="Unknown fields in request body",
        )
    if "name" not in parsed or parsed["name"] is None:
        return None
    name = parsed["name"]
    if not isinstance(name, str) or not name.strip():
        raise ThemeValidationError(
            [{"path": "name", "message": "'name' must be a non-empty string"}],
            message="'name' must be a non-empty string",
        )
    try:
        name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ThemeValidationError(
            [{"path": "name", "message": "'name' must be valid UTF-8"}],
            message="'name' must be valid UTF-8",
        ) from exc
    return name


def _reject_multipart_upload(request: Request) -> JSONResponse | None:
    content_type = (request.headers.get("content-type") or "").strip().lower()
    if content_type.startswith("multipart/"):
        return _error_response(
            415,
            "theme_unsupported_media_type",
            "Multipart uploads are not supported; send raw binary body",
        )
    return None


def _build_export_content_disposition(theme_name: str, theme_id: str) -> str:
    clean_utf8 = _CTRL_AND_BIDI_RE.sub("", theme_name or "")
    clean_utf8 = _FILENAME_FORBIDDEN_RE.sub(" ", clean_utf8)
    clean_utf8 = re.sub(r"\s+", " ", clean_utf8).strip(" .")
    if len(clean_utf8) > 64:
        clean_utf8 = clean_utf8[:64].strip(" .")
    if not clean_utf8 or clean_utf8.lower() in _WINDOWS_RESERVED_STEMS:
        clean_utf8 = theme_id

    normalized = unicodedata.normalize("NFKD", clean_utf8)
    ascii_only = normalized.encode("ascii", "ignore").decode("ascii")
    ascii_stem = _ASCII_SAFE_RUN_RE.sub("-", ascii_only).strip("-.")
    if len(ascii_stem) > 64:
        ascii_stem = ascii_stem[:64].strip("-.")
    if not ascii_stem or ascii_stem.lower() in _WINDOWS_RESERVED_STEMS:
        ascii_stem = theme_id

    utf8_quoted = urllib.parse.quote(f"{clean_utf8}.orintheme", safe="")
    return f'attachment; filename="{ascii_stem}.orintheme"; filename*=UTF-8\'\'{utf8_quoted}'


def _extract_exported_theme_name(zip_bytes: bytes, fallback: str) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            data = json.loads(zf.read("theme.json").decode("utf-8"))
            name = data.get("name")
            if isinstance(name, str) and name.strip():
                return name
    except Exception:
        pass
    return fallback


def _resolve_engine(services: Any) -> Any:
    return (
        getattr(services, "engine", None)
        or getattr(getattr(services, "pulse_store", None), "_engine", None)
        or getattr(getattr(services, "projects", None), "_engine", None)
        or getattr(getattr(services, "conversation_application", None), "_engine", None)
        or getattr(getattr(getattr(services, "conversation_application", None), "store", None), "_engine", None)
        or getattr(getattr(services, "events", None), "_engine", None)
        or getattr(getattr(services, "conversations", None), "_engine", None)
        or getattr(getattr(services, "accounts", None), "_engine", None)
    )


def _resolve_state_repo(services: Any) -> ThemeStateRepository:
    explicit = getattr(services, "theme_state", None)
    if explicit is not None:
        return explicit
    engine = _resolve_engine(services)
    if engine is None:
        raise RuntimeError("Database engine is unavailable for theme state")
    return ThemeStateRepository(engine)


def _resolve_preset_store(services: Any) -> PresetStore:
    explicit = getattr(services, "theme_preset_store", None)
    if explicit is not None:
        return explicit
    return PresetStore()


def _sanitize_summary_error(item: dict[str, Any]) -> dict[str, Any]:
    err = item.get("error")
    if isinstance(err, dict):
        item["error"] = {
            "code": str(err.get("code", "theme_corrupted")),
            "message": _normalize_message(str(err.get("message", "Theme is corrupted"))),
            "problems": [
                {
                    "path": str(p.get("path", "")),
                    "message": _normalize_message(str(p.get("message", ""))),
                }
                for p in (err.get("problems") or [])
                if isinstance(p, dict)
            ],
        }
    return item


def _apply_css_approval(
    doc: dict[str, Any],
    *,
    user_id: str,
    state_repo: ThemeStateRepository | None,
    is_summary: bool,
) -> dict[str, Any]:
    out = dict(doc)
    if "error" in out:
        _sanitize_summary_error(out)
        if is_summary:
            out.pop("css_sha256", None)
        return out

    css_sha = out.get("css_sha256")
    if (
        isinstance(css_sha, str)
        and css_sha
        and state_repo is not None
        and out.get("ref", "").startswith("custom:")
    ):
        try:
            if state_repo.is_css_approved(user_id, str(out["id"]), css_sha):
                out["css"] = "approved"
        except Exception:
            pass

    if is_summary:
        out.pop("css_sha256", None)
    return out


def _format_draft_response(draft: dict[str, Any]) -> dict[str, Any]:
    return {
        "theme": draft["theme"],
        "css": draft["css"],
        "etag": draft["etag"],
        "origin": draft["origin"],
        "base_etag": draft["base_etag"],
        "assets": draft["assets"],
    }


def _parse_css_check_body(raw_bytes: bytes) -> tuple[str | None, bool]:
    if not raw_bytes or not raw_bytes.strip():
        return None, False
    parsed = _parse_json_strict(raw_bytes)
    if not isinstance(parsed, dict):
        raise ThemeValidationError(
            [{"path": "", "message": "Request body must be a JSON object"}],
            message="Request body must be a JSON object",
        )
    unknown = sorted(k for k in parsed.keys() if k not in {"css", "draft"})
    if unknown:
        raise ThemeValidationError(
            [{"path": k, "message": f"Unknown field {k!r}"} for k in unknown],
            message="Unknown fields in CSS check request body",
        )
    css_val = parsed.get("css")
    if css_val is not None and not isinstance(css_val, str):
        raise ThemeValidationError(
            [{"path": "css", "message": "'css' must be a string or null"}],
            message="'css' must be a string or null",
        )
    draft_val = parsed.get("draft", False)
    if not isinstance(draft_val, bool):
        raise ThemeValidationError(
            [{"path": "draft", "message": "'draft' must be a boolean"}],
            message="'draft' must be a boolean",
        )
    return css_val, draft_val


def _parse_css_approve_body(raw_bytes: bytes) -> str:
    if not raw_bytes or not raw_bytes.strip():
        raise ThemeValidationError(
            [{"path": "css_sha256", "message": "'css_sha256' is required"}],
            message="'css_sha256' is required",
        )
    parsed = _parse_json_strict(raw_bytes)
    if not isinstance(parsed, dict):
        raise ThemeValidationError(
            [{"path": "", "message": "Request body must be a JSON object"}],
            message="Request body must be a JSON object",
        )
    unknown = sorted(k for k in parsed.keys() if k != "css_sha256")
    if unknown:
        raise ThemeValidationError(
            [{"path": k, "message": f"Unknown field {k!r}"} for k in unknown],
            message="Unknown fields in CSS approve request body",
        )
    raw_sha = parsed.get("css_sha256")
    if not isinstance(raw_sha, str):
        raise ThemeValidationError(
            [{"path": "css_sha256", "message": "'css_sha256' must be a 64-character hex string"}],
            message="'css_sha256' must be a 64-character hex string",
        )
    return validate_css_sha256(raw_sha, path="css_sha256")


def _build_filtered_css_response(request: Request, css_text: str, etag_value: str) -> Response:
    etag_header = _format_etag_header(etag_value)
    headers = {**_CSS_SECURITY_HEADERS, "ETag": etag_header}

    if_none_match = request.headers.get("if-none-match")
    if if_none_match:
        candidates = [normalize_etag(part) for part in if_none_match.split(",")]
        if "*" in candidates or etag_value in candidates:
            return Response(status_code=304, headers=headers)

    return Response(
        content=css_text.encode("utf-8"),
        media_type="text/css; charset=utf-8",
        headers=headers,
    )


def _build_asset_bytes_response(request: Request, content: bytes, media_type: str, asset_name: str) -> Response:
    etag_header = _format_etag_header(asset_name)
    headers = {**_ASSET_SECURITY_HEADERS, "ETag": etag_header}

    if_none_match = request.headers.get("if-none-match")
    if if_none_match:
        candidates = [normalize_etag(part) for part in if_none_match.split(",")]
        if "*" in candidates or asset_name in candidates:
            return Response(status_code=304, headers=headers)

    return Response(
        content=content,
        media_type=media_type,
        headers=headers,
    )


def _resolve_active_payload(
    *,
    user_id: str,
    store: ThemeStore,
    preset_store: PresetStore,
    state_repo: ThemeStateRepository,
    initial_state: ThemeState | None = None,
) -> dict[str, Any]:
    state = initial_state if initial_state is not None else state_repo.get(user_id)
    themes: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    seen_missing: set[str] = set()
    deleted_custom_ids: list[str] = []
    deleted_preset_scopes: dict[str, None] = {}
    # Cache lookup outcomes by ref so multiple scopes pointing at the same ref do one read.
    lookup_cache: dict[str, tuple[str, dict[str, Any] | None]] = {}

    for scope in THEME_SCOPES:
        ref = state.refs[scope]
        if ref is None or ref.startswith("builtin:"):
            continue

        if ref not in lookup_cache:
            if ref.startswith("custom:"):
                theme_id = ref[len("custom:") :]
                try:
                    doc = store.get_theme(theme_id)
                    doc = _apply_css_approval(doc, user_id=user_id, state_repo=state_repo, is_summary=False)
                    lookup_cache[ref] = ("ok", doc)
                except ThemeNotFoundError:
                    lookup_cache[ref] = ("deleted_custom", None)
                except ThemeCorrupted:
                    lookup_cache[ref] = ("corrupted", None)
            elif ref.startswith("preset:"):
                slug = ref[len("preset:") :]
                try:
                    doc = preset_store.get_preset(slug)
                    lookup_cache[ref] = ("ok", doc)
                except ThemeNotFoundError:
                    lookup_cache[ref] = ("deleted_preset", None)
                except ThemeCorrupted:
                    lookup_cache[ref] = ("corrupted", None)
            else:
                lookup_cache[ref] = ("corrupted", None)

        status, doc = lookup_cache[ref]
        if status == "ok" and doc is not None:
            themes[ref] = doc
        elif status == "deleted_custom":
            if ref not in seen_missing:
                seen_missing.add(ref)
                missing.append(ref)
            tid = ref[len("custom:") :]
            if tid not in deleted_custom_ids:
                deleted_custom_ids.append(tid)
        elif status == "deleted_preset":
            if ref not in seen_missing:
                seen_missing.add(ref)
                missing.append(ref)
            deleted_preset_scopes[scope] = None
        elif status == "corrupted":
            # Corrupted themes are reported in `missing` and NEVER auto-cleared.
            if ref not in seen_missing:
                seen_missing.add(ref)
                missing.append(ref)

    for tid in deleted_custom_ids:
        state = state_repo.clear_theme(user_id, tid)
    if deleted_preset_scopes:
        state = state_repo.update(user_id, refs=deleted_preset_scopes)

    return {
        "revision": state.revision,
        "use_theme_layout": state.use_theme_layout,
        "refs": state.refs,
        "themes": themes,
        "missing": missing,
    }


def register_theme_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    def principal(request: Request, *, mutable: bool, purpose: str) -> AuthenticatedPrincipal:
        current = principal_for(request, mutable=mutable)
        action = "themes.write" if mutable else "themes.read"
        if mutable:
            services.security.check_rate_limit(current, action=action, origin=request.headers.get("origin"))
        services.security.authorize(current, action=action, resource_id=None, purpose=purpose)
        return current

    async def prepare_mutation(request: Request, *, purpose: str) -> tuple[AuthenticatedPrincipal | None, JSONResponse | None]:
        current = await run_in_threadpool(lambda: principal(request, mutable=True, purpose=purpose))
        rejected = _require_theme_client_header(request)
        if rejected is not None:
            return None, rejected
        return current, None

    # ------------------------------------------------------------------
    # Static / collection routes FIRST (/active and /import before /{theme_id})
    # ------------------------------------------------------------------

    @app.get("/v1/themes")
    async def list_themes(request: Request) -> JSONResponse:
        def _load() -> JSONResponse:
            current = principal(request, mutable=False, purpose="themes.list")
            store = ThemeStore(user_themes_root(current.user_id))
            preset_store = _resolve_preset_store(services)
            state_repo = _resolve_state_repo(services)
            try:
                raw_themes = store.list_themes()
                raw_presets = preset_store.list_presets()
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)

            themes = [
                _apply_css_approval(item, user_id=current.user_id, state_repo=state_repo, is_summary=True)
                for item in raw_themes
            ]
            presets = [
                _apply_css_approval(item, user_id=current.user_id, state_repo=None, is_summary=True)
                for item in raw_presets
            ]
            return JSONResponse(
                {
                    "themes": themes,
                    "presets": presets,
                    "limits": {"themes": MAX_THEMES_PER_USER},
                }
            )

        return await run_in_threadpool(_load)

    @app.post("/v1/themes")
    async def create_theme(request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.create")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_THEME_PAYLOAD_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _create() -> JSONResponse:
            try:
                theme_obj, css_val, _base = _parse_theme_mutation_body(raw_body, omit_css_as_none=False)
                store = ThemeStore(user_themes_root(current.user_id))
                doc = store.create_theme(theme_obj, css=css_val or "")
            except ThemeError as exc:
                status = 400 if exc.code == "theme_invalid_json" else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            state_repo = _resolve_state_repo(services)
            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, status_code=201, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_create)

    @app.get("/v1/themes/active")
    async def get_active_themes(request: Request) -> JSONResponse:
        def _load() -> JSONResponse:
            current = principal(request, mutable=False, purpose="themes.active.get")
            store = ThemeStore(user_themes_root(current.user_id))
            preset_store = _resolve_preset_store(services)
            state_repo = _resolve_state_repo(services)
            try:
                payload = _resolve_active_payload(
                    user_id=current.user_id,
                    store=store,
                    preset_store=preset_store,
                    state_repo=state_repo,
                )
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc, default_code="theme_state_error", default_message="Failed to load active themes")
            return JSONResponse(payload)

        return await run_in_threadpool(_load)

    @app.put("/v1/themes/active")
    async def put_active_themes(request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.active.update")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_SMALL_JSON_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _update() -> JSONResponse:
            try:
                parsed = _parse_json_strict(raw_body)
            except ThemeError as exc:
                return _theme_error_response(exc, status_override=400)

            if not isinstance(parsed, dict):
                return _error_response(
                    422,
                    "theme_invalid",
                    "Request body must be a JSON object",
                    problems=[{"path": "", "message": "Request body must be a JSON object"}],
                )

            unknown = sorted(k for k in parsed.keys() if k not in {"refs", "use_theme_layout"})
            if unknown:
                return _error_response(
                    422,
                    "theme_invalid",
                    "Unknown fields in active theme update",
                    problems=[{"path": k, "message": f"Unknown field {k!r}"} for k in unknown],
                )

            refs_update: dict[str, str | None] | None = None
            if "refs" in parsed:
                raw_refs = parsed["refs"]
                if not isinstance(raw_refs, dict):
                    return _error_response(
                        422,
                        "theme_invalid",
                        "'refs' must be a JSON object",
                        problems=[{"path": "refs", "message": "'refs' must be a JSON object"}],
                    )
                refs_update = {}
                for scope, ref_val in raw_refs.items():
                    if scope not in THEME_SCOPES:
                        return _error_response(
                            422,
                            "theme_invalid",
                            f"Unknown theme scope {scope!r}",
                            problems=[{"path": f"refs.{scope}", "message": f"Unknown theme scope {scope!r}"}],
                        )
                    try:
                        refs_update[scope] = validate_theme_ref(ref_val, path=f"refs.{scope}")
                    except InvalidThemeReferenceError as exc:
                        return _theme_error_response(exc, status_override=422)

            use_theme_layout: bool | Any = UNSET
            if "use_theme_layout" in parsed:
                raw_layout = parsed["use_theme_layout"]
                if not isinstance(raw_layout, bool):
                    return _error_response(
                        422,
                        "theme_invalid",
                        "'use_theme_layout' must be a boolean",
                        problems=[{"path": "use_theme_layout", "message": "'use_theme_layout' must be a boolean"}],
                    )
                use_theme_layout = raw_layout

            store = ThemeStore(user_themes_root(current.user_id))
            preset_store = _resolve_preset_store(services)
            state_repo = _resolve_state_repo(services)

            # Verify every referenced custom theme or preset exists and belongs to the caller.
            if refs_update:
                checked_refs: set[str] = set()
                for scope, ref in refs_update.items():
                    if ref is None or ref.startswith("builtin:") or ref in checked_refs:
                        continue
                    if ref.startswith("custom:"):
                        tid = ref[len("custom:") :]
                        try:
                            store.get_theme(tid)
                        except ThemeNotFoundError:
                            return _error_response(
                                404,
                                "theme_not_found",
                                f"Referenced theme {ref!r} not found",
                                problems=[{"path": f"refs.{scope}", "message": f"Theme {tid!r} not found"}],
                            )
                        except ThemeLockTimeoutError as exc:
                            return _theme_error_response(exc)
                        except ThemeCorrupted as exc:
                            return _error_response(
                                500,
                                exc.code,
                                exc.message,
                                problems=[{"path": f"refs.{scope}", "message": exc.message}],
                            )
                    elif ref.startswith("preset:"):
                        slug = ref[len("preset:") :]
                        try:
                            preset_store.get_preset(slug)
                        except ThemeNotFoundError:
                            return _error_response(
                                404,
                                "theme_not_found",
                                f"Referenced preset {ref!r} not found",
                                problems=[{"path": f"refs.{scope}", "message": f"Preset {slug!r} not found"}],
                            )
                        except ThemeCorrupted as exc:
                            return _error_response(
                                500,
                                exc.code,
                                exc.message,
                                problems=[{"path": f"refs.{scope}", "message": exc.message}],
                            )
                    checked_refs.add(ref)

            try:
                state = state_repo.update(
                    current.user_id,
                    refs=refs_update,
                    use_theme_layout=use_theme_layout,
                )
            except InvalidThemeReferenceError as exc:
                return _theme_error_response(exc, status_override=422)
            except Exception:
                return _error_response(500, "theme_state_error", "Failed to update active theme state")

            try:
                payload = _resolve_active_payload(
                    user_id=current.user_id,
                    store=store,
                    preset_store=preset_store,
                    state_repo=state_repo,
                    initial_state=state,
                )
            except ThemeError as exc:
                # The choice is already saved; repeating the same request is harmless.
                return _theme_error_response(exc)
            return JSONResponse(payload)

        return await run_in_threadpool(_update)

    @app.post("/v1/themes/import")
    async def import_theme(request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.import")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        multipart_err = _reject_multipart_upload(request)
        if multipart_err is not None:
            return multipart_err

        try:
            zip_bytes = await _read_limited_body(request, MAX_IMPORT_BODY_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        if not zip_bytes:
            return _error_response(
                400,
                "theme_package_invalid",
                "Empty theme package",
                problems=[{"path": "package", "message": "Package body is empty"}],
            )

        def _import() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                doc = import_theme_package(store, zip_bytes)
            except ThemeError as exc:
                status = 400 if isinstance(exc, (ThemePackageError, ThemeValidationError, ThemeAssetError)) else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            state_repo = _resolve_state_repo(services)
            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, status_code=201, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_import)

    # ------------------------------------------------------------------
    # Per-theme routes (/{theme_id})
    # ------------------------------------------------------------------

    @app.get("/v1/themes/{theme_id}")
    async def get_theme(theme_id: str, request: Request) -> JSONResponse:
        def _load() -> JSONResponse:
            current = principal(request, mutable=False, purpose="themes.get")
            store = ThemeStore(user_themes_root(current.user_id))
            state_repo = _resolve_state_repo(services)
            try:
                doc = store.get_theme(theme_id)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)
            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_load)

    @app.put("/v1/themes/{theme_id}")
    async def replace_theme(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.replace")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        if_match, precond_err = _require_if_match(request)
        if precond_err is not None or if_match is None:
            return precond_err  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_THEME_PAYLOAD_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _replace() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                theme_obj, css_val, _base = _parse_theme_mutation_body(raw_body, omit_css_as_none=True)
                doc = store.replace_theme(theme_id, theme_obj, expected_etag=if_match, css=css_val)
            except ThemeConflict as exc:
                return _conflict_response(exc, store, theme_id, prefer_draft=False)
            except ThemeError as exc:
                status = 400 if exc.code == "theme_invalid_json" else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            state_repo = _resolve_state_repo(services)
            try:
                state_repo.bump(current.user_id)
            except Exception:
                return _error_response(500, "theme_state_error", "Failed to update active theme revision")

            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_replace)

    @app.delete("/v1/themes/{theme_id}")
    async def delete_theme(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.delete")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        def _delete() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                store.delete_theme(theme_id)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)

            state_repo = _resolve_state_repo(services)
            try:
                state = state_repo.clear_theme(current.user_id, theme_id)
            except Exception:
                return _error_response(500, "theme_state_error", "Failed to clear deleted theme state")

            return JSONResponse({"deleted": True, "id": theme_id, "revision": state.revision})

        return await run_in_threadpool(_delete)

    @app.post("/v1/themes/{theme_id}/duplicate")
    async def duplicate_theme(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.duplicate")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_SMALL_JSON_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _duplicate() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                name = _parse_optional_duplicate_name(raw_body)
                doc = store.duplicate_theme(theme_id, name=name)
            except ThemeError as exc:
                status = 400 if exc.code == "theme_invalid_json" else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            state_repo = _resolve_state_repo(services)
            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, status_code=201, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_duplicate)

    @app.post("/v1/themes/{theme_id}/assets")
    async def upload_theme_asset(theme_id: str, request: Request, kind: str = "auto") -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.assets.upload")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        clean_kind = (kind or "auto").strip().lower()
        if clean_kind not in {"auto", "image", "font"}:
            return _error_response(
                422,
                "theme_asset_invalid",
                "Invalid asset kind; expected 'auto', 'image', or 'font'",
                problems=[{"path": "kind", "message": "Must be 'auto', 'image', or 'font'"}],
            )
        typed_kind: Literal["auto", "image", "font"] = clean_kind  # type: ignore[assignment]

        multipart_err = _reject_multipart_upload(request)
        if multipart_err is not None:
            return multipart_err

        try:
            asset_bytes = await _read_limited_body(request, MAX_ASSET_BODY_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _upload() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                meta = store.add_asset(theme_id, asset_bytes, kind=typed_kind)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)
            return JSONResponse(meta, status_code=201)

        return await run_in_threadpool(_upload)

    @app.get("/v1/themes/{theme_id}/assets/{asset_name}")
    async def get_theme_asset(theme_id: str, asset_name: str, request: Request) -> Response:
        def _load() -> tuple[bytes, str] | JSONResponse:
            current = principal(request, mutable=False, purpose="themes.assets.get")
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                return store.read_asset_bytes(theme_id, asset_name)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)

        result = await run_in_threadpool(_load)
        if isinstance(result, JSONResponse):
            return result
        asset_bytes, media_type = result
        return _build_asset_bytes_response(request, asset_bytes, media_type, asset_name)

    @app.get("/v1/themes/{theme_id}/css/source")
    async def get_theme_css_source(theme_id: str, request: Request) -> JSONResponse:
        def _load_source() -> JSONResponse:
            current = principal(request, mutable=False, purpose="themes.css.source")
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                store.get_theme(theme_id)
                raw_css, css_sha256 = store.get_css(theme_id, draft=False)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)

            return JSONResponse(
                content={
                    "css": raw_css or "",
                    "css_sha256": css_sha256,
                },
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "no-store",
                    "Cross-Origin-Resource-Policy": "same-origin",
                },
            )

        return await run_in_threadpool(_load_source)

    @app.get("/v1/themes/{theme_id}/css")
    async def get_theme_css(theme_id: str, request: Request) -> Response:
        def _load() -> tuple[str, str] | JSONResponse:
            current = principal(request, mutable=False, purpose="themes.css.get")
            store = ThemeStore(user_themes_root(current.user_id))
            state_repo = _resolve_state_repo(services)
            try:
                doc = store.get_theme(theme_id)
                raw_css, css_sha256 = store.get_css(theme_id, draft=False)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)

            if not css_sha256 or not raw_css:
                return _error_response(404, "theme_css_not_found", "Theme has no active CSS")

            try:
                approved = state_repo.is_css_approved(current.user_id, theme_id, css_sha256)
            except Exception:
                return _error_response(500, "theme_state_error", "Failed to verify CSS approval state")

            if not approved:
                return _error_response(
                    404,
                    "theme_css_not_approved",
                    "Theme CSS is not approved for the current hash",
                )

            from agentos.themes.css_filter import (
                MAX_OUTPUT_CSS_BYTES,
                compute_filtered_css_etag,
                filter_theme_css,
            )

            try:
                filtered = filter_theme_css(
                    raw_css,
                    theme_id,
                    etag=doc["etag"],
                    assets=doc["assets"],
                )
            except Exception as exc:
                return _unexpected_error_response(exc)

            if not filtered.ok or len(filtered.css.encode("utf-8")) > MAX_OUTPUT_CSS_BYTES:
                return _error_response(
                    404,
                    "theme_css_not_available",
                    "Theme CSS failed security filter limits",
                )

            etag_value = compute_filtered_css_etag(theme_id, css_sha256, filtered.css)
            return filtered.css, etag_value

        result = await run_in_threadpool(_load)
        if isinstance(result, JSONResponse):
            return result
        css_text, etag_value = result
        return _build_filtered_css_response(request, css_text, etag_value)

    @app.post("/v1/themes/{theme_id}/css/check")
    async def check_theme_css(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.css.check")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_CSS_CHECK_BODY_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _check() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                inline_css, use_draft = _parse_css_check_body(raw_body)
                if inline_css is not None:
                    doc = store.get_theme(theme_id)
                    etag = doc["etag"]
                    assets = doc["assets"]
                    target_css = inline_css
                else:
                    etag, assets, target_css, _sha = store.get_css_check_context(
                        theme_id, draft=use_draft
                    )
            except ThemeError as exc:
                status = 400 if exc.code == "theme_invalid_json" else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            from agentos.themes.css_filter import filter_theme_css

            try:
                filtered = filter_theme_css(
                    target_css,
                    theme_id,
                    etag=etag,
                    assets=assets,
                )
            except Exception as exc:
                return _unexpected_error_response(exc)

            payload = filtered.to_check_dict()
            if inline_css is None:
                payload["source"] = target_css
            return JSONResponse(
                payload,
                headers={
                    "X-Content-Type-Options": "nosniff",
                    "Cache-Control": "no-store",
                },
            )

        return await run_in_threadpool(_check)

    @app.post("/v1/themes/{theme_id}/css/approve")
    async def approve_theme_css(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.css.approve")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_SMALL_JSON_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _approve() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                doc = store.get_theme(theme_id)
                requested_sha = _parse_css_approve_body(raw_body)
            except ThemeError as exc:
                status = 400 if exc.code == "theme_invalid_json" else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            current_sha = doc.get("css_sha256")
            if not isinstance(current_sha, str) or current_sha != requested_sha:
                return _error_response(
                    409,
                    "theme_conflict",
                    "Provided css_sha256 does not match the current published theme CSS",
                    problems=[
                        {
                            "path": "css_sha256",
                            "message": "Hash does not match current published CSS",
                        }
                    ],
                    extra_error={
                        "current_css_sha256": current_sha,
                        "etag": doc["etag"],
                    },
                )

            state_repo = _resolve_state_repo(services)
            try:
                state_repo.approve_css(current.user_id, theme_id, requested_sha)
            except InvalidThemeReferenceError as exc:
                return _theme_error_response(exc, status_override=422)
            except Exception:
                return _error_response(500, "theme_state_error", "Failed to record CSS approval")

            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_approve)

    @app.get("/v1/themes/{theme_id}/export")
    async def export_theme(theme_id: str, request: Request) -> Response:
        def _export() -> tuple[bytes, str] | JSONResponse:
            current = principal(request, mutable=False, purpose="themes.export")
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                zip_bytes = export_theme_package(store, theme_id)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)
            name = _extract_exported_theme_name(zip_bytes, fallback=theme_id)
            return zip_bytes, name

        result = await run_in_threadpool(_export)
        if isinstance(result, JSONResponse):
            return result
        zip_bytes, theme_name = result
        cd = _build_export_content_disposition(theme_name, theme_id)
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={
                "Content-Disposition": cd,
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    @app.get("/v1/themes/{theme_id}/draft")
    async def get_theme_draft(theme_id: str, request: Request) -> JSONResponse:
        def _load() -> JSONResponse:
            current = principal(request, mutable=False, purpose="themes.draft.get")
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                draft = store.get_draft(theme_id)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)
            if draft is None:
                return _error_response(404, "theme_not_found", "Theme has no draft")
            payload = _format_draft_response(draft)
            return JSONResponse(payload, headers={"ETag": _format_etag_header(draft["etag"])})

        return await run_in_threadpool(_load)

    @app.put("/v1/themes/{theme_id}/draft")
    async def put_theme_draft(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.draft.put")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        if_match, precond_err = _require_if_match(request)
        if precond_err is not None or if_match is None:
            return precond_err  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_THEME_PAYLOAD_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _save() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                theme_obj, css_val, base_etag = _parse_theme_mutation_body(
                    raw_body,
                    allow_base_etag=True,
                    omit_css_as_none=True,
                )
                draft = store.save_draft(
                    theme_id,
                    theme_obj,
                    origin="user",
                    css=css_val,
                    expected_etag=if_match,
                    base_etag=base_etag,
                )
            except ThemeConflict as exc:
                return _conflict_response(exc, store, theme_id, prefer_draft=True)
            except ThemeError as exc:
                status = 400 if exc.code == "theme_invalid_json" else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            payload = _format_draft_response(draft)
            return JSONResponse(payload, headers={"ETag": _format_etag_header(draft["etag"])})

        return await run_in_threadpool(_save)

    @app.delete("/v1/themes/{theme_id}/draft")
    async def delete_theme_draft(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.draft.delete")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        def _discard() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                discarded = store.discard_draft(theme_id)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)
            return JSONResponse({"discarded": discarded, "id": theme_id})

        return await run_in_threadpool(_discard)

    @app.post("/v1/themes/{theme_id}/draft/publish")
    async def publish_theme_draft(theme_id: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.draft.publish")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        if_match, precond_err = _require_if_match(request)
        if precond_err is not None or if_match is None:
            return precond_err  # type: ignore[return-value]

        def _publish() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            try:
                doc = store.publish_draft(theme_id, expected_draft_etag=if_match)
            except ThemeConflict as exc:
                return _conflict_response(exc, store, theme_id, prefer_draft=True)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)

            state_repo = _resolve_state_repo(services)
            try:
                state_repo.bump(current.user_id)
            except Exception:
                return _error_response(500, "theme_state_error", "Failed to update active theme revision")

            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_publish)

    # ------------------------------------------------------------------
    # Read-only built-in theme presets (/v1/theme-presets)
    # ------------------------------------------------------------------

    @app.get("/v1/theme-presets")
    async def list_theme_presets(request: Request) -> JSONResponse:
        def _load() -> JSONResponse:
            principal(request, mutable=False, purpose="themes.presets.list")
            preset_store = _resolve_preset_store(services)
            try:
                raw_presets = preset_store.list_presets()
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)
            presets = [
                _apply_css_approval(item, user_id="", state_repo=None, is_summary=True)
                for item in raw_presets
            ]
            return JSONResponse({"presets": presets})

        return await run_in_threadpool(_load)

    @app.get("/v1/theme-presets/{slug}")
    async def get_theme_preset(slug: str, request: Request) -> JSONResponse:
        def _load() -> JSONResponse:
            principal(request, mutable=False, purpose="themes.presets.get")
            preset_store = _resolve_preset_store(services)
            try:
                doc = preset_store.get_preset(slug)
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)
            return JSONResponse(doc, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_load)

    @app.get("/v1/theme-presets/{slug}/assets/{asset_name}")
    async def get_theme_preset_asset(slug: str, asset_name: str, request: Request) -> Response:
        def _load() -> tuple[bytes, str] | JSONResponse:
            principal(request, mutable=False, purpose="themes.presets.assets.get")
            preset_store = _resolve_preset_store(services)
            try:
                asset_path, media_type = preset_store.get_asset_path(slug, asset_name)
                return asset_path.read_bytes(), media_type
            except ThemeError as exc:
                return _theme_error_response(exc)
            except Exception as exc:
                return _unexpected_error_response(exc)

        result = await run_in_threadpool(_load)
        if isinstance(result, JSONResponse):
            return result
        asset_bytes, media_type = result
        return _build_asset_bytes_response(request, asset_bytes, media_type, asset_name)

    @app.post("/v1/theme-presets/{slug}/duplicate")
    async def duplicate_theme_preset(slug: str, request: Request) -> JSONResponse:
        current, rejected = await prepare_mutation(request, purpose="themes.presets.duplicate")
        if rejected is not None or current is None:
            return rejected  # type: ignore[return-value]

        try:
            raw_body = await _read_limited_body(request, MAX_SMALL_JSON_BYTES)
        except _PayloadTooLargeError as exc:
            return _error_response(413, "theme_payload_too_large", str(exc))

        def _duplicate() -> JSONResponse:
            store = ThemeStore(user_themes_root(current.user_id))
            preset_store = _resolve_preset_store(services)
            try:
                name = _parse_optional_duplicate_name(raw_body)
                doc = store.duplicate_preset(slug, preset_store=preset_store, name=name)
            except ThemeError as exc:
                status = 400 if exc.code == "theme_invalid_json" else None
                return _theme_error_response(exc, status_override=status)
            except Exception as exc:
                return _unexpected_error_response(exc)

            state_repo = _resolve_state_repo(services)
            doc = _apply_css_approval(doc, user_id=current.user_id, state_repo=state_repo, is_summary=False)
            return JSONResponse(doc, status_code=201, headers={"ETag": _format_etag_header(doc["etag"])})

        return await run_in_threadpool(_duplicate)


__all__ = [
    "MAX_ASSET_BODY_BYTES",
    "MAX_IMPORT_BODY_BYTES",
    "MAX_SMALL_JSON_BYTES",
    "MAX_THEME_PAYLOAD_BYTES",
    "THEME_CLIENT_HEADER_NAME",
    "THEME_CLIENT_HEADER_VALUE",
    "register_theme_routes",
]
