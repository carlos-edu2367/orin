"""In-sandbox loopback TCP -> mounted UDS (or target TCP) forwarder for CLI MCP access (WS1.4).

Usage:
    python3 -m agentos.sandbox.uds_loopback_forwarder --uds /run/orin/mcp.sock --port 0
    python3 -m agentos.sandbox.uds_loopback_forwarder --target-tcp 127.0.0.1:45123 --port 0
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
import signal
import socket
import sys
import threading

from .mcp_bridge import relay_bidirectional


def _parse_tcp_target(raw: str) -> tuple[str, int]:
    cleaned = str(raw or "").strip()
    if ":" not in cleaned:
        raise ValueError(f"expected HOST:PORT for --target-tcp, got {raw!r}")
    host, port_s = cleaned.rsplit(":", 1)
    port = int(port_s)
    if not host or port < 1 or port > 65535:
        raise ValueError(f"invalid --target-tcp endpoint: {raw!r}")
    return host, port


class UdsLoopbackForwarder:
    """Listen on `127.0.0.1:<port>` inside the sandbox and forward exclusively to a single target."""

    def __init__(
        self,
        *,
        uds_path: str | None = None,
        target_tcp: tuple[str, int] | None = None,
        listen_host: str = "127.0.0.1",
        listen_port: int = 0,
        connect_timeout: float = 5.0,
    ) -> None:
        if bool(uds_path) == bool(target_tcp):
            raise ValueError("specify exactly one of uds_path or target_tcp")
        self._uds_path = uds_path
        self._target_tcp = target_tcp
        self._listen_host = listen_host
        self._listen_port = int(listen_port)
        self._connect_timeout = float(connect_timeout)
        self._listener: socket.socket | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._active_sockets: set[socket.socket] = set()
        self._bound_port: int = 0

    @property
    def bound_port(self) -> int:
        return self._bound_port

    def bind(self) -> int:
        if self._listener is not None:
            return self._bound_port
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self._listen_host, self._listen_port))
        sock.listen(32)
        sock.settimeout(0.25)
        self._listener = sock
        self._bound_port = int(sock.getsockname()[1])
        return self._bound_port

    def serve_forever(self) -> None:
        if self._listener is None:
            self.bind()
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
            worker = threading.Thread(target=self._handle_client, args=(client,), daemon=True)
            worker.start()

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

    def _connect_upstream(self) -> socket.socket:
        if self._uds_path is not None:
            if not hasattr(socket, "AF_UNIX"):
                raise OSError("AF_UNIX sockets are not supported on this platform")
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(self._connect_timeout)
            sock.connect(self._uds_path)
            sock.settimeout(None)
            return sock
        assert self._target_tcp is not None
        sock = socket.create_connection(self._target_tcp, timeout=self._connect_timeout)
        sock.settimeout(None)
        return sock

    def _handle_client(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            upstream = self._connect_upstream()
            client.settimeout(None)
            with self._lock:
                self._active_sockets.add(client)
                self._active_sockets.add(upstream)
            relay_bidirectional(client, upstream)
        except OSError:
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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agentos.sandbox.uds_loopback_forwarder",
        description="Forward sandbox loopback TCP connections to the mounted MCP Unix socket.",
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--uds", dest="uds_path", help="Mounted Unix Domain Socket path (e.g. /run/orin/mcp.sock)")
    target.add_argument("--target-tcp", dest="target_tcp", help="Fallback TCP endpoint HOST:PORT (for portable tests)")
    parser.add_argument("--port", type=int, default=0, help="Local loopback port to bind (0 for ephemeral)")
    parser.add_argument("--host", default="127.0.0.1", help="Local loopback host to bind (default: 127.0.0.1)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    target_tcp = _parse_tcp_target(args.target_tcp) if args.target_tcp else None

    forwarder = UdsLoopbackForwarder(
        uds_path=args.uds_path,
        target_tcp=target_tcp,
        listen_host=args.host,
        listen_port=args.port,
    )

    def _handle_signal(_signum: int, _frame: object) -> None:
        forwarder.stop()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except (OSError, ValueError):
                pass

    try:
        port = forwarder.bind()
        sys.stdout.write(f"READY {port}\n")
        sys.stdout.flush()
        forwarder.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        forwarder.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
