"""Tests for Etapa 3.9 (R-74): CliCapabilities.idle_extension_seconds in native_loop.py."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.providers.antigravity_cli.adapter import AntigravityCliAdapter
from agentos.providers.claude_cli.adapter import ClaudeCliAdapter
from agentos.providers.claude_cli.provider import ClaudeCliProvider
from agentos.providers.cli_adapter import CliCapabilities
from agentos.providers.codex_cli.adapter import CodexCliAdapter
from agentos.providers.claude_cli.errors import ProviderTransportError
from tests.unit.providers.claude_cli.test_native_loop import (
    FAKE_CLAUDE_SCRIPT,
    _RecordingSink,
    _make_request,
)


def _run_idle_scenario(
    tmp_path: Path,
    *,
    idle_timeout_seconds: int,
    idle_extension_seconds: int | None,
    scripted_offsets: list[float],
) -> tuple[_RecordingSink, ProviderTransportError]:
    provider = ClaudeCliProvider(
        binary=FAKE_CLAUDE_SCRIPT,
        env={"FAKE_CLAUDE_MODE": "silent_hang"},
    )
    sink = _RecordingSink()
    handle = provider.start_native_turn(_make_request(tmp_path, deadline_offset=3600.0))
    handle._adapter = SimpleNamespace(  # type: ignore[assignment]
        name="custom-cli",
        capabilities=CliCapabilities(
            native_tool_loop=True,
            idle_timeout_seconds=idle_timeout_seconds,
            idle_extension_seconds=idle_extension_seconds,
        ),
    )
    t0 = 1000.0
    step_idx = [0]

    def _fake_clock() -> float:
        if not handle._non_json_stdout_lines:
            return t0
        idx = min(step_idx[0], len(scripted_offsets) - 1)
        val = t0 + scripted_offsets[idx]
        step_idx[0] += 1
        return val

    handle._clock = _fake_clock
    handle._deadline_monotonic = t0 + 3600.0
    try:
        with pytest.raises(ProviderTransportError) as exc_info:
            handle.run_until_result(sink)
        return sink, exc_info.value
    finally:
        handle.close()


def test_capabilities_defaults_and_antigravity_extension() -> None:
    assert CliCapabilities().idle_extension_seconds is None
    assert ClaudeCliAdapter.capabilities.idle_extension_seconds is None
    assert CodexCliAdapter.capabilities.idle_extension_seconds is None
    assert AntigravityCliAdapter.capabilities.idle_timeout_seconds == 300
    assert AntigravityCliAdapter.capabilities.idle_extension_seconds == 100


def test_none_preserves_fifty_percent_extension_for_claude_and_codex(tmp_path: Path) -> None:
    sink, err = _run_idle_scenario(
        tmp_path,
        idle_timeout_seconds=180,
        idle_extension_seconds=None,
        scripted_offsets=[179.0, 180.0, 269.0, 270.0],
    )
    assert sink.waiting_models == [(180, True)]
    assert err.end_reason == "idle_timeout"
    assert "270s" in str(err)


def test_zero_extension_kills_on_first_expiry_without_waiting_model_event(tmp_path: Path) -> None:
    sink, err = _run_idle_scenario(
        tmp_path,
        idle_timeout_seconds=180,
        idle_extension_seconds=0,
        scripted_offsets=[179.0, 180.0, 250.0],
    )
    assert sink.waiting_models == []
    assert err.end_reason == "idle_timeout"
    assert "180s" in str(err)


def test_explicit_100s_extension_applies_once_then_kills(tmp_path: Path) -> None:
    sink, err = _run_idle_scenario(
        tmp_path,
        idle_timeout_seconds=300,
        idle_extension_seconds=100,
        scripted_offsets=[180.0, 299.0, 300.0, 399.0, 400.0],
    )
    assert sink.waiting_models == [(300, True)]
    assert err.end_reason == "idle_timeout"
    assert "400s" in str(err)
