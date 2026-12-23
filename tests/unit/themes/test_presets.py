"""Unit tests for read-only PresetStore."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentos.themes.assets import normalize_image
from agentos.themes.models import ThemeCorrupted, ThemeNotFoundError
from agentos.themes.presets import PresetStore
from tests.unit.themes.test_assets import make_png_bytes


def test_missing_presets_dir_is_empty(tmp_path: Path) -> None:
    store = PresetStore(tmp_path / "does-not-exist")
    assert store.list_presets() == []
    with pytest.raises(ThemeNotFoundError):
        store.get_preset("manga")


def test_reads_presets_readonly_without_free_css(tmp_path: Path) -> None:
    presets_root = tmp_path / "presets"
    slug = "manga-classic"
    preset_dir = presets_root / slug
    (preset_dir / "assets").mkdir(parents=True)

    norm = normalize_image(make_png_bytes((32, 32), (240, 235, 220, 255)))
    (preset_dir / "assets" / norm.name).write_bytes(norm.data)

    theme_data = {
        "schemaVersion": 1,
        "name": "Manga",
        "author": "Orin",
        "description": "Preto e branco",
        "variants": {
            "light": {
                "palette": {
                    "background": "#f8f6f0",
                    "surface": "#ffffff",
                    "text": "#111111",
                    "accent": "#e11d48",
                }
            }
        },
        "images": {"app-background": {"image": f"asset:{norm.sha256}", "blur": 8}},
    }
    (preset_dir / "theme.json").write_text(json.dumps(theme_data), encoding="utf-8")
    # Even if a theme.css file existed on disk, presets never expose free CSS
    (preset_dir / "theme.css").write_text("orin-button { color: red; }", encoding="utf-8")

    # Also plant a corrupted preset alongside to ensure listing stays resilient
    bad_dir = presets_root / "broken-preset"
    bad_dir.mkdir()
    (bad_dir / "theme.json").write_bytes(b"{broken")

    cache_dir = tmp_path / "cache"
    store = PresetStore(presets_root, derived_cache_dir=cache_dir)

    listed = store.list_presets()
    by_id = {p["id"]: p for p in listed}
    assert set(by_id.keys()) == {slug, "broken-preset"}
    assert by_id[slug]["ref"] == f"preset:{slug}"
    assert by_id[slug]["has_draft"] is False
    assert by_id[slug]["css"] == "none"
    assert by_id[slug]["css_sha256"] is None
    assert "error" in by_id["broken-preset"]

    full = store.get_preset(slug)
    assert full["ref"] == f"preset:{slug}"
    assert full["css"] == "none"
    assert full["css_sha256"] is None
    assert full["draft"] is None
    assert full["theme"] == theme_data
    assert norm.sha256 in full["assets"]

    with pytest.raises(ThemeCorrupted):
        store.get_preset("broken-preset")

    # Asset resolution + blur uses derived_cache_dir without writing into presets_root
    asset_path, media_type = store.get_asset_path(slug, norm.name)
    assert asset_path == preset_dir / "assets" / norm.name
    assert media_type == "image/png"

    blur_path, blur_media = store.get_asset_path(slug, f"{norm.sha256}.blur8.webp")
    assert blur_media == "image/webp"
    assert blur_path.is_file()
    assert blur_path.is_relative_to(cache_dir)
    assert not (preset_dir / "assets" / "derived").exists()
