"""Comprehensive backend unit tests for Pulse Muse proactivity, CAS fencing/state_version, reconciler,
objective checks, feed gate, link previews, reflection v1 parser, and serialized conversation sequences."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import threading
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import insert, select, update

from agentos.conversations.chat import PostgresChatStore
from agentos.conversations.snapshot_queries import (
    query_conversation_snapshot,
    query_conversation_turns_page,
    query_older_messages,
)
from agentos.persistence.postgres.schema import (
    agent_memories,
    conversation_messages,
    metadata as db_metadata,
    pulse_action_resolutions,
    pulse_events,
)
from agentos.pulse.action_resolver import (
    PulseActionConflictError,
    PulseActionResolver,
    approve_and_dispatch_initiative,
)
from agentos.pulse.decision import (
    FEED_SCORE_THRESHOLD,
    MAX_FEED_ITEMS_PER_DAY,
    compute_canonical_dedupe_key,
    evaluate_feed_item,
    evaluate_proposal,
)
from agentos.pulse.engine import PulseEngine, parse_reflection_output_v1
from agentos.pulse.link_previews import build_safe_link_previews, validate_public_http_url
from agentos.pulse.models import DecisionScores, ReflectionProposal
from agentos.pulse.objective_checker import ObjectiveCheckExecutor
from agentos.pulse.orchestrator import PulseOrchestrator
from agentos.pulse.proactive_delivery import deliver_proactive_chat_message
from agentos.pulse.store import PulseStore


def _make_engine(tmp_path: Path, name: str = "pulse_muse.db") -> sa.Engine:
    db_file = tmp_path / name
    engine = sa.create_engine(
        f"sqlite:///{db_file.as_posix()}",
        future=True,
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    db_metadata.create_all(engine)
    return engine


class _FakeOrchestrator:
    def __init__(self, store: PulseStore, *, fail_with: BaseException | None = None) -> None:
        self.store = store
        self.fail_with = fail_with
        self.calls: list[dict[str, Any]] = []

    def dispatch_initiative(
        self,
        user_id: str,
        pulse: Any,
        initiative: Any,
        *,
        approved_by_human: bool = False,
        idempotency_key: str | None = None,
        **kwargs: Any,
    ):
        self.calls.append(
            {
                "user_id": user_id,
                "pulse_id": pulse.pulse_id,
                "initiative_id": initiative.initiative_id,
                "approved_by_human": approved_by_human,
                "idempotency_key": idempotency_key,
            }
        )
        if self.fail_with is not None:
            raise self.fail_with
        return self.store.update_initiative(
            user_id,
            initiative.initiative_id,
            state="running",
            orchestrated_conversation_id=f"chat_orch_{initiative.initiative_id}",
        )


def _seed_action_message(
    engine: sa.Engine,
    store: PulseStore,
    user_id: str,
    *,
    group_id: str = "actgrp_1",
    options: list[dict[str, Any]],
    initiative_id: str | None = None,
    objective_id: str | None = None,
) -> tuple[Any, str]:
    pulse = store.ensure_primary(user_id)
    delivered = deliver_proactive_chat_message(
        engine,
        user_id=user_id,
        pulse=pulse,
        content="Quer que eu avance com essa ação?",
        metadata={
            "source_initiative_id": initiative_id,
            "proactive_actions": {
                "action_group_id": group_id,
                "initiative_id": initiative_id,
                "objective_id": objective_id,
                "prompt": "Confirmar?",
                "options": options,
                "resolved_option_id": None,
                "resolved_at": None,
                "resolved_via": None,
                "resolved_by_message_id": None,
            },
        },
    )
    assert delivered is not None
    pulse = store.get_pulse(user_id, pulse.pulse_id)
    return pulse, str(delivered["message_id"])


# ---------------------------------------------------------------------------
# 1. PulseActionResolver: CAS, Fencing Token, state_version, Immutability, Reconciler
# ---------------------------------------------------------------------------


def test_action_resolver_concurrent_threads_execute_once(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path, "concurrent.db")
    try:
        store = PulseStore(engine)
        pulse = store.ensure_primary("u1")
        init = store.create_initiative(
            "u1",
            pulse.pulse_id,
            kind="proposal",
            title="Posso revisar o PR",
            dedupe_key="dk_conc_1",
            state="ready",
        )
        pulse, msg_id = _seed_action_message(
            engine,
            store,
            "u1",
            initiative_id=init.initiative_id,
            options=[
                {
                    "id": "opt_dismiss",
                    "label": "Deixar para depois",
                    "decision": "reject",
                    "action_type": "dismiss",
                    "style": "secondary",
                    "payload": {"initiative_id": init.initiative_id},
                }
            ],
        )
        resolver = PulseActionResolver(engine, store=store)
        barrier = threading.Barrier(2)

        def _worker() -> tuple[str, Any]:
            barrier.wait()
            try:
                resp, _ = resolver.resolve_action(
                    "u1",
                    pulse.pulse_id,
                    message_id=msg_id,
                    group_id="actgrp_1",
                    option_id="opt_dismiss",
                    resolved_via="mobile",
                )
                return ("ok", resp)
            except PulseActionConflictError as exc:
                return ("conflict", exc.code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            r1, r2 = [f.result() for f in (pool.submit(_worker), pool.submit(_worker))]

        statuses = [r1[0], r2[0]]
        assert "ok" in statuses
        # Either 1 executed + 1 idempotent replay OR 1 executed + 1 action_in_progress 409
        non_replays = [r[1] for r in (r1, r2) if r[0] == "ok" and not r[1]["idempotent_replay"]]
        assert len(non_replays) == 1
        if statuses.count("conflict") == 1:
            conflict_code = r1[1] if r1[0] == "conflict" else r2[1]
            assert conflict_code == "action_in_progress"

        # Exactly 1 proactive message + 2 deterministic bubbles (user + assistant) = 3 messages total!
        with engine.connect() as conn:
            msg_count = conn.execute(
                sa.select(sa.func.count(conversation_messages.c.message_id)).where(
                    conversation_messages.c.conversation_id == pulse.primary_conversation_id
                )
            ).scalar_one()
            assert int(msg_count) == 3
    finally:
        engine.dispose()


@pytest.mark.parametrize("stuck_status", ["processing", "dispatch_pending", "completed", "failed"])
def test_action_resolver_option_id_immutable_across_all_statuses(
    tmp_path: Path, stuck_status: str
) -> None:
    engine = _make_engine(tmp_path, f"immut_{stuck_status}.db")
    try:
        store = PulseStore(engine)
        pulse, msg_id = _seed_action_message(
            engine,
            store,
            "u1",
            options=[
                {
                    "id": "opt_a",
                    "label": "Opção A",
                    "decision": "reject",
                    "action_type": "dismiss",
                    "style": "primary",
                    "payload": {},
                },
                {
                    "id": "opt_b",
                    "label": "Opção B",
                    "decision": "reject",
                    "action_type": "dismiss",
                    "style": "secondary",
                    "payload": {},
                },
            ],
        )
        old_ts = (datetime.now(UTC) - timedelta(minutes=10)).replace(tzinfo=None)
        with engine.begin() as conn:
            conn.execute(
                insert(pulse_action_resolutions).values(
                    resolution_id="res_existing",
                    user_id="u1",
                    pulse_id=pulse.pulse_id,
                    message_id=msg_id,
                    group_id="actgrp_1",
                    option_id="opt_a",
                    lease_token="tok_old",
                    attempt_count=1,
                    state_version=1,
                    status=stuck_status,
                    created_at=old_ts,
                    updated_at=old_ts,
                )
            )
        resolver = PulseActionResolver(engine, store=store)
        with pytest.raises(PulseActionConflictError) as exc_info:
            resolver.resolve_action(
                "u1",
                pulse.pulse_id,
                message_id=msg_id,
                group_id="actgrp_1",
                option_id="opt_b",
                resolved_via="mobile",
            )
        assert exc_info.value.code == "action_option_mismatch"
        assert exc_info.value.resolved_option_id == "opt_a"
    finally:
        engine.dispose()


def test_action_resolver_p0_1_reclaim_cannot_reopen_completed_row(tmp_path: Path) -> None:
    """Explicit P0-1 test: Worker A transitions row to completed between Worker B's read and reclaim UPDATE.
    Row MUST stay completed (0 rows affected by reclaim), and Worker B MUST return 200 idempotent replay."""
    engine = _make_engine(tmp_path, "p0_1_race.db")
    try:
        store = PulseStore(engine)
        pulse, msg_id = _seed_action_message(
            engine,
            store,
            "u1",
            options=[
                {
                    "id": "opt_a",
                    "label": "OK",
                    "decision": "reject",
                    "action_type": "dismiss",
                    "style": "primary",
                    "payload": {},
                }
            ],
        )
        stale_ts = (datetime.now(UTC) - timedelta(seconds=300)).replace(tzinfo=None)
        with engine.begin() as conn:
            conn.execute(
                insert(pulse_action_resolutions).values(
                    resolution_id="res_race_1",
                    user_id="u1",
                    pulse_id=pulse.pulse_id,
                    message_id=msg_id,
                    group_id="actgrp_1",
                    option_id="opt_a",
                    lease_token="tok_worker_a",
                    attempt_count=1,
                    state_version=1,
                    status="processing",
                    created_at=stale_ts,
                    updated_at=stale_ts,
                )
            )

        def _worker_a_finishes_first(res_id: str) -> None:
            now_db = datetime.now(UTC).replace(tzinfo=None)
            with engine.begin() as conn:
                conn.execute(
                    update(pulse_action_resolutions)
                    .where(
                        pulse_action_resolutions.c.resolution_id == res_id,
                        pulse_action_resolutions.c.lease_token == "tok_worker_a",
                        pulse_action_resolutions.c.state_version == 1,
                    )
                    .values(
                        status="completed",
                        execution_status="approved",
                        result_json=json.dumps({"dispatched": False, "messages": [{"message_id": "msg_from_a"}]}),
                        state_version=2,
                        updated_at=now_db,
                    )
                )

        worker_b = PulseActionResolver(
            engine,
            store=store,
            before_reclaim_hook=_worker_a_finishes_first,
        )
        resp, _ = worker_b.resolve_action(
            "u1",
            pulse.pulse_id,
            message_id=msg_id,
            group_id="actgrp_1",
            option_id="opt_a",
            resolved_via="mobile",
        )
        assert resp["idempotent_replay"] is True
        assert resp["status"] == "completed"
        assert resp["messages"] == [{"message_id": "msg_from_a"}]

        with engine.connect() as conn:
            row = conn.execute(
                select(pulse_action_resolutions).where(
                    pulse_action_resolutions.c.resolution_id == "res_race_1"
                )
            ).mappings().one()
            assert row["status"] == "completed"
            assert int(row["state_version"]) == 2
            assert int(row["attempt_count"]) == 1
    finally:
        engine.dispose()


def test_action_resolver_p1_2_dispatch_pending_crash_preserves_status_and_reconciler_recovers(
    tmp_path: Path,
) -> None:
    """Explicit P1-2 test:
    1) Crash during first redispach of a stale dispatch_pending row MUST preserve status='dispatch_pending'
       (never regressing to 'processing').
    2) Second cycle of reconcile_pending_action_dispatches(now, stale_seconds=60) recovers autonomously to
       'completed' with deterministic idempotency_key and zero client retry / zero duplicated messages."""
    engine = _make_engine(tmp_path, "p1_2_reconcile.db")
    try:
        store = PulseStore(engine)
        pulse = store.ensure_primary("u1")
        init = store.create_initiative(
            "u1",
            pulse.pulse_id,
            kind="investigation",
            title="Investigar alerta",
            dedupe_key="dk_reconcile_1",
            state="awaiting_approval",
        )
        pulse, msg_id = _seed_action_message(
            engine,
            store,
            "u1",
            initiative_id=init.initiative_id,
            options=[
                {
                    "id": "opt_approve",
                    "label": "Sim, executar",
                    "decision": "approve",
                    "action_type": "approve_initiative",
                    "style": "primary",
                    "payload": {"initiative_id": init.initiative_id},
                }
            ],
        )

        # Simulate process crash right after local commit (row in dispatch_pending, 2 minutes stale)
        store.transition_initiative_state(
            "u1",
            init.initiative_id,
            expected_states=("awaiting_approval",),
            new_state="approved",
        )
        t0 = datetime.now(UTC) - timedelta(seconds=180)
        t0_db = t0.replace(tzinfo=None)
        durable_payload = {
            "dispatch_intent": {
                "kind": "approve_initiative",
                "idempotency_key": f"pulse-init:{init.initiative_id}",
                "initiative_id": init.initiative_id,
                "base_result": {
                    "resolution_id": "res_crash_1",
                    "pulse_id": pulse.pulse_id,
                    "message_id": msg_id,
                    "group_id": "actgrp_1",
                    "option_id": "opt_approve",
                    "messages": [{"message_id": "msg_local_1"}],
                },
            }
        }
        with engine.begin() as conn:
            conn.execute(
                insert(pulse_action_resolutions).values(
                    resolution_id="res_crash_1",
                    user_id="u1",
                    pulse_id=pulse.pulse_id,
                    message_id=msg_id,
                    group_id="actgrp_1",
                    option_id="opt_approve",
                    lease_token="tok_initial",
                    attempt_count=1,
                    state_version=2,
                    status="dispatch_pending",
                    execution_status="queued",
                    result_json=json.dumps(durable_payload),
                    created_at=t0_db,
                    updated_at=t0_db,
                )
            )

        # 1) First reconciler cycle suffers an abrupt hard crash (BaseException simulates SIGKILL before mark_failed!)
        class _SimulatedProcessKill(BaseException):
            pass

        crashing_orch = _FakeOrchestrator(store, fail_with=_SimulatedProcessKill("SIGKILL mid-redispach"))
        reconciler_crash = PulseActionResolver(engine, store=store, orchestrator=crashing_orch)
        t1 = t0 + timedelta(seconds=90)
        with pytest.raises(_SimulatedProcessKill):
            reconciler_crash.reconcile_pending_action_dispatches(now=t1, stale_seconds=60)

        # CRITICAL P1-2 ASSERTION: row MUST STILL BE status='dispatch_pending' (NEVER 'processing'!)
        with engine.connect() as conn:
            mid_row = conn.execute(
                select(pulse_action_resolutions).where(
                    pulse_action_resolutions.c.resolution_id == "res_crash_1"
                )
            ).mappings().one()
            assert mid_row["status"] == "dispatch_pending"
            assert int(mid_row["attempt_count"]) == 2
            assert int(mid_row["state_version"]) == 3
            assert mid_row["lease_token"] != "tok_initial"

        # 2) Second reconciler cycle (after stale_seconds=60) autonomously recovers and completes!
        healthy_orch = _FakeOrchestrator(store)
        reconciler_ok = PulseActionResolver(engine, store=store, orchestrator=healthy_orch)
        t2 = t1 + timedelta(seconds=75)
        recovered = reconciler_ok.reconcile_pending_action_dispatches(now=t2, stale_seconds=60)
        assert len(recovered) == 1
        assert recovered[0]["status"] == "completed"
        assert recovered[0]["execution_status"] == "running"
        assert recovered[0]["dispatched"] is True
        assert len(healthy_orch.calls) == 1
        assert healthy_orch.calls[0]["idempotency_key"] == f"pulse-init:{init.initiative_id}"

        with engine.connect() as conn:
            final_row = conn.execute(
                select(pulse_action_resolutions).where(
                    pulse_action_resolutions.c.resolution_id == "res_crash_1"
                )
            ).mappings().one()
            assert final_row["status"] == "completed"
            assert final_row["execution_status"] == "running"
            assert int(final_row["attempt_count"]) == 3
            assert int(final_row["state_version"]) == 5
    finally:
        engine.dispose()


def test_action_resolver_send_reply_single_producer_and_approve_helper(tmp_path: Path) -> None:
    """P1-6: send_reply uses ONLY chat_store.create (zero synthetic duplicate assistant message).
    Also tests approve_and_dispatch_initiative returning execution_status='running'."""
    engine = _make_engine(tmp_path, "send_reply.db")
    try:
        store = PulseStore(engine)
        chat_store = PostgresChatStore(engine)
        pulse, msg_id = _seed_action_message(
            engine,
            store,
            "u1",
            group_id="actgrp_reply",
            options=[
                {
                    "id": "opt_reply",
                    "label": "Me mostra os detalhes",
                    "decision": "approve",
                    "action_type": "send_reply",
                    "style": "primary",
                    "payload": {"text": "Pode detalhar os custos?"},
                }
            ],
        )
        resolver = PulseActionResolver(engine, store=store, chat_store=chat_store)
        resp, _ = resolver.resolve_action(
            "u1",
            pulse.pulse_id,
            message_id=msg_id,
            group_id="actgrp_reply",
            option_id="opt_reply",
            resolved_via="mobile",
        )
        assert resp["status"] == "completed"
        assert resp["execution_status"] == "queued"
        assert resp["dispatched"] is True
        assert resp["turn"] is not None
        assert resp["messages"] == []

        # Exactly 1 original proactive assistant message + 1 user + 1 queued assistant from the single normal turn = 3
        with engine.connect() as conn:
            rows = (
                conn.execute(
                    select(conversation_messages)
                    .where(conversation_messages.c.conversation_id == pulse.primary_conversation_id)
                    .order_by(conversation_messages.c.sequence.asc())
                )
                .mappings()
                .all()
            )
            assert len(rows) == 3
            assert rows[1]["role"] == "user"
            assert rows[1]["content"] == "Pode detalhar os custos?"
            assert rows[1]["turn_id"] == resp["turn"]["turn_id"]
            assert rows[2]["role"] == "assistant"
            assert rows[2]["status"] == "queued"

        # Shared helper approve_and_dispatch_initiative
        init = store.create_initiative(
            "u1",
            pulse.pulse_id,
            kind="investigation",
            title="Posso auditar o deploy",
            dedupe_key="dk_approve_helper",
            state="awaiting_approval",
        )
        fake_orch = _FakeOrchestrator(store)
        updated, exec_status, dispatched = approve_and_dispatch_initiative(
            store,
            fake_orch,
            "u1",
            pulse,
            init.initiative_id,
        )
        assert updated.state == "running"
        assert exec_status == "running"
        assert dispatched is True
        assert fake_orch.calls[0]["idempotency_key"] == f"pulse-init:{init.initiative_id}"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 2. Verifiable Objective Checks: Internal + Full External Loop + Auto-Check + Failure Backoff
# ---------------------------------------------------------------------------


def test_objective_checker_internal_and_full_external_loop(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path, "obj_checker.db")
    try:
        store = PulseStore(engine)
        pulse = store.ensure_primary("u1")
        pulse = store.update_pulse("u1", pulse.pulse_id, autonomy_level=2)
        now = datetime.now(UTC)

        # (A) Internal objective -> status='success' + real evidence + last_checked_at advanced
        now_db = now.replace(tzinfo=None)
        with engine.begin() as conn:
            conn.execute(
                insert(agent_memories).values(
                    memory_id="mem_1",
                    user_id="u1",
                    kind="fact",
                    fact="Plano de treino de corrida atualizado para 5km",
                    scope_type="global",
                    salience=0.9,
                    status="active",
                    trust=1,
                    source_kind="user",
                    created_at=now_db,
                    updated_at=now_db,
                )
            )
        obj_internal = store.create_objective(
            "u1",
            pulse.pulse_id,
            title="Acompanhar corrida 5km",
            category="health",
            cadence_minutes=360,
            tracking_config={"sources": ["internal"]},
            check_immediately=True,
        )
        checker = ObjectiveCheckExecutor(engine, store)
        res_int = checker.check_objective("u1", pulse, obj_internal, now=now, persist=True)
        assert res_int.status == "success"
        assert len(res_int.evidence) > 0
        refreshed_int = store.get_objective("u1", obj_internal.objective_id)
        assert refreshed_int.last_check_status == "success"
        assert refreshed_int.last_checked_at is not None

        # (B) External objective -> needs_execution (NEVER fabricates last_checked_at or "no updates")
        obj_ext = store.create_objective(
            "u1",
            pulse.pulse_id,
            title="Monitorar apartamento 3 quartos Gran Jardim",
            category="interests",
            cadence_minutes=360,
            tracking_config={"sources": ["Facebook Marketplace", "Instagram"]},
            check_immediately=True,
        )
        chat_store = PostgresChatStore(engine)
        orchestrator = PulseOrchestrator(engine, store, chat_store=chat_store)
        pulse_engine = PulseEngine(engine, store=store, orchestrator=orchestrator)

        check_now_out = pulse_engine.check_objective_now("u1", obj_ext.objective_id, now=now)
        assert check_now_out["check"]["status"] == "needs_execution"
        assert check_now_out["objective"]["last_checked_at"] is None
        assert "nenhuma novidade" not in (check_now_out["objective"]["last_check_summary"] or "").lower()
        created_init = check_now_out["initiative"]
        assert created_init is not None
        assert created_init["kind"] == "investigation"
        assert created_init["state"] == "awaiting_approval"
        assert created_init["metadata"]["objective_check_run"] is True
        assert created_init["metadata"]["objective_id"] == obj_ext.objective_id

        # Find the inline proactive action message created in Pulse chat and approve in 1 tap!
        pulse = store.get_pulse("u1", pulse.pulse_id)
        with engine.connect() as conn:
            msg_row = (
                conn.execute(
                    select(conversation_messages)
                    .where(conversation_messages.c.conversation_id == pulse.primary_conversation_id)
                    .order_by(conversation_messages.c.sequence.desc())
                    .limit(1)
                )
                .mappings()
                .one()
            )
        meta = json.loads(msg_row["metadata_json"])
        group_id = meta["proactive_actions"]["action_group_id"]

        resolver = PulseActionResolver(engine, store=store, orchestrator=orchestrator, chat_store=chat_store)
        resolve_resp, _ = resolver.resolve_action(
            "u1",
            pulse.pulse_id,
            message_id=str(msg_row["message_id"]),
            group_id=group_id,
            option_id="opt_check_now",
            resolved_via="mobile",
            now=now + timedelta(minutes=1),
        )
        assert resolve_resp["status"] == "completed"
        assert resolve_resp["execution_status"] == "running"
        assert resolve_resp["dispatched"] is True
        orch_cid = resolve_resp["initiative"]["orchestrated_conversation_id"]
        assert orch_cid

        # Orchestrated turn finishes -> hook calls record_external_check_result!
        t_done = now + timedelta(minutes=2)
        updated_after_run = orchestrator.handle_orchestrated_turn_finished(
            "u1",
            conversation_id=orch_cid,
            failed=False,
            assistant_text="Encontrei 2 novos anúncios no Gran Jardim: https://instagram.com/p/apt123",
            tool_records=[
                {
                    "tool_name": "web_search",
                    "status": "ok",
                    "arguments": '{"q":"Gran Jardim 3 quartos"}',
                    "output": "https://instagram.com/p/apt123",
                }
            ],
            now=t_done,
        )
        assert updated_after_run is not None
        assert updated_after_run.last_check_status == "success"
        assert updated_after_run.last_checked_at is not None
        assert len(updated_after_run.last_check_evidence) >= 1
        assert updated_after_run.next_check_at is not None
        assert updated_after_run.next_check_at > t_done

        # Verify SSE pulse.objective.updated event was emitted
        with engine.connect() as conn:
            ev_types = [
                str(r)
                for r in conn.execute(
                    select(pulse_events.c.event_type).where(pulse_events.c.user_id == "u1")
                ).scalars().all()
            ]
        assert "pulse.objective.updated" in ev_types

        # (C) External failure preserves previous last_checked_at and applies backoff min(cadence, 60)
        prev_checked_at = updated_after_run.last_checked_at
        t_fail = t_done + timedelta(hours=6)
        failed_obj = checker.record_external_check_result(
            "u1",
            obj_ext.objective_id,
            status="failed",
            summary="",
            error_reason="Instagram retornou HTTP 429 rate limit",
            now=t_fail,
        )
        assert failed_obj.last_check_status == "failed"
        assert failed_obj.last_checked_at == prev_checked_at
        assert "429" in (failed_obj.last_check_summary or "")
        assert "nenhuma novidade" not in (failed_obj.last_check_summary or "").lower()
        assert failed_obj.next_check_at == t_fail + timedelta(minutes=60)

        # (D) Auto-check ONLY executes when auto_check_approved == True AND effective_autonomy >= 3 AND not tainted
        store.update_pulse("u1", pulse.pulse_id, autonomy_level=3)
        store.patch_objective_tracking_config("u1", obj_ext.objective_id, auto_check_approved=True)
        # Tainted objective MUST NOT auto-execute even at autonomy 3 + auto_check_approved
        store.update_objective("u1", obj_ext.objective_id, tainted=True)
        tainted_out = pulse_engine.check_objective_now("u1", obj_ext.objective_id, now=t_fail + timedelta(hours=2))
        assert tainted_out["initiative"]["state"] == "awaiting_approval"

        # Non-tainted objective at autonomy 3 + auto_check_approved DOES auto-execute!
        store.update_objective("u1", obj_ext.objective_id, tainted=False)
        auto_out = pulse_engine.check_objective_now("u1", obj_ext.objective_id, now=t_fail + timedelta(hours=4))
        assert auto_out["initiative"]["state"] == "running"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 3. Feed Gate (evaluate_feed_item) & Canonical Dedupe
# ---------------------------------------------------------------------------


def test_feed_gate_isolated_from_chat_cooldown_and_canonical_dedupe(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path, "feed_gate.db")
    try:
        store = PulseStore(engine)
        pulse = store.ensure_primary("u1")
        # Enable quiet hours 00:00..23:59 so chat proactive delivery would be digest/blocked
        pulse = store.update_pulse(
            "u1",
            pulse.pulse_id,
            autonomy_level=2,
            quiet_hours={"enabled": True, "start": "00:00", "end": "23:59", "timezone": "UTC"},
        )
        now = datetime.now(UTC)

        # Create a chat proactive initiative 1 minute ago (so chat cooldown is active!)
        store.create_initiative(
            "u1",
            pulse.pulse_id,
            kind="proposal",
            title="Chat ping recente",
            dedupe_key="chat_ping_recent",
            state="ready",
            created_at=now - timedelta(minutes=1),
        )

        # Feed item MUST NOT be blocked by chat cooldown or quiet hours!
        feed_prop_1 = ReflectionProposal(
            kind="feed_item",
            title="Nova release do Python 3.13",
            summary_markdown="Melhorias no JIT e estabilidade do free-threaded mode.",
            source_kind="news",
            topic_slug="python-3-13-release",
            source_links=({"url": "https://python.org/downloads/release/313"},),
            scores=DecisionScores(
                relevance=0.8,
                urgency=0.4,
                impact=0.7,
                novelty=0.8,
                confidence=0.8,
                user_receptivity=0.8,
                cost_efficiency=0.7,
            ),
        )
        out1 = evaluate_feed_item(store, pulse, feed_prop_1, now=now)
        assert out1.accepted is True
        assert out1.composite_score >= FEED_SCORE_THRESHOLD

        created_feed = store.create_initiative(
            "u1",
            pulse.pulse_id,
            kind="feed_item",
            title=feed_prop_1.title,
            dedupe_key=out1.dedupe_key,
            state="ready",
            urgency="digest",
            summary_markdown=feed_prop_1.summary_markdown,
            metadata={"content_hash": out1.content_hash, "version": 1},
            created_at=now,
        )

        # Same topic_slug + same content_hash within 72h -> skipped duplicate_recent
        out_dup = evaluate_feed_item(store, pulse, feed_prop_1, now=now + timedelta(hours=2))
        assert out_dup.accepted is False
        assert out_dup.skip_reason == "duplicate_recent"

        # Same topic_slug + DIFFERENT content_hash within 72h -> accepted with update_existing_initiative_id!
        feed_prop_updated = ReflectionProposal(
            kind="feed_item",
            title="Python 3.13.2 corrige bug crítico",
            summary_markdown="Patch de segurança lançado hoje com correções de SSL.",
            source_kind="news",
            topic_slug="python-3-13-release",
            source_links=({"url": "https://python.org/downloads/release/3132"},),
            scores=feed_prop_1.scores,
        )
        out_upd = evaluate_feed_item(store, pulse, feed_prop_updated, now=now + timedelta(hours=3))
        assert out_upd.accepted is True
        assert out_upd.update_existing_initiative_id == created_feed.initiative_id

        # Daily feed cap (MAX_FEED_ITEMS_PER_DAY == 6) enforced without touching chat cap
        for idx in range(MAX_FEED_ITEMS_PER_DAY - 1):
            store.create_initiative(
                "u1",
                pulse.pulse_id,
                kind="feed_item",
                title=f"Item {idx}",
                dedupe_key=f"feed_cap_{idx}",
                state="ready",
                urgency="digest",
                created_at=now,
            )
        fresh_feed = ReflectionProposal(
            kind="feed_item",
            title="Item 7",
            summary_markdown="Resumo 7",
            source_kind="news",
            topic_slug="item-7-unique",
            scores=feed_prop_1.scores,
        )
        out_cap = evaluate_feed_item(store, pulse, fresh_feed, now=now)
        assert out_cap.accepted is False
        assert out_cap.skip_reason == "daily_feed_cap"

        # Feed items do NOT count toward chat proactive quota!
        assert store.count_proactive_initiatives_since(pulse.pulse_id, now - timedelta(hours=24)) == 1

        # Ideas canonical dedupe: same action_slug within 7d skipped even with reformulated title
        idea_1 = ReflectionProposal(
            kind="proposal",
            title="Posso organizar os testes de CI",
            action_slug="organize-ci-tests",
            scores=feed_prop_1.scores,
        )
        dk_idea = compute_canonical_dedupe_key(
            pulse.pulse_id,
            kind="proposal",
            action_slug="organize-ci-tests",
        )
        store.create_initiative(
            "u1",
            pulse.pulse_id,
            kind="proposal",
            title=idea_1.title,
            dedupe_key=dk_idea,
            state="rejected",
            created_at=now,
        )
        idea_reformulated = ReflectionProposal(
            kind="proposal",
            title="Posso reestruturar toda a suite de CI agora",
            action_slug="organize-ci-tests",
            scores=feed_prop_1.scores,
        )
        idea_out = evaluate_proposal(
            store,
            pulse,
            idea_reformulated,
            now=now + timedelta(days=2),
        )
        assert idea_out.accepted is False
        assert idea_out.skip_reason == "duplicate_recent"
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 4. Reflection v1 Truncated Parser, Zero-SSRF Link Previews, Snapshot Metadata & Sequence Concurrency
# ---------------------------------------------------------------------------


def test_reflection_v1_parser_recovers_truncated_json_and_enforces_caps() -> None:
    truncated = """
    {
      "schema_version": 1,
      "ideas": [
        {"kind": "proposal", "title": "Posso resumir o roadmap", "summary_markdown": "Resumo pronto", "action_slug": "roadmap"},
        {"kind": "investigation", "title": "Posso verificar custos", "summary_markdown": "Custos cloud", "action_slug": "costs"},
        {"kind": "proposal", "title": "Terceira ideia acima do cap", "summary_markdown": "Descartada"}
      ],
      "feed_items": [
        {"title": "Novidade 1", "summary_markdown": "Texto 1", "topic_slug": "nov-1"},
        {"title": "Novidade 2", "summary_markdown": "Texto 2", "topic_slug": "nov-2"
    """
    parsed = parse_reflection_output_v1(truncated)
    assert parsed.partial_parse is True
    assert len(parsed.proposals) == 2  # hard cap ideas <= 2
    assert len(parsed.feed_items) == 1  # recovered complete first feed item despite truncation of 2nd!
    assert parsed.feed_items[0].kind == "feed_item"


def test_build_safe_link_previews_zero_ssrf_and_no_remote_images() -> None:
    # Blocked URLs
    for bad in (
        "javascript:alert(1)",
        "data:text/html,<h1>x</h1>",
        "file:///etc/passwd",
        "ftp://example.com/a",
        "https://user:pass@example.com/secret",
        "http://localhost:8080/admin",
        "http://service.local/api",
        "http://db.internal/status",
        "http://127.0.0.1/metrics",
        "http://10.0.0.5/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://192.168.1.1/router",
        "http://100.64.0.1/cgnat",
        "http://[::1]/secret",
        "http://[fd00::1]/ula",
        "http://intranet/path",
    ):
        assert validate_public_http_url(bad) is None, f"Should reject {bad}"

    previews = build_safe_link_previews(
        content="Veja [Guia Oficial](https://docs.python.org/3/whatsnew/3.13.html) e http://127.0.0.1/bad",
        source_links=[
            {
                "title": "Anúncio Gran Jardim",
                "url": "https://www.instagram.com/p/abc123/",
                "description": "3 quartos",
                "image_url": "https://evil.example/track.png",
                "thumbnail_library_item_id": "upl_should_be_rejected",
            }
        ],
        local_image_attachment_id="att_local_img_1",
    )
    assert len(previews) == 2
    assert previews[0]["domain"] == "instagram.com"
    assert previews[0]["title"] == "Anúncio Gran Jardim"
    assert previews[0]["thumbnail_library_item_id"] == "att_local_img_1"
    assert "image_url" not in previews[0]
    assert previews[1]["domain"] == "docs.python.org"
    assert previews[1]["title"] == "Guia Oficial"


def test_snapshot_queries_serialize_metadata_and_concurrent_sequences(tmp_path: Path) -> None:
    engine = _make_engine(tmp_path, "seq_meta.db")
    try:
        store = PulseStore(engine)
        chat_store = PostgresChatStore(engine)
        pulse = store.ensure_primary("u1")
        conv = chat_store.ensure_pulse_conversation("u1", pulse.pulse_id, title="Pulse", mode="pulse")
        cid = str(conv["conversation_id"])
        pulse = store.get_pulse("u1", pulse.pulse_id)

        # Concurrent writers (proactive delivery + chat turns) on the same conversation
        def _deliver(idx: int) -> dict[str, Any] | None:
            return deliver_proactive_chat_message(
                engine,
                user_id="u1",
                pulse=pulse,
                content=f"Proativa {idx} https://example.com/item-{idx}",
                metadata={"source_initiative_id": f"init_{idx}"},
            )

        def _turn(idx: int):
            return chat_store.create(
                user_id="u1",
                message=f"Mensagem user {idx}",
                provider="openai",
                model_id="gpt-4o-mini",
                idempotency_key=f"idem-seq-{idx}",
                conversation_id=cid,
                code_mode="pulse",
            )

        with ThreadPoolExecutor(max_workers=6) as pool:
            futs = [pool.submit(_deliver, i) for i in range(4)] + [pool.submit(_turn, i) for i in range(3)]
            for f in futs:
                f.result()

        with engine.connect() as conn:
            seqs = [
                int(s)
                for s in conn.execute(
                    select(conversation_messages.c.sequence)
                    .where(conversation_messages.c.conversation_id == cid)
                    .order_by(conversation_messages.c.sequence.asc())
                ).scalars().all()
            ]
        # 4 proactive + 3*2 turn messages = 10 unique contiguous sequences
        assert seqs == list(range(1, 11))

        # Verify metadata serialization across all 3 snapshot query entrypoints
        snap = query_conversation_snapshot(
            engine,
            None,
            cid,
            "u1",
            public_activity_fn=lambda *a, **kw: {},
        )
        proactive_msgs = [m for m in snap["messages"] if isinstance(m.get("metadata"), dict)]
        assert len(proactive_msgs) == 4
        assert any(m["metadata"].get("link_previews") for m in proactive_msgs)

        older = query_older_messages(engine, cid, "u1", before_sequence=11, limit=20)
        assert any(isinstance(m.get("metadata"), dict) for m in older["messages"])

        turns_page = query_conversation_turns_page(
            engine,
            None,
            cid,
            "u1",
        )
        assert any(isinstance(m.get("metadata"), dict) for m in turns_page["messages"])
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 7. P1-B1: External objective check requires verifiable successful tool calls
# ---------------------------------------------------------------------------


def test_orchestrator_external_check_requires_verifiable_successful_tool_calls(tmp_path: Path) -> None:
    from agentos.persistence.postgres.schema import conversation_tool_records

    engine = _make_engine(tmp_path, "ext_check_honesty.db")
    try:
        store = PulseStore(engine)
        pulse = store.ensure_primary("u1")
        chat_store = PostgresChatStore(engine)
        orchestrator = PulseOrchestrator(engine, store, chat_store=chat_store)
        now = datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)

        obj = store.create_objective(
            "u1",
            pulse.pulse_id,
            title="Monitorar vagas remotas Python",
            category="career",
            cadence_minutes=180,
            tracking_config={"sources": ["LinkedIn", "GitHub Jobs"]},
            check_immediately=True,
        )

        def _make_check_initiative(conv_id: str, dedupe: str) -> Any:
            return store.create_initiative(
                "u1",
                pulse.pulse_id,
                objective_id=obj.objective_id,
                kind="investigation",
                state="running",
                title=f"Checagem externa: {obj.title}",
                dedupe_key=dedupe,
                orchestrated_conversation_id=conv_id,
                metadata={
                    "objective_check_run": True,
                    "objective_id": obj.objective_id,
                    "external_sources": ["LinkedIn", "GitHub Jobs"],
                },
            )

        # (a) Text-only assistant reply with ZERO tool calls -> MUST NOT fabricate external_run or advance last_checked_at
        init_text_only = _make_check_initiative("chat_ext_text_only", "dk-ext-text-only")
        res_a = orchestrator.handle_orchestrated_turn_finished(
            "u1",
            conversation_id="chat_ext_text_only",
            failed=False,
            assistant_text="Olhei no LinkedIn e parece que há 3 vagas boas hoje.",
            tool_records=[],
            now=now,
        )
        assert res_a is not None
        assert res_a.last_check_status in ("failed", "unsupported")
        assert res_a.last_check_status == "unsupported"
        assert res_a.last_checked_at is None
        assert res_a.last_check_evidence == ()
        assert "nenhuma fonte externa" in (res_a.last_check_summary or "").lower()
        assert store.get_initiative("u1", init_text_only.initiative_id).state == "failed"

        # (b) All tool calls failed / errored -> status='failed', ZERO evidence, last_checked_at NOT advanced
        init_failed_tools = _make_check_initiative("chat_ext_failed_tools", "dk-ext-failed-tools")
        res_b = orchestrator.handle_orchestrated_turn_finished(
            "u1",
            conversation_id="chat_ext_failed_tools",
            failed=False,
            assistant_text="Tentei buscar mas deu erro.",
            tool_records=[
                {
                    "tool_name": "web_search",
                    "status": "failed",
                    "arguments": '{"q":"python remote"}',
                    "output": "HTTP 429 rate limit",
                },
                {
                    "tool_name": "fetch_url",
                    "status": "error",
                    "error_code": "TIMEOUT",
                    "arguments": '{"url":"https://example.com"}',
                    "output": "",
                },
                {
                    "tool_name": "web_search",
                    "status": "ok",
                    "is_error": True,
                    "output": "tool crashed",
                },
            ],
            now=now + timedelta(minutes=10),
        )
        assert res_b is not None
        assert res_b.last_check_status == "failed"
        assert res_b.last_checked_at is None
        assert res_b.last_check_evidence == ()
        assert "nenhuma fonte externa" in (res_b.last_check_summary or "").lower()
        assert store.get_initiative("u1", init_failed_tools.initiative_id).state == "failed"

        # (c) Verifiable successful tool call persisted in conversation_tool_records (tool_records=None path)
        #     alongside a failed tool call -> ONLY successful tool recorded as evidence, status='success', last_checked_at advanced!
        init_ok = _make_check_initiative("chat_ext_ok_db", "dk-ext-ok-db")
        t_ok = now + timedelta(minutes=20)
        t_ok_db = t_ok.replace(tzinfo=None)
        with engine.begin() as conn:
            conn.execute(
                insert(conversation_tool_records).values(
                    record_id="tool:chat_ext_ok_db:1",
                    conversation_id="chat_ext_ok_db",
                    turn_id="turn_ext_1",
                    user_id="u1",
                    sequence=1,
                    tool_name="fetch_url",
                    arguments='{"url":"https://blocked.example/jobs"}',
                    status="failed",
                    summary="HTTP 403 Forbidden",
                    created_at=t_ok_db,
                )
            )
            conn.execute(
                insert(conversation_tool_records).values(
                    record_id="tool:chat_ext_ok_db:2",
                    conversation_id="chat_ext_ok_db",
                    turn_id="turn_ext_1",
                    user_id="u1",
                    sequence=2,
                    tool_name="web_search",
                    arguments='{"q":"vagas python remoto"}',
                    status="succeeded",
                    summary="2 vagas encontradas: https://jobs.python.org/jobs/1234/",
                    created_at=t_ok_db,
                )
            )

        res_c = orchestrator.handle_orchestrated_turn_finished(
            "u1",
            conversation_id="chat_ext_ok_db",
            turn_id="turn_ext_1",
            failed=False,
            assistant_text="Encontrei 2 vagas Python remotas em https://jobs.python.org/jobs/1234/.",
            tool_records=None,
            now=t_ok,
        )
        assert res_c is not None
        assert res_c.last_check_status == "success"
        assert res_c.last_checked_at == t_ok
        assert len(res_c.last_check_evidence) == 1
        assert res_c.last_check_evidence[0]["source"] == "web_search"
        assert res_c.last_check_evidence[0]["kind"] == "external_tool"
        assert res_c.last_check_evidence[0]["status"] == "succeeded"
        assert store.get_initiative("u1", init_ok.initiative_id).state == "ready"

        # Follow-up text-only run MUST preserve previous verified last_checked_at (t_ok)!
        _make_check_initiative("chat_ext_text_followup", "dk-ext-text-followup")
        res_d = orchestrator.handle_orchestrated_turn_finished(
            "u1",
            conversation_id="chat_ext_text_followup",
            failed=False,
            assistant_text="Sem novidades aparentes.",
            tool_records=[],
            now=t_ok + timedelta(hours=3),
        )
        assert res_d is not None
        assert res_d.last_check_status == "unsupported"
        assert res_d.last_checked_at == t_ok
    finally:
        engine.dispose()


# ---------------------------------------------------------------------------
# 8. P1-B2: Pulse Library SQL pagination (high volume + timestamp ties + LIKE escape + preview name parity)
# ---------------------------------------------------------------------------


def test_pulse_library_sql_pagination_high_volume_ties_and_preview_name_compat(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agentos.agentic.workspace import UPLOAD_DIRECTORY, _directory_name
    from agentos.api.pulse_library_routes import register_pulse_library_routes
    from agentos.persistence.postgres.schema import (
        conversation_message_attachments,
        conversations,
        projects,
    )

    engine = _make_engine(tmp_path, "pulse_lib_pagination.db")
    managed_root = tmp_path / "managed_u1"
    managed_root.mkdir(parents=True, exist_ok=True)
    try:
        store = PulseStore(engine)
        pulse = store.ensure_primary("u1")
        conv_id = "conv_pulse_lib_1"
        base_ts = datetime(2026, 12, 8, 10, 0, 0, tzinfo=UTC)
        base_ts_db = base_ts.replace(tzinfo=None)

        with engine.begin() as conn:
            conn.execute(
                insert(conversations).values(
                    conversation_id=conv_id,
                    user_id="u1",
                    title="Pulse Chat",
                    provider="openai",
                    model_id="gpt-4o-mini",
                    state="idle",
                    mode="pulse",
                    created_at=base_ts_db,
                    updated_at=base_ts_db,
                )
            )

        ws_upload_dir = managed_root / _directory_name(conv_id) / UPLOAD_DIRECTORY
        ws_upload_dir.mkdir(parents=True, exist_ok=True)

        expected_files_order: list[tuple[datetime, str]] = []
        expected_media_order: list[tuple[datetime, str]] = []

        # Seed 28 file attachments + 14 projects = 42 items in files tab, including:
        # - Exact timestamp ties across 6 attachments AND 4 projects at tie_ts!
        # - Special LIKE characters (% and _) in filenames
        # - 12 media attachments for media tab
        tie_ts = base_ts + timedelta(minutes=50)
        with engine.begin() as conn:
            for i in range(28):
                att_id = f"att_doc_{i:02d}"
                if i < 6:
                    ts = tie_ts
                else:
                    ts = base_ts + timedelta(minutes=i)
                fname = (
                    f"relatorio_100%_especial_{i:02d}.md"
                    if i in (3, 15)
                    else f"documento-{i:02d}.txt"
                )
                rel_path = f"{UPLOAD_DIRECTORY}/{att_id}.txt"
                if i == 0:
                    (ws_upload_dir / f"{att_id}.txt").write_text("Conteudo de preview mobile", encoding="utf-8")
                conn.execute(
                    insert(conversation_message_attachments).values(
                        attachment_id=att_id,
                        message_id=f"msg_{i:02d}",
                        conversation_id=conv_id,
                        user_id="u1",
                        path=rel_path,
                        original_name=fname,
                        media_type="text/markdown" if fname.endswith(".md") else "text/plain",
                        kind="document",
                        bytes=26,
                        created_at=ts.replace(tzinfo=None),
                    )
                )
                expected_files_order.append((ts, att_id))

            for j in range(14):
                # Mix project_ids with and without "proj_" prefix to test opaque_id ordering parity
                raw_pid = f"proj_space_{j:02d}" if j % 2 == 0 else f"space_{j:02d}"
                opaque_pid = raw_pid if raw_pid.startswith("proj_") else f"proj_{raw_pid}"
                ts = tie_ts if j < 4 else base_ts + timedelta(minutes=j * 2 + 1)
                conn.execute(
                    insert(projects).values(
                        project_id=raw_pid,
                        user_id="u1",
                        workspace_id=f"ws_{j:02d}",
                        name=f"Space {j:02d}",
                        description=f"Descricao 100%_tag {j:02d}" if j == 2 else f"Espaco numero {j:02d}",
                        created_at=base_ts_db,
                        updated_at=ts.replace(tzinfo=None),
                        archived_at=None,
                    )
                )
                expected_files_order.append((ts, opaque_pid))

            for k in range(12):
                att_id = f"att_img_{k:02d}"
                ts = tie_ts if k < 4 else base_ts + timedelta(minutes=k)
                conn.execute(
                    insert(conversation_message_attachments).values(
                        attachment_id=att_id,
                        message_id=f"msg_img_{k:02d}",
                        conversation_id=conv_id,
                        user_id="u1",
                        path=f"{UPLOAD_DIRECTORY}/{att_id}.png",
                        original_name=f"foto-{k:02d}.png",
                        media_type="image/png",
                        kind="image",
                        bytes=1024,
                        created_at=ts.replace(tzinfo=None),
                    )
                )
                expected_media_order.append((ts, att_id))

        expected_files_order.sort(key=lambda item: (item[0], item[1]), reverse=True)
        expected_media_order.sort(key=lambda item: (item[0], item[1]), reverse=True)

        app = FastAPI()
        services = SimpleNamespace(
            pulse_store=store,
            security=SimpleNamespace(authorize=lambda *a, **kw: None),
            managed_root_for=lambda uid: managed_root,
        )
        principal = SimpleNamespace(user_id="u1")
        register_pulse_library_routes(app, services, lambda _req: principal)
        client = TestClient(app)

        # 1. Paginate ALL 42 items in files tab with limit=10 -> zero duplicates, zero gaps, exact tie order!
        collected_files: list[str] = []
        cursor: str | None = None
        pages_seen = 0
        while True:
            params: dict[str, Any] = {"tab": "files", "limit": 10}
            if cursor is not None:
                params["cursor"] = cursor
            resp = client.get(f"/v1/pulses/{pulse.pulse_id}/library", params=params)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            pages_seen += 1
            assert len(body["items"]) <= 10
            collected_files.extend(item["item_id"] for item in body["items"])
            cursor = body["next_cursor"]
            if cursor is None:
                break
            assert pages_seen < 20  # guard against infinite cursor loop

        assert pages_seen == 5  # ceil(42 / 10)
        assert len(collected_files) == len(set(collected_files)) == 42
        assert collected_files == [item_id for _, item_id in expected_files_order]

        # 2. Verify LIKE escaping for literal "100%_" (must match only the 3 items containing literal "100%_")
        q_resp = client.get(
            f"/v1/pulses/{pulse.pulse_id}/library",
            params={"tab": "files", "q": "100%_", "limit": 10},
        )
        assert q_resp.status_code == 200, q_resp.text
        q_ids = {item["item_id"] for item in q_resp.json()["items"]}
        assert q_ids == {"att_doc_03", "att_doc_15", "proj_space_02"}
        assert q_resp.json()["next_cursor"] is None

        # 3. Paginate media tab with limit=5 across timestamp ties
        collected_media: list[str] = []
        cursor = None
        while True:
            params = {"tab": "media", "limit": 5}
            if cursor is not None:
                params["cursor"] = cursor
            resp = client.get(f"/v1/pulses/{pulse.pulse_id}/library", params=params)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            collected_media.extend(item["item_id"] for item in body["items"])
            cursor = body["next_cursor"]
            if cursor is None:
                break
        assert collected_media == [item_id for _, item_id in expected_media_order]

        # 4. Preview endpoint returns BOTH "filename" and "name" for mobile client compatibility
        prev = client.get(
            f"/v1/pulses/{pulse.pulse_id}/library/content",
            params={"item_id": "att_doc_00", "preview": "true"},
        )
        assert prev.status_code == 200, prev.text
        prev_json = prev.json()
        assert prev_json["filename"] == "documento-00.txt"
        assert prev_json["name"] == "documento-00.txt"
        assert prev_json["content"] == "Conteudo de preview mobile"
    finally:
        engine.dispose()
