"""Bounded relevance & receptivity learning for Pulse (strictly never modifies autonomy or permissions)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
import json
import uuid

from sqlalchemy import insert, select, update
from sqlalchemy.engine import Engine

from agentos.persistence.postgres.schema import (
    pulse_feedback_signals,
    pulse_initiatives,
    pulse_instances,
    pulse_preference_weights,
)

from .models import (
    PulseFeedbackSignal,
    PulseNotFoundError,
    PulseValidationError,
    VALID_FEEDBACK_SIGNALS,
)

_SIGNAL_TARGETS: dict[str, float] = {
    "approve": 1.0,
    "helpful": 0.85,
    "conversational": 0.25,
    "snooze": -0.25,
    "cancel": -0.50,
    "too_frequent": -0.65,
    "not_relevant": -0.85,
    "reject": -0.95,
}

_EMA_ALPHA = 0.35
_WEIGHT_MIN = -1.0
_WEIGHT_MAX = 1.0


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _db_dt(engine: Engine, value: datetime) -> datetime:
    utc_val = _utcnow(value)
    return utc_val.replace(tzinfo=None) if engine.dialect.name == "sqlite" else utc_val


def _normalize_tags(topic_tags: Sequence[str]) -> tuple[str, ...]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in topic_tags:
        tag = " ".join(str(raw or "").strip().lower().split())[:80]
        if tag and tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
    return tuple(cleaned)


class PulseFeedbackService:
    """Records user feedback signals and updates clamped EMA topic weights.

    Security invariant: this service ONLY adjusts relevance/receptivity weights in
    ``pulse_preference_weights`` — it NEVER changes ``pulse_instances.autonomy_level``
    and NEVER interacts with ``PermissionEngine``.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def record_feedback(
        self,
        user_id: str,
        pulse_id: str,
        signal_kind: str,
        *,
        initiative_id: str | None = None,
        topic_tags: Sequence[str] = (),
        note: str | None = None,
        now: datetime | None = None,
    ) -> PulseFeedbackSignal:
        uid = str(user_id or "").strip()
        if not uid:
            raise PulseValidationError("user_id must not be empty")
        clean_signal = str(signal_kind or "").strip().lower()
        if clean_signal not in VALID_FEEDBACK_SIGNALS:
            raise PulseValidationError(f"Invalid feedback signal_kind: {signal_kind!r}")

        tags = _normalize_tags(topic_tags)
        clean_note = str(note).strip()[:1000] if note is not None and str(note).strip() else None
        utc_now = _utcnow(now)
        now_db = _db_dt(self._engine, utc_now)
        signal_id = f"sig_{uuid.uuid4().hex[:20]}"
        target = _SIGNAL_TARGETS[clean_signal]

        with self._engine.begin() as conn:
            pulse_row = conn.execute(
                select(pulse_instances.c.pulse_id).where(
                    pulse_instances.c.pulse_id == pulse_id,
                    pulse_instances.c.user_id == uid,
                )
            ).scalar()
            if pulse_row is None:
                raise PulseNotFoundError(f"Pulse not found: {pulse_id}")

            resolved_initiative_id: str | None = None
            inferred_tags: list[str] = list(tags)
            if initiative_id is not None and str(initiative_id).strip():
                init_row = (
                    conn.execute(
                        select(
                            pulse_initiatives.c.initiative_id,
                            pulse_initiatives.c.topic_tags_json,
                        ).where(
                            pulse_initiatives.c.initiative_id == str(initiative_id).strip(),
                            pulse_initiatives.c.pulse_id == pulse_id,
                            pulse_initiatives.c.user_id == uid,
                        )
                    )
                    .mappings()
                    .first()
                )
                if init_row is None:
                    raise PulseNotFoundError(f"Initiative not found: {initiative_id}")
                resolved_initiative_id = str(init_row["initiative_id"])
                if not inferred_tags and init_row.get("topic_tags_json"):
                    try:
                        loaded = json.loads(str(init_row["topic_tags_json"]))
                        if isinstance(loaded, list):
                            inferred_tags = list(_normalize_tags([str(t) for t in loaded]))
                    except ValueError:
                        pass

            final_tags = tuple(inferred_tags)
            conn.execute(
                insert(pulse_feedback_signals).values(
                    signal_id=signal_id,
                    user_id=uid,
                    pulse_id=pulse_id,
                    initiative_id=resolved_initiative_id,
                    signal_kind=clean_signal,
                    topic_tags_json=json.dumps(list(final_tags), ensure_ascii=False, separators=(",", ":")),
                    note=clean_note,
                    created_at=now_db,
                )
            )

            for tag in final_tags:
                existing = (
                    conn.execute(
                        select(
                            pulse_preference_weights.c.weight,
                            pulse_preference_weights.c.sample_count,
                        ).where(
                            pulse_preference_weights.c.pulse_id == pulse_id,
                            pulse_preference_weights.c.topic_tag == tag,
                        )
                    )
                    .mappings()
                    .first()
                )
                if existing is None:
                    new_weight = round(max(_WEIGHT_MIN, min(_WEIGHT_MAX, _EMA_ALPHA * target)), 4)
                    conn.execute(
                        insert(pulse_preference_weights).values(
                            pulse_id=pulse_id,
                            topic_tag=tag,
                            user_id=uid,
                            weight=new_weight,
                            sample_count=1,
                            updated_at=now_db,
                        )
                    )
                else:
                    prev_weight = float(existing["weight"])
                    prev_count = int(existing["sample_count"])
                    updated_weight = (1.0 - _EMA_ALPHA) * prev_weight + _EMA_ALPHA * target
                    clamped = round(max(_WEIGHT_MIN, min(_WEIGHT_MAX, updated_weight)), 4)
                    conn.execute(
                        update(pulse_preference_weights)
                        .where(
                            pulse_preference_weights.c.pulse_id == pulse_id,
                            pulse_preference_weights.c.topic_tag == tag,
                        )
                        .values(
                            weight=clamped,
                            sample_count=prev_count + 1,
                            updated_at=now_db,
                        )
                    )

        return PulseFeedbackSignal(
            signal_id=signal_id,
            user_id=uid,
            pulse_id=pulse_id,
            initiative_id=resolved_initiative_id,
            signal_kind=clean_signal,
            topic_tags=final_tags,
            note=clean_note,
            created_at=utc_now,
        )

    def get_topic_weights(self, pulse_id: str) -> dict[str, float]:
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(
                    pulse_preference_weights.c.topic_tag,
                    pulse_preference_weights.c.weight,
                ).where(pulse_preference_weights.c.pulse_id == pulse_id)
            ).all()
            return {str(tag): round(float(weight), 4) for tag, weight in rows}


__all__ = ["PulseFeedbackService"]
