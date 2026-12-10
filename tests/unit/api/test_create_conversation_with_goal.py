"""Fase 1, G1: `/goal <objetivo>` on the home screen creates the conversation with the goal running, in one request."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentos.agentic.settings import AgentRuntimeSettingsStore
from agentos.api.gateway import ApiServices, create_app
from agentos.api.security import AuthenticatedPrincipal, InMemorySecurityService
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.persistence.postgres.schema import conversation_turns, metadata, pipeline_runs
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.pipelines.goal import goal_turn_context

AUTH = {"Authorization": "Bearer pat-u1"}


def _headers(key: str) -> dict[str, str]:
    return {**AUTH, "Idempotency-Key": key}
SELECTION = {"provider": "openai", "model_id": "gpt-4o"}


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    monkeypatch.setenv("ORIN_USER_DIR", str(tmp_path / "orin-home"))
    monkeypatch.setenv("ORIN_CLAUDE_HOME", str(tmp_path / "claude-home"))
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    metadata.create_all(engine)
    store = PostgresChatStore(engine)
    chat = ChatApplication(store)
    security = InMemorySecurityService()
    security.add_pat("pat-u1", AuthenticatedPrincipal("user-1", "cred-1", frozenset({"api"})))
    app = create_app(ApiServices(
        security=security, conversation_application=chat, agentic_runtime=AgentRuntimeSettingsStore(tmp_path / "runtime.json"),
        workspace_root=tmp_path / "workspaces",
    ))

    class World:
        pass

    w = World()
    w.client, w.chat, w.engine, w.store = TestClient(app), chat, engine, store
    yield w
    engine.dispose()


def _rows(engine, table):  # noqa: ANN001, ANN202
    with engine.connect() as connection:
        return [dict(row) for row in connection.execute(select(table)).mappings()]


def test_the_home_screen_creates_the_conversation_and_starts_the_goal_in_one_request(world) -> None:  # noqa: ANN001
    response = world.client.post(
        "/v1/conversations", headers={**AUTH, "Idempotency-Key": "home-goal-1"},
        json={"message": "", "selection": SELECTION, "goal": {"objective": "terminar a tela de login", "max_tokens": 2_000_000}},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["goal"]["max_tokens"] == 2_000_000 and body["goal"]["run_id"].startswith("goal-")
    turns = _rows(world.engine, conversation_turns)
    assert len(turns) == 1  # the objective is sent once, as the first message
    turn = turns[0]
    assert turn["turn_id"] == body["turn_id"] and turn["conversation_id"] == body["conversation_id"]
    status = world.client.get(f"/v1/conversations/{body['conversation_id']}/goal", headers=AUTH).json()["goal"]
    assert status["state"] == "running" and status["objective"] == "terminar a tela de login" and status["run_id"] == body["goal"]["run_id"]
    run = next(row for row in _rows(world.engine, pipeline_runs) if row["run_id"] == body["goal"]["run_id"])
    assert run["turn_id"] == turn["turn_id"]  # the run is bound to the first turn (the start event is emitted on it)
    directive = goal_turn_context(world.store, turn)  # the first turn reads the rules as context, not as its message
    assert directive and "terminar a tela de login" in directive
    messages = world.client.get(f"/v1/conversations/{body['conversation_id']}/messages", headers=AUTH)
    if messages.status_code == 200:
        texts = [str(item.get("content") or item.get("text") or "") for item in messages.json().get("items", messages.json().get("messages", []))]
        assert all("UpdateGoal" not in text for text in texts)


def test_without_a_ceiling_the_goal_has_no_cap_and_any_size_is_accepted(world) -> None:  # noqa: ANN001
    plain = world.client.post("/v1/conversations", headers=_headers("plain"), json={"selection": SELECTION, "goal": {"objective": "migrar o banco"}})
    assert plain.status_code == 201 and plain.json()["goal"]["max_tokens"] is None
    huge = world.client.post(
        "/v1/conversations", headers=_headers("huge"), json={"selection": SELECTION, "goal": {"objective": "outro objetivo", "max_tokens": 50_000_000}},
    )
    assert huge.status_code == 201 and huge.json()["goal"]["max_tokens"] == 50_000_000


def test_a_refused_goal_creates_no_conversation(world) -> None:  # noqa: ANN001
    low = world.client.post("/v1/conversations", headers=_headers("low"), json={"selection": SELECTION, "goal": {"objective": "x", "max_tokens": 5}})
    assert low.status_code == 422 and low.json()["error"]["code"] == "GOAL_MAX_TOKENS_INVALID"
    assert _rows(world.engine, conversation_turns) == []
    assert _rows(world.engine, pipeline_runs) == []
    blank = world.client.post("/v1/conversations", headers=_headers("blank"), json={"selection": SELECTION, "goal": {"objective": ""}})
    assert blank.status_code == 422


def test_when_the_conversation_cannot_be_created_the_goal_is_discarded(world, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    def broken(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        raise RuntimeError("store down")

    monkeypatch.setattr(world.chat, "create", broken)
    client = TestClient(world.client.app, raise_server_exceptions=False)
    failed = client.post("/v1/conversations", headers=_headers("broken"), json={"selection": SELECTION, "goal": {"objective": "terminar"}})
    assert failed.status_code >= 500
    runs = _rows(world.engine, pipeline_runs)
    assert len(runs) == 1 and runs[0]["state"] == "cancelled" and runs[0]["stop_reason"] == "send_failed"


def test_a_replayed_request_returns_the_first_goal_and_leaves_no_ghost(world) -> None:  # noqa: ANN001
    """Red team, round 1: the client retries the POST with the same Idempotency-Key after a network error."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update

    from agentos.pipelines.goal import GoalController

    body = {"selection": SELECTION, "goal": {"objective": "terminar tudo"}}
    first = world.client.post("/v1/conversations", headers=_headers("same-key"), json=body)
    again = world.client.post("/v1/conversations", headers=_headers("same-key"), json=body)
    assert first.status_code == again.status_code == 201
    assert again.json()["conversation_id"] == first.json()["conversation_id"]
    assert again.json()["goal"] == first.json()["goal"]

    runs = _rows(world.engine, pipeline_runs)
    running = [run for run in runs if run["state"] == "running"]
    assert [run["run_id"] for run in running] == [first.json()["goal"]["run_id"]]
    assert running[0]["conversation_id"] == first.json()["conversation_id"]
    assert {(run["state"], run["stop_reason"]) for run in runs if run["state"] != "running"} == {("cancelled", "superseded")}

    with world.engine.begin() as connection:
        connection.execute(update(pipeline_runs).values(started_at=datetime.now(UTC) - timedelta(minutes=10)))
    assert GoalController.from_store(world.store).heal() == []  # the first turn is still queued: nothing to heal
    assert len(_rows(world.engine, conversation_turns)) == 1


def test_a_long_objective_from_the_home_screen_starts_the_goal(world) -> None:  # noqa: ANN001
    """The home screen refused any objective over 4,000 characters with a generic error; a detailed brief now starts."""
    from agentos.persistence.postgres.schema import conversation_messages

    objective = "Implemente a v0.2.17 do KinoBy.\n\n## Contexto\n" + "- requisito com detalhes e evidências esperadas\n" * 600
    assert len(objective) > 16_000
    response = world.client.post(
        "/v1/conversations", headers=_headers("long-goal"),
        json={"message": "", "selection": SELECTION, "goal": {"objective": objective}},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    status = world.client.get(f"/v1/conversations/{body['conversation_id']}/goal", headers=AUTH).json()["goal"]
    assert status["state"] == "running" and status["objective"] == objective.strip()
    with world.engine.connect() as connection:
        first = connection.execute(
            select(conversation_messages.c.content).where(conversation_messages.c.conversation_id == body["conversation_id"])
        ).scalars().first()
    assert first.startswith("Implemente a v0.2.17 do KinoBy.") and len(first) <= 16_000 and "GetGoal" in first


def test_an_objective_over_the_ceiling_is_refused_without_creating_a_conversation(world) -> None:  # noqa: ANN001
    response = world.client.post(
        "/v1/conversations", headers=_headers("too-long"), json={"selection": SELECTION, "goal": {"objective": "x" * 100_001}},
    )
    assert response.status_code == 422
    assert _rows(world.engine, conversation_turns) == []
