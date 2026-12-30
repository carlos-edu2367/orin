"""The API and the agent run in different processes: the background controls must cross from one to the other."""
from __future__ import annotations

from collections.abc import Iterator
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from agentos.agentic import subagent_bridge
from agentos.agentic.background_agents import BACKGROUND_AGENTS
from agentos.agentic.background_wait import wait_for_background_work
from agentos.agentic.background_watchdog import get_subagent_mode, set_modes_storage_path_for_tests

CHAT = "chat_bridge"


@pytest.fixture
def modes_file(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "subagent_modes.json"
    set_modes_storage_path_for_tests(path)
    yield path
    set_modes_storage_path_for_tests(None)


def _other_process(modes: Path, code: str) -> str:
    """Run ``code`` in another Python process that uses the same data folder, like the API does."""
    prelude = "from agentos.agentic.background_agents import BACKGROUND_AGENTS as B\nfrom agentos.agentic.background_watchdog import *\n"
    env = {**os.environ, "ORIN_SUBAGENT_MODES_PATH": str(modes), "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    result = subprocess.run([sys.executable, "-c", prelude + code], capture_output=True, text=True, env=env, timeout=60, check=True)
    return result.stdout.strip()


class _WithARunningJob:
    """A toolset whose background job never ends, so only a release can free the turn."""

    def awaited_background_processes(self) -> list[dict[str, object]]:
        return [{"pid": 1, "label": "render"}]


def test_a_mode_chosen_in_another_process_is_seen_at_once(modes_file: Path) -> None:
    assert get_subagent_mode(CHAT) == "background"
    _other_process(modes_file, f"set_subagent_mode({CHAT!r}, 'inline')")
    assert get_subagent_mode(CHAT) == "inline"
    _other_process(modes_file, f"set_subagent_mode({CHAT!r}, 'background')")
    assert get_subagent_mode(CHAT) == "background"


def test_the_button_pressed_in_another_process_frees_the_waiting_turn(modes_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.agentic import background_wait

    monkeypatch.setattr(background_wait, "awaited_processes", lambda _toolset: [{"pid": 1, "label": "render"}])
    monkeypatch.setattr(background_wait, "_process_finished", lambda _toolset: False)
    waiter = threading.Thread(
        target=wait_for_background_work,
        args=(CHAT, _WithARunningJob()),
        kwargs={"timeout": 50, "cancelled": lambda: False},
        daemon=True,
    )
    waiter.start()
    deadline = time.monotonic() + 5
    while not subagent_bridge.someone_waits(CHAT) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert waiter.is_alive()

    code = f"print(B.has_active_wait({CHAT!r}), B.request_release_to_background({CHAT!r}))"
    assert _other_process(modes_file, code) == "True True"

    waiter.join(timeout=10)
    assert not waiter.is_alive()
    assert BACKGROUND_AGENTS.consume_release_to_background(CHAT) is True
    assert BACKGROUND_AGENTS.consume_release_to_background(CHAT) is False
    assert not BACKGROUND_AGENTS.has_active_wait(CHAT)


def test_a_release_with_nobody_waiting_leaves_nothing_behind(modes_file: Path) -> None:
    assert _other_process(modes_file, f"print(B.request_release_to_background({CHAT!r}))") == "False"
    assert not BACKGROUND_AGENTS.is_release_requested(CHAT)


def test_a_wait_left_by_a_dead_process_does_not_count(modes_file: Path) -> None:
    with subagent_bridge.waiting(CHAT):
        marker = next((modes_file.parent / "subagent-bridge").glob("*.wait"))
        owner = json.loads(marker.read_text(encoding="utf-8"))
        marker.write_text(json.dumps({**owner, "created": "another start"}), encoding="utf-8")
        assert not subagent_bridge.someone_waits(CHAT)
