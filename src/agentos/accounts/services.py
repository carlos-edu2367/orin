from __future__ import annotations

from dataclasses import dataclass

from .devices import DeviceSessionStore
from .invites import InviteStore
from .login_guard import LoginGuard
from .pats import PatManagementService
from .session_security import SessionSecurityService
from .setup import SetupTokens
from .store import UserStore
from .stream_tickets import StreamTicketStore


@dataclass(frozen=True, slots=True)
class AccountServices:
    """Everything the auth and admin routes need, composed once for server mode."""

    users: UserStore
    setup: SetupTokens
    guard: LoginGuard
    sessions: SessionSecurityService
    devices: DeviceSessionStore | None = None
    invites: InviteStore | None = None
    pats: PatManagementService | None = None
    stream_tickets: StreamTicketStore | None = None

    def __post_init__(self) -> None:
        engine = self.users._engine
        clock = getattr(self.sessions, "_clock", None)
        if self.devices is None:
            devices = getattr(self.sessions, "_devices", None) or (
                DeviceSessionStore(engine, clock=clock) if clock is not None else DeviceSessionStore(engine)
            )
            object.__setattr__(self, "devices", devices)
        if self.invites is None:
            invites = InviteStore(engine, clock=clock) if clock is not None else InviteStore(engine)
            object.__setattr__(self, "invites", invites)
        if self.pats is None:
            pats = PatManagementService(engine, clock=clock) if clock is not None else PatManagementService(engine)
            object.__setattr__(self, "pats", pats)
        if self.stream_tickets is None:
            tickets = getattr(self.sessions, "_stream_tickets", None) or (
                StreamTicketStore(engine, clock=clock) if clock is not None else StreamTicketStore(engine)
            )
            object.__setattr__(self, "stream_tickets", tickets)


__all__ = ["AccountServices"]
