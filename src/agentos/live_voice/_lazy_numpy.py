"""Lazy numpy proxy so live-voice route registration does not import numpy at API boot (Onda 2 / R-40)."""
from __future__ import annotations

import importlib
from types import ModuleType


class _LazyNumpy:
    __slots__ = ("_mod",)

    def __init__(self) -> None:
        self._mod: ModuleType | None = None

    def _load(self) -> ModuleType:
        mod = self._mod
        if mod is None:
            mod = importlib.import_module("numpy")
            self._mod = mod
        return mod

    def __getattr__(self, name: str):
        return getattr(self._load(), name)


np = _LazyNumpy()

__all__ = ["np"]
