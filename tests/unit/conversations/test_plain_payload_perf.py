"""Tests for plain_payload shallow-copy fast path and nested conversion safety (Onda 2 / R-27)."""
from __future__ import annotations

from types import MappingProxyType

from agentos.conversations.snapshot_queries import plain_payload


def test_plain_payload_returns_shallow_copy_for_flat_dicts_without_aliasing() -> None:
    original = {"tool": "read_file", "count": 3, "ok": True, "ratio": 0.5, "empty": None}
    result = plain_payload(original)
    assert result == original
    assert result is not original
    # Mutating the returned dict must never mutate the caller's dict
    result["tool"] = "mutated"
    assert original["tool"] == "read_file"


def test_plain_payload_recursively_converts_nested_mappings_tuples_and_proxies() -> None:
    nested = MappingProxyType(
        {
            "outer": MappingProxyType({"items": (1, {"k": "v"}, MappingProxyType({"z": True}))}),
            "flat": {"a": 1},
        }
    )
    result = plain_payload(nested)
    assert isinstance(result, dict)
    assert isinstance(result["outer"], dict)
    assert isinstance(result["outer"]["items"], list)
    assert result["outer"]["items"][2] == {"z": True}
    assert result["flat"] == {"a": 1}
