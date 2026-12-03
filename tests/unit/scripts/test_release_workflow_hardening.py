"""Static structural hardening checks for .github/workflows/release.yml and ci.yml (Onda 2 / R-28, R-29)."""
from __future__ import annotations

from pathlib import Path
import re

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
_SHA_ACTION_RE = re.compile(r"^[^@]+@[0-9a-f]{40}$")


def _load_workflow(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _all_uses(workflow: dict) -> list[str]:
    uses: list[str] = []
    for job in (workflow.get("jobs") or {}).values():
        for step in job.get("steps") or []:
            if isinstance(step, dict) and "uses" in step:
                uses.append(str(step["uses"]).strip())
    return uses


def test_release_workflow_permissions_gate_environment_pinning_and_signing() -> None:
    raw = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    wf = _load_workflow(RELEASE_WORKFLOW)

    # Top-level least privilege
    assert wf.get("permissions") == {"contents": "read"}

    # workflow_dispatch inputs (note: PyYAML loads `on:` as True key in YAML 1.1)
    triggers = wf.get("on") or wf.get(True)
    assert isinstance(triggers, dict)
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert "version" in inputs
    assert "skip_ci_gate" in inputs
    assert "skip_ci_gate_reason" in inputs

    jobs = wf["jobs"]
    assert "ci-gate" in jobs
    assert jobs["ci-gate"]["permissions"] == {
        "contents": "read",
        "checks": "read",
        "actions": "read",
    }

    # Build jobs depend on ci-gate, skip the unit suite only when ci-gate verified a green
    # ci.yml (never when the gate was bypassed), and run smoke_bundle.py
    tests_run_when_gate_bypassed = "${{ (github.event_name == 'workflow_dispatch' && inputs.skip_ci_gate) && '0' || '1' }}"
    skip_env = {"build-windows": "ORIN_RELEASE_SKIP_TESTS", "build-linux": "SKIP_TESTS"}
    for build_job in ("build-windows", "build-linux"):
        needs = jobs[build_job]["needs"]
        assert "ci-gate" in needs
        runs = "\n".join(str(step.get("run", "")) for step in jobs[build_job]["steps"])
        assert "SKIP_TESTS=1" not in runs
        assert "smoke_bundle.py" in runs
        build_step = next(step for step in jobs[build_job]["steps"] if "Build packaged" in str(step.get("name", "")))
        assert build_step["env"][skip_env[build_job]] == tests_run_when_gate_bypassed
    windows_build = next(step for step in jobs["build-windows"]["steps"] if "Build packaged" in str(step.get("name", "")))
    assert "if ($env:ORIN_RELEASE_SKIP_TESTS -eq '1')" in windows_build["run"]

    # Publish job uses release environment, contents: write, setup-uv, cryptography signing and release notes
    publish = jobs["publish"]
    assert publish["environment"] == "release"
    assert publish["permissions"] == {"contents": "write"}
    publish_uses = [str(step.get("uses", "")) for step in publish["steps"] if "uses" in step]
    assert any(item.startswith("astral-sh/setup-uv@") for item in publish_uses)
    publish_runs = "\n".join(str(step.get("run", "")) for step in publish["steps"])
    assert "uv run --with cryptography python scripts/sign_release.py" in publish_runs
    assert "--notes-file dist/release-notes.md" in publish_runs
    assert "release.json.sig" in publish_runs

    # Every action in release.yml is pinned to a full 40-char commit SHA
    uses_list = _all_uses(wf)
    assert len(uses_list) >= 10
    for ref in uses_list:
        assert _SHA_ACTION_RE.fullmatch(ref), f"Action not pinned to 40-char SHA: {ref}"

    assert "SKIP_TESTS=1" not in raw


def test_ci_workflow_verifies_version_alignment() -> None:
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    assert "Verify version alignment across manifests" in raw
    assert "desktop/package.json" in raw
    assert "src/agentos/version.py" in raw
