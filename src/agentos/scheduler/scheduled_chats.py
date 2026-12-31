"""Durable scheduled-chat application service.

The scheduler owns time and occurrence state; the existing chat publisher and
worker remain the only code that executes a model turn.
"""
from __future__ import annotations

from contextlib import contextmanager
import logging
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from agentos.conversations.chat import PostgresChatStore
from agentos.redaction import redact_text
from agentos.scheduler.cron import next_after, parse_cron
from agentos.persistence.postgres.schema import (
    conversation_turns, conversations, pipeline_runs, provider_configurations, provider_model_catalog,
    projects, schedule_occurrences, scheduled_chat_tasks, schedules, users,
)


_SQLITE_WRITE_LOCKS_GUARD = threading.Lock()
_SQLITE_WRITE_LOCKS: dict[str, threading.RLock] = {}


def _sqlite_write_lock_for(engine: Engine) -> threading.RLock:
    key = str(engine.url)
    with _SQLITE_WRITE_LOCKS_GUARD:
        lock = _SQLITE_WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _SQLITE_WRITE_LOCKS[key] = lock
        return lock


def _notify_schedule_activity(user_id: str | None) -> None:
    clean = str(user_id or "").strip()
    if not clean:
        return
    try:
        from agentos.events.signal_bus import get_activity_signal_bus

        get_activity_signal_bus().notify(f"user:{clean}")
    except Exception:
        pass


RULES = frozenset({"once", "hourly", "daily", "weekly", "cron"})
# W4-R7: a run bound to a conversation with one of these turns waits. A queued turn holds no pending prompt and
# the run queues behind it as before, so "queued" does not defer.
BUSY_TURN_STATES = ("waiting_user", "running")
# W7 (W4): the schedules a tool made (wakeups, monitor wakes) are deleted a week after they finish; the person's are kept.
TOOL_SCHEDULE_SOURCES = frozenset({"wakeup", "monitor", "subagent"})
EPHEMERAL_SCHEDULE_SOURCES = TOOL_SCHEDULE_SOURCES
FATIGUE_NOTIFY_FIRST_FAILURE = 1
FATIGUE_AUTO_PAUSE_THRESHOLD = 10
AUTO_PAUSE_REASON_FAILURES = "auto_paused_failures"
FATIGUE_EXEMPT_SOURCES = TOOL_SCHEDULE_SOURCES
FINAL_SCHEDULE_STATES = ("EXPIRED", "CANCELLED")
TOOL_SCHEDULE_RETENTION = timedelta(days=7)
TOOL_SCHEDULE_PRUNE_EVERY = timedelta(hours=1)
MAX_DISPATCH_ATTEMPTS = 5
MODEL_MIN_RECURRING_INTERVAL_SECONDS = 15 * 60
DEFAULT_UI_MIN_INTERVAL_MINUTES = 15
DEFAULT_MAX_ACTIVE_SCHEDULES = 20
AUTO_PAUSE_REASON_GOAL_COMPLETED = "goal_completed"
DISPATCH_BACKOFF_SECONDS: tuple[int, ...] = (60, 300, 900, 1800, 3600)
CLAIM_LEASE_SECONDS = 300
MISFIRE_GRACE_FRACTION = 0.25
MISFIRE_GRACE_MAX_SECONDS = 3600
_LOGGER = logging.getLogger(__name__)
logger = _LOGGER


class ScheduleConflictError(RuntimeError):
    """Domain conflict for schedule operations such as run-now on paused or active-running schedules."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


class _DeferredRun(Exception):
    """The conversation a run is bound to is busy; the claimed occurrence is retried at a later poll."""


class _PermanentMaterializeError(Exception):
    """Materialization error that will not recover on retry; mark the occurrence FAILED immediately."""

    def __init__(self, reason_code: str, message: str = "") -> None:
        super().__init__(message or reason_code)
        self.reason_code = reason_code


@dataclass(frozen=True, slots=True)
class ScheduledChatInput:
    message: str
    provider: str
    model_id: str
    timezone: str
    recurrence: str
    fire_at: datetime | None = None
    time_of_day: str | None = None
    weekday: int | None = None
    project_id: str | None = None
    # W4: a five-field expression for recurrence="cron"; the conversation the runs belong to (a tool-made
    # schedule); when it stops (recurring CronCreate jobs expire after 7 days); and who made it.
    cron: str | None = None
    conversation_id: str | None = None
    ends_at: datetime | None = None
    source: str = "user"
    wake_on_pid: int | None = None
    misfire_grace_seconds: int | None = None
    goal_run_id: str | None = None
    auto_pause_on_goal_complete: bool = True
    goal_link_consent: bool = False
    # "Rodar com autonomia total" (fase 2): the person's explicit opt-in, kept in ``schedules.policies``. Only a schedule
    # the person made (source "user") may carry it; CronCreate, wakeup, monitor and subagent schedules never do.
    full_autonomy: bool = False
    permission_mode: str | None = None
    # Server-only (fase 2, avisos de subagente): what the turn that woke this conversation had, written by the session's
    # own wakers and never by the API or a tool. Only a ``source="subagent"`` schedule may carry it (see wake_origin.py).
    wake_origin: Mapping[str, object] | None = None
    # Server-only (follow-up subagent waves): carries full_autonomy for ordinary tools across subsequent subagent
    # wakes in a full-autonomy conversation without extending one-generation person_authority.
    subagent_session_full_autonomy: bool = False


@dataclass(frozen=True, slots=True)
class ScheduledChatUpdate:
    message: str | None = None
    provider: str | None = None
    model_id: str | None = None
    timezone: str | None = None
    recurrence: str | None = None
    fire_at: datetime | None = None
    time_of_day: str | None = None
    weekday: int | None = None
    cron: str | None = None
    project_id: str | None = None
    project_id_set: bool = False
    state: str | None = None
    misfire_grace_seconds: int | None = None
    misfire_grace_seconds_set: bool = False
    goal_run_id: str | None = None
    goal_run_id_set: bool = False
    auto_pause_on_goal_complete: bool | None = None
    goal_link_consent: bool = False
    full_autonomy: bool | None = None
    permission_mode: str | None = None
    permission_mode_set: bool = False


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("fire_at must include a timezone")
    return value.astimezone(UTC)


def _stored_utc(value: datetime) -> datetime:
    """SQLite returns naive timestamps although the production column is UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None or value.utcoffset() is None else value.astimezone(UTC)


def _iso_utc(value: datetime | None) -> str | None:
    """Serialize stored UTC timestamps with an explicit offset for clients."""
    if value is None:
        return None
    return _stored_utc(value).isoformat().replace("+00:00", "Z")


def _clock_now() -> datetime:
    return datetime.now(UTC)


class ScheduledChatService:
    """Creates and materializes user-owned scheduled chat turns."""

    def __init__(self, engine: Engine, *, clock=_clock_now) -> None:
        self._engine = engine
        self._chat = PostgresChatStore(engine)
        self._clock = clock
        self._pruned_at: datetime | None = None

    def prune_finished(self, *, now: datetime | None = None) -> int:
        """Delete the finished schedules a tool made (wakeups, monitor wakes) once they are a week old (W7, W4).

        Only ``wakeup`` and ``monitor`` schedules in a final state, unchanged for ``TOOL_SCHEDULE_RETENTION``, with no
        run still in flight; the person's own schedules are never deleted here. Returns how many were deleted.
        """
        cutoff = _utc(now or self._clock()) - TOOL_SCHEDULE_RETENTION
        with self._engine.begin() as connection:
            rows = connection.execute(select(schedules.c.schedule_id, schedules.c.rule, schedules.c.updated_at).where(
                schedules.c.state.in_(FINAL_SCHEDULE_STATES),
            )).all()
            old = [str(row.schedule_id) for row in rows
                   if str(dict(row.rule or {}).get("source") or "user") in TOOL_SCHEDULE_SOURCES and _stored_utc(row.updated_at) < cutoff]
            if not old:
                return 0
            busy = {str(item) for item in connection.execute(select(schedule_occurrences.c.schedule_id).where(
                schedule_occurrences.c.schedule_id.in_(old), schedule_occurrences.c.state.in_(("CLAIMED", "MATERIALIZED")),
            )).scalars()}
            prune = [schedule_id for schedule_id in old if schedule_id not in busy]
            if prune:
                # Everything that points at the schedule goes with it; a past turn keeps its schedule id (a plain column).
                connection.execute(delete(schedule_occurrences).where(schedule_occurrences.c.schedule_id.in_(prune)))
                connection.execute(delete(scheduled_chat_tasks).where(scheduled_chat_tasks.c.schedule_id.in_(prune)))
                connection.execute(delete(schedules).where(schedules.c.schedule_id.in_(prune)))
        return len(prune)

    def _maybe_prune(self) -> None:
        now = _utc(self._clock())
        if self._pruned_at is not None and now - self._pruned_at < TOOL_SCHEDULE_PRUNE_EVERY:
            return
        self._pruned_at = now
        try:
            self.prune_finished(now=now)
        except Exception:  # noqa: BLE001 - housekeeping never stops a run
            logger.exception("finished tool schedules could not be pruned")

    def heartbeat(self, component: str) -> None:
        """Record that the poller has a usable durable-store connection."""
        self._chat.heartbeat(component)

    @staticmethod
    def _zone(name: str) -> ZoneInfo:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError("timezone must be an IANA timezone") from error

    @staticmethod
    def _time(value: str | None) -> tuple[int, int]:
        if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
            raise ValueError("time_of_day must use HH:MM")
        try:
            hour, minute = int(value[:2]), int(value[3:])
        except ValueError as error:
            raise ValueError("time_of_day must use HH:MM") from error
        if not 0 <= hour <= 23 or not 0 <= minute <= 59:
            raise ValueError("time_of_day must use HH:MM")
        return hour, minute

    def next_fire(self, request: ScheduledChatInput, *, after: datetime | None = None) -> datetime:
        """Calculate the first strict future local-calendar occurrence in UTC."""
        now = _utc(after or self._clock())
        if request.recurrence not in RULES:
            raise ValueError("unsupported recurrence")
        zone = self._zone(request.timezone)
        if request.recurrence == "once":
            if request.fire_at is None:
                raise ValueError("once schedules require fire_at")
            # A datetime-local value has no offset. In that case it is a wall
            # clock value in the schedule's selected IANA timezone, not in the
            # server or browser timezone.
            fire_at = request.fire_at
            if fire_at.tzinfo is None or fire_at.utcoffset() is None:
                fire_at = fire_at.replace(tzinfo=zone).astimezone(UTC)
            else:
                fire_at = _utc(fire_at)
            if fire_at <= now:
                raise ValueError("fire_at must be in the future")
            return fire_at
        if request.recurrence == "cron":
            spec = parse_cron(str(request.cron or ""))
            return next_after(spec, now.astimezone(zone)).astimezone(UTC)
        if request.recurrence == "hourly":
            # The first occurrence is exactly one hour after creation; later
            # values are anchored to the previous logical occurrence.
            return now + timedelta(hours=1)
        hour, minute = self._time(request.time_of_day)
        local_now = now.astimezone(zone)
        candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if request.recurrence == "weekly":
            if request.weekday is None or not 0 <= request.weekday <= 6:
                raise ValueError("weekly schedules require weekday from 0 to 6")
            candidate += timedelta(days=(request.weekday - candidate.weekday()) % 7)
        if candidate <= local_now:
            candidate += timedelta(days=7 if request.recurrence == "weekly" else 1)
        return candidate.astimezone(UTC)

    @staticmethod
    def _validate_model(connection, user_id: str, provider_name: str, model_id: str) -> None:
        # Do not allow a stale or forged UI model selection to persist.
        model = connection.execute(select(provider_model_catalog.c.id).join(
            provider_configurations,
            (provider_configurations.c.user_id == provider_model_catalog.c.user_id)
            & (provider_configurations.c.provider == provider_model_catalog.c.provider),
        ).where(
            provider_model_catalog.c.user_id == user_id,
            provider_model_catalog.c.provider == provider_name,
            provider_model_catalog.c.model_id == model_id,
            provider_configurations.c.enabled.is_(True),
            (
                provider_model_catalog.c.is_custom.is_(True)
                | provider_configurations.c.catalog_refreshed_at.is_not(None)
            ),
            (
                (provider_model_catalog.c.catalog_base_url == provider_configurations.c.base_url)
                | (
                    provider_model_catalog.c.catalog_base_url.is_(None)
                    & provider_configurations.c.base_url.is_(None)
                )
            ),
        )).scalar_one_or_none()
        if model is None:
            raise ValueError("model is not authorized")
        provider = connection.execute(select(provider_configurations.c.user_id).where(
            provider_configurations.c.user_id == user_id,
            provider_configurations.c.provider == provider_name,
            provider_configurations.c.enabled.is_(True),
        )).scalar_one_or_none()
        if provider is None:
            raise ValueError("provider is not enabled")

    @staticmethod
    def _validate_permission_mode(value: str | None) -> str | None:
        if value is None:
            return None
        from agentos.code_mode.models import INTERNAL_PERMISSION_MODES, known_permission_mode

        clean = known_permission_mode(value)
        if clean not in INTERNAL_PERMISSION_MODES:
            raise ValueError(f"invalid permission_mode: {value}")
        return clean

    def create(self, user_id: str, request: ScheduledChatInput, *, idempotency_key: str) -> dict[str, object]:
        message = (
            "\n".join(" ".join(line.split()) for line in request.message.splitlines() if line.strip())
            if request.source == "subagent"
            else " ".join(request.message.split())
        )
        if not message or len(message) > 16000:
            raise ValueError("message must be a bounded non-blank string")
        if not request.provider.strip() or not request.model_id.strip():
            raise ValueError("provider and model_id are required")
        self._validate_misfire_grace_seconds(request.misfire_grace_seconds)
        resolved_permission_mode = self._validate_permission_mode(request.permission_mode)
        if request.full_autonomy and request.source != "user":
            raise ValueError("full autonomy can only be set on a schedule the person created")
        if resolved_permission_mode is not None and request.source != "user":
            raise ValueError("permission_mode can only be set on a schedule the person created")
        effective_full_autonomy = bool(
            request.full_autonomy
            or (request.source == "user" and resolved_permission_mode == "full_autonomy")
        )
        if request.subagent_session_full_autonomy and request.source != "subagent":
            raise ValueError("subagent session full autonomy can only be set on a subagent wake schedule")
        wake_origin = None
        if request.wake_origin is not None:
            from agentos.permissions.wake_origin import clean_wake_origin

            if request.source != "subagent":
                raise ValueError("a wake origin can only be set on a subagent wake schedule")
            wake_origin = clean_wake_origin(request.wake_origin)
            if wake_origin is None:
                raise ValueError("invalid wake origin")
        clean_goal_run_id = str(request.goal_run_id or "").strip() or None
        if clean_goal_run_id is not None:
            if request.source != "user" or not request.goal_link_consent:
                raise ValueError("linking a schedule to a /goal requires explicit user consent from the UI")
        next_fire = self.next_fire(request)
        now = self._clock()
        schedule_id, task_id = f"schedule_{uuid4().hex}", f"scheduled_chat_{uuid4().hex}"
        rule = self._rule(request, next_fire)
        self._enforce_min_interval(rule, request.timezone, next_fire, source=request.source)
        misfire_policy = self._build_misfire_policy(rule, request.timezone, next_fire, request.misfire_grace_seconds)
        with self._write_transaction(user_id) as connection:
            existing = connection.execute(select(schedules).where(schedules.c.user_id == user_id, schedules.c.idempotency_key == idempotency_key)).mappings().first()
            if existing is not None:
                return self._public(existing)
            self._enforce_max_active(connection, user_id, source=request.source)
            if clean_goal_run_id is not None:
                goal_owner = connection.execute(
                    select(pipeline_runs.c.user_id).where(pipeline_runs.c.run_id == clean_goal_run_id)
                ).scalar_one_or_none()
                if goal_owner != user_id:
                    raise LookupError("goal run not found")
            if request.project_id:
                project = connection.execute(select(projects.c.workspace_id).where(
                    projects.c.project_id == request.project_id,
                    projects.c.user_id == user_id,
                    projects.c.archived_at.is_(None),
                )).scalar_one_or_none()
                if project is None:
                    raise LookupError("project not found")
                workspace_id = str(project)
            else:
                workspace_id = None
            if request.conversation_id:
                owner = connection.execute(select(conversations.c.user_id).where(
                    conversations.c.conversation_id == request.conversation_id,
                )).scalar_one_or_none()
                if owner != user_id:
                    raise LookupError("conversation not found")
            self._validate_model(connection, user_id, request.provider, request.model_id)
            # The task points back to its schedule through a foreign key. Create
            # the schedule first, then its task, while keeping both writes in
            # this transaction so a partial schedule can never be committed.
            connection.execute(insert(schedules).values(
                schedule_id=schedule_id, user_id=user_id, workspace_id=workspace_id,
                agent_id=f"agent:schedule:{schedule_id}", schedule_type="FUTURE_EXECUTION",
                target={"kind": "TASK", "immutable_ref": task_id, "destination_pool": "AGENT"},
                rule=rule, timezone=request.timezone,
                policies={
                    "misfire": misfire_policy,
                    "overlap": {"kind": "SERIALIZE", "max_active": 1},
                    **({"full_autonomy": True} if effective_full_autonomy else {}),
                    **({"permission_mode": resolved_permission_mode} if resolved_permission_mode is not None else {}),
                    **({"wake_origin": wake_origin} if wake_origin is not None else {}),
                    **(
                        {"subagent_session_full_autonomy": True}
                        if request.subagent_session_full_autonomy
                        else {}
                    ),
                },
                state="ACTIVE", version=1, next_fire_at=next_fire, starts_at=now,
                ends_at=_utc(request.ends_at) if request.ends_at is not None else None,
                idempotency_key=idempotency_key, created_at=now, updated_at=now,
            ))
            connection.execute(insert(scheduled_chat_tasks).values(
                task_id=task_id, schedule_id=schedule_id, user_id=user_id, message=message,
                provider=request.provider, model_id=request.model_id, project_id=request.project_id,
                conversation_id=request.conversation_id,
                goal_run_id=clean_goal_run_id,
                auto_pause_on_goal_complete=bool(request.auto_pause_on_goal_complete),
                created_at=now, updated_at=now,
            ))
        _notify_schedule_activity(user_id)
        return {
            "schedule_id": schedule_id,
            "state": "ACTIVE",
            "next_fire_at": _iso_utc(next_fire),
            "recurrence": request.recurrence,
            "misfire_grace_seconds": misfire_policy.get("grace_seconds"),
            "goal_run_id": clean_goal_run_id,
            "auto_pause_on_goal_complete": bool(request.auto_pause_on_goal_complete),
            "full_autonomy": effective_full_autonomy,
            "permission_mode": resolved_permission_mode or ("full_autonomy" if effective_full_autonomy else None),
            "last_occurrence_state": None,
            "last_reason_code": None,
        }

    @staticmethod
    def _schedule_settings() -> tuple[int, int]:
        """Return (min_interval_minutes, max_active) from user-only settings."""
        try:
            from agentos.settings.loader import load_effective_settings

            effective = load_effective_settings(None)
            data = getattr(effective, "data", effective)
            raw = data.get("schedules") if isinstance(data, Mapping) else None
            cfg = raw if isinstance(raw, Mapping) else {}
        except Exception:
            cfg = {}
        raw_min = cfg.get("minIntervalMinutes", DEFAULT_UI_MIN_INTERVAL_MINUTES)
        raw_max = cfg.get("maxActive", DEFAULT_MAX_ACTIVE_SCHEDULES)
        min_minutes = (
            int(raw_min)
            if isinstance(raw_min, int) and not isinstance(raw_min, bool) and raw_min >= 1
            else DEFAULT_UI_MIN_INTERVAL_MINUTES
        )
        max_active = (
            int(raw_max)
            if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max >= 1
            else DEFAULT_MAX_ACTIVE_SCHEDULES
        )
        return min_minutes, max_active

    def _enforce_min_interval(
        self,
        rule: dict[str, object],
        timezone: str,
        logical_at: datetime,
        *,
        source: str,
    ) -> None:
        if source in EPHEMERAL_SCHEDULE_SOURCES:
            return
        interval = self._interval_seconds_for_rule(rule, timezone, logical_at)
        if interval is None:
            return
        if source == "cron":
            if interval < MODEL_MIN_RECURRING_INTERVAL_SECONDS:
                raise ValueError(
                    "recurring schedules created by the model must have an interval of at least 15 minutes"
                )
            return
        min_minutes, _ = self._schedule_settings()
        min_seconds = max(60, min_minutes * 60)
        if interval < min_seconds:
            raise ValueError(
                f"recurring schedules must have an interval of at least {min_minutes} minutes"
            )

    def _enforce_max_active(
        self,
        connection,
        user_id: str,
        *,
        source: str,
        excluding_schedule_id: str | None = None,
    ) -> None:
        if source in EPHEMERAL_SCHEDULE_SOURCES:
            return
        _, max_active = self._schedule_settings()
        query = select(schedules.c.schedule_id, schedules.c.rule).where(
            schedules.c.user_id == user_id,
            schedules.c.state == "ACTIVE",
        )
        if excluding_schedule_id:
            query = query.where(schedules.c.schedule_id != excluding_schedule_id)
        rows = connection.execute(query).all()
        active_count = sum(
            1
            for row in rows
            if str((dict(row.rule or {})).get("source") or "user") not in EPHEMERAL_SCHEDULE_SOURCES
        )
        if active_count >= max_active:
            raise ValueError(f"maximum of {max_active} active schedules reached for this user")

    @contextmanager
    def _write_transaction(self, user_id: str | None = None) -> Iterator[Any]:
        """Serialize schedule writes atomically (BEGIN IMMEDIATE on SQLite, advisory lock on Postgres)."""
        dialect = getattr(getattr(self._engine, "dialect", None), "name", "")
        if dialect == "sqlite":
            lock = _sqlite_write_lock_for(self._engine)
            with lock:
                with self._engine.connect() as connection:
                    connection.exec_driver_sql("BEGIN IMMEDIATE")
                    try:
                        yield connection
                        connection.commit()
                    except BaseException:
                        connection.rollback()
                        raise
            return
        with self._engine.begin() as connection:
            if dialect.startswith("postgresql") and user_id:
                connection.execute(
                    text("SELECT pg_advisory_xact_lock(hashtext(:lock_key))"),
                    {"lock_key": f"orin:schedules:{user_id}"},
                )
            yield connection

    def pause_for_completed_goal(self, goal_run_id: str, *, user_id: str | None = None) -> int:
        """Pause every ACTIVE schedule linked to ``goal_run_id`` with ``auto_pause_on_goal_complete=True``."""
        clean_id = str(goal_run_id or "").strip()
        if not clean_id:
            return 0
        now = _utc(self._clock())
        affected_users: set[str] = set()
        with self._write_transaction(user_id) as connection:
            effective_user_id = str(user_id).strip() if user_id else None
            if not effective_user_id:
                owner = connection.execute(
                    select(pipeline_runs.c.user_id).where(pipeline_runs.c.run_id == clean_id)
                ).scalar_one_or_none()
                if owner:
                    effective_user_id = str(owner)
            where_clauses = [
                scheduled_chat_tasks.c.goal_run_id == clean_id,
                scheduled_chat_tasks.c.auto_pause_on_goal_complete.is_(True),
                schedules.c.state == "ACTIVE",
            ]
            if effective_user_id:
                where_clauses.append(schedules.c.user_id == effective_user_id)
            rows = connection.execute(
                select(schedules.c.schedule_id, schedules.c.user_id)
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(*where_clauses)
            ).all()
            if not rows:
                return 0
            schedule_ids = [str(r.schedule_id) for r in rows]
            affected_users = {str(r.user_id) for r in rows if r.user_id}
            connection.execute(
                update(schedules)
                .where(
                    schedules.c.schedule_id.in_(schedule_ids),
                    schedules.c.state == "ACTIVE",
                )
                .values(
                    state="PAUSED",
                    next_fire_at=None,
                    auto_paused_reason=AUTO_PAUSE_REASON_GOAL_COMPLETED,
                    version=schedules.c.version + 1,
                    updated_at=now,
                )
            )
            for sid in schedule_ids:
                self._cancel_claimed_occurrences(connection, sid, now)
        for uid in affected_users:
            _notify_schedule_activity(uid)
        return len(schedule_ids)

    @staticmethod
    def _validate_misfire_grace_seconds(value: int | None) -> None:
        if value is None:
            return
        if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 86400:
            raise ValueError("misfire_grace_seconds must be an integer between 0 and 86400")

    def _interval_seconds_for_rule(self, rule: dict[str, object], timezone: str, logical_at: datetime) -> int | None:
        kind = str(rule.get("kind") or "once")
        if kind == "once":
            return None
        if kind == "hourly":
            return 3600
        if kind == "daily":
            return 86400
        if kind == "weekly":
            return 7 * 86400
        if kind == "cron":
            parsed = parse_cron(str(rule.get("cron") or ""))
            logical_at_zone = _stored_utc(logical_at).astimezone(self._zone(timezone))
            t1 = next_after(parsed, logical_at_zone)
            t2 = next_after(parsed, t1)
            return max(60, int((t2 - t1).total_seconds()))
        return None

    def _default_misfire_grace_seconds(self, rule: dict[str, object], timezone: str, logical_at: datetime) -> int | None:
        interval = self._interval_seconds_for_rule(rule, timezone, logical_at)
        if interval is None:
            return None
        return min(int(interval * MISFIRE_GRACE_FRACTION), MISFIRE_GRACE_MAX_SECONDS)

    def _build_misfire_policy(
        self,
        rule: dict[str, object],
        timezone: str,
        logical_at: datetime,
        explicit_grace: int | None,
    ) -> dict[str, object]:
        self._validate_misfire_grace_seconds(explicit_grace)
        kind = str(rule.get("kind") or "once")
        source = str(rule.get("source") or "user")
        if kind == "once" or source in EPHEMERAL_SCHEDULE_SOURCES:
            return {"kind": "FIRE_ONCE_NOW", "grace_seconds": None, "max_occurrences": 1}
        grace = explicit_grace if explicit_grace is not None else self._default_misfire_grace_seconds(rule, timezone, logical_at)
        return {"kind": "SKIP_AFTER_GRACE", "grace_seconds": grace, "max_occurrences": 1}

    def _resolve_misfire_grace_seconds(self, schedule: Mapping[str, Any], logical_at: datetime) -> int | None:
        rule = dict(schedule.get("rule") or {})
        kind = str(rule.get("kind") or "once")
        source = str(rule.get("source") or "user")
        if kind == "once" or source in EPHEMERAL_SCHEDULE_SOURCES:
            return None
        misfire = dict((schedule.get("policies") or {}).get("misfire") or {})
        misfire_kind = misfire.get("kind")
        raw_grace = misfire.get("grace_seconds")
        if misfire_kind == "SKIP_AFTER_GRACE" and isinstance(raw_grace, int) and not isinstance(raw_grace, bool):
            return int(raw_grace)
        if misfire_kind == "FIRE_ONCE_NOW" and "grace_seconds" in misfire and raw_grace is None:
            return None
        return self._default_misfire_grace_seconds(rule, str(schedule["timezone"]), logical_at)

    @staticmethod
    def _rule(request: ScheduledChatInput, next_fire: datetime) -> dict[str, object]:
        return {
            "kind": request.recurrence, "fire_at": next_fire.isoformat() if request.fire_at else None,
            "time_of_day": request.time_of_day, "weekday": request.weekday,
            "anchor_at": next_fire.isoformat(), "cron": request.cron, "source": request.source,
            **({"wake_on_pid": int(request.wake_on_pid)} if request.wake_on_pid is not None else {}),
        }

    def _public_misfire_grace_seconds(self, row: Mapping[str, Any]) -> int | None:
        anchor_raw = row.get("next_fire_at") or row.get("updated_at") or row.get("created_at")
        anchor_dt = _stored_utc(anchor_raw) if isinstance(anchor_raw, datetime) else _utc(self._clock())
        return self._resolve_misfire_grace_seconds(row, anchor_dt)

    def _public(self, row) -> dict[str, object]:
        rule = dict(row["rule"] or {})
        return {
            "schedule_id": str(row["schedule_id"]),
            "state": str(row["state"]),
            "next_fire_at": _iso_utc(row["next_fire_at"]),
            "recurrence": str(rule.get("kind") or "once"),
            "project_id": None,
            "misfire_grace_seconds": self._public_misfire_grace_seconds(row),
        }

    def _enrich_rows(self, connection, user_id: str, rows) -> list[dict[str, object]]:
        if not rows:
            return []
        model_rows = connection.execute(
            select(provider_model_catalog.c.provider, provider_model_catalog.c.model_id, provider_model_catalog.c.display_name)
            .where(provider_model_catalog.c.user_id == user_id)
        ).all()
        model_names = {(str(r.provider), str(r.model_id)): str(r.display_name) for r in model_rows if r.display_name}

        conv_ids = list({str(r["conversation_id"]) for r in rows if r["conversation_id"]})
        conv_meta: dict[str, tuple[str | None, str | None]] = {}
        if conv_ids:
            conv_rows = connection.execute(
                select(conversations.c.conversation_id, conversations.c.title, conversations.c.project_id)
                .where(conversations.c.user_id == user_id, conversations.c.conversation_id.in_(conv_ids))
            ).all()
            conv_meta = {
                str(r.conversation_id): (str(r.title) if r.title else None, str(r.project_id) if r.project_id else None)
                for r in conv_rows
            }

        schedule_ids = [str(r["schedule_id"]) for r in rows]
        latest_occurrence: dict[str, tuple[str | None, str | None]] = {}
        running_schedule_ids: set[str] = set()
        if schedule_ids:
            ranked_occurrences = (
                select(
                    schedule_occurrences.c.schedule_id.label("schedule_id"),
                    schedule_occurrences.c.state.label("state"),
                    schedule_occurrences.c.reason_code.label("reason_code"),
                    func.row_number()
                    .over(
                        partition_by=schedule_occurrences.c.schedule_id,
                        order_by=(
                            schedule_occurrences.c.created_at.desc(),
                            schedule_occurrences.c.occurrence_id.desc(),
                        ),
                    )
                    .label("rn"),
                )
                .where(schedule_occurrences.c.schedule_id.in_(schedule_ids))
                .subquery()
            )
            occ_rows = connection.execute(
                select(
                    ranked_occurrences.c.schedule_id,
                    ranked_occurrences.c.state,
                    ranked_occurrences.c.reason_code,
                ).where(ranked_occurrences.c.rn == 1)
            ).all()
            for occ in occ_rows:
                latest_occurrence[str(occ.schedule_id)] = (
                    str(occ.state) if occ.state else None,
                    str(occ.reason_code) if occ.reason_code else None,
                )
            open_occ_rows = connection.execute(
                select(
                    schedule_occurrences.c.schedule_id,
                    schedule_occurrences.c.state,
                    schedule_occurrences.c.dispatch_id,
                ).where(
                    schedule_occurrences.c.schedule_id.in_(schedule_ids),
                    schedule_occurrences.c.state.in_(("CLAIMED", "DISPATCHED")),
                )
            ).all()
            dispatched_turns: dict[str, str] = {}
            for occ in open_occ_rows:
                sid = str(occ.schedule_id)
                if str(occ.state) == "CLAIMED":
                    running_schedule_ids.add(sid)
                elif occ.dispatch_id and str(occ.dispatch_id).startswith("chat:"):
                    dispatched_turns[str(occ.dispatch_id)[5:]] = sid
            if dispatched_turns:
                active_turn_ids = connection.execute(
                    select(conversation_turns.c.turn_id).where(
                        conversation_turns.c.turn_id.in_(list(dispatched_turns.keys())),
                        conversation_turns.c.state.in_(("queued", "starting", "running", "waiting_user")),
                    )
                ).scalars().all()
                for tid in active_turn_ids:
                    sid = dispatched_turns.get(str(tid))
                    if sid:
                        running_schedule_ids.add(sid)

        items: list[dict[str, object]] = []
        for row in rows:
            rule = dict(row["rule"] or {})
            source = str(rule.get("source") or "user")
            # A wakeup or monitor wake that already ran is an implementation detail; pending ones stay cancellable here.
            if source in TOOL_SCHEDULE_SOURCES and row["state"] != "ACTIVE":
                continue
            conv_id = str(row["conversation_id"]) if row["conversation_id"] else None
            conv_title, conv_project_id = conv_meta.get(conv_id, (None, None)) if conv_id else (None, None)
            provider = str(row["provider"])
            model_id = str(row["model_id"])
            sid = str(row["schedule_id"])
            last_occ_state, last_reason = latest_occurrence.get(sid, (None, None))
            policies_dict = dict(row["policies"] or {})
            effective_full_autonomy = source == "user" and policies_dict.get("full_autonomy") is True
            raw_policy_mode = policies_dict.get("permission_mode")
            policy_permission_mode = (
                str(raw_policy_mode)
                if isinstance(raw_policy_mode, str) and raw_policy_mode.strip()
                else ("full_autonomy" if effective_full_autonomy else None)
            )
            items.append({
                **self._public(row),
                "project_id": row["project_id"],
                "conversation_project_id": conv_project_id,
                "conversation_title": conv_title,
                "message": row["message"],
                "provider": provider,
                "model_id": model_id,
                "model_display_name": model_names.get((provider, model_id)),
                "conversation_id": conv_id,
                "source": source,
                "timezone": str(row["timezone"]),
                "cron": rule.get("cron") if rule.get("kind") == "cron" else None,
                "time_of_day": rule.get("time_of_day"),
                "weekday": rule.get("weekday"),
                "fire_at": rule.get("fire_at"),
                "ends_at": _iso_utc(row["ends_at"]),
                "last_occurrence_state": last_occ_state,
                "last_reason_code": last_reason,
                "consecutive_failures": int(row.get("consecutive_failures") or 0),
                "last_run_at": _iso_utc(row.get("last_run_at")),
                "last_status": str(row["last_status"]) if row.get("last_status") else None,
                "last_error": str(row["last_error"]) if row.get("last_error") else None,
                "last_turn_id": str(row["last_turn_id"]) if row.get("last_turn_id") else None,
                "auto_paused_reason": str(row["auto_paused_reason"]) if row.get("auto_paused_reason") else None,
                "enabled_at": _iso_utc(row.get("enabled_at")),
                "is_running": sid in running_schedule_ids,
                "goal_run_id": str(row["goal_run_id"]) if row.get("goal_run_id") else None,
                "auto_pause_on_goal_complete": bool(
                    row["auto_pause_on_goal_complete"] if row.get("auto_pause_on_goal_complete") is not None else True
                ),
                "full_autonomy": effective_full_autonomy,
                "permission_mode": policy_permission_mode,
                "created_at": _iso_utc(row["created_at"]),
                "updated_at": _iso_utc(row["updated_at"]),
            })
        return items

    def list(self, user_id: str) -> dict[str, object]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    schedules,
                    scheduled_chat_tasks.c.project_id,
                    scheduled_chat_tasks.c.message,
                    scheduled_chat_tasks.c.provider,
                    scheduled_chat_tasks.c.model_id,
                    scheduled_chat_tasks.c.conversation_id,
                    scheduled_chat_tasks.c.goal_run_id,
                    scheduled_chat_tasks.c.auto_pause_on_goal_complete,
                )
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(schedules.c.user_id == user_id).order_by(schedules.c.created_at.desc())
            ).mappings().all()
            items = self._enrich_rows(connection, user_id, rows)
        return {"items": items}

    def update(self, user_id: str, schedule_id: str, patch: ScheduledChatUpdate) -> dict[str, object]:
        """Update message, model/provider, recurrence, timezone, project, misfire grace, or ACTIVE/PAUSED state."""
        self._validate_misfire_grace_seconds(patch.misfire_grace_seconds)
        now = _utc(self._clock())
        with self._write_transaction(user_id) as connection:
            row = connection.execute(
                select(
                    schedules,
                    scheduled_chat_tasks.c.task_id,
                    scheduled_chat_tasks.c.project_id,
                    scheduled_chat_tasks.c.message,
                    scheduled_chat_tasks.c.provider,
                    scheduled_chat_tasks.c.model_id,
                    scheduled_chat_tasks.c.conversation_id,
                    scheduled_chat_tasks.c.goal_run_id,
                    scheduled_chat_tasks.c.auto_pause_on_goal_complete,
                )
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id)
            ).mappings().first()
            if row is None:
                raise LookupError("schedule not found")

            current_rule = dict(row["rule"] or {})
            source = str(current_rule.get("source") or "user")

            if patch.message is not None:
                new_message = "\n".join(line.strip() for line in patch.message.splitlines()).strip()
                if not new_message or len(new_message) > 16000:
                    raise ValueError("message must be a bounded non-blank string")
            else:
                new_message = str(row["message"])

            if patch.provider is not None or patch.model_id is not None:
                new_provider = (patch.provider or "").strip()
                new_model_id = (patch.model_id or "").strip()
                if not new_provider or not new_model_id:
                    raise ValueError("provider and model_id are required")
                self._validate_model(connection, user_id, new_provider, new_model_id)
            else:
                new_provider = str(row["provider"])
                new_model_id = str(row["model_id"])

            if patch.project_id_set:
                if patch.project_id:
                    project = connection.execute(select(projects.c.workspace_id).where(
                        projects.c.project_id == patch.project_id,
                        projects.c.user_id == user_id,
                        projects.c.archived_at.is_(None),
                    )).scalar_one_or_none()
                    if project is None:
                        raise LookupError("project not found")
                    new_project_id: str | None = patch.project_id
                    new_workspace_id: str | None = str(project)
                else:
                    new_project_id = None
                    new_workspace_id = None
            else:
                new_project_id = row["project_id"]
                new_workspace_id = row["workspace_id"]

            new_timezone = patch.timezone if patch.timezone is not None else str(row["timezone"])
            self._zone(new_timezone)

            if patch.state is not None:
                if patch.state not in ("ACTIVE", "PAUSED"):
                    raise ValueError("state must be ACTIVE or PAUSED")
                new_state = patch.state
            else:
                new_state = str(row["state"])

            recurrence_changed = patch.recurrence is not None
            timezone_changed = patch.timezone is not None and patch.timezone != str(row["timezone"])
            becoming_active = new_state == "ACTIVE" and str(row["state"]) != "ACTIVE"

            if recurrence_changed:
                new_kind = str(patch.recurrence)
                req = ScheduledChatInput(
                    message=new_message,
                    provider=new_provider,
                    model_id=new_model_id,
                    timezone=new_timezone,
                    recurrence=new_kind,
                    fire_at=patch.fire_at,
                    time_of_day=patch.time_of_day,
                    weekday=patch.weekday,
                    cron=patch.cron,
                    project_id=new_project_id,
                    source=source,
                    wake_on_pid=current_rule.get("wake_on_pid") if isinstance(current_rule.get("wake_on_pid"), int) else None,
                )
                if new_state == "ACTIVE":
                    next_fire: datetime | None = self.next_fire(req)
                    new_rule = self._rule(req, next_fire)
                else:
                    # Validate the rule even while paused so resuming later is always valid.
                    if new_kind == "once" and req.fire_at is None:
                        raise ValueError("once schedules require fire_at")
                    if new_kind == "cron":
                        parse_cron(str(req.cron or ""))
                    elif new_kind in ("daily", "weekly"):
                        self._time(req.time_of_day)
                        if new_kind == "weekly" and (req.weekday is None or not 0 <= req.weekday <= 6):
                            raise ValueError("weekly schedules require weekday from 0 to 6")
                    elif new_kind not in RULES:
                        raise ValueError("unsupported recurrence")
                    anchor = _utc(req.fire_at) if (req.fire_at is not None and req.fire_at.tzinfo is not None) else (
                        req.fire_at.replace(tzinfo=self._zone(new_timezone)).astimezone(UTC) if req.fire_at is not None else now
                    )
                    next_fire = None
                    new_rule = self._rule(req, anchor)
            elif new_state == "PAUSED":
                next_fire = None
                new_rule = current_rule
            elif timezone_changed or becoming_active:
                cur_kind = str(current_rule.get("kind") or "once")
                raw_fire_at = current_rule.get("fire_at")
                parsed_fire_at = datetime.fromisoformat(raw_fire_at) if isinstance(raw_fire_at, str) and raw_fire_at else None
                req = ScheduledChatInput(
                    message=new_message,
                    provider=new_provider,
                    model_id=new_model_id,
                    timezone=new_timezone,
                    recurrence=cur_kind,
                    fire_at=parsed_fire_at,
                    time_of_day=str(current_rule.get("time_of_day")) if current_rule.get("time_of_day") else None,
                    weekday=current_rule.get("weekday") if isinstance(current_rule.get("weekday"), int) else None,
                    cron=str(current_rule.get("cron")) if current_rule.get("cron") else None,
                    project_id=new_project_id,
                    source=source,
                    wake_on_pid=current_rule.get("wake_on_pid") if isinstance(current_rule.get("wake_on_pid"), int) else None,
                )
                if new_state == "ACTIVE":
                    next_fire = self.next_fire(req)
                    new_rule = self._rule(req, next_fire)
                else:
                    next_fire = row["next_fire_at"]
                    new_rule = current_rule
            else:
                next_fire = row["next_fire_at"]
                new_rule = current_rule

            misfire_changed = patch.misfire_grace_seconds is not None or patch.misfire_grace_seconds_set
            current_policies = dict(row["policies"] or {})
            full_autonomy_changed = patch.full_autonomy is not None
            permission_mode_changed = patch.permission_mode_set or patch.permission_mode is not None
            resolved_permission_mode = (
                self._validate_permission_mode(patch.permission_mode)
                if permission_mode_changed
                else None
            )
            if full_autonomy_changed:
                if patch.full_autonomy and source != "user":
                    raise ValueError("full autonomy can only be set on a schedule the person created")
                current_policies = {**current_policies, "full_autonomy": bool(patch.full_autonomy)}
            if permission_mode_changed:
                if resolved_permission_mode is not None and source in TOOL_SCHEDULE_SOURCES:
                    raise ValueError("permission_mode cannot be set on an internal tool wake schedule")
                current_policies = {**current_policies}
                if resolved_permission_mode is None:
                    current_policies.pop("permission_mode", None)
                else:
                    current_policies["permission_mode"] = resolved_permission_mode
                    if source == "user" and not full_autonomy_changed:
                        if resolved_permission_mode == "full_autonomy":
                            current_policies["full_autonomy"] = True
                        else:
                            current_policies.pop("full_autonomy", None)
            if recurrence_changed or misfire_changed:
                explicit_grace = patch.misfire_grace_seconds if misfire_changed else None
                anchor_dt = next_fire or (_stored_utc(row["next_fire_at"]) if row["next_fire_at"] else now)
                new_policies = {
                    **current_policies,
                    "misfire": self._build_misfire_policy(new_rule, new_timezone, anchor_dt, explicit_grace),
                }
            else:
                new_policies = current_policies
            if full_autonomy_changed and not patch.full_autonomy:
                new_policies.pop("full_autonomy", None)
                if not permission_mode_changed and new_policies.get("permission_mode") == "full_autonomy":
                    new_policies.pop("permission_mode", None)
            # The wake origin describes the text the session wrote; any edit drops it, so an edited wake runs restricted.
            new_policies.pop("wake_origin", None)
            new_policies.pop("subagent_session_full_autonomy", None)

            becoming_active = new_state == "ACTIVE" and str(row["state"]) != "ACTIVE"
            if recurrence_changed or timezone_changed:
                anchor_for_interval = next_fire or now
                self._enforce_min_interval(new_rule, new_timezone, anchor_for_interval, source=source)
            if becoming_active:
                self._enforce_max_active(connection, user_id, source=source, excluding_schedule_id=schedule_id)
            schedule_values: dict[str, object] = {
                "workspace_id": new_workspace_id,
                "rule": new_rule,
                "timezone": new_timezone,
                "policies": new_policies,
                "state": new_state,
                "next_fire_at": next_fire,
                "version": schedules.c.version + 1,
                "updated_at": now,
            }
            if becoming_active:
                schedule_values["consecutive_failures"] = 0
                schedule_values["auto_paused_reason"] = None
                schedule_values["enabled_at"] = now

            connection.execute(
                update(schedules)
                .where(schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id)
                .values(**schedule_values)
            )
            if new_state == "PAUSED":
                self._cancel_claimed_occurrences(connection, schedule_id, now)
            if patch.goal_run_id_set:
                new_goal_run_id = str(patch.goal_run_id or "").strip() or None
                if new_goal_run_id is not None:
                    if new_goal_run_id != row["goal_run_id"] and (source != "user" or not patch.goal_link_consent):
                        raise ValueError("linking a schedule to a /goal requires explicit user consent from the UI")
                    goal_owner = connection.execute(
                        select(pipeline_runs.c.user_id).where(pipeline_runs.c.run_id == new_goal_run_id)
                    ).scalar_one_or_none()
                    if goal_owner != user_id:
                        raise LookupError("goal run not found")
            else:
                new_goal_run_id = row["goal_run_id"]

            new_auto_pause_on_goal_complete = (
                bool(patch.auto_pause_on_goal_complete)
                if patch.auto_pause_on_goal_complete is not None
                else bool(row["auto_pause_on_goal_complete"])
            )

            connection.execute(
                update(scheduled_chat_tasks)
                .where(scheduled_chat_tasks.c.schedule_id == schedule_id, scheduled_chat_tasks.c.user_id == user_id)
                .values(
                    message=new_message,
                    provider=new_provider,
                    model_id=new_model_id,
                    project_id=new_project_id,
                    goal_run_id=new_goal_run_id,
                    auto_pause_on_goal_complete=new_auto_pause_on_goal_complete,
                    updated_at=now,
                )
            )
            updated_row = connection.execute(
                select(
                    schedules,
                    scheduled_chat_tasks.c.project_id,
                    scheduled_chat_tasks.c.message,
                    scheduled_chat_tasks.c.provider,
                    scheduled_chat_tasks.c.model_id,
                    scheduled_chat_tasks.c.conversation_id,
                    scheduled_chat_tasks.c.goal_run_id,
                    scheduled_chat_tasks.c.auto_pause_on_goal_complete,
                )
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id)
            ).mappings().one()
            enriched = self._enrich_rows(connection, user_id, [updated_row])
        _notify_schedule_activity(user_id)
        return enriched[0] if enriched else self._public(updated_row)

    def list_for_conversation(self, user_id: str, conversation_id: str, *, sources: tuple[str, ...]) -> list[dict[str, object]]:
        """Active schedules a tool made for one of this person's conversations, oldest first."""
        with self._engine.connect() as connection:
            rows = connection.execute(select(schedules, scheduled_chat_tasks.c.message).join(
                scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id,
            ).where(
                schedules.c.user_id == user_id, scheduled_chat_tasks.c.conversation_id == conversation_id,
                schedules.c.state == "ACTIVE",
            ).order_by(schedules.c.created_at)).mappings().all()
        out: list[dict[str, object]] = []
        for row in rows:
            rule = dict(row["rule"] or {})
            if str(rule.get("source") or "user") not in sources:
                continue
            out.append({
                **self._public(row), "message": row["message"], "cron": rule.get("cron"),
                "source": rule.get("source"), "ends_at": _iso_utc(row["ends_at"]), "timezone": str(row["timezone"]),
                "wake_on_pid": rule.get("wake_on_pid"),
            })
        return out

    def trigger_wakeup_for_pid(
        self,
        user_id: str,
        conversation_id: str,
        pid: int,
        *,
        exit_notice: str = "",
        worker_id: str = "process-watch",
    ) -> str | None:
        """Fire an active wakeup bound to ``pid`` immediately through ``run_due`` with ``exit_notice`` appended."""
        now = _utc(self._clock())
        target_schedule_id: str | None = None
        with self._engine.begin() as connection:
            rows = connection.execute(
                select(schedules, scheduled_chat_tasks.c.task_id, scheduled_chat_tasks.c.message)
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(
                    schedules.c.user_id == user_id,
                    scheduled_chat_tasks.c.conversation_id == conversation_id,
                    schedules.c.state == "ACTIVE",
                )
                .order_by(schedules.c.created_at)
            ).mappings().all()
            for row in rows:
                rule = dict(row["rule"] or {})
                if str(rule.get("source") or "user") != "wakeup":
                    continue
                if rule.get("wake_on_pid") != pid:
                    continue
                target_schedule_id = str(row["schedule_id"])
                base_msg = str(row["message"] or "").strip()
                clean_notice = str(exit_notice or "").strip()
                new_msg = f"{base_msg}\n\n{clean_notice}"[:16000] if clean_notice else base_msg
                connection.execute(
                    update(scheduled_chat_tasks)
                    .where(scheduled_chat_tasks.c.task_id == row["task_id"])
                    .values(message=new_msg, updated_at=now)
                )
                connection.execute(
                    update(schedules)
                    .where(schedules.c.schedule_id == target_schedule_id, schedules.c.state == "ACTIVE")
                    .values(next_fire_at=now, updated_at=now)
                )
                break
        if target_schedule_id is None:
            return None
        self.run_due(worker_id=worker_id, due_before=now)
        return target_schedule_id

    def count_created_since(self, user_id: str, conversation_id: str, *, source: str, since: datetime) -> int:
        """How many schedules a tool made for this conversation since ``since``, in any state (W4 wakeup cap)."""
        with self._engine.connect() as connection:
            rules = connection.execute(select(schedules.c.rule).join(
                scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id,
            ).where(
                schedules.c.user_id == user_id, scheduled_chat_tasks.c.conversation_id == conversation_id,
                schedules.c.created_at >= _utc(since),
            )).scalars().all()
        return sum(1 for rule in rules if str(dict(rule or {}).get("source") or "user") == source)

    @staticmethod
    def _cancel_claimed_occurrences(connection, schedule_id: str, now: datetime) -> None:
        connection.execute(
            update(schedule_occurrences)
            .where(
                schedule_occurrences.c.schedule_id == schedule_id,
                schedule_occurrences.c.state == "CLAIMED",
                schedule_occurrences.c.execution_id.is_(None),
            )
            .values(
                state="CANCELLED",
                reason_code=None,
                claim_id=None,
                claim_owner=None,
                claim_expires_at=None,
                version=schedule_occurrences.c.version + 1,
                updated_at=now,
            )
        )

    def cancel(self, user_id: str, schedule_id: str) -> bool:
        now = self._clock()
        with self._engine.begin() as connection:
            result = connection.execute(update(schedules).where(
                schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id,
                schedules.c.state.in_(("ACTIVE", "PAUSED")),
            ).values(state="CANCELLED", version=schedules.c.version + 1, next_fire_at=None, updated_at=now))
            if result.rowcount:
                self._cancel_claimed_occurrences(connection, schedule_id, now)
        return bool(result.rowcount)

    def delete(self, user_id: str, schedule_id: str) -> bool:
        """Permanently delete a user's schedule and its occurrences/task, from any state."""
        with self._engine.begin() as connection:
            exists = connection.execute(
                select(schedules.c.schedule_id)
                .where(schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id)
            ).scalar_one_or_none()
            if exists is None:
                return False
            busy = connection.execute(
                select(schedule_occurrences.c.occurrence_id)
                .where(
                    schedule_occurrences.c.schedule_id == schedule_id,
                    schedule_occurrences.c.state.in_(("CLAIMED", "MATERIALIZED")),
                )
                .limit(1)
            ).first()
            if busy is not None:
                raise RuntimeError("schedule has a run in flight")
            connection.execute(delete(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id))
            connection.execute(delete(scheduled_chat_tasks).where(scheduled_chat_tasks.c.schedule_id == schedule_id))
            connection.execute(delete(schedules).where(schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id))
        return True

    def run_due(self, *, worker_id: str, due_before: datetime | None = None) -> tuple[str, ...]:
        """Claim due occurrences, create one normal chat turn, and advance safely."""
        now = _utc(self._clock())
        due = _utc(due_before) if due_before is not None else now
        ref_now = max(now, due)
        claimed: list[tuple[str, str, int]] = []
        with self._engine.begin() as connection:
            # A deactivated profile's schedules pause; an owner without an
            # account row (the local install) keeps firing as before.
            inactive_owners = select(users.c.user_id).where(users.c.active.is_(False))
            # A process may die after creating the chat turn but before writing
            # the occurrence receipt. Replaying the same occurrence is safe:
            # the chat-store idempotency key is derived from occurrence_id.
            # Paused/cancelled schedules and deactivated profiles stop reclaiming
            # backed-off occurrences, while EXPIRED (once / past ends_at) still
            # finishes its already-claimed final occurrence.
            expired = connection.execute(
                select(
                    schedule_occurrences.c.schedule_id,
                    schedule_occurrences.c.occurrence_id,
                    schedule_occurrences.c.state_fencing_token,
                )
                .join(schedules, schedules.c.schedule_id == schedule_occurrences.c.schedule_id)
                .where(
                    schedule_occurrences.c.state == "CLAIMED",
                    schedule_occurrences.c.claim_expires_at <= due,
                    schedules.c.state.notin_(("PAUSED", "CANCELLED")),
                    schedules.c.user_id.not_in(inactive_owners),
                )
                .with_for_update()
            ).mappings().all()
            for item in expired:
                sched_id = str(item["schedule_id"])
                occ_id = str(item["occurrence_id"])
                # W4-R7: preserve busy-conversation deferral without delaying retry by the lease duration.
                if self._conversation_busy(connection, sched_id):
                    continue
                current_fence = int(item["state_fencing_token"] or 0)
                next_fence = current_fence + 1
                reclaimed = connection.execute(
                    update(schedule_occurrences)
                    .where(
                        schedule_occurrences.c.occurrence_id == occ_id,
                        schedule_occurrences.c.state == "CLAIMED",
                        schedule_occurrences.c.state_fencing_token == current_fence,
                    )
                    .values(
                        claim_id=f"claim:{occ_id}:{next_fence}",
                        claim_owner=worker_id,
                        claim_expires_at=ref_now + timedelta(seconds=CLAIM_LEASE_SECONDS),
                        state_fencing_token=next_fence,
                        updated_at=ref_now,
                    )
                )
                if reclaimed.rowcount == 1:
                    claimed.append((sched_id, occ_id, next_fence))
            rows = connection.execute(select(schedules).where(
                schedules.c.state == "ACTIVE", schedules.c.next_fire_at <= due,
                schedules.c.user_id.not_in(inactive_owners),
            ).with_for_update()).mappings().all()
            for schedule in rows:
                active = connection.execute(select(schedule_occurrences.c.occurrence_id).where(
                    schedule_occurrences.c.schedule_id == schedule["schedule_id"],
                    schedule_occurrences.c.state.in_(("CLAIMED", "MATERIALIZED")),
                )).scalar_one_or_none()
                if active is not None:
                    continue
                # W4-R7: a busy conversation defers the run. Nothing is claimed and next_fire_at stays, so a later poll retries it.
                if self._conversation_busy(connection, str(schedule["schedule_id"])):
                    continue
                logical_at = _stored_utc(schedule["next_fire_at"])
                occurrence_id = f"{schedule['schedule_id']}:{schedule['version']}:{logical_at.isoformat()}"
                existing = connection.execute(select(schedule_occurrences.c.occurrence_id).where(schedule_occurrences.c.occurrence_id == occurrence_id)).scalar_one_or_none()
                if existing is not None:
                    continue
                rule = dict(schedule["rule"] or {})
                grace = self._resolve_misfire_grace_seconds(schedule, logical_at)
                lateness = (ref_now - logical_at).total_seconds()
                if grace is not None and lateness > grace:
                    connection.execute(insert(schedule_occurrences).values(
                        occurrence_id=occurrence_id, schedule_id=schedule["schedule_id"], schedule_version=schedule["version"], logical_scheduled_at=logical_at,
                        state="SKIPPED", version=1, state_fencing_token=0, claim_id=None, claim_owner=None,
                        claim_expires_at=None, execution_id=None, dispatch_id=None, dispatch_attempt_count=0,
                        reason_code="missed_window", created_at=ref_now, updated_at=ref_now,
                    ))
                    next_at = self._next_after_rule(rule, str(schedule["timezone"]), logical_at, ref_now)
                    ends_at = schedule.get("ends_at")
                    if next_at is not None and ends_at is not None and next_at > _stored_utc(ends_at):
                        next_at = None
                    values: dict[str, object] = {"next_fire_at": next_at, "updated_at": ref_now}
                    if next_at is None:
                        values["state"] = "EXPIRED"
                    connection.execute(update(schedules).where(schedules.c.schedule_id == schedule["schedule_id"], schedules.c.version == schedule["version"]).values(**values))
                    continue
                fence = 1
                connection.execute(insert(schedule_occurrences).values(
                    occurrence_id=occurrence_id, schedule_id=schedule["schedule_id"], schedule_version=schedule["version"], logical_scheduled_at=logical_at,
                    state="CLAIMED", version=1, state_fencing_token=fence, claim_id=f"claim:{occurrence_id}:{fence}", claim_owner=worker_id,
                    claim_expires_at=ref_now + timedelta(seconds=CLAIM_LEASE_SECONDS), execution_id=None, dispatch_id=None, dispatch_attempt_count=0, reason_code=None, created_at=ref_now, updated_at=ref_now,
                ))
                next_at = self._next_after_rule(rule, str(schedule["timezone"]), logical_at, ref_now)
                ends_at = schedule.get("ends_at")
                if next_at is not None and ends_at is not None and next_at > _stored_utc(ends_at):
                    next_at = None  # past its end: this was the last run
                values = {"next_fire_at": next_at, "updated_at": ref_now}
                if next_at is None:
                    values["state"] = "EXPIRED"
                connection.execute(update(schedules).where(schedules.c.schedule_id == schedule["schedule_id"], schedules.c.version == schedule["version"]).values(**values))
                claimed.append((str(schedule["schedule_id"]), occurrence_id, fence))
        completed: list[str] = []
        for schedule_id, occurrence_id, fence in claimed:
            try:
                if self._materialize(schedule_id, occurrence_id, expected_fence=fence):
                    completed.append(occurrence_id)
            except _DeferredRun:
                # W4-R7: the claim stays durable and is retried at a later poll; no turn is created.
                continue
            except Exception as error:
                self._record_materialize_failure(
                    schedule_id,
                    occurrence_id,
                    error,
                    reference_now=ref_now,
                    expected_fence=fence,
                )
                continue
        self._maybe_prune()
        return tuple(completed)

    def _record_materialize_failure(
        self,
        schedule_id: str,
        occurrence_id: str,
        error: Exception,
        *,
        reference_now: datetime | None = None,
        expected_fence: int | None = None,
    ) -> None:
        clock_now = _utc(self._clock())
        ref_now = max(clock_now, _utc(reference_now)) if reference_now is not None else clock_now
        is_permanent = isinstance(error, _PermanentMaterializeError)
        reason_code = error.reason_code if is_permanent else "materialize_error"
        permanent_failure_event: dict[str, Any] | None = None
        with self._engine.begin() as connection:
            current = connection.execute(
                select(
                    schedule_occurrences.c.dispatch_attempt_count,
                    schedule_occurrences.c.state,
                    schedule_occurrences.c.state_fencing_token,
                ).where(schedule_occurrences.c.occurrence_id == occurrence_id)
            ).mappings().first()
            if current is None or str(current["state"]) != "CLAIMED":
                return
            if expected_fence is not None and int(current["state_fencing_token"] or 0) != expected_fence:
                return
            where_clauses = [
                schedule_occurrences.c.occurrence_id == occurrence_id,
                schedule_occurrences.c.state == "CLAIMED",
            ]
            if expected_fence is not None:
                where_clauses.append(schedule_occurrences.c.state_fencing_token == expected_fence)
            next_attempt = int(current["dispatch_attempt_count"] or 0) + 1
            _LOGGER.warning(
                "scheduled_chat materialize failed schedule_id=%s occurrence_id=%s attempt=%d permanent=%s reason=%s",
                schedule_id,
                occurrence_id,
                next_attempt,
                is_permanent,
                reason_code,
                exc_info=not is_permanent,
            )
            if is_permanent or next_attempt >= MAX_DISPATCH_ATTEMPTS:
                clean_error = redact_text(str(error) or reason_code).strip()[:512] or reason_code
                connection.execute(
                    update(schedule_occurrences)
                    .where(*where_clauses)
                    .values(
                        state="FAILED",
                        dispatch_attempt_count=next_attempt,
                        reason_code=reason_code[:96],
                        error_message=clean_error,
                        finished_at=ref_now,
                        claim_id=None,
                        claim_owner=None,
                        claim_expires_at=None,
                        version=schedule_occurrences.c.version + 1,
                        updated_at=ref_now,
                    )
                )
                sched_row = connection.execute(
                    select(
                        schedules,
                        scheduled_chat_tasks.c.message,
                        scheduled_chat_tasks.c.conversation_id,
                    )
                    .outerjoin(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                    .where(schedules.c.schedule_id == schedule_id)
                ).mappings().first()
                if sched_row is not None:
                    rule = dict(sched_row["rule"] or {})
                    sched_source = str(rule.get("source") or "user").strip().lower()
                    rule_kind = str(rule.get("kind") or "once").strip().lower()
                    prev_failures = int(sched_row.get("consecutive_failures") or 0)
                    next_failures = prev_failures + 1
                    auto_paused = False
                    sched_updates: dict[str, object] = {
                        "consecutive_failures": next_failures,
                        "last_status": "failed",
                        "last_error": clean_error,
                        "last_run_at": ref_now,
                        "updated_at": ref_now,
                    }
                    if sched_source not in FATIGUE_EXEMPT_SOURCES and next_failures >= FATIGUE_AUTO_PAUSE_THRESHOLD:
                        sched_updates["state"] = "PAUSED"
                        sched_updates["auto_paused_reason"] = AUTO_PAUSE_REASON_FAILURES
                        auto_paused = True
                    connection.execute(
                        update(schedules)
                        .where(schedules.c.schedule_id == schedule_id)
                        .values(**sched_updates)
                    )
                    if auto_paused:
                        self._cancel_claimed_occurrences(connection, schedule_id, ref_now)
                    permanent_failure_event = {
                        "user_id": str(sched_row["user_id"]),
                        "schedule_id": schedule_id,
                        "conversation_id": str(sched_row["conversation_id"]) if sched_row.get("conversation_id") else None,
                        "message": str(sched_row.get("message") or ""),
                        "source": sched_source,
                        "rule_kind": rule_kind,
                        "report_to_pulse": rule.get("report_to_pulse"),
                        "report_requested": bool(rule.get("report_to_pulse") or rule.get("notify_on_complete")),
                        "error": clean_error,
                        "auto_paused": auto_paused,
                        "consecutive_failures": next_failures,
                    }
            else:
                backoff = DISPATCH_BACKOFF_SECONDS[min(next_attempt - 1, len(DISPATCH_BACKOFF_SECONDS) - 1)]
                connection.execute(
                    update(schedule_occurrences)
                    .where(*where_clauses)
                    .values(
                        dispatch_attempt_count=next_attempt,
                        reason_code=reason_code[:96],
                        claim_expires_at=ref_now + timedelta(seconds=backoff),
                        version=schedule_occurrences.c.version + 1,
                        updated_at=ref_now,
                    )
                )

        if permanent_failure_event is not None:
            try:
                from agentos.pulse.task_events import emit_pulse_task_finished

                uid = str(permanent_failure_event["user_id"]).strip()
                sched_source = str(permanent_failure_event["source"])
                is_user_schedule = sched_source not in TOOL_SCHEDULE_SOURCES
                explicit_opt_out = permanent_failure_event.get("report_to_pulse") is False
                effective_report_requested = bool(permanent_failure_event["report_requested"]) or (
                    is_user_schedule and not explicit_opt_out
                )
                effective_urgent = is_user_schedule and not explicit_opt_out
                raw_msg = str(permanent_failure_event.get("message") or "").strip()
                sched_title = raw_msg.splitlines()[0][:100] if raw_msg else schedule_id
                if uid:
                    emit_pulse_task_finished(
                        self._engine,
                        user_id=uid,
                        source="schedule",
                        title=sched_title,
                        status="failed",
                        conversation_id=permanent_failure_event.get("conversation_id"),
                        schedule_id=schedule_id,
                        error=str(permanent_failure_event.get("error") or reason_code),
                        schedule_source=sched_source,
                        is_recurring=(str(permanent_failure_event["rule_kind"]) != "once"),
                        report_requested=effective_report_requested,
                        urgent=effective_urgent,
                        auto_paused=bool(permanent_failure_event["auto_paused"]),
                        consecutive_failures=int(permanent_failure_event["consecutive_failures"] or 0),
                        ensure_primary_if_missing=is_user_schedule and not explicit_opt_out,
                        now=ref_now,
                    )
            except Exception:
                _LOGGER.warning(
                    "could not emit pulse.task.finished for failed schedule materialization %s",
                    schedule_id,
                    exc_info=True,
                )

    def _next_after_rule(self, rule: dict[str, object], timezone: str, logical_at: datetime, now: datetime) -> datetime | None:
        """The first run strictly after the later of the logical time and now (W4-R8): missed runs coalesce into one."""
        kind = str(rule.get("kind") or "once")
        if kind == "once":
            return None
        base = max(logical_at, now)
        if kind == "hourly":
            # The grid stays anchored to the logical time, so a late poll does not drift the schedule.
            return logical_at + (((base - logical_at) // timedelta(hours=1)) + 1) * timedelta(hours=1)
        zone = self._zone(timezone)
        if kind == "cron":
            return next_after(parse_cron(str(rule.get("cron") or "")), base.astimezone(zone)).astimezone(UTC)
        request = ScheduledChatInput("x", "x", "x", timezone, kind, time_of_day=str(rule.get("time_of_day") or ""), weekday=rule.get("weekday") if isinstance(rule.get("weekday"), int) else None)
        return self.next_fire(request, after=base + timedelta(seconds=1))

    @staticmethod
    def _conversation_busy(connection, schedule_id: str) -> bool:
        """W4-R7: whether the conversation a schedule is bound to has a turn that waits on the person, queued or running."""
        conversation_id = connection.execute(select(scheduled_chat_tasks.c.conversation_id).where(
            scheduled_chat_tasks.c.schedule_id == schedule_id,
        )).scalar_one_or_none()
        if conversation_id is None:
            return False
        return connection.execute(select(conversation_turns.c.turn_id).where(
            conversation_turns.c.conversation_id == conversation_id,
            conversation_turns.c.state.in_(BUSY_TURN_STATES),
        ).limit(1)).first() is not None

    def _materialize(
        self,
        schedule_id: str,
        occurrence_id: str,
        *,
        expected_fence: int | None = None,
    ) -> bool:
        with self._engine.connect() as connection:
            schedule_state = connection.execute(
                select(schedules.c.state).where(schedules.c.schedule_id == schedule_id)
            ).scalar_one_or_none()
            if str(schedule_state or "") in {"PAUSED", "CANCELLED"}:
                return False
            occurrence = connection.execute(select(schedule_occurrences).where(schedule_occurrences.c.occurrence_id == occurrence_id)).mappings().first()
            if occurrence is None or occurrence["execution_id"] or str(occurrence["state"]) != "CLAIMED":
                return False
            if expected_fence is not None and int(occurrence["state_fencing_token"] or 0) != expected_fence:
                return False
            row = connection.execute(select(scheduled_chat_tasks).where(scheduled_chat_tasks.c.schedule_id == schedule_id)).mappings().first()
            if row is None:
                raise _PermanentMaterializeError("task_missing", f"scheduled task missing for schedule {schedule_id}")
            if row["conversation_id"]:
                conv_exists = connection.execute(
                    select(conversations.c.conversation_id).where(
                        conversations.c.conversation_id == row["conversation_id"],
                        conversations.c.user_id == row["user_id"],
                    )
                ).scalar_one_or_none()
                if conv_exists is None:
                    raise _PermanentMaterializeError("conversation_missing", f"conversation {row['conversation_id']} no longer exists")
            if self._conversation_busy(connection, schedule_id):
                raise _DeferredRun(occurrence_id)
            model_ok = connection.execute(select(provider_model_catalog.c.id).where(
                provider_model_catalog.c.user_id == row["user_id"], provider_model_catalog.c.provider == row["provider"], provider_model_catalog.c.model_id == row["model_id"],
            )).scalar_one_or_none()
            provider_ok = connection.execute(select(provider_configurations.c.user_id).where(
                provider_configurations.c.user_id == row["user_id"], provider_configurations.c.provider == row["provider"], provider_configurations.c.enabled.is_(True),
            )).scalar_one_or_none()
            if model_ok is None or provider_ok is None:
                raise _PermanentMaterializeError("model_unauthorized", "scheduled model is no longer authorized")
        # ChatStore's user+idempotency constraint makes this safe across a
        # process crash between the turn write and occurrence update.
        receipt = self._chat.create(
            user_id=str(row["user_id"]), message=str(row["message"]), provider=str(row["provider"]), model_id=str(row["model_id"]),
            idempotency_key=f"schedule:{occurrence_id}", conversation_id=str(row["conversation_id"]) if row["conversation_id"] else None,
            project_id=str(row["project_id"]) if row["project_id"] else None, scheduled_by_schedule_id=schedule_id,
        )
        now = self._clock()
        with self._engine.begin() as connection:
            where_clauses = [
                schedule_occurrences.c.occurrence_id == occurrence_id,
                schedule_occurrences.c.state == "CLAIMED",
                schedule_occurrences.c.execution_id.is_(None),
            ]
            if expected_fence is not None:
                where_clauses.append(schedule_occurrences.c.state_fencing_token == expected_fence)
            dispatched = connection.execute(
                update(schedule_occurrences)
                .where(*where_clauses)
                .values(
                    state="DISPATCHED",
                    execution_id=PostgresChatStore.execution_id_for(receipt.turn_id),
                    dispatch_id=f"chat:{receipt.turn_id}",
                    reason_code=None,
                    version=schedule_occurrences.c.version + 1,
                    claim_id=None,
                    claim_owner=None,
                    claim_expires_at=None,
                    updated_at=now,
                )
            )
            if dispatched.rowcount != 1:
                return False
            connection.execute(update(scheduled_chat_tasks).where(scheduled_chat_tasks.c.schedule_id == schedule_id, scheduled_chat_tasks.c.conversation_id.is_(None)).values(conversation_id=receipt.conversation_id, updated_at=now))
        return True

    def record_turn_outcome(
        self,
        schedule_id: str,
        *,
        turn_id: str,
        status: Literal["succeeded", "failed", "cancelled", "waiting_user", "paused"],
        error: str | None = None,
        finished_at: datetime | None = None,
    ) -> dict[str, object] | None:
        """Reconcile a scheduled turn terminal outcome onto its occurrence and schedule fatigue counters (R-24)."""
        ts = _utc(finished_at) if finished_at is not None else _utc(self._clock())
        clean_error = redact_text(str(error)).strip()[:512] if error else None
        occ_state_map = {
            "succeeded": "SUCCEEDED",
            "failed": "FAILED",
            "cancelled": "CANCELLED",
        }
        with self._engine.begin() as connection:
            row = connection.execute(
                select(
                    schedules,
                    scheduled_chat_tasks.c.message,
                    scheduled_chat_tasks.c.conversation_id,
                )
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(schedules.c.schedule_id == schedule_id)
            ).mappings().first()
            if row is None:
                return None

            dispatch_key = f"chat:{turn_id}"
            occ = connection.execute(
                select(schedule_occurrences)
                .where(
                    schedule_occurrences.c.schedule_id == schedule_id,
                    schedule_occurrences.c.dispatch_id == dispatch_key,
                )
                .order_by(schedule_occurrences.c.id.desc())
                .limit(1)
            ).mappings().first()
            if occ is None:
                occ = connection.execute(
                    select(schedule_occurrences)
                    .where(
                        schedule_occurrences.c.schedule_id == schedule_id,
                        schedule_occurrences.c.state == "DISPATCHED",
                    )
                    .order_by(schedule_occurrences.c.id.desc())
                    .limit(1)
                ).mappings().first()

            if occ is not None and status in occ_state_map:
                connection.execute(
                    update(schedule_occurrences)
                    .where(schedule_occurrences.c.occurrence_id == occ["occurrence_id"])
                    .values(
                        state=occ_state_map[status],
                        finished_at=ts,
                        error_message=clean_error if status == "failed" else None,
                        version=schedule_occurrences.c.version + 1,
                        updated_at=ts,
                    )
                )

            rule = dict(row["rule"] or {})
            source = str(rule.get("source") or "user")
            prev_failures = int(row.get("consecutive_failures") or 0)
            current_state = str(row["state"])
            auto_paused_reason = row.get("auto_paused_reason")
            notify_kind: str | None = None

            if status == "succeeded":
                next_failures = 0
                sched_updates: dict[str, object] = {
                    "consecutive_failures": 0,
                    "last_status": "succeeded",
                    "last_error": None,
                    "last_run_at": ts,
                    "last_turn_id": turn_id,
                    "updated_at": ts,
                }
                next_state = current_state
            elif status == "failed":
                next_failures = prev_failures + 1
                next_state = current_state
                sched_updates = {
                    "consecutive_failures": next_failures,
                    "last_status": "failed",
                    "last_error": clean_error,
                    "last_run_at": ts,
                    "last_turn_id": turn_id,
                    "updated_at": ts,
                }
                if source not in FATIGUE_EXEMPT_SOURCES:
                    if next_failures == FATIGUE_NOTIFY_FIRST_FAILURE:
                        notify_kind = "first_failure"
                    elif next_failures >= FATIGUE_AUTO_PAUSE_THRESHOLD:
                        next_state = "PAUSED"
                        auto_paused_reason = AUTO_PAUSE_REASON_FAILURES
                        sched_updates["state"] = "PAUSED"
                        sched_updates["auto_paused_reason"] = AUTO_PAUSE_REASON_FAILURES
                        notify_kind = "auto_paused"
            else:
                next_failures = prev_failures
                next_state = current_state
                sched_updates = {
                    "last_status": status,
                    "last_run_at": ts,
                    "last_turn_id": turn_id,
                    "updated_at": ts,
                }

            connection.execute(
                update(schedules)
                .where(schedules.c.schedule_id == schedule_id)
                .values(**sched_updates)
            )
            if notify_kind == "auto_paused":
                self._cancel_claimed_occurrences(connection, schedule_id, ts)

        return {
            "schedule_id": schedule_id,
            "user_id": str(row["user_id"]),
            "conversation_id": str(row["conversation_id"]) if row.get("conversation_id") else None,
            "message": str(row.get("message") or ""),
            "source": str(rule.get("source") or "user"),
            "rule_kind": str(rule.get("kind") or "once"),
            "report_to_pulse": rule.get("report_to_pulse"),
            "report_requested": bool(rule.get("report_to_pulse") or rule.get("notify_on_complete")),
            "turn_id": turn_id,
            "status": status,
            "consecutive_failures": next_failures,
            "state": next_state,
            "auto_paused_reason": str(auto_paused_reason) if auto_paused_reason else None,
            "error": clean_error,
            "notify_kind": notify_kind,
        }

    def list_runs(
        self,
        user_id: str,
        schedule_id: str,
        *,
        limit: int = 30,
        cursor: str | None = None,
    ) -> dict[str, object]:
        """List recent occurrences for one schedule owned by ``user_id``, newest first (R-25)."""
        bounded = max(1, min(int(limit or 30), 100))
        with self._engine.connect() as connection:
            sched = connection.execute(
                select(schedules.c.schedule_id, scheduled_chat_tasks.c.conversation_id)
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id)
            ).mappings().first()
            if sched is None:
                raise LookupError("schedule not found")

            stmt = select(schedule_occurrences).where(schedule_occurrences.c.schedule_id == schedule_id)
            if cursor:
                try:
                    cursor_id = int(cursor)
                    stmt = stmt.where(schedule_occurrences.c.id < cursor_id)
                except ValueError:
                    pass
            rows = connection.execute(
                stmt.order_by(schedule_occurrences.c.id.desc()).limit(bounded + 1)
            ).mappings().all()

            has_more = len(rows) > bounded
            page_rows = list(rows[:bounded])
            turn_ids = [
                str(r["dispatch_id"])[5:]
                for r in page_rows
                if r.get("dispatch_id") and str(r["dispatch_id"]).startswith("chat:")
            ]
            turn_conv_map: dict[str, str] = {}
            if turn_ids:
                turn_rows = connection.execute(
                    select(conversation_turns.c.turn_id, conversation_turns.c.conversation_id)
                    .where(conversation_turns.c.turn_id.in_(turn_ids))
                ).all()
                turn_conv_map = {str(r.turn_id): str(r.conversation_id) for r in turn_rows}

        runs: list[dict[str, object]] = []
        default_conv = str(sched["conversation_id"]) if sched.get("conversation_id") else None
        for occ in page_rows:
            dispatch_id = str(occ.get("dispatch_id") or "")
            turn_id = dispatch_id[5:] if dispatch_id.startswith("chat:") else None
            started_at = occ.get("created_at")
            finished_at = occ.get("finished_at")
            duration_ms: int | None = None
            if isinstance(started_at, datetime) and isinstance(finished_at, datetime):
                duration_ms = max(0, int((_stored_utc(finished_at) - _stored_utc(started_at)).total_seconds() * 1000))
            runs.append({
                "occurrence_id": str(occ["occurrence_id"]),
                "status": str(occ["state"]),
                "trigger_source": str(occ.get("trigger_source") or "schedule"),
                "scheduled_at": _iso_utc(occ.get("logical_scheduled_at")),
                "started_at": _iso_utc(started_at),
                "finished_at": _iso_utc(finished_at),
                "duration_ms": duration_ms,
                "turn_id": turn_id,
                "conversation_id": turn_conv_map.get(turn_id, default_conv) if turn_id else default_conv,
                "reason_code": str(occ["reason_code"]) if occ.get("reason_code") else None,
                "error_message": str(occ["error_message"]) if occ.get("error_message") else None,
            })
        next_cursor = str(page_rows[-1]["id"]) if has_more and page_rows else None
        return {"runs": runs, "next_cursor": next_cursor}

    def run_now(
        self,
        user_id: str,
        schedule_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, object]:
        """Trigger an immediate real turn for an active schedule, with idempotency and overlap lock (R-25)."""
        now = _utc(self._clock())
        clean_key = (idempotency_key or "").strip()[:256] or None

        with self._engine.begin() as connection:
            sched = connection.execute(
                select(schedules, scheduled_chat_tasks.c.conversation_id)
                .join(scheduled_chat_tasks, scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id)
                .where(schedules.c.schedule_id == schedule_id, schedules.c.user_id == user_id)
            ).mappings().first()
            if sched is None:
                raise LookupError("schedule not found")

            if clean_key is not None:
                existing = connection.execute(
                    select(schedule_occurrences)
                    .where(
                        schedule_occurrences.c.schedule_id == schedule_id,
                        schedule_occurrences.c.idempotency_key == clean_key,
                    )
                    .limit(1)
                ).mappings().first()
                if existing is not None:
                    disp = str(existing.get("dispatch_id") or "")
                    existing_turn_id = disp[5:] if disp.startswith("chat:") else None
                    conv_id = str(sched["conversation_id"]) if sched.get("conversation_id") else None
                    if existing_turn_id:
                        conv_row = connection.execute(
                            select(conversation_turns.c.conversation_id).where(
                                conversation_turns.c.turn_id == existing_turn_id
                            )
                        ).scalar_one_or_none()
                        if conv_row:
                            conv_id = str(conv_row)
                    return {
                        "accepted": True,
                        "deduplicated": True,
                        "occurrence_id": str(existing["occurrence_id"]),
                        "turn_id": existing_turn_id,
                        "conversation_id": conv_id,
                    }

            if str(sched["state"]) != "ACTIVE":
                raise ScheduleConflictError(
                    "schedule_not_active",
                    "Religue a agenda antes de executar agora.",
                )

            open_occs = connection.execute(
                select(schedule_occurrences.c.state, schedule_occurrences.c.dispatch_id)
                .where(
                    schedule_occurrences.c.schedule_id == schedule_id,
                    schedule_occurrences.c.state.in_(("CLAIMED", "DISPATCHED")),
                )
            ).all()
            has_running = False
            dispatched_turns: list[str] = []
            for occ in open_occs:
                if str(occ.state) == "CLAIMED":
                    has_running = True
                elif occ.dispatch_id and str(occ.dispatch_id).startswith("chat:"):
                    dispatched_turns.append(str(occ.dispatch_id)[5:])
            if not has_running and dispatched_turns:
                still_active = connection.execute(
                    select(conversation_turns.c.turn_id)
                    .where(
                        conversation_turns.c.turn_id.in_(dispatched_turns),
                        conversation_turns.c.state.in_(("queued", "starting", "running", "waiting_user")),
                    )
                    .limit(1)
                ).first()
                has_running = still_active is not None
            if has_running or self._conversation_busy(connection, schedule_id):
                raise ScheduleConflictError(
                    "schedule_already_running",
                    "Esta agenda já possui uma execução em andamento.",
                )

            effective_key = clean_key or f"run-now:{schedule_id}:{uuid4().hex[:12]}"
            occurrence_id = f"occ:{schedule_id}:run_now:{uuid4().hex[:16]}"
            fence = 1
            logical_at = now
            inserted = False
            for attempt in range(5):
                try:
                    with connection.begin_nested():
                        connection.execute(
                            insert(schedule_occurrences).values(
                                occurrence_id=occurrence_id,
                                schedule_id=schedule_id,
                                schedule_version=int(sched["version"]),
                                logical_scheduled_at=logical_at,
                                state="CLAIMED",
                                version=1,
                                state_fencing_token=fence,
                                claim_id=f"claim:{occurrence_id}:{fence}",
                                claim_owner="run-now",
                                claim_expires_at=now + timedelta(seconds=CLAIM_LEASE_SECONDS),
                                execution_id=None,
                                dispatch_id=None,
                                dispatch_attempt_count=0,
                                reason_code=None,
                                trigger_source="run_now",
                                idempotency_key=effective_key,
                                created_at=now,
                                updated_at=now,
                            )
                        )
                    inserted = True
                    break
                except IntegrityError:
                    logical_at = logical_at + timedelta(milliseconds=1 + attempt)
            if not inserted:
                raise ScheduleConflictError("schedule_already_running", "Não foi possível agendar a execução imediata.")

        try:
            ok = self._materialize(schedule_id, occurrence_id, expected_fence=fence)
        except _DeferredRun as exc:
            with self._engine.begin() as connection:
                self._cancel_claimed_occurrences(connection, schedule_id, _utc(self._clock()))
            raise ScheduleConflictError("schedule_already_running", "A conversa da agenda já está ocupada.") from exc
        except Exception as exc:
            self._record_materialize_failure(schedule_id, occurrence_id, exc, reference_now=now, expected_fence=fence)
            raise

        if not ok:
            raise ScheduleConflictError("schedule_already_running", "A execução imediata não pôde ser materializada.")

        with self._engine.connect() as connection:
            mat = connection.execute(
                select(schedule_occurrences.c.dispatch_id)
                .where(schedule_occurrences.c.occurrence_id == occurrence_id)
            ).scalar_one_or_none()
            turn_id = str(mat)[5:] if mat and str(mat).startswith("chat:") else None
            conv_id = None
            if turn_id:
                conv_id = connection.execute(
                    select(conversation_turns.c.conversation_id).where(conversation_turns.c.turn_id == turn_id)
                ).scalar_one_or_none()
        return {
            "accepted": True,
            "deduplicated": False,
            "occurrence_id": occurrence_id,
            "turn_id": turn_id,
            "conversation_id": str(conv_id) if conv_id else None,
        }


__all__ = [
    "AUTO_PAUSE_REASON_FAILURES",
    "FATIGUE_AUTO_PAUSE_THRESHOLD",
    "FATIGUE_EXEMPT_SOURCES",
    "FATIGUE_NOTIFY_FIRST_FAILURE",
    "ScheduleConflictError",
    "ScheduledChatInput",
    "ScheduledChatService",
    "ScheduledChatUpdate",
]
