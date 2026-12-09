from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine

from agentos.agentic.tool_deferral import ALWAYS_LOADED_CODE_TOOLS, CODE_MODE_CORE_TOOLS
from agentos.agentic.tools.public_names import PUBLIC_NAMES
from agentos.agentic.tools.registry import default_registry
from agentos.api.contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.api.memory_review_routes import register_memory_review_routes
from agentos.api.security import AuthenticatedPrincipal
from agentos.code_mode.models import CodePermissionMode
from agentos.memory.models_write import MemoryWriteContext
from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
from agentos.persistence.postgres.schema import metadata
from agentos.permissions.engine import PermissionEngine
from agentos.settings.loader import EffectiveSettings, SettingsLayer


class _FakeSecurity:
    def authorize(self, *args, **kwargs):
        return None

    def check_rate_limit(self, *args, **kwargs):
        return None


def _perm_engine(tmp_path: Path, *, allow=()) -> PermissionEngine:
    perms = {"allow": list(allow)} if allow else {}
    settings = EffectiveSettings(
        data={"permissions": perms},
        provenance={},
        layers=(SettingsLayer(name="user", path=None, data={"permissions": perms}),),
        trusted=True,
        errors=(),
        untrusted_ignored=(),
    )
    return PermissionEngine(tmp_path, settings)


def test_forget_memory_tool_spec_deferral_and_requires_human_enforcement(tmp_path: Path):
    assert "forget_memory" in CODE_MODE_CORE_TOOLS
    assert "forget_memory" not in ALWAYS_LOADED_CODE_TOOLS
    assert PUBLIC_NAMES["forget_memory"] == "ForgetMemory"

    spec = default_registry().get("forget_memory")
    assert spec is not None
    assert spec.requires_human is True

    engine = _perm_engine(tmp_path, allow=["ForgetMemory"])
    # Fase 2: in FULL_AUTONOMY with the person's authority the gate is lifted (and audited)...
    dec_person = engine.decide(
        "forget_memory",
        {"memory_id": "mem_1", "action": "forget"},
        CodePermissionMode.FULL_AUTONOMY,
        requires_human=True,
    )
    assert dec_person.behavior == "allow" and dec_person.authority_note == "requires_human"
    # ...but not for a turn that is not the person's, even with an explicit allow rule.
    for initiator in ("pulse", "schedule", "subagent"):
        dec_full = engine.decide(
            "forget_memory",
            {"memory_id": "mem_1", "action": "forget"},
            CodePermissionMode.FULL_AUTONOMY,
            requires_human=True,
            initiator_kind=initiator,
        )
        assert dec_full.behavior == "ask", initiator
        assert dec_full.requires_human is True

    # In ACCEPT_EDITS it must also ask
    dec_accept = engine.decide(
        "forget_memory",
        {"memory_id": "mem_1", "action": "pause"},
        CodePermissionMode.ACCEPT_EDITS,
        requires_human=True,
    )
    assert dec_accept.behavior == "ask"
    assert dec_accept.requires_human is True

    # In DONT_ASK it must deny
    dec_dont_ask = engine.decide(
        "forget_memory",
        {"memory_id": "mem_1", "action": "forget"},
        CodePermissionMode.DONT_ASK,
        requires_human=True,
    )
    assert dec_dont_ask.behavior == "deny"


def test_pause_resume_endpoints_and_recall_exclusion(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'mem_pause.db'}")
    metadata.create_all(engine)

    store = PostgresAgentMemoryStore(engine, "user_a", data_dir=tmp_path / "data")
    saved = store.save(
        "Usar PostgreSQL 16 em producao para a aplicacao principal",
        context=MemoryWriteContext(source_kind="user", actor="user"),
        quarantine_enabled=False,
    )
    mem_id = saved["memory_id"]
    assert any(m["memory_id"] == mem_id for m in store.search("PostgreSQL"))

    app = FastAPI()

    @app.exception_handler(ApplicationNotFoundError)
    async def _nf(_req, _exc):
        return JSONResponse({"error": {"code": "not_found"}}, status_code=404)

    @app.exception_handler(ApplicationValidationError)
    async def _val(_req, exc):
        return JSONResponse({"error": {"code": "validation", "message": str(exc)}}, status_code=422)

    def principal_for(request, *, mutable=False):
        uid = request.headers.get("X-Test-User", "user_a")
        return AuthenticatedPrincipal(
            user_id=uid,
            credential_ref=f"cred_{uid}",
            scopes=frozenset({"*"}),
            credential_kind="session",
            session_id="sess_1",
        )

    register_memory_review_routes(app, SimpleNamespace(engine=engine, security=_FakeSecurity()), principal_for)
    client = TestClient(app)

    # Pause memory
    pause_resp = client.post(f"/v1/memory/{mem_id}/pause")
    assert pause_resp.status_code == 200
    assert pause_resp.json()["status"] == "paused"

    # Paused filter returns 200 with the paused memory
    list_paused = client.get("/v1/memory/review", params={"status": "paused"})
    assert list_paused.status_code == 200
    assert len(list_paused.json()["items"]) == 1
    assert list_paused.json()["items"][0]["memory_id"] == mem_id
    assert list_paused.json()["counts"]["paused"] == 1

    # Paused memory must NOT enter recall/search
    assert all(m["memory_id"] != mem_id for m in store.search("PostgreSQL"))

    # Profile B cannot pause/resume A's memory
    assert client.post(f"/v1/memory/{mem_id}/resume", headers={"X-Test-User": "user_b"}).status_code == 404

    # Resume memory
    resume_resp = client.post(f"/v1/memory/{mem_id}/resume")
    assert resume_resp.status_code == 200
    assert resume_resp.json()["status"] == "active"

    # Resumed memory re-enters recall/search
    assert any(m["memory_id"] == mem_id for m in store.search("PostgreSQL"))
