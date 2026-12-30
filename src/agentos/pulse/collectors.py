"""Deterministic Stage-1 (Observe) Zero-LLM delta collectors for Orin Pulse.

Every collector operates strictly O(delta) over ``pulse_observation_cursors`` with
double ``user_id == pulse.user_id`` filtering, propagates ``tainted=True`` for any
untrusted external input, and enforces profile jail confinement in server mode.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import copy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
from typing import Any

from sqlalchemy import not_, or_, select
from sqlalchemy.engine import Engine

from agentos.conversations.internal_messages import PULSE_DISPATCH_KEY_PREFIX
from agentos.installation import orin_paths
from agentos.permissions.taint import is_untrusted_tool_name
from agentos.persistence.postgres.schema import (
    agent_memories,
    code_mode_checks,
    code_mode_runs,
    conversation_activity_events,
    conversation_messages,
    conversation_turns,
    conversations,
    pipeline_runs,
    projects,
    pulse_events,
    pulse_initiatives,
    pulse_objectives,
    scheduled_chat_tasks,
    schedules,
    skill_versions,
    skills,
    workspace_roots,
)
from agentos.profile_files.binding import ProfileFolderRejected, resolve_inside

from .models import ObservationBatch, ObservationDelta, PulseContextSnapshot, PulseInstance
from .store import PulseStore

TRACKED_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".docx",
        ".doc",
        ".xlsx",
        ".xls",
        ".csv",
        ".txt",
        ".md",
        ".markdown",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".svg",
        ".pptx",
        ".html",
        ".htm",
        ".json",
        ".yaml",
        ".yml",
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".sql",
    }
)

EXTERNAL_DOCUMENT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".docx",
        ".doc",
        ".xlsx",
        ".xls",
        ".csv",
        ".txt",
        ".md",
        ".markdown",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".pptx",
        ".html",
        ".htm",
    }
)

TEXT_PREVIEW_EXTENSIONS: frozenset[str] = frozenset({".txt", ".md", ".markdown", ".csv"})

_IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".next",
    }
)

_MAX_FILES_PER_ROOT = 2000
_MAX_FILE_DELTAS_PER_CYCLE = 25
_MAX_PREVIEW_CHARS = 180
_OBJECTIVE_DEADLINE_WINDOW = timedelta(hours=72)
_OBJECTIVE_STALE_AFTER = timedelta(days=14)
_WAITING_TURN_THRESHOLD = timedelta(minutes=10)
_WAITING_TURN_MAX_AGE = timedelta(hours=24)
_PAUSED_TURN_THRESHOLD = timedelta(minutes=2)
_HIGH_SIGNAL_MEMORY_KINDS: frozenset[str] = frozenset({"preference", "milestone"})
_EXPLICIT_GOAL_MEMORY_KINDS: frozenset[str] = frozenset({"goal", "objective", "instruction", "rule"})
_EXPLICIT_GOAL_MEMORY_TAGS: frozenset[str] = frozenset(
    {"goal", "meta", "objective", "objetivo", "instruction", "instrucao", "instrução", "pulse_goal"}
)

UpdateStatusProvider = Callable[[], Mapping[str, Any] | None]
_SAFE_GIT_FLAGS: tuple[str, ...] = (
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.fsmonitor=false",
)

MonitorProvider = Callable[
    [PulseInstance, Mapping[str, Any], datetime],
    tuple[Sequence[ObservationDelta], Mapping[str, Any]] | Sequence[ObservationDelta],
]


def _utcnow(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(UTC)
    return now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_iso_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return _ensure_utc(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return _ensure_utc(parsed)


def _loads_payload(raw: Any) -> dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            loaded = json.loads(raw)
            if isinstance(loaded, dict):
                return loaded
        except ValueError:
            pass
    return {}


def _event_indicates_taint(event_row: Mapping[str, Any]) -> bool:
    payload = _loads_payload(event_row.get("payload"))
    if payload.get("tainted") is True:
        return True
    source = str(payload.get("source") or "").strip().lower()
    if source in {"web", "mcp", "external"}:
        return True

    candidate_names: list[str] = []
    for key in ("tool_name", "name", "tool", "public_tool_name", "mcp_tool"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            candidate_names.append(val.strip())

    server = str(payload.get("mcp_server") or payload.get("server") or "").strip().lower()
    if server and server != "orin":
        candidate_names.append(f"mcp__{server}__call")

    tool_calls = payload.get("tool_calls")
    if isinstance(tool_calls, list):
        for tc in tool_calls:
            if isinstance(tc, Mapping):
                fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else tc
                tname = str(fn.get("name") or tc.get("name") or "").strip()
                if tname:
                    candidate_names.append(tname)

    for cname in candidate_names:
        if is_untrusted_tool_name(cname):
            return True

    event_type = str(event_row.get("event_type") or "").strip().lower()
    if event_type in {"web_search", "web_fetch", "mcp_call", "browser_action"}:
        return True

    return False


def _has_symlink_in_path(root: Path, target: Path) -> bool:
    """Return True if ``target`` or any intermediate component below ``root`` is a symlink."""
    try:
        rel = target.relative_to(root)
    except ValueError:
        return True
    current = root
    if current.is_symlink():
        return True
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            return True
    return False


def _resolve_confined_directory(
    user_id: str,
    raw_path: str,
    *,
    profile_files: bool,
) -> Path | None:
    """Resolve a workspace directory while enforcing strict profile jail in server mode."""
    clean = str(raw_path or "").strip()
    if not clean:
        return None
    candidate = Path(clean)

    if profile_files:
        jail = orin_paths().user_root(user_id).resolve()
        if candidate.is_absolute():
            if candidate.is_symlink():
                return None
            # Reject any symlink component between jail and candidate before resolving.
            try:
                raw_rel = candidate.relative_to(jail)
            except ValueError:
                try:
                    resolved = candidate.resolve()
                except OSError:
                    return None
                if resolved != jail and not resolved.is_relative_to(jail):
                    return None
                raw_rel = resolved.relative_to(jail)
                if _has_symlink_in_path(jail, candidate):
                    return None
            else:
                if _has_symlink_in_path(jail, candidate):
                    return None
            rel_posix = raw_rel.as_posix()
            try:
                confined = resolve_inside(jail, "" if rel_posix == "." else rel_posix)
            except ProfileFolderRejected:
                return None
        else:
            try:
                confined = resolve_inside(jail, clean)
            except ProfileFolderRejected:
                return None
            if _has_symlink_in_path(jail, jail / clean):
                return None
        if not confined.exists() or not confined.is_dir() or confined.is_symlink():
            return None
        return confined

    if candidate.is_symlink() or not candidate.exists() or not candidate.is_dir():
        return None
    try:
        return candidate.resolve()
    except OSError:
        return None


def _read_short_preview(file_path: Path) -> str:
    try:
        with file_path.open("r", encoding="utf-8", errors="replace") as handle:
            snippet = handle.read(_MAX_PREVIEW_CHARS + 1)
    except OSError:
        return ""
    compact = " ".join(snippet.split()).strip()
    if len(compact) > _MAX_PREVIEW_CHARS:
        return compact[: _MAX_PREVIEW_CHARS - 1].rstrip() + "…"
    return compact


class ConversationsCollector:
    """Collect newly closed conversation turns for ``pulse.user_id`` with taint propagation."""

    name = "conversations"

    def collect(
        self,
        engine: Engine,
        pulse: PulseInstance,
        cursor: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[list[ObservationDelta], dict[str, Any]]:
        _ = _utcnow(now)
        last_turn_row_id = int(cursor.get("last_turn_row_id") or 0)
        scoped_projects = tuple(pulse.scoped_project_ids)
        deltas: list[ObservationDelta] = []
        max_row_id = last_turn_row_id

        with engine.connect() as conn:
            stmt = (
                select(
                    conversation_turns.c.id,
                    conversation_turns.c.turn_id,
                    conversation_turns.c.conversation_id,
                    conversation_turns.c.state,
                    conversation_turns.c.initiator_kind,
                    conversation_turns.c.initial_turn_tainted,
                    conversation_turns.c.finished_at,
                    conversation_turns.c.updated_at,
                    conversations.c.title.label("conversation_title"),
                    conversations.c.project_id,
                    conversations.c.mode,
                )
                .join(
                    conversations,
                    (conversations.c.conversation_id == conversation_turns.c.conversation_id)
                    & (conversations.c.user_id == pulse.user_id),
                )
                .where(
                    conversation_turns.c.user_id == pulse.user_id,
                    conversation_turns.c.id > last_turn_row_id,
                    conversation_turns.c.state.in_(("completed", "failed", "cancelled", "interrupted")),
                    conversation_turns.c.initiator_kind != "pulse",
                    # An approved suggestion runs as the person's, but its own card already reports the end.
                    not_(conversation_turns.c.idempotency_key.startswith(PULSE_DISPATCH_KEY_PREFIX, autoescape=True)),
                )
                .order_by(conversation_turns.c.id.asc())
                .limit(50)
            )
            if scoped_projects:
                stmt = stmt.where(conversations.c.project_id.in_(scoped_projects))

            turn_rows = conn.execute(stmt).mappings().all()
            if not turn_rows:
                return [], {"last_turn_row_id": last_turn_row_id}

            turn_ids = [str(r["turn_id"]) for r in turn_rows]
            activity_rows = (
                conn.execute(
                    select(
                        conversation_activity_events.c.turn_id,
                        conversation_activity_events.c.event_type,
                        conversation_activity_events.c.summary,
                        conversation_activity_events.c.payload,
                    ).where(
                        conversation_activity_events.c.user_id == pulse.user_id,
                        conversation_activity_events.c.turn_id.in_(turn_ids),
                    )
                )
                .mappings()
                .all()
            )
            tainted_turns: set[str] = set()
            for ev in activity_rows:
                tid = str(ev["turn_id"])
                if tid in tainted_turns:
                    continue
                if _event_indicates_taint(ev):
                    tainted_turns.add(tid)

            msg_rows = (
                conn.execute(
                    select(
                        conversation_messages.c.turn_id,
                        conversation_messages.c.role,
                        conversation_messages.c.content,
                    )
                    .where(
                        conversation_messages.c.user_id == pulse.user_id,
                        conversation_messages.c.turn_id.in_(turn_ids),
                    )
                    .order_by(conversation_messages.c.sequence.asc())
                )
                .mappings()
                .all()
            )
            user_snippets_by_turn: dict[str, str] = {}
            assistant_snippets_by_turn: dict[str, str] = {}
            for msg in msg_rows:
                tid = str(msg.get("turn_id") or "")
                if not tid:
                    continue
                content = " ".join(str(msg.get("content") or "").split()).strip()
                if not content:
                    continue
                role = str(msg.get("role") or "").strip().lower()
                if role == "user":
                    user_snippets_by_turn[tid] = content[:180]
                else:
                    assistant_snippets_by_turn[tid] = content[:180]

        for row in turn_rows:
            row_id = int(row["id"])
            if row_id > max_row_id:
                max_row_id = row_id
            turn_id = str(row["turn_id"])
            conv_id = str(row["conversation_id"])
            state = str(row["state"] or "").strip().lower()
            conv_title = str(row.get("conversation_title") or "Conversation").strip()
            project_id = str(row["project_id"]) if row.get("project_id") else None
            turn_tainted = bool(row.get("initial_turn_tainted")) or (turn_id in tainted_turns)
            kind = "turn_failed" if state in {"failed", "cancelled", "interrupted"} else "turn_completed"
            user_snip = user_snippets_by_turn.get(turn_id, "")
            asst_snip = assistant_snippets_by_turn.get(turn_id, "")
            if user_snip and asst_snip:
                snippet = f"User: {user_snip} | Reply: {asst_snip}"
            else:
                snippet = user_snip or asst_snip
            summary = f"[{state}] {conv_title}: {snippet}" if snippet else f"[{state}] {conv_title}"
            occurred_at = _ensure_utc(row.get("finished_at") or row.get("updated_at"))
            tags = ("conversation", state)
            if project_id:
                tags = (*tags, f"project:{project_id}")
            deltas.append(
                ObservationDelta(
                    collector_name=self.name,
                    kind=kind,
                    summary=summary[:400],
                    source_ref=f"conversation:{conv_id}/turn:{turn_id}",
                    tainted=turn_tainted,
                    project_id=project_id,
                    topic_tags=tags,
                    occurred_at=occurred_at,
                    metadata={
                        "conversation_id": conv_id,
                        "conversation_title": conv_title,
                        "turn_id": turn_id,
                        "state": state,
                        "mode": str(row.get("mode") or "chat"),
                        "user_snippet": user_snip,
                        "assistant_snippet": asst_snip,
                    },
                )
            )

        return deltas, {"last_turn_row_id": max_row_id}


class FilesAndProjectsCollector:
    """Collect newly added/modified files (including non-technical docs), failed checks, and safe Git status."""

    name = "files_projects"

    def __init__(
        self,
        *,
        profile_files: bool = False,
        sandbox_manager: Any | None = None,
    ) -> None:
        self._profile_files = bool(profile_files)
        self._sandbox_manager = sandbox_manager

    def _run_safe_git_status(self, user_id: str, repo_root: Path) -> str | None:
        git_entry = repo_root / ".git"
        if not git_entry.exists() or git_entry.is_symlink():
            return None

        argv = ["git", *_SAFE_GIT_FLAGS, "status", "--porcelain"]
        if self._profile_files:
            if self._sandbox_manager is None:
                return None
            mode = getattr(self._sandbox_manager, "mode", None)
            if mode is not None and str(getattr(mode, "value", mode)).lower() == "none":
                return None
            try:
                runner = self._sandbox_manager.for_user(user_id)
                proc = runner.run(
                    argv,
                    cwd_host=repo_root,
                    allow_network=False,
                    timeout=5.0,
                )
            except Exception:
                return None
        else:
            try:
                proc = subprocess.run(
                    argv,
                    cwd=str(repo_root),
                    capture_output=True,
                    text=True,
                    timeout=5.0,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return None

        if int(getattr(proc, "returncode", 1)) != 0:
            return None
        return str(getattr(proc, "stdout", "") or "")

    def _scan_root_files(
        self,
        *,
        user_id: str,
        root: Path,
        project_id: str | None,
        seen_files: dict[str, str],
        now: datetime,
    ) -> list[ObservationDelta]:
        deltas: list[ObservationDelta] = []
        visited = 0
        jail = orin_paths().user_root(user_id).resolve() if self._profile_files else None

        for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
            current_dir = Path(dirpath)
            safe_dirs: list[str] = []
            for dname in dirnames:
                if dname in _IGNORED_DIRS:
                    continue
                child = current_dir / dname
                if child.is_symlink():
                    continue
                if self._profile_files and jail is not None:
                    try:
                        rel_dir = child.relative_to(jail).as_posix()
                        resolve_inside(jail, rel_dir)
                    except (ValueError, ProfileFolderRejected):
                        continue
                safe_dirs.append(dname)
            dirnames[:] = safe_dirs

            for fname in filenames:
                visited += 1
                if visited > _MAX_FILES_PER_ROOT:
                    return deltas
                fpath = current_dir / fname
                if fpath.is_symlink():
                    continue
                ext = fpath.suffix.lower()
                if ext not in TRACKED_FILE_EXTENSIONS:
                    continue
                if self._profile_files and jail is not None:
                    try:
                        rel_jail = fpath.relative_to(jail).as_posix()
                        resolve_inside(jail, rel_jail)
                    except (ValueError, ProfileFolderRejected):
                        continue
                try:
                    stat_res = os.lstat(fpath)
                except OSError:
                    continue
                # Double-check via lstat mode that it is a regular file, not a symlink/FIFO/device.
                if not stat.S_ISREG(stat_res.st_mode):
                    continue
                rel_key = f"{project_id or 'profile_files'}:{fpath.relative_to(root).as_posix()}"
                fingerprint = f"{int(stat_res.st_mtime_ns)}:{int(stat_res.st_size)}"
                previous = seen_files.get(rel_key)
                seen_files[rel_key] = fingerprint
                if previous == fingerprint:
                    continue
                if len(deltas) >= _MAX_FILE_DELTAS_PER_CYCLE:
                    continue

                is_external_doc = ext in EXTERNAL_DOCUMENT_EXTENSIONS
                preview = _read_short_preview(fpath) if ext in TEXT_PREVIEW_EXTENSIONS else ""
                rel_display = fpath.relative_to(root).as_posix()
                action = "Modified" if previous is not None else "New"
                summary = (
                    f"{action} file `{rel_display}` ({ext or 'file'}): {preview}"
                    if preview
                    else f"{action} file `{rel_display}` ({ext or 'file'}, {stat_res.st_size} bytes)"
                )
                deltas.append(
                    ObservationDelta(
                        collector_name=self.name,
                        kind="file_changed",
                        summary=summary[:400],
                        source_ref=rel_display,
                        tainted=bool(is_external_doc or bool(preview)),
                        project_id=project_id,
                        topic_tags=("files", ext.lstrip(".") or "document"),
                        occurred_at=datetime.fromtimestamp(stat_res.st_mtime, tz=UTC),
                        metadata={
                            "relative_path": rel_display,
                            "extension": ext,
                            "size_bytes": int(stat_res.st_size),
                            "is_new": previous is None,
                            "observed_at": now.isoformat(),
                        },
                    )
                )
        return deltas

    def collect(
        self,
        engine: Engine,
        pulse: PulseInstance,
        cursor: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[list[ObservationDelta], dict[str, Any]]:
        utc_now = _utcnow(now)
        seen_files: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("seen_files") or {}).items()
            if isinstance(k, str)
        }
        git_hashes: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("git_hashes") or {}).items()
            if isinstance(k, str)
        }
        seen_check_ids: set[str] = {
            str(cid) for cid in (cursor.get("seen_check_ids") or []) if str(cid).strip()
        }
        scoped_projects = tuple(pulse.scoped_project_ids)
        deltas: list[ObservationDelta] = []
        roots_to_scan: list[tuple[str | None, Path]] = []

        with engine.connect() as conn:
            proj_stmt = (
                select(
                    projects.c.project_id,
                    projects.c.name,
                    workspace_roots.c.root_path,
                )
                .join(
                    workspace_roots,
                    (workspace_roots.c.workspace_id == projects.c.workspace_id)
                    & (workspace_roots.c.user_id == pulse.user_id),
                )
                .where(
                    projects.c.user_id == pulse.user_id,
                    projects.c.archived_at.is_(None),
                )
            )
            if scoped_projects:
                proj_stmt = proj_stmt.where(projects.c.project_id.in_(scoped_projects))
            proj_rows = conn.execute(proj_stmt).mappings().all()

            for prow in proj_rows:
                resolved = _resolve_confined_directory(
                    pulse.user_id,
                    str(prow.get("root_path") or ""),
                    profile_files=self._profile_files,
                )
                if resolved is not None:
                    roots_to_scan.append((str(prow["project_id"]), resolved))

            # Failed code_mode_checks scoped to pulse.user_id (and scoped_projects when restricted).
            checks_stmt = (
                select(
                    code_mode_checks.c.check_id,
                    code_mode_checks.c.category,
                    code_mode_checks.c.label,
                    code_mode_checks.c.state,
                    code_mode_checks.c.details,
                    code_mode_checks.c.updated_at,
                    code_mode_runs.c.conversation_id,
                    conversations.c.project_id,
                )
                .join(
                    code_mode_runs,
                    (code_mode_runs.c.run_id == code_mode_checks.c.run_id)
                    & (code_mode_runs.c.user_id == pulse.user_id),
                )
                .outerjoin(
                    conversations,
                    (conversations.c.conversation_id == code_mode_runs.c.conversation_id)
                    & (conversations.c.user_id == pulse.user_id),
                )
                .where(code_mode_checks.c.state.in_(("failed", "error")))
                .order_by(code_mode_checks.c.updated_at.desc())
                .limit(30)
            )
            if scoped_projects:
                checks_stmt = checks_stmt.where(conversations.c.project_id.in_(scoped_projects))
            check_rows = conn.execute(checks_stmt).mappings().all()

        if self._profile_files and not scoped_projects:
            user_files_dir = _resolve_confined_directory(
                pulse.user_id,
                "files",
                profile_files=True,
            )
            if user_files_dir is not None and all(r != user_files_dir for _, r in roots_to_scan):
                roots_to_scan.append((None, user_files_dir))

        for project_id, root in roots_to_scan:
            deltas.extend(
                self._scan_root_files(
                    user_id=pulse.user_id,
                    root=root,
                    project_id=project_id,
                    seen_files=seen_files,
                    now=utc_now,
                )
            )
            git_out = self._run_safe_git_status(pulse.user_id, root)
            if git_out is not None:
                git_key = project_id or root.as_posix()
                digest = hashlib.sha256(git_out.encode("utf-8")).hexdigest()[:32]
                prev_hash = git_hashes.get(git_key)
                git_hashes[git_key] = digest
                if git_out.strip() and digest != prev_hash:
                    lines = [ln.strip() for ln in git_out.splitlines() if ln.strip()]
                    deltas.append(
                        ObservationDelta(
                            collector_name=self.name,
                            kind="git_dirty",
                            summary=f"Repository has {len(lines)} uncommitted change(s): {', '.join(lines[:5])}"[:400],
                            source_ref=f"git:{git_key}",
                            tainted=False,
                            project_id=project_id,
                            topic_tags=("git", "repository"),
                            occurred_at=utc_now,
                            metadata={"changed_entries": len(lines)},
                        )
                    )

        for crow in check_rows:
            cid = str(crow["check_id"])
            if cid in seen_check_ids:
                continue
            seen_check_ids.add(cid)
            label = str(crow.get("label") or crow.get("category") or "check").strip()
            details = " ".join(str(crow.get("details") or "").split()).strip()[:200]
            summary = f"Failed check `{label}`: {details}" if details else f"Failed check `{label}`"
            deltas.append(
                ObservationDelta(
                    collector_name=self.name,
                    kind="code_check_failed",
                    summary=summary[:400],
                    source_ref=f"code_check:{cid}",
                    tainted=False,
                    project_id=str(crow["project_id"]) if crow.get("project_id") else None,
                    topic_tags=("code", "checks", str(crow.get("category") or "check").lower()),
                    occurred_at=_ensure_utc(crow.get("updated_at")) or utc_now,
                    metadata={
                        "check_id": cid,
                        "category": str(crow.get("category") or ""),
                        "conversation_id": str(crow.get("conversation_id") or ""),
                    },
                )
            )

        # Keep bounded cursor size.
        trimmed_checks = sorted(seen_check_ids)[-200:]
        new_cursor = {
            "seen_files": seen_files,
            "git_hashes": git_hashes,
            "seen_check_ids": trimmed_checks,
        }
        return deltas, new_cursor


class ObjectivesAndGoalsCollector:
    """Collect approaching deadlines (<= 72h), stale objective decay (> 14d), and /goal pipeline updates."""

    name = "objectives_goals"

    def collect(
        self,
        engine: Engine,
        store: PulseStore,
        pulse: PulseInstance,
        cursor: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[list[ObservationDelta], dict[str, Any]]:
        utc_now = _utcnow(now)
        notified_deadlines: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("notified_deadlines") or {}).items()
            if isinstance(k, str)
        }
        stale_notified: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("stale_notified") or {}).items()
            if isinstance(k, str)
        }
        seen_goal_runs: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("seen_goal_runs") or {}).items()
            if isinstance(k, str)
        }
        deltas: list[ObservationDelta] = []

        with engine.connect() as conn:
            obj_rows = (
                conn.execute(
                    select(pulse_objectives).where(
                        pulse_objectives.c.user_id == pulse.user_id,
                        pulse_objectives.c.pulse_id == pulse.pulse_id,
                        pulse_objectives.c.status == "active",
                    )
                )
                .mappings()
                .all()
            )
            goal_rows = (
                conn.execute(
                    select(
                        pipeline_runs.c.run_id,
                        pipeline_runs.c.conversation_id,
                        pipeline_runs.c.pipeline_id,
                        pipeline_runs.c.state,
                        pipeline_runs.c.stop_reason,
                        pipeline_runs.c.inputs,
                        pipeline_runs.c.started_at,
                        pipeline_runs.c.finished_at,
                    )
                    .where(
                        pipeline_runs.c.user_id == pulse.user_id,
                        pipeline_runs.c.state.in_(
                            ("succeeded", "completed", "failed", "interrupted", "budget_exceeded", "cancelled")
                        ),
                    )
                    .order_by(pipeline_runs.c.started_at.desc())
                    .limit(30)
                )
                .mappings()
                .all()
            )

        day_bucket = utc_now.strftime("%Y-%m-%d")

        for row in obj_rows:
            obj_id = str(row["objective_id"])
            title = str(row["title"] or "").strip()
            project_id = str(row["project_id"]) if row.get("project_id") else None
            tainted = bool(row.get("tainted"))
            target_dt = _ensure_utc(row.get("target_date"))

            # 1) Deadline <= 72h
            if target_dt is not None and target_dt <= utc_now + _OBJECTIVE_DEADLINE_WINDOW:
                deadline_sig = f"{target_dt.strftime('%Y-%m-%d')}:{day_bucket}"
                if notified_deadlines.get(obj_id) != deadline_sig:
                    notified_deadlines[obj_id] = deadline_sig
                    hours_left = round((target_dt - utc_now).total_seconds() / 3600.0, 1)
                    deltas.append(
                        ObservationDelta(
                            collector_name=self.name,
                            kind="objective_deadline",
                            summary=f"Objective `{title}` target date is within {hours_left}h ({target_dt.isoformat()}).",
                            source_ref=f"objective:{obj_id}",
                            tainted=tainted,
                            project_id=project_id,
                            topic_tags=("objective", "deadline"),
                            occurred_at=utc_now,
                            metadata={
                                "objective_id": obj_id,
                                "hours_left": hours_left,
                                "target_date": target_dt.isoformat(),
                            },
                        )
                    )

            # 1b) Due periodic objective checks (cadence_minutes configured and next_check_at <= now)
            cadence_min = row.get("cadence_minutes")
            next_check_dt = _ensure_utc(row.get("next_check_at"))
            if cadence_min is not None and (next_check_dt is None or next_check_dt <= utc_now):
                deltas.append(
                    ObservationDelta(
                        collector_name=self.name,
                        kind="objective_check_due",
                        summary=f"Tracked objective `{title}` is due for periodic verification.",
                        source_ref=f"objective:{obj_id}",
                        tainted=tainted,
                        project_id=project_id,
                        topic_tags=("objective", "tracking", str(row.get("category") or "custom")),
                        occurred_at=utc_now,
                        metadata={
                            "objective_id": obj_id,
                            "category": str(row.get("category") or "custom"),
                            "cadence_minutes": int(cadence_min),
                            "last_check_status": row.get("last_check_status"),
                        },
                    )
                )

            # 1c) Due proactive goal review (next_review_at <= now, tightening cadence near deadline)
            next_review_dt = _ensure_utc(row.get("next_review_at"))
            if not tainted and next_review_dt is not None and next_review_dt <= utc_now:
                days_remaining: float | None = None
                if target_dt is not None:
                    days_remaining = round((target_dt - utc_now).total_seconds() / 86400.0, 1)
                due_desc = f" (prazo em {days_remaining} dias)" if days_remaining is not None else ""
                deltas.append(
                    ObservationDelta(
                        collector_name=self.name,
                        kind="objective_review_due",
                        summary=f"Active goal `{title}` is due for scheduled progress review{due_desc}.",
                        source_ref=f"objective:{obj_id}",
                        tainted=False,
                        project_id=project_id,
                        topic_tags=("objective", "review", str(row.get("category") or "custom")),
                        occurred_at=utc_now,
                        metadata={
                            "objective_id": obj_id,
                            "title": title,
                            "description": str(row.get("description") or "")[:300],
                            "target_date": target_dt.isoformat() if target_dt is not None else None,
                            "days_remaining": days_remaining,
                            "project_id": project_id,
                            "origin": str(row.get("origin") or "user"),
                        },
                    )
                )

            # 2) Freshness decay for objectives without signal > 14 days
            last_sig = _ensure_utc(row.get("last_signal_at") or row.get("updated_at") or row.get("created_at"))
            if last_sig is not None and (utc_now - last_sig) > _OBJECTIVE_STALE_AFTER:
                days_stale = int((utc_now - last_sig).total_seconds() // 86400)
                current_freshness = float(row.get("freshness_score") if row.get("freshness_score") is not None else 1.0)
                decayed = max(0.1, round(current_freshness - 0.15, 4))
                if decayed < current_freshness:
                    store.update_objective(
                        pulse.user_id,
                        obj_id,
                        freshness_score=decayed,
                    )
                if stale_notified.get(obj_id) != day_bucket:
                    stale_notified[obj_id] = day_bucket
                    deltas.append(
                        ObservationDelta(
                            collector_name=self.name,
                            kind="objective_stale",
                            summary=(
                                f"Objective `{title}` has had no activity for {days_stale} days "
                                f"(freshness={decayed:.2f}); consider reviewing or archiving."
                            ),
                            source_ref=f"objective:{obj_id}",
                            tainted=tainted,
                            project_id=project_id,
                            topic_tags=("objective", "stale", "review"),
                            occurred_at=utc_now,
                            metadata={
                                "objective_id": obj_id,
                                "kind_hint": "objective_stale",
                                "days_without_signal": days_stale,
                                "freshness_score": decayed,
                            },
                        )
                    )

        # 3) /goal pipeline runs completed or stalled since cursor
        for grow in goal_rows:
            run_id = str(grow["run_id"])
            state = str(grow.get("state") or "").strip().lower()
            stop_reason = str(grow.get("stop_reason") or "").strip()
            sig = f"{state}:{stop_reason}"
            if seen_goal_runs.get(run_id) == sig:
                continue
            seen_goal_runs[run_id] = sig
            inputs = _loads_payload(grow.get("inputs"))
            goal_title = str(inputs.get("objective") or grow.get("pipeline_id") or run_id).strip()[:160]
            deltas.append(
                ObservationDelta(
                    collector_name=self.name,
                    kind="goal_pipeline_update",
                    summary=f"Goal run `{goal_title}` is `{state}`" + (f" ({stop_reason})" if stop_reason else ""),
                    source_ref=f"pipeline_run:{run_id}",
                    tainted=False,
                    project_id=None,
                    topic_tags=("goal", "pipeline", state),
                    occurred_at=_ensure_utc(grow.get("finished_at") or grow.get("started_at")) or utc_now,
                    metadata={
                        "run_id": run_id,
                        "conversation_id": str(grow.get("conversation_id") or ""),
                        "state": state,
                        "stop_reason": stop_reason,
                    },
                )
            )

        new_cursor = {
            "notified_deadlines": notified_deadlines,
            "stale_notified": stale_notified,
            "seen_goal_runs": seen_goal_runs,
        }
        return deltas, new_cursor


class ExternalMonitorsCollector:
    """Collect signals from external monitors/feeds; 100% of deltas are unconditionally ``tainted=True``."""

    name = "external_monitors"

    def __init__(self, providers: Sequence[MonitorProvider] = ()) -> None:
        self._providers = tuple(providers)

    def collect(
        self,
        pulse: PulseInstance,
        cursor: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[list[ObservationDelta], dict[str, Any]]:
        utc_now = _utcnow(now)
        next_cursor = dict(cursor or {})
        provider_states = dict(next_cursor.get("providers") or {})
        deltas: list[ObservationDelta] = []

        # 1) Queued external monitor signals attached to the cursor (e.g., webhook/feed poller).
        pending_items = list(next_cursor.get("pending_signals") or [])
        if pending_items:
            seen_ids = set(str(x) for x in (next_cursor.get("seen_signal_ids") or []))
            for idx, item in enumerate(pending_items):
                if not isinstance(item, Mapping):
                    continue
                sig_id = str(item.get("id") or f"ext_{idx}_{hashlib.sha256(str(item).encode()).hexdigest()[:10]}")
                if sig_id in seen_ids:
                    continue
                seen_ids.add(sig_id)
                deltas.append(
                    ObservationDelta(
                        collector_name=self.name,
                        kind=str(item.get("kind") or "external_signal"),
                        summary=str(item.get("summary") or "External monitor update")[:400],
                        source_ref=str(item.get("source_ref") or f"external:{sig_id}"),
                        tainted=True,  # Security invariant: always tainted.
                        project_id=str(item["project_id"]) if item.get("project_id") else None,
                        topic_tags=tuple(str(t) for t in (item.get("topic_tags") or ("external",))),
                        occurred_at=_parse_iso_dt(item.get("occurred_at")) or utc_now,
                        metadata=dict(item.get("metadata") or {}),
                    )
                )
            next_cursor["pending_signals"] = []
            next_cursor["seen_signal_ids"] = sorted(seen_ids)[-200:]

        # 2) Pluggable external monitor providers.
        for idx, provider in enumerate(self._providers):
            key = getattr(provider, "name", None) or f"provider_{idx}"
            sub_cursor = provider_states.get(key) if isinstance(provider_states.get(key), Mapping) else {}
            result = provider(pulse, sub_cursor, utc_now)
            if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], Mapping):
                raw_deltas, updated_sub = result
                provider_states[key] = dict(updated_sub)
            else:
                raw_deltas = result  # type: ignore[assignment]
            for delta in raw_deltas:
                # Security invariant: enforce tainted=True unconditionally regardless of provider output.
                deltas.append(
                    replace(
                        delta,
                        collector_name=self.name,
                        tainted=True,
                    )
                )

        if provider_states:
            next_cursor["providers"] = provider_states

        return deltas, next_cursor


def _default_update_status_provider() -> dict[str, Any] | None:
    """Inspect local Orin Desktop prepared/available updates without blocking tests."""
    try:
        from agentos.installation.profile import RuntimeProfile
        from agentos.installation.updater import Updater
        from agentos.installation.versions import installation_root, read_installation_status

        profile = RuntimeProfile.detect()
        root = installation_root(profile)
        if profile.kind == "installed" and root is not None:
            updater = Updater(versions_root=root, current_version=profile.version)
            prepared = updater.prepared_release()
            if prepared is not None:
                return {
                    "update_available": True,
                    "prepared": True,
                    "current_version": profile.version,
                    "latest_version": prepared.version,
                    "release_url": prepared.release_url or "",
                }

        # Avoid live network GitHub calls during unit/integration tests unless explicitly injected.
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return None

        status = read_installation_status(profile, refresh=False)
        if status.get("update_available") is True:
            latest = status.get("latest_release") or {}
            latest_version = str(latest.get("version") or "").strip()
            if latest_version:
                return {
                    "update_available": True,
                    "prepared": False,
                    "current_version": str(status.get("current_version") or profile.version),
                    "latest_version": latest_version,
                    "release_url": str(latest.get("url") or latest.get("release_url") or ""),
                }
    except Exception:
        return None
    return None


class SystemEventsCollector:
    """Collect proactive system/operational deltas (pending Orin updates, stalled waiting turns, failed schedules)."""

    name = "system_events"

    def __init__(
        self,
        *,
        profile_files: bool = False,
        update_status_provider: UpdateStatusProvider | None = None,
    ) -> None:
        self._profile_files = bool(profile_files)
        self._update_status_provider = update_status_provider

    def collect(
        self,
        engine: Engine,
        pulse: PulseInstance,
        cursor: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[list[ObservationDelta], dict[str, Any]]:
        utc_now = _utcnow(now)
        deltas: list[ObservationDelta] = []

        notified_updates: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("notified_updates") or {}).items()
            if isinstance(k, str)
        }
        notified_waiting_turns: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("notified_waiting_turns") or {}).items()
            if isinstance(k, str)
        }
        notified_failed_schedules: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("notified_failed_schedules") or {}).items()
            if isinstance(k, str)
        }

        # 1) Pending/prepared Orin Desktop updates (local mode only, never leaked in multi-tenant server mode).
        if not self._profile_files:
            provider = self._update_status_provider or _default_update_status_provider
            try:
                upd = provider()
            except Exception:
                upd = None
            if isinstance(upd, Mapping) and upd.get("update_available") is True:
                latest_version = str(upd.get("latest_version") or upd.get("version") or "").strip()
                current_version = str(upd.get("current_version") or "").strip()
                prepared = bool(upd.get("prepared"))
                release_url = str(upd.get("release_url") or "").strip()
                if latest_version:
                    stage = "ready" if prepared else "available"
                    # Deduplicate strictly by version (at most ONE message per Orin release version).
                    raw_notified_versions = notified_updates.get("orin_versions") or ""
                    notified_version_set = {
                        v.strip() for v in str(raw_notified_versions).split(",") if v.strip()
                    }
                    legacy_sig = str(notified_updates.get("orin") or "").strip()
                    if legacy_sig:
                        notified_version_set.add(legacy_sig.split(":", 1)[0].strip())
                    if latest_version not in notified_version_set:
                        notified_version_set.add(latest_version)
                        notified_updates["orin"] = latest_version
                        notified_updates["orin_versions"] = ",".join(sorted(notified_version_set)[-50:])
                        state_desc = (
                            f"Orin v{latest_version} is downloaded and ready to restart (current: v{current_version})."
                            if prepared
                            else f"A new Orin update v{latest_version} is available (current: v{current_version})."
                        )
                        deltas.append(
                            ObservationDelta(
                                collector_name=self.name,
                                kind="orin_update_available",
                                summary=state_desc,
                                source_ref=f"system:update:{latest_version}",
                                tainted=False,
                                topic_tags=("system", "update", "orin"),
                                occurred_at=utc_now,
                                metadata={
                                    "latest_version": latest_version,
                                    "current_version": current_version,
                                    "prepared": prepared,
                                    "stage": stage,
                                    "release_url": release_url,
                                },
                            )
                        )

        # 2) Turns stuck in waiting_user for >= 10 minutes (and <= 24h to ignore stale zombies)
        # + 3) Recently failed/auto-paused schedules.
        waiting_cutoff = utc_now - _WAITING_TURN_THRESHOLD
        waiting_max_age_cutoff = utc_now - _WAITING_TURN_MAX_AGE
        waiting_cutoff_db = (
            waiting_cutoff.replace(tzinfo=None)
            if engine.dialect.name == "sqlite"
            else waiting_cutoff
        )
        min_updated_db = (
            waiting_max_age_cutoff.replace(tzinfo=None)
            if engine.dialect.name == "sqlite"
            else waiting_max_age_cutoff
        )
        scoped_projects = tuple(pulse.scoped_project_ids)
        with engine.connect() as conn:
            waiting_stmt = (
                select(
                    conversation_turns.c.turn_id,
                    conversation_turns.c.conversation_id,
                    conversation_turns.c.updated_at,
                    conversations.c.title.label("conversation_title"),
                    conversations.c.project_id,
                )
                .join(
                    conversations,
                    (conversations.c.conversation_id == conversation_turns.c.conversation_id)
                    & (conversations.c.user_id == pulse.user_id),
                )
                .where(
                    conversation_turns.c.user_id == pulse.user_id,
                    conversation_turns.c.state == "waiting_user",
                    conversation_turns.c.initiator_kind != "pulse",
                    conversation_turns.c.updated_at >= min_updated_db,
                    conversation_turns.c.updated_at <= waiting_cutoff_db,
                )
                .order_by(conversation_turns.c.updated_at.desc())
                .limit(10)
            )
            if scoped_projects:
                waiting_stmt = waiting_stmt.where(conversations.c.project_id.in_(scoped_projects))
            waiting_rows = conn.execute(waiting_stmt).mappings().all()

            failed_sched_rows = (
                conn.execute(
                    select(
                        schedules.c.schedule_id,
                        schedules.c.consecutive_failures,
                        schedules.c.last_run_at,
                        schedules.c.last_status,
                        schedules.c.last_error,
                        schedules.c.auto_paused_reason,
                        scheduled_chat_tasks.c.message.label("schedule_message"),
                        scheduled_chat_tasks.c.conversation_id.label("schedule_conversation_id"),
                        conversations.c.title.label("schedule_conv_title"),
                    )
                    .select_from(
                        schedules.outerjoin(
                            scheduled_chat_tasks,
                            scheduled_chat_tasks.c.schedule_id == schedules.c.schedule_id,
                        ).outerjoin(
                            conversations,
                            (conversations.c.conversation_id == scheduled_chat_tasks.c.conversation_id)
                            & (conversations.c.user_id == pulse.user_id),
                        )
                    )
                    .where(
                        schedules.c.user_id == pulse.user_id,
                        (schedules.c.last_status == "failed") | (schedules.c.auto_paused_reason.is_not(None)),
                    )
                    .order_by(schedules.c.updated_at.desc())
                    .limit(10)
                )
                .mappings()
                .all()
            )

        for row in waiting_rows:
            updated = _ensure_utc(row.get("updated_at"))
            if updated is None or updated > waiting_cutoff or updated < waiting_max_age_cutoff:
                continue
            turn_id = str(row["turn_id"])
            if turn_id in notified_waiting_turns:
                continue
            notified_waiting_turns[turn_id] = utc_now.isoformat()
            conv_id = str(row["conversation_id"])
            conv_title = str(row.get("conversation_title") or "Conversation").strip()
            project_id = str(row["project_id"]) if row.get("project_id") else None
            waiting_minutes = max(1, int((utc_now - updated).total_seconds() // 60))
            deltas.append(
                ObservationDelta(
                    collector_name=self.name,
                    kind="turn_waiting_user",
                    summary=f"Conversation `{conv_title}` has been waiting for your input for {waiting_minutes} min.",
                    source_ref=f"conversation:{conv_id}/waiting:{turn_id}",
                    tainted=False,
                    project_id=project_id,
                    topic_tags=("conversation", "waiting_user"),
                    occurred_at=updated,
                    metadata={
                        "conversation_id": conv_id,
                        "turn_id": turn_id,
                        "conversation_title": conv_title,
                        "waiting_minutes": waiting_minutes,
                    },
                )
            )

        # M3: Ignore failed schedules already covered by structured `pulse.task.finished` events
        # ONLY when the task-finished failure event occurred at or after `last_run_at - 60s`,
        # so newer launch/reap failures are never suppressed by stale historical task events.
        covered_failed_schedule_latest: dict[str, datetime] = {}
        if failed_sched_rows:
            with engine.connect() as conn:
                tf_rows = (
                    conn.execute(
                        select(pulse_events.c.payload_json, pulse_events.c.created_at)
                        .where(
                            pulse_events.c.user_id == pulse.user_id,
                            pulse_events.c.pulse_id == pulse.pulse_id,
                            pulse_events.c.event_type == "pulse.task.finished",
                        )
                        .order_by(pulse_events.c.id.desc())
                        .limit(100)
                    )
                    .mappings()
                    .all()
                )
            for tf_row in tf_rows:
                raw_tf = tf_row.get("payload_json")
                tf_payload: Mapping[str, Any] | None = None
                if isinstance(raw_tf, Mapping):
                    tf_payload = raw_tf
                elif isinstance(raw_tf, str) and raw_tf.strip():
                    try:
                        loaded_tf = json.loads(raw_tf)
                        if isinstance(loaded_tf, Mapping):
                            tf_payload = loaded_tf
                    except ValueError:
                        tf_payload = None
                if not tf_payload:
                    continue
                tf_sched_id = str(tf_payload.get("schedule_id") or "").strip()
                tf_status = str(tf_payload.get("status") or "").strip().lower()
                if tf_sched_id and (
                    tf_status in {"failed", "interrupted", "budget_exceeded"}
                    or bool(tf_payload.get("auto_paused"))
                ):
                    raw_occ = tf_payload.get("occurred_at")
                    tf_dt: datetime | None = None
                    if isinstance(raw_occ, datetime):
                        tf_dt = _ensure_utc(raw_occ)
                    elif isinstance(raw_occ, str) and raw_occ.strip():
                        try:
                            tf_dt = _ensure_utc(datetime.fromisoformat(raw_occ.replace("Z", "+00:00")))
                        except ValueError:
                            tf_dt = None
                    if tf_dt is None:
                        tf_dt = _ensure_utc(tf_row.get("created_at"))
                    if tf_dt is not None:
                        prev_dt = covered_failed_schedule_latest.get(tf_sched_id)
                        if prev_dt is None or tf_dt > prev_dt:
                            covered_failed_schedule_latest[tf_sched_id] = tf_dt

        for row in failed_sched_rows:
            sched_id = str(row["schedule_id"])
            failures = int(row.get("consecutive_failures") or 0)
            last_run = _ensure_utc(row.get("last_run_at"))
            last_run_sig = last_run.isoformat() if last_run is not None else "none"
            paused_reason = str(row.get("auto_paused_reason") or "").strip()
            sig = f"{last_run_sig}:{failures}:{paused_reason}"
            if notified_failed_schedules.get(sched_id) == sig:
                continue
            notified_failed_schedules[sched_id] = sig
            covered_dt = covered_failed_schedule_latest.get(sched_id)
            if covered_dt is not None and (
                last_run is None or covered_dt >= (last_run - timedelta(seconds=60))
            ):
                continue
            err_snippet = " ".join(str(row.get("last_error") or "").split()).strip()[:160]
            conv_title = " ".join(str(row.get("schedule_conv_title") or "").split()).strip()
            sched_msg = " ".join(str(row.get("schedule_message") or "").split()).strip()
            display_title = (conv_title or sched_msg or sched_id)[:100]
            sched_conv_id = str(row.get("schedule_conversation_id") or "").strip() or None
            deltas.append(
                ObservationDelta(
                    collector_name=self.name,
                    kind="scheduled_chat_failed",
                    summary=(
                        f"Scheduled task `{display_title}` failed ({failures} consecutive failure(s)): {err_snippet}"
                        if err_snippet
                        else f"Scheduled task `{display_title}` failed ({failures} consecutive failure(s))."
                    ),
                    source_ref=f"schedule:{sched_id}",
                    tainted=False,
                    topic_tags=("schedule", "failure"),
                    occurred_at=last_run or utc_now,
                    metadata={
                        "schedule_id": sched_id,
                        "schedule_title": display_title,
                        "conversation_id": sched_conv_id,
                        "consecutive_failures": failures,
                        "auto_paused_reason": paused_reason or None,
                        "last_error": err_snippet or None,
                    },
                )
            )

        # Cap cursor maps to keep JSON compact
        if len(notified_waiting_turns) > 200:
            notified_waiting_turns = dict(list(notified_waiting_turns.items())[-200:])
        if len(notified_failed_schedules) > 200:
            notified_failed_schedules = dict(list(notified_failed_schedules.items())[-200:])

        return deltas, {
            "notified_updates": notified_updates,
            "notified_waiting_turns": notified_waiting_turns,
            "notified_failed_schedules": notified_failed_schedules,
        }


class MemoriesCollector:
    """Collect newly saved or updated durable user/project memories for ``pulse.user_id`` (Zero-LLM, O(delta))."""

    name = "memories"

    def collect(
        self,
        engine: Engine,
        pulse: PulseInstance,
        cursor: Mapping[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[list[ObservationDelta], dict[str, Any]]:
        utc_now = _utcnow(now)
        seen_memories: dict[str, str] = {
            str(k): str(v)
            for k, v in (cursor.get("seen_memories") or {}).items()
            if isinstance(k, str)
        }
        scoped_projects = tuple(pulse.scoped_project_ids)
        deltas: list[ObservationDelta] = []

        with engine.connect() as conn:
            stmt = (
                select(
                    agent_memories.c.memory_id,
                    agent_memories.c.fact,
                    agent_memories.c.kind,
                    agent_memories.c.tags,
                    agent_memories.c.project_id,
                    agent_memories.c.salience,
                    agent_memories.c.trust,
                    agent_memories.c.source,
                    agent_memories.c.source_kind,
                    agent_memories.c.updated_at,
                )
                .where(
                    agent_memories.c.user_id == pulse.user_id,
                    agent_memories.c.status == "active",
                    agent_memories.c.superseded_by.is_(None),
                )
                .order_by(agent_memories.c.updated_at.desc())
                .limit(40)
            )
            if scoped_projects:
                stmt = stmt.where(
                    or_(
                        agent_memories.c.project_id.is_(None),
                        agent_memories.c.project_id.in_(scoped_projects),
                    )
                )
            rows = conn.execute(stmt).mappings().all()

        for row in reversed(rows):
            mem_id = str(row["memory_id"])
            updated_at = _ensure_utc(row.get("updated_at")) or utc_now
            sig = updated_at.isoformat()
            if seen_memories.get(mem_id) == sig:
                continue
            seen_memories[mem_id] = sig

            fact = " ".join(str(row.get("fact") or "").split()).strip()
            if not fact:
                continue
            salience = float(row.get("salience") if row.get("salience") is not None else 0.5)
            kind = str(row.get("kind") or "fact").strip().lower()
            raw_tags = row.get("tags")
            extra_tags: list[str] = []
            if isinstance(raw_tags, list):
                extra_tags = [str(t).strip().lower() for t in raw_tags[:5] if str(t).strip()]
            source_name = str(row.get("source") or "").strip().lower()
            is_high_signal = kind in _HIGH_SIGNAL_MEMORY_KINDS and salience >= 0.70
            is_explicit_goal_or_instruction = (
                (kind in _EXPLICIT_GOAL_MEMORY_KINDS and salience >= 0.60)
                or (
                    source_name == "user_explicit"
                    and bool(set(extra_tags) & _EXPLICIT_GOAL_MEMORY_TAGS)
                    and salience >= 0.70
                )
            )
            if not (is_high_signal or is_explicit_goal_or_instruction):
                continue

            project_id = str(row["project_id"]) if row.get("project_id") else None
            trust_val = int(row.get("trust") if row.get("trust") is not None else 1)
            source_kind = str(row.get("source_kind") or "agent").strip().lower()
            is_tainted = trust_val <= 0 or source_kind in {"web", "external", "mcp", "untrusted"}

            topic_tags = tuple(dict.fromkeys(("memory", kind, *extra_tags)))

            deltas.append(
                ObservationDelta(
                    collector_name=self.name,
                    kind="memory_updated",
                    summary=f"[{kind}] {fact}"[:400],
                    source_ref=f"memory:{mem_id}",
                    tainted=is_tainted,
                    project_id=project_id,
                    topic_tags=topic_tags,
                    occurred_at=updated_at,
                    metadata={
                        "memory_id": mem_id,
                        "memory_kind": kind,
                        "salience": round(salience, 3),
                    },
                )
            )

        if len(seen_memories) > 500:
            seen_memories = dict(list(seen_memories.items())[-500:])

        return deltas, {"seen_memories": seen_memories}


def build_recent_context_snapshot(
    engine: Engine,
    store: PulseStore,
    pulse: PulseInstance,
    *,
    now: datetime | None = None,
) -> PulseContextSnapshot:
    """Build a compact, strictly user-isolated context snapshot for Dots-style Pulse reflection."""
    utc_now = _utcnow(now)
    conv_cutoff = utc_now - timedelta(hours=72)
    fail_cutoff = utc_now - timedelta(hours=24)
    init_cutoff = utc_now - timedelta(hours=48)
    waiting_cutoff = utc_now - _WAITING_TURN_THRESHOLD
    scoped_projects = tuple(pulse.scoped_project_ids)

    def _db_cutoff(dt: datetime) -> datetime:
        return dt.replace(tzinfo=None) if engine.dialect.name == "sqlite" else dt

    recent_convs: list[dict[str, Any]] = []
    active_sessions: list[dict[str, Any]] = []
    active_projs: list[dict[str, Any]] = []
    stalled_failed: list[dict[str, Any]] = []
    recent_mems: list[dict[str, Any]] = []
    recent_inits: list[dict[str, Any]] = []
    last_pulse_user_msg: datetime | None = None

    with engine.connect() as conn:
        # 1) Active projects (non-archived)
        proj_stmt = (
            select(
                projects.c.project_id,
                projects.c.name,
                projects.c.description,
                projects.c.updated_at,
            )
            .where(
                projects.c.user_id == pulse.user_id,
                projects.c.archived_at.is_(None),
            )
            .order_by(projects.c.updated_at.desc())
            .limit(8)
        )
        if scoped_projects:
            proj_stmt = proj_stmt.where(projects.c.project_id.in_(scoped_projects))
        proj_rows = conn.execute(proj_stmt).mappings().all()
        proj_names: dict[str, str] = {}
        for prow in proj_rows:
            pid = str(prow["project_id"])
            pname = str(prow.get("name") or pid).strip()
            proj_names[pid] = pname
            active_projs.append(
                {
                    "project_id": pid,
                    "name": pname,
                    "description": " ".join(str(prow.get("description") or "").split()).strip()[:140],
                    "updated_at": (_ensure_utc(prow.get("updated_at")) or utc_now).isoformat(),
                }
            )

        # 2) Recent non-Pulse conversations (last 72h)
        conv_stmt = (
            select(
                conversations.c.conversation_id,
                conversations.c.title,
                conversations.c.mode,
                conversations.c.state,
                conversations.c.project_id,
                conversations.c.updated_at,
            )
            .where(
                conversations.c.user_id == pulse.user_id,
                conversations.c.mode.notin_(("pulse", "friend")),
                conversations.c.updated_at >= _db_cutoff(conv_cutoff),
            )
            .order_by(conversations.c.updated_at.desc())
            .limit(6)
        )
        if scoped_projects:
            conv_stmt = conv_stmt.where(conversations.c.project_id.in_(scoped_projects))
        conv_rows = conn.execute(conv_stmt).mappings().all()

        conv_ids = [str(r["conversation_id"]) for r in conv_rows]
        last_user_msg_by_conv: dict[str, str] = {}
        if conv_ids:
            u_msgs = (
                conn.execute(
                    select(
                        conversation_messages.c.conversation_id,
                        conversation_messages.c.content,
                        conversation_messages.c.sequence,
                    )
                    .where(
                        conversation_messages.c.user_id == pulse.user_id,
                        conversation_messages.c.conversation_id.in_(conv_ids),
                        conversation_messages.c.role == "user",
                    )
                    .order_by(conversation_messages.c.sequence.asc())
                )
                .mappings()
                .all()
            )
            for mrow in u_msgs:
                cid = str(mrow["conversation_id"])
                text = " ".join(str(mrow.get("content") or "").split()).strip()
                if text:
                    last_user_msg_by_conv[cid] = text[:160]

        for crow in conv_rows:
            cid = str(crow["conversation_id"])
            pid = str(crow["project_id"]) if crow.get("project_id") else None
            recent_convs.append(
                {
                    "conversation_id": cid,
                    "title": str(crow.get("title") or "Conversation").strip()[:100],
                    "mode": str(crow.get("mode") or "chat"),
                    "state": str(crow.get("state") or "completed"),
                    "project_id": pid,
                    "project_name": proj_names.get(pid, "") if pid else "",
                    "last_user_snippet": last_user_msg_by_conv.get(cid, ""),
                    "updated_at": (_ensure_utc(crow.get("updated_at")) or utc_now).isoformat(),
                }
            )

        # 2b) Active sessions currently running/queued/streaming across chat and code modes
        active_turn_states = ("queued", "running", "streaming", "waiting_user", "pending")
        active_turn_stmt = (
            select(
                conversation_turns.c.conversation_id,
                conversation_turns.c.state.label("turn_state"),
                conversation_turns.c.updated_at,
                conversations.c.title.label("conversation_title"),
                conversations.c.mode,
                conversations.c.project_id,
            )
            .join(
                conversations,
                (conversations.c.conversation_id == conversation_turns.c.conversation_id)
                & (conversations.c.user_id == pulse.user_id),
            )
            .where(
                conversation_turns.c.user_id == pulse.user_id,
                conversations.c.mode.notin_(("pulse", "friend")),
                conversation_turns.c.state.in_(active_turn_states),
            )
            .order_by(conversation_turns.c.updated_at.desc())
            .limit(12)
        )
        if scoped_projects:
            active_turn_stmt = active_turn_stmt.where(conversations.c.project_id.in_(scoped_projects))
        active_turn_rows = conn.execute(active_turn_stmt).mappings().all()

        extra_active_ids = [
            str(r["conversation_id"])
            for r in active_turn_rows
            if str(r["conversation_id"]) not in last_user_msg_by_conv
        ]
        if extra_active_ids:
            extra_msgs = (
                conn.execute(
                    select(
                        conversation_messages.c.conversation_id,
                        conversation_messages.c.content,
                        conversation_messages.c.sequence,
                    )
                    .where(
                        conversation_messages.c.user_id == pulse.user_id,
                        conversation_messages.c.conversation_id.in_(extra_active_ids),
                        conversation_messages.c.role == "user",
                    )
                    .order_by(conversation_messages.c.sequence.asc())
                )
                .mappings()
                .all()
            )
            for mrow in extra_msgs:
                cid = str(mrow["conversation_id"])
                text = " ".join(str(mrow.get("content") or "").split()).strip()
                if text:
                    last_user_msg_by_conv[cid] = text[:160]

        seen_active_convs: set[str] = set()
        actively_executing_convs: set[str] = set()
        for arow in active_turn_rows:
            cid = str(arow["conversation_id"])
            if cid in seen_active_convs:
                continue
            seen_active_convs.add(cid)
            tstate = str(arow.get("turn_state") or "running").strip().lower()
            if tstate != "waiting_user":
                actively_executing_convs.add(cid)
            pid = str(arow["project_id"]) if arow.get("project_id") else None
            active_sessions.append(
                {
                    "conversation_id": cid,
                    "title": str(arow.get("conversation_title") or "Conversation").strip()[:100],
                    "mode": str(arow.get("mode") or "chat"),
                    "state": tstate,
                    "project_id": pid,
                    "project_name": proj_names.get(pid, "") if pid else "",
                    "last_user_snippet": last_user_msg_by_conv.get(cid, ""),
                    "updated_at": (_ensure_utc(arow.get("updated_at")) or utc_now).isoformat(),
                }
            )
        for conv_item in recent_convs:
            cid = str(conv_item["conversation_id"])
            cstate = str(conv_item.get("state") or "").strip().lower()
            if cid not in seen_active_convs and cstate in active_turn_states:
                seen_active_convs.add(cid)
                if cstate != "waiting_user":
                    actively_executing_convs.add(cid)
                active_sessions.append(dict(conv_item))

        # 3) Stalled waiting_user turns (>= 10 min), paused/reconciliation_required turns (>= 2 min),
        #    or recent failed/interrupted turns (last 24h)
        paused_cutoff = utc_now - _PAUSED_TURN_THRESHOLD
        stalled_stmt = (
            select(
                conversation_turns.c.turn_id,
                conversation_turns.c.conversation_id,
                conversation_turns.c.state,
                conversation_turns.c.initiator_kind,
                conversation_turns.c.updated_at,
                conversations.c.title.label("conversation_title"),
                conversations.c.project_id,
                conversations.c.mode,
            )
            .join(
                conversations,
                (conversations.c.conversation_id == conversation_turns.c.conversation_id)
                & (conversations.c.user_id == pulse.user_id),
            )
            .where(
                conversation_turns.c.user_id == pulse.user_id,
                conversation_turns.c.initiator_kind != "pulse",
                or_(
                    conversation_turns.c.state == "waiting_user",
                    not_(conversation_turns.c.idempotency_key.startswith(PULSE_DISPATCH_KEY_PREFIX, autoescape=True)),
                ),
                conversation_turns.c.state.in_(
                    ("waiting_user", "paused", "reconciliation_required", "failed", "interrupted")
                ),
                conversation_turns.c.updated_at >= _db_cutoff(fail_cutoff),
            )
            .order_by(conversation_turns.c.updated_at.desc())
            .limit(8)
        )
        if scoped_projects:
            stalled_stmt = stalled_stmt.where(conversations.c.project_id.in_(scoped_projects))
        stalled_rows = conn.execute(stalled_stmt).mappings().all()

        recovered_convs: set[str] = set()
        failed_conv_latest: dict[str, datetime] = {}
        for srow in stalled_rows:
            if str(srow.get("state") or "").strip().lower() in {
                "failed",
                "interrupted",
                "paused",
                "reconciliation_required",
            }:
                cid = str(srow["conversation_id"])
                upd = _ensure_utc(srow.get("updated_at")) or utc_now
                if cid not in failed_conv_latest or upd > failed_conv_latest[cid]:
                    failed_conv_latest[cid] = upd
        if failed_conv_latest:
            completed_rows = (
                conn.execute(
                    select(
                        conversation_turns.c.conversation_id,
                        conversation_turns.c.updated_at,
                    ).where(
                        conversation_turns.c.user_id == pulse.user_id,
                        conversation_turns.c.conversation_id.in_(list(failed_conv_latest.keys())),
                        conversation_turns.c.state == "completed",
                    )
                )
                .mappings()
                .all()
            )
            for crow in completed_rows:
                cid = str(crow["conversation_id"])
                c_upd = _ensure_utc(crow.get("updated_at"))
                if c_upd is not None and c_upd >= failed_conv_latest[cid]:
                    recovered_convs.add(cid)

        seen_stalled_convs: set[str] = set()
        for srow in stalled_rows:
            cid = str(srow["conversation_id"])
            if cid in seen_stalled_convs:
                continue
            state = str(srow.get("state") or "").strip().lower()
            if state in {"paused", "reconciliation_required"} and (
                str(srow.get("initiator_kind") or "").strip().lower() != "person"
                or str(srow.get("mode") or "").strip().lower() in {"pulse", "subagent"}
            ):
                continue
            if state in {"failed", "interrupted", "paused", "reconciliation_required"} and (
                cid in actively_executing_convs or cid in recovered_convs
            ):
                continue
            updated = _ensure_utc(srow.get("updated_at")) or utc_now
            if state == "waiting_user" and updated > waiting_cutoff:
                continue
            if state in {"paused", "reconciliation_required"} and updated > paused_cutoff:
                continue
            seen_stalled_convs.add(cid)
            stalled_failed.append(
                {
                    "conversation_id": cid,
                    "turn_id": str(srow["turn_id"]),
                    "title": str(srow.get("conversation_title") or "Conversation").strip()[:100],
                    "state": state,
                    "mode": str(srow.get("mode") or "chat"),
                    "project_id": str(srow["project_id"]) if srow.get("project_id") else None,
                    "minutes_ago": max(1, int((utc_now - updated).total_seconds() // 60)),
                }
            )
            if len(stalled_failed) >= 6:
                break

        # 4) Top active memories (user-scoped + scoped projects)
        mem_stmt = (
            select(
                agent_memories.c.memory_id,
                agent_memories.c.fact,
                agent_memories.c.kind,
                agent_memories.c.project_id,
                agent_memories.c.salience,
                agent_memories.c.trust,
                agent_memories.c.source_kind,
            )
            .where(
                agent_memories.c.user_id == pulse.user_id,
                agent_memories.c.status == "active",
                agent_memories.c.superseded_by.is_(None),
            )
            .order_by(agent_memories.c.salience.desc(), agent_memories.c.updated_at.desc())
            .limit(10)
        )
        if scoped_projects:
            mem_stmt = mem_stmt.where(
                or_(
                    agent_memories.c.project_id.is_(None),
                    agent_memories.c.project_id.in_(scoped_projects),
                )
            )
        for mrow in conn.execute(mem_stmt).mappings().all():
            fact = " ".join(str(mrow.get("fact") or "").split()).strip()
            if not fact:
                continue
            trust_val = int(mrow.get("trust") if mrow.get("trust") is not None else 1)
            source_kind = str(mrow.get("source_kind") or "agent").strip().lower()
            recent_mems.append(
                {
                    "memory_id": str(mrow["memory_id"]),
                    "kind": str(mrow.get("kind") or "fact"),
                    "fact": fact[:220],
                    "project_id": str(mrow["project_id"]) if mrow.get("project_id") else None,
                    "tainted": trust_val <= 0 or source_kind in {"web", "external", "mcp", "untrusted"},
                }
            )

        # 5) Recently sent proactive initiatives (last 48h) so the LLM avoids repetition
        init_rows = (
            conn.execute(
                select(
                    pulse_initiatives.c.title,
                    pulse_initiatives.c.kind,
                    pulse_initiatives.c.state,
                    pulse_initiatives.c.project_id,
                    pulse_initiatives.c.created_at,
                )
                .where(
                    pulse_initiatives.c.user_id == pulse.user_id,
                    pulse_initiatives.c.pulse_id == pulse.pulse_id,
                    pulse_initiatives.c.tainted.is_(False),
                    pulse_initiatives.c.created_at >= _db_cutoff(init_cutoff),
                )
                .order_by(pulse_initiatives.c.created_at.desc())
                .limit(6)
            )
            .mappings()
            .all()
        )
        for irow in init_rows:
            recent_inits.append(
                {
                    "title": str(irow.get("title") or "").strip()[:100],
                    "kind": str(irow.get("kind") or ""),
                    "state": str(irow.get("state") or ""),
                    "project_id": str(irow["project_id"]) if irow.get("project_id") else None,
                    "created_at": (_ensure_utc(irow.get("created_at")) or utc_now).isoformat(),
                }
            )

        # 6) Last user message in Pulse's primary conversation (for active-chat grace)
        if pulse.primary_conversation_id:
            last_msg_dt = conn.execute(
                select(conversation_messages.c.created_at)
                .where(
                    conversation_messages.c.conversation_id == pulse.primary_conversation_id,
                    conversation_messages.c.user_id == pulse.user_id,
                    conversation_messages.c.role == "user",
                )
                .order_by(conversation_messages.c.sequence.desc())
                .limit(1)
            ).scalar()
            last_pulse_user_msg = _ensure_utc(last_msg_dt)

        # 7) Installed active skills (up to 8, owned by user)
        active_skills: list[dict[str, Any]] = []
        try:
            skill_rows = (
                conn.execute(
                    select(
                        skills.c.skill_id,
                        skill_versions.c.name,
                        skill_versions.c.description,
                    )
                    .join(skill_versions, skill_versions.c.skill_record_id == skills.c.id)
                    .where(
                        skills.c.user_id == pulse.user_id,
                        skills.c.enabled.is_(True),
                    )
                    .order_by(skills.c.updated_at.desc(), skill_versions.c.id.desc())
                    .limit(24)
                )
                .mappings()
                .all()
            )
            seen_skills: set[str] = set()
            for srow in skill_rows:
                sid = str(srow.get("skill_id") or "").strip()
                if not sid or sid in seen_skills:
                    continue
                seen_skills.add(sid)
                active_skills.append(
                    {
                        "skill_id": sid,
                        "name": str(srow.get("name") or sid).strip()[:80],
                        "description": str(srow.get("description") or "").strip()[:160],
                    }
                )
                if len(active_skills) >= 8:
                    break
        except Exception:
            active_skills = []

        # 8) Tracked active objectives with category, cadence, check status, and tracking_config
        tracked_objectives: list[dict[str, Any]] = []
        obj_snap_rows = (
            conn.execute(
                select(pulse_objectives)
                .where(
                    pulse_objectives.c.user_id == pulse.user_id,
                    pulse_objectives.c.pulse_id == pulse.pulse_id,
                    pulse_objectives.c.status == "active",
                )
                .order_by(pulse_objectives.c.updated_at.desc())
                .limit(12)
            )
            .mappings()
            .all()
        )
        for orow in obj_snap_rows:
            tracked_objectives.append(
                {
                    "objective_id": str(orow["objective_id"]),
                    "title": str(orow.get("title") or "").strip()[:120],
                    "category": str(orow.get("category") or "custom"),
                    "cadence_minutes": (
                        int(orow["cadence_minutes"]) if orow.get("cadence_minutes") is not None else None
                    ),
                    "last_check_status": (
                        str(orow["last_check_status"]) if orow.get("last_check_status") else None
                    ),
                    "last_check_summary": (
                        str(orow["last_check_summary"])[:240] if orow.get("last_check_summary") else None
                    ),
                    "tracking_config": _loads_payload(orow.get("tracking_config_json")),
                }
            )

    return PulseContextSnapshot(
        recent_conversations=tuple(recent_convs),
        active_sessions=tuple(active_sessions),
        active_projects=tuple(active_projs),
        stalled_or_failed_sessions=tuple(stalled_failed),
        recent_memories=tuple(recent_mems),
        recent_initiatives=tuple(recent_inits),
        active_skills=tuple(active_skills),
        tracked_objectives=tuple(tracked_objectives),
        last_pulse_user_message_at=last_pulse_user_msg,
    )


def collect_all_deltas(
    engine: Engine,
    store: PulseStore,
    pulse: PulseInstance,
    *,
    profile_files: bool = False,
    sandbox_manager: Any | None = None,
    monitor_providers: Sequence[MonitorProvider] = (),
    update_status_provider: UpdateStatusProvider | None = None,
    defer_cursors: Sequence[str] = (),
    task_events_only: bool = False,
    now: datetime | None = None,
) -> ObservationBatch:
    """Run all 7 deterministic Zero-LLM collectors and persist updated cursors idempotently.

    Collectors listed in ``defer_cursors`` compute their next cursor in memory and expose
    it via ``batch.cursors`` + ``batch.deferred_cursors`` without writing to the DB yet, so
    callers (e.g. ``PulseEngine.run_cycle``) can commit deterministic cursors ONLY after
    delivery succeeds (preventing silent loss on post-collection aborts like ``lease_lost``).

    ``task_events_only`` runs just the finished-task collector and leaves every other cursor
    untouched, so what the skipped collectors would have seen is still there for the next full cycle.
    """
    utc_now = _utcnow(now)
    defer_set = {str(name).strip() for name in defer_cursors if str(name).strip()}
    all_deltas: list[ObservationDelta] = []
    updated_cursors: dict[str, dict[str, Any]] = {}
    previous_cursors: dict[str, dict[str, Any]] = {}
    deferred_cursors: dict[str, int] = {}

    def _record_cursor(cname: str, next_cur: dict[str, Any], delta_count: int) -> None:
        updated_cursors[cname] = next_cur
        if cname in defer_set:
            deferred_cursors[cname] = delta_count
        else:
            store.set_cursor(pulse.user_id, pulse.pulse_id, cname, next_cur, last_delta_count=delta_count)

    if not task_events_only:
        conv_collector = ConversationsCollector()
        conv_cursor = store.get_cursor(pulse.pulse_id, conv_collector.name)
        previous_cursors[conv_collector.name] = copy.deepcopy(conv_cursor)
        conv_deltas, conv_next = conv_collector.collect(engine, pulse, conv_cursor, now=utc_now)
        _record_cursor(conv_collector.name, conv_next, len(conv_deltas))
        all_deltas.extend(conv_deltas)

        files_collector = FilesAndProjectsCollector(
            profile_files=profile_files,
            sandbox_manager=sandbox_manager,
        )
        files_cursor = store.get_cursor(pulse.pulse_id, files_collector.name)
        previous_cursors[files_collector.name] = copy.deepcopy(files_cursor)
        files_deltas, files_next = files_collector.collect(engine, pulse, files_cursor, now=utc_now)
        _record_cursor(files_collector.name, files_next, len(files_deltas))
        all_deltas.extend(files_deltas)

        obj_collector = ObjectivesAndGoalsCollector()
        obj_cursor = store.get_cursor(pulse.pulse_id, obj_collector.name)
        previous_cursors[obj_collector.name] = copy.deepcopy(obj_cursor)
        obj_deltas, obj_next = obj_collector.collect(engine, store, pulse, obj_cursor, now=utc_now)
        _record_cursor(obj_collector.name, obj_next, len(obj_deltas))
        all_deltas.extend(obj_deltas)

        ext_collector = ExternalMonitorsCollector(providers=monitor_providers)
        ext_cursor = store.get_cursor(pulse.pulse_id, ext_collector.name)
        previous_cursors[ext_collector.name] = copy.deepcopy(ext_cursor)
        ext_deltas, ext_next = ext_collector.collect(pulse, ext_cursor, now=utc_now)
        _record_cursor(ext_collector.name, ext_next, len(ext_deltas))
        all_deltas.extend(ext_deltas)

        sys_collector = SystemEventsCollector(
            profile_files=profile_files,
            update_status_provider=update_status_provider,
        )
        sys_cursor = store.get_cursor(pulse.pulse_id, sys_collector.name)
        previous_cursors[sys_collector.name] = copy.deepcopy(sys_cursor)
        sys_deltas, sys_next = sys_collector.collect(engine, pulse, sys_cursor, now=utc_now)
        _record_cursor(sys_collector.name, sys_next, len(sys_deltas))
        all_deltas.extend(sys_deltas)

        mem_collector = MemoriesCollector()
        mem_cursor = store.get_cursor(pulse.pulse_id, mem_collector.name)
        previous_cursors[mem_collector.name] = copy.deepcopy(mem_cursor)
        mem_deltas, mem_next = mem_collector.collect(engine, pulse, mem_cursor, now=utc_now)
        _record_cursor(mem_collector.name, mem_next, len(mem_deltas))
        all_deltas.extend(mem_deltas)

    from .task_events import TaskFinishedCollector

    task_collector = TaskFinishedCollector()
    task_cursor = store.get_cursor(pulse.pulse_id, task_collector.name)
    previous_cursors[task_collector.name] = copy.deepcopy(task_cursor)
    task_deltas, task_next = task_collector.collect(engine, pulse, task_cursor, now=utc_now)
    _record_cursor(task_collector.name, task_next, len(task_deltas))
    all_deltas.extend(task_deltas)

    any_tainted = any(d.tainted for d in all_deltas)
    return ObservationBatch(
        pulse_id=pulse.pulse_id,
        user_id=pulse.user_id,
        deltas=tuple(all_deltas),
        cursors=updated_cursors,
        previous_cursors=previous_cursors,
        deferred_cursors=deferred_cursors,
        tainted=any_tainted,
        observed_at=utc_now,
    )


__all__ = [
    "ConversationsCollector",
    "EXTERNAL_DOCUMENT_EXTENSIONS",
    "ExternalMonitorsCollector",
    "FilesAndProjectsCollector",
    "MemoriesCollector",
    "MonitorProvider",
    "ObjectivesAndGoalsCollector",
    "SystemEventsCollector",
    "TRACKED_FILE_EXTENSIONS",
    "UpdateStatusProvider",
    "build_recent_context_snapshot",
    "collect_all_deltas",
]
