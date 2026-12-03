from __future__ import annotations

from pathlib import Path

from agentos.skills.disk import load_disk_skills
from agentos.skills.models import Skill, SkillScope, SkillSource
from agentos.skills.parser import parse_skill_markdown
from agentos.skills.registry import SkillRegistry
from agentos.skills.retrieval import EmbedderSemanticScorer, RetrievalQuery, SkillRetriever


def test_multilingual_aliases_description_pt_and_embedder_semantic_scorer():
    doc = """---
name: Release Audit
version: 1.0.0
description: Audit production releases before shipping.
description_pt: Revisar lançamentos e relatórios de publicação antes de subir.
aliases:
  - auditoria-publicacao
  - relatorio-deploy
tags:
  - release
---
## Workflow
1. Check changelog.

## Validation
1. Verify tag.
"""
    skill = parse_skill_markdown(doc)
    assert skill.description_pt == "Revisar lançamentos e relatórios de publicação antes de subir."
    assert skill.aliases == ("auditoria-publicacao", "relatorio-deploy")

    retriever = SkillRetriever()
    # Accent-folded Portuguese query matches description_pt / aliases
    result = retriever.retrieve((skill,), RetrievalQuery(text="relatorio de publicacao", available_tools=()))
    assert len(result.items) == 1
    assert result.items[0].id == "release-audit"

    # EmbedderSemanticScorer reuses configured embedder and degrades safely on None/error
    class _FakeEmbedder:
        def embed_query(self, text: str):
            return [1.0, 0.0] if ("subir" in text.lower() or "release" in text.lower()) else [0.0, 1.0]

    scorer = EmbedderSemanticScorer(_FakeEmbedder())
    sem_retriever = SkillRetriever(semantic_scorer=scorer)
    sem_res = sem_retriever.retrieve((skill,), RetrievalQuery(text="quero subir versao", available_tools=()))
    assert len(sem_res.items) == 1
    assert sem_res.items[0].score > 0

    # Degrades gracefully when embedder is None
    assert EmbedderSemanticScorer(None)("anything", skill) == 0.0


def test_disk_skill_takes_precedence_over_library_on_duplicate_slug(tmp_path: Path):
    skill_dir = tmp_path / ".orin" / "skills" / "deploy-check"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        """---
name: deploy-check
description: Disk override version
description_pt: Versão em disco do workspace
aliases:
  - verificar-deploy
---
Disk instructions body
""",
        encoding="utf-8",
    )

    catalog = load_disk_skills(workspace_root=tmp_path, trusted=True, personal=False)
    disk_skill = catalog.get("deploy-check")
    assert disk_skill is not None
    assert disk_skill.description_pt == "Versão em disco do workspace"
    assert "verificar-deploy" in disk_skill.aliases

    # In SkillRegistry, a workspace/imported disk skill wins over a user library skill with same slug
    lib_skill = Skill(
        id="deploy-check",
        name="deploy-check",
        version="2.0.0",
        description="Persisted library skill",
        instructions="Library instructions",
        scope=SkillScope.USER,
        source=SkillSource.CUSTOM,
    )
    disk_wrapped = Skill(
        id="deploy-check",
        name="deploy-check",
        version="1.0.0",
        description="Disk override version",
        instructions="Disk instructions body",
        scope=SkillScope.WORKSPACE,
        source=SkillSource.IMPORTED,
        package_path=disk_skill.path,
    )
    registry = SkillRegistry((lib_skill, disk_wrapped))
    resolved = registry.resolve("deploy-check")
    assert resolved.instructions == "Disk instructions body"
    assert resolved.package_path == disk_skill.path
