"""Tests for mandatory ripgrep packaging (R-16) and build/release guards."""

from __future__ import annotations

import hashlib
import http.server
import importlib.util
import io
import os
import shutil
import socketserver
import subprocess
import sys
import tarfile
import threading
import types
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.agentic.ripgrep import ripgrep_binary

ROOT = Path(__file__).resolve().parents[3]
PACKAGING_DIR = ROOT / "packaging"
SPEC_PATH = PACKAGING_DIR / "orin.spec"
RIPGREP_VERSION = "14.1.1"
WINDOWS_SHA256 = "d0f534024c42afd6cb4d38907c25cd2b249b79bbe6cc1dbee8e3e37c2b6e25a1"
LINUX_SHA256 = "4cf9f2741e6c465ffdb7c26f38056a59e2a2544b51f7cc128ef28337eeae4d8e"


def _load_ripgrep_spec_module():
    spec = importlib.util.spec_from_file_location("ripgrep_spec_under_test", PACKAGING_DIR / "ripgrep_spec.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _exec_orin_spec_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    with_ripgrep: bool,
    allow_missing: bool = False,
) -> dict[str, object]:
    """Execute packaging/orin.spec inside an isolated tmp_path without needing frontend/dist or PyInstaller."""
    fake_root = tmp_path / "repo"
    fake_packaging = fake_root / "packaging"
    fake_packaging.mkdir(parents=True)
    shutil.copy2(SPEC_PATH, fake_packaging / "orin.spec")
    shutil.copy2(PACKAGING_DIR / "ripgrep_spec.py", fake_packaging / "ripgrep_spec.py")

    # Isolated frontend/dist and fake Playwright driver
    web_dist = fake_root / "frontend" / "dist"
    web_dist.mkdir(parents=True)
    (web_dist / "index.html").write_text("<!doctype html>", encoding="utf-8")

    fake_playwright_root = tmp_path / "site_packages" / "playwright"
    (fake_playwright_root / "driver" / "package").mkdir(parents=True)
    fake_playwright_init = fake_playwright_root / "__init__.py"
    fake_playwright_init.write_text("", encoding="utf-8")

    # Optional fake ripgrep binary in isolated tmp_path (never in the real repo)
    if with_ripgrep:
        rg_name = "rg.exe" if os.name == "nt" else "rg"
        rg_path = fake_root / "packaging" / "vendor" / "ripgrep" / rg_name
        rg_path.parent.mkdir(parents=True, exist_ok=True)
        rg_path.write_bytes(b"fake-ripgrep")

    if allow_missing:
        monkeypatch.setenv("ORIN_ALLOW_MISSING_RIPGREP", "1")
    else:
        monkeypatch.delenv("ORIN_ALLOW_MISSING_RIPGREP", raising=False)

    real_find_spec = importlib.util.find_spec

    def _fake_find_spec(name: str, package: str | None = None):
        if name == "playwright":
            return SimpleNamespace(origin=str(fake_playwright_init))
        return real_find_spec(name, package)

    monkeypatch.setattr(importlib.util, "find_spec", _fake_find_spec)

    # Stub PyInstaller.utils.hooks so the test works without invoking real PyInstaller hooks
    fake_pyinstaller = types.ModuleType("PyInstaller")
    fake_utils = types.ModuleType("PyInstaller.utils")
    fake_hooks = types.ModuleType("PyInstaller.utils.hooks")
    fake_hooks.collect_data_files = lambda pkg: []  # type: ignore[attr-defined]
    fake_hooks.collect_dynamic_libs = lambda pkg: []  # type: ignore[attr-defined]
    fake_hooks.collect_submodules = lambda pkg: [f"{pkg}.__stub__"]  # type: ignore[attr-defined]
    fake_hooks.copy_metadata = lambda pkg: []  # type: ignore[attr-defined]
    fake_pyinstaller.utils = fake_utils  # type: ignore[attr-defined]
    fake_utils.hooks = fake_hooks  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PyInstaller", fake_pyinstaller)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils", fake_utils)
    monkeypatch.setitem(sys.modules, "PyInstaller.utils.hooks", fake_hooks)

    # Isolate sys.path and cached ripgrep_spec module
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "ripgrep_spec", raising=False)

    captured: dict[str, object] = {}

    class _Analysis:
        def __init__(self, scripts, **kwargs):
            captured["scripts"] = scripts
            captured["analysis_kwargs"] = kwargs
            self.pure = []
            self.scripts = scripts
            self.binaries = kwargs.get("binaries", [])
            self.datas = kwargs.get("datas", [])

    spec_globals: dict[str, object] = {
        "__file__": str(fake_packaging / "orin.spec"),
        "SPECPATH": str(fake_packaging),
        "Analysis": _Analysis,
        "PYZ": lambda pure: ("PYZ", pure),
        "EXE": lambda *args, **kwargs: ("EXE", args, kwargs),
        "COLLECT": lambda *args, **kwargs: ("COLLECT", args, kwargs),
    }

    code = (fake_packaging / "orin.spec").read_text(encoding="utf-8")
    exec(compile(code, str(fake_packaging / "orin.spec"), "exec"), spec_globals)
    return captured


@pytest.mark.parametrize(("os_name", "binary_name"), [("nt", "rg.exe"), ("posix", "rg")])
def test_resolve_ripgrep_binary_helper(tmp_path: Path, os_name: str, binary_name: str) -> None:
    mod = _load_ripgrep_spec_module()

    with pytest.raises(SystemExit, match="ripgrep binary is missing"):
        mod.resolve_ripgrep_binary(tmp_path, env={}, os_name=os_name)

    assert mod.resolve_ripgrep_binary(
        tmp_path, env={"ORIN_ALLOW_MISSING_RIPGREP": "1"}, os_name=os_name
    ) == []

    binary = tmp_path / "packaging" / "vendor" / "ripgrep" / binary_name
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(b"")
    with pytest.raises(SystemExit, match="ripgrep binary is missing"):
        mod.resolve_ripgrep_binary(tmp_path, env={}, os_name=os_name)

    binary.write_bytes(b"fake")

    assert mod.resolve_ripgrep_binary(tmp_path, env={}, os_name=os_name) == [(str(binary), "bin")]


def test_orin_spec_requires_ripgrep_and_bundles_it_when_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(SystemExit, match="ripgrep binary is missing"):
        _exec_orin_spec_isolated(tmp_path / "missing", monkeypatch, with_ripgrep=False, allow_missing=False)

    allowed = _exec_orin_spec_isolated(tmp_path / "allowed", monkeypatch, with_ripgrep=False, allow_missing=True)
    assert allowed["analysis_kwargs"]["binaries"] == []  # type: ignore[index]
    assert "orjson" in allowed["analysis_kwargs"]["hiddenimports"]  # type: ignore[index]

    present = _exec_orin_spec_isolated(tmp_path / "present", monkeypatch, with_ripgrep=True, allow_missing=False)
    rg_name = "rg.exe" if os.name == "nt" else "rg"
    expected_rg = str(tmp_path / "present" / "repo" / "packaging" / "vendor" / "ripgrep" / rg_name)
    assert (expected_rg, "bin") in present["analysis_kwargs"]["binaries"]  # type: ignore[index]
    assert "orjson" in present["analysis_kwargs"]["hiddenimports"]  # type: ignore[index]


def test_ripgrep_scripts_workflow_and_metadata_pin_version_and_sha256() -> None:
    readme = (ROOT / "packaging" / "vendor" / "ripgrep" / "README.md").read_text(encoding="utf-8")
    assert RIPGREP_VERSION in readme
    assert WINDOWS_SHA256 in readme
    assert LINUX_SHA256 in readme

    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "packaging/vendor/ripgrep/rg" in gitignore
    assert "packaging/vendor/ripgrep/rg.exe" in gitignore
    assert "\npackaging/vendor/ripgrep/\n" not in f"\n{gitignore}\n"

    ps1 = (ROOT / "scripts" / "fetch-ripgrep.ps1").read_text(encoding="utf-8")
    assert f"$RIPGREP_VERSION = '{RIPGREP_VERSION}'" in ps1
    assert WINDOWS_SHA256 in ps1
    assert "System.Security.Cryptography.SHA256" in ps1
    assert "ComputeHash" in ps1
    assert "Get-FileHash" not in ps1
    assert "SHA256" in ps1
    assert "--version" in ps1

    sh = (ROOT / "scripts" / "fetch-ripgrep.sh").read_text(encoding="utf-8")
    assert "\r\n" not in sh
    assert f'RIPGREP_VERSION="{RIPGREP_VERSION}"' in sh
    assert LINUX_SHA256 in sh
    assert "sha256sum -c" in sh
    assert "chmod +x" in sh
    assert "--version" in sh

    build_win = (ROOT / "scripts" / "build-windows.ps1").read_text(encoding="utf-8")
    assert "fetch-ripgrep.ps1" in build_win
    assert build_win.index("fetch-ripgrep.ps1") < build_win.index("-m PyInstaller")
    assert "rg.exe" in build_win
    assert build_win.index("-m PyInstaller") < build_win.index("rg.exe")

    build_linux = (ROOT / "scripts" / "build-linux.sh").read_text(encoding="utf-8")
    assert "\r\n" not in build_linux
    assert 'bash "$ROOT/scripts/fetch-ripgrep.sh"' in build_linux
    assert build_linux.index('bash "$ROOT/scripts/fetch-ripgrep.sh"') < build_linux.index("-m PyInstaller")
    assert "*/bin/rg" in build_linux
    assert build_linux.index("-m PyInstaller") < build_linux.index("*/bin/rg")

    release_yml = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "chmod +x scripts/build-linux.sh scripts/package-release.sh scripts/fetch-ripgrep.sh" in release_yml
    assert "rg.exe" in release_yml
    assert "*/bin/rg" in release_yml
    assert "-print -quit" in release_yml


def test_ripgrep_binary_resolves_bundled_meipass_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORIN_RIPGREP_PATH", raising=False)
    rg_name = "rg.exe" if os.name == "nt" else "rg"
    bundled = tmp_path / "meipass" / "bin" / rg_name
    bundled.parent.mkdir(parents=True)
    bundled.write_bytes(b"fake-rg")

    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "meipass"), raising=False)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    assert ripgrep_binary(workspace_root=workspace) == bundled


class _LocalArchiveServer:
    """Minimal loopback HTTP server serving fake archives for fetch-ripgrep tests."""

    def __init__(self, routes: dict[str, bytes]) -> None:
        self.routes = routes
        self.hits: dict[str, int] = {}
        server_ref = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_GET(self) -> None:
                server_ref.hits[self.path] = server_ref.hits.get(self.path, 0) + 1
                body = server_ref.routes.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def _build_tar_gz(entries: list[tuple[str, bytes, str | None, str]]) -> bytes:
    """Build a .tar.gz in memory; kind is 'file', 'symlink', or 'hardlink'."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data, linkname, kind in entries:
            ti = tarfile.TarInfo(name=name)
            if kind == "symlink":
                ti.type = tarfile.SYMTYPE
                ti.linkname = linkname or "/bin/true"
                tf.addfile(ti)
            elif kind == "hardlink":
                ti.type = tarfile.LNKTYPE
                ti.linkname = linkname or "other"
                tf.addfile(ti)
            else:
                ti.size = len(data)
                ti.mode = 0o755
                tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


def _build_zip(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    """Build a .zip in memory with optional POSIX external_attr."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data, ext_attr in entries:
            info = zipfile.ZipInfo(name)
            if ext_attr is not None:
                info.external_attr = ext_attr
            zf.writestr(info, data)
    return buf.getvalue()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prepare_sh_copy(repo_dir: Path, url: str, sha: str | None = None) -> Path:
    scripts_dir = repo_dir / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    text = (ROOT / "scripts" / "fetch-ripgrep.sh").read_text(encoding="utf-8")
    text = text.replace(
        'RIPGREP_URL="https://github.com/BurntSushi/ripgrep/releases/download/${RIPGREP_VERSION}/${RIPGREP_ARCHIVE}"',
        f'RIPGREP_URL="{url}"',
    )
    if sha is not None:
        text = text.replace(f'RIPGREP_SHA256="{LINUX_SHA256}"', f'RIPGREP_SHA256="{sha}"')
    script = scripts_dir / "fetch-ripgrep.sh"
    script.write_bytes(text.encode("utf-8"))
    return script


def _prepare_ps1_copy(repo_dir: Path, url: str, sha: str | None = None) -> Path:
    scripts_dir = repo_dir / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    text = (ROOT / "scripts" / "fetch-ripgrep.ps1").read_text(encoding="utf-8")
    text = text.replace(
        '$RIPGREP_URL = "https://github.com/BurntSushi/ripgrep/releases/download/$RIPGREP_VERSION/$RIPGREP_ARCHIVE"',
        f'$RIPGREP_URL = "{url}"',
    )
    if sha is not None:
        text = text.replace(f"$RIPGREP_SHA256 = '{WINDOWS_SHA256}'", f"$RIPGREP_SHA256 = '{sha}'")
    script = scripts_dir / "fetch-ripgrep.ps1"
    script.write_text(text, encoding="utf-8")
    return script


def test_fetch_ripgrep_sh_atomic_fail_closed_and_cache_revalidation(tmp_path: Path) -> None:
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available on PATH")

    canonical = f"ripgrep-{RIPGREP_VERSION}-x86_64-unknown-linux-musl/rg"
    good_rg = b"#!/bin/sh\necho 'ripgrep 14.1.1 (fake)'\n"
    wrong_ver_rg = b"#!/bin/sh\necho 'ripgrep 13.0.0 (wrong)'\n"
    failing_rg = b"#!/bin/sh\nexit 1\n"

    good_tar = _build_tar_gz([(canonical, good_rg, None, "file")])
    weird_path_tar = _build_tar_gz(
        [("a_weird/rg", b"#!/bin/sh\necho 'EVIL_RG'\n", None, "file"), (canonical, good_rg, None, "file")]
    )
    no_rg_tar = _build_tar_gz([(f"ripgrep-{RIPGREP_VERSION}-x86_64-unknown-linux-musl/README.md", b"hi", None, "file")])
    bad_exec_tar = _build_tar_gz([(canonical, failing_rg, None, "file")])
    wrong_ver_tar = _build_tar_gz([(canonical, wrong_ver_rg, None, "file")])
    symlink_tar = _build_tar_gz([(canonical, b"", "/bin/true", "symlink")])
    hardlink_tar = _build_tar_gz([("other", good_rg, None, "file"), (canonical, b"", "other", "hardlink")])
    traversal_tar = _build_tar_gz([("../escape.txt", b"x", None, "file"), (canonical, good_rg, None, "file")])
    absolute_tar = _build_tar_gz([("/tmp/abs.txt", b"x", None, "file"), (canonical, good_rg, None, "file")])

    srv = _LocalArchiveServer(
        {
            "/good.tar.gz": good_tar,
            "/weird.tar.gz": weird_path_tar,
            "/no_rg.tar.gz": no_rg_tar,
            "/bad_exec.tar.gz": bad_exec_tar,
            "/wrong_ver.tar.gz": wrong_ver_tar,
            "/symlink.tar.gz": symlink_tar,
            "/hardlink.tar.gz": hardlink_tar,
            "/traversal.tar.gz": traversal_tar,
            "/absolute.tar.gz": absolute_tar,
        }
    )
    try:
        # 1. Happy path -> installs atomically with binary SHA-256 in .version
        repo = tmp_path / "sh_happy"
        good_sha = _sha256(good_tar)
        script = _prepare_sh_copy(repo, f"{srv.base_url}/good.tar.gz", sha=good_sha)
        r1 = subprocess.run([bash, str(script)], capture_output=True, text=True, timeout=30)
        assert r1.returncode == 0, r1.stderr
        rg_path = repo / "packaging" / "vendor" / "ripgrep" / "rg"
        ver_path = repo / "packaging" / "vendor" / "ripgrep" / ".version"
        assert rg_path.read_bytes() == good_rg
        assert ver_path.read_text(encoding="ascii").strip() == f"{RIPGREP_VERSION} {good_sha} {_sha256(good_rg)}"
        assert srv.hits["/good.tar.gz"] == 1

        # 2. Valid cache hit -> does not redownload
        r2 = subprocess.run([bash, str(script)], capture_output=True, text=True, timeout=30)
        assert r2.returncode == 0, r2.stderr
        assert srv.hits["/good.tar.gz"] == 1

        # 3. Tampered cached binary (even if --version still prints ripgrep 14.1.1) -> hash mismatch triggers reinstall
        rg_path.write_bytes(b"#!/bin/sh\necho 'ripgrep 14.1.1 (tampered)'\n")
        os.chmod(rg_path, 0o755)
        r3 = subprocess.run([bash, str(script)], capture_output=True, text=True, timeout=30)
        assert r3.returncode == 0, r3.stderr
        assert srv.hits["/good.tar.gz"] == 2
        assert rg_path.read_bytes() == good_rg

        # 4. Archive with extra decoy a_weird/rg -> extracts ONLY canonical member
        repo_weird = tmp_path / "sh_weird"
        script_weird = _prepare_sh_copy(repo_weird, f"{srv.base_url}/weird.tar.gz", sha=_sha256(weird_path_tar))
        rw = subprocess.run([bash, str(script_weird)], capture_output=True, text=True, timeout=30)
        assert rw.returncode == 0, rw.stderr
        assert "EVIL_RG" not in rw.stdout
        assert (repo_weird / "packaging" / "vendor" / "ripgrep" / "rg").read_bytes() == good_rg

        # 5. All fail-closed cases leave vendor untouched (and preserve existing installed files)
        fail_cases = [
            ("wrong_hash", "/good.tar.gz", "0" * 64),
            ("missing_404", "/missing.tar.gz", good_sha),
            ("no_rg", "/no_rg.tar.gz", _sha256(no_rg_tar)),
            ("bad_exec", "/bad_exec.tar.gz", _sha256(bad_exec_tar)),
            ("wrong_ver", "/wrong_ver.tar.gz", _sha256(wrong_ver_tar)),
            ("symlink", "/symlink.tar.gz", _sha256(symlink_tar)),
            ("hardlink", "/hardlink.tar.gz", _sha256(hardlink_tar)),
            ("traversal", "/traversal.tar.gz", _sha256(traversal_tar)),
            ("absolute", "/absolute.tar.gz", _sha256(absolute_tar)),
        ]
        for label, route, sha in fail_cases:
            repo_f = tmp_path / f"sh_fail_{label}"
            vdir = repo_f / "packaging" / "vendor" / "ripgrep"
            vdir.mkdir(parents=True)
            (vdir / "rg").write_bytes(b"existing-sentinel")
            (vdir / ".version").write_text("existing-ver", encoding="ascii")
            script_f = _prepare_sh_copy(repo_f, f"{srv.base_url}{route}", sha=sha)
            rf = subprocess.run([bash, str(script_f), "--force"], capture_output=True, text=True, timeout=30)
            assert rf.returncode != 0, f"expected failure for {label}, got rc=0: {rf.stdout}"
            assert (vdir / "rg").read_bytes() == b"existing-sentinel", label
            assert (vdir / ".version").read_text(encoding="ascii") == "existing-ver", label
            assert not any(p.name.startswith(".") and p.name != ".version" for p in vdir.iterdir()), label
    finally:
        srv.close()


def test_fetch_ripgrep_ps1_fail_closed_and_corrupt_cache_recovery(tmp_path: Path) -> None:
    shell = shutil.which("pwsh") or shutil.which("powershell")
    if shell is None:
        pytest.skip("PowerShell not available on PATH")

    canonical = f"ripgrep-{RIPGREP_VERSION}-x86_64-pc-windows-msvc/rg.exe"
    bad_exe_zip = _build_zip([(canonical, b"not-a-valid-pe", None)])
    no_rg_zip = _build_zip([(f"ripgrep-{RIPGREP_VERSION}-x86_64-pc-windows-msvc/README.md", b"hi", None)])
    weird_zip = _build_zip([("a_weird/rg.exe", b"wrong", None), (canonical, b"not-a-valid-pe", None)])
    traversal_zip = _build_zip([("../escaped.txt", b"x", None), (canonical, b"not-a-valid-pe", None)])
    absolute_zip = _build_zip([("/abs/rg.exe", b"x", None), (canonical, b"not-a-valid-pe", None)])
    symlink_zip = _build_zip([(canonical, b"target", 0o120777 << 16)])

    srv = _LocalArchiveServer(
        {
            "/bad_exe.zip": bad_exe_zip,
            "/no_rg.zip": no_rg_zip,
            "/weird.zip": weird_zip,
            "/traversal.zip": traversal_zip,
            "/absolute.zip": absolute_zip,
            "/symlink.zip": symlink_zip,
        }
    )
    try:
        fail_cases = [
            ("wrong_hash", "/bad_exe.zip", "0" * 64),
            ("missing_404", "/missing.zip", _sha256(bad_exe_zip)),
            ("no_rg", "/no_rg.zip", _sha256(no_rg_zip)),
            ("weird_bad_exec", "/weird.zip", _sha256(weird_zip)),
            ("bad_exec", "/bad_exe.zip", _sha256(bad_exe_zip)),
            ("traversal", "/traversal.zip", _sha256(traversal_zip)),
            ("absolute", "/absolute.zip", _sha256(absolute_zip)),
            ("symlink", "/symlink.zip", _sha256(symlink_zip)),
        ]
        for label, route, sha in fail_cases:
            repo_f = tmp_path / f"ps1_fail_{label}"
            vdir = repo_f / "packaging" / "vendor" / "ripgrep"
            vdir.mkdir(parents=True)
            (vdir / "rg.exe").write_bytes(b"existing-sentinel")
            (vdir / ".version").write_text("existing-ver", encoding="ascii")
            script_f = _prepare_ps1_copy(repo_f, f"{srv.base_url}{route}", sha=sha)
            rf = subprocess.run(
                [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_f), "-Force"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert rf.returncode != 0, f"expected failure for {label}, got rc=0: {rf.stdout}"
            assert (vdir / "rg.exe").read_bytes() == b"existing-sentinel", label
            assert (vdir / ".version").read_text(encoding="ascii") == "existing-ver", label
            assert not any(p.name.startswith(".") and p.name != ".version" for p in vdir.iterdir()), label

        # Corrupted cached rg.exe with matching 3-field .version must NOT abort during cache check:
        # it must fall through and attempt a fresh download (observed via HTTP hit count).
        repo_c = tmp_path / "ps1_corrupt_cache"
        vdir_c = repo_c / "packaging" / "vendor" / "ripgrep"
        vdir_c.mkdir(parents=True)
        corrupt_bytes = b"corrupted-not-a-pe"
        (vdir_c / "rg.exe").write_bytes(corrupt_bytes)
        (vdir_c / ".version").write_text(
            f"{RIPGREP_VERSION} {WINDOWS_SHA256} {_sha256(corrupt_bytes)}", encoding="ascii"
        )
        script_c = _prepare_ps1_copy(repo_c, f"{srv.base_url}/bad_exe.zip")
        before_hits = srv.hits.get("/bad_exe.zip", 0)
        rc = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_c)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert rc.returncode != 0
        assert srv.hits.get("/bad_exe.zip", 0) == before_hits + 1
        assert "SHA-256 mismatch" in rc.stderr
    finally:
        srv.close()


def _available_powershell_shells() -> list[str]:
    shells: list[str] = []
    seen: set[str] = set()
    for candidate in ("powershell", "pwsh"):
        resolved = shutil.which(candidate)
        if not resolved:
            continue
        key = os.path.normcase(os.path.realpath(resolved))
        if key not in seen:
            seen.add(key)
            shells.append(resolved)
    return shells


def _build_fake_windows_rg_exe(work_dir: Path, version_line: str) -> bytes:
    """Compile a tiny native Windows console .exe that prints ``version_line``."""
    work_dir.mkdir(parents=True, exist_ok=True)
    escaped = version_line.replace("\\", "\\\\").replace('"', '\\"')
    cs_source = f'public static class P {{ public static void Main() {{ System.Console.WriteLine("{escaped}"); }} }}\n'
    cs_path = work_dir / "fake_rg.cs"
    exe_path = work_dir / "fake_rg.exe"
    cs_path.write_text(cs_source, encoding="utf-8")

    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    csc_candidates = [
        windir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe",
        windir / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe",
    ]
    csc = next((p for p in csc_candidates if p.is_file()), None)
    if csc is not None:
        res = subprocess.run(
            [str(csc), "/nologo", "/optimize+", f"/out:{exe_path}", str(cs_path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res.returncode == 0, f"csc.exe failed: {res.stdout} {res.stderr}"
        return exe_path.read_bytes()

    ps = shutil.which("powershell")
    if ps is None:
        pytest.skip("Neither csc.exe nor Windows PowerShell available to build test PE binary")
    res = subprocess.run(
        [
            ps,
            "-NoProfile",
            "-Command",
            f"Add-Type -Path '{cs_path}' -OutputAssembly '{exe_path}' -OutputType ConsoleApplication",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"Add-Type failed: {res.stdout} {res.stderr}"
    return exe_path.read_bytes()


def test_fetch_ripgrep_ps1_atomic_replacement_on_existing_destination(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows-only fetch-ripgrep.ps1 atomic PE replacement test")
    shells = _available_powershell_shells()
    if not shells:
        pytest.skip("PowerShell not available on PATH")

    canonical = f"ripgrep-{RIPGREP_VERSION}-x86_64-pc-windows-msvc/rg.exe"
    rg_v1 = _build_fake_windows_rg_exe(tmp_path / "build_v1", f"ripgrep {RIPGREP_VERSION} (fake-v1)")
    rg_v2 = _build_fake_windows_rg_exe(tmp_path / "build_v2", f"ripgrep {RIPGREP_VERSION} (fake-v2)")
    assert rg_v1 != rg_v2

    zip_v1 = _build_zip([(canonical, rg_v1, None)])
    zip_v2 = _build_zip([(canonical, rg_v2, None)])
    sha_v1 = _sha256(zip_v1)
    sha_v2 = _sha256(zip_v2)

    srv = _LocalArchiveServer({"/v1.zip": zip_v1, "/v2.zip": zip_v2})
    try:
        for idx, shell in enumerate(shells):
            repo = tmp_path / f"ps1_replace_{idx}"
            vdir = repo / "packaging" / "vendor" / "ripgrep"
            rg_path = vdir / "rg.exe"
            ver_path = vdir / ".version"

            # 1. Clean initial install
            script_v1 = _prepare_ps1_copy(repo, f"{srv.base_url}/v1.zip", sha=sha_v1)
            r1 = subprocess.run(
                [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_v1)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert r1.returncode == 0, f"{shell} initial install failed: {r1.stdout}\n{r1.stderr}"
            assert rg_path.read_bytes() == rg_v1
            assert ver_path.read_text(encoding="ascii").strip() == f"{RIPGREP_VERSION} {sha_v1} {_sha256(rg_v1)}"
            hits_after_install = srv.hits["/v1.zip"]

            # 2. Valid cache hit -> must not redownload
            r_hit = subprocess.run(
                [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_v1)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert r_hit.returncode == 0, f"{shell} cache hit failed: {r_hit.stdout}\n{r_hit.stderr}"
            assert srv.hits["/v1.zip"] == hits_after_install

            # 3. -Force over existing rg.exe and .version (replaces with v2 atomically)
            script_v2 = _prepare_ps1_copy(repo, f"{srv.base_url}/v2.zip", sha=sha_v2)
            r_force = subprocess.run(
                [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_v2), "-Force"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert r_force.returncode == 0, f"{shell} -Force failed: {r_force.stdout}\n{r_force.stderr}"
            assert rg_path.read_bytes() == rg_v2
            assert ver_path.read_text(encoding="ascii").strip() == f"{RIPGREP_VERSION} {sha_v2} {_sha256(rg_v2)}"
            assert not any(".tmp." in p.name for p in vdir.iterdir())

            # 4. Corrupt cached rg.exe recovery over existing destination
            rg_path.write_bytes(b"NOT_A_VALID_PE_BINARY")
            r_corrupt = subprocess.run(
                [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_v2)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert r_corrupt.returncode == 0, f"{shell} corrupt recovery failed: {r_corrupt.stdout}\n{r_corrupt.stderr}"
            assert rg_path.read_bytes() == rg_v2
            assert ver_path.read_text(encoding="ascii").strip() == f"{RIPGREP_VERSION} {sha_v2} {_sha256(rg_v2)}"
            assert not any(".tmp." in p.name for p in vdir.iterdir())

            # 5. Legacy 2-field .version upgrade over existing destination
            ver_path.write_text(f"{RIPGREP_VERSION} {sha_v2}", encoding="ascii")
            r_upgrade = subprocess.run(
                [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_v2)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            assert r_upgrade.returncode == 0, f"{shell} .version upgrade failed: {r_upgrade.stdout}\n{r_upgrade.stderr}"
            assert rg_path.read_bytes() == rg_v2
            assert ver_path.read_text(encoding="ascii").strip() == f"{RIPGREP_VERSION} {sha_v2} {_sha256(rg_v2)}"
            assert not any(".tmp." in p.name for p in vdir.iterdir())

            # 6. ReadOnly existing destination replaced cleanly with -Force (switching back to v1)
            script_v1_again = _prepare_ps1_copy(repo, f"{srv.base_url}/v1.zip", sha=sha_v1)
            os.chmod(rg_path, 0o444)
            try:
                r_ro = subprocess.run(
                    [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_v1_again), "-Force"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                assert r_ro.returncode == 0, f"{shell} readonly -Force failed: {r_ro.stdout}\n{r_ro.stderr}"
                assert rg_path.read_bytes() == rg_v1
                assert ver_path.read_text(encoding="ascii").strip() == f"{RIPGREP_VERSION} {sha_v1} {_sha256(rg_v1)}"
            finally:
                if rg_path.exists():
                    os.chmod(rg_path, 0o666)
    finally:
        srv.close()


def test_fetch_ripgrep_ps1_verifies_sha256_without_utility_module_and_fails_closed(tmp_path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows-only fetch-ripgrep.ps1 SHA-256 test")
    shells = _available_powershell_shells()
    if not shells:
        pytest.skip("PowerShell not available on PATH")

    canonical = f"ripgrep-{RIPGREP_VERSION}-x86_64-pc-windows-msvc/rg.exe"
    rg_bin = _build_fake_windows_rg_exe(tmp_path / "build_ok", f"ripgrep {RIPGREP_VERSION} (fake-dotnet-sha)")
    zip_ok = _build_zip([(canonical, rg_bin, None)])
    sha_ok = _sha256(zip_ok)

    empty_modules = tmp_path / "empty-psmodules"
    empty_modules.mkdir()
    isolated_env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    isolated_env["PSModulePath"] = str(empty_modules)

    srv = _LocalArchiveServer({"/ok.zip": zip_ok})
    try:
        shell = shells[0]
        # 1. Succeeds with isolated PSModulePath (no Microsoft.PowerShell.Utility dependency)
        repo_ok = tmp_path / "repo_ok"
        script_ok = _prepare_ps1_copy(repo_ok, f"{srv.base_url}/ok.zip", sha=sha_ok)
        res_ok = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_ok)],
            env=isolated_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res_ok.returncode == 0, f"{shell} failed with isolated PSModulePath: {res_ok.stdout}\n{res_ok.stderr}"
        assert (repo_ok / "packaging" / "vendor" / "ripgrep" / "rg.exe").read_bytes() == rg_bin

        # 2. Fails closed on SHA-256 mismatch and writes nothing
        repo_bad = tmp_path / "repo_bad"
        script_bad = _prepare_ps1_copy(repo_bad, f"{srv.base_url}/ok.zip", sha="0" * 64)
        res_bad = subprocess.run(
            [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_bad)],
            env=isolated_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res_bad.returncode != 0
        assert "SHA-256 mismatch" in (res_bad.stdout + res_bad.stderr)
        assert not (repo_bad / "packaging" / "vendor" / "ripgrep" / "rg.exe").exists()
    finally:
        srv.close()
