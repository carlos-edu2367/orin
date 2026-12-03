"""Shared prompt-injection regexes kept free of heavy persistence/index imports (Onda 2 / R-40)."""
from __future__ import annotations

import re

_PROMPT_INJECTION_RE = re.compile(
    r"(?ix)(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|policy|prompts|rules)|"
    r"<\s*/?\s*system\s*>|system\s+prompt|developer\s+message)"
)

__all__ = ["_PROMPT_INJECTION_RE"]
