"""Release state, install, and safe cleanup for packaged installations."""

from __future__ import annotations

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import threading
import time
from typing import Any

from urllib.error import URLError

from .profile import RuntimeProfile


_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+([0-9A-Za-z.-]+))?$")
_REPOSITORY = os.environ.get("ORIN_RELEASE_REPOSITORY", "carlos-edu2367/orin")
_LATEST_RELEASE_CACHE_TTL_SECONDS = 300.0
_LATEST_RELEASE_CACHE_LOCK = threading.Lock()
_LATEST_RELEASE_CACHE: dict[str, Any] = {
    "fn": None,
    "expires_at": 0.0,
    "value": None,
    "has_value": False,
}


def _version_key(value: str) -> tuple[int, int, int, int, str]:
    match = _VERSION.fullmatch(value)
    if match is None:
        raise ValueError("invalid semantic version")
    major, minor, patch = (int(match.group(index)) for index in range(1, 4))
    prerelease = match.group(4) or ""
    # Stable releases sort above prereleases. The textual suffix is only a
    # deterministic tie-breaker; release ordering is not used for security.
    return major, minor, patch, 1 if not prerelease else 0, prerelease


def _active_version_dir(profile: RuntimeProfile) -> Path | None:
    if profile.is_development or not getattr(sys, "frozen", False):
        return None
    runtime = profile.root.resolve()
    if runtime.name.lower() != "runtime" or runtime.parent.name.lower() != "resources":
        return None
    version_dir = runtime.parent.parent
    if version_dir.name != profile.version or _VERSION.fullmatch(version_dir.name) is None:
        return None
    return version_dir


def installation_root(profile: RuntimeProfile) -> Path | None:
    """The directory holding ``<version>`` folders and ``current``; None outside a packaged install."""
    active = _active_version_dir(profile)
    return active.parent if active is not None else None


def _latest_release() -> dict[str, str] | None:
    """Fetch the latest verified release from the Ed25519-signed release feed (R-28 / R-77).

    Signature intentionally takes 0 required arguments so monkeypatches in unit
    tests remain compatible.
    """
    from .updater import UpdateError, Updater

    try:
        release = Updater(versions_root=Path("."), current_version="0.0.0").check("latest")
    except UpdateError as exc:
        raise ValueError(exc.message) from exc
    version = str(release.version or "").strip()
    if _VERSION.fullmatch(version) is None:
        return None
    url = (
        str(release.release_url).strip()
        if isinstance(release.release_url, str) and release.release_url.strip()
        else f"https://github.com/{_REPOSITORY}/releases/tag/v{version}"
    )
    result: dict[str, str] = {"version": version, "url": url}
    published_at = getattr(release, "published_at", None)
    if isinstance(published_at, str) and published_at:
        result["published_at"] = published_at
    return result


def clear_latest_release_cache() -> None:
    """Clear the in-memory 5-minute TTL cache for latest release lookups."""
    with _LATEST_RELEASE_CACHE_LOCK:
        _LATEST_RELEASE_CACHE["fn"] = None
        _LATEST_RELEASE_CACHE["expires_at"] = 0.0
        _LATEST_RELEASE_CACHE["value"] = None
        _LATEST_RELEASE_CACHE["has_value"] = False


def _cached_latest_release(*, refresh: bool = False) -> dict[str, str] | None:
    """Return latest release with a 300s in-memory TTL cache keyed by `_latest_release` function identity."""
    fn = _latest_release
    now = time.monotonic()
    if not refresh:
        with _LATEST_RELEASE_CACHE_LOCK:
            if (
                _LATEST_RELEASE_CACHE["has_value"]
                and _LATEST_RELEASE_CACHE["fn"] is fn
                and now < float(_LATEST_RELEASE_CACHE["expires_at"])
            ):
                cached = _LATEST_RELEASE_CACHE["value"]
                return dict(cached) if isinstance(cached, dict) else None
    latest = fn()
    with _LATEST_RELEASE_CACHE_LOCK:
        _LATEST_RELEASE_CACHE["fn"] = fn
        _LATEST_RELEASE_CACHE["expires_at"] = time.monotonic() + _LATEST_RELEASE_CACHE_TTL_SECONDS
        _LATEST_RELEASE_CACHE["value"] = dict(latest) if isinstance(latest, dict) else None
        _LATEST_RELEASE_CACHE["has_value"] = True
    return latest


def _installed_versions(profile: RuntimeProfile) -> list[dict[str, Any]]:
    root = installation_root(profile)
    active = _active_version_dir(profile)
    if root is None or active is None or not root.is_dir():
        return []
    versions: list[dict[str, Any]] = []
    for candidate in root.iterdir():
        if not candidate.is_dir() or candidate.is_symlink() or _VERSION.fullmatch(candidate.name) is None:
            continue
        marker = candidate / ".removed"
        if marker.is_file():
            try:
                marker.unlink(missing_ok=True)
                candidate.rmdir()
            except OSError:
                try:
                    marker.write_text("", encoding="utf-8")
                except OSError:
                    pass
            continue
        versions.append({

            "version": candidate.name,
            "is_current": candidate.resolve() == active,
            "removable": candidate.resolve() != active,
        })
    return sorted(versions, key=lambda item: _version_key(str(item["version"])), reverse=True)


def read_installation_status(
    profile: RuntimeProfile | None = None,
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    profile = profile or RuntimeProfile.detect()
    try:
        latest = _cached_latest_release(refresh=refresh)
        latest_error = None
    except (OSError, URLError, TimeoutError, ValueError, json.JSONDecodeError):
        latest = None
        latest_error = "unavailable"
    update_available = False
    if latest is not None:
        try:
            update_available = _version_key(latest["version"]) > _version_key(profile.version)
        except ValueError:
            update_available = False
    installed_versions = _installed_versions(profile)
    previous_version = next(
        (str(item["version"]) for item in installed_versions if not item.get("is_current")),
        None,
    )
    return {
        "installation_kind": profile.kind,
        "current_version": profile.version,
        "installed_versions": installed_versions,
        "previous_version": previous_version,
        "latest_release": latest,
        "latest_release_error": latest_error,
        "update_available": update_available,
        "checked_at": datetime.now(UTC).isoformat(),
    }


def start_update(profile: RuntimeProfile | None = None) -> dict[str, Any]:
    """Install the latest verified release side by side with the running one.

    Runs the same engine as ``orin update`` (download, SHA-256 check, staged
    extraction, a smoke test of the new runtime, then the pointer flip with an
    automatic rollback), but -- unlike ``orin update`` -- never stops the process
    handling this request. The new version lands in its own directory and only
    ``current`` changes, which a process already running from the old resolved
    path does not need to still exist for. The person still has to close and
    reopen Orin to actually run it.
    """
    from .updater import UpdateError, Updater

    profile = profile or RuntimeProfile.detect()
    root = installation_root(profile)
    if profile.kind != "installed" or root is None:
        raise ValueError("installing a release is only available for a packaged installation")
    try:
        result = Updater(versions_root=root, current_version=profile.version).run()
    except UpdateError as error:
        raise RuntimeError(error.message) from None
    return {"started": True, "status": result.status, "version": result.version}


def _clear_readonly(func: Any, path: str, _exc_info: Any) -> None:
    os.chmod(path, stat.S_IWRITE)
    func(path)


def remove_installed_version(version: str, profile: RuntimeProfile | None = None) -> dict[str, Any]:
    profile = profile or RuntimeProfile.detect()
    if _VERSION.fullmatch(version) is None:
        raise ValueError("invalid release version")
    root = installation_root(profile)
    active = _active_version_dir(profile)
    if root is None or active is None:
        raise ValueError("version cleanup is available only in a packaged installation")
    target = root / version
    if target.parent != root or not target.is_dir() or target.is_symlink():
        raise FileNotFoundError(version)
    if target.resolve() == active:
        raise ValueError("the current version cannot be removed")
    try:
        shutil.rmtree(target, onerror=_clear_readonly)
    except OSError:
        # On Windows, if a process inherited the old version folder as its CWD,
        # shutil.rmtree deletes every file inside `target` and only the final
        # os.rmdir(target) raises WinError 32. If the directory is now empty,
        # mark it as `.removed` so status hides it and removes the empty folder
        # once that process exits.
        remaining = [item.name for item in target.iterdir()] if target.is_dir() else []
        if remaining and remaining != [".removed"]:
            raise
        if target.is_dir():
            (target / ".removed").write_text("", encoding="utf-8")
    return {"removed_version": version}



__all__ = [
    "clear_latest_release_cache",
    "installation_root",
    "read_installation_status",
    "remove_installed_version",
    "start_update",
]
