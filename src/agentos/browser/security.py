from __future__ import annotations

from dataclasses import dataclass
from ipaddress import ip_address
import socket
from typing import Callable
from urllib.parse import urlsplit, urlunsplit

from .models import BrowserOperationContext, BrowserWorkerGrant, GrantCapability


class NetworkPolicyError(ValueError):
    """Categorical rejection raised before an engine connection is attempted."""


def _default_resolver(host: str) -> tuple[str, ...]:
    try:
        ip_address(host)
        return (host,)
    except ValueError:
        try:
            records = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise NetworkPolicyError("destination could not be resolved") from exc
        addresses = tuple(dict.fromkeys(str(record[4][0]) for record in records if record[4]))
        if not addresses:
            raise NetworkPolicyError("destination could not be resolved")
        return addresses


@dataclass(frozen=True, slots=True)
class NetworkPolicy:
    allowed_schemes: tuple[str, ...] = ("https",)
    allowed_hosts: tuple[str, ...] = ()
    allowed_ports: tuple[int, ...] = (443,)
    allow_subresources: bool = False
    # Local development servers are useful only to the isolated rendered
    # browser. Private LAN, link-local and reserved ranges always remain
    # blocked, even when this opt-in is enabled.
    allow_loopback: bool = False
    # Loopback ports belonging to Orin's own internal services (backend, CDP, proxy, voice sidecar, worker control)
    # that must ALWAYS be denied even when allow_loopback=True (R-67).
    blocked_loopback_ports: frozenset[int] = frozenset()
    resolver: Callable[[str], tuple[str, ...]] = _default_resolver


BROWSER_INTERACTIVE_NETWORK_POLICY = NetworkPolicy(
    allowed_schemes=("http", "https"),
    allowed_ports=(),
    allow_loopback=True,
)


def browser_interactive_network_policy(
    *,
    blocked_loopback_ports: frozenset[int] = frozenset(),
    resolver: Callable[[str], tuple[str, ...]] = _default_resolver,
) -> NetworkPolicy:
    """Build the interactive browser NetworkPolicy preserving dev-server loopback while blocking Orin ports."""
    return NetworkPolicy(
        allowed_schemes=("http", "https"),
        allowed_ports=(),
        allow_loopback=True,
        blocked_loopback_ports=frozenset(int(p) for p in blocked_loopback_ports if int(p) > 0),
        resolver=resolver,
    )


def sanitize_url(value: str) -> str:
    """A credential-, query- and fragment-free URL safe to display, log or key a cache by."""
    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.hostname:
        raise NetworkPolicyError("URL is not safe")
    return urlunsplit((parsed.scheme.lower(), parsed.hostname.lower() + (f":{parsed.port}" if parsed.port else ""), parsed.path[:2048] or "/", "", ""))


def navigable_url(value: str) -> str:
    """The URL the engine should actually visit: credentials dropped, query and fragment kept.

    A page identified only by its path (a search result, an item id) is a
    different page from another one at the same path, so navigation must not
    lose the query string the way ``sanitize_url`` intentionally does for
    display and logging.
    """
    parsed = urlsplit(value)
    if not parsed.scheme or not parsed.hostname:
        raise NetworkPolicyError("URL is not safe")
    netloc = parsed.hostname.lower() + (f":{parsed.port}" if parsed.port else "")
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path[:2048] or "/", parsed.query[:2048], parsed.fragment[:2048]))


def validate_url(value: str, policy: NetworkPolicy, *, redirect_count: int = 0) -> str:
    if redirect_count > 0:
        raise NetworkPolicyError("redirect limit must be checked by the caller")
    parsed = urlsplit(value)
    scheme = parsed.scheme.lower()
    if scheme in {"file", "data", "javascript"} or not parsed.hostname:
        raise NetworkPolicyError("scheme or host denied")
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise NetworkPolicyError("port denied") from exc
    scheme_allowed = scheme in tuple(item.lower() for item in policy.allowed_schemes)
    port_allowed = not policy.allowed_ports or port in policy.allowed_ports
    host = parsed.hostname.lower().rstrip(".")
    if policy.allowed_hosts and host not in tuple(item.lower().rstrip(".") for item in policy.allowed_hosts):
        raise NetworkPolicyError("host denied")
    addresses = tuple(policy.resolver(host))
    if not addresses:
        raise NetworkPolicyError("destination could not be resolved")
    resolved_addresses = tuple(ip_address(address) for address in addresses)
    loopback_destination = bool(resolved_addresses) and all(address.is_loopback for address in resolved_addresses)
    # Local development servers overwhelmingly use HTTP and an ephemeral port.
    # This exception is limited to an explicitly enabled, *all-loopback* DNS
    # result; public and private-network destinations keep the normal scheme
    # and port policy.
    if not scheme_allowed and not (policy.allow_loopback and loopback_destination):
        raise NetworkPolicyError("scheme denied")
    if not port_allowed and not (policy.allow_loopback and loopback_destination):
        raise NetworkPolicyError("port denied")
    for resolved in resolved_addresses:
        if resolved.is_loopback and policy.allow_loopback:
            if port in policy.blocked_loopback_ports:
                raise NetworkPolicyError("loopback port denied")
            continue
        if not resolved.is_global:
            raise NetworkPolicyError("destination denied")
    return navigable_url(value)


def resolve_and_validate_target(
    host: str,
    port: int,
    scheme: str,
    policy: NetworkPolicy,
) -> tuple[str, ...]:
    """Resolve DNS once, validate every IP + scheme + port against ``policy``, and return the validated IPs."""
    clean_host = str(host or "").strip().lower().rstrip(".")
    if not clean_host or not isinstance(port, int) or port < 1 or port > 65535:
        raise NetworkPolicyError("scheme or host denied")
    clean_scheme = str(scheme or "http").strip().lower()
    if clean_scheme in {"file", "data", "javascript"}:
        raise NetworkPolicyError("scheme or host denied")
    scheme_allowed = clean_scheme in tuple(item.lower() for item in policy.allowed_schemes)
    port_allowed = not policy.allowed_ports or port in policy.allowed_ports
    if policy.allowed_hosts and clean_host not in tuple(item.lower().rstrip(".") for item in policy.allowed_hosts):
        raise NetworkPolicyError("host denied")
    try:
        literal_ip = ip_address(clean_host)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        resolved_addresses = (literal_ip,)
    else:
        addresses = tuple(policy.resolver(clean_host))
        if not addresses:
            raise NetworkPolicyError("destination could not be resolved")
        resolved_addresses = tuple(ip_address(address) for address in addresses)
    loopback_destination = bool(resolved_addresses) and all(address.is_loopback for address in resolved_addresses)
    if not scheme_allowed and not (policy.allow_loopback and loopback_destination):
        raise NetworkPolicyError("scheme denied")
    if not port_allowed and not (policy.allow_loopback and loopback_destination):
        raise NetworkPolicyError("port denied")
    for resolved in resolved_addresses:
        if resolved.is_loopback and policy.allow_loopback:
            if port in policy.blocked_loopback_ports:
                raise NetworkPolicyError("loopback port denied")
            continue
        if not resolved.is_global:
            raise NetworkPolicyError("destination denied")
    return tuple(str(addr) for addr in resolved_addresses)


def validate_redirect(value: str, policy: NetworkPolicy, previous_url: str, *, redirect_count: int, maximum_redirects: int) -> str:
    if redirect_count > maximum_redirects:
        raise NetworkPolicyError("redirect limit exceeded")
    current = urlsplit(previous_url)
    target = urlsplit(value)
    if not policy.allow_subresources and current.hostname and target.hostname and current.hostname.lower() != target.hostname.lower() and not policy.allowed_hosts:
        raise NetworkPolicyError("origin change denied")
    return validate_url(value, policy)


def validate_grants(grants: tuple[BrowserWorkerGrant, ...], context: BrowserOperationContext, lease_id: str, capability: GrantCapability, *, now) -> BrowserWorkerGrant:
    for grant in grants:
        if grant.context.scope_key() != context.scope_key() or grant.lease_id != lease_id:
            continue
        if now >= grant.expires_at:
            continue
        if capability in grant.capabilities:
            return grant
    raise ValueError("grant denied")


def same_context(left: BrowserOperationContext, right: BrowserOperationContext) -> bool:
    return left.scope_key() == right.scope_key()


__all__ = [
    "BROWSER_INTERACTIVE_NETWORK_POLICY",
    "NetworkPolicy",
    "NetworkPolicyError",
    "browser_interactive_network_policy",
    "navigable_url",
    "resolve_and_validate_target",
    "same_context",
    "sanitize_url",
    "validate_grants",
    "validate_redirect",
    "validate_url",
]
