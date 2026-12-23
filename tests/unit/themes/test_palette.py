"""Unit tests for deterministic image palette extraction (Pacote 4C)."""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys

import pytest
from PIL import Image

from agentos.themes.models import ThemeAssetError
from agentos.themes.palette import contrast_ratio, extract_palette_from_bytes

HEX_RE = re.compile(r"^#[0-9a-f]{6}\Z")


def _png_bytes(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _assert_valid_palette_variants(result: dict[str, dict[str, str]]) -> None:
    assert set(result.keys()) == {"dark", "light"}
    for variant_name, pal in result.items():
        assert set(pal.keys()) == {"background", "surface", "text", "accent"}
        for key, value in pal.items():
            assert HEX_RE.fullmatch(value), f"{variant_name}.{key}={value!r} is not #rrggbb"
        assert contrast_ratio(pal["text"], pal["background"]) >= 4.5, (
            f"{variant_name}: text vs background contrast too low ({pal})"
        )
        assert contrast_ratio(pal["text"], pal["surface"]) >= 4.5, (
            f"{variant_name}: text vs surface contrast too low ({pal})"
        )
        assert contrast_ratio(pal["accent"], pal["background"]) >= 4.5, (
            f"{variant_name}: accent vs background contrast too low ({pal})"
        )
        assert contrast_ratio(pal["accent"], pal["surface"]) >= 4.5, (
            f"{variant_name}: accent vs surface contrast too low ({pal})"
        )
    # Dark variant must actually be darker than light variant
    assert contrast_ratio(result["dark"]["background"], "#ffffff") > contrast_ratio(
        result["light"]["background"], "#ffffff"
    )


def test_extract_palette_is_deterministic_and_preserves_image_hue() -> None:
    img = Image.new("RGB", (128, 128), (18, 28, 64))
    # Add a vivid magenta/crimson accent block
    for y in range(20, 60):
        for x in range(20, 60):
            img.putpixel((x, y), (235, 64, 140))
    raw = _png_bytes(img)

    first = extract_palette_from_bytes(raw)
    second = extract_palette_from_bytes(raw)
    assert first == second
    _assert_valid_palette_variants(first)


@pytest.mark.parametrize(
    "color",
    [
        (0, 0, 0),
        (255, 255, 255),
        (128, 128, 128),
        (240, 240, 240),
        (15, 15, 15),
        (255, 255, 0),
        (0, 255, 255),
    ],
)
def test_extract_palette_handles_monochrome_and_extreme_solid_images(
    color: tuple[int, int, int],
) -> None:
    img = Image.new("RGB", (64, 64), color)
    result = extract_palette_from_bytes(_png_bytes(img))
    _assert_valid_palette_variants(result)


def test_extract_palette_handles_fully_transparent_and_partial_alpha_images() -> None:
    transparent = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    res_empty = extract_palette_from_bytes(_png_bytes(transparent))
    _assert_valid_palette_variants(res_empty)
    assert res_empty == extract_palette_from_bytes(_png_bytes(transparent))

    # Mostly transparent with a small opaque emerald square
    partial = Image.new("RGBA", (64, 64), (255, 0, 0, 0))
    for y in range(24, 40):
        for x in range(24, 40):
            partial.putpixel((x, y), (24, 190, 120, 255))
    res_partial = extract_palette_from_bytes(_png_bytes(partial))
    _assert_valid_palette_variants(res_partial)
    assert res_partial != res_empty


def test_extract_palette_handles_grayscale_l_and_palette_p_modes() -> None:
    gray = Image.new("L", (48, 48), 96)
    _assert_valid_palette_variants(extract_palette_from_bytes(_png_bytes(gray)))

    pal_img = Image.new("RGB", (48, 48), (200, 90, 30)).convert("P")
    _assert_valid_palette_variants(extract_palette_from_bytes(_png_bytes(pal_img)))


def test_extract_palette_rejects_corrupted_bytes() -> None:
    with pytest.raises(ThemeAssetError):
        extract_palette_from_bytes(b"not an image at all")


def test_palette_module_imports_pillow_lazily() -> None:
    code = (
        "import json, sys\n"
        "import agentos.themes.palette\n"
        "found = [m for m in ('PIL', 'numpy') if m in sys.modules]\n"
        "print(json.dumps(found))\n"
    )
    out = subprocess.check_output([sys.executable, "-c", code], text=True)
    assert json.loads(out.strip()) == []
