"""Single-use 30-second stream tickets for SSE and WebSocket handshakes."""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Callable

from sqlalchemy import delete, insert, select, update
from sqlalchemy.engine import Engine

from agentos.api.security import AuthenticatedPrincipal
from agentos.persistence.postgres.schema import security_stream_tickets

from .clock import utcnow
from .errors import AccountError, InvalidStreamTicket

STREAM_TICKET_PREFIX = "orin_st_"
STREAM_TICKET_TTL = timedelta(seconds=30)
VALID_STREAM_PURPOSES: frozenset[str] = frozenset(
    {
        "sse.global",
        "sse.stream",
        "sse.mobile",
        "ws.live_voice",
        "ws.browser",
        "ws.orin_pc",
    }
)


def _digest(ticket: str) -> str:
    return sha256(ticket.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class StreamTicketIssued:
    ticket: str
    purpose: str
    expires_at: datetime

    def public(self) -> dict[str, object]:
        return {
            "ticket": self.ticket,
            "purpose": self.purpose,
            "expires_at": self.expires_at.isoformat(),
        }


@dataclass(frozen=True, slots=True)
class ConsumedStreamTicket:
    user_id: str
    credential_ref: str
    scopes: frozenset[str]
    purpose: str


class StreamTicketStore:
    """Issue and atomically consume short-lived single-use SSE/WebSocket stream tickets."""

    def __init__(self, engine: Engine, *, clock: Callable[[], datetime] = utcnow) -> None:
        self._engine = engine
        self._clock = clock

    def issue(self, principal: AuthenticatedPrincipal, *, purpose: str) -> StreamTicketIssued:
        clean_purpose = str(purpose or "").strip()
        if clean_purpose not in VALID_STREAM_PURPOSES:
            raise AccountError(f"unsupported stream ticket purpose: {clean_purpose!r}")
        now = self._clock()
        expires_at = now + STREAM_TICKET_TTL
        ticket = f"{STREAM_TICKET_PREFIX}{secrets.token_urlsafe(24)}"

        with self._engine.begin() as connection:
            # Opportunistic cleanup of stale tickets so the table stays small.
            connection.execute(
                delete(security_stream_tickets).where(
                    security_stream_tickets.c.expires_at < now - timedelta(minutes=5)
                )
            )
            connection.execute(
                insert(security_stream_tickets).values(
                    ticket_digest=_digest(ticket),
                    user_id=principal.user_id,
                    credential_ref=principal.credential_ref,
                    scopes=sorted(principal.scopes),
                    purpose=clean_purpose,
                    expires_at=expires_at,
                    consumed_at=None,
                )
            )
        return StreamTicketIssued(ticket=ticket, purpose=clean_purpose, expires_at=expires_at)

    def consume(self, ticket: str, *, expected_purpose: str) -> ConsumedStreamTicket:
        clean_ticket = str(ticket or "").strip()
        clean_purpose = str(expected_purpose or "").strip()
        if not clean_ticket or clean_purpose not in VALID_STREAM_PURPOSES:
            raise InvalidStreamTicket("stream ticket is invalid")
        now = self._clock()
        digest = _digest(clean_ticket)

        with self._engine.begin() as connection:
            claimed = connection.execute(
                update(security_stream_tickets)
                .where(
                    security_stream_tickets.c.ticket_digest == digest,
                    security_stream_tickets.c.purpose == clean_purpose,
                    security_stream_tickets.c.consumed_at.is_(None),
                    security_stream_tickets.c.expires_at > now,
                )
                .values(consumed_at=now)
            )
            if claimed.rowcount != 1:
                raise InvalidStreamTicket("stream ticket is invalid, expired, or already used")
            row = connection.execute(
                select(security_stream_tickets).where(security_stream_tickets.c.ticket_digest == digest)
            ).mappings().first()
        assert row is not None
        return ConsumedStreamTicket(
            user_id=str(row["user_id"]),
            credential_ref=str(row["credential_ref"]),
            scopes=frozenset(str(s) for s in (row["scopes"] or [])),
            purpose=str(row["purpose"]),
        )


__all__ = [
    "ConsumedStreamTicket",
    "STREAM_TICKET_PREFIX",
    "STREAM_TICKET_TTL",
    "StreamTicketIssued",
    "StreamTicketStore",
    "VALID_STREAM_PURPOSES",
]
