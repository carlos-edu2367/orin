"""Local validating HTTP/CONNECT proxy enforcing Browser NetworkPolicy without TOCTOU DNS rebinding (R-67)."""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import threading
from typing import Callable, Iterable
from urllib.parse import urlsplit

from .security import (
    NetworkPolicy,
    NetworkPolicyError,
    browser_interactive_network_policy,
    resolve_and_validate_target,
)

DEFAULT_ORIN_BACKEND_PORT = 49200
DEFAULT_VOICE_SIDECAR_PORT = 20129
_LOGGER = logging.getLogger(__name__)


def default_orin_blocked_loopback_ports(
    *,
    cdp_port: int | None = None,
    proxy_port: int | None = None,
    worker_control_port: int | None = None,
    extra_ports: Iterable[int] = (),
) -> frozenset[int]:
    """Collect every local Orin service port that Chromium must never reach via loopback."""
    ports: set[int] = set()
    for env_name, default_val in (
        ("ORIN_BACKEND_PORT", DEFAULT_ORIN_BACKEND_PORT),
        ("ORIN_VOICE_SIDECAR_PORT", DEFAULT_VOICE_SIDECAR_PORT),
        ("ORIN_WORKER_CONTROL_PORT", None),
    ):
        raw = os.getenv(env_name)
        if raw:
            try:
                parsed = int(raw.strip())
                if 1 <= parsed <= 65535:
                    ports.add(parsed)
                    continue
            except ValueError:
                pass
        if default_val is not None:
            ports.add(default_val)
    for explicit in (cdp_port, proxy_port, worker_control_port, *extra_ports):
        if explicit is not None and 1 <= int(explicit) <= 65535:
            ports.add(int(explicit))
    return frozenset(ports)


def _parse_host_port(authority: str, default_port: int) -> tuple[str, int]:
    raw = authority.strip()
    if not raw:
        raise NetworkPolicyError("scheme or host denied")
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            raise NetworkPolicyError("scheme or host denied")
        host = raw[1:end]
        rest = raw[end + 1 :]
        if rest.startswith(":"):
            port = int(rest[1:])
        elif not rest:
            port = default_port
        else:
            raise NetworkPolicyError("port denied")
        return host, port
    if ":" in raw:
        host, port_s = raw.rsplit(":", 1)
        return host, int(port_s)
    return raw, default_port


class LocalValidatingProxy:
    """Async loopback HTTP + CONNECT proxy validating every destination against ``NetworkPolicy``."""

    def __init__(
        self,
        *,
        blocked_loopback_ports: Iterable[int] = (),
        resolver: Callable[[str], tuple[str, ...]] | None = None,
        proxy_token: str | None = None,
        connect_timeout: float = 10.0,
    ) -> None:
        self._blocked_ports: set[int] = {
            int(p) for p in default_orin_blocked_loopback_ports(extra_ports=blocked_loopback_ports)
        }
        self._resolver = resolver
        self._proxy_token = proxy_token
        self._connect_timeout = float(connect_timeout)
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server: asyncio.AbstractServer | None = None
        self._port: int = 0
        self._ready = threading.Event()
        self._start_error: BaseException | None = None

    @property
    def port(self) -> int:
        return self._port

    @property
    def proxy_url(self) -> str:
        if self._port <= 0:
            raise RuntimeError("LocalValidatingProxy is not running")
        return f"http://127.0.0.1:{self._port}"

    @property
    def blocked_loopback_ports(self) -> frozenset[int]:
        with self._lock:
            return frozenset(self._blocked_ports)

    def add_blocked_loopback_ports(self, *ports: int | None) -> None:
        with self._lock:
            for p in ports:
                if p is not None and 1 <= int(p) <= 65535:
                    self._blocked_ports.add(int(p))

    def _current_policy(self) -> NetworkPolicy:
        blocked = self.blocked_loopback_ports
        if self._resolver is not None:
            return browser_interactive_network_policy(
                blocked_loopback_ports=blocked,
                resolver=self._resolver,
            )
        return browser_interactive_network_policy(blocked_loopback_ports=blocked)

    def _authorized(self, headers: dict[str, str]) -> bool:
        if not self._proxy_token:
            return True
        raw = headers.get("proxy-authorization", "").strip()
        if not raw:
            return False
        if raw.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(raw[6:].strip()).decode("utf-8", errors="ignore")
            except Exception:
                return False
            return decoded == f"orin:{self._proxy_token}" or decoded.endswith(f":{self._proxy_token}")
        if raw.lower().startswith("bearer "):
            return raw[7:].strip() == self._proxy_token
        return False

    def start(self) -> int:
        if self._server is not None and self._port > 0:
            return self._port
        self._ready.clear()
        self._start_error = None

        def _runner() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop = loop
            try:
                server = loop.run_until_complete(
                    asyncio.start_server(self._handle_client, host="127.0.0.1", port=0)
                )
                self._server = server
                sock = server.sockets[0]
                self._port = int(sock.getsockname()[1])
                self.add_blocked_loopback_ports(self._port)
            except BaseException as exc:  # noqa: BLE001
                self._start_error = exc
                self._ready.set()
                loop.close()
                return
            self._ready.set()
            try:
                loop.run_forever()
            finally:
                try:
                    server.close()
                    loop.run_until_complete(server.wait_closed())
                except Exception:
                    pass
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
                loop.close()

        self._thread = threading.Thread(target=_runner, name="orin-browser-proxy", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=5.0)
        if self._start_error is not None:
            raise RuntimeError(f"Failed to start LocalValidatingProxy: {self._start_error}") from self._start_error
        if self._port <= 0:
            raise RuntimeError("LocalValidatingProxy failed to bind a loopback port")
        return self._port

    def stop(self) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            loop.call_soon_threadsafe(loop.stop)
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._server = None
        self._loop = None
        self._thread = None
        self._port = 0

    close = stop

    async def _send_error(self, writer: asyncio.StreamWriter, status: int, reason: str, body: str = "") -> None:
        payload = (body or reason).encode("utf-8", errors="replace")
        extra_hdr = 'Proxy-Authenticate: Basic realm="OrinProxy"\r\n' if status == 407 else ""
        response = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"{extra_hdr}"
            f"Connection: close\r\n\r\n"
        ).encode("ascii") + payload
        try:
            writer.write(response)
            await writer.drain()
        except Exception:
            pass

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except Exception:
            pass
        finally:
            try:
                if writer.can_write_eof():
                    writer.write_eof()
            except Exception:
                pass

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        remote_writer: asyncio.StreamWriter | None = None
        try:
            raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
        except Exception:
            writer.close()
            return

        try:
            head_text = raw_head.decode("latin-1")
            lines = head_text.split("\r\n")
            if not lines or not lines[0]:
                await self._send_error(writer, 400, "Bad Request")
                return
            parts = lines[0].split(" ")
            if len(parts) < 3:
                await self._send_error(writer, 400, "Bad Request")
                return
            method, target, version = parts[0].upper(), parts[1], parts[2]
            raw_headers: list[tuple[str, str]] = []
            header_map: dict[str, str] = {}
            for line in lines[1:]:
                if not line:
                    continue
                if ":" in line:
                    k, v = line.split(":", 1)
                    raw_headers.append((k.strip(), v.strip()))
                    header_map[k.strip().lower()] = v.strip()

            if not self._authorized(header_map):
                await self._send_error(writer, 407, "Proxy Authentication Required")
                return

            policy = self._current_policy()

            if method == "CONNECT":
                try:
                    host, port = _parse_host_port(target, 443)
                    validated_ips = resolve_and_validate_target(host, port, "https", policy)
                except (NetworkPolicyError, ValueError) as exc:
                    await self._send_error(writer, 403, "Forbidden", f"Blocked by Orin browser network policy: {exc}")
                    return

                target_ip = validated_ips[0]
                try:
                    remote_reader, remote_writer = await asyncio.wait_for(
                        asyncio.open_connection(target_ip, port),
                        timeout=self._connect_timeout,
                    )
                except Exception as exc:
                    await self._send_error(writer, 502, "Bad Gateway", f"Upstream connection failed: {exc}")
                    return

                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(
                    self._pipe(reader, remote_writer),
                    self._pipe(remote_reader, writer),
                    return_exceptions=True,
                )
                return

            # Plain HTTP proxy request: target is usually absolute URL http://host:port/path
            parsed = urlsplit(target)
            scheme = parsed.scheme.lower()
            if not scheme:
                host_hdr = header_map.get("host", "")
                if not host_hdr:
                    await self._send_error(writer, 400, "Bad Request", "Missing target host")
                    return
                scheme = "http"
                parsed = urlsplit(f"http://{host_hdr}{target if target.startswith('/') else '/' + target}")

            if scheme in {"file", "data", "javascript"} or not parsed.hostname:
                await self._send_error(writer, 403, "Forbidden", "Blocked scheme or host")
                return

            try:
                port = parsed.port or (443 if scheme == "https" else 80)
                validated_ips = resolve_and_validate_target(parsed.hostname, port, scheme, policy)
            except (NetworkPolicyError, ValueError) as exc:
                await self._send_error(writer, 403, "Forbidden", f"Blocked by Orin browser network policy: {exc}")
                return

            target_ip = validated_ips[0]
            try:
                remote_reader, remote_writer = await asyncio.wait_for(
                    asyncio.open_connection(target_ip, port),
                    timeout=self._connect_timeout,
                )
            except Exception as exc:
                await self._send_error(writer, 502, "Bad Gateway", f"Upstream connection failed: {exc}")
                return

            path_and_query = parsed.path or "/"
            if parsed.query:
                path_and_query = f"{path_and_query}?{parsed.query}"

            filtered_headers = [
                (k, v)
                for k, v in raw_headers
                if k.lower() not in {"proxy-connection", "proxy-authorization"}
            ]
            if not any(k.lower() == "host" for k, _ in filtered_headers):
                host_val = parsed.hostname if parsed.port is None else f"{parsed.hostname}:{parsed.port}"
                filtered_headers.insert(0, ("Host", host_val))
            # Force Connection: close so each request re-validates DNS cleanly without stale keep-alive
            filtered_headers = [(k, v) for k, v in filtered_headers if k.lower() != "connection"]
            filtered_headers.append(("Connection", "close"))

            req_head = (
                f"{method} {path_and_query} {version}\r\n"
                + "".join(f"{k}: {v}\r\n" for k, v in filtered_headers)
                + "\r\n"
            ).encode("latin-1")
            remote_writer.write(req_head)
            content_len = 0
            if "content-length" in header_map:
                try:
                    content_len = max(0, int(header_map["content-length"]))
                except ValueError:
                    content_len = 0
            if content_len > 0:
                body_bytes = await asyncio.wait_for(reader.readexactly(content_len), timeout=30.0)
                remote_writer.write(body_bytes)
            await remote_writer.drain()

            await self._pipe(remote_reader, writer)
        except Exception as exc:  # noqa: BLE001
            _LOGGER.debug("LocalValidatingProxy request error: %s", exc)
            await self._send_error(writer, 502, "Bad Gateway")
        finally:
            if remote_writer is not None:
                try:
                    remote_writer.close()
                except Exception:
                    pass
            try:
                writer.close()
            except Exception:
                pass


__all__ = [
    "DEFAULT_ORIN_BACKEND_PORT",
    "DEFAULT_VOICE_SIDECAR_PORT",
    "LocalValidatingProxy",
    "default_orin_blocked_loopback_ports",
]
