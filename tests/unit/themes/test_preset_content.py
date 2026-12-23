"""Tests for bundled gallery theme presets under src/agentos/themes/presets/."""

from __future__ import annotations

import hashlib
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agentos.themes.assets import normalize_image, validate_font_woff2
from agentos.themes.models import (
    collect_asset_refs,
    parse_theme_json,
    validate_asset_kinds,
    validate_theme,
)
from agentos.themes.presets import PRESETS_DIR, PresetStore
from agentos.themes.store import ThemeStore

EXPECTED_SLUGS = ("aconchegante", "manga", "neon", "pixel")
MAX_TOTAL_PRESETS_BYTES = 4 * 1024 * 1024


def _dir_size_bytes(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def test_presets_directory_does_not_shadow_presets_module() -> None:
    """`src/agentos/themes/presets/` must never contain __init__.py or shadow presets.py."""
    assert PRESETS_DIR.is_dir(), f"Missing presets directory: {PRESETS_DIR}"
    assert not (PRESETS_DIR / "__init__.py").exists()
    assert list(PRESETS_DIR.rglob("__init__.py")) == []

    # Verify in a fresh Python interpreter without cached modules.
    code = (
        "import agentos.themes.presets as mod\n"
        "from agentos.themes.presets import PresetStore, PRESETS_DIR\n"
        "assert mod.__file__.endswith('presets.py'), mod.__file__\n"
        "assert PresetStore is not None and PRESETS_DIR.name == 'presets'\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Fresh import failed:\n{proc.stdout}\n{proc.stderr}"


def test_list_presets_returns_exact_four_valid_presets() -> None:
    store = PresetStore()
    summaries = store.list_presets()
    slugs = tuple(item["id"] for item in summaries)
    assert slugs == EXPECTED_SLUGS

    for summary in summaries:
        assert "error" not in summary, f"Preset {summary['id']} reported error: {summary.get('error')}"
        assert summary["ref"] == f"preset:{summary['id']}"
        assert summary["css"] == "none"
        assert summary["css_sha256"] is None
        assert summary["has_draft"] is False
        assert summary["name"].strip()
        assert summary["description"].strip()
        assert summary["variants"]
        assert summary["etag"] and len(summary["etag"]) == 64


@pytest.mark.parametrize("slug", EXPECTED_SLUGS)
def test_preset_schema_assets_normalization_and_licenses(slug: str) -> None:
    preset_dir = PRESETS_DIR / slug
    assert preset_dir.is_dir()
    assert not (preset_dir / "theme.css").exists(), f"Preset {slug} must not include free CSS"

    theme_path = preset_dir / "theme.json"
    assert theme_path.is_file()
    parsed = parse_theme_json(theme_path.read_bytes())
    validated = validate_theme(parsed)

    assets_dir = preset_dir / "assets"
    assert assets_dir.is_dir(), f"Preset {slug} must include assets/"

    asset_files = sorted(p for p in assets_dir.iterdir() if p.is_file())
    assert asset_files, f"Preset {slug} must include generated original assets"

    refs = collect_asset_refs(validated)
    expected_hashes = refs.images | refs.fonts
    actual_kinds: dict[str, str] = {}

    for asset_path in asset_files:
        raw = asset_path.read_bytes()
        sha_actual = hashlib.sha256(raw).hexdigest()
        ext = asset_path.suffix.lower().lstrip(".")
        assert asset_path.stem == sha_actual, (
            f"{slug}: asset {asset_path.name} filename does not match SHA-256 {sha_actual}"
        )

        if ext in ("png", "webp"):
            normalized = normalize_image(raw)
            assert normalized.ext == ext, f"{slug}: {asset_path.name} should have ext .{normalized.ext}"
            assert normalized.sha256 == sha_actual, (
                f"{slug}: {asset_path.name} is not idempotent under normalize_image()"
            )
            assert normalized.data == raw, (
                f"{slug}: {asset_path.name} bytes change when re-normalized"
            )
            actual_kinds[sha_actual] = "image"
        elif ext == "woff2":
            normalized_font = validate_font_woff2(raw)
            assert normalized_font.sha256 == sha_actual
            actual_kinds[sha_actual] = "font"
        else:
            pytest.fail(f"{slug}: unsupported asset extension {asset_path.name}")

    # Every file on disk must be referenced (no orphan assets) and vice-versa.
    assert set(actual_kinds.keys()) == expected_hashes, (
        f"{slug}: disk assets {set(actual_kinds.keys()) ^ expected_hashes} mismatch theme.json refs"
    )
    validate_asset_kinds(validated, actual_kinds)

    # Every preset shipping WOFF2 fonts must include OFL license files under LICENSES/.
    if refs.fonts:
        lic_dir = preset_dir / "LICENSES"
        assert lic_dir.is_dir(), f"{slug}: ships WOFF2 fonts but is missing LICENSES/"
        lic_files = sorted(p for p in lic_dir.iterdir() if p.is_file() and p.suffix == ".txt")
        assert lic_files, f"{slug}: LICENSES/ must contain at least one .txt license"
        combined_license = "\n".join(p.read_text(encoding="utf-8") for p in lic_files)
        assert "SIL OPEN FONT LICENSE" in combined_license.upper(), (
            f"{slug}: bundled font license must be SIL Open Font License (OFL)"
        )


def test_total_presets_size_under_4mb() -> None:
    total = _dir_size_bytes(PRESETS_DIR)
    assert total > 0
    assert total < MAX_TOTAL_PRESETS_BYTES, (
        f"Total presets size {total / (1024 * 1024):.2f} MB exceeds 4 MB budget"
    )


def test_preset_layout_moderation_and_identity() -> None:
    store = PresetStore()
    docs: dict[str, dict[str, Any]] = {
        slug: store.get_preset(slug)["theme"] for slug in EXPECTED_SLUGS
    }

    floating_composers = 0
    for slug, doc in docs.items():
        layout = doc.get("layout") or {}
        sidebar = layout.get("sidebar") or {}
        assert sidebar.get("side") != "right", f"Preset {slug} must not move sidebar to the right"
        composer = layout.get("composer") or {}
        if composer.get("style") == "floating":
            floating_composers += 1

        # Every preset uses rich visual slots with background veils for legibility.
        images = doc.get("images") or {}
        for bg_slot in ("app-background", "chat-background", "home-hero"):
            assert bg_slot in images, f"Preset {slug} missing images.{bg_slot}"
            veil = images[bg_slot].get("veil")
            assert isinstance(veil, dict) and veil.get("strength", 0) >= 0.45, (
                f"Preset {slug} images.{bg_slot} needs sufficient veil for legibility"
            )
        for fig_slot in ("mascot", "empty-state"):
            assert fig_slot in images, f"Preset {slug} missing images.{fig_slot}"
        assert "sticker-top-right" in images or "sticker-bottom-right" in images

    assert floating_composers <= 1, f"At most 1 preset should use floating composer, got {floating_composers}"

    # Manga specifics
    manga = docs["manga"]
    assert set(manga["variants"].keys()) == {"dark", "light"}
    assert manga["shape"]["bubble"] == {"shape": "manga", "tail": True}

    # Neon specifics
    neon = docs["neon"]
    assert "dark" in neon["variants"]
    assert neon["shape"]["bubble"]["shape"] == "cut"

    # Pixel specifics: 9-slice frame, pixel bubble, readable UI font (never bitmap stack for UI prose)
    pixel = docs["pixel"]
    assert set(pixel["variants"].keys()) == {"dark", "light"}
    assert pixel["shape"]["bubble"]["shape"] == "pixel"
    framed_parts = [name for name, cfg in (pixel.get("parts") or {}).items() if "frame" in cfg]
    assert len(framed_parts) >= 3, f"Pixel preset should apply 9-slice frames to parts, got {framed_parts}"
    ui_font = (pixel.get("typography") or {}).get("ui") or {}
    assert ui_font.get("stack") != "pixel", "Pixel UI font must not use hard-to-read pixel bitmap stack"

    # Aconchegante specifics
    cozy = docs["aconchegante"]
    assert set(cozy["variants"].keys()) == {"dark", "light"}
    assert cozy["shape"]["radius"] > 1.0
    assert cozy["shape"]["bubble"]["shape"] == "rounded"


@pytest.mark.parametrize("slug", EXPECTED_SLUGS)
def test_preset_can_be_duplicated_into_user_theme_store(slug: str, tmp_path: Path) -> None:
    preset_store = PresetStore(derived_cache_dir=tmp_path / "preset_cache")
    user_store = ThemeStore(tmp_path / "user_themes")

    created = user_store.duplicate_preset(slug, preset_store=preset_store)
    loaded = user_store.get_theme(created["id"])
    preset = preset_store.get_preset(slug)

    assert loaded["name"] == preset["name"]
    assert loaded["etag"] == preset["etag"]
    assert set(loaded["assets"].keys()) == set(preset["assets"].keys())
    # Verify blur derivation works on preset background images via get_asset_path
    app_bg_ref = preset["theme"]["images"]["app-background"]["image"]
    app_bg_sha = app_bg_ref.removeprefix("asset:")
    blur_path, blur_mime = preset_store.get_asset_path(slug, f"{app_bg_sha}.blur8.webp")
    assert blur_path.is_file()
    assert blur_mime == "image/webp"
