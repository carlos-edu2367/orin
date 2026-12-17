"""agy calling one of its own harmless tools (manage_task) resumes the turn; a dangerous one still aborts it.

Regression (10/11/2026, turn_4cb01cd2): Gemini called manage_task (action list) next to mcp_orin_Bash; the
security abort ended the turn as PROVIDER_STREAM_FAILED after one attempt."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

import pytest

from agentos.agentic import native_turn as native_turn_module
from agentos.agentic.native_turn import MAX_BUILTIN_TOOL_DETOURS, builtin_tool_reminder
from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime
from agentos.agentic.workspace import ConversationWorkspace
from agentos.providers.antigravity_cli import AntigravityCliAdapter
from agentos.providers.claude_cli.provider import ClaudeCliProvider, clear_circuit_breaker
from tests.unit.agentic.test_native_turn import FakeStore, _make_toolset

FAKE_ANTIGRAVITY_SCRIPT = str(
    Path(__file__).resolve().parents[1] / "providers" / "antigravity_cli" / "fake_antigravity.py"
)


class _Store(FakeStore):
    def __init__(self, prompt: str) -> None:
        super().__init__(model_id="gemini-3.8-flash-low")
        self.turn["provider"] = "google-antigravity"
        self._prompt = prompt

    def history_for_turn(self, turn: Mapping[str, object]) -> list[dict[str, object]]:
        return [{"role": "user", "content": self._prompt}]


class _Provider(ClaudeCliProvider):
    """The real CLI provider and native loop, on the fake agy; available without a real agy installed."""

    def __init__(self) -> None:
        super().__init__(binary=FAKE_ANTIGRAVITY_SCRIPT, adapter=AntigravityCliAdapter())
        self.started: list[Any] = []

    def native_turn_available(self, turn: Mapping[str, object]) -> bool:
        return True

    def start_native_turn(self, request: Any) -> Any:
        self.started.append(request)
        return super().start_native_turn(request)


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, prompt: str) -> tuple[Any, _Store, _Provider]:
    clear_circuit_breaker()
    workdir = tmp_path / "agy-workdir"
    monkeypatch.setattr(native_turn_module, "_resolve_native_cwd", lambda adapter_name="claude": workdir)
    monkeypatch.setattr("agentos.agentic.runtime.STREAM_RESUME_BACKOFF_SECONDS", (0.0,), raising=False)
    store = _Store(prompt)
    provider = _Provider()
    runtime = AgenticTurnRuntime(
        store=store,
        provider=provider,
        toolset=_make_toolset(ConversationWorkspace(tmp_path, "c1")),
        limits=AgenticLimits(max_iterations=10, max_actions=10, context_window_tokens=1_000_000),
    )
    return runtime.run("t1", turn=store.turn), store, provider


def _user_text(request: Any) -> str:
    return "\n".join(str(block.get("text") or "") for block in request.user_content if isinstance(block, Mapping))


def test_a_harmless_builtin_tool_resumes_the_turn_from_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, store, provider = _run(tmp_path, monkeypatch, "BENIGN_BUILTIN: is the render finished?")

    assert result.state == "completed", (result, store.finished, store.effects_finished)
    assert len(provider.started) == 2
    resumed = _user_text(provider.started[1])
    assert "`manage_task` does not exist here" in resumed
    # It names the Orin tools as the agy sees them (Code mode: Claude Code names behind mcp_orin_).
    assert "`mcp_orin_TaskOutput`" in resumed
    assert "BENIGN_BUILTIN: is the render finished?" in resumed
    provider_effects = [e for e in store.effects_finished if e["effect_id"] in {"eff_1", "eff_2"}]
    assert provider_effects[0]["state"] == "NOT_APPLIED"
    assert provider_effects[0]["error_code"] == "PROVIDER_BUILTIN_TOOL_REFUSED"
    assert "PONG_AGY" in "".join(store.deltas)
    assert not any(item.get("failed") for item in store.finished)
    assert not [p for p in (tmp_path / "agy-workdir").iterdir() if p.name.startswith("run-")]


def test_a_model_that_keeps_calling_it_stops_after_the_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, store, provider = _run(tmp_path, monkeypatch, "BENIGN_BUILTIN_ALWAYS")

    assert result.state == "failed"
    assert len(provider.started) == 1 + MAX_BUILTIN_TOOL_DETOURS


def test_a_dangerous_builtin_tool_still_aborts_the_turn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    result, store, provider = _run(tmp_path, monkeypatch, "Run FORBIDDEN_BUILTIN now")

    assert result.state == "failed"
    assert len(provider.started) == 1
    assert not any(e.get("error_code") == "PROVIDER_BUILTIN_TOOL_REFUSED" for e in store.effects_finished)


def test_the_reminder_names_only_orin_tools() -> None:
    text = builtin_tool_reminder("list_dir", ["ListFiles"], prefix="mcp_orin_")
    assert "`list_dir` does not exist here" in text
    assert "`mcp_orin_ListFiles`" in text
    assert "did not run" in text
    assert "Nothing replaces it" in builtin_tool_reminder("finish", [])


def test_a_refused_native_read_file_keeps_it_for_media() -> None:
    from agentos.providers.antigravity_cli.stream import (
        ANTIGRAVITY_BUILTIN_TOOL_ALTERNATIVES,
        RECOVERABLE_ANTIGRAVITY_BUILTIN_TOOLS,
    )

    assert "read_file" in RECOVERABLE_ANTIGRAVITY_BUILTIN_TOOLS
    assert dict(ANTIGRAVITY_BUILTIN_TOOL_ALTERNATIVES)["read_file"] == ("read_file", "view_file")
    text = builtin_tool_reminder("read_file", ["Read", "ViewFile"], prefix="mcp_orin_")
    assert "does not exist here" not in text
    assert "audio, video and image files" in text
    assert "ABSOLUTE path" in text
    assert "`mcp_orin_Read`, `mcp_orin_ViewFile`" in text
    assert "did not run" in text


@pytest.mark.parametrize(
    ("public_names", "expected_tool"),
    [
        (False, "`mcp_orin_call_mcp_tool`"),
        (True, "`mcp_orin_CallMcpTool`"),
    ],
)
def test_builtin_call_mcp_tool_resumes_and_redirects_to_orin_prefixed_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    public_names: bool,
    expected_tool: str,
) -> None:
    """Regression (17/12/2026, turn_c342f6e9): Discord Friend turns on agy called built-in `call_mcp_tool`
    and aborted immediately with PROVIDER_STREAM_FAILED instead of resuming with `mcp_orin_call_mcp_tool`."""
    from agentos.agentic.agent_tools import AgentToolset
    from agentos.providers.antigravity_cli.stream import (
        ANTIGRAVITY_BUILTIN_TOOL_ALTERNATIVES,
        RECOVERABLE_ANTIGRAVITY_BUILTIN_TOOLS,
    )

    assert "call_mcp_tool" in RECOVERABLE_ANTIGRAVITY_BUILTIN_TOOLS
    assert dict(ANTIGRAVITY_BUILTIN_TOOL_ALTERNATIVES)["call_mcp_tool"] == ("call_mcp_tool",)

    clear_circuit_breaker()
    workdir = tmp_path / f"agy-workdir-{public_names}"
    monkeypatch.setattr(native_turn_module, "_resolve_native_cwd", lambda adapter_name="claude": workdir)
    monkeypatch.setattr("agentos.agentic.runtime.STREAM_RESUME_BACKOFF_SECONDS", (0.0,), raising=False)
    store = _Store("BUILTIN_MCP_WRAPPER: send adjustment to session")
    provider = _Provider()
    toolset = AgentToolset(
        ConversationWorkspace(tmp_path, f"c-{public_names}"),
        code_mode_active=public_names,
        public_tool_names=public_names,
        permission_mode="full_autonomy",
    )
    runtime = AgenticTurnRuntime(
        store=store,
        provider=provider,
        toolset=toolset,
        limits=AgenticLimits(max_iterations=10, max_actions=10, context_window_tokens=1_000_000),
    )

    with caplog.at_level("INFO"):
        result = runtime.run("t1", turn=store.turn)

    assert result.state == "completed", (result, store.finished, store.effects_finished)
    assert len(provider.started) == 2
    resumed = _user_text(provider.started[1])
    assert "`call_mcp_tool` does not exist here" in resumed
    assert expected_tool in resumed
    assert "lowercase `server`, `tool`, `arguments`" in resumed
    assert "PONG_AGY" in "".join(store.deltas)
    assert any("end_reason=builtin_detour:call_mcp_tool" in rec.message for rec in caplog.records)


def test_dangerous_builtin_logs_security_abort_end_reason_and_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level("INFO"):
        result, _store, provider = _run(tmp_path, monkeypatch, "Run FORBIDDEN_BUILTIN now")

    assert result.state == "failed"
    assert len(provider.started) == 1
    assert any("end_reason=security_abort:run_command" in rec.message for rec in caplog.records)
    assert any(
        "PROVIDER_STREAM_FAILED" in rec.message and "CliSecurityAbort" in rec.message
        for rec in caplog.records
    )


def test_antigravity_tool_discovery_note_forbids_unprefixed_call_mcp_tool() -> None:
    from agentos.providers.antigravity_cli.command import ANTIGRAVITY_TOOL_DISCOVERY_NOTE

    assert "mcp_orin_call_mcp_tool" in ANTIGRAVITY_TOOL_DISCOVERY_NOTE
    assert "mcp_orin_CallMcpTool" in ANTIGRAVITY_TOOL_DISCOVERY_NOTE
    assert "NEVER call the CLI's own unprefixed `call_mcp_tool`" in ANTIGRAVITY_TOOL_DISCOVERY_NOTE
