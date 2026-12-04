"""TDD tests for InstanceCapabilities fail-closed behavior with sandbox verification (WS1.4)."""
from __future__ import annotations

import pytest

from agentos.configuration.capabilities import CapabilityUnavailable, InstanceCapabilities
from agentos.configuration.mode import RuntimeMode


EXPECTED_CAPABILITY_KEYS = {
    "shell",
    "mcp_stdio",
    "plugin_hooks",
    "omniroute",
    "host_folders",
    "profile_files",
    "open_in_desktop_app",
    "ui_updater",
    "user_admin",
}


def test_server_mode_defaults_fail_closed_without_verified_sandbox() -> None:
    caps = InstanceCapabilities.for_mode(RuntimeMode.SERVER)
    assert caps.shell is False
    assert caps.mcp_stdio is False
    assert caps.plugin_hooks is False
    assert caps.omniroute is False
    assert caps.host_folders is False
    assert caps.profile_files is True
    assert caps.open_in_desktop_app is False
    assert caps.ui_updater is False
    assert caps.user_admin is True
    assert set(caps.as_dict().keys()) == EXPECTED_CAPABILITY_KEYS

    with pytest.raises(CapabilityUnavailable):
        caps.require("shell")
    with pytest.raises(CapabilityUnavailable):
        caps.require("mcp_stdio")


def test_server_mode_with_verified_sandbox_unlocks_only_shell_and_mcp_stdio() -> None:
    caps = InstanceCapabilities.for_mode(RuntimeMode.SERVER, sandbox_verified=True)
    assert caps.shell is True
    assert caps.mcp_stdio is True
    assert caps.plugin_hooks is False
    assert caps.omniroute is False
    assert caps.host_folders is False
    assert caps.profile_files is True
    assert caps.open_in_desktop_app is False
    assert caps.ui_updater is False
    assert caps.user_admin is True

    # Backward-compatible as_dict() contract preserved (exact 9 boolean keys)
    assert caps.as_dict() == {
        "shell": True,
        "mcp_stdio": True,
        "plugin_hooks": False,
        "omniroute": False,
        "host_folders": False,
        "profile_files": True,
        "open_in_desktop_app": False,
        "ui_updater": False,
        "user_admin": True,
    }

    caps.require("shell")
    caps.require("mcp_stdio")
    with pytest.raises(CapabilityUnavailable):
        caps.require("host_folders")
    with pytest.raises(CapabilityUnavailable):
        caps.require("omniroute")
    with pytest.raises(CapabilityUnavailable):
        caps.require("ui_updater")


def test_local_mode_ignores_sandbox_verified_flag_and_keeps_desktop_capabilities() -> None:
    default_local = InstanceCapabilities.for_mode(RuntimeMode.LOCAL)
    verified_local = InstanceCapabilities.for_mode(RuntimeMode.LOCAL, sandbox_verified=True)
    assert default_local == verified_local
    assert default_local.shell is True
    assert default_local.mcp_stdio is True
    assert default_local.host_folders is True
    assert default_local.omniroute is True
    assert default_local.ui_updater is True
    assert default_local.user_admin is False
