"""Unit tests for B1: unified lightweight server runtime topology in ``orin serve``."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.installation import OrinPaths, RuntimeProfile
from agentos.launcher.cli import build_parser
from agentos.launcher.environment import RuntimeEnvironment
from agentos.launcher.serve import command_serve, resolve_serve_services


def test_resolve_serve_services_default_is_combined_only() -> None:
    services = resolve_serve_services(env={})
    assert services == ("combined",)
    assert "backend" not in services
    assert "voice-sidecar" not in services


def test_resolve_serve_services_with_local_voice_flag() -> None:
    services = resolve_serve_services(local_voice=True, env={})
    assert services == ("combined", "voice-sidecar")
    assert "backend" not in services


def test_resolve_serve_services_with_local_voice_env() -> None:
    services = resolve_serve_services(env={"ORIN_LOCAL_VOICE": "1"})
    assert services == ("combined", "voice-sidecar")
    assert "backend" not in services


def test_resolve_serve_services_multiprocess_flag_and_env() -> None:
    assert resolve_serve_services(multiprocess=True, env={}) == ("backend", "worker", "scheduler")
    assert resolve_serve_services(env={"ORIN_SERVE_MULTIPROCESS": "true"}) == ("backend", "worker", "scheduler")
    assert resolve_serve_services(multiprocess=True, local_voice=True, env={}) == (
        "backend",
        "worker",
        "scheduler",
        "voice-sidecar",
    )


def test_resolve_serve_services_never_runs_backend_and_combined_together() -> None:
    for local_voice in (False, True):
        for multiprocess in (False, True):
            for env in (
                {},
                {"ORIN_LOCAL_VOICE": "1"},
                {"ORIN_SERVE_MULTIPROCESS": "1"},
                {"ORIN_LOCAL_VOICE": "true", "ORIN_SERVE_MULTIPROCESS": "true"},
            ):
                selected = resolve_serve_services(
                    local_voice=local_voice,
                    multiprocess=multiprocess,
                    env=env,
                )
                assert not ("backend" in selected and "combined" in selected), (
                    f"backend and combined cannot run together: {selected}"
                )


def test_cli_parser_accepts_serve_topology_flags() -> None:
    parser = build_parser()
    default_args = parser.parse_args(["serve"])
    assert default_args.command == "serve"
    assert default_args.local_voice is False
    assert default_args.multiprocess is False

    custom_args = parser.parse_args(["serve", "--local-voice", "--multiprocess"])
    assert custom_args.local_voice is True
    assert custom_args.multiprocess is True


@dataclass
class _CapturedSupervisor:
    commands: dict[str, list[str]]
    environment: dict[str, str]
    cwd: Path

    def run(self) -> int:
        return 0


def test_command_serve_uses_resolved_topology_and_never_starts_backend_with_combined(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = OrinPaths(
        config=tmp_path / "config",
        data=tmp_path / "data",
        logs=tmp_path / "logs",
        cache=tmp_path / "cache",
        run=tmp_path / "run",
    )
    profile = RuntimeProfile(
        kind="development",
        root=tmp_path,
        version="1.0.0",
        repository=tmp_path,
    )

    fake_env = RuntimeEnvironment(
        values={
            "DATABASE_URL": f"sqlite+pysqlite:///{paths.data / 'orin.db'}",
            "ORIN_MODE": "server",
            "ORIN_PUBLIC_URL": "https://orin.example.com",
            "ORIN_BACKEND_HOST": "127.0.0.1",
            "ORIN_BACKEND_PORT": "49200",
            "LOCALHOST_TRUST_ENABLED": "false",
            "AGENTOS_PROVIDER_ENCRYPTION_KEY": "test-key",
        },
        sources=(),
        created_configuration=None,
    )

    captured: list[_CapturedSupervisor] = []

    def _fake_supervisor(commands, environment, *, cwd, **_kwargs):
        instance = _CapturedSupervisor(
            commands={k: list(v) for k, v in commands.items()},
            environment=dict(environment),
            cwd=cwd,
        )
        captured.append(instance)
        return instance

    lines: list[str] = []
    console = SimpleNamespace(line=lines.append, error=lines.append)

    monkeypatch.setattr("agentos.launcher.serve.load_server_environment", lambda _p, _pr: fake_env)
    monkeypatch.setattr("agentos.launcher.serve.apply_migrations", lambda *_a, **_kw: None)
    monkeypatch.setattr("agentos.launcher.serve.migrate_data_layout", lambda _p: False)
    monkeypatch.setattr("agentos.launcher.serve.ServeSupervisor", _fake_supervisor)

    code = command_serve(paths, profile, console)  # type: ignore[arg-type]
    assert code == 0
    assert len(captured) == 1
    assert tuple(captured[0].commands.keys()) == ("combined",)
    assert "backend" not in captured[0].commands
    assert "voice-sidecar" not in captured[0].commands
    assert any("Orin server running at https://orin.example.com" in line for line in lines)
    assert any("topology: combined" in line for line in lines)

    # Now with --local-voice
    code = command_serve(paths, profile, console, local_voice=True)  # type: ignore[arg-type]
    assert code == 0
    assert tuple(captured[1].commands.keys()) == ("combined", "voice-sidecar")

    # Now with --multiprocess
    code = command_serve(paths, profile, console, multiprocess=True)  # type: ignore[arg-type]
    assert code == 0
    assert tuple(captured[2].commands.keys()) == ("backend", "worker", "scheduler")
    assert "combined" not in captured[2].commands
