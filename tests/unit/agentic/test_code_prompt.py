from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.runtime import CODE_MODE_CORE_TOOLS
from agentos.agentic.session import TurnSession
from agentos.agentic.tools.public_names import PUBLIC_NAMES, arguments_in, public_text
from agentos.agentic.workspace import ConversationWorkspace
from agentos.code_mode.system_prompt import CodePromptOptions, render_code_system_prompt, render_code_turn_context
from agentos.settings.paths import orin_user_dir


def test_public_text_rewrites_only_tool_ids() -> None:
    assert public_text("Read it first with read_file before writing.") == "Read it first with Read before writing."
    assert public_text("use `edit_file` or run_command(...)") == "use `Edit` or Bash(...)"
    assert public_text("see src/read_file.py and read_file.py") == "see src/read_file.py and read_file.py"
    assert public_text("my_read_file_helper") == "my_read_file_helper"
    assert public_text("no tools here") == "no tools here"


def test_the_agent_model_reaches_the_subagent() -> None:
    assert arguments_in("run_subagent", {"prompt": "x", "model": "haiku"})["model_id"] == "haiku"


def _options(public: bool = True, **values) -> CodePromptOptions:
    return CodePromptOptions(tool_names=frozenset(CODE_MODE_CORE_TOOLS), public_names=public, **values)


def test_the_code_prompt_has_its_sections_and_speaks_public_names() -> None:
    prompt = render_code_system_prompt(_options())
    for heading in ("# Tone and style", "# Doing tasks", "# Using tools", "# Planning", "# Safety and reversibility", "# Git", "# Orin tools"):
        assert heading in prompt
    for name in ("`Read`", "`Edit`", "`Write`", "`Bash`", "`TodoWrite`", "`Agent`", "`ExitPlanMode`"):
        assert name in prompt
    leaked = [internal for internal in PUBLIC_NAMES if "_" in internal and re.search(rf"\b{re.escape(internal)}\b", prompt)]
    assert leaked == []


def test_missing_workspace_tools_are_searched_before_external_fallback() -> None:
    prompt = render_code_system_prompt(_options())
    assert "external MCP servers complement them, not replace them" in prompt
    assert "`ToolSearch` (`select:Name`)" in prompt
    assert "Report a tool-loading failure" in prompt


def test_internal_names_without_the_flag() -> None:
    prompt = render_code_system_prompt(_options(public=False))
    assert "`read_file`" in prompt and "`Read`" not in prompt


def test_the_stable_prompt_is_deterministic_and_carries_no_turn_data() -> None:
    first = render_code_system_prompt(_options())
    assert first == render_code_system_prompt(_options())
    assert not re.search(r"\d{4}-\d{2}-\d{2}", first)


def test_sections_follow_the_available_tools() -> None:
    prompt = render_code_system_prompt(CodePromptOptions(tool_names=frozenset({"read_file"}), public_names=True))
    assert "`Bash`" not in prompt and "TodoWrite" not in prompt and "# Planning" not in prompt


def test_the_turn_context_names_the_mode_environment_and_git() -> None:
    environment = {"os": "Windows 10", "shell": "cmd.exe", "python": "3.13", "available": "git"}
    text = render_code_turn_context(
        permission_mode="accept_edits", plan_path=None, permits_push=True, environment=environment,
        workspace_root="C:/work", workspace_is_local=True, git_status="## main\n M a.py", public_names=True,
    )
    for expected in ("code autonomy", "Windows 10", "cmd.exe", "## main", "git push", "C:/work"):
        assert expected in text
    plan = render_code_turn_context(
        permission_mode="plan_mode", plan_path=".orin/plans/p.md", permits_push=False, environment=environment,
        workspace_root="C:/work", workspace_is_local=False, git_status="", public_names=True,
    )
    assert ".orin/plans/p.md" in plan and "`ExitPlanMode`" in plan and "# Git status" not in plan


class _Store:
    def __init__(self) -> None:
        self.turn = {
            "turn_id": "t", "conversation_id": "c", "user_id": "u", "execution_id": "e", "provider": "openrouter",
            "model_id": "m", "user_message_id": "um", "assistant_message_id": "am",
        }

    def load(self, turn_id):
        return self.turn

    def history_for_turn(self, turn):
        return [{"role": "user", "content": "go"}]

    def lifecycle(self, turn, state, **payload):
        pass

    def delta(self, turn, text):
        pass

    def finish(self, turn, *, failed=False, code=None):
        pass

    def record(self, *args, **kwargs):
        pass

    def main_agent_id(self, turn):
        return "agent:c:main"


class _Agents:
    def list(self):
        return []


def _session(tmp_path: Path, **turn) -> TurnSession:
    store = _Store()
    return TurnSession(
        turn={**store.turn, **turn}, store=store, agents_store=_Agents(), memory_store=None,
        provider_factory=lambda: object(), workspace_root=tmp_path, enable_subagents=False,
    )


def test_code_mode_speaks_public_names_by_default(tmp_path: Path) -> None:
    runtime = _session(tmp_path, code_mode="code").build_runtime()
    assert runtime.toolset.name_translator is not None
    assert "# Using tools" in runtime.system_prompt and "`Read`" in runtime.system_prompt
    assert "code autonomy" in runtime.volatile_prompt


def test_the_user_can_turn_public_names_off(tmp_path: Path) -> None:
    path = orin_user_dir() / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"experimental": {"claudeToolNames": False}}), encoding="utf-8")
    runtime = _session(tmp_path, code_mode="code").build_runtime()
    assert runtime.toolset.name_translator is None
    assert "`read_file`" in runtime.system_prompt


def test_chat_mode_keeps_internal_names(tmp_path: Path) -> None:
    runtime = _session(tmp_path).build_runtime()
    assert runtime.toolset.name_translator is None
    assert "# Using tools" not in runtime.system_prompt


def test_orin_authored_errors_and_hints_use_public_names(tmp_path: Path) -> None:
    workspace = ConversationWorkspace(tmp_path, "conv-public")
    (workspace.root / "a.txt").write_text("x\n" * 1000, encoding="utf-8")
    toolset = AgentToolset(workspace, code_mode_active=True, permission_mode="full_autonomy", public_tool_names=True)
    refused = toolset.invoke("Edit", {"file_path": "a.txt", "old_string": "x", "new_string": "y"})
    assert refused.error_code == "FILE_NOT_READ"
    assert "read_file" not in refused.content and "Read" in refused.content
    page = toolset.invoke("Read", {"file_path": "a.txt", "limit": 10})
    assert 'Read(file_path="a.txt", offset=11)' in page.content


def test_public_text_leaves_a_windows_path_alone() -> None:
    """W3-R30: a backslash before a tool id is a path separator, so the id inside a path is not rewritten."""
    assert public_text(r"C:\tools\read_file") == r"C:\tools\read_file"
    assert public_text(r"see C:\tools\read_file and read_file") == r"see C:\tools\read_file and Read"


BASH_ENV = {
    "os": "Windows 11", "os_version": "10.0.26200", "platform": "win32",
    "shell": r"bash (Git Bash, C:\Program Files\Git\bin\bash.exe)", "shell_dialect": "posix",
    "python": "3.12", "available": "git, uv",
}


def _context(environment, **extra):
    return render_code_turn_context(
        permission_mode="accept_edits", plan_path=None, permits_push=False, environment=environment,
        workspace_root=r"C:\work", workspace_is_local=True, git_status="", public_names=True, **extra,
    )


def test_the_environment_section_has_the_facts_claude_code_gives() -> None:
    text = _context(BASH_ENV, is_git_repo=True, today="2026-11-05", workspace_root_in_shell="/c/work")
    for expected in (
        "# Environment", "Is a git repository: yes", "Platform: win32", "OS Version: Windows 11 10.0.26200",
        "Git Bash", "Today's date: 2026-11-05", "/c/work", "/dev/null",
    ):
        assert expected in text


def test_a_cmd_shell_says_unix_commands_do_not_exist() -> None:
    text = _context({**BASH_ENV, "shell": "cmd.exe (Git Bash unavailable)", "shell_dialect": "cmd"}, is_git_repo=False)
    assert "Is a git repository: no" in text
    assert "cmd.exe has no Unix commands" in text and "/dev/null" not in text


def test_the_stable_prompt_names_no_shell_specific_syntax() -> None:
    assert "nohup" not in render_code_system_prompt(_options())


def test_code_mode_turn_session_populates_environment_sections(tmp_path: Path) -> None:
    runtime = _session(tmp_path, code_mode="code").build_runtime()
    assert "# Environment" in runtime.volatile_prompt
    assert "Is a git repository: no" in runtime.volatile_prompt
    assert "Today's date:" in runtime.volatile_prompt
    assert "Platform:" in runtime.volatile_prompt
    assert "OS Version:" in runtime.volatile_prompt


def test_code_mode_turn_session_detects_git_repository(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    runtime = _session(tmp_path, code_mode="code").build_runtime()
    assert "Is a git repository: yes" in runtime.volatile_prompt


def test_context_handles_sparse_environment_without_trailing_spaces() -> None:
    text = _context({"os": "Windows 10"})
    assert "- OS Version: Windows 10\n" in text or "- OS Version: Windows 10\r\n" in text
    assert "- OS Version: Windows 10 " not in text
    assert "Is a git repository: no" in text

def test_prompt_lists_deferred_tools_and_how_to_load_them() -> None:
    text = render_code_system_prompt(CodePromptOptions(
        tool_names=frozenset({"read_file", "search_mcp_tools", "fetch_url"}), public_names=True,
        deferred_tool_names=frozenset({"fetch_url", "web_search"}),
    ))
    assert "`ToolSearch`" in text and "select:" in text
    assert "WebFetch, WebSearch" in text


def test_code_prompt_includes_phase_status_and_research_approval_rules() -> None:
    internal_prompt = render_code_system_prompt(_options(public=False))
    assert "When you move to a new phase (research, plan, delegation, verification), write one status line for the user." in internal_prompt
    assert "When the request says to research or define before building, present the result and ask for approval with `ask_user` before delegating the implementation." in internal_prompt
    public_prompt = render_code_system_prompt(_options(public=True))
    assert "When you move to a new phase (research, plan, delegation, verification), write one status line for the user." in public_prompt
    assert "When the request says to research or define before building, present the result and ask for approval with `AskUserQuestion` before delegating the implementation." in public_prompt


def test_runtime_injects_status_nudge_once_in_three_minute_window() -> None:
    from datetime import UTC, datetime, timedelta
    from agentos.agentic.agent_tools import ToolOutcome
    from agentos.agentic.provider_stream import normalize_sse
    from agentos.agentic.reminders import ReminderQueue
    from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime

    now = [datetime(2026, 11, 7, 12, 0, 0, tzinfo=UTC)]

    def fake_clock() -> datetime:
        return now[0]

    class _SilentToolProvider:
        def __init__(self) -> None:
            self.calls = 0
            self.seen_requests: list[dict[str, object]] = []

        def stream(self, request):
            self.calls += 1
            self.seen_requests.append(request)
            if self.calls <= 10:
                return normalize_sse([
                    f'data: {{"choices":[{{"delta":{{"tool_calls":[{{"index":0,"id":"c{self.calls}","function":{{"name":"read_file","arguments":"{{\\"path\\":\\"a{self.calls}.txt\\"}}"}}}}]}},"finish_reason":"tool_calls"}}]}}',
                    "data: [DONE]",
                ], provider="openrouter")
            return normalize_sse([
                'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ], provider="openrouter")

    class _CountingToolset:
        def schemas(self, allowed=None):
            return []

        def is_read_only(self, name):
            return True

        def argument_names(self, name):
            return frozenset({"path"})

        def invoke(self, name, arguments):
            now[0] = now[0] + timedelta(seconds=25)
            return ToolOutcome("succeeded", "ok", "file content")

    class _TrackingReminderQueue(ReminderQueue):
        def __init__(self) -> None:
            super().__init__()
            self.status_nudge_adds = 0

        def add(self, kind: str, text: str, *, key: str = "") -> bool:
            added = super().add(kind, text, key=key)
            if key == "status_nudge" and added:
                self.status_nudge_adds += 1
            return added

    provider = _SilentToolProvider()
    reminders = _TrackingReminderQueue()
    runtime = AgenticTurnRuntime(
        store=_Store(),
        provider=provider,
        toolset=_CountingToolset(),
        reminders=reminders,
        clock=fake_clock,
        limits=AgenticLimits(max_iterations=15, max_actions=20, deadline=timedelta(minutes=30)),
    )
    res = runtime.run("t")
    assert res.state == "completed"
    assert reminders.status_nudge_adds == 1


def test_code_prompt_and_subagent_prompt_include_preview_and_tool_rules(tmp_path: Path) -> None:
    internal_prompt = render_code_system_prompt(_options(public=False))
    assert (
        "If the deliverable is a web app, finish with `preview_start` or `preview_open` so the user's Bancada shows it running."
        in internal_prompt
    )
    public_prompt = render_code_system_prompt(_options(public=True))
    assert (
        "If the deliverable is a web app, finish with `PreviewStart` or `PreviewOpen` so the user's Bancada shows it running."
        in public_prompt
    )

    session = _session(tmp_path, code_mode="code")
    child_toolset = session._toolset(subagents=False, code_mode_active=True, read_only_mode=False)
    child_names = {schema.get("name") or schema["function"]["name"] for schema in child_toolset.schemas()}
    assert {"preview_start", "PreviewStart"} & child_names
    assert {"preview_open", "PreviewOpen"} & child_names

    child_toolset.name_translator = None
    sub_prompt = session._subagent_prompt(
        {"name": "antigravity", "role": "Engineer"},
        "Implement the requested feature.",
        child_toolset,
    )
    assert (
        "Create and change files only with write_file/edit_file, never with shell redirection (`cat >`, `node -e fs.writeFileSync`, `Set-Content`)."
        in sub_prompt
    )
    assert "Batch independent reads in one turn." in sub_prompt
    assert (
        "For implementation tasks: write the failing test early; do not spend more than ~10 tool calls exploring before the first change; update todo_write as you go."
        in sub_prompt
    )
    assert (
        "To test a server use run_command with run_in_background, not `&`; never stop a server the leader or the user opened."
        in sub_prompt
    )


def test_code_prompt_subagent_parallel_and_check_subagent_guidance() -> None:
    public_with_check = render_code_system_prompt(
        CodePromptOptions(
            tool_names=frozenset({"read_file", "run_subagent", "check_subagent"}),
            public_names=True,
        )
    )
    assert (
        "- Delegate broad searches or independent parts of a large task with `Agent`. "
        "Several `Agent` calls in the same response run in parallel; to launch them without waiting, "
        "pass run_in_background and later wait for all of them with `CheckSubagent` (agent_ids). "
        "A subagent does not see this conversation unless it is a fork, so give it everything it needs."
        in public_with_check
    )

    internal_with_check = render_code_system_prompt(
        CodePromptOptions(
            tool_names=frozenset({"read_file", "run_subagent", "check_subagent"}),
            public_names=False,
        )
    )
    assert (
        "- Delegate broad searches or independent parts of a large task with `run_subagent`. "
        "Several `run_subagent` calls in the same response run in parallel; to launch them without waiting, "
        "pass run_in_background and later wait for all of them with `check_subagent` (agent_ids). "
        "A subagent does not see this conversation unless it is a fork, so give it everything it needs."
        in internal_with_check
    )

    without_check = render_code_system_prompt(
        CodePromptOptions(
            tool_names=frozenset({"read_file", "run_subagent"}),
            public_names=True,
        )
    )
    assert "Several `Agent` calls in the same response run in parallel." in without_check
    assert "CheckSubagent" not in without_check
    assert "check_subagent" not in without_check
    assert "agent_ids" not in without_check





# -- Fase 2, etapa 5: the prompts agree with what the engine and the shell guard do in "Sem restrições" --------------------------------


def test_the_stable_prompt_only_changes_for_total_autonomy() -> None:
    default = render_code_system_prompt(_options())
    for mode in ("accept_edits", "ask_permissions", "plan_mode", "auto", "dont_ask", "full_autonomy"):
        # Without the person's authority even full autonomy keeps the ordinary text (the guard still asks).
        assert render_code_system_prompt(_options(permission_mode=mode)) == default, mode
    assert "Never deploy to production without asking." in default
    assert "Your autonomy is total" not in default


def test_total_autonomy_stable_prompt_says_to_act_and_report() -> None:
    prompt = render_code_system_prompt(_options(permission_mode="full_autonomy", person_authority=True))
    safety = prompt.split("# Safety and reversibility", 1)[1].split("\n# ", 1)[0]
    assert "Your autonomy is total" in safety
    for action in ("`git push`", "pull requests", "deploying", "migrations", "publishing", "destructive"):
        assert action in safety
    assert "Act, then report" in safety
    assert "irreversible loss of data the task did not ask for" in safety
    assert "Never print, commit or log secrets" in safety
    assert "deny rule" in safety
    # The old text that told the model to ask is gone from this mode only.
    assert "Never deploy to production without asking" not in prompt
    assert "need the user's explicit go-ahead" not in prompt
    # The rest of the prompt is the same.
    assert prompt.replace(safety, "") != ""
    assert render_code_system_prompt(_options(permission_mode="full_autonomy", person_authority=True)) == prompt


def test_total_autonomy_needs_the_mode_and_the_authority_together() -> None:
    assert _options(permission_mode="full_autonomy", person_authority=True).total_autonomy is True
    assert _options(permission_mode="full_autonomy", person_authority=False).total_autonomy is False
    assert _options(permission_mode="accept_edits", person_authority=True).total_autonomy is False


def test_the_turn_context_names_total_autonomy_without_the_old_promise_to_ask() -> None:
    environment = {"os": "Windows 10", "shell": "cmd.exe", "python": "3.13", "available": "git"}
    kwargs = dict(
        plan_path=None, permits_push=True, environment=environment, workspace_root="C:/work", workspace_is_local=True,
        git_status="", public_names=True, host_access=True,
    )
    total = render_code_turn_context(permission_mode="full_autonomy", person_authority=True, **kwargs)
    assert "bypassPermissions (Sem restrições)" in total and "outside the workspace" in total
    assert "Nothing asks for confirmation" in total and "act and report" in total
    assert "still need" not in total and "git push" not in total  # the push line only belongs to the modes that ask
    server = render_code_turn_context(permission_mode="full_autonomy", person_authority=True, **{**kwargs, "host_access": False})
    assert "outside the workspace" not in server and "any path" not in server and "Nothing asks for confirmation" in server
    asking = render_code_turn_context(permission_mode="full_autonomy", person_authority=False, **kwargs)
    assert "this kind of turn production deploys still need explicit confirmation" in asking
    assert "Pull requests and deploys still need confirmation" in asking  # the push line stays where a person did not grant all
    other = render_code_turn_context(permission_mode="accept_edits", person_authority=True, **kwargs)
    assert "code autonomy" in other and "Pull requests and deploys still need confirmation" in other


def test_a_session_in_total_autonomy_renders_the_new_prompts_and_a_pulse_one_does_not(tmp_path: Path) -> None:
    person = _session(tmp_path, code_mode="code", permission_mode="full_autonomy").build_runtime()
    assert "Your autonomy is total" in person.system_prompt
    assert "bypassPermissions (Sem restrições)" in person.volatile_prompt
    pulse = _session(tmp_path / "pulse", code_mode="code", permission_mode="full_autonomy", initiator_kind="pulse").build_runtime()
    assert "Your autonomy is total" not in pulse.system_prompt and "Never deploy to production without asking" in pulse.system_prompt
    assert "this kind of turn production deploys still need explicit confirmation" in pulse.volatile_prompt
    plain = _session(tmp_path / "plain", code_mode="code", permission_mode="accept_edits").build_runtime()
    assert "Your autonomy is total" not in plain.system_prompt


def test_switching_into_total_autonomy_changes_the_prompt_snapshot_key(tmp_path: Path) -> None:
    keys = {}
    for mode in ("accept_edits", "full_autonomy", "ask_permissions"):
        session = _session(tmp_path / mode, code_mode="code", permission_mode=mode)
        session.build_runtime()
        keys[mode] = session._snapshot_key()
    assert keys["accept_edits"] == keys["ask_permissions"] != keys["full_autonomy"]


def test_the_subagent_prompt_follows_the_authority_it_inherited(tmp_path: Path) -> None:
    session = _session(tmp_path, code_mode="code", permission_mode="full_autonomy")
    parent = session.build_runtime().toolset
    child = session._toolset(
        subagents=False, code_mode_active=True, permission_mode="full_autonomy", read_only_mode=False,
        **session._inherited_code_grants(SimpleNamespace(toolset=parent, permission_mode="full_autonomy"), "full_autonomy", read_only=False),
    )
    text = session._subagent_prompt({"name": "worker", "role": "Engineer"}, "Deploy it.", child)
    assert "You act with the person's full autonomy" in text and "Production deploys still need confirmation" not in text
    orphan = session._toolset(subagents=False, code_mode_active=True, permission_mode="full_autonomy", code_mode_permits_push=True)
    assert "Production deploys still need confirmation" in session._subagent_prompt({"name": "w", "role": "E"}, "x", orphan)


def test_the_legacy_code_prompt_module_is_gone() -> None:
    import importlib

    import agentos.code_mode as code_mode

    assert not hasattr(code_mode, "code_mode_instructions")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("agentos.code_mode.prompt")
