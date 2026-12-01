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

SERVICES = ("backend", "worker", "scheduler", "voice-sidecar")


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


_RUNNERS = {
    "backend": run_backend,
    "worker": run_worker,
    "scheduler": run_scheduler,
    "voice-sidecar": run_voice_sidecar,
    "orin-voice-sidecar": run_voice_sidecar,
}


def run_backend_self_check() -> int:
    """Fast isolated startup validation for ``orin internal-service backend --self-check`` (R-29).

    Verifies critical runtime modules import cleanly and that ``create_production_app``
    serves ``/healthz`` and ``/readyz`` against an isolated temporary SQLite database.
    """
    import importlib
    from pathlib import Path
    import tempfile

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

        with tempfile.TemporaryDirectory(prefix="orin-self-check-") as tmp:
            db_url = f"sqlite+pysqlite:///{(Path(tmp) / 'selfcheck.db').as_posix()}"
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


__all__ = ["SERVICES", "run_backend_self_check", "run_service", "run_voice_sidecar"]
