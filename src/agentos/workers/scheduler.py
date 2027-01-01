"""Polling process for durable scheduled chats."""
from __future__ import annotations

import logging
import time
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.engine import Engine

from agentos.bootstrap.production import ProductionSettings
from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.sequence import is_sqlite_lock_error
from agentos.memory.instruction_lint import (
    INSTRUCTION_LINT_INTERVAL,
    InstructionLinter,
    InstructionLintState,
    LintReport,
    is_instruction_lint_enabled,
)
from agentos.memory.promotion import PROPOSAL_EXPIRATION_DAYS, MemoryPromotionGate
from agentos.persistence.postgres.instruction_lint_runtime import build_instruction_linter
from agentos.persistence.postgres.memory_lifecycle import MemoryLifecycle
from agentos.persistence.postgres.quota import QuotaSnapshotStore
from agentos.persistence.postgres.schema import projects, workspace_roots
from agentos.persistence.sqlite import OPTIMIZE_INTERVAL_SECONDS, create_local_engine, optimize_database
from agentos.pipelines.store import PIPELINE_RETENTION_DAYS, PipelineStore
from agentos.scheduler.scheduled_chats import ScheduledChatService
from agentos.settings.loader import load_effective_settings
from agentos.settings.registry import resolve as resolve_setting

POLL_SECONDS = 1.0
HEARTBEAT_REFRESH_SECONDS = 10.0
ACTIVITY_PRUNE_BATCH_SIZE = 2000
ACTIVITY_PRUNE_MAX_BATCHES = 10
ACTIVITY_PRUNE_BACKLOG_INTERVAL_SECONDS = 60.0
ACTIVITY_PRUNE_IDLE_INTERVAL_SECONDS = 6 * 3600.0
PIPELINE_PRUNE_INTERVAL_SECONDS = 6 * 3600.0
PULSE_CYCLE_POLL_INTERVAL_SECONDS = 30.0
PULSE_TASK_WAKEUP_CHECK_INTERVAL_SECONDS = 3.0
PULSE_NOTIFICATION_FLUSH_INTERVAL_SECONDS = 15.0
PULSE_EVENT_PRUNE_INTERVAL_SECONDS = 6 * 3600.0
OPTIMIZE_INITIAL_DELAY_SECONDS = 120.0
PRUNE_INITIAL_DELAY_SECONDS = 180.0
QUOTA_SNAPSHOT_RETENTION_DAYS = 14
DEFAULT_TOMBSTONE_RETENTION_DAYS = 90


def _resolve_tombstone_retention_days(override: int | None = None) -> int:
    if override is not None:
        return max(1, int(override))
    try:
        effective = load_effective_settings()
        resolved = resolve_setting(effective, "memory.tombstoneRetentionDays")
        return max(1, int(resolved.value))
    except Exception:
        return DEFAULT_TOMBSTONE_RETENTION_DAYS


def _maybe_prune_activity_events(
    chat_store: PostgresChatStore,
    *,
    now_mono: float,
    next_prune_mono: float,
    batch_size: int = ACTIVITY_PRUNE_BATCH_SIZE,
    max_batches: int = ACTIVITY_PRUNE_MAX_BATCHES,
    quota_store: QuotaSnapshotStore | None = None,
    memory_lifecycle: MemoryLifecycle | None = None,
    tombstone_retention_days: int | None = None,
    promotion_gate: MemoryPromotionGate | None = None,
) -> float:
    if now_mono < next_prune_mono:
        return next_prune_mono
    logger = logging.getLogger("agentos.workers.scheduler")
    locked = False
    try:
        deleted = chat_store.prune_transient_activity_events(
            batch_size=batch_size,
            max_batches=max_batches,
        )
    except Exception as exc:
        deleted = 0
        if is_sqlite_lock_error(exc):
            locked = True
            logger.warning("activity event prune skipped due to transient SQLite lock: %s", exc)
        else:
            logger.exception("activity event prune failed")
    if quota_store is not None:
        try:
            quota_store.prune(datetime.now(UTC) - timedelta(days=QUOTA_SNAPSHOT_RETENTION_DAYS))
        except Exception as exc:
            if is_sqlite_lock_error(exc):
                locked = True
                logger.warning("quota snapshot prune skipped due to transient SQLite lock: %s", exc)
            else:
                logger.exception("quota snapshot prune failed")
    if memory_lifecycle is not None:
        try:
            retention_days = _resolve_tombstone_retention_days(tombstone_retention_days)
            memory_lifecycle.purge_tombstones(datetime.now(UTC) - timedelta(days=retention_days))
        except Exception as exc:
            if is_sqlite_lock_error(exc):
                locked = True
                logger.warning("memory tombstone purge skipped due to transient SQLite lock: %s", exc)
            else:
                logger.exception("memory tombstone purge failed")
    if promotion_gate is not None:
        try:
            promotion_gate.expire_proposals(datetime.now(UTC) - timedelta(days=PROPOSAL_EXPIRATION_DAYS))
        except Exception as exc:
            if is_sqlite_lock_error(exc):
                locked = True
                logger.warning("memory proposal expiration skipped due to transient SQLite lock: %s", exc)
            else:
                logger.exception("memory proposal expiration failed")
    interval = (
        ACTIVITY_PRUNE_BACKLOG_INTERVAL_SECONDS
        if locked or deleted >= batch_size * max_batches
        else ACTIVITY_PRUNE_IDLE_INTERVAL_SECONDS
    )
    return now_mono + interval


def _maybe_prune_pipeline_runs(
    pipeline_store: PipelineStore,
    *,
    now_mono: float,
    next_prune_mono: float,
) -> float:
    """Delete finished pipeline runs older than the retention window, at most once per interval."""
    if now_mono < next_prune_mono:
        return next_prune_mono
    logger = logging.getLogger("agentos.workers.scheduler")
    try:
        pipeline_store.prune(datetime.now(UTC) - timedelta(days=PIPELINE_RETENTION_DAYS))
    except Exception as exc:
        if is_sqlite_lock_error(exc):
            logger.warning("pipeline run prune skipped due to transient SQLite lock: %s", exc)
            return now_mono + ACTIVITY_PRUNE_BACKLOG_INTERVAL_SECONDS
        logger.exception("pipeline run prune failed")
    return now_mono + PIPELINE_PRUNE_INTERVAL_SECONDS


def _resolve_pulse_runtime_security(state: dict[str, object]) -> tuple[bool, object | None]:
    """Resolve ``(profile_files, verified_sandbox_manager)`` once per scheduler lifecycle."""
    from agentos.configuration.capabilities import InstanceCapabilities
    from agentos.configuration.mode import current_mode

    capabilities = InstanceCapabilities.for_mode(current_mode())
    if not capabilities.profile_files:
        return False, None

    if state.get("sandbox_checked") is True:
        return True, state.get("sandbox_manager")

    verified_manager: object | None = None
    try:
        from agentos.installation import orin_paths
        from agentos.sandbox import ProfileSandboxManager

        candidate = ProfileSandboxManager(paths=orin_paths())
        result = candidate.self_test()
        if getattr(result, "ok", False):
            verified_manager = candidate
        else:
            logging.getLogger("agentos.workers.scheduler").warning(
                "Pulse server-mode sandbox self-test failed; running Pulse fail-closed without sandbox_manager"
            )
    except Exception:
        logging.getLogger("agentos.workers.scheduler").warning(
            "Pulse server-mode sandbox initialization failed; running Pulse fail-closed without sandbox_manager",
            exc_info=True,
        )

    state["sandbox_checked"] = True
    state["sandbox_manager"] = verified_manager
    return True, verified_manager


def _reconcile_pending_pulse_action_dispatches(
    engine: Engine,
    *,
    notification_router: object | None = None,
    stale_seconds: int = 60,
    now: datetime | None = None,
) -> list[dict[str, object]]:
    """Autonomously reconcile stale ``dispatch_pending`` inline Pulse action resolutions (P1-2)."""
    try:
        from agentos.pulse.action_resolver import PulseActionResolver

        resolver = PulseActionResolver(
            engine,
            notification_router=notification_router,
        )
        return resolver.reconcile_pending_action_dispatches(
            now=now or datetime.now(UTC),
            stale_seconds=stale_seconds,
        )
    except Exception:
        logging.getLogger("agentos.workers.scheduler").exception(
            "pending pulse action dispatch reconciliation failed"
        )
        return []


def _maybe_run_pulse_cycles(
    engine: Engine,
    executor: ThreadPoolExecutor,
    state: dict[str, object],
    *,
    now_mono: float,
    interval_seconds: float = PULSE_CYCLE_POLL_INTERVAL_SECONDS,
    pulse_engine_factory=None,
    notification_router: object | None = None,
) -> bool:
    """Non-blocking Pulse due-cycle dispatch on a bounded worker pool (never blocks scheduler heartbeat)."""
    in_flight = state.get("future")
    if isinstance(in_flight, Future):
        if not in_flight.done():
            return False
        try:
            in_flight.result()
        except Exception:
            logging.getLogger("agentos.workers.scheduler").exception("background pulse cycle failed")
        state["future"] = None

    next_run_mono = float(state.get("next_run_mono") or 0.0)
    if now_mono < next_run_mono:
        # Check for urgent pulse.task.finished events on a lightweight 3s cadence to wake an immediate cycle.
        last_wake_check = float(state.get("last_wakeup_check_mono") or 0.0)
        if now_mono - last_wake_check < PULSE_TASK_WAKEUP_CHECK_INTERVAL_SECONDS:
            return False
        state["last_wakeup_check_mono"] = now_mono
        has_wakeup = False
        try:
            from agentos.pulse.task_events import has_any_pending_pulse_task_events

            has_wakeup = has_any_pending_pulse_task_events(engine, now=datetime.now(UTC))
        except Exception:
            has_wakeup = False
        if not has_wakeup:
            return False

    profile_files: bool = False
    sandbox_manager: object | None = None
    if not callable(pulse_engine_factory):
        profile_files, sandbox_manager = _resolve_pulse_runtime_security(state)

    def _run() -> list[object]:
        _reconcile_pending_pulse_action_dispatches(
            engine,
            notification_router=notification_router,
            stale_seconds=60,
            now=datetime.now(UTC),
        )
        if not profile_files and not callable(pulse_engine_factory):
            try:
                from agentos.accounts.store import FIRST_USER_ID
                from agentos.pulse.store import PulseStore

                PulseStore(engine).ensure_primary(FIRST_USER_ID)
            except Exception:
                logging.getLogger("agentos.workers.scheduler").debug(
                    "Could not auto-bootstrap primary local Pulse",
                    exc_info=True,
                )
        if callable(pulse_engine_factory):
            runner = pulse_engine_factory(engine)
        else:
            from agentos.pulse.engine import PulseEngine

            engine_kwargs: dict[str, object] = {
                "profile_files": profile_files,
                "sandbox_manager": sandbox_manager,
            }
            if notification_router is not None:
                engine_kwargs["notification_router"] = notification_router
            runner = PulseEngine(engine, **engine_kwargs)
        return runner.run_due_pulses(now=datetime.now(UTC))

    state["future"] = executor.submit(_run)
    state["next_run_mono"] = now_mono + max(1.0, float(interval_seconds))
    return True


def _maybe_optimize_database(
    engine: Engine,
    executor: ThreadPoolExecutor,
    state: dict[str, object],
    *,
    now_mono: float,
    interval_seconds: float = OPTIMIZE_INTERVAL_SECONDS,
    pulse_state: dict[str, object] | None = None,
    prune_state: dict[str, object] | None = None,
) -> bool:
    """Non-blocking ``PRAGMA optimize`` scheduled outside the Pulse cycle critical path."""
    in_flight = state.get("future")
    if isinstance(in_flight, Future):
        if not in_flight.done():
            return False
        try:
            in_flight.result()
        except Exception:
            logging.getLogger("agentos.workers.scheduler").exception("background database optimize failed")
        state["future"] = None

    if now_mono < float(state.get("next_run_mono") or 0.0):
        return False
    # Never contend on SQLite write lock while a Pulse cycle or periodic prune is actively running.
    if pulse_state is not None:
        pulse_future = pulse_state.get("future")
        if isinstance(pulse_future, Future) and not pulse_future.done():
            return False
    if prune_state is not None:
        prune_future = prune_state.get("future")
        if isinstance(prune_future, Future) and not prune_future.done():
            return False
    state["future"] = executor.submit(optimize_database, engine)
    state["next_run_mono"] = now_mono + max(60.0, float(interval_seconds))
    return True


def _maybe_schedule_periodic_prunes(
    engine: Engine,
    chat_store: PostgresChatStore,
    pipeline_store: PipelineStore,
    executor: ThreadPoolExecutor,
    state: dict[str, object],
    *,
    now_mono: float,
    pulse_state: dict[str, object] | None = None,
    optimize_state: dict[str, object] | None = None,
    quota_store: QuotaSnapshotStore | None = None,
    memory_lifecycle: MemoryLifecycle | None = None,
    promotion_gate: MemoryPromotionGate | None = None,
    notification_router: object | None = None,
) -> bool:
    """Run periodic database prunes on ``maintenance_executor`` so the scheduler heartbeat never blocks."""
    logger = logging.getLogger("agentos.workers.scheduler")
    in_flight = state.get("future")
    if isinstance(in_flight, Future):
        if not in_flight.done():
            return False
        try:
            next_activity, next_pipeline, next_pulse = in_flight.result()
            state["next_activity_prune_mono"] = float(next_activity)
            state["next_pipeline_prune_mono"] = float(next_pipeline)
            state["next_pulse_prune_mono"] = float(next_pulse)
        except Exception as exc:
            if is_sqlite_lock_error(exc):
                logger.warning("background database prune skipped due to transient SQLite lock: %s", exc)
            else:
                logger.exception("background database prune failed")
            retry_at = now_mono + ACTIVITY_PRUNE_BACKLOG_INTERVAL_SECONDS
            for key in ("next_activity_prune_mono", "next_pipeline_prune_mono", "next_pulse_prune_mono"):
                if float(state.get(key) or 0.0) <= now_mono:
                    state[key] = retry_at
        finally:
            state["future"] = None

    activity_due = float(state.get("next_activity_prune_mono") or 0.0)
    pipeline_due = float(state.get("next_pipeline_prune_mono") or 0.0)
    pulse_due = float(state.get("next_pulse_prune_mono") or 0.0)
    if now_mono < activity_due and now_mono < pipeline_due and now_mono < pulse_due:
        return False

    # Never contend on SQLite write lock while a Pulse cycle or PRAGMA optimize is actively running.
    if pulse_state is not None:
        pulse_future = pulse_state.get("future")
        if isinstance(pulse_future, Future) and not pulse_future.done():
            return False
    if optimize_state is not None:
        optimize_future = optimize_state.get("future")
        if isinstance(optimize_future, Future) and not optimize_future.done():
            return False

    def _run_prunes() -> tuple[float, float, float]:
        next_activity = _maybe_prune_activity_events(
            chat_store,
            now_mono=now_mono,
            next_prune_mono=activity_due,
            quota_store=quota_store,
            memory_lifecycle=memory_lifecycle,
            promotion_gate=promotion_gate,
        )
        next_pipeline = _maybe_prune_pipeline_runs(
            pipeline_store,
            now_mono=now_mono,
            next_prune_mono=pipeline_due,
        )
        next_pulse = _maybe_prune_pulse_events(
            engine,
            now_mono=now_mono,
            next_prune_mono=pulse_due,
            notification_router=notification_router,
        )
        return next_activity, next_pipeline, next_pulse

    state["future"] = executor.submit(_run_prunes)
    return True


def _maybe_flush_notifications(
    router: object | None,
    executor: ThreadPoolExecutor,
    state: dict[str, object],
    *,
    now_mono: float,
    interval_seconds: float = PULSE_NOTIFICATION_FLUSH_INTERVAL_SECONDS,
) -> bool:
    """Non-blocking periodic flush of Grace Delay and Quiet Hours digest notifications."""
    if router is None:
        return False
    in_flight = state.get("future")
    if isinstance(in_flight, Future):
        if not in_flight.done():
            return False
        try:
            in_flight.result()
        except Exception:
            logging.getLogger("agentos.workers.scheduler").exception("background notification flush failed")
        state["future"] = None

    next_run_mono = float(state.get("next_run_mono") or 0.0)
    if now_mono < next_run_mono:
        return False

    flush_fn = getattr(router, "flush_due_deliveries", None)
    if not callable(flush_fn):
        return False

    state["future"] = executor.submit(flush_fn, now=datetime.now(UTC))
    state["next_run_mono"] = now_mono + max(1.0, float(interval_seconds))
    return True


def _maybe_mirror_discord_chat(
    router: object | None,
    executor: ThreadPoolExecutor,
    state: dict[str, object],
    *,
    now_mono: float,
    interval_seconds: float = PULSE_NOTIFICATION_FLUSH_INTERVAL_SECONDS,
) -> bool:
    """Non-blocking periodic mirror of Pulse chat messages to Discord on its own Future."""
    if router is None:
        return False
    in_flight = state.get("future")
    if isinstance(in_flight, Future):
        if not in_flight.done():
            return False
        try:
            in_flight.result()
        except Exception:
            logging.getLogger("agentos.workers.scheduler").exception(
                "background discord chat mirror failed"
            )
        state["future"] = None

    next_run_mono = float(state.get("next_run_mono") or 0.0)
    if now_mono < next_run_mono:
        return False

    mirror_fn = getattr(router, "mirror_chat_messages", None)
    if not callable(mirror_fn):
        return False

    state["future"] = executor.submit(mirror_fn, now=datetime.now(UTC))
    state["next_run_mono"] = now_mono + max(1.0, float(interval_seconds))
    return True


def _maybe_prune_pulse_events(
    engine: Engine,
    *,
    now_mono: float,
    next_prune_mono: float,
    older_than_days: int = 7,
    max_per_user: int = 1000,
    notification_router: object | None = None,
) -> float:
    """Periodically prune aged/overflow rows from ``pulse_events`` and Wave 5 delivery/presence/binding tables."""
    if now_mono < next_prune_mono:
        return next_prune_mono
    logger = logging.getLogger("agentos.workers.scheduler")
    locked = False
    try:
        from agentos.pulse.store import PulseStore

        PulseStore(engine).prune_old_events(
            older_than_days=older_than_days,
            max_per_user=max_per_user,
            now=datetime.now(UTC),
        )
    except Exception as exc:
        if is_sqlite_lock_error(exc):
            locked = True
            logger.warning("pulse events prune skipped due to transient SQLite lock: %s", exc)
        else:
            logger.exception("pulse events prune failed")
    if notification_router is not None:
        prune_fn = getattr(notification_router, "prune_stale_data", None)
        if callable(prune_fn):
            try:
                prune_fn(now=datetime.now(UTC))
            except Exception as exc:
                if is_sqlite_lock_error(exc):
                    locked = True
                    logger.warning("notification stale data prune skipped due to transient SQLite lock: %s", exc)
                else:
                    logger.exception("notification stale data prune failed")
    interval = ACTIVITY_PRUNE_BACKLOG_INTERVAL_SECONDS if locked else PULSE_EVENT_PRUNE_INTERVAL_SECONDS
    return now_mono + interval


def _discover_lint_targets(engine: Engine) -> list[tuple[str, Path, str | None]]:
    """Return active `(user_id, workspace_root, project_id)` pairs from bound project workspaces."""
    targets: list[tuple[str, Path, str | None]] = []
    seen: set[tuple[str, str]] = set()
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                select(
                    projects.c.user_id,
                    projects.c.project_id,
                    workspace_roots.c.root_path,
                )
                .join(
                    workspace_roots,
                    (workspace_roots.c.workspace_id == projects.c.workspace_id)
                    & (workspace_roots.c.user_id == projects.c.user_id),
                )
                .where(projects.c.archived_at.is_(None))
            ).mappings().all()
    except Exception:  # noqa: BLE001
        return targets

    for row in rows:
        uid = str(row.get("user_id") or "").strip()
        pid = str(row.get("project_id") or "").strip() or None
        raw_root = str(row.get("root_path") or "").strip()
        if not uid or not raw_root:
            continue
        root_path = Path(raw_root)
        if not root_path.is_dir():
            continue
        key = (uid, str(root_path))
        if key in seen:
            continue
        seen.add(key)
        targets.append((uid, root_path, pid))
    return targets


def _maybe_run_instruction_lint(
    engine: Engine,
    *,
    targets: Sequence[tuple[str, Path, str | None]] | None = None,
    now: datetime | None = None,
    enabled_override: bool | None = None,
    state: InstructionLintState | None = None,
    linter: InstructionLinter | None = None,
) -> list[LintReport]:
    """Optional periodic instruction lint: runs only when `memory.instructionLint.enabled` is True and at most 1x/24h."""
    enabled = (
        bool(enabled_override)
        if enabled_override is not None
        else is_instruction_lint_enabled()
    )
    if not enabled:
        return []

    current = now or datetime.now(UTC)
    lint_state = state or InstructionLintState()
    resolved_targets = list(targets) if targets is not None else _discover_lint_targets(engine)
    if not resolved_targets:
        return []

    runner = linter or build_instruction_linter(engine)
    reports: list[LintReport] = []
    logger = logging.getLogger("agentos.workers.scheduler")
    for user_id, workspace_root, project_id in resolved_targets:
        scope_key = f"{user_id}:{Path(workspace_root).as_posix()}"
        if not lint_state.claim_run(scope_key, current, interval=INSTRUCTION_LINT_INTERVAL):
            continue
        try:
            report = runner.run(
                user_id,
                workspace_root,
                project_id=project_id,
                dry_run=False,
            )
            from agentos.api.memory_lint_routes import persist_instruction_lint_report

            persist_instruction_lint_report(
                engine,
                user_id,
                Path(workspace_root).as_posix(),
                report,
                now=current,
            )
            reports.append(report)
            if report.contradictions:
                logger.info(
                    "instruction lint found %d contradiction(s) for user=%s workspace=%s",
                    len(report.contradictions),
                    user_id,
                    workspace_root,
                )
        except Exception:
            logger.exception(
                "periodic instruction lint failed for user=%s workspace=%s",
                user_id,
                workspace_root,
            )
    return reports


def run_scheduler_loop(
    stop_event: object,
    *,
    engine: Engine | None = None,
    configure_logging: bool = True,
    poll_seconds: float = POLL_SECONDS,
    notification_router: object | None = None,
) -> None:
    """Run the scheduled-chat and periodic maintenance loop until ``stop_event`` is set."""
    import threading

    event = stop_event if isinstance(stop_event, threading.Event) else threading.Event()
    if configure_logging:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    owns_engine = engine is None
    if engine is None:
        settings = ProductionSettings()
        engine = create_local_engine(settings.DATABASE_URL)
    if notification_router is None:
        try:
            from agentos.persistence.provider_secrets import ProviderSecretCipher
            from agentos.pulse.notification_router import PulseNotificationRouter

            notification_router = PulseNotificationRouter(
                engine,
                cipher=ProviderSecretCipher.from_environment(required=False),
            )
        except Exception:
            logging.getLogger("agentos.workers.scheduler").debug(
                "Standalone PulseNotificationRouter unavailable in scheduler loop",
                exc_info=True,
            )
            notification_router = None
    service = ScheduledChatService(engine)
    chat_store = PostgresChatStore(engine)
    quota_store = QuotaSnapshotStore(engine)
    memory_lifecycle = MemoryLifecycle(engine)
    promotion_gate = MemoryPromotionGate(engine)
    pipeline_store = PipelineStore(engine)
    initial_prune_mono = time.monotonic() + PRUNE_INITIAL_DELAY_SECONDS
    next_prune_mono = initial_prune_mono
    next_pipeline_prune_mono = initial_prune_mono
    next_pulse_prune_mono = initial_prune_mono
    pulse_state: dict[str, object] = {"future": None, "next_run_mono": 0.0}
    notif_flush_state: dict[str, object] = {"future": None, "next_run_mono": 0.0}
    discord_mirror_state: dict[str, object] = {"future": None, "next_run_mono": 0.0}
    optimize_state: dict[str, object] = {
        "future": None,
        "next_run_mono": time.monotonic() + OPTIMIZE_INITIAL_DELAY_SECONDS,
    }
    prune_state: dict[str, object] = {
        "future": None,
        "next_activity_prune_mono": next_prune_mono,
        "next_pipeline_prune_mono": next_pipeline_prune_mono,
        "next_pulse_prune_mono": next_pulse_prune_mono,
    }
    _resolve_pulse_runtime_security(pulse_state)
    pulse_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="orin-pulse-cycle")
    discord_mirror_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orin-discord-mirror")
    maintenance_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="orin-db-maintenance")
    lint_state = InstructionLintState()
    last_heartbeat_mono: float | None = None
    # P1-2: Run autonomous reconciliation once at scheduler startup for crash recovery.
    _reconcile_pending_pulse_action_dispatches(
        engine,
        notification_router=notification_router,
        stale_seconds=60,
        now=datetime.now(UTC),
    )
    try:
        while not event.is_set():
            try:
                now_mono = time.monotonic()
                if last_heartbeat_mono is None or now_mono - last_heartbeat_mono >= HEARTBEAT_REFRESH_SECONDS:
                    service.heartbeat("scheduled-chat-worker")
                    last_heartbeat_mono = now_mono
                service.run_due(worker_id="scheduled-chat-worker", due_before=datetime.now(UTC))
                _maybe_run_pulse_cycles(
                    engine,
                    pulse_executor,
                    pulse_state,
                    now_mono=time.monotonic(),
                    notification_router=notification_router,
                )
                _maybe_flush_notifications(
                    notification_router,
                    pulse_executor,
                    notif_flush_state,
                    now_mono=time.monotonic(),
                )
                _maybe_mirror_discord_chat(
                    notification_router,
                    discord_mirror_executor,
                    discord_mirror_state,
                    now_mono=time.monotonic(),
                )
                _maybe_optimize_database(
                    engine,
                    maintenance_executor,
                    optimize_state,
                    now_mono=time.monotonic(),
                    pulse_state=pulse_state,
                    prune_state=prune_state,
                )
                _maybe_schedule_periodic_prunes(
                    engine,
                    chat_store,
                    pipeline_store,
                    maintenance_executor,
                    prune_state,
                    now_mono=time.monotonic(),
                    pulse_state=pulse_state,
                    optimize_state=optimize_state,
                    quota_store=quota_store,
                    memory_lifecycle=memory_lifecycle,
                    promotion_gate=promotion_gate,
                    notification_router=notification_router,
                )
                _maybe_run_instruction_lint(engine, state=lint_state)
            except Exception:
                logging.getLogger("agentos.workers.scheduler").exception("scheduler tick failed")
            if event.wait(poll_seconds):
                break
    finally:
        try:
            pulse_executor.shutdown(wait=False)
        except Exception:
            pass
        try:
            discord_mirror_executor.shutdown(wait=False)
        except Exception:
            pass
        try:
            maintenance_executor.shutdown(wait=False)
        except Exception:
            pass
        if owns_engine:
            try:
                engine.dispose()
            except Exception:
                pass


def main() -> None:
    import threading

    from agentos.process_priority import follow_low_priority_setting

    follow_low_priority_setting()
    run_scheduler_loop(threading.Event(), engine=None, configure_logging=True)


if __name__ == "__main__":
    main()
