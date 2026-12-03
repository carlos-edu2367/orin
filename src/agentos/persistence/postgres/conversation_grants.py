"""Durable per-conversation permission grants for ``allow_conversation`` (R-22)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import and_, insert, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

from agentos.agentic.tools.public_names import internal_name
from agentos.permissions.powershell import analyze_for
from agentos.permissions.rules import (
    EDIT_FAMILY,
    SHELL_TOOLS,
    MatchContext,
    command_allowed,
    initiator_clause_matches,
    parse_rule,
    rule_matches,
    suggest_rule,
)
from agentos.permissions.shell import default_shell, is_standing_eligible_shell_command

from .schema import conversation_permission_grants


def normalize_workspace_root(workspace_root: Path | str | None) -> str:
    if workspace_root is None:
        return ""
    raw = str(workspace_root).strip()
    if not raw:
        return ""
    try:
        return str(Path(raw).resolve()).replace("\\", "/").lower()
    except OSError:
        return raw.replace("\\", "/").lower()


def normalize_mcp_server(tool_name: str, mcp_server: str | None = None) -> str:
    if mcp_server is not None and str(mcp_server).strip():
        return str(mcp_server).strip().lower()
    clean = str(tool_name or "").strip()
    if clean.startswith("mcp__"):
        parts = clean.split("__", 2)
        if len(parts) >= 2 and parts[1].strip():
            return parts[1].strip().lower()
    return ""


def normalize_grant_key(
    tool_name: str,
    *,
    arguments: Mapping[str, Any] | None = None,
    rule_text: str | None = None,
    workspace_root: Path | str | None = None,
    mcp_server: str | None = None,
    shell: str | None = None,
) -> tuple[str, str, str, str, str]:
    """Return canonical ``(tool_name, specifier, workspace_root, mcp_server, rule_text)``."""
    raw_tool = str(tool_name or "").strip()
    canonical_tool = raw_tool if raw_tool.startswith("mcp__") else internal_name(raw_tool)
    norm_ws = normalize_workspace_root(workspace_root)
    norm_mcp = normalize_mcp_server(canonical_tool, mcp_server)

    effective_rule = str(rule_text or "").strip()
    if not effective_rule and arguments is not None:
        ws_path = Path(str(workspace_root)) if workspace_root else Path.cwd()
        ctx = MatchContext(ws_path, Path.home(), shell or default_shell())
        effective_rule = suggest_rule(canonical_tool, arguments, ctx)
    parsed = parse_rule(effective_rule, kind="allow", source="allow_conversation") if effective_rule else None
    if parsed is not None:
        canonical_tool = parsed.tool
        specifier = str(parsed.specifier or parsed.tool).strip()
        effective_rule = parsed.raw
    else:
        specifier = effective_rule or canonical_tool
        effective_rule = effective_rule or canonical_tool
    norm_mcp = normalize_mcp_server(canonical_tool, mcp_server)
    return canonical_tool, specifier, norm_ws, norm_mcp, effective_rule


@dataclass(frozen=True, slots=True)
class ConversationGrant:
    grant_id: str
    user_id: str
    conversation_id: str
    tool_name: str
    specifier: str
    workspace_root: str
    mcp_server: str
    rule_text: str
    created_at: datetime
    revoked_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "grant_id": self.grant_id,
            "user_id": self.user_id,
            "conversation_id": self.conversation_id,
            "tool_name": self.tool_name,
            "specifier": self.specifier,
            "workspace_root": self.workspace_root,
            "mcp_server": self.mcp_server,
            "rule_text": self.rule_text,
            "created_at": self.created_at.isoformat() if isinstance(self.created_at, datetime) else str(self.created_at),
            "revoked_at": self.revoked_at.isoformat() if isinstance(self.revoked_at, datetime) else self.revoked_at,
        }


def _row_to_grant(row: Mapping[str, Any]) -> ConversationGrant:
    return ConversationGrant(
        grant_id=str(row["grant_id"]),
        user_id=str(row["user_id"]),
        conversation_id=str(row["conversation_id"]),
        tool_name=str(row["tool_name"]),
        specifier=str(row["specifier"]),
        workspace_root=str(row.get("workspace_root") or ""),
        mcp_server=str(row.get("mcp_server") or ""),
        rule_text=str(row["rule_text"]),
        created_at=row["created_at"],
        revoked_at=row.get("revoked_at"),
    )


class PostgresConversationGrantStore:
    """SQLite/Postgres store for revocable per-conversation permission grants (R-22)."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def grant(
        self,
        *,
        user_id: str,
        conversation_id: str,
        tool_name: str,
        specifier: str | None = None,
        rule_text: str | None = None,
        arguments: Mapping[str, Any] | None = None,
        workspace_root: Path | str | None = None,
        mcp_server: str | None = None,
        shell: str | None = None,
    ) -> ConversationGrant:
        norm_tool, norm_spec, norm_ws, norm_mcp, norm_rule = normalize_grant_key(
            tool_name,
            arguments=arguments,
            rule_text=rule_text,
            workspace_root=workspace_root,
            mcp_server=mcp_server,
            shell=shell,
        )
        if specifier is not None and str(specifier).strip():
            norm_spec = str(specifier).strip()
        if not norm_spec:
            raise ValueError("Conversation grant requires a non-empty normalized specifier")

        now = datetime.now(UTC)
        new_id = f"cpg_{uuid4().hex[:16]}"
        where_active = and_(
            conversation_permission_grants.c.conversation_id == str(conversation_id),
            conversation_permission_grants.c.tool_name == norm_tool,
            conversation_permission_grants.c.specifier == norm_spec,
            conversation_permission_grants.c.workspace_root == norm_ws,
            conversation_permission_grants.c.mcp_server == norm_mcp,
            conversation_permission_grants.c.revoked_at.is_(None),
        )
        try:
            with self._engine.begin() as conn:
                existing = conn.execute(
                    select(conversation_permission_grants).where(where_active).limit(1)
                ).mappings().first()
                if existing is not None:
                    return _row_to_grant(existing)
                conn.execute(
                    insert(conversation_permission_grants).values(
                        grant_id=new_id,
                        user_id=str(user_id),
                        conversation_id=str(conversation_id),
                        tool_name=norm_tool,
                        specifier=norm_spec,
                        workspace_root=norm_ws,
                        mcp_server=norm_mcp,
                        rule_text=norm_rule,
                        created_at=now,
                        revoked_at=None,
                    )
                )
        except IntegrityError:
            with self._engine.connect() as conn:
                existing = conn.execute(
                    select(conversation_permission_grants).where(where_active).limit(1)
                ).mappings().first()
                if existing is not None:
                    return _row_to_grant(existing)
            raise
        return ConversationGrant(
            grant_id=new_id,
            user_id=str(user_id),
            conversation_id=str(conversation_id),
            tool_name=norm_tool,
            specifier=norm_spec,
            workspace_root=norm_ws,
            mcp_server=norm_mcp,
            rule_text=norm_rule,
            created_at=now,
            revoked_at=None,
        )

    def list_for_conversation(
        self,
        conversation_id: str,
        *,
        user_id: str | None = None,
        include_revoked: bool = False,
    ) -> list[ConversationGrant]:
        clauses = [conversation_permission_grants.c.conversation_id == str(conversation_id)]
        if user_id is not None:
            clauses.append(conversation_permission_grants.c.user_id == str(user_id))
        if not include_revoked:
            clauses.append(conversation_permission_grants.c.revoked_at.is_(None))
        with self._engine.connect() as conn:
            rows = conn.execute(
                select(conversation_permission_grants)
                .where(and_(*clauses))
                .order_by(conversation_permission_grants.c.created_at.asc())
            ).mappings().all()
        return [_row_to_grant(r) for r in rows]

    def revoke(self, conversation_id: str, grant_id: str, *, user_id: str) -> bool:
        now = datetime.now(UTC)
        with self._engine.begin() as conn:
            res = conn.execute(
                update(conversation_permission_grants)
                .where(
                    conversation_permission_grants.c.grant_id == str(grant_id),
                    conversation_permission_grants.c.conversation_id == str(conversation_id),
                    conversation_permission_grants.c.user_id == str(user_id),
                    conversation_permission_grants.c.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return bool(res.rowcount and res.rowcount > 0)

    def matches(
        self,
        *,
        conversation_id: str,
        tool_name: str,
        arguments: Mapping[str, Any] | None = None,
        workspace_root: Path | str | None = None,
        mcp_server: str | None = None,
        shell: str | None = None,
    ) -> ConversationGrant | None:
        grants = self.list_for_conversation(conversation_id)
        return match_conversation_grant(
            grants,
            conversation_id=conversation_id,
            tool_name=tool_name,
            arguments=arguments,
            workspace_root=workspace_root,
            mcp_server=mcp_server,
            shell=shell,
        )


def match_conversation_grant(
    grants: Any,
    *,
    conversation_id: str | None,
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
    workspace_root: Path | str | None = None,
    mcp_server: str | None = None,
    shell: str | None = None,
    analysis: Any = None,
    ctx: MatchContext | None = None,
    initiator_kind: str = "person",
) -> ConversationGrant | None:
    """Match a conversation grant using the PermissionEngine's fail-closed parser and rule matcher (R-22).

    Never uses ``suggest_rule`` to match candidate invocations. For shell tools,
    requires the fail-closed shell parser to classify the candidate as a single
    simple command (no compound operators, pipes, redirections, subshells, or
    substitutions) and evaluates the grant's parsed rule with ``command_allowed``.
    """
    if not grants:
        return None
    raw_tool = str(tool_name or "").strip()
    canonical_tool = raw_tool if raw_tool.startswith("mcp__") else internal_name(raw_tool)
    norm_ws = normalize_workspace_root(workspace_root)
    norm_mcp = normalize_mcp_server(canonical_tool, mcp_server)
    args = dict(arguments or {})
    dialect = "powershell" if canonical_tool == "powershell" else (shell or default_shell())
    eff_ctx = ctx
    if eff_ctx is None:
        ws_path = Path(str(workspace_root)) if workspace_root else Path.cwd()
        eff_ctx = MatchContext(ws_path, Path.home(), dialect, initiator_kind=initiator_kind)  # type: ignore[arg-type]

    shell_analysis = analysis
    if canonical_tool in SHELL_TOOLS:
        raw_cmd = str(args.get("command") or "")
        if shell_analysis is None:
            shell_analysis = analyze_for(raw_cmd, dialect)
        if not is_standing_eligible_shell_command(raw_cmd, shell_analysis):
            return None

    for g in grants:
        if g.revoked_at is not None:
            continue
        if conversation_id is not None and g.conversation_id != str(conversation_id):
            continue
        if (g.workspace_root or "") != norm_ws or (g.mcp_server or "") != norm_mcp:
            continue
        parsed = parse_rule(g.rule_text, kind="allow", source="allow_conversation")
        if parsed is None or parsed.tool == "*":
            continue
        if not initiator_clause_matches(parsed, initiator_kind):
            continue
        if canonical_tool in SHELL_TOOLS:
            if parsed.tool != canonical_tool or parsed.specifier is None:
                continue
            if command_allowed(parsed.specifier, shell_analysis.subcommands[0], shell=dialect):
                return g
            continue
        if parsed.tool in EDIT_FAMILY and parsed.specifier is None:
            continue
        if rule_matches(parsed, canonical_tool, args, eff_ctx, analysis=shell_analysis, any_meaning=False):
            return g
    return None


__all__ = [
    "ConversationGrant",
    "PostgresConversationGrantStore",
    "match_conversation_grant",
    "normalize_grant_key",
    "normalize_mcp_server",
    "normalize_workspace_root",
]
