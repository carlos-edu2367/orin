"""Agent tools: methods of AgentToolset that live in their own module (W4 split)."""
from __future__ import annotations

from collections.abc import Sequence
import threading
import time
from typing import Any, Mapping, Literal

from pydantic import Field

from agentos.agentic.structured_output import validate_output_schema
from agentos.agentic.tools._shared import AgentToolError, ToolOutcome, _TEXT, _schema
from agentos.agentic.tools.spec import ToolSpec, ToolInput
from agentos.agentic.usage_budget import parse_budget


OUTPUT_SCHEMA_DESCRIPTION = (
    "Optional JSON Schema (an object, up to 16 KB; it may only point to itself, as in #/$defs/name) that the subagent's final answer must satisfy. "
    "The subagent is asked to end with one JSON value; an invalid answer is sent back to the same subagent for up to "
    "5 corrections. On success the result is that JSON (also in the structured_output field); otherwise the call fails "
    "with SCHEMA_INVALID."
)
BUDGET_DESCRIPTION = (
    "Optional spending ceiling for this subagent and the agents it starts: any of max_tokens (integer), max_seconds and "
    "max_cost_usd (numbers, all positive). Past a ceiling the subagent is stopped and the call fails with "
    "SUBAGENT_BUDGET_EXCEEDED, keeping its partial report. The user's own ceiling (settings) always wins over a larger value."
)
CHARACTER_NAME_MAX_LEN = 32
CHARACTER_NAME_DESCRIPTION = "Optional character name shown for this subagent in the Cena, e.g. a fun short name"
ACCESS_MODES = ("prompt_only", "read_only", "full")
MAX_SUBAGENT_ATTACHMENTS = 12
ACCESS_MODE_DESCRIPTION = "Optional mode: 'full' (default), 'read_only' (file read/search only), or 'prompt_only' (no tools; prompt + attachments only)."
ATTACHMENTS_DESCRIPTION = "Optional list (max 12) of workspace file paths (images, text, PDF, media) attached to the subagent."
_SUBAGENT_CHARACTER_NAMES: dict[tuple[str, str], str] = {}
_CHARACTER_NAMES_LOCK = threading.Lock()


def sanitize_character_name(raw: object) -> str | None:
    """Trim, strip control characters and bound to <= 32 characters."""
    if raw is None or isinstance(raw, bool):
        return None
    cleaned = "".join(
        ch for ch in str(raw) if ord(ch) >= 32 and not (0x7F <= ord(ch) <= 0x9F)
    ).strip()
    if len(cleaned) > CHARACTER_NAME_MAX_LEN:
        cleaned = cleaned[:CHARACTER_NAME_MAX_LEN].rstrip()
    return cleaned or None


def remember_subagent_character_name(
    conversation_id: str,
    agent_id: str,
    record: dict[str, object],
    character_name: object = None,
    prior: object = None,
) -> str | None:
    """Sanitize and persist character_name on the subagent record (preserving prior on resume)."""
    conv_key = (str(conversation_id or ""), str(agent_id or ""))
    with _CHARACTER_NAMES_LOCK:
        remembered = _SUBAGENT_CHARACTER_NAMES.get(conv_key)
    resolved = sanitize_character_name(character_name) or sanitize_character_name(
        record.get("character_name") or prior or remembered
    )
    if resolved:
        record["character_name"] = resolved
        with _CHARACTER_NAMES_LOCK:
            _SUBAGENT_CHARACTER_NAMES[conv_key] = resolved
    return resolved


def resolve_subagent_character_name(
    conversation_id: str,
    main_agent_id: str,
    records: Mapping[str, Any],
    agent_id: str | None = None,
    payload: Mapping[str, object] | None = None,
) -> str | None:
    """Look up the character_name for a subagent event payload."""
    conv_id = str(conversation_id or "")
    candidate_ids: list[str] = []
    if isinstance(payload, Mapping):
        for key in ("to_agent_id", "from_agent_id", "agent_id"):
            raw_val = payload.get(key)
            if isinstance(raw_val, str) and raw_val.strip() and raw_val.strip() != main_agent_id:
                candidate_ids.append(raw_val.strip())
    if agent_id and agent_id != main_agent_id:
        candidate_ids.append(str(agent_id))
    for cid in candidate_ids:
        rec = records.get(cid)
        if isinstance(rec, Mapping):
            cname = sanitize_character_name(rec.get("character_name"))
            if cname:
                return cname
        with _CHARACTER_NAMES_LOCK:
            remembered = _SUBAGENT_CHARACTER_NAMES.get((conv_id, cid))
        if remembered:
            return remembered
    if isinstance(payload, Mapping):
        raw_name = payload.get("agent_name")
        if isinstance(raw_name, str) and raw_name.strip():
            target_name = raw_name.strip()
            for rec in records.values():
                if isinstance(rec, Mapping) and str(rec.get("name") or "") == target_name:
                    cname = sanitize_character_name(rec.get("character_name"))
                    if cname:
                        return cname
    return None


def format_multi_subagent_check(ids: Sequence[str], outcomes: Sequence[ToolOutcome]) -> ToolOutcome:
    """Combine per-subagent check outcomes into one multi-agent report and payload."""
    sections: list[str] = []
    agents_list: list[dict[str, object]] = []
    images: list[dict[str, Any]] = []
    for aid, outcome in zip(ids, outcomes):
        agent_name = str(outcome.payload.get("agent_name") or aid)
        item_status = str(
            outcome.payload.get("status")
            or ("completed" if outcome.status == "succeeded" else "failed")
        )
        sections.append(f'## {agent_name} (agent_id="{aid}") — {item_status}\n{outcome.content}')
        agent_entry: dict[str, object] = {
            "agent_id": aid,
            "agent_name": agent_name,
            "status": item_status,
        }
        for progress_key in (
            "state",
            "elapsed_seconds",
            "last_activity_at",
            "current_tool",
            "tool_calls",
            "input_tokens",
            "output_tokens",
            "cost_usd",
            "stalled",
        ):
            if progress_key in outcome.payload:
                agent_entry[progress_key] = outcome.payload[progress_key]
        if "output_file" in outcome.payload:
            agent_entry["output_file"] = outcome.payload["output_file"]
        if outcome.error_code:
            agent_entry["error_code"] = outcome.error_code
        agents_list.append(agent_entry)
        if outcome.images:
            images.extend(outcome.images)

    any_running = any(item["status"] == "running" for item in agents_list)
    all_failed = bool(outcomes) and all(o.status == "failed" for o in outcomes)
    payload_status = "running" if any_running else "completed"
    outcome_status = "failed" if all_failed else "succeeded"
    error_code = (
        next((o.error_code for o in outcomes if o.error_code), "SUBAGENT_FAILED")
        if all_failed
        else None
    )
    if any_running:
        running_count = sum(1 for item in agents_list if item["status"] == "running")
        done_count = len(agents_list) - running_count
        summary = f"{done_count}/{len(agents_list)} subagentes concluídos ({running_count} em execução)"
    elif all_failed:
        summary = f"Falha ao verificar {len(agents_list)} subagentes"
    else:
        summary = f"Relatório de {len(agents_list)} subagentes"

    return ToolOutcome(
        outcome_status,
        summary,
        "\n\n".join(sections),
        {
            "agents": agents_list,
            "agent_ids": list(ids),
            "status": payload_status,
            "tool_kind": "agent",
            "background": True,
        },
        error_code,
        images=images or None,
    )


class AgentTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def create_agent(self, name: str, role: str, model_id: str | None = None) -> ToolOutcome:
        if self._create_agent is None:
            raise AgentToolError("Subagents are not available.")
        return self._create_agent(str(name), str(role), str(model_id) if model_id is not None else None)

    def ask_agent(self, name: str, task: str) -> ToolOutcome:
        if self._delegate is None:
            raise AgentToolError("Subagents are not available.")
        return self._delegate(str(name), str(task))

    def ask_agents(self, tasks: list[Mapping[str, Any]]) -> ToolOutcome:
        if self._delegate_batch is None:
            raise AgentToolError("Subagents are not available.")
        return self._delegate_batch(list(tasks))

    def run_subagent(
        self,
        subagent_type: str,
        task: str,
        description: str = "",
        provider: str | None = None,
        model_id: str | None = None,
        effort: str | None = None,
        isolation: str | None = None,
        agent_id: str | None = None,
        run_in_background: bool = False,
        teammate_name: str | None = None,
        team_name: str | None = None,
        character_name: str | None = None,
        output_schema: Mapping[str, Any] | None = None,
        budget: Mapping[str, Any] | None = None,
        access_mode: str | None = None,
        attachments: list[str] | None = None,
    ) -> ToolOutcome:
        raw_type = str(subagent_type or "").strip()
        clean_type = raw_type.lower()
        if clean_type == "general-purpose":
            clean_type = "general"
        if clean_type not in {"explore", "plan", "general", "fork"}:
            if raw_type and self._run_subagent is not None:
                clean_type = raw_type  # W5: an agent defined on disk (or a model id); the session decides
            elif raw_type and (model_id is None or not str(model_id).strip()):
                model_id = raw_type
                clean_type = "general"
            else:
                raise AgentToolError(
                    "subagent_type must be one of 'explore', 'plan', 'general', or 'fork' "
                    "(public names: Explore, Plan, general-purpose, fork)."
                )
        if not isinstance(task, str) or not task.strip():
            raise AgentToolError("task must be a non-blank string.")
        clean_agent_id = str(agent_id).strip() if agent_id is not None and str(agent_id).strip() else None
        clean_provider = str(provider).strip() if provider is not None and str(provider).strip() else None
        clean_model_id = str(model_id).strip() if model_id is not None and str(model_id).strip() else None
        clean_char_name = sanitize_character_name(character_name)
        clean_effort = str(effort).strip().lower() if effort is not None and str(effort).strip() else None
        if clean_effort is not None and clean_effort not in {"low", "medium", "high", "xhigh", "max", "ultra"}:
            raise AgentToolError("effort must be one of 'low', 'medium', 'high', 'xhigh', 'max', or 'ultra'.")
        clean_isolation = str(isolation).strip().lower() if isolation is not None and str(isolation).strip() else None
        if clean_isolation is not None and clean_isolation not in {"none", "worktree"}:
            raise AgentToolError("isolation must be 'none' or 'worktree'.")
        clean_access_mode: str | None = None
        if access_mode is not None:
            if not isinstance(access_mode, str) or not access_mode.strip():
                raise AgentToolError("access_mode must be one of 'prompt_only', 'read_only', or 'full'.")
            clean_access_mode = access_mode.strip().lower()
            if clean_access_mode not in ACCESS_MODES:
                raise AgentToolError("access_mode must be one of 'prompt_only', 'read_only', or 'full'.")
        clean_attachments: list[str] | None = None
        if attachments is not None:
            if isinstance(attachments, (str, bytes)) or not isinstance(attachments, Sequence):
                raise AgentToolError("attachments must be a list of non-blank file paths.")
            if len(attachments) > MAX_SUBAGENT_ATTACHMENTS:
                raise AgentToolError(f"attachments accepts at most {MAX_SUBAGENT_ATTACHMENTS} items.")
            parsed_attachments: list[str] = []
            for item in attachments:
                if not isinstance(item, str) or not item.strip():
                    raise AgentToolError("Each entry in attachments must be a non-blank file path string.")
                parsed_attachments.append(item.strip())
            if parsed_attachments:
                clean_attachments = parsed_attachments
        try:  # WS-C4: structured output and a spending ceiling for this subagent
            clean_schema = validate_output_schema(output_schema) if output_schema is not None else None
            clean_budget = parse_budget(budget).as_dict() if budget is not None else None
        except ValueError as exc:
            raise AgentToolError(str(exc)) from exc
        if self._run_subagent is not None:
            # W5: a named teammate of an agent team (only passed when asked, so older callables keep working).
            extra: dict[str, Any] = (
                {"teammate_name": str(teammate_name).strip(), "team_name": str(team_name or "").strip()}
                if teammate_name and str(teammate_name).strip()
                else {}
            )
            if clean_provider is not None:
                extra["provider"] = clean_provider
            if clean_char_name is not None:
                extra["character_name"] = clean_char_name
            if clean_effort is not None:
                extra["effort"] = clean_effort
            if clean_isolation is not None:
                extra["isolation"] = clean_isolation
            if clean_schema is not None:
                extra["output_schema"] = clean_schema
            if clean_budget:
                extra["budget"] = clean_budget
            if clean_access_mode is not None:
                extra["access_mode"] = clean_access_mode
            if clean_attachments is not None:
                extra["attachments"] = clean_attachments
            try:
                return self._run_subagent(
                    clean_type,
                    task.strip(),
                    description=str(description or "").strip(),
                    model_id=clean_model_id,
                    agent_id=clean_agent_id,
                    run_in_background=bool(run_in_background),
                    **extra,
                )
            except TypeError:
                if (
                    clean_schema is not None
                    or clean_budget
                    or clean_access_mode is not None
                    or clean_attachments is not None
                ):
                    raise  # never run without the schema, ceiling, access_mode, or attachments that were asked for
                return self._run_subagent(
                    clean_type,
                    task.strip(),
                    description=str(description or "").strip(),
                    model_id=clean_model_id,
                )
        if self._delegate is not None:
            return self._delegate(clean_type, task.strip())
        raise AgentToolError("Subagents are not available.")

    def check_subagent(
        self,
        agent_id: str | None = None,
        wait_seconds: int = 0,
        agent_ids: list[str] | None = None,
    ) -> ToolOutcome:
        if self._check_subagent is None:
            raise AgentToolError("Subagent inspection is not available.")
        if agent_id is not None and not isinstance(agent_id, str):
            raise AgentToolError("agent_id must be a non-blank string.")
        if agent_ids is not None and not isinstance(agent_ids, (list, tuple)):
            raise AgentToolError("agent_ids must be a list of non-blank strings.")
        raw_ids: list[str] = []
        if isinstance(agent_id, str) and agent_id.strip():
            raw_ids.append(agent_id.strip())
        for item in agent_ids or ():
            if item is not None and not isinstance(item, str):
                raise AgentToolError("agent_ids must be a list of non-blank strings.")
            if isinstance(item, str) and item.strip():
                raw_ids.append(item.strip())
        ids = list(dict.fromkeys(raw_ids))[:16]
        if not ids:
            raise AgentToolError("Pass agent_id or agent_ids.")
        try:
            raw_wait = int(wait_seconds or 0)
        except (TypeError, ValueError) as exc:
            raise AgentToolError("wait_seconds must be an integer between 0 and 60.") from exc
        wait = max(0, min(raw_wait, 60))
        if agent_ids is None:
            return self._check_subagent(ids[0], wait_seconds=wait)
        try:
            return self._check_subagent(ids[0], wait_seconds=wait, agent_ids=ids)
        except TypeError:
            if len(ids) == 1:
                return format_multi_subagent_check(
                    ids, [self._check_subagent(ids[0], wait_seconds=wait)]
                )
            deadline = time.monotonic() + float(wait)
            outcomes: dict[str, ToolOutcome] = {}
            cancel_check = getattr(self, "_cancel_requested", None)
            while True:
                for aid in ids:
                    prev = outcomes.get(aid)
                    if prev is None or prev.payload.get("status") == "running":
                        outcomes[aid] = self._check_subagent(aid, wait_seconds=0)
                if not any(o.payload.get("status") == "running" for o in outcomes.values()):
                    break
                if callable(cancel_check) and cancel_check():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(0.05, remaining))
            return format_multi_subagent_check(ids, [outcomes[aid] for aid in ids])


class AgentInput(ToolInput):
    description: str = Field(description="3-5 word summary.")
    prompt: str = Field(description="Complete instructions; the subagent does not see this conversation.")
    subagent_type: str | None = Field(None, description="Explore, Plan, general-purpose or fork.")
    provider: str | None = Field(
        None,
        description=(
            "Optional provider/CLI id for this call (e.g. 'anthropic', 'openai-codex', 'google-antigravity', "
            "or a configured API provider). When set, model is resolved relative to this provider."
        ),
    )
    model: str | None = Field(
        None,
        description=(
            "Optional model. Relative to `provider` when `provider` is set; for an agent that lists its own "
            "models, one of them (required when it lists several)."
        ),
    )
    effort: Literal["low", "medium", "high", "xhigh", "max", "ultra"] | None = Field(None, description="Optional reasoning effort level for this subagent call.")
    isolation: Literal["none", "worktree"] | None = Field(
        None,
        description="Optional isolation mode: 'worktree' runs the subagent in an isolated Git worktree when enabled in settings.",
    )
    access_mode: Literal["prompt_only", "read_only", "full"] | None = Field(
        None,
        description=ACCESS_MODE_DESCRIPTION,
    )
    attachments: list[str] | None = Field(
        None,
        description=ATTACHMENTS_DESCRIPTION,
    )
    output_schema: dict[str, Any] | None = Field(None, description=OUTPUT_SCHEMA_DESCRIPTION)
    budget: dict[str, float] | None = Field(None, description=BUDGET_DESCRIPTION)
    run_in_background: bool | None = Field(None, description="Return immediately and notify on completion.")
    resume: str | None = Field(
        None,
        description=(
            "agent_id of a subagent that already ran in this conversation, to continue it with everything it already read "
            "and found. Prefer this over a new subagent for a follow-up in the same area."
        ),
    )
    name: str | None = Field(None, description="Name a teammate of an agent team, so the team can message it with SendMessage.")
    team_name: str | None = Field(None, description="The team the named teammate belongs to.")
    character_name: str | None = Field(None, description=CHARACTER_NAME_DESCRIPTION)


# Tool specs, moved from AgentToolset._build_definitions (W4).
SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="create_agent",
        description="Create a specialist subagent. An optional model_id must be a favorite model of the current provider; omit it to use the current model.",
        legacy_schema=_schema({
            "name": {**_TEXT, "description": "Short name, e.g. Researcher"},
            "role": {**_TEXT, "description": "One line describing what this agent is responsible for."},
            "model_id": {**_TEXT, "description": "Optional exact ID of a favorite model from the current provider. Defaults to the current model."},
        }, ("name", "role")),
        handler="create_agent",
        kind="agent",
        policy_tags=("mutates",),
        available=lambda self: (self._create_agent is not None),
        order=350,
    ),
    ToolSpec(
        key="ask_agent",
        description="Send a task to a subagent you created (or a builtin specialist: 'explore', 'plan', 'general', 'fork') and wait for its answer.",
        legacy_schema=_schema({"name": _TEXT, "task": {**_TEXT, "description": "The complete instruction; the subagent cannot see this conversation unless name is 'fork'."}}, ("name", "task")),
        handler="ask_agent",
        kind="agent",
        policy_tags=("mutates",),
        concurrency_safe=True,
        available=lambda self: (self._delegate is not None),
        order=360,
    ),
    ToolSpec(
        key="ask_agents",
        description="Send tasks to several subagents at once and wait for all of them. Use this instead of calling ask_agent repeatedly when the tasks do not depend on each other.",
        legacy_schema=_schema({
            "tasks": {
                "type": "array",
                "items": _schema({"name": _TEXT, "task": {**_TEXT, "description": "The complete instruction; the subagent cannot see this conversation."}}, ("name", "task")),
            },
        }, ("tasks",)),
        handler="ask_agents",
        kind="agent",
        policy_tags=("mutates",),
        concurrency_safe=True,
        available=lambda self: (self._delegate_batch is not None),
        order=370,
    ),
    ToolSpec(
        key="run_subagent",
        description=(
            "Launch or resume a specialized builtin subagent ('explore' for read-only codebase search, 'plan' for "
            "read-only architecture planning, 'general' for multi-step implementation/research, or 'fork' to inherit "
            "the full conversation context) and return its report or background handle. Supports access_mode "
            "('full', 'read_only', or 'prompt_only' with zero tools) and attachments (up to 12 workspace files: "
            "images, text/code, PDF, Office, audio/video — e.g. passing reference and rendered screenshots to a "
            "prompt_only visual validator)."
        ),
        legacy_schema=_schema({
            "subagent_type": {
                "type": "string",
                "description": "A builtin specialist: 'explore' (read-only search), 'plan' (read-only architect), 'general' (full toolset) or 'fork' (inherits parent conversation context); or the name of an agent defined here.",
            },
            "task": {**_TEXT, "description": "Complete task instructions for the subagent."},
            "description": {**_TEXT, "description": "Short 3-5 word summary of what the subagent will do."},
            "provider": {
                **_TEXT,
                "description": (
                    "Optional provider/CLI id for this subagent call (e.g. 'anthropic', 'openai-codex', "
                    "'google-antigravity', or a configured API provider). When set, model_id is relative to this provider."
                ),
            },
            "model_id": {**_TEXT, "description": "Optional. Relative to `provider` when `provider` is set; for an agent that lists its own models, one of them (required when it lists several); otherwise a favorite model ID of the current provider."},
            "effort": {"type": "string", "enum": ["low", "medium", "high", "xhigh", "max", "ultra"], "description": "Optional reasoning effort level for this subagent call."},
            "isolation": {"type": "string", "enum": ["none", "worktree"], "description": "Optional isolation mode ('none' or 'worktree')."},
            "access_mode": {
                "type": "string",
                "enum": ["prompt_only", "read_only", "full"],
                "description": ACCESS_MODE_DESCRIPTION,
            },
            "attachments": {
                "type": "array",
                "items": _TEXT,
                "maxItems": MAX_SUBAGENT_ATTACHMENTS,
                "description": ATTACHMENTS_DESCRIPTION,
            },
            "output_schema": {"type": "object", "description": OUTPUT_SCHEMA_DESCRIPTION},
            "budget": {
                "type": "object",
                "description": BUDGET_DESCRIPTION,
                "properties": {
                    "max_tokens": {"type": "integer", "minimum": 1},
                    "max_seconds": {"type": "number", "minimum": 0},
                    "max_cost_usd": {"type": "number", "minimum": 0},
                },
                "additionalProperties": False,
            },
            "agent_id": {**_TEXT, "description": "Optional agent_id from a previous run_subagent call to resume that subagent with its full prior context preserved. Prefer this over a new subagent for a follow-up in the same area."},
            "run_in_background": {"type": "boolean", "description": "When true, launch the subagent asynchronously in the background and return its agent_id immediately. Use check_subagent (or check_subagent(agent_ids=[...]) for several) to inspect or await its output."},
            "teammate_name": {**_TEXT, "description": "Optional name of a teammate (agent teams); a teammate always runs in the background and can be messaged with send_message."},
            "team_name": {**_TEXT, "description": "Optional team of the named teammate."},
            "character_name": {**_TEXT, "description": CHARACTER_NAME_DESCRIPTION},
        }, ("subagent_type", "task")),
        handler="run_subagent",
        kind="agent",
        input_model=AgentInput,
        public_description=(
            "Delegate a self-contained task to a subagent. Types: 'Explore' (read-only search), 'Plan' "
            "(read-only design), 'general-purpose' (full toolset), 'fork' (inherits conversation). "
            "Supports 'provider'/'model', 'access_mode' ('full'|'read_only'|'prompt_only') and 'attachments' (up to 12 files). "
            "Pass 'resume' with a previous agent_id to continue that subagent with its context instead of starting from zero."
        ),
        policy_tags=("mutates",),
        concurrency_safe=True,
        available=lambda self: (self._run_subagent is not None or self._delegate is not None),
        order=380,
    ),
    ToolSpec(
        key="check_subagent",
        description="Inspect or await one or more background subagents started with run_subagent(run_in_background=true).",
        legacy_schema=_schema({
            "agent_id": {**_TEXT, "description": "The agent_id returned by run_subagent."},
            "agent_ids": {
                "type": "array",
                "items": _TEXT,
                "maxItems": 16,
                "description": "Several background subagents to inspect or await together (wait_seconds waits until all finish).",
            },
            "wait_seconds": {
                "type": "integer",
                "minimum": 0,
                "maximum": 60,
                "description": "Optional seconds to wait for completion (0 polls immediately).",
            },
        }, ()),
        handler="check_subagent",
        kind="agent",
        read_only=True,
        concurrency_safe=True,
        available=lambda self: (self._check_subagent is not None or self._run_subagent is not None),
        order=390,
    ),
)
