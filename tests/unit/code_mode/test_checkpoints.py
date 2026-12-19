"""Unit tests for FileCheckpointStore short hashed backup paths and legacy compatibility."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path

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

    expected_backup_rel = f"files/{sha256(rel_path.encode('utf-8')).hexdigest()[:32]}.bak"
    assert entry["backup_rel_path"] == expected_backup_rel
    assert len(entry["backup_rel_path"]) == 42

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
