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

    # resolve-version checks all manifests including uv.lock and mobile
    resolve_runs = "\n".join(str(step.get("run", "")) for step in jobs["resolve-version"]["steps"])
    assert "uv.lock" in resolve_runs
    assert "tomllib" in resolve_runs
    assert "mobile/package.json" in resolve_runs
    assert "mobile/app.json" in resolve_runs

    # Android build job depends on ci-gate, uses release environment, validates all 4 keystore secrets,
    # verifies APKs with apksigner, and cleans up the temporary keystore unconditionally.
    assert "build-android" in jobs
    build_android = jobs["build-android"]
    assert "ci-gate" in build_android["needs"]
    assert "resolve-version" in build_android["needs"]
    assert build_android["environment"] == "release"
    assert build_android["permissions"] == {"contents": "read"}
    android_steps = build_android["steps"]
    android_runs = "\n".join(str(step.get("run", "")) for step in android_steps)
    android_step_envs = "\n".join(
        f"{k}={v}"
        for step in android_steps
        for k, v in (step.get("env") or {}).items()
    )
    for secret_name in (
        "ORIN_ANDROID_KEYSTORE_BASE64",
        "ORIN_ANDROID_KEYSTORE_PASSWORD",
        "ORIN_ANDROID_KEY_ALIAS",
        "ORIN_ANDROID_KEY_PASSWORD",
    ):
        assert secret_name in android_runs
        assert f"secrets.{secret_name}" in android_step_envs
    assert "apksigner" in android_runs
    assert "verify" in android_runs
    cleanup_steps = [
        step
        for step in android_steps
        if str(step.get("if", "")).strip() == "always()"
        and "orin-release.keystore" in str(step.get("run", ""))
    ]
    assert len(cleanup_steps) >= 1, "build-android must clean up the temporary keystore with if: always()"

    # Publish job uses release environment, contents: write, setup-uv, cryptography signing and release notes
    publish = jobs["publish"]
    assert "build-android" in publish["needs"]
    assert publish["environment"] == "release"
    assert publish["permissions"] == {"contents": "write"}
    publish_uses = [str(step.get("uses", "")) for step in publish["steps"] if "uses" in step]
    assert any(item.startswith("astral-sh/setup-uv@") for item in publish_uses)
    publish_runs = "\n".join(str(step.get("run", "")) for step in publish["steps"])
    assert "scripts/merge_release_manifest.py" in publish_runs
    assert "--android" in publish_runs
    assert "uv run --with cryptography python scripts/sign_release.py" in publish_runs
    assert "--notes-file dist/release-notes.md" in publish_runs
    assert "release.json.sig" in publish_runs
    assert "arm64-v8a.apk" in publish_runs
    assert "arm64-v8a.apk.sig" in publish_runs
    assert "universal.apk" in publish_runs
    assert "universal.apk.sig" in publish_runs
    merge_idx = publish_runs.index("scripts/merge_release_manifest.py")
    sign_idx = publish_runs.index("scripts/sign_release.py")
    publish_idx = publish_runs.index("gh release create")
    assert merge_idx < sign_idx < publish_idx

    # Every action in release.yml is pinned to a full 40-char commit SHA
    uses_list = _all_uses(wf)
    assert len(uses_list) >= 13
    for ref in uses_list:
        assert _SHA_ACTION_RE.fullmatch(ref), f"Action not pinned to 40-char SHA: {ref}"

    assert "SKIP_TESTS=1" not in raw


def test_ci_workflow_verifies_version_alignment() -> None:
    raw = CI_WORKFLOW.read_text(encoding="utf-8")
    wf = _load_workflow(CI_WORKFLOW)
    assert "Verify version alignment across manifests" in raw
    assert "desktop/package.json" in raw
    assert "src/agentos/version.py" in raw
    assert "uv.lock" in raw
    assert "mobile/package.json" in raw
    assert "mobile/app.json" in raw
    jobs = wf["jobs"]
    assert "mobile" in jobs
    mobile_runs = "\n".join(str(step.get("run", "")) for step in jobs["mobile"]["steps"])
    assert "npm --prefix mobile ci" in mobile_runs
    assert "npm --prefix mobile run typecheck" in mobile_runs
    assert "npm --prefix mobile run lint" in mobile_runs
    assert "npm --prefix mobile test" in mobile_runs
