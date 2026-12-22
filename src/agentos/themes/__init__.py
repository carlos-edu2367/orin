"""Theme contract and tooling for Orin custom themes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PARTS_CONTRACT_PATH = Path(__file__).resolve().parent / "contract" / "parts.json"


def load_parts_contract() -> dict[str, Any]:
    """Load the single-source-of-truth theme parts contract."""
    return json.loads(PARTS_CONTRACT_PATH.read_text(encoding="utf-8"))


__all__ = ["PARTS_CONTRACT_PATH", "load_parts_contract"]
