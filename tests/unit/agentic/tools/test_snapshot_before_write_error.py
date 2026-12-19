"""Regression tests for pre-write snapshot OSError handling without freezing turns."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.lifecycle import HookEvent, LifecycleBus
from agentos.agentic.provider_stream import normalize_sse
from agentos.agentic.runtime import AgenticTurnRuntime
from agentos.agentic.workspace import ConversationWorkspace


def _make_turn() -> dict[str, object]:
    return {
        "turn_id": "turn-snapshot-err",
        "conversation_id": "conv-snapshot-err",
        "user_id": "user-1",
        "workspace_id": "ws-1",
        "agent_id": "agent-1",
        "execution_id": "exec-1",
        "provider": "openrouter",
        "model_id": "test-model",
        "user_message_id": "um-1",
        "assistant_message_id": "am-1",
    }


class _RecordingEffectStore:
    """Minimal turn store tracking effect states and reconciliation flag."""

    def __init__(self) -> None:
        self.turn = _make_turn()
        self.started_effects: list[dict[str, Any]] = []
        self.finished_effects: list[dict[str, Any]] = []
        self.finished_turn: dict[str, Any] | None = None
        self._next_effect = 0

    def load(self, turn_id: str) -> dict[str, object]:
        return self.turn

    def history_for_turn(self, turn: dict[str, object]) -> list[dict[str, object]]:
        return [{"role": "user", "content": "update app.py and inspect status"}]

    def lifecycle(self, turn: dict[str, object], state: str, **payload: object) -> None:
        return None

    def delta(self, turn: dict[str, object], text: str) -> None:
        return None

    def effect_started(self, turn: dict[str, object], **kwargs: Any) -> str:
        self._next_effect += 1
        effect_id = f"eff-{self._next_effect}"
        self.started_effects.append({"effect_id": effect_id, **kwargs})
        return effect_id

    def effect_finished(
        self,
        turn: dict[str, object],
        *,
        effect_id: str,
        state: str,
        result_ref: str | None = None,
        error_code: str | None = None,
        private_result: Any = None,
    ) -> None:
        self.finished_effects.append(
            {
                "effect_id": effect_id,
                "state": state,
                "result_ref": result_ref,
                "error_code": error_code,
                "private_result": private_result,
            }
        )

    def has_unknown_effect(self, turn: dict[str, object]) -> bool:
        return any(item["state"] == "UNKNOWN" for item in self.finished_effects)

    def finish(self, turn: dict[str, object], *, failed: bool = False, code: str | None = None, **kwargs: Any) -> None:
        self.finished_turn = {"failed": failed, "code": code, **kwargs}


class _WriteThenReadThenAnswerProvider:
    def __init__(self) -> None:
        self.calls = 0
        self.seen_requests: list[Any] = []

    def stream(self, request: Any):
        self.calls += 1
        self.seen_requests.append(request)
        if self.calls == 1:
            return normalize_sse(
                [
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c-write","function":{"name":"write_file","arguments":"{\\"path\\":\\"notes.txt\\",\\"content\\":\\"new content\\"}"}}]},"finish_reason":"tool_calls"}]}',
                    "data: [DONE]",
                ],
                provider="openrouter",
            )
        if self.calls == 2:
            return normalize_sse(
                [
                    'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"c-read","function":{"name":"read_file","arguments":"{\\"path\\":\\"existing.txt\\"}"}}]},"finish_reason":"tool_calls"}]}',
                    "data: [DONE]",
                ],
                provider="openrouter",
            )
        return normalize_sse(
            [
                'data: {"choices":[{"delta":{"content":"Recovered cleanly after snapshot error."},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ],
            provider="openrouter",
        )


def test_checkpoint_oserror_during_write_and_edit_returns_controlled_tool_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    workspace = ConversationWorkspace(tmp_path, "conv-oserror")
    target = workspace.root / "app.py"
    target.write_text("value = 1\n", encoding="utf-8")

    toolset = AgentToolset(
        workspace,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-oserror",
    )
    assert toolset.invoke("read_file", {"path": "app.py"}).status == "succeeded"

    def _boom(_turn_id: str | None, _path: str) -> None:
        raise FileNotFoundError(2, "The filename or extension is too long")

    monkeypatch.setattr(toolset._checkpoint_store, "snapshot_before_write", _boom)

    with caplog.at_level(logging.WARNING, logger="agentos.agentic.tools.orin.audit"):
        edit_outcome = toolset.invoke(
            "edit_file",
            {"path": "app.py", "old_text": "value = 1", "new_text": "value = 2"},
        )
        write_outcome = toolset.invoke(
            "write_file",
            {"path": "new_file.py", "content": "created = True\n"},
        )

    assert edit_outcome.status == "failed"
    assert edit_outcome.error_code == "CHECKPOINT_SNAPSHOT_FAILED"
    assert "nothing was changed" in edit_outcome.content.lower()
    assert target.read_text(encoding="utf-8") == "value = 1\n"

    assert write_outcome.status == "failed"
    assert write_outcome.error_code == "CHECKPOINT_SNAPSHOT_FAILED"
    assert "nothing was changed" in write_outcome.content.lower()
    assert not (workspace.root / "new_file.py").exists()

    assert any("Pre-write checkpoint backup failed" in rec.message for rec in caplog.records)


def test_file_history_oserror_during_snapshot_returns_controlled_tool_error(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _BrokenHistory:
        def has_snapshot(self, _message_id: str, _target: Path) -> bool:
            return False

        def snapshot_before_write(self, _message_id: str, _target: Path, *, turn_id: str = "") -> dict[str, Any]:
            raise PermissionError("access denied to history directory")

        def forget_snapshot(self, _message_id: str, _target: Path) -> None:
            return None

    workspace = ConversationWorkspace(tmp_path, "conv-hist-err")
    toolset = AgentToolset(
        workspace,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-hist-err",
        file_history=_BrokenHistory(),
        user_message_id="um-hist-err",
    )

    with caplog.at_level(logging.WARNING, logger="agentos.agentic.tools.orin.audit"):
        outcome = toolset.invoke("write_file", {"path": "draft.txt", "content": "hello\n"})

    assert outcome.status == "failed"
    assert outcome.error_code == "FILE_HISTORY_SNAPSHOT_FAILED"
    assert "nothing was changed" in outcome.content.lower()
    assert not (workspace.root / "draft.txt").exists()
    assert any("Pre-write file history backup failed" in rec.message for rec in caplog.records)


def test_runtime_marks_snapshot_oserror_as_not_applied_and_never_triggers_reconciliation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = ConversationWorkspace(tmp_path, "conv-runtime-not-applied")
    (workspace.root / "existing.txt").write_text("still readable\n", encoding="utf-8")

    toolset = AgentToolset(
        workspace,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-snapshot-err",
    )

    def _boom(_turn_id: str | None, _path: str) -> None:
        raise OSError("Simulated Windows MAX_PATH failure")

    monkeypatch.setattr(toolset._checkpoint_store, "snapshot_before_write", _boom)

    store = _RecordingEffectStore()
    bus = LifecycleBus()
    events: list[Any] = []
    bus.subscribe(events.append)

    runtime = AgenticTurnRuntime(
        store=store,
        provider=_WriteThenReadThenAnswerProvider(),
        toolset=toolset,
        lifecycle=bus,
        reconciliation_required=store.has_unknown_effect,
    )

    result = runtime.run("turn-snapshot-err")

    assert result.state == "completed"
    assert result.error_code is None
    assert not runtime._unknown_tool_effects
    assert not (workspace.root / "notes.txt").exists()

    write_effects = [
        item for item in store.finished_effects if item.get("error_code") == "CHECKPOINT_SNAPSHOT_FAILED"
    ]
    assert len(write_effects) == 1
    assert write_effects[0]["state"] == "NOT_APPLIED"
    assert all(item["state"] != "UNKNOWN" for item in store.finished_effects)

    terminal = [e.name for e in events if e.name in {HookEvent.STOP, HookEvent.STOP_FAILURE}]
    assert terminal == [HookEvent.STOP]


def test_non_oserror_prewrite_exceptions_become_not_applied_without_unknown_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Non-OSError in checkpoint_store.snapshot_before_write -> CHECKPOINT_SNAPSHOT_FAILED / NOT_APPLIED.
    workspace = ConversationWorkspace(tmp_path / "ws-cp", "conv-cp-non-os")
    (workspace.root / "existing.txt").write_text("ok\n", encoding="utf-8")
    toolset = AgentToolset(
        workspace,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-snapshot-err",
    )

    def _boom_value(_turn_id: str | None, _path: str) -> None:
        raise ValueError("corrupted checkpoint index")

    monkeypatch.setattr(toolset._checkpoint_store, "snapshot_before_write", _boom_value)

    store = _RecordingEffectStore()
    runtime = AgenticTurnRuntime(
        store=store,
        provider=_WriteThenReadThenAnswerProvider(),
        toolset=toolset,
        lifecycle=LifecycleBus(),
        reconciliation_required=store.has_unknown_effect,
    )
    result = runtime.run("turn-snapshot-err")
    assert result.state == "completed"
    assert result.error_code is None
    assert not runtime._unknown_tool_effects
    assert not (workspace.root / "notes.txt").exists()
    cp_effects = [e for e in store.finished_effects if e.get("error_code") == "CHECKPOINT_SNAPSHOT_FAILED"]
    assert len(cp_effects) == 1
    assert cp_effects[0]["state"] == "NOT_APPLIED"
    assert all(e["state"] != "UNKNOWN" for e in store.finished_effects)

    # 2. Non-OSError in history.has_snapshot -> FILE_HISTORY_SNAPSHOT_FAILED / NOT_APPLIED and no orphan checkpoint.
    class _BrokenHasSnapshotHistory:
        def has_snapshot(self, _message_id: str, _target: Path) -> bool:
            raise RuntimeError("corrupted file history manifest")

        def snapshot_before_write(self, _message_id: str, _target: Path, *, turn_id: str = "") -> dict[str, Any]:
            raise AssertionError("snapshot_before_write must not run after has_snapshot fails")

        def forget_snapshot(self, _message_id: str, _target: Path) -> None:
            return None

    ws_hist = ConversationWorkspace(tmp_path / "ws-hist", "conv-hist-has-snap")
    (ws_hist.root / "existing.txt").write_text("ok\n", encoding="utf-8")
    toolset_hist = AgentToolset(
        ws_hist,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-snapshot-err",
        file_history=_BrokenHasSnapshotHistory(),
        user_message_id="um-hist-has",
    )

    store_hist = _RecordingEffectStore()
    runtime_hist = AgenticTurnRuntime(
        store=store_hist,
        provider=_WriteThenReadThenAnswerProvider(),
        toolset=toolset_hist,
        lifecycle=LifecycleBus(),
        reconciliation_required=store_hist.has_unknown_effect,
    )
    result_hist = runtime_hist.run("turn-snapshot-err")
    assert result_hist.state == "completed"
    assert result_hist.error_code is None
    assert not runtime_hist._unknown_tool_effects
    assert not (ws_hist.root / "notes.txt").exists()
    assert toolset_hist._checkpoint_store.get_checkpoint("turn-snapshot-err") is None
    hist_effects = [e for e in store_hist.finished_effects if e.get("error_code") == "FILE_HISTORY_SNAPSHOT_FAILED"]
    assert len(hist_effects) == 1
    assert hist_effects[0]["state"] == "NOT_APPLIED"
    assert all(e["state"] != "UNKNOWN" for e in store_hist.finished_effects)


def test_file_history_returning_none_uses_file_history_snapshot_failed_and_cleans_orphan_checkpoint(
    tmp_path: Path,
) -> None:
    class _NoneHistory:
        def has_snapshot(self, _message_id: str, _target: Path) -> bool:
            return False

        def snapshot_before_write(self, _message_id: str, _target: Path, *, turn_id: str = "") -> None:
            return None

        def forget_snapshot(self, _message_id: str, _target: Path) -> None:
            return None

    workspace = ConversationWorkspace(tmp_path, "conv-hist-none")
    target = workspace.root / "app.py"
    target.write_text("orig = 1\n", encoding="utf-8")

    toolset = AgentToolset(
        workspace,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-hist-none",
        file_history=_NoneHistory(),
        user_message_id="um-hist-none",
    )

    assert toolset.invoke("read_file", {"path": "app.py"}).status == "succeeded"
    outcome = toolset.invoke("write_file", {"path": "app.py", "content": "new = 2\n"})
    assert outcome.status == "failed"
    assert outcome.error_code == "FILE_HISTORY_SNAPSHOT_FAILED"
    assert target.read_text(encoding="utf-8") == "orig = 1\n"
    # Newly created checkpoint entry must have been cleaned up (no orphan checkpoint).
    assert toolset._checkpoint_store.get_checkpoint("turn-hist-none") is None


def test_no_orphan_checkpoint_when_file_history_or_write_fails_while_preserving_prior_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Case A: history.snapshot_before_write raises -> newly created checkpoint is forgotten.
    class _RaisingHistory:
        def has_snapshot(self, _message_id: str, _target: Path) -> bool:
            return False

        def snapshot_before_write(self, _message_id: str, _target: Path, *, turn_id: str = "") -> dict[str, Any]:
            raise RuntimeError("history storage unavailable")

        def forget_snapshot(self, _message_id: str, _target: Path) -> None:
            return None

    ws_a = ConversationWorkspace(tmp_path / "ws-a", "conv-orphan-a")
    (ws_a.root / "a.py").write_text("a = 1\n", encoding="utf-8")
    ts_a = AgentToolset(
        ws_a,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-orphan-a",
        file_history=_RaisingHistory(),
        user_message_id="um-a",
    )
    assert ts_a.invoke("read_file", {"path": "a.py"}).status == "succeeded"
    out_a = ts_a.invoke("write_file", {"path": "a.py", "content": "a = 2\n"})
    assert out_a.status == "failed"
    assert out_a.error_code == "FILE_HISTORY_SNAPSHOT_FAILED"
    assert ts_a._checkpoint_store.get_checkpoint("turn-orphan-a") is None

    # Case B: actual write inside _recorded_write raises -> newly created checkpoint and history entry are forgotten.
    forgotten_history: list[Path] = []

    class _TrackingHistory:
        def __init__(self) -> None:
            self._saved: set[Path] = set()

        def has_snapshot(self, _message_id: str, target: Path) -> bool:
            return target in self._saved

        def snapshot_before_write(self, _message_id: str, target: Path, *, turn_id: str = "") -> dict[str, Any]:
            self._saved.add(target)
            return {"path": str(target), "existed": target.exists()}

        def forget_snapshot(self, _message_id: str, target: Path) -> None:
            self._saved.discard(target)
            forgotten_history.append(target)

    ws_b = ConversationWorkspace(tmp_path / "ws-b", "conv-orphan-b")
    (ws_b.root / "b.py").write_text("b = 1\n", encoding="utf-8")
    hist_b = _TrackingHistory()
    ts_b = AgentToolset(
        ws_b,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-orphan-b",
        file_history=hist_b,
        user_message_id="um-b",
    )

    def _fail_write(_path: str, _content: str) -> int:
        raise OSError("disk I/O write error")

    assert ts_b.invoke("read_file", {"path": "b.py"}).status == "succeeded"
    monkeypatch.setattr(ws_b, "write_text", _fail_write)
    out_b = ts_b.invoke("write_file", {"path": "b.py", "content": "b = 2\n"})
    assert out_b.status == "failed"
    assert ts_b._checkpoint_store.get_checkpoint("turn-orphan-b") is None
    assert ws_b.resolve("b.py") in forgotten_history

    # Case C: if a prior write in the same turn already succeeded, a subsequent write failure must KEEP the snapshot.
    monkeypatch.undo()
    ws_c = ConversationWorkspace(tmp_path / "ws-c", "conv-orphan-c")
    (ws_c.root / "c.py").write_text("c = 1\n", encoding="utf-8")
    ts_c = AgentToolset(
        ws_c,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-orphan-c",
    )
    assert ts_c.invoke("read_file", {"path": "c.py"}).status == "succeeded"
    ok_write = ts_c.invoke("write_file", {"path": "c.py", "content": "c = 2\n"})
    assert ok_write.status == "succeeded"
    assert ts_c._checkpoint_store.has_snapshot("turn-orphan-c", "c.py")

    monkeypatch.setattr(ws_c, "write_text", _fail_write)
    fail_second = ts_c.invoke("write_file", {"path": "c.py", "content": "c = 3\n"})
    assert fail_second.status == "failed"
    # Snapshot from the first successful write MUST still exist.
    assert ts_c._checkpoint_store.has_snapshot("turn-orphan-c", "c.py")


def test_base_exception_during_prewrite_snapshot_propagates_and_cleans_orphan_checkpoint(
    tmp_path: Path,
) -> None:
    class _InterruptHistory:
        def has_snapshot(self, _message_id: str, _target: Path) -> bool:
            return False

        def snapshot_before_write(self, _message_id: str, _target: Path, *, turn_id: str = "") -> dict[str, Any]:
            raise KeyboardInterrupt("user interrupted")

        def forget_snapshot(self, _message_id: str, _target: Path) -> None:
            return None

    workspace = ConversationWorkspace(tmp_path, "conv-base-exc")
    (workspace.root / "x.py").write_text("x = 1\n", encoding="utf-8")
    toolset = AgentToolset(
        workspace,
        code_mode_active=True,
        permission_mode="full_autonomy",
        turn_id="turn-base-exc",
        file_history=_InterruptHistory(),
        user_message_id="um-base-exc",
    )

    assert toolset.invoke("read_file", {"path": "x.py"}).status == "succeeded"
    with pytest.raises(KeyboardInterrupt):
        toolset.invoke("write_file", {"path": "x.py", "content": "x = 2\n"})

    assert toolset._checkpoint_store.get_checkpoint("turn-base-exc") is None
