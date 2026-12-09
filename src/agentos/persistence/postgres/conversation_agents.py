"""Durable registry of the agents that exist inside one conversation.

The main agent is implicit and always present; rows here are the subagents the
main agent created while working. Persisting them is what lets the overview and
the reopened conversation show the same agent graph the run actually had.
"""
from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
import threading
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.engine import Engine

from .schema import conversation_agent_usage, conversation_agents


class ConversationAgentStore:
    def __init__(self, engine: Engine, *, conversation_id: str, user_id: str) -> None:
        self._engine = engine
        self._conversation_id = conversation_id
        self._user_id = user_id
        self._lock = threading.Lock()

    def agent_id_for(self, name: str, *, unique_suffix: str | None = None) -> str:
        raw = f"{self._conversation_id}|{name.strip().lower()}"
        if unique_suffix:
            raw = f"{raw}|{unique_suffix}"
        digest = sha256(raw.encode()).hexdigest()[:24]
        return f"agent:{self._conversation_id}:{digest}"

    def create(
        self,
        name: str,
        role: str,
        *,
        parent_agent_id: str,
        provider: str | None = None,
        model_id: str | None = None,
        force_new: bool = False,
        agent_id: str | None = None,
    ) -> dict[str, object]:
        now = datetime.now(UTC)
        resolved_agent_id = (
            str(agent_id).strip()
            if agent_id and str(agent_id).strip()
            else self.agent_id_for(name, unique_suffix=uuid4().hex if force_new else None)
        )
        base_name = name.strip()[:120]
        with self._lock, self._engine.begin() as connection:
            existing = connection.execute(
                select(conversation_agents).where(conversation_agents.c.agent_id == resolved_agent_id)
            ).mappings().first()
            if existing is not None:
                return {**dict(existing), "created": False}
            persisted_name = base_name
            if force_new:
                taken_names = {
                    str(row["name"])
                    for row in connection.execute(
                        select(conversation_agents.c.name).where(
                            conversation_agents.c.conversation_id == self._conversation_id
                        )
                    ).mappings().all()
                }
                if persisted_name in taken_names:
                    idx = 2
                    while f"{base_name[:110]}-{idx}" in taken_names:
                        idx += 1
                    persisted_name = f"{base_name[:110]}-{idx}"
            connection.execute(insert(conversation_agents).values(
                agent_id=resolved_agent_id, conversation_id=self._conversation_id, user_id=self._user_id,
                parent_agent_id=parent_agent_id, name=persisted_name, role=role.strip()[:512],
                provider=provider.strip()[:32] if provider else None,
                model_id=model_id.strip()[:512] if model_id else None,
                state="idle", created_at=now, updated_at=now,
            ))
        return {
            "agent_id": resolved_agent_id, "name": persisted_name, "role": role.strip()[:512],
            "parent_agent_id": parent_agent_id, "provider": provider.strip()[:32] if provider else None,
            "model_id": model_id.strip()[:512] if model_id else None, "state": "idle", "created": True,
        }

    def get(self, agent_id: str) -> dict[str, object] | None:
        clean_id = str(agent_id or "").strip()
        if not clean_id:
            return None
        with self._engine.connect() as connection:
            row = connection.execute(
                select(conversation_agents).where(
                    conversation_agents.c.agent_id == clean_id,
                    conversation_agents.c.conversation_id == self._conversation_id,
                )
            ).mappings().first()
        return dict(row) if row else None

    def find(self, name: str) -> dict[str, object] | None:
        clean_name = " ".join(str(name or "").split()).strip()
        if not clean_name:
            return None
        with self._engine.connect() as connection:
            row = connection.execute(
                select(conversation_agents).where(conversation_agents.c.agent_id == self.agent_id_for(clean_name))
            ).mappings().first()
            if row is None:
                row = connection.execute(
                    select(conversation_agents)
                    .where(
                        conversation_agents.c.conversation_id == self._conversation_id,
                        func.lower(conversation_agents.c.name) == clean_name.lower(),
                    )
                    .order_by(conversation_agents.c.created_at.desc())
                ).mappings().first()
        return dict(row) if row else None

    def _find_legacy_unused(self, name: str) -> dict[str, object] | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(conversation_agents).where(conversation_agents.c.agent_id == self.agent_id_for(name))
            ).mappings().first()
        return dict(row) if row else None

    def set_state(self, agent_id: str, state: str) -> None:
        with self._lock, self._engine.begin() as connection:
            connection.execute(update(conversation_agents).where(conversation_agents.c.agent_id == agent_id).values(state=state, updated_at=datetime.now(UTC)))

    def set_parent(self, agent_id: str, parent_agent_id: str) -> None:
        """The agent that started this one's latest run (the main agent or a subagent): the delegation tree."""
        clean_parent = str(parent_agent_id or "").strip()
        if not clean_parent:
            raise ValueError("parent_agent_id must be non-blank")
        with self._lock, self._engine.begin() as connection:
            connection.execute(
                update(conversation_agents)
                .where(
                    conversation_agents.c.agent_id == agent_id,
                    conversation_agents.c.conversation_id == self._conversation_id,
                )
                .values(parent_agent_id=clean_parent, updated_at=datetime.now(UTC))
            )

    def set_model(self, agent_id: str, model_id: str) -> None:
        """Persist a safe pre-run model fallback for one child agent."""
        if not model_id.strip():
            raise ValueError("model_id must be non-blank")
        with self._lock, self._engine.begin() as connection:
            connection.execute(
                update(conversation_agents)
                .where(conversation_agents.c.agent_id == agent_id)
                .values(model_id=model_id.strip()[:512], updated_at=datetime.now(UTC))
            )

    def record_usage(
        self,
        agent_id: str,
        provider: str,
        model_id: str,
        *,
        input_tokens: int | None,
        output_tokens: int | None,
        total_tokens: int | None,
        effort: str | None = None,
        effort_source: str | None = None,
        cached_input_tokens: int | None = None,
    ) -> None:
        """Accumulate one model call. ``cached_input_tokens`` is the ``cache_read`` part already inside ``input_tokens``."""
        values = (input_tokens, output_tokens, total_tokens)
        if any(value is not None and value < 0 for value in values):
            raise ValueError("token usage cannot be negative")
        if cached_input_tokens is not None and cached_input_tokens < 0:
            raise ValueError("cached token usage cannot be negative")
        now = datetime.now(UTC)
        with self._lock, self._engine.begin() as connection:
            current = connection.execute(
                select(conversation_agent_usage).where(
                    conversation_agent_usage.c.conversation_id == self._conversation_id,
                    conversation_agent_usage.c.agent_id == agent_id,
                )
            ).mappings().first()
            reported = any(value is not None for value in values)
            if current is None:
                connection.execute(insert(conversation_agent_usage).values(
                    conversation_id=self._conversation_id, agent_id=agent_id, user_id=self._user_id,
                    provider=provider[:32], model_id=model_id[:512], input_tokens=input_tokens,
                    output_tokens=output_tokens, total_tokens=total_tokens, usage_reported=reported,
                    cached_input_tokens=int(cached_input_tokens or 0), updated_at=now,
                ))
                return
            def accumulated(key: str, amount: int | None) -> int | None:
                existing = current[key]
                if amount is None:
                    return existing
                return int(existing or 0) + amount
            connection.execute(update(conversation_agent_usage).where(
                conversation_agent_usage.c.conversation_id == self._conversation_id,
                conversation_agent_usage.c.agent_id == agent_id,
            ).values(
                provider=provider[:32], model_id=model_id[:512],
                input_tokens=accumulated("input_tokens", input_tokens),
                output_tokens=accumulated("output_tokens", output_tokens),
                total_tokens=accumulated("total_tokens", total_tokens),
                cached_input_tokens=int(current["cached_input_tokens"] or 0) + int(cached_input_tokens or 0),
                usage_reported=bool(current["usage_reported"]) or reported, updated_at=now,
            ))

    def usage_by_agent(self) -> dict[str, dict[str, object]]:
        with self._engine.connect() as connection:
            rows = connection.execute(select(conversation_agent_usage).where(
                conversation_agent_usage.c.conversation_id == self._conversation_id,
                conversation_agent_usage.c.user_id == self._user_id,
            )).mappings().all()
        return {
            str(row["agent_id"]): {
                "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"],
                "total_tokens": row["total_tokens"], "usage_reported": bool(row["usage_reported"]),
            }
            for row in rows
        }

    def list(self) -> list[dict[str, object]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(conversation_agents)
                .where(conversation_agents.c.conversation_id == self._conversation_id)
                .order_by(conversation_agents.c.created_at)
            ).mappings().all()
        return [
            {
                "agent_id": row["agent_id"], "name": row["name"], "role": row["role"],
                "parent_agent_id": row["parent_agent_id"], "provider": row["provider"],
                "model_id": row["model_id"], "state": row["state"],
                "created_at": row["created_at"].isoformat(),
            }
            for row in rows
        ]


__all__ = ["ConversationAgentStore"]
