"""Unit tests for ThemeStore: CRUD, drafts, ETags, corruption handling, GC, isolation and multiprocessing concurrency."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agentos.themes.models import (
    MAX_THEME_CSS_BYTES,
    ThemeConflict,
    ThemeCorrupted,
    ThemeLimitError,
    ThemeNotFoundError,
    ThemeValidationError,
)
from agentos.themes.presets import PresetStore
from agentos.themes.store import MAX_THEMES_PER_USER, ThemeStore
from tests.unit.themes.test_assets import make_png_bytes, make_valid_woff2


def make_theme(name: str = "Tema Um", accent: str = "#7c5cff", **extra: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schemaVersion": 1,
        "name": name,
        "author": "Carlos",
        "description": "Descricao",
        "variants": {
            "dark": {
                "palette": {
                    "background": "#101218",
                    "surface": "#1a1d26",
                    "text": "#f0f2f8",
                    "accent": accent,
                }
            }
        },
    }
    data.update(extra)
    return data


def test_crud_and_root_isolation(tmp_path: Path) -> None:
    store_a = ThemeStore(tmp_path / "users" / "user_a" / "themes")
    store_b = ThemeStore(tmp_path / "users" / "user_b" / "themes")

    created = store_a.create_theme(make_theme("Tema A"), css="orin-button { color: #fff; }")
    theme_id = created["id"]
    assert created["ref"] == f"custom:{theme_id}"
    assert created["css"] == "pending"
    assert created["css_sha256"] is not None
    assert created["variants"] == ["dark"]
    assert created["has_draft"] is False
    assert created["draft"] is None

    # Isolation: user B cannot see, read, replace or delete user A's theme
    assert store_b.list_themes() == []
    with pytest.raises(ThemeNotFoundError):
        store_b.get_theme(theme_id)
    with pytest.raises(ThemeNotFoundError):
        store_b.replace_theme(theme_id, make_theme("Hijack"), expected_etag=created["etag"])
    with pytest.raises(ThemeNotFoundError):
        store_b.delete_theme(theme_id)

    # Read and replace with ETag
    loaded = store_a.get_theme(theme_id)
    assert loaded["etag"] == created["etag"]
    assert loaded["theme"]["name"] == "Tema A"

    # Quoted ETag (from HTTP If-Match) is accepted
    updated = store_a.replace_theme(
        theme_id,
        make_theme("Tema A v2", accent="#00ff88"),
        expected_etag=f'"{created["etag"]}"',
    )
    assert updated["etag"] != created["etag"]
    assert updated["theme"]["name"] == "Tema A v2"
    # CSS preserved when css=None
    assert updated["css_sha256"] == created["css_sha256"]

    # Stale ETag fails with ThemeConflict
    with pytest.raises(ThemeConflict):
        store_a.replace_theme(theme_id, make_theme("Stale"), expected_etag=created["etag"])

    # Duplicate
    dup = store_a.duplicate_theme(theme_id, name="Copia A")
    assert dup["id"] != theme_id
    assert dup["theme"]["name"] == "Copia A"
    assert dup["css_sha256"] == updated["css_sha256"]

    # List returns both
    listed = store_a.list_themes()
    assert {item["id"] for item in listed} == {theme_id, dup["id"]}

    # Delete
    store_a.delete_theme(theme_id)
    with pytest.raises(ThemeNotFoundError):
        store_a.get_theme(theme_id)


def test_draft_lifecycle_agent_protection_and_publish_conflict(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("Base"))
    theme_id = created["id"]
    base_etag = created["etag"]

    assert store.get_draft(theme_id) is None

    # Agent creates a draft and refines it twice
    d1 = store.save_draft(theme_id, make_theme("Base - IA 1"), origin="agent", css="orin-card { padding: 8px; }")
    assert d1["origin"] == "agent"
    assert d1["base_etag"] == base_etag
    assert d1["css"] == "orin-card { padding: 8px; }"

    d2 = store.save_draft(
        theme_id,
        make_theme("Base - IA 2"),
        origin="agent",
        expected_etag=d1["etag"],
    )
    assert d2["origin"] == "agent"
    assert d2["etag"] != d1["etag"]
    assert d2["css"] == "orin-card { padding: 8px; }"

    # User takes over the draft -> origin becomes "user"
    d_user = store.save_draft(theme_id, make_theme("Base - User"), origin="user")
    assert d_user["origin"] == "user"

    # Agent CANNOT overwrite a user draft
    with pytest.raises(ThemeConflict):
        store.save_draft(theme_id, make_theme("IA overwrite"), origin="agent")

    # Published theme changes directly -> draft base_etag becomes stale -> publish fails with ThemeConflict
    replaced = store.replace_theme(theme_id, make_theme("Published v2"), expected_etag=base_etag)
    assert replaced["etag"] != base_etag
    with pytest.raises(ThemeConflict):
        store.publish_draft(theme_id)

    # Discard draft and create fresh draft based on current published_etag
    assert store.discard_draft(theme_id) is True
    assert store.discard_draft(theme_id) is False
    assert store.get_draft(theme_id) is None

    fresh = store.save_draft(theme_id, make_theme("Ready to publish"), origin="user")
    assert fresh["base_etag"] == replaced["etag"]
    published = store.publish_draft(theme_id, expected_etag=replaced["etag"])
    assert published["theme"]["name"] == "Ready to publish"
    assert published["has_draft"] is False
    assert store.get_draft(theme_id) is None


def test_corrupted_json_preserved_byte_for_byte_and_listed_with_error(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    good = store.create_theme(make_theme("Tema Bom"))
    bad = store.create_theme(make_theme("Tema Quebrado"))

    bad_json_path = store.root / bad["id"] / "theme.json"
    corrupted_bytes = b'{"schemaVersion": 1, "name": "BROKEN'
    bad_json_path.write_bytes(corrupted_bytes)

    # Direct read raises ThemeCorrupted and never overwrites file
    with pytest.raises(ThemeCorrupted):
        store.get_theme(bad["id"])
    assert bad_json_path.read_bytes() == corrupted_bytes

    # Replace also refuses to overwrite corrupted theme
    with pytest.raises(ThemeCorrupted):
        store.replace_theme(bad["id"], make_theme("Fix"), expected_etag=bad["etag"])
    assert bad_json_path.read_bytes() == corrupted_bytes

    # Listing returns good theme normally AND corrupted theme with `error`
    listed = store.list_themes()
    by_id = {item["id"]: item for item in listed}
    assert set(by_id.keys()) == {good["id"], bad["id"]}
    assert "error" not in by_id[good["id"]]
    assert by_id[good["id"]]["name"] == "Tema Bom"
    assert "error" in by_id[bad["id"]]
    assert by_id[bad["id"]]["error"]["code"] == "theme_corrupted"
    assert bad_json_path.read_bytes() == corrupted_bytes


def test_assets_gc_respects_published_draft_and_grace_period(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes", asset_gc_grace_seconds=300.0)
    created = store.create_theme(make_theme("Com Assets"))
    theme_id = created["id"]

    img_pub = store.add_asset(theme_id, make_png_bytes((24, 24), (10, 20, 30, 255)))
    img_draft = store.add_asset(theme_id, make_png_bytes((24, 24), (40, 50, 60, 255)))
    img_unused = store.add_asset(theme_id, make_png_bytes((24, 24), (70, 80, 90, 255)))

    sha_pub = img_pub["name"].split(".")[0]
    sha_draft = img_draft["name"].split(".")[0]

    # Reference img_pub in published and img_draft in draft
    updated = store.replace_theme(
        theme_id,
        make_theme("Com Assets", images={"mascot": {"image": f"asset:{sha_pub}"}}),
        expected_etag=created["etag"],
    )
    store.save_draft(
        theme_id,
        make_theme("Com Assets Draft", images={"mascot": {"image": f"asset:{sha_draft}"}}),
        origin="user",
    )

    # Freshly uploaded unused asset MUST survive within grace period
    removed = store.collect_unused_assets(theme_id)
    assert removed == []
    assert (store.root / theme_id / "assets" / img_unused["name"]).is_file()

    # Age the unused asset's mtime past grace period -> only img_unused is collected
    unused_path = store.root / theme_id / "assets" / img_unused["name"]
    old_time = unused_path.stat().st_mtime - 600
    os.utime(unused_path, (old_time, old_time))

    removed = store.collect_unused_assets(theme_id)
    assert removed == [img_unused["name"]]
    assert not unused_path.exists()
    assert (store.root / theme_id / "assets" / img_pub["name"]).is_file()
    assert (store.root / theme_id / "assets" / img_draft["name"]).is_file()

    # Discard draft and age img_draft -> now img_draft is collected too
    store.discard_draft(theme_id)
    draft_path = store.root / theme_id / "assets" / img_draft["name"]
    os.utime(draft_path, (old_time, old_time))
    removed2 = store.collect_unused_assets(theme_id)
    assert removed2 == [img_draft["name"]]
    assert not draft_path.exists()
    assert (store.root / theme_id / "assets" / img_pub["name"]).is_file()
    assert updated["etag"]


def test_font_limit_4_per_theme_and_css_limit(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("Fontes"))
    theme_id = created["id"]

    for i in range(4):
        info = store.add_asset(theme_id, make_valid_woff2(f"font-payload-{i}-abcdef".encode()))
        assert info["kind"] == "font"

    # Uploading a 5th distinct font fails
    with pytest.raises(ThemeLimitError):
        store.add_asset(theme_id, make_valid_woff2(b"font-payload-5-abcdef"))

    # Uploading an existing font again is idempotent
    same = store.add_asset(theme_id, make_valid_woff2(b"font-payload-0-abcdef"))
    assert same["kind"] == "font"

    # CSS exceeding 128 KB fails
    with pytest.raises(ThemeValidationError):
        store.create_theme(make_theme("Big CSS"), css="a" * (MAX_THEME_CSS_BYTES + 1))


def test_limit_100_themes_per_user(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes", max_themes=3)
    for i in range(3):
        store.create_theme(make_theme(f"Tema {i}"))
    with pytest.raises(ThemeLimitError):
        store.create_theme(make_theme("Tema 4"))
    assert MAX_THEMES_PER_USER == 100


def test_rejects_invalid_ids_and_symlinks(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    for bad_id in ("../escape", "thm_123", "abc/def", "thm_UPPERCASE12345678"):
        with pytest.raises(ThemeNotFoundError):
            store.get_theme(bad_id)

    # Plant a symlink (or NTFS junction on Windows without admin) theme directory
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "theme.json").write_text(json.dumps(make_theme("Escaped")), encoding="utf-8")
    link_id = "thm_" + ("a" * 24)
    store.root.mkdir(parents=True, exist_ok=True)
    link_path = store.root / link_id
    created_link = False
    try:
        link_path.symlink_to(outside, target_is_directory=True)
        created_link = True
    except OSError:
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(outside)],
                capture_output=True,
                text=True,
                check=False,
            )
            created_link = proc.returncode == 0
    if not created_link:
        pytest.skip("OS does not allow creating symlinks or junctions in this environment")

    with pytest.raises(ThemeNotFoundError):
        store.get_theme(link_id)
    assert all(item["id"] != link_id for item in store.list_themes())


def test_two_process_concurrent_replace_one_wins_one_conflicts(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("Concorrente"))
    theme_id = created["id"]
    etag = created["etag"]

    worker_code = """
import json, sys, time
from pathlib import Path
from agentos.themes.models import ThemeConflict
from agentos.themes.store import ThemeStore

root = Path(sys.argv[1])
theme_id = sys.argv[2]
etag = sys.argv[3]
worker_name = sys.argv[4]
start_at = float(sys.argv[5])

store = ThemeStore(root)
theme = {
    "schemaVersion": 1,
    "name": f"Winner-{worker_name}",
    "variants": {
        "dark": {
            "palette": {
                "background": "#101218",
                "surface": "#1a1d26",
                "text": "#f0f2f8",
                "accent": "#112233" if worker_name == "A" else "#445566",
            }
        }
    },
}

remaining = start_at - time.time()
if remaining > 0:
    time.sleep(remaining)

try:
    res = store.replace_theme(theme_id, theme, expected_etag=etag)
    print(json.dumps({"status": "ok", "etag": res["etag"], "name": res["theme"]["name"]}))
except ThemeConflict:
    print(json.dumps({"status": "conflict"}))
"""

    import time

    start_at = time.time() + 0.35
    repo_root = Path(__file__).resolve().parents[3]
    env = os.environ.copy()
    env["PYTHONPATH"] = str(repo_root / "src")

    p1 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(store.root), theme_id, etag, "A", str(start_at)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", worker_code, str(store.root), theme_id, etag, "B", str(start_at)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )

    out1, err1 = p1.communicate(timeout=15)
    out2, err2 = p2.communicate(timeout=15)
    assert p1.returncode == 0, err1
    assert p2.returncode == 0, err2

    r1 = json.loads(out1.strip())
    r2 = json.loads(out2.strip())
    statuses = sorted([r1["status"], r2["status"]])
    assert statuses == ["conflict", "ok"], f"Expected 1 ok + 1 conflict, got {r1} and {r2}"

    winner = r1 if r1["status"] == "ok" else r2
    final = store.get_theme(theme_id)
    assert final["etag"] == winner["etag"]
    assert final["theme"]["name"] == winner["name"]


def test_duplicate_from_preset(tmp_path: Path) -> None:
    presets_root = tmp_path / "presets"
    preset_dir = presets_root / "neon-demo"
    (preset_dir / "assets").mkdir(parents=True)
    (preset_dir / "LICENSES").mkdir(parents=True)

    img = make_png_bytes((32, 32), (0, 255, 200, 255))
    from agentos.themes.assets import normalize_image

    norm = normalize_image(img)
    (preset_dir / "assets" / norm.name).write_bytes(norm.data)
    (preset_dir / "LICENSES" / "OFL.txt").write_text("SIL Open Font License", encoding="utf-8")
    (preset_dir / "theme.json").write_text(
        json.dumps(make_theme("Neon Demo", images={"mascot": {"image": f"asset:{norm.sha256}"}})),
        encoding="utf-8",
    )

    preset_store = PresetStore(presets_root)
    user_store = ThemeStore(tmp_path / "user_themes")

    copied = user_store.duplicate_preset("neon-demo", preset_store=preset_store, name="Meu Neon")
    assert copied["theme"]["name"] == "Meu Neon"
    assert norm.sha256 in copied["assets"]
    assert (user_store.root / copied["id"] / "LICENSES" / "OFL.txt").read_text(encoding="utf-8") == "SIL Open Font License"


def _cite_background(sha: str) -> dict[str, Any]:
    return {"images": {"app-background": {"image": f"asset:{sha}"}}}


def test_theme_citing_missing_asset_is_refused_everywhere(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    broken = make_theme("Quebrado", **_cite_background("a" * 64))
    with pytest.raises(ThemeValidationError) as on_create:
        store.create_theme(broken)
    assert on_create.value.problems[0]["path"] == "images.app-background.image"

    created = store.create_theme(make_theme())
    with pytest.raises(ThemeValidationError):
        store.replace_theme(created["id"], broken, expected_etag=created["etag"])
    with pytest.raises(ThemeValidationError):
        store.save_draft(created["id"], broken, origin="user")
    assert store.get_draft(created["id"]) is None
    assert store.get_theme(created["id"])["etag"] == created["etag"]


def test_font_limit_makes_room_by_dropping_old_unused_uploads(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    theme_id = store.create_theme(make_theme())["id"]
    names = [store.add_asset(theme_id, make_valid_woff2(payload=bytes([i]) * 40))["name"] for i in range(4)]
    with pytest.raises(ThemeLimitError):
        store.add_asset(theme_id, make_valid_woff2(payload=b"z" * 40))

    oldest = tmp_path / "themes" / theme_id / "assets" / names[0]
    os.utime(oldest, (oldest.stat().st_mtime - 120, oldest.stat().st_mtime - 120))
    fifth = store.add_asset(theme_id, make_valid_woff2(payload=b"z" * 40))
    assert not oldest.exists()
    assert set(store.get_theme(theme_id)["assets"]) == {n.split(".")[0] for n in [*names[1:], fifth["name"]]}


@pytest.mark.parametrize("limit", ["MAX_ASSETS_PER_THEME", "MAX_ASSET_BYTES_PER_THEME"])
def test_asset_count_and_size_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limit: str) -> None:
    store = ThemeStore(tmp_path / "themes")
    theme_id = store.create_theme(make_theme())["id"]
    first = store.add_asset(theme_id, make_png_bytes(color=(1, 2, 3, 255)))
    monkeypatch.setattr(f"agentos.themes.store.{limit}", 1 if limit == "MAX_ASSETS_PER_THEME" else first["bytes"] + 1)
    with pytest.raises(ThemeLimitError):
        store.add_asset(theme_id, make_png_bytes(color=(9, 8, 7, 255)))
    # The same file again is not a new asset
    assert store.add_asset(theme_id, make_png_bytes(color=(1, 2, 3, 255)))["name"] == first["name"]
