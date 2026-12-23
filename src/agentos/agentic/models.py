from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
import re
from types import MappingProxyType


MAX_ACTION_DEPTH = 4
MAX_ACTION_ITEMS = 64
MAX_ACTION_TEXT = 512
# Structured user questions are a bounded public form, not an arbitrary
# activity payload. They need one extra nesting level for option objects and
# enough item budget for the documented 8 questions x 12 options contract.
MAX_USER_QUESTION_DEPTH = MAX_ACTION_DEPTH + 1
MAX_USER_QUESTION_ITEMS = 384
MAX_USER_QUESTION_TEXT = MAX_ACTION_TEXT
# A plugin/MCP approval card is likewise a bounded public form, not an
# arbitrary tool payload: it renders exactly what the plugin inspector already
# capped a package at (200 skills, 16 MCP servers, 64 agents — see
# src/agentos/plugins/inspector.py), which comfortably exceeds the generic
# action budget above. Without this carve-out, a real-world plugin's approval
# event silently failed to record at all (confirmed installing
# github.com/obra/superpowers, 14 skills already exceeded MAX_ACTION_ITEMS).
MAX_APPROVAL_DEPTH = MAX_ACTION_DEPTH + 2
MAX_APPROVAL_ITEMS = 1600
MAX_APPROVAL_TEXT = 2000
MAX_CODE_PROPOSAL_TEXT = 16000
MAX_OUTPUT_CHUNK_TEXT = 16_384
_LARGE_BUDGET_KEYS = frozenset({
    "questions", "plugin", "server", "structured_patch", "artifacts",
    "permission_request", "todos", "code_session_proposal", "theme_proposal",
})
_CODE_PROPOSAL_PUBLIC_KEYS = frozenset({
    "proposal_id", "title", "prompt", "workspace_path",
    "provider", "model_id", "permission_mode", "project_id",
})
REDACTED = "[REDACTED]"

_SENSITIVE_KEY_PARTS = (
    "api_key",
    "access_token",
    "refresh_token",
    "secret",
    "password",
    "credential",
    "cookie",
    "authorization",
    "private_key",
    "raw_prompt",
    "prompt",
    "prompt_text",
    "raw_args",
    "raw_arguments",
    "raw_input",
    "raw_output",
    "provider_payload",
)

# These fields are bounded numeric telemetry, not prompt contents or provider
# usage credentials. Keep them public so the context indicator can consume the
# breakdown without weakening redaction for generic keys such as ``token`` or
# ``prompt``.
_PUBLIC_CONTEXT_TELEMETRY_KEYS = frozenset({
    "used_tokens",
    "limit_tokens",
    "percentage",
    "system_prompt_tokens",
    "history_tokens",
    "input_tokens",
    "tools_tokens",
    "skills_tokens",
    "mcps_tokens",
    "omitted_messages",
    "compaction_count",
    "compaction_enabled",
    "memory_tokens",
    "free_tokens",
})


class AgentActionKind(StrEnum):
    TOOL = "tool"
    DELEGATION = "delegation"


def _required(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be non-blank")


def _sensitive_key(key: str) -> bool:
    normalized = key.strip().lower().replace("-", "_")
    compact = normalized.replace("_", "")
    return normalized in {"token", "tokens", "headers", "args", "arguments", "input", "output"} or any(
        part in normalized or part.replace("_", "") in compact for part in _SENSITIVE_KEY_PARTS
    )


_SENSITIVE_SUMMARY = re.compile(r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password|credential|cookie|authorization|prompt|(?:tool_)?args|provider[_-]?output|raw[_-]?(?:input|output|prompt))\s*[:=]\s*[^\s,;]+")


def sanitize_summary(value: str) -> str:
    from agentos.redaction import redact_text

    return redact_text(_SENSITIVE_SUMMARY.sub(lambda match: f"{match.group(1)}=[REDACTED]", value))


def _bounded(
    value: object,
    *,
    depth: int,
    count: list[int],
    redact: bool,
    depth_limit: int = MAX_ACTION_DEPTH,
    item_limit: int = MAX_ACTION_ITEMS,
    text_limit: int = MAX_ACTION_TEXT,
    parent_key: str | None = None,
) -> object:
    if depth > depth_limit:
        raise ValueError("payload exceeds nesting limit")
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > text_limit:
            raise ValueError("payload text exceeds limit")
        if redact:  # W0-R11: what the activity log keeps is what its SSE stream and the interface show
            from agentos.redaction import redact_text

            redacted = redact_text(value)
            if len(redacted) > text_limit:
                return redacted[:text_limit]
            return redacted
        return value
    if isinstance(value, Mapping):
        if len(value) > item_limit:
            raise ValueError("payload contains too many entries")
        result: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("payload keys must be non-blank strings")
            count[0] += 1
            if count[0] > item_limit:
                raise ValueError("payload exceeds item limit")
            normalized_key = key.strip().lower().replace("-", "_")
            if redact and normalized_key in _PUBLIC_CONTEXT_TELEMETRY_KEYS:
                is_boolean_flag = normalized_key == "compaction_enabled" and isinstance(item, bool)
                is_numeric = isinstance(item, (int, float)) and not isinstance(item, bool)
                result[key] = item if is_boolean_flag or is_numeric else REDACTED
                continue
            if (
                depth == 1
                and parent_key == "code_session_proposal"
                and normalized_key in _CODE_PROPOSAL_PUBLIC_KEYS
            ):
                if normalized_key == "prompt" and isinstance(item, str):
                    cleaned_prompt = sanitize_summary(item) if redact else item
                    result[key] = _bounded(
                        cleaned_prompt,
                        depth=depth + 1,
                        count=count,
                        redact=redact,
                        depth_limit=depth_limit,
                        item_limit=item_limit,
                        text_limit=MAX_CODE_PROPOSAL_TEXT,
                        parent_key=normalized_key,
                    )
                    continue
                if isinstance(item, str) or item is None:
                    result[key] = _bounded(
                        item,
                        depth=depth + 1,
                        count=count,
                        redact=redact,
                        depth_limit=depth_limit,
                        item_limit=item_limit,
                        text_limit=text_limit,
                        parent_key=normalized_key,
                    )
                    continue
            if (
                parent_key == "permission_request"
                and normalized_key in {"suggested_rule", "rule_suggestion"}
            ):
                result[key] = _bounded(
                    item,
                    depth=depth + 1,
                    count=count,
                    redact=False,
                    depth_limit=depth_limit,
                    item_limit=item_limit,
                    text_limit=text_limit,
                    parent_key=normalized_key,
                )
                continue
            if redact and _sensitive_key(key):
                result[key] = REDACTED
                continue
            # `questions`, `plugin`, and `server` are the intentionally larger
            # public structures (structured questions and approval cards).
            # Isolate their budget so it cannot make unrelated activity fields
            # unbounded, while preserving the normal redaction and scalar
            # limits inside it.
            if depth == 0 and key in _LARGE_BUDGET_KEYS and isinstance(item, (Mapping, tuple, list)):
                is_questions = key == "questions"
                is_code_proposal = key == "code_session_proposal"
                result[key] = _bounded(
                    item,
                    depth=depth + 1,
                    count=[0],
                    redact=redact,
                    depth_limit=MAX_USER_QUESTION_DEPTH if is_questions else MAX_APPROVAL_DEPTH,
                    item_limit=MAX_USER_QUESTION_ITEMS if is_questions else MAX_APPROVAL_ITEMS,
                    text_limit=(
                        MAX_CODE_PROPOSAL_TEXT
                        if is_code_proposal
                        else (MAX_USER_QUESTION_TEXT if is_questions else MAX_APPROVAL_TEXT)
                    ),
                    parent_key=normalized_key,
                )
            elif depth == 0 and key == "output_chunk" and isinstance(item, str):
                result[key] = _bounded(
                    item,
                    depth=depth + 1,
                    count=count,
                    redact=redact,
                    depth_limit=depth_limit,
                    item_limit=item_limit,
                    text_limit=MAX_OUTPUT_CHUNK_TEXT,
                    parent_key=normalized_key,
                )
            elif depth == 0 and key in {"output_tail", "plan_content"} and isinstance(item, str):
                result[key] = _bounded(
                    item,
                    depth=depth + 1,
                    count=count,
                    redact=redact,
                    depth_limit=depth_limit,
                    item_limit=item_limit,
                    text_limit=MAX_APPROVAL_TEXT,
                    parent_key=normalized_key,
                )
            else:
                result[key] = _bounded(
                    item,
                    depth=depth + 1,
                    count=count,
                    redact=redact,
                    depth_limit=depth_limit,
                    item_limit=item_limit,
                    text_limit=text_limit,
                    parent_key=normalized_key,
                )
        return MappingProxyType(result)
    if isinstance(value, (tuple, list)):
        if len(value) > item_limit:
            raise ValueError("payload contains too many entries")
        count[0] += len(value)
        if count[0] > item_limit:
            raise ValueError("payload exceeds item limit")
        return tuple(_bounded(
            item,
            depth=depth + 1,
            count=count,
            redact=redact,
            depth_limit=depth_limit,
            item_limit=item_limit,
            text_limit=text_limit,
            parent_key=parent_key,
        ) for item in value)
    raise ValueError("payload contains an unsupported value")


def freeze_action_input(value: Mapping[str, object]) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError("input must be a mapping")
    result = _bounded(value, depth=0, count=[0], redact=False)
    assert isinstance(result, Mapping)
    return result


_APPROVAL_RAW_KEYS = frozenset({"suggested_rule", "rule_suggestion"})


_TEXT_DELTA_RAW_KEYS = frozenset({"content", "delta", "segment_id", "segments", "message_id"})  # W7-R3 + R-35
MAX_FINALIZED_SEGMENTS = 128
MAX_SEGMENT_TEXT_CHARS = 65_536


def sanitize_public_mapping(
    value: Mapping[str, object],
    *,
    raw_keys: frozenset[str] = frozenset(),
    item_limit: int = MAX_ACTION_ITEMS,
    text_limit: int = MAX_ACTION_TEXT,
) -> Mapping[str, object]:
    """Redact an activity payload. Top-level keys in ``raw_keys`` are kept as the person approves or the model
    wrote them (W7-R1 approval subtrees, W7-R3 text deltas); every other key is redacted."""
    if not isinstance(value, Mapping):
        raise ValueError("payload must be a mapping")
    if not raw_keys:
        result = _bounded(value, depth=0, count=[0], redact=True, item_limit=item_limit, text_limit=text_limit)
        assert isinstance(result, Mapping)
        return result
    count = [0]
    raw = {key: item for key, item in value.items() if key in raw_keys}
    rest = {key: item for key, item in value.items() if key not in raw_keys}
    redacted_rest = _bounded(rest, depth=0, count=count, redact=True, item_limit=item_limit, text_limit=text_limit)
    raw_part = _bounded(raw, depth=0, count=count, redact=False, item_limit=item_limit, text_limit=text_limit)
    assert isinstance(redacted_rest, Mapping) and isinstance(raw_part, Mapping)
    merged = {key: (raw_part[key] if key in raw else redacted_rest[key]) for key in value}
    return MappingProxyType(merged)


@dataclass(frozen=True, slots=True)
class AgentActionRequest:
    action_id: str
    turn_id: str
    agent_id: str
    kind: AgentActionKind
    tool_ref: str | None
    delegation_ref: str | None
    input: Mapping[str, object]
    deadline: datetime
    policy_context: Mapping[str, object]
    idempotency_key: str

    def __init__(
        self,
        action_id: str,
        turn_id: str,
        agent_id: str,
        kind: AgentActionKind,
        input: Mapping[str, object],
        deadline: datetime,
        policy_context: Mapping[str, object],
        idempotency_key: str,
        tool_ref: str | None = None,
        delegation_ref: str | None = None,
    ) -> None:
        for field, value in (
            ("action_id", action_id),
            ("turn_id", turn_id),
            ("agent_id", agent_id),
            ("idempotency_key", idempotency_key),
        ):
            _required(value, field)
        try:
            action_kind = AgentActionKind(str(kind).lower())
        except ValueError as exc:
            raise ValueError("kind is invalid") from exc
        if (tool_ref is None) == (delegation_ref is None):
            raise ValueError("exactly one action target is required")
        if action_kind is AgentActionKind.TOOL and tool_ref is None:
            raise ValueError("tool action requires tool_ref")
        if action_kind is AgentActionKind.DELEGATION and delegation_ref is None:
            raise ValueError("delegation action requires delegation_ref")
        if deadline.tzinfo is None or deadline.utcoffset() is None:
            raise ValueError("deadline must be timezone-aware")
        _required(tool_ref, "tool_ref") if tool_ref is not None else None
        _required(delegation_ref, "delegation_ref") if delegation_ref is not None else None
        object.__setattr__(self, "action_id", action_id)
        object.__setattr__(self, "turn_id", turn_id)
        object.__setattr__(self, "agent_id", agent_id)
        object.__setattr__(self, "kind", action_kind)
        object.__setattr__(self, "tool_ref", tool_ref)
        object.__setattr__(self, "delegation_ref", delegation_ref)
        object.__setattr__(self, "input", freeze_action_input(input))
        object.__setattr__(self, "deadline", deadline)
        object.__setattr__(self, "policy_context", freeze_action_input(policy_context))
        object.__setattr__(self, "idempotency_key", idempotency_key)

    @property
    def typed_input(self) -> Mapping[str, object]:
        return self.input

    def public_payload(self) -> Mapping[str, object]:
        values: dict[str, object] = {
            "action_ref": self.action_id,
            "kind": self.kind.value,
        }
        if self.tool_ref is not None:
            values["tool_ref"] = self.tool_ref
        if self.delegation_ref is not None:
            values["delegation_ref"] = self.delegation_ref
        return sanitize_public_mapping(values)


__all__ = [
    "AgentActionKind",
    "AgentActionRequest",
    "MAX_ACTION_DEPTH",
    "MAX_ACTION_ITEMS",
    "MAX_ACTION_TEXT",
    "MAX_APPROVAL_DEPTH",
    "MAX_APPROVAL_ITEMS",
    "MAX_APPROVAL_TEXT",
    "MAX_USER_QUESTION_DEPTH",
    "MAX_USER_QUESTION_ITEMS",
    "MAX_USER_QUESTION_TEXT",
    "REDACTED",
    "freeze_action_input",
    "sanitize_public_mapping",
]
