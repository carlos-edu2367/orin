"""Cache dos status das CLIs: versão por identidade do binário; auth positiva por janela curta, negativa nunca."""

from __future__ import annotations

import os

import pytest

from agentos.api import gateway


@pytest.fixture(autouse=True)
def _clean_cache():
    gateway._reset_cli_status_cache()
    yield
    gateway._reset_cli_status_cache()


def test_version_is_cached_per_binary_identity_and_invalidated_when_binary_changes(tmp_path):
    binary = tmp_path / "agy.exe"
    binary.write_bytes(b"v1")
    calls: list[str] = []

    def probe(path: str):
        calls.append(path)
        return (1, 2, 3)

    assert gateway._cached_cli_version("antigravity", str(binary), probe) == (1, 2, 3)
    assert gateway._cached_cli_version("antigravity", str(binary), probe) == (1, 2, 3)
    assert len(calls) == 1
    binary.write_bytes(b"v2-longer")  # atualização do binário muda tamanho/mtime
    stat = binary.stat()
    os.utime(binary, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
    assert gateway._cached_cli_version("antigravity", str(binary), probe) == (1, 2, 3)
    assert len(calls) == 2


def test_failed_version_probe_is_not_cached(tmp_path):
    binary = tmp_path / "agy.exe"
    binary.write_bytes(b"x")
    results = iter([None, (2, 0, 0)])
    assert gateway._cached_cli_version("antigravity", str(binary), lambda _p: next(results)) is None
    assert gateway._cached_cli_version("antigravity", str(binary), lambda _p: next(results)) == (2, 0, 0)


def test_claude_auth_positive_is_reused_negative_is_rechecked(tmp_path, monkeypatch):
    from agentos.providers.claude_cli import command as claude_command

    binary = tmp_path / "claude.exe"
    binary.write_bytes(b"c")
    monkeypatch.setattr(claude_command, "resolve_claude_binary", lambda *a, **k: str(binary))
    monkeypatch.setattr(claude_command, "claude_cli_version", lambda *a, **k: (2, 1, 0))
    state = {"logged_in": False, "calls": 0}

    def fake_status(*, binary=None, **_kw):
        state["calls"] += 1
        if not state["logged_in"]:
            raise RuntimeError("not logged in")
        return {"loggedIn": True}

    monkeypatch.setattr(claude_command, "check_claude_cli_status", fake_status)

    assert gateway._inspect_claude_cli_status()["authenticated"] is False
    assert gateway._inspect_claude_cli_status()["authenticated"] is False
    assert state["calls"] == 2  # negativo nunca fica em cache
    state["logged_in"] = True
    assert gateway._inspect_claude_cli_status()["authenticated"] is True
    assert gateway._inspect_claude_cli_status()["authenticated"] is True
    assert state["calls"] == 3  # positivo reaproveitado dentro da janela

    monkeypatch.setattr(gateway, "_CLI_STATUS_AUTH_TTL_SECONDS", -1.0)
    gateway._reset_cli_status_cache()
    state["logged_in"] = False
    assert gateway._inspect_claude_cli_status()["authenticated"] is False
