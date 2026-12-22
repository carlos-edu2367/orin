"""Unit tests for theme package (.orintheme zip) export and hostile-safe import."""

from __future__ import annotations

import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path
from typing import Any

import pytest

from agentos.themes.models import ThemePackageError
from agentos.themes.package import (
    MAX_PACKAGE_COMPRESSED_BYTES,
    MAX_PACKAGE_ENTRIES,
    export_theme_package,
    import_theme_package,
)
from agentos.themes.store import ThemeStore
from tests.unit.themes.test_assets import make_jpeg_bytes, make_png_bytes, make_valid_woff2


def make_theme(name: str = "Pacote", **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schemaVersion": 1,
        "name": name,
        "variants": {
            "dark": {
                "palette": {
                    "background": "#101218",
                    "surface": "#1a1d26",
                    "text": "#f0f2f8",
                    "accent": "#7c5cff",
                }
            }
        },
    }
    data.update(extra)
    return data


def build_zip(entries: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name_or_info, data in entries:
            zf.writestr(name_or_info, data)
    return buf.getvalue()


def test_export_import_roundtrip_preserves_etag_and_excludes_derived_draft_unused(tmp_path: Path) -> None:
    store_a = ThemeStore(tmp_path / "a")
    store_b = ThemeStore(tmp_path / "b")

    created = store_a.create_theme(make_theme("Roundtrip"), css="orin-button { border-radius: 6px; }")
    theme_id = created["id"]

    # Add pixel-art PNG, JPEG (becomes WebP), WOFF2 font, and an unused image
    a_png = store_a.add_asset(theme_id, make_png_bytes((32, 32), (255, 0, 0, 255)))
    a_webp = store_a.add_asset(theme_id, make_jpeg_bytes((80, 60)))
    a_font = store_a.add_asset(theme_id, make_valid_woff2())
    a_unused = store_a.add_asset(theme_id, make_png_bytes((16, 16), (0, 0, 255, 255)))

    sha_png = a_png["name"].split(".")[0]
    sha_webp = a_webp["name"].split(".")[0]
    sha_font = a_font["name"].split(".")[0]

    theme_data = make_theme(
        "Roundtrip",
        typography={"ui": {"stack": "orin", "faces": [{"asset": f"asset:{sha_font}"}]}},
        images={
            "mascot": {"image": f"asset:{sha_png}"},
            "app-background": {"image": f"asset:{sha_webp}", "blur": 8},
        },
    )
    updated = store_a.replace_theme(theme_id, theme_data, expected_etag=created["etag"])

    # Trigger precomputed blur in assets/derived/ and create a draft + LICENSE
    store_a.get_asset_path(theme_id, f"{sha_webp}.blur8.webp")
    store_a.save_draft(theme_id, make_theme("Draft Should Not Export"), origin="user")
    lic_dir = store_a.root / theme_id / "LICENSES"
    lic_dir.mkdir(exist_ok=True)
    (lic_dir / "OFL.txt").write_text("SIL OFL 1.1", encoding="utf-8")

    # Export twice -> byte-for-byte deterministic
    pkg1 = export_theme_package(store_a, theme_id)
    pkg2 = export_theme_package(store_a, theme_id)
    assert pkg1 == pkg2

    with zipfile.ZipFile(io.BytesIO(pkg1), "r") as zf:
        names = zf.namelist()
    assert "theme.json" in names
    assert "theme.css" in names
    assert "LICENSES/OFL.txt" in names
    assert f"assets/{a_png['name']}" in names
    assert f"assets/{a_webp['name']}" in names
    assert f"assets/{a_font['name']}" in names
    assert f"assets/{a_unused['name']}" not in names
    assert not any("derived" in n for n in names)
    assert not any("draft" in n for n in names)

    # Import into store B -> exact same ETag!
    imported = import_theme_package(store_b, pkg1)
    assert imported["etag"] == updated["etag"]
    assert imported["css_sha256"] == updated["css_sha256"]
    assert set(imported["assets"].keys()) == {sha_png, sha_webp, sha_font}
    assert (store_b.root / imported["id"] / "LICENSES" / "OFL.txt").read_text(encoding="utf-8") == "SIL OFL 1.1"


def test_import_reencodes_jpeg_and_rewrites_asset_references(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    raw_jpg = make_jpeg_bytes((64, 48), (12, 34, 56))
    jpg_sha = hashlib.sha256(raw_jpg).hexdigest()

    theme_json = json.dumps(
        make_theme("From JPEG", images={"app-background": {"image": f"asset:{jpg_sha}"}})
    ).encode("utf-8")
    pkg = build_zip([
        ("theme.json", theme_json),
        (f"assets/{jpg_sha}.jpg", raw_jpg),
    ])

    imported = import_theme_package(store, pkg)
    new_ref = imported["theme"]["images"]["app-background"]["image"]
    assert new_ref.startswith("asset:")
    new_sha = new_ref.split(":", 1)[1]
    assert new_sha != jpg_sha
    assert new_sha in imported["assets"]
    assert imported["assets"][new_sha]["name"] == f"{new_sha}.webp"

    # Re-exporting and re-importing NOW yields the exact same ETag
    pkg2 = export_theme_package(store, imported["id"])
    imported2 = import_theme_package(store, pkg2)
    assert imported2["etag"] == imported["etag"]


@pytest.mark.parametrize(
    "bad_entry_name",
    [
        "../evil.json",
        "assets/../theme.json",
        "/etc/passwd",
        "C:/Windows/win.ini",
        "assets\\deadbeef.png",
        "CON.png",
        "assets/CON.png",
        "LICENSES/NUL.txt",
        "LICENSES/aux.txt",
        "LICENSES/LPT1.txt",
        "a.png:x",
        f"assets/{'a' * 64}.png:zone",
        "draft/theme.json",
        f"assets/derived/{'a' * 64}.blur8.webp",
        "unexpected.txt",
    ],
)
def test_import_rejects_hostile_paths(tmp_path: Path, bad_entry_name: str) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Hostil")).encode("utf-8")
    pkg = build_zip([
        ("theme.json", valid_json),
        (bad_entry_name, b"payload"),
    ])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg)
    assert store.list_themes() == []


def test_import_rejects_symlink_entry(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Link")).encode("utf-8")
    link_info = zipfile.ZipInfo("LICENSES/link.txt")
    link_info.external_attr = (stat.S_IFLNK | 0o777) << 16
    pkg = build_zip([
        ("theme.json", valid_json),
        (link_info, b"/etc/passwd"),
    ])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg)


def test_import_rejects_case_insensitive_duplicates(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Dup")).encode("utf-8")
    pkg = build_zip([
        ("theme.json", valid_json),
        ("LICENSES/mit.txt", b"a"),
        ("LICENSES/MIT.txt", b"b"),
    ])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg)


def _make_uncompressed_valid_png(width: int, height: int, fill_byte: int = 0) -> bytes:
    """Create a strictly valid PNG whose IDAT uses zlib level=0 (large raw bytes, tiny when ZIP-deflated)."""
    import struct
    import zlib

    def _chunk(ctype: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(ctype)
        crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)  # RGBA 8-bit
    # Filter byte 0 + RGBA pixels per scanline
    row = b"\x00" + bytes([fill_byte, (fill_byte + 37) & 0xFF, (fill_byte + 73) & 0xFF, 255]) * width
    raw_scanlines = row * height
    idat = zlib.compress(raw_scanlines, level=0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", idat)
        + _chunk(b"IEND", b"")
    )


def test_import_rejects_zip_bomb_by_real_bytes(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Bomb")).encode("utf-8")
    # 9 strictly valid PNGs of ~9.4 MB each (1530x1530 RGBA, zlib level=0 inside IDAT -> ~84.3 MB > 80 MiB):
    # Each PNG is <= 10 MB and valid on its own, so without the 80 MB total extracted cap it would pass.
    # Inside a ZIP_DEFLATED archive, all 9 compress down to < 500 KB total.
    entries: list[tuple[str | zipfile.ZipInfo, bytes]] = [("theme.json", valid_json)]
    for i in range(9):
        png = _make_uncompressed_valid_png(1530, 1530, fill_byte=i + 1)
        assert 9_000_000 < len(png) < 10_000_000
        sha = hashlib.sha256(png).hexdigest()
        entries.append((f"assets/{sha}.png", png))
    pkg = build_zip(entries)
    assert len(pkg) < 500_000
    with pytest.raises(ThemePackageError, match=r"extracted size exceeds"):
        import_theme_package(store, pkg)


def test_import_rejects_too_many_entries_and_oversized_zip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Many")).encode("utf-8")
    # 64 distinct valid 1x1 PNGs + theme.json = 65 entries (> 64), NOT hitting MAX_LICENSE_FILES=8.
    entries: list[tuple[str | zipfile.ZipInfo, bytes]] = [("theme.json", valid_json)]
    for i in range(MAX_PACKAGE_ENTRIES):
        png = make_png_bytes((1, 1), (i & 0xFF, (i * 3) & 0xFF, (i * 7) & 0xFF, 255))
        sha = hashlib.sha256(png).hexdigest()
        entries.append((f"assets/{sha}.png", png))
    pkg = build_zip(entries)  # 65 entries > 64

    # Must fail by reading the EOCD record BEFORE calling zipfile.ZipFile
    def _must_not_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("zipfile.ZipFile must not be opened when EOCD exceeds MAX_PACKAGE_ENTRIES")

    monkeypatch.setattr(zipfile, "ZipFile", _must_not_open)
    with pytest.raises(ThemePackageError, match=r"maximum of 64 entries"):
        import_theme_package(store, pkg)
    monkeypatch.undo()

    # Valid ZIP_STORED package > 40 MB (5 valid ~8.4 MB PNGs = ~42 MB > 40 MB compressed cap)
    big_entries: list[tuple[str | zipfile.ZipInfo, bytes]] = [("theme.json", valid_json)]
    for i in range(5):
        png = _make_uncompressed_valid_png(1450, 1450, fill_byte=i + 10)
        sha = hashlib.sha256(png).hexdigest()
        big_entries.append((f"assets/{sha}.png", png))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for name_or_info, data in big_entries:
            zf.writestr(name_or_info, data)
    oversized_valid_zip = buf.getvalue()
    assert len(oversized_valid_zip) > MAX_PACKAGE_COMPRESSED_BYTES
    with pytest.raises(ThemePackageError, match=r"Compressed package exceeds"):
        import_theme_package(store, oversized_valid_zip)


@pytest.mark.parametrize("comp_type", [zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA])
def test_import_rejects_bzip2_and_lzma_compression(tmp_path: Path, comp_type: int) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Compressed")).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=comp_type) as zf:
        zf.writestr("theme.json", valid_json)
    with pytest.raises(ThemePackageError, match=r"Unsupported zip compression method"):
        import_theme_package(store, buf.getvalue())


def test_import_rejects_zip64_before_opening_zipfile(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import struct

    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Zip64")).encode("utf-8")
    base_zip = bytearray(build_zip([("theme.json", valid_json)]))
    eocd_pos = base_zip.rfind(b"PK\x05\x06")
    assert eocd_pos != -1
    # Set total_entries field in EOCD to 0xFFFF (ZIP64 sentinel)
    struct.pack_into("<H", base_zip, eocd_pos + 10, 0xFFFF)

    def _must_not_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("zipfile.ZipFile must not be opened for ZIP64 archives")

    monkeypatch.setattr(zipfile, "ZipFile", _must_not_open)
    with pytest.raises(ThemePackageError, match=r"ZIP64"):
        import_theme_package(store, bytes(base_zip))


def test_import_handles_corrupt_deflate_zlib_error_and_not_implemented_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("CorruptDeflate")).encode("utf-8")
    # Build a deflated zip and corrupt bytes inside the compressed payload to trigger zlib.error
    pkg = bytearray(build_zip([("theme.json", valid_json * 4)]))
    # Local header is 30 bytes + len("theme.json") = 40 bytes; flip compressed stream bytes
    for idx in range(40, min(len(pkg) - 22, 56)):
        pkg[idx] ^= 0xFF
    with pytest.raises(ThemePackageError):
        import_theme_package(store, bytes(pkg))

    # NotImplementedError raised by ZipFile constructor must also become ThemePackageError (400)
    valid_pkg = build_zip([("theme.json", valid_json)])

    def _not_impl(*_args: Any, **_kwargs: Any) -> Any:
        raise NotImplementedError("unsupported compression")

    monkeypatch.setattr(zipfile, "ZipFile", _not_impl)
    with pytest.raises(ThemePackageError):
        import_theme_package(store, valid_pkg)


def test_import_skips_normalizing_unreferenced_assets_but_verifies_hash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentos.themes import package as package_mod

    store = ThemeStore(tmp_path / "themes")
    used_png = make_png_bytes((16, 16), (10, 200, 30, 255))
    used_sha = hashlib.sha256(used_png).hexdigest()
    unused_bytes = b"not-an-image-at-all-but-unreferenced-payload"
    unused_sha = hashlib.sha256(unused_bytes).hexdigest()

    normalize_calls: list[int] = []
    real_normalize = package_mod.normalize_image

    def _spy_normalize(data: bytes) -> Any:
        normalize_calls.append(len(data))
        return real_normalize(data)

    monkeypatch.setattr(package_mod, "normalize_image", _spy_normalize)

    theme_json = json.dumps(
        make_theme("OnlyUsed", images={"mascot": {"image": f"asset:{used_sha}"}})
    ).encode("utf-8")
    pkg = build_zip([
        ("theme.json", theme_json),
        (f"assets/{used_sha}.png", used_png),
        (f"assets/{unused_sha}.png", unused_bytes),
    ])
    imported = import_theme_package(store, pkg)
    assert len(normalize_calls) == 1
    assert set(imported["assets"].keys()) == {used_sha}

    # Unreferenced asset with WRONG hash must still be rejected
    bad_pkg = build_zip([
        ("theme.json", theme_json),
        (f"assets/{used_sha}.png", used_png),
        (f"assets/{'a' * 64}.png", unused_bytes),
    ])
    with pytest.raises(ThemePackageError, match=r"hash mismatch"):
        import_theme_package(store, bad_pkg)


def test_import_rejects_total_image_pixels_over_200_megapixels(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    # 13 solid 4096x4096 PNGs = 218,103,808 pixels (> 200 MP), each tiny on disk (~20 KB)
    entries: list[tuple[str | zipfile.ZipInfo, bytes]] = []
    css_refs: list[str] = []
    for i in range(13):
        png = make_png_bytes((4096, 4096), (i * 17, (i * 31) & 0xFF, (i * 53) & 0xFF, 255))
        sha = hashlib.sha256(png).hexdigest()
        entries.append((f"assets/{sha}.png", png))
        css_refs.append(f".bg-{i} {{ background-image: url('asset:{sha}'); }}")
    entries.insert(0, ("theme.json", json.dumps(make_theme("PixelBomb")).encode("utf-8")))
    entries.insert(1, ("theme.css", "\n".join(css_refs).encode("utf-8")))
    pkg = build_zip(entries)
    with pytest.raises(ThemePackageError, match=r"200 megapixels"):
        import_theme_package(store, pkg)


def test_export_import_roundtrip_at_36mb_asset_limit(tmp_path: Path) -> None:
    from agentos.themes.store import MAX_ASSET_BYTES_PER_THEME

    assert MAX_ASSET_BYTES_PER_THEME == 36 * 1024 * 1024

    store_a = ThemeStore(tmp_path / "a")
    store_b = ThemeStore(tmp_path / "b")
    created = store_a.create_theme(make_theme("AtLimit"))
    tid = created["id"]

    # Build 4 incompressible valid WebP-or-WOFF2? Use 4 ~8.8 MB clean WebP/PNG?
    # Clean PNG > 512 px gets reencoded as WebP, so build 4 ~8.8 MB random-noise WebP images?
    # Even faster: store 4 clean lossless WebP or 4 WOFF2 fonts (2 MB max each = 8 MB) + 4 clean WebP (~7 MB each).
    # Actually: a clean WebP with valid RIFF/VP8L header or generated by PIL from random bytes is fast & incompressible!
    import numpy as np
    from PIL import Image

    rng = np.random.default_rng(42)
    shas: list[str] = []
    total_bytes = 0
    # 5 random 1700x1700 RGB WebP lossless? Lossy quality=99? Let's use 4 clean WebP of ~8.7 MB each (total ~34.8 MB + 2 MB licenses < 36 MB assets).
    # Generating 4 images of 1900x1900 random RGBA -> lossless WebP is ~11 MB (too big); 1650x1650 random RGBA -> ~8.5 MB each, incompressible!
    # To keep test fast (<2s), we can create clean WebP directly via PIL with random RGB at 1750x1750 (lossless=True, method=0 -> ~9 MB, takes ~0.2s each).
    for _idx in range(4):
        arr = rng.integers(0, 256, size=(1680, 1680, 3), dtype=np.uint8)
        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, format="WEBP", lossless=True, method=0)
        raw_webp = buf.getvalue()
        assert 7_500_000 <= len(raw_webp) <= 9_400_000, len(raw_webp)
        meta = store_a.add_asset(tid, raw_webp)
        shas.append(meta["name"].split(".", 1)[0])
        total_bytes += meta["bytes"]

    assert 31 * 1024 * 1024 <= total_bytes <= MAX_ASSET_BYTES_PER_THEME
    css = "\n".join(f".img-{i} {{ background-image: url('asset:{s}'); }}" for i, s in enumerate(shas))
    updated = store_a.replace_theme(
        tid,
        make_theme("AtLimit", images={"app-background": {"image": f"asset:{shas[0]}"}}),
        expected_etag=created["etag"],
        css=css,
    )
    # Add max licenses (8 * 200 KB) to verify assets + licenses + json still fits <= 40 MB compressed
    lic_dir = store_a.root / tid / "LICENSES"
    lic_dir.mkdir(exist_ok=True)
    for i in range(8):
        (lic_dir / f"LIC{i}.txt").write_bytes((f"License {i} " * 20_000).encode("ascii")[:200_000])

    pkg = export_theme_package(store_a, tid)
    assert len(pkg) <= MAX_PACKAGE_COMPRESSED_BYTES
    imported = import_theme_package(store_b, pkg)
    assert imported["etag"] == updated["etag"]
    assert set(imported["assets"].keys()) == set(shas)


def test_import_rejects_encrypted_zip(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Encrypted")).encode("utf-8")
    pkg = bytearray(build_zip([("theme.json", valid_json)]))
    # Set general purpose bit 0 (encrypted) in local file header (offset 6) and central dir
    pkg[6] |= 0x01
    cd_idx = pkg.find(b"PK\x01\x02")
    assert cd_idx != -1
    pkg[cd_idx + 8] |= 0x01
    with pytest.raises(ThemePackageError):
        import_theme_package(store, bytes(pkg))


def test_import_rejects_svg_renamed_as_png_wrong_hash_and_extra_json_field(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")

    # 1. SVG renamed as .png (even with matching sha256!)
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><rect/></svg>'
    svg_sha = hashlib.sha256(svg).hexdigest()
    pkg_svg = build_zip([
        ("theme.json", json.dumps(make_theme("SVG", images={"mascot": {"image": f"asset:{svg_sha}"}})).encode()),
        (f"assets/{svg_sha}.png", svg),
    ])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg_svg)

    # 2. Wrong hash in filename
    png = make_png_bytes((16, 16))
    wrong_sha = "f" * 64
    pkg_hash = build_zip([
        ("theme.json", json.dumps(make_theme("Hash", images={"mascot": {"image": f"asset:{wrong_sha}"}})).encode()),
        (f"assets/{wrong_sha}.png", png),
    ])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg_hash)

    # 3. JSON with unknown extra field
    bad_theme = make_theme("Extra")
    bad_theme["unknownKey"] = 123
    pkg_extra = build_zip([("theme.json", json.dumps(bad_theme).encode())])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg_extra)

    # 4. Font referenced where image is required (and vice-versa)
    font_raw = make_valid_woff2()
    font_sha = hashlib.sha256(font_raw).hexdigest()
    pkg_kind_mismatch = build_zip([
        ("theme.json", json.dumps(make_theme("WrongKind", images={"mascot": {"image": f"asset:{font_sha}"}})).encode()),
        (f"assets/{font_sha}.woff2", font_raw),
    ])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg_kind_mismatch)

    # 5. Missing referenced asset
    missing_sha = "1" * 64
    pkg_missing = build_zip([
        ("theme.json", json.dumps(make_theme("Missing", images={"mascot": {"image": f"asset:{missing_sha}"}})).encode()),
    ])
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg_missing)


def test_import_rejects_oversized_central_directory_with_small_entry_count(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """EOCD claiming total_entries=1 with cd_size > 64 KiB must be rejected before opening zipfile."""
    import struct

    store = ThemeStore(tmp_path / "themes")
    # Build a synthetic archive with 70 KiB of Central Directory space and an EOCD claiming 1 entry
    cd_size = 70 * 1024
    cd_offset = 0
    fake_cd = b"\x00" * cd_size
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,  # disk_num
        0,  # cd_disk
        1,  # entries_on_disk
        1,  # total_entries
        cd_size,
        cd_offset,
        0,  # comment_len
    )
    payload = fake_cd + eocd

    def _must_not_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("zipfile.ZipFile must not be opened when cd_size exceeds 64 KiB")

    monkeypatch.setattr(zipfile, "ZipFile", _must_not_open)
    with pytest.raises(ThemePackageError, match=r"Central Directory"):
        import_theme_package(store, payload)


def test_import_rejects_two_eocds_and_accepts_eocd_sig_inside_image(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two EOCDs (parser differential) must be rejected using the LAST PK\\x05\\x06; image containing PK\\x05\\x06 stays valid."""
    import struct

    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("TwoEocd")).encode("utf-8")
    valid_zip = build_zip([("theme.json", valid_json)])
    eocd_pos = valid_zip.rfind(b"PK\x05\x06")
    assert eocd_pos != -1

    # 1. EOCD1 with comment_len covering a trailing EOCD2 + extra bytes (old loop skipped EOCD2 and validated EOCD1!)
    fake_eocd2 = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 100, 100, 100, 0, 0) + b"TAIL"
    crafted_1 = bytearray(valid_zip[: eocd_pos + 20])
    crafted_1 += struct.pack("<H", len(fake_eocd2))
    crafted_1 += fake_eocd2

    def _must_not_open(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("zipfile.ZipFile must not be opened for ambiguous two-EOCD archive")

    monkeypatch.setattr(zipfile, "ZipFile", _must_not_open)
    with pytest.raises(ThemePackageError):
        import_theme_package(store, bytes(crafted_1))

    # 2. EOCD1 with comment_len covering an exact EOCD2 (comment_len=0) whose total_entries=100
    malicious_eocd2 = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 100, 100, 100, 0, 0)
    crafted_2 = bytearray(valid_zip[: eocd_pos + 20])
    crafted_2 += struct.pack("<H", len(malicious_eocd2))
    crafted_2 += malicious_eocd2
    with pytest.raises(ThemePackageError, match=r"maximum of 64 entries"):
        import_theme_package(store, bytes(crafted_2))
    monkeypatch.undo()

    # 3. Legitimate package where a stored asset / CSS contains the literal bytes b"PK\x05\x06" MUST succeed!
    css_with_sig = b"/* PK\x05\x06 inside stylesheet */\norin-button { opacity: 0.9; }"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("theme.json", valid_json)
        zf.writestr("theme.css", css_with_sig)
    legit_zip = buf.getvalue()
    assert legit_zip.count(b"PK\x05\x06") >= 2
    imported = import_theme_package(store, legit_zip)
    assert imported["theme"]["name"] == "TwoEocd"
