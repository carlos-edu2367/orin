from __future__ import annotations

from pathlib import Path
import importlib.util

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_script(name: str):
    path = REPO_ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(name.replace(".py", ""), path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_check_ruff_baseline_detects_new_regressions_and_allows_existing_or_fewer() -> None:
    mod = _load_script("check_ruff_baseline.py")
    baseline = {"src/foo.py::F401": 2}
    assert mod.compare_against_baseline({"src/foo.py::F401": 2}, baseline) == []
    assert mod.compare_against_baseline({"src/foo.py::F401": 1}, baseline) == []
    assert mod.compare_against_baseline({"src/foo.py::F401": 3}, baseline) == [("src/foo.py::F401", 2, 3)]
    assert mod.compare_against_baseline({"src/bar.py::B006": 1}, baseline) == [("src/bar.py::B006", 0, 1)]


def test_check_test_floor_respects_windows_and_ubuntu_thresholds(tmp_path: Path) -> None:
    mod = _load_script("check_test_floor.py")
    ok_win, floor_win = mod.check_floor(1100, os_key="windows")
    ok_lin, floor_lin = mod.check_floor(910, os_key="ubuntu")
    fail_win, _ = mod.check_floor(floor_win - 1, os_key="windows")
    fail_lin, _ = mod.check_floor(floor_lin - 1, os_key="ubuntu")
    assert ok_win is True
    assert ok_lin is True
    assert fail_win is False
    assert fail_lin is False
    assert floor_win > floor_lin

    xml = tmp_path / "junit.xml"
    xml.write_text(
        '<testsuites><testsuite tests="1000" skipped="20" failures="0" errors="0"/></testsuites>',
        encoding="utf-8",
    )
    passed, skipped, failed = mod.count_executed_from_junit(xml)
    assert (passed, skipped, failed) == (980, 20, 0)


def test_agents_md_and_claude_md_contracts() -> None:
    agents = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8").splitlines()
    claude = (REPO_ROOT / "CLAUDE.md").read_text(encoding="utf-8").strip()
    assert 5 <= len(agents) <= 40
    assert claude == "@AGENTS.md"


def test_ci_workflow_has_no_npm_cmd_and_runs_frontend_desktop_ruff_and_test_floor() -> None:
    raw = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "npm.cmd" not in raw
    assert "check_ruff_baseline.py" in raw
    assert "check_test_floor.py" in raw
    assert "run typecheck" in raw
    wf = yaml.safe_load(raw)
    assert set(wf["jobs"]["frontend"]["strategy"]["matrix"]["os"]) == {"windows-latest", "ubuntu-latest"}
    assert "desktop" in wf["jobs"]
    assert wf["jobs"]["frontend-e2e"]["runs-on"] == "windows-latest"


def test_release_workflow_and_windows_build_signing_order() -> None:
    release_raw = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "ORIN_CODESIGN_PFX_PATH" not in release_raw
    assert "ORIN_CODESIGN_PFX_BASE64" in release_raw
    assert release_raw.index("ORIN_CODESIGN_PFX_BASE64") < release_raw.index("build-windows.ps1")

    build_win = (REPO_ROOT / "scripts" / "build-windows.ps1").read_text(encoding="utf-8")
    idx_sign_orin = build_win.index("orin.exe")
    idx_build_dir = build_win.index("build:dir")
    idx_sign_desktop = build_win.index("Orin Desktop.exe")
    idx_package = build_win.index("package-release.ps1")
    assert idx_sign_orin < idx_build_dir < idx_sign_desktop < idx_package

    sign_ps1 = (REPO_ROOT / "scripts" / "sign-windows-binary.ps1").read_text(encoding="utf-8")
    assert "signtool verify /pa /all /tw" in sign_ps1 or "verify /pa /all /tw" in sign_ps1
