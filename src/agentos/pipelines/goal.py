"""``/goal``: keep working in successive turns until the agent proves the objective is met (D3, D4; plan 5.5, 5.6).

A goal is one row of ``pipeline_runs`` with ``pipeline_id = "goal"``. There is no evaluator: the agent ends the goal
itself with ``UpdateGoal(status="complete")`` and a checklist whose every item carries evidence (``tools/orin/goal.py``).
After each turn ``GoalController.after_turn`` (called from the single post-turn hook, ``pipelines/after_turn.py``)
measures what the turn spent and sends the next message, an internal one the chat draws as a system chip. Only a typed
command starts a goal (P4): no tool starts one and nothing here is reachable from model text.

There is no ceiling of turns, tokens or time. A budget exists only when the person asked for one. The goal stops only on:
``complete`` accepted, ``blocked`` accepted (same blocker in 3 consecutive turns), an unrecoverable error, the budget the
person set, or the person (``clear``, the Stop button).

Journal (``pipeline_step_runs``, ``item_key = ""``, ``attempt`` is the running number of the step):

* ``turno``              one per finished turn: tokens spent since the last reading, ``turn_id``, ``tool_calls``, ``files_changed``;
* ``retomar``            one per ``/goal resume``: opens a new window (fresh token allowance and turn count);
* ``concluir`` / ``bloqueio``  what the agent declared with ``UpdateGoal``;
* ``retomada_agendada``  a failed turn: when the next attempt is due (``next_attempt_at``) and why; the run stays ``running``;
* ``retomada_enviada``   the scheduled attempt was sent (so it is no longer pending).

The state of the goal is derived from the rows, never cached, which is what makes ``after_turn`` safe to deliver twice.

Stop rule (``resume`` reopens a stopped goal unless it was cleared or succeeded):

==========================  ===================  ==================================================
cause                        run state            ``stop_reason``
==========================  ===================  ==================================================
``UpdateGoal(complete)``     ``succeeded``        ``done``
``UpdateGoal(blocked)`` x3   ``failed``           ``blocked``
the person's budget          ``budget_exceeded``  ``budget``
8 failed turns in a row      ``interrupted``      ``retry_exhausted``
auth, unknown model...       ``interrupted``      ``unrecoverable``
Stop button                  ``interrupted``      ``turn_cancelled``
a question to the person     ``interrupted``      ``waiting_user`` (the person's answer resumes it)
``/goal clear``              ``cancelled``        ``cleared``
==========================  ===================  ==================================================

A transient failure (idle, timeout, 5xx, a per-turn limit) schedules a retry with backoff; a usage limit waits for the
reset. Both keep the run ``running`` (see ``goal_errors.py``).
"""

from __future__ import annotations

import difflib
import logging
import re
import threading
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Final, Protocol
from uuid import uuid4

from sqlalchemy import func, or_, select

from agentos.i18n.messages import translate
from agentos.i18n.store import UserLanguagePrefs, UserLanguageStore

from . import events as pipeline_events
from .events import PipelineEvent
from .goal_directive import (
    continuation_message,
    first_message_for,
    language_line,
    locale_for,
    nudge_message,
    start_directive,
)
from .goal_errors import MAX_CONSECUTIVE_FAILURES, Failure, backoff, classify, quota_wait_until
from .hashing import hash_text
from .store import PipelineStore, PipelineStoreError, RunRecord, StepRecord

if TYPE_CHECKING:  # pragma: no cover - the import cycle (after_turn imports this module) is avoided at run time
    from .after_turn import AfterTurnContext

logger = logging.getLogger("agentos.pipelines.goal")

GOAL_PIPELINE_ID: Final = "goal"
MIN_MAX_TOKENS: Final = 1_000
# A long objective is accepted whole (a detailed brief is a normal /goal); the directive and the continuations quote only
# its beginning above ``goal_directive.INLINE_OBJECTIVE_CHARS``, and GetGoal returns it whole.
MAX_OBJECTIVE_CHARS: Final = 100_000
# What the goal.started event keeps of the objective (an activity event is not the place for a 100 KB brief).
EVENT_OBJECTIVE_CHARS: Final = 2_000
STEP_TURN: Final = "turno"
STEP_RESUME: Final = "retomar"
STEP_CONCLUDE: Final = "concluir"
STEP_BLOCK: Final = "bloqueio"
STEP_RETRY: Final = "retomada_agendada"
STEP_RETRY_SENT: Final = "retomada_enviada"
STEP_NUDGE: Final = "cutucada"
STEP_YIELD: Final = "cedeu"  # "send now": the goal's turn was cancelled with keep_subagents to let the person's text go first
_CLAIM_PREFIX: Final = "heal:"  # a run's turn_id while one tick owns it (optimistic claim, released or replaced by the new turn)
# A claim older than this was left by a tick that died (crash, restart) or could not release it: the next tick takes it
# back (the previous turn_id is restored from the token) instead of leaving the goal ``running`` with nobody to continue it.
CLAIM_TTL: Final = timedelta(minutes=5)
HEAL_GRACE: Final = timedelta(seconds=60)  # a goal with no live turn, no retry and no queued text this long is picked up again
MAX_NUDGES_IN_A_ROW: Final = 3  # after this many nudges with no action in between the watch only notifies
_ACTIVITY_PREFIXES: Final = (
    "assistant.", "agent.", "tool.", "filesystem.", "terminal.", "process.", "browser.", "delegation.", "code_mode.",
    "artifact.", "context.compacted", "message.", "speak.", "verifier.", "host.",
)
_PENDING_INPUT_EVENTS: Final = frozenset({
    "workspace.trust_required", "code_mode.plan_ready", "code_mode.decision_required", "browser.handoff.requested", "host.request",
})
BLOCK_TURNS_TO_ACCEPT: Final = 3
MAX_CHECKLIST_ITEMS: Final = 60
MAX_CHECKLIST_TEXT_CHARS: Final = 1_500
_TURN_STEP_IDS: Final = ("turno", "turn")
_RESUME_STEP_IDS: Final = ("retomar", "resume")
SKIPPED_TURN_KINDS: Final = frozenset({"compact", "shell", "pipeline"})
COMPLETED_STATES: Final = frozenset({"completed", "completed_with_caveats"})
_LIVE_TURN_STATES: Final = ("queued", "starting", "running")
_PARKED_REASONS: Final = {
    "cancelled": "turn_cancelled",
    "waiting_user": "waiting_user",
    "reconciliation_required": "reconciliation",
}
# Stops the person can reopen with ``resume`` (the older ones are rows written before the evaluator left).
_RESUMABLE_STOPS: Final = frozenset({
    "budget", "blocked", "send_failed", "retry_exhausted", "unrecoverable", "max_turns", "no_progress", "evaluator_failed",
})
SAFETY_ROUNDS_CODE: Final = "SAFETY_TOOL_ROUNDS"  # a waiting_user that is only the tool-round ceiling, not a question
_START_LOCK = threading.Lock()
_HEAL_LOCK = threading.Lock()  # one tick at a time per process; the claim on the run covers other processes
# Claims this process took but could not release (e.g. "database is locked"): token -> (run_id, previous turn_id).
# Every tick retries them first; a claim lost with the process is taken back by ``CLAIM_TTL``. Guarded by _HEAL_LOCK.
_UNRELEASED_CLAIMS: dict[str, tuple[str, str | None]] = {}


def _claim_token(previous: str | None, now: datetime) -> str:
    """``heal:<epoch>:<hex>:<previous turn_id>``: when it was taken and what to restore if its owner never releases it."""
    head = f"{_CLAIM_PREFIX}{int(now.timestamp())}:{uuid4().hex[:12]}:"
    tail = str(previous or "")
    return head + tail if len(head) + len(tail) <= 255 else head  # turn_id is String(255); too long: recover without it


def _parse_claim(token: str) -> tuple[datetime | None, str | None]:
    """When a claim was taken and the turn_id it replaced; ``(None, None)`` for a token this format cannot read."""
    parts = token[len(_CLAIM_PREFIX):].split(":", 2)
    if len(parts) < 3:
        return None, None
    try:
        taken = datetime.fromtimestamp(int(parts[0]), UTC)
    except (ValueError, OverflowError, OSError):
        return None, None
    return taken, parts[2] or None


class GoalError(Exception):
    """A refusal the API maps to an HTTP status: ``code`` is stable, ``message`` is localized via ``agentos.i18n.messages``."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


# ----------------------------------------------------------------------------------------------- evidence
@dataclass(frozen=True, slots=True)
class TurnEvidence:
    tool_calls: int = 0
    files_changed: int = 0

    @property
    def made_progress(self) -> bool:
        return self.tool_calls > 0 or self.files_changed > 0


class GoalEvidence(Protocol):
    def turn_evidence(self, turn: Mapping[str, Any]) -> TurnEvidence: ...

    def usage_total(self, conversation_id: str) -> tuple[int, int]:
        """Cumulative ``(real input tokens, output tokens)`` of every agent: input without the cache reads, never negative."""
        ...

    def has_pending_work(self, turn: Mapping[str, Any]) -> bool:
        """The person (or the Friend) has queued text, or another turn of the conversation is already live."""
        ...


class StoreGoalEvidence:
    """``GoalEvidence`` over the chat store's tables (activity events, agent usage, turns)."""

    def __init__(self, store: Any) -> None:
        self._store = store

    @property
    def _engine(self) -> Any:
        return self._store._engine

    def turn_evidence(self, turn: Mapping[str, Any]) -> TurnEvidence:
        from agentos.persistence.postgres.schema import conversation_activity_events as events

        with self._engine.connect() as connection:
            rows = connection.execute(
                select(events.c.event_type, func.count())
                .where(events.c.turn_id == str(turn["turn_id"]), events.c.event_type.in_(("tool.finished", "filesystem.write")))
                .group_by(events.c.event_type)
            ).all()
        counts = {str(kind): int(total or 0) for kind, total in rows}
        return TurnEvidence(counts.get("tool.finished", 0), counts.get("filesystem.write", 0))

    def usage_total(self, conversation_id: str) -> tuple[int, int]:
        from agentos.persistence.postgres.schema import conversation_agent_usage

        with self._engine.connect() as connection:
            rows = connection.execute(
                select(
                    conversation_agent_usage.c.input_tokens,
                    conversation_agent_usage.c.cached_input_tokens,
                    conversation_agent_usage.c.output_tokens,
                ).where(conversation_agent_usage.c.conversation_id == conversation_id)
            ).all()
        # ``input_tokens`` of a CLI turn includes the cache reads: the real input is what is left after them.
        real_input = sum(max(0, int(row[0] or 0) - int(row[1] or 0)) for row in rows)
        return real_input, sum(int(row[2] or 0) for row in rows)

    def has_pending_work(self, turn: Mapping[str, Any]) -> bool:
        from agentos.persistence.postgres.schema import conversation_turns

        if self.queued_input(str(turn["conversation_id"]), str(turn["user_id"])):
            return True
        with self._engine.connect() as connection:
            live = connection.execute(
                select(func.count()).select_from(conversation_turns).where(
                    conversation_turns.c.conversation_id == str(turn["conversation_id"]),
                    conversation_turns.c.turn_id != str(turn["turn_id"]),
                    conversation_turns.c.state.in_(_LIVE_TURN_STATES),
                )
            ).scalar()
        return int(live or 0) > 0

    def turn_row(self, turn_id: str) -> Mapping[str, Any] | None:
        """The turn's row (enough for ``store._activity``): used to hang ``goal.*`` events on a turn."""
        from agentos.persistence.postgres.schema import conversation_turns

        with self._engine.connect() as connection:
            row = connection.execute(select(conversation_turns).where(conversation_turns.c.turn_id == turn_id)).mappings().first()
        return dict(row) if row is not None else None

    def live_turn_row(self, conversation_id: str) -> Mapping[str, Any] | None:
        """The turn of the conversation that is running now (not one merely queued), newest first."""
        from agentos.persistence.postgres.schema import conversation_turns

        with self._engine.connect() as connection:
            row = connection.execute(
                select(conversation_turns)
                .where(conversation_turns.c.conversation_id == conversation_id, conversation_turns.c.state.in_(("starting", "running")))
                .order_by(conversation_turns.c.id.desc())
            ).mappings().first()
        return dict(row) if row is not None else None

    def idleness(self, turn: Mapping[str, Any]) -> Idleness:
        """What the live turn has been doing: its last sign of life and the reasons it may be quiet on purpose."""
        from agentos.persistence.postgres.schema import agent_runs, conversation_activity_events as events

        turn_id = str(turn["turn_id"])
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(events.c.event_type, func.count(), func.max(events.c.created_at))
                .where(events.c.turn_id == turn_id).group_by(events.c.event_type)
            ).all()
            subagents = connection.execute(
                select(func.count()).select_from(agent_runs).where(
                    agent_runs.c.conversation_id == str(turn["conversation_id"]), agent_runs.c.state.in_(("running", "queued"))
                )
            ).scalar()
        counts = {str(kind): int(total or 0) for kind, total, _ in rows}
        latest: dict[str, datetime] = {str(kind): _aware(moment) for kind, _, moment in rows if moment is not None}
        active = {kind: moment for kind, moment in latest.items() if kind.startswith(_ACTIVITY_PREFIXES)}
        floor = _aware(turn.get("started_at") or turn.get("created_at") or turn.get("updated_at")) or datetime.now(UTC)
        last = max([*active.values(), floor])
        newest_kind = max(active, key=lambda kind: active[kind]) if active else ""
        started = max(counts.get("tool.requested", 0), counts.get("tool.started", 0))
        return Idleness(
            last_activity=last,
            tool_in_flight=started > counts.get("tool.finished", 0),
            input_pending=counts.get("tool.permission_required", 0) > counts.get("tool.permission_resolved", 0) or newest_kind in _PENDING_INPUT_EVENTS,
            subagent_running=int(subagents or 0) > 0,
        )

    def queued_input(self, conversation_id: str, user_id: str) -> bool:
        """Text of the person (or the Friend) waiting in the queue; the goal's own idle nudges do not count."""
        from agentos.persistence.postgres.schema import conversation_input_queue as queue

        with self._engine.connect() as connection:
            pending = connection.execute(
                select(func.count()).select_from(queue).where(
                    queue.c.conversation_id == conversation_id, queue.c.user_id == user_id, queue.c.state == "pending",
                    or_(queue.c.origin.is_(None), queue.c.origin != "goal"),
                )
            ).scalar()
        return int(pending or 0) > 0

    def cancel_nudges(self, conversation_id: str, user_id: str) -> None:
        cancel = getattr(self._store, "cancel_goal_nudges", None)
        if callable(cancel):
            cancel(conversation_id, user_id)

    def promote_queue(self, conversation_id: str, user_id: str) -> bool:
        """Turn the person's waiting text into the next turn (what the worker does after a completed turn)."""
        from agentos.conversations.chat import ChatApplication

        if not callable(getattr(self._store, "take_queued_inputs", None)):
            return False
        return ChatApplication(self._store).promote_queued_inputs(conversation_id, user_id) is not None

    def last_turn_end(self, conversation_id: str) -> datetime | None:
        from agentos.persistence.postgres.schema import conversation_turns

        with self._engine.connect() as connection:
            moment = connection.execute(
                select(func.max(func.coalesce(conversation_turns.c.finished_at, conversation_turns.c.updated_at)))
                .where(conversation_turns.c.conversation_id == conversation_id)
            ).scalar()
        return _aware(moment)

    def live_turn(self, conversation_id: str) -> bool:
        from agentos.persistence.postgres.schema import conversation_turns

        with self._engine.connect() as connection:
            live = connection.execute(
                select(func.count()).select_from(conversation_turns).where(
                    conversation_turns.c.conversation_id == conversation_id,
                    conversation_turns.c.state.in_(_LIVE_TURN_STATES),
                )
            ).scalar()
        return int(live or 0) > 0


# ------------------------------------------------------------------------------------------- dependencies
def _utcnow() -> datetime:
    return datetime.now(UTC)


def _aware(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class Idleness:
    """What the idle watch needs to know about a live turn."""

    last_activity: datetime
    tool_in_flight: bool
    input_pending: bool
    subagent_running: bool


@dataclass(slots=True)
class GoalDeps:
    runs: PipelineStore
    evidence: GoalEvidence
    send: Callable[..., Any]  # send(user_id, conversation_id, message, idempotency_key, *, effort=None) -> receipt (``turn_id``)
    emit: Callable[[Mapping[str, Any], PipelineEvent], None]
    default_max_tokens: int | None = None  # None = no ceiling (the default); a value is the person's own budget
    live_turn: Callable[[str], bool] = lambda conversation_id: False
    load_turn: Callable[[str], Mapping[str, Any] | None] = lambda turn_id: None
    now: Callable[[], datetime] = _utcnow
    quota_reset: Callable[[Mapping[str, Any]], datetime | None] = lambda turn: None  # the quota module's reset for the turn's provider
    # The worker's tick (``heal``) and the idle watch:
    queued_input: Callable[[str, str], bool] = lambda conversation_id, user_id: False  # the person has text waiting
    last_turn_end: Callable[[str], datetime | None] = lambda conversation_id: None
    live_turn_row: Callable[[str], Mapping[str, Any] | None] = lambda conversation_id: None
    idleness: Callable[[Mapping[str, Any]], Idleness | None] = lambda turn: None
    nudge: Callable[[str, str, str, str], None] = lambda user_id, conversation_id, text, key: None  # into the live turn's queue
    idle_minutes: Callable[[], int] = lambda: 10
    discord: Callable[[str, str], None] = lambda user_id, text: None  # a copy of the notice for Discord, when the person wants it
    cancel_nudges: Callable[[str, str], None] = lambda conversation_id, user_id: None  # drop the nudges still queued
    promote_queue: Callable[[str, str], bool] = lambda conversation_id, user_id: False  # the person's waiting text becomes a turn


@dataclass(frozen=True, slots=True)
class Declaration:
    """What the controller answered to ``UpdateGoal``: ``accepted`` ends the goal; a refusal or a record keeps it going."""

    accepted: bool
    status: str  # "complete" | "blocked"
    code: str  # "accepted", "no_goal", "checklist_required", "evidence_required", "blocker_required", "recorded"
    message: str  # addressed to the model (English)
    streak: int = 0


@dataclass(frozen=True, slots=True)
class GoalStart:
    run_id: str
    turn_id: str
    max_tokens: int | None


@dataclass(frozen=True, slots=True)
class GoalStatus:
    run_id: str
    state: str
    stop_reason: str | None
    objective: str
    max_tokens: int | None
    used_tokens: int
    window_used_tokens: int
    turns: int
    window_turns: int
    resumable: bool
    started_at: str
    finished_at: str | None
    last_update: Mapping[str, Any] | None = None  # the agent's last ``UpdateGoal`` (status, summary, checklist, blocker)
    next_attempt: Mapping[str, Any] | None = None  # a scheduled retry: kind, error_code, attempt, next_attempt_at
    idle_nudges: int = 0

    @property
    def remaining_tokens(self) -> int | None:
        return None if self.max_tokens is None else max(0, self.max_tokens - self.window_used_tokens)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id, "state": self.state, "stop_reason": self.stop_reason, "objective": self.objective,
            "max_tokens": self.max_tokens, "used_tokens": self.used_tokens, "window_used_tokens": self.window_used_tokens,
            "remaining_tokens": self.remaining_tokens, "turns": self.turns, "window_turns": self.window_turns,
            "resumable": self.resumable, "started_at": self.started_at, "finished_at": self.finished_at,
            "last_update": dict(self.last_update) if self.last_update else None,
            "next_attempt": dict(self.next_attempt) if self.next_attempt else None, "idle_nudges": self.idle_nudges,
        }


@dataclass(frozen=True, slots=True)
class _View:
    run: RunRecord
    turns: tuple[StepRecord, ...]
    resumes: tuple[StepRecord, ...]
    concludes: tuple[StepRecord, ...] = ()
    blocks: tuple[StepRecord, ...] = ()
    retries: tuple[StepRecord, ...] = ()
    retries_sent: tuple[StepRecord, ...] = ()
    nudges: tuple[StepRecord, ...] = ()
    yields: tuple[StepRecord, ...] = ()

    def yielded(self, turn_id: str | None) -> bool:
        """The goal's turn ``turn_id`` was cancelled by "send now": it gave way to the person, it was not stopped."""
        return bool(turn_id) and any(_out(row).get("turn_id") == turn_id for row in self.yields)

    @property
    def last_update(self) -> Mapping[str, Any] | None:
        """The agent's last ``UpdateGoal`` (accepted conclusion or recorded blocker), the most recent by step time."""
        floor = datetime.min.replace(tzinfo=UTC)
        rows = sorted((*self.concludes, *self.blocks), key=lambda s: (s.finished_at or s.started_at or floor, s.attempt))
        return _out(rows[-1]) if rows else None

    @property
    def objective(self) -> str:
        return str(self.run.inputs.get("objetivo") or "")

    @property
    def _window(self) -> Mapping[str, Any]:
        out = self.resumes[-1].output if self.resumes else None
        return out if isinstance(out, Mapping) else {}

    @property
    def cap(self) -> int | None:
        """The token ceiling of the current window; ``None`` means the person set none (the default)."""
        source = self._window if "max_tokens" in self._window else self.run.inputs
        value = source.get("max_tokens")
        return int(value) if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None

    @property
    def spent(self) -> int:
        return max(0, self.run.used_tokens - int(self._window.get("spent_before") or 0))

    @property
    def window_turns(self) -> tuple[StepRecord, ...]:
        return self.turns[int(self._window.get("turns_base") or 0):]

    @property
    def pending_retry(self) -> Mapping[str, Any] | None:
        """The scheduled attempt that has not been sent yet (a ``running`` goal waiting for its backoff or its reset)."""
        if not self.retries:
            return None
        last = self.retries[-1]
        sent = {int(_out(row).get("for") or 0) for row in self.retries_sent}
        return None if last.attempt in sent else {**_out(last), "attempt_id": last.attempt}


def _out(step: StepRecord) -> Mapping[str, Any]:
    return step.output if isinstance(step.output, Mapping) else {}


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _valid_cap(requested: int | None, *, default: int | None, locale: str) -> int | None:
    """The ceiling to use: what the person asked for (at least ``MIN_MAX_TOKENS``, no maximum) or the default, which may be none."""
    if requested is None:
        return None if default is None else max(MIN_MAX_TOKENS, int(default))
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < MIN_MAX_TOKENS:
        raise GoalError(
            "GOAL_MAX_TOKENS_INVALID",
            translate("GOAL_MAX_TOKENS_INVALID", locale=locale, min_tokens=MIN_MAX_TOKENS),
            422,
        )
    return requested


MIN_EVIDENCE_ALNUM: Final = 3  # letters or digits (any script) an evidence needs, after the invisible characters are gone
# What a model writes when it has no evidence (compared after ``_normalize_blocker``).
_PLACEHOLDER_EVIDENCE: Final = frozenset({
    "n a", "na", "none", "null", "nil", "todo", "tbd", "tba", "fixme", "wip", "pending", "xxx", "yes", "ok", "done", "sim",
    "feito", "pendente", "nenhum", "nenhuma", "nao", "no", "true", "false", "same", "idem", "see above", "ver acima",
})


def _visible(text: Any) -> str:
    """The text without format characters (U+200B, U+FEFF, U+2060, bidi marks...) and with its blanks collapsed."""
    cleaned = "".join(char for char in str(text or "") if unicodedata.category(char) not in {"Cf", "Cc", "Co", "Cs"} or char in "\n\t")
    return " ".join(cleaned.split())


_PATH_LIKE: Final = re.compile(r"\w[./\\:]\w")  # "a.b", "src/x", "a:1": short but structured, a real reference


def _weak_evidence(evidence: str, requirement: str) -> bool:
    """Evidence that proves nothing: a placeholder, the requirement copied back, or too little to point at anything.

    Short is fine when it is specific: a number ("42", "#42", "v2"), a path ("/a.b") or two wide characters
    (CJK, kana, hangul count double). "ok", "Done", "n/a", "-" and invisible characters stay refused.
    """
    normalized = _normalize_blocker(evidence)
    if not normalized or normalized in _PLACEHOLDER_EVIDENCE or normalized == _normalize_blocker(requirement):
        return True
    alnum = [char for char in evidence if char.isalnum()]
    weight = sum(2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1 for char in alnum)
    if weight >= MIN_EVIDENCE_ALNUM:
        return False
    if len(alnum) >= 2 and (any(char.isdigit() for char in alnum) or _PATH_LIKE.search(evidence)):
        return False
    return True


def _clean_checklist(raw: Any) -> list[dict[str, str]]:
    """The checklist as ``[{requirement, evidence}]`` with visible, bounded text; an entry that is not an object becomes empty.

    Nothing is dropped or truncated away: ``declare_complete`` refuses a list longer than ``MAX_CHECKLIST_ITEMS``.
    """
    if not isinstance(raw, (list, tuple)):
        return []
    items: list[dict[str, str]] = []
    for entry in raw:
        body = entry if isinstance(entry, Mapping) else {}
        items.append({
            "requirement": _visible(body.get("requirement"))[:MAX_CHECKLIST_TEXT_CHARS],
            "evidence": _visible(body.get("evidence"))[:MAX_CHECKLIST_TEXT_CHARS],
        })
    return items


def _normalize_blocker(text: str) -> str:
    """Case-folded words without accents, in any script: two wordings of the same blocker compare as one.

    Only the combining marks are dropped (``é`` -> ``e``); letters of Cyrillic, CJK, Arabic... stay as they are.
    """
    decomposed = unicodedata.normalize("NFKD", _visible(text))
    bare = unicodedata.normalize("NFKC", "".join(char for char in decomposed if unicodedata.category(char) != "Mn"))
    return re.sub(r"[\W_]+", " ", bare.casefold()).strip()[:500]


def _discriminants(normalized: str) -> list[str]:
    """The words that name *which* thing is blocked: numbers ("#12", "v2") and single letters ("servidor A")."""
    return sorted(word for word in normalized.split() if len(word) == 1 or any(char.isdigit() for char in word))


def _same_blocker(left: str, right: str) -> bool:
    """Two wordings of one blocker; "server A" and "server B", or "PR #12" and "PR #13", are two blockers."""
    if left == right:
        return True
    return _discriminants(left) == _discriminants(right) and difflib.SequenceMatcher(None, left, right).ratio() >= 0.85


def _blocker_streak(view: _View, turn_id: str, normalized: str) -> int:
    """How many consecutive goal turns, ending at ``turn_id``, declared this blocker (1 = only this one)."""
    declared: dict[str, list[str]] = {}
    for row in view.blocks:
        body = _out(row)
        declared.setdefault(str(body.get("turn_id") or ""), []).append(str(body.get("normalized") or ""))
    earlier = [str(_out(row).get("turn_id") or "") for row in view.window_turns if _out(row).get("turn_id") != turn_id]
    streak = 1
    for previous in reversed(earlier[-(BLOCK_TURNS_TO_ACCEPT - 1):]):
        if not any(_same_blocker(seen, normalized) for seen in declared.get(previous, ())):
            break
        streak += 1
    return streak


def _conversation_missing(error: BaseException) -> bool:
    """The send failed because the conversation does not exist (deleted, or never created)."""
    from agentos.api.contracts import ApplicationNotFoundError

    return isinstance(error, ApplicationNotFoundError)


def _effort_of(turn: Mapping[str, Any] | None) -> str | None:
    value = (turn or {}).get("effort")
    return value if isinstance(value, str) and value else None


def _parse_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _aware(value)
    try:
        return _aware(datetime.fromisoformat(str(value))) if value else None
    except ValueError:
        return None


def _clock(moment: datetime) -> str:
    """A local ``dd/mm HH:MM`` for a notice (the person's machine is where Orin runs)."""
    return moment.astimezone().strftime("%d/%m %H:%M")


# ----------------------------------------------------------------------------------------------- controller
class GoalController:
    def __init__(self, deps: GoalDeps) -> None:
        self.deps = deps

    # ------------------------------------------------------------------------------------------ helpers
    @property
    def _runs(self) -> PipelineStore:
        return self.deps.runs

    def _goal_runs(self, conversation_id: str, user_id: str | None = None) -> list[RunRecord]:
        return [
            run for run in self._runs.list_runs(conversation_id, limit=200)
            if run.pipeline_id == GOAL_PIPELINE_ID and (user_id is None or run.user_id == user_id)
        ]

    def _active(self, conversation_id: str, user_id: str | None = None) -> RunRecord | None:
        return next((run for run in self._goal_runs(conversation_id, user_id) if run.state == "running"), None)

    def _view(self, run: RunRecord) -> _View:
        fresh = self._runs.get_run(run.run_id) or run
        steps = self._runs.steps_of(run.run_id)

        def of(step_ids: tuple[str, ...]) -> tuple[StepRecord, ...]:
            return tuple(sorted((s for s in steps if s.step_id in step_ids), key=lambda s: s.attempt))

        return _View(
            fresh, of(_TURN_STEP_IDS), of(_RESUME_STEP_IDS), of((STEP_CONCLUDE,)), of((STEP_BLOCK,)), of((STEP_RETRY,)),
            of((STEP_RETRY_SENT,)), of((STEP_NUDGE,)), of((STEP_YIELD,)),
        )

    def _user_language_prefs(self, user_id: str | None) -> UserLanguagePrefs:
        uid = str(user_id or "").strip()
        if not uid:
            return UserLanguagePrefs()
        engine = getattr(self._runs, "engine", None) or getattr(self._runs, "_engine", None)
        if engine is None:
            return UserLanguagePrefs()
        try:
            return UserLanguageStore(engine).get(uid)
        except Exception:  # noqa: BLE001 - fallback cleanly to default ("en", "auto")
            return UserLanguagePrefs()

    def _voice(self, user_id: str | None, turn: Mapping[str, Any] | None) -> tuple[str, str]:
        """The catalog language of what the goal says to the agent, and the sentence that asks for another language, if any."""
        prefs = self._user_language_prefs(user_id)
        locale = locale_for(turn, ui_locale=prefs.ui_locale, preferred_language=prefs.preferred_language)
        return locale, language_line(turn, locale=locale, preferred_language=prefs.preferred_language)

    def _emit(self, turn: Mapping[str, Any] | None, event: PipelineEvent) -> None:
        if turn is None:
            return
        try:
            self.deps.emit(turn, event)
        except Exception:  # noqa: BLE001 - an event is advice, never a reason to lose the goal's state
            logger.exception("could not record %s", getattr(event.type, "value", event.type))

    def _notify(self, turn: Mapping[str, Any] | None, user_id: str, key: str, *, discord: bool = False, **params: Any) -> None:
        """Tell the person (activity center and push, and Discord when asked) that the goal needs their eyes; never raises."""
        prefs = self._user_language_prefs(user_id)
        text = translate(key, locale=prefs.ui_locale, **{name: str(value)[:160] for name, value in params.items()})
        self._emit(turn, pipeline_events.goal_notification(message=text))
        if discord:
            try:
                self.deps.discord(user_id, text)
            except Exception:  # noqa: BLE001 - Discord is a copy of the notice, never a reason to lose the goal's state
                logger.debug("could not send the goal notice to Discord", exc_info=True)

    def _write_step(
        self, run_id: str, step_id: str, key: str, *, state: str, output: Mapping[str, Any], input_tokens: int = 0,
        output_tokens: int = 0, cost_usd: Decimal | None = None, error: str | None = None,
    ) -> StepRecord:
        step = self._runs.start_step(run_id=run_id, step_id=step_id, input_hash=hash_text(key))
        done = self._runs.finish_step(
            run_id, step_id, "", step.attempt, state=state, output=dict(output), error=error,
            input_tokens=input_tokens, output_tokens=output_tokens, cost_usd=cost_usd,
        )
        tokens = max(0, input_tokens) + max(0, output_tokens)
        if tokens or cost_usd is not None:
            self._runs.add_usage(run_id, tokens=tokens, cost_usd=cost_usd)
        return done

    # --------------------------------------------------------------------------------------- the commands
    def open_run(
        self,
        *,
        user_id: str,
        conversation_id: str,
        objective: str,
        max_tokens: int | None = None,
        workspace_root: str = "",
        locale: str | None = None,
    ) -> tuple[str, int | None]:
        """Create the ``running`` run of a goal (no turn yet); returns ``(run_id, token ceiling)``. Raises ``GoalError``."""
        ui_locale = locale or self._user_language_prefs(user_id).ui_locale
        text = str(objective or "").strip()
        if not text or len(text) > MAX_OBJECTIVE_CHARS:
            raise GoalError(
                "GOAL_OBJECTIVE_INVALID",
                translate("GOAL_OBJECTIVE_INVALID", locale=ui_locale, max_chars=MAX_OBJECTIVE_CHARS),
                422,
            )
        cap = _valid_cap(max_tokens, default=self.deps.default_max_tokens, locale=ui_locale)
        with _START_LOCK:
            if self._active(conversation_id, user_id) is not None:
                raise GoalError("GOAL_ACTIVE", translate("GOAL_ACTIVE", locale=ui_locale), 409)
            for old in self._goal_runs(conversation_id, user_id):
                if old.state == "interrupted":  # a parked goal is replaced by the new one
                    self._runs.set_run_state(old.run_id, "cancelled", stop_reason="superseded")
            used_in, used_out = self.deps.evidence.usage_total(conversation_id)
            run_id = f"goal-{uuid4().hex[:16]}"
            self._runs.create_run(
                run_id=run_id, user_id=user_id, conversation_id=conversation_id, workspace_root=workspace_root,
                pipeline_id=GOAL_PIPELINE_ID, definition_hash=hash_text("goal:v2"), source="builtin",
                inputs={"objetivo": text, "max_tokens": cap, "usage_baseline": {"input": used_in, "output": used_out}},
            )
        return run_id, cap

    def bind_first_turn(self, run_id: str, turn_id: str, *, objective: str, cap: int | None, user_id: str, locale: str | None = None) -> None:
        """Link the run to the turn that carries the objective and announce the start on it."""
        if not turn_id:
            return
        self._runs.bind_turn(run_id, turn_id)
        ui_locale = locale or self._user_language_prefs(user_id).ui_locale
        self._emit(
            self.deps.load_turn(turn_id),
            pipeline_events.goal_started(
                run_id=run_id, condition=str(objective or "")[:EVENT_OBJECTIVE_CHARS], max_tokens=cap, max_turns=None, locale=ui_locale,
            ),
        )

    def discard(self, run_id: str, reason: str = "send_failed") -> None:
        """The first turn could not be created: the run never ran, so it is cancelled and does not block a new ``/goal``."""
        try:
            self._runs.set_run_state(run_id, "cancelled", stop_reason=reason)
        except PipelineStoreError:
            pass

    def start(
        self,
        *,
        user_id: str,
        conversation_id: str,
        objective: str,
        max_tokens: int | None = None,
        workspace_root: str = "",
        effort: str | None = None,
        locale: str | None = None,
        message: str | None = None,
    ) -> GoalStart:
        """``/goal <objective> [--max-tokens N]``: create the run and send the objective as an ordinary first message.

        The directive (the rules of the goal) is not part of that message: the turn reads it as context
        (``TurnSession._apply_goal_directive``), so the person's bubble is only what they typed.
        When ``message`` is given (e.g. a multi-line prompt ending with a ``/goal`` line), it is sent as the first
        message while ``objective`` stays the goal's declared objective.
        """
        text = str(objective or "").strip()
        run_id, cap = self.open_run(
            user_id=user_id, conversation_id=conversation_id, objective=text, max_tokens=max_tokens,
            workspace_root=workspace_root, locale=locale,
        )
        first_body = str(message or "").strip() or text
        first_message = first_message_for(first_body, locale=locale or self._user_language_prefs(user_id).ui_locale)
        try:
            receipt = self.deps.send(user_id, conversation_id, first_message, f"goal:{run_id}:0", effort=effort)
        except Exception:
            self.discard(run_id)
            raise
        turn_id = str(getattr(receipt, "turn_id", "") or "")
        self.bind_first_turn(run_id, turn_id, objective=text, cap=cap, user_id=user_id, locale=locale)
        return GoalStart(run_id, turn_id, cap)

    def status(self, conversation_id: str, user_id: str | None = None) -> GoalStatus | None:
        runs = self._goal_runs(conversation_id, user_id)
        return self._status(self._view(runs[0])) if runs else None

    def clear(self, conversation_id: str, user_id: str | None = None) -> GoalStatus | None:
        """``/goal clear``: end the goal for good. A turn that is running keeps running; its end will find no goal."""
        run = next((r for r in self._goal_runs(conversation_id, user_id) if r.state in {"running", "interrupted"}), None)
        if run is None:
            return None
        self._runs.set_run_state(run.run_id, "cancelled", stop_reason="cleared")
        view = self._view(run)
        self._emit(self.deps.load_turn(run.turn_id) if run.turn_id else None, self._finished_event(view))
        return self._status(view)

    def resume(
        self,
        *,
        user_id: str,
        conversation_id: str,
        max_tokens: int | None = None,
        effort: str | None = None,
        locale: str | None = None,
    ) -> GoalStatus:
        """``/goal resume``: reopen a parked or stopped goal with a fresh window (allowance and turn count)."""
        ui_locale = locale or self._user_language_prefs(user_id).ui_locale
        if self._active(conversation_id, user_id) is not None:
            raise GoalError("GOAL_ACTIVE", translate("GOAL_ALREADY_ACTIVE", locale=ui_locale), 409)
        runs = self._goal_runs(conversation_id, user_id)
        run = runs[0] if runs else None
        if run is None:
            raise GoalError("GOAL_NOT_FOUND", translate("GOAL_NOT_FOUND", locale=ui_locale), 404)
        if not (run.state == "interrupted" or (run.state in {"failed", "budget_exceeded"} and run.stop_reason in _RESUMABLE_STOPS)):
            raise GoalError("GOAL_NOT_RESUMABLE", translate("GOAL_NOT_RESUMABLE", locale=ui_locale), 409)
        view = self._view(run)
        cap = view.cap if max_tokens is None else _valid_cap(max_tokens, default=None, locale=ui_locale)
        self._runs.set_run_state(run.run_id, "running")
        opened = len(view.resumes) + 1
        self._write_step(
            run.run_id, STEP_RESUME, f"{run.run_id}:resume:{opened}", state="succeeded",
            output={"max_tokens": cap, "spent_before": view.run.used_tokens, "turns_base": len(view.turns)},
        )
        if not self.deps.live_turn(conversation_id):  # a live turn will reach after_turn and continue by itself
            fresh_view = self._view(run)
            last_turn = self.deps.load_turn(run.turn_id) if run.turn_id else None
            self._send_continuation(
                run, fresh_view, last_turn, note="resume", key=f"goal:{run.run_id}:r{opened}", effort=effort,
                user_id=user_id, conversation_id=conversation_id,
            )
        fresh = self._runs.get_run(run.run_id)
        return self._status(self._view(fresh or run))

    def auto_resume_waiting_user(
        self,
        *,
        user_id: str,
        conversation_id: str,
        turn_id: str | None = None,
    ) -> GoalStatus | None:
        """Auto-resume a parked goal (state='interrupted', stop_reason='waiting_user') when the human replies (R-57)."""
        if self._active(conversation_id, user_id) is not None:
            return None
        runs = self._goal_runs(conversation_id, user_id)
        run = runs[0] if runs else None
        if run is None or run.state != "interrupted" or run.stop_reason != "waiting_user":
            return None
        view = self._view(run)
        self._runs.set_run_state(run.run_id, "running")
        opened = len(view.resumes) + 1
        self._write_step(
            run.run_id, STEP_RESUME, f"{run.run_id}:auto-resume:{opened}", state="succeeded",
            output={"max_tokens": view.cap, "spent_before": view.run.used_tokens, "turns_base": len(view.turns), "auto_resumed": True},
        )
        if turn_id:
            self._runs.bind_turn(run.run_id, turn_id)
        fresh = self._runs.get_run(run.run_id)
        return self._status(self._view(fresh or run))

    # ------------------------------------------------------------------- what the agent declares (UpdateGoal)
    def has_active_goal(self, conversation_id: str, user_id: str | None = None) -> bool:
        return self._active(conversation_id, user_id) is not None

    def goal_info(self, conversation_id: str, user_id: str | None = None) -> dict[str, Any] | None:
        """``GetGoal``: what the agent needs to know about its own goal; ``None`` when the conversation has no goal."""
        runs = self._goal_runs(conversation_id, user_id)
        if not runs:
            return None
        view = self._view(runs[0])
        status = self._status(view)
        elapsed = max(0, int((self.deps.now() - view.run.started_at).total_seconds()))
        return {
            "objective": status.objective, "state": status.state, "stop_reason": status.stop_reason,
            "elapsed_seconds": elapsed, "turns": status.turns, "used_tokens": status.used_tokens,
            "max_tokens": status.max_tokens, "remaining_tokens": status.remaining_tokens,
            "last_update": dict(status.last_update) if status.last_update else None,
        }

    def declare_complete(
        self, *, user_id: str, conversation_id: str, turn_id: str, checklist: Any, summary: str = ""
    ) -> Declaration:
        """``UpdateGoal(status="complete")``: accepted only with a checklist whose every item carries concrete evidence."""
        run = self._active(conversation_id, user_id)
        if run is None:
            return Declaration(False, "complete", "no_goal", "This conversation has no running goal; there is nothing to complete.")
        items = _clean_checklist(checklist)
        if not items:
            return Declaration(
                False, "complete", "checklist_required",
                "Refused: `checklist` is empty. List every requirement of the objective as {requirement, evidence} and call "
                "UpdateGoal again once each one has real evidence. The goal keeps running.",
            )
        if len(items) > MAX_CHECKLIST_ITEMS:
            return Declaration(
                False, "complete", "checklist_too_long",
                f"Refused: the checklist has {len(items)} items; the limit is {MAX_CHECKLIST_ITEMS}. Group related requirements "
                "into fewer items, each with its evidence, and call UpdateGoal again. The goal keeps running.",
            )
        unnamed = [str(index) for index, item in enumerate(items, start=1) if not _normalize_blocker(item["requirement"])]
        if unnamed:
            return Declaration(
                False, "complete", "requirement_required",
                f"Refused: checklist items {', '.join(unnamed[:8])} have no requirement. Each item names one requirement of the "
                "objective and the evidence that it is met. The goal keeps running.",
            )
        missing = [item["requirement"] for item in items if _weak_evidence(item["evidence"], item["requirement"])]
        if missing:
            listed = "; ".join(text[:120] for text in missing[:8])
            return Declaration(
                False, "complete", "evidence_required",
                f"Refused: these checklist items have no real evidence: {listed}. Evidence is a concrete fact you verified now "
                "(a file path, a command and its result, a test output), not a placeholder or the requirement repeated. Verify "
                "them, then call UpdateGoal again. The goal keeps running.",
            )
        self._write_step(
            run.run_id, STEP_CONCLUDE, f"{run.run_id}:conclude:{turn_id}", state="succeeded",
            output={"status": "complete", "turn_id": turn_id, "summary": str(summary or "").strip()[:MAX_CHECKLIST_TEXT_CHARS], "checklist": items},
        )
        self._stop(self._view(run), self.deps.load_turn(turn_id) if turn_id else None, "succeeded", "done")
        return Declaration(True, "complete", "accepted", "Goal marked as complete. Give the person a short closing summary.")

    def declare_blocked(
        self, *, user_id: str, conversation_id: str, turn_id: str, blocker: str, summary: str = ""
    ) -> Declaration:
        """``UpdateGoal(status="blocked")``: accepted only when the same blocker was declared in 3 consecutive goal turns."""
        run = self._active(conversation_id, user_id)
        if run is None:
            return Declaration(False, "blocked", "no_goal", "This conversation has no running goal.")
        text = _visible(blocker)[:MAX_CHECKLIST_TEXT_CHARS]
        normalized = _normalize_blocker(text)
        if not normalized:
            return Declaration(
                False, "blocked", "blocker_required",
                "Refused: `blocker` is required: say precisely what stops you and what only the person can provide. The goal keeps running.",
            )
        view = self._view(run)
        if not any(_out(row).get("turn_id") == turn_id and _out(row).get("normalized") == normalized for row in view.blocks):
            self._write_step(
                run.run_id, STEP_BLOCK, f"{run.run_id}:block:{turn_id}:{hash_text(normalized)[:12]}", state="succeeded",
                output={
                    "status": "blocked", "turn_id": turn_id, "blocker": text, "normalized": normalized,
                    "summary": str(summary or "").strip()[:MAX_CHECKLIST_TEXT_CHARS],
                },
            )
            view = self._view(run)
        streak = _blocker_streak(view, turn_id, normalized)
        if streak < BLOCK_TURNS_TO_ACCEPT:
            return Declaration(
                False, "blocked", "recorded",
                f"Blocker recorded ({streak} of {BLOCK_TURNS_TO_ACCEPT}); the goal is NOT stopped. Keep working around it with a "
                "different approach and do the part of the objective that does not depend on it. If it still blocks you after "
                "that, call UpdateGoal(status=\"blocked\") again in your next turn with exactly the same `blocker` text, word for "
                "word: a reworded blocker counts as a new one and starts over.",
                streak,
            )
        self._stop(self._view(run), self.deps.load_turn(turn_id) if turn_id else None, "failed", "blocked")
        return Declaration(True, "blocked", "accepted", "Blocker accepted: the goal is stopped and the person was notified. Explain it in your answer.", streak)

    # ------------------------------------------------------------------------------------------ the hook
    def after_turn(self, turn: Mapping[str, Any], result_state: str) -> str:
        """Called once per ended turn by the worker; returns a short label of what it did (for logs and tests)."""
        if turn.get("turn_kind") in SKIPPED_TURN_KINDS:
            return self._after_skipped(turn)
        run = self._active(str(turn["conversation_id"]))
        if run is None:
            return "no_goal"
        self._cancel_nudges(run)  # a nudge the ended turn never read is stale: it must not hold the goal back
        code = str(turn.get("error_code") or "").strip()
        turn_id = str(turn.get("turn_id") or "")
        if result_state == "cancelled":
            if turn_id == str(run.turn_id or "") and self._view(run).yielded(turn_id):
                # "Send now": the person's text goes first and the goal continues when that turn ends (or the tick does).
                return "deferred"
            if turn_id != str(run.turn_id or ""):
                # Not the goal's turn (the person's own turn, stopped while the goal waited for it): the goal goes on.
                return self._resume_deferred(run, turn)
        if result_state in COMPLETED_STATES:
            return self._after_completed(run, turn)
        if result_state == "waiting_user" and code == SAFETY_ROUNDS_CODE:
            return self._after_completed(run, turn)  # the tool-round ceiling is not a question: carry on, do not wait
        if result_state == "failed":
            return self._after_failed(run, turn, code)
        return self._park(run, turn, result_state)

    def _after_skipped(self, turn: Mapping[str, Any]) -> str:
        """A ``/compact``, ``!shell`` or ``/pipeline`` turn ended. If the goal's own turn had deferred to it, continue now.

        Without this the goal would wait for the tick and come back with a false "Orin restarted" notice.
        """
        run = self._active(str(turn["conversation_id"]))
        if run is None:
            return "ignored"
        return self._resume_deferred(run, turn)

    def _resume_deferred(self, run: RunRecord, turn: Mapping[str, Any]) -> str:
        """Another turn ended: if the goal's own turn had given way to it and nothing else waits, continue the goal now."""
        if self.deps.evidence.has_pending_work(turn):
            return "ignored"
        view = self._view(run)
        bound = self.deps.load_turn(run.turn_id) if run.turn_id else None
        if view.pending_retry is not None or not self._deferred(view, bound):
            return "ignored"
        return self._after_completed(run, bound)  # type: ignore[arg-type]

    @staticmethod
    def _deferred(view: _View, bound: Mapping[str, Any] | None) -> bool:
        """The goal's last turn gave way and was never counted: it completed with the person's text waiting (or a
        skipped turn), or "send now" cancelled it so the person's text could go first."""
        if bound is None:
            return False
        turn_id = str(bound.get("turn_id") or "")
        state = str(bound.get("state") or "")
        if state not in COMPLETED_STATES and not (state == "cancelled" and view.yielded(turn_id)):
            return False
        return not any(_out(row).get("turn_id") == turn_id for row in view.turns)

    def _cancel_nudges(self, run: RunRecord) -> None:
        try:
            self.deps.cancel_nudges(run.conversation_id, run.user_id)
        except Exception:  # noqa: BLE001 - a stale nudge is cleaned again by the next end of turn
            logger.debug("could not drop the goal nudges of %s", run.run_id, exc_info=True)

    def on_cancel(
        self, conversation_id: str, user_id: str, cancelled_turn_ids: Sequence[str], *, keep_subagents: bool = False
    ) -> str:
        """A cancel reached the conversation; only ``/goal clear`` and the Stop button end a goal (D4).

        * Stop (no ``keep_subagents``) that hits the goal's turn, or that found no live turn at all: the goal stops now.
        * "Send now" (``keep_subagents``) that hits the goal's turn: the goal gives way, the person's text goes first and
          the goal continues when that turn ends (the tick continues it after ``HEAL_GRACE`` if the person sends nothing).
        * Stop that reached only ``/compact``, ``!shell`` or ``/pipeline`` turns: the goal goes on. Any other Stop, the
          person's own turn included (the goal was waiting for it), ends the goal (D4).
        * "Send now" that does not hit the goal's turn: nothing to record.
        """
        run = self._active(conversation_id, user_id)
        if run is None:
            return "no_goal"
        bound = str(run.turn_id or "")
        cancelled = {str(turn_id) for turn_id in cancelled_turn_ids}
        hit = not bound or bound.startswith(_CLAIM_PREFIX) or bound in cancelled
        if keep_subagents:
            if not hit or not bound or bound.startswith(_CLAIM_PREFIX):
                return "ignored"
            self._cancel_nudges(run)
            self._write_step(
                run.run_id, STEP_YIELD, f"{run.run_id}:yield:{bound}", state="succeeded",
                output={"turn_id": bound, "at": self.deps.now().isoformat()},
            )
            return "yielded"
        if cancelled and all(self._skipped_turn(turn_id) for turn_id in cancelled):
            return "ignored"
        self.stop_on_cancel(conversation_id, user_id)
        return "stopped"

    def _skipped_turn(self, turn_id: str) -> bool:
        """A ``/compact``, ``!shell`` or ``/pipeline`` turn; an unknown turn counts as a real one (Stop wins when in doubt)."""
        try:
            turn = self.deps.load_turn(turn_id)
        except Exception:  # noqa: BLE001 - unreadable: treat it as a real turn, the Stop button must stop
            return False
        return turn is not None and str(turn.get("turn_kind") or "") in SKIPPED_TURN_KINDS

    def stop_on_cancel(self, conversation_id: str, user_id: str) -> GoalStatus | None:
        """The Stop button: the running goal stops now (``interrupted``/``turn_cancelled``, resumable with ``/goal resume``)."""
        run = self._active(conversation_id, user_id)
        if run is None:
            return None
        self._cancel_nudges(run)
        self._runs.set_run_state(run.run_id, "interrupted", stop_reason="turn_cancelled")
        view = self._view(run)
        self._emit(self.deps.load_turn(run.turn_id) if run.turn_id else None, self._finished_event(view))
        return self._status(view)

    def end_for_deleted_conversation(self, conversation_id: str, user_id: str) -> int:
        """The conversation was deleted: its goals (running or parked) end for good, with nobody to notify."""
        ended = 0
        for run in self._goal_runs(conversation_id, user_id):
            if run.state in {"running", "interrupted"}:
                self._runs.set_run_state(run.run_id, "cancelled", stop_reason="conversation_deleted")
                ended += 1
        return ended

    def _after_completed(self, run: RunRecord, turn: Mapping[str, Any]) -> str:
        if self.deps.evidence.has_pending_work(turn):
            return "deferred"  # the person has priority: the next turn that ends continues the goal instead
        evidence = self.deps.evidence.turn_evidence(turn)
        view = self._record_turn(self._view(run), turn, evidence)
        if view.cap is not None and view.spent >= view.cap:
            return self._stop(view, turn, "budget_exceeded", "budget")
        return self._send_continuation(
            run, view, turn, note=None if evidence.made_progress else "no_tools",
            key=f"goal:{run.run_id}:{len(view.turns)}:{len(view.retries)}", effort=_effort_of(turn),
            user_id=str(turn["user_id"]), conversation_id=str(turn["conversation_id"]),
        )

    def _after_failed(self, run: RunRecord, turn: Mapping[str, Any], code: str) -> str:
        view = self._view(run)
        turn_id = str(turn["turn_id"])
        if view.retries and _out(view.retries[-1]).get("turn_id") == turn_id:
            return "retry_scheduled"  # the same hook delivered twice
        failure = classify(code, str(turn.get("error_message") or ""), now=self.deps.now())
        if failure.kind == "fatal":
            return self._park_with(run, turn, "unrecoverable", "goal.notify.unrecoverable", code=code or "?")
        return self._schedule_retry(run, view, turn, failure)

    def _schedule_retry(self, run: RunRecord, view: _View, turn: Mapping[str, Any] | None, failure: Failure) -> str:
        """Keep the goal ``running`` and write when the next attempt is due; the worker's tick sends it."""
        now = self.deps.now()
        epoch = len(view.turns)
        previous = [row for row in view.retries if _out(row).get("after_turns") == epoch and _out(row).get("kind") == "backoff"]
        attempt = len(previous) + 1
        kind = "quota" if failure.kind == "quota" else "backoff"
        if kind == "backoff":
            if attempt >= MAX_CONSECUTIVE_FAILURES:
                return self._park_with(run, turn, "retry_exhausted", "goal.notify.retry_exhausted", attempts=attempt)
            due = now + backoff(attempt)
        else:
            due = quota_wait_until(failure, now=now, from_quota_module=self._quota_reset(turn))
        first_quota = kind == "quota" and not any(_out(row).get("kind") == "quota" and _out(row).get("after_turns") == epoch for row in view.retries)
        self._write_step(
            run.run_id, STEP_RETRY, f"{run.run_id}:retry:{len(view.retries) + 1}", state="succeeded",
            output={
                "kind": kind, "error_code": failure.code, "attempt": attempt, "next_attempt_at": due.isoformat(),
                "turn_id": str((turn or {}).get("turn_id") or ""), "after_turns": epoch,
            },
        )
        self._emit(turn, pipeline_events.goal_retry_scheduled(
            run_id=run.run_id, kind=kind, error_code=failure.code, attempt=attempt, next_attempt_at=due.isoformat(),
            at=_clock(due), locale=self._user_language_prefs(run.user_id).ui_locale,
        ))
        if first_quota:
            self._notify(turn, run.user_id, "goal.notify.quota_wait", discord=True, at=_clock(due), objective=view.objective)
        return "quota_wait" if kind == "quota" else "retry_scheduled"

    def _quota_reset(self, turn: Mapping[str, Any] | None) -> datetime | None:
        if turn is None:
            return None
        try:
            return self.deps.quota_reset(turn)
        except Exception:  # noqa: BLE001 - the quota module is advice; without it the wait is the default 30 minutes
            logger.debug("could not read the quota reset", exc_info=True)
            return None

    # ------------------------------------------------------------------------------------------- pieces
    def _record_turn(self, view: _View, turn: Mapping[str, Any], evidence: TurnEvidence) -> _View:
        turn_id = str(turn["turn_id"])
        if view.turns and _out(view.turns[-1]).get("turn_id") == turn_id:
            return view  # the same hook delivered twice
        now_in, now_out = self.deps.evidence.usage_total(str(turn["conversation_id"]))
        before = (_out(view.turns[-1]).get("usage_total") or {}) if view.turns else (view.run.inputs.get("usage_baseline") or {})
        delta_in = max(0, now_in - int(before.get("input") or 0))
        delta_out = max(0, now_out - int(before.get("output") or 0))
        self._write_step(
            view.run.run_id, STEP_TURN, f"{view.run.run_id}:turn:{turn_id}", state="succeeded", input_tokens=delta_in,
            output_tokens=delta_out,
            output={
                "turn_id": turn_id, "turn_index": len(view.turns) + 1, "tool_calls": evidence.tool_calls,
                "files_changed": evidence.files_changed, "usage_total": {"input": now_in, "output": now_out},
            },
        )
        return self._view(view.run)

    def _send_continuation(
        self, run: RunRecord, view: _View, turn: Mapping[str, Any] | None, *, note: str | None, key: str,
        effort: str | None, user_id: str, conversation_id: str, error_code: str = "",
    ) -> str:
        """Send the next message of the goal (an internal one) and bind the run to the turn it creates."""
        locale, language = self._voice(user_id, turn)
        elapsed = max(0.0, (self.deps.now() - view.run.started_at).total_seconds())
        message = continuation_message(
            locale=locale, objective=view.objective, index=len(view.turns), elapsed_seconds=elapsed,
            note=note, error_code=error_code, language=language,  # type: ignore[arg-type]
        )
        try:
            receipt = self.deps.send(user_id, conversation_id, message[:16000], key, effort=effort)
        except Exception as error:  # noqa: BLE001 - never lose the goal because a send failed: retry it like any transient failure
            if _conversation_missing(error):
                # Nothing can ever continue a goal whose conversation is gone: end it instead of retrying for hours.
                self._runs.set_run_state(run.run_id, "cancelled", stop_reason="conversation_deleted")
                return "conversation_missing"
            logger.exception("goal %s: could not send the continuation", run.run_id)
            try:
                self._schedule_retry(run, self._view(run), turn, Failure("transient", "send_failed"))
            except PipelineStoreError:
                pass
            return "send_failed"
        turn_id = str(getattr(receipt, "turn_id", "") or "")
        if turn_id:
            self._runs.bind_turn(run.run_id, turn_id)
        pending = view.pending_retry
        if pending is not None:
            self._write_step(
                run.run_id, STEP_RETRY_SENT, f"{run.run_id}:retry-sent:{pending['attempt_id']}", state="succeeded",
                output={"for": pending["attempt_id"], "turn_id": turn_id},
            )
        fresh = self._runs.get_run(run.run_id)
        self._emit(turn, pipeline_events.goal_continued(
            run_id=run.run_id, turn_index=len(view.turns), used_tokens=fresh.used_tokens if fresh else 0,
            locale=self._user_language_prefs(user_id).ui_locale, note=note,
        ))
        return "continued"

    def _emit_pulse_goal_finished(self, run: RunRecord, view: _View, *, status: str, reason: str | None = None) -> None:
        engine = getattr(self._runs, "engine", None) or getattr(self._runs, "_engine", None)
        if engine is None:
            return
        try:
            from agentos.pulse.task_events import emit_pulse_task_finished

            emit_pulse_task_finished(
                engine,
                user_id=run.user_id,
                source="goal",
                title=str(view.objective or run.run_id)[:140],
                status=status,
                conversation_id=run.conversation_id,
                goal_id=run.run_id,
                error=reason if status in {"failed", "interrupted"} else None,
                result_text=view.last_update or None,
            )
        except Exception:
            logger.debug("could not emit pulse.task.finished for goal %s", run.run_id, exc_info=True)

    def _park(self, run: RunRecord, turn: Mapping[str, Any] | None, result_state: str) -> str:
        reason = _PARKED_REASONS.get(result_state, "turn_failed")
        self._cancel_nudges(run)
        self._runs.set_run_state(run.run_id, "interrupted", stop_reason=reason)
        view = self._view(run)
        self._emit(turn, self._finished_event(view))
        self._emit_pulse_goal_finished(run, view, status="interrupted", reason=reason)
        return "parked"

    def _park_with(self, run: RunRecord, turn: Mapping[str, Any] | None, reason: str, notify_key: str, **params: Any) -> str:
        """Stop with a notice the person must read: the goal is ``interrupted`` and resumable."""
        view = self._view(run)
        self._cancel_nudges(run)
        self._runs.set_run_state(run.run_id, "interrupted", stop_reason=reason)
        fresh_view = self._view(run)
        self._emit(turn, self._finished_event(fresh_view))
        self._notify(turn, run.user_id, notify_key, discord=True, objective=view.objective, **params)
        self._emit_pulse_goal_finished(run, fresh_view, status="interrupted", reason=reason)
        return reason

    def _stop(self, view: _View, turn: Mapping[str, Any] | None, state: str, reason: str) -> str:
        self._runs.set_run_state(view.run.run_id, state, stop_reason=reason)
        if state == "succeeded":
            engine = getattr(self._runs, "engine", None) or getattr(self._runs, "_engine", None)
            if engine is not None:
                try:
                    from agentos.scheduler.scheduled_chats import ScheduledChatService

                    ScheduledChatService(engine).pause_for_completed_goal(view.run.run_id, user_id=view.run.user_id)
                except Exception:  # noqa: BLE001 - pausing linked schedules must never fail goal completion
                    logger.warning("could not pause schedules linked to goal %s", view.run.run_id, exc_info=True)
        fresh_view = self._view(view.run)
        self._emit(turn, self._finished_event(fresh_view))
        if reason in {"done", "blocked", "budget"}:
            self._notify(turn, view.run.user_id, f"goal.notify.{reason}", discord=reason != "done", objective=view.objective)
        self._emit_pulse_goal_finished(view.run, fresh_view, status=state, reason=reason)
        return reason

    def _finished_event(self, view: _View) -> PipelineEvent:
        prefs = self._user_language_prefs(view.run.user_id)
        return pipeline_events.goal_finished(
            run_id=view.run.run_id, state=view.run.state, stop_reason=view.run.stop_reason, turns=len(view.turns),
            used_tokens=view.run.used_tokens, locale=prefs.ui_locale,
        )

    def _status(self, view: _View) -> GoalStatus:
        run = view.run
        retry = view.pending_retry if run.state == "running" else None
        return GoalStatus(
            run_id=run.run_id, state=run.state, stop_reason=run.stop_reason, objective=view.objective, max_tokens=view.cap,
            used_tokens=run.used_tokens, window_used_tokens=view.spent, turns=len(view.turns),
            window_turns=len(view.window_turns),
            resumable=run.state == "interrupted" or (run.state in {"failed", "budget_exceeded"} and run.stop_reason in _RESUMABLE_STOPS),
            started_at=run.started_at.isoformat(), finished_at=_iso(run.finished_at), last_update=view.last_update,
            next_attempt=(
                {key: retry.get(key) for key in ("kind", "error_code", "attempt", "next_attempt_at")} if retry is not None else None
            ),
            idle_nudges=len(view.nudges),
        )

    # ------------------------------------------------------------------ the tick: self-heal and the idle watch
    def heal(self) -> list[str]:
        """One pass of the worker's recovery tick over every running goal; never raises (a bad goal does not stop the others).

        * a scheduled retry that is due is sent;
        * a goal with no live turn, no scheduled retry and no text of the person waiting for ``HEAL_GRACE`` is picked up
          again (a lost turn, a restart of Orin, a hook that never ran);
        * a goal whose live turn has been silent for ``goal.idleNudgeMinutes`` is nudged and the person is told.
        """
        with _HEAL_LOCK:
            return self._heal_all()

    def _heal_all(self) -> list[str]:
        actions: list[str] = []
        self._release_leftover_claims()
        try:
            runs = self._runs.list_running(GOAL_PIPELINE_ID)
        except Exception:  # noqa: BLE001 - the tick must never break the worker's loop
            logger.exception("could not list the running goals")
            return actions
        for run in runs:
            try:
                action = self._heal_one(run)
            except Exception:  # noqa: BLE001
                logger.exception("goal %s: the tick failed", run.run_id)
                continue
            if action:
                actions.append(f"{run.run_id}:{action}")
        return actions

    def _heal_one(self, run: RunRecord) -> str | None:
        now = self.deps.now()
        conversation_id = run.conversation_id
        live = self.deps.live_turn_row(conversation_id)
        if live is not None:
            return self._watch_idle(run, live, now)
        if self.deps.live_turn(conversation_id):
            return None  # a turn is waiting its turn
        if str(run.turn_id or "").startswith(_CLAIM_PREFIX):
            reclaimed = self._take_back_stale_claim(run, now)
            if reclaimed is None:
                return None  # another tick owns this goal right now
            run = reclaimed
            if run.state != "running":
                return None
        ended = self.deps.last_turn_end(conversation_id) or run.started_at
        view = self._view(run)
        last_turn = self.deps.load_turn(run.turn_id) if run.turn_id else None
        last_state = str((last_turn or {}).get("state") or "")
        yielded = last_state == "cancelled" and view.yielded(str(run.turn_id or ""))
        if (
            last_state in {"cancelled", "waiting_user"}
            and str((last_turn or {}).get("error_code") or "") != SAFETY_ROUNDS_CODE
            and not yielded
        ):
            # The person pressed Stop, or the agent asked a question: a stop, never a lost turn (the hook may be late).
            # Checked before the queue: text written before a question must not answer it on its own.
            return self._park(run, last_turn, last_state)
        if self.deps.queued_input(conversation_id, run.user_id):
            # The person's text goes first. Nobody promotes it after a failed or cancelled turn, so once the conversation
            # has been quiet for the grace period it becomes the next turn; the goal continues when that turn ends.
            if now - ended < HEAL_GRACE:
                return None
            return self._claimed(run, lambda: "queue_promoted" if self.deps.promote_queue(conversation_id, run.user_id) else None)
        return self._claimed(run, lambda: self._heal_send(run, view, last_turn, now, ended))

    def _claimed(self, run: RunRecord, act: Callable[[], str | None]) -> str | None:
        """Run ``act`` only if this tick wins the run (compare-and-set on its turn_id) and no turn came alive meanwhile.

        Two ticks (two workers, or a tick racing a hook) would otherwise both see "no live turn" and both send a turn.
        The claim is replaced by the new turn's id when ``act`` sends one, and released otherwise.
        """
        previous = run.turn_id
        token = _claim_token(previous, self.deps.now())
        if not self._runs.claim_turn(run.run_id, previous, token):
            return None
        try:
            if self.deps.live_turn(run.conversation_id):
                return None
            fresh = self._runs.get_run(run.run_id)
            if fresh is None or fresh.state != "running":
                return None
            return act()
        finally:
            self._release_claim(run.run_id, token, previous)  # no-op when act() bound a new turn

    def _release_claim(self, run_id: str, token: str, previous: str | None) -> None:
        """Give the run its turn_id back; tried twice now, then at every tick until it works (or the claim goes stale)."""
        for attempt in (1, 2):
            try:
                self._runs.claim_turn(run_id, token, previous)
                return
            except Exception:  # noqa: BLE001 - a busy database must not leave the goal claimed for good
                logger.warning("goal %s: could not release the tick's claim (attempt %s)", run_id, attempt, exc_info=True)
        _UNRELEASED_CLAIMS[token] = (run_id, previous)

    def _release_leftover_claims(self) -> None:
        for token, (run_id, previous) in list(_UNRELEASED_CLAIMS.items()):
            try:
                self._runs.claim_turn(run_id, token, previous)
            except Exception:  # noqa: BLE001 - still busy: the next tick tries again
                logger.debug("goal %s: the claim is still not released", run_id, exc_info=True)
                continue
            _UNRELEASED_CLAIMS.pop(token, None)

    def _take_back_stale_claim(self, run: RunRecord, now: datetime) -> RunRecord | None:
        """A claim whose tick died (or that is older than ``CLAIM_TTL``): restore the turn_id it replaced and go on.

        Returns the run as it is after the take-back, or ``None`` while the claim is fresh (its owner is working) or when
        another tick took it back first.
        """
        token = str(run.turn_id or "")
        taken, previous = _parse_claim(token)
        # A claim dated more than CLAIM_TTL ahead (the clock went back after a crash) is stale too, or it never expires.
        if taken is not None and abs(now - taken) < CLAIM_TTL:
            return None
        if not self._runs.claim_turn(run.run_id, token, previous):
            return None
        logger.warning("goal %s: took back a stale claim of the tick (%s)", run.run_id, token)
        _UNRELEASED_CLAIMS.pop(token, None)
        return self._runs.get_run(run.run_id)

    def _heal_send(
        self, run: RunRecord, view: _View, last_turn: Mapping[str, Any] | None, now: datetime, ended: datetime
    ) -> str | None:
        conversation_id = run.conversation_id
        retry = view.pending_retry
        if retry is not None:
            due = _parse_time(retry.get("next_attempt_at"))
            if due is not None and now < due:
                return None
            note = "retry" if retry.get("kind") != "quota" else None
            key = f"goal:{run.run_id}:h{int(now.timestamp())}"
            sent = self._send_continuation(
                run, view, last_turn, note=note, key=key, effort=_effort_of(last_turn), user_id=run.user_id,
                conversation_id=conversation_id, error_code=str(retry.get("error_code") or ""),
            )
            return "retry_sent" if sent == "continued" else sent
        if now - ended < HEAL_GRACE or now - view.run.started_at < HEAL_GRACE:
            return None
        if self._deferred(view, last_turn):
            # The goal's turn ended well but gave way to other work that has finished since: continue, nothing was lost.
            return self._after_completed(run, last_turn)  # type: ignore[arg-type]
        key = f"goal:{run.run_id}:h{int(now.timestamp())}"
        sent = self._send_continuation(
            run, view, last_turn, note="recovered", key=key, effort=_effort_of(last_turn), user_id=run.user_id,
            conversation_id=conversation_id,
        )
        if sent == "continued":
            self._notify(last_turn, run.user_id, "goal.notify.recovered", discord=True, objective=view.objective)
            return "recovered"
        return sent

    def _watch_idle(self, run: RunRecord, live: Mapping[str, Any], now: datetime) -> str | None:
        """A live turn of a running goal that has done nothing for N minutes gets a nudge, and the person is told."""
        if live.get("turn_kind") in SKIPPED_TURN_KINDS:
            return None
        idle = self.deps.idleness(live)
        if idle is None or idle.tool_in_flight or idle.input_pending or idle.subagent_running:
            return None
        minutes = max(2, int(self.deps.idle_minutes()))
        window = timedelta(minutes=minutes)
        if now - idle.last_activity < window:
            return None
        view = self._view(run)
        last = _out(view.nudges[-1]) if view.nudges else {}
        last_at = _parse_time(last.get("at"))
        if last_at is not None and now - last_at < window:
            return None  # at most one nudge per window
        streak = int(last.get("streak") or 0) if last_at is not None and idle.last_activity <= last_at else 0
        user_id = str(live.get("user_id") or run.user_id)
        quiet = int((now - idle.last_activity).total_seconds() // 60)
        prefs = self._user_language_prefs(user_id)
        if streak >= MAX_NUDGES_IN_A_ROW:
            if last.get("injected") is False:
                return None  # the person was already told once; nothing more until the turn shows signs of life
            self._write_step(
                run.run_id, STEP_NUDGE, f"{run.run_id}:nudge:{len(view.nudges) + 1}", state="succeeded",
                output={"turn_id": str(live["turn_id"]), "at": now.isoformat(), "streak": streak, "minutes": quiet, "injected": False},
            )
            self._notify(live, user_id, "goal.notify.idle_stuck", discord=True, nudges=streak, minutes=quiet, objective=view.objective)
            return "idle_notified"
        locale, language = self._voice(user_id, live)
        text = nudge_message(locale=locale, minutes=quiet, language=language)
        self.deps.nudge(user_id, run.conversation_id, text, f"goal-nudge:{run.run_id}:{len(view.nudges) + 1}")
        self._write_step(
            run.run_id, STEP_NUDGE, f"{run.run_id}:nudge:{len(view.nudges) + 1}", state="succeeded",
            output={"turn_id": str(live["turn_id"]), "at": now.isoformat(), "streak": streak + 1, "minutes": quiet, "injected": True},
        )
        self._emit(live, pipeline_events.goal_idle_nudged(run_id=run.run_id, minutes=quiet, nudges=streak + 1, locale=prefs.ui_locale))
        self._notify(live, user_id, "goal.notify.idle_nudge", discord=True, minutes=quiet, objective=view.objective)
        return "nudged"

    # ------------------------------------------------------------------------------------------ factory
    @classmethod
    def from_store(
        cls, store: Any, *, context: AfterTurnContext | None = None, user_id: str | None = None
    ) -> GoalController:
        """Wire the controller to a chat store (API commands, tools, the worker's hook and tick).

        ``context`` and ``user_id`` are accepted for the callers that still pass them: no model call is made here anymore.
        """
        from agentos.settings.keys_pipelines import DEFAULT_GOAL_IDLE_NUDGE_MINUTES, DEFAULT_GOAL_MAX_TOKENS

        evidence = StoreGoalEvidence(store)

        def send(uid: str, conversation_id: str, message: str, key: str, *, effort: str | None = None) -> Any:
            from agentos.conversations.chat import ChatApplication

            return ChatApplication(store).send(uid, conversation_id, message, key, effort=effort)

        def emit(turn: Mapping[str, Any], event: PipelineEvent) -> None:
            store._activity(dict(turn), event.type, event.summary, dict(event.payload))

        def quota_reset(turn: Mapping[str, Any]) -> datetime | None:
            from agentos.persistence.postgres.quota import QuotaSnapshotStore
            from agentos.quota.service import QuotaService

            status = QuotaService(QuotaSnapshotStore(store._engine)).status_for(
                str(turn.get("user_id") or ""), str(turn.get("provider") or ""), str(turn.get("model_id") or "") or None
            )
            return status.resets_at

        def nudge(uid: str, conversation_id: str, text: str, key: str) -> None:
            store.enqueue_input(user_id=uid, conversation_id=conversation_id, content=text, idempotency_key=key, origin="goal")

        def idle_minutes() -> int:
            try:
                from agentos.settings.loader import load_effective_settings
                from agentos.settings.registry import resolve

                value = resolve(load_effective_settings(None), "goal.idleNudgeMinutes").value
                return max(2, int(value))
            except Exception:  # noqa: BLE001 - the default is 10 minutes
                return DEFAULT_GOAL_IDLE_NUDGE_MINUTES

        def discord(uid: str, text: str) -> None:
            from agentos.discord.notify_user import send_discord_notice

            send_discord_notice(store._engine, uid, text)

        return cls(GoalDeps(
            runs=PipelineStore(store._engine), evidence=evidence, send=send, emit=emit,
            default_max_tokens=DEFAULT_GOAL_MAX_TOKENS, live_turn=evidence.live_turn, load_turn=evidence.turn_row,
            quota_reset=quota_reset, queued_input=evidence.queued_input, last_turn_end=evidence.last_turn_end,
            live_turn_row=evidence.live_turn_row, idleness=evidence.idleness, nudge=nudge, idle_minutes=idle_minutes,
            discord=discord, cancel_nudges=evidence.cancel_nudges, promote_queue=evidence.promote_queue,
        ))


def goal_turn_context(store: Any, turn: Mapping[str, Any]) -> str | None:
    """The start directive for a turn of a conversation whose goal is running; ``None`` when there is nothing to add.

    The continuations the goal sends carry the directive in their own text (key ``goal:<run>:<n>``), so only the first
    turn (``goal:<run>:0``, or the turn created together with the goal) and the turns the person writes read it here.
    """
    if getattr(store, "_engine", None) is None or turn.get("turn_kind") in SKIPPED_TURN_KINDS:
        return None
    key = str(turn.get("idempotency_key") or "")
    if key.startswith("goal:") and not re.fullmatch(r"goal:[^:]+:0", key):
        return None  # a continuation (``goal:<run>:<turns>:<retries>``, ``goal:<run>:r<n>``, ``goal:<run>:h<n>``)
    controller = GoalController.from_store(store)
    run = controller._active(str(turn.get("conversation_id") or ""), str(turn.get("user_id") or "") or None)
    if run is None:
        return None
    locale, language = controller._voice(run.user_id, turn)
    return start_directive(locale=locale, objective=str(run.inputs.get("objetivo") or ""), language=language)


def goal_is_running(store: Any, turn: Mapping[str, Any]) -> bool:
    """Whether the turn's conversation has a ``/goal`` running, continuations included."""
    if getattr(store, "_engine", None) is None:
        return False
    controller = GoalController.from_store(store)
    return controller._active(str(turn.get("conversation_id") or ""), str(turn.get("user_id") or "") or None) is not None


def after_turn_handler(store: Any, turn: Mapping[str, Any], result_state: str, context: AfterTurnContext) -> None:
    """The handler ``after_turn.py`` registers: ``/goal`` continuation. A store without an engine has no goals."""
    if getattr(store, "_engine", None) is None:
        return
    GoalController.from_store(store, context=context).after_turn(turn, result_state)


__all__ = [
    "GOAL_PIPELINE_ID",
    "GoalController",
    "GoalDeps",
    "GoalError",
    "GoalEvidence",
    "GoalStart",
    "GoalStatus",
    "Idleness",
    "StoreGoalEvidence",
    "TurnEvidence",
    "after_turn_handler",
    "goal_turn_context",
]
