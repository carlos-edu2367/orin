"""Unit and API tests for multi-account CLI provider routing, SSH remote execution and storage."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import io
import json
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
    # Secrets must NEVER appear in argv.
    joined_argv = " ".join(launch.argv)
    assert "bearer-ephemeral-xyz" not in joined_argv
    assert "Super secret system instructions" not in joined_argv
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
                "ssh_user": "matheus",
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
