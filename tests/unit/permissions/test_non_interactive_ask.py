from __future__ import annotations

import json
from pathlib import Path

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.session import TurnSession
from agentos.agentic.workspace import ConversationWorkspace
from agentos.settings.paths import orin_user_dir


def test_a_non_interactive_code_toolset_refuses_an_ordinary_ask(tmp_path: Path) -> None:
    workspace = ConversationWorkspace(tmp_path, "conv-ask")
    refusing = AgentToolset(workspace, code_mode_active=True, permission_mode="ask_permissions", non_interactive_ask="deny")
    outcome = refusing.invoke("run_command", {"command": "mkdir made_by_refused"})
    assert outcome.error_code == "CODE_PERMISSION_DENIED" and "nonInteractiveAsk" in outcome.content
    assert not (workspace.root / "made_by_refused").exists()
    allowing = AgentToolset(workspace, code_mode_active=True, permission_mode="ask_permissions", non_interactive_ask="allow")
    assert allowing.invoke("run_command", {"command": "mkdir made_by_allowed"}).status == "succeeded"


class Store:
    turn = {"turn_id": "t", "conversation_id": "c", "user_id": "u", "execution_id": "e", "provider": "openrouter",
            "model_id": "m", "user_message_id": "um", "assistant_message_id": "am"}

    def load(self, turn_id): return self.turn
    def history_for_turn(self, turn): return [{"role": "user", "content": "go"}]
    def lifecycle(self, turn, state, **payload): pass
    def delta(self, turn, text): pass
    def finish(self, turn, *, failed=False, code=None): pass
    def record(self, *args, **kwargs): pass
    def main_agent_id(self, turn): return "agent:c:main"


class Agents:
    def list(self): return []


def _allowed(tmp_path: Path, repository: dict | None = None, **turn) -> bool:
    store = Store()
    session = TurnSession(turn={**store.turn, **turn}, store=store, agents_store=Agents(), memory_store=None,
                          provider_factory=lambda: object(), workspace_root=tmp_path, enable_subagents=False)
    if repository is not None:
        path = session.workspace.root / ".orin" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(repository), encoding="utf-8")
    return session.build_runtime().toolset._non_interactive_ask_allowed


def test_the_session_decides_from_the_turn_and_the_user(tmp_path: Path) -> None:
    assert _allowed(tmp_path) is True  # Human Chat turn (interactive_permissions=None): unchanged
    assert _allowed(tmp_path, code_mode="code") is True  # no explicit flag: unchanged
    assert _allowed(tmp_path, code_mode="code", interactive_permissions=False) is False
    assert _allowed(tmp_path, interactive_permissions=False) is False  # R-23: explicit non-interactive Chat also refuses ask
    assert _allowed(tmp_path, {"permissions": {"nonInteractiveAsk": "allow"}}, code_mode="code", interactive_permissions=False) is False
    path = orin_user_dir() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"permissions": {"nonInteractiveAsk": "allow"}}), encoding="utf-8")
    assert _allowed(tmp_path, code_mode="code", interactive_permissions=False) is True


def test_human_chat_turn_without_code_mode_keeps_executing_side_effect_tools(tmp_path: Path) -> None:
    """R-23 non-regression: a human-initiated Chat turn (interactive_permissions=None) still writes files."""
    store = Store()
    session = TurnSession(
        turn={**store.turn, "initiator_kind": "person"},
        store=store,
        agents_store=Agents(),
        memory_store=None,
        provider_factory=lambda: object(),
        workspace_root=tmp_path,
        enable_subagents=False,
    )
    toolset = session.build_runtime().toolset
    assert toolset._non_interactive_ask_allowed is True
    out = toolset.invoke("write_file", {"path": "human_note.txt", "content": "hello"})
    assert out.status == "succeeded"
    assert (session.workspace.root / "human_note.txt").read_text(encoding="utf-8") == "hello"


def test_non_interactive_chat_and_code_refuse_ask_immediately_even_with_broker_while_allowing_readonly(tmp_path: Path) -> None:
    from agentos.code_mode.permissions import ToolPermissionBroker

    workspace = ConversationWorkspace(tmp_path, "conv-non-inter")
    (workspace.root / "readme.txt").write_text("readable", encoding="utf-8")
    broker = ToolPermissionBroker(workspace)

    for code_mode_active in (False, True):
        toolset = AgentToolset(
            workspace,
            code_mode_active=code_mode_active,
            permission_mode="ask_permissions",
            permission_broker=broker,
            interactive_permissions=False,
            non_interactive_ask="deny",
            initiator_kind="schedule",
        )
        assert toolset._interactive_permissions is False
        # Mutating tool -> immediate deny without waiting on broker timeout
        refused = toolset.invoke("write_file", {"path": "blocked.txt", "content": "nope"})
        assert refused.status == "failed"
        assert refused.error_code == "CODE_PERMISSION_DENIED"
        assert not (workspace.root / "blocked.txt").exists()
        # Read-only tool -> still allowed
        ok = toolset.invoke("read_file", {"path": "readme.txt"})
        assert ok.status == "succeeded"


def test_scheduled_turn_in_full_autonomy_conversation_uses_ask_permissions_without_mutating_code_mode_runs(tmp_path: Path) -> None:
    from datetime import UTC, datetime
    import sqlalchemy as sa
    from agentos.code_mode.models import CodeAutonomy, CodeStage
    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.schema import code_mode_runs, metadata, schedules
    from agentos.persistence.sqlite import create_local_engine
    from agentos.workers.chat import ChatWorker

    db_path = tmp_path / "sched_r23.db"
    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    metadata.create_all(engine)
    store = PostgresChatStore(engine)
    now = datetime.now(UTC)

    with engine.begin() as conn:
        conn.execute(
            sa.insert(schedules).values(
                schedule_id="sched-1",
                user_id="u1",
                agent_id="agent:main",
                schedule_type="cron",
                target={"kind": "chat"},
                rule={"cron": "0 9 * * *", "source": "user"},
                timezone="UTC",
                policies={},
                state="active",
                version=1,
                next_fire_at=now,
                starts_at=now,
                idempotency_key="sched-r23-1",
                created_at=now,
                updated_at=now,
            )
        )

    # 1. Scheduled Code turn in a conversation whose code_mode_runs.autonomy == "full_autonomy"
    created = store.create(
        user_id="u1",
        message="run daily check",
        provider="openrouter",
        model_id="m1",
        idempotency_key="r23-sched-code-1",
        code_mode="code",
        scheduled_by_schedule_id="sched-1",
    )
    with engine.begin() as conn:
        conn.execute(
            sa.update(code_mode_runs)
            .where(code_mode_runs.c.turn_id == created.turn_id)
            .values(autonomy=CodeAutonomy.FULL_AUTONOMY.value, stage=CodeStage.IMPLEMENTING.value)
        )
    turn = store.claim(created.turn_id)
    assert turn is not None
    assert turn["initiator_kind"] == "schedule"

    worker = ChatWorker.__new__(ChatWorker)
    worker.store = store
    hydrated = worker._hydrate_scheduled_turn(turn)
    hydrated = worker._hydrate_code_mode(hydrated)

    assert hydrated["initiator_kind"] == "schedule"
    assert hydrated["interactive_permissions"] is False
    assert hydrated["permission_mode"] == "ask_permissions"

    # Crucial R-23 invariant: code_mode_runs.autonomy in DB was NOT mutated away from full_autonomy
    with engine.connect() as conn:
        persisted_autonomy = conn.execute(
            sa.select(code_mode_runs.c.autonomy).where(code_mode_runs.c.turn_id == created.turn_id)
        ).scalar_one()
    assert persisted_autonomy == CodeAutonomy.FULL_AUTONOMY.value

    # 2. Scheduled plain Chat turn (code_mode != "code") also gets initiator_kind="schedule" & interactive_permissions=False
    chat_created = store.create(
        user_id="u1",
        message="chat scheduled check",
        provider="openrouter",
        model_id="m1",
        idempotency_key="r23-sched-chat-1",
        scheduled_by_schedule_id="sched-1",
    )
    chat_turn = store.claim(chat_created.turn_id)
    assert chat_turn is not None
    chat_hydrated = worker._hydrate_scheduled_turn(chat_turn)
    chat_hydrated = worker._hydrate_code_mode(chat_hydrated)
    assert chat_hydrated["initiator_kind"] == "schedule"
    assert chat_hydrated["interactive_permissions"] is False
    assert _allowed(tmp_path, **{"interactive_permissions": chat_hydrated["interactive_permissions"]}) is False
