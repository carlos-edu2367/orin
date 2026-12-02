"""Tests for Etapa 3.10 (R-58): CLI door contracts (Claude, Codex, agy) and ENABLE_TOOL_SEARCH."""
from __future__ import annotations

from agentos.providers.antigravity_cli.adapter import AntigravityCliAdapter
from agentos.providers.claude_cli.adapter import ClaudeCliAdapter
from agentos.providers.claude_cli.command import build_isolated_claude_env, should_enable_tool_search
from agentos.providers.codex_cli.adapter import CodexCliAdapter


def test_enable_tool_search_disabled_for_custom_anthropic_base_url_unless_forced() -> None:
    # Default (no custom base URL) -> ENABLE_TOOL_SEARCH=1
    env_default = build_isolated_claude_env({"PATH": "/usr/bin"})
    assert env_default.get("ENABLE_TOOL_SEARCH") == "1"
    assert should_enable_tool_search({"PATH": "/usr/bin"}) is True

    # Official Anthropic host -> ENABLE_TOOL_SEARCH=1
    env_official = build_isolated_claude_env({"ANTHROPIC_BASE_URL": "https://api.anthropic.com"})
    assert env_official.get("ENABLE_TOOL_SEARCH") == "1"
    assert "ANTHROPIC_BASE_URL" not in env_official

    # Custom proxy base URL -> ENABLE_TOOL_SEARCH omitted even if inherited
    env_custom = build_isolated_claude_env(
        {"ANTHROPIC_BASE_URL": "https://proxy.corp.local/v1", "ENABLE_TOOL_SEARCH": "1"}
    )
    assert "ENABLE_TOOL_SEARCH" not in env_custom
    assert should_enable_tool_search({"ANTHROPIC_BASE_URL": "https://proxy.corp.local/v1"}) is False

    # Explicit opt-in ORIN_FORCE_TOOL_SEARCH=1 re-enables even under custom base URL
    env_forced = build_isolated_claude_env(
        {"ANTHROPIC_BASE_URL": "https://proxy.corp.local/v1", "ORIN_FORCE_TOOL_SEARCH": "1"}
    )
    assert env_forced.get("ENABLE_TOOL_SEARCH") == "1"
    assert should_enable_tool_search(
        {"ANTHROPIC_BASE_URL": "https://proxy.corp.local/v1", "ORIN_FORCE_TOOL_SEARCH": "1"}
    ) is True


def test_all_three_cli_adapters_satisfy_door_capability_contracts() -> None:
    adapters = {
        "claude": ClaudeCliAdapter,
        "codex": CodexCliAdapter,
        "antigravity": AntigravityCliAdapter,
    }
    for name, cls in adapters.items():
        caps = cls.capabilities
        assert caps.native_tool_loop is True, f"{name} must declare native_tool_loop"
        assert isinstance(caps.idle_timeout_seconds, int) and caps.idle_timeout_seconds >= 120
        assert isinstance(caps.forbidden_item_kinds, frozenset)
        assert callable(getattr(cls, "build_command", None)) or callable(getattr(cls, "prepare_turn", None)) or hasattr(cls, "capabilities")

    assert ClaudeCliAdapter.capabilities.idle_timeout_seconds == 180
    assert ClaudeCliAdapter.capabilities.idle_extension_seconds is None
    assert CodexCliAdapter.capabilities.idle_timeout_seconds == 300
    assert CodexCliAdapter.capabilities.idle_extension_seconds is None
    assert AntigravityCliAdapter.capabilities.idle_timeout_seconds == 300
    assert AntigravityCliAdapter.capabilities.idle_extension_seconds == 100
    assert AntigravityCliAdapter.capabilities.per_process_cwd is True
    assert AntigravityCliAdapter.capabilities.tool_search_dispatcher is True
