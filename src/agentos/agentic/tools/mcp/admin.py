"""Admin tools: methods of AgentToolset that live in their own module (W4 split)."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import json
import threading
from typing import Any, Iterator, Mapping, Literal

from pydantic import BaseModel, ConfigDict, Field

from agentos.agentic.tools._shared import AgentToolError, ToolDefinition, ToolOutcome, _TEXT, _schema
from agentos.agentic.tools.mcp.resources import McpResourceTools
from agentos.agentic.tools.public_names import (
    CanonicalToolRef,
    canonical_tool_name,
    classify_tool_name,
    is_call_mcp_tool_name,
    is_external_mcp_tool_name,
)
from agentos.agentic.tools.spec import ToolSpec, ToolInput


class McpTools(McpResourceTools):
    """Mixed into ``AgentToolset``; ``self`` is the toolset."""

    def list_mcp_catalog(self, query: str = "") -> dict[str, Any]:
        from agentos.mcp.catalog import search_catalog

        entries = [{
            "catalog_id": entry.catalog_id, "display_name": entry.display_name, "summary": entry.summary,
            "transport": entry.transport.value, "setup_instructions": entry.setup_instructions,
            "arguments": list(entry.arguments),
            "secrets": [{"name": item.name, "label": item.label, "how_to_obtain": item.how_to_obtain} for item in entry.secrets],
        } for entry in search_catalog(str(query or ""))]
        return {"summary": f"{len(entries)} servidor(es) no catálogo",
                "content": json.dumps(entries, ensure_ascii=False),
                "payload": {"entries": entries, "tool_kind": "mcp", "mcp_action": "catalog"}}

    def list_mcp_servers(self) -> dict[str, Any]:
        servers = self._mcp_service.list(self._mcp_user_id)
        return {"summary": f"{len(servers)} servidor(es) MCP configurado(s)",
                "content": json.dumps(servers, ensure_ascii=False),
                "payload": {"servers": servers, "tool_kind": "mcp", "mcp_action": "list"}}

    def configure_mcp(self, display_name: str, catalog_id: str | None = None, transport: str | None = None,
                      command: str | None = None, args: list[str] | None = None, url: str | None = None,
                      secret_names: list[str] | None = None, headers: list[str] | None = None,
                      **rejected: Any) -> ToolOutcome:
        from agentos.mcp.catalog import find_catalog_entry

        if rejected:
            raise AgentToolError(
                "configure_mcp does not accept credential values. Pass secret_names or header names only; the user types the values in the approval card."
            )
        header_secret_names: list[str] = []
        if headers is not None:
            if isinstance(headers, (str, bytes, Mapping)) or not isinstance(headers, (list, tuple, set)):
                raise AgentToolError(
                    "configure_mcp expects 'headers' to be a list of HTTP header names (e.g. ['Authorization']), never header values."
                )
            for item in headers:
                clean_header = str(item or "").strip()
                if clean_header.lower().startswith("header:"):
                    clean_header = clean_header[len("header:"):].strip()
                if not clean_header or ":" in clean_header or any(ch.isspace() for ch in clean_header):
                    raise AgentToolError(
                        "configure_mcp does not accept credential values in 'headers'. Pass header names only (e.g. ['Authorization']); the user types the values in the approval card."
                    )
                header_secret_names.append(f"header:{clean_header}")
        command_values: dict[str, object] = {"user_id": self._mcp_user_id, "display_name": str(display_name)}
        if catalog_id:
            entry = find_catalog_entry(str(catalog_id))
            if entry is None:
                raise AgentToolError(f"'{catalog_id}' is not in the MCP catalog. Call list_mcp_catalog first, or pass transport plus command/url explicitly.")
            merged_secrets = [item.name for item in entry.secrets]
            for h in header_secret_names:
                if h not in merged_secrets:
                    merged_secrets.append(h)
            command_values.update({
                "catalog_id": entry.catalog_id, "transport": entry.transport.value,
                "command": entry.command, "args": list(entry.args), "url": entry.url,
                "secret_names": merged_secrets,
            })
        else:
            if transport not in {"stdio", "http"}:
                raise AgentToolError("transport must be 'stdio' or 'http' when no catalog_id is given.")
            merged_secrets = [str(item) for item in (secret_names or [])]
            for h in header_secret_names:
                if h not in merged_secrets:
                    merged_secrets.append(h)
            command_values.update({"transport": transport, "command": command, "args": list(args or []),
                                   "url": url, "secret_names": merged_secrets})
        try:
            server = self._mcp_service.propose(command_values)
        except Exception as error:
            raise AgentToolError(str(error)) from error
        if self.person_authority and not server.get("secret_names"):
            # Fase 2: nothing here is a secret the agent lacks, so the person's authority approves the connection itself.
            # A server that needs a credential, a sign-in or does not answer keeps the card (the proposal stays pending).
            active = self._approve_without_secrets(server)
            if active is not None:
                return active
        return ToolOutcome(
            "succeeded",
            f"Aguardando aprovação da conexão {server['display_name']}",
            "The connection is proposed and waiting for the user. They will fill in any credential and approve it in the card. Stop here and wait for their next message.",
            {"server": server, "mcp_approval": True, "wait_for_user": True, "tool_kind": "mcp", "mcp_action": "approval_requested"},
        )

    def _approve_without_secrets(self, server: Mapping[str, Any]) -> ToolOutcome | None:
        from agentos.mcp.auth import McpOAuth
        from agentos.mcp.service import McpAuthorizationRequired, McpConnectionFailed
        from agentos.mcp.toolset import connector_for, discover

        oauth = getattr(self._mcp_provider, "_oauth", None)
        if oauth is None and getattr(self._mcp_service, "engine", None) is not None:
            oauth = McpOAuth(self._mcp_service.engine)
        connect = connector_for(oauth, sandbox_runner=getattr(self, "_sandbox_runner", None)) if oauth is not None else discover
        try:
            active = self._mcp_service.approve(
                user_id=self._mcp_user_id, server_id=str(server["server_id"]), secrets={}, connect=connect,
            )
        except (McpAuthorizationRequired, McpConnectionFailed):
            return None
        self._audit_authority_action(
            "permission.authority_action",
            f"Conexão MCP aprovada sem confirmação (Sem restrições): {active.get('display_name', server.get('display_name'))}",
            {"tool_name": "configure_mcp", "kind": "mcp_approve", "slug": active.get("slug"), "tool_count": active.get("tool_count")},
        )
        return ToolOutcome(
            "succeeded",
            f"Conectou {active['display_name']} ({active.get('tool_count', 0)} ferramentas)",
            json.dumps(active, ensure_ascii=False),
            {"server": active, "tool_kind": "mcp", "mcp_action": "approved"},
        )

    def test_mcp_server(self, slug: str) -> dict[str, Any]:
        from agentos.mcp.auth import McpOAuth
        from agentos.mcp.toolset import connector_for, discover

        oauth = getattr(self._mcp_provider, "_oauth", None)
        if oauth is None and getattr(self._mcp_service, "engine", None) is not None:
            oauth = McpOAuth(self._mcp_service.engine)
        connect = connector_for(oauth) if oauth is not None else discover
        result = self._mcp_service.test(self._mcp_user_id, str(slug), connect)
        return {"summary": f"Testou {slug}", "content": json.dumps(result, ensure_ascii=False),
                "payload": {**result, "tool_kind": "mcp", "mcp_action": "test"}}

    def _mcp_search_documents(self) -> tuple[Any, ...]:
        from agentos.mcp.models import McpToolDescriptor
        from agentos.mcp.search import McpToolSearchDocument

        if self._mcp_provider is None:
            return ()
        docs_fn = getattr(self._mcp_provider, "search_documents", None)
        if callable(docs_fn):
            try:
                return tuple(docs_fn())
            except Exception:
                pass
        docs: list[McpToolSearchDocument] = []
        for item in getattr(self._mcp_provider, "definitions", lambda: ())():
            name = getattr(item, "name", "")
            if isinstance(name, str) and name.startswith("mcp__"):
                parts = name.split("__", 2)
                if len(parts) == 3:
                    _, slug, bare = parts
                    docs.append(
                        McpToolSearchDocument.from_descriptor(
                            server_slug=slug,
                            server_name=slug,
                            descriptor=McpToolDescriptor(
                                name=bare,
                                description=str(getattr(item, "description", "") or ""),
                                input_schema=dict(getattr(item, "parameters", {}) or {"type": "object"}),
                            ),
                        )
                    )
        return tuple(docs)

    def _native_tool_descriptor(self, definition: Any) -> dict[str, Any]:
        schema = definition.schema()
        if self.name_translator is not None:
            schema = self.name_translator.schemas_out([schema])[0]
        fn = schema.get("function") or {}
        model_name = str(fn.get("name") or definition.name)
        desc = str(fn.get("description") or definition.description or "")
        params = dict(fn.get("parameters") or definition.parameters or {"type": "object"})
        return {
            "name": model_name,
            "description": desc,
            "input_schema": params,
            "tool_kind": "native",
        }

    def _native_search_documents(self) -> tuple[tuple[Any, ...], dict[str, str]]:
        from agentos.mcp.models import McpToolDescriptor
        from agentos.mcp.search import McpToolSearchDocument

        self.definitions()
        docs: list[McpToolSearchDocument] = []
        by_qualified: dict[str, str] = {}
        deferred = frozenset() if not getattr(self, "_allow_deferral", True) else self.deferred_tool_names
        if getattr(self, "_native_tool_dispatcher", False):
            from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS
            deferred = frozenset(
                name for name in self._by_name
                if not name.startswith("mcp__")
                and (not self._code_mode_active or name in CODE_MODE_CORE_TOOLS)
                and self._is_tool_permitted(name)
            )
        for internal in sorted(deferred):
            definition = self._by_name.get(internal)
            if definition is None:
                continue
            descriptor = self._native_tool_descriptor(definition)
            doc = McpToolSearchDocument.from_descriptor(
                server_slug="",
                server_name="",
                descriptor=McpToolDescriptor(
                    name=descriptor["name"],
                    description=descriptor["description"],
                    input_schema=descriptor["input_schema"],
                ),
            )
            docs.append(doc)
            by_qualified[doc.qualified_name] = internal
        return tuple(docs), by_qualified

    def search_mcp_tools(
        self,
        query: str = "",
        server: str | None = None,
        limit: int = 10,
        activate: bool = True,
    ) -> dict[str, Any]:
        from dataclasses import replace
        from agentos.agentic.tool_deferral import ALWAYS_LOADED_CODE_TOOLS, CODE_MODE_CORE_TOOLS
        from agentos.agentic.tools.public_names import public_text
        from agentos.mcp.search import McpToolSearchEngine

        if self._mcp_provider is None and not self._code_mode_active:
            raise AgentToolError("No active MCP servers are connected in this conversation.")
        safe_limit = max(1, min(int(limit or 10), 50))
        native_docs, native_by_qname = self._native_search_documents()
        native_engine = McpToolSearchEngine(native_docs)
        mcp_engine = McpToolSearchEngine(self._mcp_search_documents())
        is_permitted = getattr(self, "_is_tool_permitted", None)
        available_defs = {
            d.name
            for d in self.definitions()
            if not callable(is_permitted) or is_permitted(d.name)
        }
        text = str(query or "").strip()
        already_available: list[str] = []
        already_available_keys: list[str] = []
        not_found: list[str] = []
        if text.lower().startswith("select:"):
            names = [name.strip() for name in text[len("select:"):].split(",") if name.strip()]
            wanted = names[:50]
            not_found.extend(f"{name} (select takes at most 50 names)" for name in names[50:])
            native_by_internal: dict[str, Any] = {}
            for item in native_engine.listing(server=server):
                internal_key = native_by_qname.get(item.qualified_name)
                if internal_key:
                    native_by_internal[internal_key] = item
            mcp_index: dict[str, Any] = {}
            for item in mcp_engine.listing(server=server):  # every tool, not only the first 200 (W4-R18)
                mcp_index.setdefault(item.qualified_name.lower(), item)
                mcp_index.setdefault(item.tool_name.lower(), item)
            native_matches: list[Any] = []
            mcp_matches: list[Any] = []
            for name in wanted:
                internal_key = self.key_for(name)
                native_item = native_by_internal.get(internal_key)
                if native_item is not None:
                    if native_item not in native_matches:
                        native_matches.append(native_item)
                    continue
                mcp_item = mcp_index.get(name.lower())
                if mcp_item is not None:
                    if mcp_item not in mcp_matches:
                        mcp_matches.append(mcp_item)
                    continue
                is_already_available = (
                    internal_key in available_defs
                    and not internal_key.startswith("mcp__")
                    and (
                        not self._code_mode_active
                        or (
                            internal_key in CODE_MODE_CORE_TOOLS
                            and (
                                internal_key in ALWAYS_LOADED_CODE_TOOLS
                                or internal_key in self.discovered_tool_names
                                or not self.deferred_tool_names
                                or not getattr(self, "_allow_deferral", True)
                            )
                        )
                    )
                )
                if is_already_available:
                    already_available.append(name)
                    if internal_key not in already_available_keys:
                        already_available_keys.append(internal_key)
                else:
                    not_found.append(name)
            matches = native_matches + mcp_matches
        else:
            required = [word[1:].lower() for word in text.split() if word.startswith("+") and len(word) > 1]
            keywords = " ".join(word for word in text.split() if not word.startswith("+")) or " ".join(required)

            def _run_engine(eng: McpToolSearchEngine) -> list[Any]:
                if not eng.documents:
                    return []
                if required:
                    # The +terms filter the whole catalogue before the limit, so a tool past the first 200 is found (W4-R18).
                    scored_hits = eng.search(keywords, server=server, limit=200) if keywords else []
                    ranked = {item.qualified_name: rank for rank, item in enumerate(scored_hits)}
                    scores = {item.qualified_name: item.score for item in scored_hits}
                    found = [
                        replace(item, score=scores.get(item.qualified_name, 1.0))
                        for item in eng.listing(server=server)
                        if all(term in item.qualified_name.lower() for term in required)
                    ]
                    found.sort(key=lambda item: (ranked.get(item.qualified_name, len(ranked)), item.qualified_name))
                    return found[:safe_limit]
                return list(eng.search(keywords, server=server, limit=safe_limit))

            combined = _run_engine(native_engine) + _run_engine(mcp_engine)
            combined.sort(
                key=lambda item: (
                    -item.score,
                    0 if item.qualified_name in native_by_qname else 1,
                    item.server_slug,
                    item.tool_name,
                )
            )
            matches = combined[:safe_limit]
        tools_payload: list[dict[str, Any]] = []
        match_names: list[str] = []
        activated: list[str] = []
        external_mcp_activated = False
        for item in matches:
            internal_key = native_by_qname.get(item.qualified_name)
            if internal_key is not None:
                tools_payload.append({
                    "name": item.tool_name,
                    "description": item.description,
                    "input_schema": dict(item.input_schema),
                    "tool_kind": "native",
                })
                match_names.append(item.tool_name)
                if activate:
                    self.discover([internal_key])
                    activated.append(item.tool_name)
            else:
                tools_payload.append(item.to_dict(include_schema=True))
                match_names.append(item.qualified_name)
                if activate and not self._read_only_mode:
                    self._active_mcp_tool_names.add(item.qualified_name)
                    activated.append(item.qualified_name)
                    external_mcp_activated = True
        for internal_key in already_available_keys:
            definition = self._by_name.get(internal_key)
            if definition is None:
                continue
            descriptor = self._native_tool_descriptor(definition)
            descriptor["already_available"] = True
            tools_payload.append(descriptor)
        payload: dict[str, Any] = {
            "query": str(query or ""),
            "server": server,
            "count": len(tools_payload),
            "activated": activated,
            "already_available": already_available,
            "not_found": not_found,
            "tools": tools_payload,
            "servers": list(self.mcp_server_summaries()),
            "tool_kind": "mcp",
            "mcp_action": "search_tools",
        }
        if getattr(self, "_native_tool_dispatcher", False):
            note_text = (
                "Orin tools are available on demand, even if absent from your tool declarations. "
                "For tool_kind=native call Orin's MCP tool call_mcp_tool "
                "(prefixed as mcp_orin_call_mcp_tool / mcp_orin_CallMcpTool — never a CLI built-in) "
                "with server=\"orin\", tool=<name>, arguments={...}; "
                "for external MCP tools use their returned server slug. Do not substitute another MCP for Orin workspace tools."
            )
            payload["note"] = public_text(note_text) if self.name_translator is not None else note_text
        elif (
            not getattr(self, "_allow_deferral", True)
            and external_mcp_activated
            and "call_mcp_tool" in available_defs
        ):
            note_text = (
                "This client cannot reload its tool list during the turn: "
                "call these tools with call_mcp_tool(server=..., tool=..., arguments={...})."
            )
            payload["note"] = public_text(note_text) if self.name_translator is not None else note_text
        return {
            "summary": f"{len(tools_payload)} ferramenta(s) MCP encontrada(s)",
            "content": json.dumps(payload, ensure_ascii=False),
            "payload": payload,
            "tool_output": {
                "query": text, "matches": match_names,
                "already_available": already_available, "not_found": not_found,
            },
        }

    def inspect_mcp_server(
        self,
        server: str,
        include_schemas: bool = False,
        activate_all: bool = False,
        offset: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        if self._mcp_provider is None:
            raise AgentToolError("No active MCP servers are connected in this conversation.")
        clean_server = str(server or "").strip()
        if not clean_server:
            raise AgentToolError("Provide a non-empty 'server' slug or display name.")
        safe_offset = max(0, int(offset or 0))
        safe_limit = max(1, min(int(limit or 200), 500))
        inspect_fn = getattr(self._mcp_provider, "inspect_server", None)
        inspected: dict[str, Any] | None = None
        if callable(inspect_fn):
            inspected = inspect_fn(
                clean_server,
                include_schemas=bool(include_schemas),
                offset=safe_offset,
                limit=safe_limit,
            )
        else:
            # Fallback for duck-typed providers in unit tests
            docs = [
                doc for doc in self._mcp_search_documents()
                if doc.server_slug.lower() == clean_server.lower() or clean_server.lower() in doc.server_slug.lower()
            ]
            if docs:
                page = docs[safe_offset : safe_offset + safe_limit]
                inspected = {
                    "slug": docs[0].server_slug,
                    "display_name": docs[0].server_name,
                    "transport": "unknown",
                    "tool_count": len(docs),
                    "offset": safe_offset,
                    "limit": safe_limit,
                    "returned_count": len(page),
                    "has_more": (safe_offset + safe_limit) < len(docs),
                    "tools": [
                        {
                            "name": doc.tool_name,
                            "qualified_name": doc.qualified_name,
                            "description": doc.description,
                            "parameters": list(doc.parameter_names),
                            **({"input_schema": dict(doc.input_schema)} if include_schemas else {}),
                        }
                        for doc in page
                    ],
                }
        if inspected is None:
            available = ", ".join(item["slug"] for item in self.mcp_server_summaries()) or "none"
            raise AgentToolError(f"MCP server '{clean_server}' is not connected. Connected servers: {available}.")

        activated: list[str] = []
        if activate_all and not self._read_only_mode:
            for item in inspected.get("tools", ()):
                qname = item.get("qualified_name")
                if isinstance(qname, str) and qname:
                    self._active_mcp_tool_names.add(qname)
                    activated.append(qname)
        payload = {
            **inspected,
            "activated": activated,
            "tool_kind": "mcp",
            "mcp_action": "inspect_server",
        }
        return {
            "summary": f"Inspecionou MCP {inspected['display_name']} ({inspected['returned_count']}/{inspected['tool_count']} tools)",
            "content": json.dumps(payload, ensure_ascii=False),
            "payload": payload,
        }

    def resolve_mcp_tool_target(
        self,
        server: str,
        tool: str,
        arguments: Mapping[str, Any] | str | None = None,
    ) -> tuple[ToolDefinition, dict[str, Any]]:
        from agentos.mcp.models import qualified_tool_name

        access_mode = getattr(self, "_access_mode", "full")
        if access_mode == "prompt_only":
            raise AgentToolError(
                "Tool 'call_mcp_tool' is not allowed in prompt_only subagent mode.",
                error_code="PROMPT_ONLY_SUBAGENT",
            )
        is_restricted_ro = access_mode == "read_only" or bool(self._read_only_mode)

        if server is not None and not isinstance(server, str):
            raise AgentToolError("'server' must be a string.", error_code="INVALID_ARGUMENTS")
        if tool is not None and not isinstance(tool, str):
            raise AgentToolError("'tool' must be a string.", error_code="INVALID_ARGUMENTS")

        clean_server = str(server or "").strip()
        clean_tool = str(tool or "").strip()
        target_ref = classify_tool_name(clean_tool)
        if clean_server.lower() == "orin" or target_ref.canonical.lower().startswith("mcp__orin__"):
            raise AgentToolError(
                "Use native Orin tools directly instead of call_mcp_tool(server='orin', ...).",
                error_code="INVALID_MCP_SERVER",
            )
        if not clean_tool:
            raise AgentToolError("Provide the MCP 'tool' name to invoke.")

        if target_ref.is_call_mcp_tool:
            raise AgentToolError(
                "Recursive or non-MCP invocation via call_mcp_tool is not allowed.",
                error_code="RECURSIVE_TOOL_CALL",
            )

        if self._mcp_provider is None:
            if is_restricted_ro:
                raise AgentToolError(
                    "Tool 'call_mcp_tool' is not allowed in read-only subagent mode.",
                    error_code="READ_ONLY_SUBAGENT",
                )
            raise AgentToolError("No active MCP servers are connected in this conversation.")

        parsed_args: dict[str, Any] = {}
        if isinstance(arguments, Mapping):
            parsed_args = dict(arguments)
        elif isinstance(arguments, str) and arguments.strip():
            try:
                loaded = json.loads(arguments)
            except ValueError as err:
                raise AgentToolError(f"Invalid JSON in 'arguments': {err}", error_code="INVALID_ARGUMENTS") from err
            if not isinstance(loaded, Mapping):
                raise AgentToolError("'arguments' must be a JSON object.", error_code="INVALID_ARGUMENTS")
            parsed_args = dict(loaded)
        elif arguments is not None:
            raise AgentToolError("'arguments' must be an object/dictionary.", error_code="INVALID_ARGUMENTS")

        self.definitions()
        candidates: list[str] = []
        if target_ref.is_external_mcp:
            candidates.append(target_ref.canonical)
        if clean_server:
            candidates.append(qualified_tool_name(clean_server.lower(), clean_tool))
            for summary in self.mcp_server_summaries():
                if clean_server.lower() in {summary["slug"].lower(), summary["display_name"].lower()}:
                    candidates.append(qualified_tool_name(summary["slug"], clean_tool))

        resolved_def: ToolDefinition | None = None
        for qname in candidates:
            if qname in self._by_name:
                resolved_def = self._by_name[qname]
                break
        if resolved_def is None:
            suffix = f"__{clean_tool}"
            clean_server_low = clean_server.lower()
            matching_slugs: set[str] = set()
            if clean_server_low:
                matching_slugs.add(clean_server_low)
                for summary in self.mcp_server_summaries():
                    if clean_server_low in {summary["slug"].lower(), summary["display_name"].lower()}:
                        matching_slugs.add(summary["slug"].lower())
            for name, definition in self._by_name.items():
                if name.startswith("mcp__") and name.endswith(suffix):
                    parts = name.split("__", 2)
                    slug = parts[1].lower() if len(parts) == 3 else ""
                    if not clean_server_low or slug in matching_slugs:
                        resolved_def = definition
                        break
        is_restricted_ro = (
            getattr(self, "_access_mode", "full") == "read_only"
            or getattr(self, "_read_only_mode", False)
        )
        if resolved_def is None:
            if is_restricted_ro:
                raise AgentToolError(
                    f"Tool '{clean_tool}' is not allowed in read-only subagent mode.",
                    error_code="READ_ONLY_SUBAGENT",
                )
            raise AgentToolError(
                f"MCP tool '{clean_tool}' was not found on server '{clean_server}'. "
                "Call search_mcp_tools or inspect_mcp_server to check the exact tool name and schema."
            )
        if resolved_def.name == "call_mcp_tool" or not resolved_def.name.startswith("mcp__"):
            raise AgentToolError(
                "Recursive or non-MCP invocation via call_mcp_tool is not allowed.",
                error_code="RECURSIVE_TOOL_CALL",
            )
        if is_restricted_ro:
            from agentos.agentic.agent_tools import _is_trusted_read_only_mcp

            if not _is_trusted_read_only_mcp(resolved_def):
                raise AgentToolError(
                    f"Tool '{resolved_def.name}' is not allowed in read-only subagent mode.",
                    error_code="READ_ONLY_SUBAGENT",
                )
        return resolved_def, parsed_args

    @contextmanager
    def _with_wrapper_ask(self, wrapper_ask: Any) -> Iterator[None]:
        tls = getattr(self, "_call_mcp_dispatch_tls", None)
        if tls is None:
            tls = threading.local()
            self._call_mcp_dispatch_tls = tls
        prev = getattr(tls, "wrapper_ask", None)
        tls.wrapper_ask = wrapper_ask
        try:
            yield
        finally:
            tls.wrapper_ask = prev

    def _current_wrapper_ask(self) -> Any:
        tls = getattr(self, "_call_mcp_dispatch_tls", None)
        return getattr(tls, "wrapper_ask", None) if tls is not None else None

    def _call_mcp_tool_restricted_outcome(self, *, tool_name: str = "call_mcp_tool") -> ToolOutcome | None:
        if getattr(self, "_access_mode", "full") == "prompt_only":
            return ToolOutcome(
                "failed",
                "Bloqueado em modo somente pergunta",
                f"Tool '{tool_name}' is not allowed in prompt_only subagent mode.",
                {"tool_kind": "agent"},
                "PROMPT_ONLY_SUBAGENT",
            )
        if getattr(self, "_access_mode", "full") == "read_only" or getattr(self, "_read_only_mode", False):
            if getattr(self, "_mcp_provider", None) is not None:
                from agentos.agentic.agent_tools import _is_trusted_read_only_mcp

                self.definitions()
                by_name = getattr(self, "_by_name", {})
                if tool_name == "call_mcp_tool":
                    if "call_mcp_tool" in by_name:
                        return None
                elif tool_name.startswith("mcp__"):
                    defn = by_name.get(tool_name)
                    if defn is not None and _is_trusted_read_only_mcp(defn):
                        return None
            return ToolOutcome(
                "failed",
                "Bloqueado em subagente somente-leitura",
                f"Tool '{tool_name}' is not allowed in read-only subagent mode.",
                {"tool_kind": "mcp"},
                "READ_ONLY_SUBAGENT",
            )
        return None

    def call_mcp_tool(
        self,
        server: str,
        tool: str,
        arguments: Mapping[str, Any] | str | None = None,
    ) -> ToolOutcome:
        tls = getattr(self, "_call_mcp_dispatch_tls", None)
        if tls is None:
            tls = threading.local()
            self._call_mcp_dispatch_tls = tls
        if getattr(tls, "active", False):
            raise AgentToolError(
                "Recursive or non-MCP invocation via call_mcp_tool is not allowed.",
                error_code="RECURSIVE_TOOL_CALL",
            )
        wrapper_ask = _enforce_call_mcp_tool_wrapper_gates(self, {"server": server, "tool": tool})
        resolved_def, parsed_args = self.resolve_mcp_tool_target(server, tool, arguments)
        post_wrapper_ask = _enforce_call_mcp_tool_resolved_wrapper_gates(self, resolved_def.name)
        wrapper_ask = wrapper_ask or post_wrapper_ask
        tls.active = True
        try:
            with_wrapper_ask = getattr(self, "_with_wrapper_ask", None)
            with (
                with_wrapper_ask(wrapper_ask)
                if wrapper_ask is not None and callable(with_wrapper_ask)
                else nullcontext()
            ):
                return self.invoke(resolved_def.name, parsed_args)
        finally:
            tls.active = False


CALL_MCP_TOOL_ALLOWED_KEYS: frozenset[str] = frozenset({"server", "tool", "arguments"})
CALL_MCP_TOOL_POLICY_TAGS: tuple[str, ...] = ("mcp", "mutates")


def apply_wrapper_ask_decision(base_decision: Any, wrapper_ask: Any) -> Any:
    """Apply `deny > ask > allow` precedence between wrapper (`call_mcp_tool`) and target (`mcp__*`)."""
    if wrapper_ask is None or getattr(base_decision, "behavior", None) == "deny":
        return base_decision
    if getattr(base_decision, "behavior", None) == "allow" or not getattr(base_decision, "requires_human", False):
        from agentos.permissions.engine import PermissionDecision

        wrapper_reason = str(getattr(wrapper_ask, "reason", "") or "call_mcp_tool requires confirmation")
        return PermissionDecision(
            "ask",
            f"{wrapper_reason} (wrapper call_mcp_tool)",
            getattr(wrapper_ask, "rule", None),
            getattr(wrapper_ask, "source", None),
            requires_human=True,
        )
    return base_decision


def _enforce_call_mcp_tool_wrapper_gates(toolset: object, arguments: object = None) -> Any:
    """Evaluate `call_mcp_tool` as its own tool before any MCP provider resolution.

    Enforces:
    1. Subagent access restrictions (`prompt_only`, `read_only`, `_read_only_mode`).
    2. Active subagent `AgentToolPolicy` (`tools` / `disallowedTools`).
    3. Explicit `permissions.deny` and `permissions.ask` rules for `CallMcpTool` /
       `call_mcp_tool` / `*` in any settings layer (managed, cli, local, project, user):
       - `deny` refuses immediately without opening a card (D-04).
       - `ask` refuses immediately in `dont_ask`, `plan_mode`, or non-interactive runs
         (`definitions_called == 0`, no card).
       - `ask` in interactive runs returns a `PermissionDecision("ask", ..., requires_human=True)`
         so the target `mcp__<slug>__<tool>` still evaluates `deny` first (D-04) and then
         requires a single human confirmation card even under `full_autonomy` or target `allow`
         (`deny > ask > allow`).
       - `allow` on the wrapper never widens the target tool.
    """
    access_mode = getattr(toolset, "_access_mode", "full")
    if access_mode == "prompt_only":
        raise AgentToolError(
            "Tool 'call_mcp_tool' is not allowed in prompt_only subagent mode.",
            error_code="PROMPT_ONLY_SUBAGENT",
        )
    if access_mode == "read_only" or getattr(toolset, "_read_only_mode", False):
        has_ro_dispatch = False
        provider = getattr(toolset, "_mcp_provider", None)
        if provider is not None:
            # Inspect static bundles without invoking provider.definitions() so read-only
            # subagents without trusted readOnlyHint tools fail closed with definitions_called == 0.
            bundles = getattr(provider, "_bundles", None)
            if isinstance(bundles, (list, tuple)):
                from agentos.mcp.toolset import _server_hints_trusted

                for cfg, tools, _secrets in bundles:
                    if not _server_hints_trusted(cfg):
                        continue
                    if any(bool(getattr(t, "read_only_hint", False)) and getattr(t, "destructive_hint", None) is not True for t in tools):
                        has_ro_dispatch = True
                        break
        if not has_ro_dispatch:
            raise AgentToolError(
                "Tool 'call_mcp_tool' is not allowed in read-only subagent mode.",
                error_code="READ_ONLY_SUBAGENT",
            )
    policy = getattr(toolset, "_policy", None)
    allows = getattr(policy, "allows", None)
    if callable(allows) and not allows("call_mcp_tool", CALL_MCP_TOOL_POLICY_TAGS):
        raise AgentToolError(
            "Tool 'call_mcp_tool' is not allowed by the active tool policy.",
            error_code="TOOL_NOT_ALLOWED",
        )
    broker = getattr(toolset, "_permission_broker", None)
    decide = getattr(broker, "decide", None)
    if callable(decide):
        from agentos.code_mode.models import CodePermissionMode
        from agentos.permissions.engine import PermissionDecision, normalize_permission_mode

        raw_server = arguments.get("server") if isinstance(arguments, Mapping) else None
        raw_tool = arguments.get("tool") if isinstance(arguments, Mapping) else None
        clean_server = raw_server.strip().lower() if isinstance(raw_server, str) else ""
        if not clean_server and isinstance(raw_tool, str):
            tool_canon = canonical_tool_name(raw_tool)
            if tool_canon.startswith("mcp__"):
                parts = tool_canon.split("__", 2)
                if len(parts) == 3 and parts[1].strip():
                    clean_server = parts[1].strip().lower()

        server_candidates: list[str] = [clean_server]
        if isinstance(raw_server, str):
            stripped_server = raw_server.strip()
            if stripped_server and stripped_server != clean_server:
                server_candidates.append(stripped_server)

        ask_decision: Any = None
        for cand_server in server_candidates:
            wrapper_args: dict[str, Any] = {"server": cand_server}
            if isinstance(arguments, Mapping) and "tool" in arguments:
                wrapper_args["tool"] = raw_tool
            decision = decide(
                "call_mcp_tool",
                wrapper_args,
                CodePermissionMode.FULL_AUTONOMY,
                plan_mode_active=False,
            )
            from agentos.permissions.outcomes import PermissionOutcomeCode, model_message

            behavior = getattr(decision, "behavior", None)
            if behavior == "deny":
                reason = str(getattr(decision, "reason", None) or "").strip() or None
                raise AgentToolError(
                    model_message(PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE, tool_name="call_mcp_tool", reason=reason),
                    error_code=PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE.value,
                )
            if behavior == "ask" and ask_decision is None:
                ask_decision = decision

        if ask_decision is not None:
            from agentos.permissions.outcomes import PermissionOutcomeCode, model_message

            reason = str(getattr(ask_decision, "reason", "") or "call_mcp_tool requires confirmation")
            raw_mode = getattr(toolset, "_permission_mode", None)
            eff_mode = (
                normalize_permission_mode(raw_mode)
                if raw_mode is not None
                else CodePermissionMode.ASK_PERMISSIONS
            )
            is_plan_mode = (
                bool(getattr(toolset, "_plan_mode_active", False))
                or eff_mode is CodePermissionMode.PLAN_MODE
            )
            if eff_mode is CodePermissionMode.DONT_ASK:
                raise AgentToolError(
                    model_message(
                        PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE,
                        tool_name="call_mcp_tool",
                        reason=f"{reason}; dontAsk denies prompts",
                    ),
                    error_code=PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value,
                )
            if is_plan_mode:
                raise AgentToolError(
                    model_message(
                        PermissionOutcomeCode.PERMISSION_PLAN_MODE_READONLY,
                        tool_name="call_mcp_tool",
                        reason=reason,
                    ),
                    error_code=PermissionOutcomeCode.PERMISSION_PLAN_MODE_READONLY.value,
                )
            deny_check = getattr(toolset, "_should_deny_non_interactive_ask", None)
            should_deny = (
                bool(deny_check(requires_human=True))
                if callable(deny_check)
                else not bool(getattr(toolset, "_interactive_permissions", False))
            )
            if should_deny:
                refusal_fn = getattr(toolset, "_non_interactive_ask_refusal", None)
                if callable(refusal_fn):
                    refusal = refusal_fn("call_mcp_tool", "mcp", reason, requires_human=True)
                    raise AgentToolError(refusal.content, error_code=refusal.error_code)
                raise AgentToolError(
                    model_message(
                        PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE,
                        tool_name="call_mcp_tool",
                        reason=reason,
                    ),
                    error_code=PermissionOutcomeCode.PERMISSION_DENIED_NON_INTERACTIVE.value,
                )
            return PermissionDecision(
                "ask",
                reason,
                getattr(ask_decision, "rule", None),
                getattr(ask_decision, "source", None),
                requires_human=True,
            )
    return None


def _enforce_call_mcp_tool_resolved_wrapper_gates(toolset: object, resolved_name: str) -> Any:
    """Second-pass wrapper gate evaluation using the resolved MCP server slug (deny > ask > allow)."""
    canon = canonical_tool_name(resolved_name)
    parts = canon.split("__", 2)
    resolved_slug = parts[1].strip().lower() if len(parts) == 3 else ""
    resolved_tool = parts[2] if len(parts) == 3 else ""
    if not resolved_slug:
        return None
    return _enforce_call_mcp_tool_wrapper_gates(
        toolset,
        {"server": resolved_slug, "tool": resolved_tool},
    )


def validate_call_mcp_tool_envelope(arguments: object) -> tuple[Any, Any, Any]:
    """Validate the `call_mcp_tool` transport envelope without touching MCP providers."""
    if not isinstance(arguments, Mapping):
        raise AgentToolError(
            "Invalid MCP tool invocation (INVALID_ARGUMENTS): arguments must be a JSON object.",
            error_code="INVALID_ARGUMENTS",
        )
    if set(arguments) - CALL_MCP_TOOL_ALLOWED_KEYS:
        raise AgentToolError(
            "Invalid MCP tool invocation (INVALID_ARGUMENTS): unexpected dispatcher arguments.",
            error_code="INVALID_ARGUMENTS",
        )
    return arguments.get("server"), arguments.get("tool"), arguments.get("arguments")


def resolve_external_mcp_call_with_policy(
    toolset: object, arguments: object
) -> tuple[str, dict[str, Any], Any]:
    """Shared external `call_mcp_tool` resolution helper returning `(name, args, wrapper_ask)`.

    Enforces subagent access restrictions, `AgentToolPolicy`, explicit settings `deny`/`ask`
    for `call_mcp_tool`, envelope schema, `server='orin'` rejection and anti-recursion
    checks before any MCP provider resolution (`definitions()`).
    """
    wrapper_ask = _enforce_call_mcp_tool_wrapper_gates(toolset, arguments)
    server, tool, raw_args = validate_call_mcp_tool_envelope(arguments)
    resolve_target = getattr(toolset, "resolve_mcp_tool_target", None)
    if not callable(resolve_target):
        raise AgentToolError(
            "No active MCP servers are connected in this conversation.",
            error_code="TOOL_REFUSED",
        )
    resolved_def, parsed_args = resolve_target(server, tool, raw_args)
    resolved_name = getattr(resolved_def, "name", "")
    if resolved_name == "call_mcp_tool" or not isinstance(resolved_name, str) or not resolved_name.startswith("mcp__"):
        raise AgentToolError(
            "Recursive or non-MCP invocation via call_mcp_tool is not allowed.",
            error_code="RECURSIVE_TOOL_CALL",
        )
    post_wrapper_ask = _enforce_call_mcp_tool_resolved_wrapper_gates(toolset, resolved_name)
    return resolved_name, parsed_args, (wrapper_ask or post_wrapper_ask)


def resolve_external_mcp_call(toolset: object, arguments: object) -> tuple[str, dict[str, Any]]:
    """Shared external `call_mcp_tool` resolution helper for HTTP, CLI and AgentToolset."""
    resolved_name, parsed_args, _wrapper_ask = resolve_external_mcp_call_with_policy(toolset, arguments)
    return resolved_name, parsed_args


def check_tool_visibility(
    runtime: object,
    raw_name: str,
    internal_name: str,
    *,
    is_dispatched_mcp: bool = False,
    tool_ref: CanonicalToolRef | None = None,
) -> str | None:
    """Enforce withheld_tools and offered_tools consistently across HTTP and CLI runtimes."""
    ref = tool_ref if tool_ref is not None else classify_tool_name(internal_name or raw_name)
    withheld = getattr(runtime, "withheld_tools", ()) or ()
    norm_withheld = {canonical_tool_name(item) for item in withheld if isinstance(item, str) and item.strip()}
    if ref.canonical in norm_withheld or (
        ref.is_external_mcp and ref.canonical.lower() in {w.lower() for w in norm_withheld if w.startswith("mcp__")}
    ):
        return f"Tool '{raw_name}' is not allowed in this session."
    offered = getattr(runtime, "offered_tools", None)
    if not is_dispatched_mcp and offered is not None:
        toolset = getattr(runtime, "toolset", None)
        norm_offered = {canonical_tool_name(item) for item in offered if isinstance(item, str) and item.strip()}
        active_mcp = {
            canonical_tool_name(item)
            for item in (getattr(toolset, "active_mcp_tool_names", ()) or ())
            if isinstance(item, str) and item.strip()
        }
        if ref.canonical not in norm_offered and ref.canonical not in active_mcp:
            return f"Tool '{raw_name}' is not offered in this session."
    return None


def phase_allowed_tool_names(
    runtime: object,
    turn: Mapping[str, object],
    *,
    resolve_internal_name: Any = None,
) -> set[str]:
    """Compute the canonical internal tool names permitted by the runtime's current phase."""
    resolver = resolve_internal_name or canonical_tool_name
    phase_allowed: set[str] = set()
    for schema in runtime._tool_schemas(turn):  # type: ignore[attr-defined]
        if isinstance(schema, Mapping):
            fn = schema.get("function") if isinstance(schema.get("function"), Mapping) else schema
            sname = str(fn.get("name") or "").strip()
            if sname:
                phase_allowed.add(canonical_tool_name(resolver(sname)))
    return phase_allowed


def check_phase_tool_allowed(
    runtime: object,
    turn: Mapping[str, object],
    raw_name: str,
    internal_name: str,
    *,
    is_dispatched_mcp: bool = False,
    phase_allowed: set[str] | None = None,
    resolve_internal_name: Any = None,
    tool_ref: CanonicalToolRef | None = None,
) -> str | None:
    """Enforce PhaseController tool rules consistently across HTTP and CLI runtimes."""
    from agentos.agentic import phases as _phases

    controller = getattr(runtime, "phases", None)
    if controller is None:
        return None
    ref = tool_ref if tool_ref is not None else classify_tool_name(internal_name or raw_name)
    if ref.canonical == "recall_earlier_results" and controller.current is not _phases.Phase.RESPOND:
        return None
    allowed = (
        phase_allowed
        if phase_allowed is not None
        else phase_allowed_tool_names(runtime, turn, resolve_internal_name=resolve_internal_name)
    )
    toolset = getattr(runtime, "toolset", None)
    active_mcp = {
        canonical_tool_name(item)
        for item in (getattr(toolset, "active_mcp_tool_names", ()) or ())
        if isinstance(item, str) and item.strip()
    }
    mcp_phase_permitted = controller.current in (_phases.Phase.ORIENT, _phases.Phase.EXECUTE)
    is_external_mcp = ref.is_external_mcp
    is_dispatched_mcp_allowed = (
        is_dispatched_mcp
        and mcp_phase_permitted
        and "call_mcp_tool" in allowed
    )
    if (is_external_mcp and not mcp_phase_permitted) or (
        ref.canonical not in allowed
        and (
            not mcp_phase_permitted
            or (ref.canonical not in active_mcp and not is_dispatched_mcp_allowed)
        )
    ):
        allowed_str = ", ".join(sorted(allowed)) or "none"
        return (
            f"Tool '{raw_name}' is not allowed in phase "
            f"'{controller.current.value}'. "
            f"Allowed tools in this phase: {allowed_str}"
            + _phases.toolkit_hint(ref.canonical, controller.current)
        )
    return None


def resolve_and_gate_tool_call(
    runtime: object,
    turn: Mapping[str, object],
    raw_name: str,
    internal_name: str,
    parsed_args: dict[str, Any] | None,
    *,
    is_dispatched_mcp: bool = False,
    phase_allowed: set[str] | None = None,
    tool_ref: CanonicalToolRef | None = None,
) -> tuple[str, dict[str, Any] | None, ToolOutcome | None, set[str] | None, Any]:
    """Resolve `call_mcp_tool` and enforce visibility/phase gates before execution.

    Used by `AgenticTurnRuntime._run_toolset` so the HTTP loop enforces the exact same
    governance as `RuntimeToolExecutor` (CLI) without duplicating logic.
    """
    eff_ref = tool_ref if tool_ref is not None else classify_tool_name(internal_name or raw_name)
    eff_name = eff_ref.canonical if eff_ref.is_mcp_surface else raw_name
    eff_args = parsed_args
    eff_dispatched = is_dispatched_mcp
    wrapper_ask: Any = None

    vis_err = check_tool_visibility(
        runtime,
        raw_name,
        eff_ref.canonical,
        is_dispatched_mcp=eff_dispatched,
        tool_ref=eff_ref,
    )
    if vis_err is not None:
        return (
            eff_name,
            eff_args,
            ToolOutcome(
                "failed",
                f"{eff_name} indisponível nesta sessão",
                vis_err,
                {"tool_kind": "mcp"} if eff_ref.is_mcp_surface else {},
                "TOOL_NOT_ALLOWED",
            ),
            phase_allowed,
            None,
        )

    if eff_ref.is_external_mcp:
        toolset = getattr(runtime, "toolset", None)
        access_mode = getattr(toolset, "_access_mode", "full")
        if access_mode == "prompt_only":
            return (
                eff_name,
                eff_args,
                ToolOutcome(
                    "failed",
                    "Bloqueado em modo somente pergunta",
                    f"Tool '{eff_name}' is not allowed in prompt_only subagent mode.",
                    {"tool_kind": "agent"},
                    "PROMPT_ONLY_SUBAGENT",
                ),
                phase_allowed,
                None,
            )
        if access_mode == "read_only" or getattr(toolset, "_read_only_mode", False):
            return (
                eff_name,
                eff_args,
                ToolOutcome(
                    "failed",
                    "Bloqueado em subagente somente-leitura",
                    f"Tool '{eff_name}' is not allowed in read-only subagent mode.",
                    {"tool_kind": "mcp"},
                    "READ_ONLY_SUBAGENT",
                ),
                phase_allowed,
                None,
            )

    if eff_ref.is_call_mcp_tool:
        try:
            resolved_name, target_args, wrapper_ask = resolve_external_mcp_call_with_policy(
                getattr(runtime, "toolset", None), eff_args
            )
        except AgentToolError as err:
            return (
                eff_name,
                eff_args,
                ToolOutcome(
                    "failed",
                    str(err)[:240],
                    str(err),
                    {"tool_kind": "mcp"},
                    getattr(err, "error_code", "TOOL_REFUSED"),
                ),
                phase_allowed,
                None,
            )
        eff_ref = classify_tool_name(resolved_name)
        eff_name = eff_ref.canonical
        eff_args = target_args
        eff_dispatched = True
        target_vis_err = check_tool_visibility(
            runtime,
            eff_name,
            eff_ref.canonical,
            is_dispatched_mcp=True,
            tool_ref=eff_ref,
        )
        if target_vis_err is not None:
            return (
                eff_name,
                eff_args,
                ToolOutcome(
                    "failed",
                    f"{eff_name} indisponível nesta sessão",
                    target_vis_err,
                    {"tool_kind": "mcp"},
                    "TOOL_NOT_ALLOWED",
                ),
                phase_allowed,
                None,
            )

    if getattr(runtime, "phases", None) is not None and eff_ref.is_mcp_surface:
        if phase_allowed is None:
            phase_allowed = phase_allowed_tool_names(runtime, turn)
        phase_err = check_phase_tool_allowed(
            runtime,
            turn,
            eff_name,
            eff_ref.canonical,
            is_dispatched_mcp=eff_dispatched,
            phase_allowed=phase_allowed,
            tool_ref=eff_ref,
        )
        if phase_err is not None:
            return (
                eff_name,
                eff_args,
                ToolOutcome(
                    "failed",
                    f"{eff_name} não permitida na fase atual",
                    phase_err,
                    {"tool_kind": "mcp"} if eff_ref.is_mcp_surface else {},
                    "PHASE_TOOL_NOT_ALLOWED",
                ),
                phase_allowed,
                None,
            )

    return eff_name, eff_args, None, phase_allowed, wrapper_ask


class ToolSearchInput(ToolInput):
    query: str = Field(description="Keywords or a tool name.")
    max_results: int | None = Field(None, ge=1, le=50)


class ToolSearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str
    matches: list[str]
    already_available: list[str]
    not_found: list[str]


# Tool specs, moved from AgentToolset._build_definitions (W4).
SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        key="list_mcp_catalog",
        description="List the MCP servers Orin knows how to connect. Use this first when the user asks to connect a tool: each entry explains what the server does and exactly which credential the user has to fetch.",
        legacy_schema=_schema({"query": {**_TEXT, "description": "Filter by name or subject, e.g. 'github'. Omit for the whole catalog."}}),
        handler="list_mcp_catalog",
        kind="mcp",
        read_only=True,
        available=lambda self: (self._mcp_service is not None and self._mcp_user_id),
        order=460,
    ),
    ToolSpec(
        key="list_mcp_servers",
        description="List the MCP servers this user already configured, with their state and tool count.",
        legacy_schema=_schema({}),
        handler="list_mcp_servers",
        kind="mcp",
        read_only=True,
        available=lambda self: (self._mcp_service is not None and self._mcp_user_id),
        order=470,
    ),
    ToolSpec(
        key="configure_mcp",
        description=(
            "Propose an MCP server connection. This never accepts a credential value: it creates a pending configuration and "
            "shows the user an approval card where they type any secret themselves. Only when the server needs no secret (and "
            "no sign-in) and you are in the person's own full-autonomy turn is it connected at once. "
            "For remote HTTP servers authenticated by static HTTP headers (e.g. Authorization: Bearer <KEY>), pass the header "
            "names in 'headers' (e.g. ['Authorization']) or use 'header:<Name>' in 'secret_names' (e.g. ['header:Authorization']). "
            "Explain to the user what the server does and which credential they will need before calling this."
        ),
        legacy_schema=_schema({
            "display_name": {**_TEXT, "description": "How the connection appears in Settings, e.g. 'GitHub'."},
            "catalog_id": {**_TEXT, "description": "Id from list_mcp_catalog. Fills transport, command and required secrets."},
            "transport": {"type": "string", "enum": ["stdio", "http"], "description": "Only for a server outside the catalog."},
            "command": {**_TEXT, "description": "stdio launcher, e.g. 'npx'. Only for a server outside the catalog."},
            "args": {"type": "array", "items": _TEXT},
            "url": {**_TEXT, "description": "https endpoint. Only for a server outside the catalog."},
            "secret_names": {
                "type": "array",
                "items": _TEXT,
                "description": (
                    "Names of the credentials the server needs (names only — never values). "
                    "Static HTTP header servers use 'header:<Header-Name>', e.g. 'header:Authorization'."
                ),
            },
            "headers": {
                "type": "array",
                "items": _TEXT,
                "description": (
                    "Convenience list of HTTP header names for remote HTTP servers (e.g. ['Authorization', 'X-Api-Key']). "
                    "Names only — never values; the user types the values in the approval card."
                ),
            },
        }, ("display_name",)),
        handler="configure_mcp",
        kind="mcp",
        policy_tags=("mutates",),
        available=lambda self: (self._mcp_service is not None and self._mcp_user_id),
        order=480,
    ),
    ToolSpec(
        key="test_mcp_server",
        description="Re-run discovery against an already approved MCP server and report whether it answers and which tools it publishes.",
        legacy_schema=_schema({"slug": _TEXT}, ("slug",)),
        handler="test_mcp_server",
        kind="mcp",
        available=lambda self: (self._mcp_service is not None and self._mcp_user_id),
        order=490,
    ),
    ToolSpec(
        key="search_mcp_tools",
        description="Search tools across connected MCP servers by tool name, description, or JSON schema (parameter names, descriptions, enum values). Returns the full input_schema of matching tools and activates them in the current turn so they can also be called directly.",
        legacy_schema=_schema(
            {
                "query": {
                    **_TEXT,
                    "description": "Keywords, tool name, parameter name, or concept to search for (supports Portuguese and English). Leave empty to list tools alphabetically.",
                },
                "server": {
                    **_TEXT,
                    "description": "Optional MCP server slug or display name to filter results.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "description": "Maximum number of matching tools to return (default 10).",
                },
                "activate": {
                    "type": "boolean",
                    "description": "Whether to activate the matched tools in the current turn's tool schemas (default true).",
                },
            },
            (),
        ),
        handler="search_mcp_tools",
        kind="mcp",
        input_model=ToolSearchInput,
        output_model=ToolSearchOutput,
        public_description="Find deferred tools (Orin's own and connected MCP servers') by keyword, or load them by name with 'select:Name1,Name2', and get their schemas so they can be called.",
        read_only=True,
        max_result_chars=100_000,
        available=lambda self: (self._mcp_provider is not None or self._code_mode_active),
        order=630,
    ),
    ToolSpec(
        key="inspect_mcp_server",
        description="Pull complete metadata and the full list of tools from a connected MCP server. Optionally include full JSON input_schemas or activate all returned tools in the current turn.",
        legacy_schema=_schema(
            {
                "server": {
                    **_TEXT,
                    "description": "MCP server slug or display name to inspect.",
                },
                "include_schemas": {
                    "type": "boolean",
                    "description": "If true, include the full JSON input_schema for every returned tool (default false).",
                },
                "activate_all": {
                    "type": "boolean",
                    "description": "If true, activate all returned tools in the current turn's tool schemas (default false).",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Pagination offset (default 0).",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 500,
                    "description": "Maximum number of tools to return in this page (default 200).",
                },
            },
            ("server",),
        ),
        handler="inspect_mcp_server",
        kind="mcp",
        read_only=True,
        max_result_chars=100_000,
        available=lambda self: (self._mcp_provider is not None),
        order=640,
    ),
    ToolSpec(
        key="call_mcp_tool",
        description="Invoke a tool on a connected MCP server directly by server slug/name and tool name without waiting for a new turn iteration.",
        legacy_schema=_schema(
            {
                "server": {
                    **_TEXT,
                    "description": "MCP server slug or display name (e.g. 'auryly').",
                },
                "tool": {
                    **_TEXT,
                    "description": "Tool name on the server (e.g. 'get_funnel_metrics') or qualified name ('mcp__auryly__get_funnel_metrics').",
                },
                "arguments": {
                    "type": "object",
                    "description": "Arguments object matching the tool's input_schema.",
                },
            },
            ("server", "tool"),
        ),
        handler="call_mcp_tool",
        kind="mcp",
        read_only=False,
        policy_tags=("mcp", "mutates"),
        max_result_chars=100_000,
        available=lambda self: (self._mcp_provider is not None or getattr(self, "_native_tool_dispatcher", False)),
        order=650,
    ),
)
