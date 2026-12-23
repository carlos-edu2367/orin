"""Reproducible builder for Orin's 4 built-in theme presets (Pacote 5A).

Generates 100% original procedural artwork with Pillow + numpy, normalizes every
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
import math
import shutil
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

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
# 1. MANGÁ — transparent halftone screentone & speedline overlays (crisp on dark & light)
# ---------------------------------------------------------------------------


def _manga_app_background() -> Image.Image:
    w, h = 1280, 800
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    # Diagonal halftone dot screen concentrated at corners on transparent canvas
    angle = math.radians(32)
    u = xx * math.cos(angle) + yy * math.sin(angle)
    v = -xx * math.sin(angle) + yy * math.cos(angle)
    pitch = 10.0
    du = (u % pitch) - pitch * 0.5
    dv = (v % pitch) - pitch * 0.5
    dist = np.sqrt(du * du + dv * dv)

    d_tr = np.sqrt(((xx - w * 0.92) / (w * 0.56)) ** 2 + ((yy - h * 0.08) / (h * 0.64)) ** 2)
    d_bl = np.sqrt(((xx - w * 0.08) / (w * 0.54)) ** 2 + ((yy - h * 0.94) / (h * 0.54)) ** 2)
    density = np.clip(1.0 - np.minimum(d_tr, d_bl), 0.0, 1.0)
    dot_radius = density * 3.1 + 0.55
    dot_alpha = np.clip((dot_radius - dist) * 1.6, 0.0, 1.0) * 108.0

    # Neutral mid-slate halftone dots read cleanly over BOTH ivory paper and dark sumi ink
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = 122
    arr[:, :, 1] = 116
    arr[:, :, 2] = 118
    arr[:, :, 3] = np.clip(dot_alpha, 0, 255).astype(np.uint8)

    img = Image.fromarray(arr)
    draw = ImageDraw.Draw(img, "RGBA")
    # Crisp architectural manga panel framing lines
    draw.rectangle([28, 28, w - 28, h - 28], outline=(126, 120, 124, 92), width=2)
    draw.line([(w * 0.68, 28), (w * 0.62, h - 28)], fill=(126, 120, 124, 72), width=2)
    draw.line([(28, h * 0.72), (w * 0.64, h * 0.66)], fill=(126, 120, 124, 62), width=2)
    # Subtle crimson editorial crop/registration mark
    draw.rectangle([w - 64, 42, w - 42, 64], outline=(204, 48, 74, 145), width=2)
    draw.line([(w - 53, 36), (w - 53, 70)], fill=(204, 48, 74, 120), width=1)
    draw.line([(w - 70, 53), (w - 36, 53)], fill=(204, 48, 74, 120), width=1)
    return img


def _manga_chat_background() -> Image.Image:
    w, h = 1024, 768
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    angle = math.radians(45)
    u = xx * math.cos(angle) + yy * math.sin(angle)
    v = -xx * math.sin(angle) + yy * math.cos(angle)
    pitch = 12.0
    du = (u % pitch) - pitch * 0.5
    dv = (v % pitch) - pitch * 0.5
    dist = np.sqrt(du * du + dv * dv)

    cx, cy = w * 0.5, h * 0.5
    edge = np.sqrt(((xx - cx) / (w * 0.55)) ** 2 + ((yy - cy) / (h * 0.55)) ** 2)
    density = np.clip((edge - 0.34) * 0.9, 0.0, 1.0)
    dot_r = density * 2.8 + 0.35
    dot_a = np.clip((dot_r - dist) * 1.5, 0.0, 1.0) * 96.0

    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = 124
    arr[:, :, 1] = 118
    arr[:, :, 2] = 120
    arr[:, :, 3] = np.clip(dot_a, 0, 255).astype(np.uint8)

    img = Image.fromarray(arr)
    draw = ImageDraw.Draw(img, "RGBA")
    for deg in range(0, 360, 7):
        rad = math.radians(deg)
        r0 = 420 + (deg % 3) * 38
        r1 = 760
        x0, y0 = cx + math.cos(rad) * r0, cy + math.sin(rad) * r0
        x1, y1 = cx + math.cos(rad) * r1, cy + math.sin(rad) * r1
        draw.line([(x0, y0), (x1, y1)], fill=(128, 122, 126, 48), width=2)
    return img


def _manga_home_hero() -> Image.Image:
    w, h = 1280, 420
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = w * 0.5, h * 0.52

    pitch = 9.0
    du = (xx % pitch) - pitch * 0.5
    dv = (yy % pitch) - pitch * 0.5
    dist = np.sqrt(du * du + dv * dv)
    radial = np.sqrt(((xx - cx) / (w * 0.55)) ** 2 + ((yy - cy) / (h * 0.85)) ** 2)
    dot_r = np.clip((radial - 0.25) * 2.8, 0.0, 2.9)
    dot_a = np.clip((dot_r - dist) * 1.8, 0.0, 1.0) * 76.0

    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = 128
    arr[:, :, 1] = 122
    arr[:, :, 2] = 126
    arr[:, :, 3] = np.clip(dot_a, 0, 255).astype(np.uint8)

    img = Image.fromarray(arr)
    draw = ImageDraw.Draw(img, "RGBA")

    rng = np.random.default_rng(102)
    for i in range(96):
        ang = (i / 96.0) * math.tau + float(rng.uniform(-0.012, 0.012))
        inner = float(rng.uniform(225, 325))
        outer = 820.0
        spread = float(rng.uniform(0.004, 0.010))
        p0 = (cx + math.cos(ang) * inner, cy + math.sin(ang) * inner)
        p1 = (cx + math.cos(ang - spread) * outer, cy + math.sin(ang - spread) * outer)
        p2 = (cx + math.cos(ang + spread) * outer, cy + math.sin(ang + spread) * outer)
        alpha = int(rng.integers(58, 112))
        draw.polygon([p0, p1, p2], fill=(128, 122, 126, alpha))

    # Diagonal crimson editorial ribbon & crisp panel outline
    draw.polygon([(0, 0), (175, 0), (100, h), (0, h)], fill=(204, 48, 74, 58))
    draw.line([(175, 0), (100, h)], fill=(136, 128, 132, 130), width=3)
    draw.rectangle([12, 12, w - 12, h - 12], outline=(136, 128, 132, 145), width=3)
    return img


def _manga_mascot() -> Image.Image:
    s = 256
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    for i in range(24):
        a = (i / 24.0) * math.tau
        px = 128 + math.cos(a) * 102
        py = 128 + math.sin(a) * 102
        r = 5 if i % 2 == 0 else 3
        draw.ellipse([px - r, py - r, px + r, py + r], fill=(136, 130, 134, 165))

    body = [(128, 34), (206, 114), (174, 210), (82, 210), (50, 114)]
    shadow = [(x + 8, y + 8) for x, y in body]
    draw.polygon(shadow, fill=(20, 20, 26, 200))

    draw.polygon(body, fill=(252, 248, 238, 255), outline=(20, 20, 26, 255))
    draw.line(body + [body[0]], fill=(20, 20, 26, 255), width=7, joint="curve")

    draw.line([(128, 34), (128, 108)], fill=(20, 20, 26, 180), width=3)
    draw.line([(50, 114), (128, 108), (206, 114)], fill=(20, 20, 26, 160), width=3)

    scarf = [(68, 162), (188, 162), (176, 196), (80, 196)]
    draw.polygon(scarf, fill=(184, 29, 56, 255))
    draw.line(scarf + [scarf[0]], fill=(20, 20, 26, 255), width=5)
    tail = [(164, 186), (218, 210), (196, 232), (154, 196)]
    draw.polygon(tail, fill=(184, 29, 56, 255))
    draw.line(tail + [tail[0]], fill=(20, 20, 26, 255), width=5)

    draw.rounded_rectangle([94, 118, 114, 144], radius=7, fill=(20, 20, 26, 255))
    draw.rounded_rectangle([142, 118, 162, 144], radius=7, fill=(20, 20, 26, 255))
    draw.ellipse([100, 123, 107, 130], fill=(255, 252, 246, 255))
    draw.ellipse([148, 123, 155, 130], fill=(255, 252, 246, 255))

    spark = [(194, 42), (204, 62), (224, 72), (204, 82), (194, 102), (184, 82), (164, 72), (184, 62)]
    draw.polygon(spark, fill=(184, 29, 56, 255))
    draw.line(spark + [spark[0]], fill=(20, 20, 26, 255), width=3)
    return img


def _manga_empty_state() -> Image.Image:
    w, h = 360, 240
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.rectangle([56, 62, 316, 208], fill=(20, 20, 26, 175))
    draw.rectangle([48, 54, 308, 200], fill=(252, 248, 238, 255), outline=(20, 20, 26, 255), width=5)
    draw.line([(178, 54), (178, 200)], fill=(20, 20, 26, 255), width=4)

    draw.rectangle([66, 72, 162, 124], fill=(238, 231, 218, 255), outline=(20, 20, 26, 255), width=3)
    draw.rectangle([66, 136, 162, 184], fill=(246, 241, 230, 255), outline=(20, 20, 26, 255), width=3)
    draw.rectangle([194, 72, 290, 148], fill=(238, 231, 218, 255), outline=(20, 20, 26, 255), width=3)
    draw.rectangle([194, 158, 290, 184], fill=(184, 29, 56, 220), outline=(20, 20, 26, 255), width=3)

    bubble_pts = [(242, 20), (332, 20), (332, 74), (274, 74), (254, 92), (258, 74), (242, 74)]
    draw.polygon(bubble_pts, fill=(255, 253, 248, 255))
    draw.line(bubble_pts + [bubble_pts[0]], fill=(20, 20, 26, 255), width=4)
    for dx in (268, 287, 306):
        draw.ellipse([dx - 5, 42, dx + 5, 52], fill=(184, 29, 56, 255))
    return img


def _manga_sticker_burst() -> Image.Image:
    s = 200
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    cx, cy = s / 2, s / 2
    pts: list[tuple[float, float]] = []
    spikes = 14
    for i in range(spikes * 2):
        a = (i / (spikes * 2)) * math.tau
        r = 86 if i % 2 == 0 else 44
        pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    draw.polygon([(x + 4, y + 4) for x, y in pts], fill=(20, 20, 26, 175))
    draw.polygon(pts, fill=(252, 247, 236, 235))
    draw.line(pts + [pts[0]], fill=(20, 20, 26, 255), width=4)
    draw.ellipse([cx - 22, cy - 22, cx + 22, cy + 22], fill=(184, 29, 56, 235), outline=(20, 20, 26, 255), width=3)
    return img


def _manga_sticker_stamp() -> Image.Image:
    s = 180
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([24, 24, 156, 156], radius=16, outline=(184, 29, 56, 235), width=8)
    draw.rounded_rectangle([38, 38, 142, 142], radius=10, outline=(184, 29, 56, 185), width=3)
    draw.polygon([(90, 52), (126, 90), (90, 128), (54, 90)], outline=(184, 29, 56, 235), width=6)
    draw.ellipse([78, 78, 102, 102], fill=(184, 29, 56, 235))
    return img


# ---------------------------------------------------------------------------
# 2. CYBERPUNK NEON — perspective grid, HUD arches, holographic prism & drone
# ---------------------------------------------------------------------------


def _neon_app_background() -> Image.Image:
    w, h = 1280, 800
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    t = yy / float(h)
    r = 9.0 + 26.0 * np.exp(-((t - 0.54) / 0.19) ** 2)
    g = 11.0 + 18.0 * np.exp(-((t - 0.58) / 0.22) ** 2)
    b = 20.0 + 48.0 * np.exp(-((t - 0.54) / 0.24) ** 2)

    d_cyan = np.sqrt(((xx - w * 0.84) / 480.0) ** 2 + ((yy - h * 0.16) / 360.0) ** 2)
    glow_c = np.exp(-d_cyan * d_cyan * 1.4)
    r += glow_c * 10.0
    g += glow_c * 58.0
    b += glow_c * 70.0

    d_mag = np.sqrt(((xx - w * 0.14) / 440.0) ** 2 + ((yy - h * 0.82) / 320.0) ** 2)
    glow_m = np.exp(-d_mag * d_mag * 1.6)
    r += glow_m * 56.0
    g += glow_m * 14.0
    b += glow_m * 58.0

    arr = np.stack([r, g, b], axis=-1)
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(img, "RGBA")

    horizon = int(h * 0.56)
    rng = np.random.default_rng(202)
    x = 0
    while x < w:
        bw = int(rng.integers(34, 92))
        bh = int(rng.integers(45, 190))
        draw.rectangle([x, horizon - bh, x + bw - 4, horizon], fill=(12, 16, 34, 215))
        draw.line([(x, horizon - bh), (x + bw - 4, horizon - bh)], fill=(46, 232, 245, 75), width=1)
        x += bw

    vp_x = w * 0.5
    draw.line([(0, horizon), (w, horizon)], fill=(46, 232, 245, 110), width=2)
    for i in range(-12, 13):
        bx = vp_x + i * 145
        draw.line([(vp_x + i * 22, horizon), (bx, h)], fill=(46, 232, 245, 58), width=1)
    for row in range(1, 12):
        frac = (row / 12.0) ** 1.85
        gy = int(horizon + frac * (h - horizon))
        draw.line([(0, gy), (w, gy)], fill=(232, 121, 249, 44 + row * 3), width=1)

    c = (46, 232, 245, 90)
    draw.line([(24, 60), (24, 24), (60, 24)], fill=c, width=2)
    draw.line([(w - 60, 24), (w - 24, 24), (w - 24, 60)], fill=c, width=2)
    draw.line([(24, h - 60), (24, h - 24), (60, h - 24)], fill=c, width=2)
    draw.line([(w - 60, h - 24), (w - 24, h - 24), (w - 24, h - 60)], fill=c, width=2)
    return img


def _neon_chat_background() -> Image.Image:
    w, h = 1024, 768
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    base = np.zeros((h, w, 3), dtype=np.float32)
    base[:, :, 0] = 10.0 + 8.0 * (yy / h)
    base[:, :, 1] = 13.0 + 10.0 * (1.0 - yy / h)
    base[:, :, 2] = 24.0 + 14.0 * (xx / w)

    scan = (np.sin(yy * math.pi * 0.5) * 0.5 + 0.5) * 4.5
    base += scan[:, :, None]

    img = Image.fromarray(np.clip(base, 0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(img, "RGBA")

    traces = [
        [(40, 80), (140, 80), (180, 120), (180, 240)],
        [(980, 110), (880, 110), (840, 150), (840, 300)],
        [(60, 680), (180, 680), (220, 640), (220, 520)],
        [(960, 660), (830, 660), (790, 620), (790, 490)],
    ]
    for idx, pts in enumerate(traces):
        col = (46, 232, 245, 72) if idx % 2 == 0 else (232, 121, 249, 66)
        draw.line(pts, fill=col, width=2)
        for px, py in (pts[0], pts[-1]):
            draw.ellipse([px - 4, py - 4, px + 4, py + 4], outline=col, width=2)
    return img


def _neon_home_hero() -> Image.Image:
    w, h = 1280, 420
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    cx, cy = w * 0.5, h * 0.65

    d = np.sqrt(((xx - cx) / 520.0) ** 2 + ((yy - cy) / 260.0) ** 2)
    glow_c = np.exp(-d * d * 1.5)
    d2 = np.sqrt(((xx - cx * 1.25) / 360.0) ** 2 + ((yy - h * 0.35) / 200.0) ** 2)
    glow_m = np.exp(-d2 * d2 * 1.8)

    r = 10.0 + glow_c * 14.0 + glow_m * 74.0
    g = 12.0 + glow_c * 72.0 + glow_m * 16.0
    b = 24.0 + glow_c * 94.0 + glow_m * 82.0
    arr = np.stack([r, g, b], axis=-1)

    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(img, "RGBA")

    draw.line([(0, 310), (w, 310)], fill=(46, 232, 245, 115), width=2)
    for step in range(-8, 9):
        draw.line([(cx + step * 35, 310), (cx + step * 115, h)], fill=(46, 232, 245, 65), width=1)
    for k, rad in enumerate((130, 185, 245)):
        pts = [
            (cx - rad, 310),
            (cx - rad * 0.72, 310 - rad * 0.72),
            (cx + rad * 0.72, 310 - rad * 0.72),
            (cx + rad, 310),
        ]
        col = (46, 232, 245, 110 - k * 25) if k != 1 else (232, 121, 249, 95)
        draw.line(pts, fill=col, width=2)
    return img


def _neon_mascot() -> Image.Image:
    s = 256
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.ellipse([54, 54, 202, 202], fill=(46, 232, 245, 95))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=14))
    img.alpha_composite(glow)

    draw = ImageDraw.Draw(img)
    oct_pts = [
        (86, 28), (170, 28), (228, 86), (228, 170),
        (170, 228), (86, 228), (28, 170), (28, 86),
    ]
    draw.polygon(oct_pts, fill=(14, 19, 38, 242))
    draw.line(oct_pts + [oct_pts[0]], fill=(46, 232, 245, 255), width=5)

    diam = [(128, 52), (204, 128), (128, 204), (52, 128)]
    draw.line(diam + [diam[0]], fill=(232, 121, 249, 220), width=4)

    draw.polygon([(82, 112), (174, 112), (162, 146), (94, 146)], fill=(46, 232, 245, 235))
    draw.rectangle([98, 122, 118, 136], fill=(9, 11, 20, 255))
    draw.rectangle([138, 122, 158, 136], fill=(9, 11, 20, 255))
    return img


def _neon_empty_state() -> Image.Image:
    w, h = 360, 240
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([110, 50, 250, 190], fill=(46, 232, 245, 75))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=16))
    img.alpha_composite(glow)

    draw = ImageDraw.Draw(img)
    cx, cy = 180, 120
    top = (cx, cy - 64)
    left = (cx - 58, cy - 26)
    right = (cx + 58, cy - 26)
    mid = (cx, cy + 10)
    bleft = (cx - 58, cy + 44)
    bright = (cx + 58, cy + 44)
    bottom = (cx, cy + 78)

    draw.polygon([top, right, bright, bottom, bleft, left], fill=(14, 19, 38, 220))
    for a, b in [
        (top, left), (top, right), (left, bleft), (right, bright),
        (bleft, bottom), (bright, bottom), (left, mid), (right, mid), (mid, bottom),
    ]:
        draw.line([a, b], fill=(46, 232, 245, 235), width=3)
    draw.ellipse([cx - 12, cy - 8, cx + 12, cy + 16], fill=(232, 121, 249, 245))
    for i in range(4):
        y = 74 + i * 24
        draw.line([(42, y), (88 - i * 8, y)], fill=(232, 121, 249, 175), width=3)
        draw.line([(272 + i * 8, y), (318, y)], fill=(46, 232, 245, 175), width=3)
    return img


def _neon_sticker_reticle() -> Image.Image:
    s = 200
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    c1 = (46, 232, 245, 230)
    c2 = (232, 121, 249, 210)
    draw.line([(26, 72), (26, 26), (72, 26)], fill=c1, width=4)
    draw.line([(128, 26), (174, 26), (174, 72)], fill=c1, width=4)
    draw.line([(26, 128), (26, 174), (72, 174)], fill=c1, width=4)
    draw.line([(128, 174), (174, 174), (174, 128)], fill=c1, width=4)
    draw.ellipse([58, 58, 142, 142], outline=c2, width=3)
    draw.line([(100, 40), (100, 74)], fill=c1, width=2)
    draw.line([(100, 126), (100, 160)], fill=c1, width=2)
    draw.line([(40, 100), (74, 100)], fill=c1, width=2)
    draw.line([(126, 100), (160, 100)], fill=c1, width=2)
    return img


def _neon_sticker_chevron() -> Image.Image:
    s = 180
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    for k, col in enumerate([(46, 232, 245, 235), (232, 121, 249, 210), (46, 232, 245, 150)]):
        ox = 34 + k * 34
        pts = [(ox, 42), (ox + 34, 90), (ox, 138)]
        draw.line(pts, fill=col, width=7, joint="curve")
    return img


# ---------------------------------------------------------------------------
# 3. PIXEL / RETRÔ — 9-slice RPG borders + transparent-canvas pixel art overlays
# ---------------------------------------------------------------------------


def _pixel_9slice_frame(size: int = 48, border_px: int = 4) -> Image.Image:
    grid = size // 2
    img = Image.new("RGBA", (grid, grid), (0, 0, 0, 0))
    px = img.load()
    assert px is not None

    outer = (22, 24, 44, 255)
    hi = (218, 198, 136, 255)
    mid = (118, 126, 168, 255)
    rivet = (78, 230, 200, 255)

    for y in range(grid):
        for x in range(grid):
            d_edge = min(x, y, grid - 1 - x, grid - 1 - y)
            if d_edge >= border_px:
                continue
            if (x in (0, grid - 1)) and (y in (0, grid - 1)):
                continue
            if d_edge == 0 or d_edge == border_px - 1:
                px[x, y] = outer
            elif d_edge == 1:
                px[x, y] = hi if (x < grid - 2 and y < grid - 2) else mid
            else:
                px[x, y] = mid

    for cx, cy in [(2, 2), (grid - 3, 2), (2, grid - 3), (grid - 3, grid - 3)]:
        px[cx, cy] = rivet

    return img.resize((size, size), Image.Resampling.NEAREST)


def _pixel_app_background() -> Image.Image:
    # Transparent 16-bit tile grid + twinkling pixel stars (reads cleanly on dark & light!)
    g = 128
    arr = np.zeros((g, g, 4), dtype=np.uint8)

    for y in range(g):
        for x in range(g):
            if x % 16 == 0 or y % 16 == 0:
                arr[y, x] = (124, 132, 168, 72)
            elif ((x // 16) + (y // 16)) % 2 == 0 and (x % 4 == 0 and y % 4 == 0):
                arr[y, x] = (124, 132, 168, 38)

    stars = [(14, 18), (52, 10), (96, 26), (26, 74), (78, 62), (112, 94), (42, 110), (88, 116)]
    for idx, (sx, sy) in enumerate(stars):
        col = (64, 198, 180, 175) if idx % 2 == 0 else (216, 182, 94, 175)
        arr[sy, sx] = col
        for dx, dy in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
            arr[(sy + dy) % g, (sx + dx) % g] = (col[0], col[1], col[2], 78)

    return Image.fromarray(arr).resize((512, 512), Image.Resampling.NEAREST)


def _pixel_chat_background() -> Image.Image:
    # Transparent subtle 4x4 Bayer pixel dither tile (128x128 crisp PNG)
    g = 64
    bayer = np.array(
        [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]],
        dtype=np.int32,
    )
    arr = np.zeros((g, g, 4), dtype=np.uint8)
    for y in range(g):
        for x in range(g):
            v = bayer[y % 4, x % 4]
            if v == 0:
                arr[y, x] = (118, 128, 168, 64)
            elif v == 15:
                arr[y, x] = (64, 198, 180, 46)
    return Image.fromarray(arr).resize((128, 128), Image.Resampling.NEAREST)


def _pixel_home_hero() -> Image.Image:
    # Transparent-sky 16-bit pixel mountain silhouette + crescent moon & stars (clean on dark & light!)
    gw, gh = 240, 80
    arr = np.zeros((gh, gw, 4), dtype=np.uint8)

    # Subtle stepped horizon border frame
    arr[0, :] = (120, 128, 168, 90)
    arr[gh - 1, :] = (120, 128, 168, 110)
    arr[:, 0] = (120, 128, 168, 90)
    arr[:, gw - 1] = (120, 128, 168, 90)

    # Pixel crescent moon
    mx, my = 194, 20
    for y in range(my - 9, my + 10):
        for x in range(mx - 9, mx + 10):
            d1 = (x - mx) ** 2 + (y - my) ** 2
            d2 = (x - (mx + 4)) ** 2 + (y - (my - 2)) ** 2
            if d1 <= 64 and d2 >= 42:
                arr[y, x] = (224, 192, 108, 210)

    # Pixel stars in upper sky (kept away from central greeting text)
    rng = np.random.default_rng(303)
    for _ in range(36):
        sx = int(rng.integers(6, gw - 6))
        sy = int(rng.integers(4, 38))
        if 82 <= sx <= 158 and sy >= 18:
            continue
        arr[sy, sx] = (68, 206, 186, 175) if sx % 3 == 0 else (218, 192, 118, 165)

    # Distant & foreground pixel ridges along lower third only (leaves center text crisp!)
    for x in range(gw):
        h1 = int(56 + 10 * math.sin(x * 0.055) + 5 * math.cos(x * 0.13))
        h2 = int(65 + 7 * math.sin(x * 0.08 + 1.4) + 4 * math.cos(x * 0.19))
        arr[min(h1, gh):gh, x] = (112, 122, 164, 72)
        arr[min(h2, gh):gh, x] = (86, 98, 146, 108)
        if 0 <= h2 < gh:
            arr[h2, x] = (64, 206, 184, 200)

    return Image.fromarray(arr).resize((960, 320), Image.Resampling.NEAREST)


def _pixel_mascot() -> Image.Image:
    art = [
        "........................",
        ".........OOOOOO.........",
        "........OCCCCCCOO.......",
        ".......OCCCCCCCCO.......",
        ".......OCCGGGGCCO.......",
        "........OOOOOOOO........",
        "......OOOOOOOOOOOO......",
        ".....OSSSSSSSSSSSSO.....",
        "....OSSLLLLLLLLLLSSO....",
        "....OSLDDDDDDDDDDLSO....",
        "....OSLDCCDDDDCCDLSO....",
        "....OSLDCCDDDDCCDLSO....",
        "....OSLDDDDDDDDDDLSO....",
        "....OSLDDDGDDGDDDLSO....",
        "....OSSLLLLLLLLLLSSO....",
        ".....OSSSSSSSSSSSSO.....",
        "......OOGGGGGGGGOO......",
        ".......OSSSSSSSSO.......",
        "......OOSOOOOOOSOO......",
        "......OO.O....O.OO......",
        ".........O....O.........",
        "........OO....OO........",
        "........................",
        "........................",
    ]
    pal = {
        ".": (0, 0, 0, 0),
        "O": (20, 22, 42, 255),
        "S": (106, 114, 158, 255),
        "L": (222, 226, 244, 255),
        "D": (30, 34, 62, 255),
        "C": (78, 230, 200, 255),
        "G": (236, 204, 122, 255),
    }
    img = Image.new("RGBA", (24, 24), (0, 0, 0, 0))
    px = img.load()
    assert px is not None
    for y, row in enumerate(art):
        for x, ch in enumerate(row):
            px[x, y] = pal[ch]
    return img.resize((192, 192), Image.Resampling.NEAREST)


def _pixel_empty_state() -> Image.Image:
    gw, gh = 40, 28
    img = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rectangle([7, 6, 32, 22], fill=(244, 234, 204, 255), outline=(22, 24, 44, 255))
    draw.rectangle([5, 4, 34, 7], fill=(168, 120, 74, 255), outline=(22, 24, 44, 255))
    draw.rectangle([5, 21, 34, 24], fill=(168, 120, 74, 255), outline=(22, 24, 44, 255))
    draw.line([(11, 11), (25, 11)], fill=(68, 72, 108, 255))
    draw.line([(11, 14), (28, 14)], fill=(68, 72, 108, 255))
    draw.line([(11, 17), (21, 17)], fill=(68, 72, 108, 255))
    draw.polygon([(27, 15), (30, 18), (27, 21), (24, 18)], fill=(78, 230, 200, 255))
    return img.resize((320, 224), Image.Resampling.NEAREST)


def _pixel_sticker_stars() -> Image.Image:
    art = [
        "................",
        ".......C........",
        "......CCC.......",
        "....CCGGGCC.....",
        "......CCC.......",
        ".......C........",
        "................",
        "..G.............",
        ".GGG.......G....",
        "..G.......GGG...",
        "...........G....",
        "................",
        ".....C..........",
        "....CCC.........",
        ".....C..........",
        "................",
    ]
    pal = {".": (0, 0, 0, 0), "C": (78, 230, 200, 255), "G": (244, 220, 142, 255)}
    img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    px = img.load()
    assert px is not None
    for y, row in enumerate(art):
        for x, ch in enumerate(row):
            px[x, y] = pal[ch]
    return img.resize((128, 128), Image.Resampling.NEAREST)


def _pixel_sticker_gem() -> Image.Image:
    art = [
        "................",
        "......OOOO......",
        ".....OCCCCO.....",
        "....OCLLLLCO....",
        "...OCLCCCCLCO...",
        "...OCCCCCCCCO...",
        "....OCCCCCCOO...",
        ".....OCCCCOO....",
        "......OCCOO.....",
        ".......OOO......",
        "................",
        "................",
        "................",
        "................",
        "................",
        "................",
    ]
    pal = {
        ".": (0, 0, 0, 0),
        "O": (22, 24, 44, 255),
        "C": (78, 230, 200, 255),
        "L": (214, 255, 246, 255),
    }
    img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
    px = img.load()
    assert px is not None
    for y, row in enumerate(art):
        for x, ch in enumerate(row):
            px[x, y] = pal[ch]
    return img.resize((128, 128), Image.Resampling.NEAREST)


# ---------------------------------------------------------------------------
# 4. ACONCHEGANTE — transparent linen grain, sunlit rays & botanical overlays
# ---------------------------------------------------------------------------


def _cozy_app_background() -> Image.Image:
    # Subtle woven linen cross-grain + warm organic paper flecks on transparent canvas
    w, h = 1024, 768
    rng = np.random.default_rng(404)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    weave = (np.abs(np.sin(xx * 0.45)) * 0.5 + np.abs(np.sin(yy * 0.45)) * 0.5)
    flecks = rng.uniform(0.0, 1.0, size=(h, w)).astype(np.float32)
    alpha = (weave * 18.0) + np.where(flecks > 0.94, 26.0, 0.0)

    # Gentle warm corner wash (terracotta & sage tint)
    w_tl = np.exp(-(((xx - w * 0.12) / 480.0) ** 2 + ((yy - h * 0.14) / 360.0) ** 2))
    w_br = np.exp(-(((xx - w * 0.88) / 460.0) ** 2 + ((yy - h * 0.86) / 340.0) ** 2))
    alpha += w_tl * 34.0 + w_br * 28.0

    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = np.clip(164.0 + w_tl * 36.0 - w_br * 32.0, 0, 255).astype(np.uint8)
    arr[:, :, 1] = np.clip(134.0 + w_tl * 10.0 + w_br * 12.0, 0, 255).astype(np.uint8)
    arr[:, :, 2] = np.clip(104.0 - w_tl * 16.0 - w_br * 6.0, 0, 255).astype(np.uint8)
    arr[:, :, 3] = np.clip(alpha, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def _cozy_chat_background() -> Image.Image:
    # Subtle bullet-journal dot grid on transparent canvas (512x512 seamless PNG)
    s = 512
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img, "RGBA")
    spacing = 32
    for y in range(spacing // 2, s, spacing):
        for x in range(spacing // 2, s, spacing):
            draw.ellipse([x - 1, y - 1, x + 1, y + 1], fill=(156, 128, 102, 74))
    return img


def _cozy_home_hero() -> Image.Image:
    # Transparent warm watercolor wash + sunlit diagonals + botanical sprig (blends on light & dark!)
    w, h = 1280, 420
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)

    w1 = np.exp(-(((xx - w * 0.22) / 420.0) ** 2 + ((yy - h * 0.38) / 230.0) ** 2))
    w2 = np.exp(-(((xx - w * 0.82) / 400.0) ** 2 + ((yy - h * 0.56) / 220.0) ** 2))

    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, 0] = np.clip(198.0 * w1 + 124.0 * w2 + 160.0 * (1.0 - np.clip(w1 + w2, 0, 1)), 0, 255).astype(np.uint8)
    arr[:, :, 1] = np.clip(138.0 * w1 + 148.0 * w2 + 132.0 * (1.0 - np.clip(w1 + w2, 0, 1)), 0, 255).astype(np.uint8)
    arr[:, :, 2] = np.clip(92.0 * w1 + 112.0 * w2 + 104.0 * (1.0 - np.clip(w1 + w2, 0, 1)), 0, 255).astype(np.uint8)
    arr[:, :, 3] = np.clip((w1 * 56.0 + w2 * 48.0), 0, 255).astype(np.uint8)

    img = Image.fromarray(arr)
    draw = ImageDraw.Draw(img, "RGBA")

    for ox in (40, 270, 500):
        draw.polygon(
            [(ox, 0), (ox + 130, 0), (ox + 280, h), (ox + 150, h)],
            fill=(232, 206, 168, 30),
        )

    stem_pts = [(1050, 405), (1095, 290), (1145, 190), (1205, 95)]
    draw.line(stem_pts, fill=(124, 146, 108, 150), width=4)
    leaves = [
        (1080, 315, -0.7), (1112, 265, 0.5), (1130, 215, -0.6),
        (1168, 165, 0.55), (1188, 120, -0.5),
    ]
    for lx, ly, ang in leaves:
        ca, sa = math.cos(ang), math.sin(ang)
        pts = [
            (lx, ly),
            (lx + ca * 26 - sa * 14, ly + sa * 26 + ca * 14),
            (lx + ca * 56, ly + sa * 56),
            (lx + ca * 26 + sa * 14, ly + sa * 26 - ca * 14),
        ]
        draw.polygon(pts, fill=(128, 152, 112, 128))
    return img


def _cozy_mascot() -> Image.Image:
    s = 256
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.ellipse([26, 26, 230, 230], fill=(238, 224, 202, 195))
    draw.ellipse([54, 182, 202, 208], fill=(168, 75, 38, 255), outline=(66, 44, 34, 255), width=4)
    draw.arc([168, 114, 212, 168], start=-85, end=95, fill=(66, 44, 34, 255), width=12)
    draw.arc([172, 118, 208, 164], start=-85, end=95, fill=(247, 239, 226, 255), width=6)
    draw.rounded_rectangle([66, 102, 184, 192], radius=34, fill=(252, 247, 237, 255), outline=(66, 44, 34, 255), width=5)
    draw.rectangle([71, 132, 179, 154], fill=(168, 75, 38, 225))
    draw.ellipse([70, 94, 180, 116], fill=(142, 82, 46, 255), outline=(66, 44, 34, 255), width=4)
    for sx in (104, 126, 148):
        draw.arc([sx - 12, 46, sx + 12, 88], start=110, end=270, fill=(168, 75, 38, 180), width=5)
    return img


def _cozy_empty_state() -> Image.Image:
    w, h = 360, 240
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle([54, 62, 314, 206], radius=16, fill=(76, 54, 42, 75))
    draw.rounded_rectangle([46, 52, 306, 198], radius=14, fill=(168, 75, 38, 245), outline=(66, 44, 34, 255), width=4)
    draw.rounded_rectangle([58, 60, 294, 188], radius=10, fill=(252, 247, 236, 255), outline=(66, 44, 34, 210), width=3)
    draw.line([(176, 60), (176, 188)], fill=(120, 92, 74, 160), width=3)

    for ly in (84, 104, 124, 144, 164):
        draw.line([(74, ly), (160, ly)], fill=(154, 126, 104, 125), width=2)
        draw.line([(192, ly), (278, ly)], fill=(154, 126, 104, 125), width=2)

    draw.polygon([(234, 52), (254, 52), (254, 118), (244, 106), (234, 118)], fill=(116, 138, 104, 240))
    draw.ellipse([156, 162, 196, 202], fill=(168, 75, 38, 255), outline=(66, 44, 34, 255), width=3)
    draw.ellipse([166, 172, 186, 192], outline=(248, 236, 216, 220), width=2)
    return img


def _cozy_sticker_leaf() -> Image.Image:
    s = 200
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.line([(36, 166), (96, 104), (162, 36)], fill=(110, 128, 96, 220), width=5)
    leaves = [(74, 128, -0.9), (102, 98, 0.4), (124, 74, -0.8), (144, 54, 0.35)]
    for lx, ly, ang in leaves:
        ca, sa = math.cos(ang), math.sin(ang)
        pts = [
            (lx, ly),
            (lx + ca * 22 - sa * 13, ly + sa * 22 + ca * 13),
            (lx + ca * 48, ly + sa * 48),
            (lx + ca * 22 + sa * 13, ly + sa * 22 - ca * 13),
        ]
        draw.polygon(pts, fill=(124, 146, 108, 195))
    return img


def _cozy_sticker_seal() -> Image.Image:
    s = 180
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([26, 26, 154, 154], fill=(168, 75, 38, 215))
    draw.ellipse([38, 38, 142, 142], outline=(250, 240, 224, 215), width=4)
    cx, cy = 90, 90
    for i in range(6):
        a = (i / 6.0) * math.tau
        px = cx + math.cos(a) * 20
        py = cy + math.sin(a) * 20
        draw.ellipse([px - 10, py - 10, px + 10, py + 10], fill=(250, 240, 224, 200))
    draw.ellipse([cx - 8, cy - 8, cx + 8, cy + 8], fill=(168, 75, 38, 255))
    return img


# ---------------------------------------------------------------------------
# Preset assembly
# ---------------------------------------------------------------------------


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

    built: dict[str, tuple[dict[str, Any], dict[str, bytes], dict[str, bytes]]] = {}

    # ------------------------------------------------------------------
    # 1. MANGÁ
    # ------------------------------------------------------------------
    manga_assets: dict[str, bytes] = {}
    manga_licenses: dict[str, bytes] = {}
    add_fonts(["mplus2", "jetbrainsmono"], manga_assets, manga_licenses)
    manga_app_bg = add_img(_manga_app_background(), manga_assets)
    manga_chat_bg = add_img(_manga_chat_background(), manga_assets)
    manga_hero = add_img(_manga_home_hero(), manga_assets)
    manga_mascot = add_img(_manga_mascot(), manga_assets)
    manga_empty = add_img(_manga_empty_state(), manga_assets)
    manga_burst = add_img(_manga_sticker_burst(), manga_assets)
    manga_stamp = add_img(_manga_sticker_stamp(), manga_assets)

    manga_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Mangá",
        "author": "Orin",
        "version": "1.0.0",
        "description": "Papel editorial, retícula de meio-tom, contorno em nanquim e balões de quadrinhos com cauda.",
        "variants": {
            "light": {
                "palette": {
                    "background": "#f5f0e4",
                    "surface": "#fffdf7",
                    "text": "#141418",
                    "accent": "#b81d38",
                },
                "tokens": {
                    "--orin-accent-ink": "#ffffff",
                    "--orin-border-subtle": "#14141838",
                    "--orin-border-focus": "#b81d38",
                    "--orin-text-secondary": "#383530",
                    "--orin-text-muted": "#504b44",
                    "--orin-scrim-strong": "#141418",
                    **_tint_violet_tokens("#b81d38"),
                },
            },
            "dark": {
                "palette": {
                    "background": "#121216",
                    "surface": "#1c1c23",
                    "text": "#f4efe4",
                    "accent": "#ff6b81",
                },
                "tokens": {
                    "--orin-accent-ink": "#1a070b",
                    "--orin-border-subtle": "#f4efe436",
                    "--orin-border-focus": "#ff6b81",
                    "--orin-text-secondary": "#d5cfc3",
                    "--orin-text-muted": "#b2aba0",
                    "--orin-scrim-strong": "#040407",
                    **_tint_violet_tokens("#ff6b81"),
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
            "radius": 0.3,
            "borderWidth": 2,
            "glass": 0,
            "bubble": {"shape": "manga", "tail": True},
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
                "radius": 6,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 4, "y": 4, "blur": 0, "color": "token:--orin-scrim-strong"}],
            },
            "card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 4,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 3, "y": 3, "blur": 0, "color": "token:--orin-scrim-strong"}],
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
                "radius": 4,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 2, "y": 2, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "states": {
                    "hover": {
                        "background": "token:--orin-surface-2",
                        "color": "token:--orin-text-primary",
                        "borderColor": "token:--orin-accent",
                    },
                    "active": {
                        "background": "token:--orin-surface-3",
                        "color": "token:--orin-text-primary",
                        "shadow": [{"x": 0, "y": 0, "blur": 0, "color": "token:--orin-scrim-strong"}],
                    },
                },
            },
            "button-primary": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 4,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 3, "y": 3, "blur": 0, "color": "token:--orin-scrim-strong"}],
                "states": {
                    "hover": {
                        "background": "token:--orin-accent-hover",
                        "color": "token:--orin-accent-ink",
                        "shadow": [{"x": 4, "y": 4, "blur": 0, "color": "token:--orin-scrim-strong"}],
                    }
                },
            },
            "icon-button": {
                "radius": 4,
                "border": {"color": "token:--orin-border-subtle", "width": 1.5, "style": "solid"},
            },
            "tab": {
                "radius": 4,
                "border": {"color": "token:--orin-border-subtle", "width": 1.5, "style": "solid"},
            },
            "chip": {
                "radius": 3,
                "border": {"color": "token:--orin-text-primary", "width": 1.5, "style": "solid"},
            },
            "badge": {
                "radius": 3,
                "border": {"color": "token:--orin-text-primary", "width": 1.5, "style": "solid"},
            },
            "field": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 4,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "modal": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 6,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 5, "y": 5, "blur": 0, "color": "token:--orin-scrim-strong"}],
            },
            "popover": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 4,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 4, "y": 4, "blur": 0, "color": "token:--orin-scrim-strong"}],
            },
            "bubble-user": {
                "background": "token:--orin-accent",
                "color": "token:--orin-accent-ink",
                "radius": 10,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "bubble-assistant": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 10,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "code-block": {
                "background": "token:--orin-surface-2",
                "color": "token:--orin-text-primary",
                "radius": 4,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
            },
            "tool-card": {
                "background": "token:--orin-surface-1",
                "color": "token:--orin-text-primary",
                "radius": 4,
                "border": {"color": "token:--orin-text-primary", "width": 2, "style": "solid"},
                "shadow": [{"x": 3, "y": 3, "blur": 0, "color": "token:--orin-scrim-strong"}],
            },
        },
        "images": {
            "app-background": {
                "image": manga_app_bg,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.92,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.52},
            },
            "chat-background": {
                "image": manga_chat_bg,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.88,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.6},
            },
            "home-hero": {
                "image": manga_hero,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.95,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.48},
            },
            "mascot": {"image": manga_mascot, "opacity": 0.96},
            "empty-state": {"image": manga_empty, "opacity": 0.92},
            "sticker-top-right": {"image": manga_burst, "opacity": 0.36, "maxSize": 116},
            "sticker-bottom-right": {"image": manga_stamp, "opacity": 0.32, "maxSize": 92},
        },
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
    neon_app_bg = add_img(_neon_app_background(), neon_assets)
    neon_chat_bg = add_img(_neon_chat_background(), neon_assets)
    neon_hero = add_img(_neon_home_hero(), neon_assets)
    neon_mascot = add_img(_neon_mascot(), neon_assets)
    neon_empty = add_img(_neon_empty_state(), neon_assets)
    neon_reticle = add_img(_neon_sticker_reticle(), neon_assets)
    neon_chevron = add_img(_neon_sticker_chevron(), neon_assets)

    neon_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Cyberpunk neon",
        "author": "Orin",
        "version": "1.0.0",
        "description": "Fundo noturno profundo, cantos chanfrados, brilho ciano contido, balões recortados e campo flutuante.",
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
        "images": {
            "app-background": {
                "image": neon_app_bg,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.9,
                "veil": {"color": "#090b14", "strength": 0.78},
            },
            "chat-background": {
                "image": neon_chat_bg,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.85,
                "veil": {"color": "#090b14", "strength": 0.84},
            },
            "home-hero": {
                "image": neon_hero,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.92,
                "veil": {"color": "#090b14", "strength": 0.54},
            },
            "mascot": {"image": neon_mascot, "opacity": 0.96},
            "empty-state": {"image": neon_empty, "opacity": 0.92},
            "sticker-top-right": {"image": neon_reticle, "opacity": 0.42, "maxSize": 116},
            "sticker-bottom-right": {"image": neon_chevron, "opacity": 0.34, "maxSize": 92},
        },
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
    add_fonts(["jetbrainsmono"], pixel_assets, pixel_licenses)
    pixel_frame_lg = add_img(_pixel_9slice_frame(48, border_px=4), pixel_assets)
    pixel_frame_sm = add_img(_pixel_9slice_frame(36, border_px=3), pixel_assets)
    pixel_app_bg = add_img(_pixel_app_background(), pixel_assets)
    pixel_chat_bg = add_img(_pixel_chat_background(), pixel_assets)
    pixel_hero = add_img(_pixel_home_hero(), pixel_assets)
    pixel_mascot = add_img(_pixel_mascot(), pixel_assets)
    pixel_empty = add_img(_pixel_empty_state(), pixel_assets)
    pixel_stars = add_img(_pixel_sticker_stars(), pixel_assets)
    pixel_gem = add_img(_pixel_sticker_gem(), pixel_assets)

    frame_lg = {"image": pixel_frame_lg, "slice": [10, 10, 10, 10], "width": 5, "repeat": "round"}
    frame_sm = {"image": pixel_frame_sm, "slice": [8, 8, 8, 8], "width": 4, "repeat": "round"}

    pixel_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Pixel retrô",
        "author": "Orin",
        "version": "1.0.0",
        "description": "Moldura em 9 fatias, balões pixelados e paleta de console 16 bits, mantendo fonte limpa no texto corrido.",
        "variants": {
            "dark": {
                "palette": {
                    "background": "#141428",
                    "surface": "#1f213d",
                    "text": "#f6f1de",
                    "accent": "#4ee6c8",
                },
                "tokens": {
                    "--orin-accent-ink": "#0b1e1d",
                    "--orin-border-subtle": "#8c94c866",
                    "--orin-border-focus": "#4ee6c8",
                    "--orin-text-secondary": "#d0d2eb",
                    "--orin-text-muted": "#adb2d6",
                    **_tint_violet_tokens("#4ee6c8"),
                },
            },
            "light": {
                "palette": {
                    "background": "#ede7d3",
                    "surface": "#fcf8ec",
                    "text": "#191d36",
                    "accent": "#1c6e78",
                },
                "tokens": {
                    "--orin-accent-ink": "#ffffff",
                    "--orin-border-subtle": "#191d3645",
                    "--orin-border-focus": "#1c6e78",
                    "--orin-text-secondary": "#383e5e",
                    "--orin-text-muted": "#4e5478",
                    **_tint_violet_tokens("#1c6e78"),
                },
            },
        },
        # Schema v1 exposes only whole-UI `typography.ui` and `typography.code`.
        # We deliberately avoid the `pixel` bitmap stack on `ui` to keep running prose legible.
        "typography": {
            "ui": {"stack": "system"},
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
        "images": {
            "app-background": {
                "image": pixel_app_bg,
                "fit": "original",
                "position": {"x": 0, "y": 0},
                "repeat": "repeat",
                "opacity": 0.92,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.5},
            },
            "chat-background": {
                "image": pixel_chat_bg,
                "fit": "original",
                "position": {"x": 0, "y": 0},
                "repeat": "repeat",
                "opacity": 0.88,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.56},
            },
            "home-hero": {
                "image": pixel_hero,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.96,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.46},
            },
            "mascot": {"image": pixel_mascot, "opacity": 0.96},
            "empty-state": {"image": pixel_empty, "opacity": 0.94},
            "sticker-top-right": {"image": pixel_stars, "opacity": 0.55, "maxSize": 100},
            "sticker-bottom-right": {"image": pixel_gem, "opacity": 0.46, "maxSize": 84},
        },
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
    cozy_app_bg = add_img(_cozy_app_background(), cozy_assets)
    cozy_chat_bg = add_img(_cozy_chat_background(), cozy_assets)
    cozy_hero = add_img(_cozy_home_hero(), cozy_assets)
    cozy_mascot = add_img(_cozy_mascot(), cozy_assets)
    cozy_empty = add_img(_cozy_empty_state(), cozy_assets)
    cozy_leaf = add_img(_cozy_sticker_leaf(), cozy_assets)
    cozy_seal = add_img(_cozy_sticker_seal(), cozy_assets)

    cozy_doc: dict[str, Any] = {
        "schemaVersion": 1,
        "name": "Aconchegante",
        "author": "Orin",
        "version": "1.0.0",
        "description": "Papel quente, cantos macios, textura suave de linho e tons terrosos para leitura confortável.",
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
        "images": {
            "app-background": {
                "image": cozy_app_bg,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.92,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.48},
            },
            "chat-background": {
                "image": cozy_chat_bg,
                "fit": "original",
                "position": {"x": 0, "y": 0},
                "repeat": "repeat",
                "opacity": 0.88,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.54},
            },
            "home-hero": {
                "image": cozy_hero,
                "fit": "cover",
                "position": {"x": 50, "y": 50},
                "repeat": "no-repeat",
                "opacity": 0.95,
                "veil": {"color": "token:--orin-page-bg", "strength": 0.46},
            },
            "mascot": {"image": cozy_mascot, "opacity": 0.95},
            "empty-state": {"image": cozy_empty, "opacity": 0.92},
            "sticker-top-right": {"image": cozy_leaf, "opacity": 0.36, "maxSize": 124},
            "sticker-bottom-right": {"image": cozy_seal, "opacity": 0.3, "maxSize": 88},
        },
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
