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

    manifest = json.loads((store.root / bad["id"] / "publish.json").read_text(encoding="utf-8"))
    bad_json_path = store.root / bad["id"] / f"theme.{manifest['json_sha256']}.json"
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


def test_publish_and_replace_never_gc_and_support_undo_to_previous_image(tmp_path: Path) -> None:
    import time

    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("Undo"))
    tid = created["id"]

    img_a = store.add_asset(tid, make_png_bytes((24, 24), (200, 10, 10, 255)))
    img_b = store.add_asset(tid, make_png_bytes((24, 24), (10, 200, 10, 255)))
    sha_a = img_a["name"].split(".", 1)[0]
    sha_b = img_b["name"].split(".", 1)[0]

    # Publish theme referencing image A, then age image A by 3 days (uploaded yesterday/older)
    v1 = store.replace_theme(tid, make_theme("Undo A", **_cite_background(sha_a)), expected_etag=created["etag"])
    path_a = store.root / tid / "assets" / img_a["name"]
    three_days_ago = time.time() - (72 * 3600)
    os.utime(path_a, (three_days_ago, three_days_ago))

    # Switch to image B via draft + publish -> image A MUST NOT be deleted and its mtime must be refreshed
    before_switch = time.time() - 1.0
    store.save_draft(tid, make_theme("Undo B", **_cite_background(sha_b)), origin="user")
    v2 = store.publish_draft(tid, expected_etag=v1["etag"])
    assert path_a.is_file(), "Publishing must not delete previously referenced asset A"
    assert path_a.stat().st_mtime >= before_switch, "Unreferenced asset mtime must be updated on reference loss"

    # Undo back to image A works seamlessly!
    v3 = store.replace_theme(tid, make_theme("Undo Back A", **_cite_background(sha_a)), expected_etag=v2["etag"])
    assert sha_a in v3["assets"]
    assert (store.root / tid / "assets" / img_b["name"]).is_file(), "replace_theme must not delete asset B"


def test_add_asset_limit_pressure_gc_order_24h_and_60s_protection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time

    store = ThemeStore(tmp_path / "themes")
    tid = store.create_theme(make_theme("Pressure"))["id"]
    monkeypatch.setattr("agentos.themes.store.MAX_ASSETS_PER_THEME", 3)

    a1 = store.add_asset(tid, make_png_bytes((16, 16), (1, 1, 1, 255)))
    a2 = store.add_asset(tid, make_png_bytes((16, 16), (2, 2, 2, 255)))
    a3 = store.add_asset(tid, make_png_bytes((16, 16), (3, 3, 3, 255)))

    assets_dir = store.root / tid / "assets"
    now = time.time()
    # a1: 48h old (>= 24h), a2: 2h old (60s..24h), a3: 10s old (< 60s, protected!)
    os.utime(assets_dir / a1["name"], (now - 48 * 3600, now - 48 * 3600))
    os.utime(assets_dir / a2["name"], (now - 2 * 3600, now - 2 * 3600))
    os.utime(assets_dir / a3["name"], (now - 10, now - 10))

    # Adding a4 needs 1 slot -> must evict ONLY a1 (the >= 24h one), keeping a2 and a3
    a4 = store.add_asset(tid, make_png_bytes((16, 16), (4, 4, 4, 255)))
    assert not (assets_dir / a1["name"]).exists()
    assert (assets_dir / a2["name"]).exists()
    assert (assets_dir / a3["name"]).exists()
    assert (assets_dir / a4["name"]).exists()

    # Adding a5 needs 1 slot -> no >=24h left, so evicts a2 (2h old, >=60s)
    a5 = store.add_asset(tid, make_png_bytes((16, 16), (5, 5, 5, 255)))
    assert not (assets_dir / a2["name"]).exists()
    assert (assets_dir / a3["name"]).exists()
    assert (assets_dir / a4["name"]).exists()
    assert (assets_dir / a5["name"]).exists()

    # Now a3, a4, a5 are all < 60s old -> adding a6 MUST fail with ThemeLimitError (never evicts < 60s)
    with pytest.raises(ThemeLimitError):
        store.add_asset(tid, make_png_bytes((16, 16), (6, 6, 6, 255)))


def test_delete_uses_trash_rename_maps_busy_to_lock_timeout_and_cleans_stale_trash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from agentos.themes.models import ThemeLockTimeoutError

    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("BusyDel"))
    tid = created["id"]
    theme_dir = store.root / tid

    # Simulate directory in use on Windows (PermissionError during os.replace)
    real_replace = os.replace

    def _busy_replace(src: Any, dst: Any) -> None:
        if Path(src) == theme_dir:
            raise PermissionError(13, "Directory in use", str(src))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _busy_replace)
    with pytest.raises(ThemeLockTimeoutError) as exc_info:
        store.delete_theme(tid)
    assert str(tmp_path) not in exc_info.value.message
    assert theme_dir.is_dir()
    assert (theme_dir / "publish.json").is_file()
    monkeypatch.undo()

    # Plant stale (> 1h) and fresh (< 1h) .trash_* and .tmp_* dirs
    stale_trash = store.root / ".trash_old_1234"
    stale_tmp = store.root / ".tmp_old_5678"
    fresh_trash = store.root / ".trash_fresh_9999"
    for d in (stale_trash, stale_tmp, fresh_trash):
        d.mkdir(parents=True)
        (d / "marker.txt").write_text("x", encoding="utf-8")
    old_ts = time.time() - 4000
    os.utime(stale_trash, (old_ts, old_ts))
    os.utime(stale_tmp, (old_ts, old_ts))

    store.delete_theme(tid)
    assert not theme_dir.exists()
    assert not stale_trash.exists()
    assert not stale_tmp.exists()
    assert fresh_trash.exists()


def test_corrupted_draft_does_not_break_published_theme_and_can_be_discarded(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("Resilient"))
    tid = created["id"]
    store.save_draft(tid, make_theme("Draft Good"), origin="user")

    # Corrupt draft by deleting meta.json (simulating partial crash)
    (store.root / tid / "draft" / "meta.json").unlink()

    # Published theme still loads cleanly with draft: {"error": "theme_corrupted"}
    loaded = store.get_theme(tid)
    assert loaded["etag"] == created["etag"]
    assert loaded["has_draft"] is True
    assert loaded["draft"] == {"error": "theme_corrupted"}

    # get_draft still raises ThemeCorrupted
    with pytest.raises(ThemeCorrupted):
        store.get_draft(tid)

    # Discarding the corrupted draft works!
    assert store.discard_draft(tid) is True
    after = store.get_theme(tid)
    assert after["has_draft"] is False
    assert after["draft"] is None


def test_publish_manifest_detects_half_written_theme_json_and_css(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("Consistent"), css="orin-button { opacity: 0.9; }")
    tid = created["id"]
    theme_dir = store.root / tid
    assert (theme_dir / "publish.json").is_file()

    manifest = json.loads((theme_dir / "publish.json").read_text(encoding="utf-8"))
    pointed_json = theme_dir / f"theme.{manifest['json_sha256']}.json"
    # Tamper with pointed theme.<sha>.json so its content diverges from publish.json
    pointed_json.write_text(
        json.dumps(make_theme("HalfWritten", accent="#00ff00")),
        encoding="utf-8",
    )
    with pytest.raises(ThemeCorrupted, match=r"inconsistent|publish"):
        store.get_theme(tid)


def test_blur_generation_runs_outside_theme_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    from agentos.themes import store as store_mod

    store = ThemeStore(tmp_path / "themes", lock_timeout_seconds=0.8)
    created = store.create_theme(make_theme("BlurLock"))
    tid = created["id"]
    asset = store.add_asset(tid, make_png_bytes((32, 32), (80, 90, 100, 255)))
    sha = asset["name"].split(".", 1)[0]

    blur_started = threading.Event()
    allow_blur_finish = threading.Event()
    real_render = store_mod.render_blurred_image_bytes

    def _slow_blur(source_bytes: bytes, radius: int) -> bytes:
        blur_started.set()
        assert allow_blur_finish.wait(timeout=5.0)
        return real_render(source_bytes, radius)

    monkeypatch.setattr(store_mod, "render_blurred_image_bytes", _slow_blur)

    blur_result: dict[str, Any] = {}

    def _worker() -> None:
        blur_result["out"] = store.read_asset_bytes(tid, f"{sha}.blur8.webp")

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    assert blur_started.wait(timeout=3.0)

    # While blur is running, reading and replacing the theme MUST succeed without blocking on theme lock!
    loaded = store.get_theme(tid)
    assert loaded["etag"] == created["etag"]
    replaced = store.replace_theme(tid, make_theme("BlurLock v2"), expected_etag=created["etag"])
    assert replaced["theme"]["name"] == "BlurLock v2"

    allow_blur_finish.set()
    t.join(timeout=5.0)
    data, media_type = blur_result["out"]
    assert media_type == "image/webp"
    assert data[:4] == b"RIFF"


def test_list_themes_acquires_per_theme_lock(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = ThemeStore(tmp_path / "themes")
    t1 = store.create_theme(make_theme("LockOne"))
    t2 = store.create_theme(make_theme("LockTwo"))

    locked_ids: list[str] = []
    real_theme_lock = store._theme_lock

    from contextlib import contextmanager

    @contextmanager
    def _spy_lock(theme_id: str):
        locked_ids.append(theme_id)
        with real_theme_lock(theme_id):
            yield

    monkeypatch.setattr(store, "_theme_lock", _spy_lock)
    listed = store.list_themes()
    assert {item["id"] for item in listed} == {t1["id"], t2["id"]}
    assert set(locked_ids) == {t1["id"], t2["id"]}


def test_publish_single_commit_point_permission_error_on_every_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Injecting PermissionError on every os.replace during publish/replace must never corrupt the theme."""
    from agentos.themes.models import ThemeLockTimeoutError

    store = ThemeStore(tmp_path / "themes")

    # Scenarios: (initial_css, updated_css, with_draft, operation)
    scenarios = [
        ("orin-button { opacity: 0.9; }", "orin-button { opacity: 0.5; }", False, "replace"),
        ("orin-button { opacity: 0.9; }", "", False, "replace"),
        ("", "orin-button { opacity: 0.7; }", False, "replace"),
        ("orin-button { opacity: 0.9; }", "orin-button { opacity: 0.3; }", True, "replace"),
        ("orin-button { opacity: 0.9; }", "orin-button { opacity: 0.2; }", True, "publish_draft"),
        ("orin-button { opacity: 0.9; }", "", True, "publish_draft"),
        ("", "orin-button { opacity: 0.8; }", True, "publish_draft"),
    ]

    real_replace = os.replace

    for idx, (initial_css, updated_css, with_draft, op) in enumerate(scenarios):
        created = store.create_theme(make_theme(f"CommitV1-{idx}", accent="#112233"), css=initial_css)
        tid = created["id"]
        theme_dir = store.root / tid
        assert (theme_dir / "publish.json").is_file()
        assert not (theme_dir / "theme.json").exists()
        assert not (theme_dir / "theme.css").exists()

        draft_etag: str | None = None
        if with_draft:
            draft = store.save_draft(
                tid,
                make_theme(f"CommitV2-{idx}", accent="#445566"),
                origin="user",
                css=updated_css,
                expected_etag=created["etag"],
            )
            draft_etag = draft["etag"]

        # Count how many os.replace calls happen in a clean write for this scenario
        # (1 for json, 0 or 1 for css, 1 for publish.json). Fail each step 1..3 separately.
        for fail_step in (1, 2, 3):
            call_count = 0

            def _failing_replace(
                src: Any,
                dst: Any,
                *,
                _fail_at: int = fail_step,
                _theme_dir: Path = theme_dir,
            ) -> None:
                nonlocal call_count
                dst_path = Path(dst)
                if dst_path.parent == _theme_dir and (
                    dst_path.name == "publish.json"
                    or dst_path.name.startswith("theme.")
                ):
                    call_count += 1
                    if call_count == _fail_at:
                        raise PermissionError(13, "Simulated busy file", str(dst_path))
                real_replace(src, dst)

            monkeypatch.setattr(os, "replace", _failing_replace)
            failed = False
            try:
                if op == "replace":
                    store.replace_theme(
                        tid,
                        make_theme(f"CommitV2-{idx}", accent="#445566"),
                        expected_etag=created["etag"],
                        css=updated_css,
                    )
                else:
                    store.publish_draft(
                        tid,
                        expected_etag=created["etag"],
                        expected_draft_etag=draft_etag,
                    )
            except ThemeLockTimeoutError:
                failed = True
            finally:
                monkeypatch.undo()

            if not failed:
                # Scenario only needed < fail_step writes (e.g. no CSS file), so commit succeeded cleanly.
                loaded = store.get_theme(tid)
                assert loaded["theme"]["name"] == f"CommitV2-{idx}"
                css_text, _ = store.get_css(tid)
                assert css_text == updated_css
                assert len(list(theme_dir.glob("theme.*.json"))) == 1
                assert len(list(theme_dir.glob("theme.*.css"))) == (1 if updated_css else 0)
                break

            # After failure: theme MUST load intact at the OLD version with matching CSS and intact draft!
            loaded = store.get_theme(tid)
            assert loaded["etag"] == created["etag"]
            assert loaded["theme"]["name"] == f"CommitV1-{idx}"
            css_text, _ = store.get_css(tid)
            assert css_text == initial_css
            if with_draft:
                loaded_draft = store.get_draft(tid)
                assert loaded_draft is not None
                assert loaded_draft["etag"] == draft_etag
                assert loaded["has_draft"] is True

        # Retry without injected failure MUST succeed with the old ETag!
        current_before_retry = store.get_theme(tid)
        if current_before_retry["etag"] == created["etag"]:
            if op == "replace":
                after = store.replace_theme(
                    tid,
                    make_theme(f"CommitV2-{idx}", accent="#445566"),
                    expected_etag=created["etag"],
                    css=updated_css,
                )
            else:
                after = store.publish_draft(
                    tid,
                    expected_etag=created["etag"],
                    expected_draft_etag=draft_etag,
                )
            assert after["theme"]["name"] == f"CommitV2-{idx}"
            css_after, _ = store.get_css(tid)
            assert css_after == updated_css
            # Old versioned files must be cleaned up (only the pointed json + optional css remain)
            json_files = [p.name for p in theme_dir.glob("theme.*.json")]
            css_files = [p.name for p in theme_dir.glob("theme.*.css")]
            assert len(json_files) == 1
            assert len(css_files) == (1 if updated_css else 0)


def test_total_image_pixels_200mp_limit_in_store_and_roundtrip(tmp_path: Path) -> None:
    """Store must enforce the same 200 MP referenced-image cap as import; at the limit, roundtrip works."""
    from agentos.themes.package import export_theme_package, import_theme_package

    store_a = ThemeStore(tmp_path / "a")
    store_b = ThemeStore(tmp_path / "b")
    created = store_a.create_theme(make_theme("PixelCap"))
    tid = created["id"]

    # 12 solid 4096x4096 images = 201,326,592 px (> 200 MP)
    # 11 solid 4096x4096 + 1 solid 3930x3930 = 199,994,276 px (<= 200 MP)
    big_shas: list[str] = []
    for i in range(12):
        png = make_png_bytes((4096, 4096), (i * 19, (i * 37) & 0xFF, (i * 61) & 0xFF, 255))
        meta = store_a.add_asset(tid, png)
        big_shas.append(meta["name"].split(".", 1)[0])

    fit_png = make_png_bytes((3930, 3930), (12, 34, 56, 255))
    fit_meta = store_a.add_asset(tid, fit_png)
    fit_sha = fit_meta["name"].split(".", 1)[0]

    over_css = "\n".join(f".bg-{i} {{ background-image: url('asset:{s}'); }}" for i, s in enumerate(big_shas))
    with pytest.raises(ThemeLimitError, match=r"200.*megapixel"):
        store_a.replace_theme(tid, make_theme("TooManyPx"), expected_etag=created["etag"], css=over_css)

    with pytest.raises(ThemeLimitError, match=r"200.*megapixel"):
        store_a.save_draft(
            tid,
            make_theme("TooManyPxDraft"),
            origin="user",
            css=over_css,
            expected_etag=created["etag"],
        )

    # create_theme_with_files must also reject > 200 MP
    assets_dir = store_a.root / tid / "assets"
    raw_over_assets: dict[str, tuple[bytes, dict[str, Any] | None]] = {}
    for s in big_shas:
        p = next(assets_dir.glob(f"{s}.*"))
        raw_over_assets[p.name] = (p.read_bytes(), None)
    with pytest.raises(ThemeLimitError, match=r"200.*megapixel"):
        store_a.create_theme_with_files(make_theme("TooManyCreate"), css=over_css, assets=raw_over_assets)

    # At limit (11x 4096x4096 + 1x 3930x3930 = 199.994 MP): save, draft -> publish, export, reimport!
    at_limit_shas = [*big_shas[:11], fit_sha]
    ok_css = "\n".join(f".bg-{i} {{ background-image: url('asset:{s}'); }}" for i, s in enumerate(at_limit_shas))
    draft = store_a.save_draft(
        tid,
        make_theme("AtLimitPx"),
        origin="user",
        css=ok_css,
        expected_etag=created["etag"],
    )
    published = store_a.publish_draft(
        tid,
        expected_etag=created["etag"],
        expected_draft_etag=draft["etag"],
    )

    pkg = export_theme_package(store_a, tid)
    imported = import_theme_package(store_b, pkg)
    assert imported["etag"] == published["etag"]
    assert set(imported["assets"].keys()) == set(at_limit_shas)


def test_pressure_gc_preflights_and_deletes_nothing_if_limit_still_exceeded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under limit pressure, if evicting all eligible assets still won't fit, delete NOTHING."""
    import time
    from agentos.themes import store as store_mod

    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("NoPartialGC"))
    tid = created["id"]

    # Case 1: Byte limit — 1 referenced asset + 1 old unreferenced small asset; incoming won't fit even after eviction
    ref_asset = store.add_asset(tid, make_png_bytes((128, 128), (10, 20, 30, 255)))
    ref_sha = ref_asset["name"].split(".", 1)[0]
    store.replace_theme(
        tid,
        make_theme("NoPartialGC", images={"mascot": {"image": f"asset:{ref_sha}"}}),
        expected_etag=created["etag"],
    )

    old_unused = store.add_asset(tid, make_png_bytes((16, 16), (99, 88, 77, 255)))
    assets_dir = store.root / tid / "assets"
    old_path = assets_dir / old_unused["name"]
    old_ts = time.time() - 48 * 3600
    os.utime(old_path, (old_ts, old_ts))

    # Set byte cap so ref_asset + incoming > cap even if old_unused is evicted
    incoming_png = make_png_bytes((256, 256), (40, 50, 60, 255))
    cap = ref_asset["bytes"] + 10
    monkeypatch.setattr(store_mod, "MAX_ASSET_BYTES_PER_THEME", cap)

    with pytest.raises(ThemeLimitError):
        store.add_asset(tid, incoming_png)
    # old_unused MUST still exist because evicting it wouldn't solve the limit!
    assert old_path.is_file()

    # Case 2: Count limit — 2 referenced + 1 old unused = 3, cap = 2 (even removing 1 leaves 2 >= 2)
    monkeypatch.undo()
    ref2 = store.add_asset(tid, make_png_bytes((16, 16), (1, 2, 3, 255)))
    ref2_sha = ref2["name"].split(".", 1)[0]
    cur = store.get_theme(tid)
    store.replace_theme(
        tid,
        make_theme("NoPartialGC2", images={"mascot": {"image": f"asset:{ref_sha}"}}),
        expected_etag=cur["etag"],
        css=f".x {{ background-image: url('asset:{ref2_sha}'); }}",
    )
    os.utime(old_path, (old_ts, old_ts))
    monkeypatch.setattr(store_mod, "MAX_ASSETS_PER_THEME", 2)
    with pytest.raises(ThemeLimitError):
        store.add_asset(tid, make_png_bytes((16, 16), (200, 100, 50, 255)))
    assert old_path.is_file()


def test_blur_write_under_theme_lock_and_does_not_recreate_deleted_theme(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Blur persists derived file under _theme_lock without mkdir(parents=True), so deleted themes are never recreated."""
    import threading
    from contextlib import contextmanager
    from agentos.themes import store as store_mod

    store = ThemeStore(tmp_path / "themes", lock_timeout_seconds=1.5)
    created = store.create_theme(make_theme("BlurDeleteRace"))
    tid = created["id"]
    asset = store.add_asset(tid, make_png_bytes((32, 32), (80, 90, 100, 255)))
    sha = asset["name"].split(".", 1)[0]

    # 1. Verify write acquires _theme_lock (Step 1 read + Step 3 write = at least 2 acquisitions)
    theme_lock_count = 0
    real_lock = store._theme_lock

    @contextmanager
    def _counting_lock(theme_id: str):
        nonlocal theme_lock_count
        if theme_id == tid:
            theme_lock_count += 1
        with real_lock(theme_id):
            yield

    monkeypatch.setattr(store, "_theme_lock", _counting_lock)
    data, media_type = store.read_asset_bytes(tid, f"{sha}.blur4.webp")
    assert media_type == "image/webp" and data[:4] == b"RIFF"
    assert theme_lock_count >= 2
    monkeypatch.undo()

    # 2. Delete theme while blur8 is computing -> must raise ThemeNotFoundError and NOT recreate theme_dir!
    blur_started = threading.Event()
    allow_finish = threading.Event()
    real_render = store_mod.render_blurred_image_bytes

    def _slow_render(src: bytes, radius: int) -> bytes:
        blur_started.set()
        assert allow_finish.wait(timeout=5.0)
        return real_render(src, radius)

    monkeypatch.setattr(store_mod, "render_blurred_image_bytes", _slow_render)
    outcome: dict[str, Any] = {}

    def _worker() -> None:
        try:
            store.read_asset_bytes(tid, f"{sha}.blur8.webp")
            outcome["ok"] = True
        except BaseException as exc:  # noqa: BLE001
            outcome["exc"] = exc

    t = threading.Thread(target=_worker, daemon=True)
    t.start()
    assert blur_started.wait(timeout=3.0)

    store.delete_theme(tid)
    assert not (store.root / tid).exists()

    allow_finish.set()
    t.join(timeout=5.0)
    assert isinstance(outcome.get("exc"), ThemeNotFoundError)
    assert not (store.root / tid).exists()


def test_draft_trash_recovery_on_crash_even_with_old_mtime(tmp_path: Path) -> None:
    """Crash after moving draft -> .draft_trash_* must recover the draft even if the folder has an old mtime."""
    import time

    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("DraftRecover"))
    tid = created["id"]
    draft = store.save_draft(tid, make_theme("OldButValidDraft"), origin="user", expected_etag=created["etag"])

    theme_dir = store.root / tid
    draft_dir = theme_dir / "draft"
    trash_dir = theme_dir / ".draft_trash_deadbeef"
    os.replace(draft_dir, trash_dir)
    # Simulate an old draft folder (> 1h old) whose mtime was preserved on rename!
    old_ts = time.time() - 48 * 3600
    os.utime(trash_dir, (old_ts, old_ts))
    # Also leave a half-written .draft_tmp_* from the interrupted save_draft
    tmp_dir = theme_dir / ".draft_tmp_cafebabe"
    tmp_dir.mkdir()
    (tmp_dir / "theme.json").write_bytes(b"{partial")

    # Reading or saving draft MUST recover .draft_trash_* instead of deleting it or losing the draft!
    recovered = store.get_draft(tid)
    assert recovered is not None
    assert recovered["etag"] == draft["etag"]
    assert recovered["theme"]["name"] == "OldButValidDraft"
    assert (theme_dir / "draft").is_dir()
    assert not trash_dir.exists()

    loaded = store.get_theme(tid)
    assert loaded["has_draft"] is True
    assert loaded["draft"]["etag"] == draft["etag"]


def test_publish_draft_with_busy_draft_dir_never_marks_corrupted(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If draft/ cannot be renamed after publish_draft, it must NOT be partially deleted into theme_corrupted."""
    store = ThemeStore(tmp_path / "themes")
    created = store.create_theme(make_theme("PubBusyDraft"))
    tid = created["id"]
    draft = store.save_draft(tid, make_theme("PubBusyDraft V2"), origin="user", expected_etag=created["etag"])
    theme_dir = store.root / tid
    draft_dir = theme_dir / "draft"

    real_replace = os.replace
    real_unlink = os.unlink

    def _busy_draft_replace(src: Any, dst: Any) -> None:
        if Path(src) == draft_dir:
            raise PermissionError(13, "Draft dir in use", str(src))
        real_replace(src, dst)

    def _busy_draft_theme_json_unlink(path: Any, *args: Any, **kwargs: Any) -> None:
        if Path(path) == draft_dir / "theme.json":
            raise PermissionError(13, "Draft theme.json locked", str(path))
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "replace", _busy_draft_replace)
    monkeypatch.setattr(os, "unlink", _busy_draft_theme_json_unlink)
    published = store.publish_draft(tid, expected_etag=created["etag"], expected_draft_etag=draft["etag"])
    assert published["theme"]["name"] == "PubBusyDraft V2"
    assert published["draft"] != {"error": "theme_corrupted"}
    # draft/theme.json and draft/meta.json must NOT have been partially wiped
    assert (draft_dir / "theme.json").is_file()
    assert (draft_dir / "meta.json").is_file()

    # Even while rename is still blocked, get_theme and get_draft MUST NOT report theme_corrupted
    loaded = store.get_theme(tid)
    assert loaded["theme"]["name"] == "PubBusyDraft V2"
    assert loaded["draft"] != {"error": "theme_corrupted"}
    assert store.get_draft(tid) is None

    # Once unlocked, stale discarded draft is cleaned up and a new draft works cleanly
    monkeypatch.undo()
    new_draft = store.save_draft(tid, make_theme("PubBusyDraft V3"), origin="user", expected_etag=published["etag"])
    assert new_draft["theme"]["name"] == "PubBusyDraft V3"


def test_list_themes_reports_locked_theme_without_failing_whole_list(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A single theme with a busy lock must appear with error.code == 'theme_locked', not fail list_themes."""
    from contextlib import contextmanager
    from agentos.themes.models import ThemeLockTimeoutError

    store = ThemeStore(tmp_path / "themes")
    t1 = store.create_theme(make_theme("ThemeBusy"))
    t2 = store.create_theme(make_theme("ThemeFree"))

    real_lock = store._theme_lock

    @contextmanager
    def _busy_first(theme_id: str):
        if theme_id == t1["id"]:
            raise ThemeLockTimeoutError(f"Timed out acquiring lock for {theme_id}")
        with real_lock(theme_id):
            yield

    monkeypatch.setattr(store, "_theme_lock", _busy_first)
    listed = store.list_themes()
    by_id = {item["id"]: item for item in listed}
    assert set(by_id.keys()) == {t1["id"], t2["id"]}
    assert "error" not in by_id[t2["id"]]
    assert by_id[t2["id"]]["name"] == "ThemeFree"
    assert "error" in by_id[t1["id"]]
    assert by_id[t1["id"]]["error"]["code"] == "theme_locked"
    assert by_id[t1["id"]]["error"]["code"] != "theme_corrupted"


def _leave_draft_leftover(store: ThemeStore, tid: str, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Save a draft while removal of the previous one fails, as when a file inside it is open."""
    from agentos.themes import store as store_mod

    with monkeypatch.context() as patch:
        patch.setattr(store_mod.shutil, "rmtree", lambda *_a, **_k: None)
        store.save_draft(tid, make_theme(name), origin="user")


@pytest.mark.parametrize("finish", ["publish", "discard"])
@pytest.mark.parametrize("rename_blocked", [False, True])
def test_old_draft_leftover_never_comes_back(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    finish: str,
    rename_blocked: bool,
) -> None:
    store = ThemeStore(tmp_path / "themes")
    tid = store.create_theme(make_theme("Base"))["id"]
    theme_dir = store.root / tid
    store.save_draft(tid, make_theme("Rascunho velho"), origin="user")
    # Same on-disk state left by a crash between swapping the drafts and deleting the old one.
    leftover = theme_dir / ".draft_trash_deadbeef"
    leftover.mkdir()
    for name in ("theme.json", "meta.json"):
        (leftover / name).write_bytes((theme_dir / "draft" / name).read_bytes())

    real_replace = os.replace

    def _replace(src: Any, dst: Any) -> None:
        if rename_blocked and Path(src) == leftover:
            raise PermissionError(13, "in use", str(src))
        real_replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", _replace)
        if finish == "publish":
            published = store.publish_draft(tid)
            assert published["has_draft"] is False
            assert published["draft"] is None
        else:
            assert store.discard_draft(tid) is True

    assert store.get_draft(tid) is None
    assert store.get_theme(tid)["has_draft"] is False
    # The agent is free to propose a new draft: no `user` draft came back to block it.
    assert store.save_draft(tid, make_theme("Do agente"), origin="agent")["origin"] == "agent"


def test_leftover_from_failed_removal_on_save_never_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ThemeStore(tmp_path / "themes")
    tid = store.create_theme(make_theme("Base"))["id"]
    store.save_draft(tid, make_theme("Rascunho velho"), origin="user")
    _leave_draft_leftover(store, tid, monkeypatch, "Rascunho novo")
    assert store.publish_draft(tid)["theme"]["name"] == "Rascunho novo"
    assert store.get_draft(tid) is None


def test_partial_draft_leftover_is_not_restored(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path / "themes")
    tid = store.create_theme(make_theme("Base"))["id"]
    partial = store.root / tid / ".draft_trash_deadbeef"
    partial.mkdir()
    (partial / "theme.json").write_bytes(b"{}")
    assert store.get_draft(tid) is None
    assert store.get_theme(tid)["has_draft"] is False


def test_blur_is_rendered_once_for_concurrent_requests_and_locks_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    from agentos.themes import store as store_mod

    store = ThemeStore(tmp_path / "themes")
    tid = store.create_theme(make_theme("Blur"))["id"]
    sha = store.add_asset(tid, make_png_bytes())["name"].split(".")[0]
    real_render = store_mod.render_blurred_image_bytes
    renders: list[int] = []

    def _render(src: bytes, radius: int) -> bytes:
        renders.append(radius)
        time.sleep(0.3)
        return real_render(src, radius)

    monkeypatch.setattr(store_mod, "render_blurred_image_bytes", _render)
    results: list[bytes] = []
    threads = [
        threading.Thread(target=lambda: results.append(store.read_asset_bytes(tid, f"{sha}.blur8.webp")[0]))
        for _ in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    assert len(results) == 4
    assert len(set(results)) == 1
    assert renders == [8]

    locks_dir = store.root / ".locks"
    assert list(locks_dir.glob(f"blur_{tid}_*"))
    store.delete_theme(tid)
    assert not list(locks_dir.glob(f"*{tid}*"))
