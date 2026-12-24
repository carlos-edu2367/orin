"""Low priority for what the agents run: optional, inherited by every child, and followed without a restart."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentos import process_priority
from agentos.process_priority import LowPriorityGovernor
from agentos.settings.keys_performance import LOW_PRIORITY_KEY, is_low_priority_enabled
from agentos.settings.registry import REGISTRY, Scope


@pytest.fixture
def user_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("ORIN_USER_DIR", str(tmp_path / "orin-user"))
    monkeypatch.setenv("ORIN_CLAUDE_HOME", str(tmp_path / "claude-home"))
    target = tmp_path / "orin-user" / "settings.json"
    target.parent.mkdir(parents=True)
    return target


def _write(target: Path, enabled: bool) -> None:
    target.write_text(json.dumps({"performance": {"lowPriority": {"enabled": enabled}}}), encoding="utf-8")


def test_setting_is_off_by_default_and_belongs_to_the_person(user_settings: Path) -> None:
    key = REGISTRY[LOW_PRIORITY_KEY]
    assert (key.default, key.scope, key.type) == (False, Scope.USER_ONLY, "boolean")
    assert is_low_priority_enabled() is False
    _write(user_settings, True)
    assert is_low_priority_enabled() is True


def test_governor_changes_priority_only_when_the_setting_does(
    user_settings: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    applied: list[bool] = []
    monkeypatch.setattr(process_priority, "set_low_priority", lambda low: applied.append(low) or True)
    governor = LowPriorityGovernor()

    governor.refresh()
    assert applied == []  # off by default: nothing is touched

    _write(user_settings, True)
    governor.refresh()
    governor.refresh()
    assert applied == [True]

    user_settings.write_text("{}", encoding="utf-8")
    governor.refresh()
    assert applied == [True, False]


def test_worker_and_scheduler_follow_the_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.workers import publisher, scheduler

    order: list[str] = []
    monkeypatch.setattr(process_priority, "follow_low_priority_setting", lambda: order.append("priority"))
    monkeypatch.setattr(publisher, "run_worker_loop", lambda *_a, **_k: order.append("worker"))
    monkeypatch.setattr(scheduler, "run_scheduler_loop", lambda *_a, **_k: order.append("scheduler"))

    publisher.main()
    scheduler.main()

    assert order == ["priority", "worker", "priority", "scheduler"]


_CHILD = """
import subprocess, sys, time
from agentos.process_priority import _kernel32, set_low_priority
k = _kernel32()
start = lambda: subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], creationflags=0x08000000)
of = lambda p: k.GetPriorityClass(int(p._handle))
running = start()
time.sleep(0.5)
out = [of(running)]
set_low_priority(True)
later = start()
out += [k.GetPriorityClass(k.GetCurrentProcess()), of(running), of(later)]
set_low_priority(False)
out += [k.GetPriorityClass(k.GetCurrentProcess()), of(running), of(later)]
for p in (running, later):
    p.kill()
print(*out)
"""


@pytest.mark.skipif(os.name != "nt", reason="Windows priority classes")
def test_children_follow_low_priority_and_come_back() -> None:
    # In its own process: the suite itself must not change priority.
    result = subprocess.run(
        [sys.executable, "-c", _CHILD], capture_output=True, text=True, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | process_priority.NORMAL_PRIORITY_CLASS,
        env={**os.environ, "PYTHONPATH": str(Path(process_priority.__file__).parents[1])},
    )
    normal, low = process_priority.NORMAL_PRIORITY_CLASS, process_priority.BELOW_NORMAL_PRIORITY_CLASS
    assert [int(item) for item in result.stdout.split()] == [normal, low, low, low, normal, normal, normal], result.stderr
