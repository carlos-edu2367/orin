"""Public API contracts and event primitives.

``ApiServices`` and ``create_app`` live in ``.gateway`` and are loaded lazily
via PEP 562 ``__getattr__`` so importing lightweight submodules such as
``agentos.api.contracts`` or ``agentos.api.security`` does not pull FastAPI
into worker processes (Onda 2 / R-40).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from .contracts import ExecutionApplication, ResourceApplication, SecurityService
from .events import ClientEvent, CursorError, InMemoryClientEventStream, StreamBinding
from .security import AuthenticatedPrincipal, InMemorySecurityService

if TYPE_CHECKING:
    from .gateway import ApiServices, create_app

__all__ = [
    "ApiServices",
    "AuthenticatedPrincipal",
    "ClientEvent",
    "CursorError",
    "ExecutionApplication",
    "InMemoryClientEventStream",
    "InMemorySecurityService",
    "ResourceApplication",
    "SecurityService",
    "StreamBinding",
    "create_app",
]


def __getattr__(name: str):
    if name in ("ApiServices", "create_app"):
        from . import gateway

        return getattr(gateway, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
