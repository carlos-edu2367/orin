"""Ajuste final da fase 2: o analisador de kill não bloqueia mais do que a base sem motivo."""

from __future__ import annotations

import pytest

from agentos.agentic.tools._shared import is_blocked_host_command

K = "k" + "ill"


@pytest.mark.parametrize(
    "command",
    [
        f"{K} -9 1",
        f"{K} -s KILL 1",
        f"{K} -s TERM 1",
        f"{K} -- -1",
        f"{K} -9 01",
        f"{K} -9 0x1",
        f"{K} -9 '1'",
        f"{K} -9 $((1))",
        f"{K} -9 $((01))",
        f"{K} -9 $(( 1 ))",
        f"{K} -9 $[1]",
        f"{K} -9 $((-1))",
        f"sudo {K} -9 1",
        f"/bin/{K} -9 1",
    ],
)
def test_kill_on_pid_one_still_blocks(command: str) -> None:
    assert is_blocked_host_command(command), command


@pytest.mark.parametrize(
    "command",
    [
        f"{K} -9 $((PID+1))",
        f"{K} $(($$))",
        f"{K} -TERM $[PID]",
        f"{K} -9 $((OLD_PID))",
        f"{K} -0 1",
        f"{K} -s 0 1",
        f"{K} -n 0 1",
        f"{K} -SIG0 1",
        f"{K} -9 $PID",
        f"{K} -9 %1",
        f"{K} -1 1234",
    ],
)
def test_kill_without_literal_pid_one_or_signal_zero_passes(command: str) -> None:
    assert not is_blocked_host_command(command), command
