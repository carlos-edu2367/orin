"""Anti-SSRF URL validation and real DNS-pinning HTTPS transport for mobile push endpoints."""
from __future__ import annotations

import ipaddress
import socket
import ssl
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from types import TracebackType
from typing import Any
from urllib.parse import urlparse

import httpcore
import httpx
from httpcore._backends.base import SOCKET_OPTION, NetworkBackend, NetworkStream
from httpcore._backends.sync import SyncBackend
from httpx._transports.default import map_httpcore_exceptions

ALLOWED_PUSH_PORTS: frozenset[int] = frozenset({443, 8443})
MAX_PUSH_URL_LENGTH = 2048

ResolverFn = Callable[[str, int, int, int, int, int], list[Any]] | Callable[..., list[Any]]


class PushUrlValidationError(ValueError):
    """Raised when a push endpoint or relay URL fails anti-SSRF validation."""


@dataclass(frozen=True, slots=True)
class ValidatedPushTarget:
    """Validated HTTPS push destination with all resolved IPs verified global/public."""

    url: str
    scheme: str
    host: str
    port: int
    pinned_ip: str
    resolved_ips: tuple[str, ...]


def _is_effective_public_ip(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    if not addr.is_global:
        return False
    if (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    ):
        return False
    return True


def _validate_resolved_ip(raw_ip: str) -> str:
    clean_ip = str(raw_ip or "").strip()
    if not clean_ip or "%" in clean_ip:
        raise PushUrlValidationError(f"push URL resolved to an invalid IP address: {raw_ip!r}")
    try:
        addr = ipaddress.ip_address(clean_ip)
    except ValueError as exc:
        raise PushUrlValidationError(f"push URL resolved to an unparseable IP address: {raw_ip!r}") from exc

    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            effective: ipaddress.IPv4Address | ipaddress.IPv6Address = addr.ipv4_mapped
        else:
            effective = addr
            if addr.sixtofour is not None and not _is_effective_public_ip(addr.sixtofour):
                raise PushUrlValidationError(
                    f"push URL resolved to a non-public 6to4 IP address: {clean_ip}"
                )
            if addr.teredo is not None:
                server_ip, client_ip = addr.teredo
                if not _is_effective_public_ip(server_ip) or not _is_effective_public_ip(client_ip):
                    raise PushUrlValidationError(
                        f"push URL resolved to a non-public Teredo IP address: {clean_ip}"
                    )
    else:
        effective = addr

    if not _is_effective_public_ip(effective):
        raise PushUrlValidationError(
            f"push URL resolved to a non-public IP address: {clean_ip}"
        )
    return str(addr)


def validate_push_url(
    url: str,
    *,
    resolver: Callable[..., list[Any]] | None = None,
) -> ValidatedPushTarget:
    """Validate an HTTPS push URL and verify every resolved A/AAAA record is globally routable."""
    clean = str(url or "").strip()
    if not clean:
        raise PushUrlValidationError("push URL is required")
    if len(clean) > MAX_PUSH_URL_LENGTH:
        raise PushUrlValidationError("push URL exceeds maximum length")
    if any(ord(ch) < 32 or ord(ch) == 127 or ch.isspace() for ch in clean):
        raise PushUrlValidationError("push URL contains invalid whitespace or control characters")

    try:
        parsed = urlparse(clean)
    except ValueError as exc:
        raise PushUrlValidationError("push URL is malformed") from exc

    scheme = (parsed.scheme or "").lower()
    if scheme != "https":
        raise PushUrlValidationError("push URL must use the https:// scheme")

    if parsed.username is not None or parsed.password is not None:
        raise PushUrlValidationError("push URL must not include embedded credentials")

    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise PushUrlValidationError("push URL requires a valid hostname")

    try:
        raw_port = parsed.port
    except ValueError as exc:
        raise PushUrlValidationError("push URL contains an invalid port") from exc

    port = 443 if raw_port is None else int(raw_port)
    if port not in ALLOWED_PUSH_PORTS:
        raise PushUrlValidationError(
            f"push URL port {port} is not allowed (allowed ports: 443, 8443)"
        )

    resolve_fn = resolver or socket.getaddrinfo
    try:
        infos = resolve_fn(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise PushUrlValidationError(f"failed to resolve push host {host!r}: {exc}") from exc

    if not infos:
        raise PushUrlValidationError(f"push host {host!r} did not resolve to any IP addresses")

    resolved_ips: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4] if len(info) >= 5 else None
        if not sockaddr:
            continue
        validated_ip = _validate_resolved_ip(str(sockaddr[0]))
        if validated_ip not in seen:
            seen.add(validated_ip)
            resolved_ips.append(validated_ip)

    if not resolved_ips:
        raise PushUrlValidationError(f"push host {host!r} resolved to no usable IP addresses")

    return ValidatedPushTarget(
        url=clean,
        scheme=scheme,
        host=host,
        port=port,
        pinned_ip=resolved_ips[0],
        resolved_ips=tuple(resolved_ips),
    )


class PinnedSyncBackend(SyncBackend):
    """httpcore sync backend that connects TCP directly to a validated pinned IP.

    ``httpcore.HTTPConnection._connect`` invokes ``connect_tcp(host=origin.host, port=origin.port)``
    and immediately performs ``stream.start_tls(server_hostname=sni_hostname or origin.host)``.
    Overriding ``connect_tcp`` to dial ``self._pinned_ip`` eliminates DNS rebinding TOCTOU while
    preserving SNI, TLS certificate verification, and the original HTTP ``Host`` header.
    """

    def __init__(
        self,
        *,
        pinned_ip: str,
        expected_host: str | None = None,
        expected_port: int | None = None,
    ) -> None:
        self._pinned_ip = _validate_resolved_ip(pinned_ip)
        self._expected_host = expected_host.strip().lower() if expected_host else None
        self._expected_port = int(expected_port) if expected_port is not None else None

    @property
    def pinned_ip(self) -> str:
        return self._pinned_ip

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[SOCKET_OPTION] | None = None,
    ) -> NetworkStream:
        clean_host = str(host or "").strip().lower()
        if self._expected_host is not None and clean_host != self._expected_host:
            raise httpcore.ConnectError(
                f"pinned backend refused unexpected host {host!r} (expected {self._expected_host!r})"
            )
        if self._expected_port is not None and int(port) != self._expected_port:
            raise httpcore.ConnectError(
                f"pinned backend refused unexpected port {port} (expected {self._expected_port})"
            )
        return super().connect_tcp(
            self._pinned_ip,
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )


class _PinnedResponseStream(httpx.SyncByteStream):
    def __init__(self, httpcore_stream: Iterable[bytes]) -> None:
        self._httpcore_stream = httpcore_stream

    def __iter__(self) -> Iterator[bytes]:
        with map_httpcore_exceptions():
            for chunk in self._httpcore_stream:
                yield chunk

    def close(self) -> None:
        close_fn = getattr(self._httpcore_stream, "close", None)
        if callable(close_fn):
            close_fn()


class PinnedHttpsTransport(httpx.BaseTransport):
    """httpx transport wrapping ``httpcore.ConnectionPool`` with ``PinnedSyncBackend``."""

    def __init__(
        self,
        target: ValidatedPushTarget,
        *,
        verify: ssl.SSLContext | str | bool = True,
        http1: bool = True,
        http2: bool = False,
        limits: httpx.Limits | None = None,
        network_backend: NetworkBackend | None = None,
    ) -> None:
        self.target = target
        if isinstance(verify, ssl.SSLContext):
            ssl_context = verify
        elif verify is True:
            ssl_context = ssl.create_default_context()
        elif isinstance(verify, str):
            ssl_context = ssl.create_default_context(cafile=verify)
        else:
            raise ValueError("TLS verification cannot be disabled on PinnedHttpsTransport")

        pool_limits = limits or httpx.Limits(max_connections=4, max_keepalive_connections=2)
        self._backend: NetworkBackend = network_backend or PinnedSyncBackend(
            pinned_ip=target.pinned_ip,
            expected_host=target.host,
            expected_port=target.port,
        )
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            max_connections=pool_limits.max_connections,
            max_keepalive_connections=pool_limits.max_keepalive_connections,
            keepalive_expiry=pool_limits.keepalive_expiry,
            http1=http1,
            http2=http2,
            retries=0,
            network_backend=self._backend,
        )

    @property
    def network_backend(self) -> NetworkBackend:
        return self._backend

    def __enter__(self) -> PinnedHttpsTransport:
        self._pool.__enter__()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> None:
        with map_httpcore_exceptions():
            self._pool.__exit__(exc_type, exc_value, traceback)

    def close(self) -> None:
        with map_httpcore_exceptions():
            self._pool.close()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.scheme.lower() != "https":
            raise PushUrlValidationError("pinned push transport only allows https requests")
        req_host = (request.url.host or "").strip().lower()
        req_port = request.url.port if request.url.port is not None else 443
        if req_host != self.target.host or req_port != self.target.port:
            raise PushUrlValidationError(
                f"pinned push transport refused request to {req_host}:{req_port} "
                f"(pinned to {self.target.host}:{self.target.port})"
            )

        assert isinstance(request.stream, httpx.SyncByteStream)
        core_request = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        with map_httpcore_exceptions():
            core_response = self._pool.handle_request(core_request)

        return httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_PinnedResponseStream(core_response.stream),
            extensions=core_response.extensions,
        )


def build_pinned_push_client(
    target: ValidatedPushTarget,
    *,
    timeout: float = 5.0,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Client:
    """Create a hardened ``httpx.Client`` with DNS pinning, no redirects, and no env proxy trust."""
    return httpx.Client(
        transport=transport or PinnedHttpsTransport(target),
        trust_env=False,
        follow_redirects=False,
        timeout=timeout,
    )


__all__ = [
    "ALLOWED_PUSH_PORTS",
    "MAX_PUSH_URL_LENGTH",
    "PinnedHttpsTransport",
    "PinnedSyncBackend",
    "PushUrlValidationError",
    "ValidatedPushTarget",
    "build_pinned_push_client",
    "validate_push_url",
]
