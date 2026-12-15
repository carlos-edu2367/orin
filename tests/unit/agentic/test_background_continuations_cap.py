"""Tests for MAX_BACKGROUND_CONTINUATIONS in long multi-agent / auto-backgrounded turns."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from agentos.agentic import background_wait
from agentos.agentic.provider_stream import normalize_sse
from agentos.agentic.runtime import (
    MAX_BACKGROUND_CONTINUATIONS,
    AgenticLimits,
    AgenticTurnRuntime,
)
from agentos.agentic.workspace import ConversationWorkspace


def _turn() -> dict[str, Any]:
    return {
        "turn_id": "turn_bg_cap",
        "conversation_id": "chat_bg_cap",
        "user_id": "local-user",
        "workspace_id": "workspace-1",
        "agent_id": "agent-1",
        "execution_id": "execution-1",
        "provider": "openrouter",
        "model_id": "local-model",
        "user_message_id": "user-message-1",
        "assistant_message_id": "assistant-message-1",
    }


class _Store:
    def __init__(self) -> None:
        self.turn = _turn()
        self.events: list[tuple[str, dict[str, object]]] = []
        self.deltas: list[str] = []
        self.finished: list[tuple[bool, str | None]] = []

    def load(self, turn_id: str) -> dict[str, Any]:
        assert turn_id == self.turn["turn_id"]
        return self.turn

    def history_for_turn(self, _turn: dict[str, Any]) -> list[dict[str, str]]:
        return [{"role": "user", "content": "Execute 3 fases"}]

    def lifecycle(self, _turn: dict[str, Any], state: str, **payload: object) -> None:
        self.events.append((state, payload))

    def delta(self, _turn: dict[str, Any], text: str) -> None:
        self.deltas.append(text)

    def record_usage(
        self,
        _turn: dict[str, Any],
        *,
        input_tokens: int | None,
        output_tokens: int | None,
        total_tokens: int | None,
    ) -> None:
        return None

    def finish(self, _turn: dict[str, Any], *, failed: bool = False, code: str | None = None) -> None:
        self.finished.append((failed, code))


class _FakeToolset:
    def __init__(self, workspace: ConversationWorkspace) -> None:
        self.workspace = workspace

    def definitions(self) -> list[dict[str, Any]]:
        return []

    def schemas(self) -> list[dict[str, Any]]:
        return []

    def consume_verification_report(self) -> None:
        return None


class _SequentialTextProvider:
    """Answers text-only N times while background jobs finish, then gives final text."""

    def __init__(self, replies: list[str]) -> None:
        self._replies = list(replies)
        self.calls: list[dict[str, Any]] = []

    def stream(self, request: dict[str, Any]):  # noqa: ANN201
        idx = min(len(self.calls), len(self._replies) - 1)
        self.calls.append(request)
        payload = json.dumps({"choices": [{"delta": {"content": self._replies[idx]}, "finish_reason": "stop"}]})
        return normalize_sse([f"data: {payload}", "data: [DONE]"], provider="openrouter")


def test_max_background_continuations_supports_long_multi_phase_turns() -> None:
    assert MAX_BACKGROUND_CONTINUATIONS >= 50


def test_runtime_waits_past_old_limit_of_12_background_continuations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits_needed = 15
    remaining = {"count": waits_needed}

    monkeypatch.setattr(
        background_wait,
        "has_pending_background_work",
        lambda *_a, **_kw: remaining["count"] > 0,
    )
    monkeypatch.setattr(
        background_wait,
        "waiting_labels",
        lambda *_a, **_kw: [f"processo {24000 + remaining['count']}"],
    )

    def _wait(*_a: Any, **_kw: Any) -> None:
        remaining["count"] -= 1

    monkeypatch.setattr(background_wait, "wait_for_background_work", _wait)
    monkeypatch.setattr(
        background_wait,
        "take_background_notifications",
        lambda *_a, **_kw: f"<task-notification>job finished ({remaining['count']} left)</task-notification>",
    )

    store = _Store()
    provider = _SequentialTextProvider(
        [f"Aguardando etapa {i}" for i in range(waits_needed)] + ["Todas as 3 fases concluídas."]
    )
    workspace = ConversationWorkspace(tmp_path, "chat_bg_cap")
    runtime = AgenticTurnRuntime(
        store=store,
        provider=provider,
        toolset=_FakeToolset(workspace),
        limits=AgenticLimits(max_iterations=30, max_actions=30, context_window_tokens=1_000_000),
    )

    outcome = runtime.run(store.turn["turn_id"])

    assert outcome.state == "completed"
    assert len(provider.calls) == waits_needed + 1
    assert runtime._bg_continuations == waits_needed
    assert remaining["count"] == 0


def test_runtime_logs_warning_when_background_continuations_cap_is_reached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("agentos.agentic.runtime.MAX_BACKGROUND_CONTINUATIONS", 2)
    monkeypatch.setattr(background_wait, "has_pending_background_work", lambda *_a, **_kw: True)
    monkeypatch.setattr(background_wait, "waiting_labels", lambda *_a, **_kw: ["processo 24040 (cargo test)"])
    monkeypatch.setattr(background_wait, "wait_for_background_work", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        background_wait,
        "take_background_notifications",
        lambda *_a, **_kw: "<task-notification>subagent done</task-notification>",
    )

    store = _Store()
    provider = _SequentialTextProvider(["aguardando 1", "aguardando 2", "aguardando 3"])
    workspace = ConversationWorkspace(tmp_path, "chat_bg_cap")
    runtime = AgenticTurnRuntime(
        store=store,
        provider=provider,
        toolset=_FakeToolset(workspace),
        limits=AgenticLimits(max_iterations=10, max_actions=10, context_window_tokens=1_000_000),
    )

    with caplog.at_level(logging.WARNING, logger="agentos.agentic.runtime"):
        outcome = runtime.run(store.turn["turn_id"])

    assert outcome.state == "completed"
    assert runtime._bg_continuations == 2
    assert any(
        "reached MAX_BACKGROUND_CONTINUATIONS=2 with pending background work" in rec.message
        and "processo 24040" in rec.message
        for rec in caplog.records
    )
