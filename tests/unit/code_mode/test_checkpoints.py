"""Unit tests for FileCheckpointStore short hashed backup paths and legacy compatibility."""
from __future__ import annotations

from collections.abc import Iterator
from hashlib import sha256
import json
from pathlib import Path
import shutil
import tempfile
import pytest


@pytest.fixture()
def short_tmp_path() -> Iterator[Path]:
    """A short temporary folder: pytest-xdist nests tmp_path under popen-gwN, which pushes Windows paths past MAX_PATH."""
    path = Path(tempfile.mkdtemp(prefix="ocp"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)

from agentos.agentic.change_measure import measure_turn_changes
from agentos.code_mode.checkpoints import FileCheckpointStore


class _FakeToolset:
    def __init__(self, paths: list[str], *, turn_id: str) -> None:
        self._changed_paths = set(paths)
        self.turn_id = turn_id

    def changed_paths(self) -> tuple[str, ...]:
        return tuple(sorted(self._changed_paths))


def test_snapshot_uses_short_flat_hashed_backup_path_for_deep_nested_file(tmp_path: Path) -> None:
    store = FileCheckpointStore(tmp_path)
    rel_path = (
        "packages/alpha_service/modules/beta_feature/components/"
        "gamma_subcomponent/nested_directory/very_descriptive_implementation_module_name.py"
    )
    assert len(rel_path) > 130

    target = tmp_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("version = 1\n", encoding="utf-8")

    entry = store.snapshot_before_write("turn-long-path-001", rel_path)
    assert entry is not None
    assert entry["path"] == rel_path
    assert entry["existed"] is True

    expected_backup_rel = f"files/{sha256(rel_path.encode('utf-8')).hexdigest()[:20]}.bak"
    assert entry["backup_rel_path"] == expected_backup_rel
    assert len(entry["backup_rel_path"]) == 30

    backup_file = store.turn_dir("turn-long-path-001") / expected_backup_rel
    assert backup_file.is_file()
    assert backup_file.read_text(encoding="utf-8") == "version = 1\n"
    # Backup is stored flat inside files/, never mirroring the nested directory tree.
    assert backup_file.parent == store.turn_dir("turn-long-path-001") / "files"

    # Subsequent edits in the same turn preserve the initial snapshot.
    target.write_text("version = 2\n", encoding="utf-8")
    second_entry = store.snapshot_before_write("turn-long-path-001", rel_path)
    assert second_entry is not None
    assert second_entry["backup_rel_path"] == expected_backup_rel
    assert backup_file.read_text(encoding="utf-8") == "version = 1\n"

    # Change measurement reads the hashed backup seamlessly.
    toolset = _FakeToolset([rel_path], turn_id="turn-long-path-001")
    summary = measure_turn_changes(toolset, store, tmp_path, turn_id="turn-long-path-001")
    assert summary.lines_known is True
    assert summary.lines == 2

    # Rewind restores the original content AND stores its undo backup using the short hashed path.
    rewind_result = store.rewind_turn("turn-long-path-001")
    assert rewind_result["rewound"] is True
    assert rewind_result["restored_files"] == [rel_path]
    assert target.read_text(encoding="utf-8") == "version = 1\n"

    undo_id = rewind_result["undo_checkpoint_id"]
    assert undo_id
    undo_cp = store.get_checkpoint(undo_id)
    assert undo_cp is not None
    undo_entry = undo_cp["files_by_path"][rel_path]
    assert undo_entry["backup_rel_path"] == expected_backup_rel
    undo_backup_file = store.turn_dir(undo_id) / expected_backup_rel
    assert undo_backup_file.read_text(encoding="utf-8") == "version = 2\n"

    # Rewinding the undo checkpoint restores the post-edit version cleanly.
    undo_rewind = store.rewind_turn(undo_id)
    assert undo_rewind["restored_files"] == [rel_path]
    assert target.read_text(encoding="utf-8") == "version = 2\n"


def test_rewind_and_change_measure_remain_compatible_with_legacy_manifests(tmp_path: Path) -> None:
    store = FileCheckpointStore(tmp_path)
    turn_id = "turn-legacy-001"
    rel_explicit = "src/legacy_explicit.py"
    rel_implicit = "src/sub/legacy_implicit.py"

    f_explicit = tmp_path / rel_explicit
    f_implicit = tmp_path / rel_implicit
    f_explicit.parent.mkdir(parents=True, exist_ok=True)
    f_implicit.parent.mkdir(parents=True, exist_ok=True)
    f_explicit.write_text("after_explicit = True\n", encoding="utf-8")
    f_implicit.write_text("after_implicit = True\n", encoding="utf-8")

    # Simulate legacy checkpoint tree where backups mirrored files/<rel_path>.
    turn_dir = store.turn_dir(turn_id)
    b_explicit = turn_dir / "files" / rel_explicit
    b_implicit = turn_dir / "files" / rel_implicit
    b_explicit.parent.mkdir(parents=True, exist_ok=True)
    b_implicit.parent.mkdir(parents=True, exist_ok=True)
    b_explicit.write_text("before_explicit = True\n", encoding="utf-8")
    b_implicit.write_text("before_implicit = True\n", encoding="utf-8")

    manifest = {
        "turn_id": turn_id,
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "rewound_at": None,
        "files": {
            rel_explicit: {
                "path": rel_explicit,
                "existed": True,
                "sha256": sha256(b"before_explicit = True\n").hexdigest(),
                "size_bytes": len(b"before_explicit = True\n"),
                "backup_rel_path": f"files/{rel_explicit}",
            },
            rel_implicit: {
                "path": rel_implicit,
                "existed": True,
                "sha256": sha256(b"before_implicit = True\n").hexdigest(),
                "size_bytes": len(b"before_implicit = True\n"),
                # Legacy entry without explicit backup_rel_path must still fall back to files/<rel_path>.
            },
        },
    }
    (turn_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    toolset = _FakeToolset([rel_explicit, rel_implicit], turn_id=turn_id)
    summary = measure_turn_changes(toolset, store, tmp_path, turn_id=turn_id)
    assert summary.lines_known is True
    assert summary.lines == 4

    result = store.rewind_turn(turn_id)
    assert set(result["restored_files"]) == {rel_explicit, rel_implicit}
    assert f_explicit.read_text(encoding="utf-8") == "before_explicit = True\n"
    assert f_implicit.read_text(encoding="utf-8") == "before_implicit = True\n"


def test_forget_snapshot_removes_orphaned_hashed_backup(tmp_path: Path) -> None:
    store = FileCheckpointStore(tmp_path)
    first = tmp_path / "src" / "keep.py"
    second = tmp_path / "src" / "drop.py"
    first.parent.mkdir(parents=True, exist_ok=True)
    first.write_text("keep = 1\n", encoding="utf-8")
    second.write_text("drop = 1\n", encoding="utf-8")

    e1 = store.snapshot_before_write("turn-forget", "src/keep.py")
    e2 = store.snapshot_before_write("turn-forget", "src/drop.py")
    assert e1 is not None and e2 is not None
    b1 = store.turn_dir("turn-forget") / e1["backup_rel_path"]
    b2 = store.turn_dir("turn-forget") / e2["backup_rel_path"]
    assert b1.is_file() and b2.is_file()

    store.forget_snapshot("turn-forget", "src/drop.py")
    assert b1.is_file()
    assert not b2.exists()
    cp = store.get_checkpoint("turn-forget")
    assert cp is not None
    assert list(cp["files_by_path"].keys()) == ["src/keep.py"]


def test_windows_max_path_budget_holds_across_standard_workspace_and_chained_rewinds(short_tmp_path: Path) -> None:
    workspace_name = f"workspace-{'a' * 64}"
    turn_id = f"turn_{'b' * 32}"
    workspace_root = short_tmp_path / workspace_name
    workspace_root.mkdir(parents=True, exist_ok=True)
    store = FileCheckpointStore(workspace_root)

    rel_path = "services/billing/adapters/invoices/nested/deeply/structured/handler_impl.py"
    target = workspace_root / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("state = 'v1'\n", encoding="utf-8")

    entry = store.snapshot_before_write(turn_id, rel_path)
    assert entry is not None
    backup_rel = entry["backup_rel_path"]
    assert len(backup_rel) == 30

    # Simulate a typical deep Windows workspace base path without LongPathsEnabled.
    win_prefix = f"C:\\Users\\developer_account\\AppData\\Local\\Orin\\data\\users\\local-user\\workspaces\\{workspace_name}"
    turn_backup_win_path = f"{win_prefix}\\.orin\\checkpoints\\{turn_id}\\{backup_rel.replace('/', '\\')}"
    turn_manifest_tmp_win_path = f"{win_prefix}\\.orin\\checkpoints\\{turn_id}\\manifest.json.tmp"
    assert len(turn_backup_win_path) < 260
    assert len(turn_manifest_tmp_win_path) < 260

    target.write_text("state = 'v2'\n", encoding="utf-8")
    r1 = store.rewind_turn(turn_id)
    undo_1 = r1["undo_checkpoint_id"]
    assert isinstance(undo_1, str) and undo_1.startswith("undo_")
    assert len(undo_1) == 31
    assert target.read_text(encoding="utf-8") == "state = 'v1'\n"

    # Rewind the undo checkpoint, and rewind THAT undo checkpoint as well (chained rewinds).
    r2 = store.rewind_turn(undo_1)
    undo_2 = r2["undo_checkpoint_id"]
    assert isinstance(undo_2, str) and undo_2.startswith("undo_")
    assert len(undo_2) == 31
    assert undo_2 != undo_1
    assert target.read_text(encoding="utf-8") == "state = 'v2'\n"

    r3 = store.rewind_turn(undo_2)
    undo_3 = r3["undo_checkpoint_id"]
    assert isinstance(undo_3, str) and undo_3.startswith("undo_")
    assert len(undo_3) == 31
    assert undo_3 != undo_2
    assert target.read_text(encoding="utf-8") == "state = 'v1'\n"

    for uid in (undo_1, undo_2, undo_3):
        undo_backup_win_path = f"{win_prefix}\\.orin\\checkpoints\\{uid}\\{backup_rel.replace('/', '\\')}"
        undo_manifest_tmp_win_path = f"{win_prefix}\\.orin\\checkpoints\\{uid}\\manifest.json.tmp"
        assert len(undo_backup_win_path) < 260
        assert len(undo_manifest_tmp_win_path) < 260


@pytest.mark.parametrize(
    "malicious_backup_rel",
    [
        "../../outside.txt",
        "__ABS_OUTSIDE__",
        "/etc/passwd",
        "manifest.json",
        ".",
        "files",
        "files/nested_dir",
    ],
)
def test_malicious_backup_rel_path_is_safely_rejected_across_rewind_forget_and_change_measure(
    tmp_path: Path,
    malicious_backup_rel: str,
) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("SECRET_OUTSIDE_CONTENT\n", encoding="utf-8")
    # Also place an outside file two levels up from turn_dir (inside .orin/) for ../../outside.txt.
    orin_outside = workspace / ".orin" / "outside.txt"
    orin_outside.parent.mkdir(parents=True, exist_ok=True)
    orin_outside.write_text("SECRET_ORIN_OUTSIDE\n", encoding="utf-8")

    store = FileCheckpointStore(workspace)
    turn_id = "turn-malicious"
    rel_target = "src/target.py"
    rel_keep = "src/keep.py"
    target = workspace / rel_target
    keep = workspace / rel_keep
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("current_safe_content = True\n", encoding="utf-8")
    keep.write_text("keep_v1 = 1\n", encoding="utf-8")

    keep_entry = store.snapshot_before_write(turn_id, rel_keep)
    assert keep_entry is not None
    keep_backup = store.turn_dir(turn_id) / keep_entry["backup_rel_path"]
    nested_dir = store.turn_dir(turn_id) / "files" / "nested_dir"
    nested_dir.mkdir(parents=True, exist_ok=True)

    resolved_malicious = str(outside_file) if malicious_backup_rel == "__ABS_OUTSIDE__" else malicious_backup_rel

    manifest_path = store.manifest_path(turn_id)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][rel_target] = {
        "path": rel_target,
        "existed": True,
        "sha256": sha256(b"dummy").hexdigest(),
        "size_bytes": 5,
        "backup_rel_path": resolved_malicious,
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    # 1. measure_turn_changes must reject the malicious path and never read outside/manifest files.
    toolset = _FakeToolset([rel_target], turn_id=turn_id)
    summary = measure_turn_changes(toolset, store, workspace, turn_id=turn_id)
    assert summary.lines_known is False
    assert summary.lines == 0

    # 2. rewind_turn must skip the malicious entry and never overwrite target with outside/manifest data.
    rewind_result = store.rewind_turn(turn_id)
    assert rel_target not in rewind_result["restored_files"]
    assert target.read_text(encoding="utf-8") == "current_safe_content = True\n"
    assert outside_file.read_text(encoding="utf-8") == "SECRET_OUTSIDE_CONTENT\n"
    assert orin_outside.read_text(encoding="utf-8") == "SECRET_ORIN_OUTSIDE\n"

    # 3. forget_snapshot must remove the manifest entry without deleting outside files, manifest.json, or dirs.
    store.forget_snapshot(turn_id, rel_target)
    assert manifest_path.is_file()
    assert outside_file.is_file()
    assert orin_outside.is_file()
    assert nested_dir.is_dir()
    assert keep_backup.is_file()
    cp = store.get_checkpoint(turn_id)
    assert cp is not None
    assert list(cp["files_by_path"].keys()) == [rel_keep]


def test_forget_snapshot_saves_manifest_before_unlink_and_handles_legacy_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FileCheckpointStore(tmp_path)
    turn_id = "turn-order-and-legacy"
    f_keep = tmp_path / "keep.py"
    f_drop = tmp_path / "drop.py"
    f_legacy = tmp_path / "legacy" / "old.py"
    f_legacy.parent.mkdir(parents=True, exist_ok=True)
    f_keep.write_text("keep\n", encoding="utf-8")
    f_drop.write_text("drop\n", encoding="utf-8")
    f_legacy.write_text("legacy\n", encoding="utf-8")

    e_keep = store.snapshot_before_write(turn_id, "keep.py")
    e_drop = store.snapshot_before_write(turn_id, "drop.py")
    assert e_keep is not None and e_drop is not None
    drop_backup = store.turn_dir(turn_id) / e_drop["backup_rel_path"]
    assert drop_backup.is_file()

    # If _save_manifest fails, the backup file must NOT have been deleted prematurely.
    def _fail_save(_tid: str, _manifest: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_save_manifest", _fail_save)
    with pytest.raises(OSError, match="disk full"):
        store.forget_snapshot(turn_id, "drop.py")
    assert drop_backup.is_file()

    # Restore normal save and verify legacy fallback (existed=True without backup_rel_path).
    monkeypatch.undo()
    legacy_backup = store.turn_dir(turn_id) / "files" / "legacy" / "old.py"
    legacy_backup.parent.mkdir(parents=True, exist_ok=True)
    legacy_backup.write_text("legacy\n", encoding="utf-8")
    manifest_path = store.manifest_path(turn_id)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["legacy/old.py"] = {
        "path": "legacy/old.py",
        "existed": True,
        "sha256": sha256(b"legacy\n").hexdigest(),
        "size_bytes": len(b"legacy\n"),
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    store.forget_snapshot(turn_id, "legacy/old.py")
    assert not legacy_backup.exists()
    cp = store.get_checkpoint(turn_id)
    assert cp is not None
    assert "legacy/old.py" not in cp["files_by_path"]
    assert "keep.py" in cp["files_by_path"]


def test_change_measure_normalizes_windows_backslashes_in_backup_rel_path(tmp_path: Path) -> None:
    store = FileCheckpointStore(tmp_path)
    turn_id = "turn-backslashes"
    rel_path = "src/win.py"
    target = tmp_path / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("line1 = 1\n", encoding="utf-8")

    entry = store.snapshot_before_write(turn_id, rel_path)
    assert entry is not None
    manifest_path = store.manifest_path(turn_id)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"][rel_path]["backup_rel_path"] = entry["backup_rel_path"].replace("/", "\\")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    target.write_text("line1 = 2\nline2 = 3\n", encoding="utf-8")
    toolset = _FakeToolset([rel_path], turn_id=turn_id)
    summary = measure_turn_changes(toolset, store, tmp_path, turn_id=turn_id)
    assert summary.lines_known is True
    assert summary.lines == 3
