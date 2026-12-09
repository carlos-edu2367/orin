"""Rodada 3 do red team (fase 2), R3-B2: the "data" exemption of the host power block never covers a program that runs
the text it reads (stdin of an interpreter, ``-Command -``) or writes it to a file (awk/sed/perl), and ``kill`` aimed at
PID 1 is caught however the PID is written."""
from __future__ import annotations

import pytest

from agentos.agentic.tools._shared import is_blocked_host_command

MUST_BLOCK = [
    # R3-B2: an interpreter reading the word on stdin runs it.
    "echo reboot | python -c 'import sys,os; os.system(sys.stdin.read())'",
    "echo reboot | node -e 'require(\"child_process\").execSync(require(\"fs\").readFileSync(0,\"utf8\"))'",
    "echo reboot | pwsh -Command -",
    "echo reboot | bash -c 'read x; $x'",
    "python -c 'import os,sys; os.system(sys.stdin.read())' < cmd.txt && echo reboot",
    "pwsh -Command - ; echo reboot",
    # awk/sed/perl as writers or runners.
    "echo reboot | awk '{print > \"/etc/cron.d/x\"}'",
    "echo reboot | awk '{system($0)}'",
    "echo reboot | sed -n 'w x.sh'",
    "echo reboot | perl -ne 'system $_'",
    # Off the host, as the base blocked.
    "echo reboot | ssh h sh",
    "echo reboot | docker exec -i c sh",
    # kill aimed at init however the PID is written.
    "kill -9 01",
    "kill -9 0x1",
    "kill -9 $((1))",
    "kill -9 '1'",
    "kill -s KILL 1",
]

MUST_PASS = [
    "git commit -m \"reboot\"",
    "grep -r reboot src",
    "bash -c 'git commit -m \"reboot\"'",
    "echo shutdown > /dev/null",
    "rg shutdown src 2>&1 | head",
    "kill -9 12345",
    "kill -1 1234",
    "kill -9 $PID",
    "kill %1",
    "npm test 2>&1 | tee log.txt",
    "uv init s",
]


@pytest.mark.parametrize("command", MUST_BLOCK)
def test_r3_power_forms_are_blocked(command: str) -> None:
    assert is_blocked_host_command(command), command


@pytest.mark.parametrize("command", MUST_PASS)
def test_r3_plain_data_still_passes(command: str) -> None:
    assert not is_blocked_host_command(command), command
