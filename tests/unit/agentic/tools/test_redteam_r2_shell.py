"""Fase 2, rodada 2 do red team: detection is never below the base and the power-off exemption never covers execution.

B1: a short flag that takes a value in one CLI is boolean in another (``pnpm -r publish``). The classifier reads the
command with and without skipping flag values and keeps every kind it finds, so detection is at least the base's,
and the label is still drawn only from the fixed vocabulary.

B2: ``git grep -O<cmd>``/``--open-files-in-pager`` and ``rg --hostname-bin`` run a program, a redirection or ``tee``
writes a file that may run later, and a ``powershell -EncodedCommand`` payload is judged like a typed command.
"""
from __future__ import annotations

import base64

import pytest

from agentos.agentic.tools._shared import is_blocked_host_command
from agentos.agentic.tools.shell import production
from agentos.agentic.tools.shell.production import production_actions

SECRET = "SECRETVAL9876"


@pytest.mark.parametrize("command", [
    "pnpm -r publish", "pnpm -r publish --no-git-checks", "npm -g publish", "yarn -f publish", "npm -a publish",
    "pnpm -p publish", "npm -R publish", "pnpm -F x publish", "make -n deploy", "cargo -v publish", "uv -q publish",
    "vercel -f --prod", "kubectl -n prod apply -f x.yaml", "helm -n x upgrade a b",
])
def test_boolean_short_flag_does_not_hide_the_subcommand(command: str) -> None:
    assert production_actions(command, "run_command"), command


@pytest.mark.parametrize("command", [
    f"fly --access-token {SECRET} deploy", f"vercel -t {SECRET} deploy", f"kubectl --token {SECRET} apply -f x",
    f"npm --otp {SECRET} publish", f"vercel --token {SECRET} deploy --prod", f"gcloud --project {SECRET} run deploy x",
    f"pnpm -r {SECRET} publish", f"npm -g {SECRET.lower()} publish",
])
def test_both_readings_keep_the_label_clean(command: str) -> None:
    actions = production_actions(command, "run_command")
    assert actions, command
    assert all(SECRET.lower() not in action.label.lower() for action in actions)
    assert len({action.kind for action in actions}) == len(actions)  # one label per kind


def _enc(text: str) -> str:
    return base64.b64encode(text.encode("utf-16-le")).decode()


MUST_BLOCK = [
    "git grep -Oreboot x", "git grep -O reboot x", "git grep -Oshutdown x", "git grep -nO reboot x",
    "git grep --open-files-in-pager=reboot x", "git grep --open-files-in-pager reboot x",
    "rg --hostname-bin reboot --hyperlink-format=default x", "rg --pre reboot x", "rg --pre=reboot x",
    "echo shutdown >> ~/.bashrc", "echo 'reboot' > /etc/cron.d/x", "echo reboot > x.sh", "echo shutdown /s > startup.bat",
    "cat <<EOF > ~/.bashrc\nreboot\nEOF", "echo reboot | tee -a ~/.bashrc", "printf 'reboot' | tee /etc/rc.local",
    "git commit -m reboot > log.txt", "Write-Output (shutdown)", "echo (reboot)",
    "powershell -enc " + _enc("Restart-Computer -Force"), "pwsh -ec " + _enc("Stop-Computer"),
    "powershell -EncodedCommand " + _enc("shutdown /s"),
    "kill -s KILL 1", "kill -s TERM 1", "kill -9 1", "kill -9 -1", "kill 1", "kill -- -1", "sudo kill -9 1",
    "init 0", "init 6", "telinit 0", "telinit 6", "sudo init 0", "/sbin/init 0", "echo x; init 6",
    "rundll32 powrprof.dll,SetSuspendState 0,1,0",
]
MUST_PASS = [
    'git commit -m "reboot"', "grep -r reboot .", 'bash -c \'git commit -m "reboot"\'', "git log --grep=shutdown",
    "grep -r reboot . 2>/dev/null", "rg reboot > /dev/null", "echo shutdown",
    "kill -1 1234", "kill -HUP 1234", "kill -s TERM 21", "kill -9 12345", "kill -l 1",
    "uv init s", "git init 0", "npm init 6", "terraform init", "git commit -m 'init 0'",
    "powershell -EncodedCommand " + _enc("Get-Date"),
]


@pytest.mark.parametrize("dialect", ["posix", "powershell", "cmd"])
def test_power_block_closes_the_round_2_bypasses(dialect: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(production, "default_shell", lambda: dialect)
    assert [c for c in MUST_BLOCK if not is_blocked_host_command(c)] == []
    assert [c for c in MUST_PASS if is_blocked_host_command(c)] == []


def test_descriptor_duplication_is_not_a_file_write(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(production, "default_shell", lambda: "posix")
    assert not is_blocked_host_command("grep reboot f 2>&1")
    assert is_blocked_host_command("grep reboot f 2>&1 > out.sh")
