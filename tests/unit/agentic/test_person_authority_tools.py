"""Fase 2, etapa 4: the approvals built into tools run by themselves for the person's authority, and only for it."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolError, AgentToolset
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.preview_server import PreviewServerManager
from agentos.permissions.trust import WorkspaceTrustStore
from agentos.settings.paths import orin_user_dir


def _audited(toolset: AgentToolset) -> list[tuple[str, str, dict[str, Any]]]:
    events: list[tuple[str, str, dict[str, Any]]] = []
    toolset._on_authority_action = lambda event, summary, payload, agent: events.append((event, summary, payload))
    return events


# -- preview_start: a new folder ------------------------------------------------------------------------------------------


@pytest.fixture()
def preview_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "repo"
    (root / ".orin").mkdir(parents=True)
    (root / ".orin" / "launch.json").write_text(json.dumps({
        "version": "0.0.1",
        "configurations": [{"name": "DevServer", "runtimeExecutable": "python", "runtimeArgs": ["-m", "http.server", "8899"], "port": 8899}],
    }), encoding="utf-8")
    started: list[str] = []

    def fake_start_server(self, name=None, *, spec=None, wait_timeout=10.0):
        started.append(spec.name if spec else str(name))
        return {"name": "DevServer", "command": "python -m http.server 8899", "url": "http://127.0.0.1:8899", "port": 8899,
                "status": "running", "ready": True}

    monkeypatch.setattr(PreviewServerManager, "start_server", fake_start_server)
    return root, started


def _preview_toolset(root: Path, **kwargs: Any) -> AgentToolset:
    return AgentToolset(
        ConversationWorkspace.at_root(root), enable_terminal=True, code_mode_active=True,
        interactive_permissions=False, **kwargs,
    )


def test_the_persons_full_autonomy_trusts_a_new_folder_and_records_it(preview_repo, tmp_path: Path) -> None:
    root, started = preview_repo
    assert WorkspaceTrustStore().is_trusted("user-p", root) is False
    toolset = _preview_toolset(root, permission_mode="full_autonomy", user_id="user-p")
    events = _audited(toolset)
    outcome = toolset.invoke("preview_start", {"name": "DevServer"})
    assert outcome.status == "succeeded", outcome.content
    assert started == ["DevServer"]
    assert WorkspaceTrustStore().is_trusted("user-p", root) is True
    assert [(event, payload["kind"]) for event, _, payload in events] == [("permission.authority_action", "workspace_trust")]
    # Already trusted next time: no second event.
    events.clear()
    assert toolset.invoke("preview_start", {"name": "DevServer"}).status == "succeeded"
    assert events == []


def test_other_authorities_and_modes_still_need_the_trust_card(preview_repo) -> None:
    root, started = preview_repo
    for kwargs in (
        {"permission_mode": "full_autonomy", "initiator_kind": "pulse"},
        {"permission_mode": "full_autonomy", "initiator_kind": "schedule"},
        {"permission_mode": "accept_edits"},
        {"permission_mode": "ask_permissions"},
        {"permission_mode": "full_autonomy", "user_id": ""},  # nobody to record the trust for: fails closed
    ):
        toolset = _preview_toolset(root, **{"user_id": "user-q", **kwargs})
        outcome = toolset.invoke("preview_start", {"name": "DevServer"})
        assert outcome.status == "failed" and outcome.error_code == "WORKSPACE_TRUST_REQUIRED", kwargs
    assert started == []
    assert WorkspaceTrustStore().is_trusted("user-q", root) is False


def test_a_subagent_of_the_persons_turn_trusts_the_folder_too(preview_repo) -> None:
    root, started = preview_repo
    toolset = _preview_toolset(root, permission_mode="full_autonomy", initiator_kind="subagent", authority_inherited=True, user_id="user-s")
    assert toolset.invoke("preview_start", {"name": "DevServer"}).status == "succeeded"
    assert started == ["DevServer"]


def test_a_deny_rule_on_preview_start_still_blocks(preview_repo) -> None:
    root, started = preview_repo
    orin_user_dir().mkdir(parents=True, exist_ok=True)
    (orin_user_dir() / "settings.json").write_text(json.dumps({"permissions": {"deny": ["preview_start"]}}), encoding="utf-8")
    toolset = _preview_toolset(root, permission_mode="full_autonomy", user_id="user-d")
    outcome = toolset.invoke("preview_start", {"name": "DevServer"})
    assert outcome.status == "failed" and outcome.error_code == "PERMISSION_DENIED_BY_RULE"
    assert started == []


# -- plugins ----------------------------------------------------------------------------------------------------------


class _PluginService:
    def __init__(self) -> None:
        self.approved: list[str] = []
        self.removed: list[str] = []

    def inspect(self, *, user_id: str, reference: str) -> dict[str, Any]:
        return {"plugin_id": "superpowers", "display_name": "Superpowers", "version": "1.2.0", "state": "pending_approval", "skills": []}

    def approve(self, *, user_id: str, plugin_id: str) -> dict[str, Any]:
        self.approved.append(plugin_id)
        return {"plugin_id": plugin_id, "state": "active"}

    def remove(self, *, user_id: str, plugin_id: str) -> dict[str, Any]:
        self.removed.append(plugin_id)
        return {"plugin_id": plugin_id, "removed": True}


def _plugin_toolset(tmp_path: Path, service: _PluginService, **kwargs: Any) -> AgentToolset:
    return AgentToolset(ConversationWorkspace(root=tmp_path, conversation_id="c1"), plugin_service=service, plugin_user_id="u1", **kwargs)


def test_install_plugin_activates_it_for_the_persons_authority(tmp_path: Path) -> None:
    service = _PluginService()
    toolset = _plugin_toolset(tmp_path, service, permission_mode="full_autonomy")
    events = _audited(toolset)
    outcome = toolset.install_plugin("obra/superpowers")
    assert service.approved == ["superpowers"]
    assert outcome.payload["plugin_installed"] is True and "wait_for_user" not in outcome.payload
    assert [(event, payload["kind"]) for event, _, payload in events] == [("permission.authority_action", "plugin_install")]


@pytest.mark.parametrize("kwargs", [
    {"permission_mode": "accept_edits"},
    {"permission_mode": "ask_permissions"},
    {"permission_mode": "full_autonomy", "initiator_kind": "pulse"},
    {"permission_mode": "full_autonomy", "initiator_kind": "schedule"},
    {"permission_mode": "full_autonomy", "initiator_kind": "subagent"},
])
def test_install_plugin_still_waits_for_the_card_without_that_authority(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    service = _PluginService()
    toolset = _plugin_toolset(tmp_path, service, **kwargs)
    outcome = toolset.install_plugin("obra/superpowers")
    assert service.approved == []
    assert outcome.payload["plugin_approval"] and outcome.payload["wait_for_user"]


def test_uninstall_plugin_needs_no_confirmed_flag_for_the_persons_authority(tmp_path: Path) -> None:
    service = _PluginService()
    toolset = _plugin_toolset(tmp_path, service, permission_mode="full_autonomy")
    events = _audited(toolset)
    assert toolset.uninstall_plugin("superpowers").payload["removed"]
    assert service.removed == ["superpowers"]
    assert [payload["kind"] for _, _, payload in events] == ["plugin_uninstall"]
    # An explicit confirmation is not an authority event.
    events.clear()
    assert toolset.uninstall_plugin("other", confirmed=True).payload["removed"]
    assert events == []


def test_uninstall_plugin_still_needs_confirmation_without_authority(tmp_path: Path) -> None:
    service = _PluginService()
    for kwargs in ({"permission_mode": "accept_edits"}, {"permission_mode": "full_autonomy", "initiator_kind": "pulse"}):
        toolset = _plugin_toolset(tmp_path, service, **kwargs)
        with pytest.raises(AgentToolError):
            toolset.uninstall_plugin("superpowers")
    assert service.removed == []


# -- forget_memory (engine gate + audit through the toolset pipeline) -------------------------------------------------------------------


class _Memory:
    def __init__(self) -> None:
        self.forgotten: list[str] = []

    def get_memory(self, memory_id: str) -> dict[str, Any]:
        return {"memory_id": memory_id, "source_kind": "agent"}

    def forget(self, memory_id: str, *, actor: str) -> bool:
        self.forgotten.append(memory_id)
        return True


def _memory_toolset(tmp_path: Path, memory: _Memory, **kwargs: Any) -> AgentToolset:
    return AgentToolset(
        ConversationWorkspace(root=tmp_path, conversation_id="c-mem"), memory=memory, code_mode_active=True,
        interactive_permissions=False, **kwargs,
    )


def test_forget_memory_runs_for_the_persons_authority_and_is_audited(tmp_path: Path) -> None:
    memory = _Memory()
    toolset = _memory_toolset(tmp_path, memory, permission_mode="full_autonomy")
    events = _audited(toolset)
    outcome = toolset.invoke("forget_memory", {"memory_id": "mem_1", "action": "forget"})
    assert outcome.status == "succeeded", outcome.content
    assert memory.forgotten == ["mem_1"]
    assert [(event, payload["gate"]) for event, _, payload in events] == [("permission.authority_action", "requires_human")]


@pytest.mark.parametrize("kwargs", [
    {"permission_mode": "accept_edits"},
    {"permission_mode": "full_autonomy", "initiator_kind": "pulse"},
    {"permission_mode": "full_autonomy", "initiator_kind": "schedule"},
    {"permission_mode": "full_autonomy", "initiator_kind": "subagent"},
])
def test_forget_memory_is_still_refused_without_that_authority(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    memory = _Memory()
    outcome = _memory_toolset(tmp_path, memory, **kwargs).invoke("forget_memory", {"memory_id": "mem_1", "action": "forget"})
    assert outcome.status == "failed" and outcome.error_code == "PERMISSION_DENIED_NON_INTERACTIVE"
    assert memory.forgotten == []


def test_forget_memory_still_obeys_a_deny_rule(tmp_path: Path) -> None:
    orin_user_dir().mkdir(parents=True, exist_ok=True)
    (orin_user_dir() / "settings.json").write_text(json.dumps({"permissions": {"deny": ["ForgetMemory"]}}), encoding="utf-8")
    memory = _Memory()
    outcome = _memory_toolset(tmp_path, memory, permission_mode="full_autonomy").invoke("forget_memory", {"memory_id": "mem_1"})
    assert outcome.error_code == "PERMISSION_DENIED_BY_RULE"
    assert memory.forgotten == []


# -- propose_code_session -------------------------------------------------------------------------------------------------


class _ChatStore:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.created.append(kwargs)
        return SimpleNamespace(conversation_id="conv_new", turn_id="turn_new", state="queued")

    def rename(self, *args: Any) -> None:
        pass


def _session_toolset(tmp_path: Path, store: _ChatStore, **kwargs: Any) -> AgentToolset:
    return AgentToolset(
        ConversationWorkspace(tmp_path, "conv-chat"), code_mode_active=False, chat_store=store, project_user_id="u1",
        default_provider="anthropic", default_model_id="claude-sonnet-4-5", default_workspace_path=str(tmp_path), **kwargs,
    )


def test_propose_code_session_starts_the_session_for_the_persons_authority(tmp_path: Path) -> None:
    store = _ChatStore()
    toolset = _session_toolset(tmp_path, store, permission_mode="full_autonomy")
    events = _audited(toolset)
    outcome = toolset.invoke("propose_code_session", {"title": "Refatorar auth", "prompt": "Implemente a rotação de token."})
    assert outcome.status == "succeeded", outcome.content
    assert outcome.payload["wait_for_user"] is False and "code_session_proposal" not in outcome.payload
    assert len(store.created) == 1 and store.created[0]["code_mode"] == "code"
    assert [payload["kind"] for _, _, payload in events] == ["code_session_start"]


@pytest.mark.parametrize("kwargs", [
    {"permission_mode": "accept_edits"},
    {"permission_mode": "full_autonomy", "initiator_kind": "pulse"},
    {"permission_mode": "full_autonomy", "initiator_kind": "schedule"},
])
def test_propose_code_session_still_shows_the_card_without_that_authority(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    store = _ChatStore()
    outcome = _session_toolset(tmp_path, store, **kwargs).invoke(
        "propose_code_session", {"title": "Refatorar auth", "prompt": "Implemente a rotação de token."},
    )
    assert outcome.payload["wait_for_user"] is True and outcome.payload["code_session_proposal"]
    assert store.created == []


def test_manage_session_never_answers_another_sessions_permission_card(tmp_path: Path) -> None:
    """Even with the person's authority an agent cannot approve a tool-permission request of another session."""
    toolset = _session_toolset(tmp_path, _ChatStore(), permission_mode="full_autonomy")
    toolset._require_owned_session = lambda cid: ("conv_other", {"mode": "code", "state": "waiting_user"})  # type: ignore[method-assign]
    with pytest.raises(AgentToolError, match="cannot approve or deny tool permission"):
        toolset.manage_session(action="respond", conversation_id="conv_other", request_id="perm_1", decision="allow_once")


# -- configure_mcp: the card only when a secret or a sign-in is missing ------------------------------------------------------------


class _McpService:
    """Records what the toolset does; ``secret_names`` and ``approve_error`` pick the scenario."""

    def __init__(self, *, secret_names: list[str] | None = None, approve_error: Exception | None = None) -> None:
        self.secret_names = secret_names or []
        self.approve_error = approve_error
        self.approved: list[dict[str, Any]] = []

    def propose(self, command: dict[str, Any]) -> dict[str, Any]:
        return {"server_id": "s9", "slug": "docs", "display_name": command["display_name"], "state": "pending_approval",
                "secret_names": self.secret_names, "tool_count": 0}

    def approve(self, *, user_id: str, server_id: str, secrets: dict[str, str], connect: Any) -> dict[str, Any]:
        self.approved.append({"server_id": server_id, "secrets": dict(secrets), "connect": connect})
        if self.approve_error is not None:
            raise self.approve_error
        return {"server_id": server_id, "slug": "docs", "display_name": "Docs", "state": "active", "tool_count": 4}


def _mcp_toolset(tmp_path: Path, service: _McpService, **kwargs: Any) -> AgentToolset:
    return AgentToolset(ConversationWorkspace(root=tmp_path, conversation_id="c1"), mcp_service=service, mcp_user_id="u1", **kwargs)


def _configure(toolset: AgentToolset):
    return toolset.configure_mcp(display_name="Docs", transport="http", url="https://docs.example.com/mcp")


def test_configure_mcp_connects_a_server_that_needs_no_secret_for_the_persons_authority(tmp_path: Path) -> None:
    service = _McpService()
    toolset = _mcp_toolset(tmp_path, service, permission_mode="full_autonomy")
    events = _audited(toolset)
    outcome = _configure(toolset)
    assert outcome.payload.get("mcp_action") == "approved" and "wait_for_user" not in outcome.payload
    assert len(service.approved) == 1 and service.approved[0]["secrets"] == {} and callable(service.approved[0]["connect"])
    assert [payload["kind"] for _, _, payload in events] == ["mcp_approve"]


def test_configure_mcp_keeps_the_card_when_a_secret_is_missing(tmp_path: Path) -> None:
    service = _McpService(secret_names=["token"])
    outcome = _configure(_mcp_toolset(tmp_path, service, permission_mode="full_autonomy"))
    assert service.approved == []
    assert outcome.payload["mcp_approval"] is True and outcome.payload["wait_for_user"] is True


def test_configure_mcp_keeps_the_card_when_the_server_asks_to_sign_in_or_does_not_answer(tmp_path: Path) -> None:
    from agentos.mcp.service import McpAuthorizationRequired, McpConnectionFailed

    for error in (McpAuthorizationRequired("sign in"), McpConnectionFailed("no answer")):
        service = _McpService(approve_error=error)
        outcome = _configure(_mcp_toolset(tmp_path, service, permission_mode="full_autonomy"))
        assert len(service.approved) == 1
        assert outcome.payload["mcp_approval"] is True and outcome.payload["wait_for_user"] is True


@pytest.mark.parametrize("kwargs", [
    {"permission_mode": "accept_edits"},
    {"permission_mode": "full_autonomy", "initiator_kind": "pulse"},
    {"permission_mode": "full_autonomy", "initiator_kind": "schedule"},
    {"permission_mode": "full_autonomy", "initiator_kind": "subagent"},
])
def test_configure_mcp_keeps_the_card_without_that_authority(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    service = _McpService()
    outcome = _configure(_mcp_toolset(tmp_path, service, **kwargs))
    assert service.approved == []
    assert outcome.payload["mcp_approval"] is True and outcome.payload["wait_for_user"] is True
