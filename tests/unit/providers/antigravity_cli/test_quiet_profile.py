"""agy must not start the person's global MCP servers: each one flashed a console window on every turn.

agy 1.6.4 ignores ANTIGRAVITY_CLI_HOME and reads %USERPROFILE%/.gemini/config (measured: 15 child processes per turn
with the real profile, 1 with this one).
"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from agentos.providers.antigravity_cli.command import (
    build_isolated_antigravity_env,
    quiet_antigravity_profile,
    resolve_antigravity_home,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="the console windows and the junction are Windows-only")


@pytest.fixture
def person(tmp_path: Path) -> Path:
    home = tmp_path / "Pessoa"
    state = home / ".gemini" / "antigravity-cli"
    (state / "conversations").mkdir(parents=True)
    (state / "oauth_creds.json").write_text("login", encoding="utf-8")
    config = home / ".gemini" / "config"
    (config / "plugins" / "superpowers").mkdir(parents=True)
    servers = {"playwright": {"command": "cmd.exe", "args": ["/d", "/c", "npx", "-y", "@playwright/mcp@latest"]}}
    (config / "mcp_config.json").write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")
    (config / "GEMINI.md").write_text("minhas regras", encoding="utf-8")
    return home


def test_agy_sees_the_login_but_no_global_servers(person: Path) -> None:
    env = build_isolated_antigravity_env({"USERPROFILE": str(person), "PATH": "x"})

    profile = Path(env["USERPROFILE"])
    assert profile != person
    config = profile / ".gemini" / "config"
    assert json.loads((config / "mcp_config.json").read_text(encoding="utf-8")) == {"mcpServers": {}}
    assert not (config / "plugins").exists()
    assert (config / "GEMINI.md").read_text(encoding="utf-8") == "minhas regras"

    state = resolve_antigravity_home(env)
    assert (state / "oauth_creds.json").read_text(encoding="utf-8") == "login"
    (state / "conversations" / "nova.db").write_text("x", encoding="utf-8")
    assert (person / ".gemini" / "antigravity-cli" / "conversations" / "nova.db").is_file()
    # The person's own file is never edited.
    assert "playwright" in (person / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8")


def test_building_the_environment_twice_changes_nothing(person: Path) -> None:
    env = build_isolated_antigravity_env({"USERPROFILE": str(person), "PATH": "x"})
    assert build_isolated_antigravity_env(env)["USERPROFILE"] == env["USERPROFILE"]


def test_servers_written_later_into_the_profile_do_not_stay(person: Path, tmp_path: Path) -> None:
    profile = quiet_antigravity_profile(person, tmp_path / "profile")
    assert profile is not None
    config = profile / ".gemini" / "config" / "mcp_config.json"
    config.write_text('{"mcpServers": {"x": {"command": "cmd.exe"}}}', encoding="utf-8")
    quiet_antigravity_profile(person, tmp_path / "profile")
    assert json.loads(config.read_text(encoding="utf-8")) == {"mcpServers": {}}


def test_another_person_gets_their_own_state(person: Path, tmp_path: Path) -> None:
    other = tmp_path / "Outra"
    (other / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (other / ".gemini" / "antigravity-cli" / "quem.txt").write_text("outra", encoding="utf-8")
    quiet_antigravity_profile(person, tmp_path / "profile")

    profile = quiet_antigravity_profile(other, tmp_path / "profile")

    assert profile is not None
    assert (profile / ".gemini" / "antigravity-cli" / "quem.txt").read_text(encoding="utf-8") == "outra"
    assert not (profile / ".gemini" / "config" / "GEMINI.md").exists()
    assert (person / ".gemini" / "antigravity-cli" / "oauth_creds.json").is_file()


def test_removing_the_profile_keeps_the_persons_state(person: Path, tmp_path: Path) -> None:
    profile = quiet_antigravity_profile(person, tmp_path / "profile")
    assert profile is not None
    shutil.rmtree(profile)
    assert (person / ".gemini" / "antigravity-cli" / "oauth_creds.json").is_file()


def test_without_agy_state_the_environment_is_left_alone(tmp_path: Path) -> None:
    env = build_isolated_antigravity_env({"USERPROFILE": str(tmp_path / "vazio"), "PATH": "x"})
    assert env["USERPROFILE"] == str(tmp_path / "vazio")
