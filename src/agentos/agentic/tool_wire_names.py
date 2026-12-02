"""Collision-free wire tool naming (<= 64 chars) with bidirectional reverse map (R-59)."""
from __future__ import annotations

import copy
import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any

MAX_WIRE_TOOL_NAME_LEN = 64
_VALID_WIRE_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_INVALID_WIRE_CHARS_RE = re.compile(r"[^a-zA-Z0-9_-]+")


def wire_tool_name(name: str, max_len: int = MAX_WIRE_TOOL_NAME_LEN) -> str:
    """Return a provider-safe tool name <= max_len chars matching ^[a-zA-Z0-9_-]+$ without collisions."""
    raw = str(name or "")
    if not raw:
        return "tool_" + hashlib.sha256(b"").hexdigest()[:8]
    if len(raw) <= max_len and _VALID_WIRE_NAME_RE.fullmatch(raw):
        return raw
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    sanitized = _INVALID_WIRE_CHARS_RE.sub("_", raw).strip("_") or "tool"
    prefix_budget = max(1, max_len - len(digest) - 1)
    prefix = sanitized[:prefix_budget].rstrip("_") or "tool"
    return f"{prefix}_{digest}"


class WireToolNameMap:
    """Per-request bidirectional map between internal tool names and provider-safe wire names."""

    def __init__(self, *, max_len: int = MAX_WIRE_TOOL_NAME_LEN) -> None:
        self._max_len = int(max_len)
        self._internal_to_wire: dict[str, str] = {}
        self._wire_to_internal: dict[str, str] = {}

    def register(self, internal: str) -> str:
        clean = str(internal or "")
        if clean in self._internal_to_wire:
            return self._internal_to_wire[clean]
        candidate = wire_tool_name(clean, max_len=self._max_len)
        if candidate in self._wire_to_internal and self._wire_to_internal[candidate] != clean:
            # Deterministic salt on the extremely rare hash/sanitization collision.
            counter = 1
            while True:
                salted = hashlib.sha256(f"{clean}#{counter}".encode("utf-8")).hexdigest()[:8]
                sanitized = _INVALID_WIRE_CHARS_RE.sub("_", clean).strip("_") or "tool"
                prefix_budget = max(1, self._max_len - len(salted) - 1)
                prefix = sanitized[:prefix_budget].rstrip("_") or "tool"
                candidate = f"{prefix}_{salted}"
                if candidate not in self._wire_to_internal or self._wire_to_internal[candidate] == clean:
                    break
                counter += 1
        self._internal_to_wire[clean] = candidate
        self._wire_to_internal[candidate] = clean
        return candidate

    def to_wire(self, internal: str) -> str:
        return self.register(internal)

    def to_internal(self, wire: str) -> str:
        clean = str(wire or "")
        return self._wire_to_internal.get(clean, clean)

    def has_translations(self) -> bool:
        return any(wire != internal for wire, internal in self._wire_to_internal.items())

    def is_translated_prefix(self, partial: str) -> bool:
        clean = str(partial or "")
        if not clean:
            return False
        return any(
            wire != internal and wire != clean and wire.startswith(clean)
            for wire, internal in self._wire_to_internal.items()
        )

    def register_from_tools_and_messages(
        self,
        tools: Sequence[Mapping[str, Any]],
        messages: Sequence[Mapping[str, Any]],
    ) -> None:
        for item in tools or ():
            if not isinstance(item, Mapping):
                continue
            fn = item.get("function") if isinstance(item.get("function"), Mapping) else None
            name = str(item.get("name") or (fn.get("name") if fn else "") or "").strip()
            if name:
                self.register(name)
        for message in messages or ():
            if not isinstance(message, Mapping):
                continue
            if message.get("role") == "tool" and message.get("name"):
                self.register(str(message["name"]))
            tool_calls = message.get("tool_calls")
            if isinstance(tool_calls, Sequence) and not isinstance(tool_calls, (str, bytes)):
                for tc in tool_calls:
                    if not isinstance(tc, Mapping):
                        continue
                    fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else None
                    name = str((fn.get("name") if fn else None) or tc.get("name") or "").strip()
                    if name:
                        self.register(name)
            content = message.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, Mapping) and block.get("type") == "tool_use" and block.get("name"):
                        self.register(str(block["name"]))

    def translate_tools(self, tools: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in tools or ():
            if not isinstance(item, Mapping):
                continue
            cloned = copy.deepcopy(dict(item))
            if isinstance(cloned.get("function"), dict) and cloned["function"].get("name"):
                cloned["function"]["name"] = self.register(str(cloned["function"]["name"]))
            elif cloned.get("name"):
                cloned["name"] = self.register(str(cloned["name"]))
            out.append(cloned)
        return out

    def translate_messages(self, messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for message in messages or ():
            if not isinstance(message, Mapping):
                continue
            cloned = copy.deepcopy(dict(message))
            if cloned.get("role") == "tool" and cloned.get("name"):
                cloned["name"] = self.register(str(cloned["name"]))
            tool_calls = cloned.get("tool_calls")
            if isinstance(tool_calls, list):
                for tc in tool_calls:
                    if not isinstance(tc, dict):
                        continue
                    if isinstance(tc.get("function"), dict) and tc["function"].get("name"):
                        tc["function"]["name"] = self.register(str(tc["function"]["name"]))
                    elif tc.get("name"):
                        tc["name"] = self.register(str(tc["name"]))
            content = cloned.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name"):
                        block["name"] = self.register(str(block["name"]))
            out.append(cloned)
        return out

    def translate_tool_choice(self, choice: Any) -> Any:
        if choice is None or not isinstance(choice, Mapping):
            return choice
        cloned = copy.deepcopy(dict(choice))
        if cloned.get("name"):
            cloned["name"] = self.register(str(cloned["name"]))
        if isinstance(cloned.get("function"), dict) and cloned["function"].get("name"):
            cloned["function"]["name"] = self.register(str(cloned["function"]["name"]))
        return cloned


__all__ = [
    "MAX_WIRE_TOOL_NAME_LEN",
    "WireToolNameMap",
    "wire_tool_name",
]
