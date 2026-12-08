"""Unit tests for anti-TOCTOU confined regular file opening across POSIX and Windows (P1-1)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

from agentos.api import file_download
from agentos.api.file_download import (
    ConfinedFileTooLargeError,
    open_regular_file_confined,
    resolve_safe_download,
)


def _create_dir_link_or_junction(link_path: Path, target_dir: Path) -> bool:
    """Create a directory symlink (POSIX) or NTFS directory junction (Windows, works without admin)."""
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0
    try:
        os.symlink(target_dir, link_path, target_is_directory=True)
        return True
    except OSError:
        return False


def test_open_regular_file_confined_reads_legitimate_file(tmp_path: Path) -> None:
    anchor = tmp_path / "data_anchor"
    target = anchor / "users" / "u1" / "workspaces" / "ws1" / ".orin" / "uploads" / "report.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"# Pulse Report\nHello world")

    fobj, size = open_regular_file_confined(
        anchor,
        "users/u1/workspaces/ws1/.orin/uploads/report.md",
        max_bytes=1024,
    )
    with fobj:
        assert size == len(b"# Pulse Report\nHello world")
        assert fobj.read() == b"# Pulse Report\nHello world"


@pytest.mark.parametrize(
    "bad_subpath",
    [
        "",
        "../outside.txt",
        "users/../../outside.txt",
        "/etc/passwd",
        "users/./u1/file.txt",
        "users\\u1\\file.txt",
        "C:/Windows/win.ini",
        "users/u1/file.txt\x00.png",
        "users//u1/file.txt",
        "users/u1/",
    ],
)
def test_open_regular_file_confined_blocks_traversal_and_bad_segments(
    tmp_path: Path, bad_subpath: str
) -> None:
    anchor = tmp_path / "anchor"
    anchor.mkdir()
    with pytest.raises(PermissionError):
        open_regular_file_confined(anchor, bad_subpath)


def test_open_regular_file_confined_enforces_max_bytes(tmp_path: Path) -> None:
    anchor = tmp_path / "anchor"
    target = anchor / "uploads" / "big.bin"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"A" * 2048)

    with pytest.raises(ConfinedFileTooLargeError):
        open_regular_file_confined(anchor, "uploads/big.bin", max_bytes=1024)


def test_open_regular_file_confined_missing_file_raises_not_found(tmp_path: Path) -> None:
    anchor = tmp_path / "anchor"
    (anchor / "uploads").mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        open_regular_file_confined(anchor, "uploads/does-not-exist.txt")


def test_open_regular_file_confined_blocks_root_dir_symlink_or_junction(tmp_path: Path) -> None:
    """Replacing the uploads/workspaces root_dir itself with a symlink/junction pointing outside anchor MUST fail."""
    anchor = tmp_path / "data_anchor"
    anchor.mkdir()
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"TOP_SECRET")

    root_dir_link = anchor / "user_uploads_root"
    if not _create_dir_link_or_junction(root_dir_link, outside):
        pytest.skip("OS does not permit creating symlink/junction in this environment")

    with pytest.raises(PermissionError):
        open_regular_file_confined(anchor, "user_uploads_root/secret.txt")


def test_open_regular_file_confined_blocks_managed_ancestor_symlink_or_junction(tmp_path: Path) -> None:
    """Replacing a managed ancestor inside base_anchor_dir with a symlink/junction pointing outside MUST fail."""
    anchor = tmp_path / "data_anchor"
    (anchor / "users").mkdir(parents=True)
    outside = tmp_path / "outside_tree"
    (outside / "workspaces" / "ws1" / ".orin" / "uploads").mkdir(parents=True)
    (outside / "workspaces" / "ws1" / ".orin" / "uploads" / "pwn.txt").write_bytes(b"ESCAPED")

    ancestor_link = anchor / "users" / "u1"
    if not _create_dir_link_or_junction(ancestor_link, outside):
        pytest.skip("OS does not permit creating symlink/junction in this environment")

    with pytest.raises(PermissionError):
        open_regular_file_confined(anchor, "users/u1/workspaces/ws1/.orin/uploads/pwn.txt")


def test_open_regular_file_confined_blocks_intermediate_subdir_symlink_or_junction(tmp_path: Path) -> None:
    anchor = tmp_path / "data_anchor"
    ws_dir = anchor / "users" / "u1" / "ws1" / ".orin"
    ws_dir.mkdir(parents=True)
    outside = tmp_path / "outside_uploads"
    outside.mkdir()
    (outside / "leak.txt").write_bytes(b"LEAK")

    uploads_link = ws_dir / "uploads"
    if not _create_dir_link_or_junction(uploads_link, outside):
        pytest.skip("OS does not permit creating symlink/junction in this environment")

    with pytest.raises(PermissionError):
        open_regular_file_confined(anchor, "users/u1/ws1/.orin/uploads/leak.txt")


def test_open_regular_file_confined_blocks_leaf_symlink_if_supported(tmp_path: Path) -> None:
    anchor = tmp_path / "data_anchor"
    uploads = anchor / "uploads"
    uploads.mkdir(parents=True)
    outside_file = tmp_path / "outside.txt"
    outside_file.write_bytes(b"OUTSIDE_LEAF")
    leaf_link = uploads / "link.txt"
    try:
        os.symlink(outside_file, leaf_link)
    except OSError:
        pytest.skip("Unprivileged file symlink creation disabled on this host")

    with pytest.raises(PermissionError):
        open_regular_file_confined(anchor, "uploads/link.txt")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows NtCreateFile per-segment reparse check test")
def test_windows_nt_create_file_blocks_reparse_point_attribute_on_intermediate_and_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit P1-1 Windows test: verifies NtCreateFile relative handle walk rejects FILE_ATTRIBUTE_REPARSE_POINT
    both on an intermediate segment and on the leaf file."""
    anchor = tmp_path / "win_anchor"
    target = anchor / "users" / "u1" / "uploads" / "doc.txt"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"hello windows")

    real_get_attrs = file_download._win_get_file_attributes
    real_nt_open = file_download._win_nt_open_relative

    # 1) Simulate reparse point appearing on intermediate segment 'u1'
    opened_segments: list[tuple[str, bool]] = []

    def _spy_open_mid(parent_handle: int, segment: str, *, is_directory: bool) -> int:
        opened_segments.append((segment, is_directory))
        return real_nt_open(parent_handle, segment, is_directory=is_directory)

    call_idx = {"n": 0}

    def _attrs_mid_reparse(handle: int) -> int:
        call_idx["n"] += 1
        attrs = real_get_attrs(handle)
        if call_idx["n"] == 2:  # 'u1' segment
            return attrs | file_download._FILE_ATTRIBUTE_REPARSE_POINT
        return attrs

    monkeypatch.setattr(file_download, "_win_nt_open_relative", _spy_open_mid)
    monkeypatch.setattr(file_download, "_win_get_file_attributes", _attrs_mid_reparse)
    with pytest.raises(PermissionError, match="Reparse point"):
        open_regular_file_confined(anchor, "users/u1/uploads/doc.txt")
    # Stopped immediately at 'u1' without ever opening 'uploads' or 'doc.txt'!
    assert opened_segments == [("users", True), ("u1", True)]

    # 2) Simulate reparse point appearing on leaf 'doc.txt'
    opened_segments.clear()
    call_idx["n"] = 0

    def _attrs_leaf_reparse(handle: int) -> int:
        call_idx["n"] += 1
        attrs = real_get_attrs(handle)
        if call_idx["n"] == 4:  # 'doc.txt' leaf
            return attrs | file_download._FILE_ATTRIBUTE_REPARSE_POINT
        return attrs

    monkeypatch.setattr(file_download, "_win_get_file_attributes", _attrs_leaf_reparse)
    with pytest.raises(PermissionError, match="Reparse point"):
        open_regular_file_confined(anchor, "users/u1/uploads/doc.txt")
    assert opened_segments == [
        ("users", True),
        ("u1", True),
        ("uploads", True),
        ("doc.txt", False),
    ]


def test_resolve_safe_download_forces_attachment_for_active_types() -> None:
    for fname, mime in (
        ("evil.svg", "image/svg+xml"),
        ("page.html", "text/html"),
        ("app.js", "application/javascript"),
        ("data.xml", "application/xml"),
    ):
        eff_mime, eff_disp, headers = resolve_safe_download(fname, mime, disposition="inline")
        assert eff_mime == "application/octet-stream"
        assert eff_disp == "attachment"
        assert headers["Content-Disposition"].startswith("attachment;")
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "private, no-store"
