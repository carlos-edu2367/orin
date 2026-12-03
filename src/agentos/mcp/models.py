"""Value types for MCP server configuration and remote tool descriptors.

A descriptor arriving from a remote server is untrusted data (RFC 903): these
types only carry it, never grant anything because of it.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Mapping

MAX_SLUG_LENGTH = 32
TOOL_NAME_PREFIX = "mcp"


class McpTransport(StrEnum):
    STDIO = "stdio"
    HTTP = "http"
    # W5: only servers in configuration files use these two (the model can propose stdio or http only).
    SSE = "sse"
    WEBSOCKET = "ws"
    # W6: an SDK host's in-process server, reached through `orin code` (only from --mcp-config).
    SDK = "sdk"


class McpServerState(StrEnum):
    PENDING_APPROVAL = "pending_approval"
    ACTIVE = "active"
    DISABLED = "disabled"
    ERROR = "error"


class McpAuthKind(StrEnum):
    NONE = "none"
    STATIC = "static"
    OAUTH = "oauth"


def slugify(value: str) -> str:
    slug = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value.lower())).strip("-")
    if not slug:
        raise ValueError("mcp server name does not produce an identifier")
    return slug[:MAX_SLUG_LENGTH].rstrip("-")


def qualified_tool_name(slug: str, tool_name: str) -> str:
    return f"{TOOL_NAME_PREFIX}__{slug}__{tool_name}"


@dataclass(frozen=True, slots=True)
class McpToolDescriptor:
    name: str
    description: str
    input_schema: Mapping[str, Any]
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None

    @property
    def annotations_dict(self) -> dict[str, bool]:
        out: dict[str, bool] = {}
        if self.read_only_hint is not None:
            out["readOnlyHint"] = self.read_only_hint
        if self.destructive_hint is not None:
            out["destructiveHint"] = self.destructive_hint
        if self.idempotent_hint is not None:
            out["idempotentHint"] = self.idempotent_hint
        if self.open_world_hint is not None:
            out["openWorldHint"] = self.open_world_hint
        return out


def tools_digest(tools: tuple[McpToolDescriptor, ...]) -> str:
    entries = []
    for item in tools:
        ann = item.annotations_dict
        if ann:
            entries.append((item.name, item.description, json.dumps(item.input_schema, sort_keys=True), json.dumps(ann, sort_keys=True)))
        else:
            entries.append((item.name, item.description, json.dumps(item.input_schema, sort_keys=True)))
    payload = sorted(entries)
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class McpServerConfig:
    server_id: str
    user_id: str
    slug: str
    display_name: str
    transport: McpTransport
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    # Names only. Values live encrypted and never enter this type.
    secret_names: tuple[str, ...] = ()
    catalog_id: str | None = None
    tool_allowlist: tuple[str, ...] | None = None
    state: McpServerState = McpServerState.PENDING_APPROVAL
    state_reason: str = ""
    protocol_version: str = ""
    tools_digest: str = ""
    auth_kind: McpAuthKind = McpAuthKind.NONE
    # W5: where the server was configured — "orin" (Orin's own list) or the file scope (managed, user, local,
    # project) — and, for a file's stdio server, the folder it starts in.
    origin: str = "orin"
    cwd: str | None = None
    # R-18: whether readOnlyHint from this server is trusted for policy relaxation (managed/user/local/explicitly enabled).
    hints_trusted: bool = False

    def __post_init__(self) -> None:
        if self.transport is McpTransport.STDIO and not self.command:
            raise ValueError("a stdio mcp server requires a command")
        if self.transport not in (McpTransport.STDIO, McpTransport.SDK) and not self.url:
            raise ValueError(f"an {self.transport.value} mcp server requires a url")
        if self.slug != slugify(self.slug):
            raise ValueError("mcp server slug is not normalized")

    @property
    def is_usable(self) -> bool:
        return self.state is McpServerState.ACTIVE


__all__ = [
    "MAX_SLUG_LENGTH", "McpAuthKind", "McpServerConfig", "McpServerState", "McpToolDescriptor",
    "McpTransport", "qualified_tool_name", "slugify", "tools_digest",
]
