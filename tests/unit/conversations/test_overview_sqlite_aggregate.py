"""O overview agrega ferramentas/mensagens/erros dentro do SQLite: mesmo resultado que o laço Python antigo.

Cobre a normalização de nome vazio/nulo para ``tool`` (com o ``kind`` e o ``agent_id`` da primeira ocorrência),
a contagem de falhas, a ordem das mensagens, o teto de 200, a veracidade de ``error_code`` e o isolamento entre
usuários (linhas de outro dono na mesma conversa nunca entram).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy import insert, select

from agentos.agentic.events import AgentActivityEventType as T
from agentos.api.contracts import ApplicationNotFoundError
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.schema import conversation_activity_events, metadata


@pytest.fixture()
def engine():
    eng = sa.create_engine("sqlite+pysqlite:///:memory:")
    metadata.create_all(eng)
    return eng


def _reference(rows, user_id: str, main_id: str):
    """Cópia fiel do laço Python que o overview usava antes da agregação em SQL."""
    tools: dict[str, dict[str, object]] = {}
    messages: list[dict[str, object]] = []
    errors: list[dict[str, object]] = []
    for row in sorted((r for r in rows if r["user_id"] == user_id), key=lambda r: int(r["id"])):
        payload = dict(row["payload"] or {})
        if row["event_type"] == T.TOOL_FINISHED.value:
            name = str(payload.get("tool_name") or "tool")
            entry = tools.setdefault(name, {"tool_name": name, "kind": payload.get("tool_kind") or "tool", "count": 0, "failures": 0, "agent_id": row["agent_id"]})
            entry["count"] = int(entry["count"]) + 1
            if payload.get("status") != "succeeded":
                entry["failures"] = int(entry["failures"]) + 1
        elif row["event_type"] in (T.AGENT_MESSAGE_SENT.value, T.AGENT_MESSAGE_RECEIVED.value):
            sent = row["event_type"] == T.AGENT_MESSAGE_SENT.value
            messages.append({
                "event_id": row["event_id"],
                "from_agent_id": main_id if sent else str(payload.get("from_agent_id") or row["agent_id"]),
                "to_agent_id": str(payload.get("to_agent_id") or row["agent_id"]) if sent else main_id,
                "preview": str(payload.get("content") or "")[:400],
                "occurred_at": row["created_at"].isoformat(),
            })
        elif row["event_type"] == T.TURN_FAILED.value and payload.get("error_code"):
            errors.append({"event_id": row["event_id"], "code": str(payload["error_code"]), "summary": row["summary"], "occurred_at": row["created_at"].isoformat()})
    return list(tools.values()), messages[-200:], errors[-200:]


def test_overview_sqlite_aggregation_matches_python_reference_and_isolates_owner(engine):
    store = PostgresChatStore(engine)
    created = store.create(user_id="u1", message="overview", provider="openrouter", model_id="m", idempotency_key="ov-agg-1")
    cid, tid = created.conversation_id, created.turn_id
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)
    events: list[dict[str, object]] = []

    def add(user_id: str, event_type: str, payload: dict[str, object], agent_id: str = "agent-a", summary: str = "s") -> None:
        n = len(events)
        events.append({
            "event_id": f"ev-{n}", "conversation_id": cid, "user_id": user_id, "workspace_id": None,
            "turn_id": tid, "execution_id": f"exec-{tid}", "agent_id": agent_id, "parent_agent_id": None,
            "event_type": event_type, "sequence": 1000 + n, "summary": f"{summary}-{n}", "payload": payload,
            "visibility": "public", "created_at": base + timedelta(seconds=n),
        })

    add("u1", T.TOOL_FINISHED.value, {"tool_name": "", "tool_kind": "shell", "status": "failed"}, agent_id="first-blank")
    add("u1", T.TOOL_FINISHED.value, {"tool_kind": "x", "status": "succeeded"}, agent_id="second-blank")
    add("u1", T.TOOL_FINISHED.value, {"tool_name": "tool", "tool_kind": "y", "status": "succeeded"})
    for i in range(7):
        add("u1", T.TOOL_FINISHED.value, {"tool_name": "Read", "tool_kind": "file", "status": "succeeded" if i % 3 else "failed"}, agent_id=f"r{i}")
    add("u1", T.TOOL_FINISHED.value, {"tool_name": "Bash", "status": None})
    add("u2", T.TOOL_FINISHED.value, {"tool_name": "Secret", "status": "succeeded"})
    for i in range(230):
        sent = i % 2 == 0
        add("u1", T.AGENT_MESSAGE_SENT.value if sent else T.AGENT_MESSAGE_RECEIVED.value,
            {"to_agent_id": f"to-{i}" if i % 4 else None, "from_agent_id": f"from-{i}" if i % 5 else None, "content": ("x" * 500) if i == 229 else f"m{i}"})
        if i % 50 == 0:
            add("u2", T.AGENT_MESSAGE_SENT.value, {"content": "leak"})
    for code in ("E1", "", None, 0, False, [], {}, "0", "E2"):
        add("u1", T.TURN_FAILED.value, {"error_code": code} if code is not None else {})
    add("u2", T.TURN_FAILED.value, {"error_code": "LEAK"})
    with engine.begin() as c:
        c.execute(insert(conversation_activity_events), events)
        stored = c.execute(select(conversation_activity_events).where(conversation_activity_events.c.conversation_id == cid)).mappings().all()

    ov = store.overview(cid, "u1")
    tools, messages, errors = _reference(stored, "u1", f"agent:{cid}:main")
    assert ov["tools"] == tools
    assert ov["messages"] == messages
    assert ov["errors"] == errors
    # Sanidade do cenário: merge do nome vazio, teto de 200, nada do outro dono.
    assert ov["tools"][0] == {"tool_name": "tool", "kind": "shell", "count": 3, "failures": 1, "agent_id": "first-blank"}
    assert len(ov["messages"]) == 200
    assert [e["code"] for e in ov["errors"]] == ["E1", "0", "E2"]
    dumped = repr(ov)
    assert "Secret" not in dumped and "leak" not in dumped and "LEAK" not in dumped
    # O outro dono não enxerga a conversa.
    with pytest.raises(ApplicationNotFoundError):
        store.overview(cid, "u2")


def test_overview_tool_tally_is_incremental_and_recomputes_on_deletion(engine):
    store = PostgresChatStore(engine)
    created = store.create(user_id="u1", message="tally", provider="openrouter", model_id="m", idempotency_key="ov-tally-1")
    cid, tid = created.conversation_id, created.turn_id
    base = datetime(2026, 12, 2, tzinfo=timezone.utc)
    counter = {"n": 0}

    def tool(user_id: str, name: str, status: str = "succeeded") -> dict[str, object]:
        counter["n"] += 1
        n = counter["n"]
        return {
            "event_id": f"t-{n}", "conversation_id": cid, "user_id": user_id, "workspace_id": None,
            "turn_id": tid, "execution_id": f"exec-{tid}", "agent_id": f"a{n}", "parent_agent_id": None,
            "event_type": T.TOOL_FINISHED.value, "sequence": 5000 + n, "summary": "s",
            "payload": {"tool_name": name, "tool_kind": f"k{n}", "status": status},
            "visibility": "public", "created_at": base + timedelta(seconds=n),
        }

    def check() -> list[dict[str, object]]:
        with engine.connect() as c:
            stored = c.execute(select(conversation_activity_events).where(conversation_activity_events.c.conversation_id == cid)).mappings().all()
        expected, _m, _e = _reference(stored, "u1", f"agent:{cid}:main")
        got = store.overview(cid, "u1")["tools"]
        assert got == expected
        return got

    with engine.begin() as c:
        c.execute(insert(conversation_activity_events), [tool("u1", "Read"), tool("u1", "Bash", "failed"), tool("u2", "Read")])
    assert [(t["tool_name"], t["count"]) for t in check()] == [("Read", 1), ("Bash", 1)]

    queries: list[str] = []

    def _capture(conn, cursor, statement, parameters, context, executemany):
        queries.append(statement)

    sa.event.listen(engine, "before_cursor_execute", _capture)
    try:
        store.overview(cid, "u1")  # nada mudou: sem reagregar payload
    finally:
        sa.event.remove(engine, "before_cursor_execute", _capture)
    assert not any("GROUP BY" in q for q in queries)

    with engine.begin() as c:
        c.execute(insert(conversation_activity_events), [tool("u1", "Read", "failed"), tool("u1", "Grep"), tool("u2", "Secret")])
    got = check()  # incremental: só as linhas novas
    assert [(t["tool_name"], t["count"], t["failures"]) for t in got] == [("Read", 2, 1), ("Bash", 1, 1), ("Grep", 1, 0)]
    assert all(t["tool_name"] != "Secret" for t in got)

    with engine.begin() as c:
        c.execute(
            conversation_activity_events.delete().where(conversation_activity_events.c.event_id == "t-1")
        )
        c.execute(insert(conversation_activity_events), [tool("u1", "Edit")])
    got = check()  # apagou uma e inseriu outra: contagem igual, recalcula do zero
    assert [(t["tool_name"], t["count"]) for t in got] == [("Bash", 1), ("Read", 1), ("Grep", 1), ("Edit", 1)]


def _finished(cid: str, tid: str, n: int, name: str, user: str = "u1") -> dict[str, object]:
    return {
        "event_id": f"r-{n}", "conversation_id": cid, "user_id": user, "workspace_id": None,
        "turn_id": tid, "execution_id": f"exec-{tid}", "agent_id": f"a{n}", "parent_agent_id": None,
        "event_type": T.TOOL_FINISHED.value, "sequence": 5000 + n, "summary": "s",
        "payload": {"tool_name": name, "tool_kind": "k", "status": "succeeded"},
        "visibility": "public", "created_at": datetime(2026, 12, 2, tzinfo=timezone.utc) + timedelta(seconds=n),
    }


def test_overview_tool_tally_detects_reused_rowids(engine):
    """Sem AUTOINCREMENT, apagar o topo da tabela e inserir de novo reaproveita o id: count/max/sum iguais."""
    store = PostgresChatStore(engine)
    created = store.create(user_id="u1", message="reuse", provider="openrouter", model_id="m", idempotency_key="ov-reuse-1")
    cid, tid = created.conversation_id, created.turn_id
    with engine.begin() as c:
        c.execute(insert(conversation_activity_events), [_finished(cid, tid, 1, "Read"), _finished(cid, tid, 2, "Bash")])
    assert [(t["tool_name"], t["count"]) for t in store.overview(cid, "u1")["tools"]] == [("Read", 1), ("Bash", 1)]
    with engine.begin() as c:
        old_id = c.execute(
            select(conversation_activity_events.c.id).where(conversation_activity_events.c.event_id == "r-2")
        ).scalar_one()
        c.execute(conversation_activity_events.delete().where(conversation_activity_events.c.event_id == "r-2"))
        c.execute(insert(conversation_activity_events), [_finished(cid, tid, 3, "Edit")])
        new_id = c.execute(
            select(conversation_activity_events.c.id).where(conversation_activity_events.c.event_id == "r-3")
        ).scalar_one()
    assert new_id == old_id  # o cenário do ataque: mesmo rowid, mesma contagem, mesma soma
    assert [(t["tool_name"], t["count"]) for t in store.overview(cid, "u1")["tools"]] == [("Read", 1), ("Edit", 1)]


def test_overview_tool_tally_detects_reuse_below_new_rows(engine):
    """Topo reaproveitado e linha nova acima dele: o caminho incremental também recusa o cache."""
    store = PostgresChatStore(engine)
    created = store.create(user_id="u1", message="reuse2", provider="openrouter", model_id="m", idempotency_key="ov-reuse-2")
    cid, tid = created.conversation_id, created.turn_id
    with engine.begin() as c:
        c.execute(insert(conversation_activity_events), [_finished(cid, tid, 1, "Read"), _finished(cid, tid, 2, "Bash")])
    store.overview(cid, "u1")
    with engine.begin() as c:
        c.execute(conversation_activity_events.delete().where(conversation_activity_events.c.event_id == "r-2"))
        c.execute(insert(conversation_activity_events), [_finished(cid, tid, 3, "Edit"), _finished(cid, tid, 4, "Grep")])
    assert [(t["tool_name"], t["count"]) for t in store.overview(cid, "u1")["tools"]] == [
        ("Read", 1), ("Edit", 1), ("Grep", 1),
    ]
