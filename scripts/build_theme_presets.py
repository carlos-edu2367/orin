"""Reproducible builder for Orin's 4 built-in theme presets (Pacote 5A).

Reads the original illustrations of `scripts/theme_art/`, normalizes every
image through `agentos.themes.assets.normalize_image` (idempotent SHA-256 naming),
fetches/verifies pinned official SIL OFL WOFF2 fonts + license texts, validates
every theme with `validate_theme` & `validate_asset_kinds`, and writes clean
presets under `src/agentos/themes/presets/<slug>/` (without any `__init__.py`).

Usage:
    .venv/Scripts/python.exe scripts/build_theme_presets.py
    .venv/Scripts/python.exe scripts/build_theme_presets.py --fetch-fonts
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from agentos.themes.assets import NormalizedAsset, normalize_image, validate_font_woff2  # noqa: E402
from agentos.themes.models import (  # noqa: E402
    canonical_theme_json,
    parse_theme_json,
    validate_asset_kinds,
    validate_theme,
)

PRESETS_ROOT = SRC_DIR / "agentos" / "themes" / "presets"
ART_ROOT = REPO_ROOT / "scripts" / "theme_art"
MAX_TOTAL_BYTES = 4 * 1024 * 1024

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class PinnedFont:
    key: str
    url: str
    sha256: str
    license_name: str
    license_url: str
    weight: tuple[int, int]
    style: str = "normal"


PINNED_FONTS: dict[str, PinnedFont] = {
    "mplus2": PinnedFont(
        key="mplus2",
        url="https://fonts.gstatic.com/s/mplus2/v17/7Au8p_Eq3gO_OGbGGjLR6kE.woff2",
        sha256="2be61fb0d061dd95dfddfd92d53e572b8c64a53dd33f2b232edafe28940980ca",
        license_name="M-PLUS-2-OFL.txt",
        license_url="https://raw.githubusercontent.com/google/fonts/main/ofl/mplus2/OFL.txt",
        weight=(400, 800),
    ),
    "chakrapetch_400": PinnedFont(
        key="chakrapetch_400",
        url="https://fonts.gstatic.com/s/chakrapetch/v13/cIf6MapbsEk7TDLdtEz1BwkWn6pg.woff2",
        sha256="7d75be85dd1627e27ec151e9a3701e661bc4f8c2a93611bdd92f3a05d6bbd942",
        license_name="Chakra-Petch-OFL.txt",
        license_url="https://raw.githubusercontent.com/google/fonts/main/ofl/chakrapetch/OFL.txt",
        weight=(400, 500),
    ),
    "chakrapetch_600": PinnedFont(
        key="chakrapetch_600",
        url="https://fonts.gstatic.com/s/chakrapetch/v13/cIflMapbsEk7TDLdtEz1BwkeQI51R5_F.woff2",
        sha256="a5888696e9eb1b4bbbecc8eb3922b8369f49d4bddb72263e033cbd17f399be76",
        license_name="Chakra-Petch-OFL.txt",
        license_url="https://raw.githubusercontent.com/google/fonts/main/ofl/chakrapetch/OFL.txt",
        weight=(600, 600),
    ),
    "chakrapetch_700": PinnedFont(
        key="chakrapetch_700",
        url="https://fonts.gstatic.com/s/chakrapetch/v13/cIflMapbsEk7TDLdtEz1BwkeJI91R5_F.woff2",
        sha256="ce5095dc1cb200aaa939e38067a0677018d10e9f26ec38cdcf1557ac524fc775",
        license_name="Chakra-Petch-OFL.txt",
        license_url="https://raw.githubusercontent.com/google/fonts/main/ofl/chakrapetch/OFL.txt",
        weight=(700, 700),
    ),
    "nunito": PinnedFont(
        key="nunito",
        url="https://fonts.gstatic.com/s/nunito/v32/XRXV3I6Li01BKofINeaB.woff2",
        sha256="ba344451eab25b217a165363b1982048a5e5830a0daf36577973955a04cac793",
        license_name="Nunito-OFL.txt",
        license_url="https://raw.githubusercontent.com/google/fonts/main/ofl/nunito/OFL.txt",
        weight=(400, 800),
    ),
    "jetbrainsmono": PinnedFont(
        key="jetbrainsmono",
        url="https://fonts.gstatic.com/s/jetbrainsmono/v24/tDbv2o-flEEny0FZhsfKu5WU4zr3E_BX0PnT8RD8yKwBNntkaToggR7BYRbKPxDcwg.woff2",
        sha256="83c005d49d8a6a50474c73a5a36ac0468076e9c4a29da7bdb14995d80560a5be",
        license_name="JetBrains-Mono-OFL.txt",
        license_url="https://raw.githubusercontent.com/google/fonts/main/ofl/jetbrainsmono/OFL.txt",
        weight=(400, 700),
    ),
    "dotgothic16": PinnedFont(
        key="dotgothic16",
        url="https://fonts.gstatic.com/s/dotgothic16/v22/v6-QGYjBJFKgyw5nSoDAGH7M6X8.woff2",
        sha256="d29abf817463fdba7e9e87fc954cfa2b60ea6534e8a79c46e858a0dc5aa6a6f6",
        license_name="DotGothic16-OFL.txt",
        license_url="https://raw.githubusercontent.com/google/fonts/main/ofl/dotgothic16/OFL.txt",
        weight=(400, 400),
    ),
}


def _fetch_url(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def _load_or_fetch_font(
    spec: PinnedFont,
    search_dirs: list[Path],
    license_cache: dict[str, bytes],
    *,
    force_fetch: bool,
) -> tuple[NormalizedAsset, str, bytes]:
    raw_font: bytes | None = None
    if not force_fetch:
        for base in search_dirs:
            candidate = base / "assets" / f"{spec.sha256}.woff2"
            if candidate.is_file():
                data = candidate.read_bytes()
                if hashlib.sha256(data).hexdigest() == spec.sha256:
                    raw_font = data
                    break

    if raw_font is None:
        raw_font = _fetch_url(spec.url)

    normalized = validate_font_woff2(raw_font)
    if normalized.sha256 != spec.sha256:
        raise RuntimeError(
            f"Font {spec.key} SHA-256 mismatch: got {normalized.sha256}, expected {spec.sha256}"
        )

    lic_bytes = license_cache.get(spec.license_name)
    if lic_bytes is None and not force_fetch:
        for base in search_dirs:
            lic_path = base / "LICENSES" / spec.license_name
            if lic_path.is_file():
                lic_bytes = lic_path.read_bytes()
                break
    if lic_bytes is None:
        lic_bytes = _fetch_url(spec.license_url)
    if b"SIL OPEN FONT LICENSE" not in lic_bytes.upper():
        raise RuntimeError(f"License {spec.license_name} is not a valid SIL OFL file")
    license_cache[spec.license_name] = lic_bytes
    return normalized, spec.license_name, lic_bytes


def _encode_png(img: Image.Image) -> NormalizedAsset:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    normalized = normalize_image(buf.getvalue())
    recheck = normalize_image(normalized.data)
    assert recheck.sha256 == normalized.sha256 and recheck.data == normalized.data
    return normalized


# ---------------------------------------------------------------------------
# Artwork
# ---------------------------------------------------------------------------


def _load_art(slug: str, slot: str) -> NormalizedAsset:
    """Load one illustration of `scripts/theme_art/` (original art made for Orin with an image model)."""
    normalized = normalize_image((ART_ROOT / slug / f"{slot}.webp").read_bytes())
    recheck = normalize_image(normalized.data)
    if recheck.data != normalized.data:
        raise RuntimeError(f"Art {slug}/{slot} is not stable after normalization")
    return normalized


def _pixel_9slice_frame(size: int) -> Image.Image:
    """Two-tone pixel frame with notched corners; every drawn pixel is 2x2 so it matches the pixel art grid."""
    grid = size // 2
    img = Image.new("RGBA", (grid, grid), (0, 0, 0, 0))
    px = img.load()
    assert px is not None

    outline = (18, 14, 48, 255)
    light = (176, 160, 240, 255)
    shade = (104, 88, 184, 255)

    last = grid - 1
    for y in range(grid):
        for x in range(grid):
            corner = min(x, last - x) + min(y, last - y)
            edge = min(x, y, last - x, last - y)
            if corner < 2 or edge > 2:
                continue
            if edge == 0 or corner == 2:
                px[x, y] = outline
            elif edge == 1:
                px[x, y] = light if (x <= y and x == 1) or y == 1 else shade
            elif edge == 2:
                px[x, y] = outline

    return img.resize((size, size), Image.Resampling.NEAREST)


def _tint_violet_tokens(hex_rgb: str) -> dict[str, str]:
    """Align `--orin-tint-violet-*` tokens (used on active settings nav) with the theme accent."""
    base = hex_rgb.lstrip("#")
    return {
        "--orin-tint-violet-14": f"#{base}24",
        "--orin-tint-violet-16": f"#{base}29",
        "--orin-tint-violet-25": f"#{base}40",
        "--orin-tint-violet-28": f"#{base}47",
    }


def _build_all_presets(*, force_fetch_fonts: bool) -> dict[str, tuple[dict[str, Any], dict[str, bytes], dict[str, bytes]]]:
    existing_dirs = [PRESETS_ROOT / slug for slug in ("manga", "neon", "pixel", "aconchegante")]
    license_cache: dict[str, bytes] = {}
    fonts: dict[str, tuple[NormalizedAsset, str, bytes]] = {}
    for key, spec in PINNED_FONTS.items():
        fonts[key] = _load_or_fetch_font(spec, existing_dirs, license_cache, force_fetch=force_fetch_fonts)

    def font_ref(key: str) -> str:
        return f"asset:{fonts[key][0].sha256}"

    def add_fonts(
        keys: list[str],
        assets_out: dict[str, bytes],
        licenses_out: dict[str, bytes],
    ) -> None:
        for key in keys:
            norm, lic_name, lic_bytes = fonts[key]
            assets_out[norm.name] = norm.data
            licenses_out[lic_name] = lic_bytes

    def add_img(img: Image.Image, assets_out: dict[str, bytes]) -> str:
        norm = _encode_png(img)
        assets_out[norm.name] = norm.data
        return f"asset:{norm.sha256}"

    def add_art(slug: str, slot: str, assets_out: dict[str, bytes]) -> str:
        norm = _load_art(slug, slot)
        assets_out[norm.name] = norm.data
        return f"asset:{norm.sha256}"

    def scene(image: str, veil: str, strength: float, *, y: int = 60) -> dict[str, Any]:
        return {
            "image": image,
            "fit": "cover",
            "position": {"x": 50, "y": y},
            "repeat": "no-repeat",
            "opacity": 1,
            "veil": {"color": veil, "strength": strength},
        }

    def theme_images(slug: str, assets_out: dict[str, bytes], *, veil: str, app: float, chat: float) -> dict[str, Any]:
        background = add_art(slug, "app-background", assets_out)
        return {
            "app-background": scene(background, veil, app),
            "chat-background": scene(background, veil, chat),
            # Transparent art that fades into the app background, so it needs no veil of its own.
            "home-hero": scene(add_art(slug, "home-hero", assets_out), veil, 0, y=50),
            "mascot": {"image": add_art(slug, "mascot", assets_out), "opacity": 1},
            "empty-state": {"image": add_art(slug, "empty-state", assets_out), "opacity": 1},
            "sticker-top-right": {
                "image": add_art(slug, "sticker-top-right", assets_out),
                "opacity": 0.8,
                "maxSize": 104,
            },
            "sticker-bottom-right": {
                "image": add_art(slug, "sticker-bottom-right", assets_out),
                "opacity": 0.8,
                "maxSize": 88,
            },
        }

    built: dict[str, tuple[dict[str, Any], dict[str, bytes], dict[str, bytes]]] = {}

    # ------------------------------------------------------------------
    # 1. MANGÁ
    # ------------------------------------------------------------------
    manga_assets: dict[str, bytes] = {}
    manga_licenses: dict[str, bytes] = {}
    add_fonts(["mplus2", "jetbrainsmono"], manga_assets, manga_licenses)

    manga_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Anime",
        "author": "Orin",
        "version": "2.0.0",
        "description": "Entardecer ilustrado, cerejeiras, tons de sakura e balões de quadrinhos com cauda.",
        "variants": {
            "light": {
                "palette": {
                    "background": "#fdf1f2",
                    "surface": "#fffbfb",
                    "text": "#2b1c36",
                    "accent": "#b62a62",
                },
                "tokens": {
                    "--orin-accent-ink": "#ffffff",
                    "--orin-border-subtle": "#2b1c3638",
                    "--orin-border-focus": "#b62a62",
                    "--orin-text-secondary": "#543f5e",
                    "--orin-text-muted": "#6a5374",
                    "--orin-scrim-strong": "#2b1c36",
                    **_tint_violet_tokens("#b62a62"),
                },
            },
            "dark": {
                "palette": {
                    "background": "#171229",
                    "surface": "#221b3b",
                    "text": "#fbf0f6",
                    "accent": "#ff94b4",
                },
                "tokens": {
                    "--orin-accent-ink": "#2b0a1a",
                    "--orin-border-subtle": "#fbf0f636",
                    "--orin-border-focus": "#ff94b4",
                    "--orin-text-secondary": "#dccbe0",
                    "--orin-text-muted": "#b9a6c6",
                    "--orin-scrim-strong": "#0a0716",
                    **_tint_violet_tokens("#ff94b4"),
                },
            },
        },
        "typography": {
            "ui": {
                "stack": "orin",
                "faces": [{"asset": font_ref("mplus2"), "weight": [400, 800], "style": "normal"}],
            },
            "code": {
                "stack": "mono",
                "faces": [{"asset": font_ref("jetbrainsmono"), "weight": [400, 700], "style": "normal"}],
            },
        },
        "shape": {
            "radius": 1.15,
            "borderWidth": 1.5,
            "glass": 0,
            "bubble": {"shape": "manga", "tail": True},
        },
        "parts": {
            "sidebar": {
                "background": "token:--orin-surface-1",
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
            },
            "header": {
                "background": "token:--orin-surface-1",
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
            },
            "composer": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
            },
            "card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
                "states": {
                    "hover": {
                        "borderColor": "token:--orin-accent",
                        "shadow": [{"x": 4, "y": 4, "blur": 0, "color": "token:--orin-accent"}],
                    }
                },
            },
            "button": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
                "states": {
                    "hover": {
                        "background": "token:--orin-surface-2",
                        "color": "token:--orin-text-primary",
                        "borderColor": "token:--orin-accent",
                    },
                    "active": {
                        "background": "token:--orin-surface-3",
                        "color": "token:--orin-text-primary",
                        "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
                    },
                },
            },
            "button-primary": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
                "states": {
                    "hover": {
                        "background": "token:--orin-accent-hover",
                        "color": "token:--orin-accent-ink",
                        "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
                    }
                },
            },
            "icon-button": {
                "radius": 14,
                "border": {"color": "token:--orin-border-subtle", "width": 1.5, "style": "solid"},
            },
            "tab": {
                "radius": 14,
                "border": {"color": "token:--orin-border-subtle", "width": 1.5, "style": "solid"},
            },
            "chip": {
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
            },
            "badge": {
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
            },
            "field": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-text-muted", "width": 1.5, "style": "solid"},
            },
            "modal": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
            },
            "popover": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
            },
            "bubble-user": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 18,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
            },
            "bubble-assistant": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 18,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
            },
            "code-block": {
                "background": "token:--orin-surface-2",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
            },
            "tool-card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
            },
        },
        "images": theme_images("manga", manga_assets, veil="token:--orin-page-bg", app=0.62, chat=0.8),
        "layout": {
            "sidebar": {"side": "left", "style": "docked"},
            "header": "normal",
            "density": "normal",
        },
    }
    built["manga"] = (manga_doc, manga_assets, manga_licenses)

    # ------------------------------------------------------------------
    # 2. CYBERPUNK NEON (dark-only, cut bubbles, floating composer)
    # ------------------------------------------------------------------
    neon_assets: dict[str, bytes] = {}
    neon_licenses: dict[str, bytes] = {}
    add_fonts(
        ["chakrapetch_400", "chakrapetch_600", "chakrapetch_700", "jetbrainsmono"],
        neon_assets,
        neon_licenses,
    )

    neon_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Cyberpunk neon",
        "author": "Orin",
        "version": "2.0.0",
        "description": "Metrópole noturna ilustrada, cantos chanfrados, brilho ciano, balões recortados e campo flutuante.",
        "variants": {
            "dark": {
                "palette": {
                    "background": "#090b14",
                    "surface": "#121629",
                    "text": "#eef7ff",
                    "accent": "#2ee8f5",
                },
                "tokens": {
                    "--orin-accent-ink": "#04131a",
                    "--orin-border-subtle": "#2ee8f538",
                    "--orin-border-focus": "#2ee8f5",
                    "--orin-text-secondary": "#b7c9e8",
                    "--orin-text-muted": "#92a9d1",
                    **_tint_violet_tokens("#2ee8f5"),
                },
            }
        },
        "typography": {
            "ui": {
                "stack": "orin",
                "faces": [
                    {"asset": font_ref("chakrapetch_400"), "weight": [400, 500], "style": "normal"},
                    {"asset": font_ref("chakrapetch_600"), "weight": [600, 600], "style": "normal"},
                    {"asset": font_ref("chakrapetch_700"), "weight": [700, 700], "style": "normal"},
                ],
            },
            "code": {
                "stack": "mono",
                "faces": [{"asset": font_ref("jetbrainsmono"), "weight": [400, 700], "style": "normal"}],
            },
        },
        "shape": {
            "radius": 0.25,
            "borderWidth": 1.5,
            "glass": 1.05,
            "bubble": {"shape": "cut", "tail": True},
        },
        "parts": {
            "sidebar": {
                "background": "#0d1020",
                "color": "#eef7ff",
                "border": {"color": "#2ee8f53d", "width": 1, "style": "solid"},
            },
            "header": {
                "background": "#0f1326",
                "color": "#eef7ff",
                "border": {"color": "#2ee8f53d", "width": 1, "style": "solid"},
            },
            "composer": {
                "background": "#141930",
                "color": "#eef7ff",
                "radius": 6,
                "border": {"color": "#2ee8f599", "width": 1.5, "style": "solid"},
                "shadow": [
                    {"x": 0, "y": 0, "blur": 14, "color": "#2ee8f536"},
                    {"x": 0, "y": 6, "blur": 16, "color": "#02030aa8"},
                ],
            },
            "card": {
                "background": "#12172b",
                "color": "#eef7ff",
                "radius": 6,
                "border": {"color": "#2ee8f547", "width": 1, "style": "solid"},
                "shadow": [{"x": 0, "y": 0, "blur": 10, "color": "#2ee8f51f"}],
                "states": {
                    "hover": {
                        "background": "#171d36",
                        "color": "#eef7ff",
                        "borderColor": "#2ee8f5b0",
                        "shadow": [{"x": 0, "y": 0, "blur": 14, "color": "#2ee8f538"}],
                    }
                },
            },
            "button": {
                "background": "#171d36",
                "color": "#eef7ff",
                "radius": 4,
                "border": {"color": "#2ee8f56e", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 0, "blur": 8, "color": "#2ee8f522"}],
                "states": {
                    "hover": {
                        "background": "#1f284a",
                        "color": "#eef7ff",
                        "borderColor": "#2ee8f5cc",
                        "shadow": [{"x": 0, "y": 0, "blur": 12, "color": "#2ee8f544"}],
                    },
                    "active": {
                        "background": "#12172c",
                        "color": "#eef7ff",
                        "borderColor": "#e879f9cc",
                    },
                },
            },
            "button-primary": {
                "background": {
                    "type": "gradient",
                    "kind": "linear",
                    "angle": 135,
                    "stops": [
                        {"color": "#2ee8f5", "at": 0},
                        {"color": "#64f0d8", "at": 100},
                    ],
                },
                "color": "#04131a",
                "radius": 4,
                "border": {"color": "#9cf8ff", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 0, "blur": 12, "color": "#2ee8f555"}],
                "states": {
                    "hover": {
                        "background": "#5bf2fc",
                        "color": "#04131a",
                        "shadow": [{"x": 0, "y": 0, "blur": 16, "color": "#2ee8f575"}],
                    }
                },
            },
            "icon-button": {
                "radius": 4,
                "border": {"color": "#2ee8f538", "width": 1, "style": "solid"},
            },
            "tab": {
                "radius": 4,
                "border": {"color": "#2ee8f538", "width": 1, "style": "solid"},
            },
            "chip": {
                "radius": 3,
                "border": {"color": "#e879f966", "width": 1, "style": "solid"},
            },
            "badge": {
                "radius": 3,
                "border": {"color": "#e879f977", "width": 1, "style": "solid"},
            },
            "field": {
                "background": "#0d1122",
                "color": "#eef7ff",
                "radius": 4,
                "border": {"color": "#2ee8f599", "width": 1.5, "style": "solid"},
            },
            "modal": {
                "background": "#121629",
                "color": "#eef7ff",
                "radius": 6,
                "border": {"color": "#2ee8f580", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 0, "blur": 18, "color": "#2ee8f536"}],
            },
            "popover": {
                "background": "#12172c",
                "color": "#eef7ff",
                "radius": 4,
                "border": {"color": "#2ee8f570", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 0, "blur": 14, "color": "#2ee8f530"}],
            },
            "bubble-user": {
                "background": {
                    "type": "gradient",
                    "kind": "linear",
                    "angle": 135,
                    "stops": [
                        {"color": "#14304a", "at": 0},
                        {"color": "#251a4c", "at": 100},
                    ],
                },
                "color": "#eef7ff",
                "radius": 6,
                "border": {"color": "#2ee8f5b8", "width": 1.5, "style": "solid"},
            },
            "bubble-assistant": {
                "background": "#11162a",
                "color": "#eef7ff",
                "radius": 6,
                "border": {"color": "#e879f977", "width": 1.5, "style": "solid"},
            },
            "code-block": {
                "background": "#0a0e1c",
                "color": "#eef7ff",
                "radius": 4,
                "border": {"color": "#2ee8f55c", "width": 1, "style": "solid"},
            },
            "tool-card": {
                "background": "#12172d",
                "color": "#eef7ff",
                "radius": 4,
                "border": {"color": "#c084fc70", "width": 1, "style": "solid"},
            },
        },
        "images": theme_images("neon", neon_assets, veil="#090b14", app=0.6, chat=0.8),
        "layout": {
            "sidebar": {"side": "left", "style": "docked"},
            "header": "normal",
            "density": "normal",
            "composer": {"style": "floating"},
        },
        "terminal": {
            "background": "#090b14",
            "foreground": "#eef7ff",
            "cursor": "#2ee8f5",
            "ansi": [
                "#121629", "#ff5c8a", "#3df5b0", "#ffd166",
                "#4ea8ff", "#e879f9", "#2ee8f5", "#dce8f8",
                "#364066", "#ff85a8", "#74fac7", "#ffe299",
                "#82c4ff", "#f3a8ff", "#7af4fc", "#ffffff",
            ],
        },
    }
    built["neon"] = (neon_doc, neon_assets, neon_licenses)

    # ------------------------------------------------------------------
    # 3. PIXEL RETRÔ (9-slice frames, pixel bubble, readable system UI font)
    # ------------------------------------------------------------------
    pixel_assets: dict[str, bytes] = {}
    pixel_licenses: dict[str, bytes] = {}
    add_fonts(["dotgothic16", "jetbrainsmono"], pixel_assets, pixel_licenses)
    pixel_frame_lg = add_img(_pixel_9slice_frame(48), pixel_assets)
    pixel_frame_sm = add_img(_pixel_9slice_frame(36), pixel_assets)

    frame_lg = {"image": pixel_frame_lg, "slice": [10, 10, 10, 10], "width": 5, "repeat": "round"}
    frame_sm = {"image": pixel_frame_sm, "slice": [8, 8, 8, 8], "width": 4, "repeat": "round"}

    pixel_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Pixel retrô",
        "author": "Orin",
        "version": "2.0.0",
        "description": "Vale ao luar em pixel art, molduras de RPG, balões pixelados e letra de console 16 bits.",
        "variants": {
            "dark": {
                "palette": {
                    "background": "#161338",
                    "surface": "#211c4e",
                    "text": "#f7f2ff",
                    "accent": "#4ee6c8",
                },
                "tokens": {
                    "--orin-accent-ink": "#0b1e1d",
                    "--orin-border-subtle": "#9a8ce066",
                    "--orin-border-focus": "#4ee6c8",
                    "--orin-text-secondary": "#d5cdf3",
                    "--orin-text-muted": "#b5abdf",
                    **_tint_violet_tokens("#4ee6c8"),
                },
            },
            "light": {
                "palette": {
                    "background": "#ebe5f8",
                    "surface": "#fbf9ff",
                    "text": "#1d1640",
                    "accent": "#5a3aa8",
                },
                "tokens": {
                    "--orin-accent-ink": "#ffffff",
                    "--orin-border-subtle": "#1d164045",
                    "--orin-border-focus": "#5a3aa8",
                    "--orin-text-secondary": "#453a70",
                    "--orin-text-muted": "#5a4e88",
                    **_tint_violet_tokens("#5a3aa8"),
                },
            },
        },
        # DotGothic16 keeps lowercase and accents legible, unlike the bitmap `pixel` stack.
        "typography": {
            "ui": {
                "stack": "orin",
                "faces": [{"asset": font_ref("dotgothic16"), "weight": [400, 400], "style": "normal"}],
            },
            "code": {
                "stack": "mono",
                "faces": [{"asset": font_ref("jetbrainsmono"), "weight": [400, 700], "style": "normal"}],
            },
        },
        "shape": {
            "radius": 0,
            "borderWidth": 2,
            "glass": 0,
            "bubble": {"shape": "pixel", "tail": True},
        },
        "parts": {
            "sidebar": {
                "background": "token:--orin-surface-1",
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "header": {
                "background": "token:--orin-surface-1",
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "composer": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 3, "y": 3, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "frame": frame_lg,
            },
            "card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 3, "y": 3, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "frame": frame_lg,
                "states": {
                    "hover": {
                        "borderColor": "token:--orin-accent",
                        "shadow": [{"x": 4, "y": 4, "blur": 0, "color": "token:--orin-accent"}],
                    }
                },
            },
            "button": {
                "background": "token:--orin-surface-2",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 2, "y": 2, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "frame": frame_sm,
                "states": {
                    "hover": {
                        "background": "token:--orin-surface-3",
                        "color": "token:--orin-text-primary",
                        "borderColor": "token:--orin-accent",
                    },
                    "active": {
                        "background": "token:--orin-surface-1",
                        "color": "token:--orin-text-primary",
                        "shadow": [{"x": 0, "y": 0, "blur": 0, "color": "token:--orin-scrim-strong"}],
                    },
                },
            },
            "button-primary": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 3, "y": 3, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "frame": frame_sm,
                "states": {
                    "hover": {
                        "background": "token:--orin-accent-hover",
                        "color": "token:--orin-accent-ink",
                    }
                },
            },
            "icon-button": {
                "radius": 0,
                "border": {"color": "token:--orin-border-subtle", "width": 2, "style": "solid"},
            },
            "tab": {
                "radius": 0,
                "border": {"color": "token:--orin-border-subtle", "width": 2, "style": "solid"},
            },
            "chip": {
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "badge": {
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "field": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "modal": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 4, "y": 4, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "frame": frame_lg,
            },
            "popover": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 3, "y": 3, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "frame": frame_sm,
            },
            "bubble-user": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "bubble-assistant": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "code-block": {
                "background": "token:--orin-surface-2",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "frame": frame_sm,
            },
            "tool-card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 0,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "frame": frame_sm,
            },
        },
        "images": theme_images("pixel", pixel_assets, veil="token:--orin-page-bg", app=0.6, chat=0.8),
        "layout": {
            "sidebar": {"side": "left", "style": "docked"},
            "header": "normal",
            "density": "normal",
        },
    }
    built["pixel"] = (pixel_doc, pixel_assets, pixel_licenses)

    # ------------------------------------------------------------------
    # 4. ACONCHEGANTE (warm paper, soft corners, subtle texture, cozy tones)
    # ------------------------------------------------------------------
    cozy_assets: dict[str, bytes] = {}
    cozy_licenses: dict[str, bytes] = {}
    add_fonts(["nunito", "jetbrainsmono"], cozy_assets, cozy_licenses)

    cozy_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Aconchegante",
        "author": "Orin",
        "version": "2.0.0",
        "description": "Canto de leitura ilustrado, luz de fim de tarde, cantos macios e tons terrosos.",
        "variants": {
            "light": {
                "palette": {
                    "background": "#f3ece0",
                    "surface": "#fdfaf3",
                    "text": "#2c2119",
                    "accent": "#a64924",
                },
                "tokens": {
                    "--orin-accent-ink": "#fffaf4",
                    "--orin-border-subtle": "#5e46352e",
                    "--orin-border-focus": "#a64924",
                    "--orin-text-secondary": "#544134",
                    "--orin-text-muted": "#685243",
                    **_tint_violet_tokens("#a64924"),
                },
            },
            "dark": {
                "palette": {
                    "background": "#1b1512",
                    "surface": "#261e1a",
                    "text": "#f4eadc",
                    "accent": "#e59a58",
                },
                "tokens": {
                    "--orin-accent-ink": "#1f130b",
                    "--orin-border-subtle": "#ecd9c22b",
                    "--orin-border-focus": "#e59a58",
                    "--orin-text-secondary": "#d6c5b2",
                    "--orin-text-muted": "#bba792",
                    **_tint_violet_tokens("#e59a58"),
                },
            },
        },
        "typography": {
            "ui": {
                "stack": "rounded",
                "faces": [{"asset": font_ref("nunito"), "weight": [400, 800], "style": "normal"}],
            },
            "code": {
                "stack": "mono",
                "faces": [{"asset": font_ref("jetbrainsmono"), "weight": [400, 700], "style": "normal"}],
            },
        },
        "shape": {
            "radius": 1.45,
            "borderWidth": 1,
            "glass": 0.45,
            "bubble": {"shape": "rounded", "tail": True},
        },
        "parts": {
            "sidebar": {
                "background": "token:--orin-surface-1",
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
            "header": {
                "background": "token:--orin-surface-1",
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
            "composer": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 22,
                "border": {"color": "token:--orin-border-subtle", "width": 1.5, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
            },
            "card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 20,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
                "shadow": [{"x": 0, "y": 3, "blur": 12, "color": "token:--orin-scrim-soft"}],
                "states": {
                    "hover": {
                        "borderColor": "token:--orin-accent-border",
                        "shadow": [{"x": 0, "y": 5, "blur": 16, "color": "token:--orin-scrim-soft"}],
                    }
                },
            },
            "button": {
                "background": "token:--orin-surface-2",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
                "shadow": [{"x": 0, "y": 2, "blur": 6, "color": "token:--orin-scrim-soft"}],
                "states": {
                    "hover": {
                        "background": "token:--orin-surface-3",
                        "color": "token:--orin-text-primary",
                        "borderColor": "token:--orin-accent-border",
                    }
                },
            },
            "button-primary": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 14,
                "border": {"color": "token:--orin-accent-border", "width": 1, "style": "solid"},
                "shadow": [{"x": 0, "y": 3, "blur": 10, "color": "token:--orin-scrim-soft"}],
                "states": {
                    "hover": {
                        "background": "token:--orin-accent-hover",
                        "color": "token:--orin-accent-ink",
                    }
                },
            },
            "icon-button": {
                "radius": 12,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
            "tab": {
                "radius": 12,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
            "chip": {
                "radius": 16,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
            "badge": {
                "radius": 14,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
            "field": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-text-muted", "width": 1.5, "style": "solid"},
            },
            "modal": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 24,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
                "shadow": [{"x": 0, "y": 6, "blur": 18, "color": "token:--orin-scrim-mid"}],
            },
            "popover": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 18,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
                "shadow": [{"x": 0, "y": 4, "blur": 14, "color": "token:--orin-scrim-soft"}],
            },
            "bubble-user": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 24,
                "border": {"color": "token:--orin-accent-border", "width": 1, "style": "solid"},
            },
            "bubble-assistant": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 24,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
                "shadow": [{"x": 0, "y": 2, "blur": 10, "color": "token:--orin-scrim-soft"}],
            },
            "code-block": {
                "background": "token:--orin-surface-2",
                "color": "token:--orin-text-primary",
                "radius": 14,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
            "tool-card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 16,
                "border": {"color": "token:--orin-border-subtle", "width": 1, "style": "solid"},
            },
        },
        "images": theme_images("aconchegante", cozy_assets, veil="token:--orin-page-bg", app=0.62, chat=0.8),
        "layout": {
            "sidebar": {"side": "left", "style": "docked"},
            "header": "normal",
            "density": "comfortable",
        },
    }
    built["aconchegante"] = (cozy_doc, cozy_assets, cozy_licenses)

    return built


def write_presets(*, force_fetch_fonts: bool = False) -> None:
    built = _build_all_presets(force_fetch_fonts=force_fetch_fonts)
    PRESETS_ROOT.mkdir(parents=True, exist_ok=True)
    # Never create __init__.py inside presets/ (it would shadow presets.py).
    init_file = PRESETS_ROOT / "__init__.py"
    if init_file.exists():
        init_file.unlink()

    total_bytes = 0
    for slug, (doc, asset_files, license_files) in sorted(built.items()):
        validated = validate_theme(parse_theme_json(canonical_theme_json(doc)))
        kinds = {
            name.split(".")[0]: ("font" if name.endswith(".woff2") else "image")
            for name in asset_files
        }
        validate_asset_kinds(validated, kinds)

        slug_dir = PRESETS_ROOT / slug
        if slug_dir.exists():
            shutil.rmtree(slug_dir)
        assets_dir = slug_dir / "assets"
        licenses_dir = slug_dir / "LICENSES"
        assets_dir.mkdir(parents=True, exist_ok=True)
        if license_files:
            licenses_dir.mkdir(parents=True, exist_ok=True)

        theme_text = json.dumps(validated, ensure_ascii=False, indent=2) + "\n"
        theme_bytes = theme_text.encode("utf-8")
        (slug_dir / "theme.json").write_bytes(theme_bytes)

        preset_bytes = len(theme_bytes)
        for name, data in sorted(asset_files.items()):
            (assets_dir / name).write_bytes(data)
            preset_bytes += len(data)
        for name, data in sorted(license_files.items()):
            (licenses_dir / name).write_bytes(data)
            preset_bytes += len(data)

        total_bytes += preset_bytes
        print(
            f"[ok] {slug:13s} | {len(asset_files):2d} assets | {len(license_files)} licenses | "
            f"{preset_bytes / 1024:6.1f} KB"
        )

    print(f"Total presets size: {total_bytes / 1024:.1f} KB ({total_bytes / (1024 * 1024):.3f} MB)")
    if total_bytes >= MAX_TOTAL_BYTES:
        raise RuntimeError(f"Total presets size {total_bytes} exceeds 4 MB budget")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Orin built-in theme presets reproducibly.")
    parser.add_argument(
        "--fetch-fonts",
        action="store_true",
        help="Re-download pinned OFL WOFF2 fonts & license files from official upstream URLs.",
    )
    args = parser.parse_args()
    write_presets(force_fetch_fonts=args.fetch_fonts)


if __name__ == "__main__":
    main()
