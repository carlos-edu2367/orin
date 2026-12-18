"""Mobile push registration, local notification fetch, compatibility, mobile SSE stream, and presence heartbeat routes."""
from __future__ import annotations

import json
import os
import secrets
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from agentos.accounts.devices import DeviceRecord
from agentos.accounts.errors import AccountError, DeviceNotFound
from agentos.accounts.session_security import effective_scopes_for
from .contracts import ApplicationNotFoundError
from agentos.events.signal_bus import get_activity_signal_bus
from agentos.fast_json import dumps_str as json_dumps
from agentos.mobile_push.dispatcher import (
    MobilePushDispatcher,
    resolve_instance_server_id_hash,
    supported_push_modes,
)
from agentos.mobile_push.models import MobileNotificationPayload, PushUrgency
from agentos.mobile_push.presence import PresenceStore
from agentos.mobile_push.ssrf import PushUrlValidationError, validate_push_url
from agentos.persistence.postgres.schema import (
    pulse_events,
    pulse_initiatives,
    pulse_instances,
    pulse_notification_deliveries,
)
from agentos.version import __version__

from .security import AuthenticatedPrincipal, AuthenticationError, AuthorizationError

_NO_STORE = {"Cache-Control": "no-store"}

MOBILE_STREAM_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "pulse.initiative.created",
        "pulse.initiative.updated",
        "pulse.initiative.resolved",
        "pulse.action.resolved",
        "pulse.feed.updated",
        "pulse.objective.updated",
        "pulse.objective.suggested",
        "pulse.digest.ready",
        "pulse.status.changed",
        "pulse.message.delivered",
        "notification.dismiss",
    }
)


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class RegisterMobilePushRequest(_Model):
    device_id: str | None = Field(default=None, min_length=1, max_length=64)
    push_mode: Literal["relay", "unified_push", "direct_sse", "disabled"]
    push_token: str | None = Field(default=None, max_length=4096)
    push_endpoint_url: str | None = Field(default=None, max_length=2048)
    push_urgency_policy: Literal["all", "approvals_only", "urgent_only", "muted"] | None = None
    push_locale: str | None = Field(default=None, max_length=16)


class TestMobilePushRequest(_Model):
    device_id: str | None = Field(default=None, min_length=1, max_length=64)
    urgency: Literal["immediate", "normal", "digest"] = "immediate"


class PresenceHeartbeatRequest(_Model):
    surface: Literal["web", "desktop", "mobile", "discord"] = "web"
    client_id: str = Field(min_length=1, max_length=64)
    window_focused: bool = True
    active_conversation_id: str | None = Field(default=None, max_length=255)


def _engine_from_services(services: Any) -> Engine | None:
    direct = getattr(services, "engine", None)
    if direct is not None:
        return direct
    for attr in ("pulse_store", "provider_configuration", "conversation_application", "projects", "events", "conversations"):
        port = getattr(services, attr, None)
        if port is None:
            continue
        store = getattr(port, "store", port)
        eng = getattr(store, "_engine", None) or getattr(port, "_engine", None)
        if eng is not None:
            return eng
    accounts_bundle = getattr(services, "accounts", None)
    if accounts_bundle is not None:
        for sub_attr in ("devices", "users", "sessions"):
            sub = getattr(accounts_bundle, sub_attr, None)
            eng = getattr(sub, "_engine", None)
            if eng is not None:
                return eng
    return None


def _iso_utc(value: Any) -> str:
    if value is None:
        return datetime.now(UTC).isoformat()
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        dt = parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return dt.astimezone(UTC).isoformat()
    return str(value)


def _parse_pulse_last_event_id(raw_header: str, explicit_pulse_event_id: int | None) -> int | None:
    if explicit_pulse_event_id is not None:
        return max(0, int(explicit_pulse_event_id))
    clean = str(raw_header or "").strip()
    if clean.startswith("pulse:"):
        try:
            return max(0, int(clean[6:]))
        except ValueError:
            return None
    return None


def _initial_pulse_cursor(engine: Engine, user_id: str, explicit_id: int | None) -> int:
    if explicit_id is not None:
        return max(0, int(explicit_id))
    with engine.connect() as conn:
        row = conn.execute(
            select(func.max(pulse_events.c.id)).where(pulse_events.c.user_id == user_id)
        ).scalar()
    return int(row or 0)


def _poll_mobile_pulse_events(
    engine: Engine,
    user_id: str,
    last_pulse_event_id: int,
    *,
    limit: int = 100,
) -> tuple[list[dict[str, Any]], int]:
    cursor = last_pulse_event_id
    emitted: list[dict[str, Any]] = []
    with engine.connect() as conn:
        rows = conn.execute(
            select(
                pulse_events.c.id,
                pulse_events.c.pulse_id,
                pulse_events.c.event_type,
                pulse_events.c.payload_json,
                pulse_events.c.created_at,
            )
            .where(
                pulse_events.c.user_id == user_id,
                pulse_events.c.id > cursor,
                pulse_events.c.event_type.in_(MOBILE_STREAM_EVENT_TYPES),
            )
            .order_by(pulse_events.c.id.asc())
            .limit(max(1, min(limit, 100)))
        ).mappings().all()

    for row in rows:
        ev_id = int(row["id"])
        if ev_id > cursor:
            cursor = ev_id
        ev_type = str(row["event_type"] or "pulse.status.changed")
        raw_payload = row.get("payload_json")
        payload_data: dict[str, Any] = {}
        if isinstance(raw_payload, dict):
            payload_data = dict(raw_payload)
        elif isinstance(raw_payload, str) and raw_payload.strip():
            try:
                loaded = json.loads(raw_payload)
                if isinstance(loaded, dict):
                    payload_data = loaded
            except ValueError:
                payload_data = {}
        emitted.append(
            {
                "id": f"pulse:{ev_id}",
                "event": ev_type,
                "data": {
                    "kind": ev_type,
                    "pulse_event_id": ev_id,
                    "pulse_id": str(row["pulse_id"] or ""),
                    "event_type": ev_type,
                    "payload": payload_data,
                    "created_at": _iso_utc(row["created_at"]),
                },
            }
        )
    return emitted, cursor


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            return {}
    return {}


def _enforce_b3_device_ownership(
    bundle: Any,
    principal: AuthenticatedPrincipal,
    target_device_id: str,
) -> DeviceRecord:
    """Enforce B3 ownership rules: 404 on unowned/revoked device, 403 on wrong device or low-scope PAT."""
    device = bundle.devices.get_device_for_user(principal.user_id, target_device_id)
    if device is None:
        raise DeviceNotFound(target_device_id)

    kind = str(principal.credential_kind or "").strip().lower()
    if kind == "device":
        if principal.device_id != target_device_id:
            raise AuthorizationError("device credentials may only manage their own push registration")
        return device
    if kind == "pat":
        if "code:full" not in effective_scopes_for(principal.scopes):
            raise AuthorizationError("PAT requires code:full scope to manage paired devices")
        return device
    if kind in {"session", "loopback", "cli_token"}:
        return device
    raise AuthorizationError("credential kind is not permitted to manage paired devices")


def _validation_error_response(code: str, message: str, *, status_code: int = 422) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "category": "VALIDATION",
                "code": code,
                "message": message,
                "retryable": False,
            }
        },
        headers=_NO_STORE,
    )


def register_mobile_push_routes(
    app: FastAPI,
    services: Any,
    principal_for: Callable[..., AuthenticatedPrincipal],
    *,
    authenticate_sse_request: Callable[..., AuthenticatedPrincipal] | None = None,
) -> None:
    def _accounts() -> Any:
        services.capabilities.require("user_admin")
        if services.accounts is None:
            raise RuntimeError("server mode was composed without account services")
        return services.accounts

    def _resolver() -> Callable[..., list[Any]] | None:
        return getattr(services, "mobile_push_resolver", None)

    def _server_id_hash() -> str:
        existing = getattr(services, "mobile_push_dispatcher", None)
        if existing is not None:
            return str(existing.server_id_hash)
        return resolve_instance_server_id_hash()

    def _dispatcher(bundle: Any) -> MobilePushDispatcher:
        existing = getattr(services, "mobile_push_dispatcher", None)
        if existing is not None:
            return existing
        engine = _engine_from_services(services)
        return MobilePushDispatcher(
            engine,
            device_store=bundle.devices,
            resolver=_resolver(),
        )

    def _presence() -> PresenceStore:
        existing = getattr(services, "presence_store", None)
        if existing is not None:
            return existing
        engine = _engine_from_services(services)
        if engine is None:
            raise RuntimeError("presence store requires a database engine")
        return PresenceStore(engine)

    def _auth_sse(
        request: Request,
        *,
        ticket: str | None,
        expected_purpose: str,
    ) -> AuthenticatedPrincipal:
        if authenticate_sse_request is not None:
            return authenticate_sse_request(request, ticket=ticket, expected_purpose=expected_purpose)
        clean_ticket = (ticket or "").strip()
        if clean_ticket:
            auth_ticket = getattr(services.security, "authenticate_stream_ticket", None)
            if not callable(auth_ticket):
                raise AuthenticationError("stream ticket authentication unavailable")
            return auth_ticket(clean_ticket, expected_purpose=expected_purpose)
        return principal_for(request)

    @app.post("/v1/mobile/push/register")
    async def register_mobile_push(
        payload: RegisterMobilePushRequest,
        request: Request,
    ) -> JSONResponse:
        def _register() -> JSONResponse:
            bundle = _accounts()
            principal = principal_for(request, mutable=True)
            target_device_id = str(payload.device_id or "").strip()
            if not target_device_id and principal.credential_kind == "device" and principal.device_id:
                target_device_id = principal.device_id
            services.security.authorize(
                principal,
                action="mobile.push.write",
                resource_id=target_device_id or None,
                purpose="mobile.push.register",
            )
            if not target_device_id:
                raise AccountError("device_id is required")

            device = _enforce_b3_device_ownership(bundle, principal, target_device_id)

            validated_endpoint: str | None = None
            if payload.push_mode == "unified_push":
                candidate_endpoint = (
                    str(payload.push_endpoint_url).strip()
                    if payload.push_endpoint_url is not None
                    else (bundle.devices.get_push_endpoint_url(principal.user_id, target_device_id) or "")
                )
                if not candidate_endpoint:
                    return _validation_error_response(
                        "missing_push_endpoint_url",
                        "push_endpoint_url is required for unified_push mode",
                    )
                try:
                    validated = validate_push_url(candidate_endpoint, resolver=_resolver())
                except PushUrlValidationError as exc:
                    return _validation_error_response("invalid_push_url", str(exc))
                validated_endpoint = validated.url
            elif payload.push_mode == "relay":
                if payload.push_token is not None and not payload.push_token.strip():
                    return _validation_error_response(
                        "invalid_push_token",
                        "push_token must not be empty or whitespace-only in relay mode",
                    )
                clean_token = str(payload.push_token or "").strip()
                if not clean_token and not device.has_push_token:
                    return _validation_error_response(
                        "missing_push_token",
                        "push_token is required for relay mode",
                    )

            update_kwargs: dict[str, Any] = {"push_mode": payload.push_mode}
            if payload.push_token is not None:
                update_kwargs["push_token"] = payload.push_token
            if validated_endpoint is not None:
                update_kwargs["push_endpoint_url"] = validated_endpoint
            elif payload.push_mode == "disabled":
                update_kwargs["push_token"] = None
                update_kwargs["push_endpoint_url"] = None
            elif payload.push_endpoint_url is not None:
                clean_ep = str(payload.push_endpoint_url).strip()
                if clean_ep:
                    try:
                        validated = validate_push_url(clean_ep, resolver=_resolver())
                    except PushUrlValidationError as exc:
                        return _validation_error_response("invalid_push_url", str(exc))
                    update_kwargs["push_endpoint_url"] = validated.url
                else:
                    update_kwargs["push_endpoint_url"] = None

            if payload.push_urgency_policy is not None:
                update_kwargs["push_urgency_policy"] = payload.push_urgency_policy
            if payload.push_locale is not None:
                update_kwargs["push_locale"] = payload.push_locale

            updated = bundle.devices.update_push_config(
                principal.user_id,
                target_device_id,
                **update_kwargs,
            )
            if updated is None:
                raise DeviceNotFound(target_device_id)
            return JSONResponse(
                {"device": updated.public(), "server_id_hash": _server_id_hash()},
                status_code=200,
                headers=_NO_STORE,
            )

        return await run_in_threadpool(_register)

    @app.delete("/v1/mobile/push/register/{device_id}")
    async def unregister_mobile_push(device_id: str, request: Request) -> JSONResponse:
        def _unregister() -> dict[str, object]:
            bundle = _accounts()
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="mobile.push.write",
                resource_id=device_id,
                purpose="mobile.push.unregister",
            )
            _enforce_b3_device_ownership(bundle, principal, device_id)
            updated = bundle.devices.clear_push_config(principal.user_id, device_id)
            if updated is None:
                raise DeviceNotFound(device_id)
            return {"device": updated.public()}

        return JSONResponse(await run_in_threadpool(_unregister), status_code=200, headers=_NO_STORE)

    @app.post("/v1/mobile/push/test")
    async def test_mobile_push(
        payload: TestMobilePushRequest,
        request: Request,
    ) -> JSONResponse:
        def _send_test() -> dict[str, object]:
            bundle = _accounts()
            principal = principal_for(request, mutable=True)
            target_device_id = str(payload.device_id or "").strip()
            if not target_device_id and principal.credential_kind == "device" and principal.device_id:
                target_device_id = principal.device_id
            services.security.authorize(
                principal,
                action="mobile.push.write",
                resource_id=target_device_id or None,
                purpose="mobile.push.test",
            )
            if not target_device_id:
                raise AccountError("device_id is required")

            device = _enforce_b3_device_ownership(bundle, principal, target_device_id)
            event_id = f"ev_test_{secrets.token_urlsafe(18)}"
            dispatcher = _dispatcher(bundle)
            result = dispatcher.send_wake_to_device(
                principal.user_id,
                device,
                event_id=event_id,
                urgency=payload.urgency,
                kind="wake",
                requires_approval=True,
            )
            return {"result": result.to_dict()}

        return JSONResponse(await run_in_threadpool(_send_test), status_code=200, headers=_NO_STORE)

    @app.get("/v1/mobile/notifications/{notification_event_id}")
    async def get_mobile_notification(
        notification_event_id: str,
        request: Request,
    ) -> JSONResponse:
        def _fetch() -> dict[str, object]:
            principal = principal_for(request)
            services.security.authorize(
                principal,
                action="mobile.notifications.read",
                resource_id=notification_event_id,
                purpose="mobile.notifications.read",
            )
            engine = _engine_from_services(services)
            if engine is None:
                raise ApplicationNotFoundError("notification not found")

            stmt = (
                select(
                    pulse_notification_deliveries.c.delivery_id,
                    pulse_notification_deliveries.c.event_id,
                    pulse_notification_deliveries.c.pulse_id,
                    pulse_notification_deliveries.c.initiative_id,
                    pulse_notification_deliveries.c.urgency,
                    pulse_notification_deliveries.c.status,
                    pulse_notification_deliveries.c.resolved_via,
                    pulse_notification_deliveries.c.payload_summary_json,
                    pulse_notification_deliveries.c.created_at,
                    pulse_instances.c.display_name.label("pulse_display_name"),
                    pulse_initiatives.c.title.label("initiative_title"),
                    pulse_initiatives.c.summary_markdown.label("initiative_summary"),
                    pulse_initiatives.c.tainted.label("initiative_tainted"),
                    pulse_initiatives.c.state.label("initiative_state"),
                )
                .select_from(
                    pulse_notification_deliveries.outerjoin(
                        pulse_instances,
                        (pulse_instances.c.pulse_id == pulse_notification_deliveries.c.pulse_id)
                        & (pulse_instances.c.user_id == pulse_notification_deliveries.c.user_id),
                    ).outerjoin(
                        pulse_initiatives,
                        (pulse_initiatives.c.initiative_id == pulse_notification_deliveries.c.initiative_id)
                        & (pulse_initiatives.c.user_id == pulse_notification_deliveries.c.user_id),
                    )
                )
                .where(
                    pulse_notification_deliveries.c.user_id == principal.user_id,
                    pulse_notification_deliveries.c.event_id == notification_event_id,
                )
            )
            with engine.connect() as conn:
                row = conn.execute(stmt).mappings().first()
            if row is None:
                raise ApplicationNotFoundError("notification not found")

            summary_blob = _parse_json_object(row.get("payload_summary_json"))
            title = str(
                summary_blob.get("title")
                or row.get("initiative_title")
                or ""
            )
            summary = str(
                summary_blob.get("summary")
                or row.get("initiative_summary")
                or ""
            )
            pulse_name = (
                str(summary_blob["pulse_name"])
                if summary_blob.get("pulse_name")
                else (str(row["pulse_display_name"]) if row.get("pulse_display_name") else None)
            )
            if "tainted" in summary_blob:
                tainted = bool(summary_blob["tainted"])
            else:
                tainted = bool(row.get("initiative_tainted") or False)

            raw_actions = summary_blob.get("actions")
            if isinstance(raw_actions, list):
                actions = tuple(str(item) for item in raw_actions if str(item).strip())
            elif row.get("initiative_state") == "awaiting_approval":
                actions = ("approve", "reject", "snooze", "open")
            else:
                actions = ("open",)

            raw_urgency = str(row.get("urgency") or "normal").strip().lower()
            urgency: PushUrgency = (
                raw_urgency if raw_urgency in ("immediate", "normal", "digest") else "normal"
            )  # type: ignore[assignment]

            payload = MobileNotificationPayload(
                event_id=str(row["event_id"]),
                delivery_id=str(row["delivery_id"]),
                pulse_id=str(row["pulse_id"]),
                pulse_name=pulse_name,
                initiative_id=str(row["initiative_id"]) if row.get("initiative_id") else None,
                title=title,
                summary=summary,
                urgency=urgency,
                tainted=tainted,
                actions=actions,
                status=str(row["status"]),
                resolved_via=str(row["resolved_via"]) if row.get("resolved_via") else None,
                created_at=_iso_utc(row.get("created_at")),
            )
            return payload.to_dict()

        return JSONResponse(await run_in_threadpool(_fetch), status_code=200, headers=_NO_STORE)

    @app.get("/v1/mobile/compatibility")
    async def mobile_compatibility() -> JSONResponse:
        def _compatibility() -> dict[str, object]:
            from agentos.installation.versions import default_android_apk_urls, read_android_apk_release

            min_ver = (os.environ.get("ORIN_MOBILE_MIN_APK_VERSION") or "").strip() or "1.0.0"
            env_latest = (os.environ.get("ORIN_MOBILE_LATEST_APK_VERSION") or "").strip() or None
            env_download_url = (os.environ.get("ORIN_MOBILE_APK_DOWNLOAD_URL") or "").strip() or None
            env_sha256 = (os.environ.get("ORIN_MOBILE_APK_SHA256") or "").strip() or None

            latest_ver = env_latest or __version__ or "1.0.0"
            download_url = env_download_url
            sha256_hex = env_sha256
            fallback_apk_url, releases_page_url = default_android_apk_urls(latest_ver)

            if download_url is None:
                auto_flag = (os.environ.get("ORIN_MOBILE_APK_AUTO_RESOLVE") or "").strip().lower()
                skip_network = auto_flag in {"0", "false", "no", "off"} or (
                    bool(os.environ.get("PYTEST_CURRENT_TEST")) and auto_flag != "1"
                )
                resolved = None if skip_network else read_android_apk_release()
                if resolved and resolved.get("apk_url"):
                    latest_ver = env_latest or str(resolved.get("version") or latest_ver)
                    download_url = str(resolved["apk_url"])
                    if sha256_hex is None and resolved.get("sha256"):
                        sha256_hex = str(resolved["sha256"])
                else:
                    download_url = fallback_apk_url

            return {
                "min_apk_version": min_ver,
                "latest_apk_version": latest_ver,
                "apk_download_url": download_url,
                "releases_page_url": releases_page_url,
                "sha256": sha256_hex,
                "supported_push_modes": supported_push_modes(resolver=_resolver()),
                "server_version": __version__,
                "server_id_hash": _server_id_hash(),
            }

        return JSONResponse(await run_in_threadpool(_compatibility), status_code=200)

    @app.get("/v1/events/mobile-stream")
    async def mobile_events_sse(
        request: Request,
        last_pulse_event_id: int | None = None,
        heartbeat_seconds: float = 15.0,
        max_ticks: int | None = None,
        ticket: str | None = None,
    ) -> StreamingResponse:
        eff_pulse_id = _parse_pulse_last_event_id(
            request.headers.get("last-event-id") or "",
            last_pulse_event_id,
        )

        def _prepare() -> tuple[AuthenticatedPrincipal, int]:
            p = _auth_sse(request, ticket=ticket, expected_purpose="sse.mobile")
            services.security.authorize(
                p,
                action="events.read",
                resource_id=None,
                purpose="sse.mobile",
            )
            epoch_fn = getattr(services.security, "revocation_epoch", None)
            epoch = int(epoch_fn(p)) if callable(epoch_fn) else 0
            return p, epoch

        principal, initial_epoch = await run_in_threadpool(_prepare)
        hb_timeout = max(0.05, min(float(heartbeat_seconds), 60.0))
        engine = _engine_from_services(services)

        if engine is not None:
            initial_cursor = await run_in_threadpool(
                lambda: _initial_pulse_cursor(engine, principal.user_id, eff_pulse_id)
            )
        else:
            initial_cursor = eff_pulse_id or 0

        def _still_authorized() -> bool:
            epoch_fn = getattr(services.security, "revocation_epoch", None)
            if callable(epoch_fn):
                try:
                    if int(epoch_fn(principal)) != initial_epoch:
                        return False
                except Exception:
                    return False
            if principal.credential_kind == "stream_ticket":
                try:
                    active_fn = getattr(services.security, "is_credential_active", None)
                    if callable(active_fn) and not bool(active_fn(principal)):
                        return False
                    services.security.authorize(
                        principal,
                        action="events.read",
                        resource_id=None,
                        purpose="sse.mobile",
                    )
                    return True
                except Exception:
                    return False
            try:
                refreshed = principal_for(request)
                if refreshed.user_id != principal.user_id:
                    return False
                services.security.authorize(
                    refreshed,
                    action="events.read",
                    resource_id=None,
                    purpose="sse.mobile",
                )
                return True
            except Exception:
                return False

        async def body() -> Any:
            bus = get_activity_signal_bus()
            user_key = f"user:{principal.user_id}"
            current_cursor = initial_cursor
            ticks = 0
            while True:
                if ticks > 0:
                    ok = await run_in_threadpool(_still_authorized)
                    if not ok:
                        return
                poll_gen = bus.generation(user_key)
                if engine is not None:
                    events, current_cursor = await run_in_threadpool(
                        lambda c=current_cursor: _poll_mobile_pulse_events(engine, principal.user_id, c)
                    )
                    for item in events:
                        ok = await run_in_threadpool(_still_authorized)
                        if not ok:
                            return
                        yield f"id: {item['id']}\nevent: {item['event']}\ndata: {json_dumps(item['data'])}\n\n"
                hb_payload = {"last_pulse_event_id": current_cursor}
                yield f"event: heartbeat\ndata: {json_dumps(hb_payload)}\n\n"

                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    return
                if await request.is_disconnected():
                    return
                await bus.wait(user_key, timeout=hb_timeout, since_generation=poll_gen)
                if await request.is_disconnected():
                    return

        return StreamingResponse(
            body(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/v1/presence/heartbeat")
    async def presence_heartbeat(
        payload: PresenceHeartbeatRequest,
        request: Request,
    ) -> JSONResponse:
        def _record() -> dict[str, object]:
            principal = principal_for(request, mutable=True)
            services.security.authorize(
                principal,
                action="presence.write",
                resource_id=None,
                purpose="presence.heartbeat",
            )
            store = _presence()
            record = store.record_heartbeat(
                principal.user_id,
                surface=payload.surface,
                client_id=payload.client_id,
                window_focused=payload.window_focused,
                active_conversation_id=payload.active_conversation_id,
            )
            return {"presence": record}

        return JSONResponse(await run_in_threadpool(_record), status_code=200, headers=_NO_STORE)


__all__ = [
    "MOBILE_STREAM_EVENT_TYPES",
    "PresenceHeartbeatRequest",
    "RegisterMobilePushRequest",
    "TestMobilePushRequest",
    "register_mobile_push_routes",
]
