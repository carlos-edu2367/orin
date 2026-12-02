"""Tests for Etapa 3.9 (R-48): 5-round progress nudge (1x per streak), LAST_STEP_NOTICE, promiseNudge, and native empty-turn guard."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from agentos.agentic.agent_tools import ToolOutcome
from agentos.agentic.native_turn import EMPTY_TURN_REMINDER, MAX_EMPTY_TURN_RETRIES, NativeTurnRunner
from agentos.agentic.provider_stream import normalize_sse
from agentos.agentic.reminders import ReminderQueue
from agentos.agentic.runtime import (
    LAST_STEP_NOTICE,
    PROMISE_NUDGE_REMINDER,
    STATUS_NUDGE_MIN_TOOL_ROUNDS,
    AgenticLimits,
    AgenticTurnRuntime,
    build_native_completion_checklist,
    looks_like_unfulfilled_promise,
)
from agentos.providers.claude_cli.native_loop import NativeTurnOutcome


class _FakeStore:
    def __init__(self) -> None:
        self.turn = {
            "turn_id": "t-promise",
            "conversation_id": "conv-1",
            "user_id": "user-1",
            "execution_id": "exec-1",
            "user_message_id": "msg-u",
            "assistant_message_id": "msg-a",
            "provider": "openrouter",
            "model_id": "model-1",
            "code_mode": "code",
            "message": "faça a tarefa",
        }

    def load(self, turn_id: str) -> dict[str, object]:
        return {**self.turn, "turn_id": turn_id}

    def history_for_turn(self, turn) -> list[dict[str, object]]:
        return [{"role": "user", "content": "faça a tarefa"}]

    def lifecycle(self, turn, state, **payload) -> None:
        pass

    def delta(self, turn, text: str) -> None:
        pass

    def finish(self, turn, *, failed: bool = False, code: str | None = None, segments=None) -> None:
        pass


class _DummyToolset:
    def schemas(self, allowed=None):
        return []

    def is_read_only(self, name):
        return True

    def argument_names(self, name):
        return frozenset({"path"})

    def invoke(self, name, arguments):
        return ToolOutcome("succeeded", "ok", "file content")


def test_progress_nudge_triggers_at_5_silent_rounds_once_per_streak_and_resets_after_visible_text() -> None:
    assert STATUS_NUDGE_MIN_TOOL_ROUNDS == 5
    now = [datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)]
    reminders = ReminderQueue()
    runtime = AgenticTurnRuntime(
        store=_FakeStore(),
        provider=SimpleNamespace(),
        toolset=_DummyToolset(),
        reminders=reminders,
        clock=lambda: now[0],
    )
    runtime._started_at = now[0]

    # Advance past 180s window on silent rounds 1..4 -> no nudge yet
    for _ in range(4):
        now[0] += timedelta(seconds=60)
        runtime._note_tool_round()
    assert reminders.drain() == []

    # 5th silent round -> nudge triggers once
    now[0] += timedelta(seconds=60)
    runtime._note_tool_round()
    batch1 = reminders.drain()
    assert len(batch1) == 1 and batch1[0].kind == "status_nudge"

    # Rounds 6..12 in the same silent streak -> NEVER triggers a second time even after 10+ minutes
    for _ in range(7):
        now[0] += timedelta(seconds=120)
        runtime._note_tool_round()
    assert reminders.drain() == []

    # Visible text resets streak -> another 5 silent rounds + window allows 1 new nudge
    runtime._note_visible_text()
    for _ in range(5):
        now[0] += timedelta(seconds=60)
        runtime._note_tool_round()
    batch2 = reminders.drain()
    assert len(batch2) == 1 and batch2[0].kind == "status_nudge"


def test_last_step_notice_and_promise_nudge_and_native_checklist() -> None:
    assert looks_like_unfulfilled_promise("Vou verificar os logs e te aviso.") is True
    assert looks_like_unfulfilled_promise("Let me check the configuration file now.") is True
    assert looks_like_unfulfilled_promise("```python\nprint('done')\n```") is False
    assert build_native_completion_checklist(0, 0) is None
    assert build_native_completion_checklist(2, 1) is not None

    seen_messages: list[list[dict[str, object]]] = []

    class _PromiseThenFinalProvider:
        def __init__(self) -> None:
            self.calls = 0

        def stream(self, request):
            self.calls += 1
            seen_messages.append(list(request.get("messages") or []))
            if self.calls == 1:
                return normalize_sse([
                    'data: {"choices":[{"delta":{"content":"Vou verificar o arquivo agora."},"finish_reason":"stop"}]}',
                    "data: [DONE]",
                ], provider="openrouter")
            if self.calls == 2:
                return normalize_sse([
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"read_file","arguments":"{\\"path\\":\\"a.txt\\"}"}}]},"finish_reason":"tool_calls"}]}',
                    "data: [DONE]",
                ], provider="openrouter")
            return normalize_sse([
                'data: {"choices":[{"delta":{"content":"Arquivo verificado: tudo ok."},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ], provider="openrouter")

    provider = _PromiseThenFinalProvider()
    runtime = AgenticTurnRuntime(
        store=_FakeStore(),
        provider=provider,
        toolset=_DummyToolset(),
        limits=AgenticLimits(max_iterations=3, max_actions=10, deadline=timedelta(minutes=5)),
    )
    result = runtime.run("t-promise")
    assert result.state == "completed", f"unexpected result: {result}"
    assert provider.calls == 3
    # Call 2 must contain PROMISE_NUDGE_REMINDER and LAST_STEP_NOTICE (penultimate iteration 2 of 3)
    call2_texts = "\n".join(str(m.get("content") or "") for m in seen_messages[1])
    assert PROMISE_NUDGE_REMINDER in call2_texts
    assert LAST_STEP_NOTICE in call2_texts


def test_native_turn_empty_guard_retries_twice_then_fails_explicitly(tmp_path) -> None:
    assert MAX_EMPTY_TURN_RETRIES == 2
    sent_reminders: list[str] = []

    class _EmptyHandle:
        def __init__(self) -> None:
            self.runs = 0
            self.closed = False

        def run_until_result(self, sink) -> NativeTurnOutcome:
            self.runs += 1
            return NativeTurnOutcome(
                result=SimpleNamespace(
                    subtype="success",
                    is_error=False,
                    session_id="s-1",
                    result="",
                    usage=None,
                    total_cost_usd=None,
                    num_turns=1,
                    duration_ms=10,
                    errors=(),
                ),
                init=None,
                final_text="",
                exit_code=0,
                end_reason="result",
                output_tail="",
            )

        def send_user(self, blocks) -> None:
            sent_reminders.append("".join(str(b.get("text") or "") for b in blocks))

        def close(self) -> None:
            self.closed = True

        def is_process_alive(self) -> bool:
            return not self.closed

    handle = _EmptyHandle()

    class _FakeNativeProvider:
        capabilities = SimpleNamespace(
            native_tool_loop=True,
            persistent_stdin=True,
            tool_list_changed=False,
            images_in_tool_results=False,
            reports_tool_inventory=False,
            forbidden_item_kinds=frozenset(),
            max_user_message_bytes=None,
            history_in_system_prompt=False,
            per_process_cwd=False,
            recoverable_builtin_tools=frozenset(),
            builtin_tool_alternatives=(),
            offload_tool_images=False,
            tool_search_dispatcher=False,
        )
        name = "claude"
        model = "claude-sonnet"

        def start_native_turn(self, req):
            return handle

    store = _FakeStore()
    native_provider = _FakeNativeProvider()
    runtime = AgenticTurnRuntime(
        store=store,
        provider=native_provider,
        toolset=_DummyToolset(),
        limits=AgenticLimits(max_iterations=10, max_actions=10, deadline=timedelta(minutes=5)),
    )
    runtime._pinned_index = None
    turn = store.load("t-empty")
    runner = NativeTurnRunner(
        runtime=runtime,
        provider=native_provider,
        turn=turn,
        turn_id="t-empty",
        messages=[{"role": "user", "content": "oi"}],
        deadline=datetime.now(UTC) + timedelta(minutes=5),
    )
    result = runner.run()
    assert result is not None
    assert result.state == "failed"
    assert result.error_code == "EMPTY_MODEL_RESPONSE"
    assert len(sent_reminders) == 2
    assert all(EMPTY_TURN_REMINDER in msg for msg in sent_reminders)
    assert handle.runs == 3
