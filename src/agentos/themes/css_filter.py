"""Strict allowlist CSS parser, translator, and generator for custom themes.

Security boundary (Spec Sections 9, 10, 12.2, 12.3):
- The SPA has no CSP and permission prompts live INSIDE styleable parts.
- Therefore this module parses incoming CSS with ``tinycss2`` (lazy-imported),
  keeps ONLY allowlisted selectors/properties/values within strict numeric
  bounds, and serializes a brand-new CSS stylesheet from validated AST values.
- Raw input CSS is never served as an active stylesheet.
- When in doubt, reject and record the removed item with line, snippet & reason.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .models import MAX_SHADOW_OUTWARD_REACH, MAX_THEME_CSS_BYTES, compute_css_sha256

# Bump when filter semantics change so HTTP ETags invalidate stale cached CSS.
CSS_FILTER_VERSION = "2"

# Measured maximum specificity across app CSS rules targeting parts (comfortUi.css:100, themeLayout.css).
# Guarded by unit test tests/unit/themes/test_css_filter.py::test_specificity_beats_measured_app_maximum_from_real_frontend_css.
APP_MAX_PART_SPECIFICITY: tuple[int, int, int] = (0, 6, 1)
CUSTOM_THEME_ATTR_REPEATS = 7  # html[data-custom-theme]*7 => (0, 7, 1) > (0, 6, 1)
FIXED_GUARD_ATTR_REPEATS = 25  # (0, 25, 1) > max possible user rule (0, 23, 2)
FIXED_GUARD_MARKER = "/* orin-fixed-guards */"

MAX_CSS_RULES = 500
MAX_OUTPUT_CSS_BYTES = 1_048_576  # 1 MB cap on generated CSS output
MAX_TOKEN_NESTING_DEPTH = 16
MAX_SELECTORS_PER_RULE = 24
MAX_SELECTOR_CHAIN = 4
MAX_DECLARATIONS_PER_RULE = 64
MAX_KEYFRAMES = 32
MAX_KEYFRAME_STOPS = 20
MAX_BG_LAYERS = 4
MAX_SHADOWS = 3
MAX_TEXT_SHADOW_REACH = 8.0
MAX_BORDER_WIDTH_PX = 8.0
MAX_BORDER_RADIUS_PX = 64.0
MAX_PADDING_PX = 24.0
MAX_LETTER_SPACING_MIN_EM = -0.02
MAX_LETTER_SPACING_MAX_EM = 0.1
MAX_TRANSITION_SECONDS = 1.0
MIN_ANIMATION_SECONDS = 1.0
MAX_ANIMATION_SECONDS = 60.0
MAX_TRANSITION_ITEMS = 8
MAX_ANIMATION_ITEMS = 4
MAX_GRADIENT_ARGS = 16
MAX_COLOR_MIX_DEPTH = 3
MAX_REMOVED_ITEMS = 200
MAX_SNIPPET_LEN = 120
EM_TO_PX_ESTIMATE = 16.0

_CONTRACT_DIR = Path(__file__).resolve().parent / "contract"
_PARTS_CONTRACT_PATH = _CONTRACT_DIR / "parts.json"

_THEME_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,72}\Z")
_ASSET_REF_RE = re.compile(r"^asset:([0-9a-f]{64})\Z")
_IMAGE_ASSET_NAME_RE = re.compile(r"^[0-9a-f]{64}\.(?:webp|png)\Z")
_HEX_COLOR_RE = re.compile(r"^(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})\Z")
_KEYFRAME_NAME_RE = re.compile(r"^[a-zA-Z_-][a-zA-Z0-9_-]{0,63}\Z")
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

ALLOWED_PSEUDO_CLASSES = frozenset({"hover", "active", "focus-visible", "disabled"})
ALLOWED_PSEUDO_ELEMENTS = frozenset({"before", "after"})
_ALLOWED_KEYFRAME_PERCENTAGES = (0.0, 25.0, 50.0, 75.0, 100.0)
_BOX_INFLATING_PROPERTIES = frozenset(
    {
        "padding",
        "padding-top",
        "padding-right",
        "padding-bottom",
        "padding-left",
        "border",
        "border-top",
        "border-right",
        "border-bottom",
        "border-left",
        "border-width",
        "border-top-width",
        "border-right-width",
        "border-bottom-width",
        "border-left-width",
        "border-image",
        "border-image-source",
        "border-image-slice",
        "border-image-width",
        "border-image-outset",
        "border-image-repeat",
    }
)

CSS_WIDE_KEYWORDS = frozenset({"inherit", "initial", "unset", "revert", "revert-layer"})

_RESERVED_KEYFRAME_NAMES = frozenset(
    {
        *CSS_WIDE_KEYWORDS,
        "none",
        "auto",
        "normal",
        "reverse",
        "alternate",
        "alternate-reverse",
        "forwards",
        "backwards",
        "both",
        "running",
        "paused",
        "infinite",
        "linear",
        "ease",
        "ease-in",
        "ease-out",
        "ease-in-out",
        "step-start",
        "step-end",
        "from",
        "to",
    }
)

_BORDER_STYLES = frozenset(
    {"none", "solid", "dashed", "dotted", "double", "groove", "ridge", "inset", "outset"}
)
_BG_REPEAT_KEYWORDS = frozenset({"repeat", "repeat-x", "repeat-y", "no-repeat", "space", "round"})
_BG_POS_X_KEYWORDS = frozenset({"left", "center", "right"})
_BG_POS_Y_KEYWORDS = frozenset({"top", "center", "bottom"})
_BG_POS_KEYWORDS = _BG_POS_X_KEYWORDS | _BG_POS_Y_KEYWORDS
_BG_SIZE_KEYWORDS = frozenset({"auto", "cover", "contain"})
_BORDER_IMAGE_REPEAT_KEYWORDS = frozenset({"stretch", "repeat", "round", "space"})
_TIMING_KEYWORDS = frozenset({"linear", "ease", "ease-in", "ease-out", "ease-in-out"})
_ANIMATION_DIRECTIONS = frozenset({"normal", "reverse", "alternate", "alternate-reverse"})
_ANIMATION_FILL_MODES = frozenset({"none", "forwards", "backwards", "both"})
_TEXT_TRANSFORMS = frozenset({"none", "uppercase", "lowercase", "capitalize"})
_FONT_STYLES = frozenset({"normal", "italic"})

_GRADIENT_FUNCTIONS = frozenset(
    {
        "linear-gradient",
        "radial-gradient",
        "conic-gradient",
        "repeating-linear-gradient",
        "repeating-radial-gradient",
        "repeating-conic-gradient",
    }
)
_COLOR_SPACE_KEYWORDS = frozenset(
    {
        "srgb",
        "srgb-linear",
        "display-p3",
        "a98-rgb",
        "prophoto-rgb",
        "rec2020",
        "lab",
        "oklab",
        "xyz",
        "xyz-d50",
        "xyz-d65",
        "hsl",
        "hwb",
        "lch",
        "oklch",
    }
)
_HUE_INTERP_KEYWORDS = frozenset({"shorter", "longer", "increasing", "decreasing", "hue"})

_NAMED_COLORS = frozenset(
    {
        "transparent",
        "currentcolor",
        "aliceblue",
        "antiquewhite",
        "aqua",
        "aquamarine",
        "azure",
        "beige",
        "bisque",
        "black",
        "blanchedalmond",
        "blue",
        "blueviolet",
        "brown",
        "burlywood",
        "cadetblue",
        "chartreuse",
        "chocolate",
        "coral",
        "cornflowerblue",
        "cornsilk",
        "crimson",
        "cyan",
        "darkblue",
        "darkcyan",
        "darkgoldenrod",
        "darkgray",
        "darkgreen",
        "darkgrey",
        "darkkhaki",
        "darkmagenta",
        "darkolivegreen",
        "darkorange",
        "darkorchid",
        "darkred",
        "darksalmon",
        "darkseagreen",
        "darkslateblue",
        "darkslategray",
        "darkslategrey",
        "darkturquoise",
        "darkviolet",
        "deeppink",
        "deepskyblue",
        "dimgray",
        "dimgrey",
        "dodgerblue",
        "firebrick",
        "floralwhite",
        "forestgreen",
        "fuchsia",
        "gainsboro",
        "ghostwhite",
        "gold",
        "goldenrod",
        "gray",
        "green",
        "greenyellow",
        "grey",
        "honeydew",
        "hotpink",
        "indianred",
        "indigo",
        "ivory",
        "khaki",
        "lavender",
        "lavenderblush",
        "lawngreen",
        "lemonchiffon",
        "lightblue",
        "lightcoral",
        "lightcyan",
        "lightgoldenrodyellow",
        "lightgray",
        "lightgreen",
        "lightgrey",
        "lightpink",
        "lightsalmon",
        "lightseagreen",
        "lightskyblue",
        "lightslategray",
        "lightslategrey",
        "lightsteelblue",
        "lightyellow",
        "lime",
        "limegreen",
        "linen",
        "magenta",
        "maroon",
        "mediumaquamarine",
        "mediumblue",
        "mediumorchid",
        "mediumpurple",
        "mediumseagreen",
        "mediumslateblue",
        "mediumspringgreen",
        "mediumturquoise",
        "mediumvioletred",
        "midnightblue",
        "mintcream",
        "mistyrose",
        "moccasin",
        "navajowhite",
        "navy",
        "oldlace",
        "olive",
        "olivedrab",
        "orange",
        "orangered",
        "orchid",
        "palegoldenrod",
        "palegreen",
        "paleturquoise",
        "palevioletred",
        "papayawhip",
        "peachpuff",
        "peru",
        "pink",
        "plum",
        "powderblue",
        "purple",
        "rebeccapurple",
        "red",
        "rosybrown",
        "royalblue",
        "saddlebrown",
        "salmon",
        "sandybrown",
        "seagreen",
        "seashell",
        "sienna",
        "silver",
        "skyblue",
        "slateblue",
        "slategray",
        "slategrey",
        "snow",
        "springgreen",
        "steelblue",
        "tan",
        "teal",
        "thistle",
        "tomato",
        "turquoise",
        "violet",
        "wheat",
        "white",
        "whitesmoke",
        "yellow",
        "yellowgreen",
    }
)

ALLOWED_KEYFRAME_PROPERTIES = frozenset(
    {
        "color",
        "background-color",
        "background-image",
        "border-color",
        "border-top-color",
        "border-right-color",
        "border-bottom-color",
        "border-left-color",
        "box-shadow",
        "text-shadow",
    }
)

ALLOWED_TRANSITION_PROPERTIES = frozenset(
    {
        "color",
        "background",
        "background-color",
        "background-position",
        "background-position-x",
        "background-position-y",
        "background-size",
        "border",
        "border-top",
        "border-right",
        "border-bottom",
        "border-left",
        "border-color",
        "border-top-color",
        "border-right-color",
        "border-bottom-color",
        "border-left-color",
        "border-width",
        "border-top-width",
        "border-right-width",
        "border-bottom-width",
        "border-left-width",
        "border-radius",
        "border-top-left-radius",
        "border-top-right-radius",
        "border-bottom-right-radius",
        "border-bottom-left-radius",
        "box-shadow",
        "padding",
        "padding-top",
        "padding-right",
        "padding-bottom",
        "padding-left",
        "font-weight",
        "text-shadow",
        "letter-spacing",
    }
)

ALLOWED_PROPERTIES = frozenset(
    {
        # Color & background
        "color",
        "background",
        "background-color",
        "background-image",
        "background-position",
        "background-position-x",
        "background-position-y",
        "background-size",
        "background-repeat",
        # Border & border-image
        "border",
        "border-top",
        "border-right",
        "border-bottom",
        "border-left",
        "border-color",
        "border-top-color",
        "border-right-color",
        "border-bottom-color",
        "border-left-color",
        "border-style",
        "border-top-style",
        "border-right-style",
        "border-bottom-style",
        "border-left-style",
        "border-width",
        "border-top-width",
        "border-right-width",
        "border-bottom-width",
        "border-left-width",
        "border-radius",
        "border-top-left-radius",
        "border-top-right-radius",
        "border-bottom-right-radius",
        "border-bottom-left-radius",
        "border-image",
        "border-image-source",
        "border-image-slice",
        "border-image-width",
        "border-image-outset",
        "border-image-repeat",
        # Shadow
        "box-shadow",
        # Spacing
        "padding",
        "padding-top",
        "padding-right",
        "padding-bottom",
        "padding-left",
        # Text
        "font-weight",
        "font-style",
        "text-transform",
        "text-shadow",
        "letter-spacing",
        # Pseudo-element content (empty string only, ::before / ::after only)
        "content",
        # Motion
        "transition",
        "transition-property",
        "transition-duration",
        "transition-timing-function",
        "transition-delay",
        "animation",
        "animation-name",
        "animation-duration",
        "animation-timing-function",
        "animation-delay",
        "animation-iteration-count",
        "animation-direction",
        "animation-fill-mode",
    }
)


@dataclass(frozen=True, slots=True)
class CssRemovedItem:
    """Single rule, selector, or declaration dropped by the allowlist filter."""

    line: int
    snippet: str
    reason: str
    code: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "line": self.line,
            "snippet": self.snippet,
            "reason": self.reason,
            "code": self.code,
        }


@dataclass(frozen=True, slots=True)
class CssFilterTotals:
    """Aggregate counts describing what entered and survived the filter."""

    rules_in: int
    rules_out: int
    declarations_in: int
    declarations_out: int
    removed: int
    keyframes_in: int
    keyframes_out: int

    def to_dict(self) -> dict[str, int]:
        return {
            "rules_in": self.rules_in,
            "rules_out": self.rules_out,
            "declarations_in": self.declarations_in,
            "declarations_out": self.declarations_out,
            "removed": self.removed,
            "keyframes_in": self.keyframes_in,
            "keyframes_out": self.keyframes_out,
        }


@dataclass(frozen=True, slots=True)
class CssFilterResult:
    """Complete result of filtering a theme's free-form CSS."""

    ok: bool
    css: str
    css_sha256: str | None
    affected_parts: tuple[str, ...]
    removed: tuple[CssRemovedItem, ...]
    referenced_assets: tuple[str, ...]
    totals: CssFilterTotals
    problems: tuple[dict[str, str], ...]
    warnings: tuple[str, ...]

    def to_check_dict(self) -> dict[str, Any]:
        """Serialize to the JSON contract for ``POST /v1/themes/{id}/css/check``."""
        return {
            "ok": self.ok,
            "css_sha256": self.css_sha256,
            "filtered_css": self.css,
            "affected_parts": list(self.affected_parts),
            "removed": [item.to_dict() for item in self.removed],
            "referenced_assets": list(self.referenced_assets),
            "totals": self.totals.to_dict(),
            "warnings": list(self.warnings),
            "problems": [dict(p) for p in self.problems],
        }


@dataclass(frozen=True, slots=True)
class _PartSpec:
    name: str
    selectors: tuple[str, ...]
    preserved_all: tuple[str, ...]
    preserved_without_disabled: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _SelectorSegment:
    part_name: str
    pseudo_classes: tuple[str, ...]
    pseudo_element: str | None


@dataclass(frozen=True, slots=True)
class _ParsedSelector:
    segments: tuple[_SelectorSegment, ...]

    @property
    def has_pseudo_element(self) -> bool:
        return bool(self.segments) and self.segments[-1].pseudo_element is not None

    @property
    def target_part(self) -> str:
        return self.segments[-1].part_name if self.segments else ""

    @property
    def parts(self) -> tuple[str, ...]:
        return tuple(seg.part_name for seg in self.segments)


def _tinycss2() -> Any:
    import tinycss2

    return tinycss2


@lru_cache(maxsize=1)
def _load_parts_index() -> dict[str, _PartSpec]:
    raw = json.loads(_PARTS_CONTRACT_PATH.read_text(encoding="utf-8"))
    parts_obj = raw.get("parts") or {}
    index: dict[str, _PartSpec] = {}
    for part_name, pdef in parts_obj.items():
        selectors: list[str] = []
        seen: set[str] = set()
        for sel in pdef.get("selectors") or []:
            if isinstance(sel, str) and sel not in seen:
                seen.add(sel)
                selectors.append(sel)
        for vdef in (pdef.get("variants") or {}).values():
            if not isinstance(vdef, Mapping):
                continue
            for sel in vdef.get("selectors") or []:
                if isinstance(sel, str) and sel not in seen:
                    seen.add(sel)
                    selectors.append(sel)
        preserved_all: list[str] = []
        seen_pres: set[str] = set()
        for pres in pdef.get("preserved") or []:
            if isinstance(pres, str) and pres not in seen_pres:
                seen_pres.add(pres)
                preserved_all.append(pres)
        preserved_no_disabled = tuple(p for p in preserved_all if p != ":disabled")
        index[part_name] = _PartSpec(
            name=part_name,
            selectors=tuple(selectors),
            preserved_all=tuple(preserved_all),
            preserved_without_disabled=preserved_no_disabled,
        )
    return index


def _sanitize_snippet(text: str) -> str:
    cleaned = _CTRL_CHARS_RE.sub("", text or "")
    cleaned = " ".join(cleaned.splitlines()).strip()
    if len(cleaned) > MAX_SNIPPET_LEN:
        return cleaned[: MAX_SNIPPET_LEN - 3].rstrip() + "..."
    return cleaned


def _exceeds_token_nesting_depth(tokens: list[Any], max_depth: int = MAX_TOKEN_NESTING_DEPTH) -> bool:
    """Iteratively check whether any nested function/block exceeds ``max_depth`` without recursion."""
    stack: list[tuple[list[Any], int]] = [(tokens, 0)]
    while stack:
        current, depth = stack.pop()
        for tok in current:
            ntype = getattr(tok, "type", "")
            if ntype == "function":
                next_depth = depth + 1
                if next_depth > max_depth:
                    return True
                stack.append((tok.arguments, next_depth))
            elif ntype in ("() block", "[] block", "{} block"):
                next_depth = depth + 1
                if next_depth > max_depth:
                    return True
                stack.append((tok.content, next_depth))
    return False


def _safe_serialize(nodes: list[Any], *, max_chars: int = MAX_SNIPPET_LEN * 2, max_depth: int = 12) -> str:
    """Iteratively render tinycss2 AST nodes to a bounded snippet without ever recursing or raising."""
    tcss = _tinycss2()
    chunks: list[str] = []
    total_chars = 0
    # Stack entries are either literal strings to emit or (node, depth) pairs to expand.
    stack: list[Any] = [(node, 0) for node in reversed(nodes)]

    while stack and total_chars < max_chars:
        entry = stack.pop()
        if isinstance(entry, str):
            chunks.append(entry)
            total_chars += len(entry)
            continue

        node, depth = entry
        ntype = getattr(node, "type", "")
        if ntype == "error":
            kind = getattr(node, "kind", "error")
            msg = getattr(node, "message", "")
            text = f"<{kind}: {msg}>" if msg else f"<{kind}>"
            chunks.append(text)
            total_chars += len(text)
            continue

        if depth > max_depth:
            chunks.append("...")
            total_chars += 3
            continue

        if ntype == "function":
            name = str(getattr(node, "name", ""))
            chunks.append(f"{name}(")
            total_chars += len(name) + 1
            stack.append(")")
            for child in reversed(getattr(node, "arguments", ())):
                stack.append((child, depth + 1))
            continue
        if ntype == "() block":
            chunks.append("(")
            total_chars += 1
            stack.append(")")
            for child in reversed(getattr(node, "content", ())):
                stack.append((child, depth + 1))
            continue
        if ntype == "[] block":
            chunks.append("[")
            total_chars += 1
            stack.append("]")
            for child in reversed(getattr(node, "content", ())):
                stack.append((child, depth + 1))
            continue
        if ntype == "{} block":
            chunks.append("{")
            total_chars += 1
            stack.append("}")
            for child in reversed(getattr(node, "content", ())):
                stack.append((child, depth + 1))
            continue
        if ntype == "qualified-rule":
            stack.append(" {...}")
            for child in reversed(getattr(node, "prelude", ())):
                stack.append((child, depth + 1))
            continue
        if ntype == "at-rule":
            kw = str(getattr(node, "at_keyword", ""))
            chunks.append(f"@{kw} ")
            total_chars += len(kw) + 2
            for child in reversed(getattr(node, "prelude", ())):
                stack.append((child, depth + 1))
            continue

        try:
            rendered = tcss.serialize([node])
        except (TypeError, RecursionError):
            rendered = f"<{ntype or 'invalid'}>"
        chunks.append(rendered)
        total_chars += len(rendered)

    return "".join(chunks)[:max_chars]


def _fmt_num(value: float) -> str:
    if not math.isfinite(value):
        raise ValueError("Non-finite number")
    if abs(value) < 1e-9:
        return "0"
    rounded = round(float(value), 4)
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    text = f"{rounded:.4f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _strip_ws(tokens: list[Any]) -> list[Any]:
    return [t for t in tokens if t.type not in ("whitespace", "comment")]


def _has_parse_error(tokens: list[Any]) -> bool:
    stack: list[list[Any]] = [tokens]
    while stack:
        current = stack.pop()
        for tok in current:
            ntype = getattr(tok, "type", "")
            if ntype == "error":
                return True
            if ntype == "function":
                stack.append(tok.arguments)
            elif ntype in ("() block", "[] block", "{} block"):
                stack.append(tok.content)
    return False


def _split_top_level_commas(tokens: list[Any]) -> list[list[Any]] | None:
    """Split tokens on top-level commas; return None if an empty item (leading/trailing/double comma) exists."""
    stripped = _strip_ws(tokens)
    if not stripped:
        return []
    groups: list[list[Any]] = []
    current: list[Any] = []
    for tok in stripped:
        if tok.type == "literal" and tok.value == ",":
            if not current:
                return None
            groups.append(current)
            current = []
        else:
            current.append(tok)
    if not current:
        return None
    groups.append(current)
    return groups


def _split_top_level_slash(tokens: list[Any]) -> list[list[Any]] | None:
    stripped = _strip_ws(tokens)
    if not stripped:
        return []
    groups: list[list[Any]] = []
    current: list[Any] = []
    for tok in stripped:
        if tok.type == "literal" and tok.value == "/":
            if not current:
                return None
            groups.append(current)
            current = []
        else:
            current.append(tok)
    if not current:
        return None
    groups.append(current)
    return groups


def _check_finite_no_sci(tok: Any) -> float | None:
    rep = getattr(tok, "representation", "")
    if isinstance(rep, str) and ("e" in rep or "E" in rep):
        return None
    val = getattr(tok, "value", None)
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return None
    fval = float(val)
    if not math.isfinite(fval):
        return None
    return fval


def _parse_length(
    tok: Any,
    *,
    min_px: float,
    max_px: float,
    allow_em: bool = True,
    allow_percent: bool = False,
    min_percent: float = 0.0,
    max_percent: float = 100.0,
    em_bounds: tuple[float, float] | None = None,
) -> tuple[str, float, str] | None:
    """Parse a length token; returns ``(serialized, px_equivalent, unit)`` or None."""
    if tok.type == "number":
        val = _check_finite_no_sci(tok)
        if val is None or val != 0.0:
            return None
        if min_px <= 0.0 <= max_px:
            return ("0", 0.0, "px")
        return None

    if tok.type == "percentage":
        if not allow_percent:
            return None
        val = _check_finite_no_sci(tok)
        if val is None or val < min_percent or val > max_percent:
            return None
        return (f"{_fmt_num(val)}%", val, "%")

    if tok.type == "dimension":
        val = _check_finite_no_sci(tok)
        if val is None:
            return None
        unit = tok.lower_unit
        if unit == "px":
            if val < min_px or val > max_px:
                return None
            return (f"{_fmt_num(val)}px", val, "px")
        if unit == "em" and allow_em:
            if em_bounds is not None:
                lo_em, hi_em = em_bounds
                if val < lo_em or val > hi_em:
                    return None
                return (f"{_fmt_num(val)}em", val * EM_TO_PX_ESTIMATE, "em")
            px_eq = val * EM_TO_PX_ESTIMATE
            if px_eq < min_px or px_eq > max_px:
                return None
            return (f"{_fmt_num(val)}em", px_eq, "em")
    return None


def _parse_time_seconds(tok: Any, *, min_s: float, max_s: float) -> tuple[str, float] | None:
    if tok.type != "dimension":
        return None
    val = _check_finite_no_sci(tok)
    if val is None:
        return None
    unit = tok.lower_unit
    if unit == "s":
        sec = val
    elif unit == "ms":
        sec = val / 1000.0
    else:
        return None
    if sec < min_s or sec > max_s:
        return None
    if unit == "ms":
        return (f"{_fmt_num(val)}ms", sec)
    return (f"{_fmt_num(val)}s", sec)


def _parse_angle(tok: Any) -> str | None:
    if tok.type == "number":
        val = _check_finite_no_sci(tok)
        if val is not None and val == 0.0:
            return "0deg"
        return None
    if tok.type != "dimension":
        return None
    val = _check_finite_no_sci(tok)
    if val is None or abs(val) > 36000.0:
        return None
    unit = tok.lower_unit
    if unit not in ("deg", "rad", "grad", "turn"):
        return None
    return f"{_fmt_num(val)}{unit}"


def _parse_alpha(tok: Any) -> str | None:
    if tok.type == "number":
        val = _check_finite_no_sci(tok)
        if val is None or val < 0.0 or val > 1.0:
            return None
        return _fmt_num(val)
    if tok.type == "percentage":
        val = _check_finite_no_sci(tok)
        if val is None or val < 0.0 or val > 100.0:
            return None
        return f"{_fmt_num(val)}%"
    return None


def _parse_color(tok: Any, *, depth: int = 0) -> str | None:
    if depth > MAX_COLOR_MIX_DEPTH:
        return None
    if tok.type == "hash":
        if _HEX_COLOR_RE.fullmatch(tok.value):
            return f"#{tok.value.lower()}"
        return None
    if tok.type == "ident":
        lv = tok.lower_value
        if lv in _NAMED_COLORS:
            return lv
        return None
    if tok.type != "function":
        return None

    fname = tok.lower_name
    args = _strip_ws(tok.arguments)
    if not args or _has_parse_error(args):
        return None

    if fname in ("rgb", "rgba"):
        return _parse_rgb_func(fname, args)
    if fname in ("hsl", "hsla"):
        return _parse_hsl_func(fname, args)
    if fname == "hwb":
        return _parse_hwb_func(args)
    if fname in ("oklch", "lch", "oklab", "lab"):
        return _parse_modern_color_func(fname, args)
    if fname == "color-mix":
        return _parse_color_mix_func(args, depth=depth + 1)
    return None


def _parse_rgb_channel(tok: Any) -> str | None:
    if tok.type == "number":
        val = _check_finite_no_sci(tok)
        if val is None or val < 0.0 or val > 255.0:
            return None
        return _fmt_num(val)
    if tok.type == "percentage":
        val = _check_finite_no_sci(tok)
        if val is None or val < 0.0 or val > 100.0:
            return None
        return f"{_fmt_num(val)}%"
    return None


def _parse_rgb_func(fname: str, args: list[Any]) -> str | None:
    has_comma = any(t.type == "literal" and t.value == "," for t in args)
    if has_comma:
        parts = _split_top_level_commas(args)
        if parts is None or len(parts) not in (3, 4):
            return None
        if any(len(p) != 1 for p in parts):
            return None
        c1 = _parse_rgb_channel(parts[0][0])
        c2 = _parse_rgb_channel(parts[1][0])
        c3 = _parse_rgb_channel(parts[2][0])
        if not (c1 and c2 and c3):
            return None
        if len(parts) == 4:
            alpha = _parse_alpha(parts[3][0])
            if alpha is None:
                return None
            return f"{fname}({c1}, {c2}, {c3}, {alpha})"
        return f"{fname}({c1}, {c2}, {c3})"

    # Space-separated modern syntax: rgb(r g b [/ a])
    slash_parts = _split_top_level_slash(args)
    if slash_parts is None or len(slash_parts) not in (1, 2):
        return None
    channels = slash_parts[0]
    if len(channels) != 3:
        return None
    c1 = _parse_rgb_channel(channels[0])
    c2 = _parse_rgb_channel(channels[1])
    c3 = _parse_rgb_channel(channels[2])
    if not (c1 and c2 and c3):
        return None
    if len(slash_parts) == 2:
        if len(slash_parts[1]) != 1:
            return None
        alpha = _parse_alpha(slash_parts[1][0])
        if alpha is None:
            return None
        return f"{fname}({c1} {c2} {c3} / {alpha})"
    return f"{fname}({c1} {c2} {c3})"


def _parse_hue(tok: Any) -> str | None:
    if tok.type == "number":
        val = _check_finite_no_sci(tok)
        if val is None or abs(val) > 36000.0:
            return None
        return _fmt_num(val)
    return _parse_angle(tok)


def _parse_pct(tok: Any, *, lo: float = 0.0, hi: float = 100.0) -> str | None:
    if tok.type != "percentage":
        return None
    val = _check_finite_no_sci(tok)
    if val is None or val < lo or val > hi:
        return None
    return f"{_fmt_num(val)}%"


def _parse_hsl_func(fname: str, args: list[Any]) -> str | None:
    has_comma = any(t.type == "literal" and t.value == "," for t in args)
    if has_comma:
        parts = _split_top_level_commas(args)
        if parts is None or len(parts) not in (3, 4) or any(len(p) != 1 for p in parts):
            return None
        h = _parse_hue(parts[0][0])
        s = _parse_pct(parts[1][0])
        l_val = _parse_pct(parts[2][0])
        if not (h and s and l_val):
            return None
        if len(parts) == 4:
            a = _parse_alpha(parts[3][0])
            if a is None:
                return None
            return f"{fname}({h}, {s}, {l_val}, {a})"
        return f"{fname}({h}, {s}, {l_val})"

    slash_parts = _split_top_level_slash(args)
    if slash_parts is None or len(slash_parts) not in (1, 2) or len(slash_parts[0]) != 3:
        return None
    h = _parse_hue(slash_parts[0][0])
    s = _parse_pct(slash_parts[0][1])
    l_val = _parse_pct(slash_parts[0][2])
    if not (h and s and l_val):
        return None
    if len(slash_parts) == 2:
        if len(slash_parts[1]) != 1:
            return None
        a = _parse_alpha(slash_parts[1][0])
        if a is None:
            return None
        return f"{fname}({h} {s} {l_val} / {a})"
    return f"{fname}({h} {s} {l_val})"


def _parse_hwb_func(args: list[Any]) -> str | None:
    slash_parts = _split_top_level_slash(args)
    if slash_parts is None or len(slash_parts) not in (1, 2) or len(slash_parts[0]) != 3:
        return None
    h = _parse_hue(slash_parts[0][0])
    w = _parse_pct(slash_parts[0][1])
    b = _parse_pct(slash_parts[0][2])
    if not (h and w and b):
        return None
    if len(slash_parts) == 2:
        if len(slash_parts[1]) != 1:
            return None
        a = _parse_alpha(slash_parts[1][0])
        if a is None:
            return None
        return f"hwb({h} {w} {b} / {a})"
    return f"hwb({h} {w} {b})"


def _parse_modern_color_func(fname: str, args: list[Any]) -> str | None:
    slash_parts = _split_top_level_slash(args)
    if slash_parts is None or len(slash_parts) not in (1, 2) or len(slash_parts[0]) != 3:
        return None
    c_tokens = slash_parts[0]
    out: list[str] = []
    for idx, tok in enumerate(c_tokens):
        if fname in ("oklch", "lch") and idx == 2:
            h = _parse_hue(tok)
            if h is None:
                return None
            out.append(h)
        elif tok.type == "percentage":
            val = _check_finite_no_sci(tok)
            if val is None or val < -200.0 or val > 200.0:
                return None
            out.append(f"{_fmt_num(val)}%")
        elif tok.type == "number":
            val = _check_finite_no_sci(tok)
            if val is None or abs(val) > 500.0:
                return None
            out.append(_fmt_num(val))
        else:
            return None
    if len(slash_parts) == 2:
        if len(slash_parts[1]) != 1:
            return None
        a = _parse_alpha(slash_parts[1][0])
        if a is None:
            return None
        return f"{fname}({' '.join(out)} / {a})"
    return f"{fname}({' '.join(out)})"


def _parse_color_mix_func(args: list[Any], *, depth: int) -> str | None:
    parts = _split_top_level_commas(args)
    if parts is None or len(parts) != 3:
        return None
    # Part 0: in <colorspace> [<hue-interp> hue]?
    space_toks = parts[0]
    if len(space_toks) < 2 or len(space_toks) > 4:
        return None
    if space_toks[0].type != "ident" or space_toks[0].lower_value != "in":
        return None
    if space_toks[1].type != "ident" or space_toks[1].lower_value not in _COLOR_SPACE_KEYWORDS:
        return None
    space_out = ["in", space_toks[1].lower_value]
    if len(space_toks) == 3:
        return None
    if len(space_toks) == 4:
        if (
            space_toks[2].type != "ident"
            or space_toks[2].lower_value not in _HUE_INTERP_KEYWORDS - {"hue"}
            or space_toks[3].type != "ident"
            or space_toks[3].lower_value != "hue"
        ):
            return None
        space_out.extend([space_toks[2].lower_value, "hue"])

    rendered_stops: list[str] = []
    for stop in (parts[1], parts[2]):
        if len(stop) == 1:
            c = _parse_color(stop[0], depth=depth)
            if c is None:
                return None
            rendered_stops.append(c)
        elif len(stop) == 2:
            c0 = _parse_color(stop[0], depth=depth)
            p1 = _parse_pct(stop[1])
            if c0 is not None and p1 is not None:
                rendered_stops.append(f"{c0} {p1}")
                continue
            p0 = _parse_pct(stop[0])
            c1 = _parse_color(stop[1], depth=depth)
            if p0 is not None and c1 is not None:
                rendered_stops.append(f"{c1} {p0}")
                continue
            return None
        else:
            return None
    return f"color-mix({' '.join(space_out)}, {rendered_stops[0]}, {rendered_stops[1]})"


def _parse_timing_function(tok: Any) -> str | None:
    if tok.type == "ident":
        lv = tok.lower_value
        return lv if lv in _TIMING_KEYWORDS else None
    if tok.type == "function" and tok.lower_name == "cubic-bezier":
        parts = _split_top_level_commas(tok.arguments)
        if parts is None or len(parts) != 4 or any(len(p) != 1 for p in parts):
            return None
        nums: list[float] = []
        for p in parts:
            if p[0].type != "number":
                return None
            v = _check_finite_no_sci(p[0])
            if v is None:
                return None
            nums.append(v)
        x1, y1, x2, y2 = nums
        if not (0.0 <= x1 <= 1.0 and 0.0 <= x2 <= 1.0 and -2.0 <= y1 <= 2.0 and -2.0 <= y2 <= 2.0):
            return None
        return f"cubic-bezier({_fmt_num(x1)}, {_fmt_num(y1)}, {_fmt_num(x2)}, {_fmt_num(y2)})"
    return None


class _FilterContext:
    def __init__(
        self,
        *,
        theme_id: str,
        assets: Mapping[str, Mapping[str, Any] | str] | None,
        asset_url_prefix: str,
        keyframe_namespace: str,
    ) -> None:
        self.theme_id = theme_id
        self.safe_theme_id = quote(theme_id, safe="")
        self.assets = assets
        self.asset_url_prefix = asset_url_prefix.rstrip("/")
        self.keyframe_namespace = keyframe_namespace
        self.removed: list[CssRemovedItem] = []
        self.referenced_assets: set[str] = set()
        self._pending_assets: set[str] = set()
        self.keyframe_map: dict[str, str] = {}
        self.has_motion: bool = False

    def begin_decl(self) -> None:
        self._pending_assets.clear()

    def commit_decl(self) -> None:
        self.referenced_assets.update(self._pending_assets)
        self._pending_assets.clear()

    def rollback_decl(self) -> None:
        self._pending_assets.clear()

    def record_removed(self, line: int, snippet: str, reason: str, code: str) -> None:
        if len(self.removed) < MAX_REMOVED_ITEMS:
            self.removed.append(
                CssRemovedItem(
                    line=max(1, int(line)),
                    snippet=_sanitize_snippet(snippet),
                    reason=reason,
                    code=code,
                )
            )

    def resolve_asset_url(self, tok: Any) -> tuple[str | None, str | None]:
        """Parse url('asset:<64-hex>') and return ``(rewritten_url_css, error_reason)``."""
        raw_url: str | None = None
        if tok.type == "url":
            raw_url = tok.value
        elif tok.type == "function" and tok.lower_name == "url":
            args = _strip_ws(tok.arguments)
            if len(args) == 1 and args[0].type == "string":
                raw_url = args[0].value
            else:
                return None, "url() deve conter apenas uma referência asset:<sha256>"
        else:
            return None, None

        if raw_url is None:
            return None, "URL inválida"

        match = _ASSET_REF_RE.fullmatch(raw_url.strip())
        if not match:
            return None, "Apenas url(\"asset:<sha256>\") é permitida (URLs externas e data: são proibidas)"

        digest = match.group(1)
        animated = False
        if self.assets is not None:
            entry = self.assets.get(digest)
            if entry is None:
                return None, f"Asset {digest[:12]}... não encontrado no tema"
            if isinstance(entry, Mapping):
                kind = entry.get("kind")
                if kind != "image":
                    return None, f"Asset {digest[:12]}... não é uma imagem permitida em CSS"
                asset_name = entry.get("name")
                animated = entry.get("animated") is True
            elif isinstance(entry, str):
                asset_name = entry
            else:
                return None, "Metadados do asset inválidos"
            if not isinstance(asset_name, str) or not _IMAGE_ASSET_NAME_RE.fullmatch(asset_name):
                return None, "Nome do asset não é uma imagem válida (.webp/.png)"
        else:
            asset_name = f"{digest}.webp"
        if animated:
            # Free CSS cannot follow the person's reduced motion choice, so there an animated image is its still frame.
            asset_name = f"{digest}.blur0.webp"

        self._pending_assets.add(digest)
        rewritten = f'{self.asset_url_prefix}/{self.safe_theme_id}/assets/{asset_name}'
        return f'url("{rewritten}")', None


def _parse_gradient(tok: Any) -> str | None:
    if tok.type != "function" or tok.lower_name not in _GRADIENT_FUNCTIONS:
        return None
    fname = tok.lower_name
    if _has_parse_error(tok.arguments):
        return None
    parts = _split_top_level_commas(tok.arguments)
    if parts is None or len(parts) < 2 or len(parts) > MAX_GRADIENT_ARGS:
        return None

    out_parts: list[str] = []
    start_idx = 0
    first = parts[0]

    # Try parsing first argument as direction / shape / angle / color-space header
    header = _parse_gradient_header(fname, first)
    if header is not None:
        out_parts.append(header)
        start_idx = 1

    stops = parts[start_idx:]
    if len(stops) < 2:
        return None

    is_conic = "conic" in fname
    for stop in stops:
        if len(stop) < 1 or len(stop) > 3:
            return None
        col = _parse_color(stop[0])
        if col is None:
            return None
        stop_out = [col]
        for pos_tok in stop[1:]:
            if is_conic:
                ang = _parse_angle(pos_tok)
                if ang is not None:
                    stop_out.append(ang)
                    continue
                pct = _parse_pct(pos_tok, lo=-200.0, hi=200.0)
                if pct is not None:
                    stop_out.append(pct)
                    continue
                return None
            else:
                ln = _parse_length(
                    pos_tok,
                    min_px=-4096.0,
                    max_px=4096.0,
                    allow_em=True,
                    allow_percent=True,
                    min_percent=-200.0,
                    max_percent=200.0,
                )
                if ln is None:
                    return None
                stop_out.append(ln[0])
        out_parts.append(" ".join(stop_out))

    return f"{fname}({', '.join(out_parts)})"


def _parse_gradient_header(fname: str, tokens: list[Any]) -> str | None:
    if not tokens:
        return None
    # If it starts with a valid color, it's a stop, not a header
    if _parse_color(tokens[0]) is not None:
        return None

    if "linear" in fname:
        if len(tokens) == 1:
            return _parse_angle(tokens[0])
        if tokens[0].type == "ident" and tokens[0].lower_value == "to":
            dirs = []
            for t in tokens[1:]:
                if t.type != "ident" or t.lower_value not in ("top", "bottom", "left", "right"):
                    return None
                dirs.append(t.lower_value)
            if 1 <= len(dirs) <= 2 and len(set(dirs)) == len(dirs):
                return "to " + " ".join(dirs)
        return None

    if "radial" in fname:
        allowed_kw = {
            "circle",
            "ellipse",
            "closest-side",
            "farthest-side",
            "closest-corner",
            "farthest-corner",
            "at",
            *_BG_POS_KEYWORDS,
        }
        out: list[str] = []
        for t in tokens:
            if t.type == "ident" and t.lower_value in allowed_kw:
                out.append(t.lower_value)
            else:
                ln = _parse_length(
                    t,
                    min_px=-4096.0,
                    max_px=4096.0,
                    allow_em=True,
                    allow_percent=True,
                    min_percent=-200.0,
                    max_percent=200.0,
                )
                if ln is None:
                    return None
                out.append(ln[0])
        return " ".join(out) if out else None

    if "conic" in fname:
        out = []
        i = 0
        while i < len(tokens):
            t = tokens[i]
            if t.type == "ident" and t.lower_value == "from" and i + 1 < len(tokens):
                ang = _parse_angle(tokens[i + 1])
                if ang is None:
                    return None
                out.extend(["from", ang])
                i += 2
            elif t.type == "ident" and t.lower_value == "at":
                out.append("at")
                i += 1
            elif t.type == "ident" and t.lower_value in _BG_POS_KEYWORDS:
                out.append(t.lower_value)
                i += 1
            else:
                ln = _parse_length(
                    t,
                    min_px=-4096.0,
                    max_px=4096.0,
                    allow_em=True,
                    allow_percent=True,
                    min_percent=-200.0,
                    max_percent=200.0,
                )
                if ln is None:
                    return None
                out.append(ln[0])
                i += 1
        return " ".join(out) if out else None
    return None


def _parse_bg_image_layer(tok: Any, ctx: _FilterContext) -> tuple[str | None, str | None]:
    if tok.type == "ident" and tok.lower_value == "none":
        return "none", None
    url_res, url_err = ctx.resolve_asset_url(tok)
    if url_res is not None:
        return url_res, None
    if url_err is not None:
        return None, url_err
    grad = _parse_gradient(tok)
    if grad is not None:
        return grad, None
    return None, "Camada de background-image não permitida"


def _parse_bg_position_layer(tokens: list[Any]) -> str | None:
    if not tokens or len(tokens) > 4:
        return None
    out: list[str] = []
    for tok in tokens:
        if tok.type == "ident" and tok.lower_value in _BG_POS_KEYWORDS:
            out.append(tok.lower_value)
        else:
            ln = _parse_length(
                tok,
                min_px=-4096.0,
                max_px=4096.0,
                allow_em=True,
                allow_percent=True,
                min_percent=-1000.0,
                max_percent=1000.0,
            )
            if ln is None:
                return None
            out.append(ln[0])
    return " ".join(out)


def _parse_bg_size_layer(tokens: list[Any]) -> str | None:
    if not tokens or len(tokens) > 2:
        return None
    if len(tokens) == 1 and tokens[0].type == "ident" and tokens[0].lower_value in _BG_SIZE_KEYWORDS:
        return tokens[0].lower_value
    out: list[str] = []
    for tok in tokens:
        if tok.type == "ident" and tok.lower_value == "auto":
            out.append("auto")
        else:
            ln = _parse_length(
                tok,
                min_px=0.0,
                max_px=4096.0,
                allow_em=True,
                allow_percent=True,
                min_percent=0.0,
                max_percent=1000.0,
            )
            if ln is None:
                return None
            out.append(ln[0])
    return " ".join(out)


def _parse_bg_repeat_layer(tokens: list[Any]) -> str | None:
    if not tokens or len(tokens) > 2:
        return None
    if len(tokens) == 1 and tokens[0].type == "ident" and tokens[0].lower_value in _BG_REPEAT_KEYWORDS:
        return tokens[0].lower_value
    if len(tokens) == 2:
        allowed_pair = {"repeat", "space", "round", "no-repeat"}
        if all(t.type == "ident" and t.lower_value in allowed_pair for t in tokens):
            return f"{tokens[0].lower_value} {tokens[1].lower_value}"
    return None


def _parse_background_shorthand(tokens: list[Any], ctx: _FilterContext) -> tuple[str | None, str | None]:
    layers = _split_top_level_commas(tokens)
    if layers is None or not layers:
        return None, "Valor inválido para background"
    if len(layers) > MAX_BG_LAYERS:
        return None, f"background aceita no máximo {MAX_BG_LAYERS} camadas"

    rendered_layers: list[str] = []
    for idx, layer in enumerate(layers):
        is_last = idx == len(layers) - 1
        # Optional pos / size
        slash_parts = _split_top_level_slash(layer)
        if slash_parts is None or len(slash_parts) > 2:
            return None, "Sintaxe de posição/tamanho inválida em background"

        color_out: str | None = None
        image_out: str | None = None
        pos_tokens: list[Any] = []
        size_out: str | None = None
        repeat_tokens: list[Any] = []

        if len(slash_parts) == 2:
            # Everything before / ends with position tokens; after / begins with 1-2 size tokens, then optional repeat/color/image
            before, after = slash_parts[0], slash_parts[1]
            # Parse leading size tokens from `after`
            size_toks: list[Any] = []
            rest_after: list[Any] = []
            for j, tok in enumerate(after):
                if len(size_toks) < 2 and (
                    (tok.type == "ident" and tok.lower_value in _BG_SIZE_KEYWORDS)
                    or tok.type in ("dimension", "percentage", "number")
                ):
                    if tok.type == "ident" and tok.lower_value in ("cover", "contain") and size_toks:
                        rest_after = after[j:]
                        break
                    size_toks.append(tok)
                    if tok.type == "ident" and tok.lower_value in ("cover", "contain"):
                        rest_after = after[j + 1 :]
                        break
                else:
                    rest_after = after[j:]
                    break
            size_out = _parse_bg_size_layer(size_toks)
            if size_out is None:
                return None, "Tamanho inválido em background"
            scan_tokens = before + rest_after
        else:
            scan_tokens = slash_parts[0]

        for tok in scan_tokens:
            if tok.type == "ident" and tok.lower_value in CSS_WIDE_KEYWORDS:
                return None, f"Palavra-chave proibida: {tok.lower_value}"
            if tok.type == "ident" and tok.lower_value in (
                "fixed",
                "local",
                "scroll",
                "border-box",
                "padding-box",
                "content-box",
                "text",
            ):
                return None, f"background não permite {tok.lower_value}"
            # Image (url / gradient / none)
            if tok.type == "url" or (
                tok.type == "function"
                and (tok.lower_name == "url" or tok.lower_name in _GRADIENT_FUNCTIONS)
            ):
                if image_out is not None:
                    return None, "Mais de uma imagem por camada em background"
                img, err = _parse_bg_image_layer(tok, ctx)
                if img is None:
                    return None, err or "Imagem inválida em background"
                image_out = img
                continue
            if tok.type == "ident" and tok.lower_value == "none":
                if image_out is not None:
                    return None, "Mais de uma imagem por camada em background"
                image_out = "none"
                continue
            # Repeat
            if tok.type == "ident" and tok.lower_value in _BG_REPEAT_KEYWORDS:
                repeat_tokens.append(tok)
                continue
            # Color (only in last layer)
            col = _parse_color(tok)
            if col is not None:
                if not is_last or color_out is not None:
                    return None, "Cor em posição inválida no shorthand background"
                color_out = col
                continue
            # Position
            if (tok.type == "ident" and tok.lower_value in _BG_POS_KEYWORDS) or tok.type in (
                "dimension",
                "percentage",
                "number",
            ):
                pos_tokens.append(tok)
                continue
            return None, "Token não permitido em background"

        parts_out: list[str] = []
        if color_out is not None:
            parts_out.append(color_out)
        if image_out is not None:
            parts_out.append(image_out)
        if pos_tokens:
            pos_out = _parse_bg_position_layer(pos_tokens)
            if pos_out is None:
                return None, "Posição inválida em background"
            if size_out is not None:
                parts_out.append(f"{pos_out} / {size_out}")
            else:
                parts_out.append(pos_out)
        elif size_out is not None:
            return None, "Tamanho em background exige posição antes da barra"
        if repeat_tokens:
            rep_out = _parse_bg_repeat_layer(repeat_tokens)
            if rep_out is None:
                return None, "Repetição inválida em background"
            parts_out.append(rep_out)
        if not parts_out:
            return None, "Camada vazia em background"
        rendered_layers.append(" ".join(parts_out))

    return ", ".join(rendered_layers), None


def _parse_box_shadow(tokens: list[Any]) -> tuple[str | None, str | None]:
    stripped = _strip_ws(tokens)
    if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
        return "none", None
    shadows = _split_top_level_commas(stripped)
    if shadows is None or not shadows:
        return None, "Valor inválido para box-shadow"
    if len(shadows) > MAX_SHADOWS:
        return None, f"box-shadow aceita no máximo {MAX_SHADOWS} sombras"

    out_shadows: list[str] = []
    for sh in shadows:
        inset = False
        color_out: str | None = None
        lengths: list[tuple[str, float]] = []
        for tok in sh:
            if tok.type == "ident" and tok.lower_value == "inset":
                if inset:
                    return None, "inset duplicado em box-shadow"
                inset = True
                continue
            col = _parse_color(tok)
            if col is not None:
                if color_out is not None:
                    return None, "Mais de uma cor em box-shadow"
                color_out = col
                continue
            ln = _parse_length(
                tok,
                min_px=-float(MAX_SHADOW_OUTWARD_REACH),
                max_px=float(MAX_SHADOW_OUTWARD_REACH),
                allow_em=True,
            )
            if ln is not None:
                lengths.append((ln[0], ln[1]))
                continue
            return None, "Valor não permitido ou fora da faixa em box-shadow"

        if len(lengths) < 2 or len(lengths) > 4:
            return None, "box-shadow exige de 2 a 4 medidas"
        x_s, x_px = lengths[0]
        y_s, y_px = lengths[1]
        blur_s, blur_px = lengths[2] if len(lengths) >= 3 else ("0", 0.0)
        spread_s, spread_px = lengths[3] if len(lengths) == 4 else ("0", 0.0)
        if blur_px < 0.0:
            return None, "Desfoque de box-shadow não pode ser negativo"
        # Strict outward reach: |x| + |y| + blur + max(0, spread) <= 24px
        # For inset, also cap |x| + |y| + blur + |spread| <= 24px so inner shadow cannot cover descendants.
        reach = abs(x_px) + abs(y_px) + blur_px + (abs(spread_px) if inset else max(0.0, spread_px))
        if reach > float(MAX_SHADOW_OUTWARD_REACH) + 1e-9:
            return None, f"Alcance da sombra ({reach:g}px) excede o máximo de {MAX_SHADOW_OUTWARD_REACH}px"

        parts_out: list[str] = []
        if inset:
            parts_out.append("inset")
        parts_out.extend([x_s, y_s])
        if len(lengths) >= 3:
            parts_out.append(blur_s)
        if len(lengths) == 4:
            parts_out.append(spread_s)
        if color_out is not None:
            parts_out.append(color_out)
        out_shadows.append(" ".join(parts_out))

    return ", ".join(out_shadows), None


def _parse_text_shadow(tokens: list[Any]) -> tuple[str | None, str | None]:
    stripped = _strip_ws(tokens)
    if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
        return "none", None
    shadows = _split_top_level_commas(stripped)
    if shadows is None or not shadows:
        return None, "Valor inválido para text-shadow"
    if len(shadows) > MAX_SHADOWS:
        return None, f"text-shadow aceita no máximo {MAX_SHADOWS} sombras"

    out_shadows: list[str] = []
    for sh in shadows:
        color_out: str | None = None
        lengths: list[tuple[str, float]] = []
        for tok in sh:
            col = _parse_color(tok)
            if col is not None:
                if color_out is not None:
                    return None, "Mais de uma cor em text-shadow"
                color_out = col
                continue
            ln = _parse_length(
                tok,
                min_px=-MAX_TEXT_SHADOW_REACH,
                max_px=MAX_TEXT_SHADOW_REACH,
                allow_em=True,
            )
            if ln is not None:
                lengths.append((ln[0], ln[1]))
                continue
            return None, "Valor não permitido ou fora da faixa em text-shadow"

        if len(lengths) < 2 or len(lengths) > 3:
            return None, "text-shadow exige 2 ou 3 medidas"
        x_s, x_px = lengths[0]
        y_s, y_px = lengths[1]
        blur_s, blur_px = lengths[2] if len(lengths) == 3 else ("0", 0.0)
        if blur_px < 0.0:
            return None, "Desfoque de text-shadow não pode ser negativo"
        reach = abs(x_px) + abs(y_px) + blur_px
        if reach > MAX_TEXT_SHADOW_REACH + 1e-9:
            return None, f"Alcance de text-shadow ({reach:g}px) excede o máximo de {int(MAX_TEXT_SHADOW_REACH)}px"

        parts_out = [x_s, y_s]
        if len(lengths) == 3:
            parts_out.append(blur_s)
        if color_out is not None:
            parts_out.append(color_out)
        out_shadows.append(" ".join(parts_out))

    return ", ".join(out_shadows), None


def _parse_border_shorthand(tokens: list[Any]) -> tuple[str | None, str | None]:
    stripped = _strip_ws(tokens)
    if not stripped or len(stripped) > 3:
        return None, "Valor inválido para border"
    if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
        return "none", None
    if len(stripped) == 1 and stripped[0].type == "number":
        val = _check_finite_no_sci(stripped[0])
        if val == 0.0:
            return "0", None
        return None, "Valor numérico inválido para border"

    width_out: str | None = None
    style_out: str | None = None
    color_out: str | None = None
    for tok in stripped:
        if tok.type == "ident" and tok.lower_value in _BORDER_STYLES:
            if style_out is not None:
                return None, "Estilo duplicado em border"
            style_out = tok.lower_value
            continue
        col = _parse_color(tok)
        if col is not None:
            if color_out is not None:
                return None, "Cor duplicada em border"
            color_out = col
            continue
        ln = _parse_length(tok, min_px=0.0, max_px=MAX_BORDER_WIDTH_PX, allow_em=True)
        if ln is not None:
            if width_out is not None:
                return None, "Largura duplicada em border"
            width_out = ln[0]
            continue
        return None, f"Valor não permitido ou largura fora de 0..{int(MAX_BORDER_WIDTH_PX)}px em border"

    parts = [p for p in (width_out, style_out, color_out) if p is not None]
    return (" ".join(parts), None) if parts else (None, "Valor vazio para border")


def _parse_border_radius(tokens: list[Any], *, single_corner: bool = False) -> tuple[str | None, str | None]:
    slash_parts = _split_top_level_slash(tokens)
    if slash_parts is None or not slash_parts:
        return None, "Valor inválido para border-radius"
    if single_corner and len(slash_parts) > 1:
        return None, "Canto individual não aceita barra em border-radius"
    if len(slash_parts) > 2:
        return None, "Sintaxe inválida para border-radius"

    max_count = 2 if single_corner else 4
    rendered_groups: list[str] = []
    for grp in slash_parts:
        if not grp or len(grp) > max_count:
            return None, "Número de valores inválido em border-radius"
        vals: list[str] = []
        for tok in grp:
            ln = _parse_length(tok, min_px=0.0, max_px=MAX_BORDER_RADIUS_PX, allow_em=True)
            if ln is None:
                return None, f"border-radius deve estar entre 0 e {int(MAX_BORDER_RADIUS_PX)}px"
            vals.append(ln[0])
        rendered_groups.append(" ".join(vals))
    return " / ".join(rendered_groups), None


def _parse_border_image_slice(tokens: list[Any]) -> str | None:
    if not tokens or len(tokens) > 5:
        return None
    fill = False
    nums: list[str] = []
    for tok in tokens:
        if tok.type == "ident" and tok.lower_value == "fill":
            if fill:
                return None
            fill = True
        elif tok.type == "number":
            val = _check_finite_no_sci(tok)
            if val is None or val < 0.0 or val > 4096.0:
                return None
            nums.append(_fmt_num(val))
        elif tok.type == "percentage":
            val = _check_finite_no_sci(tok)
            if val is None or val < 0.0 or val > 100.0:
                return None
            nums.append(f"{_fmt_num(val)}%")
        else:
            return None
    if not (1 <= len(nums) <= 4):
        return None
    return " ".join(nums + (["fill"] if fill else []))


def _parse_border_image_width(tokens: list[Any]) -> str | None:
    if not tokens or len(tokens) > 4:
        return None
    out: list[str] = []
    for tok in tokens:
        if tok.type == "ident" and tok.lower_value == "auto":
            out.append("auto")
        elif tok.type == "number":
            val = _check_finite_no_sci(tok)
            if val is None or val < 0.0 or val > 4.0:
                return None
            out.append(_fmt_num(val))
        else:
            ln = _parse_length(
                tok,
                min_px=0.0,
                max_px=24.0,
                allow_em=True,
                allow_percent=True,
                min_percent=0.0,
                max_percent=100.0,
            )
            if ln is None:
                return None
            out.append(ln[0])
    return " ".join(out)


def _parse_border_image_outset_zero(tokens: list[Any]) -> str | None:
    if not tokens or len(tokens) > 4:
        return None
    for tok in tokens:
        if tok.type == "number":
            val = _check_finite_no_sci(tok)
            if val != 0.0:
                return None
        elif tok.type == "dimension" and tok.lower_unit in ("px", "em"):
            val = _check_finite_no_sci(tok)
            if val != 0.0:
                return None
        else:
            return None
    return "0"


def _parse_border_image_repeat(tokens: list[Any]) -> str | None:
    if not tokens or len(tokens) > 2:
        return None
    if all(t.type == "ident" and t.lower_value in _BORDER_IMAGE_REPEAT_KEYWORDS for t in tokens):
        return " ".join(t.lower_value for t in tokens)
    return None


def _parse_border_image_shorthand(tokens: list[Any], ctx: _FilterContext) -> tuple[str | None, str | None]:
    stripped = _strip_ws(tokens)
    if not stripped:
        return None, "border-image vazio"
    if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
        return "none", None

    # Split top-level slashes to separate slice / width / outset
    slash_parts = _split_top_level_slash(stripped)
    if slash_parts is None or len(slash_parts) > 3:
        return None, "Sintaxe inválida para border-image"

    source_out: str | None = None
    repeat_toks: list[Any] = []
    slice_toks: list[Any] = []

    # First slash group may contain source (url/gradient) and slice tokens (and repeat if no slashes)
    first = slash_parts[0]
    for tok in first:
        if tok.type == "url" or (
            tok.type == "function"
            and (tok.lower_name == "url" or tok.lower_name in _GRADIENT_FUNCTIONS)
        ):
            if source_out is not None:
                return None, "Mais de uma origem em border-image"
            img, err = _parse_bg_image_layer(tok, ctx)
            if img is None:
                return None, err or "Origem inválida em border-image"
            source_out = img
        elif tok.type == "ident" and tok.lower_value in _BORDER_IMAGE_REPEAT_KEYWORDS:
            repeat_toks.append(tok)
        else:
            slice_toks.append(tok)

    if source_out is None:
        return None, "border-image exige origem válida"

    slice_out: str | None = None
    if slice_toks:
        slice_out = _parse_border_image_slice(slice_toks)
        if slice_out is None:
            return None, "Fatia (slice) inválida em border-image"

    width_out: str | None = None
    outset_out: str | None = None

    if len(slash_parts) >= 2:
        if slice_out is None:
            return None, "border-image exige slice antes de width"
        w_toks: list[Any] = []
        for tok in slash_parts[1]:
            if len(slash_parts) == 2 and tok.type == "ident" and tok.lower_value in _BORDER_IMAGE_REPEAT_KEYWORDS:
                repeat_toks.append(tok)
            else:
                w_toks.append(tok)
        if w_toks:
            width_out = _parse_border_image_width(w_toks)
            if width_out is None:
                return None, "Largura inválida em border-image"

    if len(slash_parts) == 3:
        o_toks: list[Any] = []
        for tok in slash_parts[2]:
            if tok.type == "ident" and tok.lower_value in _BORDER_IMAGE_REPEAT_KEYWORDS:
                repeat_toks.append(tok)
            else:
                o_toks.append(tok)
        outset_out = _parse_border_image_outset_zero(o_toks)
        if outset_out is None:
            return None, "border-image exige outset 0"

    repeat_out: str | None = None
    if repeat_toks:
        repeat_out = _parse_border_image_repeat(repeat_toks)
        if repeat_out is None:
            return None, "Repetição inválida em border-image"

    parts = [source_out]
    if slice_out is not None:
        if width_out is not None:
            parts.append(f"{slice_out} / {width_out} / {outset_out or '0'}")
        elif outset_out is not None:
            parts.append(f"{slice_out} / auto / 0")
        else:
            parts.append(slice_out)
    if repeat_out is not None:
        parts.append(repeat_out)
    return " ".join(parts), None


def _parse_transition_shorthand(tokens: list[Any]) -> tuple[str | None, str | None]:
    stripped = _strip_ws(tokens)
    if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
        return "none", None
    items = _split_top_level_commas(stripped)
    if items is None or not items:
        return None, "Valor inválido para transition"
    if len(items) > MAX_TRANSITION_ITEMS:
        return None, f"transition aceita no máximo {MAX_TRANSITION_ITEMS} itens"

    out_items: list[str] = []
    for item in items:
        prop_out: str | None = None
        times: list[str] = []
        timing_out: str | None = None
        for tok in item:
            if tok.type == "ident":
                lv = tok.lower_value
                if lv in _TIMING_KEYWORDS:
                    if timing_out is not None:
                        return None, "Curva de tempo duplicada em transition"
                    timing_out = lv
                    continue
                if lv in ALLOWED_TRANSITION_PROPERTIES:
                    if prop_out is not None:
                        return None, "Propriedade duplicada em transition"
                    prop_out = lv
                    continue
                return None, f"Propriedade não permitida em transition: {lv}"
            tf = _parse_timing_function(tok)
            if tf is not None:
                if timing_out is not None:
                    return None, "Curva de tempo duplicada em transition"
                timing_out = tf
                continue
            tm = _parse_time_seconds(tok, min_s=0.0, max_s=MAX_TRANSITION_SECONDS)
            if tm is not None:
                if len(times) >= 2:
                    return None, "Tempos em excesso em transition"
                times.append(tm[0])
                continue
            return None, f"Duração fora do limite (0..{int(MAX_TRANSITION_SECONDS)}s) ou token inválido em transition"

        if prop_out is None or not times:
            return None, "transition exige propriedade permitida e duração explícita até 1s"
        pieces = [prop_out, times[0]]
        if timing_out is not None:
            pieces.append(timing_out)
        if len(times) == 2:
            pieces.append(times[1])
        out_items.append(" ".join(pieces))
    return ", ".join(out_items), None


def _parse_animation_shorthand(
    tokens: list[Any],
    keyframe_map: Mapping[str, str],
) -> tuple[str | None, str | None]:
    stripped = _strip_ws(tokens)
    if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
        return "none", None
    items = _split_top_level_commas(stripped)
    if items is None or not items:
        return None, "Valor inválido para animation"
    if len(items) > MAX_ANIMATION_ITEMS:
        return None, f"animation aceita no máximo {MAX_ANIMATION_ITEMS} itens"

    out_items: list[str] = []
    for item in items:
        kf_rewritten: str | None = None
        duration_out: str | None = None
        delay_out: str | None = None
        timing_out: str | None = None
        iter_out: str | None = None
        dir_out: str | None = None
        fill_out: str | None = None

        for tok in item:
            if tok.type == "dimension" and tok.lower_unit in ("s", "ms"):
                if duration_out is None:
                    tm = _parse_time_seconds(tok, min_s=MIN_ANIMATION_SECONDS, max_s=MAX_ANIMATION_SECONDS)
                    if tm is None:
                        return None, f"Duração de animation deve ser entre {int(MIN_ANIMATION_SECONDS)}s e {int(MAX_ANIMATION_SECONDS)}s"
                    duration_out = tm[0]
                elif delay_out is None:
                    tm = _parse_time_seconds(tok, min_s=0.0, max_s=MAX_ANIMATION_SECONDS)
                    if tm is None:
                        return None, "Atraso (delay) de animation inválido"
                    delay_out = tm[0]
                else:
                    return None, "Tempos em excesso em animation"
                continue
            if tok.type == "number":
                val = _check_finite_no_sci(tok)
                if val is None or val < 0.0 or val > 1000.0 or iter_out is not None:
                    return None, "Contagem de iterações inválida em animation"
                iter_out = _fmt_num(val)
                continue
            tf = _parse_timing_function(tok)
            if tf is not None:
                if timing_out is not None:
                    return None, "Curva de tempo duplicada em animation"
                timing_out = tf
                continue
            if tok.type == "ident":
                lv = tok.lower_value
                if lv == "infinite":
                    if iter_out is not None:
                        return None, "Iteração duplicada em animation"
                    iter_out = "infinite"
                    continue
                if lv in _ANIMATION_DIRECTIONS:
                    if dir_out is not None:
                        return None, "Direção duplicada em animation"
                    dir_out = lv
                    continue
                if lv in _ANIMATION_FILL_MODES:
                    if fill_out is not None:
                        return None, "fill-mode duplicado em animation"
                    fill_out = lv
                    continue
                if lv in CSS_WIDE_KEYWORDS:
                    return None, f"Palavra-chave proibida em animation: {lv}"
                mapped = keyframe_map.get(tok.value)
                if mapped is None:
                    return None, f"@keyframes '{tok.value}' não foi definido neste CSS"
                if kf_rewritten is not None:
                    return None, "Mais de um nome de @keyframes em animation"
                kf_rewritten = mapped
                continue
            return None, "Token não permitido em animation"

        if kf_rewritten is None:
            return None, "animation exige um @keyframes definido no mesmo CSS"
        if duration_out is None:
            return None, f"animation exige duração explícita mínima de {int(MIN_ANIMATION_SECONDS)}s"

        pieces = [kf_rewritten, duration_out]
        if timing_out is not None:
            pieces.append(timing_out)
        if delay_out is not None:
            pieces.append(delay_out)
        if iter_out is not None:
            pieces.append(iter_out)
        if dir_out is not None:
            pieces.append(dir_out)
        if fill_out is not None:
            pieces.append(fill_out)
        out_items.append(" ".join(pieces))

    return ", ".join(out_items), None


def _validate_declaration(
    prop: str,
    value_tokens: list[Any],
    *,
    ctx: _FilterContext,
    in_keyframe: bool,
    allow_content: bool,
    allow_box_inflation: bool = True,
) -> tuple[str | None, str | None]:
    """Validate a single CSS declaration; returns ``(serialized_value, error_reason)``."""
    if prop.startswith("--"):
        return None, "Variáveis CSS (--*) não são permitidas"

    allowed_set = ALLOWED_KEYFRAME_PROPERTIES if in_keyframe else ALLOWED_PROPERTIES
    if prop not in allowed_set:
        if in_keyframe:
            return None, f"Propriedade '{prop}' não é permitida dentro de @keyframes"
        return None, f"Propriedade '{prop}' não está na lista permitida"

    if not allow_box_inflation and prop in _BOX_INFLATING_PROPERTIES:
        return None, f"Propriedade '{prop}' não é permitida em orin-app nem em ::before/::after"

    if _exceeds_token_nesting_depth(value_tokens):
        return None, f"Aninhamento excessivo no valor de '{prop}'"

    if _has_parse_error(value_tokens):
        return None, f"Erro de sintaxe no valor de '{prop}'"

    stripped = _strip_ws(value_tokens)
    if not stripped:
        return None, f"Valor vazio para '{prop}'"

    # Reject CSS-wide keywords everywhere
    if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value in CSS_WIDE_KEYWORDS:
        return None, f"Palavra-chave '{stripped[0].lower_value}' não é permitida"

    # ---- Color & Background ----
    if prop in ("color", "background-color"):
        if len(stripped) != 1:
            return None, f"'{prop}' aceita apenas uma cor"
        c = _parse_color(stripped[0])
        return (c, None) if c is not None else (None, f"Cor inválida em '{prop}'")

    if prop == "background-image":
        layers = _split_top_level_commas(stripped)
        if layers is None or not layers:
            return None, "Valor inválido em background-image"
        if len(layers) > MAX_BG_LAYERS:
            return None, f"background-image aceita no máximo {MAX_BG_LAYERS} camadas"
        out_layers: list[str] = []
        for layer in layers:
            if len(layer) != 1:
                return None, "Cada camada de background-image deve ter um único valor"
            img, err = _parse_bg_image_layer(layer[0], ctx)
            if img is None:
                return None, err or "Valor inválido em background-image"
            out_layers.append(img)
        return ", ".join(out_layers), None

    if prop == "background":
        return _parse_background_shorthand(stripped, ctx)

    if prop == "background-position":
        layers = _split_top_level_commas(stripped)
        if layers is None or not layers or len(layers) > MAX_BG_LAYERS:
            return None, "Valor inválido ou excesso de camadas em background-position"
        out_pos: list[str] = []
        for layer in layers:
            p = _parse_bg_position_layer(layer)
            if p is None:
                return None, "Posição inválida em background-position"
            out_pos.append(p)
        return ", ".join(out_pos), None

    if prop in ("background-position-x", "background-position-y"):
        kw_set = _BG_POS_X_KEYWORDS if prop.endswith("-x") else _BG_POS_Y_KEYWORDS
        layers = _split_top_level_commas(stripped)
        if layers is None or not layers or len(layers) > MAX_BG_LAYERS:
            return None, f"Valor inválido em {prop}"
        out_axis: list[str] = []
        for layer in layers:
            if len(layer) != 1:
                return None, f"Valor inválido em {prop}"
            tok = layer[0]
            if tok.type == "ident" and tok.lower_value in kw_set:
                out_axis.append(tok.lower_value)
            else:
                ln = _parse_length(
                    tok,
                    min_px=-4096.0,
                    max_px=4096.0,
                    allow_em=True,
                    allow_percent=True,
                    min_percent=-1000.0,
                    max_percent=1000.0,
                )
                if ln is None:
                    return None, f"Medida inválida em {prop}"
                out_axis.append(ln[0])
        return ", ".join(out_axis), None

    if prop == "background-size":
        layers = _split_top_level_commas(stripped)
        if layers is None or not layers or len(layers) > MAX_BG_LAYERS:
            return None, "Valor inválido ou excesso de camadas em background-size"
        out_sizes: list[str] = []
        for layer in layers:
            sz = _parse_bg_size_layer(layer)
            if sz is None:
                return None, "Tamanho inválido em background-size"
            out_sizes.append(sz)
        return ", ".join(out_sizes), None

    if prop == "background-repeat":
        layers = _split_top_level_commas(stripped)
        if layers is None or not layers or len(layers) > MAX_BG_LAYERS:
            return None, "Valor inválido ou excesso de camadas em background-repeat"
        out_rep: list[str] = []
        for layer in layers:
            rp = _parse_bg_repeat_layer(layer)
            if rp is None:
                return None, "Repetição inválida em background-repeat"
            out_rep.append(rp)
        return ", ".join(out_rep), None

    # ---- Border ----
    if prop in ("border", "border-top", "border-right", "border-bottom", "border-left"):
        return _parse_border_shorthand(stripped)

    if prop == "border-color":
        if len(stripped) > 4:
            return None, "border-color aceita 1 a 4 cores"
        cols = [_parse_color(t) for t in stripped]
        if any(c is None for c in cols):
            return None, "Cor inválida em border-color"
        return " ".join(c for c in cols if c is not None), None

    if prop in ("border-top-color", "border-right-color", "border-bottom-color", "border-left-color"):
        if len(stripped) != 1:
            return None, f"{prop} aceita apenas 1 cor"
        c = _parse_color(stripped[0])
        return (c, None) if c is not None else (None, f"Cor inválida em {prop}")

    if prop == "border-style":
        if len(stripped) > 4:
            return None, "border-style aceita 1 a 4 estilos"
        if all(t.type == "ident" and t.lower_value in _BORDER_STYLES for t in stripped):
            return " ".join(t.lower_value for t in stripped), None
        return None, "Estilo inválido em border-style"

    if prop in ("border-top-style", "border-right-style", "border-bottom-style", "border-left-style"):
        if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value in _BORDER_STYLES:
            return stripped[0].lower_value, None
        return None, f"Estilo inválido em {prop}"

    if prop == "border-width":
        if len(stripped) > 4:
            return None, "border-width aceita 1 a 4 medidas"
        widths = [_parse_length(t, min_px=0.0, max_px=MAX_BORDER_WIDTH_PX, allow_em=True) for t in stripped]
        if any(w is None for w in widths):
            return None, f"border-width deve estar entre 0 e {int(MAX_BORDER_WIDTH_PX)}px"
        return " ".join(w[0] for w in widths if w is not None), None

    if prop in ("border-top-width", "border-right-width", "border-bottom-width", "border-left-width"):
        if len(stripped) != 1:
            return None, f"{prop} aceita 1 medida"
        w = _parse_length(stripped[0], min_px=0.0, max_px=MAX_BORDER_WIDTH_PX, allow_em=True)
        if w is None:
            return None, f"{prop} deve estar entre 0 e {int(MAX_BORDER_WIDTH_PX)}px"
        return w[0], None

    if prop == "border-radius":
        return _parse_border_radius(stripped, single_corner=False)

    if prop in (
        "border-top-left-radius",
        "border-top-right-radius",
        "border-bottom-right-radius",
        "border-bottom-left-radius",
    ):
        return _parse_border_radius(stripped, single_corner=True)

    if prop == "border-image":
        return _parse_border_image_shorthand(stripped, ctx)

    if prop == "border-image-source":
        if len(stripped) != 1:
            return None, "border-image-source aceita apenas 1 origem"
        return _parse_bg_image_layer(stripped[0], ctx)

    if prop == "border-image-slice":
        sl = _parse_border_image_slice(stripped)
        return (sl, None) if sl is not None else (None, "Valor inválido em border-image-slice")

    if prop == "border-image-width":
        bw = _parse_border_image_width(stripped)
        return (bw, None) if bw is not None else (None, "Valor inválido em border-image-width")

    if prop == "border-image-outset":
        bo = _parse_border_image_outset_zero(stripped)
        return (bo, None) if bo is not None else (None, "border-image-outset deve ser 0")

    if prop == "border-image-repeat":
        br = _parse_border_image_repeat(stripped)
        return (br, None) if br is not None else (None, "Valor inválido em border-image-repeat")

    # ---- Shadow ----
    if prop == "box-shadow":
        return _parse_box_shadow(stripped)

    if prop == "text-shadow":
        return _parse_text_shadow(stripped)

    # ---- Spacing ----
    if prop == "padding":
        if len(stripped) > 4:
            return None, "padding aceita 1 a 4 medidas"
        pads = [_parse_length(t, min_px=0.0, max_px=MAX_PADDING_PX, allow_em=True) for t in stripped]
        if any(p is None for p in pads):
            return None, f"padding deve estar entre 0 e {int(MAX_PADDING_PX)}px"
        return " ".join(p[0] for p in pads if p is not None), None

    if prop in ("padding-top", "padding-right", "padding-bottom", "padding-left"):
        if len(stripped) != 1:
            return None, f"{prop} aceita 1 medida"
        p = _parse_length(stripped[0], min_px=0.0, max_px=MAX_PADDING_PX, allow_em=True)
        if p is None:
            return None, f"{prop} deve estar entre 0 e {int(MAX_PADDING_PX)}px"
        return p[0], None

    # ---- Text ----
    if prop == "font-weight":
        if len(stripped) != 1:
            return None, "font-weight aceita 1 valor"
        tok = stripped[0]
        if tok.type == "ident" and tok.lower_value in ("normal", "bold"):
            return tok.lower_value, None
        if tok.type == "number":
            val = _check_finite_no_sci(tok)
            if val is not None and 100.0 <= val <= 900.0:
                return _fmt_num(val), None
        return None, "font-weight deve ser normal, bold ou número entre 100 e 900"

    if prop == "font-style":
        if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value in _FONT_STYLES:
            return stripped[0].lower_value, None
        return None, "font-style deve ser normal ou italic"

    if prop == "text-transform":
        if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value in _TEXT_TRANSFORMS:
            return stripped[0].lower_value, None
        return None, "Valor inválido em text-transform"

    if prop == "letter-spacing":
        if len(stripped) != 1:
            return None, "letter-spacing aceita 1 valor"
        tok = stripped[0]
        if tok.type == "ident" and tok.lower_value == "normal":
            return "normal", None
        ln = _parse_length(
            tok,
            min_px=MAX_LETTER_SPACING_MIN_EM * EM_TO_PX_ESTIMATE,
            max_px=MAX_LETTER_SPACING_MAX_EM * EM_TO_PX_ESTIMATE,
            allow_em=True,
            em_bounds=(MAX_LETTER_SPACING_MIN_EM, MAX_LETTER_SPACING_MAX_EM),
        )
        if ln is None:
            return None, "letter-spacing deve estar entre -0.02em e 0.1em"
        return ln[0], None

    # ---- Pseudo-element content ----
    if prop == "content":
        if not allow_content:
            return None, "content só é permitido em seletores com ::before ou ::after"
        if len(stripped) == 1 and stripped[0].type == "string" and stripped[0].value == "":
            return '""', None
        return None, 'content permite apenas string vazia ("")'

    # ---- Motion: transition ----
    if prop == "transition":
        val, err = _parse_transition_shorthand(stripped)
        if val is not None and val != "none":
            ctx.has_motion = True
        return val, err

    if prop == "transition-property":
        if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
            return "none", None
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_TRANSITION_ITEMS:
            return None, "Valor inválido em transition-property"
        props_out: list[str] = []
        for item in items:
            if len(item) != 1 or item[0].type != "ident" or item[0].lower_value not in ALLOWED_TRANSITION_PROPERTIES:
                return None, "Propriedade não permitida em transition-property"
            props_out.append(item[0].lower_value)
        ctx.has_motion = True
        return ", ".join(props_out), None

    if prop in ("transition-duration", "transition-delay"):
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_TRANSITION_ITEMS:
            return None, f"Valor inválido em {prop}"
        times_out: list[str] = []
        for item in items:
            if len(item) != 1:
                return None, f"Valor inválido em {prop}"
            tm = _parse_time_seconds(item[0], min_s=0.0, max_s=MAX_TRANSITION_SECONDS)
            if tm is None:
                return None, f"{prop} deve ser entre 0s e {int(MAX_TRANSITION_SECONDS)}s"
            times_out.append(tm[0])
        return ", ".join(times_out), None

    if prop == "transition-timing-function":
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_TRANSITION_ITEMS:
            return None, "Valor inválido em transition-timing-function"
        tfs: list[str] = []
        for item in items:
            if len(item) != 1:
                return None, "Valor inválido em transition-timing-function"
            tf = _parse_timing_function(item[0])
            if tf is None:
                return None, "Curva de tempo inválida em transition-timing-function"
            tfs.append(tf)
        return ", ".join(tfs), None

    # ---- Motion: animation ----
    if prop == "animation":
        val, err = _parse_animation_shorthand(stripped, ctx.keyframe_map)
        if val is not None and val != "none":
            ctx.has_motion = True
        return val, err

    if prop == "animation-name":
        if len(stripped) == 1 and stripped[0].type == "ident" and stripped[0].lower_value == "none":
            return "none", None
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_ANIMATION_ITEMS:
            return None, "Valor inválido em animation-name"
        names_out: list[str] = []
        for item in items:
            if len(item) != 1 or item[0].type != "ident":
                return None, "Nome de animação inválido em animation-name"
            mapped = ctx.keyframe_map.get(item[0].value)
            if mapped is None:
                return None, f"@keyframes '{item[0].value}' não foi definido neste CSS"
            names_out.append(mapped)
        return ", ".join(names_out), None

    if prop == "animation-duration":
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_ANIMATION_ITEMS:
            return None, "Valor inválido em animation-duration"
        durs: list[str] = []
        for item in items:
            if len(item) != 1:
                return None, "Valor inválido em animation-duration"
            tm = _parse_time_seconds(item[0], min_s=MIN_ANIMATION_SECONDS, max_s=MAX_ANIMATION_SECONDS)
            if tm is None:
                return None, f"animation-duration deve ser entre {int(MIN_ANIMATION_SECONDS)}s e {int(MAX_ANIMATION_SECONDS)}s"
            durs.append(tm[0])
        return ", ".join(durs), None

    if prop == "animation-delay":
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_ANIMATION_ITEMS:
            return None, "Valor inválido em animation-delay"
        dels: list[str] = []
        for item in items:
            if len(item) != 1:
                return None, "Valor inválido em animation-delay"
            tm = _parse_time_seconds(item[0], min_s=0.0, max_s=MAX_ANIMATION_SECONDS)
            if tm is None:
                return None, "Valor inválido em animation-delay"
            dels.append(tm[0])
        return ", ".join(dels), None

    if prop == "animation-timing-function":
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_ANIMATION_ITEMS:
            return None, "Valor inválido em animation-timing-function"
        tfs = []
        for item in items:
            if len(item) != 1:
                return None, "Valor inválido em animation-timing-function"
            tf = _parse_timing_function(item[0])
            if tf is None:
                return None, "Curva de tempo inválida em animation-timing-function"
            tfs.append(tf)
        return ", ".join(tfs), None

    if prop == "animation-iteration-count":
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_ANIMATION_ITEMS:
            return None, "Valor inválido em animation-iteration-count"
        counts: list[str] = []
        for item in items:
            if len(item) != 1:
                return None, "Valor inválido em animation-iteration-count"
            tok = item[0]
            if tok.type == "ident" and tok.lower_value == "infinite":
                counts.append("infinite")
            elif tok.type == "number":
                val = _check_finite_no_sci(tok)
                if val is None or val < 0.0 or val > 1000.0:
                    return None, "Contagem inválida em animation-iteration-count"
                counts.append(_fmt_num(val))
            else:
                return None, "Valor inválido em animation-iteration-count"
        return ", ".join(counts), None

    if prop == "animation-direction":
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_ANIMATION_ITEMS:
            return None, "Valor inválido em animation-direction"
        dirs = []
        for item in items:
            if len(item) != 1 or item[0].type != "ident" or item[0].lower_value not in _ANIMATION_DIRECTIONS:
                return None, "Direção inválida em animation-direction"
            dirs.append(item[0].lower_value)
        return ", ".join(dirs), None

    if prop == "animation-fill-mode":
        items = _split_top_level_commas(stripped)
        if items is None or not items or len(items) > MAX_ANIMATION_ITEMS:
            return None, "Valor inválido em animation-fill-mode"
        fills = []
        for item in items:
            if len(item) != 1 or item[0].type != "ident" or item[0].lower_value not in _ANIMATION_FILL_MODES:
                return None, "Modo inválido em animation-fill-mode"
            fills.append(item[0].lower_value)
        return ", ".join(fills), None

    return None, f"Propriedade '{prop}' não suportada"


def _parse_selector_list(
    prelude: list[Any],
    parts_index: Mapping[str, _PartSpec],
) -> tuple[list[_ParsedSelector], list[tuple[str, str]]]:
    """Parse a rule prelude into allowed ``orin-<part>`` selectors and rejected snippets."""
    if _has_parse_error(prelude):
        return [], [(_safe_serialize(prelude), "Erro de sintaxe no seletor")]

    # Split by top-level commas preserving whitespace inside each selector
    raw_selectors: list[list[Any]] = []
    cur: list[Any] = []
    for tok in prelude:
        if tok.type == "comment":
            continue
        if tok.type == "literal" and tok.value == ",":
            raw_selectors.append(cur)
            cur = []
        else:
            cur.append(tok)
    raw_selectors.append(cur)

    if len(raw_selectors) > MAX_SELECTORS_PER_RULE:
        return [], [
            (
                _safe_serialize(prelude),
                f"Seletor excede o limite de {MAX_SELECTORS_PER_RULE} itens por regra",
            )
        ]

    valid: list[_ParsedSelector] = []
    rejected: list[tuple[str, str]] = []

    for sel_toks in raw_selectors:
        # Trim leading/trailing whitespace
        start = 0
        end = len(sel_toks)
        while start < end and sel_toks[start].type == "whitespace":
            start += 1
        while end > start and sel_toks[end - 1].type == "whitespace":
            end -= 1
        trimmed = sel_toks[start:end]
        if not trimmed:
            rejected.append(("", "Seletor vazio"))
            continue

        parsed, reason = _parse_single_selector(trimmed, parts_index)
        if parsed is None:
            rejected.append((_safe_serialize(trimmed), reason or "Seletor não permitido"))
        else:
            valid.append(parsed)

    return valid, rejected


def _parse_single_selector(
    tokens: list[Any],
    parts_index: Mapping[str, _PartSpec],
) -> tuple[_ParsedSelector | None, str | None]:
    # Split into descendant segments separated ONLY by whitespace
    raw_segments: list[list[Any]] = []
    cur: list[Any] = []
    for tok in tokens:
        if tok.type == "whitespace":
            if cur:
                raw_segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        raw_segments.append(cur)

    if not raw_segments:
        return None, "Seletor vazio"
    if len(raw_segments) > MAX_SELECTOR_CHAIN:
        return None, f"Descendência limitada a {MAX_SELECTOR_CHAIN} peças por seletor"

    segments: list[_SelectorSegment] = []
    for seg_idx, seg in enumerate(raw_segments):
        is_last = seg_idx == len(raw_segments) - 1
        if seg[0].type != "ident":
            return None, "Seletor deve usar apenas nomes públicos orin-<peça>"
        ident = seg[0].value
        if not ident.startswith("orin-"):
            return None, f"Seletor '{ident}' não é uma peça pública orin-<peça>"
        part_name = ident[len("orin-") :]
        if part_name not in parts_index:
            return None, f"Peça desconhecida: '{ident}'"

        pseudo_classes: list[str] = []
        seen_pc: set[str] = set()
        pseudo_element: str | None = None

        i = 1
        n = len(seg)
        while i < n:
            tok = seg[i]
            if tok.type != "literal" or tok.value != ":":
                return None, "Apenas pseudo-classes/elementos permitidos podem seguir orin-<peça>"
            if i + 1 >= n:
                return None, "Pseudo-seletor incompleto"
            if seg[i + 1].type == "literal" and seg[i + 1].value == ":":
                # Pseudo-element ::before / ::after
                if not is_last:
                    return None, "Pseudo-elemento só é permitido no final do seletor"
                if pseudo_element is not None:
                    return None, "Apenas um pseudo-elemento é permitido por seletor"
                if i + 2 >= n or seg[i + 2].type != "ident":
                    return None, "Pseudo-elemento inválido"
                pe_name = seg[i + 2].lower_value
                if pe_name not in ALLOWED_PSEUDO_ELEMENTS:
                    return None, f"Pseudo-elemento ::{pe_name} não permitido"
                pseudo_element = pe_name
                i += 3
                if i != n:
                    return None, "Nada pode seguir ::before ou ::after"
            elif seg[i + 1].type == "ident":
                if pseudo_element is not None:
                    return None, "Pseudo-classe não pode seguir pseudo-elemento"
                pc_name = seg[i + 1].lower_value
                if pc_name not in ALLOWED_PSEUDO_CLASSES:
                    return None, f"Pseudo-classe :{pc_name} não permitida"
                if pc_name not in seen_pc:
                    seen_pc.add(pc_name)
                    pseudo_classes.append(pc_name)
                i += 2
            else:
                return None, "Pseudo-funções (:has, :is, :not, etc.) não são permitidas"

        segments.append(
            _SelectorSegment(
                part_name=part_name,
                pseudo_classes=tuple(pseudo_classes),
                pseudo_element=pseudo_element,
            )
        )

    return _ParsedSelector(segments=tuple(segments)), None


def _translate_selector(
    selector: _ParsedSelector,
    parts_index: Mapping[str, _PartSpec],
) -> str:
    prefix = "html" + ("[data-custom-theme]" * CUSTOM_THEME_ATTR_REPEATS)
    translated_segments: list[str] = []
    for seg in selector.segments:
        spec = parts_index[seg.part_name]
        targets = ", ".join(spec.selectors)
        has_disabled = "disabled" in seg.pseudo_classes
        preserved = spec.preserved_without_disabled if has_disabled else spec.preserved_all
        exclusions = ["[data-orin-protected]", "[data-orin-protected] *", *preserved]
        excl_clause = f":not(:where({', '.join(exclusions)}))"
        pc_clause = "".join(f":{pc}" for pc in seg.pseudo_classes)
        pe_clause = f"::{seg.pseudo_element}" if seg.pseudo_element else ""
        translated_segments.append(f":where({targets}){excl_clause}{pc_clause}{pe_clause}")
    return f"{prefix} " + " ".join(translated_segments)


def _parse_keyframe_stop_prelude(prelude: list[Any]) -> str | None:
    if _exceeds_token_nesting_depth(prelude) or _has_parse_error(prelude):
        return None
    parts = _split_top_level_commas(prelude)
    if parts is None or not parts or len(parts) > 10:
        return None
    out: list[str] = []
    for p in parts:
        if len(p) != 1:
            return None
        tok = p[0]
        if tok.type == "ident" and tok.lower_value in ("from", "to"):
            out.append(tok.lower_value)
        elif tok.type == "percentage":
            val = _check_finite_no_sci(tok)
            if val is None:
                return None
            matched = next((k for k in _ALLOWED_KEYFRAME_PERCENTAGES if abs(val - k) < 1e-9), None)
            if matched is None:
                return None
            out.append(f"{int(matched)}%")
        else:
            return None
    return ", ".join(out)


def _build_fixed_guards(
    parts_index: Mapping[str, _PartSpec],
    *,
    include_reduced_motion: bool,
    affected_parts: set[str],
) -> str:
    """Generate final fixed guard rules that free CSS can never override."""
    prefix = "html" + ("[data-custom-theme]" * FIXED_GUARD_ATTR_REPEATS)
    protected_excl = ":not(:where([data-orin-protected], [data-orin-protected] *))"

    blocks: list[str] = [FIXED_GUARD_MARKER]

    # 1. Reduced-motion guard (OS prefers-reduced-motion + Orin reduce-motion preference)
    if include_reduced_motion and affected_parts:
        motion_selectors: list[str] = []
        seen_m: set[str] = set()
        for pname in sorted(affected_parts):
            spec = parts_index.get(pname)
            if spec is None:
                continue
            for sel in spec.selectors:
                if sel not in seen_m:
                    seen_m.add(sel)
                    motion_selectors.append(sel)
        if motion_selectors:
            target_where = f":where({', '.join(motion_selectors)}){protected_excl}"
            media_targets = ",\n  ".join(
                (
                    f"{prefix} {target_where}",
                    f"{prefix} {target_where}::before",
                    f"{prefix} {target_where}::after",
                )
            )
            blocks.append(
                f"@media (prefers-reduced-motion: reduce) {{\n"
                f"  {media_targets} {{\n"
                f"    animation: none;\n"
                f"    transition: none;\n"
                f"  }}\n"
                f"}}"
            )
            pref_targets = ",\n".join(
                (
                    f'{prefix}[data-reduce-motion="true"] {target_where}',
                    f'{prefix}[data-reduce-motion="true"] {target_where}::before',
                    f'{prefix}[data-reduce-motion="true"] {target_where}::after',
                    f"{prefix} body.reduce-motion {target_where}",
                    f"{prefix} body.reduce-motion {target_where}::before",
                    f"{prefix} body.reduce-motion {target_where}::after",
                )
            )
            blocks.append(
                f"{pref_targets} {{\n"
                f"  animation: none;\n"
                f"  transition: none;\n"
                f"}}"
            )

    # 2. Focus-visible ring guard across all parts (Spec Section 9.2)
    all_part_selectors: list[str] = []
    seen_all: set[str] = set()
    for pname in sorted(parts_index.keys()):
        for sel in parts_index[pname].selectors:
            if sel not in seen_all:
                seen_all.add(sel)
                all_part_selectors.append(sel)
    blocks.append(
        f"{prefix} :where({', '.join(all_part_selectors)}){protected_excl}:focus-visible {{\n"
        f"  outline: 2px solid var(--orin-accent, currentColor);\n"
        f"  outline-offset: 2px;\n"
        f"}}"
    )

    # 3. Enhanced tool-card contrast guard (Spec Section 9.2 / comfortUi.css:136-275)
    enh = f'{prefix}[data-chat-contrast="enhanced"]'
    blocks.append(
        f"{enh} :where(.code-tool-call-block, .code-tool-batch, .activity-card--tool){protected_excl} {{\n"
        f"  background: var(--orin-surface-0);\n"
        f"  border: var(--orin-border-w) solid var(--orin-border);\n"
        f"  border-left: 3px solid var(--orin-border-strong);\n"
        f"  border-radius: var(--orin-r-9);\n"
        f"  box-shadow: none;\n"
        f"}}"
    )
    blocks.append(
        f"{enh} :where(.code-tool-call-block, .code-tool-batch, .activity-card--tool){protected_excl}:hover {{\n"
        f"  border-color: var(--orin-border-strong);\n"
        f"}}"
    )
    blocks.append(
        f'{enh} :where(.code-tool-call-block[data-tool-group="exec"], .code-tool-batch[data-tool-group="exec"], .activity-card--tool[data-tool-group="exec"]){protected_excl} {{\n'
        f"  border-left-color: var(--orin-success);\n"
        f"}}"
    )
    blocks.append(
        f'{enh} :where(.code-tool-call-block[data-tool-group="read"], .code-tool-batch[data-tool-group="read"], .activity-card--tool[data-tool-group="read"]){protected_excl} {{\n'
        f"  border-left-color: var(--orin-info);\n"
        f"}}"
    )
    blocks.append(
        f'{enh} :where(.code-tool-call-block[data-tool-group="edit"], .code-tool-batch[data-tool-group="edit"], .activity-card--tool[data-tool-group="edit"]){protected_excl} {{\n'
        f"  border-left-color: var(--orin-accent);\n"
        f"}}"
    )
    blocks.append(
        f'{enh} :where(.code-tool-call-block[data-tool-group="subagent"], .code-tool-batch[data-tool-group="subagent"], .activity-card--tool[data-tool-group="subagent"]){protected_excl} {{\n'
        f"  border-left-color: var(--orin-accent-strong);\n"
        f"}}"
    )
    blocks.append(
        f'{enh} :where(.code-tool-call-block[data-status="running"], .code-tool-batch[data-running="true"], .activity-card--tool[data-running="true"], .activity-card--tool[data-state="waiting_tool"]){protected_excl} {{\n'
        f"  border-color: var(--orin-warn-border);\n"
        f"  border-left-color: var(--orin-warn);\n"
        f"}}"
    )
    blocks.append(
        f'{enh} :where(.code-tool-call-block[data-status="failed"]:not([data-event-type="process.exited"]), .activity-card--tool[data-state="failed"]:not([data-event-type="process.exited"])){protected_excl} {{\n'
        f"  border-color: var(--orin-warn-border);\n"
        f"  border-left-color: var(--orin-warn);\n"
        f"  background: linear-gradient(90deg, var(--orin-warn-bg) 0%, var(--orin-surface-0) 32%);\n"
        f"}}"
    )
    blocks.append(
        f'{enh} :where(.code-tool-call-block[data-event-type="process.exited"]){protected_excl} {{\n'
        f"  background: var(--orin-surface-translucent);\n"
        f"  border: var(--orin-border-w) solid var(--orin-border-subtle);\n"
        f"  border-left: 2px solid var(--orin-border-strong);\n"
        f"  box-shadow: none;\n"
        f"}}"
    )

    return "\n\n".join(blocks)


def filter_theme_css(
    css: str | bytes | None,
    theme_id: str,
    *,
    etag: str | None = None,
    assets: Mapping[str, Mapping[str, Any] | str] | None = None,
    asset_url_prefix: str = "/v1/themes",
) -> CssFilterResult:
    """Filter free-form theme CSS using a strict allowlist and regenerate safe CSS.

    ``tinycss2`` is imported lazily on first invocation so API startup stays fast.
    """
    if not isinstance(theme_id, str) or not _THEME_ID_RE.fullmatch(theme_id):
        raise ValueError(f"Invalid theme_id for CSS filter: {theme_id!r}")

    # Normalize & pre-validate size / encoding / NUL bytes before parsing
    if css is None:
        text = ""
    elif isinstance(css, (bytes, bytearray)):
        if len(css) > MAX_THEME_CSS_BYTES:
            item = CssRemovedItem(
                line=1,
                snippet="",
                reason=f"CSS excede o limite de {MAX_THEME_CSS_BYTES // 1024} KB",
                code="size_limit_exceeded",
            )
            return CssFilterResult(
                ok=False,
                css="",
                css_sha256=None,
                affected_parts=(),
                removed=(item,),
                referenced_assets=(),
                totals=CssFilterTotals(0, 0, 0, 0, 1, 0, 0),
                problems=({"path": "css", "message": item.reason},),
                warnings=(item.reason,),
            )
        try:
            text = css.decode("utf-8")
        except UnicodeDecodeError:
            item = CssRemovedItem(
                line=1,
                snippet="",
                reason="CSS não é UTF-8 válido",
                code="invalid_utf8",
            )
            return CssFilterResult(
                ok=False,
                css="",
                css_sha256=None,
                affected_parts=(),
                removed=(item,),
                referenced_assets=(),
                totals=CssFilterTotals(0, 0, 0, 0, 1, 0, 0),
                problems=({"path": "css", "message": item.reason},),
                warnings=(item.reason,),
            )
    elif isinstance(css, str):
        try:
            raw_bytes = css.encode("utf-8")
        except UnicodeEncodeError:
            item = CssRemovedItem(
                line=1,
                snippet="",
                reason="CSS contém caracteres Unicode inválidos",
                code="invalid_utf8",
            )
            return CssFilterResult(
                ok=False,
                css="",
                css_sha256=None,
                affected_parts=(),
                removed=(item,),
                referenced_assets=(),
                totals=CssFilterTotals(0, 0, 0, 0, 1, 0, 0),
                problems=({"path": "css", "message": item.reason},),
                warnings=(item.reason,),
            )
        if len(raw_bytes) > MAX_THEME_CSS_BYTES:
            item = CssRemovedItem(
                line=1,
                snippet="",
                reason=f"CSS excede o limite de {MAX_THEME_CSS_BYTES // 1024} KB",
                code="size_limit_exceeded",
            )
            return CssFilterResult(
                ok=False,
                css="",
                css_sha256=None,
                affected_parts=(),
                removed=(item,),
                referenced_assets=(),
                totals=CssFilterTotals(0, 0, 0, 0, 1, 0, 0),
                problems=({"path": "css", "message": item.reason},),
                warnings=(item.reason,),
            )
        text = css
    else:
        item = CssRemovedItem(
            line=1,
            snippet="",
            reason="CSS deve ser texto",
            code="invalid_type",
        )
        return CssFilterResult(
            ok=False,
            css="",
            css_sha256=None,
            affected_parts=(),
            removed=(item,),
            referenced_assets=(),
            totals=CssFilterTotals(0, 0, 0, 0, 1, 0, 0),
            problems=({"path": "css", "message": item.reason},),
            warnings=(item.reason,),
        )

    if "\x00" in text:
        item = CssRemovedItem(
            line=1,
            snippet="",
            reason="CSS não pode conter bytes NUL",
            code="nul_byte",
        )
        return CssFilterResult(
            ok=False,
            css="",
            css_sha256=None,
            affected_parts=(),
            removed=(item,),
            referenced_assets=(),
            totals=CssFilterTotals(0, 0, 0, 0, 1, 0, 0),
            problems=({"path": "css", "message": item.reason},),
            warnings=(item.reason,),
        )

    css_sha256 = compute_css_sha256(text)
    if not text.strip():
        return CssFilterResult(
            ok=True,
            css="",
            css_sha256=css_sha256,
            affected_parts=(),
            removed=(),
            referenced_assets=(),
            totals=CssFilterTotals(0, 0, 0, 0, 0, 0, 0),
            problems=(),
            warnings=(),
        )

    tcss = _tinycss2()
    parts_index = _load_parts_index()

    ns_seed = f"{theme_id}:{etag or css_sha256 or ''}".encode("utf-8")
    kf_ns = hashlib.sha256(ns_seed).hexdigest()[:8]
    ctx = _FilterContext(
        theme_id=theme_id,
        assets=assets,
        asset_url_prefix=asset_url_prefix,
        keyframe_namespace=kf_ns,
    )

    try:
        rules = tcss.parse_stylesheet(text, skip_comments=True, skip_whitespace=True)
    except RecursionError:
        item = CssRemovedItem(
            line=1,
            snippet="",
            reason="Aninhamento excessivo no CSS",
            code="nesting_depth_exceeded",
        )
        return CssFilterResult(
            ok=False,
            css="",
            css_sha256=css_sha256,
            affected_parts=(),
            removed=(item,),
            referenced_assets=(),
            totals=CssFilterTotals(0, 0, 0, 0, 1, 0, 0),
            problems=({"path": "css", "message": item.reason},),
            warnings=(f"Linha 1: {item.reason}",),
        )

    ok = True
    rule_limit_hit = False
    output_limit_hit = False
    emitted_bytes = 0
    if len(rules) > MAX_CSS_RULES:
        ok = False
        rule_limit_hit = True
        overflow_line = getattr(rules[MAX_CSS_RULES], "source_line", 1)
        ctx.record_removed(
            overflow_line,
            f"({len(rules)} regras no total)",
            f"CSS excede o limite de {MAX_CSS_RULES} regras",
            "rule_limit_exceeded",
        )
        rules = rules[:MAX_CSS_RULES]

    rules_in = len(rules)
    declarations_in = 0
    declarations_out = 0
    keyframes_in = 0
    keyframes_out = 0

    # Pass 1: Process @keyframes so rules can reference keyframes declared anywhere in the stylesheet.
    emitted_keyframes: list[str] = []
    qualified_rules: list[Any] = []

    for rule in rules:
        if rule.type == "error":
            ctx.record_removed(
                rule.source_line,
                _safe_serialize([rule]),
                "Erro de sintaxe CSS",
                "syntax_error",
            )
            continue

        if rule.type == "at-rule":
            kw = rule.lower_at_keyword
            if kw != "keyframes":
                ctx.record_removed(
                    rule.source_line,
                    f"@{kw} {_safe_serialize(rule.prelude)}",
                    f"Regra @{kw} não é permitida",
                    "disallowed_at_rule",
                )
                continue

            keyframes_in += 1
            if keyframes_out >= MAX_KEYFRAMES:
                ctx.record_removed(
                    rule.source_line,
                    f"@keyframes {_safe_serialize(rule.prelude)}",
                    f"Limite de {MAX_KEYFRAMES} blocos @keyframes excedido",
                    "keyframe_limit_exceeded",
                )
                continue

            prelude_toks = _strip_ws(rule.prelude)
            if (
                len(prelude_toks) != 1
                or prelude_toks[0].type != "ident"
                or not _KEYFRAME_NAME_RE.fullmatch(prelude_toks[0].value)
                or prelude_toks[0].lower_value in _RESERVED_KEYFRAME_NAMES
                or rule.content is None
            ):
                ctx.record_removed(
                    rule.source_line,
                    f"@keyframes {_safe_serialize(rule.prelude)}",
                    "Nome ou corpo de @keyframes inválido",
                    "invalid_keyframe",
                )
                continue

            orig_name = prelude_toks[0].value
            safe_suffix = re.sub(r"[^a-zA-Z0-9_-]+", "-", orig_name).strip("-") or "anim"
            rewritten_name = f"orin-kf-{ctx.keyframe_namespace}-{safe_suffix}"

            try:
                stop_rules = tcss.parse_rule_list(rule.content, skip_comments=True, skip_whitespace=True)
            except RecursionError:
                ctx.record_removed(
                    rule.source_line,
                    f"@keyframes {orig_name}",
                    "Aninhamento excessivo dentro de @keyframes",
                    "nesting_depth_exceeded",
                )
                continue
            if len(stop_rules) > MAX_KEYFRAME_STOPS:
                ctx.record_removed(
                    rule.source_line,
                    f"@keyframes {orig_name}",
                    f"@keyframes excede o limite de {MAX_KEYFRAME_STOPS} paradas",
                    "keyframe_stop_limit",
                )
                stop_rules = stop_rules[:MAX_KEYFRAME_STOPS]

            rendered_stops: list[str] = []
            for stop in stop_rules:
                if stop.type != "qualified-rule":
                    ctx.record_removed(
                        stop.source_line,
                        _safe_serialize([stop]),
                        "Item não permitido dentro de @keyframes",
                        "invalid_keyframe_stop",
                    )
                    continue
                stop_sel = _parse_keyframe_stop_prelude(stop.prelude)
                if stop_sel is None:
                    ctx.record_removed(
                        stop.source_line,
                        _safe_serialize(stop.prelude),
                        "Parada de @keyframes inválida (use from, to ou múltiplos de 25%: 0%, 25%, 50%, 75%, 100%)",
                        "invalid_keyframe_stop",
                    )
                    continue
                try:
                    stop_items = tcss.parse_declaration_list(stop.content, skip_comments=True, skip_whitespace=True)
                except RecursionError:
                    ctx.record_removed(
                        stop.source_line,
                        stop_sel,
                        "Aninhamento excessivo dentro de @keyframes",
                        "nesting_depth_exceeded",
                    )
                    continue
                stop_decls: list[str] = []
                for item in stop_items:
                    if item.type != "declaration":
                        ctx.record_removed(
                            item.source_line,
                            _safe_serialize([item]),
                            "Declaração inválida dentro de @keyframes",
                            "syntax_error",
                        )
                        continue
                    declarations_in += 1
                    if item.important:
                        ctx.record_removed(
                            item.source_line,
                            f"{item.lower_name}: {_safe_serialize(item.value)} !important",
                            "!important não é permitido",
                            "important_disallowed",
                        )
                        continue
                    ctx.begin_decl()
                    val_out, err = _validate_declaration(
                        item.lower_name,
                        item.value,
                        ctx=ctx,
                        in_keyframe=True,
                        allow_content=False,
                    )
                    if val_out is None:
                        ctx.rollback_decl()
                        ctx.record_removed(
                            item.source_line,
                            f"{item.lower_name}: {_safe_serialize(item.value)}",
                            err or "Propriedade não permitida em @keyframes",
                            "disallowed_keyframe_declaration",
                        )
                        continue
                    ctx.commit_decl()
                    declarations_out += 1
                    stop_decls.append(f"    {item.lower_name}: {val_out};")
                if stop_decls:
                    rendered_stops.append(f"  {stop_sel} {{\n" + "\n".join(stop_decls) + "\n  }")

            if rendered_stops:
                kf_block = f"@keyframes {rewritten_name} {{\n" + "\n".join(rendered_stops) + "\n}"
                kf_size = len(kf_block.encode("utf-8")) + 2
                if emitted_bytes + kf_size > MAX_OUTPUT_CSS_BYTES:
                    ok = False
                    output_limit_hit = True
                    ctx.record_removed(
                        rule.source_line,
                        f"@keyframes {orig_name}",
                        "CSS gerado excede o limite de 1 MB",
                        "output_size_limit_exceeded",
                    )
                    break
                ctx.keyframe_map[orig_name] = rewritten_name
                emitted_keyframes.append(kf_block)
                emitted_bytes += kf_size
                keyframes_out += 1
            else:
                ctx.record_removed(
                    rule.source_line,
                    f"@keyframes {orig_name}",
                    "@keyframes descartado por não conter declarações permitidas",
                    "empty_keyframe",
                )
            continue

        if rule.type == "qualified-rule":
            qualified_rules.append(rule)

    # Pass 2: Process qualified style rules
    emitted_rules: list[str] = []
    affected_parts: set[str] = set()

    for rule in qualified_rules:
        if output_limit_hit:
            break
        valid_selectors, rejected_selectors = _parse_selector_list(rule.prelude, parts_index)
        for bad_sel, reason in rejected_selectors:
            ctx.record_removed(rule.source_line, bad_sel, reason, "disallowed_selector")
        if not valid_selectors:
            continue

        allow_content = all(sel.has_pseudo_element for sel in valid_selectors)
        allow_box_inflation = not any(
            sel.has_pseudo_element or sel.target_part == "app" for sel in valid_selectors
        )
        try:
            raw_items = tcss.parse_declaration_list(rule.content, skip_comments=True, skip_whitespace=True)
        except RecursionError:
            ctx.record_removed(
                rule.source_line,
                _safe_serialize(rule.prelude),
                "Aninhamento excessivo na regra CSS",
                "nesting_depth_exceeded",
            )
            continue

        if len(raw_items) > MAX_DECLARATIONS_PER_RULE:
            ctx.record_removed(
                rule.source_line,
                _safe_serialize(rule.prelude),
                f"Regra excede o limite de {MAX_DECLARATIONS_PER_RULE} declarações",
                "declaration_limit_exceeded",
            )
            raw_items = raw_items[:MAX_DECLARATIONS_PER_RULE]

        # Collect validated declarations for this rule; track animation-name vs animation-duration pairing
        rule_decls: list[tuple[str, str, int, str]] = []
        has_valid_anim_duration = False

        for item in raw_items:
            if item.type == "qualified-rule":
                ctx.record_removed(
                    item.source_line,
                    _safe_serialize(item.prelude),
                    "Aninhamento de regras CSS não é permitido",
                    "nested_rule_disallowed",
                )
                continue
            if item.type == "at-rule":
                ctx.record_removed(
                    item.source_line,
                    f"@{item.lower_at_keyword}",
                    "Regras @ aninhadas não são permitidas",
                    "nested_rule_disallowed",
                )
                continue
            if item.type != "declaration":
                ctx.record_removed(
                    item.source_line,
                    _safe_serialize([item]),
                    "Erro de sintaxe na declaração",
                    "syntax_error",
                )
                continue

            declarations_in += 1
            prop = item.lower_name
            raw_snippet = f"{prop}: {_safe_serialize(item.value)}"
            if item.important:
                ctx.record_removed(
                    item.source_line,
                    f"{raw_snippet} !important",
                    "!important não é permitido",
                    "important_disallowed",
                )
                continue

            ctx.begin_decl()
            val_out, err = _validate_declaration(
                prop,
                item.value,
                ctx=ctx,
                in_keyframe=False,
                allow_content=allow_content,
                allow_box_inflation=allow_box_inflation,
            )
            if val_out is None:
                ctx.rollback_decl()
                code = "disallowed_property" if prop not in ALLOWED_PROPERTIES else "disallowed_value"
                ctx.record_removed(
                    item.source_line,
                    raw_snippet,
                    err or "Declaração não permitida",
                    code,
                )
                continue

            ctx.commit_decl()
            if prop == "animation-duration":
                has_valid_anim_duration = True
            rule_decls.append((prop, val_out, item.source_line, raw_snippet))

        # Enforce min 1s duration pairing for animation-name longhand
        final_rule_decls: list[str] = []
        for prop, val_out, dline, rsnip in rule_decls:
            if prop == "animation-name" and val_out != "none" and not has_valid_anim_duration:
                ctx.record_removed(
                    dline,
                    rsnip,
                    f"animation-name exige animation-duration explícita de pelo menos {int(MIN_ANIMATION_SECONDS)}s na mesma regra",
                    "disallowed_value",
                )
                continue
            if prop == "animation-name" and val_out != "none":
                ctx.has_motion = True
            declarations_out += 1
            final_rule_decls.append(f"  {prop}: {val_out};")

        if not final_rule_decls:
            continue

        translated_sels = [_translate_selector(sel, parts_index) for sel in valid_selectors]
        rule_block = ",\n".join(translated_sels) + " {\n" + "\n".join(final_rule_decls) + "\n}"
        rule_size = len(rule_block.encode("utf-8")) + 2
        if emitted_bytes + rule_size > MAX_OUTPUT_CSS_BYTES:
            ok = False
            output_limit_hit = True
            ctx.record_removed(
                rule.source_line,
                _safe_serialize(rule.prelude),
                "CSS gerado excede o limite de 1 MB",
                "output_size_limit_exceeded",
            )
            break

        for sel in valid_selectors:
            affected_parts.update(sel.parts)

        emitted_rules.append(rule_block)
        emitted_bytes += rule_size

    # Assemble final stylesheet ONLY when at least one style rule survived and output stayed within cap
    if output_limit_hit:
        final_css = ""
        emitted_rules.clear()
        keyframes_out = 0
    elif emitted_rules:
        sections: list[str] = []
        if emitted_keyframes:
            sections.append("\n\n".join(emitted_keyframes))
        sections.append("\n\n".join(emitted_rules))
        sections.append(
            _build_fixed_guards(
                parts_index,
                include_reduced_motion=ctx.has_motion,
                affected_parts=affected_parts,
            )
        )
        final_css = "\n\n".join(sections) + "\n"
        if len(final_css.encode("utf-8")) > MAX_OUTPUT_CSS_BYTES:
            ok = False
            output_limit_hit = True
            ctx.record_removed(
                1,
                "",
                "CSS gerado excede o limite de 1 MB",
                "output_size_limit_exceeded",
            )
            final_css = ""
            emitted_rules.clear()
            keyframes_out = 0
    else:
        final_css = ""
        keyframes_out = 0

    problems: list[dict[str, str]] = []
    warnings: list[str] = []
    if rule_limit_hit:
        problems.append({"path": "css", "message": f"CSS excede o limite de {MAX_CSS_RULES} regras"})
    if output_limit_hit:
        problems.append({"path": "css", "message": "CSS gerado excede o limite de 1 MB (1024 KB)"})
    for item in ctx.removed:
        warnings.append(f"Linha {item.line}: {item.reason}")

    totals = CssFilterTotals(
        rules_in=rules_in,
        rules_out=len(emitted_rules),
        declarations_in=declarations_in,
        declarations_out=declarations_out,
        removed=len(ctx.removed),
        keyframes_in=keyframes_in,
        keyframes_out=keyframes_out,
    )

    return CssFilterResult(
        ok=ok,
        css=final_css,
        css_sha256=css_sha256,
        affected_parts=tuple(sorted(affected_parts)),
        removed=tuple(ctx.removed),
        referenced_assets=tuple(sorted(ctx.referenced_assets)),
        totals=totals,
        problems=tuple(problems),
        warnings=tuple(warnings),
    )


def compute_filtered_css_etag(theme_id: str, css_sha256: str, filtered_css: str) -> str:
    """Compute a deterministic HTTP ETag for a served filtered stylesheet."""
    h = hashlib.sha256()
    h.update(f"orin-css-v{CSS_FILTER_VERSION}:{theme_id}:{css_sha256}:".encode("utf-8"))
    h.update(filtered_css.encode("utf-8"))
    return h.hexdigest()


__all__ = [
    "ALLOWED_KEYFRAME_PROPERTIES",
    "ALLOWED_PROPERTIES",
    "ALLOWED_PSEUDO_CLASSES",
    "ALLOWED_PSEUDO_ELEMENTS",
    "ALLOWED_TRANSITION_PROPERTIES",
    "APP_MAX_PART_SPECIFICITY",
    "CSS_FILTER_VERSION",
    "CUSTOM_THEME_ATTR_REPEATS",
    "FIXED_GUARD_ATTR_REPEATS",
    "FIXED_GUARD_MARKER",
    "MAX_CSS_RULES",
    "MAX_OUTPUT_CSS_BYTES",
    "MAX_TOKEN_NESTING_DEPTH",
    "CssFilterResult",
    "CssFilterTotals",
    "CssRemovedItem",
    "compute_filtered_css_etag",
    "filter_theme_css",
]
