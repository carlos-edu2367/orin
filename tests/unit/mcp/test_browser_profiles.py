"""Tests for Playwright pinned package, persistent browser profiles and concurrency locks (Onda 2 / R-39)."""
from __future__ import annotations

from pathlib import Path

import pytest

from agentos.installation import reset_cached_paths
from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
from agentos.mcp.toolset import (
    PLAYWRIGHT_MCP_PACKAGE,
    McpToolProvider,
    browser_profiles_dir,
    derive_browser_profile_id,
    is_browser_profile_locked,
    validate_browser_profile_id,
)


class _StubClient:
    def initialize(self) -> None:
        return None

    def call_tool(self, name: str, arguments):
        from agentos.mcp.client import McpCallResult

        return McpCallResult(content=({"type": "text", "text": "ok"},), is_error=False)

    def close(self) -> None:
        return None


def _legacy_playwright_config(user_id: str = "user-a") -> McpServerConfig:
    return McpServerConfig(
        server_id="pw-legacy",
        user_id=user_id,
        slug="playwright",
        display_name="Playwright",
        transport=McpTransport.STDIO,
        command="npx",
        args=("-y", "@playwright/mcp@latest", "--isolated"),
        state=McpServerState.ACTIVE,
    )


def test_legacy_latest_package_is_normalized_to_pinned_version(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path / "orin-data"))
    reset_cached_paths()
    try:
        seen: list[McpServerConfig] = []
        tools = (McpToolDescriptor(name="browser_navigate", description="Nav", input_schema={"type": "object"}),)
        provider = McpToolProvider(
            [(_legacy_playwright_config(), tools, {})],
            client_factory=lambda cfg, secrets: (seen.append(cfg), _StubClient())[1],
            workspace_root=tmp_path / "repo",
        )
        assert provider.definitions()[0].handler(url="https://example.com").status == "succeeded"
        assert PLAYWRIGHT_MCP_PACKAGE in seen[0].args
        assert "@playwright/mcp@latest" not in seen[0].args
        assert "--isolated" in seen[0].args
        assert "--user-data-dir" not in seen[0].args
        provider.close()
    finally:
        reset_cached_paths()


def test_persistent_profile_isolates_by_user_outside_workspace_and_locks_concurrent_use(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "orin-data"
    repo_dir = tmp_path / "my-repo"
    repo_dir.mkdir()
    monkeypatch.setenv("ORIN_DATA_DIR", str(data_dir))
    reset_cached_paths()
    try:
        tools = (McpToolDescriptor(name="browser_snapshot", description="Snap", input_schema={"type": "object"}),)
        seen_a: list[McpServerConfig] = []
        seen_b: list[McpServerConfig] = []

        provider_a = McpToolProvider(
            [(_legacy_playwright_config("user-a"), tools, {})],
            client_factory=lambda cfg, secrets: (seen_a.append(cfg), _StubClient())[1],
            workspace_root=repo_dir,
            workspace_id="proj_alpha",
            user_id="user-a",
            browser_profile_mode="persistent",
        )
        assert provider_a.definitions()[0].handler().status == "succeeded"
        assert "--isolated" not in seen_a[0].args
        assert "--user-data-dir" in seen_a[0].args
        user_data_dir_a = Path(seen_a[0].args[seen_a[0].args.index("--user-data-dir") + 1])
        assert user_data_dir_a.is_relative_to(browser_profiles_dir("user-a"))
        assert not user_data_dir_a.is_relative_to(repo_dir)
        assert is_browser_profile_locked("user-a", "proj_alpha") is True

        # A second provider for the same user and workspace profile fails clearly while locked
        provider_a_dup = McpToolProvider(
            [(_legacy_playwright_config("user-a"), tools, {})],
            client_factory=lambda cfg, secrets: _StubClient(),
            workspace_root=repo_dir,
            workspace_id="proj_alpha",
            user_id="user-a",
            browser_profile_mode="persistent",
        )
        dup_outcome = provider_a_dup.definitions()[0].handler()
        assert dup_outcome.status == "failed"
        assert "já está em uso" in dup_outcome.content

        # Different user with same workspace_id gets a completely separate profile directory and lock
        provider_b = McpToolProvider(
            [(_legacy_playwright_config("user-b"), tools, {})],
            client_factory=lambda cfg, secrets: (seen_b.append(cfg), _StubClient())[1],
            workspace_root=repo_dir,
            workspace_id="proj_alpha",
            user_id="user-b",
            browser_profile_mode="persistent",
        )
        assert provider_b.definitions()[0].handler().status == "succeeded"
        user_data_dir_b = Path(seen_b[0].args[seen_b[0].args.index("--user-data-dir") + 1])
        assert user_data_dir_b != user_data_dir_a
        assert user_data_dir_b.is_relative_to(browser_profiles_dir("user-b"))

        # Closing releases the lock so a new session can reuse the profile
        provider_a.close()
        provider_b.close()
        assert is_browser_profile_locked("user-a", "proj_alpha") is False
        assert provider_a_dup.definitions()[0].handler().status == "succeeded"
        provider_a_dup.close()
    finally:
        reset_cached_paths()


def test_profile_id_validation_rejects_traversal() -> None:
    assert validate_browser_profile_id("proj_alpha-1") == "proj_alpha-1"
    for bad in ("../etc", "a/b", "..", "ab", "with space", "bad;cmd"):
        with pytest.raises(ValueError):
            validate_browser_profile_id(bad)
    derived = derive_browser_profile_id("unsafe/workspace id", None)
    assert derived is not None and validate_browser_profile_id(derived) == derived
