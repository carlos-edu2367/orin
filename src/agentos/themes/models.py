"""Schema validation, strict JSON parsing, canonical hashing and domain errors for custom themes."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jsonschema import Draft202012Validator

CONTRACT_DIR = Path(__file__).resolve().parent / "contract"
THEME_SCHEMA_PATH = CONTRACT_DIR / "theme.schema.json"
TOKENS_CONTRACT_PATH = CONTRACT_DIR / "tokens.json"

MAX_THEME_JSON_BYTES = 256 * 1024
MAX_THEME_CSS_BYTES = 128 * 1024
MAX_VALIDATION_PROBLEMS = 20
MAX_SHADOW_OUTWARD_REACH = 24
MAX_FONTS_PER_THEME = 4

# Control chars (C0, DEL, C1) and Unicode bidirectional override/isolate characters.
_FORBIDDEN_CHAR_RE = re.compile(
    r"[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")
_ASSET_REF_RE = re.compile(r"^asset:([0-9a-f]{64})\Z")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")


class ThemeError(Exception):
    """Base error for theme operations, structured for HTTP error responses."""

    code: str = "theme_error"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        problems: list[dict[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code
        self.message = message
        self.problems: list[dict[str, str]] = list(problems or [])[:MAX_VALIDATION_PROBLEMS]

    def to_error_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "problems": list(self.problems),
        }


class ThemeValidationError(ThemeError):
    """Raised when a theme JSON, CSS or reference violates the contract."""

    code: str = "theme_invalid"

    def __init__(
        self,
        problems: list[dict[str, str]],
        message: str = "Theme validation failed",
        *,
        code: str | None = None,
    ) -> None:
        capped = [
            {"path": str(p.get("path", "")), "message": str(p.get("message", ""))}
            for p in problems[:MAX_VALIDATION_PROBLEMS]
        ]
        super().__init__(message, code=code or self.code, problems=capped)


class ThemeAssetError(ThemeValidationError):
    """Raised when an image or font asset fails validation or processing."""

    code: str = "theme_asset_invalid"

    def __init__(
        self,
        message: str,
        *,
        path: str = "asset",
        problems: list[dict[str, str]] | None = None,
    ) -> None:
        entries = problems if problems is not None else [{"path": path, "message": message}]
        super().__init__(entries, message=message, code=self.code)


class ThemePackageError(ThemeValidationError):
    """Raised when an imported .orintheme archive fails safety or integrity checks."""

    code: str = "theme_package_invalid"

    def __init__(
        self,
        message: str,
        *,
        path: str = "package",
        problems: list[dict[str, str]] | None = None,
    ) -> None:
        entries = problems if problems is not None else [{"path": path, "message": message}]
        super().__init__(entries, message=message, code=self.code)


class ThemeNotFoundError(ThemeError):
    """Raised when a theme, preset, draft or asset does not exist."""

    code: str = "theme_not_found"


class ThemeConflict(ThemeError):
    """Raised on ETag mismatch, stale draft publish or agent overwriting a user draft."""

    code: str = "theme_conflict"


class ThemeCorrupted(ThemeError):
    """Raised when a stored theme file on disk is unreadable or structurally corrupted."""

    code: str = "theme_corrupted"


class ThemeLimitError(ThemeError):
    """Raised when a per-user or per-theme resource limit is exceeded."""

    code: str = "theme_limit_exceeded"


class ThemeLockTimeoutError(ThemeError):
    """Raised when a cross-process file lock could not be acquired in time."""

    code: str = "theme_locked"


@dataclass(frozen=True, slots=True)
class ThemeAssetRefs:
    """Distinct SHA-256 asset digests referenced by a theme document, split by kind."""

    images: frozenset[str]
    fonts: frozenset[str]

    @property
    def all(self) -> frozenset[str]:
        return self.images | self.fonts


@lru_cache(maxsize=1)
def _cached_theme_schema() -> dict[str, Any]:
    return json.loads(THEME_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _cached_tokens_contract() -> dict[str, Any]:
    return json.loads(TOKENS_CONTRACT_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _schema_validator() -> Draft202012Validator:
    from jsonschema import Draft202012Validator

    schema = _cached_theme_schema()
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def load_theme_schema() -> dict[str, Any]:
    """Load the single-source-of-truth JSON Schema (Draft 2020-12) for theme.json."""
    return copy.deepcopy(_cached_theme_schema())


def load_tokens_contract() -> dict[str, Any]:
    """Load the single-source-of-truth color/rgb tokens contract."""
    return copy.deepcopy(_cached_tokens_contract())


def _reject_non_finite_constant(token: str) -> Any:
    raise ValueError(f"Non-finite numeric constant is not allowed: {token}")


def _reject_duplicate_object_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        result[key] = value
    return result


def parse_theme_json(raw: bytes | bytearray | str) -> dict[str, Any]:
    """Strictly parse theme JSON bytes/text rejecting >256 KB, non-finite numbers and duplicate keys."""
    if isinstance(raw, (bytes, bytearray)):
        if len(raw) > MAX_THEME_JSON_BYTES:
            raise ThemeValidationError(
                [{"path": "", "message": f"theme.json exceeds {MAX_THEME_JSON_BYTES} bytes limit"}]
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ThemeValidationError(
                [{"path": "", "message": f"theme.json must be valid UTF-8: {exc}"}]
            ) from exc
    elif isinstance(raw, str):
        encoded = raw.encode("utf-8", errors="surrogatepass")
        if len(encoded) > MAX_THEME_JSON_BYTES:
            raise ThemeValidationError(
                [{"path": "", "message": f"theme.json exceeds {MAX_THEME_JSON_BYTES} bytes limit"}]
            )
        try:
            encoded.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ThemeValidationError(
                [{"path": "", "message": f"theme.json must be valid UTF-8: {exc}"}]
            ) from exc
        text = raw
    else:
        raise ThemeValidationError([{"path": "", "message": "theme.json must be bytes or string"}])

    try:
        parsed = json.loads(
            text,
            parse_constant=_reject_non_finite_constant,
            object_pairs_hook=_reject_duplicate_object_keys,
        )
    except ValueError as exc:
        raise ThemeValidationError([{"path": "", "message": f"Invalid JSON: {exc}"}]) from exc

    if not isinstance(parsed, dict):
        raise ThemeValidationError([{"path": "", "message": "theme.json root must be an object"}])
    return parsed


def _format_path(parts: list[str | int]) -> str:
    out: list[str] = []
    for part in parts:
        if isinstance(part, int):
            if out:
                out[-1] = f"{out[-1]}[{part}]"
            else:
                out.append(f"[{part}]")
        else:
            out.append(str(part))
    return ".".join(out)


def _walk_primitives(
    node: Any,
    path: list[str | int],
    problems: list[dict[str, str]],
) -> None:
    if len(problems) >= MAX_VALIDATION_PROBLEMS:
        return
    if isinstance(node, Mapping):
        for k, v in node.items():
            if len(problems) >= MAX_VALIDATION_PROBLEMS:
                return
            if not isinstance(k, str):
                problems.append({"path": _format_path(path), "message": "Object keys must be strings"})
                continue
            child_path = [*path, k]
            if _SURROGATE_RE.search(k):
                problems.append(
                    {
                        "path": _format_path(child_path),
                        "message": "Key contains unpaired Unicode surrogate",
                    }
                )
            elif _FORBIDDEN_CHAR_RE.search(k):
                problems.append(
                    {
                        "path": _format_path(child_path),
                        "message": "Key contains forbidden control, newline or bidi character",
                    }
                )
            _walk_primitives(v, child_path, problems)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            if len(problems) >= MAX_VALIDATION_PROBLEMS:
                return
            _walk_primitives(item, [*path, idx], problems)
    elif isinstance(node, str):
        if _SURROGATE_RE.search(node):
            problems.append(
                {
                    "path": _format_path(path),
                    "message": "String contains unpaired Unicode surrogate",
                }
            )
        elif _FORBIDDEN_CHAR_RE.search(node):
            problems.append(
                {
                    "path": _format_path(path),
                    "message": "String contains forbidden control, newline or bidi character",
                }
            )
    elif isinstance(node, float):
        if not math.isfinite(node):
            problems.append(
                {
                    "path": _format_path(path),
                    "message": "Number must be finite (NaN and Infinity are not allowed)",
                }
            )


def _check_shadows(shadows: Any, path_prefix: str, problems: list[dict[str, str]]) -> None:
    if not isinstance(shadows, list):
        return
    for idx, shadow in enumerate(shadows):
        if len(problems) >= MAX_VALIDATION_PROBLEMS:
            return
        if not isinstance(shadow, Mapping):
            continue
        if shadow.get("inset") is True:
            continue
        x = shadow.get("x", 0)
        y = shadow.get("y", 0)
        blur = shadow.get("blur", 0)
        spread = shadow.get("spread", 0)
        if not all(
            isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)
            for v in (x, y, blur, spread)
        ):
            continue
        reach = max(abs(x), abs(y)) + blur + spread
        if reach > MAX_SHADOW_OUTWARD_REACH:
            problems.append(
                {
                    "path": f"{path_prefix}[{idx}]",
                    "message": (
                        f"Shadow outward reach ({reach:g}px) exceeds maximum of "
                        f"{MAX_SHADOW_OUTWARD_REACH}px"
                    ),
                }
            )


def _check_fill(fill: Any, path_prefix: str, problems: list[dict[str, str]]) -> None:
    if not isinstance(fill, Mapping):
        return
    if fill.get("type") != "gradient":
        return
    stops = fill.get("stops")
    if not isinstance(stops, list):
        return
    prev_at: float | None = None
    for idx, stop in enumerate(stops):
        if len(problems) >= MAX_VALIDATION_PROBLEMS:
            return
        if not isinstance(stop, Mapping):
            continue
        at = stop.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool) or not math.isfinite(at):
            continue
        if prev_at is not None and at < prev_at:
            problems.append(
                {
                    "path": f"{path_prefix}.stops[{idx}].at",
                    "message": f"Gradient stop position ({at:g}) must be >= previous stop ({prev_at:g})",
                }
            )
        prev_at = float(at)


def _check_extra_semantics(theme: Mapping[str, Any], problems: list[dict[str, str]]) -> None:
    # 1. Parts: shadows and gradient stops (base + states)
    parts = theme.get("parts")
    if isinstance(parts, Mapping):
        for part_name, part_val in parts.items():
            if len(problems) >= MAX_VALIDATION_PROBLEMS:
                return
            if not isinstance(part_val, Mapping):
                continue
            part_path = f"parts.{part_name}"
            if "shadow" in part_val:
                _check_shadows(part_val["shadow"], f"{part_path}.shadow", problems)
            if "background" in part_val:
                _check_fill(part_val["background"], f"{part_path}.background", problems)
            states = part_val.get("states")
            if isinstance(states, Mapping):
                for state_name, state_val in states.items():
                    if len(problems) >= MAX_VALIDATION_PROBLEMS:
                        return
                    if not isinstance(state_val, Mapping):
                        continue
                    state_path = f"{part_path}.states.{state_name}"
                    if "shadow" in state_val:
                        _check_shadows(state_val["shadow"], f"{state_path}.shadow", problems)
                    if "background" in state_val:
                        _check_fill(state_val["background"], f"{state_path}.background", problems)

    # 2. Typography faces: weight[0] <= weight[1]
    typography = theme.get("typography")
    if isinstance(typography, Mapping):
        for slot in ("ui", "code"):
            font_cfg = typography.get(slot)
            if not isinstance(font_cfg, Mapping):
                continue
            faces = font_cfg.get("faces")
            if not isinstance(faces, list):
                continue
            for idx, face in enumerate(faces):
                if len(problems) >= MAX_VALIDATION_PROBLEMS:
                    return
                if not isinstance(face, Mapping):
                    continue
                weight = face.get("weight")
                if (
                    isinstance(weight, list)
                    and len(weight) == 2
                    and all(isinstance(w, int) and not isinstance(w, bool) for w in weight)
                    and weight[0] > weight[1]
                ):
                    problems.append(
                        {
                            "path": f"typography.{slot}.faces[{idx}].weight",
                            "message": f"Font weight min ({weight[0]}) must be <= max ({weight[1]})",
                        }
                    )

    # 3. Sticker motion: a ready-made preset or free keyframes, in order
    images = theme.get("images")
    for slot in ("sticker-top-right", "sticker-bottom-right"):
        sticker = images.get(slot) if isinstance(images, Mapping) else None
        motion = sticker.get("motion") if isinstance(sticker, Mapping) else None
        if not isinstance(motion, Mapping) or len(problems) >= MAX_VALIDATION_PROBLEMS:
            continue
        motion_path = f"images.{slot}.motion"
        if ("preset" in motion) == ("steps" in motion):
            problems.append({"path": motion_path, "message": "Motion needs either 'preset' or 'steps', not both"})
        steps = motion.get("steps")
        moments = [step.get("at") for step in steps if isinstance(step, Mapping)] if isinstance(steps, list) else []
        if all(isinstance(at, (int, float)) for at in moments) and any(b <= a for a, b in zip(moments, moments[1:], strict=False)):
            problems.append({"path": f"{motion_path}.steps", "message": "Motion steps must have increasing 'at' values"})

    # 4. Asset reference consistency: font limit & disjoint font/image hashes
    refs = collect_asset_refs(theme)
    if len(refs.fonts) > MAX_FONTS_PER_THEME and len(problems) < MAX_VALIDATION_PROBLEMS:
        problems.append(
            {
                "path": "typography",
                "message": f"Theme references {len(refs.fonts)} distinct fonts; maximum is {MAX_FONTS_PER_THEME}",
            }
        )
    overlap = sorted(refs.fonts & refs.images)
    for digest in overlap:
        if len(problems) >= MAX_VALIDATION_PROBLEMS:
            break
        problems.append(
            {
                "path": "typography",
                "message": f"Asset {digest} cannot be referenced as both font and image",
            }
        )


def _iter_asset_ref_entries(theme: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """Return list of (path, expected_kind, sha256) for every valid asset:<sha256> reference."""
    entries: list[tuple[str, str, str]] = []

    def _extract(value: Any) -> str | None:
        if not isinstance(value, str):
            return None
        match = _ASSET_REF_RE.fullmatch(value)
        return match.group(1) if match else None

    typography = theme.get("typography")
    if isinstance(typography, Mapping):
        for slot in ("ui", "code"):
            font_cfg = typography.get(slot)
            if not isinstance(font_cfg, Mapping):
                continue
            faces = font_cfg.get("faces")
            if not isinstance(faces, list):
                continue
            for idx, face in enumerate(faces):
                if not isinstance(face, Mapping):
                    continue
                digest = _extract(face.get("asset"))
                if digest is not None:
                    entries.append((f"typography.{slot}.faces[{idx}].asset", "font", digest))

    parts = theme.get("parts")
    if isinstance(parts, Mapping):
        for part_name, part_val in parts.items():
            if not isinstance(part_val, Mapping):
                continue
            bg = part_val.get("background")
            if isinstance(bg, Mapping) and bg.get("type") == "texture":
                digest = _extract(bg.get("image"))
                if digest is not None:
                    entries.append((f"parts.{part_name}.background.image", "image", digest))
            frame = part_val.get("frame")
            if isinstance(frame, Mapping):
                digest = _extract(frame.get("image"))
                if digest is not None:
                    entries.append((f"parts.{part_name}.frame.image", "image", digest))
            states = part_val.get("states")
            if isinstance(states, Mapping):
                for state_name, state_val in states.items():
                    if not isinstance(state_val, Mapping):
                        continue
                    s_bg = state_val.get("background")
                    if isinstance(s_bg, Mapping) and s_bg.get("type") == "texture":
                        digest = _extract(s_bg.get("image"))
                        if digest is not None:
                            entries.append(
                                (f"parts.{part_name}.states.{state_name}.background.image", "image", digest)
                            )

    images = theme.get("images")
    if isinstance(images, Mapping):
        for slot_name, slot_val in images.items():
            if not isinstance(slot_val, Mapping):
                continue
            digest = _extract(slot_val.get("image"))
            if digest is not None:
                entries.append((f"images.{slot_name}.image", "image", digest))

    return entries


def collect_asset_refs(theme: Mapping[str, Any]) -> ThemeAssetRefs:
    """Collect all asset SHA-256 hashes referenced by a theme, grouped into images and fonts."""
    images: set[str] = set()
    fonts: set[str] = set()
    for _path, kind, digest in _iter_asset_ref_entries(theme):
        if kind == "font":
            fonts.add(digest)
        else:
            images.add(digest)
    return ThemeAssetRefs(images=frozenset(images), fonts=frozenset(fonts))


def validate_asset_kinds(
    theme: Mapping[str, Any],
    asset_kinds: Mapping[str, str],
) -> None:
    """Verify that every cited asset exists, that faces[].asset are fonts and all others are images."""
    problems: list[dict[str, str]] = []
    for path, expected_kind, digest in _iter_asset_ref_entries(theme):
        if len(problems) >= MAX_VALIDATION_PROBLEMS:
            break
        actual_kind = asset_kinds.get(digest)
        if actual_kind is None:
            problems.append({"path": path, "message": f"Referenced asset {digest} was not found"})
            continue
        if actual_kind != expected_kind:
            problems.append(
                {
                    "path": path,
                    "message": f"Asset {digest} is a {actual_kind}, expected {expected_kind}",
                }
            )
    if problems:
        raise ThemeValidationError(problems, message="Theme asset references are invalid")


def rewrite_asset_refs(theme: Mapping[str, Any], mapping: Mapping[str, str]) -> dict[str, Any]:
    """Return a deep copy of theme with every asset:<old> reference remapped to asset:<new>."""
    cloned = copy.deepcopy(dict(theme))
    if not mapping:
        return cloned

    def _remap(value: Any) -> Any:
        if isinstance(value, str):
            match = _ASSET_REF_RE.fullmatch(value)
            if match:
                new_digest = mapping.get(match.group(1))
                if new_digest is not None:
                    return f"asset:{new_digest}"
            return value
        if isinstance(value, list):
            return [_remap(item) for item in value]
        if isinstance(value, dict):
            return {k: _remap(v) for k, v in value.items()}
        return value

    return _remap(cloned)


def validate_theme(data: Mapping[str, Any] | bytes | bytearray | str) -> dict[str, Any]:
    """Validate a theme document against Draft 2020-12 schema and all extra safety invariants."""
    if isinstance(data, (bytes, bytearray, str)):
        theme_obj: Mapping[str, Any] = parse_theme_json(data)
    elif isinstance(data, Mapping):
        theme_obj = data
    else:
        raise ThemeValidationError([{"path": "", "message": "Theme must be a JSON object"}])

    problems: list[dict[str, str]] = []

    # Check primitives (forbidden control/newline/bidi chars and non-finite floats) first
    _walk_primitives(theme_obj, [], problems)
    if problems:
        raise ThemeValidationError(problems)

    # Check serialized byte size limit (256 KB)
    try:
        serialized = json.dumps(
            theme_obj,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError) as exc:
        raise ThemeValidationError([{"path": "", "message": "Theme is not valid UTF-8 JSON"}]) from exc

    if len(serialized) > MAX_THEME_JSON_BYTES:
        raise ThemeValidationError(
            [{"path": "", "message": f"theme.json exceeds {MAX_THEME_JSON_BYTES} bytes limit"}]
        )

    # Draft 2020-12 schema validation
    validator = _schema_validator()
    schema_errors = sorted(
        validator.iter_errors(dict(theme_obj)),
        key=lambda err: (tuple(str(p) for p in err.absolute_path), err.message),
    )
    for err in schema_errors:
        if len(problems) >= MAX_VALIDATION_PROBLEMS:
            break
        problems.append(
            {
                "path": _format_path(list(err.absolute_path)),
                "message": err.message,
            }
        )

    # Extra semantic checks not expressible in JSON Schema
    if len(problems) < MAX_VALIDATION_PROBLEMS:
        _check_extra_semantics(theme_obj, problems)

    if problems:
        raise ThemeValidationError(problems)

    return copy.deepcopy(dict(theme_obj))


def validate_css_text(css: str | bytes | None) -> str:
    """Validate free-form CSS text (UTF-8, <= 128 KB, no NUL bytes) without serving it."""
    if css is None:
        return ""
    if isinstance(css, (bytes, bytearray)):
        if len(css) > MAX_THEME_CSS_BYTES:
            raise ThemeValidationError(
                [{"path": "css", "message": f"theme.css exceeds {MAX_THEME_CSS_BYTES} bytes limit"}]
            )
        try:
            text = css.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ThemeValidationError(
                [{"path": "css", "message": f"theme.css must be valid UTF-8: {exc}"}]
            ) from exc
    elif isinstance(css, str):
        try:
            encoded = css.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ThemeValidationError(
                [{"path": "css", "message": f"theme.css must be valid UTF-8: {exc}"}]
            ) from exc
        if len(encoded) > MAX_THEME_CSS_BYTES:
            raise ThemeValidationError(
                [{"path": "css", "message": f"theme.css exceeds {MAX_THEME_CSS_BYTES} bytes limit"}]
            )
        text = css
    else:
        raise ThemeValidationError([{"path": "css", "message": "theme.css must be a string"}])

    if "\x00" in text:
        raise ThemeValidationError([{"path": "css", "message": "theme.css must not contain NUL bytes"}])
    return text


def canonical_theme_json(theme: Mapping[str, Any]) -> bytes:
    """Deterministic UTF-8 JSON bytes for canonical hashing and serialization."""
    return json.dumps(
        theme,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def compute_css_sha256(css: str) -> str | None:
    """Return SHA-256 hex digest of free CSS text, or None if empty."""
    if not css:
        return None
    return hashlib.sha256(css.encode("utf-8")).hexdigest()


def compute_etag(theme: Mapping[str, Any], css: str = "") -> str:
    """Return deterministic SHA-256 ETag of canonical theme.json + free CSS text."""
    canonical = canonical_theme_json(theme)
    css_bytes = css.encode("utf-8")
    hasher = hashlib.sha256()
    hasher.update(f"orin-theme-v1:{len(canonical)}:".encode("ascii"))
    hasher.update(canonical)
    hasher.update(b":")
    hasher.update(css_bytes)
    return hasher.hexdigest()


def normalize_etag(value: str) -> str:
    """Strip optional HTTP weak prefix and surrounding quotes from an ETag / If-Match value."""
    text = value.strip()
    if text.startswith("W/"):
        text = text[2:].strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].strip()
    return text


def extract_css_asset_hashes(css: str) -> frozenset[str]:
    """Extract all asset:<64-hex> references mentioned in CSS text (used by GC and export)."""
    if not css:
        return frozenset()
    return frozenset(re.findall(r"asset:([0-9a-f]{64})", css))


__all__ = [
    "CONTRACT_DIR",
    "MAX_FONTS_PER_THEME",
    "MAX_SHADOW_OUTWARD_REACH",
    "MAX_THEME_CSS_BYTES",
    "MAX_THEME_JSON_BYTES",
    "MAX_VALIDATION_PROBLEMS",
    "THEME_SCHEMA_PATH",
    "TOKENS_CONTRACT_PATH",
    "ThemeAssetError",
    "ThemeAssetRefs",
    "ThemeConflict",
    "ThemeCorrupted",
    "ThemeError",
    "ThemeLimitError",
    "ThemeLockTimeoutError",
    "ThemeNotFoundError",
    "ThemePackageError",
    "ThemeValidationError",
    "canonical_theme_json",
    "collect_asset_refs",
    "compute_css_sha256",
    "compute_etag",
    "extract_css_asset_hashes",
    "load_theme_schema",
    "load_tokens_contract",
    "normalize_etag",
    "parse_theme_json",
    "rewrite_asset_refs",
    "validate_asset_kinds",
    "validate_css_text",
    "validate_theme",
]
