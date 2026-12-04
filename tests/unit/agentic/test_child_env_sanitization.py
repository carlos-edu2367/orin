"""TDD tests for B5: centralized untrusted child process environment sanitization."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agentic.lifecycle import HookEvent
from agentos.agentic.tools.shell.env import (
    agent_process_environment,
    sanitize_untrusted_child_env,
)
from agentos.hooks.config import HookSpec
from agentos.hooks.runners import CommandHookRunner
from agentos.providers.claude_cli.command import build_isolated_claude_env


_SENSITIVE_DAEMON_ENV: dict[str, str] = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/home/orin",
    "LANG": "en_US.UTF-8",
    "ORIN_MASTER_KEY": "super-secret-master",
    "ORIN_DATA_DIR": "/var/lib/orin",
    "ORIN_BACKEND_TOKEN": "tok-internal-123",
    "ORIN_PROJECT_DIR": "/workspaces/demo",
    "AGENTOS_PROVIDER_ENCRYPTION_KEY": "fernet-secret-key",
    "AGENTOS_ENV": "production",
    "APP_MASTER_KEY": "legacy-app-master",
    "DATABASE_URL": "postgresql://orin:pw@127.0.0.1:5432/orin",
    "OPENAI_API_KEY": "sk-proj-secret1234567890",
    "ANTHROPIC_API_KEY": "sk-ant-secret1234567890",
    "AWS_SECRET_ACCESS_KEY": "aws-secret-value",
    "GITHUB_TOKEN": "ghp_1234567890abcdef",
    "BENIGN_APP_FLAG": "enabled",
}


def test_sanitize_untrusted_child_env_strips_daemon_and_cloud_secrets() -> None:
    cleaned = sanitize_untrusted_child_env(_SENSITIVE_DAEMON_ENV)

    for forbidden in (
        "ORIN_MASTER_KEY",
        "ORIN_DATA_DIR",
        "ORIN_BACKEND_TOKEN",
        "ORIN_PROJECT_DIR",
        "AGENTOS_PROVIDER_ENCRYPTION_KEY",
        "AGENTOS_ENV",
        "APP_MASTER_KEY",
        "DATABASE_URL",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
    ):
        assert forbidden not in cleaned, f"{forbidden} must be stripped"

    assert cleaned["PATH"] == _SENSITIVE_DAEMON_ENV["PATH"]
    assert cleaned["HOME"] == _SENSITIVE_DAEMON_ENV["HOME"]
    assert cleaned["LANG"] == _SENSITIVE_DAEMON_ENV["LANG"]
    assert cleaned["BENIGN_APP_FLAG"] == "enabled"

    # Explicit extra_allow permits ORIN_PROJECT_DIR only when requested
    with_project = sanitize_untrusted_child_env(_SENSITIVE_DAEMON_ENV, extra_allow=("ORIN_PROJECT_DIR",))
    assert with_project["ORIN_PROJECT_DIR"] == "/workspaces/demo"
    assert "ORIN_MASTER_KEY" not in with_project


def test_command_hook_runner_sanitizes_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in _SENSITIVE_DAEMON_ENV.items():
        monkeypatch.setenv(k, v)

    captured: dict[str, Any] = {}

    def fake_run_shell_command(command: Any, *, cwd: str, env: dict[str, str], stdin_text: str, timeout_seconds: float):
        captured["env"] = dict(env)
        return SimpleNamespace(exit_code=0, stdout="", stderr="", timed_out=False, error=None)

    monkeypatch.setattr("agentos.hooks.runners.run_shell_command", fake_run_shell_command)

    runner = CommandHookRunner(project_dir=tmp_path)
    spec = HookSpec(
        event=HookEvent.PRE_TOOL_USE,
        matcher=".*",
        type="command",
        source="user",
        timeout=10.0,
        command="echo ok",
    )
    result = runner.run(spec, {"tool_name": "Read"})

    assert result.exit_code == 0
    env = captured["env"]
    assert env["ORIN_PROJECT_DIR"] == str(tmp_path)
    assert env["CLAUDE_PROJECT_DIR"] == str(tmp_path)
    for forbidden in (
        "ORIN_MASTER_KEY",
        "ORIN_DATA_DIR",
        "ORIN_BACKEND_TOKEN",
        "AGENTOS_PROVIDER_ENCRYPTION_KEY",
        "AGENTOS_ENV",
        "APP_MASTER_KEY",
        "DATABASE_URL",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
    ):
        assert forbidden not in env, f"CommandHookRunner leaked {forbidden}"


def test_build_isolated_claude_env_strips_daemon_secrets() -> None:
    env = build_isolated_claude_env(_SENSITIVE_DAEMON_ENV)

    for forbidden in (
        "ORIN_MASTER_KEY",
        "ORIN_DATA_DIR",
        "ORIN_BACKEND_TOKEN",
        "ORIN_PROJECT_DIR",
        "AGENTOS_PROVIDER_ENCRYPTION_KEY",
        "AGENTOS_ENV",
        "APP_MASTER_KEY",
        "DATABASE_URL",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
    ):
        assert forbidden not in env, f"build_isolated_claude_env leaked {forbidden}"

    assert env["PATH"] == _SENSITIVE_DAEMON_ENV["PATH"]
    assert env["PYTHONIOENCODING"] == "utf-8"
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"


def test_agent_process_environment_strips_daemon_secrets() -> None:
    env = agent_process_environment(source=_SENSITIVE_DAEMON_ENV, policy="denylist", passthrough=(), extra_denylist=())

    for forbidden in (
        "ORIN_MASTER_KEY",
        "ORIN_DATA_DIR",
        "ORIN_BACKEND_TOKEN",
        "AGENTOS_PROVIDER_ENCRYPTION_KEY",
        "AGENTOS_ENV",
        "APP_MASTER_KEY",
        "DATABASE_URL",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AWS_SECRET_ACCESS_KEY",
        "GITHUB_TOKEN",
    ):
        assert forbidden not in env, f"agent_process_environment leaked {forbidden}"

    assert env["ORIN_PROJECT_DIR"] == "/workspaces/demo"
    assert env["BENIGN_APP_FLAG"] == "enabled"
