"""JSON-lines protocol shared by the isolated voice engine workers.

A worker runs inside its own virtual environment (never Orin's), so it may
import only the standard library, numpy and its engine. One request per line
on stdin, one response per line on stdout; everything libraries print goes to
stderr, which the host keeps as the engine log.
"""
from __future__ import annotations

import base64
import inspect
import json
import os
import queue
import sys
import threading
import time
import traceback
from collections import OrderedDict
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

Handler = Callable[[dict[str, Any]], dict[str, Any]]
StreamEmitter = Callable[[dict[str, Any]], None]
StreamHandler = Callable[[dict[str, Any], StreamEmitter], dict[str, Any] | None]
CancelHook = Callable[..., None]


class CancelTracker:
    """Thread-safe cooperative cancellation tracker scoped by session key and epoch."""

    DEFAULT_SESSION_KEY = "default"

    def __init__(self, *, max_sessions: int = 256) -> None:
        self._lock = threading.Lock()
        self._max_sessions = max(1, int(max_sessions))
        self._cancelled: OrderedDict[str, int] = OrderedDict()

    @classmethod
    def _normalize_key(cls, session_key: str | None) -> str:
        cleaned = str(session_key or "").strip()
        return cleaned or cls.DEFAULT_SESSION_KEY

    def cancel(self, epoch: int, session_key: str = DEFAULT_SESSION_KEY) -> None:
        epoch_int = int(epoch)
        key = self._normalize_key(session_key)
        with self._lock:
            prev = self._cancelled.get(key, -1)
            self._cancelled[key] = max(prev, epoch_int)
            self._cancelled.move_to_end(key)
            while len(self._cancelled) > self._max_sessions:
                self._cancelled.popitem(last=False)

    def is_cancelled(self, epoch: int | None, session_key: str = DEFAULT_SESSION_KEY) -> bool:
        if epoch is None:
            return False
        epoch_int = int(epoch)
        if epoch_int < 0:
            return False
        key = self._normalize_key(session_key)
        with self._lock:
            cancelled = self._cancelled.get(key, -1)
            if key in self._cancelled:
                self._cancelled.move_to_end(key)
            return cancelled >= epoch_int

    @property
    def cancelled_epoch(self) -> int:
        with self._lock:
            return self._cancelled.get(self.DEFAULT_SESSION_KEY, -1)

_HostPath = type(Path())
_WINDOWS_DLL_DIR_HANDLES: list[Any] = []


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def expose_windows_dll_directories() -> list[str]:
    """Register venv, base Python, and native wheel DLL directories on Windows.

    Handles returned by ``os.add_dll_directory`` are kept in ``_WINDOWS_DLL_DIR_HANDLES``
    so garbage collection never revokes the registered search paths.
    """
    if os.name != "nt":
        return []
    candidates: list[Path] = [
        _HostPath(sys.prefix),
        _HostPath(sys.prefix) / "Scripts",
        _HostPath(sys.prefix) / "Library" / "bin",
        _HostPath(sys.base_prefix),
        _HostPath(sys.base_prefix) / "DLLs",
    ]
    for entry in list(sys.path):
        if not entry:
            continue
        site = _HostPath(entry)
        nvidia = site / "nvidia"
        if _safe_is_dir(nvidia):
            candidates.extend(nvidia.glob("*/bin"))
            candidates.extend(nvidia.glob("*/lib"))
        for sub in (
            site / "torch" / "lib",
            site / "ctranslate2",
            site / "onnxruntime" / "capi",
            site / "espeakng_loader",
        ):
            if _safe_is_dir(sub):
                candidates.append(sub)

    exposed: list[str] = []
    seen: set[str] = set()
    add_dll_dir = getattr(os, "add_dll_directory", None)
    for d in candidates:
        dir_str = str(d)
        if dir_str in seen or not _safe_is_dir(d):
            continue
        seen.add(dir_str)
        if add_dll_dir is not None:
            try:
                handle = add_dll_dir(dir_str)
                if handle is not None:
                    _WINDOWS_DLL_DIR_HANDLES.append(handle)
            except OSError:
                pass
        current_path = os.environ.get("PATH", "")
        path_parts = current_path.split(os.pathsep) if current_path else []
        if dir_str not in path_parts:
            os.environ["PATH"] = f"{dir_str}{os.pathsep}{current_path}" if current_path else dir_str
        exposed.append(dir_str)
    return exposed


expose_windows_dll_directories()


def pcm16_base64(samples: Any) -> str:
    import numpy as np

    raw = np.asarray(samples)
    if raw.dtype == np.int16:
        audio = raw.astype(np.float32) / 32768.0
    else:
        audio = raw.astype(np.float32, copy=False)
    audio = np.nan_to_num(audio.reshape(-1), nan=0.0, posinf=1.0, neginf=-1.0)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767.0).astype("<i2")
    return base64.b64encode(pcm.tobytes()).decode("ascii")


def pcm16_from_base64(data: str) -> Any:
    import numpy as np

    raw = base64.b64decode(data or "")
    if len(raw) % 2:
        raw = raw[:-1]
    return np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0


def _iter_stdin_lines() -> Iterator[str]:
    """Yield UTF-8 lines from ``sys.stdin`` without holding Windows UCRT pipe locks.

    On Windows, a background thread blocked inside ``ReadFile`` on stdin (fd 0)
    holds UCRT's per-file lock, which deadlocks with native DLL initialization
    (such as OpenBLAS/NumPy ``DllMain``) on the main thread. Polling the pipe
    with ``PeekNamedPipe`` ensures ``os.read`` is only called when bytes are
    already buffered, keeping cancellation latency ~5 ms with zero deadlocks.
    """
    pending_prefix = ""
    if os.name == "nt":
        buf = bytearray()
        try:
            import ctypes
            import msvcrt
            from ctypes import wintypes

            fd = sys.stdin.fileno()
            handle = msvcrt.get_osfhandle(fd)
            kernel32 = ctypes.windll.kernel32
            kernel32.GetFileType.argtypes = [wintypes.HANDLE]
            kernel32.GetFileType.restype = wintypes.DWORD
            file_type_pipe = 0x0003
            if kernel32.GetFileType(handle) == file_type_pipe:
                kernel32.PeekNamedPipe.argtypes = [
                    wintypes.HANDLE,
                    ctypes.c_void_p,
                    wintypes.DWORD,
                    ctypes.c_void_p,
                    ctypes.POINTER(wintypes.DWORD),
                    ctypes.c_void_p,
                ]
                kernel32.PeekNamedPipe.restype = wintypes.BOOL
                avail = wintypes.DWORD(0)
                search_from = 0
                while True:
                    ok = kernel32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None)
                    if not ok:
                        break
                    if avail.value > 0:
                        chunk = os.read(fd, int(avail.value))
                        if not chunk:
                            break
                        buf.extend(chunk)
                        while True:
                            nl_idx = buf.find(b"\n", search_from)
                            if nl_idx < 0:
                                search_from = len(buf)
                                break
                            raw_line = bytes(buf[:nl_idx])
                            del buf[: nl_idx + 1]
                            search_from = 0
                            yield raw_line.decode("utf-8", errors="replace")
                    else:
                        time.sleep(0.005)
                if buf:
                    yield bytes(buf).decode("utf-8", errors="replace")
                return
        except Exception:  # noqa: BLE001 - StringIO, redirected files, or mocked stdin
            if buf:
                pending_prefix = bytes(buf).decode("utf-8", errors="replace")

    if pending_prefix:
        first = True
        for line in sys.stdin:
            if first:
                first = False
                yield pending_prefix + line
            else:
                yield line
        if first:
            yield pending_prefix
    else:
        yield from sys.stdin


def serve(
    handlers: dict[str, Handler],
    *,
    stream_handlers: dict[str, StreamHandler] | None = None,
    cancel_hook: CancelHook | None = None,
) -> None:
    expose_windows_dll_directories()
    out = sys.stdout
    sys.stdout = sys.stderr
    out_lock = threading.Lock()
    all_handlers: dict[str, Handler] = {"ping": lambda _req: {"pong": True}, **handlers}
    all_stream_handlers: dict[str, StreamHandler] = dict(stream_handlers or {})

    def _emit_json(payload: dict[str, Any]) -> None:
        line_out = json.dumps(payload) + "\n"
        with out_lock:
            out.write(line_out)
            out.flush()

    def _dispatch_request(request: dict[str, Any]) -> None:
        request_id = request.get("id")
        op = str(request.get("op") or "")
        if op in all_stream_handlers:
            stream_handler = all_stream_handlers[op]

            def _emit_chunk(chunk: dict[str, Any]) -> None:
                _emit_json({"id": request_id, "ok": True, "stream": True, "chunk": chunk})

            try:
                result = stream_handler(request, _emit_chunk)
                final_frame: dict[str, Any] = {"id": request_id, "ok": True, "done": True}
                if isinstance(result, dict):
                    final_frame.update(result)
                _emit_json(final_frame)
            except Exception as exc:  # noqa: BLE001 - every failure is reported to the host
                traceback.print_exc()
                _emit_json(
                    {
                        "id": request_id,
                        "ok": False,
                        "done": True,
                        "error": f"{type(exc).__name__}: {exc}"[:600],
                    }
                )
            return

        try:
            handler = all_handlers.get(op)
            if handler is None:
                raise ValueError(f"unknown op {request.get('op')!r}")
            response = {"id": request_id, "ok": True, **handler(request)}
        except Exception as exc:  # noqa: BLE001 - every failure is reported to the host
            traceback.print_exc()
            response = {"id": request_id, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]}
        _emit_json(response)

    _emit_json({"ready": True})

    # Fast synchronous path for legacy workers without streaming or cancel hooks.
    if not all_stream_handlers and cancel_hook is None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                request = json.loads(line)
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                _emit_json({"id": None, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]})
                continue
            _dispatch_request(request)
        return

    # Read stdin on a dedicated daemon thread so `cancel` frames are processed
    # immediately without blocking, while handlers always execute on the main
    # thread (required for safe native/OpenBLAS/CUDA/MLX library initialization).
    work_queue: queue.Queue[dict[str, Any] | None] = queue.Queue()
    cancel_accepts_session_key = False
    if cancel_hook is not None:
        try:
            sig = inspect.signature(cancel_hook)
            params = list(sig.parameters.values())
            cancel_accepts_session_key = (
                any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params)
                or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
                or len(params) >= 2
                or "session_key" in sig.parameters
            )
        except (TypeError, ValueError):
            cancel_accepts_session_key = False

    def _stdin_loop() -> None:
        try:
            for line in _iter_stdin_lines():
                line = line.strip()
                if not line:
                    continue
                try:
                    request = json.loads(line)
                except Exception as exc:  # noqa: BLE001
                    traceback.print_exc()
                    _emit_json({"id": None, "ok": False, "error": f"{type(exc).__name__}: {exc}"[:600]})
                    continue

                if str(request.get("op") or "") == "cancel":
                    epoch = int(request.get("epoch") or 0)
                    session_key = str(request.get("session_key") or CancelTracker.DEFAULT_SESSION_KEY)
                    if cancel_hook is not None:
                        try:
                            if cancel_accepts_session_key:
                                cancel_hook(epoch, session_key)
                            else:
                                cancel_hook(epoch)
                        except Exception:  # noqa: BLE001
                            traceback.print_exc()
                    if request.get("id") is not None:
                        _emit_json(
                            {
                                "id": request.get("id"),
                                "ok": True,
                                "cancelled_epoch": epoch,
                                "session_key": session_key,
                            }
                        )
                    continue

                work_queue.put(request)
        finally:
            work_queue.put(None)

    reader_thread = threading.Thread(target=_stdin_loop, name="orin-voice-worker-stdin", daemon=True)
    reader_thread.start()
    try:
        while True:
            item = work_queue.get()
            if item is None:
                return
            _dispatch_request(item)
    finally:
        reader_thread.join(timeout=2.0)
