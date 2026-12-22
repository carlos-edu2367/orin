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


def test_import_rejects_zip_bomb_by_real_bytes(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Bomb")).encode("utf-8")
    # 12 MB of zeros in a single asset exceeds 10 MB image limit (and compresses to ~12 KB!)
    # Also test >80 MB across 9 LICENSES/assets? Even better: 9 files of 10 MB = 90 MB > 80 MB real bytes
    # Wait: LICENSES has 256 KB cap, so use 9 PNG-named files of 9.5 MB each = 85.5 MB > 80 MB real extracted bytes!
    chunk = b"\x00" * (9_500_000)
    entries: list[tuple[str | zipfile.ZipInfo, bytes]] = [("theme.json", valid_json)]
    for i in range(9):
        sha = hashlib.sha256(chunk + bytes([i])).hexdigest()
        entries.append((f"assets/{sha}.png", chunk + bytes([i])))
    pkg = build_zip(entries)
    assert len(pkg) < 200_000  # tiny compressed zip bomb!
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg)


def test_import_rejects_too_many_entries_and_oversized_zip(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    valid_json = json.dumps(make_theme("Many")).encode("utf-8")
    entries: list[tuple[str | zipfile.ZipInfo, bytes]] = [("theme.json", valid_json)]
    for i in range(MAX_PACKAGE_ENTRIES):
        entries.append((f"LICENSES/f{i}.txt", b"ok"))
    pkg = build_zip(entries)  # 65 entries > 64
    with pytest.raises(ThemePackageError):
        import_theme_package(store, pkg)

    with pytest.raises(ThemePackageError):
        import_theme_package(store, b"x" * (MAX_PACKAGE_COMPRESSED_BYTES + 1))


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
