"""Dedicated ASGI listener that marks every incoming connection as a remote boundary."""
from __future__ import annotations

import asyncio
import logging
import socket
import threading
from typing import Any

from .config import RemoteAccessError

_log = logging.getLogger("orin.remote_access.listener")


class RemoteBoundaryApp:
    """ASGI wrapper that tags every HTTP/WebSocket scope as coming from the remote boundary.

    This internal ASGI scope flag cannot be forged by HTTP headers and ensures
    the gateway NEVER applies loopback trust to traffic arriving through the
    Cloudflare tunnel, LAN listener, or reverse proxy.
    """

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") in {"http", "websocket"}:
            tagged = dict(scope)
            tagged["orin_remote_boundary"] = True
            await self._app(tagged, receive, send)
            return
        await self._app(scope, receive, send)


class RemoteAccessServer:
    """Runs an isolated uvicorn listener in a background thread for remote/mobile traffic."""

    def __init__(self, app: Any, *, host: str = "127.0.0.1", port: int = 0) -> None:
        self._app = RemoteBoundaryApp(app)
        self._host = host
        self._requested_port = port
        self._bound_port: int | None = None
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._error: Exception | None = None

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int | None:
        return self._bound_port

    @property
    def is_running(self) -> bool:
        return (
            self._thread is not None
            and self._thread.is_alive()
            and self._server is not None
            and not getattr(self._server, "should_exit", False)
        )

    def start(self, *, timeout: float = 10.0) -> int:
        import uvicorn

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self._host, self._requested_port))
            sock.listen(128)
        except OSError as exc:
            sock.close()
            raise RemoteAccessError(
                f"Não foi possível abrir a porta remota {self._host}:{self._requested_port} ({exc}).",
                code="remote_listener_bind_failed",
            ) from None

        actual_port = int(sock.getsockname()[1])
        self._bound_port = actual_port

        config = uvicorn.Config(
            self._app,
            host=self._host,
            port=actual_port,
            log_level="warning",
            access_log=False,
            lifespan="off",
        )
        server = uvicorn.Server(config)
        # Prevent uvicorn from trying to install POSIX signal handlers from a non-main thread.
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._server = server

        def _serve() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                async def _run() -> None:
                    serve_task = asyncio.create_task(server.serve(sockets=[sock]))
                    while not server.started and not serve_task.done():
                        await asyncio.sleep(0.05)
                    self._ready.set()
                    await serve_task

                loop.run_until_complete(_run())
            except Exception as exc:  # noqa: BLE001
                self._error = exc
                self._ready.set()
                _log.warning("Remote access listener stopped with error: %s", exc)
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
                loop.close()

        self._thread = threading.Thread(
            target=_serve,
            name="orin-remote-access-listener",
            daemon=True,
        )
        self._thread.start()

        if not self._ready.wait(timeout=timeout):
            self.stop()
            raise RemoteAccessError(
                "O servidor de acesso remoto demorou demais para iniciar.",
                code="remote_listener_timeout",
            )
        if self._error is not None:
            err = self._error
            self.stop()
            raise RemoteAccessError(
                f"Falha ao iniciar o servidor de acesso remoto ({err}).",
                code="remote_listener_failed",
            )
        return actual_port

    def stop(self) -> None:
        server = self._server
        if server is not None:
            server.should_exit = True
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5.0)
        self._thread = None
        self._server = None
        self._bound_port = None


__all__ = ["RemoteAccessServer", "RemoteBoundaryApp"]
