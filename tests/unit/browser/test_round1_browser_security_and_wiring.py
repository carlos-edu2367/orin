"""Regression tests for Round 1 blockers B-05, B-06, B-07, B-08 and NB-04."""
from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import insert

from agentos.api.gateway import ApiServices, create_app
from agentos.api.security import AuthenticatedPrincipal, InMemorySecurityService
from agentos.browser.cdp_manager import find_chromium_executable
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.browser.secret_filler import (
    BrowserSnapshotRegistry,
    SecretFiller,
    WorkerControlServer,
)
from agentos.conversations.chat import PostgresChatStore
from agentos.mcp.models import (
    McpAuthKind,
    McpServerConfig,
    McpServerState,
    McpTransport,
)
from agentos.mcp.toolset import McpToolProvider
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import (
    mcp_servers,
    provider_configurations,
    provider_model_catalog,
)
from agentos.persistence.sqlite import create_local_engine


@pytest.fixture(autouse=True)
def _enable_browser_human_handoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    cfg = tmp_path / "orin_cfg_handoff"
    cfg.mkdir(exist_ok=True)
    (cfg / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg))


def test_b05_missing_chromium_fails_closed_without_proxy_bypass(tmp_path: Path, monkeypatch) -> None:
    """B-05: when find_chromium_executable() returns None, Playwright MCP MUST fail closed."""
    monkeypatch.setenv("ORIN_BROWSER_CDP_MANAGER", "1")

    cfg = McpServerConfig(
        server_id="srv_pw",
        user_id="u1",
        slug="playwright",
        display_name="Playwright",
        transport=McpTransport.STDIO,
        command="npx",
        args=("-y", "@playwright/mcp@0.0.28"),
        auth_kind=McpAuthKind.NONE,
        state=McpServerState.ACTIVE,
    )
    launched: list[McpServerConfig] = []

    class _CaptureClient:
        def __init__(self, c: McpServerConfig, secrets: Any) -> None:
            launched.append(c)

        def initialize(self) -> None:
            pass

        def close(self) -> None:
            pass

    import agentos.mcp.toolset as ts_mod

    with (
        patch("agentos.browser.cdp_manager.find_chromium_executable", return_value=None),
        patch.object(ts_mod, "build_client", _CaptureClient),
    ):
        provider = McpToolProvider([(cfg, (), {})], client_factory=ts_mod.build_client, user_id="u1")
        with pytest.raises(RuntimeError, match="LocalValidatingProxy"):
            provider._session(cfg, {})

    assert launched == []


def test_b05_find_chromium_executable_checks_playwright_cache(tmp_path: Path, monkeypatch) -> None:
    """B-05: find_chromium_executable discovers Chromium inside PLAYWRIGHT_BROWSERS_PATH."""
    pw_root = tmp_path / "ms-playwright"
    chrome_bin = pw_root / "chromium-1200" / "chrome-win" / "chrome.exe"
    chrome_bin.parent.mkdir(parents=True)
    chrome_bin.write_bytes(b"MZ")

    monkeypatch.delenv("ORIN_CHROMIUM_PATH", raising=False)
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(pw_root))
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path / "none1"))
    monkeypatch.setenv("PROGRAMFILES(X86)", str(tmp_path / "none2"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "none3"))

    with patch("agentos.browser.cdp_manager.shutil.which", return_value=None):
        found = find_chromium_executable()
    assert found == str(chrome_bin)


def test_b06_b07_real_worker_session_wires_browser_handoff_store_and_conversation_id(
    tmp_path: Path, monkeypatch
) -> None:
    """B-06 & B-07: real ChatWorker._build_session_for / TurnSession wires browser_handoff_store & conversation_id."""
    key = Fernet.generate_key().decode("ascii")
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", key)

    db_path = tmp_path / "prod_wiring.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)
        now = datetime.now(UTC)
        with engine.begin() as conn:
            conn.execute(
                insert(provider_configurations).values(
                    user_id="u1",
                    provider="openai",
                    secret_ref="enc:v1:dummy",
                    enabled=True,
                    created_at=now,
                    updated_at=now,
                )
            )
            conn.execute(
                insert(provider_model_catalog).values(
                    user_id="u1",
                    provider="openai",
                    model_id="gpt-5",
                    display_name="GPT-5",
                    capabilities=["tools"],
                    input_modalities=["text"],
                    output_modalities=["text"],
                    refreshed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
            conn.execute(
                insert(mcp_servers).values(
                    server_id="srv_pw_prod",
                    user_id="u1",
                    slug="playwright",
                    display_name="Playwright",
                    transport="stdio",
                    command="npx",
                    args=["-y", "@playwright/mcp@0.0.28"],
                    secret_names=[],
                    auth_kind="none",
                    state="active",
                    created_at=now,
                    updated_at=now,
                )
            )

        chat_store = PostgresChatStore(engine)
        receipt = chat_store.create(
            user_id="u1",
            message="abra o navegador",
            provider="openai",
            model_id="gpt-5",
            idempotency_key="wire-1",
        )
        turn = {
            "turn_id": receipt.turn_id,
            "conversation_id": receipt.conversation_id,
            "user_id": "u1",
            "execution_id": f"exec_{receipt.turn_id}",
            "provider": "openai",
            "model_id": "gpt-5",
            "user_message": "abra o navegador",
            "conversation_mode": "chat",
        }

        from agentos.agentic.session import TurnSession
        from agentos.workers.chat import ChatWorker

        worker = ChatWorker(
            chat_store,
            workspace_root=str(tmp_path / "workspaces"),
        )
        session = worker._build_session_for(turn)
        assert isinstance(session, TurnSession)

        # B-06: browser_handoff_store is wired into TurnSession AND AgentToolset,
        # so browser_request_help and browser_request_secret are published in production.
        assert session.browser_handoff_store is not None
        toolset = session._toolset(
            subagents=True,
            code_mode_active=False,
        )
        published_names = {d.name for d in toolset.definitions()}
        assert "browser_request_help" in published_names
        assert "browser_request_secret" in published_names

        # B-07: McpToolProvider received the real conversation_id (NOT "default") and handoff_store!
        assert session.mcp_provider is not None
        assert session.mcp_provider._conversation_id == receipt.conversation_id
        assert session.mcp_provider._handoff_store is session.browser_handoff_store
    finally:
        engine.dispose()


def test_b08_and_nb04_submit_browser_secret_requires_pending_single_use_and_never_leaks_cdp_error(
    tmp_path: Path, monkeypatch
) -> None:
    """B-08 & NB-04: pending kind=secret handoff required, single-use, CDP error redacted, cipher required=True."""
    db_path = tmp_path / "b08.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    try:
        upgrade(engine)

        # NB-04: without encryption key in env or data_dir, _get_cipher() fails closed
        empty_data = tmp_path / "empty_data"
        empty_data.mkdir()
        with patch.dict(os.environ, {"ORIN_DATA_DIR": str(empty_data)}, clear=False):
            monkeypatch.delenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", raising=False)
            monkeypatch.delenv("APP_MASTER_KEY", raising=False)
            with pytest.raises(ValueError):
                PostgresBrowserHandoffStore(engine)._get_cipher()

        key = Fernet.generate_key().decode("ascii")
        monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", key)

        chat_store = PostgresChatStore(engine)
        receipt = chat_store.create(
            user_id="user-a",
            message="hi",
            provider="openai",
            model_id="gpt-5",
            idempotency_key="b08-1",
        )
        conv_id = receipt.conversation_id
        hstore = PostgresBrowserHandoffStore(engine)
        reg = BrowserSnapshotRegistry()
        snap = reg.record_snapshot(conv_id, '- textbox "Password" [ref=e1]\n')
        cdp_calls: list[tuple[str, dict[str, Any]]] = []
        secret_token = "S3cr3t!Pass#9988"
        should_fail_cdp = {"flag": True}

        def _cdp_caller(target_id, method, params):
            cdp_calls.append((method, dict(params)))
            if method == "Accessibility.getFullAXTree":
                return {
                    "nodes": [
                        {
                            "role": {"value": "textbox"},
                            "name": {"value": "Password"},
                            "backendDOMNodeId": 42,
                        }
                    ]
                }
            if method == "Input.insertText" and should_fail_cdp["flag"]:
                raise RuntimeError(f"CDP insertText crashed on payload={params!r}")
            return {}

        filler = SecretFiller(registry=reg, cdp_port=9222, cdp_caller=_cdp_caller)
        ctrl = WorkerControlServer(
            conversation_id=conv_id,
            user_id="user-a",
            secret_filler=filler,
            handoff_store=hstore,
        )
        cport = ctrl.start()
        try:
            hstore.upsert_cdp_session(
                conversation_id=conv_id,
                user_id="user-a",
                cdp_port=9222,
                proxy_port=9223,
                worker_control_port=cport,
                control_token=ctrl.control_token,
                pid=os.getpid(),
                status="active",
            )
            sec = InMemorySecurityService()
            sec.add_pat("pat-a", AuthenticatedPrincipal("user-a", "cred-a", frozenset({"api"})))
            svcs = ApiServices(security=sec, conversation_application=chat_store)
            svcs.engine = engine
            app = create_app(svcs)
            client = TestClient(app)

            # 1. Zero pending handoff -> 409 and ZERO CDP calls
            r_no_req = client.post(
                f"/v1/conversations/{conv_id}/browser/control/secret",
                headers={"Authorization": "Bearer pat-a"},
                json={"field_ref": "e1", "snapshot_id": snap.snapshot_id, "secret_value": secret_token},
            )
            assert r_no_req.status_code == 409
            assert cdp_calls == []
            assert secret_token not in r_no_req.text

            # 2. Pending kind="help" (not secret) -> still 409 and ZERO CDP calls
            hstore.create_request(
                conversation_id=conv_id,
                turn_id="t1",
                user_id="user-a",
                kind="help",
                reason="captcha",
            )
            r_help = client.post(
                f"/v1/conversations/{conv_id}/browser/control/secret",
                headers={"Authorization": "Bearer pat-a"},
                json={"field_ref": "e1", "snapshot_id": snap.snapshot_id, "secret_value": secret_token},
            )
            assert r_help.status_code == 409
            assert cdp_calls == []

            # 3. Pending kind="secret", CDP throws echoing secret_value -> 500 WITHOUT secret leak, and consumed (single-use)
            req_err = hstore.create_request(
                conversation_id=conv_id,
                turn_id="t1",
                user_id="user-a",
                kind="secret",
                reason="password",
                field_ref="e1",
                snapshot_id=snap.snapshot_id,
            )
            r_err = client.post(
                f"/v1/conversations/{conv_id}/browser/control/secret",
                headers={"Authorization": "Bearer pat-a"},
                json={
                    "request_id": req_err["request_id"],
                    "field_ref": "e1",
                    "snapshot_id": snap.snapshot_id,
                    "secret_value": secret_token,
                },
            )
            assert r_err.status_code == 500
            assert secret_token not in r_err.text

            # Replay with same request_id -> 409 (single-use)
            cdp_count_before = len(cdp_calls)
            r_replay = client.post(
                f"/v1/conversations/{conv_id}/browser/control/secret",
                headers={"Authorization": "Bearer pat-a"},
                json={
                    "request_id": req_err["request_id"],
                    "field_ref": "e1",
                    "snapshot_id": snap.snapshot_id,
                    "secret_value": secret_token,
                },
            )
            assert r_replay.status_code == 409
            assert len(cdp_calls) == cdp_count_before

            # 4. Pending kind="secret", CDP succeeds -> 200, second submit with same request_id -> 409
            should_fail_cdp["flag"] = False
            req_ok = hstore.create_request(
                conversation_id=conv_id,
                turn_id="t1",
                user_id="user-a",
                kind="secret",
                reason="password",
                field_ref="e1",
                snapshot_id=snap.snapshot_id,
            )
            r_ok = client.post(
                f"/v1/conversations/{conv_id}/browser/control/secret",
                headers={"Authorization": "Bearer pat-a"},
                json={
                    "request_id": req_ok["request_id"],
                    "field_ref": "e1",
                    "snapshot_id": snap.snapshot_id,
                    "secret_value": secret_token,
                },
            )
            assert r_ok.status_code == 200
            assert secret_token not in r_ok.text

            r_ok_replay = client.post(
                f"/v1/conversations/{conv_id}/browser/control/secret",
                headers={"Authorization": "Bearer pat-a"},
                json={
                    "request_id": req_ok["request_id"],
                    "field_ref": "e1",
                    "snapshot_id": snap.snapshot_id,
                    "secret_value": secret_token,
                },
            )
            assert r_ok_replay.status_code == 409
        finally:
            ctrl.stop()
    finally:
        engine.dispose()
