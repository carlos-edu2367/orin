"""`/goal <objetivo>` on the home screen (Fase 1, G1): ``POST /v1/conversations`` with ``goal`` creates the conversation
with the goal already running, in one action.

The run is opened before the first turn is queued (the conversation id is allocated first and ``pipeline_runs`` has no
foreign key to it), so the worker's first turn already reads the goal directive as context. The first message is the
objective itself; nothing is sent twice. If the conversation cannot be created the run is discarded.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi.responses import JSONResponse

from agentos.pipelines.goal import GoalController, GoalError

logger = logging.getLogger(__name__)

_CATEGORY = {404: "NOT_FOUND", 409: "CONFLICT", 422: "VALIDATION"}


class ConversationGoal:
    """The goal half of a create-conversation request: open, then bind to the first turn or discard."""

    def __init__(self, controller: GoalController, *, user_id: str, conversation_id: str, objective: str, max_tokens: int | None, root: Path | None) -> None:
        self.controller = controller
        self.user_id = user_id
        self.conversation_id = conversation_id
        self.objective = objective.strip()
        self.max_tokens = max_tokens
        self.root = root
        self.run_id: str | None = None
        self.cap: int | None = None

    @classmethod
    def for_store(cls, store: Any, *, quota_service: Any, user_id: str, conversation_id: str, objective: str, max_tokens: int | None, root: Path | None) -> ConversationGoal | None:
        """``None`` when the store has no database (no goals there)."""
        if getattr(store, "_engine", None) is None:
            return None
        from agentos.pipelines.service import PipelineService

        controller = PipelineService.for_store(store, quota_service=quota_service).goals(root)
        return cls(controller, user_id=user_id, conversation_id=conversation_id, objective=objective, max_tokens=max_tokens, root=root)

    def open(self) -> JSONResponse | None:
        """Create the ``running`` run; a refusal (objective or ceiling invalid) comes back as the API's error response."""
        try:
            self.run_id, self.cap = self.controller.open_run(
                user_id=self.user_id, conversation_id=self.conversation_id, objective=self.objective,
                max_tokens=self.max_tokens, workspace_root=str(self.root) if self.root else "",
            )
        except GoalError as refused:
            error = {
                "code": refused.code, "category": _CATEGORY.get(refused.status, "ERROR"), "message_key": refused.code,
                "message": refused.message, "retryable": False,
            }
            return JSONResponse({"error": error}, status_code=refused.status)
        return None

    def discard(self, reason: str = "send_failed") -> None:
        if self.run_id is not None:
            self.controller.discard(self.run_id, reason)
            self.run_id = None

    def settle(self, data: dict[str, Any]) -> dict[str, Any]:
        """The ``goal`` of the response once the conversation was created (or found again).

        A retry of the same request (same ``Idempotency-Key``) returns the conversation created the first time, not the
        id allocated now: the run opened for this attempt is then a duplicate on a conversation that will never exist.
        It is discarded and the response carries the goal the first attempt opened.
        """
        created = str(data.get("conversation_id") or "")
        if created and created != self.conversation_id:
            self.discard("superseded")
            existing = self.controller.status(created, self.user_id)
            return {"run_id": existing.run_id, "max_tokens": existing.max_tokens} if existing is not None else {}
        return self.bind(str(data.get("turn_id") or ""))

    def bind(self, turn_id: str) -> dict[str, Any]:
        """Link the run to the first turn and announce the start; never raises (the conversation already exists)."""
        if self.run_id is None:
            return {}
        try:
            self.controller.bind_first_turn(self.run_id, turn_id, objective=self.objective, cap=self.cap, user_id=self.user_id)
        except Exception:  # noqa: BLE001 - the goal runs anyway; only its start event would be missing
            logger.warning("could not bind goal %s to its first turn", self.run_id, exc_info=True)
        return {"run_id": self.run_id, "max_tokens": self.cap}


__all__ = ["ConversationGoal"]
