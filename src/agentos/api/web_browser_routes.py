"""API routes for user-configurable web search (R-38) and Playwright browser profiles (R-39)."""
from __future__ import annotations

from datetime import UTC, datetime
import os
from pathlib import Path
import shutil
from typing import Any, Callable, Literal

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agentos.agentic.web_search import DEFAULT_PROVIDER, PostgresWebSearchSettingsStore
from agentos.mcp.toolset import (
    PLAYWRIGHT_MCP_PACKAGE,
    browser_profiles_dir,
    is_browser_profile_locked,
    validate_browser_profile_id,
)
from agentos.settings.loader import load_effective_settings
from agentos.settings.paths import SettingsPaths
from agentos.settings.registry import resolve
from agentos.settings.writer import update_settings_file

from .security import AuthenticatedPrincipal, AuthorizationError


class WebSearchUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(default=DEFAULT_PROVIDER, min_length=1, max_length=32)
    enabled: bool = False
    api_key: str | None = Field(default=None, max_length=4096)


class BrowserProfileModePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["isolated", "persistent"]
    workspace_id: str | None = Field(default=None, max_length=255)


def _engine_for_services(services: Any):
    for attr in ("provider_configuration", "conversation_application", "mcp_service", "schedule_application"):
        port = getattr(services, attr, None)
        if port is None:
            continue
        store = getattr(port, "store", port)
        engine = getattr(store, "_engine", None) or getattr(port, "_engine", None)
        if engine is not None:
            return engine
    return getattr(services, "engine", None)


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for filename in files:
            try:
                total += (Path(root) / filename).stat().st_size
            except OSError:
                continue
    return total


def _read_browser_settings() -> tuple[Literal["isolated", "persistent"], list[str]]:
    effective = load_effective_settings(None)
    mode_val = resolve(effective, "browser.profileMode").value
    mode: Literal["isolated", "persistent"] = "persistent" if mode_val == "persistent" else "isolated"
    ws_val = resolve(effective, "browser.persistentWorkspaces").value
    workspaces = [str(item) for item in ws_val] if isinstance(ws_val, list) else []
    return mode, workspaces


def _write_browser_mode(mode: Literal["isolated", "persistent"], workspace_id: str | None) -> tuple[Literal["isolated", "persistent"], list[str]]:
    target = SettingsPaths(None).writable_file("user")

    def mutate(data: dict[str, Any]) -> None:
        browser = data.get("browser")
        if not isinstance(browser, dict):
            browser = {}
            data["browser"] = browser
        if workspace_id is not None and workspace_id.strip():
            ws = workspace_id.strip()
            existing = browser.get("persistentWorkspaces")
            current = [str(item) for item in existing if isinstance(item, str) and item.strip()] if isinstance(existing, list) else []
            if mode == "persistent":
                if ws not in current:
                    current.append(ws)
            else:
                current = [item for item in current if item != ws]
            browser["persistentWorkspaces"] = current
        else:
            browser["profileMode"] = mode

    update_settings_file(target, mutate)
    return _read_browser_settings()


def _list_user_profiles(user_id: str) -> dict[str, Any]:
    root = browser_profiles_dir(user_id)
    profiles: list[dict[str, Any]] = []
    if root.exists():
        for entry in sorted(root.iterdir(), key=lambda p: p.name):
            if not entry.is_dir():
                continue
            try:
                profile_id = validate_browser_profile_id(entry.name)
            except ValueError:
                continue
            try:
                stat = entry.stat()
                updated_at = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
            except OSError:
                updated_at = None
            profiles.append(
                {
                    "profile_id": profile_id,
                    "size_bytes": _dir_size_bytes(entry),
                    "updated_at": updated_at,
                    "locked": is_browser_profile_locked(user_id, profile_id),
                }
            )
    default_mode, persistent_workspaces = _read_browser_settings()
    return {
        "profiles": profiles,
        "playwright_package": PLAYWRIGHT_MCP_PACKAGE,
        "default_mode": default_mode,
        "persistent_workspaces": persistent_workspaces,
    }


def register_web_browser_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
    error_response: Callable[..., JSONResponse],
) -> None:
    def _web_search_store() -> PostgresWebSearchSettingsStore:
        engine = _engine_for_services(services)
        if engine is None:
            raise RuntimeError("web search storage is unavailable")
        return PostgresWebSearchSettingsStore(engine)

    def _settings_owner(
        request: Request,
        *,
        mutable: bool,
        purpose: str,
        require_host_folders: bool = False,
    ) -> AuthenticatedPrincipal:
        if require_host_folders:
            services.capabilities.require("host_folders")
        principal = principal_for(request, mutable=mutable)
        services.security.authorize(
            principal,
            action="settings.write" if mutable else "settings.read",
            resource_id=None,
            purpose=purpose,
        )
        rate_limit = getattr(services.security, "check_rate_limit", None)
        if callable(rate_limit):
            rate_limit(principal, action=purpose, origin=request.headers.get("origin"))
        if mutable and principal.credential_kind == "cli_token":
            raise AuthorizationError("orin code does not change settings through the interface's API")
        return principal

    def _host_browser_owner(request: Request, *, mutable: bool, purpose: str) -> AuthenticatedPrincipal:
        return _settings_owner(request, mutable=mutable, purpose=purpose, require_host_folders=True)

    @app.get("/v1/settings/web-search")
    async def get_web_search_settings(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = _settings_owner(request, mutable=False, purpose="web_search.read")
            store = _web_search_store()
            return JSONResponse(store.get_status(principal.user_id))

        return await run_in_threadpool(_sync)

    @app.put("/v1/settings/web-search")
    async def put_web_search_settings(request: Request, body: WebSearchUpdatePayload) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = _settings_owner(request, mutable=True, purpose="web_search.write")
            store = _web_search_store()
            try:
                payload = store.save(
                    principal.user_id,
                    provider=body.provider,
                    enabled=body.enabled,
                    api_key=body.api_key,
                )
            except ValueError as exc:
                return error_response(422, "VALIDATION", "invalid_web_search_settings", retryable=False, details={"message": str(exc)})
            return JSONResponse(payload)

        return await run_in_threadpool(_sync)

    @app.delete("/v1/settings/web-search/key")
    async def delete_web_search_key(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = _settings_owner(request, mutable=True, purpose="web_search.delete_key")
            store = _web_search_store()
            return JSONResponse(store.delete_key(principal.user_id))

        return await run_in_threadpool(_sync)

    @app.get("/v1/settings/browser/profiles")
    async def get_browser_profiles(request: Request) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = _host_browser_owner(request, mutable=False, purpose="browser.profiles.list")
            return JSONResponse(_list_user_profiles(principal.user_id))

        return await run_in_threadpool(_sync)

    @app.put("/v1/settings/browser/profiles/mode")
    async def put_browser_profile_mode(request: Request, body: BrowserProfileModePayload) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = _host_browser_owner(request, mutable=True, purpose="browser.profiles.mode")
            _write_browser_mode(body.mode, body.workspace_id)
            return JSONResponse(_list_user_profiles(principal.user_id))

        return await run_in_threadpool(_sync)

    @app.delete("/v1/settings/browser/profiles/{profile_id}")
    async def delete_browser_profile(request: Request, profile_id: str) -> JSONResponse:
        def _sync() -> JSONResponse:
            principal = _host_browser_owner(request, mutable=True, purpose="browser.profiles.delete")
            try:
                valid_id = validate_browser_profile_id(profile_id)
            except ValueError as exc:
                return error_response(422, "VALIDATION", "invalid_profile_id", retryable=False, details={"message": str(exc)})
            if is_browser_profile_locked(principal.user_id, valid_id):
                return error_response(409, "CONFLICT", "profile_locked", retryable=False, details={"message": f"O perfil '{valid_id}' está em uso no momento."})
            base = browser_profiles_dir(principal.user_id).resolve()
            target = (base / valid_id).resolve()
            if target.parent != base:
                return error_response(422, "VALIDATION", "invalid_profile_id", retryable=False, details={"message": "Caminho de perfil inválido."})
            if not target.exists():
                return error_response(404, "NOT_FOUND", "profile_not_found", retryable=False, details={"message": f"Perfil '{valid_id}' não encontrado."})
            shutil.rmtree(target)
            lock_file = base / f"{valid_id}.lock"
            try:
                lock_file.unlink(missing_ok=True)
            except OSError:
                pass
            return JSONResponse({"deleted": valid_id})

        return await run_in_threadpool(_sync)


__all__ = ["register_web_browser_routes"]
