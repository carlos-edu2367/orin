"""Bounded log rotation and seek-based log readers for launcher child processes.

On Windows, an open file handle held by a child process or by a log follower
blocks file renames with ``PermissionError`` (WinError 32). To keep child logs
bounded safely on all platforms:

* The supervisor owns the log file through :class:`RotatingByteLogWriter`, while
  the child writes only to ``subprocess.PIPE`` drained by :class:`PipeLogPump`.
* Cross-process and in-process writer exclusivity is enforced by an OS file lock
  on ``<log>.lock`` (``msvcrt.locking`` on Windows, ``fcntl.flock`` on POSIX).
  Only the lock holder performs startup recovery and rotation; any concurrent
  writer that cannot acquire the lock operates in append-only mode without
  touching backups or orphan files.
* Each rotation step uses ``os.rename`` to a non-existent destination (never
  overwriting an existing backup) with full reverse-order rollback on failure
  and deterministic startup recovery from mid-rotation crashes.
* Writes follow :class:`logging.handlers.RotatingFileHandler` block semantics:
  when ``current_size > 0`` and ``current_size + len(chunk) > max_bytes``, the
  writer rotates first and then writes the entire chunk intact without slicing.
* :func:`tail_file` reads from the end of the file using ``seek`` so large logs
  are never loaded wholesale into memory.
* :func:`follow_file` never holds a file handle open between polls, so live
  rotation works cleanly on Windows.
"""

from __future__ import annotations

import errno
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO

LOG_MAX_BYTES = 5 * 1024 * 1024
LOG_BACKUP_COUNT = 4
PIPE_READ_CHUNK_BYTES = 8192
FOLLOW_READ_CHUNK_BYTES = 64 * 1024
ROTATION_RETRY_COOLDOWN_SECONDS = 5.0

_LOGGER = logging.getLogger("orin.launcher.log_rotation")
_IN_PROCESS_LOCKS_GUARD = threading.Lock()
_IN_PROCESS_LOCKS: set[str] = set()


@dataclass(frozen=True)
class _DiscardOrphan:
    index: int
    order_key: tuple[int, ...]
    path: Path


def _canonical_path_key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _lock_file_nonblocking(handle: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(handle: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _parse_discard_order_key(rest: str) -> tuple[int, ...] | None:
    """Parse ASCII numeric discard suffix such as ``1`` or legacy ``<pid>-<ts>``."""
    parts = rest.split("-")
    if not parts or any(not (part.isascii() and part.isdigit()) for part in parts):
        return None
    return tuple(int(part) for part in parts)


class RotatingByteLogWriter:
    """Thread-safe raw byte log writer with OS-locked transactional rotation.

    Acquires a non-blocking exclusive OS lock on ``<log>.lock`` for its lifetime.
    When the lock is held, the writer performs deterministic orphan recovery and
    transactional size-based rotation. If another writer already holds the lock,
    this instance logs a single warning and operates in append-only mode without
    performing recovery or rotation.
    """

    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int | None = None,
        backup_count: int | None = None,
    ) -> None:
        self.path = Path(path)
        self._lock_path = self.path.with_name(f"{self.path.name}.lock")
        self.max_bytes = max(1, int(LOG_MAX_BYTES if max_bytes is None else max_bytes))
        self.backup_count = max(0, int(LOG_BACKUP_COUNT if backup_count is None else backup_count))
        self._lock = threading.Lock()
        self._lock_handle: IO[bytes] | None = None
        self._lock_key: str | None = None
        self._has_lock = False
        self._stream: IO[bytes] | None = None
        self._current_size = 0
        self._closed = False
        self._next_rotation_retry_at = 0.0

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._has_lock = self._acquire_lock_locked()
            try:
                if self._has_lock:
                    self._recover_locked()
                    existing_size = self._existing_file_size()
                    self._current_size = existing_size
                    if existing_size >= self.max_bytes and existing_size > 0:
                        self._rotate_locked()
                    else:
                        self._open_stream_locked()
                else:
                    _LOGGER.warning(
                        "Log lock %s is held by another writer; operating in append-only mode without rotation for %s",
                        self._lock_path,
                        self.path,
                    )
            except BaseException:
                self._close_stream_locked()
                self._release_lock_locked()
                raise

    @property
    def has_lock(self) -> bool:
        with self._lock:
            return self._has_lock

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed and self._stream is None and self._lock_handle is None

    def write(self, data: bytes | bytearray | memoryview) -> int:
        if not data:
            return 0
        raw = bytes(data)
        with self._lock:
            if self._closed:
                return 0
            if not self._has_lock:
                return self._append_without_lock_locked(raw)

            can_rotate = time.monotonic() >= self._next_rotation_retry_at
            if self._current_size > 0 and self._current_size + len(raw) > self.max_bytes and can_rotate:
                self._rotate_locked()

            if self._stream is None:
                try:
                    self._open_stream_locked()
                except OSError:
                    return 0
            stream = self._stream
            if stream is None:
                return 0

            written = self._write_all_to_stream(stream, raw)
            self._current_size += written
            return written

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._close_stream_locked()
            self._release_lock_locked()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def __enter__(self) -> RotatingByteLogWriter:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _acquire_lock_locked(self) -> bool:
        key = _canonical_path_key(self._lock_path)
        with _IN_PROCESS_LOCKS_GUARD:
            if key in _IN_PROCESS_LOCKS:
                return False
            _IN_PROCESS_LOCKS.add(key)

        handle: IO[bytes] | None = None
        try:
            handle = open(self._lock_path, "a+b")  # noqa: SIM115 - lifecycle managed by close()
            _lock_file_nonblocking(handle)
        except OSError:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            with _IN_PROCESS_LOCKS_GUARD:
                _IN_PROCESS_LOCKS.discard(key)
            return False

        self._lock_handle = handle
        self._lock_key = key
        return True

    def _release_lock_locked(self) -> None:
        handle, self._lock_handle = self._lock_handle, None
        key, self._lock_key = self._lock_key, None
        self._has_lock = False
        if handle is not None:
            try:
                _unlock_file(handle)
            except OSError:
                pass
            try:
                handle.close()
            except OSError:
                pass
        if key is not None:
            with _IN_PROCESS_LOCKS_GUARD:
                _IN_PROCESS_LOCKS.discard(key)

    @staticmethod
    def _write_all_to_stream(stream: IO[bytes], raw: bytes) -> int:
        view = memoryview(raw)
        written = 0
        try:
            while written < len(view):
                chunk_written = stream.write(view[written:])
                if chunk_written is None or chunk_written <= 0:
                    break
                written += chunk_written
        except OSError:
            pass
        return written

    def _append_without_lock_locked(self, raw: bytes) -> int:
        # Open and close per write so an append-only fallback writer never pins
        # ``self.path`` open across the primary writer's rotations on Windows.
        try:
            with open(self.path, "ab", buffering=0) as stream:
                return self._write_all_to_stream(stream, raw)
        except OSError:
            return 0

    def _backup_path(self, index: int) -> Path:
        return self.path.with_name(f"{self.path.name}.{index}")

    def _existing_file_size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def _open_stream_locked(self) -> None:
        stream = open(self.path, "ab", buffering=0)  # noqa: SIM115 - lifecycle managed by close()
        self._stream = stream
        try:
            self._current_size = os.fstat(stream.fileno()).st_size
        except OSError:
            self._current_size = self._existing_file_size()

    def _close_stream_locked(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass

    @staticmethod
    def _rename_to_nonexistent(src: Path, dst: Path) -> None:
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "Destination already exists", str(dst))
        os.rename(src, dst)

    def _unique_discard_path(self, index: int) -> Path:
        max_counter = 0
        for orphan in self._list_discard_orphans_locked():
            if orphan.index == index and len(orphan.order_key) == 1:
                max_counter = max(max_counter, orphan.order_key[0])
        counter = max_counter + 1
        while True:
            candidate = self.path.with_name(f"{self.path.name}.{index}.discard-{counter}")
            if not os.path.lexists(candidate):
                return candidate
            counter += 1

    def _unique_claim_path(self, src: Path) -> Path:
        counter = 1
        while True:
            candidate = src.with_name(f"{src.name}.claiming-{counter}")
            if not os.path.lexists(candidate):
                return candidate
            counter += 1

    def _list_discard_orphans_locked(self) -> list[_DiscardOrphan]:
        prefix = f"{self.path.name}."
        marker = ".discard-"
        orphans: list[_DiscardOrphan] = []
        try:
            entries = list(self.path.parent.iterdir())
        except OSError:
            return orphans
        for entry in entries:
            name = entry.name
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix) :]
            idx_text, sep, rest = suffix.partition(marker)
            if not sep or not (idx_text.isascii() and idx_text.isdigit()):
                continue
            order_key = _parse_discard_order_key(rest)
            if order_key is None:
                continue
            orphans.append(_DiscardOrphan(int(idx_text), order_key, entry))
        return orphans

    def _has_backup_gap_locked(self) -> bool:
        if self.backup_count <= 1:
            return False
        seen_missing = False
        for index in range(1, self.backup_count + 1):
            if self._backup_path(index).exists():
                if seen_missing:
                    return True
            else:
                seen_missing = True
        return False

    def _backup_chain_is_full_locked(self) -> bool:
        if self.backup_count <= 0:
            return True
        return all(self._backup_path(index).exists() for index in range(1, self.backup_count + 1))

    def _has_rotating_orphan_locked(self) -> bool:
        return os.path.lexists(self.path.with_name(f"{self.path.name}.rotating"))

    def _append_file_and_unlink(self, src: Path, dst: Path) -> bool:
        # Claim ``src`` by renaming it first so an external Windows read lock
        # fails before copying any bytes (avoiding repeated duplication).
        claimed = self._unique_claim_path(src)
        try:
            self._rename_to_nonexistent(src, claimed)
        except OSError:
            return False
        try:
            with open(claimed, "rb") as reader, open(dst, "ab") as writer:
                shutil.copyfileobj(reader, writer)
        except OSError:
            try:
                self._rename_to_nonexistent(claimed, src)
            except OSError:
                pass
            return False
        try:
            claimed.unlink()
        except OSError:
            pass
        return True

    def _recover_rotating_orphan_locked(self) -> None:
        staging = self.path.with_name(f"{self.path.name}.rotating")
        if not staging.exists():
            return

        if not self.path.exists():
            try:
                self._rename_to_nonexistent(staging, self.path)
            except OSError:
                pass
            return

        if self.backup_count == 0:
            try:
                if self._existing_file_size() == 0:
                    self.path.unlink()
                    self._rename_to_nonexistent(staging, self.path)
                else:
                    self._append_file_and_unlink(staging, self.path)
            except OSError:
                pass
            return

        first_backup = self._backup_path(1)
        if not first_backup.exists():
            try:
                self._rename_to_nonexistent(staging, first_backup)
            except OSError:
                pass
            return

        free_index: int | None = None
        for index in range(2, self.backup_count + 1):
            if not self._backup_path(index).exists():
                free_index = index
                break

        if free_index is not None:
            moved: list[tuple[Path, Path]] = []
            try:
                for index in range(free_index - 1, 0, -1):
                    src = self._backup_path(index)
                    if src.exists():
                        dst = self._backup_path(index + 1)
                        self._rename_to_nonexistent(src, dst)
                        moved.append((src, dst))
                self._rename_to_nonexistent(staging, first_backup)
                return
            except OSError:
                for src, dst in reversed(moved):
                    try:
                        self._rename_to_nonexistent(dst, src)
                    except OSError:
                        pass

        self._append_file_and_unlink(staging, first_backup)

    def _compact_backup_gaps_locked(self) -> None:
        if self.backup_count <= 1 or not self._has_backup_gap_locked():
            return
        for target in range(1, self.backup_count):
            dst = self._backup_path(target)
            if dst.exists():
                continue
            source_path: Path | None = None
            for candidate in range(target + 1, self.backup_count + 1):
                candidate_path = self._backup_path(candidate)
                if candidate_path.exists():
                    source_path = candidate_path
                    break
            if source_path is None:
                break
            try:
                self._rename_to_nonexistent(source_path, dst)
            except OSError:
                break

    def _recover_discard_orphans_locked(self) -> None:
        orphans = self._list_discard_orphans_locked()
        if not orphans:
            return

        # Never touch or delete any discard while a backup gap or legacy
        # ``*.rotating`` recovery is still pending.
        if self._has_backup_gap_locked() or self._has_rotating_orphan_locked():
            return

        restored_path: Path | None = None
        if (
            self.backup_count > 0
            and self.path.exists()
            and not self._backup_path(self.backup_count).exists()
            and (self.backup_count == 1 or self._backup_path(self.backup_count - 1).exists())
        ):
            candidates = [orphan for orphan in orphans if orphan.index == self.backup_count]

            def _candidate_key(item: _DiscardOrphan) -> tuple[int, tuple[int, ...], str]:
                try:
                    mtime_ns = item.path.stat().st_mtime_ns
                except OSError:
                    mtime_ns = 0
                return (mtime_ns, item.order_key, item.path.name)

            candidates.sort(key=_candidate_key, reverse=True)
            if candidates:
                # Only attempt to restore the newest candidate; if it is locked
                # externally, preserve it instead of falling back to an older discard.
                newest = candidates[0]
                try:
                    self._rename_to_nonexistent(newest.path, self._backup_path(self.backup_count))
                    restored_path = newest.path
                except OSError:
                    pass

        # Strict deletion rule: a ``*.discard-*`` file may only be unlinked when
        # the backup chain is complete and consistent (no gap, no pending
        # ``*.rotating`` recovery, and all slots .1..N populated when
        # backup_count > 0). Because we hold ``<log>.lock``, no other writer can
        # be mid-rotation. In any doubt, preserve the file.
        if self._has_backup_gap_locked() or self._has_rotating_orphan_locked():
            return
        if self.backup_count > 0 and not self._backup_chain_is_full_locked():
            return

        for orphan in orphans:
            if orphan.path == restored_path:
                continue
            if orphan.index != self.backup_count:
                continue
            try:
                orphan.path.unlink()
            except OSError:
                pass

    def _recover_locked(self) -> None:
        self._recover_rotating_orphan_locked()
        self._compact_backup_gaps_locked()
        self._recover_discard_orphans_locked()

    def _rotate_files_locked(self) -> None:
        self._recover_locked()
        if self._has_backup_gap_locked():
            raise OSError(errno.EBUSY, "Backup chain has unrecovered gap", str(self.path))
        if not self.path.exists():
            return

        if self.backup_count == 0:
            discard_path = self._unique_discard_path(0)
            self._rename_to_nonexistent(self.path, discard_path)
            try:
                discard_path.unlink()
            except OSError:
                pass
            return

        # Transactional, reversible rotation: every step uses os.rename to a
        # destination that does not exist (never overwriting an existing file).
        # Order: .N -> .N.discard-<counter>; .N-1 -> .N; ...; .1 -> .2; active -> .1.
        moved: list[tuple[Path, Path]] = []
        discard_path: Path | None = None
        try:
            oldest = self._backup_path(self.backup_count)
            if oldest.exists():
                discard_path = self._unique_discard_path(self.backup_count)
                self._rename_to_nonexistent(oldest, discard_path)
                moved.append((oldest, discard_path))

            for index in range(self.backup_count - 1, 0, -1):
                src = self._backup_path(index)
                if src.exists():
                    dst = self._backup_path(index + 1)
                    self._rename_to_nonexistent(src, dst)
                    moved.append((src, dst))

            first_backup = self._backup_path(1)
            self._rename_to_nonexistent(self.path, first_backup)
            moved.append((self.path, first_backup))
        except OSError:
            for src, dst in reversed(moved):
                try:
                    self._rename_to_nonexistent(dst, src)
                except OSError:
                    pass
            raise

        if (
            discard_path is not None
            and not self._has_backup_gap_locked()
            and self._backup_chain_is_full_locked()
        ):
            try:
                discard_path.unlink()
            except OSError:
                pass

    def _rotate_locked(self) -> None:
        self._close_stream_locked()
        try:
            self._rotate_files_locked()
            self._current_size = 0
            self._open_stream_locked()
            self._next_rotation_retry_at = 0.0
            return
        except OSError:
            pass

        # Rotation failed (for example, Windows WinError 32 lock on the active
        # log or any backup). All successful renames were rolled back in reverse
        # order; keep appending to the active file without truncating and retry
        # after the cooldown so the child pipe never stalls.
        self._next_rotation_retry_at = time.monotonic() + ROTATION_RETRY_COOLDOWN_SECONDS
        try:
            self._open_stream_locked()
        except OSError:
            self._stream = None


class PipeLogPump:
    """Daemon thread draining a binary pipe into a :class:`RotatingByteLogWriter`."""

    def __init__(self, stream: IO[bytes], writer: RotatingByteLogWriter, *, name: str) -> None:
        self._stream = stream
        self._writer = writer
        self.name = name
        self._thread = threading.Thread(
            target=self._run,
            name=f"orin-log-{name}",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        read1 = getattr(self._stream, "read1", None)
        read_chunk = read1 if callable(read1) else self._stream.read
        try:
            while True:
                try:
                    chunk = read_chunk(PIPE_READ_CHUNK_BYTES)
                except (OSError, ValueError):
                    break
                if not chunk or not isinstance(chunk, (bytes, bytearray, memoryview)):
                    break
                try:
                    self._writer.write(chunk)
                except OSError:
                    # Keep draining the child pipe even if disk writes fail transiently.
                    pass
        finally:
            try:
                self._stream.close()
            except (OSError, ValueError):
                pass
            self._writer.close()

    def join(self, timeout: float = 2.0) -> None:
        self._thread.join(timeout=timeout)

    def is_alive(self) -> bool:
        return self._thread.is_alive()


def tail_file(path: Path, lines: int = 12, *, chunk_size: int = 8192) -> list[str]:
    """Return the last ``lines`` lines of ``path`` by seeking backwards from EOF."""
    target_lines = max(lines, 1)
    block_size = max(1, int(chunk_size))
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            pos = handle.tell()
            if pos <= 0:
                return []

            chunks: list[bytes] = []
            newline_count = 0
            needed_newlines = target_lines + 1
            while pos > 0 and newline_count < needed_newlines:
                read_size = min(block_size, pos)
                pos -= read_size
                handle.seek(pos)
                data = handle.read(read_size)
                chunks.append(data)
                newline_count += data.count(b"\n")
    except OSError:
        return []

    chunks.reverse()
    raw = b"".join(chunks)
    if pos > 0 and newline_count >= needed_newlines:
        first_nl = raw.find(b"\n")
        if first_nl != -1:
            raw = raw[first_nl + 1 :]
    decoded = raw.decode("utf-8", errors="replace").splitlines()
    return decoded[-target_lines:]


def follow_file(
    path: Path,
    on_line: Callable[[str], None],
    *,
    poll_interval: float = 0.3,
    stop_event: threading.Event | None = None,
) -> None:
    """Follow appended lines without holding a file handle open between polls."""
    try:
        initial = os.stat(path)
        current_id: tuple[int, int] | None = (initial.st_dev, initial.st_ino)
        offset = initial.st_size
    except OSError:
        current_id = None
        offset = 0

    read_size = FOLLOW_READ_CHUNK_BYTES

    while stop_event is None or not stop_event.is_set():
        try:
            st = os.stat(path)
        except FileNotFoundError:
            current_id = None
            offset = 0
            read_size = FOLLOW_READ_CHUNK_BYTES
            if _wait_poll(poll_interval, stop_event):
                break
            continue
        except OSError:
            if _wait_poll(poll_interval, stop_event):
                break
            continue

        file_id = (st.st_dev, st.st_ino)
        if current_id is None or file_id != current_id or st.st_size < offset:
            current_id = file_id
            offset = 0
            read_size = FOLLOW_READ_CHUNK_BYTES

        lines_to_emit: list[str] = []
        has_more = False
        if st.st_size > offset:
            try:
                with open(path, "rb") as handle:
                    fst = os.fstat(handle.fileno())
                    opened_id = (fst.st_dev, fst.st_ino)
                    if opened_id != current_id or fst.st_size < offset:
                        current_id = opened_id
                        offset = 0
                        read_size = FOLLOW_READ_CHUNK_BYTES
                    handle.seek(offset)
                    data = handle.read(read_size)
                    has_more = bool(data) and (offset + len(data)) < fst.st_size
                    last_nl = data.rfind(b"\n")
                    if last_nl != -1:
                        complete = data[: last_nl + 1]
                        offset += len(complete)
                        read_size = FOLLOW_READ_CHUNK_BYTES
                        lines_to_emit = complete.decode("utf-8", errors="replace").splitlines()
                    elif has_more:
                        read_size = max(read_size * 2, len(data) + FOLLOW_READ_CHUNK_BYTES)
            except OSError:
                pass

        for line in lines_to_emit:
            on_line(line)

        if has_more:
            continue

        if _wait_poll(poll_interval, stop_event):
            break


def _wait_poll(poll_interval: float, stop_event: threading.Event | None) -> bool:
    if stop_event is not None:
        return stop_event.wait(poll_interval)
    time.sleep(poll_interval)
    return False


__all__ = [
    "FOLLOW_READ_CHUNK_BYTES",
    "LOG_BACKUP_COUNT",
    "LOG_MAX_BYTES",
    "PIPE_READ_CHUNK_BYTES",
    "ROTATION_RETRY_COOLDOWN_SECONDS",
    "PipeLogPump",
    "RotatingByteLogWriter",
    "follow_file",
    "tail_file",
]
