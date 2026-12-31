"""Unit and API tests for multi-account CLI provider routing, SSH remote execution and storage."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import io
from collections.abc import Mapping, Sequence
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from typing import Any

from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine, inspect as sa_inspect, select

from agentos.api.gateway import ApiServices, create_app
from agentos.api.security import AuthenticatedPrincipal, InMemorySecurityService
from agentos.persistence.postgres.cli_provider_accounts import (
    PostgresCliProviderAccountStore,
)
from agentos.persistence.postgres.schema import (
    cli_provider_accounts,
    create_engine_for_tests,
    metadata,
)
from agentos.persistence.sqlite import create_local_engine
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.providers.antigravity_cli.adapter import AntigravityCliAdapter
from agentos.providers.antigravity_cli.command import build_isolated_antigravity_env
from agentos.cli_accounts.auth_and_probe import (
    AccountProbeResult,
    parse_signed_in_email,
    summarize_agy_usage_json,
)
from agentos.cli_accounts.models import SshRouteSpec
from agentos.cli_accounts.remote_ssh import (
    SshRouteProbeResult,
    build_remote_turn_launch,
    probe_ssh_routes,
)
from agentos.cli_accounts.routing import (
    quota_group_for_model,
    resolve_account_decision,
)
from agentos.cli_accounts.security import (
    build_ssh_base_argv,
    extract_oauth_code,
    mask_proxy_url,
    validate_isolated_profile_dir,
    validate_proxy_url,
    validate_ssh_host,
)
from agentos.cli_accounts.service import CliAccountService
from agentos.providers.claude_cli.native_loop import NativeTurnRequest, start_native_turn_for_provider
from agentos.providers.claude_cli.provider import ClaudeCliProvider


def _make_engine():
    engine = create_engine_for_tests()
    metadata.create_all(engine)
    return engine


def _make_cipher() -> ProviderSecretCipher:
    return ProviderSecretCipher("test-cli-accounts-master-key")


def test_alembic_0090_upgrade_downgrade_upgrade_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_0090.db"
    db_url = f"sqlite:///{db_file.as_posix()}"
    cfg = AlembicConfig(str(Path(__file__).resolve().parents[3] / "alembic.ini"))
    cfg.set_main_option("sqlalchemy.url", db_url)

    alembic_command.upgrade(cfg, "head")
    engine = create_engine(db_url)
    try:
        tables = set(sa_inspect(engine).get_table_names())
        assert "cli_provider_accounts" in tables
        assert "cli_account_routing_prefs" in tables
        assert "cli_conversation_account_bindings" in tables
    finally:
        engine.dispose()

    alembic_command.downgrade(cfg, "0089_conversation_orin_pc")
    engine = create_engine(db_url)
    try:
        tables = set(sa_inspect(engine).get_table_names())
        assert "cli_provider_accounts" not in tables
        assert "cli_account_routing_prefs" not in tables
        assert "cli_conversation_account_bindings" not in tables
    finally:
        engine.dispose()

    alembic_command.upgrade(cfg, "head")
    engine = create_engine(db_url)
    try:
        tables = set(sa_inspect(engine).get_table_names())
        assert "cli_provider_accounts" in tables
        assert "cli_account_routing_prefs" in tables
        assert "cli_conversation_account_bindings" in tables
    finally:
        engine.dispose()


def test_security_validators_reject_injection_and_mask_proxy() -> None:
    assert validate_ssh_host("vps-primary.internal") == "vps-primary.internal"
    assert validate_ssh_host("10.0.0.5") == "10.0.0.5"
    for bad in ("-oProxyCommand=calc", "host;rm -rf /", "host name", "", "-p22"):
        with pytest.raises(ValueError):
            validate_ssh_host(bad)

    assert validate_proxy_url("socks5://alice:s3cr3t@127.0.0.1:1080") == "socks5://alice:s3cr3t@127.0.0.1:1080"
    assert mask_proxy_url("socks5://alice:s3cr3t@127.0.0.1:1080") == "socks5://***@127.0.0.1:1080"
    assert "s3cr3t" not in (mask_proxy_url("socks5://alice:s3cr3t@127.0.0.1:1080") or "")
    assert mask_proxy_url("http://proxy.local:8080") == "http://proxy.local:8080"
    with pytest.raises(ValueError):
        validate_proxy_url("ftp://example.com:21")

    with pytest.raises(ValueError):
        validate_isolated_profile_dir(str(Path.home()))
    with pytest.raises(ValueError):
        validate_isolated_profile_dir(str(Path.home() / ".gemini"))

    assert extract_oauth_code("4/0AbcXYZ123") == "4/0AbcXYZ123"
    assert (
        extract_oauth_code("https://antigravity.google/oauth-callback?state=abc&code=4%2F0Code99")
        == "4/0Code99"
    )
    with pytest.raises(ValueError):
        extract_oauth_code("https://antigravity.google/oauth-callback?state=only")

    route = SshRouteSpec(name="primary", label="VPS", ssh_host="vps-a", ssh_port=2222, ssh_user="ops")
    argv = build_ssh_base_argv(route, reverse_forwards=((45123, 49200),))
    assert argv[0] == "ssh"
    assert "-R" in argv
    assert "127.0.0.1:45123:127.0.0.1:49200" in argv
    assert argv[-1] == "ops@vps-a"


def test_build_isolated_antigravity_env_supports_isolated_profile_and_proxy(tmp_path: Path) -> None:
    profile = tmp_path / "isolated-acc"
    env = build_isolated_antigravity_env(
        {"PATH": "/usr/bin", "GEMINI_API_KEY": "should-be-stripped"},
        profile_home=profile,
        force_file_token_storage=True,
        proxy_url="socks5://user:pass@127.0.0.1:1080",
    )
    assert "GEMINI_API_KEY" not in env
    assert env["HOME"] == str(profile)
    assert env["USERPROFILE"] == str(profile)
    assert env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"
    assert env["HTTPS_PROXY"] == "socks5://user:pass@127.0.0.1:1080"
    assert "127.0.0.1" in env["NO_PROXY"]


def test_store_encrypts_proxy_and_enforces_single_local_default(tmp_path: Path) -> None:
    engine = _make_engine()
    store = PostgresCliProviderAccountStore(engine, cipher=_make_cipher())

    local_acc = store.create_account(
        user_id="user-1",
        provider="google-antigravity",
        label="PC Local",
        account_kind="local_default",
    )
    assert local_acc.account_kind == "local_default"
    assert local_acc.status == "active"

    with pytest.raises(ValueError, match="local_default"):
        store.create_account(
            user_id="user-1",
            provider="google-antigravity",
            label="Duplicate Local",
            account_kind="local_default",
        )

    iso_acc = store.create_account(
        user_id="user-1",
        provider="google-antigravity",
        label="Conta Isolada",
        account_kind="local_isolated",
        config={"profile_dir": str(tmp_path / "cli-accounts" / "iso-1")},
        proxy_url="socks5://alice:topsecret@10.0.0.2:1080",
    )
    assert iso_acc.has_proxy is True
    assert iso_acc.proxy_url_masked == "socks5://***@10.0.0.2:1080"
    assert "topsecret" not in json.dumps(iso_acc.to_public_dict())

    with engine.connect() as conn:
        raw_ct = conn.execute(
            select(cli_provider_accounts.c.proxy_url_ciphertext).where(
                cli_provider_accounts.c.id == iso_acc.id
            )
        ).scalar_one()
    assert raw_ct.startswith("enc:v2:")
    assert "topsecret" not in raw_ct
    assert (
        store.decrypt_proxy_url("user-1", "google-antigravity", iso_acc.id)
        == "socks5://alice:topsecret@10.0.0.2:1080"
    )
    # Cross-user decryption must return None.
    assert store.decrypt_proxy_url("user-2", "google-antigravity", iso_acc.id) is None


def test_routing_sticky_cache_threshold_switch_and_overrides() -> None:
    engine = _make_engine()
    store = PostgresCliProviderAccountStore(engine, cipher=_make_cipher())

    acc_vps = store.create_account(
        user_id="u1",
        provider="google-antigravity",
        label="VPS Conta 2",
        account_kind="ssh_remote",
        config={"ssh_host": "vps-1"},
        email="acc2@example.com",
    )
    acc_local = store.create_account(
        user_id="u1",
        provider="google-antigravity",
        label="PC Conta 1",
        account_kind="local_default",
        email="acc1@example.com",
    )
    store.update_runtime_state(
        user_id="u1",
        provider="google-antigravity",
        account_id=acc_vps.id,
        status="active",
        last_quota={"groups": {"gemini": {"weekly_used_pct": 12.0, "five_hour_used_pct": 10.0}}},
    )
    store.update_runtime_state(
        user_id="u1",
        provider="google-antigravity",
        account_id=acc_local.id,
        status="active",
        last_quota={"groups": {"gemini": {"weekly_used_pct": 40.0, "five_hour_used_pct": 15.0}}},
    )
    prefs = store.save_routing_prefs(
        user_id="u1",
        provider="google-antigravity",
        mode="auto",
        primary_account_id=acc_vps.id,
        weekly_switch_pct=85,
        five_hour_switch_pct=80,
        sticky_by_conversation=True,
    )

    accounts = store.list_accounts("u1", "google-antigravity")
    # 1. Primary chosen when under threshold; local included as failover candidate.
    dec1 = resolve_account_decision(accounts, prefs, None, model="gemini-4-neon-xhigh")
    assert dec1.account is not None and dec1.account.id == acc_vps.id
    assert [c.id for c in dec1.ordered_candidates] == [acc_vps.id, acc_local.id]
    assert dec1.switched_by_quota is False

    # 2. Sticky conversation keeps acc_local even though acc_vps is primary (preserves cache).
    store.record_turn_account(
        user_id="u1",
        provider="google-antigravity",
        conversation_id="conv-1",
        account_id=acc_local.id,
        route="local",
    )
    binding = store.get_conversation_binding("u1", "google-antigravity", "conv-1")
    dec_sticky = resolve_account_decision(accounts, prefs, binding, model="gemini-4-neon-xhigh")
    assert dec_sticky.account is not None and dec_sticky.account.id == acc_local.id
    assert "sticky" in dec_sticky.reason

    # 3. Primary crosses 85% weekly threshold -> new conversation automatically switches to acc_local.
    store.update_runtime_state(
        user_id="u1",
        provider="google-antigravity",
        account_id=acc_vps.id,
        last_quota={"groups": {"gemini": {"weekly_used_pct": 88.0, "five_hour_used_pct": 20.0}}},
    )
    accounts_updated = store.list_accounts("u1", "google-antigravity")
    dec_switch = resolve_account_decision(accounts_updated, prefs, None, model="gemini-4-neon-xhigh")
    assert dec_switch.account is not None and dec_switch.account.id == acc_local.id
    assert dec_switch.switched_by_quota is True

    # 4. Per-conversation fixed override beats global mode without altering global prefs.
    store.save_conversation_override(
        user_id="u1",
        provider="google-antigravity",
        conversation_id="conv-2",
        mode="fixed",
        fixed_account_id=acc_vps.id,
    )
    binding2 = store.get_conversation_binding("u1", "google-antigravity", "conv-2")
    dec_conv = resolve_account_decision(accounts_updated, prefs, binding2, model="gemini-4-neon-xhigh")
    assert dec_conv.account is not None and dec_conv.account.id == acc_vps.id
    assert dec_conv.effective_mode == "fixed_conversation"

    # 5. Cooldown skips primary and picks fallback.
    assert quota_group_for_model("claude-opus-5-5") == "claude_gpt"
    assert quota_group_for_model("gemini-4-neon-xhigh") == "gemini"
    store.update_runtime_state(
        user_id="u1",
        provider="google-antigravity",
        account_id=acc_vps.id,
        last_quota={"groups": {"gemini": {"weekly_used_pct": 10.0, "five_hour_used_pct": 10.0}}},
        cooldown_seconds=300,
    )
    accounts_cd = store.list_accounts("u1", "google-antigravity")
    dec_cd = resolve_account_decision(
        accounts_cd,
        prefs,
        None,
        model="gemini-4-neon-xhigh",
        now=datetime.now(UTC) + timedelta(seconds=5),
    )
    assert dec_cd.account is not None and dec_cd.account.id == acc_local.id


def test_remote_ssh_route_failover_and_media_staging(tmp_path: Path) -> None:
    routes = (
        SshRouteSpec(name="primary", label="VPS Direta", ssh_host="vps-direct"),
        SshRouteSpec(name="bridge", label="Ponte VPS 2", ssh_host="vps-bridge"),
    )

    calls: list[list[str]] = []

    def fake_run(argv, **_kwargs):
        calls.append(list(argv))
        if argv[-2] == "vps-direct":
            return subprocess.CompletedProcess(argv, 255, "", "Connection timed out")
        return subprocess.CompletedProcess(argv, 0, "", "")

    res = probe_ssh_routes(routes, run_fn=fake_run)
    assert res.ok is True
    assert res.route is not None and res.route.name == "bridge"
    assert len(res.checked_routes) == 2

    img_path = tmp_path / "sample.png"
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (200, 10, 10)).save(buf, format="PNG")
    img_path.write_bytes(buf.getvalue())
    txt_path = tmp_path / "not_media.txt"
    txt_path.write_text("should not be staged", encoding="utf-8")

    engine = _make_engine()
    store = PostgresCliProviderAccountStore(engine, cipher=_make_cipher())
    acc = store.create_account(
        user_id="u1",
        provider="google-antigravity",
        label="VPS",
        account_kind="ssh_remote",
        config={"ssh_host": "vps-direct", "remote_home": "~/.orin-conta2"},
    )
    launch = build_remote_turn_launch(
        acc,
        res.route,
        system_prompt="Super secret system instructions",
        model="gemini-4-neon-xhigh",
        effort="xhigh",
        mcp_url="http://127.0.0.1:49200/mcp",
        mcp_token="bearer-ephemeral-xyz",
        media_paths=[img_path, txt_path],
        stage_media=True,
        remote_mcp_port=44111,
    )
    # Secrets must NEVER appear in argv, and compressed runner argv stays well under Windows CreateProcess limits.
    joined_argv = " ".join(launch.argv)
    assert "bearer-ephemeral-xyz" not in joined_argv
    assert "Super secret system instructions" not in joined_argv
    assert len(joined_argv) < 16_000
    assert "127.0.0.1:44111:127.0.0.1:49200" in launch.argv
    assert launch.staged_media_count == 1

    setup = json.loads(launch.setup_line)
    assert setup["mcp_token"] == "bearer-ephemeral-xyz"
    assert setup["mcp_url"] == "http://127.0.0.1:44111/mcp"
    assert len(setup["media_files"]) == 1
    assert setup["media_files"][0]["rel_name"].endswith(".png")


def test_parse_signed_in_email_and_usage_summary() -> None:
    assert parse_signed_in_email("Signed in as alice@example.com (Google OAuth).") == "alice@example.com"
    assert parse_signed_in_email("Not signed in.") is None

    usage_payload = {
        "status": "SUCCESS",
        "command": {
            "name": "usage",
            "data": {
                "groups": [
                    {
                        "name": "Gemini Models",
                        "description": "gemini-4-neon",
                        "buckets": [
                            {"window": "weekly", "remaining_fraction": 0.92, "reset_time": "2026-12-25T00:00:00Z"},
                            {"window": "five_hour", "remaining_fraction": 0.85, "reset_time": "2026-12-18T18:00:00Z"},
                        ],
                    }
                ],
            },
        },
    }
    summary = summarize_agy_usage_json(json.dumps(usage_payload))
    assert summary is not None
    gemini = summary["groups"]["gemini"]
    assert gemini["weekly_used_pct"] == 8.0
    assert gemini["weekly_remaining_pct"] == 92.0
    assert gemini["five_hour_used_pct"] == 15.0


def test_native_loop_routes_ssh_remote_and_records_sticky(tmp_path: Path) -> None:
    engine = _make_engine()
    route = SshRouteSpec(name="primary", label="VPS", ssh_host="vps-host")

    def fake_ssh_probe(routes):
        return SshRouteProbeResult(ok=True, route=routes[0], latency_ms=22)

    svc = CliAccountService(engine, cipher=_make_cipher(), ssh_probe_fn=fake_ssh_probe)
    acc_remote = svc.create_account(
        user_id="user-remote",
        provider="google-antigravity",
        label="VPS Conta 2",
        account_kind="ssh_remote",
        config={"ssh_host": "vps-host"},
        email="remote@example.com",
    )
    svc.store.update_runtime_state(
        user_id="user-remote",
        provider="google-antigravity",
        account_id=acc_remote.id,
        status="active",
    )

    captured: dict[str, Any] = {}

    class _FakeStdin:
        def __init__(self) -> None:
            self.writes: list[str] = []
            self.closed = False

        def write(self, data: str) -> int:
            self.writes.append(data)
            return len(data)

        def flush(self) -> None:
            pass

        def close(self) -> None:
            self.closed = True

    class _FakeProc:
        def __init__(self, argv, **kwargs) -> None:
            captured["argv"] = list(argv)
            captured["env"] = dict(kwargs.get("env") or {})
            self.stdin = _FakeStdin()
            self._lines = [
                json.dumps({"event": "init", "init": {"conversation_id": "agy-c1", "model": "gemini-4-neon-xhigh"}}) + "\n",
                json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "OK_REMOTE", "conversation_id": "agy-c1"}}) + "\n",
            ]
            self.stdout = io.StringIO("".join(self._lines))
            self.stderr = io.StringIO("")
            self.pid = 99999
            captured["stdin"] = self.stdin

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    provider = ClaudeCliProvider(
        model="gemini-4-neon-xhigh",
        adapter=AntigravityCliAdapter(),
        popen_factory=_FakeProc,
        cli_account_service=svc,
        account_user_id="user-remote",
        account_provider_id="google-antigravity",
    )

    class _NoopSink:
        def on_init(self, init) -> None:
            pass

        def on_text(self, text: str) -> None:
            pass

        def on_thinking(self, text: str) -> None:
            pass

        def on_tool_use_started(self, *args, **kwargs) -> None:
            pass

        def on_tool_input_progress(self, *args, **kwargs) -> None:
            pass

        def on_tool_use_complete(self, *args, **kwargs) -> None:
            pass

        def on_assistant_usage(self, *args, **kwargs) -> None:
            pass

        def on_compacted(self) -> None:
            pass

        def on_rate_limit(self, state) -> None:
            pass

    req = NativeTurnRequest(
        system_prompt="System prompt for remote test",
        prior_history="Earlier turn context: ZEBRA-9421",
        user_content=[{"type": "text", "text": "ping"}],
        executor=SimpleNamespace(list_tools=lambda: [], is_known_tool=lambda _n: False, call_tool=lambda _r: None),
        model="gemini-4-neon-xhigh",
        effort="xhigh",
        max_turns=3,
        cwd=tmp_path,
        conversation_id="conv-ssh-1",
        user_id="user-remote",
        workspace_root=tmp_path,
        deadline_monotonic=1e12,
        cancel_check=lambda: False,
    )
    handle = start_native_turn_for_provider(provider, req)
    try:
        outcome = handle.run_until_result(_NoopSink())
    finally:
        handle.close()

    assert outcome.final_text == "OK_REMOTE"
    assert captured["argv"][0] == "ssh"
    assert route.ssh_host in captured["argv"]
    # First write is encrypted setup JSON line, second is initial stream-json turn payload.
    assert len(captured["stdin"].writes) == 2
    setup_obj = json.loads(captured["stdin"].writes[0])
    assert setup_obj["model"] == "gemini-4-neon-xhigh"
    assert "System prompt for remote test" in setup_obj["system_prompt"]
    assert "ZEBRA-9421" in setup_obj["system_prompt"]

    binding = svc.store.get_conversation_binding("user-remote", "google-antigravity", "conv-ssh-1")
    assert binding is not None
    assert binding.sticky_account_id == acc_remote.id
    assert binding.last_route == "ssh:primary"


def test_cli_accounts_rest_api_end_to_end(tmp_path: Path) -> None:
    engine = create_local_engine(f"sqlite:///{(tmp_path / 'cli_accounts_api.db').as_posix()}")
    metadata.create_all(engine)

    def fake_probe(account, *, proxy_url=None):
        return AccountProbeResult(
            ok=True,
            authenticated=True,
            email=account.email or f"{account.id}@example.com",
            status="active",
            quota={"observed_at": datetime.now(UTC).isoformat(), "groups": {"gemini": {"weekly_used_pct": 5.0, "weekly_remaining_pct": 95.0, "five_hour_used_pct": 2.0, "five_hour_remaining_pct": 98.0}}},
            health={"ok": True, "route": "local" if account.is_local else "primary", "latency_ms": 18},
            error=None,
        )

    class _FakeLoginManager:
        def start_login(self, account, *, proxy_url=None):
            if account.account_kind == "local_default":
                raise ValueError("disabled for local_default")
            return {
                "session_id": "clilogin_test123",
                "auth_url": "https://accounts.google.com/o/oauth2/auth?client_id=test",
                "expires_at": datetime.now(UTC).isoformat(),
                "expires_in_seconds": 300,
            }

        def complete_login(self, *, user_id, account_id, session_id, code_or_url):
            assert session_id == "clilogin_test123"
            assert extract_oauth_code(code_or_url) == "4/0CODE"
            return {"ok": True, "email": "oauth-user@example.com", "output": "ok"}

        def shutdown(self):
            pass

    svc = CliAccountService(
        engine,
        cipher=_make_cipher(),
        probe_fn=fake_probe,
        login_manager=_FakeLoginManager(),  # type: ignore[arg-type]
    )
    security = InMemorySecurityService()
    security.add_pat(
        "pat-test-user",
        AuthenticatedPrincipal(
            user_id="user-e2e",
            credential_ref="pat-e2e",
            scopes=frozenset({"api"}),
        ),
    )
    app = create_app(ApiServices(security=security, cli_accounts=svc))
    client = TestClient(app, headers={"Authorization": "Bearer pat-test-user"})

    # Create local_default + ssh_remote accounts
    r1 = client.post(
        "/v1/providers/google-antigravity/accounts",
        json={"label": "PC Local", "account_kind": "local_default"},
    )
    assert r1.status_code == 201, r1.text
    a1_id = r1.json()["account"]["id"]

    r2 = client.post(
        "/v1/providers/google-antigravity/accounts",
        json={
            "label": "VPS Principal",
            "account_kind": "ssh_remote",
            "config": {
                "ssh_host": "vps-main",
                "ssh_user": "ops",
                "ssh_port": 2222,
                "remote_home": "~/.orin-conta2",
                "fallback_routes": [{"label": "Ponte VPS 2", "ssh_host": "vps-bridge"}],
            },
        },
    )
    assert r2.status_code == 201, r2.text
    a2_id = r2.json()["account"]["id"]

    # Login start refused on local_default, succeeds on ssh_remote
    assert (
        client.post(f"/v1/providers/google-antigravity/accounts/{a1_id}/login/start").status_code
        == 400
    )
    ls = client.post(f"/v1/providers/google-antigravity/accounts/{a2_id}/login/start")
    assert ls.status_code == 200
    assert ls.json()["session_id"] == "clilogin_test123"

    lc = client.post(
        f"/v1/providers/google-antigravity/accounts/{a2_id}/login/complete",
        json={"session_id": "clilogin_test123", "code_or_url": "https://antigravity.google/oauth-callback?code=4%2F0CODE"},
    )
    assert lc.status_code == 200
    assert lc.json()["account"]["status"] == "active"

    # Refresh all quotas
    ref = client.post("/v1/providers/google-antigravity/accounts/refresh-quotas")
    assert ref.status_code == 200
    assert len(ref.json()["accounts"]) == 2

    # Switch globally to fixed account 2, then per-conversation override to account 1
    rg = client.put(
        "/v1/providers/google-antigravity/accounts/routing",
        json={"scope": "global", "mode": "fixed", "account_id": a2_id, "weekly_switch_pct": 85},
    )
    assert rg.status_code == 200
    assert rg.json()["decision"]["account_id"] == a2_id

    rc = client.put(
        "/v1/providers/google-antigravity/accounts/routing",
        json={"scope": "conversation", "conversation_id": "chat_abc", "mode": "fixed", "account_id": a1_id},
    )
    assert rc.status_code == 200
    assert rc.json()["decision"]["account_id"] == a1_id
    assert rc.json()["decision"]["effective_mode"] == "fixed_conversation"

    # Global remains on account 2
    ov_global = client.get("/v1/providers/google-antigravity/accounts")
    assert ov_global.status_code == 200
    assert ov_global.json()["decision"]["account_id"] == a2_id

    # Delete account 2 cleans up fixed reference back to auto
    assert client.delete(f"/v1/providers/google-antigravity/accounts/{a2_id}").status_code == 204
    ov_after = client.get("/v1/providers/google-antigravity/accounts").json()
    assert len(ov_after["accounts"]) == 1
    assert ov_after["routing"]["mode"] == "auto"


def test_m1_profile_dir_ignores_client_input_isolates_two_users_rejects_symlinks_and_purges_safely(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M1: client-supplied profile_dir is ignored, cross-user targeting and symlink escapes fail, purge stays exact."""
    from sqlalchemy import update as sa_update
    from agentos.cli_accounts.auth_and_probe import build_local_account_env
    from agentos.cli_accounts.security import default_isolated_profile_dir

    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path))
    engine = create_local_engine(f"sqlite:///{(tmp_path / 'm1_two_users.db').as_posix()}")
    metadata.create_all(engine)
    try:
        svc = CliAccountService(engine, cipher=_make_cipher())
        security = InMemorySecurityService()
        security.add_pat(
            "pat-user-a",
            AuthenticatedPrincipal(user_id="user-a", credential_ref="pat-a", scopes=frozenset({"api"})),
        )
        security.add_pat(
            "pat-user-b",
            AuthenticatedPrincipal(user_id="user-b", credential_ref="pat-b", scopes=frozenset({"api"})),
        )
        app = create_app(ApiServices(security=security, cli_accounts=svc))
        client_a = TestClient(app, headers={"Authorization": "Bearer pat-user-a"})
        client_b = TestClient(app, headers={"Authorization": "Bearer pat-user-b"})

        # User A creates an isolated account while trying to pass an arbitrary profile_dir.
        arbitrary_dir = tmp_path / "arbitrary-outside"
        arbitrary_dir.mkdir(parents=True, exist_ok=True)
        ra = client_a.post(
            "/v1/providers/google-antigravity/accounts",
            json={
                "label": "Conta A",
                "account_kind": "local_isolated",
                "config": {"profile_dir": str(arbitrary_dir)},
            },
        )
        assert ra.status_code == 201, ra.text
        acc_a = ra.json()["account"]
        expected_a = default_isolated_profile_dir("google-antigravity", acc_a["id"]).resolve()
        assert Path(acc_a["config"]["profile_dir"]).resolve() == expected_a
        expected_a.mkdir(parents=True, exist_ok=True)
        secret_a = expected_a / "oauth_creds.json"
        secret_a.write_text('{"token":"user-a-secret"}', encoding="utf-8")

        # User B tries to point create AND PATCH at User A's profile_dir.
        rb = client_b.post(
            "/v1/providers/google-antigravity/accounts",
            json={
                "label": "Conta B",
                "account_kind": "local_isolated",
                "config": {"profile_dir": str(expected_a)},
            },
        )
        assert rb.status_code == 201, rb.text
        acc_b = rb.json()["account"]
        expected_b = default_isolated_profile_dir("google-antigravity", acc_b["id"]).resolve()
        assert Path(acc_b["config"]["profile_dir"]).resolve() == expected_b
        assert expected_b != expected_a

        rb_patch = client_b.patch(
            f"/v1/providers/google-antigravity/accounts/{acc_b['id']}",
            json={"config": {"profile_dir": str(expected_a)}},
        )
        assert rb_patch.status_code == 200, rb_patch.text
        assert Path(rb_patch.json()["account"]["config"]["profile_dir"]).resolve() == expected_b

        # Tampering DB config_json to point B to A's dir or cli-accounts root must be refused on use and purge.
        with engine.begin() as conn:
            conn.execute(
                sa_update(cli_provider_accounts)
                .where(cli_provider_accounts.c.id == acc_b["id"])
                .values(config_json=json.dumps({"profile_dir": str(expected_a)}))
            )
        tampered_b = svc.store.get_account("user-b", "google-antigravity", acc_b["id"])
        assert tampered_b is not None
        with pytest.raises(ValueError, match="managed account directory"):
            build_local_account_env(tampered_b)

        # Purge on tampered account must NOT delete User A's folder.
        del_tampered = client_b.delete(
            f"/v1/providers/google-antigravity/accounts/{acc_b['id']}?purge_profile_dir=true"
        )
        assert del_tampered.status_code == 204
        assert expected_a.exists() and secret_a.exists()

        # Tampering to parent cli-accounts dir must also NOT wipe cli-accounts.
        rb2 = client_b.post(
            "/v1/providers/google-antigravity/accounts",
            json={"label": "Conta B2", "account_kind": "local_isolated"},
        )
        assert rb2.status_code == 201
        acc_b2_id = rb2.json()["account"]["id"]
        with engine.begin() as conn:
            conn.execute(
                sa_update(cli_provider_accounts)
                .where(cli_provider_accounts.c.id == acc_b2_id)
                .values(config_json=json.dumps({"profile_dir": str(tmp_path / "cli-accounts")}))
            )
        assert (
            client_b.delete(
                f"/v1/providers/google-antigravity/accounts/{acc_b2_id}?purge_profile_dir=true"
            ).status_code
            == 204
        )
        assert expected_a.exists() and secret_a.exists()

        # Legitimate purge removes ONLY B3's exact derived directory and leaves A untouched.
        rb3 = client_b.post(
            "/v1/providers/google-antigravity/accounts",
            json={"label": "Conta B3", "account_kind": "local_isolated"},
        )
        assert rb3.status_code == 201
        acc_b3_id = rb3.json()["account"]["id"]
        expected_b3 = default_isolated_profile_dir("google-antigravity", acc_b3_id).resolve()
        expected_b3.mkdir(parents=True, exist_ok=True)
        (expected_b3 / "marker.txt").write_text("b3", encoding="utf-8")
        assert (
            client_b.delete(
                f"/v1/providers/google-antigravity/accounts/{acc_b3_id}?purge_profile_dir=true"
            ).status_code
            == 204
        )
        assert not expected_b3.exists()
        assert expected_a.exists() and secret_a.exists()

        # Symlink rejection on validate_isolated_profile_dir and build_isolated_antigravity_env.
        rb4 = client_b.post(
            "/v1/providers/google-antigravity/accounts",
            json={"label": "Conta B4", "account_kind": "local_isolated"},
        )
        assert rb4.status_code == 201
        acc_b4_id = rb4.json()["account"]["id"]
        expected_b4 = default_isolated_profile_dir("google-antigravity", acc_b4_id)
        expected_b4.parent.mkdir(parents=True, exist_ok=True)
        try:
            expected_b4.symlink_to(expected_a, target_is_directory=True)
            symlink_created = True
        except OSError:
            symlink_created = False
        if symlink_created:
            with pytest.raises(ValueError, match="symlink"):
                validate_isolated_profile_dir(
                    str(expected_b4),
                    provider="google-antigravity",
                    account_id=acc_b4_id,
                )
            with pytest.raises(ValueError, match="symlink"):
                build_isolated_antigravity_env({}, profile_home=expected_b4)
        else:
            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(self_path: Path) -> bool:
                if str(self_path) == str(expected_b4):
                    return True
                return orig_is_symlink(self_path)

            monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
            with pytest.raises(ValueError, match="symlink"):
                validate_isolated_profile_dir(
                    str(expected_b4),
                    provider="google-antigravity",
                    account_id=acc_b4_id,
                )
            with pytest.raises(ValueError, match="symlink"):
                build_isolated_antigravity_env({}, profile_home=expected_b4)
    finally:
        engine.dispose()


def test_m2_proxy_decrypt_failure_fails_closed_and_redacts_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2 + MINOR bonus: proxy decryption failure marks status=error and never runs without proxy; credentials redacted."""
    from agentos.cli_accounts.auth_and_probe import build_local_account_env
    from agentos.cli_accounts.models import CliAccountUnavailableError, ProxyDecryptionError
    from agentos.providers.claude_cli.errors import ProviderTransportError

    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path))
    engine = _make_engine()
    cipher_old = ProviderSecretCipher("old-master-key-111")
    cipher_new = ProviderSecretCipher("rotated-master-key-222")

    store_old = PostgresCliProviderAccountStore(engine, cipher=cipher_old)
    acc = store_old.create_account(
        user_id="user-proxy",
        provider="google-antigravity",
        label="Isolada Proxy",
        account_kind="local_isolated",
        proxy_url="socks5://alice:UltraSecret99@10.0.0.9:1080",
        email="iso@example.com",
    )

    # Bonus MINOR: last_error and last_health redact proxy credentials before persisting.
    updated_redacted = store_old.update_runtime_state(
        user_id="user-proxy",
        provider="google-antigravity",
        account_id=acc.id,
        last_error="agy failed via socks5://alice:UltraSecret99@10.0.0.9:1080 timeout",
        last_health={"ok": False, "detail": "http://bob:PassWord!@10.0.0.8:8080 refused"},
    )
    assert updated_redacted is not None
    assert "UltraSecret99" not in (updated_redacted.last_error or "")
    assert "socks5://***@10.0.0.9:1080" in (updated_redacted.last_error or "")
    assert "PassWord!" not in json.dumps(updated_redacted.last_health)
    assert "http://***@10.0.0.8:8080" in json.dumps(updated_redacted.last_health)

    # Key rotation: store_new cannot decrypt proxy_url_ciphertext -> must raise ProxyDecryptionError.
    probe_called = {"count": 0}

    def fail_if_probed(*_args, **_kwargs):
        probe_called["count"] += 1
        raise AssertionError("probe_fn must never run without decrypted proxy")

    svc_rotated = CliAccountService(
        engine,
        cipher=cipher_new,
        probe_fn=fail_if_probed,
        local_login_check_fn=lambda: True,
    )
    with pytest.raises(ProxyDecryptionError):
        svc_rotated.store.decrypt_proxy_url("user-proxy", "google-antigravity", acc.id)

    # test_account marks status="error" without calling probe_fn or leaking secrets.
    test_res = svc_rotated.test_account(
        user_id="user-proxy",
        provider="google-antigravity",
        account_id=acc.id,
    )
    assert probe_called["count"] == 0
    assert test_res["result"]["status"] == "error"
    assert test_res["account"]["status"] == "error"
    assert "UltraSecret99" not in json.dumps(test_res)

    # resolve_turn_execution refuses to run without proxy (even when local_login_check_fn=True).
    with pytest.raises(CliAccountUnavailableError, match="Nenhuma conta do Antigravity disponível"):
        svc_rotated.resolve_turn_execution(
            user_id="user-proxy",
            provider="google-antigravity",
        )
    refreshed = svc_rotated.store.get_account("user-proxy", "google-antigravity", acc.id)
    assert refreshed is not None
    assert refreshed.status == "error"
    assert refreshed.last_error and "UltraSecret99" not in refreshed.last_error

    # Defense-in-depth: build_local_account_env also refuses has_proxy=True with proxy_url=None.
    with pytest.raises(ProxyDecryptionError):
        build_local_account_env(refreshed, proxy_url=None)

    # native_loop must fail closed and NEVER spawn agy without proxy.
    spawned = {"count": 0}

    def fail_if_spawned(*_args, **_kwargs):
        spawned["count"] += 1
        raise AssertionError("agy must never be spawned when proxy decryption fails")

    provider = ClaudeCliProvider(
        binary="fake-agy",
        model="gemini-4-neon-xhigh",
        adapter=AntigravityCliAdapter(),
        popen_factory=fail_if_spawned,
        cli_account_service=svc_rotated,
        account_user_id="user-proxy",
        account_provider_id="google-antigravity",
    )
    req = NativeTurnRequest(
        system_prompt="test",
        prior_history="",
        user_content=[{"type": "text", "text": "ping"}],
        executor=SimpleNamespace(list_tools=lambda: [], is_known_tool=lambda _n: False, call_tool=lambda _r: None),
        model="gemini-4-neon-xhigh",
        effort="high",
        max_turns=2,
        cwd=tmp_path,
        conversation_id="conv-proxy-fail",
        user_id="user-proxy",
        workspace_root=tmp_path,
        deadline_monotonic=1e12,
        cancel_check=lambda: False,
    )
    with pytest.raises(ProviderTransportError, match="Nenhuma conta do Antigravity disponível"):
        start_native_turn_for_provider(provider, req)
    assert spawned["count"] == 0


def test_m3_resolution_explicit_error_vs_no_accounts_and_local_fallback(tmp_path: Path) -> None:
    """M3: no accounts -> None; enabled accounts unreachable -> explicit error; fallback_to_local=True -> uses local."""
    from agentos.cli_accounts.models import CliAccountUnavailableError
    from agentos.providers.claude_cli.errors import NativeLoopUnavailable, ProviderTransportError

    engine = _make_engine()

    def failing_ssh_probe(_routes):
        return SshRouteProbeResult(ok=False, route=None, latency_ms=None, error="Connection timed out")

    # 1. No accounts configured -> returns None (identical to default single-account behavior).
    svc_empty = CliAccountService(
        engine,
        cipher=_make_cipher(),
        ssh_probe_fn=failing_ssh_probe,
        local_login_check_fn=lambda: False,
    )
    assert (
        svc_empty.resolve_turn_execution(
            user_id="user-m3",
            provider="google-antigravity",
        )
        is None
    )

    # 2. Remote account enabled + fallback_to_local=False -> explicit error, never falls back to host.
    acc_remote = svc_empty.create_account(
        user_id="user-m3",
        provider="google-antigravity",
        label="VPS 1",
        account_kind="ssh_remote",
        config={"ssh_host": "vps-down"},
        email="vps@example.com",
    )
    svc_empty.store.save_routing_prefs(
        user_id="user-m3",
        provider="google-antigravity",
        fallback_to_local=False,
    )
    with pytest.raises(CliAccountUnavailableError, match="Nenhuma conta do Antigravity disponível"):
        svc_empty.resolve_turn_execution(
            user_id="user-m3",
            provider="google-antigravity",
        )

    # In native_loop, the error is surfaced as ProviderTransportError (NOT NativeLoopUnavailable)
    # and never falls back to spawning local host binary.
    spawned = {"count": 0}

    def fail_if_spawned(*_args, **_kwargs):
        spawned["count"] += 1
        raise AssertionError("must not fall back to local host binary")

    provider = ClaudeCliProvider(
        binary="fake-agy",
        model="gemini-4-neon-xhigh",
        adapter=AntigravityCliAdapter(),
        popen_factory=fail_if_spawned,
        cli_account_service=svc_empty,
        account_user_id="user-m3",
        account_provider_id="google-antigravity",
    )
    req = NativeTurnRequest(
        system_prompt="test",
        prior_history="",
        user_content=[{"type": "text", "text": "ping"}],
        executor=SimpleNamespace(list_tools=lambda: [], is_known_tool=lambda _n: False, call_tool=lambda _r: None),
        model="gemini-4-neon-xhigh",
        effort="high",
        max_turns=2,
        cwd=tmp_path,
        conversation_id="conv-m3",
        user_id="user-m3",
        workspace_root=tmp_path,
        deadline_monotonic=1e12,
        cancel_check=lambda: False,
    )
    with pytest.raises(ProviderTransportError) as exc_info:
        start_native_turn_for_provider(provider, req)
    assert not isinstance(exc_info.value, NativeLoopUnavailable)
    assert "Nenhuma conta do Antigravity disponível" in str(exc_info.value)
    assert "Connection timed out" in str(exc_info.value)
    assert spawned["count"] == 0

    # 3. fallback_to_local=True WITHOUT local login and without local account -> still explicit error.
    svc_empty.store.save_routing_prefs(
        user_id="user-m3",
        provider="google-antigravity",
        fallback_to_local=True,
    )
    with pytest.raises(CliAccountUnavailableError, match="Nenhuma conta do Antigravity disponível"):
        svc_empty.resolve_turn_execution(
            user_id="user-m3",
            provider="google-antigravity",
        )

    # 4. fallback_to_local=True WITH local host login -> allows host local fallback (returns None).
    svc_with_host_login = CliAccountService(
        engine,
        cipher=_make_cipher(),
        ssh_probe_fn=failing_ssh_probe,
        local_login_check_fn=lambda: True,
    )
    assert (
        svc_with_host_login.resolve_turn_execution(
            user_id="user-m3",
            provider="google-antigravity",
        )
        is None
    )

    # 5. fallback_to_local=True WITH configured local_default account -> resolves to local_fallback.
    acc_local = svc_with_host_login.create_account(
        user_id="user-m3",
        provider="google-antigravity",
        label="PC Local",
        account_kind="local_default",
        email="local@example.com",
    )
    svc_with_host_login.store.save_routing_prefs(
        user_id="user-m3",
        provider="google-antigravity",
        primary_account_id=acc_remote.id,
        fallback_to_local=True,
    )
    resolved_local = svc_with_host_login.resolve_turn_execution(
        user_id="user-m3",
        provider="google-antigravity",
    )
    assert resolved_local is not None
    assert resolved_local.account.id == acc_local.id
    assert resolved_local.route_name == "local_fallback"
    assert resolved_local.fallback_from_account_id == acc_remote.id

    # 6. Unexpected exception during resolve_turn_execution with enabled accounts fails closed (no host fallback).
    class _ExplodingService:
        def __init__(self, real_store):
            self.store = real_store

        def resolve_turn_execution(self, **_kwargs):
            raise RuntimeError("boom-resolution")

    exploding_provider = ClaudeCliProvider(
        binary="fake-agy",
        model="gemini-4-neon-xhigh",
        adapter=AntigravityCliAdapter(),
        popen_factory=fail_if_spawned,
        cli_account_service=_ExplodingService(svc_with_host_login.store),
        account_user_id="user-m3",
        account_provider_id="google-antigravity",
    )
    with pytest.raises(ProviderTransportError, match="boom-resolution"):
        start_native_turn_for_provider(exploding_provider, req)
    assert spawned["count"] == 0


def test_round2_major1_store_failure_uses_default_when_no_accounts_and_fails_closed_when_cached(
    tmp_path: Path,
    caplog,
) -> None:
    """MAJOR-1: store failure without positive evidence follows host default; cached enabled accounts fail closed."""
    import logging
    from agentos.providers.claude_cli.errors import (
        NativeLoopUnavailable,
        ProviderTransportError,
    )

    engine = _make_engine()
    svc = CliAccountService(engine, cipher=_make_cipher())

    def _make_req(user_id: str, conv_id: str) -> NativeTurnRequest:
        return NativeTurnRequest(
            system_prompt="test",
            prior_history="",
            user_content=[{"type": "text", "text": "ping"}],
            executor=SimpleNamespace(
                list_tools=lambda: [],
                is_known_tool=lambda _n: False,
                call_tool=lambda _r: None,
            ),
            model="gemini-4-neon-xhigh",
            effort="high",
            max_turns=2,
            cwd=tmp_path,
            conversation_id=conv_id,
            user_id=user_id,
            workspace_root=tmp_path,
            deadline_monotonic=1e12,
            cancel_check=lambda: False,
        )

    class _DefaultSpawnSentinel(RuntimeError):
        pass

    spawned = {"count": 0}

    def sentinel_popen(*_args, **_kwargs):
        spawned["count"] += 1
        raise _DefaultSpawnSentinel("reached-default-host-spawn")

    # 1. No accounts exist and store.has_tables raises -> must log warning and follow default host path (resolved=None).
    real_has_tables = svc.store.has_tables
    svc.store.has_tables = lambda: (_ for _ in ()).throw(RuntimeError("sqlite locked during has_tables"))  # type: ignore[method-assign]

    provider_empty = ClaudeCliProvider(
        binary="fake-agy",
        model="gemini-4-neon-xhigh",
        adapter=AntigravityCliAdapter(),
        popen_factory=sentinel_popen,
        cli_account_service=svc,
        account_user_id="user-no-accounts",
        account_provider_id="google-antigravity",
    )
    with caplog.at_level(logging.WARNING, logger="agentos.providers.claude_cli.native_loop"):
        with pytest.raises(NativeLoopUnavailable, match="reached-default-host-spawn"):
            start_native_turn_for_provider(provider_empty, _make_req("user-no-accounts", "conv-empty"))
    assert spawned["count"] == 1
    assert any("CLI account resolution failed" in rec.message for rec in caplog.records)

    # 2. Restore store, create an enabled account (populates positive in-memory cache), then break has_tables -> fail closed.
    svc.store.has_tables = real_has_tables  # type: ignore[method-assign]
    acc = svc.create_account(
        user_id="user-has-account",
        provider="google-antigravity",
        label="Conta Principal",
        account_kind="local_default",
        email="main@example.com",
    )
    assert svc.has_cached_enabled_accounts("user-has-account", "google-antigravity") is True

    svc.store.has_tables = lambda: (_ for _ in ()).throw(RuntimeError("sqlite down after cache"))  # type: ignore[method-assign]
    spawned["count"] = 0
    provider_cached = ClaudeCliProvider(
        binary="fake-agy",
        model="gemini-4-neon-xhigh",
        adapter=AntigravityCliAdapter(),
        popen_factory=sentinel_popen,
        cli_account_service=svc,
        account_user_id="user-has-account",
        account_provider_id="google-antigravity",
    )
    with pytest.raises(ProviderTransportError, match="Nenhuma conta do Antigravity disponível"):
        start_native_turn_for_provider(provider_cached, _make_req("user-has-account", "conv-cached"))
    assert spawned["count"] == 0

    # 3. After disabling the account, cache flips to False -> store failure falls back to default host path.
    svc.store.has_tables = real_has_tables  # type: ignore[method-assign]
    svc.update_account(
        user_id="user-has-account",
        provider="google-antigravity",
        account_id=acc.id,
        enabled=False,
    )
    assert svc.has_cached_enabled_accounts("user-has-account", "google-antigravity") is False

    svc.store.has_tables = lambda: (_ for _ in ()).throw(RuntimeError("sqlite down when disabled"))  # type: ignore[method-assign]
    with pytest.raises(NativeLoopUnavailable, match="reached-default-host-spawn"):
        start_native_turn_for_provider(provider_cached, _make_req("user-has-account", "conv-disabled"))
    assert spawned["count"] == 1


def test_round2_major2_all_accounts_disabled_returns_none_unless_conversation_fixed() -> None:
    """MAJOR-2: all accounts disabled returns None (host default), except when conversation explicitly pins one."""
    from agentos.cli_accounts.models import CliAccountUnavailableError

    engine = _make_engine()
    svc = CliAccountService(engine, cipher=_make_cipher())

    acc = svc.create_account(
        user_id="user-disabled",
        provider="google-antigravity",
        label="Conta Desligada",
        account_kind="ssh_remote",
        config={"ssh_host": "vps-disabled"},
        enabled=False,
    )

    # Consistent with routing.py:166-174 and UI overview -> None (use host login).
    overview = svc.get_overview(user_id="user-disabled", provider="google-antigravity")
    assert overview["decision"]["effective_mode"] == "default"
    assert (
        svc.resolve_turn_execution(
            user_id="user-disabled",
            provider="google-antigravity",
            conversation_id="conv-normal",
        )
        is None
    )

    # Explicit per-conversation pin on a disabled account MUST raise CliAccountUnavailableError.
    svc.update_routing(
        user_id="user-disabled",
        provider="google-antigravity",
        scope="conversation",
        conversation_id="conv-pinned",
        mode="fixed",
        account_id=acc.id,
    )
    with pytest.raises(CliAccountUnavailableError, match="fixada para esta conversa"):
        svc.resolve_turn_execution(
            user_id="user-disabled",
            provider="google-antigravity",
            conversation_id="conv-pinned",
        )

    # Unpinned conversation continues using host default.
    assert (
        svc.resolve_turn_execution(
            user_id="user-disabled",
            provider="google-antigravity",
            conversation_id="conv-other",
        )
        is None
    )


def test_round2_minor3_legacy_pr_profile_dir_accepted_on_read_and_orin_data_dir_expanduser(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MINOR-3: ORIN_DATA_DIR expands '~' and legacy PR #6 profile_dir (~/.orin/...) is accepted on read."""
    import json
    from sqlalchemy import update as sa_update
    from agentos.cli_accounts.auth_and_probe import build_local_account_env
    from agentos.cli_accounts.security import (
        default_isolated_profile_dir,
        validate_isolated_profile_dir,
    )
    from agentos.persistence.postgres.schema import cli_provider_accounts

    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("ORIN_DATA_DIR", "~/custom-orin-data")

    derived = default_isolated_profile_dir("google-antigravity", "clia_0123456789abcdef")
    assert derived == (fake_home / "custom-orin-data" / "cli-accounts" / "google-antigravity" / "clia_0123456789abcdef")

    engine = _make_engine()
    svc = CliAccountService(engine, cipher=_make_cipher())
    acc = svc.create_account(
        user_id="user-legacy",
        provider="google-antigravity",
        label="Conta Legada PR6",
        account_kind="local_isolated",
    )

    # Simulate an account created during PR #6 (stored under ~/.orin/cli-accounts/<provider>/<account_id>).
    legacy_dir = (fake_home / ".orin" / "cli-accounts" / "google-antigravity" / acc.id).resolve()
    legacy_dir.mkdir(parents=True, exist_ok=True)
    with engine.begin() as conn:
        conn.execute(
            sa_update(cli_provider_accounts)
            .where(cli_provider_accounts.c.id == acc.id)
            .values(config_json=json.dumps({"profile_dir": str(legacy_dir)}))
        )

    # Strict validation (write/purge) rejects legacy path; read validation (allow_legacy=True) accepts it.
    with pytest.raises(ValueError, match="managed account directory"):
        validate_isolated_profile_dir(
            str(legacy_dir),
            provider="google-antigravity",
            account_id=acc.id,
            allow_legacy=False,
        )
    assert (
        validate_isolated_profile_dir(
            str(legacy_dir),
            provider="google-antigravity",
            account_id=acc.id,
            allow_legacy=True,
        )
        == str(legacy_dir)
    )

    # Another account's legacy path MUST still be rejected even with allow_legacy=True.
    other_legacy = (fake_home / ".orin" / "cli-accounts" / "google-antigravity" / "clia_otheraccount0001").resolve()
    other_legacy.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError, match="managed account directory"):
        validate_isolated_profile_dir(
            str(other_legacy),
            provider="google-antigravity",
            account_id=acc.id,
            allow_legacy=True,
        )

    # Turning and building env succeed without marking the legacy account as status="error".
    resolved = svc.resolve_turn_execution(user_id="user-legacy", provider="google-antigravity")
    assert resolved is not None
    assert resolved.account.id == acc.id
    assert resolved.account.status != "error"
    env = build_local_account_env(resolved.account, base_env={})
    assert env["HOME"] == str(legacy_dir)

    # Purging the legacy account removes exactly its own legacy folder (OAuth tokens) and nothing else.
    (legacy_dir / "token.json").write_text("{}", encoding="utf-8")
    svc.delete_account(
        user_id="user-legacy",
        provider="google-antigravity",
        account_id=acc.id,
        purge_profile_dir=True,
    )
    assert not legacy_dir.exists()
    assert other_legacy.exists()


def test_round2_minor4_test_account_and_start_login_redact_proxy_credentials(tmp_path: Path, monkeypatch) -> None:
    """MINOR-4: test_account and start_login API payloads redact embedded proxy credentials."""
    import json
    from agentos.cli_accounts.auth_and_probe import AccountProbeResult

    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path / "orin-data-m4"))
    engine = _make_engine()

    def leaky_probe(_acc, *, proxy_url=None):
        return AccountProbeResult(
            ok=False,
            authenticated=False,
            email=None,
            status="unreachable",
            quota=None,
            health={
                "ok": False,
                "detail": "connect failed via http://probeuser:ProbeSecret42@proxy.internal:8080/path",
            },
            error="upstream error through http://probeuser:ProbeSecret42@proxy.internal:8080",
        )

    class _LeakyLoginManager:
        def start_login(self, _account, *, proxy_url=None):
            return {
                "session_id": "sess-1",
                "auth_url": "https://accounts.google.com/o/oauth2/auth",
                "instructions": "failed dialing socks5://loginuser:LoginSecret99@10.20.30.40:1080",
            }

    svc = CliAccountService(
        engine,
        cipher=_make_cipher(),
        probe_fn=leaky_probe,
        login_manager=_LeakyLoginManager(),  # type: ignore[arg-type]
    )
    acc = svc.create_account(
        user_id="user-redact",
        provider="google-antigravity",
        label="Conta Proxy",
        account_kind="local_isolated",
        proxy_url="http://probeuser:ProbeSecret42@proxy.internal:8080",
    )

    test_payload = svc.test_account(
        user_id="user-redact",
        provider="google-antigravity",
        account_id=acc.id,
    )
    dumped_test = json.dumps(test_payload)
    assert "ProbeSecret42" not in dumped_test
    assert "probeuser" not in dumped_test
    assert "http://***@proxy.internal:8080" in dumped_test

    login_payload = svc.start_login(
        user_id="user-redact",
        provider="google-antigravity",
        account_id=acc.id,
    )
    dumped_login = json.dumps(login_payload)
    assert "LoginSecret99" not in dumped_login
    assert "loginuser" not in dumped_login
    assert "socks5://***@10.20.30.40:1080" in dumped_login


def test_remote_ssh_keepalive_effort_clamp_and_agy_16_runner_schema(tmp_path: Path) -> None:
    """Verify SSH keepalive options, effort clamping and exact agy 1.6+ turn directory layout."""
    import sys
    from agentos.cli_accounts.remote_ssh import (
        _REMOTE_TURN_RUNNER_SCRIPT,
        normalize_remote_model_and_effort,
    )

    route = SshRouteSpec(name="primary", label="VPS Principal", ssh_host="vps-primary.internal")
    ssh_argv = build_ssh_base_argv(route)
    assert "ServerAliveInterval=30" in ssh_argv
    assert "ServerAliveCountMax=3" in ssh_argv
    assert "TCPKeepAlive=yes" in ssh_argv
    assert "PR_SET_PDEATHSIG" in _REMOTE_TURN_RUNNER_SCRIPT

    # Model slug with fixed effort suffix clamps conflicting effort to empty string.
    assert normalize_remote_model_and_effort("google-antigravity/gemini-4-neon-xhigh", "medium") == (
        "gemini-4-neon-xhigh",
        "",
    )
    assert normalize_remote_model_and_effort("gemini-4-neon-xhigh", "xhigh") == (
        "gemini-4-neon-xhigh",
        "xhigh",
    )
    assert normalize_remote_model_and_effort("gemini-4-neon", "high") == (
        "gemini-4-neon",
        "high",
    )

    # Create a fake remote binary (Python script wrapper) that inspects the temp turn directory
    # generated by `_REMOTE_TURN_RUNNER_SCRIPT` and prints a JSON report to stdout.
    fake_agy_py = tmp_path / "fake_agy.py"
    fake_agy_py.write_text(
        "\n".join(
            [
                "import json, os, sys",
                "from pathlib import Path",
                "cwd = Path.cwd()",
                "agents = cwd / '.agents'",
                "report = {",
                "    'argv': sys.argv[1:],",
                "    'has_nested_orin_md': (agents / 'agents' / 'orin.md').is_file(),",
                "    'has_root_orin_md': (agents / 'orin.md').is_file(),",
                "    'has_mcp_config': (agents / 'mcp_config.json').is_file(),",
                "    'has_settings': (agents / 'orin_settings.json').is_file(),",
                "    'orin_md': (agents / 'agents' / 'orin.md').read_text(encoding='utf-8') if (agents / 'agents' / 'orin.md').is_file() else '',",
                "    'mcp_config': json.loads((agents / 'mcp_config.json').read_text(encoding='utf-8')) if (agents / 'mcp_config.json').is_file() else None,",
                "    'settings': json.loads((agents / 'orin_settings.json').read_text(encoding='utf-8')) if (agents / 'orin_settings.json').is_file() else None,",
                "    'stdin_line': sys.stdin.readline().strip(),",
                "}",
                "print(json.dumps(report))",
            ]
        ),
        encoding="utf-8",
    )
    if sys.platform == "win32":
        fake_agy_bin = tmp_path / "fake_agy.cmd"
        fake_agy_bin.write_text(f'@"{sys.executable}" "{fake_agy_py}" %*\n', encoding="utf-8")
    else:
        fake_agy_bin = tmp_path / "fake_agy.sh"
        fake_agy_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_agy_py}" "$@"\n', encoding="utf-8")
        fake_agy_bin.chmod(0o755)

    img_path = tmp_path / "diagram.png"
    buf = io.BytesIO()
    Image.new("RGB", (4, 4), (10, 120, 220)).save(buf, format="PNG")
    img_path.write_bytes(buf.getvalue())

    engine = _make_engine()
    store = PostgresCliProviderAccountStore(engine, cipher=_make_cipher())
    acc = store.create_account(
        user_id="u-schema",
        provider="google-antigravity",
        label="VPS Schema",
        account_kind="ssh_remote",
        config={
            "ssh_host": "vps-primary.internal",
            "remote_home": str(tmp_path / "remote_home"),
            "remote_binary": str(fake_agy_bin),
        },
    )
    launch = build_remote_turn_launch(
        acc,
        route,
        system_prompt="You are a concise assistant.\n\n<Earlier turns of this conversation>\nold",
        model="google-antigravity/gemini-4-neon-xhigh",
        effort="medium",  # conflicts with -xhigh -> must be clamped/omitted
        mcp_url="http://127.0.0.1:49210/mcp",
        mcp_token="ephemeral-tok-123",
        server_name="orin",
        tool_timeout_ms=180_000,
        media_paths=[img_path],
        stage_media=True,
        remote_mcp_port=44210,
    )

    user_line = json.dumps({"event": "user", "message": {"content": [{"type": "text", "text": str(img_path)}]}}) + "\n"
    proc = subprocess.run(
        [sys.executable, "-c", _REMOTE_TURN_RUNNER_SCRIPT],
        input=(launch.setup_line + user_line).encode("utf-8"),
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    report = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])

    assert report["has_nested_orin_md"] is True
    assert report["has_root_orin_md"] is False
    assert report["has_mcp_config"] is True
    assert report["has_settings"] is True

    # Verify agy 1.6+ agent markdown frontmatter & notes.
    orin_md = report["orin_md"]
    assert "mainAgent: true" in orin_md
    assert "excludeDefaultComponents: true" in orin_md
    assert "inheritMcp: false" in orin_md
    assert "tools: [read_file]" in orin_md
    assert "Orin tool discovery" in orin_md
    assert "# Attached media files" in orin_md
    assert "http://127.0.0.1:44210/mcp" in orin_md

    # Verify .agents/mcp_config.json schema.
    mcp_cfg = report["mcp_config"]
    assert mcp_cfg["mcpServers"]["orin"]["url"] == "http://127.0.0.1:44210/mcp"
    assert mcp_cfg["mcpServers"]["orin"]["headers"]["Authorization"] == "Bearer ephemeral-tok-123"
    assert mcp_cfg["mcpServers"]["orin"]["timeoutSeconds"] == 180

    # Verify .agents/orin_settings.json has NO mcpServers and NO unsandboxed(*).
    settings = report["settings"]
    assert "mcpServers" not in settings
    assert "unsandboxed(*)" not in settings["permissions"]["deny"]
    assert "mcp(orin/*)" in settings["permissions"]["allow"]
    assert settings["disableSlashCommands"] is True

    # Verify --effort was omitted due to fixed suffix conflict, and --model stripped prefix.
    assert "--effort" not in report["argv"]
    assert "--model" in report["argv"]
    assert report["argv"][report["argv"].index("--model") + 1] == "gemini-4-neon-xhigh"
    # Verify media path was rewritten in forwarded stdin stream.
    assert str(img_path) not in report["stdin_line"]
    assert "media_00.png" in report["stdin_line"]


def test_circuit_breaker_isolated_per_cli_account_and_allows_local_failover() -> None:
    """Opening the circuit breaker on an SSH remote account must never block the local account."""
    from agentos.providers.claude_cli.errors import NativeLoopUnavailable
    from agentos.providers.claude_cli.provider import _is_circuit_open, clear_circuit_breaker

    clear_circuit_breaker()
    try:
        engine = _make_engine()
        svc = CliAccountService(engine, cipher=_make_cipher())
        acc_remote = svc.create_account(
            user_id="u-cb",
            provider="google-antigravity",
            label="VPS Remota",
            account_kind="ssh_remote",
            config={"ssh_host": "vps-cb.internal"},
            email="remote@example.com",
        )
        acc_local = svc.create_account(
            user_id="u-cb",
            provider="google-antigravity",
            label="PC Local",
            account_kind="local_default",
            email="local@example.com",
        )
        svc.update_routing(
            user_id="u-cb",
            provider="google-antigravity",
            scope="global",
            mode="auto",
            primary_account_id=acc_remote.id,
        )

        class _StubAdapter(AntigravityCliAdapter):
            def resolve_binary(self, env=None):
                return ("/usr/local/bin/agy", (1, 6, 0))

        now_val = 1000.0
        provider = ClaudeCliProvider(
            binary="/usr/local/bin/agy",
            adapter=_StubAdapter(),
            clock=lambda: now_val,
            cli_account_service=svc,
            account_user_id="u-cb",
            account_provider_id="google-antigravity",
        )

        # Remote account fails before init -> breaker opens ONLY for ssh-remote + acc_remote.id.
        remote_exc = NativeLoopUnavailable(
            "remote ssh failure",
            status_code=503,
            circuit_scope_key=f"account:{acc_remote.id}",
            circuit_binary="ssh-remote:agy",
        )
        provider.record_native_unavailable(remote_exc)

        assert _is_circuit_open("ssh-remote:agy", now=now_val, scope_key=f"account:{acc_remote.id}") is True
        assert _is_circuit_open("/usr/local/bin/agy", now=now_val) is False
        assert _is_circuit_open("/usr/local/bin/agy", now=now_val, scope_key=f"account:{acc_local.id}") is False

        # In Auto mode, failover candidate (local) is healthy -> native loop remains available!
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-auto"}) is True

        # Passing excluded_account_ids={acc_remote.id} resolves cleanly to local account.
        resolved = svc.resolve_turn_execution(
            user_id="u-cb",
            provider="google-antigravity",
            conversation_id="conv-auto",
            excluded_account_ids={acc_remote.id},
        )
        assert resolved is not None
        assert resolved.account.id == acc_local.id

        # If fallback_to_local is disabled and a conversation is explicitly pinned to the remote
        # account whose breaker is open, native_turn_available respects the open breaker for that
        # conversation only — while a conversation pinned to the local account remains unaffected!
        svc.update_routing(
            user_id="u-cb",
            provider="google-antigravity",
            scope="global",
            fallback_to_local=False,
        )
        svc.update_routing(
            user_id="u-cb",
            provider="google-antigravity",
            scope="conversation",
            conversation_id="conv-pinned-remote",
            mode="fixed",
            account_id=acc_remote.id,
        )
        assert (
            provider.native_turn_available(
                {"conversation_mode": "code", "conversation_id": "conv-pinned-remote"}
            )
            is False
        )
        svc.update_routing(
            user_id="u-cb",
            provider="google-antigravity",
            scope="conversation",
            conversation_id="conv-pinned-local",
            mode="fixed",
            account_id=acc_local.id,
        )
        assert (
            provider.native_turn_available(
                {"conversation_mode": "code", "conversation_id": "conv-pinned-local"}
            )
            is True
        )
    finally:
        clear_circuit_breaker()


def test_overview_recent_bindings_and_strict_user_isolation() -> None:
    """Overview includes recent_bindings with conversation titles and never leaks across users."""
    from sqlalchemy import insert
    from agentos.persistence.postgres.schema import conversations

    engine = _make_engine()
    svc = CliAccountService(engine, cipher=_make_cipher())

    acc_a1 = svc.create_account(
        user_id="user-a",
        provider="google-antigravity",
        label="Conta PC A",
        account_kind="local_default",
        email="a1@example.com",
    )
    acc_a2 = svc.create_account(
        user_id="user-a",
        provider="google-antigravity",
        label="Conta VPS A",
        account_kind="ssh_remote",
        config={"ssh_host": "vps-a.internal"},
        email="a2@example.com",
    )
    acc_b1 = svc.create_account(
        user_id="user-b",
        provider="google-antigravity",
        label="Conta Secreta B",
        account_kind="local_default",
        email="b1@example.com",
    )

    now = datetime.now(UTC)
    with engine.begin() as conn:
        for cid, uid, title in (
            ("conv-a-1", "user-a", "Refatorar API"),
            ("conv-a-2", "user-a", "Revisar testes"),
            ("conv-b-1", "user-b", "Conversa Privada B"),
        ):
            conn.execute(
                insert(conversations).values(
                    conversation_id=cid,
                    user_id=uid,
                    title=title,
                    provider="google-antigravity",
                    model_id="gemini-4-neon-xhigh",
                    state="idle",
                    created_at=now,
                    updated_at=now,
                    mode="code",
                    permission_mode="ask_permissions",
                )
            )

    svc.record_turn_outcome(
        user_id="user-a",
        provider="google-antigravity",
        conversation_id="conv-a-1",
        account_id=acc_a1.id,
        route_name="local",
        ok=True,
    )
    svc.record_turn_outcome(
        user_id="user-a",
        provider="google-antigravity",
        conversation_id="conv-a-2",
        account_id=acc_a2.id,
        route_name="ssh:primary",
        ok=True,
    )
    svc.record_turn_outcome(
        user_id="user-b",
        provider="google-antigravity",
        conversation_id="conv-b-1",
        account_id=acc_b1.id,
        route_name="local",
        ok=True,
    )

    overview_a = svc.get_overview(user_id="user-a", provider="google-antigravity")
    recent_a = overview_a["recent_bindings"]
    assert len(recent_a) == 2
    assert {item["conversation_id"] for item in recent_a} == {"conv-a-1", "conv-a-2"}
    by_cid = {item["conversation_id"]: item for item in recent_a}
    assert by_cid["conv-a-1"]["title"] == "Refatorar API"
    assert by_cid["conv-a-1"]["account_label"] == "Conta PC A"
    assert by_cid["conv-a-1"]["account_kind"] == "local_default"
    assert by_cid["conv-a-1"]["route"] == "local"
    assert by_cid["conv-a-2"]["title"] == "Revisar testes"
    assert by_cid["conv-a-2"]["account_label"] == "Conta VPS A"
    assert by_cid["conv-a-2"]["account_kind"] == "ssh_remote"
    assert by_cid["conv-a-2"]["route"] == "ssh:primary"

    # Strict cross-user isolation: user-b sees only user-b's binding.
    overview_b = svc.get_overview(user_id="user-b", provider="google-antigravity")
    assert [item["conversation_id"] for item in overview_b["recent_bindings"]] == ["conv-b-1"]
    assert "Conta Secreta B" not in json.dumps(overview_a)
    assert "Conversa Privada B" not in json.dumps(overview_a)


def test_background_quota_refresh_only_runs_for_multi_account_scopes_and_guards_concurrency(
    tmp_path: Path,
) -> None:
    """Periodic quota refresh skips single-account users, refreshes 2+ accounts, and avoids overlap."""
    import threading

    engine = create_local_engine(f"sqlite:///{(tmp_path / 'quota_refresh.db').as_posix()}")
    metadata.create_all(engine)
    probed: list[str] = []
    entered = threading.Event()
    release = threading.Event()
    block_first = {"active": False}

    def fake_probe(account, *, proxy_url=None):
        probed.append(account.id)
        if block_first["active"]:
            entered.set()
            release.wait(timeout=3.0)
        return AccountProbeResult(
            ok=True,
            authenticated=True,
            email=account.email or f"{account.id}@example.com",
            status="active",
            quota={
                "observed_at": datetime.now(UTC).isoformat(),
                "groups": {
                    "gemini": {
                        "weekly_used_pct": 12.0,
                        "weekly_remaining_pct": 88.0,
                        "five_hour_used_pct": 5.0,
                        "five_hour_remaining_pct": 95.0,
                    }
                },
            },
            health={"ok": True, "route": "local", "latency_ms": 5},
            error=None,
        )

    svc = CliAccountService(engine, cipher=_make_cipher(), probe_fn=fake_probe)

    # Single enabled account: refresher must be a silent no-op.
    svc.create_account(
        user_id="u-single",
        provider="google-antigravity",
        label="Solo PC",
        account_kind="local_default",
    )
    assert svc.refresh_multi_account_quotas_once() == 0
    assert probed == []

    # Add two enabled accounts for another user -> refresher probes both.
    a1 = svc.create_account(
        user_id="u-multi",
        provider="google-antigravity",
        label="PC Multi",
        account_kind="local_default",
    )
    a2 = svc.create_account(
        user_id="u-multi",
        provider="google-antigravity",
        label="VPS Multi",
        account_kind="ssh_remote",
        config={"ssh_host": "vps-multi.internal"},
    )
    assert svc.refresh_multi_account_quotas_once() == 1
    assert set(probed) == {a1.id, a2.id}

    # Concurrency guard: overlapping pass returns 0 immediately without piling up probes.
    probed.clear()
    block_first["active"] = True
    t = threading.Thread(target=svc.refresh_multi_account_quotas_once)
    t.start()
    assert entered.wait(timeout=2.0)
    assert svc.refresh_multi_account_quotas_once() == 0
    release.set()
    t.join(timeout=3.0)

    # Background thread lifecycle starts and shuts down cleanly.
    block_first["active"] = False
    svc.start_background_quota_refresh(interval_seconds=60.0, initial_delay_seconds=60.0)
    svc.shutdown()
    assert svc._quota_refresh_thread is None
    engine.dispose()


def test_circuit_breaker_global_local_breaker_fails_over_to_healthy_remote_in_native_loop(
    tmp_path: Path,
) -> None:
    """Global local binary breaker must exclude local accounts in native_loop so failover picks healthy remote."""
    from agentos.cli_accounts.remote_ssh import SshRouteProbeResult
    from agentos.providers.claude_cli.errors import NativeLoopUnavailable
    from agentos.providers.claude_cli.provider import (
        _is_circuit_open,
        clear_circuit_breaker,
        record_native_unavailable,
    )

    clear_circuit_breaker()
    try:
        engine = _make_engine()

        def ok_ssh_probe(routes):
            return SshRouteProbeResult(ok=True, route=routes[0], latency_ms=12)

        svc = CliAccountService(engine, cipher=_make_cipher(), ssh_probe_fn=ok_ssh_probe)
        acc_local = svc.create_account(
            user_id="u-cb-global",
            provider="google-antigravity",
            label="PC Local",
            account_kind="local_default",
            email="local@example.com",
        )
        acc_remote = svc.create_account(
            user_id="u-cb-global",
            provider="google-antigravity",
            label="VPS Saudável",
            account_kind="ssh_remote",
            config={"ssh_host": "vps-healthy.internal"},
            email="remote@example.com",
        )
        svc.update_routing(
            user_id="u-cb-global",
            provider="google-antigravity",
            scope="global",
            mode="auto",
            primary_account_id=acc_local.id,
        )

        class _StubAdapter(AntigravityCliAdapter):
            def resolve_binary(self, env=None):
                return ("/usr/local/bin/agy", (1, 6, 0))

        now_val = 2000.0
        captured_argv: list[list[str]] = []

        def capture_popen(argv, **_kwargs):
            captured_argv.append(list(argv))
            raise RuntimeError("stop-after-spawn-inspection")

        provider = ClaudeCliProvider(
            binary="/usr/local/bin/agy",
            model="gemini-4-neon-xhigh",
            adapter=_StubAdapter(),
            clock=lambda: now_val,
            popen_factory=capture_popen,
            cli_account_service=svc,
            account_user_id="u-cb-global",
            account_provider_id="google-antigravity",
        )

        # Open GLOBAL circuit breaker on the local binary (no scope_key).
        record_native_unavailable("/usr/local/bin/agy", now=now_val, reason="local binary crash")
        assert _is_circuit_open("/usr/local/bin/agy", now=now_val) is True
        assert _is_circuit_open("ssh-remote:agy", now=now_val, scope_key=f"account:{acc_remote.id}") is False

        # Native loop remains available because the remote account is healthy.
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-gl"}) is True

        req = NativeTurnRequest(
            system_prompt="test",
            prior_history="",
            user_content=[{"type": "text", "text": "ping"}],
            executor=SimpleNamespace(
                list_tools=lambda: [],
                is_known_tool=lambda _n: False,
                call_tool=lambda _r: None,
            ),
            model="gemini-4-neon-xhigh",
            effort="xhigh",
            max_turns=2,
            cwd=tmp_path,
            conversation_id="conv-gl",
            user_id="u-cb-global",
            workspace_root=tmp_path,
            deadline_monotonic=1e12,
            cancel_check=lambda: False,
        )
        with pytest.raises(NativeLoopUnavailable, match="stop-after-spawn-inspection"):
            start_native_turn_for_provider(provider, req)

        # Failover selected the healthy SSH remote route instead of re-selecting broken local binary.
        assert len(captured_argv) == 1
        assert captured_argv[0][0].lower().endswith("ssh") or "ssh" in captured_argv[0][0].lower()
        assert any("vps-healthy.internal" in arg for arg in captured_argv[0])
    finally:
        clear_circuit_breaker()


def test_circuit_breaker_all_remotes_open_allows_implicit_local_fallback_when_eligible() -> None:
    """When only remote accounts exist and all are in the breaker, fallback_to_local+local login allows local fallback."""
    from agentos.cli_accounts.models import CliAccountUnavailableError
    from agentos.providers.claude_cli.errors import NativeLoopUnavailable
    from agentos.providers.claude_cli.provider import (
        clear_circuit_breaker,
        record_native_unavailable,
    )

    clear_circuit_breaker()
    try:
        engine = _make_engine()
        local_login_state = {"present": True}
        svc = CliAccountService(
            engine,
            cipher=_make_cipher(),
            local_login_check_fn=lambda: local_login_state["present"],
        )
        acc_remote = svc.create_account(
            user_id="u-cb-fb",
            provider="google-antigravity",
            label="VPS Única",
            account_kind="ssh_remote",
            config={"ssh_host": "vps-only.internal"},
            email="remote@example.com",
        )
        svc.update_routing(
            user_id="u-cb-fb",
            provider="google-antigravity",
            scope="global",
            mode="auto",
            fallback_to_local=True,
        )

        class _StubAdapter(AntigravityCliAdapter):
            def resolve_binary(self, env=None):
                return ("/usr/local/bin/agy", (1, 6, 0))

        now_val = 3000.0
        provider = ClaudeCliProvider(
            binary="/usr/local/bin/agy",
            adapter=_StubAdapter(),
            clock=lambda: now_val,
            cli_account_service=svc,
            account_user_id="u-cb-fb",
            account_provider_id="google-antigravity",
        )

        # Open breaker for the only registered remote account.
        provider.record_native_unavailable(
            NativeLoopUnavailable(
                "remote down",
                status_code=503,
                circuit_scope_key=f"account:{acc_remote.id}",
                circuit_binary="ssh-remote:agy",
            )
        )

        # 1. With fallback_to_local=True + local login present + local binary healthy -> fallback allowed!
        assert (
            svc.resolve_turn_execution(
                user_id="u-cb-fb",
                provider="google-antigravity",
                conversation_id="conv-fb",
                excluded_account_ids={acc_remote.id},
            )
            is None
        )
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-fb"}) is True

        # 2. Without local login -> both service and native_turn_available refuse fallback.
        local_login_state["present"] = False
        with pytest.raises(CliAccountUnavailableError, match="circuit breaker"):
            svc.resolve_turn_execution(
                user_id="u-cb-fb",
                provider="google-antigravity",
                conversation_id="conv-fb",
                excluded_account_ids={acc_remote.id},
            )
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-fb"}) is False

        # 3. Restore local login, disable fallback_to_local -> refused.
        local_login_state["present"] = True
        svc.update_routing(
            user_id="u-cb-fb",
            provider="google-antigravity",
            scope="global",
            fallback_to_local=False,
        )
        with pytest.raises(CliAccountUnavailableError, match="circuit breaker"):
            svc.resolve_turn_execution(
                user_id="u-cb-fb",
                provider="google-antigravity",
                conversation_id="conv-fb",
                excluded_account_ids={acc_remote.id},
            )
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-fb"}) is False

        # 4. Re-enable fallback_to_local, but if a configured local_default is also blocked -> must NOT fall back.
        svc.update_routing(
            user_id="u-cb-fb",
            provider="google-antigravity",
            scope="global",
            fallback_to_local=True,
        )
        acc_local = svc.create_account(
            user_id="u-cb-fb",
            provider="google-antigravity",
            label="PC Local",
            account_kind="local_default",
            email="local@example.com",
        )
        provider.record_native_unavailable(
            NativeLoopUnavailable(
                "local default broken",
                status_code=503,
                circuit_scope_key=f"account:{acc_local.id}",
                circuit_binary="/usr/local/bin/agy",
            )
        )
        with pytest.raises(CliAccountUnavailableError, match="circuit breaker"):
            svc.resolve_turn_execution(
                user_id="u-cb-fb",
                provider="google-antigravity",
                conversation_id="conv-fb",
                excluded_account_ids={acc_remote.id, acc_local.id},
            )
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-fb"}) is False

        # 5. Also verify global local breaker blocks implicit fallback when only remote exists.
        svc.delete_account(
            user_id="u-cb-fb",
            provider="google-antigravity",
            account_id=acc_local.id,
        )
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-fb"}) is True
        record_native_unavailable("/usr/local/bin/agy", now=now_val, reason="global local fail")
        assert provider.native_turn_available({"conversation_mode": "code", "conversation_id": "conv-fb"}) is False
    finally:
        clear_circuit_breaker()


def test_remote_ssh_staged_media_rewrites_windows_posix_and_relative_paths_in_escaped_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify staged media collects raw+resolved host_paths and rewrites escaped Windows/POSIX/relative paths in JSON."""
    import base64
    import os
    import sys
    from agentos.cli_accounts.remote_ssh import (
        _REMOTE_TURN_RUNNER_SCRIPT,
        collect_stageable_media_files,
    )

    media_sub = tmp_path / "media-sub"
    media_sub.mkdir()
    img_abs = media_sub / "shot.png"
    img_abs.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")
    img_rel_file = media_sub / "rel_shot.png"
    img_rel_file.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-rel")

    # 1. Verify collect_stageable_media_files stores both raw (POSIX / relative) and resolved host_paths.
    monkeypatch.chdir(tmp_path)
    posix_raw = img_abs.as_posix()
    rel_raw = "media-sub/rel_shot.png"
    staged = collect_stageable_media_files([posix_raw, rel_raw])
    assert len(staged) == 2
    assert staged[0]["host_path"] == posix_raw
    assert posix_raw in staged[0]["host_paths"]
    assert str(img_abs.resolve()) in staged[0]["host_paths"]
    assert staged[1]["host_path"] == rel_raw
    assert rel_raw in staged[1]["host_paths"]
    assert str(img_rel_file.resolve()) in staged[1]["host_paths"]

    # 2. Run the remote runner with a fake agy script capturing the forwarded stdin line.
    fake_agy_py = tmp_path / "fake_agy_media.py"
    fake_agy_py.write_text(
        "\n".join(
            [
                "import json, sys",
                "line = sys.stdin.readline()",
                "print(json.dumps({'stdin_line': line}), flush=True)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        fake_bin = tmp_path / "fake_agy_media.cmd"
        fake_bin.write_text(f'@echo off\r\n"{sys.executable}" "{fake_agy_py}" %*\r\n', encoding="utf-8")
    else:
        fake_bin = tmp_path / "fake_agy_media.sh"
        fake_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_agy_py}" "$@"\n', encoding="utf-8")
        fake_bin.chmod(0o755)

    # Also include a synthetic Windows POSIX-style host_path ("C:/work/shots/demo.png")
    # to guarantee rewriting of JSON-escaped backslashes ("C:\\work\\shots\\demo.png") on any OS.
    synthetic_win_posix = "C:/work/shots/demo.png"
    synthetic_win_bs = "C:\\work\\shots\\demo.png"
    setup_payload = {
        "remote_home": str(tmp_path / "rhome"),
        "remote_binary": str(fake_bin),
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
        "system_prompt": "Inspect media.",
        "mcp_url": "",
        "mcp_token": "",
        "server_name": "orin",
        "timeout_seconds": 60,
        "media_files": [
            *staged,
            {
                "host_path": synthetic_win_posix,
                "host_paths": [synthetic_win_posix],
                "rel_name": "media_02.png",
                "b64": base64.b64encode(b"\x89PNG\r\n\x1a\nwin").decode("ascii"),
            },
        ],
    }
    setup_line = json.dumps(setup_payload, ensure_ascii=False) + "\n"

    rel_win_bs = "media-sub\\rel_shot.png"
    user_payload = {
        "event": "user",
        "message": {
            "content": [
                {"type": "text", "text": f"win-json={synthetic_win_bs} posix={synthetic_win_posix}"},
                {"type": "text", "text": f"rel-win={rel_win_bs} rel-posix={rel_raw}"},
                {"type": "text", "text": f"abs-win={str(img_abs.resolve()).replace('/', chr(92))}"},
            ]
        },
    }
    user_line = json.dumps(user_payload, ensure_ascii=False) + "\n"
    # Confirm JSON escaping produced double backslashes before runner sees stdin.
    assert "C:\\\\work\\\\shots\\\\demo.png" in user_line
    assert "media-sub\\\\rel_shot.png" in user_line

    proc = subprocess.run(
        [sys.executable, "-c", _REMOTE_TURN_RUNNER_SCRIPT],
        input=(setup_line + user_line).encode("utf-8"),
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    report = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
    forwarded_line = report["stdin_line"]

    # Forwarded line remains valid JSON and every Windows/POSIX/relative host path was rewritten.
    forwarded_obj = json.loads(forwarded_line)
    texts = [item["text"] for item in forwarded_obj["message"]["content"]]
    assert "C:\\work\\shots\\demo.png" not in texts[0]
    assert "C:/work/shots/demo.png" not in texts[0]
    assert texts[0].count("media_02.png") == 2
    assert "media-sub\\rel_shot.png" not in texts[1]
    assert "media-sub/rel_shot.png" not in texts[1]
    assert texts[1].count("media_01.png") == 2
    assert "media_00.png" in texts[2]
    assert str(img_abs.resolve()) not in texts[2]


def test_choose_remote_mcp_port_avoids_recent_collisions_and_excluded() -> None:
    """Verify choose_remote_mcp_port avoids collisions across bursts and respects excluded ports."""
    from agentos.cli_accounts.remote_ssh import choose_remote_mcp_port

    excluded = {10_500, 11_000, 12_000}
    seen: list[int] = []
    for _ in range(128):
        p = choose_remote_mcp_port(exclude=excluded)
        assert 10_500 <= p <= 14_900
        assert p not in excluded
        seen.append(p)
    assert len(set(seen)) == len(seen)


def test_remote_ssh_runner_survives_stdin_eof_and_cleans_tmp_dir(tmp_path: Path) -> None:
    """Closing stdin after initial prompt (persistent_stdin=False) must NOT trip the orphan watchdog."""
    import sys
    from agentos.cli_accounts.remote_ssh import _REMOTE_TURN_RUNNER_SCRIPT

    marker = tmp_path / "workdir_marker.txt"
    fake_agy_py = tmp_path / "fake_agy_eof.py"
    fake_agy_py.write_text(
        "\n".join(
            [
                "import json, os, sys, time",
                "from pathlib import Path",
                f"Path({str(marker)!r}).write_text(os.getcwd(), encoding='utf-8')",
                "line = sys.stdin.readline()",
                "time.sleep(0.35)",
                "print(json.dumps({'ok': True, 'got': line.strip()}), flush=True)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        fake_bin = tmp_path / "fake_agy_eof.cmd"
        fake_bin.write_text(f'@echo off\r\n"{sys.executable}" "{fake_agy_py}" %*\r\n', encoding="utf-8")
    else:
        fake_bin = tmp_path / "fake_agy_eof.sh"
        fake_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_agy_py}" "$@"\n', encoding="utf-8")
        fake_bin.chmod(0o755)

    setup_payload = {
        "remote_home": str(tmp_path / "rhome"),
        "remote_binary": str(fake_bin),
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
        "system_prompt": "Test stdin EOF.",
        "mcp_url": "",
        "mcp_token": "",
        "server_name": "orin",
        "timeout_seconds": 30,
        "media_files": [],
        "watchdog_interval_seconds": 0.05,
        "kill_grace_seconds": 0.15,
    }
    setup_line = json.dumps(setup_payload) + "\n"
    user_line = json.dumps({"event": "user", "text": "hello-after-eof"}) + "\n"

    proc = subprocess.run(
        [sys.executable, "-c", _REMOTE_TURN_RUNNER_SCRIPT],
        input=(setup_line + user_line).encode("utf-8"),
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    out_obj = json.loads(proc.stdout.decode("utf-8").strip().splitlines()[-1])
    assert out_obj["ok"] is True
    assert "hello-after-eof" in out_obj["got"]
    tmp_turn_dir = Path(marker.read_text(encoding="utf-8").strip())
    assert not tmp_turn_dir.exists()


def test_remote_ssh_runner_cleans_up_on_broken_stdout_pipe(tmp_path: Path) -> None:
    """When the SSH client closes stdout abruptly, the runner must kill the child and delete tmp_dir."""
    import sys
    import time
    from agentos.cli_accounts.remote_ssh import _REMOTE_TURN_RUNNER_SCRIPT

    state_file = tmp_path / "broken_pipe_state.json"
    fake_agy_py = tmp_path / "fake_agy_stream.py"
    fake_agy_py.write_text(
        "\n".join(
            [
                "import json, os, signal, sys, time",
                "from pathlib import Path",
                "try:",
                "    signal.signal(signal.SIGTERM, signal.SIG_IGN)",
                "except Exception:",
                "    pass",
                f"Path({str(state_file)!r}).write_text(json.dumps({{'cwd': os.getcwd(), 'pid': os.getpid()}}), encoding='utf-8')",
                "for idx in range(200):",
                "    try:",
                "        print(json.dumps({'tick': idx, 'pad': 'x' * 512}), flush=True)",
                "    except BrokenPipeError:",
                "        pass",
                "    time.sleep(0.05)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    if os.name == "nt":
        fake_bin = tmp_path / "fake_agy_stream.cmd"
        fake_bin.write_text(f'@echo off\r\n"{sys.executable}" "{fake_agy_py}" %*\r\n', encoding="utf-8")
    else:
        fake_bin = tmp_path / "fake_agy_stream.sh"
        fake_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_agy_py}" "$@"\n', encoding="utf-8")
        fake_bin.chmod(0o755)

    setup_payload = {
        "remote_home": str(tmp_path / "rhome"),
        "remote_binary": str(fake_bin),
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
        "system_prompt": "Test broken pipe.",
        "mcp_url": "",
        "mcp_token": "",
        "server_name": "orin",
        "timeout_seconds": 30,
        "media_files": [],
        "watchdog_interval_seconds": 0.05,
        "kill_grace_seconds": 0.15,
    }
    runner = subprocess.Popen(
        [sys.executable, "-c", _REMOTE_TURN_RUNNER_SCRIPT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert runner.stdin is not None and runner.stdout is not None
        runner.stdin.write((json.dumps(setup_payload) + "\n").encode("utf-8"))
        runner.stdin.flush()
        first_line = runner.stdout.readline()
        assert first_line
        assert state_file.is_file()
        info = json.loads(state_file.read_text(encoding="utf-8"))
        # Simulate SSH client dying and closing the read end of stdout.
        runner.stdout.close()
        rc = runner.wait(timeout=10)
        assert rc is not None
        # Wait briefly for OS cleanup and verify tmp_dir was removed.
        deadline = time.monotonic() + 2.0
        while Path(info["cwd"]).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not Path(info["cwd"]).exists()
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait(timeout=5)
        for stream in (runner.stdin, runner.stdout, runner.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group SIGTERM->SIGKILL and orphan tests")
def test_remote_ssh_runner_sigterm_escalates_to_sigkill_and_cleans_orphans(tmp_path: Path) -> None:
    """Verify SIGTERM escalates to SIGKILL across the child process group and parent death reaps stubborn children."""
    import signal
    import sys
    import time
    from agentos.cli_accounts.remote_ssh import _REMOTE_TURN_RUNNER_SCRIPT

    def _pid_alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    state_file = tmp_path / "stubborn_state.json"
    fake_agy_py = tmp_path / "fake_agy_stubborn.py"
    fake_agy_py.write_text(
        "\n".join(
            [
                "import json, os, signal, subprocess, sys, time",
                "from pathlib import Path",
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)",
                "grandchild = subprocess.Popen([sys.executable, '-c', 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])",
                f"Path({str(state_file)!r}).write_text(json.dumps({{'cwd': os.getcwd(), 'child_pid': os.getpid(), 'grandchild_pid': grandchild.pid}}), encoding='utf-8')",
                "print(json.dumps({'ready': True}), flush=True)",
                "time.sleep(60)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    fake_bin = tmp_path / "fake_agy_stubborn.sh"
    fake_bin.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{fake_agy_py}" "$@"\n', encoding="utf-8")
    fake_bin.chmod(0o755)

    setup_payload = {
        "remote_home": str(tmp_path / "rhome"),
        "remote_binary": str(fake_bin),
        "model": "gemini-4-neon-xhigh",
        "effort": "xhigh",
        "system_prompt": "Test SIGKILL escalation.",
        "mcp_url": "",
        "mcp_token": "",
        "server_name": "orin",
        "timeout_seconds": 30,
        "media_files": [],
        "watchdog_interval_seconds": 0.05,
        "kill_grace_seconds": 0.15,
    }

    # Case A: Runner receives SIGTERM while child and grandchild both ignore SIGTERM.
    runner = subprocess.Popen(
        [sys.executable, "-c", _REMOTE_TURN_RUNNER_SCRIPT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    info: dict[str, Any] = {}
    try:
        assert runner.stdin is not None and runner.stdout is not None
        runner.stdin.write((json.dumps(setup_payload) + "\n").encode("utf-8"))
        runner.stdin.flush()
        ready = runner.stdout.readline()
        assert b"ready" in ready
        info = json.loads(state_file.read_text(encoding="utf-8"))
        runner.send_signal(signal.SIGTERM)
        runner.wait(timeout=8)
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and (
            _pid_alive(info["child_pid"])
            or _pid_alive(info["grandchild_pid"])
            or Path(info["cwd"]).exists()
        ):
            time.sleep(0.05)
        assert not _pid_alive(info["child_pid"])
        assert not _pid_alive(info["grandchild_pid"])
        assert not Path(info["cwd"]).exists()
    finally:
        for pid_key in ("child_pid", "grandchild_pid"):
            pid_val = info.get(pid_key)
            if isinstance(pid_val, int) and _pid_alive(pid_val):
                try:
                    os.kill(pid_val, signal.SIGKILL)
                except OSError:
                    pass
        if runner.poll() is None:
            runner.kill()
            runner.wait(timeout=5)

    # Case B: Parent process exits abruptly without signaling the runner (simulating sshd drop).
    state_file.unlink(missing_ok=True)
    runner_pid_file = tmp_path / "orphan_runner_pid.txt"
    launcher_code = "\n".join(
        [
            "import json, os, subprocess, sys, time",
            "from pathlib import Path",
            f"script = {repr(_REMOTE_TURN_RUNNER_SCRIPT)}",
            f"setup = {repr(json.dumps(setup_payload) + chr(10))}",
            "p = subprocess.Popen([sys.executable, '-c', script], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)",
            "p.stdin.write(setup.encode('utf-8'))",
            "p.stdin.flush()",
            "p.stdout.readline()",
            f"Path({str(runner_pid_file)!r}).write_text(str(p.pid), encoding='utf-8')",
            "os._exit(0)",
        ]
    )
    launcher = subprocess.run([sys.executable, "-c", launcher_code], timeout=15, check=False)
    assert launcher.returncode == 0
    orphan_runner_pid = int(runner_pid_file.read_text(encoding="utf-8").strip())
    info_b = json.loads(state_file.read_text(encoding="utf-8"))
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and (
            _pid_alive(orphan_runner_pid)
            or _pid_alive(info_b["child_pid"])
            or _pid_alive(info_b["grandchild_pid"])
            or Path(info_b["cwd"]).exists()
        ):
            time.sleep(0.05)
        assert not _pid_alive(orphan_runner_pid)
        assert not _pid_alive(info_b["child_pid"])
        assert not _pid_alive(info_b["grandchild_pid"])
        assert not Path(info_b["cwd"]).exists()
    finally:
        for pid_val in (orphan_runner_pid, info_b.get("child_pid"), info_b.get("grandchild_pid")):
            if isinstance(pid_val, int) and _pid_alive(pid_val):
                try:
                    os.kill(pid_val, signal.SIGKILL)
                except OSError:
                    pass


def _extract_remote_forward_port(argv: Sequence[str]) -> int | None:
    for idx, arg in enumerate(argv):
        if arg == "-R" and idx + 1 < len(argv):
            spec = argv[idx + 1]
            parts = spec.split(":")
            if len(parts) >= 2:
                try:
                    return int(parts[1])
                except ValueError:
                    return None
    return None


class _FakeCliProcess:
    """Minimal Popen double with deterministic stdout/stderr streams for native_loop tests."""

    def __init__(self, *, stdout_lines: Sequence[str] = (), stderr_text: str = "", returncode: int = 0) -> None:
        import io

        self.stdin = io.StringIO()
        self.stdout = io.StringIO("".join(stdout_lines))
        self.stderr = io.StringIO(stderr_text)
        self._returncode = returncode
        self.pid = 42424

    def poll(self) -> int:
        return self._returncode

    def wait(self, timeout: float | None = None) -> int:  # noqa: ARG002
        return self._returncode

    def terminate(self) -> None:
        return None

    def kill(self) -> None:
        return None


class _RecordingSink:
    def __init__(self) -> None:
        self.inits: list[Any] = []
        self.texts: list[str] = []

    def on_init(self, init: Any) -> None:
        self.inits.append(init)

    def on_text(self, text: str) -> None:
        self.texts.append(text)

    def on_thinking(self, text: str) -> None:
        return None

    def on_tool_use_started(self, tool_use_id: str, tool_name: str, message_id: str | None = None) -> None:
        return None

    def on_tool_input_progress(self, tool_use_id: str, tool_name: str, byte_count: int) -> None:
        return None

    def on_tool_use_complete(
        self, tool_use_id: str, tool_name: str, tool_input: Mapping[str, Any], message_id: str | None = None
    ) -> None:
        return None

    def on_assistant_usage(self, message_id: str, usage: Any) -> None:
        return None

    def on_rate_limit(self, state: Any) -> None:
        return None


def test_taken_ssh_tunnel_port_is_a_retryable_network_error_and_never_opens_the_breaker(
    tmp_path: Path,
) -> None:
    """The turn starts over with another port (the runtime retries a transport error); the CLI breaker stays closed."""
    from agentos.cli_accounts.remote_ssh import SshRouteProbeResult
    from agentos.providers.claude_cli.errors import NativeLoopUnavailable, ProviderTransportError
    from agentos.providers.claude_cli.provider import _is_circuit_open, clear_circuit_breaker

    clear_circuit_breaker()
    try:
        engine = _make_engine()
        svc = CliAccountService(
            engine,
            cipher=_make_cipher(),
            ssh_probe_fn=lambda routes: SshRouteProbeResult(ok=True, route=routes[0], latency_ms=5),
            local_login_check_fn=lambda: False,
        )
        acc_remote = svc.create_account(
            user_id="u-pf-nobackup",
            provider="google-antigravity",
            label="Única VPS",
            account_kind="ssh_remote",
            config={"ssh_host": "vps-only.internal"},
            email="only@example.com",
        )
        svc.update_routing(
            user_id="u-pf-nobackup",
            provider="google-antigravity",
            scope="global",
            mode="auto",
            fallback_to_local=False,
        )

        class _StubAdapter(AntigravityCliAdapter):
            def resolve_binary(self, env=None):
                return ("/usr/local/bin/agy", (1, 6, 0))

        ports: list[int | None] = []

        def fake_popen(argv, **_kwargs):
            port = _extract_remote_forward_port(argv)
            ports.append(port)
            return _FakeCliProcess(
                stdout_lines=(),
                stderr_text=f"Error: remote port forwarding failed for listen port {port}\n",
                returncode=255,
            )

        now_val = 7000.0
        provider = ClaudeCliProvider(
            binary="/usr/local/bin/agy",
            model="gemini-4-neon-xhigh",
            adapter=_StubAdapter(),
            clock=lambda: now_val,
            popen_factory=fake_popen,
            cli_account_service=svc,
            account_user_id="u-pf-nobackup",
            account_provider_id="google-antigravity",
        )
        req = NativeTurnRequest(
            system_prompt="test",
            prior_history="",
            user_content=[{"type": "text", "text": "ping"}],
            executor=SimpleNamespace(
                list_tools=lambda: [],
                is_known_tool=lambda _n: False,
                call_tool=lambda _r: None,
            ),
            model="gemini-4-neon-xhigh",
            effort="xhigh",
            max_turns=2,
            cwd=tmp_path,
            conversation_id="conv-pf-nobackup",
            user_id="u-pf-nobackup",
            workspace_root=tmp_path,
            deadline_monotonic=now_val + 60.0,
            cancel_check=lambda: False,
        )
        for _ in range(2):
            handle = provider.start_native_turn(req)
            try:
                with pytest.raises(ProviderTransportError) as exc_info:
                    handle.run_until_result(_RecordingSink())
            finally:
                handle.close()

        assert not isinstance(exc_info.value, NativeLoopUnavailable)
        assert exc_info.value.end_reason == "remote_port_forwarding_failed"
        assert exc_info.value.status_code == 503
        assert len(set(ports)) == 2
        assert all(port is not None and 10_500 <= port <= 14_900 for port in ports)
        assert _is_circuit_open("ssh-remote:agy", now=now_val, scope_key=f"account:{acc_remote.id}") is False
        assert _is_circuit_open("ssh-remote:agy", now=now_val) is False
        assert _is_circuit_open("/usr/local/bin/agy", now=now_val) is False
    finally:
        clear_circuit_breaker()
