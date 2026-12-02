"""Onda 2 (R-23 / D-12): Integration test for external CLI MCP loopback context and two-line audit.

Exercises TurnToolServer + RuntimeToolExecutor with a real loopback HTTP JSON-RPC MCP client
simulating an external CLI (claude / codex / agy) and verifies that conversation_id, turn_id,
and initiator_kind reach AgentToolset intact and produce two durable audit rows with the same
attempt_id.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.native_turn import RuntimeToolExecutor
from agentos.agentic.runtime import AgenticTurnRuntime
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.models import CodePermissionMode
from agentos.persistence.postgres.schema import metadata, tool_activity_events
from agentos.persistence.postgres.tool_activity import PostgresToolActivitySink
from agentos.persistence.sqlite import create_local_engine
from agentos.providers.cli_tools_mcp.server import TurnToolServer


def test_external_runtime_mcp_loopback_propagates_context_and_two_line_audit(tmp_path: Path) -> None:
    async def _run() -> None:
        db_path = tmp_path / "ext_mcp_ctx.db"
        engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
        metadata.create_all(engine)
        sink = PostgresToolActivitySink(engine)

        ws = ConversationWorkspace(root=tmp_path, conversation_id="conv-ext-1")
        (ws.root / "hello.txt").write_text("external-cli-content", encoding="utf-8")

        toolset = AgentToolset(
            ws,
            code_mode_active=True,
            permission_mode=CodePermissionMode.ASK_PERMISSIONS,
            conversation_id="conv-ext-1",
            turn_id="turn-ext-1",
            user_id="user-ext",
            execution_id="exec-ext-1",
            agent_id="agent:conv-ext-1:main",
            correlation_id="corr-ext-1",
            initiator_kind="discord",
            interactive_permissions=False,
            non_interactive_ask="deny",
            tool_activity_sink=sink,
        )
        from agentos.conversations.chat import PostgresChatStore

        chat_store = PostgresChatStore(engine)
        runtime = AgenticTurnRuntime(provider=object(), toolset=toolset, store=chat_store)
        turn = {
            "turn_id": "turn-ext-1",
            "conversation_id": "conv-ext-1",
            "user_id": "user-ext",
            "execution_id": "exec-ext-1",
            "user_message_id": "msg-u-1",
            "assistant_message_id": "msg-a-1",
            "provider": "claude-cli",
            "model_id": "claude-sonnet-4-6",
            "initiator_kind": "discord",
        }
        executor = RuntimeToolExecutor(runtime, turn=turn)
        server = TurnToolServer(executor, server_name="orin")
        handle = await server.start()
        try:
            headers = {
                "Authorization": f"Bearer {handle.token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "MCP-Protocol-Version": "2025-03-26",
            }
            async with httpx.AsyncClient() as client:
                init_resp = await client.post(
                    handle.url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "claude-cli-sim", "version": "1.0"},
                        },
                    },
                )
                assert init_resp.status_code == 200
                session_id = init_resp.headers.get("mcp-session-id") or init_resp.headers.get("Mcp-Session-Id")
                if session_id:
                    headers["Mcp-Session-Id"] = session_id

                # 1. Read-only tool succeeds over loopback MCP and writes 2 audit rows with same attempt_id
                call_resp = await client.post(
                    handle.url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "read_file", "arguments": {"path": "hello.txt"}},
                    },
                )
                assert call_resp.status_code == 200
                body = call_resp.json()
                text = "".join(
                    str(part.get("text") or "")
                    for part in body.get("result", {}).get("content", [])
                    if isinstance(part, dict)
                )
                assert "external-cli-content" in text

                # 2. Mutating tool in non-interactive discord turn is refused immediately
                write_resp = await client.post(
                    handle.url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "write_file", "arguments": {"path": "blocked.txt", "content": "x"}},
                    },
                )
                assert write_resp.status_code == 200
                assert not (ws.root / "blocked.txt").exists()
        finally:
            await handle.close()

        with engine.connect() as conn:
            rows = conn.execute(
                sa.select(tool_activity_events).order_by(tool_activity_events.c.id.asc())
            ).mappings().all()

        # 2 calls -> 4 durable rows (2 lines per attempt)
        assert len(rows) == 4
        # First call: read_file succeeded
        assert rows[0]["event_type"] == "tool.attempt_decided"
        assert rows[1]["event_type"] == "tool.attempt_finished"
        assert rows[0]["attempt_id"] == rows[1]["attempt_id"]
        assert rows[0]["conversation_id"] == "conv-ext-1"
        assert rows[0]["turn_id"] == "turn-ext-1"
        assert rows[0]["initiator_kind"] == "discord"
        assert rows[1]["event"]["payload"]["outcome"] == "succeeded"

        # Second call: write_file refused
        assert rows[2]["event_type"] == "tool.attempt_decided"
        assert rows[3]["event_type"] == "tool.attempt_finished"
        assert rows[2]["attempt_id"] == rows[3]["attempt_id"]
        assert rows[2]["initiator_kind"] == "discord"
        assert rows[3]["event"]["payload"]["outcome"] == "refused"
        engine.dispose()

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("provider_id", "model_id", "client_name"),
    [
        ("claude-cli", "claude-sonnet-4-6", "claude-cli-sim"),
        ("openai-codex", "gpt-5.4-codex", "codex-cli-sim"),
        ("google-antigravity", "gemini-4-neon-high", "agy-cli-sim"),
    ],
)
def test_external_runtime_d12_across_all_three_clis_preserves_allow_conversation_and_taint_audit(
    tmp_path: Path,
    provider_id: str,
    model_id: str,
    client_name: str,
) -> None:
    """Onda 3 (R-58 / D-12): All 3 external CLIs share conversation grants, taint tracking, and audit rows."""
    from agentos.persistence.postgres.conversation_grants import PostgresConversationGrantStore

    async def _run() -> None:
        db_path = tmp_path / f"ext_{provider_id.replace('-', '_')}.db"
        engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
        metadata.create_all(engine)
        sink = PostgresToolActivitySink(engine)
        grants = PostgresConversationGrantStore(engine)

        ws = ConversationWorkspace(root=tmp_path / provider_id, conversation_id=f"conv-{provider_id}")
        (ws.root / "note.txt").write_text("from-workspace", encoding="utf-8")

        conv_id = f"conv-{provider_id}"
        grants.grant(
            user_id="user-d12",
            conversation_id=conv_id,
            tool_name="write_file",
            specifier="allowed.txt",
            workspace_root=str(ws.root),
            rule_text="Write(allowed.txt)",
        )

        toolset = AgentToolset(
            ws,
            code_mode_active=True,
            permission_mode=CodePermissionMode.ASK_PERMISSIONS,
            conversation_id=conv_id,
            turn_id=f"turn-{provider_id}",
            user_id="user-d12",
            execution_id=f"exec-{provider_id}",
            agent_id=f"agent:{conv_id}:main",
            correlation_id=f"corr-{provider_id}",
            initiator_kind="person",
            interactive_permissions=False,
            non_interactive_ask="deny",
            tool_activity_sink=sink,
            conversation_grant_store=grants,
            initial_turn_tainted=True,
        )

        from agentos.conversations.chat import PostgresChatStore

        chat_store = PostgresChatStore(engine)
        runtime = AgenticTurnRuntime(provider=object(), toolset=toolset, store=chat_store)
        turn = {
            "turn_id": f"turn-{provider_id}",
            "conversation_id": conv_id,
            "user_id": "user-d12",
            "execution_id": f"exec-{provider_id}",
            "user_message_id": "msg-u",
            "assistant_message_id": "msg-a",
            "provider": provider_id,
            "model_id": model_id,
            "initiator_kind": "person",
        }
        executor = RuntimeToolExecutor(runtime, turn=turn)
        server = TurnToolServer(executor, server_name="orin")
        handle = await server.start()
        try:
            headers = {
                "Authorization": f"Bearer {handle.token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "MCP-Protocol-Version": "2025-03-26",
            }
            async with httpx.AsyncClient() as client:
                init_resp = await client.post(
                    handle.url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": client_name, "version": "1.0"},
                        },
                    },
                )
                assert init_resp.status_code == 200
                session_id = init_resp.headers.get("mcp-session-id") or init_resp.headers.get("Mcp-Session-Id")
                if session_id:
                    headers["Mcp-Session-Id"] = session_id

                # 1. Read-only tool passes with intact context
                read_resp = await client.post(
                    handle.url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "read_file", "arguments": {"path": "note.txt"}},
                    },
                )
                assert read_resp.status_code == 200
                assert toolset._turn_tainted is True

                # 2. Mutating tool without grant on tainted turn is refused and audited
                blocked_resp = await client.post(
                    handle.url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "write_file", "arguments": {"path": "other.txt", "content": "nope"}},
                    },
                )
                assert blocked_resp.status_code == 200
                assert not (ws.root / "other.txt").exists()
        finally:
            await handle.close()

        with engine.connect() as conn:
            rows = conn.execute(
                sa.select(tool_activity_events).order_by(tool_activity_events.c.id.asc())
            ).mappings().all()

        assert len(rows) == 4
        assert all(r["conversation_id"] == conv_id for r in rows)
        assert all(r["turn_id"] == f"turn-{provider_id}" for r in rows)
        assert all(r["initiator_kind"] == "person" for r in rows)
        assert rows[3]["event"]["payload"]["outcome"] == "refused"
        assert len(grants.list_for_conversation(conv_id)) == 1
        engine.dispose()

    asyncio.run(_run())
