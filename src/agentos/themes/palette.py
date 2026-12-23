"""Deterministic image palette extraction for custom themes (Pacote 4C).

Extracts WCAG 2.1 AA-compliant (`>= 4.5:1`) dark and light palettes
(`background`, `surface`, `text`, `accent`) from an image using Pillow.

Pillow is imported lazily inside the extraction function so importing this
module (or booting the API) never pulls `PIL` or `numpy`.
"""
from __future__ import annotations

import io
import math
import warnings

from .assets import MAX_IMAGE_BYTES, MAX_IMAGE_DIMENSION
from .models import ThemeAssetError

_SAMPLE_SIZE = 64
_MIN_ALPHA = 32
_TARGET_CONTRAST = 4.65  # slight margin above 4.5 to survive 8-bit sRGB rounding
_DEFAULT_DARK_HUE = 250.0  # neutral cool indigo fallback for transparent/achromatic images
_DEFAULT_ACCENT_HUE = 258.0


def _srgb_channel_to_linear(c: float) -> float:
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _linear_channel_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    if c <= 0.0031308:
        return 12.92 * c
    return 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _parse_hex(color: str) -> tuple[int, int, int]:
    cleaned = color.strip().lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"Expected #rrggbb hex color, got {color!r}")
    return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))


def _format_hex(rgb: tuple[int, int, int]) -> str:
    r, g, b = (max(0, min(255, int(round(v)))) for v in rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """WCAG 2.1 relative luminance for an 8-bit sRGB triple."""
    rl = _srgb_channel_to_linear(rgb[0] / 255.0)
    gl = _srgb_channel_to_linear(rgb[1] / 255.0)
    bl = _srgb_channel_to_linear(rgb[2] / 255.0)
    return 0.2126 * rl + 0.7152 * gl + 0.0722 * bl


def contrast_ratio(color_a: str | tuple[int, int, int], color_b: str | tuple[int, int, int]) -> float:
    """WCAG 2.1 contrast ratio between two sRGB colors (`#rrggbb` or `(r, g, b)`)."""
    rgb_a = _parse_hex(color_a) if isinstance(color_a, str) else color_a
    rgb_b = _parse_hex(color_b) if isinstance(color_b, str) else color_b
    la = relative_luminance(rgb_a)
    lb = relative_luminance(rgb_b)
    lighter = max(la, lb)
    darker = min(la, lb)
    return (lighter + 0.05) / (darker + 0.05)


def _rgb_to_oklch(rgb: tuple[float, float, float]) -> tuple[float, float, float]:
    """Convert sRGB (0..255) to OKLCH (L in 0..1, C >= 0, H in 0..360)."""
    r = _srgb_channel_to_linear(max(0.0, min(1.0, rgb[0] / 255.0)))
    g = _srgb_channel_to_linear(max(0.0, min(1.0, rgb[1] / 255.0)))
    b = _srgb_channel_to_linear(max(0.0, min(1.0, rgb[2] / 255.0)))

    l_cone = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_cone = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_cone = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b

    l_c = math.copysign(abs(l_cone) ** (1.0 / 3.0), l_cone)
    m_c = math.copysign(abs(m_cone) ** (1.0 / 3.0), m_cone)
    s_c = math.copysign(abs(s_cone) ** (1.0 / 3.0), s_cone)

    lightness = 0.2104542553 * l_c + 0.7936177850 * m_c - 0.0040720468 * s_c
    a_val = 1.9779984951 * l_c - 2.4285922050 * m_c + 0.4505937099 * s_c
    b_val = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.8086757660 * s_c

    chroma = math.hypot(a_val, b_val)
    hue = (math.degrees(math.atan2(b_val, a_val)) + 360.0) % 360.0
    return (max(0.0, min(1.0, lightness)), chroma, hue)


def _oklch_to_linear_rgb(lightness: float, chroma: float, hue_deg: float) -> tuple[float, float, float]:
    rad = math.radians(hue_deg)
    a_val = chroma * math.cos(rad)
    b_val = chroma * math.sin(rad)

    l_c = lightness + 0.3963377774 * a_val + 0.2158037573 * b_val
    m_c = lightness - 0.1055613458 * a_val - 0.0638541728 * b_val
    s_c = lightness - 0.0894841775 * a_val - 1.2914855480 * b_val

    l_cone = l_c * l_c * l_c
    m_cone = m_c * m_c * m_c
    s_cone = s_c * s_c * s_c

    r = +4.0767416621 * l_cone - 3.3077115913 * m_cone + 0.2309699292 * s_cone
    g = -1.2684380046 * l_cone + 2.6097574011 * m_cone - 0.3413193965 * s_cone
    b = -0.0041960863 * l_cone - 0.7034186147 * m_cone + 1.7076147010 * s_cone
    return (r, g, b)


def _in_srgb_gamut(lin: tuple[float, float, float]) -> bool:
    return -1e-6 <= lin[0] <= 1.0 + 1e-6 and -1e-6 <= lin[1] <= 1.0 + 1e-6 and -1e-6 <= lin[2] <= 1.0 + 1e-6


def _oklch_to_rgb(lightness: float, chroma: float, hue_deg: float) -> tuple[int, int, int]:
    """Convert OKLCH to 8-bit sRGB, reducing chroma deterministically to fit sRGB gamut."""
    l_clamped = max(0.0, min(1.0, lightness))
    c_clamped = max(0.0, chroma)
    lin = _oklch_to_linear_rgb(l_clamped, c_clamped, hue_deg)
    if not _in_srgb_gamut(lin) and c_clamped > 0.0:
        lo, hi = 0.0, c_clamped
        for _ in range(18):
            mid = (lo + hi) * 0.5
            if _in_srgb_gamut(_oklch_to_linear_rgb(l_clamped, mid, hue_deg)):
                lo = mid
            else:
                hi = mid
        lin = _oklch_to_linear_rgb(l_clamped, lo, hue_deg)
    return (
        int(round(_linear_channel_to_srgb(lin[0]) * 255.0)),
        int(round(_linear_channel_to_srgb(lin[1]) * 255.0)),
        int(round(_linear_channel_to_srgb(lin[2]) * 255.0)),
    )


def _min_contrast(fg: tuple[int, int, int], bgs: tuple[tuple[int, int, int], ...]) -> float:
    return min(contrast_ratio(fg, bg) for bg in bgs)


def _fit_lightness_for_contrast(
    *,
    base_l: float,
    chroma: float,
    hue: float,
    bgs: tuple[tuple[int, int, int], ...],
    prefer_lighter: bool,
    min_ratio: float = _TARGET_CONTRAST,
) -> tuple[int, int, int]:
    """Adjust OKLCH lightness (and reduce chroma only if needed) until contrast >= min_ratio."""
    initial = _oklch_to_rgb(base_l, chroma, hue)
    if _min_contrast(initial, bgs) >= min_ratio:
        return initial

    # Search in preferred direction first, then opposite if unreachable
    directions = ((base_l, 1.0), (base_l, 0.0)) if prefer_lighter else ((base_l, 0.0), (base_l, 1.0))
    for scale in (1.0, 0.75, 0.5, 0.25, 0.0):
        c_try = chroma * scale
        for start_l, end_l in directions:
            endpoint_rgb = _oklch_to_rgb(end_l, c_try, hue)
            if _min_contrast(endpoint_rgb, bgs) < min_ratio:
                continue
            lo_t, hi_t = 0.0, 1.0
            best_rgb = endpoint_rgb
            for _ in range(22):
                mid_t = (lo_t + hi_t) * 0.5
                cand_l = start_l + (end_l - start_l) * mid_t
                cand_rgb = _oklch_to_rgb(cand_l, c_try, hue)
                if _min_contrast(cand_rgb, bgs) >= min_ratio:
                    best_rgb = cand_rgb
                    hi_t = mid_t
                else:
                    lo_t = mid_t
            return best_rgb

    # Final fallback: pure white or pure black, whichever maximizes worst-case contrast
    white = (255, 255, 255)
    black = (0, 0, 0)
    return white if _min_contrast(white, bgs) >= _min_contrast(black, bgs) else black


def _hue_distance(h1: float, h2: float) -> float:
    diff = abs(h1 - h2) % 360.0
    return min(diff, 360.0 - diff)


def _extract_color_seeds(rgba_bytes: bytes) -> tuple[tuple[float, float, float], tuple[float, float, float], bool]:
    """Extract (dominant_oklch, accent_oklch, is_achromatic) from flat RGBA bytes."""
    # Quantize into 16x16x16 bins for 100% cross-platform determinism.
    buckets: dict[int, list[float]] = {}
    total_weight = 0.0
    mv = memoryview(rgba_bytes)
    n = len(mv)
    for i in range(0, n, 4):
        alpha = mv[i + 3]
        if alpha < _MIN_ALPHA:
            continue
        r = mv[i]
        g = mv[i + 1]
        b = mv[i + 2]
        w = alpha / 255.0
        key = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4)
        acc = buckets.get(key)
        if acc is None:
            buckets[key] = [r * w, g * w, b * w, w]
        else:
            acc[0] += r * w
            acc[1] += g * w
            acc[2] += b * w
            acc[3] += w
        total_weight += w

    if total_weight <= 0.0 or not buckets:
        return ((0.2, 0.015, _DEFAULT_DARK_HUE), (0.65, 0.14, _DEFAULT_ACCENT_HUE), True)

    candidates: list[tuple[float, tuple[float, float, float], int]] = []
    for key in sorted(buckets.keys()):
        sr, sg, sb, w = buckets[key]
        avg_rgb = (sr / w, sg / w, sb / w)
        lch = _rgb_to_oklch(avg_rgb)
        candidates.append((w / total_weight, lch, key))

    # Dominant color: highest weighted share (tie-broken deterministically by bucket key)
    candidates.sort(key=lambda item: (-item[0], item[2]))
    dominant_lch = candidates[0][1]

    # Accent color: highest chromatic salience (chroma * sqrt(share), slight bonus for hue separation)
    best_accent: tuple[float, float, float] | None = None
    best_score = -1.0
    for share, lch, _key in candidates:
        lightness, chroma, hue = lch
        if chroma < 0.035:
            continue
        hue_bonus = 1.0 + 0.25 * (_hue_distance(hue, dominant_lch[2]) / 180.0)
        # Prefer mid-range lightness slightly over near-black or near-white noise
        l_weight = 1.0 - 0.5 * abs(lightness - 0.58)
        score = chroma * (math.sqrt(share) + 0.08) * hue_bonus * max(0.35, l_weight)
        if score > best_score:
            best_score = score
            best_accent = lch

    if best_accent is None:
        # Monochrome / grayscale image: keep neutral tint and pick a calm deterministic accent
        is_achromatic = dominant_lch[1] < 0.035
        accent_hue = _DEFAULT_ACCENT_HUE if is_achromatic else dominant_lch[2]
        accent_chroma = 0.025 if is_achromatic else min(0.16, max(0.08, dominant_lch[1]))
        return (dominant_lch, (0.62, accent_chroma, accent_hue), is_achromatic)

    return (dominant_lch, best_accent, False)


def _build_variant_palette(
    dominant_lch: tuple[float, float, float],
    accent_lch: tuple[float, float, float],
    *,
    is_achromatic: bool,
    variant: str,
) -> dict[str, str]:
    dom_hue = _DEFAULT_DARK_HUE if is_achromatic else dominant_lch[2]
    dom_chroma = 0.0 if is_achromatic else min(0.028, dominant_lch[1] * 0.22)
    acc_hue = accent_lch[2]
    acc_chroma = 0.02 if is_achromatic else max(0.11, min(0.19, accent_lch[1]))

    if variant == "dark":
        bg_rgb = _oklch_to_rgb(0.17, dom_chroma, dom_hue)
        surf_rgb = _oklch_to_rgb(0.23, min(0.034, dom_chroma * 1.15), dom_hue)
        bgs = (bg_rgb, surf_rgb)
        text_rgb = _fit_lightness_for_contrast(
            base_l=0.94,
            chroma=min(0.012, dom_chroma * 0.5),
            hue=dom_hue,
            bgs=bgs,
            prefer_lighter=True,
        )
        accent_rgb = _fit_lightness_for_contrast(
            base_l=max(0.68, min(0.80, accent_lch[0] + 0.12)),
            chroma=acc_chroma,
            hue=acc_hue,
            bgs=bgs,
            prefer_lighter=True,
        )
    else:
        bg_rgb = _oklch_to_rgb(0.97, min(0.014, dom_chroma * 0.6), dom_hue)
        surf_rgb = _oklch_to_rgb(0.92, min(0.020, dom_chroma * 0.85), dom_hue)
        bgs = (bg_rgb, surf_rgb)
        text_rgb = _fit_lightness_for_contrast(
            base_l=0.20,
            chroma=min(0.016, dom_chroma * 0.6),
            hue=dom_hue,
            bgs=bgs,
            prefer_lighter=False,
        )
        accent_rgb = _fit_lightness_for_contrast(
            base_l=min(0.50, max(0.36, accent_lch[0] - 0.12)),
            chroma=acc_chroma,
            hue=acc_hue,
            bgs=bgs,
            prefer_lighter=False,
        )

    return {
        "background": _format_hex(bg_rgb),
        "surface": _format_hex(surf_rgb),
        "text": _format_hex(text_rgb),
        "accent": _format_hex(accent_rgb),
    }


def extract_palette_from_bytes(raw_bytes: bytes) -> dict[str, dict[str, str]]:
    """Extract deterministic dark and light theme palettes from raw image bytes.

    Returns ``{"dark": {...}, "light": {...}}`` where each palette has
    ``background``, ``surface``, ``text``, and ``accent`` as ``#rrggbb`` strings,
    all guaranteed to achieve at least 4.5:1 WCAG 2.1 contrast.
    """
    from PIL import Image, ImageOps

    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        raise ThemeAssetError("Image file is empty")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ThemeAssetError(f"Image exceeds {MAX_IMAGE_BYTES // (1024 * 1024)} MB limit")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw_bytes)) as opened:
                w, h = opened.size
                if w < 1 or h < 1 or w > MAX_IMAGE_DIMENSION or h > MAX_IMAGE_DIMENSION:
                    raise ThemeAssetError(
                        f"Image dimensions {w}x{h} exceed maximum {MAX_IMAGE_DIMENSION}x{MAX_IMAGE_DIMENSION}"
                    )
                oriented = ImageOps.exif_transpose(opened)
                rgba = oriented.convert("RGBA")
                sampled = rgba.resize((_SAMPLE_SIZE, _SAMPLE_SIZE), Image.Resampling.BILINEAR)
                rgba_bytes = sampled.tobytes()
    except ThemeAssetError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning, OSError, ValueError) as exc:
        raise ThemeAssetError(f"Could not decode image for palette extraction: {exc}") from exc

    dominant_lch, accent_lch, is_achromatic = _extract_color_seeds(rgba_bytes)
    return {
        "dark": _build_variant_palette(dominant_lch, accent_lch, is_achromatic=is_achromatic, variant="dark"),
        "light": _build_variant_palette(dominant_lch, accent_lch, is_achromatic=is_achromatic, variant="light"),
    }


__all__ = [
    "contrast_ratio",
    "extract_palette_from_bytes",
    "relative_luminance",
]
