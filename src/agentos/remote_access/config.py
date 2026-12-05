"""Configuration persistence and network helpers for Desktop Remote Access."""
from __future__ import annotations

import json
import os
import socket
from dataclasses import asdict, dataclass
from ipaddress import ip_address
from pathlib import Path
from threading import RLock
from typing import Literal
from urllib.parse import urlsplit

from agentos.accounts.store import normalize_username
from agentos.installation import orin_paths

RemoteAccessMode = Literal["cloudflare", "lan", "custom"]
VALID_MODES: tuple[RemoteAccessMode, ...] = ("cloudflare", "lan", "custom")
DEFAULT_LAN_PORT = 49210
DEFAULT_REMOTE_USERNAME = "local"


class RemoteAccessError(RuntimeError):
    """Domain error surfaced with a clear, user-facing message."""

    def __init__(self, message: str, *, code: str = "remote_access_error") -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def validate_mode(raw: str | None) -> RemoteAccessMode:
    clean = str(raw or "cloudflare").strip().lower()
    if clean not in VALID_MODES:
        raise RemoteAccessError(
            "mode must be one of: cloudflare, lan, custom",
            code="invalid_remote_mode",
        )
    return clean  # type: ignore[return-value]


def validate_port(raw: int | None) -> int:
    if raw is None:
        return DEFAULT_LAN_PORT
    if isinstance(raw, bool) or not isinstance(raw, int) or not (1024 <= raw <= 65535):
        raise RemoteAccessError(
            "lan_port must be an integer between 1024 and 65535",
            code="invalid_remote_port",
        )
    return raw


def validate_custom_url(raw: str | None) -> str:
    clean = str(raw or "").strip().rstrip("/")
    if not clean:
        raise RemoteAccessError(
            "Informe uma URL HTTPS fixa válida (ex.: https://orin.seudominio.com).",
            code="custom_url_required",
        )
    parsed = urlsplit(clean)
    if parsed.scheme.lower() != "https":
        raise RemoteAccessError(
            "A URL fixa precisa usar HTTPS (https://...).",
            code="custom_url_must_be_https",
        )
    if not parsed.hostname or parsed.username is not None or parsed.password is not None:
        raise RemoteAccessError(
            "A URL fixa é inválida.",
            code="invalid_custom_url",
        )
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise RemoteAccessError(
            "Use apenas a origem da URL fixa (sem caminho ou parâmetros, ex.: https://orin.seudominio.com).",
            code="invalid_custom_url",
        )
    host = parsed.hostname.lower()
    port_part = f":{parsed.port}" if parsed.port and parsed.port != 443 else ""
    return f"https://{host}{port_part}"


def detect_lan_ipv4() -> str | None:
    """Detect the host's primary non-loopback LAN IPv4 address without sending packets."""
    candidates: list[str] = []
    for target in (("10.255.255.255", 1), ("192.168.1.1", 80), ("8.8.8.8", 80)):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(0.2)
            sock.connect(target)
            ip = sock.getsockname()[0]
            if ip:
                candidates.append(ip)
        except OSError:
            pass
        finally:
            sock.close()
    try:
        hostname_ip = socket.gethostbyname(socket.gethostname())
        if hostname_ip:
            candidates.append(hostname_ip)
    except OSError:
        pass

    for candidate in candidates:
        try:
            parsed = ip_address(candidate)
        except ValueError:
            continue
        if parsed.version == 4 and not parsed.is_loopback and not parsed.is_link_local and not parsed.is_unspecified:
            return str(parsed)
    return None


@dataclass(frozen=True, slots=True)
class RemoteAccessConfig:
    mode: RemoteAccessMode = "cloudflare"
    lan_port: int = DEFAULT_LAN_PORT
    custom_url: str | None = None
    username: str = DEFAULT_REMOTE_USERNAME
    auto_start: bool = False

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


class RemoteAccessConfigStore:
    """Thread-safe atomic JSON store for non-secret desktop remote access preferences."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else orin_paths().config / "remote-access.json"
        self._lock = RLock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> RemoteAccessConfig:
        with self._lock:
            if not self._path.is_file():
                return RemoteAccessConfig()
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return RemoteAccessConfig()
            if not isinstance(raw, dict):
                return RemoteAccessConfig()
            try:
                mode = validate_mode(raw.get("mode"))
            except RemoteAccessError:
                mode = "cloudflare"
            try:
                lan_port = validate_port(raw.get("lan_port"))
            except RemoteAccessError:
                lan_port = DEFAULT_LAN_PORT
            custom_url: str | None = None
            if raw.get("custom_url"):
                try:
                    custom_url = validate_custom_url(str(raw["custom_url"]))
                except RemoteAccessError:
                    custom_url = None
            username = DEFAULT_REMOTE_USERNAME
            if isinstance(raw.get("username"), str) and raw["username"].strip():
                try:
                    username = normalize_username(raw["username"])
                except Exception:
                    username = DEFAULT_REMOTE_USERNAME
            auto_start = bool(raw.get("auto_start", False))
            return RemoteAccessConfig(
                mode=mode,
                lan_port=lan_port,
                custom_url=custom_url,
                username=username,
                auto_start=auto_start,
            )

    def save(self, config: RemoteAccessConfig) -> RemoteAccessConfig:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(config.as_dict(), indent=2), encoding="utf-8")
            os.replace(tmp, self._path)
            return config


__all__ = [
    "DEFAULT_LAN_PORT",
    "DEFAULT_REMOTE_USERNAME",
    "RemoteAccessConfig",
    "RemoteAccessConfigStore",
    "RemoteAccessError",
    "RemoteAccessMode",
    "VALID_MODES",
    "detect_lan_ipv4",
    "validate_custom_url",
    "validate_mode",
    "validate_port",
]
