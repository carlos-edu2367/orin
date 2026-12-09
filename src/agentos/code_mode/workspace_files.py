"""Fast ``@file`` autocomplete: a short-lived in-memory file index per workspace root.

The autocomplete route is called on (nearly) every keystroke. Walking the tree and resolving every
path on each call cost 1.3 to 2 s on a repository of a few thousand files, so the listing is built
once per root and reused for ``INDEX_TTL_SECONDS``:

* inside a git work tree the list comes from ``git ls-files`` (tracked files plus untracked files
  that ``.gitignore`` does not exclude), which already honours every nested ``.gitignore``;
* otherwise a pruned ``os.scandir`` walk is used (``DENIED_SEGMENTS`` and the root ``.gitignore``
  prune whole directories, so ``node_modules``/``.venv``/``dist`` are never entered).

The index only stores candidate paths. Everything that decides what is *shown* still runs per query on
the few ranked candidates, exactly as the old full walk did per file: ``PathIgnorePolicy``, existence,
and containment (a symlink resolving outside the workspace root is never returned).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from agentos.ignore import DENIED_SEGMENTS, PathIgnorePolicy
from agentos.pathsafety import resolve_contained

# Upper bound of paths kept per workspace (the old walk stopped at 2,000 in directory order, which
# silently hid everything past the first few directories of a larger repository).
MAX_WORKSPACE_FILE_INDEX = 20_000
INDEX_TTL_SECONDS = 5.0
MAX_CACHED_ROOTS = 16
_GIT_TIMEOUT_SECONDS = 10.0
_FILE_MODES = {b"100644", b"100755"}
_SYMLINK_MODE = b"120000"


@dataclass(frozen=True)
class _Index:
    built_at: float
    paths: tuple[str, ...]
    lowered: tuple[str, ...]
    ignore: PathIgnorePolicy
    source: str


_LOCK = threading.Lock()
_CACHE: OrderedDict[str, _Index] = OrderedDict()
_GIT: list[str | None] = []


def _git_executable() -> str | None:
    if not _GIT:
        _GIT.append(shutil.which("git"))
    return _GIT[0]


def _walk_order_key(path: str) -> tuple[tuple[int, str], ...]:
    """Sort like a top-down ``os.walk``: a directory's files first, then its sub-directories, each by name."""
    parts = path.split("/")
    last = len(parts) - 1
    return tuple((0 if index == last else 1, part) for index, part in enumerate(parts))


def _denied(path: str) -> bool:
    return any(segment in DENIED_SEGMENTS for segment in path.split("/"))


def _run_git_parallel(git: str, root: Path, *argument_sets: tuple[str, ...]) -> list[bytes] | None:
    """Run several read-only git commands at once (process start-up dominates on Windows)."""
    env = dict(os.environ)
    env["GIT_OPTIONAL_LOCKS"] = "0"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    processes: list[subprocess.Popen[bytes]] = []
    try:
        for arguments in argument_sets:
            processes.append(
                subprocess.Popen(  # noqa: S603 - fixed argv, no shell, cwd is the authorized workspace root
                    [git, "-c", "core.quotepath=false", *arguments],
                    cwd=str(root),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    env=env,
                    creationflags=creationflags,
                )
            )
        outputs: list[bytes] = []
        for process in processes:
            stdout, _ = process.communicate(timeout=_GIT_TIMEOUT_SECONDS)
            if process.returncode != 0:
                return None
            outputs.append(stdout)
        return outputs
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()


def _same_directory(first: Path, second: Path) -> bool:
    try:
        return os.path.normcase(str(first.resolve())) == os.path.normcase(str(second.resolve()))
    except OSError:
        return False


def _paths_from_git(root: Path) -> list[str] | None:
    """Listing from git, only when ``root`` is itself the top of a work tree.

    A workspace nested inside another repository (for example a folder the parent ``.gitignore``
    excludes, as ``data/`` in a dev checkout) would get an empty or partial ``ls-files``; those roots
    use the walk instead.
    """
    git = _git_executable()
    if git is None:
        return None
    outputs = _run_git_parallel(
        git,
        root,
        ("rev-parse", "--show-toplevel"),
        ("ls-files", "-s", "-z"),
        ("ls-files", "-o", "--exclude-standard", "-z"),
    )
    if outputs is None:
        return None
    toplevel_raw, tracked, untracked = outputs
    toplevel = toplevel_raw.decode("utf-8", "replace").strip()
    if not toplevel or not _same_directory(Path(toplevel), root):
        return None
    paths: list[str] = []
    for record in tracked.split(b"\0"):
        # ``<mode> <object> <stage>\t<path>``: skip gitlinks (submodules), keep files and symlinks
        # (symlink targets are checked for containment when a result is returned).
        meta, separator, raw_path = record.partition(b"\t")
        if not separator:
            continue
        mode = meta.split(b" ", 1)[0]
        if mode not in _FILE_MODES and mode != _SYMLINK_MODE:
            continue
        paths.append(raw_path.decode("utf-8", "replace"))
    paths.extend(item.decode("utf-8", "replace") for item in untracked.split(b"\0") if item)
    return paths


def _paths_from_walk(root: Path, ignore: PathIgnorePolicy) -> list[str]:
    paths: list[str] = []
    pending: list[tuple[str, str]] = [(str(root), "")]
    while pending and len(paths) < MAX_WORKSPACE_FILE_INDEX:
        directory, prefix = pending.pop()
        try:
            with os.scandir(directory) as entries:
                listing = list(entries)
        except OSError:
            continue
        for entry in listing:
            rel = f"{prefix}{entry.name}"
            try:
                if entry.is_symlink() or (hasattr(entry, "is_junction") and entry.is_junction()):
                    # Never descend through links; a linked *file* is a candidate checked at query time.
                    if entry.is_file():
                        paths.append(rel)
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name in DENIED_SEGMENTS or ignore.ignores(rel, is_dir=True):
                        continue
                    pending.append((entry.path, f"{rel}/"))
                elif entry.is_file(follow_symlinks=False):
                    paths.append(rel)
            except OSError:
                continue
    return paths


def _build(root: Path) -> _Index:
    ignore = PathIgnorePolicy.for_root(root)
    source = "git"
    raw = _paths_from_git(root)
    if raw is None:
        source = "walk"
        raw = _paths_from_walk(root, ignore)
    unique = {path for path in raw if path and not _denied(path)}
    # Cap first with the cheap C-level string sort, then apply the walk-order key to at most the cap.
    capped = sorted(unique)[:MAX_WORKSPACE_FILE_INDEX]
    ordered = sorted(capped, key=_walk_order_key)
    return _Index(
        built_at=time.monotonic(),
        paths=tuple(ordered),
        lowered=tuple(path.lower() for path in ordered),
        ignore=ignore,
        source=source,
    )


def _index_for(root: Path) -> _Index:
    key = str(root)
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(key)
        if cached is not None and now - cached.built_at < INDEX_TTL_SECONDS:
            _CACHE.move_to_end(key)
            return cached
    built = _build(root)
    with _LOCK:
        _CACHE[key] = built
        _CACHE.move_to_end(key)
        while len(_CACHE) > MAX_CACHED_ROOTS:
            _CACHE.popitem(last=False)
    return built


def clear_workspace_file_index() -> None:
    """Drop every cached index (tests, and callers that just changed the tree on purpose)."""
    with _LOCK:
        _CACHE.clear()


def _rank_key(needle: str):
    def key(item: tuple[str, str]) -> tuple[int, int, str]:
        path, lower_path = item
        basename = lower_path.rsplit("/", 1)[-1]
        if basename == needle or lower_path == needle:
            return (0, len(path), lower_path)
        if basename.startswith(needle):
            return (1, len(path), lower_path)
        if lower_path.startswith(needle):
            return (2, len(path), lower_path)
        return (3, len(path), lower_path)

    return key


def _visible(root: Path, index: _Index, rel: str) -> bool:
    """The per-path checks the old walk did for every file, now only for the ranked candidates.

    Every candidate is resolved and must stay inside ``root``: ``Path.is_symlink()`` is ``False`` for
    a Windows junction and for a link in an intermediate directory, and ``git ls-files -o`` on Windows
    walks through junctions, so a symlink-only check would leak names from outside the workspace.
    """
    if rel.startswith(".git/") or rel.startswith(".orin/") or index.ignore.ignores(rel):
        return False
    try:
        resolved = resolve_contained(root / rel, root)
        return resolved is not None and resolved.is_file()
    except OSError:
        return False


def list_files(root: Path, query: str = "", *, limit: int = 20) -> list[str]:
    """Workspace-relative file paths filtered and ranked by ``query`` for ``@file`` autocomplete."""
    if not root.is_dir():
        return []
    try:
        root = root.resolve()
    except OSError:
        return []
    bounded_limit = max(1, min(int(limit), 100))
    needle = (query or "").strip().replace("\\", "/").lstrip("/").lower()
    index = _index_for(root)

    if needle:
        matched = [
            (path, lower) for path, lower in zip(index.paths, index.lowered, strict=True) if needle in lower
        ]
        matched.sort(key=_rank_key(needle))
        ordered = (path for path, _lower in matched)
    else:
        ordered = iter(index.paths)

    results: list[str] = []
    for rel in ordered:
        if _visible(root, index, rel):
            results.append(rel)
            if len(results) >= bounded_limit:
                break
    return results


__all__ = [
    "INDEX_TTL_SECONDS",
    "MAX_WORKSPACE_FILE_INDEX",
    "clear_workspace_file_index",
    "list_files",
]
