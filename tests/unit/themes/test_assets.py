"""Unit tests for theme image normalization, luminance, precomputed blur and WOFF2 font validation."""

from __future__ import annotations

import hashlib
import io
import struct
from pathlib import Path

import pytest
from PIL import Image, PngImagePlugin

from agentos.themes.assets import (
    BLUR_RADII,
    MAX_FONT_BYTES,
    MAX_IMAGE_BYTES,
    get_or_create_blurred_image,
    measure_luminance,
    normalize_image,
    validate_font_woff2,
)
from agentos.themes.models import ThemeAssetError


def make_png_bytes(
    size: tuple[int, int] = (32, 32),
    color: tuple[int, ...] = (120, 80, 200, 255),
    mode: str = "RGBA",
    text_meta: dict[str, str] | None = None,
) -> bytes:
    img = Image.new(mode, size, color)
    buf = io.BytesIO()
    pnginfo = None
    if text_meta:
        pnginfo = PngImagePlugin.PngInfo()
        for k, v in text_meta.items():
            pnginfo.add_text(k, v)
    img.save(buf, format="PNG", pnginfo=pnginfo)
    return buf.getvalue()


def make_jpeg_bytes(
    size: tuple[int, int] = (64, 40),
    color: tuple[int, int, int] = (200, 100, 50),
    orientation: int | None = None,
) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    kwargs: dict[str, object] = {"format": "JPEG", "quality": 90}
    if orientation is not None:
        exif = Image.Exif()
        exif[274] = orientation  # Orientation tag
        kwargs["exif"] = exif.tobytes()
    img.save(buf, **kwargs)
    return buf.getvalue()


def make_valid_woff2(payload: bytes = b"fake-compressed-font-stream-123456") -> bytes:
    total_len = 48 + len(payload)
    header = struct.pack(
        ">4sIIHHI I HH III II".replace(" ", ""),
        b"wOF2",
        0x00010000,  # TrueType flavor
        total_len,
        4,  # numTables
        0,  # reserved
        1024,  # totalSfntSize
        len(payload),  # totalCompressedSize
        1,  # majorVersion
        0,  # minorVersion
        0,  # metaOffset
        0,  # metaLength
        0,  # metaOrigLength
        0,  # privOffset
        0,  # privLength
    )
    assert len(header) == 48
    return header + payload


def test_normalize_jpeg_applies_exif_and_strips_metadata() -> None:
    # 60x30 image with EXIF Orientation=6 (rotate 90 CW -> becomes 30x60)
    raw = make_jpeg_bytes((60, 30), orientation=6)
    result = normalize_image(raw)

    assert result.ext == "webp"
    assert result.kind == "image"
    assert result.width == 30
    assert result.height == 60
    assert result.sha256 == hashlib.sha256(result.data).hexdigest()
    assert result.name == f"{result.sha256}.webp"
    assert b"Exif" not in result.data

    # Idempotence: normalizing again produces identical bytes & sha256
    again = normalize_image(result.data)
    assert again.data == result.data
    assert again.sha256 == result.sha256
    assert again.ext == "webp"


def test_normalize_small_png_preserves_png_losslessly_and_strips_metadata() -> None:
    raw = make_png_bytes((64, 64), (255, 0, 128, 255), text_meta={"Author": "secret", "Comment": "strip me"})
    result = normalize_image(raw)

    assert result.ext == "png"
    assert result.width == 64
    assert result.height == 64
    assert b"secret" not in result.data
    assert b"strip me" not in result.data
    assert result.sha256 == hashlib.sha256(result.data).hexdigest()

    # Re-normalizing is byte-for-byte idempotent
    again = normalize_image(result.data)
    assert again.data == result.data
    assert again.sha256 == result.sha256


def test_normalize_large_png_converts_to_webp_and_is_idempotent() -> None:
    # Includes alpha transparency to exercise VP8X + ALPH clean-WebP fast path
    raw = make_png_bytes((600, 600), (40, 80, 120, 180))
    result = normalize_image(raw)
    assert result.ext == "webp"

    again = normalize_image(result.data)
    assert again.data == result.data
    assert again.sha256 == result.sha256


def test_rejects_svg_even_renamed_as_png() -> None:
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><rect width="10" height="10"/></svg>'
    with pytest.raises(ThemeAssetError):
        normalize_image(svg)


def test_rejects_animated_webp_and_apng() -> None:
    f1 = Image.new("RGBA", (16, 16), (255, 0, 0, 255))
    f2 = Image.new("RGBA", (16, 16), (0, 255, 0, 255))

    webp_buf = io.BytesIO()
    f1.save(webp_buf, format="WEBP", save_all=True, append_images=[f2], duration=100)
    with pytest.raises(ThemeAssetError):
        normalize_image(webp_buf.getvalue())

    apng_buf = io.BytesIO()
    f1.save(apng_buf, format="PNG", save_all=True, append_images=[f2], duration=100)
    with pytest.raises(ThemeAssetError):
        normalize_image(apng_buf.getvalue())


def test_rejects_oversized_dimensions_and_bytes() -> None:
    with pytest.raises(ThemeAssetError):
        normalize_image(b"\x00" * (MAX_IMAGE_BYTES + 1))

    # Minimal 4097x1 PNG exceeds 4096px side limit
    wide = make_png_bytes((4097, 1), (0, 0, 0, 255))
    with pytest.raises(ThemeAssetError):
        normalize_image(wide)


def test_rejects_decompression_bomb_png_header() -> None:
    # Craft a PNG with IHDR declaring 20000x20000 pixels (400M pixels)
    img = Image.new("RGB", (1, 1), (0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    data = bytearray(buf.getvalue())
    # Patch width & height in IHDR (offsets 16..24) and recompute IHDR CRC (offsets 29..33)
    import zlib

    struct.pack_into(">II", data, 16, 20000, 20000)
    crc = zlib.crc32(bytes(data[12:29])) & 0xFFFFFFFF
    struct.pack_into(">I", data, 29, crc)
    with pytest.raises(ThemeAssetError):
        normalize_image(bytes(data))


def test_luminance_respects_alpha_and_percentiles() -> None:
    black = Image.new("RGBA", (16, 16), (0, 0, 0, 255))
    luma_black = measure_luminance(black)
    assert luma_black["p5"] == pytest.approx(0.0, abs=1e-3)
    assert luma_black["p95"] == pytest.approx(0.0, abs=1e-3)

    white = Image.new("RGBA", (16, 16), (255, 255, 255, 255))
    luma_white = measure_luminance(white)
    assert luma_white["p5"] == pytest.approx(1.0, abs=1e-3)
    assert luma_white["p95"] == pytest.approx(1.0, abs=1e-3)

    # 90% fully transparent (0,0,0,0) + 10% opaque white (255,255,255,255):
    # Transparent pixels must NOT drag p5 down to 0!
    sticker = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    for x in range(10):
        sticker.putpixel((x, 0), (255, 255, 255, 255))
    luma_sticker = measure_luminance(sticker)
    assert luma_sticker["p5"] == pytest.approx(1.0, abs=1e-3)
    assert luma_sticker["p95"] == pytest.approx(1.0, abs=1e-3)

    # Half black, half white (opaque)
    split = Image.new("RGBA", (20, 10), (0, 0, 0, 255))
    for y in range(10):
        for x in range(10, 20):
            split.putpixel((x, y), (255, 255, 255, 255))
    luma_split = measure_luminance(split)
    assert luma_split["p5"] == pytest.approx(0.0, abs=1e-3)
    assert luma_split["p95"] == pytest.approx(1.0, abs=1e-3)


def test_precomputed_blur_generation_and_caching(tmp_path: Path) -> None:
    assets_dir = tmp_path / "assets"
    assets_dir.mkdir()
    norm = normalize_image(make_png_bytes((48, 48), (10, 150, 220, 255)))
    (assets_dir / norm.name).write_bytes(norm.data)

    for radius in BLUR_RADII:
        out = get_or_create_blurred_image(assets_dir, norm.sha256, radius)
        assert out.is_file()
        assert out.parent == assets_dir / "derived"
        assert out.name == f"{norm.sha256}.blur{radius}.webp"
        with Image.open(out) as im:
            assert im.format == "WEBP"
            assert im.size == (48, 48)

    # Calling again reuses existing file without error
    cached_path = get_or_create_blurred_image(assets_dir, norm.sha256, 8)
    mtime1 = cached_path.stat().st_mtime_ns
    cached_path2 = get_or_create_blurred_image(assets_dir, norm.sha256, 8)
    assert cached_path2 == cached_path
    assert cached_path2.stat().st_mtime_ns == mtime1

    # Invalid radius rejected
    with pytest.raises(ThemeAssetError):
        get_or_create_blurred_image(assets_dir, norm.sha256, 5)
    with pytest.raises(ThemeAssetError):
        get_or_create_blurred_image(assets_dir, norm.sha256, 0)


def test_woff2_font_validation() -> None:
    raw = make_valid_woff2()
    result = validate_font_woff2(raw)
    assert result.kind == "font"
    assert result.ext == "woff2"
    assert result.sha256 == hashlib.sha256(raw).hexdigest()
    assert result.bytes == len(raw)

    # Bad signature (WOFF1 / TTF / junk)
    with pytest.raises(ThemeAssetError):
        validate_font_woff2(b"wOFF" + raw[4:])

    # Declared length mismatch
    bad_len = bytearray(raw)
    struct.pack_into(">I", bad_len, 8, len(raw) + 10)
    with pytest.raises(ThemeAssetError):
        validate_font_woff2(bytes(bad_len))

    # Reserved field non-zero
    bad_reserved = bytearray(raw)
    struct.pack_into(">H", bad_reserved, 14, 1)
    with pytest.raises(ThemeAssetError):
        validate_font_woff2(bytes(bad_reserved))

    # Exceeds 2 MB
    with pytest.raises(ThemeAssetError):
        validate_font_woff2(b"wOF2" + b"\x00" * MAX_FONT_BYTES)


def test_large_pixel_art_is_kept_lossless_and_idempotent() -> None:
    palette = [(255, 0, 64, 255), (0, 200, 255, 255), (20, 20, 40, 255), (0, 0, 0, 0)]
    small = Image.new("RGBA", (32, 32))
    small.putdata([palette[(x * 3 + y * 7) % 4] for y in range(32) for x in range(32)])
    big = small.resize((640, 640), Image.Resampling.NEAREST)
    buf = io.BytesIO()
    big.save(buf, format="PNG")
    first = normalize_image(buf.getvalue())
    assert first.ext == "webp"
    with Image.open(io.BytesIO(first.data)) as stored:
        assert stored.convert("RGBA").tobytes() == big.tobytes()
    assert normalize_image(first.data).sha256 == first.sha256
