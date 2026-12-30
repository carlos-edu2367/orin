"""Unit and API tests for unified CLI setup, safe installation, passive tests and guided login."""
from __future__ import annotations

import base64
import json
from pathlib import Path
import queue
import subprocess
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
import pytest

from agentos.api import (
    ApiServices,
    AuthenticatedPrincipal,
    InMemorySecurityService,
    create_app,
    gateway,
)
from agentos.api.onboarding_routes import invalidate_onboarding_cli_cache
from agentos.providers import cli_setup
from agentos.providers.cli_setup import (
    SUPPORTED_CLI_PROVIDERS,
    CliSetupLoginManager,
    _sanitize_cli_output,
    inspect_cli_setup_status,
    install_cli_provider,
    normalize_cli_provider,
    resolve_npm_binary,
    test_cli_provider,
)
from agentos.providers.codex_cli.command import resolve_codex_binary

AUTH_A = {"Authorization": "Bearer pat-user-a"}
AUTH_B = {"Authorization": "Bearer pat-user-b"}


def _status_payload(
    provider: str,
    *,
    installed: bool = True,
    version: str | None = "1.5.0",
    supported: bool = True,
    authenticated: bool = False,
    email: str | None = None,
) -> dict[str, Any]:
    meta = cli_setup.get_cli_provider_metadata(provider)
    return {
        "provider": normalize_cli_provider(provider),
        "orin_provider": meta["orin_provider"],
        "installed": installed,
        "version": version,
        "supported": supported,
        "authenticated": authenticated,
        "email": email,
        "can_auto_install": meta["can_auto_install"],
        "install_method": meta["install_method"],
        "requires_code_paste": meta["requires_code_paste"],
        "requires_risk_ack": meta["requires_risk_ack"],
        "login_command": meta["login_command"],
        "manual_install_command": meta["manual_install_command"],
        "download_url": meta["download_url"],
        "npm_available": True,
    }


class _FakeStdout:
    def __init__(self, initial_lines: list[bytes] | None = None) -> None:
        self._q: queue.Queue[bytes] = queue.Queue()
        for line in initial_lines or []:
            self._q.put(line)

    def push(self, line: bytes) -> None:
        self._q.put(line)

    def close_eof(self) -> None:
        self._q.put(b"")

    def readline(self) -> bytes:
        return self._q.get()


class _FakeStdin:
    def __init__(self, on_write: Any = None) -> None:
        self.buffer = bytearray()
        self.flushed = False
        self._on_write = on_write

    def write(self, data: bytes | str) -> int:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self.buffer.extend(raw)
        if self._on_write is not None:
            self._on_write(raw)
        return len(raw)

    def flush(self) -> None:
        self.flushed = True


class _FakePopen:
    def __init__(
        self,
        cmd: list[str],
        *,
        initial_lines: list[bytes] | None = None,
        on_stdin_write: Any = None,
        exit_code: int | None = None,
        **kwargs: Any,
    ) -> None:
        self.cmd = list(cmd)
        self.kwargs = dict(kwargs)
        self.stdout = _FakeStdout(initial_lines)
        self.stdin = _FakeStdin(on_write=on_stdin_write)
        self._returncode = exit_code
        self.terminated = False
        self.killed = False
        if exit_code is not None:
            self.stdout.close_eof()

    def finish(self, code: int = 0) -> None:
        self._returncode = code
        self.stdout.close_eof()

    def poll(self) -> int | None:
        return self._returncode

    def terminate(self) -> None:
        self.terminated = True
        if self._returncode is None:
            self._returncode = -15
        self.stdout.close_eof()

    def kill(self) -> None:
        self.killed = True
        if self._returncode is None:
            self._returncode = -9
        self.stdout.close_eof()

    def wait(self, timeout: float | None = None) -> int:
        if self._returncode is None:
            self._returncode = 0
        return self._returncode


# ---------------------------------------------------------------------------
# Allowlist, aliases, npm/codex binary resolution, and passive inspectors
# ---------------------------------------------------------------------------


def test_allowlist_normalizes_aliases_and_rejects_invalid_providers() -> None:
    assert normalize_cli_provider("claude-cli") == "claude-cli"
    assert normalize_cli_provider("openai-codex") == "openai-codex"
    assert normalize_cli_provider("codex-cli") == "openai-codex"
    assert normalize_cli_provider("google-antigravity") == "google-antigravity"
    assert normalize_cli_provider("antigravity-cli") == "google-antigravity"
    assert normalize_cli_provider("  CODEX-CLI  ") == "openai-codex"

    for bad in ("", "unknown", "openai", "claude-cli; calc", "../etc/passwd", "npm"):
        with pytest.raises(ValueError, match="unsupported cli provider"):
            normalize_cli_provider(bad)
        with pytest.raises(ValueError, match="unsupported cli provider"):
            install_cli_provider(bad)
        with pytest.raises(ValueError, match="unsupported cli provider"):
            test_cli_provider(bad)
        with pytest.raises(ValueError, match="unsupported cli provider"):
            inspect_cli_setup_status(bad)


def test_resolve_codex_binary_finds_appdata_npm_when_missing_from_path(tmp_path: Path) -> None:
    empty_path = tmp_path / "empty_bin"
    empty_path.mkdir()
    appdata = tmp_path / "AppData" / "Roaming"
    npm_dir = appdata / "npm"
    npm_dir.mkdir(parents=True)
    shim = npm_dir / "codex.cmd"
    shim.write_text("@echo off\n", encoding="utf-8")

    env = {"PATH": str(empty_path), "APPDATA": str(appdata)}
    assert resolve_codex_binary(env, windows_apps_dirs=()) == str(shim)

    # Native vendor PE takes precedence over the `.cmd` shim in %APPDATA%\npm
    vendor_exe = (
        npm_dir
        / "node_modules"
        / "@openai"
        / "codex"
        / "node_modules"
        / "@openai"
        / "codex-win32-x64"
        / "vendor"
        / "x86_64-pc-windows-msvc"
        / "bin"
        / "codex.exe"
    )
    vendor_exe.parent.mkdir(parents=True)
    vendor_exe.write_bytes(b"MZ")
    assert resolve_codex_binary(env, windows_apps_dirs=()) == str(vendor_exe)


def test_resolve_npm_binary_finds_programfiles_nodejs_on_windows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli_setup, "_is_windows", lambda: True)
    prog_files = tmp_path / "Program Files"
    npm_cmd = prog_files / "nodejs" / "npm.cmd"
    npm_cmd.parent.mkdir(parents=True)
    npm_cmd.write_text("@echo off\n", encoding="utf-8")

    resolved = resolve_npm_binary({"PATH": "", "ProgramFiles": str(prog_files)})
    assert resolved == str(npm_cmd)


def test_antigravity_inspector_uses_passive_login_status_for_real_binary_and_extracts_email(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_agy = tmp_path / "agy.exe"
    fake_agy.write_bytes(b"MZ")
    calls: list[tuple[str, float]] = []

    monkeypatch.setattr(
        "agentos.providers.antigravity_cli.command.resolve_antigravity_binary",
        lambda *_a, **_kw: str(fake_agy),
    )
    monkeypatch.setattr(
        "agentos.providers.antigravity_cli.command.antigravity_version",
        lambda *_a, **_kw: (1, 6, 2),
    )
    monkeypatch.setattr(
        "agentos.providers.antigravity_cli.command.build_isolated_antigravity_env",
        lambda *_a, **_kw: {"USERPROFILE": str(tmp_path)},
    )

    def _fake_login_status(binary: str, env: Any, *, timeout: float = 5.0) -> tuple[bool, str]:
        calls.append((binary, timeout))
        return True, "Signed in as dev@example.com (Google OAuth)."

    monkeypatch.setattr(
        "agentos.providers.antigravity_cli.command.check_antigravity_login_status",
        _fake_login_status,
    )
    gateway._reset_cli_status_cache()

    info = inspect_cli_setup_status("google-antigravity", refresh=True)
    assert info["installed"] is True
    assert info["supported"] is True
    assert info["authenticated"] is True
    assert info["email"] == "dev@example.com"
    assert calls == [(str(fake_agy), 5.0)]


def test_codex_and_claude_email_extraction_never_leaks_tokens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    header = base64.urlsafe_b64encode(b'{"alg":"RS256"}').rstrip(b"=").decode("ascii")
    payload = base64.urlsafe_b64encode(
        json.dumps({"email": "codex.user@example.com", "sub": "123"}).encode("utf-8")
    ).rstrip(b"=").decode("ascii")
    fake_jwt = f"{header}.{payload}.signature"

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(
        json.dumps({"tokens": {"id_token": fake_jwt, "access_token": "sk-secret-token-999999"}}),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        "agentos.providers.codex_cli.command.resolve_codex_binary",
        lambda *_a, **_kw: "/fake/codex",
    )
    monkeypatch.setattr(
        "agentos.providers.codex_cli.command.codex_version",
        lambda *_a, **_kw: (0, 170, 0),
    )
    monkeypatch.setattr(
        "agentos.providers.codex_cli.catalog.resolve_codex_home",
        lambda *_a, **_kw: tmp_path,
    )

    codex_status = inspect_cli_setup_status("openai-codex", refresh=True)
    assert codex_status["authenticated"] is True
    assert codex_status["email"] == "codex.user@example.com"
    assert "sk-secret-token" not in json.dumps(codex_status)

    monkeypatch.setattr(
        "agentos.providers.claude_cli.command.resolve_claude_binary",
        lambda *_a, **_kw: "/fake/claude",
    )
    monkeypatch.setattr(
        "agentos.providers.claude_cli.command.claude_cli_version",
        lambda *_a, **_kw: (2, 1, 310),
    )
    monkeypatch.setattr(
        "agentos.providers.claude_cli.command.check_claude_cli_status",
        lambda *_a, **_kw: {
            "loggedIn": True,
            "authMethod": "claude.ai",
            "email": "claude.user@example.com",
            "accessToken": "sk-ant-should-not-leak",
        },
    )
    claude_status = inspect_cli_setup_status("claude-cli", refresh=True)
    assert claude_status["authenticated"] is True
    assert claude_status["email"] == "claude.user@example.com"
    assert "sk-ant-should-not-leak" not in json.dumps(claude_status)


# ---------------------------------------------------------------------------
# install_cli_provider
# ---------------------------------------------------------------------------


def test_install_cli_provider_already_installed_short_circuits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cli_setup,
        "inspect_cli_setup_status",
        lambda p, refresh=False: _status_payload(p, installed=True, supported=True, authenticated=False),
    )
    called = False

    def _run_should_not_execute(*_a: Any, **_kw: Any) -> Any:
        nonlocal called
        called = True
        raise AssertionError("npm must not run when CLI is already installed")

    result = install_cli_provider("claude-cli", run_fn=_run_should_not_execute)
    assert result["ok"] is True
    assert result["already_installed"] is True
    assert result["detected_after"] is True
    assert result["error_code"] is None
    assert called is False


def test_install_cli_provider_antigravity_requires_manual_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cli_setup,
        "inspect_cli_setup_status",
        lambda p, refresh=False: _status_payload(p, installed=False, supported=False, version=None),
    )
    result = install_cli_provider("google-antigravity")
    assert result["ok"] is False
    assert result["requires_manual_download"] is True
    assert result["error_code"] == "manual_download_required"
    assert result["fallback_url"] == "https://antigravity.google"
    assert result["manual_command"] == "https://antigravity.google"


def test_install_cli_provider_npm_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli_setup,
        "inspect_cli_setup_status",
        lambda p, refresh=False: _status_payload(p, installed=False, supported=False, version=None),
    )
    monkeypatch.setattr(cli_setup, "resolve_npm_binary", lambda _env=None: None)

    result = install_cli_provider("openai-codex")
    assert result["ok"] is False
    assert result["error_code"] == "npm_not_found"
    assert result["fallback_url"] == "https://nodejs.org/en/download"
    assert result["manual_command"] == "npm install -g @openai/codex"


def test_install_cli_provider_success_no_shell_true_and_detected_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = {"installed": False}
    captured: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_status(p: str, *, refresh: bool = False) -> dict[str, Any]:
        return _status_payload(
            p,
            installed=state["installed"],
            supported=state["installed"],
            version="2.1.310" if state["installed"] else None,
        )

    def _fake_run(cmd: list[str], **kwargs: Any) -> Any:
        captured.append((list(cmd), dict(kwargs)))
        assert kwargs.get("shell") is False
        state["installed"] = True
        return SimpleNamespace(returncode=0, stdout="added 1 package", stderr="")

    monkeypatch.setattr(cli_setup, "inspect_cli_setup_status", _fake_status)
    monkeypatch.setattr(cli_setup, "resolve_npm_binary", lambda _env=None: "/usr/bin/npm")

    result = install_cli_provider("claude-cli", run_fn=_fake_run)
    assert result["ok"] is True
    assert result["already_installed"] is False
    assert result["detected_after"] is True
    assert result["error_code"] is None
    assert result["status"]["installed"] is True
    assert captured[0][0] == ["/usr/bin/npm", "install", "-g", "@anthropic-ai/claude-code"]
    assert captured[0][1]["shell"] is False


def test_install_cli_provider_failure_sanitizes_stderr_secrets_and_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        cli_setup,
        "inspect_cli_setup_status",
        lambda p, refresh=False: _status_payload(p, installed=False, supported=False, version=None),
    )
    monkeypatch.setattr(cli_setup, "resolve_npm_binary", lambda _env=None: "/usr/bin/npm")

    noisy_stderr = "\n".join(
        [
            "line 1: ignored old warning",
            "line 2: ignored old warning",
            "npm ERR! code EACCES",
            "npm ERR! Authorization: Bearer super_secret_bearer_token_12345",
            "npm ERR! key sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz",
            "npm ERR! token=my_private_oauth_token_value",
        ]
    )

    def _failing_run(cmd: list[str], **kwargs: Any) -> Any:
        assert kwargs.get("shell") is False
        return SimpleNamespace(returncode=1, stdout="", stderr=noisy_stderr)

    result = install_cli_provider("openai-codex", run_fn=_failing_run)
    assert result["ok"] is False
    assert result["error_code"] == "install_failed"
    assert "permissão" in result["message"].lower()
    detail = result["detail"] or ""
    assert len(detail.splitlines()) <= 4
    assert "super_secret_bearer_token_12345" not in detail
    assert "sk-proj-AbCdEfGhIjKlMnOpQrStUvWxYz" not in detail
    assert "my_private_oauth_token_value" not in detail
    assert "[redacted]" in detail


def test_install_cli_provider_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cli_setup,
        "inspect_cli_setup_status",
        lambda p, refresh=False: _status_payload(p, installed=False, supported=False, version=None),
    )
    monkeypatch.setattr(cli_setup, "resolve_npm_binary", lambda _env=None: "/usr/bin/npm")

    def _timeout_run(cmd: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 240))

    result = install_cli_provider("claude-cli", run_fn=_timeout_run, timeout=5)
    assert result["ok"] is False
    assert result["error_code"] == "install_timeout"
    assert result["fallback_url"] == "https://docs.anthropic.com/en/docs/claude-code/setup"
    assert result["manual_command"] == "npm install -g @anthropic-ai/claude-code"


# ---------------------------------------------------------------------------
# test_cli_provider (strictly passive, never launches OAuth)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("installed", "supported", "authenticated", "expected_code", "expected_ok"),
    [
        (False, False, False, "not_installed", False),
        (True, False, False, "unsupported_version", False),
        (True, True, False, "not_authenticated", False),
        (True, True, True, "ready", True),
    ],
)
def test_test_cli_provider_diagnoses_and_never_spawns_oauth(
    monkeypatch: pytest.MonkeyPatch,
    installed: bool,
    supported: bool,
    authenticated: bool,
    expected_code: str,
    expected_ok: bool,
) -> None:
    popen_calls: list[Any] = []

    def _forbid_popen(*args: Any, **kwargs: Any) -> Any:
        popen_calls.append((args, kwargs))
        raise AssertionError("test_cli_provider must NEVER spawn OAuth/login processes")

    monkeypatch.setattr(subprocess, "Popen", _forbid_popen)
    monkeypatch.setattr(
        cli_setup,
        "inspect_cli_setup_status",
        lambda p, refresh=False: _status_payload(
            p,
            installed=installed,
            supported=supported,
            authenticated=authenticated,
            version="1.6.0" if installed else None,
        ),
    )

    result = test_cli_provider("google-antigravity")
    assert result["ok"] is expected_ok
    assert result["connected"] is expected_ok
    assert result["diagnosis_code"] == expected_code
    assert result["provider"] == "google-antigravity"
    assert popen_calls == []


# ---------------------------------------------------------------------------
# CliSetupLoginManager
# ---------------------------------------------------------------------------


def test_login_manager_claude_codex_and_antigravity_flows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-must-be-stripped")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "auth-must-be-stripped")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-must-be-stripped")
    monkeypatch.setenv("CODEX_API_KEY", "sk-codex-must-be-stripped")
    monkeypatch.setenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "1")
    monkeypatch.setenv("USERPROFILE", "C:/RealHostUser")

    spawned: list[_FakePopen] = []
    auth_state = {
        "claude-cli": False,
        "openai-codex": False,
        "google-antigravity": False,
    }

    def _status_fn(provider: str, *, refresh: bool = False) -> dict[str, Any]:
        return _status_payload(
            provider,
            installed=True,
            supported=True,
            authenticated=auth_state[provider],
        )

    def _popen_factory(cmd: list[str], **kwargs: Any) -> _FakePopen:
        assert kwargs.get("shell") is False
        if "agy" in cmd[0]:
            lines = [
                b"Open this URL in your browser:\n",
                b"  https://accounts.google.com/o/oauth2/auth?client_id=test&scope=email\n",
                b"Paste code here:\n",
            ]
        elif "claude" in cmd[0]:
            lines = [b"Visit https://claude.ai/oauth/authorize?code_challenge=abc\n"]
        else:
            lines = [b"Opening https://auth.openai.com/authorize?state=xyz\n"]

        proc: _FakePopen

        def _on_write(raw: bytes) -> None:
            if b"MY-AUTH-CODE" in raw:
                auth_state["google-antigravity"] = True
                proc.finish(0)

        proc = _FakePopen(cmd, initial_lines=lines, on_stdin_write=_on_write, **kwargs)
        spawned.append(proc)
        return proc

    mgr = CliSetupLoginManager(
        ttl_seconds=300.0,
        popen_factory=_popen_factory,
        status_fn=_status_fn,
        resolve_binary_fn=lambda p: {
            "claude-cli": "/bin/claude",
            "openai-codex": "/bin/codex",
            "google-antigravity": "/bin/agy",
        }[p],
    )

    try:
        # 1) claude-cli: waiting_browser, isolated env without Anthropic keys, poll completes
        res_claude = mgr.start_login(user_id="user-a", provider="claude-cli")
        assert res_claude["state"] == "waiting_browser"
        assert res_claude["requires_code"] is False
        assert res_claude["auth_url"] == "https://claude.ai/oauth/authorize?code_challenge=abc"
        claude_proc = spawned[-1]
        assert claude_proc.cmd == ["/bin/claude", "auth", "login", "--claudeai"]
        assert "ANTHROPIC_API_KEY" not in claude_proc.kwargs["env"]
        assert "ANTHROPIC_AUTH_TOKEN" not in claude_proc.kwargs["env"]

        poll_pending = mgr.poll_login(
            user_id="user-a",
            provider="claude-cli",
            session_id=res_claude["session_id"],
        )
        assert poll_pending["state"] == "waiting_browser"
        assert poll_pending["authenticated"] is False

        auth_state["claude-cli"] = True
        poll_done = mgr.poll_login(
            user_id="user-a",
            provider="claude-cli",
            session_id=res_claude["session_id"],
        )
        assert poll_done["state"] == "completed"
        assert poll_done["authenticated"] is True
        assert claude_proc.terminated is True

        # 2) openai-codex: waiting_browser, isolated env without OpenAI keys, cancel terminates
        res_codex = mgr.start_login(user_id="user-a", provider="openai-codex")
        assert res_codex["state"] == "waiting_browser"
        assert res_codex["requires_code"] is False
        codex_proc = spawned[-1]
        assert codex_proc.cmd == ["/bin/codex", "login"]
        assert "OPENAI_API_KEY" not in codex_proc.kwargs["env"]
        assert "CODEX_API_KEY" not in codex_proc.kwargs["env"]

        assert mgr.cancel_login(
            user_id="user-a",
            provider="openai-codex",
            session_id=res_codex["session_id"],
        ) is True
        assert codex_proc.terminated is True
        with pytest.raises(KeyError):
            mgr.poll_login(
                user_id="user-a",
                provider="openai-codex",
                session_id=res_codex["session_id"],
            )

        # 3) google-antigravity: waiting_code, preserves host USERPROFILE & removes file-token flag
        res_agy = mgr.start_login(user_id="user-a", provider="google-antigravity")
        assert res_agy["state"] == "waiting_code"
        assert res_agy["requires_code"] is True
        assert res_agy["auth_url"] == "https://accounts.google.com/o/oauth2/auth?client_id=test&scope=email"
        agy_proc = spawned[-1]
        assert agy_proc.cmd == ["/bin/agy", "login", "--no-browser"]
        assert agy_proc.kwargs["env"].get("USERPROFILE") == "C:/RealHostUser"
        assert "AGY_CLI_FORCE_FILE_TOKEN_STORAGE" not in agy_proc.kwargs["env"]

        # Cross-user isolation: user-b MUST get KeyError on poll, complete and cancel!
        with pytest.raises(KeyError):
            mgr.poll_login(
                user_id="user-b",
                provider="google-antigravity",
                session_id=res_agy["session_id"],
            )
        with pytest.raises(KeyError):
            mgr.complete_login(
                user_id="user-b",
                provider="google-antigravity",
                session_id=res_agy["session_id"],
                code_or_url="MY-AUTH-CODE",
            )
        with pytest.raises(KeyError):
            mgr.cancel_login(
                user_id="user-b",
                provider="google-antigravity",
                session_id=res_agy["session_id"],
            )

        # Invalid code with newline is rejected
        with pytest.raises(ValueError):
            mgr.complete_login(
                user_id="user-a",
                provider="google-antigravity",
                session_id=res_agy["session_id"],
                code_or_url="bad\ncode",
            )

        # Callback URL extracts `code=` and completes auth
        done_agy = mgr.complete_login(
            user_id="user-a",
            provider="google-antigravity",
            session_id=res_agy["session_id"],
            code_or_url="https://antigravity.google/oauth-callback?code=MY-AUTH-CODE&state=1",
        )
        assert done_agy["state"] == "completed"
        assert done_agy["authenticated"] is True
        assert agy_proc.stdin.buffer == b"MY-AUTH-CODE\n"
        assert agy_proc.stdin.flushed is True

        # Already authenticated short-circuits without spawning a new process
        before_count = len(spawned)
        already = mgr.start_login(user_id="user-a", provider="google-antigravity")
        assert already["state"] == "completed"
        assert already["authenticated"] is True
        assert already["session_id"] == ""
        assert len(spawned) == before_count
    finally:
        mgr.shutdown()


# ---------------------------------------------------------------------------
# FastAPI endpoint integration tests
# ---------------------------------------------------------------------------


def _build_api_client(login_manager: CliSetupLoginManager | None = None) -> TestClient:
    security = InMemorySecurityService()
    security.add_pat(
        "pat-user-a",
        AuthenticatedPrincipal("user-a", "cred-a", frozenset({"api"})),
    )
    security.add_pat(
        "pat-user-b",
        AuthenticatedPrincipal("user-b", "cred-b", frozenset({"api"})),
    )
    services = ApiServices(security=security)
    if login_manager is not None:
        services.cli_setup_login_manager = login_manager  # type: ignore[attr-defined]
    return TestClient(create_app(services))


def test_cli_setup_http_routes_and_user_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    auth_state = {
        "claude-cli": True,
        "openai-codex": False,
        "google-antigravity": False,
    }

    def _fake_inspect(provider: str, *, refresh: bool = False) -> dict[str, Any]:
        canonical = normalize_cli_provider(provider)
        return _status_payload(
            canonical,
            installed=True,
            supported=True,
            authenticated=auth_state[canonical],
            email="a@example.com" if auth_state[canonical] else None,
        )

    monkeypatch.setattr(cli_setup, "inspect_cli_setup_status", _fake_inspect)
    monkeypatch.setattr(
        "agentos.api.cli_setup_routes.inspect_cli_setup_status",
        _fake_inspect,
    )
    monkeypatch.setattr(
        "agentos.api.cli_setup_routes.list_all_cli_setup_statuses",
        lambda refresh=False: {
            "items": [_fake_inspect(p, refresh=refresh) for p in SUPPORTED_CLI_PROVIDERS]
        },
    )

    def _popen_factory(cmd: list[str], **kwargs: Any) -> _FakePopen:
        proc: _FakePopen

        def _on_write(raw: bytes) -> None:
            if b"HTTP-CODE-42" in raw:
                auth_state["google-antigravity"] = True
                proc.finish(0)

        proc = _FakePopen(
            cmd,
            initial_lines=[b"Login URL: https://accounts.google.com/o/oauth2/auth?id=http\n"],
            on_stdin_write=_on_write,
            **kwargs,
        )
        return proc

    mgr = CliSetupLoginManager(
        popen_factory=_popen_factory,
        status_fn=_fake_inspect,
        resolve_binary_fn=lambda p: f"/bin/{p}",
    )
    client = _build_api_client(login_manager=mgr)

    try:
        # Unauthenticated request rejected
        assert client.get("/v1/cli-setup/status").status_code == 401

        # List all statuses
        res_all = client.get("/v1/cli-setup/status", headers=AUTH_A)
        assert res_all.status_code == 200
        providers = [item["provider"] for item in res_all.json()["items"]]
        assert providers == ["claude-cli", "openai-codex", "google-antigravity"]

        # Single status with alias + invalid provider -> 400
        res_one = client.get("/v1/cli-setup/codex-cli/status?refresh=true", headers=AUTH_A)
        assert res_one.status_code == 200
        assert res_one.json()["provider"] == "openai-codex"
        assert client.get("/v1/cli-setup/invalid-cli/status", headers=AUTH_A).status_code == 400

        # Passive test endpoint
        res_test_ok = client.post("/v1/cli-setup/claude-cli/test", headers=AUTH_A)
        assert res_test_ok.status_code == 200
        assert res_test_ok.json()["diagnosis_code"] == "ready"

        res_test_unauth = client.post("/v1/cli-setup/openai-codex/test", headers=AUTH_A)
        assert res_test_unauth.status_code == 200
        assert res_test_unauth.json()["diagnosis_code"] == "not_authenticated"

        # Install endpoint (already installed returns already_installed=True)
        res_install = client.post("/v1/cli-setup/claude-cli/install", headers=AUTH_A)
        assert res_install.status_code == 200
        assert res_install.json()["already_installed"] is True

        # Start Antigravity login as user-a
        res_start = client.post("/v1/cli-setup/google-antigravity/login/start", headers=AUTH_A)
        assert res_start.status_code == 200
        start_body = res_start.json()
        sid = start_body["session_id"]
        assert start_body["state"] == "waiting_code"
        assert start_body["requires_code"] is True
        assert start_body["auth_url"] == "https://accounts.google.com/o/oauth2/auth?id=http"

        # User B receives 404 on poll, complete, and cancel for User A's session
        assert client.get(f"/v1/cli-setup/google-antigravity/login/{sid}", headers=AUTH_B).status_code == 404
        assert (
            client.post(
                f"/v1/cli-setup/google-antigravity/login/{sid}/complete",
                json={"code_or_url": "HTTP-CODE-42"},
                headers=AUTH_B,
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/v1/cli-setup/google-antigravity/login/{sid}/cancel",
                headers=AUTH_B,
            ).status_code
            == 404
        )

        # User A polls and completes
        res_poll = client.get(f"/v1/cli-setup/google-antigravity/login/{sid}", headers=AUTH_A)
        assert res_poll.status_code == 200
        assert res_poll.json()["state"] == "waiting_code"

        res_complete = client.post(
            f"/v1/cli-setup/google-antigravity/login/{sid}/complete",
            json={"code_or_url": "HTTP-CODE-42"},
            headers=AUTH_A,
        )
        assert res_complete.status_code == 200
        assert res_complete.json()["state"] == "completed"
        assert res_complete.json()["authenticated"] is True

        # Start Codex login and cancel as User A
        res_codex_start = client.post("/v1/cli-setup/openai-codex/login/start", headers=AUTH_A)
        assert res_codex_start.status_code == 200
        codex_sid = res_codex_start.json()["session_id"]
        res_cancel = client.post(
            f"/v1/cli-setup/openai-codex/login/{codex_sid}/cancel",
            headers=AUTH_A,
        )
        assert res_cancel.status_code == 200
        assert res_cancel.json()["ok"] is True
    finally:
        mgr.shutdown()


def test_invalidate_onboarding_cli_cache_and_sanitize_output() -> None:
    invalidate_onboarding_cli_cache()
    sanitized = _sanitize_cli_output(
        "\x1b[31mError: Bearer tok_123456789 sk-ant-abcdef1234567890 api_key=secret_val\x1b[0m",
        max_lines=4,
    )
    assert sanitized is not None
    assert "\x1b[" not in sanitized
    assert "tok_123456789" not in sanitized
    assert "sk-ant-abcdef1234567890" not in sanitized
    assert "secret_val" not in sanitized
