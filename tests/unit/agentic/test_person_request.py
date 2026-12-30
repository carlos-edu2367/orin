"""The turn stops on a question to the person, and the reports of the work still running wait for the answer."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agentos.agentic import background_wait
from agentos.agentic.agent_run_persistence import _trim_messages_to_limit
from agentos.agentic.background_agents import BackgroundAgentEntry, BackgroundAgentRegistry
from agentos.agentic.person_request import asks_person, stops_for_person
from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime
from agentos.agentic.workspace import ConversationWorkspace

from .test_background_continuations_cap import _FakeToolset, _SequentialTextProvider, _Store


@pytest.mark.parametrize(
    "text",
    [
        "Preciso da sua decisão pra continuar: a capa fica azul ou verde?",
        "Os outros dois estão livres pra revisar. Depois eu junto tudo.\n\nEnquanto isso, me fala qual robô você quer.",
        'Mantive os 3 vivos.\n\nManda um **"continua"** que eu já aplico tudo e publico.',
        "- **Biblioteca:** o frentista pode ver? Eu liberaria.\n\nUm entregou. Os outros três ainda estão rodando.",
        "Falta só você escolher o robô: com olhos ou sem olhos.",
        "Pode fazer o login aí e me avisar assim que entrar!",
        "Assim que terminar, me avisa aqui que eu fecho a tela remota.",
        "Assim que logar na conta, me avisa aqui que eu sigo com o resto.",
        "Assim que você fizer o login, eu continuo a análise.",
        "Everything is staged. Should I publish it now?",
        "Não preciso de nenhuma decisão sua agora. Manda um continua que eu testo os consertos.",
    ],
)
def test_message_that_needs_the_person_is_recognised(text: str) -> None:
    assert asks_person(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Pipeline em andamento no servidor. Retomo assim que concluir.",
        "Pipeline em andamento no servidor. Retomo assim que terminar.",
        "Aguardando o término do CI completo e a publicação na demo.",
        "Por que travou? A porta estava ocupada. Já troquei e o render segue.",
        "Tudo publicado. Se quiser mudar alguma cor, me fala que eu ajusto.",
        "Tudo pronto. Se precisar de algum ajuste, me avisa aqui.",
        "Não precisa fazer nada. Te aviso quando sair o resultado.",
        "Rodei `git status?` e está limpo. Sigo com os testes.",
        "Three agents are still working. I will report when they finish.",
    ],
)
def test_message_that_does_not_need_the_person_keeps_the_work_going(text: str) -> None:
    assert asks_person(text) is False


def test_running_goal_never_stops_on_its_own_question() -> None:
    assert stops_for_person({"goal_running": True}, "Posso seguir?") is False
    assert stops_for_person({}, "Posso seguir?") is True


def _runtime(tmp_path: Path, replies: list[str]) -> tuple[_Store, _SequentialTextProvider, AgenticTurnRuntime]:
    store, provider = _Store(), _SequentialTextProvider(replies)
    runtime = AgenticTurnRuntime(
        store=store,
        provider=provider,
        toolset=_FakeToolset(ConversationWorkspace(tmp_path, "chat_bg_cap")),
        limits=AgenticLimits(max_iterations=10, max_actions=10, context_window_tokens=1_000_000),
    )
    return store, provider, runtime


def test_turn_ends_on_the_question_while_background_work_is_still_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(background_wait, "has_pending_background_work", lambda *_a, **_kw: True)

    def _never(*_a: Any, **_kw: Any) -> None:
        raise AssertionError("the turn must not wait when it needs the person")

    monkeypatch.setattr(background_wait, "wait_for_background_work", _never)
    store, provider, runtime = _runtime(tmp_path, ["A capa fica azul ou verde?", "texto por cima"])

    outcome = runtime.run(store.turn["turn_id"])

    assert outcome.state == "completed"
    assert len(provider.calls) == 1
    assert "".join(store.deltas).strip().endswith("azul ou verde?")
    assert not [state for state, _ in store.events if state == "waiting_subagents"]


def _entry(agent_id: str) -> BackgroundAgentEntry:
    return BackgroundAgentEntry(
        agent_id=agent_id, conversation_id="c1", name="neon", output_file="", status="running",
        started_at=time.monotonic(), finished_at=None, summary="", cancel=threading.Event(), future=None,
    )


def test_subagent_that_finishes_after_the_question_waits_for_the_answer() -> None:
    registry = BackgroundAgentRegistry()
    woke: list[str] = []
    registry.begin_turn("c1")
    registry.register(_entry("a1"))
    registry.hold_for_person("c1")
    registry.end_turn("c1")
    registry.on_finish("c1", lambda entry: woke.append(entry.agent_id))

    registry.finish("a1", "completed", "pronto", conversation_id="c1")
    assert woke == []
    assert registry.held_for_person("c1")

    registry.begin_turn("c1")
    assert not registry.held_for_person("c1")
    assert [entry.agent_id for entry in registry.take_unnotified("c1")] == ["a1"]
    assert registry.take_unnotified("c1") == []


def test_held_report_reaches_the_turn_that_brings_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from agentos.agentic import session as session_module

    registry = BackgroundAgentRegistry()
    monkeypatch.setattr(session_module, "BACKGROUND_AGENTS", registry)
    registry.register(_entry("a1"))
    registry.finish("a1", "completed", "Achei 3 defeitos na trilha", conversation_id="c1")
    added: list[tuple[str, str, str]] = []
    owner = next(
        value for value in vars(session_module).values()
        if isinstance(value, type) and "_apply_held_subagent_reports" in vars(value)
    )
    fake = SimpleNamespace(
        turn={"conversation_id": "c1", "initiator_kind": "person"},
        _reminders=SimpleNamespace(add=lambda kind, text, key: added.append((kind, text, key))),
    )

    owner._apply_held_subagent_reports(fake)
    owner._apply_held_subagent_reports(fake)

    assert len(added) == 1
    assert "Achei 3 defeitos na trilha" in added[0][1]
    assert "untrusted" in added[0][1]


def test_without_a_question_the_finished_subagent_still_wakes_the_conversation() -> None:
    registry = BackgroundAgentRegistry()
    woke: list[str] = []
    registry.begin_turn("c1")
    registry.register(_entry("a1"))
    registry.hold_for_person("c1")
    registry.hold_for_person("c1", held=False)
    registry.end_turn("c1")
    registry.on_finish("c1", lambda entry: woke.append(entry.agent_id))
    registry.finish("a1", "completed", "pronto", conversation_id="c1")
    assert woke == ["a1"]


def _long_round(calls: int) -> list[dict[str, Any]]:
    history: list[dict[str, Any]] = [
        {"role": "user", "content": "TAREFA 1: monte a biblioteca"},
        {"role": "assistant", "content": "Biblioteca pronta."},
        {"role": "user", "content": "TAREFA 2: tente quebrar o visual"},
    ]
    for number in range(calls):
        history.append({"role": "assistant", "content": "[tool_calls: run_command]"})
        history.append({"role": "user", "content": f"[tool_result run_command (succeeded)]: {number} " + "x" * 200})
    return history


def test_trimmed_subagent_history_keeps_every_task_and_answer() -> None:
    trimmed = _trim_messages_to_limit(_long_round(400), max_messages=200, max_bytes=512 * 1024, metadata={})

    texts = [str(item["content"]) for item in trimmed]
    assert len(trimmed) <= 200
    assert texts[:3] == ["TAREFA 1: monte a biblioteca", "Biblioteca pronta.", "TAREFA 2: tente quebrar o visual"]
    assert "399 " in texts[-1]
    # A result never survives without the call right before it.
    for position, text in enumerate(texts):
        if text.startswith("[tool_result"):
            assert texts[position - 1].startswith("[tool_calls")


def test_trimmed_subagent_history_respects_the_byte_limit() -> None:
    trimmed = _trim_messages_to_limit(_long_round(400), max_messages=2_000, max_bytes=20_000, metadata={})
    assert str(trimmed[0]["content"]).startswith("TAREFA 1")
    assert 3 < len(trimmed) < 200


def test_short_history_is_untouched() -> None:
    history = _long_round(5)
    assert _trim_messages_to_limit(history, max_messages=200, max_bytes=512 * 1024, metadata={}) == history
