"""Per-conversation workspace sandbox for agent-facing tools.

Every filesystem and terminal tool the model can reach is confined to one
directory below ``root``. Paths are resolved and then re-checked against the
sandbox after symlink resolution, so a crafted path can neither escape upward
nor follow a link outside the conversation's own directory.
"""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import os
import re
import shutil
import subprocess

from agentos.ignore import PathIgnorePolicy
from agentos.pathsafety import absolute_inside, is_drive_path, resolve_contained


MAX_READ_BYTES = 200_000
MAX_WRITE_BYTES = 1_000_000
MAX_SNAPSHOT_FILES = 1_000
MAX_SEARCH_RESULTS = 200
MAX_SEARCH_FILE_BYTES = 2_000_000
MAX_SEARCH_LINE_CHARS = 400
MAX_READ_LINES = 800
MAX_LIST_DEPTH = 5
MAX_LIST_ENTRIES = 500
GIT_STATUS_TIMEOUT_SECONDS = 10
MAX_GIT_STATUS_EXCLUDES = 100
UPLOAD_DIRECTORY = ".orin/uploads"
LEGACY_UPLOAD_DIRECTORY = "uploads"


def is_upload_path(key: str) -> bool:
    """Return True if the key represents a current or legacy upload path."""
    norm = key.replace("\\", "/").lstrip("/")
    return norm.startswith(f"{UPLOAD_DIRECTORY}/") or norm.startswith(f"{LEGACY_UPLOAD_DIRECTORY}/")

_IGNORED_CHANGE_PREFIXES = (
    ".orin/",
    ".git/",
    "uploads/",
    "node_modules/",
    ".venv/",
    "__pycache__/",
)

_IGNORED_CHANGE_SEGMENTS = frozenset({".orin", ".git", "node_modules", ".venv", "__pycache__"})

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")
_PROJECT_WORKSPACE_ID = re.compile(r"^workspace:[A-Za-z0-9._-]+$")


class WorkspaceError(ValueError):
    """A path was rejected before any filesystem call was attempted."""


def _directory_name(workspace_id: str) -> str:
    if _SAFE_SEGMENT.fullmatch(workspace_id):
        return workspace_id
    if _PROJECT_WORKSPACE_ID.fullmatch(workspace_id):
        return f"workspace-{sha256(workspace_id.encode('utf-8')).hexdigest()}"
    raise WorkspaceError("conversation_id is not a safe directory name")


def _canonical_absolute(path: Path) -> str:
    """Stable key for a path outside the root: forward slashes and, on Windows, an upper-case drive letter."""
    text = Path(path).as_posix()
    if os.name == "nt" and len(text) >= 2 and text[1] == ":":
        text = text[0].upper() + text[1:]
    return text


class ConversationWorkspace:
    # Additional working directories (W4): resolved folders outside ``root`` the tools may also use, set by
    # the turn from settings and ``/add-dir``; every entry was checked by ``agentic.directories``.
    additional_roots: tuple[Path, ...] = ()
    unrestricted: bool = False

    def __init__(self, root: Path | str, conversation_id: str | None = None, *, unrestricted: bool = False) -> None:
        if conversation_id is None:
            self.root = Path(root).resolve()
        else:
            self.root = Path(root).resolve() / _directory_name(conversation_id)
        self.unrestricted = bool(unrestricted)
        self.root.mkdir(parents=True, exist_ok=True)

    @classmethod
    def at_root(cls, root: Path | str, *, unrestricted: bool = False) -> "ConversationWorkspace":
        """Use ``root`` as the working root itself.

        A folder the person chose is already the root: appending a workspace id
        below it would put the agent's work in a subdirectory of their project
        instead of in it. Nothing is created here — the folder exists because it
        was inspected before being accepted.
        """
        workspace = cls.__new__(cls)
        workspace.root = Path(root).resolve()
        workspace.unrestricted = bool(unrestricted)
        return workspace

    def resolve(self, path: str) -> Path:
        if not isinstance(path, str) or not path.strip():
            raise WorkspaceError("path must be a non-blank string")
        if self.unrestricted:
            raw = path.strip()
            if len(raw) > 1024:
                raise WorkspaceError("path must be a bounded workspace-relative value")
            inside = absolute_inside(raw, self.root)
            if inside == "":
                return self.root
            expanded = Path(raw).expanduser() if raw.startswith("~") else Path(raw)
            if is_drive_path(raw) or expanded.is_absolute() or (os.name != "nt" and raw.startswith("/")):
                target = expanded
            else:
                cleaned = raw.replace("\\", "/")
                if cleaned.startswith("/") and not is_drive_path(raw):
                    cleaned = cleaned.lstrip("/")
                if not cleaned or cleaned == ".":
                    return self.root
                target = self.root / cleaned
            try:
                return target.resolve()
            except OSError as error:
                raise WorkspaceError(f"path could not be resolved: {error}") from error
        inside = absolute_inside(path, self.root)
        if inside == "":
            return self.root
        if inside is not None:
            candidate = inside
        elif (extra := self._resolve_additional(path)) is not None:
            return extra
        elif is_drive_path(path):
            raise WorkspaceError("path must stay inside the workspace")
        else:
            candidate = path.strip().replace("\\", "/").lstrip("/")
        if not candidate or len(candidate) > 512:
            raise WorkspaceError("path must be a bounded workspace-relative value")
        segments = [segment for segment in candidate.split("/") if segment not in ("", ".")]
        if any(segment == ".." for segment in segments):
            raise WorkspaceError("path must not traverse outside the workspace")
        if not segments:
            return self.root
        target = self.root.joinpath(*segments)
        # ``resolve`` follows symlinks; comparing the resolved value is what
        # actually rules out a link planted inside the workspace that points out.
        resolved = target.resolve() if target.exists() else target.parent.resolve() / target.name
        try:
            resolved.relative_to(self.root)
        except ValueError as error:
            raise WorkspaceError("path must stay inside the workspace") from error
        return resolved

    def _resolve_additional(self, path: str) -> Path | None:
        """An absolute path inside an additional directory, resolved and re-checked there; None when it names none."""
        for extra in self.additional_roots:
            inside = absolute_inside(path, extra)
            if inside is None:
                continue
            segments = [segment for segment in inside.split("/") if segment not in ("", ".")]
            if any(segment == ".." for segment in segments):
                raise WorkspaceError("path must not traverse outside the working directory")
            target = extra.joinpath(*segments)
            resolved = target.resolve() if target.exists() else target.parent.resolve() / target.name
            try:
                resolved.relative_to(extra)
            except ValueError as error:
                raise WorkspaceError("path must stay inside the working directory") from error
            return resolved
        return None

    def key(self, path: Path) -> str:
        """How tools name a resolved path: workspace-relative under the root, absolute under an additional directory."""
        candidate = Path(path)
        try:
            return candidate.relative_to(self.root).as_posix()
        except ValueError:
            pass
        for extra in self.additional_roots:
            try:
                candidate.relative_to(extra)
            except ValueError:
                continue
            return candidate.as_posix()
        if self.unrestricted:
            resolved_candidate = candidate.resolve()
            try:
                return resolved_candidate.relative_to(self.root.resolve()).as_posix()
            except ValueError:
                return resolved_candidate.as_posix()
        raise WorkspaceError("path is outside every working directory")

    def relative(self, path: Path) -> str:
        try:
            return self.key(path)
        except WorkspaceError:
            return path.name

    def read_text(self, path: str, *, max_bytes: int = MAX_READ_BYTES) -> tuple[str, bool]:
        target = self.resolve(path)
        if not target.is_file():
            raise WorkspaceError(f"'{path}' is not a file in this workspace")
        # Read at most one byte past the cap: a huge file is never loaded whole to learn that it is huge.
        with target.open("rb") as handle:
            data = handle.read(max_bytes + 1)
        truncated = len(data) > max_bytes
        return data[:max_bytes].decode("utf-8", "replace"), truncated

    def read_lines(
        self, path: str, *, offset: int = 1, limit: int = 400,
        max_lines: int = MAX_READ_LINES, max_bytes: int = MAX_READ_BYTES,
    ) -> tuple[list[str], int, int, bool]:
        """Return a bounded line window plus the total, so the model can page.

        ``read_text`` stays as the whole-file accessor used by ``edit_file``;
        this is the accessor used by the model, which must be able to ask for
        the part of a file it has not seen yet.
        """
        content, truncated = self.read_text(path, max_bytes=max_bytes)
        lines = content.splitlines()
        start = max(1, int(offset))
        window = max(1, min(int(limit), max_lines))
        return lines[start - 1: start - 1 + window], start, len(lines), truncated

    def write_text(self, path: str, content: str) -> int:
        if not isinstance(content, str):
            raise WorkspaceError("content must be text")
        payload = content.encode("utf-8")
        if len(payload) > MAX_WRITE_BYTES:
            raise WorkspaceError("content exceeds the workspace write limit")
        target = self.resolve(path)
        if target == self.root:
            raise WorkspaceError("path must name a file")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
        return len(payload)

    def write_bytes(self, path: str, content: bytes, *, maximum_bytes: int = MAX_WRITE_BYTES) -> int:
        """Write a bounded binary artifact without bypassing workspace containment."""
        if not isinstance(content, bytes):
            raise WorkspaceError("content must be bytes")
        if not isinstance(maximum_bytes, int) or maximum_bytes < 0 or len(content) > maximum_bytes:
            raise WorkspaceError("content exceeds the workspace write limit")
        target = self.resolve(path)
        if target == self.root:
            raise WorkspaceError("path must name a file")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        return len(content)

    def append_text(self, path: str, content: str) -> tuple[int, int]:
        """Add to the end of a file, creating it when absent.

        A model whose reply is bounded cannot emit a long file in one tool call,
        so it writes the first part and appends the rest. The write limit applies
        to the resulting file, not to the fragment, and nothing is written when
        the fragment would push the file past it.
        """
        if not isinstance(content, str):
            raise WorkspaceError("content must be text")
        payload = content.encode("utf-8")
        target = self.resolve(path)
        if target == self.root:
            raise WorkspaceError("path must name a file")
        if target.exists() and not target.is_file():
            raise WorkspaceError(f"'{path}' is not a file in this workspace")
        existing = target.stat().st_size if target.is_file() else 0
        if existing + len(payload) > MAX_WRITE_BYTES:
            raise WorkspaceError("content exceeds the workspace write limit")
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("ab") as handle:
            handle.write(payload)
        return len(payload), existing + len(payload)

    def _ignore_policy(self) -> PathIgnorePolicy:
        """Rebuilt on every call: a scaffold command can write a ``.gitignore``
        mid-turn, and a cached policy from workspace construction would never
        see it."""
        return PathIgnorePolicy.for_root(self.root)

    def list_entries(self, path: str = "", *, depth: int = 1) -> list[dict[str, object]]:
        target = self.resolve(path) if path.strip() else self.root
        if not target.is_dir():
            raise WorkspaceError(f"'{path}' is not a directory in this workspace")
        levels = max(1, min(int(depth), MAX_LIST_DEPTH))
        entries: list[dict[str, object]] = []
        base_root = self.root if target.is_relative_to(self.root) else target.resolve()
        ignore = self._ignore_policy() if base_root == self.root else PathIgnorePolicy.for_root(base_root)
        self._collect(target, levels, entries, ignore, base_root=base_root)
        return entries

    def _collect(
        self,
        directory: Path,
        levels: int,
        entries: list[dict[str, object]],
        ignore: PathIgnorePolicy,
        *,
        base_root: Path | None = None,
    ) -> None:
        containment_root = base_root or self.root
        for item in sorted(directory.iterdir(), key=lambda value: (value.is_file(), value.name.lower())):
            if len(entries) >= MAX_LIST_ENTRIES:
                return
            # A directory-shaped symlink planted inside the workspace can point
            # outside ``root``; resolving and re-checking containment here (same
            # guard used by ``search``/``file_snapshot``) keeps the recursion
            # from walking out of the sandbox.
            if self.unrestricted:
                try:
                    resolved = item.resolve()
                except OSError:
                    continue
                if not resolved.exists():
                    continue
            else:
                resolved = resolve_contained(item, containment_root)
                if resolved is None:
                    continue
            relative = self.relative(item)
            try:
                ignore_rel = item.relative_to(containment_root).as_posix()
            except ValueError:
                ignore_rel = item.name
            is_file = resolved.is_file()
            if ignore.ignores(ignore_rel, is_dir=not is_file):
                continue
            entries.append({
                "path": relative,
                "kind": "file" if is_file else "directory",
                "size_bytes": resolved.stat().st_size if is_file else None,
            })
            if not is_file and levels > 1:
                self._collect(item, levels - 1, entries, ignore, base_root=containment_root)

    @staticmethod
    def _validate_relative_glob(glob: str) -> str:
        if not isinstance(glob, str) or not glob.strip() or ".." in glob or glob.startswith("/") or "\\" in glob:
            raise WorkspaceError("glob must be a relative pattern without '..'")
        return glob

    def search(self, pattern: str, *, glob: str = "**/*", max_results: int = 50, ignore_case: bool = True) -> list[dict[str, object]]:
        """Scan workspace text files for a regular expression.

        The glob is validated before it reaches ``Path.glob`` because a pattern
        containing ``..`` would otherwise walk out of the sandbox that every
        other method is careful to enforce.
        """
        if not isinstance(pattern, str) or not pattern.strip():
            raise WorkspaceError("pattern must be a non-blank string")
        glob = self._validate_relative_glob(glob)
        try:
            expression = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
        except re.error as error:
            raise WorkspaceError(f"pattern is not a valid regular expression: {error}") from error
        limit = max(1, min(int(max_results), MAX_SEARCH_RESULTS))
        ignore = self._ignore_policy()
        matches: list[dict[str, object]] = []
        for item in sorted(self.root.glob(glob)):
            if len(matches) >= limit:
                break
            resolved = resolve_contained(item, self.root)
            if resolved is None:
                continue
            try:
                relative = resolved.relative_to(self.root).as_posix()
                if ignore.ignores(relative) or not resolved.is_file() or resolved.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                text = resolved.read_bytes()[:MAX_SEARCH_FILE_BYTES].decode("utf-8", "replace")
            except (OSError, ValueError):
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if len(matches) >= limit:
                    break
                if expression.search(line):
                    matches.append({"path": relative, "line": number, "text": line.strip()[:MAX_SEARCH_LINE_CHARS]})
        return matches

    def glob(self, pattern: str, *, max_results: int = 100) -> list[str]:
        """List workspace-relative paths matching a glob, without reading them.

        Distinct from ``search``: this answers "what files exist" instead of
        "which lines match", which is the question the model has no other way
        to ask once a project has more than a handful of files.
        """
        pattern = self._validate_relative_glob(pattern)
        limit = max(1, min(int(max_results), MAX_SEARCH_RESULTS))
        ignore = self._ignore_policy()
        matches: list[str] = []
        for item in sorted(self.root.glob(pattern)):
            if len(matches) >= limit:
                break
            resolved = resolve_contained(item, self.root)
            if resolved is None:
                continue
            try:
                relative = resolved.relative_to(self.root).as_posix()
            except ValueError:
                continue
            if ignore.ignores(relative):
                continue
            matches.append(relative)
        return matches

    def file_snapshot(self) -> dict[str, dict[str, int]]:
        """Return bounded metadata for regular files that remain in this workspace.

        Walks with ``os.walk`` rather than ``rglob`` so a denied directory
        (``node_modules``, ``.venv``, a project's own build output, ...) is
        pruned *before* descending into it: on a scaffolded frontend project,
        ``rglob`` would spend its entire bounded result count on dependency
        files before ever reaching the project's own source.
        """
        ignore = self._ignore_policy()
        snapshot: dict[str, dict[str, int]] = {}
        for current_dir, dirnames, filenames in os.walk(self.root):
            current = Path(current_dir)
            # ``os.walk`` does not follow symlinks but does enter Windows junctions, whose target may be a huge
            # tree outside the workspace: every file there is then resolved only to be rejected.
            dirnames[:] = [
                name for name in dirnames
                if not os.path.isjunction(current / name)
                and not ignore.ignores(self.relative(current / name), is_dir=True)
            ]
            for name in filenames:
                if len(snapshot) >= MAX_SNAPSHOT_FILES:
                    return snapshot
                item = current / name
                relative = self.relative(item)
                if ignore.ignores(relative):
                    continue
                resolved = resolve_contained(item, self.root)
                if resolved is None:
                    continue
                try:
                    if not resolved.is_file():
                        continue
                    stat = resolved.stat()
                except OSError:
                    continue
                snapshot[relative] = {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        return snapshot

    @staticmethod
    def _normalize_change_path(rel_path: str) -> str:
        clean = str(rel_path or "").strip().replace("\\", "/")
        while clean.startswith("./") or clean.startswith("/"):
            clean = clean[2:] if clean.startswith("./") else clean[1:]
        return clean

    @classmethod
    def _is_ignored_change_path(cls, rel_path: str) -> bool:
        clean = cls._normalize_change_path(rel_path)
        if not clean:
            return True
        if clean in {".orin", ".git", "uploads", "node_modules", ".venv", "__pycache__"}:
            return True
        if clean.startswith(_IGNORED_CHANGE_PREFIXES):
            return True
        parts = clean.split("/")
        if any(part in _IGNORED_CHANGE_SEGMENTS for part in parts[:-1]):
            return True
        return False

    def _file_signature(self, path: Path) -> tuple[int, int] | None:
        try:
            resolved = path.resolve() if self.unrestricted else resolve_contained(path, self.root)
            if resolved is None or not resolved.is_file():
                return None
            stat = resolved.stat()
            return (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return None

    @staticmethod
    def _baseline_signature(before: object, rel_path: str) -> tuple[bool, tuple[int, int] | None]:
        if not isinstance(before, dict) or rel_path not in before:
            return False, None
        entry = before[rel_path]
        if entry is None:
            return True, None
        if isinstance(entry, tuple) and len(entry) == 2:
            return True, (int(entry[0]), int(entry[1]))
        if isinstance(entry, dict) and "mtime_ns" in entry and "size_bytes" in entry:
            return True, (int(entry["mtime_ns"]), int(entry["size_bytes"]))
        return True, None

    def _run_git_status(self, *arguments: str) -> str | None:
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            completed = subprocess.run(
                # Without the flag, a status killed by the timeout leaves `index.lock` behind and blocks later commits.
                ["git", "--no-optional-locks", "status", "--porcelain", *arguments],
                cwd=self.root, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=GIT_STATUS_TIMEOUT_SECONDS, check=False, creationflags=creationflags,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return completed.stdout if completed.returncode == 0 else None

    def _untracked_junction_excludes(self) -> list[str]:
        """Pathspecs that keep ``git status -uall`` out of junctions (and dependency folders) in untracked folders.

        Git for Windows walks through a junction as if it were a plain folder. One pointing at a large tree
        outside the project made every command wait minutes for a listing of files that are not the project's.
        """
        if os.name != "nt":
            return []
        listing = self._run_git_status("-unormal", "-z")
        excludes: list[str] = []
        for entry in (listing or "").split("\0"):
            if not entry.startswith("?? ") or not entry.endswith("/"):
                continue
            top = self.root / entry[3:].rstrip("/")
            if os.path.isjunction(top) or top.name in _IGNORED_CHANGE_SEGMENTS:
                found = [top]
            else:
                found = []
                for current_dir, dirnames, _filenames in os.walk(top):
                    keep: list[str] = []
                    for name in dirnames:
                        path = Path(current_dir) / name
                        if name in _IGNORED_CHANGE_SEGMENTS or os.path.isjunction(path):
                            found.append(path)
                        else:
                            keep.append(name)
                    dirnames[:] = keep
                    if len(excludes) + len(found) >= MAX_GIT_STATUS_EXCLUDES:
                        break
            excludes.extend(f":(exclude,literal){path.relative_to(self.root).as_posix()}" for path in found)
            if len(excludes) >= MAX_GIT_STATUS_EXCLUDES:
                break
        return excludes[:MAX_GIT_STATUS_EXCLUDES]

    def _git_status_paths(self) -> list[str] | None:
        """Relative paths ``git`` considers new or modified, or ``None`` when
        git cannot answer.

        Consulting the index is close to instant no matter how large
        ``node_modules`` or a build's output directory has grown; walking the
        tree twice per command (once before, once after) is not. Only used
        when the workspace root is itself a git repository's top level.
        """
        if not (self.root / ".git").exists() or shutil.which("git") is None:
            return None
        excludes = self._untracked_junction_excludes()
        output = self._run_git_status("-uall", *(["--", ".", *excludes] if excludes else []))
        if output is None:
            return None
        paths: list[str] = []
        for line in output.splitlines():
            if len(line) < 4:
                continue
            raw = line[3:].strip()
            if " -> " in raw:  # a rename is reported as "old -> new"
                raw = raw.split(" -> ", 1)[1]
            cleaned = self._normalize_change_path(raw.strip('"'))
            if cleaned:
                paths.append(cleaned)
        return paths

    def _git_changed_files(self) -> list[str] | None:
        return self._git_status_paths()

    def begin_change_tracking(self) -> dict[str, object] | None:
        """A cheap baseline for ``end_change_tracking``.

        ``None`` means a clean git index will be able to answer the question
        afterwards with no tree walk at all; when the git working tree already
        has dirty/untracked files, their ``(mtime_ns, size)`` signatures are
        recorded so only files newly created or modified during the command are
        emitted. A full snapshot is the fallback when there is no git index.
        """
        git_paths = self._git_changed_files()
        if git_paths is not None:
            baseline: dict[str, object] = {
                rel_path: self._file_signature(self.root / rel_path)
                for rel_path in git_paths
                if not self._is_ignored_change_path(rel_path)
            }
            return baseline or None
        return self.file_snapshot()

    def end_change_tracking(self, before: dict[str, object] | None) -> list[dict[str, object]]:
        """Pair with ``begin_change_tracking`` around one mutating command."""
        git_paths = self._git_changed_files()
        if git_paths is not None:
            results: list[dict[str, object]] = []
            for relative in git_paths:
                if self._is_ignored_change_path(relative):
                    continue
                target = self.root / relative
                signature = self._file_signature(target)
                if signature is None:
                    continue
                in_baseline, prev_signature = self._baseline_signature(before, relative)
                if in_baseline and prev_signature == signature:
                    continue
                results.append({"path": relative, "size_bytes": signature[1]})
                if len(results) >= MAX_SNAPSHOT_FILES:
                    break
            return results
        if before is None:
            before = {}
        after = self.file_snapshot()
        results: list[dict[str, object]] = []
        for path, metadata in after.items():
            if self._is_ignored_change_path(path):
                continue
            in_baseline, prev_signature = self._baseline_signature(before, path)
            curr_signature = (int(metadata["mtime_ns"]), int(metadata["size_bytes"]))
            if in_baseline and prev_signature == curr_signature:
                continue
            results.append({"path": path, "size_bytes": metadata["size_bytes"]})
        return results

    def file_metadata(self, path: str) -> dict[str, object]:
        target = self.resolve(path)
        if not target.is_file():
            raise WorkspaceError(f"'{path}' is not a file in this workspace")
        return {"path": self.relative(target), "size_bytes": target.stat().st_size}

    def prepare_write_target(self, path: str) -> Path:
        """Resolve a path for a caller that will write to it directly.

        Used where a real file handle is needed (e.g. redirecting a background
        process's output) rather than going through ``write_text``/``write_bytes``.
        Still enforces containment and creates the parent directory.
        """
        target = self.resolve(path)
        if target == self.root:
            raise WorkspaceError("path must name a file")
        target.parent.mkdir(parents=True, exist_ok=True)
        return target


def resolve_workspace(workspace_id: str, *, managed_root: Path | str, local_root: str | None) -> ConversationWorkspace:
    """The one place that decides where a workspace id lives on disk."""
    if isinstance(local_root, str) and local_root.strip():
        return ConversationWorkspace.at_root(local_root.strip())
    return ConversationWorkspace(managed_root, workspace_id)


LocalWorkspace = ConversationWorkspace

__all__ = [
    "ConversationWorkspace",
    "LEGACY_UPLOAD_DIRECTORY",
    "LocalWorkspace",
    "MAX_LIST_DEPTH",
    "MAX_LIST_ENTRIES",
    "MAX_READ_BYTES",
    "MAX_READ_LINES",
    "MAX_SEARCH_FILE_BYTES",
    "MAX_SEARCH_LINE_CHARS",
    "MAX_SEARCH_RESULTS",
    "MAX_SNAPSHOT_FILES",
    "MAX_WRITE_BYTES",
    "UPLOAD_DIRECTORY",
    "WorkspaceError",
    "is_upload_path",
    "resolve_workspace",
]
