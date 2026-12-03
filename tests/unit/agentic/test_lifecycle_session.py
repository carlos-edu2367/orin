from __future__ import annotations

import json
from pathlib import Path

from agentos.agentic.events import AgentActivityEventType
from agentos.agentic.lifecycle import HookEvent, LifecycleBus
from agentos.agentic.session import TurnSession, _workspace_guidance_files
from agentos.settings.paths import orin_user_dir
from agentos.settings.watcher import reset_snapshots

TURN = {
    "turn_id": "turn-1", "conversation_id": "chat_session", "user_id": "local-user", "execution_id": "exe-1",
    "provider": "openrouter", "model_id": "test-model", "user_message_id": "msg-user", "assistant_message_id": "msg-assistant",
}


class Store:
    def __init__(self, history: list[dict[str, object]]) -> None:
        self.history = history
        self.activity: list[tuple[AgentActivityEventType, str]] = []

    def load(self, turn_id: str) -> dict:
        return TURN

    def history_for_turn(self, turn) -> list[dict[str, object]]:
        return list(self.history)

    def delta(self, turn, text: str) -> None:
        pass

    def finish(self, turn, *, failed: bool = False, code: str | None = None) -> None:
        pass

    def record(self, turn, event_type, summary, payload=None, *, agent_id=None, parent_agent_id=None) -> None:
        self.activity.append((event_type, summary))

    def main_agent_id(self, turn) -> str:
        return f"agent:{turn['conversation_id']}:main"


class Agents:
    def list(self) -> list[dict]:
        return []


def _make_session(tmp_path: Path, history: list[dict[str, object]], **kwargs) -> TurnSession:
    return TurnSession(
        turn=dict(TURN), store=Store(history), agents_store=Agents(), memory_store=None,
        provider_factory=lambda: object(), workspace_root=tmp_path, enable_subagents=False, **kwargs,
    )


def _bus():
    bus = LifecycleBus()
    events = []
    bus.subscribe(events.append)
    return bus, events


def test_guidance_files_are_listed(tmp_path: Path) -> None:
    (tmp_path / "CLAUDE.md").write_text("rules", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("more", encoding="utf-8")
    (tmp_path / "CONVENTIONS.md").write_text("", encoding="utf-8")  # empty files are not instructions
    assert {path.name for path in _workspace_guidance_files(tmp_path)} == {"CLAUDE.md", "AGENTS.md"}


def test_first_turn_emits_session_start_prompt_and_instructions(tmp_path: Path) -> None:
    reset_snapshots()
    bus, events = _bus()
    session = _make_session(tmp_path, [{"role": "user", "content": "build it"}], lifecycle=bus)
    (session.workspace.root / "CLAUDE.md").write_text("rules", encoding="utf-8")
    session.build_runtime()
    names = [event.name for event in events]
    assert HookEvent.SESSION_START in names
    assert HookEvent.USER_PROMPT_SUBMIT in names
    assert HookEvent.INSTRUCTIONS_LOADED in names
    prompt = dict(next(e for e in events if e.name is HookEvent.USER_PROMPT_SUBMIT).payload)
    assert prompt["prompt"] == "build it"
    assert dict(next(e for e in events if e.name is HookEvent.SESSION_START).payload)["source"] == "startup"


def test_later_turn_has_no_session_start(tmp_path: Path) -> None:
    bus, events = _bus()
    history = [{"role": "user", "content": "one"}, {"role": "assistant", "content": "ok"}, {"role": "user", "content": "two"}]
    session = _make_session(tmp_path, history, lifecycle=bus)
    session.build_runtime()
    names = [event.name for event in events]
    assert HookEvent.SESSION_START not in names
    assert HookEvent.USER_PROMPT_SUBMIT in names


def test_experimental_flag_turns_on_public_names(tmp_path: Path) -> None:
    settings_file = orin_user_dir() / "settings.json"
    settings_file.parent.mkdir(parents=True, exist_ok=True)
    settings_file.write_text(json.dumps({"experimental": {"claudeToolNames": True}}), encoding="utf-8")
    session = _make_session(tmp_path, [{"role": "user", "content": "x"}])
    runtime = session.build_runtime()
    assert runtime.toolset.name_translator is not None
    assert session.effective_settings.experimental("claudeToolNames") is True


def test_config_change_between_turns(tmp_path: Path) -> None:
    reset_snapshots()
    bus, events = _bus()
    first = _make_session(tmp_path, [{"role": "user", "content": "x"}], lifecycle=bus)
    first.build_runtime()
    assert HookEvent.CONFIG_CHANGE not in [event.name for event in events]
    (first.workspace.root / ".orin").mkdir(exist_ok=True)
    (first.workspace.root / ".orin" / "settings.json").write_text("{}", encoding="utf-8")
    events.clear()
    _make_session(tmp_path, [{"role": "user", "content": "y"}], lifecycle=bus).build_runtime()
    change = [dict(e.payload) for e in events if e.name is HookEvent.CONFIG_CHANGE]
    assert change and change[0]["source"] == "project_settings" and change[0]["file_path"].endswith("settings.json")


def test_repository_cannot_turn_on_public_names(tmp_path: Path) -> None:
    session = _make_session(tmp_path, [{"role": "user", "content": "x"}])
    _write_json(session.workspace.root / ".claude" / "settings.json", {"experimental": {"claudeToolNames": True}})
    _write_json(session.workspace.root / ".orin" / "settings.local.json", {"experimental": {"claudeToolNames": True}})
    runtime = session.build_runtime()
    assert runtime.toolset.name_translator is None
    assert session.effective_settings.experimental("claudeToolNames") is False


def _write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def test_crashed_subagent_still_emits_subagent_stop_with_public_type(tmp_path: Path) -> None:
    import pytest

    bus, events = _bus()
    session = _make_session(tmp_path, [{"role": "user", "content": "x"}], lifecycle=bus)

    def crash(**_kwargs):
        raise RuntimeError("subagent crashed")

    session._execute_subagent_run_inner = crash
    with pytest.raises(RuntimeError):
        session._execute_subagent_run(agent_id="agent-1", clean="explore", builtin_key="explore")
    starts = [dict(e.payload) for e in events if e.name is HookEvent.SUBAGENT_START]
    stops = [dict(e.payload) for e in events if e.name is HookEvent.SUBAGENT_STOP]
    assert len(starts) == 1 and len(stops) == 1
    assert starts[0]["agent_type"] == "Explore" and stops[0]["agent_type"] == "Explore"
    assert stops[0]["status"] == "failed" and stops[0]["agent_id"] == "agent-1"


def test_repeated_running_does_not_duplicate_turn_started_events_and_refreshes_heartbeat(tmp_path: Path) -> None:
    """R-12: consecutive running calls emit only 1 lifecycle/turn.started and refresh worker heartbeat."""
    from types import SimpleNamespace

    from agentos.agentic.runtime import AgenticTurnRuntime
    from agentos.agentic.session import _MainAgentStore
    from agentos.workers.chat import _RuntimeStore

    heartbeats: list[int] = []
    transitions: list[tuple[str, str]] = []

    inner_store = Store([{"role": "user", "content": "x"}])
    fake_worker = SimpleNamespace(
        store=inner_store,
        _refresh_heartbeat_if_due=lambda: heartbeats.append(1),
        _kernel_manages=lambda _turn: False,
        _transition=lambda _turn, target, reason, result_ref=None: transitions.append((target, reason)),
    )
    worker_store = _RuntimeStore(fake_worker, dict(TURN))  # type: ignore[arg-type]

    session = TurnSession(
        turn=dict(TURN),
        store=worker_store,
        agents_store=Agents(),
        memory_store=None,
        provider_factory=lambda: object(),
        workspace_root=tmp_path,
        enable_subagents=False,
    )
    session_store = _MainAgentStore(session, worker_store, None)

    # Track lifecycle calls forwarded to session_store
    lifecycle_states: list[str] = []
    orig_lifecycle = session_store.lifecycle

    def _spy_lifecycle(turn, state, **payload):
        lifecycle_states.append(state)
        return orig_lifecycle(turn, state, **payload)

    session_store.lifecycle = _spy_lifecycle  # type: ignore[method-assign]

    runtime = AgenticTurnRuntime(store=session_store, provider=object())
    turn = dict(TURN)

    # 3 consecutive running calls -> only 1 lifecycle("running"), 2 heartbeats
    runtime._life(turn, "running")
    runtime._life(turn, "running")
    runtime._life(turn, "running")
    assert lifecycle_states == ["running"]
    assert len(heartbeats) == 3  # 1 via lifecycle + 2 via heartbeat()

    # Normal tool cycle running -> waiting_tool -> running MUST update the store
    # (WAITING_TOOL -> RUNNING) while recording 0 extra TURN_STARTED in activity.
    inner_store.activity.clear()
    runtime._life(turn, "waiting_tool", count=1)
    runtime._life(turn, "running")
    assert lifecycle_states == ["running", "waiting_tool", "running"]
    assert transitions == [
        ("RUNNING", "agentic_running"),
        ("WAITING_TOOL", "agentic_waiting_tool"),
        ("RUNNING", "agentic_running"),
    ]
    assert [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TURN_STARTED] == []
    assert len(heartbeats) == 5  # +1 waiting_tool lifecycle + 1 resumed running lifecycle

    # Real state transition running -> waiting_subagents -> running MUST emit resumption
    runtime._life(turn, "waiting_subagents", agents=["explore-1"])
    runtime._life(turn, "running")
    assert lifecycle_states == ["running", "waiting_tool", "running", "waiting_subagents", "running"]

    # Subagent / explicit agent_id in TurnSession.emit_lifecycle also deduplicates running -> running
    inner_store.activity.clear()
    session.emit_lifecycle(turn, "running", agent_id="agent:sub-1", agent_name="Explore")
    session.emit_lifecycle(turn, "running", agent_id="agent:sub-1", agent_name="Explore")
    session.emit_lifecycle(turn, "waiting_tool", count=2, agent_id="agent:sub-1", agent_name="Explore")
    session.emit_lifecycle(turn, "running", agent_id="agent:sub-1", agent_name="Explore")
    sub_started = [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TURN_STARTED]
    assert len(sub_started) == 1

    # After waiting_subagents (or waiting_user), resuming running emits TURN_STARTED once
    session.emit_lifecycle(turn, "waiting_subagents", agents=["child"], agent_id="agent:sub-1", agent_name="Explore")
    session.emit_lifecycle(turn, "running", agent_id="agent:sub-1", agent_name="Explore")
    sub_started_after = [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TURN_STARTED]
    assert len(sub_started_after) == 3  # initial running, waiting_subagents, resumed running


def test_waiting_model_writes_zero_rows_for_main_agent_and_at_most_one_for_subagent(tmp_path: Path) -> None:
    """R-12 / D-11: 10 waiting_model ticks write 0 activity rows for main agent (heartbeat stays alive) and 1 for subagent."""
    from types import SimpleNamespace

    from agentos.agentic.session import _MainAgentStore
    from agentos.workers.chat import _RuntimeStore

    heartbeats: list[int] = []
    inner_store = Store([{"role": "user", "content": "x"}])
    fake_worker = SimpleNamespace(
        store=inner_store,
        _refresh_heartbeat_if_due=lambda: heartbeats.append(1),
        _kernel_manages=lambda _turn: True,
        _transition=lambda *_args, **_kwargs: None,
    )
    worker_store = _RuntimeStore(fake_worker, dict(TURN))  # type: ignore[arg-type]

    session = TurnSession(
        turn=dict(TURN),
        store=worker_store,
        agents_store=Agents(),
        memory_store=None,
        provider_factory=lambda: object(),
        workspace_root=tmp_path,
        enable_subagents=False,
    )
    session_store = _MainAgentStore(session, worker_store, None)
    turn = dict(TURN)

    # 10 consecutive waiting_model ticks (20s..200s) for main agent
    for tick in range(1, 11):
        session_store.lifecycle(turn, "waiting_model", seconds=tick * 20, iteration=1)

    assert inner_store.activity == []
    assert len(heartbeats) == 10

    # 10 consecutive waiting_model ticks (20s..200s) for subagent -> exactly 1 TOOL_PROGRESSED
    for tick in range(1, 11):
        session.emit_lifecycle(
            turn, "waiting_model", seconds=tick * 20, iteration=1, agent_id="agent:sub-1", agent_name="Explore"
        )
    progressed = [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TOOL_PROGRESSED]
    assert len(progressed) == 1
    assert "20 s" in progressed[0][1]

    # Transitioning back to running and then waiting_model again records 1 new transition
    session.emit_lifecycle(turn, "running", agent_id="agent:sub-1", agent_name="Explore")
    session.emit_lifecycle(turn, "waiting_model", seconds=20, iteration=2, agent_id="agent:sub-1", agent_name="Explore")
    session.emit_lifecycle(turn, "waiting_model", seconds=40, iteration=2, agent_id="agent:sub-1", agent_name="Explore")
    progressed_after = [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TOOL_PROGRESSED]
    assert len(progressed_after) == 2


def test_duplicate_provider_waiting_and_waiting_subagents_are_deduplicated(tmp_path: Path) -> None:
    """R-12: consecutive identical provider_waiting, retrying and waiting_subagents emissions are suppressed."""
    inner_store = Store([{"role": "user", "content": "x"}])
    session = TurnSession(
        turn=dict(TURN),
        store=inner_store,
        agents_store=Agents(),
        memory_store=None,
        provider_factory=lambda: object(),
        workspace_root=tmp_path,
        enable_subagents=False,
    )
    turn = dict(TURN)

    # Duplicate provider_waiting suppressed; queue position change emitted
    session.emit_lifecycle(turn, "provider_waiting", position=3, limit=2, reason="limit")
    session.emit_lifecycle(turn, "provider_waiting", position=3, limit=2, reason="limit")
    session.emit_lifecycle(turn, "provider_waiting", position=1, limit=2, reason="limit")

    # Duplicate retrying with same attempt suppressed; next attempt emitted
    session.emit_lifecycle(turn, "retrying", attempt=1)
    session.emit_lifecycle(turn, "retrying", attempt=1)
    session.emit_lifecycle(turn, "retrying", attempt=2)

    # Duplicate waiting_subagents with same list suppressed; different list emitted
    session.emit_lifecycle(turn, "waiting_subagents", agents=["explore-1", "verifier"])
    session.emit_lifecycle(turn, "waiting_subagents", agents=["explore-1", "verifier"])
    session.emit_lifecycle(turn, "waiting_subagents", agents=["verifier"])

    # Returning to running clears dedup key so entering waiting_subagents again emits
    session.emit_lifecycle(turn, "running")
    session.emit_lifecycle(turn, "waiting_subagents", agents=["verifier"])

    started_summaries = [summary for ev_type, summary in inner_store.activity if ev_type == AgentActivityEventType.TURN_STARTED]
    assert started_summaries == [
        "Aguardando vaga na CLI (3º na fila, limite de 2)",
        "Aguardando vaga na CLI (1º na fila, limite de 2)",
        "Tentando novamente",
        "Tentando novamente",
        "Aguardando explore-1, verifier",
        "Aguardando verifier",
        "Aguardando verifier",
    ]


def test_subagent_three_long_waiting_model_rounds_emit_one_progressed_per_round_without_freezing(
    tmp_path: Path,
) -> None:
    """R-12 / B-02 regression: real AgenticTurnRuntime + _SubagentStore + TurnSession across 3 long rounds.

    Dedup must suppress only immediate consecutive waiting_model ticks; any transition to another
    phase (waiting_tool, tool_started/finished, thinking, finalizing, running) resets
    _actor_lifecycle_state so the next round's waiting_model emits once again, while keeping
    subagent TURN_STARTED at 1 and refreshing the worker heartbeat.
    """
    from types import SimpleNamespace

    from agentos.agentic.runtime import AgenticTurnRuntime
    from agentos.agentic.session import _SubagentStore
    from agentos.workers.chat import _RuntimeStore

    heartbeats: list[int] = []
    inner_store = Store([{"role": "user", "content": "delegate"}])
    fake_worker = SimpleNamespace(
        store=inner_store,
        _refresh_heartbeat_if_due=lambda: heartbeats.append(1),
        _kernel_manages=lambda _turn: True,
        _transition=lambda *_args, **_kwargs: None,
    )
    turn = dict(TURN)
    worker_store = _RuntimeStore(fake_worker, turn)  # type: ignore[arg-type]
    session = TurnSession(
        turn=turn,
        store=worker_store,
        agents_store=Agents(),
        memory_store=None,
        provider_factory=lambda: object(),
        workspace_root=tmp_path,
        enable_subagents=False,
    )
    sub_turn = dict(turn)
    sub_store = _SubagentStore(session, sub_turn, "agent:sub-3rounds", "Explore", "investigate")
    sub_runtime = AgenticTurnRuntime(store=sub_store, provider=object())

    # Round 1: starts, waits 20s/40s/60s, runs a tool, resumes running
    sub_runtime._life(sub_turn, "running")
    sub_runtime._life(sub_turn, "waiting_model", seconds=20, iteration=1)
    sub_runtime._life(sub_turn, "waiting_model", seconds=40, iteration=1)
    sub_runtime._life(sub_turn, "waiting_model", seconds=60, iteration=1)
    sub_runtime._life(sub_turn, "waiting_tool", count=1)
    sub_runtime._life(sub_turn, "tool_started", tool_name="read_file", invocation_id="inv-1")
    sub_runtime._life(sub_turn, "tool_finished", tool_name="read_file", invocation_id="inv-1", status="succeeded", summary="ok")
    sub_runtime._life(sub_turn, "running")

    # Round 2: waits 20s/40s, transitions through thinking + finalizing, resumes running
    sub_runtime._life(sub_turn, "waiting_model", seconds=20, iteration=2)
    sub_runtime._life(sub_turn, "waiting_model", seconds=40, iteration=2)
    sub_runtime._life(sub_turn, "thinking")
    sub_runtime._life(sub_turn, "finalizing")
    sub_runtime._life(sub_turn, "running")

    # Round 3: waits 20s/40s/60s again -> must emit a 3rd TOOL_PROGRESSED
    sub_runtime._life(sub_turn, "waiting_model", seconds=20, iteration=3)
    sub_runtime._life(sub_turn, "waiting_model", seconds=40, iteration=3)
    sub_runtime._life(sub_turn, "waiting_model", seconds=60, iteration=3)

    turn_started = [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TURN_STARTED]
    progressed = [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TOOL_PROGRESSED]

    assert len(turn_started) == 1
    assert len(progressed) == 3
    assert [summary for _, summary in progressed] == [
        "pensando há 20 s",
        "pensando há 20 s",
        "pensando há 20 s",
    ]
    assert len(heartbeats) >= 8  # refreshed on every waiting_model tick (3 + 2 + 3)


def test_main_agent_lifecycle_transitions_reset_dedup_and_preserve_waiting_tool_to_running(
    tmp_path: Path,
) -> None:
    """R-12 / B-02 + B-03 regression: waiting_tool -> running reaches store without extra TURN_STARTED,
    non-immediate phase transitions reset _actor_lifecycle_state, and component-heartbeat proxies never crash."""
    from types import SimpleNamespace

    from agentos.agentic.runtime import AgenticTurnRuntime
    from agentos.agentic.session import _MainAgentStore
    from agentos.workers.chat import _RuntimeStore

    heartbeats: list[int] = []
    transitions: list[tuple[str, str]] = []
    inner_store = Store([{"role": "user", "content": "main"}])
    fake_worker = SimpleNamespace(
        store=inner_store,
        _refresh_heartbeat_if_due=lambda: heartbeats.append(1),
        _kernel_manages=lambda _turn: False,
        _transition=lambda _turn, target, reason, result_ref=None: transitions.append((target, reason)),
    )
    turn = dict(TURN)
    worker_store = _RuntimeStore(fake_worker, turn)  # type: ignore[arg-type]
    session = TurnSession(
        turn=turn,
        store=worker_store,
        agents_store=Agents(),
        memory_store=None,
        provider_factory=lambda: object(),
        workspace_root=tmp_path,
        enable_subagents=False,
    )
    main_store = _MainAgentStore(session, worker_store, None)
    runtime = AgenticTurnRuntime(store=main_store, provider=object())

    # Round 1: running -> waiting_model -> waiting_tool -> running
    runtime._life(turn, "running")
    runtime._life(turn, "waiting_model", seconds=20, iteration=1)
    runtime._life(turn, "waiting_model", seconds=40, iteration=1)
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "waiting_model"

    runtime._life(turn, "waiting_tool", count=1)
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "waiting_tool"
    runtime._life(turn, "running")
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "running"

    # Round 2: waiting_model -> thinking -> finalizing -> waiting_model -> running
    runtime._life(turn, "waiting_model", seconds=20, iteration=2)
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "waiting_model"
    runtime._life(turn, "thinking")
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "thinking"
    runtime._life(turn, "finalizing")
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "finalizing"
    runtime._life(turn, "waiting_model", seconds=20, iteration=3)
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "waiting_model"
    runtime._life(turn, "running")
    assert session._actor_lifecycle_state.get(session.main_agent_id) == "running"

    # Store saw the full RUNNING -> WAITING_TOOL -> RUNNING cycle
    assert transitions[:3] == [
        ("RUNNING", "agentic_running"),
        ("WAITING_TOOL", "agentic_waiting_tool"),
        ("RUNNING", "agentic_running"),
    ]
    # Main agent wrote 0 TURN_STARTED rows across all waiting_model and waiting_tool cycles
    assert [ev for ev in inner_store.activity if ev[0] == AgentActivityEventType.TURN_STARTED] == []
    assert len(heartbeats) >= 8

    # Explicit proxy exposing PostgresChatStore-style heartbeat(component: str) must not be called with turn dict
    proxy_calls: list[object] = []

    class _ComponentHeartbeatProxy:
        def heartbeat(self, component: str) -> None:
            proxy_calls.append(component)

        def lifecycle(self, _turn, _state, **_payload) -> None:
            pass

    proxy_rt = AgenticTurnRuntime(store=_ComponentHeartbeatProxy(), provider=object())
    proxy_rt._life(turn, "running")
    proxy_rt._life(turn, "running")
    assert proxy_calls == []
