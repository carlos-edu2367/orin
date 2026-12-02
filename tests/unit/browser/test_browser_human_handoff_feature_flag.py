"""Tests for browser.humanHandoff.enabled feature flag (default False, Scope.USER_ONLY, ALWAYS_IGNORED_FROM_PROJECT)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import insert
from starlette.websockets import WebSocketDisconnect

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.native_turn import RuntimeToolExecutor
from agentos.agentic.phases import Phase
from agentos.agentic.workspace import ConversationWorkspace
from agentos.api.browser_control_routes import register_browser_control_routes
from agentos.browser.handoff_store import PostgresBrowserHandoffStore
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import (
    conversations,
    mcp_servers,
    provider_configurations,
    provider_model_catalog,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher
from agentos.persistence.sqlite import create_local_engine
from agentos.settings.keys_web_browser import (
    BROWSER_HUMAN_HANDOFF_KEY,
    is_browser_human_handoff_enabled,
)
from agentos.settings.loader import ALWAYS_IGNORED_FROM_PROJECT, load_effective_settings
from agentos.settings.registry import REGISTRY, Scope
from agentos.workers.chat import ChatWorker


def test_setting_registered_user_only_default_false_and_ignored_from_project(
    tmp_path: Path, monkeypatch
) -> None:
    """browser.humanHandoff.enabled is bool, default False, Scope.USER_ONLY, pt-BR metadata, and ignored from project."""
    cfg_dir = tmp_path / "orin-config"
    cfg_dir.mkdir()
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg_dir))

    spec = REGISTRY.get(BROWSER_HUMAN_HANDOFF_KEY)
    assert spec is not None
    assert spec.type == "boolean"
    assert spec.default is False
    assert spec.scope is Scope.USER_ONLY
    assert spec.label and "navegador" in spec.label.lower()
    assert spec.description and "padrão" in spec.description.lower()

    assert BROWSER_HUMAN_HANDOFF_KEY in ALWAYS_IGNORED_FROM_PROJECT

    # Even in a trusted repository, .orin/settings.json CANNOT enable browser.humanHandoff.enabled
    repo = tmp_path / "repo"
    (repo / ".orin").mkdir(parents=True)
    (repo / ".orin" / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    eff_repo = load_effective_settings(repo, trusted=True)
    assert is_browser_human_handoff_enabled(eff_repo) is False
    assert is_browser_human_handoff_enabled(None) is False

    # User settings file CAN enable it
    (cfg_dir / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    eff_user = load_effective_settings(repo, trusted=True)
    assert is_browser_human_handoff_enabled(eff_user) is True
    assert is_browser_human_handoff_enabled(None) is True


def test_default_disabled_hides_tools_in_runtime_and_executor_and_returns_404_on_routes_and_ws(
    tmp_path: Path, monkeypatch
) -> None:
    """With browser.humanHandoff.enabled at default (False):
    - No browser_request_* tool is published in AgentToolset, runtime._tool_schemas() (Chat/Code), or RuntimeToolExecutor.
    - All 6 /v1/conversations/{id}/browser/control/* REST routes return HTTP 404.
    - WebSocket /v1/conversations/{id}/browser/screen closes with 4404.
    """
    cfg_dir = tmp_path / "empty-config"
    cfg_dir.mkdir()
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg_dir))
    monkeypatch.setenv("AGENTOS_PROVIDER_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))

    db_path = tmp_path / "flag_off.db"
    engine = create_local_engine(f"sqlite+pysqlite:///{db_path.as_posix()}")
    cipher = ProviderSecretCipher(key=Fernet.generate_key().decode("ascii"))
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
                    server_id="srv_pw_flag",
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

        # 1. AgentToolset + runtime._tool_schemas() + RuntimeToolExecutor publish NO browser_request_* tools
        chat_store = PostgresChatStore(engine)
        worker = ChatWorker(chat_store, workspace_root=str(tmp_path / "ws"))
        rec = chat_store.create(
            user_id="u1",
            message="Acesse o portal",
            provider="openai",
            model_id="gpt-5",
            idempotency_key="flag-off-1",
        )
        turn = chat_store.claim(rec.turn_id)
        assert turn is not None
        sess = worker._build_session_for(turn)
        rt = sess.build_runtime()
        assert rt.phases is not None
        assert rt.toolset._browser_handoff_store is not None
        assert rt.toolset._mcp_provider is not None
        assert rt.toolset._mcp_provider.has_active_browser_server() is True

        for ph in (Phase.ORIENT, Phase.PLAN, Phase.EXECUTE, Phase.VERIFY, Phase.RESPOND):
            rt.phases.current = ph
            names = {(s.get("function") or s).get("name") for s in rt._tool_schemas(turn) if isinstance(s, dict)}
            assert "browser_request_help" not in names
            assert "browser_request_secret" not in names

        # Code Mode also withholds them when flag is False
        rt.phases = None
        rt.toolset._code_mode_active = True
        code_names = {(s.get("function") or s).get("name") for s in rt._tool_schemas({**turn, "code_mode": "code"}) if isinstance(s, dict)}
        assert "browser_request_help" not in code_names
        assert "browser_request_secret" not in code_names

        # RuntimeToolExecutor exposes neither
        executor = RuntimeToolExecutor(runtime=rt, turn=turn, tool_schemas=rt._tool_schemas(turn))
        exec_names = {sp.name for sp in executor.list_tools()}
        assert "BrowserRequestHelp" not in exec_names and "browser_request_help" not in exec_names
        assert "BrowserRequestSecret" not in exec_names and "browser_request_secret" not in exec_names

        # Direct AgentToolset check
        ws = ConversationWorkspace(tmp_path / "ws_direct")
        ts_direct = AgentToolset(ws, browser_handoff_store=PostgresBrowserHandoffStore(engine))
        direct_names = {d.name for d in ts_direct.definitions()}
        assert "browser_request_help" not in direct_names
        assert "browser_request_secret" not in direct_names
        assert ts_direct._browser_request_help("CAPTCHA").error_code == "BROWSER_HANDOFF_DISABLED"
        assert ts_direct._browser_request_secret("Senha", "e1", "s1", "Login").error_code == "BROWSER_HANDOFF_DISABLED"

        # 2. All 6 REST routes return 404 and WebSocket closes with 4404
        with engine.begin() as conn:
            conn.execute(
                insert(conversations).values(
                    conversation_id="conv-flag-off",
                    user_id="u1",
                    title="Flag off",
                    provider="openai",
                    model_id="gpt-5",
                    state="active",
                    created_at=now,
                    updated_at=now,
                )
            )
        store = PostgresBrowserHandoffStore(engine, cipher=cipher)
        app = FastAPI()
        services = SimpleNamespace(
            engine=engine,
            provider_cipher=cipher,
            browser_handoff_store=store,
            security=SimpleNamespace(authorize=lambda *a, **k: None),
        )
        register_browser_control_routes(
            app,
            services,
            principal_for=lambda _req, mutable=False: SimpleNamespace(user_id="u1"),
            principal_for_websocket=lambda _ws: (SimpleNamespace(user_id="u1"), None),
        )
        client = TestClient(app)

        assert client.get("/v1/conversations/conv-flag-off/browser/control").status_code == 404
        assert client.post(
            "/v1/conversations/conv-flag-off/browser/control/request",
            json={"kind": "help", "reason": "CAPTCHA"},
        ).status_code == 404
        assert client.post("/v1/conversations/conv-flag-off/browser/control/take", json={}).status_code == 404
        assert client.post("/v1/conversations/conv-flag-off/browser/control/release", json={}).status_code == 404
        assert client.post("/v1/conversations/conv-flag-off/browser/control/cancel", json={}).status_code == 404
        assert client.post(
            "/v1/conversations/conv-flag-off/browser/control/secret",
            json={"field_ref": "e1", "snapshot_id": "s1", "secret_value": "pass123"},
        ).status_code == 404

        with pytest.raises(WebSocketDisconnect) as ws_exc:
            with client.websocket_connect("/v1/conversations/conv-flag-off/browser/screen"):
                pass
        assert ws_exc.value.code == 4404
    finally:
        engine.dispose()


def test_flag_is_exposed_via_effective_user_settings_and_not_in_code_mode_settings(
    tmp_path: Path, monkeypatch
) -> None:
    """browser.humanHandoff.enabled is a USER_ONLY registry setting exposed via /v1/settings/effective,
    never injected into /v1/code-mode/settings."""
    from agentos.api import ApiServices, AuthenticatedPrincipal, InMemorySecurityService, create_app
    from agentos.code_mode.models import CodeModeSettings

    cfg_dir = tmp_path / "user-cfg"
    cfg_dir.mkdir()
    monkeypatch.setenv("ORIN_USER_DIR", str(cfg_dir))

    security = InMemorySecurityService()
    security.add_pat("pat-flag", AuthenticatedPrincipal("u1", "cred-1", frozenset({"api"})))

    class _RuntimeStub:
        def get_code_mode(self, _user_id: str) -> CodeModeSettings:
            return CodeModeSettings()

    client = TestClient(create_app(ApiServices(security=security, agentic_runtime=_RuntimeStub())))
    headers = {"Authorization": "Bearer pat-flag"}

    cm_res = client.get("/v1/code-mode/settings", headers=headers)
    assert cm_res.status_code == 200
    assert "browser_human_handoff_enabled" not in cm_res.json()

    eff_off = client.get("/v1/settings/effective", headers=headers)
    assert eff_off.status_code == 200
    assert (((eff_off.json().get("values") or {}).get("browser") or {}).get("humanHandoff") or {}).get("enabled") is not True

    (cfg_dir / "settings.json").write_text(
        json.dumps({"browser": {"humanHandoff": {"enabled": True}}}),
        encoding="utf-8",
    )
    eff_on = client.get("/v1/settings/effective", headers=headers)
    assert eff_on.status_code == 200
    assert eff_on.json()["values"]["browser"]["humanHandoff"]["enabled"] is True
    assert "browser_human_handoff_enabled" not in client.get("/v1/code-mode/settings", headers=headers).json()
