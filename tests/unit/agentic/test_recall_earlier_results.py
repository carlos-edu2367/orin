"""Onda 2 (R-19): Reversible microcompaction, recall_earlier_results, conversation isolation, and 7-day TTL."""
from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.compaction import (
    MICROCOMPACT_MARKER,
    format_microcompact_marker,
    is_microcompact_marker,
)
from agentos.agentic.phases import PHASE_TOOLS, Phase
from agentos.agentic.runtime import (
    MICROCOMPACT_CLEAR_AT_LEAST_TOKENS,
    MICROCOMPACT_KEEP_RECENT,
    MICROCOMPACT_NEVER_CLEARED,
    AgenticLimits,
    AgenticTurnRuntime,
)
from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS, DEFERRED_TOOLS
from agentos.agentic.tools.orin.recall_results import RECALL_MAX_CHARS, RECALL_MAX_MATCHES
from agentos.agentic.tools.orin.working_state import (
    conversation_outputs_dir,
    persist_pruned_tool_output,
    purge_expired_tool_outputs,
)
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.models import CodePermissionMode
from agentos.code_mode.permissions import ToolPermissionBroker
from agentos.permissions.engine import READ_ONLY_TOOLS


def _tool_pair(call_id: str, tool_name: str, content: str, args: str = "{}") -> list[dict[str, object]]:
    return [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": call_id, "type": "function", "function": {"name": tool_name, "arguments": args}}],
        },
        {"role": "tool", "tool_call_id": call_id, "content": content},
    ]


def test_recall_earlier_results_is_deferred_readonly_and_in_verify_phase() -> None:
    assert "recall_earlier_results" in CODE_MODE_CORE_TOOLS
    assert "recall_earlier_results" in DEFERRED_TOOLS
    assert "recall_earlier_results" in READ_ONLY_TOOLS
    assert "recall_earlier_results" in PHASE_TOOLS[Phase.PLAN]
    assert "recall_earlier_results" in PHASE_TOOLS[Phase.VERIFY]
    assert "search_mcp_tools" in MICROCOMPACT_NEVER_CLEARED
    assert "recall_earlier_results" in MICROCOMPACT_NEVER_CLEARED
    assert MICROCOMPACT_KEEP_RECENT == 10
    assert MICROCOMPACT_CLEAR_AT_LEAST_TOKENS == 20_000


def test_reversible_microcompact_respects_20k_floor_never_cleared_and_recalls_redacted_output(tmp_path: Path) -> None:
    ws = ConversationWorkspace(root=tmp_path, conversation_id="conv-r19-a")
    broker = ToolPermissionBroker(ws)
    toolset = AgentToolset(
        ws,
        code_mode_active=True,
        permission_mode=CodePermissionMode.PLAN_MODE,
        permission_broker=broker,
        interactive_permissions=False,
        non_interactive_ask="deny",
        conversation_id="conv-r19-a",
        turn_id="turn-r19-1",
    )
    runtime = AgenticTurnRuntime(
        store=object(),
        provider=object(),
        toolset=toolset,
        limits=AgenticLimits(max_context_tokens=40_000),
    )

    # 1. Below 20,000 freed tokens -> proactive _microcompact returns 0 and mutates NOTHING (preserves prompt cache)
    small_msgs: list[dict[str, object]] = [{"role": "user", "content": "check"}]
    for i in range(12):
        small_msgs.extend(_tool_pair(f"small_{i}", "read_file", f"file_{i} " + "a" * 1_000))
    assert runtime._microcompact(small_msgs) == 0
    assert all(not is_microcompact_marker(str(m.get("content", ""))) for m in small_msgs if m.get("role") == "tool")

    # 2. Above 20,000 freed tokens -> prunes oldest (keeping 10 newest), never clears search_mcp_tools / recall_earlier_results,
    #    persists redacted output to disk, and recall_earlier_results retrieves it in Plan Mode & non-interactive mode.
    secret = "ghp_1234567890abcdef1234567890abcdef1234"
    msgs: list[dict[str, object]] = [{"role": "user", "content": "big session"}]
    msgs.extend(_tool_pair("c_mcp_search", "search_mcp_tools", "mcp-index " + "s" * 30_000))
    msgs.extend(_tool_pair("c_recall_prev", "recall_earlier_results", "recalled " + "r" * 30_000))
    msgs.extend(_tool_pair("c_old_1", "read_file", f"needle_alpha token={secret} " + "x" * 30_000, '{"path":"a.py"}'))
    msgs.extend(_tool_pair("c_old_2", "run_command", "needle_beta " + "y" * 30_000, '{"command":"pytest"}'))
    for i in range(10):
        msgs.extend(_tool_pair(f"c_recent_{i}", "read_file", f"recent_{i} " + "z" * 1_000))

    cleared = runtime._microcompact(msgs)
    assert cleared == 2
    # B-08: recall_earlier_results MUST be present in _tool_schemas sent to the model immediately after _microcompact
    code_schema_names = {
        str((s.get("function") or {}).get("name") or "")
        for s in runtime._tool_schemas({"code_mode": "code"})
    }
    assert "recall_earlier_results" in code_schema_names
    assert "recall_earlier_results" in toolset.discovered_tool_names

    # And available in every read-capable phase (ORIENT, PLAN, EXECUTE, VERIFY), but NOT RESPOND
    from agentos.agentic.phases import PhaseController

    for readable_phase in (Phase.ORIENT, Phase.PLAN, Phase.EXECUTE, Phase.VERIFY):
        pc = PhaseController()
        pc.current = readable_phase
        runtime.phases = pc
        phase_names = {
            str((s.get("function") or {}).get("name") or "")
            for s in runtime._tool_schemas({"code_mode": "code"})
        }
        assert "recall_earlier_results" in phase_names, f"missing in {readable_phase}"
    pc_resp = PhaseController()
    pc_resp.current = Phase.RESPOND
    runtime.phases = pc_resp
    assert runtime._tool_schemas({"code_mode": "code"}) == []
    runtime.phases = None

    # A subsequent turn rehydrating pre-existing microcompact markers also exposes recall_earlier_results in _tool_schemas
    toolset_rehydrated = AgentToolset(ws, code_mode_active=True, conversation_id="conv-r19-a")
    runtime_rehydrated = AgenticTurnRuntime(
        store=object(),
        provider=object(),
        toolset=toolset_rehydrated,
        limits=AgenticLimits(max_context_tokens=40_000),
    )
    assert runtime_rehydrated._sync_recall_tool_for_markers(msgs) is True
    rehydrated_names = {
        str((s.get("function") or {}).get("name") or "")
        for s in runtime_rehydrated._tool_schemas({"code_mode": "code"})
    }
    assert "recall_earlier_results" in rehydrated_names

    by_id = {m["tool_call_id"]: str(m["content"]) for m in msgs if m.get("role") == "tool"}
    assert not is_microcompact_marker(by_id["c_mcp_search"])
    assert not is_microcompact_marker(by_id["c_recall_prev"])
    assert is_microcompact_marker(by_id["c_old_1"])
    assert 'call_id "c_old_1"' in by_id["c_old_1"]
    assert is_microcompact_marker(by_id["c_old_2"])
    assert not is_microcompact_marker(by_id["c_recent_0"])
    assert not is_microcompact_marker(by_id["c_recent_9"])

    # Recall by exact call_id works in Plan Mode and non-interactive mode, capped at 20,000 chars and redacted
    recalled = toolset.invoke("recall_earlier_results", {"call_id": "c_old_1"})
    assert recalled.status == "succeeded"
    assert "needle_alpha" in recalled.content
    assert secret not in recalled.content
    assert "[REDACTED]" in recalled.content
    assert len(recalled.content) <= RECALL_MAX_CHARS
    assert "[Cut here:" in recalled.content

    # Recall by keyword query finds matching entry
    queried = toolset.invoke("recall_earlier_results", {"query": "needle_beta pytest"})
    assert queried.status == "succeeded"
    assert 'call_id "c_old_2"' in queried.content

    # Conversation isolation: another conversation in the same workspace CANNOT read conv-r19-a's outputs
    other_toolset = AgentToolset(
        ws,
        code_mode_active=True,
        permission_mode=CodePermissionMode.PLAN_MODE,
        conversation_id="conv-r19-b",
        turn_id="turn-r19-b",
    )
    isolated = other_toolset.invoke("recall_earlier_results", {"call_id": "c_old_1"})
    assert isolated.status == "succeeded"
    assert isolated.payload.get("found") is False
    assert "needle_alpha" not in isolated.content


def test_recall_query_caps_at_three_matches_and_ttl_purge_and_truncated_redaction(tmp_path: Path) -> None:
    ws = ConversationWorkspace(root=tmp_path, conversation_id="conv-r19-q")
    for idx in range(5):
        persist_pruned_tool_output(
            ws.root,
            "conv-r19-q",
            f"call_q_{idx}",
            "read_file",
            f"file_{idx}.py",
            f"common_keyword item_{idx} " + ("m" * 2_000),
        )
    # Also persist a recall_earlier_results record to verify self-exclusion in query search
    persist_pruned_tool_output(
        ws.root,
        "conv-r19-q",
        "call_self_recall",
        "recall_earlier_results",
        "query=common_keyword",
        "common_keyword from self",
    )
    toolset = AgentToolset(ws, conversation_id="conv-r19-q")
    res = toolset.invoke("recall_earlier_results", {"query": "common_keyword"})
    assert res.status == "succeeded"
    assert res.payload["matches"] == RECALL_MAX_MATCHES
    assert "call_self_recall" not in res.payload["call_ids"]
    assert len(res.content) <= RECALL_MAX_CHARS

    # _persist_truncated_output redacts secrets before writing to disk
    secret_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    rel = toolset._persist_truncated_output("run_command", f"auth={secret_jwt}", call_id="trunc_1")
    assert rel is not None
    disk_text = ws.resolve(rel).read_text(encoding="utf-8")
    assert secret_jwt not in disk_text

    # 7-day TTL purge deletes expired files and prunes empty conversation directories
    old_dir = conversation_outputs_dir(ws.root, "conv-old-expired")
    old_dir.mkdir(parents=True, exist_ok=True)
    old_file = old_dir / "old_call.json"
    old_file.write_text('{"call_id":"old_call"}', encoding="utf-8")
    eight_days_ago = time.time() - (8 * 86400)
    os.utime(old_file, (eight_days_ago, eight_days_ago))

    removed = purge_expired_tool_outputs(ws.root, max_age_days=7)
    assert removed == 1
    assert not old_file.exists()
    assert not old_dir.exists()

    # Legacy marker compatibility
    assert is_microcompact_marker(MICROCOMPACT_MARKER) is True
    assert is_microcompact_marker(format_microcompact_marker("c1")) is True
