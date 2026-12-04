"""Unit tests for ``orin server``, ``orin user``, ``orin invite``, and ``orin token`` CLI commands."""
from __future__ import annotations

from decimal import Decimal
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from agentos.accounts.devices import DeviceSessionStore
from agentos.accounts.invites import InviteStore
from agentos.accounts.store import UserStore
from agentos.installation import OrinPaths
from agentos.launcher.cli import build_parser
from agentos.launcher.server_ops import command_server, render_qr_ascii
from agentos.launcher.users import command_invite, command_token, command_user, create_user
from agentos.persistence.postgres.schema import security_invites
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.sandbox.models import NetworkBackend, SandboxMode, SandboxSelfTestResult
from agentos.shared_pool.budget import SharedPoolBudgetService


def _make_paths(tmp_path: Path) -> OrinPaths:
    return OrinPaths(
        config=tmp_path / "config",
        data=tmp_path / "data",
        logs=tmp_path / "logs",
        cache=tmp_path / "cache",
        run=tmp_path / "run",
    )


def _capture_console():
    out: list[str] = []
    err: list[str] = []
    return SimpleNamespace(line=out.append, error=err.append), out, err


def test_render_qr_ascii_generates_unicode_and_ascii_and_fallback() -> None:
    url = "https://orin.example.com/invite/orin_inv_test1234567890"
    qr_unicode = render_qr_ascii(url, use_unicode=True)
    assert qr_unicode
    lines_u = qr_unicode.splitlines()
    assert len(lines_u) >= 12
    assert any(ch in qr_unicode for ch in ("\u2588", "\u2580", "\u2584"))

    qr_ascii = render_qr_ascii(url, use_unicode=False)
    assert "##" in qr_ascii
    assert len(qr_ascii.splitlines()) >= 21

    long_payload = "https://orin.example.com/" + ("a" * 350)
    fallback = render_qr_ascii(long_payload, use_unicode=True)
    assert long_payload in fallback


def test_server_init_status_doctor_and_backup_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _make_paths(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ORIN_PUBLIC_URL", raising=False)
    monkeypatch.delenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", raising=False)

    parser = build_parser()
    console, out, err = _capture_console()

    # 1. `orin server init --non-interactive`
    init_args = parser.parse_args(
        [
            "server",
            "init",
            "--public-url",
            "https://orin.example.com",
            "--host",
            "127.0.0.1",
            "--port",
            "49200",
            "--trusted-proxies",
            "127.0.0.1",
            "--sandbox-mode",
            "auto",
            "--non-interactive",
        ]
    )
    assert command_server(init_args, paths, console) == 0
    assert not err
    assert any("https://orin.example.com/setup?token=" in line for line in out)

    env_file = paths.config / "orin.env"
    assert env_file.is_file()
    env_text = env_file.read_text(encoding="utf-8")
    assert "ORIN_MODE=server" in env_text
    assert "ORIN_PUBLIC_URL=https://orin.example.com" in env_text
    assert "LOCALHOST_TRUST_ENABLED=false" in env_text
    assert "ORIN_REQUIRE_SANDBOX=1" in env_text
    assert "AGENTOS_PROVIDER_ENCRYPTION_KEY=" not in env_text
    assert (paths.data / "orin.db").is_file()

    # Mock sandbox self-test to keep status/doctor deterministic across platforms.
    fake_selftest = SandboxSelfTestResult(
        ok=True,
        mode=SandboxMode.BWRAP,
        network_backend=NetworkBackend.PASTA,
        checks={
            "sentinel_isolated": True,
            "host_loopback_blocked": True,
            "metadata_blocked": True,
            "workspace_rw": True,
        },
        diagnostics=["sentinel_isolated: PASS"],
        remediation=None,
    )
    monkeypatch.setattr(
        "agentos.launcher.server_ops.ProfileSandboxManager.self_test",
        lambda _self: fake_selftest,
    )
    monkeypatch.setattr(
        "agentos.launcher.server_ops.http_probe",
        lambda _url, timeout=1.5: SimpleNamespace(ok=False, detail="connection refused"),
    )

    # 2. `orin server status --json`
    status_args = parser.parse_args(["server", "status", "--json"])
    assert command_server(status_args, paths, console) == 0
    status_payload = json.loads(capsys.readouterr().out)
    assert status_payload["mode"] == "server"
    assert status_payload["public_url"] == "https://orin.example.com"
    assert status_payload["database"]["integrity"] == "ok"
    assert status_payload["alembic_revision"]
    assert status_payload["sandbox"]["ok"] is True
    assert status_payload["sandbox"]["mode"] == "bwrap"

    # 3. `orin server doctor --json`
    doctor_args = parser.parse_args(["server", "doctor", "--json"])
    assert command_server(doctor_args, paths, console) == 0
    doctor_payload = json.loads(capsys.readouterr().out)
    assert doctor_payload["ok"] is True
    check_names = {c["name"] for c in doctor_payload["checks"]}
    assert {"master_key", "disk_space", "public_url", "env_config", "database", "sandbox_binaries", "sandbox_selftest"} <= check_names

    # 4. Create a user, take backup `--now`, add another user, list backups, restore `--yes`
    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        create_user(engine, username="alice", password="very-secure-password-1", admin=True, display_name="Alice")
    finally:
        engine.dispose()

    backup_args = parser.parse_args(["server", "backup", "--now", "--json"])
    assert command_server(backup_args, paths, console) == 0
    backup_payload = json.loads(capsys.readouterr().out)
    backup_path = Path(backup_payload["backup_path"])
    assert backup_path.is_file()
    assert Path(backup_payload["manifest_path"]).is_file()
    assert backup_payload["integrity"] == "ok"

    # Add a second user after backup.
    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        create_user(engine, username="bob", password="very-secure-password-2", admin=False, display_name="Bob")
        assert UserStore(engine).count() == 2
    finally:
        engine.dispose()

    # `--list --json`
    list_args = parser.parse_args(["server", "backup", "--list", "--json"])
    assert command_server(list_args, paths, console) == 0
    listed = json.loads(capsys.readouterr().out)["backups"]
    assert any(Path(entry["path"]) == backup_path for entry in listed)

    # `--restore` without `--yes` must fail cleanly.
    restore_no_yes = parser.parse_args(["server", "backup", "--restore", str(backup_path), "--json"])
    assert command_server(restore_no_yes, paths, console) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False

    # `--restore PATH --yes` restores state to only "alice" and creates pre-restore snapshot.
    restore_yes = parser.parse_args(["server", "backup", "--restore", str(backup_path), "--yes", "--json"])
    assert command_server(restore_yes, paths, console) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["ok"] is True
    assert restored["pre_restore_backup"] is not None
    assert Path(restored["pre_restore_backup"]).is_file()

    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        usernames = [u.username for u in UserStore(engine).list()]
        assert usernames == ["alice"]
    finally:
        engine.dispose()


def test_user_invite_and_token_cli_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _make_paths(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ORIN_PUBLIC_URL", "https://orin.example.com")

    parser = build_parser()
    console, out, err = _capture_console()

    # Initialize DB via server init
    assert command_server(
        parser.parse_args(["server", "init", "--public-url", "https://orin.example.com", "--non-interactive"]),
        paths,
        console,
    ) == 0
    out.clear()

    # Seed admin + member + a paired device for member
    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        create_user(engine, username="admin1", password="admin-password-123", admin=True, display_name="Admin One")
        member = create_user(engine, username="maria", password="member-password-123", admin=False, display_name="Maria")
        devices = DeviceSessionStore(engine)
        issued = devices.create_pairing_code(member.user_id, server_url="https://orin.example.com")
        devices.pair_with_code(
            issued.pairing_code,
            device_name="Pixel 9",
            platform="android",
        )
        assert len(devices.list_for_user(member.user_id)) == 1
    finally:
        engine.dispose()

    # 1. `orin user list --json`
    assert command_user(parser.parse_args(["user", "list", "--json"]), paths, console) == 0
    listed_users = json.loads(capsys.readouterr().out)
    assert [u["username"] for u in listed_users] == ["admin1", "maria"]

    # 2. `orin user disable maria` revokes devices + marks inactive, then `enable maria`
    assert command_user(parser.parse_args(["user", "disable", "maria"]), paths, console) == 0
    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        users = UserStore(engine)
        found = users.find_for_login("maria")
        assert found is not None and found[0].active is False
        assert DeviceSessionStore(engine).list_for_user(found[0].user_id) == []
    finally:
        engine.dispose()

    assert command_user(parser.parse_args(["user", "enable", "maria"]), paths, console) == 0
    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        found = UserStore(engine).find_for_login("maria")
        assert found is not None and found[0].active is True
    finally:
        engine.dispose()

    # 3. `orin user quota maria --daily-usd 3.5 --json`
    assert command_user(parser.parse_args(["user", "quota", "maria", "--daily-usd", "3.5", "--json"]), paths, console) == 0
    quota_payload = json.loads(capsys.readouterr().out)
    assert quota_payload["username"] == "maria"
    assert quota_payload["cost_limit_usd"] == pytest.approx(3.5)
    assert quota_payload["allowed"] is True

    # 4. `orin invite create`, `list`, `revoke`
    out.clear()
    assert command_invite(
        parser.parse_args(
            [
                "invite",
                "create",
                "--name",
                "Carlos",
                "--role",
                "member",
                "--locale",
                "pt-BR",
                "--lang",
                "Portuguese",
                "--max-uses",
                "2",
                "--expires-days",
                "5",
                "--daily-budget-usd",
                "4.0",
            ]
        ),
        paths,
        console,
    ) == 0
    assert any("https://orin.example.com/invite/orin_inv_" in line for line in out)

    assert command_invite(parser.parse_args(["invite", "list", "--json"]), paths, console) == 0
    invites_payload = json.loads(capsys.readouterr().out)
    active_invites = [i for i in invites_payload if not i["revoked"]]
    assert len(active_invites) == 1
    invite_id = active_invites[0]["invite_id"]
    assert active_invites[0]["suggested_display_name"] == "Carlos"
    assert active_invites[0]["default_ui_locale"] == "pt-BR"
    assert active_invites[0]["max_uses"] == 2

    assert command_invite(parser.parse_args(["invite", "revoke", invite_id]), paths, console) == 0
    assert command_invite(parser.parse_args(["invite", "revoke", invite_id]), paths, console) == 1

    # 5. `orin token create`, `list`, `revoke`
    assert command_token(
        parser.parse_args(
            [
                "token",
                "create",
                "maria",
                "--name",
                "Android Pulse",
                "--scopes",
                "pulse:read,pulse:interact",
                "--expires-days",
                "30",
                "--json",
            ]
        ),
        paths,
        console,
    ) == 0
    pat_created = json.loads(capsys.readouterr().out)
    assert pat_created["token"].startswith("orin_pat_")
    assert pat_created["scopes"] == ["pulse:interact", "pulse:read"]
    cred_ref = pat_created["credential_ref"]

    assert command_token(parser.parse_args(["token", "list", "maria", "--json"]), paths, console) == 0
    pats_listed = json.loads(capsys.readouterr().out)
    assert len(pats_listed) == 1
    assert pats_listed[0]["credential_ref"] == cred_ref

    assert command_token(parser.parse_args(["token", "revoke", "maria", cred_ref]), paths, console) == 0
    assert command_token(parser.parse_args(["token", "list", "maria", "--json"]), paths, console) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert not err or all("already revoked" in msg for msg in err)


def test_rt1_06_user_quota_upserts_acceptance_without_mutating_multi_use_invite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _make_paths(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("ORIN_PUBLIC_URL", "https://orin.example.com")

    parser = build_parser()
    console, out, err = _capture_console()

    assert command_server(
        parser.parse_args(["server", "init", "--public-url", "https://orin.example.com", "--non-interactive"]),
        paths,
        console,
    ) == 0
    out.clear()

    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        users = UserStore(engine)
        invites = InviteStore(engine)
        admin = create_user(engine, username="admin1", password="admin-password-123", admin=True)
        created_invite = invites.create(
            created_by_user_id=admin.user_id,
            role="member",
            use_shared_ai_pool=True,
            daily_budget_usd=4.0,
            max_uses=3,
            server_url="https://orin.example.com",
        )
        user1, _ = invites.accept(
            created_invite.token,
            username="user1",
            password="user1-password-123",
            users=users,
        )
        user2, _ = invites.accept(
            created_invite.token,
            username="user2",
            password="user2-password-123",
            users=users,
        )
        user3 = create_user(engine, username="user3", password="user3-password-123", admin=False)
        invite_id = created_invite.invite.invite_id
        invite_token = created_invite.token
    finally:
        engine.dispose()

    # Override user1's quota via CLI (existing acceptance row) and user3's quota (no acceptance row yet).
    assert command_user(
        parser.parse_args(["user", "quota", "user1", "--daily-usd", "0.50", "--json"]),
        paths,
        console,
    ) == 0
    user1_quota = json.loads(capsys.readouterr().out)
    assert user1_quota["username"] == "user1"
    assert user1_quota["cost_limit_usd"] == pytest.approx(0.50)

    assert command_user(
        parser.parse_args(["user", "quota", "user3", "--daily-usd", "1.25", "--json"]),
        paths,
        console,
    ) == 0
    user3_quota = json.loads(capsys.readouterr().out)
    assert user3_quota["username"] == "user3"
    assert user3_quota["cost_limit_usd"] == pytest.approx(1.25)

    engine = create_local_engine(sqlite_url(paths.data / "orin.db"))
    try:
        budget = SharedPoolBudgetService(engine)
        allowance_1 = budget.check_allowance(user1.user_id, raise_on_exceeded=False)
        allowance_2 = budget.check_allowance(user2.user_id, raise_on_exceeded=False)
        allowance_3 = budget.check_allowance(user3.user_id, raise_on_exceeded=False)
        assert allowance_1.cost_limit_usd == pytest.approx(0.50)
        assert allowance_2.cost_limit_usd == pytest.approx(4.0)
        assert allowance_3.cost_limit_usd == pytest.approx(1.25)

        # security_invites must remain untouched (no mutation and no synthetic rows).
        with engine.connect() as conn:
            rows = conn.execute(select(security_invites)).mappings().all()
        assert len(rows) == 1
        assert rows[0]["invite_id"] == invite_id
        assert Decimal(str(rows[0]["daily_budget_usd"])) == Decimal("4.0000")

        # Future invitee accepting the same multi-use invite still gets the original $4.00 budget.
        user4, _ = InviteStore(engine).accept(
            invite_token,
            username="user4",
            password="user4-password-123",
            users=UserStore(engine),
        )
        allowance_4 = budget.check_allowance(user4.user_id, raise_on_exceeded=False)
        assert allowance_4.cost_limit_usd == pytest.approx(4.0)
    finally:
        engine.dispose()
    assert not err
