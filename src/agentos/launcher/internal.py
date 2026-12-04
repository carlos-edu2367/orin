"""The service side of the multi-call binary.

``orin internal-service backend`` and friends are how the supervisor starts the
runtime. They are hidden verbs, not public commands: the contract is between the
launcher and itself, which is exactly what lets the same code be a console script
today and a frozen ``orin.exe`` later without the supervisor changing at all.

Each function runs one service **in this process** and does not return until it
stops. Configuration arrives entirely through the inherited environment.
"""

from __future__ import annotations

import os
import sys

from .ports import DEFAULT_PORT

SERVICES = ("backend", "worker", "scheduler", "voice-sidecar", "combined")


def run_backend() -> int:
    """HTTP, SSE, and the built web interface. Never calls a provider."""
    import uvicorn

    from agentos.configuration.mode import RuntimeMode, current_mode

    host = os.getenv("ORIN_BACKEND_HOST", "127.0.0.1")
    port = int(os.getenv("ORIN_BACKEND_PORT", str(DEFAULT_PORT)))
    trusted = os.getenv("ORIN_TRUSTED_PROXIES", "").strip()
    # The local profile authenticates the loopback peer itself, so it never
    # trusts forwarded headers. A server behind a reverse proxy trusts them
    # only from the proxy addresses the operator listed.
    behind_proxy = current_mode() is RuntimeMode.SERVER and bool(trusted)
    uvicorn.run(
        "agentos.api.asgi:app",
        host=host,
        port=port,
        proxy_headers=behind_proxy,
        forwarded_allow_ips=trusted if behind_proxy else None,
        log_level=os.getenv("ORIN_LOG_LEVEL", "info"),
        access_log=os.getenv("ORIN_ACCESS_LOG", "").strip().lower() in {"1", "true", "yes"},
    )
    return 0


def run_worker() -> int:
    """Claims durable SQLite turns and runs the agent loop."""
    from agentos.workers.publisher import main

    try:
        main()
    except KeyboardInterrupt:
        return 0
    return 0


def run_scheduler() -> int:
    from agentos.workers.scheduler import main
    try:
        main()
    except KeyboardInterrupt:
        return 0
    return 0


def run_voice_sidecar() -> int:
    """Isolated local STT/TTS sidecar (orin-voice-sidecar) started on demand."""
    from agentos.live_voice.sidecar import main

    try:
        main()
    except KeyboardInterrupt:
        return 0
    return 0


def run_combined(
    *,
    uvicorn_runner: object | None = None,
    worker_loop: object | None = None,
    scheduler_loop: object | None = None,
    max_thread_restarts: int = 3,
    restart_backoff_seconds: float = 0.5,
) -> int:
    """Single-process opt-in runtime (ORIN_SINGLE_PROCESS=1, Etapa 3.23 / R-46).

    Runs API (Uvicorn), chat worker, and scheduler inside one process sharing ONE
    SQLite engine and the in-process ActivitySignalBus, without importing
    ``agentos.api.asgi`` (which would construct a second engine).
    """
    import logging
    import threading

    import uvicorn

    from agentos.bootstrap.production import (
        DependencyProbe,
        ProductionSettings,
        compose_production_services,
        create_production_app,
    )
    from agentos.configuration.mode import RuntimeMode, current_mode
    from agentos.persistence.sqlite import create_local_engine
    from agentos.workers.publisher import run_worker_loop
    from agentos.workers.scheduler import run_scheduler_loop

    logger = logging.getLogger("orin.combined")
    settings = ProductionSettings()
    shared_engine = create_local_engine(settings.DATABASE_URL)

    stop_event = threading.Event()
    health_lock = threading.Lock()
    health_state = {"worker": True, "scheduler": True}

    def threads_healthy() -> bool:
        with health_lock:
            return health_state["worker"] and health_state["scheduler"]

    def _supervise_thread(key: str, target_fn: object) -> None:
        restarts = 0
        while not stop_event.is_set():
            try:
                target_fn(stop_event, engine=shared_engine)  # type: ignore[operator]
                return
            except Exception:
                if stop_event.is_set():
                    return
                restarts += 1
                logger.exception(
                    "combined %s thread crashed (%d/%d)",
                    key,
                    restarts,
                    max_thread_restarts,
                )
                if restarts >= max(1, int(max_thread_restarts)):
                    with health_lock:
                        health_state[key] = False
                    logger.error(
                        "combined %s thread exhausted %d restarts; marking /readyz degraded",
                        key,
                        max_thread_restarts,
                    )
                    return
                if stop_event.wait(min(5.0, restart_backoff_seconds * restarts)):
                    return

    services_ref: dict[str, object] = {}

    w_fn = (
        worker_loop
        if callable(worker_loop)
        else lambda ev, *, engine: run_worker_loop(
            ev,
            engine=engine,
            install_signals=False,
            configure_logging=False,
        )
    )
    s_fn = (
        scheduler_loop
        if callable(scheduler_loop)
        else lambda ev, *, engine: run_scheduler_loop(
            ev,
            engine=engine,
            configure_logging=False,
            notification_router=getattr(services_ref.get("services"), "notification_router", None),
        )
    )

    worker_thread = threading.Thread(
        target=_supervise_thread,
        args=("worker", w_fn),
        name="orin-chat-worker",
        daemon=True,
    )
    scheduler_thread = threading.Thread(
        target=_supervise_thread,
        args=("scheduler", s_fn),
        name="orin-scheduler-worker",
        daemon=True,
    )

    try:
        services = compose_production_services(
            shared_engine,
            localhost_trust_enabled=settings.LOCALHOST_TRUST_ENABLED,
            activity_cursor_secret=(
                settings.AGENTOS_ACTIVITY_CURSOR_SECRET.get_secret_value()
                if settings.AGENTOS_ACTIVITY_CURSOR_SECRET
                else None
            ),
            mode=settings.ORIN_MODE,
            public_origin=settings.public_origin,
        )
        services_ref["services"] = services
        probe = DependencyProbe.from_engine(shared_engine, extra_checks=(threads_healthy,))
        app = create_production_app(settings, services=services, probe=probe)

        worker_thread.start()
        scheduler_thread.start()

        host = os.getenv("ORIN_BACKEND_HOST", "127.0.0.1")
        port = int(os.getenv("ORIN_BACKEND_PORT", str(DEFAULT_PORT)))
        trusted = os.getenv("ORIN_TRUSTED_PROXIES", "").strip()
        behind_proxy = current_mode() is RuntimeMode.SERVER and bool(trusted)
        runner = uvicorn_runner if callable(uvicorn_runner) else uvicorn.run
        runner(
            app,
            host=host,
            port=port,
            proxy_headers=behind_proxy,
            forwarded_allow_ips=trusted if behind_proxy else None,
            log_level=os.getenv("ORIN_LOG_LEVEL", "info"),
            access_log=os.getenv("ORIN_ACCESS_LOG", "").strip().lower() in {"1", "true", "yes"},
        )
    except KeyboardInterrupt:
        return 0
    finally:
        stop_event.set()
        for t in (worker_thread, scheduler_thread):
            if t.is_alive():
                t.join(timeout=10.0)
        try:
            shared_engine.dispose()
        except Exception:
            pass
    return 0


_RUNNERS = {
    "backend": run_backend,
    "worker": run_worker,
    "scheduler": run_scheduler,
    "voice-sidecar": run_voice_sidecar,
    "orin-voice-sidecar": run_voice_sidecar,
    "combined": run_combined,
}


def run_backend_self_check() -> int:
    """Fast isolated startup validation for ``orin internal-service backend --self-check`` (R-29).

    Verifies critical runtime modules import cleanly and that ``create_production_app``
    serves ``/healthz`` and ``/readyz`` against an isolated temporary SQLite database.
    """
    from pathlib import Path
    import secrets
    import tempfile

    # The updater and the release smoke run this with DATABASE_URL and
    # AGENTOS_PROVIDER_ENCRYPTION_KEY cleared, and importing agentos.api.asgi
    # builds the app (and reads the schema) from the environment: supply a
    # throwaway database and an ephemeral encryption key before that import,
    # then restore the caller's environment on exit.
    with tempfile.TemporaryDirectory(prefix="orin-self-check-", ignore_cleanup_errors=True) as tmp:
        db_url = f"sqlite+pysqlite:///{(Path(tmp) / 'selfcheck.db').as_posix()}"
        previous_url = os.environ.get("DATABASE_URL")
        previous_key = os.environ.get("AGENTOS_PROVIDER_ENCRYPTION_KEY")
        os.environ["DATABASE_URL"] = db_url
        os.environ["AGENTOS_PROVIDER_ENCRYPTION_KEY"] = secrets.token_urlsafe(32)
        try:
            return _backend_self_check_in(db_url)
        finally:
            asgi = sys.modules.get("agentos.api.asgi")
            asgi_engine = getattr(asgi, "engine", None)
            if asgi_engine is not None:
                asgi_engine.dispose()
            if previous_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = previous_url
            if previous_key is None:
                os.environ.pop("AGENTOS_PROVIDER_ENCRYPTION_KEY", None)
            else:
                os.environ["AGENTOS_PROVIDER_ENCRYPTION_KEY"] = previous_key


def _backend_self_check_in(db_url: str) -> int:
    import importlib

    try:
        from agentos.persistence.postgres.schema import metadata
        from agentos.persistence.sqlite import create_local_engine

        schema_engine = create_local_engine(db_url)
        try:
            metadata.create_all(schema_engine)
        finally:
            schema_engine.dispose()
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"self-check could not prepare its temporary database: {exc}\n")
        return 1

    for module_name in (
        "agentos.api.asgi",
        "agentos.workers.publisher",
        "agentos.workers.scheduler",
    ):
        try:
            importlib.import_module(module_name)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write(f"self-check import failed for {module_name}: {exc}\n")
            return 1

    try:
        from fastapi.testclient import TestClient
        from agentos.bootstrap.production import (
            DependencyProbe,
            ProductionSettings,
            compose_production_services,
            create_production_app,
        )
        from agentos.persistence.postgres.schema import metadata
        from agentos.persistence.sqlite import create_local_engine

        engine = create_local_engine(db_url)
        try:
            metadata.create_all(engine)
            settings = ProductionSettings(DATABASE_URL=db_url)
            services = compose_production_services(
                engine,
                localhost_trust_enabled=settings.LOCALHOST_TRUST_ENABLED,
                activity_cursor_secret=(
                    settings.AGENTOS_ACTIVITY_CURSOR_SECRET.get_secret_value()
                    if settings.AGENTOS_ACTIVITY_CURSOR_SECRET
                    else None
                ),
                mode=settings.ORIN_MODE,
                public_origin=settings.public_origin,
            )
            app = create_production_app(
                settings,
                services=services,
                probe=DependencyProbe.from_engine(engine),
            )
            with TestClient(app) as client:
                h = client.get("/healthz")
                r = client.get("/readyz")
                if h.status_code != 200 or r.status_code != 200:
                    sys.stderr.write(
                        f"self-check health endpoints failed: /healthz={h.status_code} /readyz={r.status_code}\n"
                    )
                    return 1
        finally:
            engine.dispose()
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"self-check backend verification failed: {exc}\n")
        return 1
    sys.stdout.write("backend self-check ok\n")
    return 0


def run_service(name: str, *, self_check: bool = False) -> int:
    if self_check:
        if name != "backend":
            sys.stderr.write(f"--self-check is only supported for 'backend', not '{name}'\n")
            return 2
        return run_backend_self_check()
    runner = _RUNNERS.get(name)
    if runner is None:
        sys.stderr.write(f"unknown service '{name}'; expected one of {', '.join(SERVICES)}\n")
        return 2
    return runner()


__all__ = ["SERVICES", "run_backend_self_check", "run_combined", "run_service", "run_voice_sidecar"]
