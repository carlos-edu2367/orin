from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, insert

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.tools._shared import AgentToolError
from agentos.agentic.tools.public_names import PUBLIC_NAMES, public_name
from agentos.agentic.tools.registry import default_registry
from agentos.agentic.workspace import ConversationWorkspace
from agentos.i18n.store import UserLanguageStore
from agentos.persistence.postgres.schema import metadata, projects
from agentos.pulse.store import PulseStore


def _make_engine():
    engine = create_engine("sqlite:///:memory:", future=True)
    metadata.create_all(engine)
    return engine


def _seed_project(engine, user_id: str, project_id: str) -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(projects).values(
                project_id=project_id,
                user_id=user_id,
                workspace_id=f"ws_{project_id}",
                name=f"Project {project_id}",
                description="",
                created_at=now,
                updated_at=now,
                archived_at=None,
            )
        )


def _make_toolset(
    tmp_path: Path,
    engine,
    *,
    user_id: str = "local-user",
    conversation_id: str | None = None,
    use_project_store_only: bool = False,
) -> AgentToolset:
    ws = ConversationWorkspace(tmp_path)
    store_stub = SimpleNamespace(_engine=engine)
    return AgentToolset(
        ws,
        user_id=user_id,
        conversation_id=conversation_id,
        chat_store=None if use_project_store_only else store_stub,
        project_store=store_stub if use_project_store_only else None,
    )


def test_pulse_tools_registered_with_public_names_and_readonly_flag() -> None:
    registry = default_registry()
    specs = {spec.key: spec for spec in registry.specs()}
    assert "set_language_preference" in specs
    assert "declare_pulse_objective" in specs
    assert "list_pulse_objectives" in specs
    assert specs["list_pulse_objectives"].read_only is True
    assert specs["set_language_preference"].read_only is False
    assert specs["declare_pulse_objective"].read_only is False

    assert public_name("set_language_preference") == "SetLanguagePreference"
    assert public_name("declare_pulse_objective") == "DeclarePulseObjective"
    assert public_name("list_pulse_objectives") == "ListPulseObjectives"
    assert PUBLIC_NAMES["set_language_preference"] == "SetLanguagePreference"


def test_set_language_preference_user_and_pulse_scopes(tmp_path: Path) -> None:
    engine = _make_engine()
    pulse_store = PulseStore(engine)
    extra = pulse_store.create_extra_pulse("local-user", display_name="Japan Trip")
    pulse_store.update_pulse("local-user", extra.pulse_id, primary_conversation_id="conv-japan")

    toolset = _make_toolset(tmp_path, engine, user_id="local-user", conversation_id="conv-japan")

    # 1. Global user scope persists in UserLanguageStore (works even without row in users table)
    res_user = toolset.set_language_preference("ja", scope="user")
    assert res_user["updated"] is True
    assert res_user["scope"] == "user"
    assert res_user["preferred_language"] == "ja"
    assert UserLanguageStore(engine).get("local-user").preferred_language == "ja"

    # 2. Pulse scope updates the conversation's Pulse response_language
    res_pulse = toolset.set_language_preference("pt-BR", scope="pulse")
    assert res_pulse["updated"] is True
    assert res_pulse["scope"] == "pulse"
    assert res_pulse["pulse_id"] == extra.pulse_id
    assert res_pulse["response_language"] == "pt-BR"
    assert pulse_store.get_pulse("local-user", extra.pulse_id).response_language == "pt-BR"

    # Invalid scope fails cleanly
    with pytest.raises(AgentToolError):
        toolset.set_language_preference("fr", scope="invalid")  # type: ignore[arg-type]


def test_declare_and_list_pulse_objectives_with_engine_fallback_and_isolation(tmp_path: Path) -> None:
    engine = _make_engine()
    _seed_project(engine, "user-a", "proj-a")
    _seed_project(engine, "user-b", "proj-b")

    # Resolve engine through _project_store fallback when _chat_store is None
    toolset_a = _make_toolset(
        tmp_path,
        engine,
        user_id="user-a",
        conversation_id="conv-a",
        use_project_store_only=True,
    )
    created = toolset_a.declare_pulse_objective(
        title="Finish Orin 1.0 Wave 2",
        description="Complete WS2.3 with full test coverage",
        priority="high",
        horizon="short_term",
        project_id="proj-a",
        target_date="2026-12-20T00:00:00Z",
    )
    assert created["created"] is True
    obj = created["objective"]
    assert obj["source_kind"] == "declared"
    assert obj["status"] == "active"
    assert obj["priority"] == "high"
    assert obj["project_id"] == "proj-a"

    # Cross-profile project_id rejected
    with pytest.raises(AgentToolError):
        toolset_a.declare_pulse_objective(title="Steal project", project_id="proj-b")

    # List objectives for user-a
    listed_a = toolset_a.list_pulse_objectives(status="active")
    assert listed_a["count"] == 1
    assert listed_a["objectives"][0]["title"] == "Finish Orin 1.0 Wave 2"

    # User-b sees zero objectives from user-a
    toolset_b = _make_toolset(tmp_path, engine, user_id="user-b")
    listed_b = toolset_b.list_pulse_objectives()
    assert listed_b["count"] == 0
