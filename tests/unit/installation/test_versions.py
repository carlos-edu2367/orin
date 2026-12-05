from __future__ import annotations

import json
import os
from pathlib import Path
import tomllib

import pytest

from agentos.installation.profile import RuntimeProfile
from agentos.installation import versions
from agentos.version import __version__


def _profile(tmp_path: Path, version: str = "0.1.12") -> tuple[RuntimeProfile, Path]:
    version_root = tmp_path / version
    runtime = version_root / "resources" / "runtime"
    runtime.mkdir(parents=True)
    return RuntimeProfile("installed", runtime, version, None), tmp_path


def test_release_version_is_aligned_across_runtime_and_desktop_metadata() -> None:
    root = Path(__file__).resolve().parents[3]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    uv_lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    desktop = json.loads((root / "desktop" / "package.json").read_text(encoding="utf-8"))
    desktop_lock = json.loads((root / "desktop" / "package-lock.json").read_text(encoding="utf-8"))

    assert pyproject["project"]["version"] == __version__
    agentos_lock_versions = [
        pkg["version"]
        for pkg in uv_lock.get("package", [])
        if pkg.get("name") == "agentos"
    ]
    assert agentos_lock_versions == [__version__]
    assert desktop["version"] == __version__
    assert desktop_lock["version"] == __version__
    assert desktop_lock["packages"][""]["version"] == __version__
    # W7: the web interface's own metadata follows the release too.
    frontend = json.loads((root / "frontend" / "package.json").read_text(encoding="utf-8"))
    frontend_lock = json.loads((root / "frontend" / "package-lock.json").read_text(encoding="utf-8"))
    assert frontend["version"] == __version__
    assert frontend_lock["version"] == __version__
    assert frontend_lock["packages"][""]["version"] == __version__
    # Wave 6: the Android mobile app manifests follow the exact release version.
    mobile = json.loads((root / "mobile" / "package.json").read_text(encoding="utf-8"))
    mobile_lock = json.loads((root / "mobile" / "package-lock.json").read_text(encoding="utf-8"))
    mobile_app = json.loads((root / "mobile" / "app.json").read_text(encoding="utf-8"))
    assert mobile["version"] == __version__
    assert mobile_lock["version"] == __version__
    assert mobile_lock["packages"][""]["version"] == __version__
    assert mobile_app["expo"]["version"] == __version__


def test_frontend_dependencies_are_pinned() -> None:
    """W7: no dependency floats to whatever is newest on the day of an install."""
    root = Path(__file__).resolve().parents[3]
    frontend = json.loads((root / "frontend" / "package.json").read_text(encoding="utf-8"))
    floating = {name: spec for section in ("dependencies", "devDependencies")
                for name, spec in frontend.get(section, {}).items() if spec.strip() in {"", "*", "latest", "next"}}
    assert floating == {}


def test_mobile_dependencies_are_pinned() -> None:
    """Wave 6: no mobile dependency floats or uses unpinned range specifiers."""
    root = Path(__file__).resolve().parents[3]
    mobile = json.loads((root / "mobile" / "package.json").read_text(encoding="utf-8"))
    floating = {
        name: spec
        for section in ("dependencies", "devDependencies")
        for name, spec in mobile.get(section, {}).items()
        if spec.strip() in {"", "*", "latest", "next"} or spec.strip().startswith(("^", "~"))
    }
    assert floating == {}


def test_status_lists_only_semver_version_directories_and_marks_current(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile, root = _profile(tmp_path)
    (root / "0.1.11").mkdir()
    (root / "notes").mkdir()
    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)
    monkeypatch.setattr(versions, "_latest_release", lambda: {"version": "0.1.12", "url": "https://github.com/carlos-edu2367/orin/releases/tag/v0.1.12"})

    status = versions.read_installation_status(profile)

    assert [item["version"] for item in status["installed_versions"]] == ["0.1.12", "0.1.11"]
    assert status["installed_versions"][0]["is_current"] is True
    assert status["installed_versions"][0]["removable"] is False
    assert status["installed_versions"][1]["removable"] is True


def test_remove_version_cannot_remove_current_or_escape_installation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile, root = _profile(tmp_path)
    (root / "0.1.11").mkdir()
    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)

    assert versions.remove_installed_version("0.1.11", profile) == {"removed_version": "0.1.11"}
    with pytest.raises(ValueError, match="current"):
        versions.remove_installed_version("0.1.12", profile)
    with pytest.raises(ValueError, match="invalid"):
        versions.remove_installed_version("..", profile)


def test_remove_version_clears_readonly_files_and_marks_cwd_locked_empty_dir_as_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    import stat

    profile, root = _profile(tmp_path)
    old_dir = root / "0.1.11"
    old_dir.mkdir()
    readonly_file = old_dir / "locked.dll"
    readonly_file.write_text("binary", encoding="utf-8")
    os.chmod(readonly_file, stat.S_IREAD)

    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)
    monkeypatch.setattr(versions, "_latest_release", lambda: None)

    real_rmtree = shutil.rmtree

    def rmtree_locking_top_dir(path: Path, *args, **kwargs):
        real_rmtree(path, *args, **kwargs)
        # Simulate Windows WinError 32 where all children are deleted, but the
        # top-level directory itself is a running process's CWD and cannot be rmdir'd yet.
        Path(path).mkdir(exist_ok=True)
        raise PermissionError(13, "O arquivo já está sendo usado por outro processo", str(path))

    locked = {"active": True}
    real_rmdir = Path.rmdir

    def rmdir_locking_old(self: Path) -> None:
        if self == old_dir and locked["active"]:
            raise PermissionError(13, "O arquivo já está sendo usado por outro processo", str(self))
        real_rmdir(self)

    monkeypatch.setattr(versions.shutil, "rmtree", rmtree_locking_top_dir)
    monkeypatch.setattr(Path, "rmdir", rmdir_locking_old)

    assert versions.remove_installed_version("0.1.11", profile) == {"removed_version": "0.1.11"}
    assert (old_dir / ".removed").is_file()
    status = versions.read_installation_status(profile)
    assert [item["version"] for item in status["installed_versions"]] == ["0.1.12"]
    assert (old_dir / ".removed").is_file()

    locked["active"] = False
    status_after_unlock = versions.read_installation_status(profile)
    assert [item["version"] for item in status_after_unlock["installed_versions"]] == ["0.1.12"]
    assert not old_dir.exists()




def test_development_status_does_not_advertise_removable_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    profile = RuntimeProfile("development", Path("C:/repo"), "0.1.12", Path("C:/repo"))
    monkeypatch.setattr(versions, "_latest_release", lambda: None)

    status = versions.read_installation_status(profile)

    assert status["installation_kind"] == "development"
    assert status["installed_versions"] == []


def test_status_flags_an_update_when_the_latest_release_is_newer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile, _root = _profile(tmp_path, version="0.1.11")
    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)
    monkeypatch.setattr(versions, "_latest_release", lambda: {"version": "0.1.12", "url": "https://example.test"})

    assert versions.read_installation_status(profile)["update_available"] is True


def test_status_does_not_flag_an_update_when_already_current(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile, _root = _profile(tmp_path, version="0.1.12")
    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)
    monkeypatch.setattr(versions, "_latest_release", lambda: {"version": "0.1.12", "url": "https://example.test"})

    assert versions.read_installation_status(profile)["update_available"] is False


def test_status_does_not_flag_an_update_when_the_release_lookup_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile, _root = _profile(tmp_path, version="0.1.12")
    monkeypatch.setattr(versions, "_latest_release", lambda: None)

    assert versions.read_installation_status(profile)["update_available"] is False


def test_start_update_runs_the_engine_without_stopping_this_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.installation import updater

    profile, root = _profile(tmp_path)
    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)
    seen: dict[str, object] = {}

    def fake_run(self, *args, **kwargs):
        seen["root"], seen["before_activate"] = self.root, self._before_activate
        return updater.UpdateResult("updated", "0.1.12", "0.1.13")

    monkeypatch.setattr(updater.Updater, "run", fake_run)

    assert versions.start_update(profile) == {"started": True, "status": "updated", "version": "0.1.13"}
    assert seen == {"root": root, "before_activate": None}


def test_start_update_is_unavailable_outside_a_packaged_install() -> None:
    profile = RuntimeProfile("development", Path("C:/repo"), "0.1.12", Path("C:/repo"))

    with pytest.raises(ValueError, match="packaged"):
        versions.start_update(profile)


def test_start_update_surfaces_the_engine_message_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.installation import updater

    profile, _root = _profile(tmp_path)
    monkeypatch.setattr(versions.sys, "frozen", True, raising=False)

    def fake_run(self, *args, **kwargs):
        raise updater.UpdateError("O arquivo baixado não confere", step="verify")

    monkeypatch.setattr(updater.Updater, "run", fake_run)

    with pytest.raises(RuntimeError, match="não confere"):
        versions.start_update(profile)
