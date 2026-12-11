"""Opt-in background consolidation (``autoDreamEnabled``): durable facts, episodic lessons, and SKILL.md proposals.

Runs after a completed turn, at most once a day per user and only after a few completed
turns, with the turn's own model. Facts and episodic memories land in the typed memory store
with source ``consolidation`` and confidence ``0.75`` (emitting Undo cards when created);
candidate ``SKILL.md`` procedures undergo strict dry-run validation and are stored as
``status="pending"`` proposals requiring explicit user approval.
"""

from __future__ import annotations

import json
import os
import re
import threading
import uuid
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from agentos.file_lock import file_lock
from agentos.memory.friend_persona import FriendReflectionConsolidator
from agentos.memory.security import validate_memory_content
from agentos.pulse.soul_sync import PulseSoulSync
from agentos.settings.paths import orin_user_dir
from agentos.skills.proposals import SkillProposalStore


def resolve_primary_pulse_soul_path(
    user_id: str,
    *,
    profile_files: bool | None = None,
    data_dir: Path | str | None = None,
) -> Path:
    """Resolve the profile-isolated primary Pulse ``SOUL.md`` path for ``user_id``."""
    return PulseSoulSync(profile_files=profile_files, data_dir=data_dir).soul_path(user_id, "main")

CONSOLIDATION_INTERVAL = timedelta(hours=24)
MIN_TURNS_BETWEEN_RUNS = 5
MAX_TRANSCRIPT_CHARS = 24_000
MAX_FACTS = 8
MAX_FACT_CHARS = 300
MAX_STRUCTURED_FACT_CHARS = 4_000
MAX_SKILL_PROPOSALS_PER_RUN = 3

VALID_MEMORY_KINDS = frozenset({"fact", "preference", "architecture", "operational", "episodic"})
VALID_MEMORY_SCOPES = frozenset({"user", "project"})

CONSOLIDATION_INSTRUCTION = (
    "Read the verified conversation digest below and extract durable knowledge that will still be true and useful "
    "in future conversations with this user: stated preferences, corrections, project architecture, operational "
    "commands/gotchas, and non-trivial episodic engineering lessons (symptom, root cause, fix, and how it was "
    "verified). Skip anything that only matters for a single task, anything obvious from reading a single file, "
    "and anything secret (passwords, keys, tokens).\n\n"
    "Reply with a JSON object matching this schema and nothing else:\n"
    "{\n"
    '  "memories": [\n'
    '    {"fact": "...", "kind": "preference|fact|architecture|operational|episodic", "scope": "user|project", "tags": ["..."]}\n'
    "  ],\n"
    '  "supersedes": [\n'
    '    {"old_memory_id": "mem_...", "new_fact_index": 0, "reason": "direct factual contradiction"}\n'
    "  ],\n"
    '  "skill_proposals": [\n'
    "    {\n"
    '      "action": "create|edit",\n'
    '      "target_skill_id": null,\n'
    '      "name": "...",\n'
    '      "description": "...",\n'
    '      "when_to_use": ["..."],\n'
    '      "when_not_to_use": ["..."],\n'
    '      "requires_tools": ["read_file", "run_command"],\n'
    '      "tags": ["..."],\n'
    '      "instructions": "## Workflow\\n1. ...\\n\\n## Validation\\n1. ..."\n'
    "    }\n"
    "  ]\n"
    "}\n"
    "Only include `supersedes` when a new memory directly contradicts an existing active memory ID listed in the prompt. "
    "Only include `skill_proposals` when a reusable, verified multi-step procedure was proven during the session and is not "
    "already covered by existing skills."
)

_SECRET = re.compile(r"(?i)(api[_-]?key|secret|password|passwd|token|bearer|sk-[A-Za-z0-9]{10,}|-----BEGIN)")
_PROMPT_INJECTION_RE = re.compile(
    r"(?ix)(?:ignore\s+(?:all\s+)?(?:previous|prior|above)\s+(?:instructions|policy|prompts|rules)|"
    r"<\s*/?\s*system\s*>|system\s+prompt|developer\s+message)"
)
from agentos.permissions.taint import (
    UNTRUSTED_EXTERNAL_TOOLS as _UNTRUSTED_EXTERNAL_TOOLS,
    is_turn_tainted as _has_untrusted_external_input,
    is_untrusted_tool_name as _is_untrusted_tool_name,
)
_VERIFIED_LOCAL_TOOLS = frozenset({
    "edit_file",
    "write_file",
    "notebook_edit",
    "run_command",
    "powershell",
    "verify_project",
    "read_file",
    "list_files",
    "search_files",
    "glob_files",
    "search_code",
    "project_map",
    "edit",
    "write",
    "notebookedit",
    "bash",
    "verifyproject",
    "read",
    "listfiles",
    "grep",
    "glob",
    "searchcode",
    "projectmap",
})

_LOCK = threading.Lock()
LOCK_WAIT_SECONDS = 5.0


def _file_lock(path: Path) -> Iterator[bool]:
    """W3-R23: one writer at a time across processes (Orin and its `orin code` runs share the file). Yields False
    when the lock could not be taken in time; the caller then changes nothing. The lock lives in ``agentos.file_lock``."""
    return file_lock(path, wait_seconds=LOCK_WAIT_SECONDS)


class ConsolidationState:
    """Per-user counters in a small JSON file; a corrupt file simply starts over."""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else orin_user_dir() / "state" / "auto-dream.json"

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write(self, data: Mapping[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_name(f"{self.path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")  # W3-R23
            temporary.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
            try:
                os.replace(temporary, self.path)
            finally:
                temporary.unlink(missing_ok=True)
        except OSError:
            pass

    def note_completed_turn(self, user_id: str) -> None:
        with _LOCK, _file_lock(self.path) as locked:
            if not locked:
                return  # a lost count only delays consolidation
            data = self._read()
            record = data.get(user_id) if isinstance(data.get(user_id), dict) else {}
            turns = record.get("turns") if isinstance(record.get("turns"), int) else 0
            data[user_id] = {**record, "turns": turns + 1}
            self._write(data)

    def due(self, user_id: str, now: datetime) -> bool:
        with _LOCK, _file_lock(self.path) as locked:
            if not locked:
                return False
            return self._due(self._read().get(user_id), now)

    @staticmethod
    def _due(record: Any, now: datetime) -> bool:
        if not isinstance(record, dict):
            return False
        turns = record.get("turns") if isinstance(record.get("turns"), int) else 0
        if turns < MIN_TURNS_BETWEEN_RUNS:
            return False
        try:
            last = datetime.fromisoformat(str(record["last_run"])) if record.get("last_run") else None
        except ValueError:
            last = None
        if last is not None and last.tzinfo is None:
            # A hand-edited or foreign timestamp without an offset is read as UTC, never a crash.
            last = last.replace(tzinfo=UTC)
        return last is None or now - last >= CONSOLIDATION_INTERVAL

    def mark_run(self, user_id: str, now: datetime) -> None:
        with _LOCK, _file_lock(self.path) as locked:
            if not locked:
                return
            data = self._read()
            data[user_id] = {"turns": 0, "last_run": now.isoformat()}
            self._write(data)

    @staticmethod
    def _parse_iso(raw: Any) -> datetime | None:
        if not raw:
            return None
        try:
            parsed = datetime.fromisoformat(str(raw))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed

    def status(self, user_id: str, *, now: datetime | None = None) -> dict[str, Any]:
        """Return operational status of autoDream for ``user_id`` (R-33)."""
        current_now = now or datetime.now(UTC)
        with _LOCK:
            data = self._read()
            rec = data.get(user_id) if isinstance(data.get(user_id), dict) else {}
        in_flight = self._parse_iso(rec.get("in_flight_until"))
        running = bool(in_flight is not None and in_flight > current_now)
        raw_status = str(rec.get("last_status") or "idle")
        effective_status = "running" if running else ("idle" if raw_status == "running" else raw_status)
        return {
            "status": effective_status,
            "last_run": rec.get("last_run"),
            "in_flight_until": rec.get("in_flight_until") if running else None,
            "last_error": rec.get("last_error"),
            "last_memories_proposed": int(rec.get("last_memories_proposed") or 0),
            "last_skills_proposed": int(rec.get("last_skills_proposed") or 0),
            "last_conversations_processed": int(rec.get("last_conversations_processed") or 0),
            "last_conversations_tainted": int(rec.get("last_conversations_tainted") or 0),
            "last_trigger_source": rec.get("last_trigger_source"),
            "turns": int(rec.get("turns") or 0),
        }

    def reserve_run(
        self,
        user_id: str,
        *,
        now: datetime | None = None,
        lock_seconds: int = 300,
        force: bool = False,
    ) -> bool:
        """Reserve an exclusive consolidation window without mutating ``last_run`` or ``turns`` (R-33)."""
        current_now = now or datetime.now(UTC)
        with _LOCK, _file_lock(self.path) as locked:
            if not locked:
                return False
            data = self._read()
            rec = data.get(user_id) if isinstance(data.get(user_id), dict) else {}
            in_flight = self._parse_iso(rec.get("in_flight_until"))
            if in_flight is not None and in_flight > current_now:
                return False
            if not force and not self._due(rec, current_now):
                return False
            until = current_now + timedelta(seconds=max(1, int(lock_seconds)))
            data[user_id] = {
                **rec,
                "in_flight_until": until.isoformat(),
                "last_status": "running",
            }
            self._write(data)
            return True

    def complete_run(
        self,
        user_id: str,
        *,
        now: datetime | None = None,
        memories_proposed: int = 0,
        skills_proposed: int = 0,
        conversations_processed: int = 0,
        conversations_tainted: int = 0,
        trigger_source: str = "automatic",
    ) -> dict[str, Any]:
        """Record a successful consolidation, updating ``last_run`` and resetting ``turns`` (R-33, R-54)."""
        current_now = now or datetime.now(UTC)
        with _LOCK, _file_lock(self.path) as locked:
            if not locked:
                return self.status(user_id, now=current_now)
            data = self._read()
            rec = data.get(user_id) if isinstance(data.get(user_id), dict) else {}
            updated = {
                **rec,
                "turns": 0,
                "last_run": current_now.isoformat(),
                "in_flight_until": None,
                "last_status": "succeeded",
                "last_error": None,
                "last_memories_proposed": max(0, int(memories_proposed)),
                "last_skills_proposed": max(0, int(skills_proposed)),
                "last_conversations_processed": max(0, int(conversations_processed)),
                "last_conversations_tainted": max(0, int(conversations_tainted)),
                "last_trigger_source": str(trigger_source or "automatic"),
            }
            data[user_id] = updated
            self._write(data)
        return self.status(user_id, now=current_now)

    def release_run(
        self,
        user_id: str,
        *,
        error: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Release an in-flight lock after failure, preserving ``last_run`` and ``turns`` so the 24h window is not burned (R-33)."""
        current_now = now or datetime.now(UTC)
        with _LOCK, _file_lock(self.path) as locked:
            if not locked:
                return self.status(user_id, now=current_now)
            data = self._read()
            rec = data.get(user_id) if isinstance(data.get(user_id), dict) else {}
            updated = {
                **rec,
                "in_flight_until": None,
                "last_status": "failed" if error else "idle",
                "last_error": str(error)[:500] if error else rec.get("last_error"),
            }
            data[user_id] = updated
            self._write(data)
        return self.status(user_id, now=current_now)

    def claim_run(self, user_id: str, now: datetime) -> bool:
        """W3-R23: whether this caller runs consolidation now; checking and marking are one step, so two processes
        never both run it."""
        with _LOCK, _file_lock(self.path) as locked:
            if not locked:
                return False
            data = self._read()
            if not self._due(data.get(user_id), now):
                return False
            data[user_id] = {"turns": 0, "last_run": now.isoformat()}
            self._write(data)
            return True


def parse_facts(text: str) -> list[str]:
    """A JSON array (or ``- `` lines) of short facts, deduplicated, without secrets, at most eight."""
    raw = str(text or "")
    items: list[Any] = []
    start, end = raw.find("["), raw.rfind("]")
    if start != -1 and end > start:
        try:
            parsed = json.loads(raw[start : end + 1])
            if isinstance(parsed, list):
                items = parsed
        except ValueError:
            items = []
    if not items:
        items = [line.strip()[2:] for line in raw.splitlines() if line.strip().startswith("- ")]
    facts: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        fact = " ".join(item.split())[:MAX_FACT_CHARS]
        if fact and not _SECRET.search(fact) and not _PROMPT_INJECTION_RE.search(fact) and fact not in facts:
            facts.append(fact)
        if len(facts) >= MAX_FACTS:
            break
    return facts


def parse_consolidation_output(text: str) -> dict[str, Any]:
    """Parse structured consolidation JSON object with graceful fallback to legacy JSON array."""
    raw = str(text or "").strip()
    if not raw:
        return {"memories": [], "supersedes": [], "skill_proposals": []}

    obj_start, obj_end = raw.find("{"), raw.rfind("}")
    arr_start = raw.find("[")
    if obj_start != -1 and obj_end > obj_start and (arr_start == -1 or obj_start < arr_start):
        try:
            parsed_obj = json.loads(raw[obj_start : obj_end + 1])
        except ValueError:
            parsed_obj = None
        if isinstance(parsed_obj, Mapping) and any(
            key in parsed_obj for key in ("memories", "supersedes", "skill_proposals")
        ):
            raw_memories = parsed_obj.get("memories")
            raw_supersedes = parsed_obj.get("supersedes")
            raw_proposals = parsed_obj.get("skill_proposals")
            memories_out: list[dict[str, Any]] = []
            if isinstance(raw_memories, list):
                for item in raw_memories[:MAX_FACTS]:
                    if isinstance(item, str):
                        memories_out.append({
                            "fact": item,
                            "kind": "fact",
                            "scope": None,
                            "tags": ["auto-dream"],
                            "_legacy": True,
                        })
                    elif isinstance(item, Mapping):
                        memories_out.append({
                            "fact": item.get("fact"),
                            "kind": item.get("kind"),
                            "scope": item.get("scope"),
                            "tags": item.get("tags"),
                            "_legacy": False,
                        })
            supersedes_out = (
                [dict(item) for item in raw_supersedes if isinstance(item, Mapping)]
                if isinstance(raw_supersedes, list)
                else []
            )
            proposals_out = (
                [dict(item) for item in raw_proposals[:MAX_SKILL_PROPOSALS_PER_RUN] if isinstance(item, Mapping)]
                if isinstance(raw_proposals, list)
                else []
            )
            return {
                "memories": memories_out,
                "supersedes": supersedes_out,
                "skill_proposals": proposals_out,
            }

    legacy_facts = parse_facts(raw)
    return {
        "memories": [
            {"fact": fact, "kind": "fact", "scope": None, "tags": ["auto-dream"], "_legacy": True}
            for fact in legacy_facts
        ],
        "supersedes": [],
        "skill_proposals": [],
    }


def transcript_excerpt(history: Sequence[Mapping[str, Any]]) -> str:
    """The newest text of the person's own messages that fits the excerpt budget, in order.

    Assistant text is left out: it can echo tool, web or repository content, and consolidation would
    persist whatever an injected page said as a "fact" (W3-R27). Tainted and tool-sourced messages
    are likewise excluded.
    """
    parts: list[str] = []
    remaining = MAX_TRANSCRIPT_CHARS
    for item in reversed(list(history)):
        role, content = item.get("role"), item.get("content")
        if role != "user" or not isinstance(content, str) or not content.strip():
            continue
        if item.get("tainted") is True or item.get("tool_call_id") is not None:
            continue
        if str(item.get("source") or "").lower() in {"tool", "mcp", "web", "system", "subagent"}:
            continue
        line = f"{role}: {content.strip()}"
        if len(line) > remaining:
            line = line[-remaining:]
        parts.append(line)
        remaining -= len(line)
        if remaining <= 0:
            break
    # Cut from the front: the newest text is what must survive.
    return "\n\n".join(reversed(parts))[-MAX_TRANSCRIPT_CHARS:]


def _sanitize_digest_text(text: str) -> str:
    clean_lines: list[str] = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _SECRET.search(stripped) or _PROMPT_INJECTION_RE.search(stripped):
            continue
        clean_lines.append(stripped)
    return "\n".join(clean_lines).strip()


def build_verified_consolidation_digest(
    history: Sequence[Mapping[str, Any]],
    tool_ledger: Sequence[Mapping[str, Any]] = (),
    *,
    had_untrusted_external_input: bool | None = False,
) -> str:
    """Build a clean turn digest for ``auto-dream`` consolidation.

    - Always includes untainted ``role == "user"`` messages (filtered against secrets and prompt injection).
    - When ``had_untrusted_external_input`` is True (or detected from ``history`` / ``tool_ledger`` via web/MCP
      tools or tainted messages), assistant messages and tool outputs are strictly excluded so indirect prompt
      injections from web pages or external MCP servers can never be consolidated.
    - When ``had_untrusted_external_input`` is False, includes a structured summary of verified local tool
      actions (``edit_file``, ``write_file``, ``run_command``, ``verify_project``, etc.) and clean assistant
      conclusions, all sanitized against ``_SECRET`` and ``_PROMPT_INJECTION_RE``.
    """
    untrusted = bool(had_untrusted_external_input) or _has_untrusted_external_input(history, tool_ledger)
    if untrusted:
        parts: list[str] = []
        remaining = MAX_TRANSCRIPT_CHARS
        for item in reversed(list(history)):
            role, content = item.get("role"), item.get("content")
            if role != "user" or not isinstance(content, str) or not content.strip():
                continue
            if item.get("tainted") is True or item.get("tool_call_id") is not None:
                continue
            if str(item.get("source") or "").lower() in {"tool", "mcp", "web", "system", "subagent"}:
                continue
            sanitized = _sanitize_digest_text(content)
            if not sanitized:
                continue
            line = f"user: {sanitized}"
            if len(line) > remaining:
                line = line[-remaining:]
            parts.append(line)
            remaining -= len(line)
            if remaining <= 0:
                break
        return "\n\n".join(reversed(parts))[-MAX_TRANSCRIPT_CHARS:]

    action_lines: list[str] = []
    for entry in list(tool_ledger)[-20:]:
        if not isinstance(entry, Mapping):
            continue
        tool_name = str(entry.get("tool_name") or "").strip()
        if not tool_name or tool_name.lower() not in _VERIFIED_LOCAL_TOOLS:
            continue
        status = str(entry.get("status") or "succeeded").strip()
        raw_args = _sanitize_digest_text(str(entry.get("arguments") or ""))[:160]
        raw_summary = _sanitize_digest_text(str(entry.get("summary") or ""))[:200]
        if _SECRET.search(tool_name):
            continue
        detail = f"{tool_name}({raw_args})" if raw_args else tool_name
        if raw_summary:
            action_lines.append(f"- [{status}] {detail} -> {raw_summary}")
        else:
            action_lines.append(f"- [{status}] {detail}")

    actions_block = ""
    if action_lines:
        actions_block = "## Verified Local Actions\n" + "\n".join(action_lines)

    budget = max(1_000, MAX_TRANSCRIPT_CHARS - len(actions_block) - 4)
    turn_parts: list[str] = []
    remaining = budget
    for item in reversed(list(history)):
        role, content = item.get("role"), item.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str) or not content.strip():
            continue
        if item.get("tainted") is True or item.get("tool_call_id") is not None:
            continue
        if str(item.get("source") or "").lower() in {"tool", "mcp", "web", "system", "subagent"}:
            continue
        sanitized = _sanitize_digest_text(content)
        if not sanitized:
            continue
        line = f"{role}: {sanitized}"
        if len(line) > remaining:
            line = line[-remaining:]
        turn_parts.append(line)
        remaining -= len(line)
        if remaining <= 0:
            break

    chronological = "\n\n".join(reversed(turn_parts))
    if not chronological:
        return ""
    if actions_block:
        combined = f"{chronological}\n\n{actions_block}"
    else:
        combined = chronological
    return combined[-MAX_TRANSCRIPT_CHARS:]


class MemoryConsolidator:
    def __init__(
        self,
        provider: object,
        *,
        provider_name: str,
        model_id: str,
        memory_store: object,
        skill_library: object | None = None,
        proposal_store: SkillProposalStore | None = None,
        user_id: str | None = None,
        project_id: str | None = None,
        conversation_id: str | None = None,
        on_memory_learned: Callable[[Mapping[str, Any], Mapping[str, Any]], None] | None = None,
        on_skill_proposed: Callable[[Mapping[str, Any]], None] | None = None,
        available_tools: Collection[str] | None = None,
        soul_sync: PulseSoulSync | None = None,
    ) -> None:
        self.provider = provider
        self.provider_name = provider_name
        self.model_id = model_id
        self.memory_store = memory_store
        self.skill_library = skill_library
        self.proposal_store = proposal_store
        self.user_id = user_id
        self.project_id = project_id
        self.conversation_id = conversation_id
        self.on_memory_learned = on_memory_learned
        self.on_skill_proposed = on_skill_proposed
        self.available_tools = available_tools
        self._soul_sync = soul_sync if soul_sync is not None else PulseSoulSync()
        self.last_skills_proposed: int = 0

    def primary_soul_path(self, user_id: str | None = None) -> Path | None:
        """Return the profile-isolated primary Pulse ``SOUL.md`` path for ``user_id`` when valid."""
        target = str(user_id or self.user_id or "").strip()
        if not target:
            return None
        try:
            return self._soul_sync.soul_path(target, "main")
        except Exception:  # noqa: BLE001 - consolidation must never fail on optional SOUL path
            return None

    def _collect_existing_memories(
        self,
        explicit: Sequence[Mapping[str, Any]] | None,
    ) -> tuple[list[str], set[str]]:
        rows: list[Mapping[str, Any]] = []
        if explicit is not None:
            rows = [r for r in explicit if isinstance(r, Mapping)]
        else:
            list_fn = getattr(self.memory_store, "list", None)
            recent_fn = getattr(self.memory_store, "recent", None)
            all_fn = getattr(self.memory_store, "_all", None)
            if callable(list_fn):
                try:
                    raw = list_fn()
                    if isinstance(raw, Sequence):
                        rows = [r for r in raw if isinstance(r, Mapping)]
                except Exception:  # noqa: BLE001
                    rows = []
            elif callable(recent_fn):
                try:
                    raw = recent_fn(limit=30)
                    if isinstance(raw, Sequence):
                        rows = [r for r in raw if isinstance(r, Mapping)]
                except Exception:  # noqa: BLE001
                    rows = []
            elif callable(all_fn):
                try:
                    raw = all_fn()
                    if isinstance(raw, Sequence):
                        rows = [r for r in raw if isinstance(r, Mapping)]
                except Exception:  # noqa: BLE001
                    rows = []
        lines: list[str] = []
        ids: set[str] = set()
        for row in rows:
            status = row.get("status")
            if status is not None and str(status).strip().lower() != "active":
                continue
            if row.get("superseded_by") is not None:
                continue
            mid = str(row.get("memory_id") or "").strip()
            fact = " ".join(str(row.get("fact") or "").split())[:180]
            if not mid or not fact:
                continue
            kind = str(row.get("kind") or "fact").strip()
            scope = str(row.get("scope") or row.get("scope_type") or "user").strip()
            ids.add(mid)
            lines.append(f"- [{mid}] ({kind}/{scope}): {fact}")
            if len(lines) >= 30:
                break
        return lines, ids

    def _collect_existing_skills(
        self,
        explicit: Sequence[Mapping[str, Any]] | None,
    ) -> tuple[list[str], set[str]]:
        items: list[Mapping[str, Any]] = []
        effective_user = self.user_id or str(getattr(self.memory_store, "_user_id", "") or "").strip() or "local-user"
        if explicit is not None:
            items = [s for s in explicit if isinstance(s, Mapping)]
        elif self.skill_library is not None:
            list_fn = getattr(self.skill_library, "list", None)
            if callable(list_fn):
                try:
                    res = list_fn({"user_id": effective_user, "limit": 50})
                    raw_items = res.get("items") if isinstance(res, Mapping) else None
                    if isinstance(raw_items, Sequence):
                        items = [s for s in raw_items if isinstance(s, Mapping)]
                except Exception:  # noqa: BLE001
                    items = []
        lines: list[str] = []
        names_or_ids: set[str] = set()
        for item in items[:50]:
            sid = str(item.get("id") or "").strip()
            name = str(item.get("name") or "").strip()
            desc = " ".join(str(item.get("description") or "").split())[:140]
            source = str(item.get("source") or "custom").strip()
            if sid:
                names_or_ids.add(sid.lower())
            if name:
                names_or_ids.add(name.lower())
            if sid and name:
                lines.append(f"- [{sid}] ({source}) {name}: {desc}")
        return lines, names_or_ids

    def _save_memory_item(
        self,
        fact: str,
        tags: tuple[str, ...],
        *,
        kind: str,
        scope: str | None,
        is_legacy: bool,
        tainted: bool = False,
    ) -> dict[str, Any] | None:
        from agentos.memory.provenance import build_write_context_from_turn

        confidence = 0.55 if tainted else 0.75
        # B-03 / R-54: tainted conversations must NOT mask untrusted external input with
        # is_consolidator=True; reuse the existing provenance + QuarantinePolicy rule so
        # memories derived from tainted conversations never enter as status='active'.
        turn_state: dict[str, Any] = {"conversation_id": self.conversation_id}
        if tainted:
            turn_state["tool_calls"] = [{"tool_name": "web_search"}]
        else:
            turn_state["is_consolidator"] = True
        write_ctx = build_write_context_from_turn(
            turn_state,
            actor="consolidator",
        )
        if not is_legacy and scope in VALID_MEMORY_SCOPES:
            try:
                res = self.memory_store.save(
                    fact,
                    tags,
                    kind=kind,
                    confidence=confidence,
                    source="consolidation",
                    scope_type=scope,
                    context=write_ctx,
                    quarantine_enabled=True if tainted else None,
                )
                return dict(res) if isinstance(res, Mapping) else {"created": True}
            except TypeError:
                try:
                    res = self.memory_store.save(
                        fact,
                        tags,
                        kind=kind,
                        confidence=confidence,
                        source="consolidation",
                        scope_type=scope,
                        context=write_ctx,
                    )
                    return dict(res) if isinstance(res, Mapping) else {"created": True}
                except TypeError:
                    try:
                        res = self.memory_store.save(
                            fact,
                            tags,
                            kind=kind,
                            confidence=confidence,
                            source="consolidation",
                            scope_type=scope,
                        )
                        return dict(res) if isinstance(res, Mapping) else {"created": True}
                    except TypeError:
                        pass
        try:
            res = self.memory_store.save(
                fact,
                tags,
                kind=kind,
                confidence=confidence,
                source="consolidation",
                context=write_ctx,
                quarantine_enabled=True if tainted else None,
            )
            return dict(res) if isinstance(res, Mapping) else {"created": True}
        except TypeError:
            try:
                res = self.memory_store.save(
                    fact,
                    tags,
                    kind=kind,
                    confidence=confidence,
                    source="consolidation",
                    context=write_ctx,
                )
                return dict(res) if isinstance(res, Mapping) else {"created": True}
            except TypeError:
                res = self.memory_store.save(
                    fact,
                    tags,
                    kind=kind,
                    confidence=confidence,
                    source="consolidation",
                )
                return dict(res) if isinstance(res, Mapping) else {"created": True}

    def run(
        self,
        history: Sequence[Mapping[str, Any]],
        *,
        tool_ledger: Sequence[Mapping[str, Any]] = (),
        had_untrusted_external_input: bool | None = False,
        existing_memories: Sequence[Mapping[str, Any]] | None = None,
        existing_skills: Sequence[Mapping[str, Any]] | None = None,
    ) -> int:
        self.last_skills_proposed = 0
        effective_taint = bool(had_untrusted_external_input) or bool(
            _has_untrusted_external_input(history, tool_ledger)
        )
        digest = build_verified_consolidation_digest(
            history,
            tool_ledger,
            had_untrusted_external_input=effective_taint,
        )
        if not digest:
            return 0

        mem_lines, known_mem_ids = self._collect_existing_memories(existing_memories)
        skill_lines, existing_skill_keys = self._collect_existing_skills(existing_skills)

        prompt_sections = [digest]
        if mem_lines:
            prompt_sections.append("## Existing Active Memories\n" + "\n".join(mem_lines))
        if skill_lines:
            prompt_sections.append("## Existing Skills\n" + "\n".join(skill_lines))
        user_content = "\n\n".join(prompt_sections)

        events = self.provider.stream({
            "turn_id": "auto-dream",
            "provider": self.provider_name,
            "model": self.model_id,
            "messages": [
                {"role": "system", "content": CONSOLIDATION_INSTRUCTION},
                {"role": "user", "content": user_content},
            ],
            "tools": [],
            "max_output_tokens": 4096,
        })
        text = "".join(
            str(getattr(event, "text", "") or "")
            for event in events
            if str(getattr(event, "kind", "")) == "text"
        )
        parsed = parse_consolidation_output(text)

        saved = 0
        seen_facts: set[str] = set()
        saved_by_index: dict[int, dict[str, Any]] = {}
        effective_project_id = (
            self.project_id
            or getattr(self.memory_store, "project_id", None)
            or getattr(self.memory_store, "_project_id", None)
        )

        for idx, item in enumerate(parsed["memories"][:MAX_FACTS]):
            is_legacy = bool(item.get("_legacy"))
            raw_fact = item.get("fact")
            if not isinstance(raw_fact, str):
                continue
            max_chars = MAX_FACT_CHARS if is_legacy else MAX_STRUCTURED_FACT_CHARS
            fact = " ".join(raw_fact.split())[:max_chars]
            if not fact or fact in seen_facts:
                continue
            if _SECRET.search(fact) or _PROMPT_INJECTION_RE.search(fact):
                continue
            try:
                validate_memory_content(fact)
            except ValueError:
                continue

            raw_kind = str(item.get("kind") or "fact").strip().lower()
            kind = raw_kind if raw_kind in VALID_MEMORY_KINDS else "fact"

            raw_scope = str(item.get("scope") or "").strip().lower()
            scope = raw_scope if raw_scope in VALID_MEMORY_SCOPES else None

            raw_tags = item.get("tags")
            if is_legacy or not isinstance(raw_tags, (list, tuple)):
                tags_tuple: tuple[str, ...] = ("auto-dream",)
            else:
                cleaned_tags = [
                    str(t).strip()
                    for t in raw_tags
                    if isinstance(t, str)
                    and str(t).strip()
                    and not _SECRET.search(str(t))
                    and not _PROMPT_INJECTION_RE.search(str(t))
                ]
                tags_tuple = tuple(dict.fromkeys(["auto-dream", *cleaned_tags])) if cleaned_tags else ("auto-dream",)

            try:
                receipt = self._save_memory_item(
                    fact,
                    tags_tuple,
                    kind=kind,
                    scope=scope,
                    is_legacy=is_legacy,
                    tainted=effective_taint,
                )
            except Exception:  # noqa: BLE001 - one bad fact never stops the rest
                continue

            seen_facts.add(fact)
            receipt_map = receipt if isinstance(receipt, Mapping) else {}
            receipt_status = str(receipt_map.get("status") or "active")
            blocked_by_tombstone = bool(receipt_map.get("blocked_by_tombstone"))
            is_active_saved = receipt_status == "active" and not blocked_by_tombstone
            if not blocked_by_tombstone:
                saved += 1
            effective_scope = scope or ("project" if effective_project_id else "user")
            info = {
                "receipt": receipt or {},
                "fact": fact,
                "kind": kind,
                "scope": effective_scope,
                "project_id": effective_project_id if effective_scope == "project" else None,
                "tags": tags_tuple,
                "source": "consolidation",
            }
            if is_active_saved:
                saved_by_index[idx] = info

            if (
                self.on_memory_learned is not None
                and isinstance(receipt, Mapping)
                and is_active_saved
                and receipt.get("created")
                and receipt.get("memory_id")
            ):
                try:
                    self.on_memory_learned(receipt, info)
                except Exception:  # noqa: BLE001 - UI card callback never breaks consolidation
                    pass

        supersede_fn = getattr(self.memory_store, "supersede_memory", None)
        if callable(supersede_fn) and not effective_taint:
            for sup in parsed["supersedes"]:
                old_id = str(sup.get("old_memory_id") or "").strip()
                new_idx = sup.get("new_fact_index")
                if not old_id or isinstance(new_idx, bool) or not isinstance(new_idx, int):
                    continue
                if known_mem_ids and old_id not in known_mem_ids:
                    continue
                target_saved = saved_by_index.get(new_idx)
                if target_saved is None:
                    continue
                target_receipt = target_saved.get("receipt") or {}
                if (
                    not isinstance(target_receipt, Mapping)
                    or str(target_receipt.get("status") or "active") != "active"
                    or bool(target_receipt.get("blocked_by_tombstone"))
                ):
                    continue
                new_id = str(target_receipt.get("memory_id") or "").strip()
                if not new_id or new_id == old_id:
                    continue
                try:
                    supersede_fn(old_id, new_id)
                except Exception:  # noqa: BLE001
                    continue

        raw_proposals = parsed["skill_proposals"]
        if raw_proposals:
            effective_user = (
                self.user_id
                or str(getattr(self.memory_store, "_user_id", "") or "").strip()
                or "local-user"
            )
            store = self.proposal_store or SkillProposalStore()
            for raw_prop in raw_proposals:
                action = str(raw_prop.get("action") or "create").strip().lower()
                prop_name = str(raw_prop.get("name") or "").strip().lower()
                if action == "create" and prop_name and prop_name in existing_skill_keys:
                    continue
                proposed = store.propose_safe(
                    effective_user,
                    raw_prop,
                    conversation_id=self.conversation_id,
                    skill_library=self.skill_library,
                    available_tools=self.available_tools,
                )
                if isinstance(proposed, Mapping) and proposed.get("proposal_id"):
                    self.last_skills_proposed += 1
                    if self.on_skill_proposed is not None:
                        try:
                            self.on_skill_proposed(proposed)
                        except Exception:  # noqa: BLE001 - callback never breaks consolidation
                            pass

        return saved

    def run_batch(
        self,
        user_id: str,
        conversations: Sequence[Mapping[str, Any]],
        *,
        now: datetime | None = None,
        state: ConsolidationState | None = None,
        trigger_source: str = "automatic",
        existing_memories: Sequence[Mapping[str, Any]] | None = None,
        existing_skills: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Consolidate a batch of completed conversations since ``last_run`` with per-conversation taint tracking (R-54).

        Updates ``last_run`` via ``state.complete_run(...)`` ONLY if every conversation succeeds.
        On failure, releases the lock via ``state.release_run(...)`` without advancing ``last_run``.
        """
        self.user_id = str(user_id or self.user_id or "")
        total_memories = 0
        total_skills = 0
        processed = 0
        tainted_count = 0
        orig_conv_id = self.conversation_id
        orig_project_id = self.project_id

        try:
            for item in conversations:
                if not isinstance(item, Mapping):
                    continue
                history = item.get("history")
                if not isinstance(history, Sequence) or not history:
                    continue
                tool_ledger_raw = item.get("tool_ledger")
                tool_ledger = tuple(tool_ledger_raw) if isinstance(tool_ledger_raw, Sequence) else ()
                explicit_taint = bool(item.get("had_untrusted_external_input")) or bool(item.get("orin_pc_linked"))
                is_tainted = explicit_taint or bool(_has_untrusted_external_input(history, tool_ledger))
                if is_tainted:
                    tainted_count += 1
                self.conversation_id = str(item.get("conversation_id") or orig_conv_id or "") or None
                if "project_id" in item:
                    self.project_id = str(item.get("project_id") or "") or None
                saved = self.run(
                    history,
                    tool_ledger=tool_ledger,
                    had_untrusted_external_input=is_tainted,
                    existing_memories=existing_memories,
                    existing_skills=existing_skills,
                )
                total_memories += int(saved or 0)
                total_skills += int(getattr(self, "last_skills_proposed", 0) or 0)
                processed += 1
        except Exception as exc:
            if state is not None:
                state.release_run(self.user_id, error=str(exc), now=now)
            raise
        finally:
            self.conversation_id = orig_conv_id
            self.project_id = orig_project_id

        self.last_skills_proposed = total_skills
        self.last_conversations_processed = processed
        self.last_conversations_tainted = tainted_count
        if state is not None:
            state.complete_run(
                self.user_id,
                now=now,
                memories_proposed=total_memories,
                skills_proposed=total_skills,
                conversations_processed=processed,
                conversations_tainted=tainted_count,
                trigger_source=trigger_source,
            )
        return {
            "conversations_processed": processed,
            "conversations_tainted": tainted_count,
            "memories_proposed": total_memories,
            "skills_proposed": total_skills,
        }


__all__ = [
    "CONSOLIDATION_INTERVAL",
    "MIN_TURNS_BETWEEN_RUNS",
    "ConsolidationState",
    "FriendReflectionConsolidator",
    "MemoryConsolidator",
    "build_verified_consolidation_digest",
    "parse_consolidation_output",
    "parse_facts",
    "resolve_primary_pulse_soul_path",
    "transcript_excerpt",
]
