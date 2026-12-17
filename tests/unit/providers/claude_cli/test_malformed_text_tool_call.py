"""A text-protocol tool call block that cannot be read goes back to the model instead of vanishing."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from agentos.agentic.provider_stream import MALFORMED_TEXT_TOOL_CALL, NormalizedStreamItem, StreamKind
from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime
from agentos.providers.claude_cli.provider import DEFAULT_CLAUDE_CLI_BRIDGE_URL
from agentos.providers.claude_cli.text_protocol import ToolCallStreamParser
from agentos.providers.models import FinishReason


def test_parser_records_why_a_closed_block_produced_no_call() -> None:
    parser = ToolCallStreamParser(allowed_names={"read_file"})
    events = parser.feed('ok <orin_tool_call>{"name": "read_file", "arguments": {"path": "a"</orin_tool_call>')
    events += parser.finish()
    assert not [e for e in events if e.kind == "tool_call"]
    assert parser.malformed_calls and "valid JSON" in parser.malformed_calls[0]

    parser = ToolCallStreamParser(allowed_names={"read_file"})
    events = parser.feed('<orin_tool_call>{"name": "write_file", "arguments": {}}</orin_tool_call>') + parser.finish()
    assert not [e for e in events if e.kind == "tool_call"]
    assert "write_file" in parser.malformed_calls[0]

    parser = ToolCallStreamParser(allowed_names={"read_file"})
    events = parser.feed('<orin_tool_call>{"name": "read_file", "arguments": {"path": "a"}}</orin_tool_call>')
    events += parser.finish()
    assert [e.name for e in events if e.kind == "tool_call"] == ["read_file"]
    assert parser.malformed_calls == []


def _runtime(provider: Any, executed: list[str]) -> AgenticTurnRuntime:
    class _Actions:
        def tool_schemas(self, turn: Any) -> list[dict[str, Any]]:
            return [{"type": "function", "function": {
                "name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {}},
            }}]

        def execute(self, calls: list[dict[str, Any]], turn: Any, *, action_count: int = 0,
                    max_actions: int | None = None) -> Any:
            executed.extend(str(c.get("name")) for c in calls)
            results = [{"id": str(c.get("id") or ""), "name": "read_file", "status": "succeeded", "content": "x"}
                       for c in calls]
            return type("_Batch", (), {"count": action_count + len(results), "results": results})()

    class _Store:
        turn = {
            "turn_id": "t-mal", "conversation_id": "c-mal", "user_id": "u-1", "execution_id": "e-1",
            "provider": "anthropic", "model_id": "claude-opus-5-5", "user_message_id": "um-1",
            "assistant_message_id": "am-1",
        }

        def load(self, turn_id: str) -> dict[str, object]:
            return self.turn

        def history_for_turn(self, turn: dict[str, object]) -> list[dict[str, object]]:
            return [{"role": "user", "content": "Leia a.py"}]

        def lifecycle(self, turn: dict[str, object], state: str, **payload: object) -> None:
            pass

        def delta(self, turn: dict[str, object], text: str) -> None:
            pass

        def finish(self, turn: dict[str, object], *, failed: bool = False, code: str | None = None) -> None:
            pass

    return AgenticTurnRuntime(
        store=_Store(),
        provider=provider,
        actions=_Actions(),
        clock=lambda: datetime(2026, 12, 17, 12, 0, 0, tzinfo=UTC),
        limits=AgenticLimits(
            deadline=timedelta(minutes=5), max_iterations=6, max_actions=10, max_context_tokens=200_000,
        ),
    )


def test_runtime_returns_a_malformed_call_to_the_model_and_the_retry_runs() -> None:
    requests: list[list[dict[str, Any]]] = []
    executed: list[str] = []

    class _Provider:
        base_url = DEFAULT_CLAUDE_CLI_BRIDGE_URL

        def stream(self, request: dict[str, Any], **_kw: Any) -> Any:
            requests.append([dict(m) for m in request.get("messages", [])])
            if len(requests) == 1:
                yield NormalizedStreamItem(
                    StreamKind.FINISH, 1, finish_reason=FinishReason.STOP,
                    error_code=MALFORMED_TEXT_TOOL_CALL, text="the block content is not a valid JSON object",
                )
            elif len(requests) == 2:
                yield NormalizedStreamItem(
                    StreamKind.TOOL_CALL, 1, tool_call_id="c1", tool_name="read_file",
                    arguments_delta='{"path": "a.py"}',
                )
                yield NormalizedStreamItem(StreamKind.FINISH, 2, finish_reason=FinishReason.TOOL_CALLS)
            else:
                yield NormalizedStreamItem(StreamKind.TEXT, 1, text="Pronto.")
                yield NormalizedStreamItem(StreamKind.FINISH, 2, finish_reason=FinishReason.STOP)

    res = _runtime(_Provider(), executed).run("t-mal")
    assert res.state == "completed"
    assert executed == ["read_file"]
    second = requests[1]
    assert any(
        "could not be read" in str(m.get("content") or "") and "not a valid JSON object" in str(m.get("content"))
        for m in second
    )


def test_runtime_gives_up_after_the_retry_budget() -> None:
    requests: list[int] = []

    class _AlwaysBroken:
        base_url = DEFAULT_CLAUDE_CLI_BRIDGE_URL

        def stream(self, request: dict[str, Any], **_kw: Any) -> Any:
            requests.append(1)
            yield NormalizedStreamItem(StreamKind.TEXT, 1, text="Vou ler o arquivo.")
            yield NormalizedStreamItem(
                StreamKind.FINISH, 2, finish_reason=FinishReason.STOP,
                error_code=MALFORMED_TEXT_TOOL_CALL, text="bad",
            )

    _runtime(_AlwaysBroken(), []).run("t-mal")
    # 1 call + 2 malformed retries (+ at most one promise nudge); never an unbounded loop.
    assert 3 <= len(requests) <= 4
