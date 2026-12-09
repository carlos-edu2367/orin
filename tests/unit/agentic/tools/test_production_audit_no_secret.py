"""Rodada 1 do red team (bloqueante 2): a production action's label never carries text from the command.

The label reaches the ``permission.production_action`` audit event, the approval card of the other modes and the
message to the model. It is the action type plus a detail drawn only from a fixed vocabulary, so a flag value
(``--token X``, ``--project X``) can never ride along, whatever its case.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.tools.shell import confirmation
from agentos.agentic.tools.shell.production import KIND_LABELS, production_actions, safe_detail
from agentos.agentic.workspace import ConversationWorkspace

SECRET = "SECRETVAL9876"

LEAKING_BEFORE = [
    f"vercel --token {SECRET} --prod",
    f"vercel --token {SECRET} deploy --prod",
    f"vercel --prod --token {SECRET}",
    f"vercel -t {SECRET} deploy",
    f"vc --token {SECRET}",
    f"vercel --scope {SECRET} deploy",
    f"gcloud --project {SECRET} functions deploy x",
    f"gcloud --access-token-file {SECRET} run deploy x",
    f"az --subscription {SECRET} webapp deploy",
    f"netlify --auth {SECRET} deploy --prod",
    f"fly --access-token {SECRET} deploy",
    f"wrangler --api-token {SECRET} deploy",
    f"aws --profile {SECRET} lambda update-function-code",
    f"heroku --api-key {SECRET} config:set A=b",
    f"kubectl --token {SECRET} apply -f x",
    f"terraform -var token={SECRET} apply",
    f"npm --otp {SECRET} publish",
    f"gh --token {SECRET} release create v1",
    f"make deploy-{SECRET}",
    f"npm run deploy:{SECRET}",
    f"./deploy-{SECRET}.sh",
    f"psql 'postgresql://u:{SECRET}@prod.example.com/db' -c 'delete from t'",
    f"curl -u admin:{SECRET} -X POST https://x.supabase.co/rest/v1/t",
]


@pytest.mark.parametrize("command", LEAKING_BEFORE)
@pytest.mark.parametrize("secret_case", [str.upper, str.lower])
def test_no_label_carries_a_flag_value(command: str, secret_case: Any) -> None:
    command = command.replace(SECRET, secret_case(SECRET))
    actions = production_actions(command, "run_command")
    assert actions, f"{command} should still be recognised as a production action"
    for action in actions:
        assert SECRET.lower() not in action.label.lower(), action.label
        assert action.label.startswith(KIND_LABELS[action.kind])


def test_known_subcommands_still_name_the_action() -> None:
    labels = {action.label for action in production_actions(f"vercel --token {SECRET} deploy --prod", "run_command")}
    assert labels == {"Deploy em produção (vercel deploy)"}
    assert [a.label for a in production_actions("supabase functions deploy x", "run_command")] == ["Deploy em produção (supabase functions deploy)"]
    assert [a.label for a in production_actions("aws lambda update-function-code --function-name f", "run_command")] == [
        "Deploy em produção (aws lambda update-function-code)"
    ]
    assert safe_detail(f"gcloud {SECRET.lower()} functions deploy") == "gcloud functions deploy"
    assert [a.label for a in production_actions(f"helm --kube-token {SECRET} upgrade x y", "run_command")] == ["Mudança de infraestrutura (helm upgrade)"]


@pytest.mark.parametrize("command", [
    f"fly --access-token {SECRET} deploy",
    f"vercel -t {SECRET} deploy",
    f"wrangler --api-token {SECRET} deploy",
    f"kubectl --token {SECRET} apply -f x",
    f"npm --otp {SECRET} publish",
])
def test_a_flag_value_no_longer_hides_the_action(command: str) -> None:
    # Before: the value was read as the subcommand, so the deploy was not seen at all (and passed without a card).
    assert production_actions(command, "run_command")


def _toolset(tmp_path: Path, **kwargs: Any) -> AgentToolset:
    return AgentToolset(ConversationWorkspace.at_root(tmp_path), enable_terminal=True, code_mode_active=True, interactive_permissions=False, **kwargs)


@pytest.mark.parametrize("command", [
    f"vercel --token {SECRET.lower()} --prod",
    f"gcloud --project {SECRET} functions deploy x",
    f"az --subscription {SECRET.lower()} webapp deploy",
])
def test_the_audit_event_with_the_persons_authority_has_no_secret(tmp_path: Path, command: str) -> None:
    toolset = _toolset(tmp_path, permission_mode="full_autonomy")
    assert toolset.person_authority is True
    events: list[tuple[str, str, dict[str, Any]]] = []
    toolset._audit_authority_action = lambda event, summary, payload: events.append((event, summary, payload))  # type: ignore[method-assign]
    assert confirmation.guard_sensitive_command(toolset, "run_command", {"command": command}, "shell") is None
    assert events and events[0][0] == "permission.production_action"
    assert SECRET.lower() not in repr(events).lower()


@pytest.mark.parametrize("command", [
    f"vercel --token {SECRET.lower()} --prod",
    f"az --subscription {SECRET} webapp deploy",
])
def test_the_card_labels_and_payload_of_other_modes_have_no_secret(tmp_path: Path, command: str) -> None:
    toolset = _toolset(tmp_path, permission_mode="accept_edits")
    outcome = confirmation.guard_sensitive_command(toolset, "run_command", {"command": command}, "shell")
    assert outcome is not None and outcome.status == "failed"
    assert SECRET.lower() not in repr(outcome.payload.get("sensitive_actions")).lower()
    labels_in_message = [line for line in outcome.content.splitlines() if line.startswith("- ")]
    assert labels_in_message
    for line in labels_in_message:
        label = line[2:].split(" — trecho:", 1)[0]
        assert SECRET.lower() not in label.lower(), line
