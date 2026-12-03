from __future__ import annotations

import io
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from agentos.bootstrap.production import (
    DependencyProbe,
    ProductionSettings,
    compose_production_services,
    create_production_app,
)
from agentos.installation.paths import OrinPaths
from agentos.installation.profile import RuntimeProfile
from agentos.launcher import internal as internal_module
from agentos.launcher import supervisor as supervisor_module
from agentos.launcher.ui import Console
from agentos.launcher.environment import RuntimeEnvironment
from agentos.launcher.probes import ProbeResult
from agentos.launcher.supervisor import Supervisor
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine
from agentos.workers.publisher import run_worker_loop
from agentos.workers.scheduler import run_scheduler_loop


def test_worker_and_scheduler_loops_stop_cooperatively_under_half_second(tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'coop.db').as_posix()}"
    engine = create_local_engine(db_url)
    metadata.create_all(engine)
    try:
        # 1. Scheduler cooperative stop
        sched_stop = threading.Event()
        sched_thread = threading.Thread(
            target=run_scheduler_loop,
            args=(sched_stop,),
            kwargs={"engine": engine, "configure_logging": False, "poll_seconds": 5.0},
            daemon=True,
        )
        sched_thread.start()
        time.sleep(0.05)
        t0 = time.monotonic()
        sched_stop.set()
        sched_thread.join(timeout=1.0)
        assert not sched_thread.is_alive()
        assert (time.monotonic() - t0) < 0.5

        # 2. Worker cooperative stop with fake lightweight ChatWorker
        class _FakeStore:
            def heartbeat(self, _name: str) -> None:
                return None

            def pending(self) -> list[str]:
                return []

        class _FakeWorker:
            store = _FakeStore()

            def sweep_exited_processes(self) -> None:
                return None

            def close(self) -> None:
                return None

        worker_stop = threading.Event()
        worker_thread = threading.Thread(
            target=run_worker_loop,
            args=(worker_stop,),
            kwargs={
                "engine": engine,
                "install_signals": False,
                "configure_logging": False,
                "poll_seconds": 5.0,
                "worker_factory": lambda engine=None: _FakeWorker(),
            },
            daemon=True,
        )
        worker_thread.start()
        time.sleep(0.05)
        t1 = time.monotonic()
        worker_stop.set()
        worker_thread.join(timeout=1.0)
        assert not worker_thread.is_alive()
        assert (time.monotonic() - t1) < 0.5
    finally:
        engine.dispose()


def test_run_combined_creates_single_sqlite_engine_without_importing_asgi_and_degrades_readyz(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'combined.db').as_posix()}"
    web_dist = tmp_path / "web-dist"
    (web_dist / "assets").mkdir(parents=True)
    (web_dist / "index.html").write_text("<div id='root'></div>", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setenv("LOCALHOST_TRUST_ENABLED", "true")
    monkeypatch.setenv("WEB_DIST_DIR", str(web_dist))
    monkeypatch.delitem(sys.modules, "agentos.api.asgi", raising=False)

    created_engines: list[sa.Engine] = []
    real_create = create_local_engine

    def _counting_create(url: str, *args, **kwargs):
        eng = real_create(url, *args, **kwargs)
        metadata.create_all(eng)
        created_engines.append(eng)
        return eng

    monkeypatch.setattr("agentos.persistence.sqlite.create_local_engine", _counting_create)

    worker_engines: list[object] = []
    scheduler_engines: list[object] = []
    crash_counter = {"count": 0}
    exhausted_event = threading.Event()

    def _crashing_worker(stop_event: threading.Event, *, engine: object) -> None:
        worker_engines.append(engine)
        crash_counter["count"] += 1
        if crash_counter["count"] >= 3:
            exhausted_event.set()
        raise RuntimeError("simulated permanent worker failure")

    def _idle_scheduler(stop_event: threading.Event, *, engine: object) -> None:
        scheduler_engines.append(engine)
        stop_event.wait(5.0)

    captured_readyz: list[int] = []
    passed_targets: list[object] = []

    def _fake_uvicorn(app_obj: object, **kwargs) -> None:
        passed_targets.append(app_obj)
        assert not isinstance(app_obj, str), "run_combined must pass the FastAPI app object, not 'agentos.api.asgi:app'"
        assert exhausted_event.wait(timeout=3.0), "worker thread should exhaust 3 restarts"
        # Wait briefly for supervisor to mark health_state['worker'] = False
        time.sleep(0.05)
        with TestClient(app_obj) as client:  # type: ignore[arg-type]
            resp = client.get("/readyz")
            captured_readyz.append(resp.status_code)

    rc = internal_module.run_combined(
        uvicorn_runner=_fake_uvicorn,
        worker_loop=_crashing_worker,
        scheduler_loop=_idle_scheduler,
        max_thread_restarts=3,
        restart_backoff_seconds=0.01,
    )
    assert rc == 0
    # Exactly ONE SQLite engine was created and shared across API + worker + scheduler
    assert len(created_engines) == 1
    assert all(e is created_engines[0] for e in worker_engines)
    assert all(e is created_engines[0] for e in scheduler_engines)
    # agentos.api.asgi was NEVER imported
    assert "agentos.api.asgi" not in sys.modules
    # /readyz degraded to HTTP 503 once worker thread exhausted 3 restarts
    assert captured_readyz == [503]


def test_dependency_probe_extra_checks_toggle_readyz(tmp_path: Path) -> None:
    db_url = f"sqlite+pysqlite:///{(tmp_path / 'probe.db').as_posix()}"
    engine = create_local_engine(db_url)
    metadata.create_all(engine)
    try:
        flag = {"healthy": True}
        settings = ProductionSettings(DATABASE_URL=db_url)
        services = compose_production_services(engine, localhost_trust_enabled=True)
        probe = DependencyProbe.from_engine(engine, extra_checks=(lambda: flag["healthy"],))
        app = create_production_app(settings, services=services, probe=probe)
        with TestClient(app) as client:
            assert client.get("/readyz").status_code == 200
            flag["healthy"] = False
            assert client.get("/readyz").status_code == 503
    finally:
        engine.dispose()


def test_supervisor_spawns_combined_in_single_process_mode_vs_three_processes_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _run_steps(env_values: dict[str, str]) -> list[str]:
        paths = OrinPaths(
            tmp_path / "cfg",
            tmp_path / "data",
            tmp_path / "logs",
            tmp_path / "cache",
            tmp_path / "run",
        ).ensure()
        sup = Supervisor(
            paths=paths,
            profile=RuntimeProfile("installed", tmp_path / "install", "1.0.0", None),
            console=Console(io.StringIO(), colour=False),
        )
        sup.environment = RuntimeEnvironment(env_values, (), None)
        spawned: list[str] = []

        def _fake_spawn(service: str, *, replace_at=None):
            spawned.append(service)
            child = SimpleNamespace(name=service, exited=lambda: None, log_path=paths.service_log(service), tail=lambda: "")
            sup.children.append(child)  # type: ignore[arg-type]
            return child

        monkeypatch.setattr(sup, "_spawn", _fake_spawn)
        monkeypatch.setattr(supervisor_module, "http_probe", lambda *a, **kw: ProbeResult(True, "ok"))
        monkeypatch.setattr(supervisor_module, "heartbeat_probe", lambda *a, **kw: ProbeResult(True, "ok"))
        sup._step_backend()
        sup._step_workers()
        return spawned

    default_spawned = _run_steps({"DATABASE_URL": "sqlite:///orin.db"})
    assert default_spawned == ["backend", "worker", "scheduler"]

    single_spawned = _run_steps({"DATABASE_URL": "sqlite:///orin.db", "ORIN_SINGLE_PROCESS": "1"})
    assert single_spawned == ["combined"]
