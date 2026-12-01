"""Onda 2 (R-33): HTTP routes and settings policy for autoDream memory consolidation."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from agentos.api import (
    ApiServices,
    AuthenticatedPrincipal,
    InMemoryClientEventStream,
    InMemorySecurityService,
    create_app,
)
from agentos.memory.consolidation import ConsolidationState
from agentos.settings.loader import load_effective_settings
from agentos.settings.paths import orin_user_dir

AUTH_U1 = {"Authorization": "Bearer pat-u1"}


def _mut_headers(key: str) -> dict[str, str]:
    return {"Authorization": "Bearer pat-u1", "Idempotency-Key": key}


def _build_app(
    tmp_path: Path,
    *,
    state: ConsolidationState,
    runner: Any = None,
) -> TestClient:
    security = InMemorySecurityService()
    security.add_pat("pat-u1", AuthenticatedPrincipal("user-1", "cred-1", frozenset({"api"})))
    services = ApiServices(
        security=security,
        events=InMemoryClientEventStream(),
    )
    services.workspace_root = tmp_path  # type: ignore[attr-defined]
    services.memory_consolidation_state = state  # type: ignore[attr-defined]
    if runner is not None:
        services.memory_consolidation_runner = runner  # type: ignore[attr-defined]
    app = create_app(services)
    return TestClient(app)


def test_auto_dream_enabled_is_blocked_in_project_settings(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ORIN_HOME", str(tmp_path / "home"))
    proj_dir = tmp_path / "repo" / ".orin"
    proj_dir.mkdir(parents=True)
    (proj_dir / "settings.json").write_text(json.dumps({"autoDreamEnabled": True}), encoding="utf-8")

    effective = load_effective_settings(tmp_path / "repo", trusted=True)
    assert effective.get("autoDreamEnabled", False) is False


def test_memory_consolidation_routes_async_202_idempotency_409_422_and_failure(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("ORIN_HOME", str(tmp_path / "home"))
    state = ConsolidationState(tmp_path / "autodream.json")

    # 1) Without runner or conversations -> 422
    client_empty = _build_app(tmp_path, state=state)
    res_status = client_empty.get("/v1/memory/consolidate/status", headers=AUTH_U1)
    assert res_status.status_code == 200
    body = res_status.json()
    assert body["enabled"] is False
    assert body["auto_memory_enabled"] is True
    assert body["status"] == "idle"

    res_422 = client_empty.post("/v1/memory/consolidate", headers=_mut_headers("k-422"))
    assert res_422.status_code == 422

    # 2) autoMemoryEnabled=False -> 409
    user_settings_path = orin_user_dir() / "settings.json"
    user_settings_path.parent.mkdir(parents=True, exist_ok=True)
    user_settings_path.write_text(json.dumps({"autoMemoryEnabled": False}), encoding="utf-8")
    res_409 = client_empty.post("/v1/memory/consolidate", headers=_mut_headers("k-409"))
    assert res_409.status_code == 409

    # Re-enable autoMemoryEnabled
    user_settings_path.write_text(json.dumps({"autoMemoryEnabled": True}), encoding="utf-8")

    # 3) Async HTTP 202 + in-flight idempotency + completion polling
    gate = threading.Event()
    started = threading.Event()

    def _runner(user_id: str) -> dict[str, int]:
        started.set()
        gate.wait(timeout=5.0)
        return {"memories_proposed": 3, "skills_proposed": 1}

    client = _build_app(tmp_path, state=state, runner=_runner)
    r1 = client.post("/v1/memory/consolidate", headers=_mut_headers("k-run-1"))
    assert r1.status_code == 202
    assert r1.json()["accepted"] is True
    assert r1.json()["already_running"] is False
    assert r1.json()["status"] == "running"
    assert started.wait(timeout=3.0)

    # Concurrent second trigger while running -> 202 idempotent
    r2 = client.post("/v1/memory/consolidate", headers=_mut_headers("k-run-2"))
    assert r2.status_code == 202
    assert r2.json()["accepted"] is True
    assert r2.json()["already_running"] is True

    gate.set()
    deadline = time.monotonic() + 5.0
    final_status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        final_status = client.get("/v1/memory/consolidate/status", headers=AUTH_U1).json()
        if final_status["status"] == "succeeded":
            break
        time.sleep(0.05)

    assert final_status["status"] == "succeeded"
    assert final_status["last_memories_proposed"] == 3
    assert final_status["last_skills_proposed"] == 1
    assert final_status["last_trigger_source"] == "manual"
    assert final_status["last_run_at"] is not None

    # 4) Failure preserves previous last_run_at and records last_error
    prev_last_run = final_status["last_run_at"]

    def _failing_runner(user_id: str) -> dict[str, int]:
        raise RuntimeError("provider timeout 504")

    client_fail = _build_app(tmp_path, state=state, runner=_failing_runner)
    r3 = client_fail.post("/v1/memory/consolidate", headers=_mut_headers("k-fail-1"))
    assert r3.status_code == 202

    deadline = time.monotonic() + 5.0
    failed_status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        failed_status = client_fail.get("/v1/memory/consolidate/status", headers=AUTH_U1).json()
        if failed_status["status"] == "failed":
            break
        time.sleep(0.05)

    assert failed_status["status"] == "failed"
    assert "provider timeout 504" in str(failed_status["last_error"])
    assert failed_status["last_run_at"] == prev_last_run
