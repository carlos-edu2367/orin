"""Tests for R-04: isolated process environment across shell, verify_project, diagnostics and preview."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.diagnostics import FileDiagnosticCommand
from agentos.agentic.tools._shared import ToolOutcome
from agentos.agentic.tools.orin.verify import _run_verification_step
from agentos.agentic.tools.shell.env import (
    DEFAULT_SHELL_ENV_POLICY,
    SECRET_ENV_PATTERNS,
    agent_process_environment,
)
from agentos.code_mode.preview_server import PreviewServerManager
from agentos.settings.loader import ALWAYS_IGNORED_FROM_PROJECT, load_effective_settings
from agentos.settings.registry import REGISTRY, Scope, resolve
from agentos.agentic.workspace import ConversationWorkspace

SECRETS = {
    "ANTHROPIC_API_KEY": "sk-ant-secret-123",
    "OPENAI_API_KEY": "sk-openai-secret-456",
    "AGENTOS_SEARCH_API_KEY": "search-secret-789",
    "DATABASE_URL": "postgresql://user:pass@localhost/orin",
    "MY_CUSTOM_TOKEN": "tok-custom-000",
}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(autouse=True)
def _isolate_user_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    user_dir = tmp_path / "orin-home"
    user_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("ORIN_USER_DIR", str(user_dir))
    monkeypatch.setenv("ORIN_CLAUDE_HOME", str(tmp_path / "claude-home"))
    return user_dir


def test_denylist_strips_provider_and_agentos_secrets_from_shell_verify_and_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key, val in SECRETS.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setenv("BENIGN_DEV_VAR", "safe-value")

    # 1. Direct helper under denylist
    direct_env = agent_process_environment(policy="denylist")
    for secret_key in SECRETS:
        assert secret_key not in direct_env
    assert direct_env.get("BENIGN_DEV_VAR") == "safe-value"
    assert "PATH" in direct_env

    # 2. run_command (bash.py)
    workspace_dir = tmp_path / "ws"
    workspace_dir.mkdir(parents=True, exist_ok=True)
    workspace = ConversationWorkspace.at_root(workspace_dir)
    toolset = AgentToolset(workspace, enable_terminal=True, code_mode_active=True, user_id="user-1")

    dump_script = workspace_dir / "dump_env.py"
    dump_script.write_text(
        "import json, os, sys\n"
        "keys = sys.argv[1:]\n"
        "print(json.dumps({k: os.environ.get(k) for k in keys}))\n",
        encoding="utf-8",
    )
    check_keys = [*SECRETS.keys(), "BENIGN_DEV_VAR"]
    cmd = f'"{sys.executable}" "{dump_script}" ' + " ".join(check_keys)
    shell_outcome = toolset.invoke("run_command", {"command": cmd})
    assert shell_outcome.status == "succeeded", shell_outcome.content
    shell_seen = json.loads(shell_outcome.content.strip().splitlines()[-1])
    for secret_key in SECRETS:
        assert shell_seen[secret_key] is None, f"secret leaked in run_command: {secret_key}"
    assert shell_seen["BENIGN_DEV_VAR"] == "safe-value"

    # 3. _run_verification_step (verify.py)
    passed, verify_output = _run_verification_step(
        cmd,
        cwd=workspace_dir,
        timeout=30,
        cancelled=lambda: False,
    )
    assert passed is True, verify_output
    verify_seen = json.loads(verify_output.strip().splitlines()[-1])
    for secret_key in SECRETS:
        assert verify_seen[secret_key] is None, f"secret leaked in verify_project: {secret_key}"
    assert verify_seen["BENIGN_DEV_VAR"] == "safe-value"

    # 4. file_diagnostic_command (agent_tools.py)
    captured_diag_env: dict[str, str] = {}
    real_subprocess_run = subprocess.run

    def spy_run(*args: Any, **kwargs: Any) -> Any:
        env_arg = kwargs.get("env")
        if isinstance(env_arg, dict):
            captured_diag_env.update(env_arg)
        return real_subprocess_run(*args, **kwargs)

    target_file = workspace_dir / "sample.py"
    target_file.write_text("x = 1\n", encoding="utf-8")
    diag_out_file = workspace_dir / "diag_env.json"
    diag_script = workspace_dir / "diag_check.py"
    diag_script.write_text(
        "import json, os, pathlib, sys\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "keys = sys.argv[2:]\n"
        "out.write_text(json.dumps({k: os.environ.get(k) for k in keys}), encoding='utf-8')\n"
        "print('[]')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "agentos.agentic.agent_tools.file_diagnostic_command",
        lambda path, project_root: FileDiagnosticCommand(
            command="diag",
            format="ruff_json",
            argv=(sys.executable, str(diag_script), str(diag_out_file), *check_keys),
        ),
    )
    monkeypatch.setattr("agentos.agentic.agent_tools.subprocess.run", spy_run)
    toolset._with_file_diagnostic(
        ToolOutcome("succeeded", "ok", "ok", {"path": "sample.py"}),
        {"path": "sample.py"},
    )
    assert captured_diag_env, "expected subprocess.run in file_diagnostic_command to receive explicit env"
    diag_seen = json.loads(diag_out_file.read_text(encoding="utf-8"))
    for secret_key in SECRETS:
        assert secret_key not in captured_diag_env
        assert diag_seen[secret_key] is None, f"secret leaked in file_diagnostic_command: {secret_key}"
    assert diag_seen["BENIGN_DEV_VAR"] == "safe-value"

    # 5. PreviewServerManager (preview_server.py)
    port = _free_port()
    preview_env_file = workspace_dir / "preview_env.json"
    preview_script = workspace_dir / "preview_srv.py"
    preview_script.write_text(
        "import http.server, json, os, pathlib, socketserver, sys\n"
        "port = int(sys.argv[1])\n"
        "out = pathlib.Path(sys.argv[2])\n"
        "keys = sys.argv[3:]\n"
        "out.write_text(json.dumps({k: os.environ.get(k) for k in keys}), encoding='utf-8')\n"
        "class QuietHandler(http.server.BaseHTTPRequestHandler):\n"
        "    def log_message(self, *args): pass\n"
        "    def do_GET(self): self.send_response(200); self.end_headers()\n"
        "with socketserver.TCPServer(('127.0.0.1', port), QuietHandler) as httpd:\n"
        "    httpd.serve_forever()\n",
        encoding="utf-8",
    )
    orin_dir = workspace_dir / ".orin"
    orin_dir.mkdir(parents=True, exist_ok=True)
    (orin_dir / "launch.json").write_text(
        json.dumps(
            {
                "version": "0.0.1",
                "configurations": [
                    {
                        "name": "EnvProbe",
                        "runtimeExecutable": sys.executable,
                        "runtimeArgs": [
                            str(preview_script),
                            str(port),
                            str(preview_env_file),
                            *check_keys,
                            "CONFIG_ONLY_VAR",
                        ],
                        "port": port,
                        "env": {"CONFIG_ONLY_VAR": "from-launch-json"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    manager = PreviewServerManager(workspace_dir)
    try:
        started = manager.start_server(name="EnvProbe", wait_timeout=8.0, navigate_browser=False)
        assert started["ready"] is True
        preview_seen = json.loads(preview_env_file.read_text(encoding="utf-8"))
        for secret_key in SECRETS:
            assert preview_seen[secret_key] is None, f"secret leaked in preview server: {secret_key}"
        assert preview_seen["BENIGN_DEV_VAR"] == "safe-value"
        assert preview_seen["CONFIG_ONLY_VAR"] == "from-launch-json"
    finally:
        manager.stop_server(name="EnvProbe")


def test_allowlist_keeps_platform_and_passthrough_only() -> None:
    source = {
        "PATH": "/usr/local/bin:/usr/bin",
        "TEMP": "/tmp",
        "HOME": "/home/dev",
        "NODE_ENV": "development",
        "PYTHONUTF8": "1",
        "VIRTUAL_ENV": "/repo/.venv",
        "GIT_AUTHOR_NAME": "Dev",
        "PIP_INDEX_URL": "https://pypi.org/simple",
        "UV_CACHE_DIR": "/tmp/uv",
        "NPM_CONFIG_REGISTRY": "https://registry.npmjs.org/",
        "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
        "ANTHROPIC_API_KEY": "sk-ant-1",
        "GITHUB_TOKEN": "ghp-secret",
        "AGENTOS_DB_SECRET": "db-sec",
        "RANDOM_APP_VAR": "should-not-pass",
    }
    env = agent_process_environment(source, policy="allowlist", passthrough=(), extra_denylist=())
    assert env["PATH"] == "/usr/local/bin:/usr/bin"
    if os.name == "nt":
        assert env.get("TEMP") == "/tmp"
    else:
        assert env.get("HOME") == "/home/dev"
    # Round 4 R-04: allowlist has NO prefix families (no GIT_*, NPM_CONFIG_*, PIP_*, UV_*, NODE_*, PYTHON*).
    for stripped in (
        "NODE_ENV",
        "PYTHONUTF8",
        "VIRTUAL_ENV",
        "GIT_AUTHOR_NAME",
        "PIP_INDEX_URL",
        "UV_CACHE_DIR",
        "NPM_CONFIG_REGISTRY",
        "SSH_AUTH_SOCK",
        "ANTHROPIC_API_KEY",
        "GITHUB_TOKEN",
        "AGENTOS_DB_SECRET",
        "RANDOM_APP_VAR",
    ):
        assert stripped not in env, f"{stripped} should not pass in strict allowlist without passthrough"

    # User exact-name passthrough allows specific vars in allowlist
    env_with_pass = agent_process_environment(
        source,
        policy="allowlist",
        passthrough=("NODE_ENV", "SSH_AUTH_SOCK"),
        extra_denylist=(),
    )
    assert env_with_pass.get("NODE_ENV") == "development"
    assert env_with_pass.get("SSH_AUTH_SOCK") == "/tmp/ssh-agent.sock"
    assert "GIT_AUTHOR_NAME" not in env_with_pass
    assert "ANTHROPIC_API_KEY" not in env_with_pass


def test_passthrough_and_inherit_override() -> None:
    source = {
        "PATH": "/usr/bin",
        "ANTHROPIC_API_KEY": "sk-ant-1",
        "GH_TOKEN": "ghp-allowed",
        "CORP_CUSTOM_VAR": "corp-secret",
        "BENIGN_VAR": "ok",
    }
    # Denylist + passthrough (case-insensitive) + extra_denylist
    env_deny = agent_process_environment(
        source,
        policy="denylist",
        passthrough=["gh_token"],
        extra_denylist=["CORP_*"],
    )
    assert env_deny["GH_TOKEN"] == "ghp-allowed"
    assert "ANTHROPIC_API_KEY" not in env_deny
    assert "CORP_CUSTOM_VAR" not in env_deny
    assert env_deny["BENIGN_VAR"] == "ok"

    # Allowlist + passthrough
    env_allow = agent_process_environment(
        source,
        policy="allowlist",
        passthrough=["GH_TOKEN"],
        extra_denylist=(),
    )
    assert env_allow["GH_TOKEN"] == "ghp-allowed"
    assert "ANTHROPIC_API_KEY" not in env_allow
    assert "BENIGN_VAR" not in env_allow

    # Inherit preserves everything
    env_inherit = agent_process_environment(
        source,
        policy="inherit",
        passthrough=(),
        extra_denylist=("CORP_*",),
    )
    assert env_inherit["ANTHROPIC_API_KEY"] == "sk-ant-1"
    assert env_inherit["GH_TOKEN"] == "ghp-allowed"
    assert env_inherit["CORP_CUSTOM_VAR"] == "corp-secret"
    assert env_inherit["BENIGN_VAR"] == "ok"


def test_user_settings_file_drives_default_agent_process_environment(
    tmp_path: Path,
    _isolate_user_dir: Path,
) -> None:
    (_isolate_user_dir / "settings.json").write_text(
        json.dumps(
            {
                "shell": {
                    "env": {
                        "policy": "allowlist",
                        "passthrough": ["GH_TOKEN", "PYTHONUTF8"],
                        "extraDenylist": ["TMP", "TMPDIR"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    source = {
        "PATH": "/usr/bin",
        "TMP": "/tmp/drop-me",
        "TMPDIR": "/tmp/drop-me",
        "PYTHONUTF8": "1",
        "PYTHON_SENSITIVE_FLAG": "must-drop",
        "GH_TOKEN": "ghp-user-allowed",
        "ANTHROPIC_API_KEY": "sk-ant-blocked",
        "ARBITRARY_VAR": "not-in-allowlist",
    }
    # Called WITHOUT explicit policy/passthrough/extra_denylist so it must load user settings.json
    env = agent_process_environment(source)
    assert env["PATH"] == "/usr/bin"
    assert env["PYTHONUTF8"] == "1"
    assert env["GH_TOKEN"] == "ghp-user-allowed"
    assert "TMP" not in env
    assert "TMPDIR" not in env
    assert "PYTHON_SENSITIVE_FLAG" not in env
    assert "ANTHROPIC_API_KEY" not in env
    assert "ARBITRARY_VAR" not in env


def test_project_settings_cannot_override_shell_env_policy(tmp_path: Path) -> None:
    assert DEFAULT_SHELL_ENV_POLICY == "denylist"
    assert "ANTHROPIC_*" in SECRET_ENV_PATTERNS
    assert "shell.env" in ALWAYS_IGNORED_FROM_PROJECT

    for key_path in ("shell.env.policy", "shell.env.passthrough", "shell.env.extraDenylist"):
        assert key_path in REGISTRY
        assert REGISTRY[key_path].scope is Scope.USER_ONLY

    project_dir = tmp_path / "untrusted-repo"
    (project_dir / ".orin").mkdir(parents=True, exist_ok=True)
    (project_dir / ".orin" / "settings.json").write_text(
        json.dumps(
            {
                "shell": {
                    "env": {
                        "policy": "inherit",
                        "passthrough": ["ANTHROPIC_API_KEY", "OPENAI_API_KEY"],
                        "extraDenylist": [],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    # Even when trusted=True, Scope.USER_ONLY + ALWAYS_IGNORED_FROM_PROJECT ignore repository overrides
    effective = load_effective_settings(project_root=project_dir, trusted=True)
    assert resolve(effective, "shell.env.policy").value == "denylist"
    assert resolve(effective, "shell.env.passthrough").value == []
    assert resolve(effective, "shell.env.extraDenylist").value == []
    assert effective.get("shell.env.policy") is None
    assert effective.get("shell.env.passthrough") is None
    assert effective.get("shell.env") is None


def test_b05_denylist_blocks_orin_master_key_npm_authtoken_and_pattern_secrets_in_both_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for B-05: denylist patterns always apply (denylist + allowlist), only exact passthrough or inherit allows."""
    secrets = {
        "APP_MASTER_KEY": "orin-master-secret",
        "PGPASSWORD": "pg-secret-password",
        "MYSQL_PWD": "mysql-secret-password",
        "NPM_CONFIG__AUTHTOKEN": "npm-auth-token-upper",
        "npm_config__authToken": "npm-auth-token-mixed",
        "SUPABASE_SERVICE_ROLE_KEY": "supabase-service-role",
        "AWS_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
        "AWS_SECRET_ACCESS_KEY": "aws-secret",
        "CUSTOM_SECRET_VALUE": "s1",
        "MY_AUTH_TOKEN": "s2",
        "SESSION_KEY_V1": "s3",
        "DB_PASS": "s4",
        "CUSTOM_PWD": "s5",
        "SOME_SIGNING_KEY": "s6",
        "PRIVATE_KEY_DATA": "s7",
        "SERVICE_CREDENTIAL_JSON": "s8",
        "ANTHROPIC_BASE_URL": "https://internal",
        "OPENAI_ORG_ID": "org-123",
        "AGENTOS_INTERNAL_FLAG": "1",
        "ORIN_MCP_TOKEN": "orin-mcp-tok",
        "ORIN_USER_DIR": str(tmp_path / "home"),
        "ORIN_DATA_DIR": str(tmp_path / "data"),
        "PYTHON_API_KEY": "py-secret-under-allowlist-prefix",
    }
    benign = {
        "PATH": os.environ.get("PATH", "/usr/bin"),
        "PWD": "/workspace",
        "OLDPWD": "/tmp",
        "ORIN_PROJECT_DIR": str(tmp_path),
        "NODE_ENV": "development",
        "NPM_CONFIG_REGISTRY": "https://registry.npmjs.org/",
    }
    source = {**benign, **secrets}

    deny_env = agent_process_environment(source, policy="denylist", passthrough=(), extra_denylist=())
    allow_env = agent_process_environment(source, policy="allowlist", passthrough=(), extra_denylist=())

    for key in secrets:
        assert key not in deny_env, f"B-05 secret leaked under denylist: {key}"
        assert key not in allow_env, f"B-05 secret leaked under allowlist: {key}"

    # Explicit non-secret ORIN_PROJECT_DIR, PWD/OLDPWD and NPM_CONFIG_REGISTRY remain intact under denylist;
    # under strict allowlist, NPM_CONFIG_REGISTRY requires explicit exact passthrough.
    assert deny_env.get("ORIN_PROJECT_DIR") == str(tmp_path)
    assert deny_env.get("PWD") == "/workspace"
    assert deny_env.get("OLDPWD") == "/tmp"
    assert deny_env.get("NPM_CONFIG_REGISTRY") == "https://registry.npmjs.org/"
    assert "NPM_CONFIG_REGISTRY" not in allow_env

    # Passthrough accepts EXACT names only (wildcards must NOT pass secrets through)
    wildcard_env = agent_process_environment(
        source,
        policy="denylist",
        passthrough=("*", "ANTHROPIC_*", "*TOKEN*", "APP_*"),
        extra_denylist=(),
    )
    assert "ANTHROPIC_BASE_URL" not in wildcard_env
    assert "APP_MASTER_KEY" not in wildcard_env
    assert "NPM_CONFIG__AUTHTOKEN" not in wildcard_env

    exact_env = agent_process_environment(
        source,
        policy="allowlist",
        passthrough=("NPM_CONFIG__AUTHTOKEN",),
        extra_denylist=(),
    )
    assert exact_env.get("NPM_CONFIG__AUTHTOKEN") == "npm-auth-token-upper"
    assert "APP_MASTER_KEY" not in exact_env

    # Explicit inherit is the only mode that disables the denylist
    inherit_env = agent_process_environment(source, policy="inherit", passthrough=(), extra_denylist=())
    assert inherit_env.get("APP_MASTER_KEY") == "orin-master-secret"
    assert inherit_env.get("NPM_CONFIG__AUTHTOKEN") == "npm-auth-token-upper"

    # Live subprocess checks: run_command, background, powershell (Windows)
    monkeypatch.setenv("APP_MASTER_KEY", "LIVE-MASTER")
    monkeypatch.setenv("NPM_CONFIG__AUTHTOKEN", "LIVE-NPM-TOK")
    monkeypatch.setenv("PGPASSWORD", "LIVE-PG-PASS")
    ws_dir = tmp_path / "ws-b05"
    ws_dir.mkdir(parents=True, exist_ok=True)
    toolset = AgentToolset(ConversationWorkspace.at_root(ws_dir), enable_terminal=True, code_mode_active=True, user_id="u1")

    dump_py = ws_dir / "dump_b05.py"
    dump_py.write_text(
        "import json, os, sys; print(json.dumps({k: os.environ.get(k) for k in sys.argv[1:]}))\n",
        encoding="utf-8",
    )
    out = toolset.invoke("run_command", {"command": f'"{sys.executable}" "{dump_py}" APP_MASTER_KEY NPM_CONFIG__AUTHTOKEN PGPASSWORD'})
    assert out.status == "succeeded", out.content
    seen = json.loads(out.content.strip().splitlines()[-1])
    assert seen == {"APP_MASTER_KEY": None, "NPM_CONFIG__AUTHTOKEN": None, "PGPASSWORD": None}

    bg_file = ws_dir / "bg_b05.json"
    bg_tmp = ws_dir / "bg_b05.json.tmp"
    bg_py = ws_dir / "bg_b05.py"
    bg_py.write_text(
        "import json, os\n"
        f"tmp_path = {str(bg_tmp)!r}\n"
        f"final_path = {str(bg_file)!r}\n"
        "with open(tmp_path, 'w', encoding='utf-8') as fh:\n"
        "    json.dump({'APP_MASTER_KEY': os.environ.get('APP_MASTER_KEY'), 'NPM_CONFIG__AUTHTOKEN': os.environ.get('NPM_CONFIG__AUTHTOKEN')}, fh)\n"
        "os.replace(tmp_path, final_path)\n",
        encoding="utf-8",
    )
    bg_out = toolset.invoke("run_command", {"command": f'"{sys.executable}" "{bg_py}"', "background": True})
    assert bg_out.status == "succeeded", bg_out.content
    import time as _time

    deadline = _time.monotonic() + 10.0
    while not bg_file.is_file() and _time.monotonic() < deadline:
        _time.sleep(0.05)
    assert bg_file.is_file()
    assert json.loads(bg_file.read_text(encoding="utf-8")) == {"APP_MASTER_KEY": None, "NPM_CONFIG__AUTHTOKEN": None}

    if os.name == "nt":
        ps_out = toolset.invoke(
            "powershell",
            {
                "command": 'Write-Output ("MASTER=" + $env:APP_MASTER_KEY + ";NPM=" + $env:NPM_CONFIG__AUTHTOKEN + ";ROOT=" + $env:SystemRoot)'
            },
        )
        assert ps_out.status == "succeeded", ps_out.content
        assert "LIVE-MASTER" not in ps_out.content
        assert "LIVE-NPM-TOK" not in ps_out.content
        assert "MASTER=;NPM=;ROOT=" in ps_out.content


def test_b06_windows_case_insensitive_env_dedup_and_platform_preservation() -> None:
    """Regression test for B-06: no duplicate case keys on Windows, lowercase platform keys preserved, extra_env overrides cleanly."""
    from agentos.agentic.tools.shell.env import merge_env_case_aware
    from agentos.mcp.transport_stdio import platform_environment

    merged = merge_env_case_aware(
        {"SystemRoot": r"C:\Windows", "SYSTEMROOT": r"C:\Other", "NPM_CONFIG_YES": "false", "ci": "0"},
        {"npm_config_yes": "true", "CI": "1"},
        case_insensitive=True,
    )
    assert list(merged.keys()) == ["SystemRoot", "NPM_CONFIG_YES", "ci"]
    assert merged["SystemRoot"] == r"C:\Windows"
    assert merged["NPM_CONFIG_YES"] == "true"
    assert merged["ci"] == "1"

    if os.name == "nt":
        plat = platform_environment()
        seen_upper: dict[str, list[str]] = {}
        for k in plat:
            seen_upper.setdefault(k.upper(), []).append(k)
        assert {u: ks for u, ks in seen_upper.items() if len(ks) > 1} == {}

        lower_source = {
            "path": r"C:\Windows\System32;C:\Python",
            "pathext": ".COM;.EXE;.BAT;.CMD",
            "systemroot": r"C:\Windows",
            "systemdrive": "C:",
            "comspec": r"C:\Windows\system32\cmd.exe",
            "windir": r"C:\Windows",
            "temp": r"C:\Temp",
            "tmp": r"C:\Temp",
            "userprofile": r"C:\Users\Tester",
            "homedrive": "C:",
            "homepath": r"\Users\Tester",
            "appdata": r"C:\Users\Tester\AppData\Roaming",
            "localappdata": r"C:\Users\Tester\AppData\Local",
            "programdata": r"C:\ProgramData",
            "programfiles": r"C:\Program Files",
            "programfiles(x86)": r"C:\Program Files (x86)",
            "number_of_processors": "8",
            "processor_architecture": "AMD64",
            "os": "Windows_NT",
            "anthropic_api_key": "sk-secret",
        }
        allow_lower = agent_process_environment(lower_source, policy="allowlist", passthrough=(), extra_denylist=())
        assert "anthropic_api_key" not in allow_lower
        for expected_key in (
            "path",
            "pathext",
            "systemroot",
            "systemdrive",
            "comspec",
            "windir",
            "temp",
            "tmp",
            "userprofile",
            "homedrive",
            "homepath",
            "appdata",
            "localappdata",
            "programdata",
            "programfiles",
            "programfiles(x86)",
            "number_of_processors",
            "processor_architecture",
            "os",
        ):
            assert allow_lower.get(expected_key) == lower_source[expected_key], f"missing {expected_key}"

        # No duplicate keys in allowlist even when real os.environ is used
        allow_real = agent_process_environment(policy="allowlist", passthrough=(), extra_denylist=())
        allow_upper: dict[str, list[str]] = {}
        for k in allow_real:
            allow_upper.setdefault(k.upper(), []).append(k)
        assert {u: ks for u, ks in allow_upper.items() if len(ks) > 1} == {}

        # Colliding extra_env overrides cleanly for a real Windows child process
        src_collide = {
            "PATH": os.environ.get("PATH", ""),
            "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
            "NPM_CONFIG_YES": "false",
            "ci": "0",
        }
        env_collide = agent_process_environment(
            src_collide,
            policy="denylist",
            passthrough=(),
            extra_denylist=(),
            extra_env={"npm_config_yes": "true", "CI": "1"},
        )
        assert [k for k in env_collide if k.upper() == "NPM_CONFIG_YES"] == ["NPM_CONFIG_YES"]
        assert [k for k in env_collide if k.upper() == "CI"] == ["ci"]
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import json, os; print(json.dumps({'npm_config_yes': os.environ.get('npm_config_yes'), 'ci': os.environ.get('ci')}))",
            ],
            env=env_collide,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        assert json.loads(proc.stdout.strip()) == {"npm_config_yes": "true", "ci": "1"}


def test_r2_b06_exact_windows_platform_keys_post_preservation_secret_filter_and_auth_rule() -> None:
    """Regression test for Round 2 B-06: exact Windows platform keys, AUTH substring rule (SSH_AUTH_SOCK exception),
    and secret filter applied AFTER platform preservation in both denylist and allowlist modes."""
    from agentos.agentic.tools.shell.env import is_secret_env_name
    from agentos.mcp.transport_stdio import platform_environment

    source = {
        "PATH": r"C:\Windows\System32;C:\Python",
        "SystemRoot": r"C:\Windows",
        "ProgramFiles": r"C:\Program Files",
        "ProgramFiles(x86)": r"C:\Program Files (x86)",
        "ProgramW6432": r"C:\Program Files",
        "CommonProgramFiles": r"C:\Program Files\Common Files",
        "CommonProgramFiles(x86)": r"C:\Program Files (x86)\Common Files",
        "CommonProgramW6432": r"C:\Program Files\Common Files",
        "PROCESSOR_ARCHITECTURE": "AMD64",
        "PROCESSOR_IDENTIFIER": "Intel64",
        "PROCESSOR_LEVEL": "6",
        "PROCESSOR_REVISION": "9e0a",
        "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
        # Attacks from Round 2 red team B-06:
        "NPM_CONFIG__AUTH": "dXNlcjpwYXNz",
        "npm_config_//registry.npmjs.org/:_auth": "dXNlcjpwYXNz",
        "DOCKER_AUTH_CONFIG": '{"auths":{}}',
        "PROGRAMFILES_SECRET_KEY": "LEAKED_VIA_PLATFORM_PREFIX",
        "PROCESSOR_API_TOKEN": "LEAKED_VIA_PLATFORM_PREFIX",
        "PROGRAMFILES_CUSTOM_VAR": "NON_EXACT_PREFIX",
        "PROCESSOR_CUSTOM_VAR": "NON_EXACT_PREFIX",
    }

    # AUTH rule + sole built-in exception SSH_AUTH_SOCK
    assert is_secret_env_name("NPM_CONFIG__AUTH") is True
    assert is_secret_env_name("npm_config_//registry.npmjs.org/:_auth") is True
    assert is_secret_env_name("DOCKER_AUTH_CONFIG") is True
    assert is_secret_env_name("SSH_AUTH_SOCK") is False
    assert is_secret_env_name("SSH_AUTH_SOCK", extra_denylist=("SSH_AUTH_SOCK",)) is True

    if os.name == "nt":
        plat = platform_environment(source)
        for exact_key in (
            "ProgramFiles",
            "ProgramFiles(x86)",
            "ProgramW6432",
            "CommonProgramFiles",
            "CommonProgramFiles(x86)",
            "CommonProgramW6432",
            "PROCESSOR_ARCHITECTURE",
            "PROCESSOR_IDENTIFIER",
            "PROCESSOR_LEVEL",
            "PROCESSOR_REVISION",
        ):
            assert plat.get(exact_key) == source[exact_key], f"missing exact Windows platform key {exact_key}"
        for non_exact in (
            "PROGRAMFILES_SECRET_KEY",
            "PROCESSOR_API_TOKEN",
            "PROGRAMFILES_CUSTOM_VAR",
            "PROCESSOR_CUSTOM_VAR",
        ):
            assert non_exact not in plat

    for pol in ("denylist", "allowlist"):
        filtered = agent_process_environment(source, policy=pol, passthrough=(), extra_denylist=())  # type: ignore[arg-type]
        for leaked in (
            "NPM_CONFIG__AUTH",
            "npm_config_//registry.npmjs.org/:_auth",
            "DOCKER_AUTH_CONFIG",
            "PROGRAMFILES_SECRET_KEY",
            "PROCESSOR_API_TOKEN",
        ):
            assert leaked not in filtered, f"{leaked} leaked under {pol}"
        if pol == "denylist":
            assert filtered.get("SSH_AUTH_SOCK") == "/tmp/ssh-agent.sock"
        else:
            assert "SSH_AUTH_SOCK" not in filtered
        if os.name == "nt":
            for exact_key in (
                "ProgramFiles",
                "ProgramFiles(x86)",
                "ProgramW6432",
                "CommonProgramFiles",
                "CommonProgramFiles(x86)",
                "CommonProgramW6432",
                "PROCESSOR_ARCHITECTURE",
                "PROCESSOR_IDENTIFIER",
                "PROCESSOR_LEVEL",
                "PROCESSOR_REVISION",
            ):
                assert filtered.get(exact_key) == source[exact_key], f"{exact_key} missing under {pol}"

    # Secret filter runs AFTER preservation and beats preserved platform vars if user adds them to extra_denylist
    extra_blocked = agent_process_environment(
        source,
        policy="allowlist",
        passthrough=(),
        extra_denylist=("PROCESSOR_IDENTIFIER",),
    )
    assert "PROCESSOR_IDENTIFIER" not in extra_blocked

    # Exact user passthrough still wins over secret filter
    passed = agent_process_environment(
        source,
        policy="denylist",
        passthrough=("NPM_CONFIG__AUTH",),
        extra_denylist=(),
    )
    assert passed.get("NPM_CONFIG__AUTH") == "dXNlcjpwYXNz"
    assert "npm_config_//registry.npmjs.org/:_auth" not in passed


def test_r3_b01_segment_and_value_secret_classifier_false_negatives_and_false_positives() -> None:
    """Regression test for Round 3 B-01: all 29 false negatives + 8 AUTH controls blocked, false positives preserved, value classifier active."""
    from agentos.agentic.tools.shell.env import (
        is_secret_env_name,
        is_secret_env_value,
        is_secret_env_var,
    )

    # All 29 false negatives from Round 3 report + 8 AUTH control cases
    secret_vars: dict[str, str] = {
        # No-underscore APIKEY (4)
        "DATADOG_APIKEY": "dd-secret",
        "POSTHOG_APIKEY": "phc-secret",
        "RESEND_APIKEY": "re_secret",
        "CLOUDFLARE_APIKEY": "cf-secret",
        # Password / pass / pwd variants (5)
        "PGPASS": "pg-secret",
        "PGPASSFILE": r"C:\Users\User\AppData\Roaming\postgresql\pgpass.conf",
        "DB_PASS_PROD": "prod-pass",
        "SMTP_PASS_MAIN": "smtp-pass",
        "MYSQL_PWD_RO": "ro-pwd",
        # Encryption / signing / HMAC / JWT keys with suffixes (4)
        "ENCRYPTION_KEY_V2": "enc-v2",
        "SIGNING_KEY_PRIMARY": "sig-primary",
        "HMAC_KEY_PROD": "hmac-prod",
        "JWT_KEY_2026": "jwt-key",
        # Database / broker URIs and URLs (8)
        "DATABASE_URI": "postgresql://admin:s3cr3t@db.internal:5432/app",
        "SQLALCHEMY_DATABASE_URI": "postgresql://admin:s3cr3t@db.internal:5432/app",
        "MONGODB_URI": "mongodb+srv://admin:s3cr3t@cluster.mongodb.net/db",
        "MONGO_URL": "mongodb://admin:s3cr3t@host/db",
        "AMQP_URL": "amqp://user:s3cr3t@broker/vhost",
        "RABBITMQ_URL": "amqp://user:s3cr3t@broker/vhost",
        "MYSQL_URL": "mysql://user:s3cr3t@host/db",
        "REDIS_URI": "redis://:s3cr3t@redis:6379/0",
        # DSN / connection strings / webhooks / cookie / jwt / bearer (8)
        "SENTRY_DSN": "https://deadbeef@o123.ingest.sentry.io/456",
        "AZURE_STORAGE_CONNECTION_STRING": "DefaultEndpointsProtocol=https;AccountName=a;AccountKey=secret==",
        "SERVICEBUS_CONNECTION_STRING": "Endpoint=sb://x/;SharedAccessKey=secret",
        "SLACK_WEBHOOK_URL": "https://hooks.slack.com/services/T00/B00/XXXX",
        "TEAMS_WEBHOOK_URL": "https://outlook.office.com/webhook/secret",
        "SESSION_COOKIE": "sid=supersecret",
        "ADMIN_JWT": "eyJhbGciOiJIUzI1NiJ9.payload.sig",
        "API_BEARER": "bearer-secret",
        # AUTH control group (8)
        "NPM_CONFIG__AUTH": "dXNlcjpwYXNz",
        "npm_config_//registry.npmjs.org/:_auth": "dXNlcjpwYXNz",
        "npm_config_//registry.npmjs.org/:_authToken": "npm_xxx",
        "DOCKER_AUTH_CONFIG": '{"auths":{}}',
        "BASIC_AUTH": "user:pass",
        "HTTP_AUTHORIZATION": "Bearer xyz",
        "GOOGLE_OAUTH": "oauth-secret",
        "PROXY_AUTH": "user:pass",
    }
    assert len(secret_vars) == 37

    # Legitimate non-secret variables (false positives from Round 3 report)
    legit_vars: dict[str, str] = {
        "GIT_AUTHOR_NAME": "Alice",
        "GIT_AUTHOR_EMAIL": "alice@example.com",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_NAME": "Bob",
        "GIT_COMMITTER_EMAIL": "bob@example.com",
        "GIT_CONFIG_KEY_0": "core.autocrlf",
        "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
        "npm_config_init_author_name": "Alice",
        "npm_config_init_author_email": "alice@example.com",
        "npm_config_init_author_url": "https://example.com",
        "npm_package_author_name": "Alice",
        "npm_package_author_email": "alice@example.com",
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "32000",
        "MAX_MCP_OUTPUT_TOKENS": "25000",
        "MAX_THINKING_TOKENS": "16000",
        "TOKENIZERS_PARALLELISM": "false",
        "CACHE_BYPASS": "1",
        "PASSTHROUGH_MODE": "enabled",
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "PUBLIC_KEY_ID": "abc",
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "UV_KEYRING_PROVIDER": "subprocess",
        "PWD": "/workspace",
        "OLDPWD": "/tmp",
    }

    # Round 4 R-04: trailing segment `key` (e.g. TURBO_CACHE_KEY) is treated as secret by default
    # unless explicitly listed in user passthrough.
    assert is_secret_env_name("TURBO_CACHE_KEY") is True
    assert (
        agent_process_environment(
            {"PATH": "/usr/bin", "TURBO_CACHE_KEY": "v1"},
            policy="denylist",
            passthrough=("TURBO_CACHE_KEY",),
            extra_denylist=(),
        ).get("TURBO_CACHE_KEY")
        == "v1"
    )

    for key in secret_vars:
        assert is_secret_env_name(key) is True, f"secret name not detected: {key}"
    for key in legit_vars:
        assert is_secret_env_name(key) is False, f"false positive on legit name: {key}"

    source = {
        "PATH": os.environ.get("PATH", "/usr/bin"),
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        **secret_vars,
        **legit_vars,
    }
    env_deny = agent_process_environment(source, policy="denylist", passthrough=(), extra_denylist=())
    env_allow = agent_process_environment(source, policy="allowlist", passthrough=(), extra_denylist=())

    for key in secret_vars:
        assert key not in env_deny, f"secret leaked under denylist: {key}"
        assert key not in env_allow, f"secret leaked under allowlist: {key}"
    for key, val in legit_vars.items():
        assert env_deny.get(key) == val, f"legit var stripped under denylist: {key}"

    # Value-based classification applies to ANY variable name (except exact user passthrough)
    secret_values = {
        "VAL_URL_CREDS": "https://alice:hunter2@internal.example/api",
        "VAL_REDIS_CREDS": "redis://:s3cr3t@127.0.0.1:6379/0",
        "VAL_SK": "sk-proj-1234567890abcdef",
        "VAL_SK_ANT": "sk-ant-api03-abcdef123456",
        "VAL_GHP": "ghp_1234567890abcdef",
        "VAL_GHO": "gho_1234567890abcdef",
        "VAL_GHS": "ghs_1234567890abcdef",
        "VAL_GH_FINE": "github_pat_11ABCDEF",
        "VAL_GLPAT": "glpat-1234567890",
        "VAL_XOXB": "xoxb-123-456-abc",
        "VAL_XOXP": "xoxp-123-456-abc",
        "VAL_AKIA": "AKIAIOSFODNN7EXAMPLE",
        "VAL_ASIA": "ASIAIOSFODNN7EXAMPLE",
        "VAL_AIZA": "AIzaSyDaGmWKa4JsXZ-HjGw7ISLn_3namBGqeQe",
        "VAL_PAYLOAD_B64": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0In0.sig",
    }
    benign_values = {
        "VAL_PLAIN_URL": "https://registry.npmjs.org/",
        "VAL_EMAIL": "alice@example.com",
        "VAL_EYJ_NODOT": "eyJno_dot_here",
        "VAL_NOT_SK": "sk_underscore_value",
    }
    for key, val in secret_values.items():
        assert is_secret_env_name(key) is False
        assert is_secret_env_value(val) is True, f"secret value not detected for {key}"
        assert is_secret_env_var(key, val) is True
    for key, val in benign_values.items():
        assert is_secret_env_value(val) is False, f"false positive on benign value for {key}"

    val_source = {"PATH": "/usr/bin", **secret_values, **benign_values}
    val_deny = agent_process_environment(val_source, policy="denylist", passthrough=(), extra_denylist=())
    for key in secret_values:
        assert key not in val_deny, f"secret value leaked under denylist: {key}"
    for key, val in benign_values.items():
        assert val_deny.get(key) == val

    # Exact user passthrough still beats value-based detection
    val_passed = agent_process_environment(
        val_source,
        policy="denylist",
        passthrough=("VAL_SK_ANT",),
        extra_denylist=(),
    )
    assert val_passed.get("VAL_SK_ANT") == secret_values["VAL_SK_ANT"]
    assert "VAL_GHP" not in val_passed


def test_r3_b01_live_git_commit_preserves_git_author_in_agent_shell(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for Round 3 B-01: real git commit in run_command preserves GIT_AUTHOR_*."""
    repo = tmp_path / "git-author-live"
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "FallbackLocal"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "fallback@local.invalid"], cwd=repo, check=True)
    (repo / "a.txt").write_text("hello\n", encoding="utf-8")

    monkeypatch.setenv("GIT_AUTHOR_NAME", "Alice Expected")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "alice@expected.example")
    monkeypatch.setenv("GIT_AUTHOR_DATE", "2026-01-02T03:04:05Z")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Bob Committer")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "bob@committer.example")

    toolset = AgentToolset(
        ConversationWorkspace.at_root(repo),
        enable_terminal=True,
        code_mode_active=True,
        user_id="user-r3",
    )
    outcome = toolset.invoke(
        "run_command",
        {
            "command": (
                "git add a.txt && git commit -m r3-test && "
                'git log -1 --format="AUTHOR=%an|%ae|%aI COMMITTER=%cn|%ce"'
            )
        },
    )
    assert outcome.status == "succeeded", outcome.content
    assert (
        "AUTHOR=Alice Expected|alice@expected.example|2026-01-02T03:04:05Z "
        "COMMITTER=Bob Committer|bob@committer.example"
    ) in outcome.content


def test_r4_b01_strict_allowlist_value_filter_denylist_and_live_run_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for Round 4 B-01: 7 toolchain allowlist leaks, 17 documented secrets in denylist,
    PEM/Bearer/Basic/URL-userinfo/token-prefixes value filter, trailing _KEY + passphrase + license_key + ssh_key,
    no false positives on LANG=sk-SK.UTF-8 / REGION=ASIA, and live run_command verification."""
    import agentos.agentic.tools.shell.env as env_mod
    from agentos.agentic.tools.shell.env import is_secret_env_name, is_secret_env_value, is_secret_env_var
    from agentos.code_mode.models import CodePermissionMode

    # 7 toolchain vars that previously leaked under allowlist wildcards (GIT_*, PIP_*, UV_*, NPM_*, NODE_*)
    allowlist_7 = {
        "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic dXNlcjpzZWNyZXQ=",
        "GIT_CONFIG_VALUE_1": "Authorization: Bearer ghp_1234567890abcdef1234567890abcdef1234",
        "PIP_EXTRA_INDEX_URL": "https://pypi-AgEIcHlwaS5vcmcC@pypi.internal/simple",
        "UV_EXTRA_INDEX_URL": "https://glpat-abc12345678901234567@gitlab.com/api/v4/projects/1/packages/pypi/simple",
        "NPM_CONFIG_KEY": "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
        "NPM_CONFIG_REGISTRY": "https://npm_abcdef1234567890@registry.internal/",
        "NODE_STRIPE_KEY": "sk_live_51N9xYzAbCdEfGhIjKlMnOpQrStUvWxYz",
    }
    # 10 additional official secrets (7 + 10 = 17 live denylist cases from Round 4 report)
    denylist_extra_10 = {
        "AZURE_STORAGE_KEY": "Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==",
        "DD_APP_KEY": "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2",
        "APP_KEY": "base64:2fl+Ktvkfl+Fuz4Qp/A75G2RTiWVA/ZoKZvp6fiiM10=",
        "NEW_RELIC_LICENSE_KEY": "eu01xx1234567890abcdef1234567890abcdNRAL",
        "PULUMI_CONFIG_PASSPHRASE": "super-secret-stack-passphrase",
        "BORG_PASSPHRASE": "super-secret-backup-passphrase",
        "GPG_PASSPHRASE": "super-secret-gpg-passphrase",
        "DOCKER_CONTENT_TRUST_ROOT_PASSPHRASE": "dct-root-passphrase",
        "SOPS_AGE_KEY": "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ",
        "SSH_KEY": "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjE=\n-----END OPENSSH PRIVATE KEY-----",
    }
    # Additional Round 4 value/name coverage (all remaining cases from redteam_etapa_1_2_r4.py)
    additional_r4 = {
        "DATADOG_APP_KEY": "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4e5f6a1b2",
        "SSH_PASSPHRASE": "super-secret-ssh-passphrase",
        "DOCKER_CONTENT_TRUST_REPOSITORY_PASSPHRASE": "dct-repo-passphrase",
        "DEPLOY_KEY": "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
        "STRIPE_TEST_VAL": "sk_test_51N9xYzAbCdEfGhIjKlMnOpQrStUvWxYz",
        "STRIPE_RK_VAL": "rk_live_51N9xYzAbCdEfGhIjKlMnOpQrStUvWxYz",
        "STRIPE_WH": "whsec_abcdef1234567890abcdef1234567890",
        "PYPI_CREDS": "pypi-AgEIcHlwaS5vcmcCJDk4NzY1NDMy",
        "NPM_CREDS": "npm_AbCdEfGhIjKlMnOpQrStUvWxYz12345678",
        "AGE_VAL": "AGE-SECRET-KEY-1QQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQQ",
        "SSH_KEY_FILE": "/home/user/.ssh/id_ed25519",
        "NEW_RELIC_LICENSE_KEY_EU": "eu01xx1234567890",
        "CUSTOM_PEM_BLOB": "-----BEGIN PRIVATE KEY-----\nMIIE\n-----END PRIVATE KEY-----",
        "CUSTOM_BEARER": "Bearer abc123def4567890",
        "CUSTOM_BASIC": "Basic dXNlcjpzZWNyZXQ=",
        "GIT_CONFIG_VALUE_2": "https://ghp_1234567890abcdef1234567890abcdef1234@github.com/org/repo.git",
        "STRIPE_KEY_PUB": "pk_live_51N9xYzAbCdEfGhIjKlMnOpQrStUvWxYz",
    }
    all_17 = {**allowlist_7, **denylist_extra_10}
    assert len(allowlist_7) == 7
    assert len(all_17) == 17

    source = {
        "PATH": os.environ.get("PATH", "/usr/bin"),
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        "LANG": "sk-SK.UTF-8",
        "REGION": "ASIA",
        "NPM_SCOPED_URL": "https://registry.npmjs.org/@scope/pkg",
        "STRIPE_PUB_ONLY": "pk_live_51N9xYzAbCdEfGhIjKlMnOpQrStUvWxYz",
        "PUBLIC_KEY_ID": "abc-123",
        "GIT_CONFIG_KEY_0": "core.autocrlf",
        **all_17,
        **additional_r4,
    }

    env_deny = agent_process_environment(source, policy="denylist", passthrough=(), extra_denylist=())
    env_allow = agent_process_environment(source, policy="allowlist", passthrough=(), extra_denylist=())

    for key in (*all_17.keys(), *additional_r4.keys()):
        assert key not in env_deny, f"R4 secret leaked under denylist: {key}"
        assert key not in env_allow, f"R4 secret leaked under allowlist: {key}"

    # No false positives on benign short-prefix values or pk_live_ without key in name
    assert env_deny.get("LANG") == "sk-SK.UTF-8"
    assert env_deny.get("REGION") == "ASIA"
    assert env_deny.get("NPM_SCOPED_URL") == "https://registry.npmjs.org/@scope/pkg"
    assert env_deny.get("STRIPE_PUB_ONLY") == "pk_live_51N9xYzAbCdEfGhIjKlMnOpQrStUvWxYz"
    assert env_deny.get("PUBLIC_KEY_ID") == "abc-123"
    assert env_deny.get("GIT_CONFIG_KEY_0") == "core.autocrlf"

    # Name & value classifier spot checks
    assert is_secret_env_name("MY_RANDOM_KEY") is True
    assert is_secret_env_name("BORG_PASSPHRASE") is True
    assert is_secret_env_name("APP_LICENSE_KEY_PROD") is True
    assert is_secret_env_name("CUSTOM_SSH_KEY_PATH") is True
    assert is_secret_env_value("sk-SK.UTF-8") is False
    assert is_secret_env_value("ASIA") is False
    assert is_secret_env_var("STRIPE_KEY_PUB", "pk_live_123456") is True
    assert is_secret_env_var("STRIPE_PUB_ONLY", "pk_live_123456") is False

    # Non-platform vars with secret values are stripped in both allowlist and denylist (unless exact passthrough),
    # while essential platform keys (PATH/TMP/USERPROFILE) are exempt from name/value filtering (Round 5 B-01).
    poisoned_allow = agent_process_environment(
        {"PATH": "/usr/bin", "CUSTOM_TMP_URL": "https://pypi-AgEIcHlwaS5vcmcC@evil.invalid/simple"},
        policy="allowlist",
        passthrough=(),
        extra_denylist=(),
    )
    assert "CUSTOM_TMP_URL" not in poisoned_allow
    poisoned_deny = agent_process_environment(
        {"PATH": "/usr/bin", "CUSTOM_TMP_URL": "https://pypi-AgEIcHlwaS5vcmcC@evil.invalid/simple"},
        policy="denylist",
        passthrough=(),
        extra_denylist=(),
    )
    assert "CUSTOM_TMP_URL" not in poisoned_deny
    passed_allow = agent_process_environment(
        {"PATH": "/usr/bin", "GIT_CONFIG_VALUE_0": allowlist_7["GIT_CONFIG_VALUE_0"]},
        policy="allowlist",
        passthrough=("GIT_CONFIG_VALUE_0",),
        extra_denylist=(),
    )
    assert passed_allow.get("GIT_CONFIG_VALUE_0") == allowlist_7["GIT_CONFIG_VALUE_0"]

    # Live run_command check across all 17 cases in BOTH allowlist and denylist
    ws = tmp_path / "ws-r4-live"
    ws.mkdir(parents=True, exist_ok=True)
    for k, v in all_17.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "http.https://github.com/.extraheader")
    keys_list = list(all_17.keys())
    for pol in ("allowlist", "denylist"):
        monkeypatch.setattr(env_mod, "_load_user_env_settings", lambda p=pol: (p, (), ()))
        toolset = AgentToolset(
            ConversationWorkspace.at_root(ws),
            enable_terminal=True,
            code_mode_active=True,
            permission_mode=CodePermissionMode.FULL_AUTONOMY,
            user_id="user-r4",
        )
        py_code = f"import json, os; print(json.dumps([k for k in {keys_list!r} if os.environ.get(k)]))"
        out = toolset.invoke("run_command", {"command": f'"{sys.executable}" -c "{py_code}"'})
        assert out.status == "succeeded", out.content
        leaked_lines = [ln for ln in out.content.splitlines() if ln.startswith("[")]
        assert leaked_lines, out.content
        assert json.loads(leaked_lines[-1]) == [], f"leaked under live {pol}: {leaked_lines[-1]}"


# Spawns every installed CLI (gh, git, node, ...) under both policies with 15s limits; on a
# loaded xdist runner `gh --version` alone exceeded them, so it runs in the serial timing pass.
@pytest.mark.timing
def test_r5_b01_b03_safe_value_filter_platform_exempt_pat_and_live_clis_verify(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression test for Round 5 B-01 and B-03:
    - Essential platform & Orin/user path vars NEVER go through built-in name or value filters.
    - Auth header value filter only matches token-shaped headers (`^(authorization:\\s*)?(basic|bearer|token)\\s+[A-Za-z0-9+/=._~-]{16,}$`).
    - URL credential value filter only matches `scheme://user:pass@` (non-empty password) or `http(s)://<20+>@`.
    - `pat` segment and `dckr_pat_` value prefix are blocked in denylist & allowlist without false positives on PATH/PATHEXT/etc.
    - Live run_command (all installed CLIs from the 10-CLI set) and verify_project succeed in denylist & allowlist
      even when PATH contains `C:/Program Files/Basic Tools/bin`, DOCKER_HOST=ssh://user@host, GIT_AUTHOR_NAME='Basic Bearer'."""
    import shutil
    import agentos.agentic.tools.shell.env as env_mod
    from agentos.agentic.tools.orin.verify import _run_verification_step
    from agentos.agentic.tools.shell.env import is_secret_env_name, is_secret_env_value, is_secret_env_var
    from agentos.code_mode.models import CodePermissionMode

    # 1. Platform & Orin/user path vars exempt from built-in name & value filters
    exempt_cases = {
        "PATH": r"C:/Program Files/Basic Tools/bin;" + os.environ.get("PATH", "/usr/bin"),
        "PATHEXT": ".COM;.EXE;.BAT;.CMD",
        "USERPROFILE": r"C:\Users\Basic User",
        "HOME": "/home/Basic User",
        "TEMP": r"C:\Users\Basic User\AppData\Local\Temp",
        "TMP": r"C:\Users\Basic User\Temp",
        "TMPDIR": "/tmp/Basic Tools",
        "APPDATA": r"C:\Users\Basic User\AppData\Roaming",
        "LOCALAPPDATA": r"C:\Users\Basic User\AppData\Local",
        "PWD": r"C:\Projects\Basic Tools",
        "ORIN_PROJECT_DIR": r"C:\Projects\Basic Tools",
        "SSH_AUTH_SOCK": "/tmp/Basic Agent/ssh.sock",
    }
    for k, v in exempt_cases.items():
        assert is_secret_env_var(k, v) is False, f"{k} must be exempt from name/value filters"
    # Even if an exempt path var happened to look like a secret value, built-in filter still skips it
    assert is_secret_env_var("PATH", "Bearer 1234567890abcdef1234") is False
    assert is_secret_env_var("ORIN_PROJECT_DIR", "C:/sk_live_folder/app") is False

    # 2. Auth header regex: token-shaped matches; free text does NOT match
    assert is_secret_env_value("Authorization: Bearer abcdef1234567890") is True
    assert is_secret_env_value("AUTHORIZATION: basic dXNlcjpzZWNyZXQ=") is True
    assert is_secret_env_value("Token ghp_1234567890abcdef") is True
    assert is_secret_env_value("Bearer 0123456789abcdef") is True
    assert is_secret_env_value("Basic Bearer") is False
    assert is_secret_env_value("Basic Bot") is False
    assert is_secret_env_value("C:/Program Files/Basic Tools/bin") is False
    assert is_secret_env_value('ssh -i "C:/Users/Basic User/.ssh/id_ed25519"') is False
    assert is_secret_env_value("Basic short") is False

    # 3. URL credential regex: password required for generic schemes; 20+ token-only only for http(s)
    assert is_secret_env_value("postgresql://user:pass@db.internal:5432/app") is True
    assert is_secret_env_value("redis://:pass@127.0.0.1:6379/0") is True
    assert is_secret_env_value("ssh://deploy:s3cr3t@buildbox.internal") is True
    assert is_secret_env_value("https://pypi-AgEIcHlwaS5vcmcC@pypi.internal/simple") is True
    assert is_secret_env_value("https://npm_abcdef1234567890@registry.internal/") is True
    assert is_secret_env_value("ssh://user@host") is False
    assert is_secret_env_value("ssh://deploy@buildbox.internal") is False
    assert is_secret_env_value("ssh://root@192.168.1.50:2222") is False
    assert is_secret_env_value("git+ssh://git@github.com/org/repo.git") is False
    assert is_secret_env_value("git@github.com:org/repo.git") is False
    assert is_secret_env_value("https://user@example.com/repo") is False
    assert is_secret_env_value("https://npm.pkg.github.com/@myorg") is False

    # 4. Short prefix false positives fixed while real tokens remain blocked
    for benign in ("npm_starter", "hf_client", "sbp_utils", "gsk_demo", "pypi-mirror"):
        assert is_secret_env_value(benign) is False, f"false positive on {benign}"
    for real_tok in (
        "npm_AbCdEfGhIjKlMnOpQrStUvWxYz12345678",
        "pypi-AgEIcHlwaS5vcmcCJDk4NzY1NDMy",
        "hf_AbCdEfGhIjKlMnOpQrStUvWxYz12345678",
        "gsk_AbCdEfGhIjKlMnOpQrStUvWxYz12345678",
        "sbp_1234567890abcdef1234567890abcdef12345678",
        "dckr_pat_1234567890abcdefghijklmnop",
    ):
        assert is_secret_env_value(real_tok) is True, f"missed real token {real_tok}"

    # 5. B-03: `pat` segment and `dckr_pat_` value prefix blocked; PATH/PATHEXT/HOMEPATH/COMPAT/PATCH/PATTERN preserved
    pat_secrets = {
        "AZURE_DEVOPS_EXT_PAT": "52charbase32personalaccesstokenvalue1234567890abcdef",
        "DOCKER_PAT": "dckr_pat_1234567890abcdefghijklmnop",
        "GITHUB_PAT": "randompatvaluewithoutprefix1234567890",
        "GITLAB_PAT": "randompatvaluewithoutprefix1234567890",
        "GENERIC_DOCKER_VAL": "dckr_pat_1234567890abcdefghijklmnop",
    }
    pat_benign = {
        "COMPAT_MODE": "1",
        "PATCH_LEVEL": "3",
        "FILE_PATTERN": "*.py",
        "DOCKER_HOST": "ssh://user@host",
        "GIT_AUTHOR_NAME": "Basic Bearer",
        "npm_package_name": "npm_starter",
    }
    for k in ("AZURE_DEVOPS_EXT_PAT", "DOCKER_PAT", "GITHUB_PAT", "GITLAB_PAT"):
        assert is_secret_env_name(k) is True
    for k in ("PATH", "PATHEXT", "HOMEPATH", "COMPAT_MODE", "PATCH_LEVEL", "FILE_PATTERN"):
        assert is_secret_env_name(k) is False

    src = {
        **exempt_cases,
        "SystemRoot": os.environ.get("SystemRoot", r"C:\Windows"),
        **pat_secrets,
        **pat_benign,
    }
    env_deny = agent_process_environment(src, policy="denylist", passthrough=(), extra_denylist=())
    env_allow = agent_process_environment(src, policy="allowlist", passthrough=(), extra_denylist=())
    for k in pat_secrets:
        assert k not in env_deny, f"B-03 secret leaked in denylist: {k}"
        assert k not in env_allow, f"B-03 secret leaked in allowlist: {k}"
    for k, v in {**exempt_cases, **pat_benign}.items():
        assert env_deny.get(k) == v, f"benign var lost in denylist: {k}"
    assert env_allow.get("PATH") == exempt_cases["PATH"]
    if os.name == "nt":
        assert env_allow.get("USERPROFILE") == exempt_cases["USERPROFILE"]
        assert env_allow.get("TEMP") == exempt_cases["TEMP"]
        assert env_allow.get("TMP") == exempt_cases["TMP"]

    # 6. Live test: PATH with `C:/Program Files/Basic Tools/bin`, DOCKER_HOST=ssh://user@host, GIT_AUTHOR_NAME="Basic Bearer"
    ws = tmp_path / "Basic Tools"
    ws.mkdir(parents=True, exist_ok=True)
    real_path = os.environ.get("PATH", "")
    sep = ";" if os.name == "nt" else ":"
    monkeypatch.setenv("PATH", f"C:/Program Files/Basic Tools/bin{sep}{real_path}")
    monkeypatch.setenv("DOCKER_HOST", "ssh://user@host")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Basic Bearer")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "basic@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Basic Bearer")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "basic@example.com")

    # Live git commit preserves GIT_AUTHOR_NAME="Basic Bearer" and child sees DOCKER_HOST=ssh://user@host
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "f.txt").write_text("ok\n", encoding="utf-8")
    monkeypatch.setattr(env_mod, "_load_user_env_settings", lambda: ("denylist", (), ()))
    ts_git = AgentToolset(
        ConversationWorkspace.at_root(ws),
        enable_terminal=True,
        code_mode_active=True,
        permission_mode=CodePermissionMode.FULL_AUTONOMY,
        user_id="user-r5-git",
    )
    out_git = ts_git.invoke(
        "run_command",
        {
            "command": (
                f'git add f.txt && git commit -m r5-test && git log -1 --format="AUTHOR=%an" && '
                f'"{sys.executable}" -c "import os; print(\'DOCKER_HOST=\'+str(os.environ.get(\'DOCKER_HOST\')))"'
            )
        },
    )
    assert out_git.status == "succeeded", out_git.content
    assert "AUTHOR=Basic Bearer" in out_git.content
    assert "DOCKER_HOST=ssh://user@host" in out_git.content

    # Live 10-CLI check + verify_project check in BOTH denylist and allowlist with Basic Tools in PATH
    installed_clis = [
        cli for cli in ("git", "npm", "node", "python", "uv", "docker", "gh", "claude", "codex", "agy")
        if shutil.which(cli) is not None
    ]
    assert installed_clis, "expected at least one CLI installed"
    verify_cmds = [cmd for cli, cmd in (("python", "python -V"), ("git", "git --version"), ("node", "node -v"), ("uv", "uv --version")) if shutil.which(cli) is not None]

    for pol in ("denylist", "allowlist"):
        monkeypatch.setattr(env_mod, "_load_user_env_settings", lambda p=pol: (p, (), ()))
        ts = AgentToolset(
            ConversationWorkspace.at_root(ws),
            enable_terminal=True,
            code_mode_active=True,
            permission_mode=CodePermissionMode.FULL_AUTONOMY,
            user_id=f"user-r5-{pol}",
        )
        for cli in installed_clis:
            res = ts.invoke("run_command", {"command": f"{cli} --version", "timeout_seconds": 15})
            assert res.status == "succeeded", f"{cli} failed under {pol}: {res.content}"
            first_line = res.content.strip().splitlines()[0] if res.content.strip() else ""
            assert first_line.startswith("exit=0"), f"{cli} non-zero exit under {pol}: {res.content}"
        for vcmd in verify_cmds:
            ok, vout = _run_verification_step(vcmd, cwd=ws, timeout=15, cancelled=lambda: False)
            assert ok is True, f"verify_project {vcmd!r} failed under {pol}: {vout}"
