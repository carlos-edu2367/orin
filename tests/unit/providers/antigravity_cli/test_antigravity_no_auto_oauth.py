"""Regression tests for Bug C: Orin must never break host `agy` auth or trigger browser OAuth popups."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import time
from typing import Any
from unittest.mock import MagicMock

import pytest

from agentos.providers.antigravity_cli import catalog as agy_catalog
from agentos.providers.antigravity_cli import command as agy_command
from agentos.providers.antigravity_cli.adapter import AntigravityCliAdapter
from agentos.providers.antigravity_cli.errors import classify_antigravity_error
from agentos.providers.claude_cli.errors import ProviderTransportError
from agentos.providers.claude_cli.native_loop import NativeTurnRequest, NativeTurnSink
from agentos.providers.claude_cli.provider import ClaudeCliProvider
from agentos.providers.cli_adapter import CliErrorKind, CliResult, CliUsage
from agentos.quota import active_probe as active_probe_mod
from agentos.quota.active_probe import AgyUsageCommandProbe, CommandResult


@pytest.fixture(autouse=True)
def _reset_antigravity_auth_caches():
    agy_command.clear_antigravity_auth_caches()
    yield
    agy_command.clear_antigravity_auth_caches()


@pytest.mark.skipif(os.name != "nt", reason="quiet_antigravity_profile junction is Windows-only")
def test_quiet_profile_skipped_when_no_global_mcp_servers_or_plugins(tmp_path: Path) -> None:
    """When the host profile has no global MCP servers or plugins, USERPROFILE must stay untouched."""
    home = tmp_path / "User"
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    # Empty mcp_config.json should not trigger USERPROFILE replacement
    (home / ".gemini" / "config").mkdir(parents=True)
    (home / ".gemini" / "config" / "mcp_config.json").write_text('{"mcpServers": {}}\n', encoding="utf-8")

    env = agy_command.build_isolated_antigravity_env({"USERPROFILE": str(home), "PATH": "x"})
    assert env["USERPROFILE"] == str(home)


@pytest.mark.skipif(os.name != "nt", reason="quiet_antigravity_profile junction is Windows-only")
def test_quiet_profile_falls_back_to_host_profile_when_it_hides_active_login(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reproduces 1.5.4 -> 1.7.1 regression: if quiet_profile breaks agy login --status, keep real USERPROFILE."""
    home = tmp_path / "FriendUser"
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    cfg = home / ".gemini" / "config"
    cfg.mkdir(parents=True)
    (cfg / "mcp_config.json").write_text(
        json.dumps({"mcpServers": {"playwright": {"command": "cmd.exe"}}}),
        encoding="utf-8",
    )

    fake_bin = tmp_path / "agy.exe"
    fake_bin.write_text("", encoding="utf-8")

    monkeypatch.setattr(agy_command, "_orin_antigravity_profile_dir", lambda: tmp_path / "orin-profile")
    monkeypatch.setattr(agy_command, "resolve_antigravity_binary", lambda _env=None: str(fake_bin))

    def fake_login_status(binary: str, env: dict[str, str], *, timeout: float = 5.0, use_cache: bool = True) -> tuple[bool, str]:
        # Real USERPROFILE is signed in; quiet profile reports not signed in
        if Path(env.get("USERPROFILE", "")) == home:
            return True, "Signed in as user@example.com (Google OAuth)."
        return False, "Error: not signed in"

    monkeypatch.setattr(agy_command, "check_antigravity_login_status", fake_login_status)

    env = agy_command.build_isolated_antigravity_env({"USERPROFILE": str(home), "PATH": "x"})
    assert env["USERPROFILE"] == str(home)


@pytest.mark.skipif(os.name != "nt", reason="quiet_antigravity_profile junction is Windows-only")
def test_quiet_profile_mirrors_root_auth_files(tmp_path: Path) -> None:
    home = tmp_path / "UserWithRootAuth"
    (home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (home / ".gemini" / "oauth_creds.json").write_text('{"ok": true}', encoding="utf-8")
    (home / ".gemini" / "google_accounts.json").write_text('{"active": "a@b.com"}', encoding="utf-8")

    profile = agy_command.quiet_antigravity_profile(home, tmp_path / "profile")
    assert profile is not None
    assert (profile / ".gemini" / "oauth_creds.json").read_text(encoding="utf-8") == '{"ok": true}'
    assert (profile / ".gemini" / "google_accounts.json").read_text(encoding="utf-8") == '{"active": "a@b.com"}'


def test_agy_active_probe_never_runs_usage_when_not_signed_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """QuotaPoller must check `agy login --status` and never invoke `agy -p /usage` when logged out."""
    monkeypatch.setattr(active_probe_mod, "_default_agy_binary", lambda: "C:/fake/agy.exe")
    monkeypatch.setattr(active_probe_mod, "_default_agy_env", lambda: {"USERPROFILE": "C:/Users/Test"})
    monkeypatch.setattr(
        agy_command,
        "check_antigravity_login_status",
        lambda binary, env, timeout=5.0: (False, "Error: not signed in"),
    )

    runner = MagicMock()
    probe = AgyUsageCommandProbe(runner=runner)
    assert probe.available() is False
    runner.assert_not_called()


def test_agy_active_probe_aborts_immediately_on_oauth_prompt_without_retrying_model(tmp_path: Path) -> None:
    """If `agy -p /usage` ever prints an OAuth prompt, never retry with `--model` (which opens a 2nd tab)."""
    calls: list[list[str]] = []

    def runner(argv, env, cwd, timeout):
        calls.append(list(argv))
        return CommandResult(
            exit_code=1,
            stdout="",
            stderr=(
                "Authentication required. Please visit the URL to log in:\n"
                "  https://accounts.google.com/o/oauth2/auth?...\n\n"
                "Waiting for authentication (timeout 60s)...\n"
                "Or, paste the authorization code here and press Enter:"
            ),
            timed_out=False,
        )

    probe = AgyUsageCommandProbe(
        runner=runner,
        resolve_binary=lambda: "agy.exe",
        is_connected=lambda: True,
        env_factory=lambda: {},
        workdir=lambda: str(tmp_path),
        model_resolver=lambda _bin: "gemini-4-neon-low",
    )
    assert probe.read() == []
    assert len(calls) == 1, f"Must not retry with --model on auth prompt, got calls={calls}"


def test_discover_antigravity_models_skips_cli_when_not_signed_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_bin = tmp_path / "agy.exe"
    fake_bin.write_text("", encoding="utf-8")
    monkeypatch.setattr(
        agy_catalog,
        "check_antigravity_login_status",
        lambda binary, env, timeout=5.0: (False, "Error: not signed in"),
    )
    subprocess_run = MagicMock()
    monkeypatch.setattr(agy_catalog.subprocess, "run", subprocess_run)

    models = agy_catalog.discover_antigravity_models(
        str(fake_bin),
        run_models_cmd=True,
        env={"USERPROFILE": str(tmp_path), "PATH": ""},
    )
    assert models is agy_catalog.FALLBACK_ANTIGRAVITY_MODELS
    subprocess_run.assert_not_called()


def test_text_mode_provider_fails_fast_without_spawning_agy_when_unauthenticated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_bin = tmp_path / "agy.exe"
    fake_bin.write_text("", encoding="utf-8")
    adapter = AntigravityCliAdapter()
    monkeypatch.setattr(agy_command, "antigravity_version", lambda *_a, **_kw: (1, 6, 5))
    monkeypatch.setattr(
        agy_command,
        "check_antigravity_login_status",
        lambda binary, env, timeout=5.0: (False, "Error: not signed in"),
    )
    popen_spy = MagicMock()
    monkeypatch.setattr("agentos.providers.claude_cli.provider.subprocess.Popen", popen_spy)

    provider = ClaudeCliProvider(
        binary=str(fake_bin),
        adapter=adapter,
        model="gemini-4-neon-high",
        env={"USERPROFILE": str(tmp_path), "PATH": ""},
    )
    with pytest.raises(ProviderTransportError) as exc_info:
        list(provider.stream({"messages": [{"role": "user", "content": "oi"}], "model": "gemini-4-neon-high"}))

    assert exc_info.value.status_code == 401
    assert exc_info.value.error_kind == CliErrorKind.AUTH
    turn_spawns = [
        c for c in popen_spy.call_args_list
        if c.args and "--input-format" in [str(x) for x in c.args[0]]
    ]
    assert turn_spawns == []


def test_text_mode_stderr_guard_kills_agy_immediately_on_oauth_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Layer 2 defense: if agy emits an interactive OAuth prompt mid-run, kill it immediately and raise AUTH 401."""
    killed: list[Any] = []

    class _FakeHangingProc:
        def __init__(self) -> None:
            self.pid = 424242
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO(
                "Authentication required. Please visit the URL to log in:\n"
                "  https://accounts.google.com/o/oauth2/auth?client_id=x\n"
                "Waiting for authentication (timeout 60s)...\n"
            )
            self._rc: int | None = 1

        def poll(self) -> int | None:
            return self._rc

        def wait(self, timeout: float | None = None) -> int:
            return 1

    fake_proc = _FakeHangingProc()
    adapter = AntigravityCliAdapter()
    monkeypatch.setattr("agentos.providers.claude_cli.provider.kill_process_tree", lambda p: killed.append(p))

    provider = ClaudeCliProvider(
        binary="C:/fake/agy.exe",
        adapter=adapter,
        model="gemini-4-neon-high",
        env={"USERPROFILE": str(tmp_path), "PATH": ""},
        popen_factory=lambda *a, **kw: fake_proc,
    )
    with pytest.raises(ProviderTransportError) as exc_info:
        list(provider.stream({"messages": [{"role": "user", "content": "oi"}], "model": "gemini-4-neon-high"}))

    assert exc_info.value.status_code == 401
    assert exc_info.value.error_kind == CliErrorKind.AUTH
    assert fake_proc in killed


def test_classify_antigravity_error_treats_interactive_oauth_prompt_as_auth() -> None:
    res = CliResult(
        subtype="error",
        is_error=True,
        result_text=(
            "Authentication required. Please visit the URL to log in:\n"
            "  https://accounts.google.com/o/oauth2/auth?...\n\n"
            "Waiting for authentication (timeout 60s)...\n"
            "Or, paste the authorization code here and press Enter:"
        ),
        stop_reason=None,
        num_turns=0,
        duration_ms=100,
        session_id="",
        api_error_status=None,
        usage=CliUsage(),
    )
    info = classify_antigravity_error(res)
    assert info.kind == CliErrorKind.AUTH
    assert info.status_code == 401
    assert info.retryable is False


class _DummyExecutor:
    def tool_schemas(self) -> list[dict[str, Any]]:
        return []

    def execute_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}


class _NoopSink(NativeTurnSink):
    def on_init(self, init: Any) -> None:
        pass

    def on_text_delta(self, text: str) -> None:
        pass

    def on_thinking_delta(self, text: str) -> None:
        pass

    def on_tool_use_start(self, call_id: str, name: str, input_obj: Any) -> None:
        pass

    def on_rate_limit(self, state: Any) -> None:
        pass

    def on_usage(self, usage: Any) -> None:
        pass


def test_native_turn_preflight_blocks_spawn_when_unauthenticated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_bin = tmp_path / "agy.exe"
    fake_bin.write_text("", encoding="utf-8")
    adapter = AntigravityCliAdapter()
    monkeypatch.setattr(agy_command, "antigravity_version", lambda *_a, **_kw: (1, 6, 5))
    monkeypatch.setattr(
        agy_command,
        "check_antigravity_login_status",
        lambda binary, env, timeout=5.0: (False, "Error: not signed in"),
    )
    popen_spy = MagicMock()
    monkeypatch.setattr("agentos.providers.claude_cli.native_loop.subprocess.Popen", popen_spy)

    provider = ClaudeCliProvider(
        binary=str(fake_bin),
        adapter=adapter,
        model="gemini-4-neon-high",
        env={"USERPROFILE": str(tmp_path), "PATH": ""},
    )
    req = NativeTurnRequest(
        model="gemini-4-neon-high",
        system_prompt="You are a test agent.",
        user_content=[{"type": "text", "text": "oi"}],
        executor=_DummyExecutor(),
        cancel_check=lambda: False,
        deadline_monotonic=time.monotonic() + 60.0,
        max_turns=3,
        cwd=tmp_path,
    )

    with pytest.raises(ProviderTransportError) as exc_info:
        provider.start_native_turn(req)

    assert exc_info.value.status_code == 401
    assert exc_info.value.error_kind == CliErrorKind.AUTH
    turn_spawns = [
        c for c in popen_spy.call_args_list
        if c.args and "--input-format" in [str(x) for x in c.args[0]]
    ]
    assert turn_spawns == []


def test_native_turn_stderr_guard_kills_agy_immediately_on_oauth_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    killed: list[Any] = []

    class _FakeNativeAuthProc:
        def __init__(self) -> None:
            self.pid = 515151
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO(
                "Authentication required. Please visit the URL to log in:\n"
                "  https://accounts.google.com/o/oauth2/auth?redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback\n"
                "Waiting for authentication (timeout 60s)...\n"
                "Or, paste the authorization code here and press Enter:\n"
            )

        def poll(self) -> int | None:
            return 1

        def wait(self, timeout: float | None = None) -> int:
            return 1

    fake_proc = _FakeNativeAuthProc()
    adapter = AntigravityCliAdapter()
    monkeypatch.setattr("agentos.providers.claude_cli.provider.kill_process_tree", lambda p: killed.append(p))

    provider = ClaudeCliProvider(
        binary="C:/fake/agy.exe",
        adapter=adapter,
        model="gemini-4-neon-high",
        env={"USERPROFILE": str(tmp_path), "PATH": ""},
        popen_factory=lambda *a, **kw: fake_proc,
    )
    req = NativeTurnRequest(
        model="gemini-4-neon-high",
        system_prompt="You are a test agent.",
        user_content=[{"type": "text", "text": "oi"}],
        executor=_DummyExecutor(),
        cancel_check=lambda: False,
        deadline_monotonic=time.monotonic() + 60.0,
        max_turns=3,
        cwd=tmp_path,
    )
    handle = provider.start_native_turn(req)
    try:
        with pytest.raises(ProviderTransportError) as exc_info:
            handle.run_until_result(_NoopSink())
    finally:
        handle.close()

    assert exc_info.value.status_code == 401
    assert exc_info.value.error_kind == CliErrorKind.AUTH
    assert fake_proc in killed

