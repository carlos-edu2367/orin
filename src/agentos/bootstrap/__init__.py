"""Bootstrap package exports resolved lazily so workers do not pull FastAPI (Onda 2 / R-40)."""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .production import DependencyProbe, create_production_app
    from .settings import ProductionSettings

__all__ = ["DependencyProbe", "ProductionSettings", "create_production_app"]


def __getattr__(name: str):
    if name == "ProductionSettings":
        from .settings import ProductionSettings

        return ProductionSettings
    if name in ("DependencyProbe", "create_production_app"):
        from . import production

        return getattr(production, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
