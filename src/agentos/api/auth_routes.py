"""Sign-in, first-admin setup and profile administration for server mode."""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Callable

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from agentos.accounts.errors import InvalidCredentials, SetupCompleted, SetupRequired
from agentos.accounts.passwords import burn_password_check, generate_temporary_password, validate_password, verify_password
from agentos.accounts.session_security import SESSION_COOKIE, SESSION_TTL
from agentos.accounts.store import UserRecord, normalize_username
from agentos.i18n.language import (
    DEFAULT_RESPONSE_LANGUAGE,
    DEFAULT_UI_LOCALE,
    normalize_response_language,
    normalize_ui_locale,
)
from agentos.i18n.store import UserLanguageStore

from .security import AuthenticatedPrincipal, AuthenticationError, AuthorizationError

_NO_STORE = {"Cache-Control": "no-store"}


def _engine_from_services(services: Any) -> Any:
    for attr in ("provider_configuration", "conversation_application", "projects", "events"):
        port = getattr(services, attr, None)
        if port is None:
            continue
        store = getattr(port, "store", port)
        eng = getattr(store, "_engine", None) or getattr(port, "_engine", None)
        if eng is not None:
            return eng
    accounts_bundle = getattr(services, "accounts", None)
    if accounts_bundle is not None:
        users_store = getattr(accounts_bundle, "users", None)
        eng = getattr(users_store, "_engine", None)
        if eng is not None:
            return eng
    return None


def _read_local_pulse_nickname(engine: Any, user_id: str) -> str | None:
    if engine is None:
        return None
    try:
        import sqlalchemy as sa
        from agentos.persistence.postgres.schema import pulse_instances

        with engine.connect() as conn:
            row = conn.execute(
                sa.select(pulse_instances.c.user_nickname)
                .where(
                    pulse_instances.c.user_id == user_id,
                    pulse_instances.c.is_primary.is_(True),
                )
                .limit(1)
            ).first()
            if row is not None and row[0] is not None:
                cleaned = str(row[0]).strip()
                return cleaned or None
    except Exception:
        return None
    return None


def _update_local_pulse_nickname(engine: Any, user_id: str, display_name: str | None) -> None:
    if engine is None or display_name is None:
        return
    cleaned = str(display_name).strip()
    if not cleaned:
        return
    try:
        import sqlalchemy as sa
        from agentos.persistence.postgres.schema import pulse_instances

        with engine.connect() as conn:
            existing = conn.execute(
                sa.select(pulse_instances.c.pulse_id)
                .where(
                    pulse_instances.c.user_id == user_id,
                    pulse_instances.c.is_primary.is_(True),
                )
                .limit(1)
            ).first()
        if existing is None:
            try:
                from agentos.pulse.store import PulseStore

                PulseStore(engine).ensure_primary(user_id)
            except Exception:
                return

        with engine.begin() as conn:
            conn.execute(
                sa.update(pulse_instances)
                .where(
                    pulse_instances.c.user_id == user_id,
                    pulse_instances.c.is_primary.is_(True),
                )
                .values(user_nickname=cleaned[:80], updated_at=datetime.now(UTC))
            )
    except Exception:
        return


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class SetupRequest(_Model):
    token: str = Field(min_length=1, max_length=256)
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    display_name: str | None = Field(default=None, max_length=128)


class LoginRequest(_Model):
    username: str = Field(min_length=1, max_length=320)
    password: str = Field(min_length=1, max_length=1024)


class PasswordChangeRequest(_Model):
    current_password: str = Field(min_length=1, max_length=1024)
    new_password: str = Field(min_length=1, max_length=1024)


class CreateUserRequest(_Model):
    username: str = Field(min_length=1, max_length=64)
    display_name: str | None = Field(default=None, max_length=128)
    role: str = Field(default="member", pattern="^(admin|member)$")


class UpdateUserRequest(_Model):
    display_name: str | None = Field(default=None, max_length=128)
    role: str | None = Field(default=None, pattern="^(admin|member)$")
    active: bool | None = None


class UpdatePreferencesRequest(_Model):
    display_name: str | None = Field(default=None, max_length=128)
    ui_locale: str | None = Field(default=None, max_length=16)
    preferred_language: str | None = Field(default=None, max_length=32)
    experience_mode: str | None = Field(default=None, pattern="^(auto|standard|developer)$")


class StreamTicketRequest(_Model):
    purpose: str = Field(pattern="^(sse\\.global|sse\\.stream|sse\\.mobile|ws\\.live_voice|ws\\.browser|ws\\.orin_pc)$")


def register_auth_routes(app: FastAPI, services, principal_for: Callable[..., AuthenticatedPrincipal]) -> None:
    def _remote_access_active_for(request: Request | None) -> bool:
        if request is None or not bool(request.scope.get("orin_remote_boundary", False)):
            return False
        manager = getattr(services, "remote_access", None)
        return manager is not None and bool(getattr(manager, "is_running", False)) and services.accounts is not None

    def accounts(request: Request | None = None):
        if _remote_access_active_for(request):
            return services.accounts
        services.capabilities.require("user_admin")
        if services.accounts is None:
            raise RuntimeError("server mode was composed without account services")
        return services.accounts

    def _effective_public_origin(request: Request | None = None) -> str | None:
        if services.public_origin:
            return str(services.public_origin).rstrip("/")
        if _remote_access_active_for(request):
            manager = getattr(services, "remote_access", None)
            active = manager.active_public_origin() if manager is not None else None
            return str(active).rstrip("/") if active else None
        return None

    def require_public_origin(request: Request) -> None:
        expected = _effective_public_origin(request)
        if not expected or request.headers.get("origin") != expected:
            raise AuthorizationError("origin is not allowed")

    def client_ip(request: Request) -> str:
        return request.client.host if request.client is not None else "unknown"

    def session_body(user: UserRecord, csrf: str | None) -> dict[str, object]:
        return {"user": user.public(), "csrf_token": csrf, "capabilities": services.capabilities.as_dict()}

    def with_cookie(response: Response, session_id: str, request: Request | None = None) -> Response:
        expected = _effective_public_origin(request) or ""
        response.set_cookie(
            SESSION_COOKIE, session_id, max_age=int(SESSION_TTL.total_seconds()), path="/",
            httponly=True, samesite="lax", secure=expected.startswith("https://"),
        )
        return response

    def current_user(principal: AuthenticatedPrincipal, request: Request | None = None) -> UserRecord:
        user = accounts(request).users.get(principal.user_id)
        if user is None:
            raise AuthenticationError("account no longer exists")
        return user

    def csrf_of(principal: AuthenticatedPrincipal, request: Request | None = None) -> str | None:
        return accounts(request).sessions.csrf_for(principal.session_id) if principal.session_id else None

    @app.get("/v1/auth/me")
    async def me(request: Request) -> JSONResponse:
        def _me() -> dict[str, object]:
            bundle = accounts(request)
            if bundle.users.count() == 0:
                raise SetupRequired("this instance has no account yet")
            principal = principal_for(request, allow_pending_password=True)
            return session_body(current_user(principal, request), csrf_of(principal, request))

        return JSONResponse(await run_in_threadpool(_me), headers=_NO_STORE)

    @app.post("/v1/auth/setup", status_code=201)
    async def setup(payload: SetupRequest, request: Request) -> Response:
        def _setup() -> tuple[dict[str, object], str]:
            bundle = accounts()
            require_public_origin(request)
            if bundle.users.count() > 0:
                raise SetupCompleted("this instance already has an account")
            # Validate before consuming so a typo never burns the one-time token.
            normalize_username(payload.username)
            validate_password(payload.password)
            bundle.setup.consume(payload.token, bundle.users)
            user = bundle.users.create(username=payload.username, password=payload.password, role="admin", display_name=payload.display_name)
            session_id, csrf = bundle.sessions.open_session(user)
            return session_body(user, csrf), session_id

        body, session_id = await run_in_threadpool(_setup)
        return with_cookie(JSONResponse(body, status_code=201, headers=_NO_STORE), session_id)

    @app.post("/v1/auth/login")
    async def login(payload: LoginRequest, request: Request) -> Response:
        def _login() -> tuple[dict[str, object], str]:
            bundle = accounts(request)
            require_public_origin(request)
            if bundle.users.count() == 0:
                raise SetupRequired("this instance has no account yet")
            ip = client_ip(request)
            bundle.guard.check(username=payload.username, ip=ip)
            found = bundle.users.find_for_login(payload.username)
            if found is None:
                burn_password_check(payload.password)
                bundle.guard.record(username=payload.username, ip=ip, succeeded=False)
                raise InvalidCredentials("username or password is incorrect")
            user, encoded = found
            if not verify_password(payload.password, encoded) or not user.active:
                bundle.guard.record(username=payload.username, ip=ip, succeeded=False)
                raise InvalidCredentials("username or password is incorrect")
            bundle.guard.record(username=payload.username, ip=ip, succeeded=True)
            session_id, csrf = bundle.sessions.open_session(user)
            return session_body(user, csrf), session_id

        body, session_id = await run_in_threadpool(_login)
        return with_cookie(JSONResponse(body, headers=_NO_STORE), session_id, request)

    @app.post("/v1/auth/logout", status_code=204)
    async def logout(request: Request) -> Response:
        def _logout() -> None:
            bundle = accounts(request)
            principal = principal_for(request, mutable=True, allow_pending_password=True)
            if principal.session_id:
                bundle.sessions.close_session(principal.session_id)

        await run_in_threadpool(_logout)
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return response

    @app.post("/v1/auth/password")
    async def change_password(payload: PasswordChangeRequest, request: Request) -> JSONResponse:
        def _change_password() -> dict[str, object]:
            bundle = accounts()
            principal = principal_for(request, mutable=True, allow_pending_password=True)
            user = current_user(principal)
            ip = client_ip(request)
            bundle.guard.check(username=user.username, ip=ip)
            found = bundle.users.find_for_login(user.username)
            if found is None or not verify_password(payload.current_password, found[1]):
                bundle.guard.record(username=user.username, ip=ip, succeeded=False)
                raise InvalidCredentials("current password is incorrect")
            updated = bundle.users.set_password(user.user_id, payload.new_password, temporary=False)
            bundle.sessions.revoke_user(user.user_id, keep_session_id=principal.session_id)
            if bundle.devices is not None:
                bundle.devices.revoke_user_devices(user.user_id)
            return session_body(updated, csrf_of(principal))

        return JSONResponse(await run_in_threadpool(_change_password), headers=_NO_STORE)

    @app.get("/v1/auth/preferences")
    async def get_preferences(request: Request) -> JSONResponse:
        def _get_preferences() -> dict[str, object]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="auth.preferences.read",
                resource_id=principal.user_id,
                purpose="auth.preferences.read",
            )
            if services.capabilities.user_admin and services.accounts is not None:
                user = current_user(principal)
                return {
                    "preferences": {
                        "display_name": user.display_name,
                        "ui_locale": user.ui_locale,
                        "preferred_language": user.preferred_language,
                        "experience_mode": user.experience_mode,
                    },
                    "user": user.public(),
                }
            engine = _engine_from_services(services)
            if engine is not None:
                try:
                    prefs = UserLanguageStore(engine).get(principal.user_id)
                    ui_locale = prefs.ui_locale
                    preferred_language = prefs.preferred_language
                except Exception:
                    ui_locale = DEFAULT_UI_LOCALE
                    preferred_language = DEFAULT_RESPONSE_LANGUAGE
            else:
                ui_locale = DEFAULT_UI_LOCALE
                preferred_language = DEFAULT_RESPONSE_LANGUAGE
            display_name = _read_local_pulse_nickname(engine, principal.user_id)
            return {
                "preferences": {
                    "display_name": display_name,
                    "ui_locale": ui_locale,
                    "preferred_language": preferred_language,
                    "experience_mode": None,
                },
                "user": None,
            }

        return JSONResponse(await run_in_threadpool(_get_preferences), headers=_NO_STORE)

    @app.patch("/v1/auth/preferences")
    async def update_preferences(payload: UpdatePreferencesRequest, request: Request) -> JSONResponse:
        def _update_preferences() -> dict[str, object]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="auth.preferences.write",
                resource_id=principal.user_id,
                purpose="auth.preferences.update",
            )
            if services.capabilities.user_admin and services.accounts is not None:
                bundle = accounts()
                updated = bundle.users.update(
                    principal.user_id,
                    display_name=payload.display_name,
                    ui_locale=payload.ui_locale,
                    preferred_language=payload.preferred_language,
                    experience_mode=payload.experience_mode,
                )
                return {
                    "user": updated.public(),
                    "preferences": {
                        "display_name": updated.display_name,
                        "ui_locale": updated.ui_locale,
                        "preferred_language": updated.preferred_language,
                        "experience_mode": updated.experience_mode,
                    },
                }
            engine = _engine_from_services(services)
            if engine is not None:
                prefs = UserLanguageStore(engine).set_preferences(
                    principal.user_id,
                    ui_locale=payload.ui_locale,
                    preferred_language=payload.preferred_language,
                )
                if payload.display_name is not None:
                    _update_local_pulse_nickname(engine, principal.user_id, payload.display_name)
                resolved_display_name = (
                    payload.display_name.strip()
                    if isinstance(payload.display_name, str) and payload.display_name.strip()
                    else _read_local_pulse_nickname(engine, principal.user_id)
                )
                return {
                    "preferences": {
                        "display_name": resolved_display_name,
                        "ui_locale": prefs.ui_locale,
                        "preferred_language": prefs.preferred_language,
                        "experience_mode": payload.experience_mode,
                    },
                    "user": None,
                }
            clean_locale = (
                normalize_ui_locale(payload.ui_locale)
                if payload.ui_locale is not None
                else DEFAULT_UI_LOCALE
            )
            clean_lang = (
                normalize_response_language(payload.preferred_language)
                if payload.preferred_language is not None
                else DEFAULT_RESPONSE_LANGUAGE
            )
            clean_display_name = (
                payload.display_name.strip()
                if isinstance(payload.display_name, str) and payload.display_name.strip()
                else None
            )
            return {
                "preferences": {
                    "display_name": clean_display_name,
                    "ui_locale": clean_locale,
                    "preferred_language": clean_lang,
                    "experience_mode": payload.experience_mode,
                },
                "user": None,
            }

        return JSONResponse(await run_in_threadpool(_update_preferences), headers=_NO_STORE)

    @app.post("/v1/auth/stream-ticket", status_code=201)
    async def issue_stream_ticket(payload: StreamTicketRequest, request: Request) -> JSONResponse:
        def _issue_ticket() -> dict[str, object]:
            if payload.purpose == "ws.orin_pc":
                if bool(request.scope.get("orin_remote_boundary", False)):
                    raise AuthorizationError("Orin PC stream tickets are only available locally on the desktop")
                services.capabilities.require("open_in_desktop_app")
                if services.accounts is None:
                    raise AuthorizationError("stream tickets unavailable")
                bundle = services.accounts
            else:
                bundle = accounts(request)
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="auth.stream_ticket",
                resource_id=None,
                purpose=payload.purpose,
            )
            issued = bundle.stream_tickets.issue(principal, purpose=payload.purpose)
            return issued.public()

        return JSONResponse(await run_in_threadpool(_issue_ticket), status_code=201, headers=_NO_STORE)

    def admin(request: Request, *, mutable: bool, purpose: str) -> AuthenticatedPrincipal:
        accounts()
        principal = principal_for(request, mutable=mutable)
        services.security.authorize(principal, action="admin.users", resource_id=None, purpose=purpose)
        return principal

    @app.get("/v1/admin/users")
    async def list_users(request: Request) -> JSONResponse:
        def _list_users() -> dict[str, object]:
            admin(request, mutable=False, purpose="admin.users.list")
            return {"items": [item.public() for item in accounts().users.list()]}

        return JSONResponse(await run_in_threadpool(_list_users))

    @app.post("/v1/admin/users", status_code=201)
    async def create_user(payload: CreateUserRequest, request: Request) -> JSONResponse:
        def _create_user() -> dict[str, object]:
            admin(request, mutable=True, purpose="admin.users.create")
            temporary = generate_temporary_password()
            user = accounts().users.create(username=payload.username, password=temporary, role=payload.role, must_change_password=True, display_name=payload.display_name)
            return {"user": user.public(), "temporary_password": temporary}

        return JSONResponse(await run_in_threadpool(_create_user), status_code=201, headers=_NO_STORE)

    @app.patch("/v1/admin/users/{user_id}")
    async def update_user(user_id: str, payload: UpdateUserRequest, request: Request) -> JSONResponse:
        def _update_user() -> dict[str, object]:
            admin(request, mutable=True, purpose="admin.users.update")
            bundle = accounts()
            user = bundle.users.update(user_id, display_name=payload.display_name, role=payload.role, active=payload.active)
            if payload.active is False:
                bundle.sessions.revoke_user(user_id)
                if bundle.devices is not None:
                    bundle.devices.revoke_user_devices(user_id)
            return {"user": user.public()}

        return JSONResponse(await run_in_threadpool(_update_user))

    @app.post("/v1/admin/users/{user_id}/reset-password")
    async def reset_password(user_id: str, request: Request) -> JSONResponse:
        def _reset_password() -> dict[str, object]:
            admin(request, mutable=True, purpose="admin.users.reset_password")
            bundle = accounts()
            temporary = generate_temporary_password()
            user = bundle.users.set_password(user_id, temporary, temporary=True)
            bundle.sessions.revoke_user(user_id)
            if bundle.devices is not None:
                bundle.devices.revoke_user_devices(user_id)
            return {"user": user.public(), "temporary_password": temporary}

        return JSONResponse(await run_in_threadpool(_reset_password), headers=_NO_STORE)


__all__ = ["register_auth_routes"]
