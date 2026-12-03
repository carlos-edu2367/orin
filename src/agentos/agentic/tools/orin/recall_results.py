"""Reversible tool-output recall: ``recall_earlier_results`` (Onda 2 / R-19)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agentos.agentic.tools._shared import AgentToolError, _TEXT, _schema
from agentos.agentic.tools.orin.working_state import (
    conversation_outputs_dir,
    sanitize_call_id,
)
from agentos.agentic.tools.spec import ToolSpec
from agentos.redaction import redact_text

RECALL_MAX_CHARS = 20_000
RECALL_MAX_MATCHES = 3


class RecallEarlierResultsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    call_id: str | None = Field(
        default=None,
        description="Exact call_id from a cleared tool-result marker to retrieve verbatim.",
    )
    query: str | None = Field(
        default=None,
        description="Keywords to search across earlier cleared tool outputs in this conversation (all words must match).",
    )


def _format_single_result(call_id: str, tool_name: str, content: str, *, budget: int = RECALL_MAX_CHARS) -> str:
    header = f'Result of {tool_name or "tool"} (call_id "{call_id}"):\n'
    text = str(content or "")
    avail = max(0, budget - len(header))
    if len(text) > avail:
        suffix = f"\n[Cut here: showing {avail} of {len(text)} chars]"
        body = text[: max(0, avail - len(suffix))] + suffix
    else:
        body = text
    return header + body


def _load_disk_records(workspace_root: Path, conversation_id: str | None) -> list[dict[str, Any]]:
    out_dir = conversation_outputs_dir(workspace_root, conversation_id)
    if not out_dir.is_dir() or out_dir.is_symlink():
        return []
    entries: list[tuple[float, dict[str, Any]]] = []
    for path in out_dir.glob("*.json"):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            loaded = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict) and loaded.get("call_id"):
                entries.append((path.stat().st_mtime, loaded))
        except Exception:
            continue
    # Newest first
    entries.sort(key=lambda item: item[0], reverse=True)
    return [item[1] for item in entries]


def _load_db_step_records(chat_store: Any, conversation_id: str | None) -> list[dict[str, Any]]:
    if chat_store is None or not conversation_id:
        return []
    engine = getattr(chat_store, "_engine", None)
    if engine is None:
        return []
    try:
        import sqlalchemy as sa
        from agentos.persistence.postgres.schema import conversation_turn_steps

        with engine.connect() as conn:
            rows = conn.execute(
                sa.select(conversation_turn_steps)
                .where(conversation_turn_steps.c.conversation_id == str(conversation_id))
                .order_by(conversation_turn_steps.c.id.desc())
                .limit(100)
            ).mappings().all()
        records: list[dict[str, Any]] = []
        for row in rows:
            payload = row.get("payload")
            if not isinstance(payload, dict):
                continue
            cid = str(payload.get("call_id") or payload.get("tool_call_id") or "").strip()
            content = payload.get("content")
            if not cid or not isinstance(content, str) or not content:
                continue
            records.append({
                "call_id": cid,
                "tool_name": str(payload.get("tool_name") or payload.get("name") or ""),
                "arguments_summary": redact_text(str(payload.get("arguments_summary") or ""))[:500],
                "content": redact_text(content),
            })
        return records
    except Exception:
        return []


class RecallEarlierResultsTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def recall_earlier_results(
        self,
        call_id: str | None = None,
        query: str | None = None,
    ) -> dict[str, Any]:
        clean_call_id = str(call_id or "").strip() or None
        clean_query = str(query or "").strip() or None
        if not clean_call_id and not clean_query:
            raise AgentToolError(
                "Provide either 'call_id' or 'query' to recall an earlier tool output.",
                error_code="INVALID_ARGUMENTS",
            )

        ws_root = self.workspace.root
        conv_id = getattr(self, "conversation_id", None)
        chat_store = getattr(self, "_chat_store", None)

        if clean_call_id:
            # 1. Exact file lookup under current conversation's isolated directory
            out_dir = conversation_outputs_dir(ws_root, conv_id)
            candidate = out_dir / f"{sanitize_call_id(clean_call_id)}.json"
            record: dict[str, Any] | None = None
            if candidate.is_file() and not candidate.is_symlink():
                try:
                    loaded = json.loads(candidate.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(loaded, dict):
                        record = loaded
                except Exception:
                    record = None
            if record is None:
                for item in _load_disk_records(ws_root, conv_id):
                    if str(item.get("call_id") or "") == clean_call_id:
                        record = item
                        break
            if record is None:
                for item in _load_db_step_records(chat_store, conv_id):
                    if str(item.get("call_id") or "") == clean_call_id:
                        record = item
                        break
            if record is None:
                return {
                    "summary": f"Resultado {clean_call_id} não encontrado",
                    "content": f'No earlier tool output with call_id "{clean_call_id}" was found in this conversation.',
                    "payload": {"tool_kind": "memory", "call_id": clean_call_id, "found": False},
                }
            formatted = _format_single_result(
                clean_call_id,
                str(record.get("tool_name") or ""),
                str(record.get("content") or ""),
                budget=RECALL_MAX_CHARS,
            )
            return {
                "summary": f"Recuperado resultado de {record.get('tool_name') or clean_call_id}",
                "content": formatted,
                "payload": {
                    "tool_kind": "memory",
                    "call_id": clean_call_id,
                    "tool_name": str(record.get("tool_name") or ""),
                    "found": True,
                },
            }

        # Keyword search across current conversation's cleared outputs
        assert clean_query is not None
        words = [w.lower() for w in clean_query.split() if w.strip()]
        seen_ids: set[str] = set()
        combined: list[dict[str, Any]] = []
        for rec in (*_load_disk_records(ws_root, conv_id), *_load_db_step_records(chat_store, conv_id)):
            cid = str(rec.get("call_id") or "").strip()
            if not cid or cid in seen_ids:
                continue
            if str(rec.get("tool_name") or "") == "recall_earlier_results":
                continue
            seen_ids.add(cid)
            combined.append(rec)

        matches: list[dict[str, Any]] = []
        for rec in combined:
            haystack = " ".join((
                str(rec.get("tool_name") or ""),
                str(rec.get("arguments_summary") or ""),
                str(rec.get("content") or ""),
            )).lower()
            if all(word in haystack for word in words):
                matches.append(rec)
                if len(matches) >= RECALL_MAX_MATCHES:
                    break

        if not matches:
            return {
                "summary": f"Nenhum resultado anterior encontrado para '{clean_query[:60]}'",
                "content": f'No earlier tool outputs in this conversation matched query "{clean_query}".',
                "payload": {"tool_kind": "memory", "query": clean_query, "matches": 0},
            }

        per_match_budget = max(500, RECALL_MAX_CHARS // len(matches))
        sections = [
            _format_single_result(
                str(m.get("call_id") or ""),
                str(m.get("tool_name") or ""),
                str(m.get("content") or ""),
                budget=per_match_budget,
            )
            for m in matches
        ]
        joined = "\n\n---\n\n".join(sections)
        if len(joined) > RECALL_MAX_CHARS:
            joined = joined[:RECALL_MAX_CHARS]
        return {
            "summary": f"{len(matches)} resultado(s) anterior(es) recuperado(s)",
            "content": joined,
            "payload": {
                "tool_kind": "memory",
                "query": clean_query,
                "matches": len(matches),
                "call_ids": [str(m.get("call_id") or "") for m in matches],
            },
        }


SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="recall_earlier_results",
        description=(
            "Retrieve an earlier cleared tool result from this conversation by exact call_id "
            "or keyword query without re-running the original tool."
        ),
        legacy_schema=_schema(
            {
                "call_id": _TEXT,
                "query": _TEXT,
            },
            (),
        ),
        handler="recall_earlier_results",
        kind="memory",
        read_only=True,
        concurrency_safe=True,
        max_result_chars=RECALL_MAX_CHARS,
        policy_tags=("memory", "readonly"),
        order=345,
        input_model=RecallEarlierResultsInput,
        public_description=(
            "Retrieve an earlier cleared tool result from this conversation by exact call_id "
            "or keyword query without re-running the original tool."
        ),
    ),
)

__all__ = [
    "RECALL_MAX_CHARS",
    "RECALL_MAX_MATCHES",
    "RecallEarlierResultsInput",
    "RecallEarlierResultsTools",
    "SPECS",
]
