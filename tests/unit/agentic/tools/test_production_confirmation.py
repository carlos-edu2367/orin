"""Code mode's production guard: decided by what a command does, approvable, and explicit about what it blocked."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.tools.shell.confirmation import dialogue_approves, dialogue_pairs, parse_answer_blocks
from agentos.agentic.tools.shell.production import production_actions, sql_is_read_only, strip_heredocs
from agentos.agentic.tools.shell.publish import publish_actions
from agentos.agentic.workspace import ConversationWorkspace

ANSWER = "Respostas às perguntas do agente:\n\nPosso fazer o deploy das duas edge functions em produção?\nSeleção: Pode aplicar tudo"


def kinds(command: str, tool: str = "run_command", cwd: Path | None = None) -> set[str]:
    return {action.kind for action in production_actions(command, tool, cwd=cwd)}


# -- classification by effect, never by a word ---------------------------------------------------------------


@pytest.mark.parametrize("command", [
    'cd x; git status; git log --oneline -5; grep -n "push\\|deploy" .github/workflows/deploy.yml',
    'git add -A && git commit -m "feat: deploy em producao do clickup"',
    "git commit -F - <<'EOF'\nnpm publish and vercel --prod\nEOF",
    'grep -rn "vercel deploy" $(git ls-files)',
    "cat deploy.sh",
    "npm run build",
    "terraform plan",
    "psql -h localhost -c 'delete from t'",
    "vercel dev",
    "kubectl apply --dry-run=client -f k.yaml",
])
def test_reading_or_mentioning_production_words_is_not_a_production_action(command: str) -> None:
    assert kinds(command) == set()


@pytest.mark.parametrize(("command", "kind"), [
    ("npx supabase functions deploy sync --project-ref abc", "deploy"),
    ("supabase db push", "db_write"),
    ("vercel --prod", "deploy"),
    ("netlify deploy --prod", "deploy"),
    ("firebase deploy --only hosting", "deploy"),
    ("npm publish", "publish"),
    ("pnpm dlx wrangler deploy", "deploy"),
    ("docker push ghcr.io/x/y:1", "publish"),
    ("terraform apply -auto-approve", "infra"),
    ("kubectl apply -f k.yaml", "infra"),
    ("gh release create v1.0.0", "release"),
    ("npm run deploy:prod", "deploy"),
    ("node scripts/deploy.js", "deploy"),
    ('bash -c "npm publish"', "publish"),
    ("echo $(vercel --prod)", "deploy"),
    ("aws s3 sync dist s3://site", "deploy"),
    ('psql "postgresql://u:p@db.abc.supabase.co:5432/postgres" -c "delete from t"', "db_write"),
    ("curl -s https://api.supabase.com/v1/projects/abc/api-keys -H 'Authorization: Bearer x'", "credentials"),
])
def test_production_actions_are_recognised_by_effect(command: str, kind: str) -> None:
    assert kind in kinds(command)


def test_sql_sent_to_the_production_database_is_a_write_unless_it_only_reads() -> None:
    url = "https://api.supabase.com/v1/projects/abc/database/query"
    write = f"curl -s -X POST {url} -H 'Authorization: Bearer t' -d '{{\"query\":\"alter table x add column y int\"}}'"
    read = f"curl -s -X POST {url} -d '{{\"query\":\"select count(*) from x\"}}'"
    assert kinds(write) == {"db_write"}
    assert kinds(read) == set()


def test_sql_in_a_file_is_read_to_decide(tmp_path: Path) -> None:
    (tmp_path / "q.sql").write_text("create table t (id int);", encoding="utf-8")
    (tmp_path / "r.sql").write_text("select 1;", encoding="utf-8")
    url = "https://api.supabase.com/v1/projects/abc/database/query"
    assert kinds(f"curl -X POST {url} --data-binary @q.sql", cwd=tmp_path) == {"db_write"}
    assert kinds(f"curl -X POST {url} --data-binary @r.sql", cwd=tmp_path) == set()
    assert kinds(f"curl -X POST {url} --data-binary @missing.sql", cwd=tmp_path) == {"db_write"}


@pytest.mark.parametrize(("sql", "read_only"), [
    ("select * from t", True),
    ("with a as (select 1) select * from a", True),
    ("explain select 1; show search_path", True),
    ("select 'drop table x' as s", True),
    ("insert into t values (1)", False),
    ("select * into t2 from t", False),
    ("with d as (delete from t returning *) select * from d", False),
    ("alter table t add c int", False),
    ("", False),
])
def test_sql_is_read_only(sql: str, read_only: bool) -> None:
    assert sql_is_read_only(sql) is read_only


def test_heredoc_bodies_are_data() -> None:
    assert strip_heredocs("cat <<'EOF'\nnpm publish\nEOF\necho ok") == "cat <<'EOF'\n\necho ok"


def test_push_is_read_from_commands_not_from_messages() -> None:
    assert publish_actions('git commit -m "push and deploy"', "run_command") == set()
    assert publish_actions("git commit -F - <<'EOF'\ngit push origin main\nEOF", "run_command") == set()
    assert publish_actions('bash -c "git push origin main"', "run_command") == {"push"}
    assert publish_actions("gh pr view 12", "run_command") == set()
    assert publish_actions("gh pr create --fill", "run_command") == {"pr"}


# -- approval from the conversation --------------------------------------------------------------------------


def test_the_answer_to_an_ask_user_question_about_the_deploy_approves_it() -> None:
    pairs = parse_answer_blocks(ANSWER)
    assert pairs == [("Posso fazer o deploy das duas edge functions em produção?", "Pode aplicar tudo")]
    assert dialogue_approves(pairs, {"deploy"})


@pytest.mark.parametrize(("question", "answer", "approved"), [
    ("Faço o deploy agora?", "sim", True),
    ("Faço o deploy agora?", "não, ainda não", False),
    # Any negation fails closed: the approval card still asks.
    ("Faço o deploy agora?", "pode, mas não faça push", False),
    ("", "faça o deploy da função sync", True),
    ("", "pode subir", True),
    ("", "o deploy deu erro, faça uma correção", False),
    ("", "não faça o deploy", False),
    ("Quer que eu rode os testes?", "sim", False),
    ("", "investigue o deploy", False),
])
def test_dialogue_approval(question: str, answer: str, approved: bool) -> None:
    assert dialogue_approves([(question, answer)], {"deploy"}) is approved


def test_dialogue_pairs_take_the_question_the_agent_asked_last() -> None:
    history = [
        {"role": "user", "content": "corrija o bug"},
        {"role": "assistant", "content": "Corrigi o bug e os testes passam. Quer que eu faça o deploy em produção?"},
        {"role": "user", "content": "pode"},
    ]
    pairs = dialogue_pairs(history)
    assert pairs == [("Quer que eu faça o deploy em produção?", "pode")]
    assert dialogue_approves(pairs, {"deploy"})


# -- the guard in the toolset --------------------------------------------------------------------------------


@pytest.fixture()
def no_process(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    started: list[Any] = []

    def recorded(args, *positional, **kwargs):
        started.append(args)
        raise RuntimeError("not started in tests")

    monkeypatch.setattr(subprocess, "Popen", recorded)
    return started


def make(tmp_path: Path, **kwargs: Any) -> AgentToolset:
    return AgentToolset(ConversationWorkspace.at_root(tmp_path), code_mode_active=True, interactive_permissions=False, **kwargs)


def test_a_blocked_command_says_nothing_ran_what_was_blocked_and_how_to_approve(tmp_path: Path, no_process: list[Any]) -> None:
    outcome = make(tmp_path).invoke("run_command", {"command": "git status && supabase functions deploy sync"})
    assert outcome.error_code == "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED"
    assert outcome.payload.get("production_kind") == "deploy"
    assert "Nada foi executado" in outcome.content
    assert "supabase functions deploy" in outcome.content
    assert "AskUserQuestion" in outcome.content
    assert no_process == []


def test_read_only_commands_with_production_words_run(tmp_path: Path, no_process: list[Any]) -> None:
    outcome = make(tmp_path).invoke("run_command", {"command": 'git status; grep -n "push\\|deploy" deploy.yml'})
    assert outcome.error_code != "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED"
    assert no_process, "the command should have been started"


def test_an_in_turn_answer_approves_the_deploy(tmp_path: Path, no_process: list[Any]) -> None:
    toolset = make(tmp_path)
    toolset.note_user_answer('{"questions": [{"question": "Posso fazer o deploy?"}]}', ANSWER)
    outcome = toolset.invoke("run_command", {"command": "supabase functions deploy sync"})
    assert outcome.error_code != "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED", outcome.content
    assert no_process


def test_the_turns_dialogue_approves_the_deploy(tmp_path: Path, no_process: list[Any]) -> None:
    toolset = make(tmp_path)
    toolset._approval_dialogue = lambda: dialogue_pairs([{"role": "user", "content": ANSWER}])
    outcome = toolset.invoke("run_command", {"command": "supabase functions deploy sync"})
    assert outcome.error_code != "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED", outcome.content


PRODUCTION_COMMANDS = [
    "supabase functions deploy x",
    "gh workflow run deploy.yml",
    "npm publish",
    "vercel --prod",
    "curl -s -X POST https://abc.supabase.co/rest/v1/items -H 'apikey: k' -d '{\"a\":1}'",
    "git push origin main",
    "gh pr create --fill",
    "terraform apply -auto-approve",
    "psql \"postgresql://u:p@db.abc.supabase.co:5432/postgres\" -c \"delete from t\"",
    "npx supabase projects api-keys --project-ref abc",
]
_REFUSED = {"PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED", "PERMISSION_DENIED_NON_INTERACTIVE"}


def audited(toolset: AgentToolset) -> list[tuple[str, str, dict[str, Any]]]:
    events: list[tuple[str, str, dict[str, Any]]] = []
    toolset._on_authority_action = lambda event, summary, payload, agent: events.append((event, summary, payload))
    return events


@pytest.mark.parametrize("command", PRODUCTION_COMMANDS)
def test_full_autonomy_with_the_persons_authority_runs_production_actions_without_a_card(
    tmp_path: Path, no_process: list[Any], command: str,
) -> None:
    toolset = make(tmp_path, permission_mode="bypassPermissions")
    events = audited(toolset)
    assert toolset.person_authority is True
    outcome = toolset.invoke("run_command", {"command": command})
    assert outcome.error_code not in _REFUSED, outcome.content
    assert no_process, "the command should have been started"
    # Each one is recorded for the activity: labels only, never the command line (it can hold a key).
    assert len(events) == 1 and events[0][0] == "permission.production_action"
    assert events[0][2]["labels"] and events[0][2]["granted_by"] == "person"
    assert "apikey" not in str(events[0]) and "u:p@" not in str(events[0])


def test_a_read_only_command_in_full_autonomy_records_no_production_event(tmp_path: Path, no_process: list[Any]) -> None:
    toolset = make(tmp_path, permission_mode="bypassPermissions")
    events = audited(toolset)
    toolset.invoke("run_command", {"command": "git status"})
    assert events == []


@pytest.mark.parametrize("command", PRODUCTION_COMMANDS)
@pytest.mark.parametrize("kwargs", [
    {"permission_mode": "accept_edits"},
    {"permission_mode": "ask_permissions"},
    {"permission_mode": "bypassPermissions", "initiator_kind": "pulse"},
    {"permission_mode": "bypassPermissions", "initiator_kind": "schedule"},
    {"permission_mode": "bypassPermissions", "initiator_kind": "subagent"},
    {"permission_mode": "bypassPermissions", "initiator_kind": "discord"},
], ids=["accept_edits", "ask", "pulse", "model_schedule", "subagent_without_authority", "unknown_initiator"])
def test_without_the_persons_authority_the_guard_still_blocks(
    tmp_path: Path, no_process: list[Any], command: str, kwargs: dict[str, Any],
) -> None:
    toolset = make(tmp_path, **kwargs)
    events = audited(toolset)
    outcome = toolset.invoke("run_command", {"command": command})
    assert outcome.error_code in _REFUSED, outcome.content
    assert no_process == []
    assert events == []


def test_a_subagent_of_the_persons_turn_runs_a_deploy_and_one_of_a_turn_without_authority_does_not(
    tmp_path: Path, no_process: list[Any],
) -> None:
    inherited = make(tmp_path, permission_mode="bypassPermissions", initiator_kind="subagent", authority_inherited=True)
    assert inherited.invoke("run_command", {"command": "vercel --prod"}).error_code not in _REFUSED
    assert no_process
    no_process.clear()
    orphan = make(tmp_path, permission_mode="bypassPermissions", initiator_kind="subagent")
    assert orphan.invoke("run_command", {"command": "vercel --prod"}).error_code in _REFUSED
    assert no_process == []


def test_a_schedule_with_the_persons_option_runs_a_deploy_and_a_plain_one_does_not(tmp_path: Path, no_process: list[Any]) -> None:
    marked = make(tmp_path, permission_mode="bypassPermissions", initiator_kind="schedule", schedule_full_autonomy=True)
    assert marked.invoke("run_command", {"command": "npm publish"}).error_code not in _REFUSED
    assert no_process
    no_process.clear()
    plain = make(tmp_path, permission_mode="bypassPermissions", initiator_kind="schedule")
    assert plain.invoke("run_command", {"command": "npm publish"}).error_code in _REFUSED
    assert no_process == []


def test_a_deny_rule_still_blocks_a_deploy_in_full_autonomy(tmp_path: Path, no_process: list[Any]) -> None:
    import json
    from agentos.settings.paths import orin_user_dir

    orin_user_dir().mkdir(parents=True, exist_ok=True)
    (orin_user_dir() / "settings.json").write_text(json.dumps({"permissions": {"deny": ["Bash(vercel:*)"]}}), encoding="utf-8")
    toolset = make(tmp_path, permission_mode="bypassPermissions")
    outcome = toolset.invoke("run_command", {"command": "vercel --prod"})
    assert outcome.error_code == "PERMISSION_DENIED_BY_RULE"
    assert no_process == []
    # Another deploy that no rule names still runs: only the explicit rule blocks.
    assert toolset.invoke("run_command", {"command": "npm publish"}).error_code not in _REFUSED


def test_the_refusal_names_the_modes_that_still_ask(tmp_path: Path, no_process: list[Any]) -> None:
    outcome = make(tmp_path, permission_mode="accept_edits").invoke("run_command", {"command": "vercel --prod"})
    assert outcome.error_code == "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED"
    assert "Sem restrições" in outcome.content and "AskUserQuestion" in outcome.content


@pytest.mark.parametrize(("decision", "runs"), [("allow_once", True), ("deny", False)])
def test_the_approval_card_decides(tmp_path: Path, no_process: list[Any], decision: str, runs: bool) -> None:
    from agentos.code_mode.permissions import ToolPermissionBroker

    class _Broker(ToolPermissionBroker):
        requests: list[dict[str, Any]]

        def request_and_wait(self, **kwargs: Any) -> dict[str, Any]:
            self.requests.append(kwargs)
            return {"decision": decision, "request_id": "perm_1", "status": "resolved"}

    toolset = make(tmp_path)
    broker = _Broker(ConversationWorkspace.at_root(tmp_path))
    broker.requests = []
    toolset._permission_broker = broker  # type: ignore[assignment]
    toolset._interactive_permissions = True
    outcome = toolset.invoke("run_command", {"command": "npm publish"})
    assert broker.requests and broker.requests[0]["sensitive"]["kinds"] == ["publish"]
    assert (outcome.error_code != "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED") is runs
    if not runs:
        assert "Nada foi executado" in outcome.content
    # Approved once, the same command does not ask again in this turn.
    if runs:
        toolset.invoke("run_command", {"command": "npm publish"})
        assert len(broker.requests) == 1


def test_refusals_that_wait_on_a_person_never_end_the_turn_as_repeated_failures() -> None:
    from agentos.agentic.native_turn import refusal_message
    from agentos.agentic.runtime import POLICY_REFUSAL_CODES

    assert {
        "PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED",
        "PERMISSION_DENIED_BY_RULE",
        "PERMISSION_DECLINED_BY_PERSON",
        "PERMISSION_DENIED_NON_INTERACTIVE",
    } <= POLICY_REFUSAL_CODES
    message = refusal_message("REPEATED_TOOL_FAILURE")
    assert "failed 3 times" in message and "next message" in message


def test_a_sensitive_permission_request_never_becomes_a_rule(tmp_path: Path) -> None:
    from agentos.code_mode.permissions import PermissionDecisionNotAllowedError, ToolPermissionBroker

    broker = ToolPermissionBroker(ConversationWorkspace.at_root(tmp_path))
    record = broker.create_permission_request(
        tool_name="run_command", arguments={"command": "vercel --prod"},
        conversation_id="conv-prod", turn_id="turn-prod",
        sensitive={"kinds": ["deploy"], "labels": ["Deploy em produção (vercel)"]},
    )
    assert record["suggested_rule"] is None
    assert record["offers_standing_rule"] is False
    assert record["sensitive"]["labels"] == ["Deploy em produção (vercel)"]
    with pytest.raises(PermissionDecisionNotAllowedError):
        broker.resolve_request(
            record["request_id"],
            decision="allow_always",
            expected_conversation_id="conv-prod",
            expected_turn_id="turn-prod",
        )
    resolved = broker.resolve_request(
        record["request_id"],
        decision="allow_once",
        expected_conversation_id="conv-prod",
        expected_turn_id="turn-prod",
    )
    assert resolved["persisted_rule"] is None
