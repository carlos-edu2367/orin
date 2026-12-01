"""Fast JSON serialization/deserialization helpers backed by ``orjson``.

Provides a thin wrapper compatible with Orin's existing ``default=str`` semantics
for API responses, SQLite JSON columns, SSE streams, and hot NDJSON parsers,
with automatic fallback to stdlib ``json`` for edge cases that ``orjson`` does
not handle natively (integers outside 64-bit range, lone UTF-16 surrogates,
timezone-aware ``datetime.time``, deep nesting > 256, legacy ``NaN``/``Infinity``
tokens on read, etc.).

Notes:
- Do NOT use ``dumps_bytes`` / ``dumps_str`` to produce canonical ASCII bytes
  for HMAC cursor signatures; keep stdlib ``json.dumps(..., separators=(",", ":"),
  sort_keys=True)`` there so signatures remain byte-for-byte stable.
- Both the ``orjson`` fast path and the stdlib fallback serialize non-finite
  floats (``NaN``, ``Infinity``, ``-Infinity``) as RFC 8259 ``null`` and
  serialize ``@dataclass`` instances as JSON objects (omitting ``_``-prefixed
  fields), so responses stay valid for ``JSON.parse`` and consistent across
  paths.
"""

from __future__ import annotations

import dataclasses
import json
import math
import re
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

import orjson

if TYPE_CHECKING:
    from fastapi.responses import JSONResponse

_DIGIT_TO_ZERO_TABLE = bytes.maketrans(b"123456789", b"000000000")
_NINETEEN_ZEROS = b"0" * 19
_LARGE_INT_BYTES_RE = re.compile(rb"(?:^|[\s,:\[])-?[0-9]{19,}(?=$|[\s,\]}])")


def _default(obj: Any) -> Any:
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        val = float(obj)
        return None if not math.isfinite(val) else val
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {
            field.name: getattr(obj, field.name)
            for field in dataclasses.fields(obj)
            if not field.name.startswith("_")
        }
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    if isinstance(obj, Mapping):
        return dict(obj)
    return str(obj)


def _key_to_str(key: Any) -> str:
    if isinstance(key, str):
        return key
    if isinstance(key, bool):
        return "true" if key else "false"
    if key is None:
        return "null"
    if isinstance(key, Enum):
        return str(key.value)
    if isinstance(key, (datetime, date, time)):
        return key.isoformat()
    return str(key)


def _coerce_non_str_keys(obj: Any) -> Any:
    if isinstance(obj, Mapping):
        return {_key_to_str(k): _coerce_non_str_keys(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_coerce_non_str_keys(item) for item in obj]
    if isinstance(obj, tuple):
        return [_coerce_non_str_keys(item) for item in obj]
    if isinstance(obj, (set, frozenset)):
        return [_coerce_non_str_keys(item) for item in obj]
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {
            field.name: _coerce_non_str_keys(getattr(obj, field.name))
            for field in dataclasses.fields(obj)
            if not field.name.startswith("_")
        }
    return obj


def _sanitize_non_finite_floats(obj: Any, _seen: set[int] | None = None) -> Any:
    if isinstance(obj, float):
        return None if not math.isfinite(obj) else obj
    if isinstance(obj, (str, bytes, int, bool)) or obj is None:
        return obj
    if isinstance(obj, dict):
        if _seen is None:
            _seen = set()
        oid = id(obj)
        if oid in _seen:
            raise ValueError("Circular reference detected")
        _seen.add(oid)
        try:
            return {k: _sanitize_non_finite_floats(v, _seen) for k, v in obj.items()}
        finally:
            _seen.discard(oid)
    if isinstance(obj, list):
        if _seen is None:
            _seen = set()
        oid = id(obj)
        if oid in _seen:
            raise ValueError("Circular reference detected")
        _seen.add(oid)
        try:
            return [_sanitize_non_finite_floats(item, _seen) for item in obj]
        finally:
            _seen.discard(oid)
    if isinstance(obj, tuple):
        return [_sanitize_non_finite_floats(item, _seen) for item in obj]
    if isinstance(obj, (set, frozenset)):
        return [_sanitize_non_finite_floats(item, _seen) for item in obj]
    if isinstance(obj, Mapping):
        if _seen is None:
            _seen = set()
        oid = id(obj)
        if oid in _seen:
            raise ValueError("Circular reference detected")
        _seen.add(oid)
        try:
            return {k: _sanitize_non_finite_floats(v, _seen) for k, v in obj.items()}
        finally:
            _seen.discard(oid)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        if _seen is None:
            _seen = set()
        oid = id(obj)
        if oid in _seen:
            raise ValueError("Circular reference detected")
        _seen.add(oid)
        try:
            return {
                field.name: _sanitize_non_finite_floats(getattr(obj, field.name), _seen)
                for field in dataclasses.fields(obj)
                if not field.name.startswith("_")
            }
        finally:
            _seen.discard(oid)
    return obj


def _stdlib_dumps_bytes(value: Any, *, sort_keys: bool = False) -> bytes:
    def _dump_strict(target: Any, *, ensure_ascii: bool) -> bytes:
        text = json.dumps(
            target,
            default=_default,
            separators=(",", ":"),
            sort_keys=sort_keys,
            ensure_ascii=ensure_ascii,
            allow_nan=False,
        )
        return text.encode("ascii" if ensure_ascii else "utf-8")

    def _encode(target: Any) -> bytes:
        try:
            return _dump_strict(target, ensure_ascii=False)
        except UnicodeEncodeError:
            # Lone surrogates (\ud800..\udfff) cannot be encoded as raw UTF-8;
            # fall back to stdlib ensure_ascii=True escaping so bytes are valid UTF-8.
            return _dump_strict(target, ensure_ascii=True)
        except ValueError as exc:
            if "Out of range float" not in str(exc):
                raise
            sanitized = _sanitize_non_finite_floats(target)
            try:
                return _dump_strict(sanitized, ensure_ascii=False)
            except UnicodeEncodeError:
                return _dump_strict(sanitized, ensure_ascii=True)

    try:
        return _encode(value)
    except TypeError:
        return _encode(_coerce_non_str_keys(value))


def loads(data: str | bytes | bytearray | memoryview) -> Any:
    """Decode JSON bytes or string using ``orjson`` with stdlib fallback.

    Routes inputs containing an integer literal with 19+ digits directly to
    stdlib ``json.loads`` so integers outside 64-bit range never lose precision,
    and falls back to stdlib ``json.loads`` on ``orjson.JSONDecodeError`` so
    legacy ``NaN``/``Infinity`` tokens and escaped lone surrogates remain readable.
    """
    if isinstance(data, str):
        if len(data) >= 19:
            try:
                raw = data.encode("utf-8")
            except UnicodeEncodeError:
                return json.loads(data)
            if _NINETEEN_ZEROS in raw.translate(_DIGIT_TO_ZERO_TABLE):
                if _LARGE_INT_BYTES_RE.search(raw) is not None:
                    return json.loads(data)
            try:
                return orjson.loads(raw)
            except orjson.JSONDecodeError:
                return json.loads(data)
        try:
            return orjson.loads(data)
        except orjson.JSONDecodeError:
            return json.loads(data)

    if isinstance(data, (bytes, bytearray, memoryview)):
        raw_bytes = data.tobytes() if isinstance(data, memoryview) else data
        if len(raw_bytes) >= 19 and _NINETEEN_ZEROS in raw_bytes.translate(_DIGIT_TO_ZERO_TABLE):
            if _LARGE_INT_BYTES_RE.search(raw_bytes) is not None:
                return json.loads(raw_bytes)
        try:
            return orjson.loads(raw_bytes)
        except orjson.JSONDecodeError:
            return json.loads(raw_bytes)

    try:
        return orjson.loads(data)
    except orjson.JSONDecodeError:
        return json.loads(data)


def dumps_bytes(value: Any, *, sort_keys: bool = False) -> bytes:
    """Encode ``value`` as compact UTF-8 JSON bytes using ``orjson`` with stdlib fallback."""
    option = orjson.OPT_NON_STR_KEYS | (orjson.OPT_SORT_KEYS if sort_keys else 0)
    try:
        return orjson.dumps(value, default=_default, option=option)
    except Exception:
        return _stdlib_dumps_bytes(value, sort_keys=sort_keys)


def dumps_str(value: Any, *, sort_keys: bool = False) -> str:
    """Encode ``value`` as a compact UTF-8 JSON string using ``orjson`` with stdlib fallback."""
    return dumps_bytes(value, sort_keys=sort_keys).decode("utf-8")


_ORIN_ORJSON_RESPONSE_CLS: type | None = None


def _get_orjson_response_class():
    global _ORIN_ORJSON_RESPONSE_CLS
    if _ORIN_ORJSON_RESPONSE_CLS is None:
        from fastapi.responses import JSONResponse

        class OrinORJSONResponse(JSONResponse):
            """FastAPI JSONResponse subclass rendered via ``fast_json``."""

            media_type = "application/json"

            def render(self, content: Any) -> bytes:
                return dumps_bytes(content)

        _ORIN_ORJSON_RESPONSE_CLS = OrinORJSONResponse
    return _ORIN_ORJSON_RESPONSE_CLS


def __getattr__(name: str):
    if name == "OrinORJSONResponse":
        return _get_orjson_response_class()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "OrinORJSONResponse",
    "dumps_bytes",
    "dumps_str",
    "loads",
]
