"""Magic onboarding invite routes for public acceptance and admin management."""
from __future__ import annotations

from datetime import datetime
from typing import Callable, Literal

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agentos.accounts.devices import DEFAULT_DEVICE_SCOPES, DeviceTokenPair
from agentos.accounts.errors import InviteNotFound, InviteUnavailable, UsernameTaken
from agentos.accounts.session_security import SESSION_COOKIE, SESSION_TTL
from agentos.accounts.store import UserRecord

from .security import AuthenticatedPrincipal, AuthorizationError

_NO_STORE = {"Cache-Control": "no-store"}


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class CreateInviteRequest(_Model):
    suggested_display_name: str | None = Field(default=None, max_length=128)
    role: str = Field(default="member", pattern="^(admin|member)$")
    default_ui_locale: str = Field(default="en", max_length=16)
    default_preferred_language: str = Field(default="auto", max_length=32)
    use_shared_ai_pool: bool = True
    daily_budget_usd: float | None = Field(default=None, ge=0.0, le=10000.0)
    max_uses: int = Field(default=1, ge=1, le=1000)
    expires_in_hours: int | None = Field(default=None, ge=1, le=8760)
    expires_at: datetime | None = None


class AcceptInviteRequest(_Model):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, max_length=128)
    ui_locale: str | None = Field(default=None, max_length=16)
    preferred_language: str | None = Field(default=None, max_length=32)
    experience_mode: str = Field(default="auto", pattern="^(auto|standard|developer)$")
    device_name: str | None = Field(default=None, max_length=128)
    platform: Literal["android", "ios", "desktop", "cli"] | None = None
    push_token: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def _validate_native_device_fields(self) -> AcceptInviteRequest:
        if self.device_name is not None and not self.device_name.strip():
            raise ValueError("device_name must not be empty or whitespace-only")
        has_device_name = self.device_name is not None
        has_platform = self.platform is not None
        if has_device_name != has_platform:
            raise ValueError("device_name and platform must both be provided together")
        if self.push_token is not None:
            if not (has_device_name and has_platform):
                raise ValueError("push_token requires both device_name and platform")
            if not self.push_token.strip():
                raise ValueError("push_token must not be empty or whitespace-only")
        return self


def register_invite_routes(
    app: FastAPI,
    services,
    principal_for: Callable[..., AuthenticatedPrincipal],
) -> None:
    def accounts():
        services.capabilities.require("user_admin")
        if services.accounts is None:
            raise RuntimeError("server mode was composed without account services")
        return services.accounts

    def require_public_origin(request: Request) -> None:
        if not services.public_origin or request.headers.get("origin") != services.public_origin:
            raise AuthorizationError("origin is not allowed")

    def client_ip(request: Request) -> str:
        return request.client.host if request.client is not None else "unknown"

    def session_body(user: UserRecord, csrf: str) -> dict[str, object]:
        return {"user": user.public(), "csrf_token": csrf, "capabilities": services.capabilities.as_dict()}

    def with_cookie(response: Response, session_id: str) -> Response:
        response.set_cookie(
            SESSION_COOKIE,
            session_id,
            max_age=int(SESSION_TTL.total_seconds()),
            path="/",
            httponly=True,
            samesite="lax",
            secure=(services.public_origin or "").startswith("https://"),
        )
        return response

    def admin(request: Request, *, mutable: bool, purpose: str) -> AuthenticatedPrincipal:
        accounts()
        principal = principal_for(request, mutable=mutable)
        services.security.authorize(principal, action="admin.invites", resource_id=None, purpose=purpose)
        return principal

    @app.get("/v1/auth/invites/{token}")
    async def inspect_invite(token: str, request: Request) -> JSONResponse:
        def _inspect() -> dict[str, object]:
            bundle = accounts()
            ip = client_ip(request)
            guard_key = f"invite_inspect:{ip}"
            bundle.guard.check(username=guard_key, ip=ip)
            try:
                preview = bundle.invites.inspect_public(token, server_url=services.public_origin)
            except (InviteNotFound, InviteUnavailable):
                bundle.guard.record(username=guard_key, ip=ip, succeeded=False)
                raise
            bundle.guard.record(username=guard_key, ip=ip, succeeded=True)
            return preview

        return JSONResponse(await run_in_threadpool(_inspect), headers=_NO_STORE)

    @app.post("/v1/auth/invites/{token}/accept", status_code=201)
    async def accept_invite(token: str, payload: AcceptInviteRequest, request: Request) -> Response:
        is_native_device_request = payload.device_name is not None and payload.platform is not None

        def _accept() -> tuple[dict[str, object], str | None]:
            bundle = accounts()
            ip = client_ip(request)
            guard_key = f"invite_accept:{ip}"
            if is_native_device_request:
                if not (
                    "origin" not in request.headers
                    and "cookie" not in request.headers
                    and "sec-fetch-site" not in request.headers
                    and "sec-fetch-mode" not in request.headers
                ):
                    raise AuthorizationError("origin is not allowed")
                if bundle.devices is None:
                    raise RuntimeError("server mode was composed without device session services")
                bundle.guard.check(username=guard_key, ip=ip)
                issued_holder: list[DeviceTokenPair] = []

                def _issue_device(connection, created_user: UserRecord, _updated_invite) -> None:
                    assert payload.device_name is not None and payload.platform is not None
                    issued_holder.append(
                        bundle.devices.issue_for_user_in_connection(
                            connection,
                            created_user,
                            device_name=payload.device_name,
                            platform=payload.platform,
                            scopes=DEFAULT_DEVICE_SCOPES,
                            push_token=payload.push_token,
                            ip=ip,
                            allow_admin=False,
                        )
                    )

                try:
                    user, _invite = bundle.invites.accept(
                        token,
                        username=payload.username,
                        password=payload.password,
                        users=bundle.users,
                        display_name=payload.display_name,
                        preferred_language=payload.preferred_language,
                        ui_locale=payload.ui_locale,
                        experience_mode=payload.experience_mode,
                        on_user_created=_issue_device,
                    )
                except (InviteNotFound, InviteUnavailable, UsernameTaken):
                    bundle.guard.record(username=guard_key, ip=ip, succeeded=False)
                    raise
                bundle.guard.record(username=guard_key, ip=ip, succeeded=True)
                assert len(issued_holder) == 1
                issued = issued_holder[0]
                return (
                    {
                        **issued.public(),
                        "user": user.public(),
                        "capabilities": services.capabilities.as_dict(),
                    },
                    None,
                )

            require_public_origin(request)
            bundle.guard.check(username=guard_key, ip=ip)
            try:
                user, _invite = bundle.invites.accept(
                    token,
                    username=payload.username,
                    password=payload.password,
                    users=bundle.users,
                    display_name=payload.display_name,
                    preferred_language=payload.preferred_language,
                    ui_locale=payload.ui_locale,
                    experience_mode=payload.experience_mode,
                )
            except (InviteNotFound, InviteUnavailable, UsernameTaken):
                bundle.guard.record(username=guard_key, ip=ip, succeeded=False)
                raise
            bundle.guard.record(username=guard_key, ip=ip, succeeded=True)
            session_id, csrf = bundle.sessions.open_session(user)
            return session_body(user, csrf), session_id

        body, session_id = await run_in_threadpool(_accept)
        response = JSONResponse(body, status_code=201, headers=_NO_STORE)
        if session_id is not None:
            return with_cookie(response, session_id)
        return response

    @app.get("/v1/admin/invites")
    async def list_invites(request: Request) -> JSONResponse:
        def _list_invites() -> dict[str, object]:
            admin(request, mutable=False, purpose="admin.invites.list")
            items = [item.admin_public() for item in accounts().invites.list_all()]
            return {"items": items}

        return JSONResponse(await run_in_threadpool(_list_invites), headers=_NO_STORE)

    @app.post("/v1/admin/invites", status_code=201)
    async def create_invite(payload: CreateInviteRequest, request: Request) -> JSONResponse:
        def _create_invite() -> dict[str, object]:
            principal = admin(request, mutable=True, purpose="admin.invites.create")
            created = accounts().invites.create(
                created_by_user_id=principal.user_id,
                suggested_display_name=payload.suggested_display_name,
                role=payload.role,
                default_ui_locale=payload.default_ui_locale,
                default_preferred_language=payload.default_preferred_language,
                use_shared_ai_pool=payload.use_shared_ai_pool,
                daily_budget_usd=payload.daily_budget_usd,
                max_uses=payload.max_uses,
                expires_in_hours=payload.expires_in_hours,
                expires_at=payload.expires_at,
                server_url=services.public_origin,
            )
            return created.public()

        return JSONResponse(await run_in_threadpool(_create_invite), status_code=201, headers=_NO_STORE)

    @app.delete("/v1/admin/invites/{invite_id}", status_code=204)
    async def revoke_invite(invite_id: str, request: Request) -> Response:
        def _revoke_invite() -> None:
            admin(request, mutable=True, purpose="admin.invites.revoke")
            if not accounts().invites.revoke(invite_id):
                raise InviteNotFound(invite_id)

        await run_in_threadpool(_revoke_invite)
        return Response(status_code=204)


__all__ = ["register_invite_routes"]
