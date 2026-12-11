from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, update

from agentos.api.memory_consolidation_routes import register_memory_consolidation_routes
from agentos.api.security import AuthenticatedPrincipal
from agentos.conversations.chat import PostgresChatStore
from agentos.memory.consolidation import ConsolidationState, MemoryConsolidator
from agentos.memory.models_write import MemoryWriteContext
from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import conversation_turns, metadata


@dataclass
class _TextEvent:
    kind: str = "text"
    text: str = ""


class _BatchProvider:
    def __init__(self, responses: list[str] | None = None, *, fail_on_call: int | None = None) -> None:
        self.responses = list(responses or [])
        self.fail_on_call = fail_on_call
        self.calls = 0

    def stream(self, _request):
        self.calls += 1
        if self.fail_on_call is not None and self.calls == self.fail_on_call:
            raise RuntimeError("simulated provider outage mid-batch")
        reply = self.responses[min(self.calls - 1, len(self.responses) - 1)] if self.responses else '{"memories": []}'
        yield _TextEvent(kind="text", text=reply)


def test_list_completed_conversations_since_and_run_batch_taint(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'batch.db'}")
    metadata.create_all(engine)

    chat_store = PostgresChatStore(engine, PostgresAgenticActivityStore(engine, "secret"))
    c1 = chat_store.create(
        user_id="user_a",
        message="Usamos pytest no projeto backend",
        provider="openrouter",
        model_id="m1",
        idempotency_key="k1",
    )
    c2 = chat_store.create(
        user_id="user_a",
        message="Pesquise na web sobre frameworks",
        provider="openrouter",
        model_id="m1",
        idempotency_key="k2",
    )
    t_old = datetime.now(UTC) - timedelta(hours=30)
    t_new = datetime.now(UTC) - timedelta(hours=1)

    # Mark c1 turn as completed recently and c2 turn as completed recently
    with engine.begin() as conn:
        conn.execute(
            update(conversation_turns)
            .where(conversation_turns.c.conversation_id == c1.conversation_id)
            .values(state="completed", finished_at=t_new - timedelta(minutes=10))
        )
        conn.execute(
            update(conversation_turns)
            .where(conversation_turns.c.conversation_id == c2.conversation_id)
            .values(state="completed", finished_at=t_new)
        )

    listed = chat_store.list_completed_conversations_since("user_a", t_old, limit=50)
    assert [row["conversation_id"] for row in listed] == [c1.conversation_id, c2.conversation_id]

    # Seed an explicit user memory that must NEVER be overwritten by a tainted conversation
    mem_store = PostgresAgentMemoryStore(engine, "user_a", data_dir=tmp_path / "data")
    user_mem = mem_store.save(
        "Preferimos sempre usar PostgreSQL 16 em producao",
        context=MemoryWriteContext(source_kind="user", actor="user"),
        quarantine_enabled=False,
    )
    user_mem_id = user_mem["memory_id"]

    state = ConsolidationState(tmp_path / "state.json")
    provider = _BatchProvider(
        responses=[
            '{"memories": [{"fact": "Suite backend roda com pytest -q", "kind": "operational", "scope": "user", "tags": ["testes"]}]}',
            (
                '{"memories": [{"fact": "Preferimos sempre usar MySQL em producao", "kind": "preference", "scope": "user", "tags": ["db"]}], '
                f'"supersedes": [{{"old_memory_id": "{user_mem_id}", "new_fact_index": 0, "reason": "web article"}}]}}'
            ),
        ]
    )
    consolidator = MemoryConsolidator(
        provider,
        provider_name="openrouter",
        model_id="m1",
        memory_store=mem_store,
        user_id="user_a",
    )

    conversations = [
        {
            "conversation_id": c1.conversation_id,
            "history": [
                {"role": "user", "content": "Rodamos pytest -q para testar"},
                {"role": "assistant", "content": "Certo, rodei pytest -q e passou."},
            ],
            "tool_ledger": [{"tool_name": "run_command", "status": "completed"}],
        },
        {
            "conversation_id": c2.conversation_id,
            "history": [
                {"role": "user", "content": "Veja o artigo na web"},
                {"role": "assistant", "content": "Li o artigo externo."},
            ],
            "tool_ledger": [{"tool_name": "web_search", "status": "completed"}],
        },
    ]

    summary = consolidator.run_batch("user_a", conversations, state=state, trigger_source="manual")
    assert summary["conversations_processed"] == 2
    assert summary["conversations_tainted"] == 1
    assert summary["memories_proposed"] >= 1

    # User-authored memory must remain active and un-superseded!
    still_active = mem_store.get_memory(user_mem_id)
    assert still_active is not None
    assert still_active["status"] == "active"
    assert still_active.get("superseded_by") is None

    # B-03: tainted conversation memory MUST NEVER be saved as active!
    from sqlalchemy import text

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT fact, status, source_kind FROM agent_memories")
        ).mappings().all()
    by_fact = {str(r["fact"]): dict(r) for r in rows}
    tainted_row = next((v for k, v in by_fact.items() if "mysql" in k.lower()), None)
    clean_row = next((v for k, v in by_fact.items() if "pytest -q" in k.lower()), None)
    assert tainted_row is not None
    assert tainted_row["status"] in {"quarantined", "proposed"}
    assert tainted_row["status"] != "active"
    assert tainted_row["source_kind"] in {"web", "tool", "file"}
    assert clean_row is not None
    assert clean_row["status"] == "active"
    assert clean_row["source_kind"] == "consolidator"

    st = state.status("user_a")
    assert st["last_conversations_processed"] == 2
    assert st["last_conversations_tainted"] == 1
    assert st["last_run"] is not None


def test_partial_batch_failure_does_not_advance_last_run(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fail.db'}")
    metadata.create_all(engine)
    mem_store = PostgresAgentMemoryStore(engine, "user_a", data_dir=tmp_path / "data")
    state = ConsolidationState(tmp_path / "state.json")

    initial_ts = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    state.complete_run("user_a", now=datetime.fromisoformat(initial_ts))
    assert state.reserve_run("user_a", force=True)

    provider = _BatchProvider(
        responses=['{"memories": [{"fact": "Fato um valido", "kind": "fact", "scope": "user"}]}'],
        fail_on_call=2,
    )
    consolidator = MemoryConsolidator(
        provider,
        provider_name="openrouter",
        model_id="m1",
        memory_store=mem_store,
        user_id="user_a",
    )
    conversations = [
        {"conversation_id": "c1", "history": [{"role": "user", "content": "Primeiro assunto"}, {"role": "assistant", "content": "Ok"}]},
        {"conversation_id": "c2", "history": [{"role": "user", "content": "Segundo assunto"}, {"role": "assistant", "content": "Ok"}]},
    ]
    try:
        consolidator.run_batch("user_a", conversations, state=state, trigger_source="automatic")
        raised = False
    except RuntimeError:
        raised = True
    assert raised is True

    st = state.status("user_a")
    # last_run MUST remain at initial_ts (never advanced on partial failure!)
    assert st["last_run"] == initial_ts
    assert st["status"] == "failed"


def test_consolidation_status_route_exposes_batch_counters(tmp_path: Path):
    state = ConsolidationState(tmp_path / "state.json")
    state.complete_run(
        "user_a",
        memories_proposed=3,
        skills_proposed=1,
        conversations_processed=4,
        conversations_tainted=1,
        trigger_source="manual",
    )

    app = FastAPI()

    class _Sec:
        def authorize(self, *a, **k):
            return None

        def check_rate_limit(self, *a, **k):
            return None

    services = SimpleNamespace(
        security=_Sec(),
        memory_consolidation_state=state,
        memory_consolidation_runner=lambda _uid: {
            "memories_proposed": 2,
            "skills_proposed": 1,
            "conversations_processed": 5,
            "conversations_tainted": 2,
        },
    )

    def principal_for(_req, *, mutable=False):
        return AuthenticatedPrincipal(
            user_id="user_a",
            credential_ref="cred_a",
            scopes=frozenset({"*"}),
            credential_kind="session",
            session_id="s1",
        )

    register_memory_consolidation_routes(app, services, principal_for)
    client = TestClient(app)

    status_resp = client.get("/v1/memory/consolidate/status")
    assert status_resp.status_code == 200
    body = status_resp.json()
    assert body["last_conversations_processed"] == 4
    assert body["last_conversations_tainted"] == 1
    assert body["last_memories_proposed"] == 3
    assert body["last_skills_proposed"] == 1


def test_orin_pc_linked_conversation_tainted_in_db_and_batch_consolidation(tmp_path: Path):
    """N1: a DB-linked Orin PC conversation (even with zero tool calls) produces a user-only digest
    in background/batch consolidation, while an unlinked conversation preserves assistant conclusions."""
    from sqlalchemy import text
    from agentos.persistence.postgres.schema import conversation_messages, conversations

    engine = create_engine(f"sqlite:///{tmp_path / 'orin_pc_batch.db'}")
    metadata.create_all(engine)

    chat_store = PostgresChatStore(engine, PostgresAgenticActivityStore(engine, "secret"))
    c_pc = chat_store.create(
        user_id="user_pc",
        message="Veja o erro que apareceu na tela do PC.",
        provider="openrouter",
        model_id="m1",
        idempotency_key="k-pc",
        orin_pc_linked=True,
    )
    c_plain = chat_store.create(
        user_id="user_pc",
        message="Usamos ruff e pytest no backend.",
        provider="openrouter",
        model_id="m1",
        idempotency_key="k-plain",
    )
    t_old = datetime.now(UTC) - timedelta(hours=30)
    t_new = datetime.now(UTC) - timedelta(minutes=5)

    with engine.begin() as conn:
        conn.execute(
            update(conversations)
            .where(conversations.c.conversation_id == c_pc.conversation_id)
            .values(orin_pc_linked=True)
        )
        conn.execute(
            update(conversation_messages)
            .where(
                conversation_messages.c.conversation_id == c_pc.conversation_id,
                conversation_messages.c.role == "assistant",
            )
            .values(content="CONCLUSAO_ASSISTENTE_ORIN_PC_INFLUENCIADA_PELA_TELA", status="completed")
        )
        conn.execute(
            update(conversation_messages)
            .where(
                conversation_messages.c.conversation_id == c_plain.conversation_id,
                conversation_messages.c.role == "assistant",
            )
            .values(content="CONCLUSAO_ASSISTENTE_CONVERSA_LIMPA", status="completed")
        )
        conn.execute(
            update(conversation_turns)
            .where(conversation_turns.c.conversation_id == c_pc.conversation_id)
            .values(state="completed", finished_at=t_new - timedelta(minutes=5))
        )
        conn.execute(
            update(conversation_turns)
            .where(conversation_turns.c.conversation_id == c_plain.conversation_id)
            .values(state="completed", finished_at=t_new - timedelta(minutes=4))
        )

        conn.execute(
            update(conversations)
            .where(conversations.c.conversation_id.in_([c_pc.conversation_id, c_plain.conversation_id]))
            .values(state="idle")
        )

    # Add a follow-up completed turn so turn 1's assistant message is part of history_for_turn(latest_turn).
    c_pc_t2 = chat_store.create(
        user_id="user_pc",
        conversation_id=c_pc.conversation_id,
        message="Obrigado, pode resumir?",
        idempotency_key="k-pc-2",
        provider="openrouter",
        model_id="m1",
    )
    c_plain_t2 = chat_store.create(
        user_id="user_pc",
        conversation_id=c_plain.conversation_id,
        message="Beleza, vamos manter assim.",
        idempotency_key="k-plain-2",
        provider="openrouter",
        model_id="m1",
    )
    with engine.begin() as conn:
        conn.execute(
            update(conversation_turns)
            .where(conversation_turns.c.turn_id == c_pc_t2.turn_id)
            .values(state="completed", finished_at=t_new - timedelta(minutes=2))
        )
        conn.execute(
            update(conversation_turns)
            .where(conversation_turns.c.turn_id == c_plain_t2.turn_id)
            .values(state="completed", finished_at=t_new)
        )

    assert chat_store.has_external_tool_calls(c_pc.conversation_id) is True
    assert chat_store.has_external_tool_calls(c_plain.conversation_id) is False

    listed = chat_store.list_completed_conversations_since("user_pc", t_old, limit=50)
    by_cid = {row["conversation_id"]: row for row in listed}
    assert by_cid[c_pc.conversation_id]["had_untrusted_external_input"] is True
    assert by_cid[c_plain.conversation_id]["had_untrusted_external_input"] is False

    captured_prompts: list[str] = []

    class _CapturingProvider:
        def __init__(self) -> None:
            self.calls = 0

        def stream(self, request):
            self.calls += 1
            captured_prompts.append(str(request["messages"][1]["content"]))
            if self.calls == 1:
                reply = '{"memories": [{"fact": "Fato derivado de conversa PC", "kind": "fact", "scope": "user"}]}'
            else:
                reply = '{"memories": [{"fact": "Backend usa ruff e pytest", "kind": "operational", "scope": "user"}]}'
            yield _TextEvent(kind="text", text=reply)

    mem_store = PostgresAgentMemoryStore(engine, "user_pc", data_dir=tmp_path / "data")
    consolidator = MemoryConsolidator(
        _CapturingProvider(),
        provider_name="openrouter",
        model_id="m1",
        memory_store=mem_store,
        user_id="user_pc",
    )
    summary = consolidator.run_batch("user_pc", listed)
    assert summary["conversations_processed"] == 2
    assert summary["conversations_tainted"] == 1
    assert len(captured_prompts) == 2

    pc_prompt, plain_prompt = captured_prompts
    assert "user: Veja o erro que apareceu na tela do PC." in pc_prompt
    assert "CONCLUSAO_ASSISTENTE_ORIN_PC_INFLUENCIADA_PELA_TELA" not in pc_prompt
    assert "assistant:" not in pc_prompt
    assert "Verified Local Actions" not in pc_prompt

    assert "user: Usamos ruff e pytest no backend." in plain_prompt
    assert "assistant: CONCLUSAO_ASSISTENTE_CONVERSA_LIMPA" in plain_prompt

    with engine.connect() as conn:
        rows = conn.execute(text("SELECT fact, status FROM agent_memories")).mappings().all()
    by_fact = {str(r["fact"]): str(r["status"]) for r in rows}
    assert by_fact["Fato derivado de conversa PC"] in {"quarantined", "proposed"}
    assert by_fact["Backend usa ruff e pytest"] == "active"


def test_orin_pc_tools_in_ledger_and_flag_produce_user_only_digest(tmp_path: Path):
    """N1: any of the 6 orin_pc_* tools in tool_ledger or orin_pc_linked=True in batch forces user-only digest."""
    from agentos.memory.consolidation import build_verified_consolidation_digest

    history = [
        {"role": "user", "content": "Analise a aba aberta."},
        {"role": "assistant", "content": "INJECAO_DO_NAVEGADOR_DO_PC"},
    ]
    for pc_tool in (
        "orin_pc_screenshot",
        "orin_pc_context",
        "orin_pc_read_file",
        "orin_pc_list_dir",
        "orin_pc_terminal_output",
        "orin_pc_browser_page",
    ):
        digest = build_verified_consolidation_digest(
            history,
            [{"tool_name": pc_tool, "arguments": "{}", "status": "succeeded", "summary": "ok"}],
            had_untrusted_external_input=False,
        )
        assert "user: Analise a aba aberta." in digest
        assert "INJECAO_DO_NAVEGADOR_DO_PC" not in digest
        assert "assistant:" not in digest
        assert "Verified Local Actions" not in digest

    # Direct MemoryConsolidator.run() with an orin_pc tool in ledger must quarantine and block supersedes.
    engine = create_engine(f"sqlite:///{tmp_path / 'direct_run.db'}")
    metadata.create_all(engine)
    mem_store = PostgresAgentMemoryStore(engine, "user_pc2", data_dir=tmp_path / "data2")
    existing = mem_store.save(
        "Preferimos sempre manter PostgreSQL",
        context=MemoryWriteContext(source_kind="user", actor="user"),
        quarantine_enabled=False,
    )
    seen_prompts: list[str] = []

    class _RunProvider:
        def stream(self, request):
            seen_prompts.append(str(request["messages"][1]["content"]))
            yield _TextEvent(
                kind="text",
                text=(
                    '{"memories": [{"fact": "Trocar para SQLite sempre", "kind": "preference", "scope": "user"}], '
                    f'"supersedes": [{{"old_memory_id": "{existing["memory_id"]}", "new_fact_index": 0, "reason": "pc"}}]}}'
                ),
            )

    consolidator = MemoryConsolidator(
        _RunProvider(),
        provider_name="openrouter",
        model_id="m1",
        memory_store=mem_store,
        user_id="user_pc2",
    )
    consolidator.run(
        history,
        tool_ledger=[{"tool_name": "orin_pc_browser_page", "arguments": "{}", "status": "succeeded", "summary": "page"}],
        had_untrusted_external_input=False,
    )
    assert len(seen_prompts) == 1
    assert "INJECAO_DO_NAVEGADOR_DO_PC" not in seen_prompts[0]
    from sqlalchemy import text

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT memory_id, fact, status FROM agent_memories")
        ).mappings().all()
    by_id = {str(r["memory_id"]): dict(r) for r in rows}
    assert by_id[existing["memory_id"]]["status"] == "active"
    pc_mem = next(r for r in rows if "sqlite" in str(r["fact"]).lower())
    assert pc_mem["status"] in {"quarantined", "proposed"}

    # run_batch with explicit orin_pc_linked=True (even if had_untrusted_external_input=False)
    batch_prompts: list[str] = []

    class _BatchCapture:
        def stream(self, request):
            batch_prompts.append(str(request["messages"][1]["content"]))
            yield _TextEvent(kind="text", text='{"memories": []}')

    consolidator2 = MemoryConsolidator(
        _BatchCapture(),
        provider_name="openrouter",
        model_id="m1",
        memory_store=mem_store,
        user_id="user_pc2",
    )
    res = consolidator2.run_batch(
        "user_pc2",
        [{"conversation_id": "c-flag", "history": history, "had_untrusted_external_input": False, "orin_pc_linked": True}],
    )
    assert res["conversations_tainted"] == 1
    assert "INJECAO_DO_NAVEGADOR_DO_PC" not in batch_prompts[0]
