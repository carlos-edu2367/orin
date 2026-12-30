"""Small files that carry the background-subagent controls between Orin's processes.

The API runs in one process and the agent in another, so a flag one of them keeps in memory never reaches the other:
the "send to background" button would answer 200 and free nobody. Each conversation has at most two tiny files here:

* ``<digest>.wait``: the agent's process says its main turn is waiting for background work (removed when it stops).
* ``<digest>.release``: the API asks that turn to stop waiting (removed when the turn obeys).

Nothing is written where the display mode is memory-only (in-memory databases and tests).
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path

from agentos.process_identity import process_created, same_process


def _file(conversation_id: str, kind: str) -> Path | None:
    from .background_watchdog import _resolve_modes_file_path

    modes = _resolve_modes_file_path(None)
    if modes is None or not conversation_id:
        return None
    digest = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()[:24]
    return modes.parent / "subagent-bridge" / f"{digest}.{kind}"


def _write(path: Path | None, text: str) -> bool:
    if path is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError:
        return False
    return True


def _remove(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        path.unlink()
    except OSError:
        return False
    return True


@contextmanager
def waiting(conversation_id: str) -> Iterator[None]:
    """Announce, while the block runs, that this process holds the conversation's main turn waiting."""
    path = _file(conversation_id, "wait")
    _write(path, json.dumps({"pid": os.getpid(), "created": process_created(os.getpid())}))
    try:
        yield
    finally:
        _remove(path)


def someone_waits(conversation_id: str) -> bool:
    """Whether a live process announced a wait; a file left by a process that died does not count."""
    path = _file(conversation_id, "wait")
    if path is None:
        return False
    try:
        owner = json.loads(path.read_text(encoding="utf-8"))
        return same_process(int(owner["pid"]), owner["created"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def ask_release(conversation_id: str) -> bool:
    """Ask the waiting turn to go to the background. False when nobody waits, so no stale request is left behind."""
    return someone_waits(conversation_id) and _write(_file(conversation_id, "release"), "1")


def release_asked(conversation_id: str) -> bool:
    path = _file(conversation_id, "release")
    return path is not None and path.is_file()


def take_release(conversation_id: str) -> bool:
    """Consume the request; also used to drop a stale one."""
    return _remove(_file(conversation_id, "release"))
