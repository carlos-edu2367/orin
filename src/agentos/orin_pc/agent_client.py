"""Persistent NDJSON RPC client for ``orin-pc-agent serve`` over wsl.exe stdio."""
from __future__ import annotations

import itertools
import json
import logging
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any

from .models import (
    AGENT_BIN,
    DEFAULT_AGENT_TIMEOUT,
    DEFAULT_DISTRO,
    LINUX_USER,
    OrinPcAgentError,
    OrinPcWslError,
)
from .wsl import WslRunner, decode_wsl_output

logger = logging.getLogger(__name__)


@dataclass
class _PendingCall:
    event: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    error: OrinPcAgentError | None = None


class AgentClient:
    """Thread-safe client for the persistent ``orin-pc-agent serve`` process.

    Supports concurrent in-flight requests correlated by ``id`` and automatically
    restarts the underlying process if it exits unexpectedly while open.
    """

    def __init__(
        self,
        runner: WslRunner,
        distro: str = DEFAULT_DISTRO,
        *,
        default_timeout: float = DEFAULT_AGENT_TIMEOUT,
    ) -> None:
        self._runner = runner
        self._distro = distro
        self._default_timeout = float(default_timeout)
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._seq = itertools.count(1)
        self._process: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self._pending: dict[str, _PendingCall] = {}
        self._closed = True

    def is_alive(self) -> bool:
        with self._lock:
            proc = self._process
            return proc is not None and proc.poll() is None

    def connect(self) -> None:
        with self._lock:
            self._closed = False
            self._ensure_process_locked()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            proc = self._process
            self._process = None
            self._fail_all_pending_locked("agent_closed", "A conexão com o agente do Orin PC foi encerrada.")
        self._terminate_process(proc)

    def call(
        self,
        op: str,
        args: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        effective_timeout = self._default_timeout if timeout is None else float(timeout)
        payload_args = dict(args) if args is not None else {}

        for attempt in range(2):
            req_id = f"r{next(self._seq)}"
            pending = _PendingCall()
            with self._lock:
                if self._closed:
                    raise OrinPcAgentError("agent_closed", "O agente do Orin PC não está conectado.")
                proc = self._ensure_process_locked()
                self._pending[req_id] = pending

            frame = (json.dumps({"id": req_id, "op": op, "args": payload_args}, separators=(",", ":")) + "\n").encode(
                "utf-8"
            )
            try:
                with self._write_lock:
                    if proc.stdin is None:
                        raise OSError("agent stdin is unavailable")
                    proc.stdin.write(frame)
                    proc.stdin.flush()
            except OSError:
                with self._lock:
                    self._pending.pop(req_id, None)
                    if self._process is proc:
                        self._process = None
                self._terminate_process(proc)
                if attempt == 0 and not self._closed:
                    continue
                raise OrinPcAgentError(
                    "agent_disconnected",
                    "O processo do agente do Orin PC encerrou inesperadamente.",
                ) from None

            if not pending.event.wait(timeout=effective_timeout):
                with self._lock:
                    self._pending.pop(req_id, None)
                raise OrinPcAgentError(
                    "timeout",
                    f"Tempo esgotado aguardando resposta de '{op}' do agente do Orin PC.",
                    status_code=504,
                )

            if pending.error is not None:
                if attempt == 0 and pending.error.code == "agent_disconnected" and not self._closed:
                    continue
                raise pending.error
            return pending.result if pending.result is not None else {}

        raise OrinPcAgentError("agent_disconnected", "Não foi possível comunicar com o agente do Orin PC.")

    # Typed protocol helpers (Section 3 of the contract)

    def hello(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self.call("hello", {}, timeout=timeout)

    def session_start(self, width: int, height: int, *, timeout: float | None = None) -> dict[str, Any]:
        return self.call("session_start", {"width": int(width), "height": int(height)}, timeout=timeout)

    def session_status(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self.call("session_status", {}, timeout=timeout)

    def session_stop(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self.call("session_stop", {}, timeout=timeout)

    def set_resolution(self, width: int, height: int, *, timeout: float | None = None) -> dict[str, Any]:
        return self.call("set_resolution", {"width": int(width), "height": int(height)}, timeout=timeout)

    def snapshot(self, *, max_chars: int = 6000, timeout: float | None = None) -> dict[str, Any]:
        return self.call("snapshot", {"max_chars": int(max_chars)}, timeout=timeout)

    def screenshot(
        self,
        *,
        fmt: str = "jpeg",
        quality: int = 80,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return self.call("screenshot", {"format": fmt, "quality": int(quality)}, timeout=timeout)

    def read_file(
        self,
        path: str,
        *,
        offset: int = 1,
        limit: int = 400,
        max_bytes: int = 200_000,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return self.call(
            "read_file",
            {"path": path, "offset": int(offset), "limit": int(limit), "max_bytes": int(max_bytes)},
            timeout=timeout,
        )

    def list_dir(
        self,
        path: str,
        *,
        max_entries: int = 200,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return self.call("list_dir", {"path": path, "max_entries": int(max_entries)}, timeout=timeout)

    def terminal_tail(self, *, lines: int = 80, timeout: float | None = None) -> dict[str, Any]:
        return self.call("terminal_tail", {"lines": int(lines)}, timeout=timeout)

    def browser_page(
        self,
        *,
        mode: str = "summary",
        max_chars: int = 8000,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return self.call("browser_page", {"mode": mode, "max_chars": int(max_chars)}, timeout=timeout)

    def health(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self.call("health", {}, timeout=timeout)

    # Internal process management

    def _ensure_process_locked(self) -> subprocess.Popen[bytes]:
        if self._process is not None and self._process.poll() is None:
            return self._process
        try:
            proc = self._runner.spawn(
                ["-d", self._distro, "-u", LINUX_USER, "--exec", "/usr/bin/python3", AGENT_BIN, "serve"],
                stderr=subprocess.DEVNULL,
            )
        except OrinPcWslError as exc:
            raise OrinPcAgentError(exc.code, exc.message, status_code=exc.status_code) from exc
        self._process = proc
        reader = threading.Thread(
            target=self._reader_loop,
            args=(proc,),
            daemon=True,
            name=f"orin-pc-agent-reader-{self._distro}",
        )
        self._reader = reader
        reader.start()
        return proc

    def _reader_loop(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            if proc.stdout is None:
                return
            for raw_line in proc.stdout:
                line = decode_wsl_output(raw_line).strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    logger.debug("orin_pc: ignoring non-JSON line from agent stdout")
                    continue
                if not isinstance(msg, dict):
                    continue
                req_id = msg.get("id")
                if not isinstance(req_id, str):
                    continue
                with self._lock:
                    pending = self._pending.pop(req_id, None)
                if pending is None:
                    continue
                if msg.get("ok") is True:
                    result = msg.get("result")
                    pending.result = result if isinstance(result, dict) else {"value": result}
                else:
                    err = msg.get("error") if isinstance(msg.get("error"), dict) else {}
                    code = str(err.get("code") or "agent_error")
                    message = str(err.get("message") or "Erro retornado pelo agente do Orin PC.")
                    pending.error = OrinPcAgentError(code, message)
                pending.event.set()
        except OSError:
            pass
        finally:
            with self._lock:
                if self._process is proc:
                    self._process = None
                    self._fail_all_pending_locked(
                        "agent_disconnected",
                        "O processo do agente do Orin PC encerrou inesperadamente.",
                    )

    def _fail_all_pending_locked(self, code: str, message: str) -> None:
        pending_items = list(self._pending.values())
        self._pending.clear()
        err = OrinPcAgentError(code, message)
        for item in pending_items:
            item.error = err
            item.event.set()

    @staticmethod
    def _terminate_process(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except OSError:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.kill()
                except OSError:
                    pass


__all__ = ["AgentClient"]
