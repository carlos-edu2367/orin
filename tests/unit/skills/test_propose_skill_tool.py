from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from agentos.agentic.tool_deferral import CODE_MODE_CORE_TOOLS
from agentos.agentic.tools.orin.skills_admin import SkillTools
from agentos.agentic.tools.public_names import PUBLIC_NAMES
from agentos.agentic.tools.registry import default_registry
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.postgres.skills import PostgresSkillLibraryService
from agentos.skills.proposals import SkillProposalStore, validate_skill_proposal
from agentos.skills.service import SkillLibraryService, SkillMutationRejected, SkillValidationError


class _MiniToolset(SkillTools):
    def __init__(self, library, user_id: str, conversation_id: str = "conv_1", *, person_authority: bool = False) -> None:
        self._skill_library = library
        self._skill_user_id = user_id
        self.conversation_id = conversation_id
        self.skills = library.registry_for(user_id)
        self.person_authority = person_authority
        self._skill_agent_id = None
        self.audited: list[tuple[str, str, dict]] = []

    def _audit_authority_action(self, event, summary, payload=None):
        self.audited.append((event, summary, dict(payload or {})))

    def _available_tool_names(self):
        return ("read_file", "run_command", "edit_file")


def test_propose_skill_tool_creates_pending_proposal_and_never_applies_directly(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ORIN_HOME", str(tmp_path / "home"))
    from agentos.installation import reset_cached_paths

    reset_cached_paths()
    assert "propose_skill" in CODE_MODE_CORE_TOOLS
    assert PUBLIC_NAMES["propose_skill"] == "ProposeSkill"
    assert default_registry().get("propose_skill") is not None

    library = SkillLibraryService()
    toolset = _MiniToolset(library, "user_a")

    out = toolset.propose_skill(
        operation="create",
        name="Diagnostico Rapido",
        description="Procedimento de diagnostico rapido para testes.",
        instructions="## Workflow\n1. Ler logs.\n\n## Validation\n1. Rodar pytest.",
        when_to_use=["quando um teste falhar"],
        when_not_to_use=["quando for tarefa de documentacao"],
        requires_tools=["read_file"],
        tags=["diagnostico"],
        evidence=["No turno atual rodamos pytest e lemos o traceback"],
    )
    proposal_info = out["payload"]["skill_proposal"]
    assert proposal_info["operation"] == "create"
    assert proposal_info["status"] == "pending"
    assert proposal_info["proposal_id"].startswith("sprop_")

    # Must NOT have been applied to the skill library yet
    listed = library.list({"user_id": "user_a", "source": "custom"})
    assert all(item["id"] != "diagnostico-rapido" for item in listed["items"])


def test_propose_skill_applies_directly_with_the_persons_authority_and_audits_it(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ORIN_HOME", str(tmp_path / "home"))
    from agentos.installation import reset_cached_paths

    reset_cached_paths()
    library = SkillLibraryService()
    toolset = _MiniToolset(library, "user_p", person_authority=True)
    out = toolset.propose_skill(
        operation="create",
        name="Diagnostico Direto",
        description="Procedimento de diagnostico aplicado sem cartao.",
        instructions="## Workflow\n1. Ler logs.\n\n## Validation\n1. Rodar pytest.",
        when_to_use=["quando um teste falhar"],
        when_not_to_use=["quando for tarefa de documentacao"],
        requires_tools=["read_file"],
        tags=["diagnostico"],
        evidence=["No turno atual rodamos pytest e lemos o traceback"],
    )
    assert out["payload"]["skill_action"] == "applied"
    assert "skill_proposal" not in out["payload"]
    listed = library.list({"user_id": "user_p", "source": "custom"})
    assert any(item["id"] == "diagnostico-direto" for item in listed["items"])
    assert [event for event, _, _ in toolset.audited] == ["permission.authority_action"]
    assert toolset.audited[0][2]["kind"] == "skill_apply"


def test_remove_proposal_requires_custom_skill_and_deletes_on_approval(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'skills.db'}")
    metadata.create_all(engine)
    library = PostgresSkillLibraryService(engine)
    store = SkillProposalStore(base_dir=tmp_path / "proposals")

    created = library.create({
        "user_id": "user_a",
        "name": "Custom Cleanup",
        "description": "Limpeza customizada",
        "version": "1.0.0",
        "instructions": "## Workflow\n1. Limpar.\n\n## Validation\n1. Checar.",
        "when_to_use": ["ao limpar"],
        "when_not_to_use": ["em producao"],
    })
    custom_id = created["id"]

    # Reject remove without evidence
    with pytest.raises(SkillValidationError):
        validate_skill_proposal(
            {"operation": "remove", "target_skill_id": custom_id},
            user_id="user_a",
            skill_library=library,
        )

    # Reject direct delete_custom_skill on builtin skill
    builtins = library.list({"user_id": "user_a", "source": "builtin"})["items"]
    if builtins:
        with pytest.raises(SkillMutationRejected):
            library.delete_custom_skill("user_a", str(builtins[0]["id"]))

    # Backward-compatible edit <-> update normalization
    upd = validate_skill_proposal(
        {
            "action": "edit",
            "target_skill_id": custom_id,
            "name": "Custom Cleanup",
            "description": "Atualizada",
            "instructions": "## Workflow\n1. Limpar v2.\n\n## Validation\n1. Checar.",
            "when_to_use": ["ao limpar"],
            "when_not_to_use": ["em producao"],
        },
        user_id="user_a",
        skill_library=library,
    )
    assert upd["action"] == "edit"
    assert upd["operation"] == "update"

    # Remove proposal -> approve -> custom skill deleted
    prop = store.propose(
        "user_a",
        {
            "operation": "remove",
            "target_skill_id": custom_id,
            "evidence": ["Skill substituida por rotina nativa"],
        },
        skill_library=library,
    )
    assert prop["operation"] == "remove"
    assert prop["action"] == "remove"

    approved = store.approve_proposal(
        "user_a",
        prop["proposal_id"],
        skill_library=library,
    )
    assert approved["skill"]["removed"] is True
    remaining = library.list({"user_id": "user_a", "source": "custom"})["items"]
    assert all(item["id"] != custom_id for item in remaining)
