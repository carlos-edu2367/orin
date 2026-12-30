from __future__ import annotations

import pytest

from agentos.agentic.session import CODE_TURN_DEADLINE
from agentos.workers.chat import TURN_DEADLINE, _turn_deadline


@pytest.mark.parametrize("initiator", ["person", "subagent", None])
def test_a_chat_the_person_is_in_is_not_cut_at_one_hour(initiator: str | None) -> None:
    assert _turn_deadline({"conversation_mode": "chat", "initiator_kind": initiator}) == CODE_TURN_DEADLINE


@pytest.mark.parametrize(
    "turn",
    [
        {"conversation_mode": "chat", "initiator_kind": "schedule"},
        {"conversation_mode": "chat", "initiator_kind": "pulse"},
        {"conversation_mode": "pulse", "initiator_kind": "person"},
        {"conversation_mode": "friend", "initiator_kind": "person"},
    ],
)
def test_what_runs_unwatched_keeps_the_one_hour_cut(turn: dict[str, str]) -> None:
    assert _turn_deadline(turn) == TURN_DEADLINE
