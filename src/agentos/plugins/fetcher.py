from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

from agentos.oauth.netpolicy import OAuthUrlRefused, public_https

from .manifest import ManifestRejected, PluginManifest, manifest_file, parse_plugin_manifest
from .sources import PluginSource


class FetchRejected(ValueError):
    pass


def _is_link(item: Path) -> bool:
    """A symlink, a junction, or another reparse point (Windows)."""
    if item.is_symlink() or item.is_junction():
        return True
    return bool(getattr(item.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@dataclass(frozen=True, slots=True)
class FetchedPlugin:
    path: Path
    package_digest: str
    manifest: PluginManifest


class PluginFetcher:
    def __init__(self, root: Path, *, max_bytes: int = 25_000_000, max_files: int = 4000, timeout: int = 120, remote_only: bool = False) -> None:
        self.root = Path(root)
        self.max_bytes, self.max_files, self.timeout = max_bytes, max_files, timeout
        self.remote_only = remote_only

    def fetch(self, source: PluginSource) -> FetchedPlugin:
        with tempfile.TemporaryDirectory(prefix="orin-plugin-") as temporary:
            staging = self._clone_into(source, temporary)
            manifest_path = manifest_file(staging)
            try:
                if manifest_path is None:
                    raise FetchRejected("plugin package has no valid manifest")
                manifest = parse_plugin_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))
            except ManifestRejected as error:
                # A path escaping the package is a distinct, more actionable
                # failure than "no manifest at all"; let it propagate as-is so
                # the service layer can surface its own error code for it.
                if "escape the plugin package" in str(error) or "relative to the plugin package" in str(error):
                    raise
                raise FetchRejected("plugin package has no valid manifest") from error
            except (OSError, ValueError, json.JSONDecodeError) as error:
                raise FetchRejected("plugin package has no valid manifest") from error
            self._validate(staging)
            digest = self._digest(staging)
            destination = self.root / manifest.plugin_id / manifest.version
            if destination.exists() and self._digest(destination) != digest:
                # Some real-world plugin repositories republish a version tag
                # after release. Keep the old package immutable, but allow the
                # newly fetched digest to be inspected and explicitly approved
                # instead of turning the cache collision into a generic
                # "plugin could not be inspected" error.
                destination = destination.parent / f"{manifest.version}-{digest}"
            if destination.exists():
                if self._digest(destination) != digest:
                    raise FetchRejected("plugin cache contains a conflicting digest")
                return FetchedPlugin(destination, digest, manifest)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(staging, destination, symlinks=False)
            return FetchedPlugin(destination, digest, manifest)

    @contextmanager
    def fetch_raw(self, source: PluginSource):
        """Clone-only variant of ``fetch`` for repositories with no plugin manifest.

        Applies the same clone and validation guards as ``fetch`` but never reads
        a manifest and never persists into ``self.root`` — the yielded path is
        only valid for the lifetime of this context, long enough to read a
        handful of config files before the clone is discarded.
        """
        with tempfile.TemporaryDirectory(prefix="orin-plugin-raw-") as temporary:
            staging = self._clone_into(source, temporary)
            self._validate(staging)
            yield staging

    def _clone_into(self, source: PluginSource, temporary: str) -> Path:
        staging = Path(temporary) / "package"
        if self.remote_only and source.kind == "path":
            raise FetchRejected("a server instance installs plugins only from public https repositories")
        if source.kind == "path":
            self._validate(Path(source.path or ""))
            shutil.copytree(Path(source.path or ""), staging, symlinks=False)
        elif source.kind == "git":
            command = ["git", "clone", "--depth", "1", "--no-tags", "--recurse-submodules=no", "--config", "core.symlinks=false"]
            # A repository that is private or does not exist must fail here, never open a sign-in window for the person.
            environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
            if self.remote_only:
                try:
                    public_https(source.url or "")
                except OAuthUrlRefused as error:
                    raise FetchRejected("plugin repository must be a public https URL") from error
                command = ["git", "-c", "protocol.file.allow=never", *command[1:]]
                environment["GIT_ALLOW_PROTOCOL"] = "https"
            if source.ref and source.ref != "HEAD":  # W5: HEAD is the repository's default branch
                command += ["--branch", source.ref]
            command += [source.url or "", str(staging)]
            try:
                subprocess.run(
                    command, check=True, shell=False, timeout=self.timeout, capture_output=True, text=True, env=environment,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
                )
            except (OSError, subprocess.SubprocessError) as error:
                raise FetchRejected("plugin repository could not be fetched") from error
            if source.subdirectory:
                selected = staging / source.subdirectory
                if not selected.is_dir() or not selected.resolve().is_relative_to(staging.resolve()):
                    raise FetchRejected("plugin subdirectory escapes the repository")
                package = Path(temporary) / "selected"
                shutil.copytree(selected, package, symlinks=False)
                shutil.rmtree(staging, ignore_errors=True)
                staging = package
        else:
            raise FetchRejected("source must be resolved to a git or path source before fetching")
        git_dir = staging / ".git"
        if git_dir.exists():
            shutil.rmtree(git_dir, ignore_errors=True)
        return staging

    def _validate(self, path: Path) -> None:
        if not path.is_dir():
            raise FetchRejected("plugin package must be a directory")
        total, files = 0, 0
        for item in path.rglob("*"):
            relative = item.relative_to(path)
            # W5-R15: a junction (or another reparse point) is copied with what it points at, so it is refused like a symlink.
            if _is_link(item) or any(part in {"", ".."} for part in relative.parts) or relative.is_absolute():
                raise FetchRejected("plugin package contains an unsafe path or symlink")
            if item.is_file():
                files += 1
                total += item.stat().st_size
        if files > self.max_files or total > self.max_bytes:
            raise FetchRejected("plugin package exceeds its size or file-count budget")

    @staticmethod
    def _digest(path: Path) -> str:
        entries: list[tuple[str, str]] = []
        for item in sorted(path.rglob("*")):
            if item.is_file() and not item.is_symlink():
                content = hashlib.sha256(item.read_bytes()).hexdigest()
                entries.append((item.relative_to(path).as_posix(), content))
        return hashlib.sha256(json.dumps(entries, separators=(",", ":")).encode()).hexdigest()
