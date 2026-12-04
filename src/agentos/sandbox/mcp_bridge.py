"""Dedicated per-turn MCP bridge relaying a profile Unix Domain Socket to the host TurnToolServer (WS1.4)."""
from __future__ import annotations

import logging
import os
from pathlib import Path
import socket
import sys
import threading
import uuid

from .layout import SANDBOX_MCP_SOCKET
from .models import SandboxError

_LOGGER = logging.getLogger(__name__)
_BUFFER_SIZE = 65536


def _pump_socket(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            chunk = src.recv(_BUFFER_SIZE)
            if not chunk:
                break
            dst.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def relay_bidirectional(left: socket.socket, right: socket.socket) -> None:
    """Relay bytes in both directions until both halves reach EOF, then close both sockets."""
    t_lr = threading.Thread(target=_pump_socket, args=(left, right), daemon=True)
    t_rl = threading.Thread(target=_pump_socket, args=(right, left), daemon=True)
    t_lr.start()
    t_rl.start()
    t_lr.join()
    t_rl.join()
    for sock in (left, right):
        try:
            sock.close()
        except OSError:
            pass


class SandboxMcpBridge:
    """Relay `<user_run>/mcp-<turn_id>.sock` (0o600) to the host `TurnToolServer` (`127.0.0.1:<host_port>`).

    On platforms where AF_UNIX binding is unavailable or when ``force_tcp=True`` is requested,
    falls back cleanly to an ephemeral loopback TCP listener so unit tests remain portable.
    """

    def __init__(
        self,
        *,
        host_port: int,
        host_addr: str = "127.0.0.1",
        socket_path: Path | None = None,
        user_run_dir: Path | None = None,
        turn_id: str | None = None,
        force_tcp: bool = False,
        connect_timeout: float = 5.0,
    ) -> None:
        if not isinstance(host_port, int) or host_port < 1 or host_port > 65535:
            raise ValueError(f"invalid host_port: {host_port!r}")
        self._host_addr = str(host_addr or "127.0.0.1")
        self._host_port = int(host_port)
        self._force_tcp = bool(force_tcp)
        self._connect_timeout = float(connect_timeout)

        if socket_path is not None:
            self._socket_path: Path | None = Path(socket_path)
        elif user_run_dir is not None:
            safe_turn = "".join(ch for ch in (turn_id or uuid.uuid4().hex[:12]) if ch.isalnum() or ch in ("-", "_"))
            safe_turn = safe_turn or uuid.uuid4().hex[:12]
            self._socket_path = Path(user_run_dir) / f"mcp-{safe_turn}.sock"
        else:
            self._socket_path = None

        self._listener: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active_sockets: set[socket.socket] = set()
        self._uses_uds: bool = False
        self._listen_port: int = 0

    @property
    def uses_uds(self) -> bool:
        return self._uses_uds

    @property
    def socket_path(self) -> Path | None:
        return self._socket_path

    @property
    def listen_port(self) -> int:
        return self._listen_port

    @property
    def target_tcp(self) -> str | None:
        if self._uses_uds or self._listen_port <= 0:
            return None
        return f"127.0.0.1:{self._listen_port}"

    def start(self) -> "SandboxMcpBridge":
        if self._listener is not None:
            return self
        self._stop_event.clear()

        bound_uds = False
        if not self._force_tcp and self._socket_path is not None and hasattr(socket, "AF_UNIX"):
            try:
                self._socket_path.parent.mkdir(parents=True, exist_ok=True)
                self._socket_path.unlink(missing_ok=True)
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.bind(str(self._socket_path))
                if os.name != "nt":
                    os.chmod(self._socket_path, 0o600)
                sock.listen(32)
                sock.settimeout(0.25)
                self._listener = sock
                self._uses_uds = True
                self._listen_port = 0
                bound_uds = True
            except OSError as exc:
                _LOGGER.debug("AF_UNIX bind unavailable (%s); falling back to loopback TCP", exc)
                try:
                    self._socket_path.unlink(missing_ok=True)
                except OSError:
                    pass
                if os.name != "nt":
                    raise SandboxError(f"failed to bind MCP UDS socket {self._socket_path}: {exc}") from exc

        if not bound_uds:
            tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            tcp_sock.bind(("127.0.0.1", 0))
            tcp_sock.listen(32)
            tcp_sock.settimeout(0.25)
            self._listener = tcp_sock
            self._uses_uds = False
            self._listen_port = int(tcp_sock.getsockname()[1])

        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="orin-sandbox-mcp-bridge",
            daemon=True,
        )
        self._accept_thread.start()
        return self

    def stop(self) -> None:
        self._stop_event.set()
        listener = self._listener
        self._listener = None
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass

        with self._lock:
            active = list(self._active_sockets)
            self._active_sockets.clear()
        for sock in active:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass

        if self._accept_thread is not None:
            self._accept_thread.join(timeout=3.0)
            self._accept_thread = None

        if self._socket_path is not None:
            try:
                self._socket_path.unlink(missing_ok=True)
            except OSError:
                pass
        self._listen_port = 0

    def forwarder_argv(
        self,
        *,
        python_bin: str = sys.executable,
        sandbox_port: int = 0,
        sandbox_uds_path: str = SANDBOX_MCP_SOCKET,
    ) -> list[str]:
        """Build the command to launch `uds_loopback_forwarder` inside the sandbox."""
        if self._listener is None:
            raise SandboxError("SandboxMcpBridge must be started before building forwarder_argv")
        if self._uses_uds:
            return [
                python_bin,
                "-m",
                "agentos.sandbox.uds_loopback_forwarder",
                "--uds",
                sandbox_uds_path,
                "--port",
                str(int(sandbox_port)),
            ]
        return [
            python_bin,
            "-m",
            "agentos.sandbox.uds_loopback_forwarder",
            "--target-tcp",
            f"127.0.0.1:{self._listen_port}",
            "--port",
            str(int(sandbox_port)),
        ]

    def __enter__(self) -> "SandboxMcpBridge":
        return self.start()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            listener = self._listener
            if listener is None:
                break
            try:
                client, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            worker = threading.Thread(
                target=self._handle_client,
                args=(client,),
                daemon=True,
            )
            worker.start()

    def _handle_client(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            upstream = socket.create_connection((self._host_addr, self._host_port), timeout=self._connect_timeout)
            upstream.settimeout(None)
            client.settimeout(None)
            with self._lock:
                self._active_sockets.add(client)
                self._active_sockets.add(upstream)
            relay_bidirectional(client, upstream)
        except OSError as exc:
            _LOGGER.debug("SandboxMcpBridge upstream connection failed: %s", exc)
            try:
                client.close()
            except OSError:
                pass
            if upstream is not None:
                try:
                    upstream.close()
                except OSError:
                    pass
        finally:
            with self._lock:
                self._active_sockets.discard(client)
                if upstream is not None:
                    self._active_sockets.discard(upstream)


__all__ = ["SandboxMcpBridge", "relay_bidirectional"]
