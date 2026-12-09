"""D3: ``GetGoal``/``UpdateGoal``: published only with a running goal on the lead's turn, evidence or refusal, blocked on the 3rd turn."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.agentic.agent_tools import AgentToolError, AgentToolset
from agentos.agentic.tools.public_names import internal_name, public_name
from agentos.agentic.workspace import ConversationWorkspace
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.permissions.engine import PermissionEngine
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.pipelines.goal import STEP_TURN, GoalController
from agentos.pipelines.store import PipelineStore

USER = "user-1"
GOOD = [{"requirement": "x.txt exists with hello", "evidence": "read_file x.txt returned 'hello'"}]


@pytest.fixture()
def world(tmp_path: Path):  # noqa: ANN201
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    metadata.create_all(engine)
    from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore

    store = PostgresChatStore(engine, activity_store=PostgresAgenticActivityStore(engine, cursor_secret="test-secret"))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    conversation_id = ChatApplication(store).create(
        user_id=USER, message="oi", provider="anthropic", model_id="claude-sonnet-5-5", idempotency_key="k-goal-tool"
    ).conversation_id

    def toolset(turn_id: str = "turn-goal-1", *, sender: str | None = "lead", initiator: str = "person") -> AgentToolset:
        built = AgentToolset(
            ConversationWorkspace(workspace, "chat_goal_tool"), chat_store=store, project_user_id=USER, turn_id=turn_id,
            conversation_id=conversation_id, initiator_kind=initiator,
        )
        built._team_sender = sender
        return built

    controller = GoalController.from_store(store)
    # The goal's first message goes through the real chat application (it creates a queued turn).
    w = SimpleNamespace(
        engine=engine, store=store, toolset=toolset, conversation_id=conversation_id, controller=controller,
        runs=PipelineStore(engine),
    )
    return w


def start(w) -> str:  # noqa: ANN001
    return w.controller.start(user_id=USER, conversation_id=w.conversation_id, objective="make x.txt say hello").run_id


def record_turn(w, run_id: str, turn_id: str) -> None:  # noqa: ANN001
    """A goal turn that ended well (what ``after_turn`` writes), so the next declaration is the n-th consecutive one."""
    w.controller._write_step(
        run_id, STEP_TURN, f"{run_id}:turn:{turn_id}", state="succeeded", output={"turn_id": turn_id, "tool_calls": 1, "files_changed": 0}
    )


def names(toolset: AgentToolset) -> set[str]:
    return {item.name for item in toolset.definitions()}


def call(toolset: AgentToolset, name: str, **arguments):  # noqa: ANN003, ANN201
    return getattr(toolset, name)(**arguments)


# -------------------------------------------------------------------------------------------- publication
def test_the_tools_are_absent_without_a_goal(world) -> None:  # noqa: ANN001
    assert not {"get_goal", "update_goal"} & names(world.toolset())


def test_the_tools_are_published_while_a_goal_runs_and_only_to_the_lead(world) -> None:  # noqa: ANN001
    start(world)
    assert {"get_goal", "update_goal"} <= names(world.toolset())
    assert not {"get_goal", "update_goal"} & names(world.toolset(sender=None, initiator="subagent"))
    assert not {"get_goal", "update_goal"} & names(world.toolset(sender="researcher"))


def test_the_tools_disappear_when_the_goal_ends(world) -> None:  # noqa: ANN001
    start(world)
    world.controller.clear(world.conversation_id)
    assert not {"get_goal", "update_goal"} & names(world.toolset())


def test_public_names_and_the_schema_the_clis_see(world) -> None:  # noqa: ANN001
    assert (public_name("update_goal"), public_name("get_goal")) == ("UpdateGoal", "GetGoal")
    assert (internal_name("UpdateGoal"), internal_name("GetGoal")) == ("update_goal", "get_goal")
    start(world)
    definition = next(item for item in world.toolset().definitions() if item.name == "update_goal")
    assert definition.public_name == "UpdateGoal"
    schema = definition.parameters
    assert set(schema["required"]) >= {"status", "summary"} and schema["properties"]["status"]["enum"] == ["complete", "blocked"]
    # a goal is only ever started by the person: no value of ``status`` starts, pauses or clears one
    with pytest.raises(AgentToolError):
        call(world.toolset(), "update_goal", status="start", summary="x")


@pytest.mark.parametrize("mode", ["ask_permissions", "accept_edits", "plan_mode", "full_autonomy"])
def test_the_goal_tools_never_ask_for_permission(tmp_path: Path, mode: str) -> None:
    from agentos.settings.loader import load_effective_settings

    root = tmp_path / "proj"
    root.mkdir()
    engine = PermissionEngine(root, load_effective_settings(root, trusted=True), shell="posix", home=tmp_path / "h")
    checklist = [{"requirement": "r", "evidence": "e"}]
    assert engine.decide("update_goal", {"status": "complete", "summary": "s", "checklist": checklist}, mode).behavior == "allow"
    assert engine.decide("get_goal", {}, mode).behavior == "allow"


# ---------------------------------------------------------------------------------------------- complete
def test_complete_without_a_checklist_or_without_evidence_is_refused_and_the_goal_runs_on(world) -> None:  # noqa: ANN001
    run_id = start(world)
    tools = world.toolset()
    empty = call(tools, "update_goal", status="complete", summary="done", checklist=[])
    missing = call(tools, "update_goal", status="complete", summary="done", checklist=[{"requirement": "x.txt", "evidence": "  "}])
    absent = call(tools, "update_goal", status="complete", summary="done")
    assert (empty["payload"]["code"], missing["payload"]["code"], absent["payload"]["code"]) == (
        "checklist_required", "evidence_required", "checklist_required"
    )
    assert "Refused" in empty["content"] and "x.txt" in missing["content"]
    assert world.runs.get_run(run_id).state == "running"
    assert [s for s in world.runs.steps_of(run_id) if s.step_id == "concluir"] == []


def test_complete_with_evidence_ends_the_goal_and_keeps_the_checklist(world) -> None:  # noqa: ANN001
    run_id = start(world)
    live_turn = world.runs.get_run(run_id).turn_id  # the turn that is running: the events hang on it
    result = call(world.toolset(live_turn), "update_goal", status="complete", summary="x.txt written and read back", checklist=GOOD)
    assert result["payload"]["accepted"] is True
    run = world.runs.get_run(run_id)
    assert (run.state, run.stop_reason) == ("succeeded", "done")
    step = next(s for s in world.runs.steps_of(run_id) if s.step_id == "concluir")
    assert step.output["checklist"] == GOOD and step.output["summary"].startswith("x.txt written")
    assert world.controller.status(world.conversation_id).last_update["checklist"] == GOOD
    # the end is announced to the person and the goal tools go away with it
    from agentos.persistence.postgres.schema import conversation_activity_events as events
    from sqlalchemy import select

    with world.engine.connect() as connection:
        types = [row[0] for row in connection.execute(select(events.c.event_type).order_by(events.c.id))]
    assert "goal.finished" in types and "notification.pushed" in types
    again = call(world.toolset(), "update_goal", status="complete", summary="again", checklist=GOOD)
    assert again["payload"]["code"] == "no_goal"


def test_complete_pauses_the_schedules_linked_to_the_goal(world, monkeypatch) -> None:  # noqa: ANN001
    paused: list[str] = []

    class Scheduler:
        def __init__(self, engine) -> None:  # noqa: ANN001
            pass

        def pause_for_completed_goal(self, run_id: str, *, user_id: str) -> None:
            paused.append(run_id)

    monkeypatch.setattr("agentos.scheduler.scheduled_chats.ScheduledChatService", Scheduler)
    run_id = start(world)
    call(world.toolset(), "update_goal", status="complete", summary="ok", checklist=GOOD)
    assert paused == [run_id]


# ----------------------------------------------------------------------------------------------- blocked
def test_blocked_is_only_accepted_on_the_third_consecutive_turn_with_the_same_blocker(world) -> None:  # noqa: ANN001
    run_id = start(world)
    blocker = "Preciso da chave da API do Supabase para o deploy."
    first = call(world.toolset("t1"), "update_goal", status="blocked", summary="sem chave", blocker=blocker)
    assert (first["payload"]["accepted"], first["payload"]["code"]) == (False, "recorded") and "keep" in first["content"].lower()
    record_turn(world, run_id, "t1")
    second = call(world.toolset("t2"), "update_goal", status="blocked", summary="sem chave", blocker=blocker.upper() + "!")
    assert second["payload"]["accepted"] is False and second["payload"]["streak"] == 2
    record_turn(world, run_id, "t2")
    assert world.runs.get_run(run_id).state == "running"
    third = call(world.toolset("t3"), "update_goal", status="blocked", summary="sem chave", blocker=blocker)
    assert (third["payload"]["accepted"], third["payload"]["streak"]) == (True, 3)
    run = world.runs.get_run(run_id)
    assert (run.state, run.stop_reason) == ("failed", "blocked")
    assert [s.step_id for s in world.runs.steps_of(run_id)].count("bloqueio") == 3
    assert world.controller.status(world.conversation_id).resumable is True  # "continuar mesmo assim"


def test_a_different_blocker_or_a_turn_without_it_restarts_the_count(world) -> None:  # noqa: ANN001
    run_id = start(world)
    call(world.toolset("t1"), "update_goal", status="blocked", summary="s", blocker="Falta a senha do banco")
    record_turn(world, run_id, "t1")
    call(world.toolset("t2"), "update_goal", status="blocked", summary="s", blocker="O servidor de teste esta fora do ar")
    record_turn(world, run_id, "t2")
    third = call(world.toolset("t3"), "update_goal", status="blocked", summary="s", blocker="Falta a senha do banco")
    assert third["payload"]["accepted"] is False and third["payload"]["streak"] == 1
    # a turn in between that did not declare it also breaks the run of turns
    record_turn(world, run_id, "t3")
    record_turn(world, run_id, "t4")
    fifth = call(world.toolset("t5"), "update_goal", status="blocked", summary="s", blocker="Falta a senha do banco")
    assert fifth["payload"]["streak"] == 1 and world.runs.get_run(run_id).state == "running"


def test_the_same_blocker_twice_in_one_turn_counts_once(world) -> None:  # noqa: ANN001
    run_id = start(world)
    for _ in range(3):
        result = call(world.toolset("t1"), "update_goal", status="blocked", summary="s", blocker="Falta a senha")
    assert result["payload"]["streak"] == 1 and world.runs.get_run(run_id).state == "running"
    assert [s.step_id for s in world.runs.steps_of(run_id)].count("bloqueio") == 1


def test_blocked_needs_a_blocker(world) -> None:  # noqa: ANN001
    start(world)
    result = call(world.toolset(), "update_goal", status="blocked", summary="s", blocker="  ")
    assert result["payload"]["code"] == "blocker_required"


# ------------------------------------------------------------------------------------------------ GetGoal
def test_get_goal_reports_the_objective_the_state_and_the_last_update(world) -> None:  # noqa: ANN001
    start(world)
    tools = world.toolset("t1")
    call(tools, "update_goal", status="blocked", summary="parei", blocker="Falta a senha")
    result = call(tools, "get_goal")
    goal = result["payload"]["goal"]
    assert goal["objective"] == "make x.txt say hello" and goal["state"] == "running" and goal["max_tokens"] is None
    assert goal["last_update"]["status"] == "blocked"
    assert "no budget set" in result["content"] and "make x.txt say hello" in result["content"]


def test_get_goal_without_a_goal_is_an_error(world) -> None:  # noqa: ANN001
    with pytest.raises(AgentToolError):
        call(world.toolset(), "get_goal")


# ------------------------------------------------------------------- what the model and the CLIs are offered
def _schema_names(runtime, **turn) -> set[str]:  # noqa: ANN001, ANN003
    return {item["function"]["name"] for item in runtime._tool_schemas({"code_mode": "code", **turn})}


def test_the_runtime_offers_the_goal_tools_in_code_mode_and_in_every_working_phase(world, tmp_path: Path) -> None:  # noqa: ANN001
    from agentos.agentic.phases import Phase, PhaseController
    from agentos.agentic.runtime import AgenticTurnRuntime

    start(world)
    tools = world.toolset()
    tools._code_mode_active = True  # the tool-search path (deferred tools) is where a core-only table would hide them
    plain = AgenticTurnRuntime(store=object(), provider=object(), toolset=tools)
    assert {"get_goal", "update_goal"} <= _schema_names(plain)
    controller = PhaseController()
    phased = AgenticTurnRuntime(store=object(), provider=object(), toolset=world.toolset(), phase_controller=controller)
    assert {"get_goal", "update_goal"} <= _schema_names(phased)
    assert Phase.ORIENT is controller.current


def test_without_a_goal_the_runtime_does_not_offer_them(world) -> None:  # noqa: ANN001
    from agentos.agentic.runtime import AgenticTurnRuntime

    tools = world.toolset()
    tools._code_mode_active = True
    runtime = AgenticTurnRuntime(store=object(), provider=object(), toolset=tools)
    assert not {"get_goal", "update_goal"} & _schema_names(runtime)


def test_the_cli_bridge_never_defers_the_goal_tools() -> None:
    from agentos.agentic.tool_deferral import ALWAYS_LOADED_CODE_TOOLS, GOAL_TOOL_NAMES
    from agentos.agentic import native_turn

    assert GOAL_TOOL_NAMES == {"get_goal", "update_goal"}
    assert native_turn._strip_mcp_prefix("mcp__orin__UpdateGoal") == "UpdateGoal"  # the same name reaches Claude, Codex and agy
    assert GOAL_TOOL_NAMES.isdisjoint(ALWAYS_LOADED_CODE_TOOLS)  # kept out of the 19-tool core on purpose
