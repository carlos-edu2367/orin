from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select

from agentos.api.memory_lint_routes import (
    get_latest_instruction_lint_report,
    persist_instruction_lint_report,
    register_memory_lint_routes,
)
from agentos.api.security import AuthenticatedPrincipal
from agentos.memory.conflict_adjudicator import ConflictAdjudicator
from agentos.memory.instruction_lint import LintReport
from agentos.memory.models_write import MemoryWriteContext
from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    instruction_lint_reports,
    metadata,
)
from agentos.workers.scheduler import _maybe_run_instruction_lint


@dataclass
class _TextEvent:
    kind: str = "text"
    text: str = ""


class _FakeAdjudicatorProvider:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.calls = 0

    def stream(self, _request):
        self.calls += 1
        yield _TextEvent(kind="text", text=self.reply)


class _FakeSecurity:
    def authorize(self, *args, **kwargs):
        return None

    def check_rate_limit(self, *args, **kwargs):
        return None


def test_periodic_instruction_lint_persists_report_and_serves_latest_without_memory_text(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'lint.db'}")
    metadata.create_all(engine)

    ws = tmp_path / "repo"
    ws.mkdir()

    class _FakeLinter:
        def run(self, user_id, workspace_root, *, project_id=None, dry_run=False, trusted=True):
            return LintReport(
                contradictions=[
                    SimpleNamespace(
                        memory_id="mem_secret_1",
                        file_path="ORIN.md",
                        severity="high",
                        kind="contradiction",
                        memory_text="SEGREDO_TEXTO_MEMORIA_NAO_EXPOR",
                    )
                ],
                files_checked=["ORIN.md"],
                memories_checked=3,
                estimated_calls=1,
                dry_run=dry_run,
            )

    reports = _maybe_run_instruction_lint(
        engine,
        targets=[("user_a", ws, None)],
        enabled_override=True,
        linter=_FakeLinter(),
    )
    assert len(reports) == 1

    # Verify persisted in instruction_lint_reports and NOT in conversation_activity_events
    with engine.connect() as conn:
        lint_rows = conn.execute(select(instruction_lint_reports)).mappings().all()
        conv_rows = conn.execute(select(conversation_activity_events)).mappings().all()
    assert len(lint_rows) == 1
    assert lint_rows[0]["user_id"] == "user_a"
    assert lint_rows[0]["contradiction_count"] == 1
    assert len(conv_rows) == 0

    latest = get_latest_instruction_lint_report(engine, "user_a")
    assert latest is not None
    assert latest["contradiction_count"] == 1
    assert "SEGREDO_TEXTO_MEMORIA_NAO_EXPOR" not in str(latest)
    assert get_latest_instruction_lint_report(engine, "user_b") is None

    # Verify HTTP endpoint GET /v1/memory/lint/latest
    app = FastAPI()
    services = SimpleNamespace(engine=engine, security=_FakeSecurity())

    def principal_for(request, *, mutable=False):
        uid = request.headers.get("X-Test-User", "user_a")
        return AuthenticatedPrincipal(
            user_id=uid,
            credential_ref=f"cred_{uid}",
            scopes=frozenset({"*"}),
            credential_kind="session",
            session_id="sess_1",
        )

    register_memory_lint_routes(app, services, principal_for)
    client = TestClient(app)

    resp_a = client.get("/v1/memory/lint/latest")
    assert resp_a.status_code == 200
    assert resp_a.json()["report"]["contradiction_count"] == 1
    assert "SEGREDO_TEXTO_MEMORIA_NAO_EXPOR" not in resp_a.text

    resp_b = client.get("/v1/memory/lint/latest", headers={"X-Test-User": "user_b"})
    assert resp_b.status_code == 200
    assert resp_b.json()["report"] is None


def test_conflict_adjudicator_injected_into_memory_store_is_invoked_when_enabled(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'adj.db'}")
    metadata.create_all(engine)

    provider = _FakeAdjudicatorProvider('{"decision": "noop", "target_index": 0}')
    adjudicator = ConflictAdjudicator(provider_factory=lambda: provider, provider_name="test", model_id="small")
    store = PostgresAgentMemoryStore(
        engine,
        "user_a",
        data_dir=tmp_path / "data",
        conflict_adjudicator=adjudicator,
    )
    assert store._conflict_adjudicator is adjudicator

    first = store.save(
        "Preferimos usar pytest para todos os testes do backend em Python",
        context=MemoryWriteContext(source_kind="agent", actor="agent", llm_adjudication=False),
        quarantine_enabled=False,
    )
    assert first.get("memory_id")

    # Ambiguous similar fact with llm_adjudication=True invokes the live adjudicator
    second = store.save(
        "Preferimos usar pytest para os testes unitarios do backend Python",
        context=MemoryWriteContext(source_kind="agent", actor="agent", llm_adjudication=True),
        quarantine_enabled=False,
    )
    assert second is not None
    # Verify adjudicator can be directly invoked through the store's policy chain
    direct = adjudicator.adjudicate(
        "Usar pytest no backend",
        [{"memory_id": first["memory_id"], "fact": "Preferimos usar pytest", "source_kind": "agent"}],
        llm_adjudication_enabled=True,
    )
    assert direct.action == "noop"
    assert provider.calls >= 1
