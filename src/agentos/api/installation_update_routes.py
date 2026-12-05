"""Out-of-process prepared update activation route for Web/Desktop self-updates."""
from __future__ import annotations

from typing import Callable

from fastapi import Depends, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from .security import AuthenticatedPrincipal


def register_installation_update_routes(
    app: FastAPI,
    services,
    principal_for: Callable[..., AuthenticatedPrincipal],
    *,
    require_ui_updater: Callable[[], None],
    idempotency: Callable[[Request], None],
    runtime_profile_fn: Callable[[], object],
    error_response: Callable[..., JSONResponse],
) -> None:
    @app.post("/v1/installation/update/apply", dependencies=[Depends(require_ui_updater)])
    async def apply_prepared_update(request: Request) -> JSONResponse:
        """Schedule an out-of-process apply + restart for an already prepared update."""
        def _sync() -> JSONResponse:
            from agentos.installation import orin_paths
            from agentos.installation.updater import Updater
            from agentos.installation.versions import installation_root
            from agentos.launcher.cli import _spawn_detached_apply

            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="installation.configure",
                resource_id=None,
                purpose="installation.update.apply",
            )
            idempotency(request)
            profile = runtime_profile_fn()
            root = installation_root(profile)  # type: ignore[arg-type]
            if getattr(profile, "is_development", False) or root is None:
                return error_response(409, "CONFLICT", "update_unavailable_in_dev", retryable=False)

            updater = Updater(versions_root=root, current_version=getattr(profile, "version", "0.0.0"))
            prepared = updater.prepared_release()
            if prepared is None:
                return error_response(409, "CONFLICT", "update_not_prepared", retryable=False)

            paths = orin_paths()
            argv = [*profile.launcher_command(), "update", "--apply", "--restart", "--detach"]  # type: ignore[attr-defined]
            _spawn_detached_apply(argv, lock_path=paths.run / "update-apply.lock")
            return JSONResponse(
                {
                    "scheduled": True,
                    "target_version": prepared.version,
                    "command": argv,
                },
                status_code=202,
            )

        return await run_in_threadpool(_sync)


__all__ = ["register_installation_update_routes"]
