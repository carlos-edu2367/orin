"""A finished subagent tells the model its agent_id and how to resume it, so follow-ups reuse its context."""
from __future__ import annotations

import threading

from agentos.agentic.session import TurnSession
from agentos.code_mode.system_prompt import CodePromptOptions, render_code_system_prompt


def _session() -> TurnSession:
    session = TurnSession.__new__(TurnSession)
    session._subagent_lock = threading.RLock()
    session._subagent_records = {}
    session._subagent_histories = {}
    return session


def _finish(session: TurnSession, agent_id: str, kind: str, description: str, *, resumed: bool = False) -> str:
    session._subagent_records[agent_id] = {"agent_id": agent_id, "name": f"{kind}-{agent_id}"}
    hint = session._subagent_reuse_hint(
        agent_id=agent_id, clean=f"{kind}-{agent_id}", kind=kind, description=description, resumed=resumed
    )
    session._subagent_histories[agent_id] = [{"role": "assistant", "content": "done"}]
    return hint


def test_every_result_names_its_agent_id_and_the_resume_argument() -> None:
    hint = _finish(_session(), "a1", "explore", "Mapear o provider CLI")
    assert 'agent_id="a1"' in hint
    assert 'resume="a1"' in hint
    assert "already has subagents" not in hint  # nothing else to reuse yet


def test_a_fresh_subagent_of_the_same_kind_lists_the_ones_it_could_have_resumed() -> None:
    session = _session()
    _finish(session, "a1", "explore", "Mapear o provider CLI")
    _finish(session, "b1", "plan", "Desenhar a correção")
    hint = _finish(session, "a2", "explore", "Achar o filtro de texto")
    assert 'resume="a2"' in hint
    assert 'resume="a1"' in hint and "Mapear o provider CLI" in hint
    assert 'resume="b1"' not in hint  # a different specialist is not a reuse candidate


def test_a_resumed_subagent_only_gets_its_own_hint() -> None:
    session = _session()
    _finish(session, "a1", "explore", "Mapear")
    _finish(session, "a2", "explore", "Outra área")
    hint = _finish(session, "a1", "explore", "Continuar o mapa", resumed=True)
    assert 'resume="a1"' in hint and "already has subagents" not in hint


def test_code_mode_prompt_tells_the_model_to_resume_subagents() -> None:
    for public in (True, False):
        prompt = render_code_system_prompt(
            CodePromptOptions(tool_names=frozenset({"run_subagent", "check_subagent"}), public_names=public)
        )
        assert "Reuse subagents" in prompt and 'resume="<agent_id>"' in prompt
