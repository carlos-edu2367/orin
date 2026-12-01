from __future__ import annotations

from pathlib import Path

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.tools.shell.confirmation import guard_sensitive_command
from agentos.code_mode.permissions import ToolPermissionBroker
from agentos.permissions.outcomes import (
    ALL_PERMISSION_OUTCOME_CODES,
    DO_NOT_RETRY_INSTRUCTION,
    FOR_PERSON,
    PermissionOutcomeCode,
    model_message,
    person_label,
)
from agentos.agentic.workspace import ConversationWorkspace


def test_all_outcome_codes_have_person_label_without_model_instruction() -> None:
    assert len(PermissionOutcomeCode) == 11
    for code in PermissionOutcomeCode:
        assert code in FOR_PERSON
        label = person_label(code)
        assert label
        assert DO_NOT_RETRY_INSTRUCTION not in label
        msg = model_message(code, tool_name="run_command", reason="blocked by test")
        assert "run_command" in msg
        if code is PermissionOutcomeCode.PERMISSION_WITHDRAWN_RULE_ALLOWS:
            assert DO_NOT_RETRY_INSTRUCTION not in msg
        else:
            assert DO_NOT_RETRY_INSTRUCTION in msg
            assert "blocked by test" in msg
    assert PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE.value in ALL_PERMISSION_OUTCOME_CODES


def test_toolset_rule_denial_separates_person_summary_and_model_content(tmp_path: Path) -> None:
    workspace = ConversationWorkspace(tmp_path)
    broker = ToolPermissionBroker(
        tmp_path,
        cli_settings={"permissions": {"deny": ["Bash(echo *)"]}},
        setting_sources=("cli",),
        trusted=True,
    )
    toolset = AgentToolset(
        workspace,
        code_mode_active=True,
        permission_mode="ask_permissions",
        permission_broker=broker,
        interactive_permissions=False,
    )
    outcome = toolset.invoke("run_command", {"command": "echo hi"})
    assert outcome.status == "failed"
    assert outcome.error_code == PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE.value
    assert outcome.summary == person_label(PermissionOutcomeCode.PERMISSION_DENIED_BY_RULE)
    assert DO_NOT_RETRY_INSTRUCTION not in outcome.summary
    assert DO_NOT_RETRY_INSTRUCTION in outcome.content


def test_guard_sensitive_command_uses_production_confirmation_code_and_kind(tmp_path: Path) -> None:
    workspace = ConversationWorkspace(tmp_path)
    toolset = AgentToolset(workspace, code_mode_active=True, interactive_permissions=False)
    push_outcome = guard_sensitive_command(toolset, "run_command", {"command": "git push origin main"}, "terminal")
    assert push_outcome is not None
    assert push_outcome.error_code == PermissionOutcomeCode.PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED.value
    assert push_outcome.payload["production_kind"] == "push"
    assert push_outcome.summary == person_label(PermissionOutcomeCode.PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED)
    assert DO_NOT_RETRY_INSTRUCTION not in push_outcome.summary
    assert DO_NOT_RETRY_INSTRUCTION in push_outcome.content

    deploy_outcome = guard_sensitive_command(toolset, "run_command", {"command": "vercel deploy --prod"}, "terminal")
    assert deploy_outcome is not None
    assert deploy_outcome.error_code == PermissionOutcomeCode.PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED.value
    assert deploy_outcome.payload["production_kind"] == "deploy"
    assert DO_NOT_RETRY_INSTRUCTION in deploy_outcome.content
