"""What a turn keeps for later (the working state a compaction summary carries, full tool outputs on disk).

Methods of AgentToolset that live in their own module.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import time
from datetime import UTC, datetime
from typing import Mapping
from uuid import uuid4

from agentos.agentic.tools._shared import ToolOutcome
from agentos.agentic.tools.public_names import public_name as _public_tool_name
from agentos.redaction import redact_text

RECENT_ACTIONS_KEPT = 5
TOOL_OUTPUT_TTL_DAYS = 7
TOOL_OUTPUTS_DIR = ".orin/tool-outputs"
_SAFE_CALL_ID_RE = re.compile(r"[^A-Za-z0-9._-]")


def conversation_output_hash(conversation_id: str | None) -> str:
    raw = str(conversation_id or "default").strip() or "default"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def sanitize_call_id(call_id: str) -> str:
    cleaned = _SAFE_CALL_ID_RE.sub("_", str(call_id or "")).strip("._-")[:96]
    return cleaned or f"call_{uuid4().hex[:12]}"


def conversation_outputs_dir(workspace_root: Path | str, conversation_id: str | None) -> Path:
    return Path(workspace_root) / TOOL_OUTPUTS_DIR / conversation_output_hash(conversation_id)


def persist_pruned_tool_output(
    workspace_root: Path | str,
    conversation_id: str | None,
    call_id: str,
    tool_name: str,
    arguments_summary: str,
    content: str,
) -> Path:
    """Atomically store a redacted pruned tool output scoped to ``conversation_id`` (R-19)."""
    from agentos.agentic.git_exclude import ensure_orin_excluded

    out_dir = conversation_outputs_dir(workspace_root, conversation_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        ensure_orin_excluded(Path(workspace_root))
    except Exception:
        pass
    safe_id = sanitize_call_id(call_id)
    target = out_dir / f"{safe_id}.json"
    record = {
        "call_id": str(call_id),
        "tool_name": str(tool_name or ""),
        "arguments_summary": redact_text(str(arguments_summary or ""))[:500],
        "created_at": datetime.now(UTC).isoformat(),
        "content": redact_text(str(content or "")),
    }
    tmp = out_dir / f".{safe_id}.{uuid4().hex[:8]}.part"
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8", errors="replace")
    os.replace(tmp, target)
    return target


def purge_expired_tool_outputs(
    workspace_root: Path | str,
    *,
    max_age_days: float = TOOL_OUTPUT_TTL_DAYS,
    now: float | None = None,
) -> int:
    """Remove tool output files older than ``max_age_days`` and prune empty directories (R-19)."""
    base = Path(workspace_root) / TOOL_OUTPUTS_DIR
    if not base.is_dir() or base.is_symlink():
        return 0
    cutoff = (time.time() if now is None else float(now)) - (max(0.0, float(max_age_days)) * 86400.0)
    removed = 0
    for root_dir, dirnames, filenames in os.walk(base, topdown=False):
        root_path = Path(root_dir)
        if root_path.is_symlink():
            continue
        for fname in filenames:
            entry = root_path / fname
            try:
                if entry.is_symlink() or not entry.is_file():
                    continue
                if entry.stat().st_mtime < cutoff:
                    entry.unlink()
                    removed += 1
            except OSError:
                continue
        if root_path != base:
            try:
                if not any(root_path.iterdir()):
                    root_path.rmdir()
            except OSError:
                pass
    return removed


class WorkingStateTools:
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def _persist_truncated_output(
        self,
        tool_name: str,
        full_content: str,
        *,
        call_id: str | None = None,
    ) -> str | None:
        """Persist redacted full untruncated tool output inside .orin/tool-outputs/<conv_hash>/."""
        try:
            conv_hash = conversation_output_hash(getattr(self, "conversation_id", None))
            rel_dir = f"{TOOL_OUTPUTS_DIR}/{conv_hash}"
            out_dir = self.workspace.resolve(rel_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            safe_name = re.sub(r"[^A-Za-z0-9_-]", "_", tool_name)[:32] or "tool"
            suffix = sanitize_call_id(call_id) if call_id else uuid4().hex[:12]
            rel_path = f"{rel_dir}/{safe_name}-{suffix}.txt"
            target = self.workspace.resolve(rel_path)
            redacted = redact_text(str(full_content or ""))
            tmp = target.with_name(f".{target.name}.{uuid4().hex[:6]}.part")
            tmp.write_text(redacted, encoding="utf-8", errors="replace")
            os.replace(tmp, target)
            return rel_path
        except Exception:
            return None

    def _note_recent_action(self, internal: str, outcome: ToolOutcome) -> None:
        summary = " ".join(str(outcome.summary or "").split())[:160]
        line = f"{_public_tool_name(internal)} ({outcome.status}){': ' + summary if summary else ''}"
        actions = self.__dict__.setdefault("_recent_actions", [])
        actions.append(line)
        del actions[:-RECENT_ACTIONS_KEPT]

    def _working_state_section(self) -> str:
        """What the runtime knows for certain about the work, so a summary cannot lose it.

        Written by the runtime, not the model: live background processes (pid, command, log, last line),
        the files this turn wrote and the last actions. Losing these after a compaction is what made a model
        start a running job again or re-read files it had already produced.
        """
        lines: list[str] = []
        try:
            manifest = self._load_process_manifest()
        except Exception:
            manifest = {}
        processes: list[str] = []
        for pid_text, info in list(manifest.items())[-10:]:
            try:
                pid = int(pid_text)
            except (TypeError, ValueError):
                continue
            if not isinstance(info, Mapping) or not self._background_status(pid)[0]:
                continue
            log_rel = str(info.get("log_path") or "")
            last_line = ""
            if log_rel:
                try:
                    tail, _ = self.workspace.read_text(log_rel)
                    last_line = next((item.strip() for item in reversed(tail[-4000:].splitlines()) if item.strip()), "")
                except Exception:
                    last_line = ""
            command = " ".join(str(info.get("command") or "").split())[:160]
            row = f"- pid {pid}: `{command}`" + (f" (log: {log_rel})" if log_rel else "")
            if last_line:
                row += f"; last line: {last_line[:200]}"
            processes.append(row)
        if processes:
            lines.append("Background processes still running (do not start them again; read their output instead):")
            lines.extend(processes)
        written = sorted(str(path) for path in getattr(self, "_changed_paths", ()) if str(path).strip())
        if written:
            lines.append("Files written in this turn: " + ", ".join(f"`{path}`" for path in written[:40]))
        actions = list(getattr(self, "_recent_actions", ()))
        if actions:
            lines.append("Last actions:")
            lines.extend(f"- {item}" for item in actions)
        return "### Working State (from the runtime)\n" + "\n".join(lines) if lines else ""
