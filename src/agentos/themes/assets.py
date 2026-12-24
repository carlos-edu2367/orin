"""Image normalization, luminance analysis, precomputed blur and WOFF2 font validation.

Deterministic image reencoding policy:
- Accepted input formats (by Pillow magic/format, never by filename): PNG, WebP, JPEG, GIF.
- APNG, SVG, decompression bombs, files > 10 MB or dimensions > 4096 px per side are rejected.
- Animated WebP keeps its frames as they are, only without metadata. Animated GIF becomes animated WebP,
  so the theme package and the served names stay `<sha256>.webp`. Frames and decoded pixels are capped.
  `blur0` is the still first frame, shown when the person reduces motion; blurred versions are still too.
- EXIF orientation is applied before encoding and all metadata (EXIF, XMP, ICC, text chunks)
  is stripped.
- Output format rule:
  - Small PNG images (max(width, height) <= 512 px, e.g. pixel art, 9-slice frames, tileable
    textures, mascots) are stored losslessly as clean PNG.
  - Larger PNG images with up to 256 distinct colors (big pixel art) are stored as lossless WebP.
  - All other images (JPEG, WebP, or PNG > 512 px such as backgrounds) are stored as clean WebP
    (quality=88, method=4).
- Idempotence: if input bytes are already a valid, non-animated, metadata-free clean PNG (when
  max(w, h) <= 512) or clean WebP (any valid size <= 4096) with no EXIF orientation pending and
  no trailing bytes, the original bytes are preserved intact so export -> import yields the
  exact same SHA-256 hash and theme ETag.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import struct
import tempfile
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .models import ThemeAssetError, ThemeNotFoundError

# numpy and PIL are imported inside the functions that use them: the API must not load them at boot.
if TYPE_CHECKING:
    from PIL import Image

MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_IMAGE_DIMENSION = 4096
MAX_IMAGE_PIXELS = MAX_IMAGE_DIMENSION * MAX_IMAGE_DIMENSION  # 16,777,216 px
MAX_TOTAL_IMAGE_PIXELS = 200_000_000  # 200 megapixels cap across referenced images per theme
# An animation is decoded, and a GIF encoded, frame by frame: about 0.035 s per megapixel (measured), so 10 s here.
MAX_ANIMATION_FRAMES = 600
MAX_ANIMATION_PIXELS = 300_000_000
MAX_IMPORT_ANIMATION_PIXELS = 4 * MAX_ANIMATION_PIXELS
# Browsers play a frame of up to 10 ms at 100 ms; the converted file keeps the speed people saw in the GIF.
GIF_MIN_FRAME_MS = 10
GIF_DEFAULT_FRAME_MS = 100
LUMA_SAMPLE_FRAMES = 8
PIXEL_ART_PNG_MAX_SIDE = 512
PIXEL_ART_MAX_COLORS = 256

MAX_FONT_BYTES = 2 * 1024 * 1024  # 2 MB
WOFF2_HEADER_SIZE = 48
WOFF2_SIGNATURE = b"wOF2"
WOFF2_VALID_FLAVORS = frozenset({0x00010000, 0x4F54544F, 0x74727565, 0x74746366})

BLUR_RADII: tuple[int, ...] = (4, 8, 12, 16, 24, 32, 40)
# Radius of the derived name that serves the still first frame of an animated image.
STILL_FRAME = 0
ALLOWED_IMAGE_FORMATS = frozenset({"PNG", "WEBP", "JPEG", "GIF"})
ANIMATED_FORMATS = frozenset({"WEBP", "GIF"})

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CLEAN_PNG_CHUNKS = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"})
_CLEAN_WEBP_CHUNKS = frozenset({b"VP8 ", b"VP8L", b"VP8X", b"ALPH"})
_WEBP_FRAME_CHUNKS = frozenset({b"VP8 ", b"VP8L", b"ALPH"})
_ANMF_HEADER_SIZE = 16
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")

ASSET_MEDIA_TYPES: dict[str, str] = {
    "webp": "image/webp",
    "png": "image/png",
    "woff2": "font/woff2",
}


@dataclass(frozen=True, slots=True)
class NormalizedAsset:
    """Validated and normalized theme asset (image or WOFF2 font)."""

    data: bytes
    sha256: str
    ext: str
    kind: Literal["image", "font"]
    bytes: int
    width: int | None = None
    height: int | None = None
    luma: dict[str, float] | None = None
    animated: bool = False

    @property
    def name(self) -> str:
        return f"{self.sha256}.{self.ext}"

    def to_metadata_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "bytes": self.bytes,
        }
        if self.kind == "image":
            payload["width"] = self.width
            payload["height"] = self.height
            payload["luma"] = dict(self.luma or {"p5": 0.0, "p95": 0.0})
            if self.animated:
                payload["animated"] = True
        return payload


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp_", suffix=target.suffix or ".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _is_clean_png(raw: bytes) -> bool:
    """True iff raw is a strictly metadata-free PNG with no extra chunks or trailing bytes."""
    if len(raw) < 33 or raw[:8] != _PNG_SIGNATURE:
        return False
    pos = 8
    total = len(raw)
    seen_ihdr = False
    seen_iend = False
    while pos + 12 <= total:
        length = struct.unpack_from(">I", raw, pos)[0]
        chunk_type = raw[pos + 4 : pos + 8]
        chunk_end = pos + 12 + length
        if chunk_end > total:
            return False
        if not seen_ihdr:
            if chunk_type != b"IHDR":
                return False
            seen_ihdr = True
        if chunk_type not in _CLEAN_PNG_CHUNKS:
            return False
        pos = chunk_end
        if chunk_type == b"IEND":
            seen_iend = True
            break
    return seen_ihdr and seen_iend and pos == total


def _is_clean_webp(raw: bytes) -> bool:
    """True iff raw is a strictly metadata-free, non-animated WebP with no trailing bytes."""
    if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        return False
    riff_size = struct.unpack_from("<I", raw, 4)[0]
    if 8 + riff_size != len(raw):
        return False
    pos = 12
    total = len(raw)
    seen_image_chunk = False
    while pos + 8 <= total:
        fourcc = raw[pos : pos + 4]
        chunk_size = struct.unpack_from("<I", raw, pos + 4)[0]
        padded_size = chunk_size + (chunk_size & 1)
        chunk_end = pos + 8 + padded_size
        if chunk_end > total:
            return False
        if fourcc not in _CLEAN_WEBP_CHUNKS:
            return False
        if fourcc == b"VP8X":
            if chunk_size < 10:
                return False
            flags = raw[pos + 8]
            # Disallow ICCP (bit 5), EXIF (bit 3), XMP (bit 2), ANIM (bit 1).
            if flags & 0b0010_1110:
                return False
        if fourcc in (b"VP8 ", b"VP8L"):
            seen_image_chunk = True
        pos = chunk_end
    return seen_image_chunk and pos == total


def _webp_chunks(raw: bytes, start: int, end: int) -> list[tuple[bytes, bytes]]:
    chunks: list[tuple[bytes, bytes]] = []
    pos = start
    while pos + 8 <= end:
        size = struct.unpack_from("<I", raw, pos + 4)[0]
        data_end = pos + 8 + size
        if data_end > end:
            raise ThemeAssetError("Animated WebP is truncated")
        chunks.append((raw[pos : pos + 4], raw[pos + 8 : data_end]))
        pos = data_end + (size & 1)
    return chunks


def _webp_chunk(fourcc: bytes, data: bytes) -> bytes:
    return fourcc + struct.pack("<I", len(data)) + data + (b"\x00" if len(data) & 1 else b"")


def _clean_animated_webp(raw: bytes) -> bytes:
    """Rebuild the container with only the animation in it. Frames are copied, so a clean file keeps its hash."""
    if len(raw) < 12 or raw[:4] != b"RIFF" or raw[8:12] != b"WEBP":
        raise ThemeAssetError("Image is not a valid animated WebP")
    end = min(len(raw), 8 + struct.unpack_from("<I", raw, 4)[0])
    body = b""
    for fourcc, data in _webp_chunks(raw, 12, end):
        if fourcc == b"VP8X" and len(data) >= 10:
            # Alpha (bit 4) and animation (bit 1) stay; ICC, EXIF and XMP go with their chunks.
            body += _webp_chunk(fourcc, bytes([data[0] & 0b0001_0010]) + data[1:10])
        elif fourcc == b"ANIM":
            body += _webp_chunk(fourcc, data[:6])
        elif fourcc == b"ANMF" and len(data) > _ANMF_HEADER_SIZE:
            frame = b"".join(
                _webp_chunk(name, content)
                for name, content in _webp_chunks(data, _ANMF_HEADER_SIZE, len(data))
                if name in _WEBP_FRAME_CHUNKS
            )
            body += _webp_chunk(fourcc, data[:_ANMF_HEADER_SIZE] + frame)
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


def _measure_animation_luminance(img: Image.Image) -> dict[str, float]:
    """The darkest and lightest the animation gets, over frames spread along it: the veil must work for all of them."""
    count = int(getattr(img, "n_frames", 1))
    step = max(1, -(-count // LUMA_SAMPLE_FRAMES))
    samples = []
    for index in range(0, count, step):
        img.seek(index)
        samples.append(measure_luminance(img))
    return {"p5": min(s["p5"] for s in samples), "p95": max(s["p95"] for s in samples)}


def _normalize_animation(img: Image.Image, raw_bytes: bytes) -> NormalizedAsset:
    """Store an animated WebP without metadata, or a GIF converted to animated WebP."""
    from PIL import Image

    width, height = img.size
    count = int(getattr(img, "n_frames", 1))
    if count > MAX_ANIMATION_FRAMES:
        raise ThemeAssetError(f"Animation has too many frames ({count}); the limit is {MAX_ANIMATION_FRAMES} frames")
    if width * height * count > MAX_ANIMATION_PIXELS:
        raise ThemeAssetError(
            f"Animation is too long for its size ({width}x{height}, {count} frames); "
            f"the limit is {MAX_ANIMATION_PIXELS // 1_000_000} megapixels across all frames"
        )

    durations: list[int] = []
    for index in range(count):
        img.seek(index)
        img.load()  # full decode: a truncated or corrupt frame fails here
        duration = int(img.info.get("duration", 0) or 0)
        durations.append(duration if duration > GIF_MIN_FRAME_MS else GIF_DEFAULT_FRAME_MS)

    if (img.format or "").upper() == "WEBP":
        encoded = _clean_animated_webp(raw_bytes)
    else:
        # A GIF without a loop count plays once; "loop" is how many times it repeats after that (0 = forever).
        repeats = img.info.get("loop")
        loop = 1 if repeats is None else (0 if repeats == 0 else int(repeats) + 1)
        small = max(width, height) <= PIXEL_ART_PNG_MAX_SIDE
        img.seek(0)
        buf = io.BytesIO()
        img.save(
            buf, format="WEBP", save_all=True, duration=durations, loop=min(loop, 65_535),
            lossless=small, quality=20 if small else 80, method=0, exif=b"", icc_profile=b"", xmp=b"",
        )
        encoded = _clean_animated_webp(buf.getvalue())
    if len(encoded) > MAX_IMAGE_BYTES:
        raise ThemeAssetError(f"Encoded image exceeds {MAX_IMAGE_BYTES} bytes limit")

    with Image.open(io.BytesIO(encoded)) as stored:
        animated = int(getattr(stored, "n_frames", 1)) > 1
        luma = _measure_animation_luminance(stored)
    return NormalizedAsset(
        data=encoded,
        sha256=hashlib.sha256(encoded).hexdigest(),
        ext="webp",
        kind="image",
        bytes=len(encoded),
        width=width,
        height=height,
        luma=luma,
        animated=animated,
    )


def _should_keep_png(source_format: str, width: int, height: int) -> bool:
    return source_format == "PNG" and max(width, height) <= PIXEL_ART_PNG_MAX_SIDE


def _strip_to_clean_image(img: Image.Image) -> Image.Image:
    """Copy raw pixels into a fresh PIL Image with zero metadata in img.info."""
    from PIL import Image

    has_alpha = "A" in img.getbands() or (img.mode == "P" and "transparency" in img.info)
    target_mode = "RGBA" if has_alpha else "RGB"
    converted = img.convert(target_mode)
    return Image.frombytes(target_mode, converted.size, converted.tobytes())


def measure_luminance(img: Image.Image) -> dict[str, float]:
    """Measure relative luminance 5th and 95th percentiles weighted by alpha channel.

    Fully transparent pixels (alpha == 0) do not contribute to luminance so transparent
    stickers/icons are not pulled toward 0. If the entire image is transparent, returns
    {"p5": 0.0, "p95": 0.0}.
    """
    import numpy as np

    rgba = img.convert("RGBA")
    arr = np.asarray(rgba, dtype=np.uint8)
    h, w = arr.shape[:2]
    max_side = max(h, w)
    if max_side > 1024:
        step = max(1, max_side // 512)
        arr = arr[::step, ::step]

    alpha = arr[:, :, 3].reshape(-1)
    visible = alpha > 0
    if not np.any(visible):
        return {"p5": 0.0, "p95": 0.0}

    rgb = arr[:, :, :3].reshape(-1, 3)[visible].astype(np.float32) / 255.0
    weights = alpha[visible].astype(np.float64)

    # WCAG / sRGB linearization
    linear = np.where(rgb <= 0.04045, rgb / 12.92, np.power((rgb + 0.055) / 1.055, 2.4))
    luma = (
        0.2126 * linear[:, 0]
        + 0.7152 * linear[:, 1]
        + 0.0722 * linear[:, 2]
    )

    order = np.argsort(luma, kind="mergesort")
    sorted_luma = luma[order]
    cdf = np.cumsum(weights[order])
    total_weight = cdf[-1]

    idx_p5 = int(np.searchsorted(cdf, 0.05 * total_weight, side="left"))
    idx_p95 = int(np.searchsorted(cdf, 0.95 * total_weight, side="left"))
    idx_p5 = min(max(idx_p5, 0), len(sorted_luma) - 1)
    idx_p95 = min(max(idx_p95, 0), len(sorted_luma) - 1)

    p5 = float(np.clip(sorted_luma[idx_p5], 0.0, 1.0))
    p95 = float(np.clip(sorted_luma[idx_p95], 0.0, 1.0))
    return {"p5": round(p5, 4), "p95": round(p95, 4)}


def peek_image_dimensions(raw_bytes: bytes) -> tuple[int, int]:
    """Quickly validate image header and return (width, height) without decoding pixel buffers."""
    from PIL import Image, UnidentifiedImageError

    if not raw_bytes:
        raise ThemeAssetError("Image file is empty")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ThemeAssetError(f"Image exceeds {MAX_IMAGE_BYTES} bytes limit")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw_bytes)) as img:
                fmt = (img.format or "").upper()
                if fmt not in ALLOWED_IMAGE_FORMATS:
                    raise ThemeAssetError("Image must be a valid PNG, WebP, JPEG or GIF")
                width, height = img.size
                if (
                    width < 1
                    or height < 1
                    or width > MAX_IMAGE_DIMENSION
                    or height > MAX_IMAGE_DIMENSION
                    or (width * height) > MAX_IMAGE_PIXELS
                ):
                    raise ThemeAssetError(
                        f"Image dimensions ({width}x{height}) exceed {MAX_IMAGE_DIMENSION}px limit"
                    )
                return width, height
    except ThemeAssetError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ThemeAssetError("Image rejected as decompression bomb") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError) as exc:
        raise ThemeAssetError("Image is not a valid PNG, WebP, JPEG or GIF") from exc


def peek_animation_pixels(raw_bytes: bytes) -> int:
    """Pixels across every frame of an animated image, or 0 for a still one. Reads structure, not pixels."""
    from PIL import Image

    peek_image_dimensions(raw_bytes)
    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            count = int(getattr(img, "n_frames", 1))
            return img.size[0] * img.size[1] * count if count > 1 else 0
    except (OSError, ValueError, SyntaxError, EOFError) as exc:
        raise ThemeAssetError("Image is not a valid PNG, WebP, JPEG or GIF") from exc


def normalize_image(raw_bytes: bytes) -> NormalizedAsset:
    """Validate and idempotently normalize a PNG, WebP, JPEG or GIF image without metadata."""
    from PIL import Image, ImageOps, UnidentifiedImageError

    if not raw_bytes:
        raise ThemeAssetError("Image file is empty")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ThemeAssetError(f"Image exceeds {MAX_IMAGE_BYTES} bytes limit")

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw_bytes)) as img:
                fmt = (img.format or "").upper()
                if fmt not in ALLOWED_IMAGE_FORMATS:
                    raise ThemeAssetError("Image must be a valid PNG, WebP, JPEG or GIF")

                width, height = img.size
                if (
                    width < 1
                    or height < 1
                    or width > MAX_IMAGE_DIMENSION
                    or height > MAX_IMAGE_DIMENSION
                    or (width * height) > MAX_IMAGE_PIXELS
                ):
                    raise ThemeAssetError(
                        f"Image dimensions ({width}x{height}) exceed {MAX_IMAGE_DIMENSION}px limit"
                    )

                if bool(getattr(img, "is_animated", False)) or getattr(img, "n_frames", 1) > 1:
                    if fmt not in ANIMATED_FORMATS:
                        raise ThemeAssetError("Animated PNG is not supported; use an animated WebP or GIF")
                    return _normalize_animation(img, raw_bytes)

                # Force full decode after bounds check to catch truncated/corrupt payloads
                img.load()

                # Check EXIF orientation before transposing
                exif = img.getexif()
                orientation = exif.get(274, 1) if exif else 1
                needs_transpose = orientation != 1

                # Idempotence fast-path: already clean normalized PNG or WebP
                if not needs_transpose:
                    if fmt == "WEBP" and _is_clean_webp(raw_bytes):
                        luma = measure_luminance(img)
                        digest = hashlib.sha256(raw_bytes).hexdigest()
                        return NormalizedAsset(
                            data=raw_bytes,
                            sha256=digest,
                            ext="webp",
                            kind="image",
                            bytes=len(raw_bytes),
                            width=width,
                            height=height,
                            luma=luma,
                        )
                    if fmt == "PNG" and _should_keep_png(fmt, width, height) and _is_clean_png(raw_bytes):
                        luma = measure_luminance(img)
                        digest = hashlib.sha256(raw_bytes).hexdigest()
                        return NormalizedAsset(
                            data=raw_bytes,
                            sha256=digest,
                            ext="png",
                            kind="image",
                            bytes=len(raw_bytes),
                            width=width,
                            height=height,
                            luma=luma,
                        )

                working = ImageOps.exif_transpose(img) if needs_transpose else img
                out_w, out_h = working.size
                if (
                    out_w < 1
                    or out_h < 1
                    or out_w > MAX_IMAGE_DIMENSION
                    or out_h > MAX_IMAGE_DIMENSION
                    or (out_w * out_h) > MAX_IMAGE_PIXELS
                ):
                    raise ThemeAssetError(
                        f"Transposed image dimensions ({out_w}x{out_h}) exceed {MAX_IMAGE_DIMENSION}px limit"
                    )

                clean = _strip_to_clean_image(working)
                luma = measure_luminance(clean)
    except ThemeAssetError:
        raise
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise ThemeAssetError("Image rejected as decompression bomb") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError) as exc:
        raise ThemeAssetError("Image is not a valid PNG, WebP, JPEG or GIF") from exc

    buf = io.BytesIO()
    if _should_keep_png(fmt, out_w, out_h):
        clean.save(buf, format="PNG", optimize=True)
        out_ext = "png"
    else:
        pixel_art = fmt == "PNG" and clean.getcolors(PIXEL_ART_MAX_COLORS) is not None
        clean.save(buf, format="WEBP", quality=88, method=4, lossless=pixel_art, exact=pixel_art)
        out_ext = "webp"

    encoded = buf.getvalue()
    if len(encoded) > MAX_IMAGE_BYTES:
        raise ThemeAssetError(f"Encoded image exceeds {MAX_IMAGE_BYTES} bytes limit")

    digest = hashlib.sha256(encoded).hexdigest()
    return NormalizedAsset(
        data=encoded,
        sha256=digest,
        ext=out_ext,
        kind="image",
        bytes=len(encoded),
        width=out_w,
        height=out_h,
        luma=luma,
    )


def validate_font_woff2(raw_bytes: bytes) -> NormalizedAsset:
    """Validate a WOFF2 font file by signature, header coherence and 2 MB size cap."""
    if not raw_bytes:
        raise ThemeAssetError("Font file is empty")
    if len(raw_bytes) > MAX_FONT_BYTES:
        raise ThemeAssetError(f"Font exceeds {MAX_FONT_BYTES} bytes limit")
    if len(raw_bytes) < WOFF2_HEADER_SIZE:
        raise ThemeAssetError("Font file is too small to be a valid WOFF2 header")

    (
        signature,
        flavor,
        declared_length,
        num_tables,
        reserved,
        total_sfnt_size,
        total_compressed_size,
        _major_version,
        _minor_version,
        meta_offset,
        meta_length,
        meta_orig_length,
        priv_offset,
        priv_length,
    ) = struct.unpack_from(">4sIIHHIIHHIIIII", raw_bytes, 0)

    if signature != WOFF2_SIGNATURE:
        raise ThemeAssetError("Font must have valid WOFF2 signature (wOF2)")
    if flavor not in WOFF2_VALID_FLAVORS:
        raise ThemeAssetError(f"Unsupported WOFF2 flavor: 0x{flavor:08x}")
    if declared_length != len(raw_bytes):
        raise ThemeAssetError(
            f"WOFF2 declared length ({declared_length}) does not match actual size ({len(raw_bytes)})"
        )
    if num_tables == 0:
        raise ThemeAssetError("WOFF2 numTables must be > 0")
    if reserved != 0:
        raise ThemeAssetError("WOFF2 reserved header field must be 0")
    if total_sfnt_size == 0:
        raise ThemeAssetError("WOFF2 totalSfntSize must be > 0")
    if total_compressed_size == 0 or (WOFF2_HEADER_SIZE + total_compressed_size) > declared_length:
        raise ThemeAssetError("WOFF2 totalCompressedSize is inconsistent with file length")

    if meta_length == 0:
        if meta_offset != 0 or meta_orig_length != 0:
            raise ThemeAssetError("WOFF2 metadata header fields are inconsistent")
    else:
        if meta_offset < WOFF2_HEADER_SIZE or (meta_offset + meta_length) > declared_length:
            raise ThemeAssetError("WOFF2 metadata block exceeds file bounds")

    if priv_length == 0:
        if priv_offset != 0:
            raise ThemeAssetError("WOFF2 private data offset must be 0 when privLength is 0")
    else:
        if priv_offset < WOFF2_HEADER_SIZE or (priv_offset + priv_length) > declared_length:
            raise ThemeAssetError("WOFF2 private data block exceeds file bounds")

    digest = hashlib.sha256(raw_bytes).hexdigest()
    return NormalizedAsset(
        data=raw_bytes,
        sha256=digest,
        ext="woff2",
        kind="font",
        bytes=len(raw_bytes),
    )


def inspect_stored_asset(path: Path) -> dict[str, Any]:
    """Compute Asset metadata dict directly from a validated asset file on disk."""
    from PIL import Image

    suffix = path.suffix.lower().lstrip(".")
    size = path.stat().st_size
    if suffix == "woff2":
        return {
            "name": path.name,
            "kind": "font",
            "bytes": size,
        }
    if suffix in ("webp", "png"):
        with Image.open(path) as img:
            width, height = img.size
            animated = int(getattr(img, "n_frames", 1)) > 1
            luma = _measure_animation_luminance(img) if animated else measure_luminance(img)
        return {
            "name": path.name,
            "kind": "image",
            "bytes": size,
            "width": width,
            "height": height,
            "luma": luma,
            **({"animated": True} if animated else {}),
        }
    raise ThemeAssetError(f"Unsupported stored asset extension: {path.name}")


def _find_source_image(assets_dir: Path, sha256: str) -> Path:
    for ext in ("webp", "png"):
        candidate = assets_dir / f"{sha256}.{ext}"
        if candidate.is_symlink() or os.path.isjunction(candidate):
            raise ThemeAssetError("Symlinked asset is not allowed")
        if candidate.is_file():
            return candidate
    raise ThemeNotFoundError(f"Image asset {sha256} not found")


def render_blurred_image_bytes(source_bytes: bytes, radius: int) -> bytes:
    """Render a still WebP from raw source image bytes: Gaussian-blurred, or the plain first frame (``STILL_FRAME``)."""
    from PIL import Image, ImageFilter

    if isinstance(radius, bool) or radius not in (STILL_FRAME, *BLUR_RADII):
        raise ThemeAssetError(f"Blur radius must be one of {BLUR_RADII}")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(source_bytes)) as img:
                w, h = img.size
                if w < 1 or h < 1 or w > MAX_IMAGE_DIMENSION or h > MAX_IMAGE_DIMENSION:
                    raise ThemeAssetError("Source image exceeds maximum dimensions")
                clean = _strip_to_clean_image(img)
                blurred = clean if radius == STILL_FRAME else clean.filter(ImageFilter.GaussianBlur(radius=radius))
    except ThemeAssetError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning, OSError, ValueError) as exc:
        raise ThemeAssetError("Failed to blur image asset") from exc

    buf = io.BytesIO()
    blurred.save(buf, format="WEBP", quality=82, method=4)
    return buf.getvalue()


def get_or_create_blurred_image(
    assets_dir: Path,
    sha256: str,
    radius: int,
    *,
    output_dir: Path | None = None,
) -> Path:
    """Return path to precomputed blurred WebP image, generating it on first request."""
    if not isinstance(sha256, str) or not _SHA256_RE.fullmatch(sha256):
        raise ThemeAssetError("Invalid asset digest")
    if isinstance(radius, bool) or radius not in (STILL_FRAME, *BLUR_RADII):
        raise ThemeAssetError(f"Blur radius must be one of {BLUR_RADII}")

    derived_dir = output_dir if output_dir is not None else (assets_dir / "derived")
    if derived_dir.exists() and (derived_dir.is_symlink() or os.path.isjunction(derived_dir)):
        raise ThemeAssetError("Derived asset directory must not be a symlink")

    target = derived_dir / f"{sha256}.blur{radius}.webp"
    if target.exists():
        if target.is_symlink() or os.path.isjunction(target):
            raise ThemeAssetError("Derived asset must not be a symlink")
        if target.is_file():
            return target

    source_path = _find_source_image(assets_dir, sha256)
    try:
        source_bytes = source_path.read_bytes()
    except OSError as exc:
        raise ThemeAssetError(f"Failed to read asset {sha256}") from exc

    blurred_bytes = render_blurred_image_bytes(source_bytes, radius)
    try:
        _atomic_write_bytes(target, blurred_bytes)
    except OSError as exc:
        raise ThemeAssetError(f"Failed to write blurred asset {sha256}") from exc
    return target


__all__ = [
    "ALLOWED_IMAGE_FORMATS",
    "ASSET_MEDIA_TYPES",
    "BLUR_RADII",
    "MAX_ANIMATION_FRAMES",
    "MAX_ANIMATION_PIXELS",
    "MAX_FONT_BYTES",
    "MAX_IMAGE_BYTES",
    "MAX_IMAGE_DIMENSION",
    "MAX_TOTAL_IMAGE_PIXELS",
    "MAX_IMPORT_ANIMATION_PIXELS",
    "PIXEL_ART_PNG_MAX_SIDE",
    "STILL_FRAME",
    "NormalizedAsset",
    "get_or_create_blurred_image",
    "inspect_stored_asset",
    "measure_luminance",
    "normalize_image",
    "peek_animation_pixels",
    "peek_image_dimensions",
    "render_blurred_image_bytes",
    "validate_font_woff2",
]
