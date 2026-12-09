"""``@file`` autocomplete: indexed listing, ignore rules, containment and cache behaviour."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from agentos.code_mode import workspace_files
from agentos.code_mode.mentions import list_workspace_files
from agentos.code_mode.workspace_files import clear_workspace_file_index


@pytest.fixture(autouse=True)
def _fresh_index():
    clear_workspace_file_index()
    yield
    clear_workspace_file_index()


def _write(root: Path, rel: str, text: str = "x") -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _populate(root: Path) -> None:
    for rel in (
        "README.md",
        "src/app/main.py",
        "src/app/chat.py",
        "src/app/chat_helpers.py",
        "docs/chat-guide.md",
        "node_modules/pkg/chat.js",
        ".venv/lib/chat.py",
        "build/out/chat.o",
        "ignored_dir/chat.txt",
        "secret.log",
    ):
        _write(root, rel)
    (root / ".gitignore").write_text("ignored_dir/\n*.log\n", encoding="utf-8")


def _init_git(root: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q")
    git("config", "user.email", "t@orin.local")
    git("config", "user.name", "T")
    git("add", "-A")
    git("commit", "-q", "-m", "init")


needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _assert_visible_set(results: list[str]) -> None:
    assert "src/app/chat.py" in results
    assert "docs/chat-guide.md" in results
    assert not any(item.startswith(("node_modules/", ".venv/", "build/", "ignored_dir/")) for item in results)
    assert "secret.log" not in results


def test_walk_fallback_hides_dependency_dirs_and_gitignored_paths(tmp_path: Path) -> None:
    _populate(tmp_path)
    results = list_workspace_files(tmp_path, "chat", limit=50)
    _assert_visible_set(results)
    assert workspace_files._CACHE[str(tmp_path.resolve())].source == "walk"


@needs_git
def test_git_listing_matches_walk_rules_and_includes_untracked(tmp_path: Path) -> None:
    _populate(tmp_path)
    _init_git(tmp_path)
    _write(tmp_path, "src/app/new_untracked_chat.py")
    results = list_workspace_files(tmp_path, "chat", limit=50)
    _assert_visible_set(results)
    assert "src/app/new_untracked_chat.py" in results
    assert workspace_files._CACHE[str(tmp_path.resolve())].source == "git"


@needs_git
def test_tracked_file_deleted_from_disk_is_not_suggested(tmp_path: Path) -> None:
    _populate(tmp_path)
    _init_git(tmp_path)
    (tmp_path / "src" / "app" / "chat.py").unlink()
    results = list_workspace_files(tmp_path, "chat", limit=50)
    assert "src/app/chat.py" not in results
    assert "src/app/chat_helpers.py" in results


def test_ranking_prefers_exact_basename_then_prefix_then_shorter_path(tmp_path: Path) -> None:
    for rel in ("a/long/dir/chat.py", "chat.py", "x/chat_helpers.py", "docs/notes-about-chat.md"):
        _write(tmp_path, rel)
    assert list_workspace_files(tmp_path, "chat", limit=10) == [
        "chat.py",
        "x/chat_helpers.py",
        "a/long/dir/chat.py",
        "docs/notes-about-chat.md",
    ]
    assert list_workspace_files(tmp_path, "CHAT.PY", limit=10)[0] == "chat.py"
    assert list_workspace_files(tmp_path, "a\\long", limit=10) == ["a/long/dir/chat.py"]


def test_empty_query_keeps_directory_files_before_subdirectories_and_honours_limit(tmp_path: Path) -> None:
    for rel in ("z.txt", "a.txt", "sub/b.txt", "sub2/c.txt"):
        _write(tmp_path, rel)
    assert list_workspace_files(tmp_path, "", limit=10) == ["a.txt", "z.txt", "sub/b.txt", "sub2/c.txt"]
    assert list_workspace_files(tmp_path, "", limit=2) == ["a.txt", "z.txt"]
    assert len(list_workspace_files(tmp_path, "", limit=10_000)) == 4  # the route bounds it to 100


def test_symlink_pointing_outside_the_workspace_is_never_returned(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    root = tmp_path / "root"
    _write(outside, "secret-chat.txt", "top secret")
    _write(root, "inside-chat.txt")
    try:
        os.symlink(outside / "secret-chat.txt", root / "link-chat.txt")
        os.symlink(outside, root / "linkdir", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this host")
    results = list_workspace_files(root, "chat", limit=50)
    assert results == ["inside-chat.txt"]


def test_second_query_is_served_from_the_index_without_touching_the_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _populate(tmp_path)
    assert "src/app/chat.py" in list_workspace_files(tmp_path, "chat", limit=50)

    def boom(*_args, **_kwargs):
        raise AssertionError("the tree was walked again for a cached root")

    monkeypatch.setattr(workspace_files, "_build", boom)
    assert "src/app/main.py" in list_workspace_files(tmp_path, "main", limit=50)
    assert "docs/chat-guide.md" in list_workspace_files(tmp_path, "guide", limit=50)


def test_index_refreshes_after_ttl_so_new_files_appear(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, "first_chat.py")
    assert list_workspace_files(tmp_path, "chat") == ["first_chat.py"]
    _write(tmp_path, "second_chat.py")
    assert list_workspace_files(tmp_path, "chat") == ["first_chat.py"]  # still inside the TTL
    monkeypatch.setattr(workspace_files, "INDEX_TTL_SECONDS", 0.0)
    assert list_workspace_files(tmp_path, "chat") == ["first_chat.py", "second_chat.py"]


def test_index_size_is_bounded_and_missing_root_is_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for number in range(30):
        _write(tmp_path, f"f{number:02d}.txt")
    monkeypatch.setattr(workspace_files, "MAX_WORKSPACE_FILE_INDEX", 10)
    assert len(list_workspace_files(tmp_path, "", limit=100)) == 10
    assert list_workspace_files(tmp_path / "nope", "x") == []


def test_cache_keeps_a_bounded_number_of_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace_files, "MAX_CACHED_ROOTS", 3)
    for number in range(6):
        root = tmp_path / f"w{number}"
        _write(root, "chat.py")
        list_workspace_files(root, "chat")
    assert len(workspace_files._CACHE) == 3


def test_link_resolving_outside_the_root_is_dropped_even_without_symlink_privileges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same guarantee as the real-symlink test, for hosts that cannot create symlinks (Windows without developer mode)."""
    _write(tmp_path, "inside-chat.txt")
    _write(tmp_path, "link-chat.txt")
    real_resolve_contained = workspace_files.resolve_contained
    monkeypatch.setattr(
        workspace_files,
        "resolve_contained",
        lambda item, root: None if item.name == "link-chat.txt" else real_resolve_contained(item, root),
    )
    assert list_workspace_files(tmp_path, "chat", limit=50) == ["inside-chat.txt"]


def _junction(link: Path, target: Path) -> None:
    if os.name != "nt":
        pytest.skip("junctions are a Windows feature")
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True, check=False
    )
    if result.returncode != 0 or not link.exists():
        pytest.skip(f"could not create a junction: {result.stderr.strip()}")


def _outside_and_root(tmp_path: Path) -> tuple[Path, Path]:
    outside = tmp_path / "outside"
    _write(outside, "secret-chat.txt", "S")
    _write(outside, "sub/deep-chat.txt", "D")
    root = tmp_path / "root"
    _write(root, "a-chat.txt")
    return outside, root


@needs_git
def test_junction_to_outside_is_never_listed_from_git(tmp_path: Path) -> None:
    """``git ls-files -o`` on Windows walks through a junction; its files must still be dropped."""
    outside, root = _outside_and_root(tmp_path)
    _init_git(root)
    _junction(root / "jn", outside)
    _write(root, "new-chat.txt")
    assert list_workspace_files(root, "", limit=100) == ["a-chat.txt", "new-chat.txt"]
    assert list_workspace_files(root, "chat", limit=100) == ["a-chat.txt", "new-chat.txt"]
    assert workspace_files._CACHE[str(root.resolve())].source == "git"


def test_junction_to_outside_is_never_listed_from_walk(tmp_path: Path) -> None:
    outside, root = _outside_and_root(tmp_path)
    _junction(root / "jn", outside)
    assert list_workspace_files(root, "chat", limit=100) == ["a-chat.txt"]


def test_candidate_behind_a_linked_intermediate_directory_is_dropped(tmp_path: Path) -> None:
    """A stale index entry ``jn/sub/deep-chat.txt`` (the last component is not a link) is still resolved."""
    outside, root = _outside_and_root(tmp_path)
    _junction(root / "jn", outside)
    index = workspace_files._Index(
        built_at=0.0,
        paths=("a-chat.txt", "jn/secret-chat.txt", "jn/sub/deep-chat.txt"),
        lowered=("a-chat.txt", "jn/secret-chat.txt", "jn/sub/deep-chat.txt"),
        ignore=workspace_files.PathIgnorePolicy.for_root(root.resolve()),
        source="git",
    )
    resolved_root = root.resolve()
    assert [rel for rel in index.paths if workspace_files._visible(resolved_root, index, rel)] == ["a-chat.txt"]


def test_symlinked_intermediate_directory_is_dropped(tmp_path: Path) -> None:
    outside, root = _outside_and_root(tmp_path)
    try:
        os.symlink(outside, root / "sl", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available on this host")
    index = workspace_files._Index(
        built_at=0.0,
        paths=("a-chat.txt", "sl/sub/deep-chat.txt"),
        lowered=("a-chat.txt", "sl/sub/deep-chat.txt"),
        ignore=workspace_files.PathIgnorePolicy.for_root(root.resolve()),
        source="git",
    )
    resolved_root = root.resolve()
    assert [rel for rel in index.paths if workspace_files._visible(resolved_root, index, rel)] == ["a-chat.txt"]


@needs_git
def test_workspace_inside_a_folder_ignored_by_a_parent_repo_uses_the_walk(tmp_path: Path) -> None:
    parent = tmp_path / "parent"
    _write(parent, "tracked.txt")
    (parent / ".gitignore").write_text("data/\n", encoding="utf-8")
    _init_git(parent)
    workspace = parent / "data" / "ws"
    _write(workspace, "hello.py")
    _write(workspace, "pkg/hello_more.py")
    assert list_workspace_files(workspace, "hello", limit=50) == ["hello.py", "pkg/hello_more.py"]
    assert workspace_files._CACHE[str(workspace.resolve())].source == "walk"


@needs_git
def test_plain_subdirectory_of_a_repo_uses_the_walk_and_the_repo_root_uses_git(tmp_path: Path) -> None:
    _populate(tmp_path)
    _init_git(tmp_path)
    sub = tmp_path / "src"
    assert list_workspace_files(sub, "chat", limit=50) == ["app/chat.py", "app/chat_helpers.py"]
    assert workspace_files._CACHE[str(sub.resolve())].source == "walk"
    list_workspace_files(tmp_path, "chat", limit=50)
    assert workspace_files._CACHE[str(tmp_path.resolve())].source == "git"
