"""Tests for starting a /goal with a separate first message (multi-line prompts ending with /goal)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from agentos.api.pipeline_routes import GoalStartBody
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.pipelines.goal import GoalController, GoalDeps, TurnEvidence
from agentos.pipelines.store import PipelineStore

CONV = "conv-1"
USER = "user-1"


@dataclass
class _Receipt:
    turn_id: str


class _Evidence:
    def turn_evidence(self, turn):  # noqa: ANN001, ANN201
        return TurnEvidence(1, 0)

    def usage_total(self, conversation_id):  # noqa: ANN001, ANN201
        return (0, 0)

    def has_pending_work(self, turn):  # noqa: ANN001, ANN201
        return False


def _controller(tmp_path: Path) -> tuple[GoalController, PipelineStore, list[tuple[str, str]]]:
    engine = create_local_engine(sqlite_url(tmp_path / "orin.db"))
    metadata.create_all(engine)
    sent: list[tuple[str, str]] = []

    def send(user_id, conversation_id, message, key, **kwargs):  # noqa: ANN001, ANN201
        sent.append((key, message))
        return _Receipt(f"turn-{len(sent)}")

    runs = PipelineStore(engine)
    controller = GoalController(
        GoalDeps(
            runs=runs,
            evidence=_Evidence(),
            send=send,
            emit=lambda turn, event: None,
            live_turn=lambda conversation_id: False,
            load_turn=lambda turn_id: {"turn_id": turn_id, "user_id": USER},
            now=lambda: datetime.now(UTC),
        )
    )
    return controller, runs, sent


def test_goal_start_uses_explicit_first_message_while_keeping_declared_objective(tmp_path: Path) -> None:
    controller, runs, sent = _controller(tmp_path)
    prompt = (
        "C:\\projetos\\kinoby\\docs\\qualidade-producoes\\README.md\n\n"
        "Leia e implemente as 3 fases com loops implementador - red team.\n\n"
        "sua meta é finalizar as 3 fases com aprovação de red team."
    )
    objective = "sua meta é finalizar as 3 fases com aprovação de red team."

    started = controller.start(
        user_id=USER,
        conversation_id=CONV,
        objective=objective,
        message=prompt,
    )

    assert len(sent) == 1
    assert sent[0][0] == f"goal:{started.run_id}:0"
    assert sent[0][1] == prompt
    run = runs.get_run(started.run_id)
    assert run is not None
    assert run.state == "running"
    assert run.inputs["objetivo"] == objective


def test_goal_start_defaults_first_message_to_objective_when_message_absent_or_blank(tmp_path: Path) -> None:
    controller, _runs, sent = _controller(tmp_path)
    controller.start(user_id=USER, conversation_id=CONV, objective="finalizar os testes", message="   ")
    assert sent[0][1] == "finalizar os testes"


def test_goal_start_body_accepts_optional_message_and_rejects_extra_fields() -> None:
    body = GoalStartBody(objective="terminar 3 fases", max_tokens=500_000, message="Contexto\n\nterminar 3 fases")
    assert body.objective == "terminar 3 fases"
    assert body.message == "Contexto\n\nterminar 3 fases"
    assert GoalStartBody(objective="terminar 3 fases").message is None
    with pytest.raises(ValidationError):
        GoalStartBody(objective="terminar", unknown="x")  # type: ignore[call-arg]
