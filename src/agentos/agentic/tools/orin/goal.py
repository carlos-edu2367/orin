"""``GetGoal`` and ``UpdateGoal``: how the agent reads and closes the ``/goal`` of its own conversation (D3).

There is no separate evaluator: the agent ends a goal itself, and only with proof. ``UpdateGoal(status="complete")``
must carry a checklist with one item per requirement of the objective and concrete evidence for each, otherwise it is
refused and the goal keeps running. ``UpdateGoal(status="blocked")`` is accepted only after the same blocker was
declared in three consecutive turns of the goal; before that the tool answers "recorded, keep working around it".

Nothing here can start, pause or clear a goal, and nothing is published unless the conversation has a goal that is
``running`` and the turn is the lead's (a subagent never closes the goal). Both tools never prompt: they change the
journal of the goal, not the person's files or accounts.
"""
from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import Field

from agentos.agentic.tools._shared import AgentToolError, _schema, _TEXT
from agentos.agentic.tools.spec import ToolInput, ToolSpec

logger = logging.getLogger("agentos.agentic.tools.goal")


def _controller(toolset: Any) -> Any:
    from agentos.pipelines.goal import GoalController

    return GoalController.from_store(toolset._chat_store, user_id=getattr(toolset, "_project_user_id", None))


def _available(toolset: Any) -> bool:
    """Published to the lead agent of a turn with a database, while the conversation has a running goal; never raises."""
    try:
        store = getattr(toolset, "_chat_store", None)
        conversation_id = getattr(toolset, "conversation_id", None)
        if (
            store is None
            or getattr(store, "_engine", None) is None
            or not conversation_id
            or not getattr(toolset, "turn_id", None)
            or getattr(toolset, "_team_sender", None) != "lead"
            or getattr(toolset, "_initiator_kind", "person") == "subagent"
        ):
            return False
        return bool(_controller(toolset).has_active_goal(str(conversation_id), getattr(toolset, "_project_user_id", None)))
    except Exception:  # noqa: BLE001 - a broken lookup means the goal tools are simply absent
        logger.debug("could not decide whether the goal tools are published", exc_info=True)
        return False


def _text_of(info: dict[str, Any]) -> str:
    lines = [
        f"Objective: {info['objective']}",
        f"State: {info['state']}" + (f" ({info['stop_reason']})" if info.get("stop_reason") else ""),
        f"Time elapsed: {_duration(int(info['elapsed_seconds']))}; turns finished: {info['turns']}",
        f"Tokens used (without cache reads): {info['used_tokens']}"
        + (f" of {info['max_tokens']}" if info.get("max_tokens") else " (no budget set)"),
    ]
    last = info.get("last_update")
    if last:
        lines.append(f"Last UpdateGoal: {last.get('status')}, {str(last.get('summary') or last.get('blocker') or '')[:300]}")
    return "\n".join(lines)


def _duration(seconds: int) -> str:
    hours, rest = divmod(max(0, seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h{minutes:02d}m" if hours else (f"{minutes}m{secs:02d}s" if minutes else f"{secs}s")


class GoalTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def get_goal(self, **_ignored: Any) -> dict[str, Any]:
        store = getattr(self, "_chat_store", None)
        if store is None or getattr(store, "_engine", None) is None or not self.conversation_id:
            raise AgentToolError("Goals are not available in this environment.", error_code="GOAL_UNAVAILABLE")
        info = _controller(self).goal_info(str(self.conversation_id), getattr(self, "_project_user_id", None))
        if info is None:
            raise AgentToolError("This conversation has no goal.", error_code="GOAL_NOT_FOUND")
        return {"summary": f"Goal: {info['state']}", "content": _text_of(info), "payload": {"goal": info, "label": info["state"]}}

    def update_goal(
        self,
        status: str | None = None,
        checklist: list[dict[str, Any]] | None = None,
        summary: str | None = None,
        blocker: str | None = None,
        **_ignored: Any,
    ) -> dict[str, Any]:
        store = getattr(self, "_chat_store", None)
        if store is None or getattr(store, "_engine", None) is None or not self.conversation_id or not self.turn_id:
            raise AgentToolError("Goals are not available in this environment.", error_code="GOAL_UNAVAILABLE")
        kind = str(status or "").strip().lower()
        controller = _controller(self)
        conversation_id, turn_id = str(self.conversation_id), str(self.turn_id)
        user_id = str(getattr(self, "_project_user_id", None) or "")
        if kind == "complete":
            result = controller.declare_complete(
                user_id=user_id, conversation_id=conversation_id, turn_id=turn_id, checklist=checklist, summary=summary or ""
            )
        elif kind == "blocked":
            result = controller.declare_blocked(
                user_id=user_id, conversation_id=conversation_id, turn_id=turn_id, blocker=blocker or "", summary=summary or ""
            )
        else:
            raise AgentToolError('`status` must be "complete" or "blocked".', error_code="INVALID_ARGUMENTS")
        label = {"accepted": "aceito", "recorded": "registrado"}.get(result.code, "recusado")
        payload = {"status": kind, "accepted": result.accepted, "code": result.code, "streak": result.streak, "label": f"{kind}: {label}"}
        if kind == "complete":
            payload["checklist_items"] = len(checklist) if isinstance(checklist, list) else 0
        return {"summary": f"UpdateGoal {kind}: {label}", "content": result.message, "payload": payload}


class ChecklistItem(ToolInput):
    requirement: str = Field(description="One requirement or deliverable of the original objective, in your own words.")
    evidence: str = Field(
        description="The concrete evidence that it is met now: a file path you read, a command and its result, a test output."
    )


class UpdateGoalInput(ToolInput):
    status: Literal["complete", "blocked"] = Field(description='"complete" when the objective is fully met and proven, "blocked" when only the person can unblock it.')
    checklist: list[ChecklistItem] | None = Field(
        None, description="Required for complete: one item per requirement of the objective, each with concrete evidence."
    )
    summary: str = Field(description="Two or three sentences: what was delivered, or what is missing and why.")
    blocker: str | None = Field(
        None,
        description="Required for blocked: exactly what stops you and what you need from the person. Repeat the same text, word for word, in each turn you declare it.",
    )


class GetGoalInput(ToolInput):
    pass


_UPDATE_GOAL_DESCRIPTION = (
    "Close the /goal of this conversation. status=\"complete\" is the ONLY way to finish it, and only after a completion audit: "
    "re-read the original objective, list every deliverable as a checklist item and check each one against real evidence in the "
    "current state (file read back, command run and its output, test result). Treat the conclusion as unproven until you have that "
    "evidence; do not redefine success around a smaller task. A call with an empty checklist or an item without evidence is refused and "
    "the goal keeps running. Evidence must be concrete: a placeholder (n/a, TODO, -) or the requirement repeated is refused, and so is a "
    "checklist of more than 60 items. status=\"blocked\" is for something only the person can provide; it is accepted only after you "
    "declare the same blocker in 3 consecutive turns, with the same `blocker` text word for word each time (a reworded blocker starts "
    "over); before that keep working around it. You cannot pause or start goals."
)

SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="get_goal",
        description="Read the /goal of this conversation: the objective, state, time elapsed, turns, tokens used and your last UpdateGoal.",
        legacy_schema=_schema({}),
        handler="get_goal",
        kind="orin",
        read_only=True,
        input_model=GetGoalInput,
        public_description="Read the goal of this conversation: objective, state, elapsed time, turns, token usage and the last UpdateGoal.",
        available=_available,
        order=561,
    ),
    ToolSpec(
        key="update_goal",
        description=_UPDATE_GOAL_DESCRIPTION,
        legacy_schema=_schema(
            {
                "status": {**_TEXT, "enum": ["complete", "blocked"]},
                "checklist": {
                    "type": "array",
                    "description": "For complete: one item per requirement of the objective, each with concrete evidence.",
                    "items": {
                        "type": "object",
                        "properties": {"requirement": _TEXT, "evidence": _TEXT},
                        "required": ["requirement", "evidence"],
                        "additionalProperties": False,
                    },
                },
                "summary": _TEXT,
                "blocker": _TEXT,
            },
            ("status", "summary"),
        ),
        handler="update_goal",
        kind="orin",
        input_model=UpdateGoalInput,
        public_description=_UPDATE_GOAL_DESCRIPTION,
        concurrency_safe=False,
        available=_available,
        order=562,
    ),
)


__all__ = ["GoalTools", "SPECS"]
