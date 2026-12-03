"""Tests for `orin internal-service backend --self-check` (Onda 2 / R-29)."""
from __future__ import annotations

from agentos.launcher import cli
from agentos.launcher.internal import run_service


def test_internal_service_parser_accepts_self_check_flag() -> None:
    parsed = cli.build_parser().parse_args(["internal-service", "backend", "--self-check"])
    assert parsed.command == "internal-service"
    assert parsed.service == "backend"
    assert parsed.self_check is True


def test_backend_self_check_verifies_imports_and_isolated_health_endpoints(capsys, monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", raising=False)
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    code = run_service("backend", self_check=True)
    out = capsys.readouterr()
    assert code == 0, out.err
    assert "backend self-check ok" in out.out


def test_self_check_rejects_non_backend_services(capsys) -> None:
    code = run_service("worker", self_check=True)
    assert code == 2
    assert "backend" in capsys.readouterr().err
