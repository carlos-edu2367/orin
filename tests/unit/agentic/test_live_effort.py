from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agentic.effort import LIVE_MODE_EFFORT, VOICE_CALL_IDEMPOTENCY_PREFIX, is_voice_call_turn
from agentos.agentic.session import TurnSession
from agentos.live_voice import session as live_session
from agentos.live_voice.orchestrator import LIVE_QUEUED_INPUT_KEY_PREFIX


def _fake_session(turn: dict[str, Any]) -> SimpleNamespace:
    recorded: list[Any] = []
    return SimpleNamespace(
        turn=turn,
        model_capabilities=None,
        effective_settings=None,
        main_agent_id=None,
        _record=lambda *args, **kwargs: recorded.append((args, kwargs)),
    )


def _effort_for(turn: dict[str, Any]) -> str | None:
    return TurnSession._effort(_fake_session(turn), "oi")  # type: ignore[arg-type]


def test_live_mode_effort_constant_is_low() -> None:
    assert LIVE_MODE_EFFORT == "low"


def test_voice_call_turn_resolves_its_explicit_low_effort() -> None:
    # A voice call sends effort="low" with live_mode=True: the agent must apply it (it used to drop it).
    turn = {"live_mode": True, "effort": LIVE_MODE_EFFORT, "provider": "openai", "model_id": "gpt-5",
            "idempotency_key": f"{VOICE_CALL_IDEMPOTENCY_PREFIX}sess-1-3-abcd"}
    assert is_voice_call_turn(turn) is True
    assert _effort_for(turn) == "low"


def test_promoted_voice_follow_up_is_still_a_voice_call_turn() -> None:
    turn = {"live_mode": True, "effort": LIVE_MODE_EFFORT, "provider": "openai", "model_id": "gpt-5",
            "idempotency_key": f"{LIVE_QUEUED_INPUT_KEY_PREFIX}queue:q-1"}
    assert is_voice_call_turn(turn) is True
    assert _effort_for(turn) == "low"


def test_typed_pulse_turn_ignores_an_explicit_effort_as_before() -> None:
    # Typed Pulse/friend turns are live_mode but not voice calls: an explicit effort stays ignored (unchanged).
    turn = {"live_mode": True, "effort": "high", "provider": "openai", "model_id": "gpt-5", "idempotency_key": "web-1"}
    assert is_voice_call_turn(turn) is False
    assert _effort_for(turn) is None


def test_typed_pulse_turn_without_explicit_effort_keeps_provider_default() -> None:
    # Typed Pulse/friend turns are live_mode too, but carry no explicit effort: unchanged behaviour.
    turn = {"live_mode": True, "provider": "openai", "model_id": "gpt-5"}
    assert _effort_for(turn) is None


@pytest.mark.parametrize("effort", ["", "   "])
def test_voice_call_without_effort_resolves_like_any_turn(effort: str) -> None:
    turn = {"live_mode": True, "effort": effort, "provider": "openai", "model_id": "gpt-5",
            "idempotency_key": f"{VOICE_CALL_IDEMPOTENCY_PREFIX}sess"}
    assert _effort_for(turn) is None


def test_live_voice_routes_every_turn_to_full_agent() -> None:
    # The tool-less Fast-Path is off: live turns use the normal Pulse agent (memories, tools, sessions).
    assert live_session.LIVE_VOICE_FAST_PATH_ENABLED is False
