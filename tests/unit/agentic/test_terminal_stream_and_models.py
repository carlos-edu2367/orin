"""Tests for Etapa 3.11 (R-68): incremental ANSI terminal streaming and MAX_OUTPUT_CHUNK_TEXT in models.py."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.events import AgentActivityEvent, AgentActivityEventType
from agentos.agentic.models import MAX_OUTPUT_CHUNK_TEXT
from agentos.agentic.tools.shell.bash import sanitize_ansi_chunk
from agentos.agentic.workspace import ConversationWorkspace


def test_models_preserves_output_chunk_up_to_16384_while_blocking_over_limit() -> None:
    assert MAX_OUTPUT_CHUNK_TEXT == 16_384
    sgr_chunk = "\x1b[32mOK\x1b[0m " + ("a" * 10_000)
    event = AgentActivityEvent(
        event_id="evt_chunk_1",
        conversation_id="conv_1",
        turn_id="turn_1",
        execution_id="exec_1",
        user_id="user_1",
        workspace_id=None,
        agent_id="agent:conv_1:main",
        parent_agent_id=None,
        event_type=AgentActivityEventType.TOOL_PROGRESSED,
        sequence=1,
        summary="Executando testes",
        payload={"tool_name": "run_command", "output_chunk": sgr_chunk, "output_tail": "tail"},
        created_at=datetime.now(UTC),
    )
    assert len(str(event.payload["output_chunk"])) == len(sgr_chunk)
    assert "\x1b[32mOK\x1b[0m" in str(event.payload["output_chunk"])

    with pytest.raises(ValueError, match="payload text exceeds limit"):
        AgentActivityEvent(
            event_id="evt_chunk_over",
            conversation_id="conv_1",
            turn_id="turn_1",
            execution_id="exec_1",
            user_id="user_1",
            workspace_id=None,
            agent_id="agent:conv_1:main",
            parent_agent_id=None,
            event_type=AgentActivityEventType.TOOL_PROGRESSED,
            sequence=2,
            summary="Executando",
            payload={"tool_name": "run_command", "output_chunk": "x" * (MAX_OUTPUT_CHUNK_TEXT + 1)},
            created_at=datetime.now(UTC),
        )


def test_sanitize_ansi_chunk_preserves_sgr_and_strips_dangerous_osc_and_dcs() -> None:
    raw = (
        "\x1b[1;32mGREEN\x1b[0m "
        "\x1b]0;malicious-title\x07"
        "\x1b]52;c;YmFk\x1b\\"
        "\x1bP1+q544e\x1b\\"
        "plain-text"
    )
    cleaned = sanitize_ansi_chunk(raw)
    assert "\x1b[1;32mGREEN\x1b[0m" in cleaned
    assert "plain-text" in cleaned
    assert "malicious-title" not in cleaned
    assert "YmFk" not in cleaned
    assert "\x1b]" not in cleaned
    assert "\x1bP" not in cleaned


def test_bash_progress_emits_ansi_output_chunk_and_clean_output_tail(tmp_path: Path) -> None:
    emitted: list[dict[str, object]] = []

    def _on_progress(tool_name: str, summary: str, payload: dict[str, object]) -> None:
        emitted.append(dict(payload))

    ws = ConversationWorkspace(tmp_path, "conv-ansi")
    toolset = AgentToolset(
        ws,
        code_mode_active=True,
        conversation_id="conv-ansi",
        on_tool_progress=_on_progress,
    )
    outcome = toolset.invoke(
        "run_command",
        {
            "command": r'python -c "import sys; sys.stdout.write(\"\x1b[32mPASS\x1b[0m \x1b]0;evil\x07hello\\n\")"',
        },
    )
    assert outcome.status == "succeeded", outcome.content
    assert len(emitted) >= 1
    chunks = "".join(str(item.get("output_chunk") or "") for item in emitted)
    tails = "".join(str(item.get("output_tail") or "") for item in emitted)
    assert "\x1b[32mPASS\x1b[0m" in chunks
    assert "evil" not in chunks
    assert "\x1b[" not in tails
    assert "PASS" in tails
