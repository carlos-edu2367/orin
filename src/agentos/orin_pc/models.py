"""Data models, constants, and typed errors for Orin PC (Windows WSL2 backend)."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

DEFAULT_DISTRO = "orin-pc"
LINUX_USER = "orin"
OPT_DIR = "/opt/orin-pc"
STAGING_DIR = "/opt/orin-pc/staging"
AGENT_BIN = "/opt/orin-pc/bin/orin-pc-agent"
PROVISION_VERSION_FILE = "/opt/orin-pc/PROVISION_VERSION"
OWNER_FILE = "/etc/orin-pc/owner"
RUN_DIR = "/home/orin/.orin-pc/run"
VNC_SOCKET = "/home/orin/.orin-pc/run/vnc.sock"
CDP_SOCKET = "/home/orin/.orin-pc/run/cdp.sock"
DISPLAY = ":1"

PROVISION_VERSION = 1
AGENT_PROTOCOL = 1
MIN_WSL_VERSION: tuple[int, int, int] = (2, 4, 4)
MAX_VIEWERS = 4
DEFAULT_AGENT_TIMEOUT = 15.0

PcResolution = Literal["fit", "1280x720", "1600x900", "1920x1080"]
VALID_RESOLUTIONS: tuple[str, ...] = ("fit", "1280x720", "1600x900", "1920x1080")
FIT_INITIAL_GEOMETRY: tuple[int, int] = (1600, 900)

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128


class PcState(StrEnum):
    NOT_INSTALLED = "not_installed"
    INSTALLING = "installing"
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    UNINSTALLING = "uninstalling"
    ERROR = "error"


class PcUnavailableReason(StrEnum):
    NOT_WINDOWS = "not_windows"
    SERVER_MODE = "server_mode"
    WSL_MISSING = "wsl_missing"
    WSL_OUTDATED = "wsl_outdated"
    WSL_TIMEOUT = "wsl_timeout"
    WSL_UNAVAILABLE = "wsl_unavailable"


class OrinPcError(RuntimeError):
    """Structured error raised by Orin PC operations."""

    def __init__(self, code: str, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class OrinPcWslError(OrinPcError):
    """Error raised when executing or parsing wsl.exe fails."""

    def __init__(self, code: str, message: str, *, status_code: int = 503) -> None:
        super().__init__(code, message, status_code=status_code)


class OrinPcAgentError(OrinPcError):
    """Error returned by or raised while communicating with orin-pc-agent."""

    def __init__(self, code: str, message: str, *, status_code: int = 502) -> None:
        super().__init__(code, message, status_code=status_code)


def validate_password(password: str) -> str:
    """Validate a Linux account password without ever echoing its value."""
    if not isinstance(password, str):
        raise OrinPcError("invalid_password", "A senha informada é inválida.", status_code=400)
    if len(password) < MIN_PASSWORD_LENGTH or len(password) > MAX_PASSWORD_LENGTH:
        raise OrinPcError(
            "invalid_password",
            f"A senha deve ter entre {MIN_PASSWORD_LENGTH} e {MAX_PASSWORD_LENGTH} caracteres.",
            status_code=400,
        )
    if any(ch in password for ch in ("\n", "\r", "\x00")):
        raise OrinPcError(
            "invalid_password",
            "A senha não pode conter quebras de linha ou caracteres nulos.",
            status_code=400,
        )
    return password


def parse_resolution(resolution: str) -> tuple[int, int]:
    """Return (width, height) for a valid resolution setting."""
    if resolution == "fit":
        return FIT_INITIAL_GEOMETRY
    if resolution not in VALID_RESOLUTIONS:
        raise OrinPcError(
            "invalid_resolution",
            f"Resolução inválida. Use uma de: {', '.join(VALID_RESOLUTIONS)}.",
            status_code=400,
        )
    width_str, height_str = resolution.split("x", 1)
    return int(width_str), int(height_str)


@dataclass(frozen=True, slots=True)
class PcSettings:
    resolution: PcResolution = "fit"
    context_sharing: bool = True
    keep_running_on_exit: bool = True
    allow_mirrored_networking: bool = False

    def initial_geometry(self) -> tuple[int, int]:
        return parse_resolution(self.resolution)

    def to_dict(self) -> dict[str, Any]:
        return {
            "resolution": self.resolution,
            "context_sharing": self.context_sharing,
            "keep_running_on_exit": self.keep_running_on_exit,
            "allow_mirrored_networking": self.allow_mirrored_networking,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "PcSettings":
        if not isinstance(raw, dict):
            return cls()
        resolution = raw.get("resolution", "fit")
        if resolution not in VALID_RESOLUTIONS:
            resolution = "fit"
        context_sharing = raw.get("context_sharing", True)
        if not isinstance(context_sharing, bool):
            context_sharing = True
        keep_running_on_exit = raw.get("keep_running_on_exit", True)
        if not isinstance(keep_running_on_exit, bool):
            keep_running_on_exit = True
        allow_mirrored_networking = raw.get("allow_mirrored_networking", False)
        if not isinstance(allow_mirrored_networking, bool):
            allow_mirrored_networking = False
        return cls(
            resolution=resolution,  # type: ignore[arg-type]
            context_sharing=context_sharing,
            keep_running_on_exit=keep_running_on_exit,
            allow_mirrored_networking=allow_mirrored_networking,
        )


@dataclass(frozen=True, slots=True)
class PcInstallProgress:
    progress: float
    phase: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "progress": round(max(0.0, min(1.0, float(self.progress))), 4),
            "phase": self.phase,
            "message": self.message,
        }


@dataclass(frozen=True, slots=True)
class PcErrorInfo:
    code: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message}


@dataclass(frozen=True, slots=True)
class PcSessionInfo:
    geometry: str | None = None
    started_at: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {"geometry": self.geometry, "started_at": self.started_at}


@dataclass(frozen=True, slots=True)
class PcWslInfo:
    version: str | None = None
    networking_mode: str | None = None

    def to_dict(self) -> dict[str, str | None]:
        return {"version": self.version, "networking_mode": self.networking_mode}


@dataclass(frozen=True, slots=True)
class PcStatus:
    available: bool
    unavailable_reason: PcUnavailableReason | None
    state: PcState
    install: PcInstallProgress | None = None
    error: PcErrorInfo | None = None
    provision_version: int | None = None
    expected_provision_version: int = PROVISION_VERSION
    needs_reprovision: bool = False
    needs_restart: bool = False
    settings: PcSettings = field(default_factory=PcSettings)
    session: PcSessionInfo | None = None
    wsl: PcWslInfo | None = None
    viewers: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "unavailable_reason": self.unavailable_reason.value if self.unavailable_reason is not None else None,
            "state": self.state.value,
            "install": self.install.to_dict() if self.install is not None and self.state is PcState.INSTALLING else None,
            "error": self.error.to_dict() if self.error is not None else None,
            "provision_version": self.provision_version,
            "expected_provision_version": self.expected_provision_version,
            "needs_reprovision": self.needs_reprovision,
            "needs_restart": self.needs_restart,
            "settings": self.settings.to_dict(),
            "session": self.session.to_dict() if self.session is not None else None,
            "wsl": self.wsl.to_dict() if self.wsl is not None else None,
            "viewers": self.viewers,
        }


def unavailable_status(reason: PcUnavailableReason) -> dict[str, Any]:
    """Return a canonical PcStatus dict when Orin PC cannot run on this instance."""
    return PcStatus(
        available=False,
        unavailable_reason=reason,
        state=PcState.NOT_INSTALLED,
        install=None,
        error=None,
        provision_version=None,
        expected_provision_version=PROVISION_VERSION,
        needs_reprovision=False,
        needs_restart=False,
        settings=PcSettings(),
        session=None,
        wsl=None,
        viewers=0,
    ).to_dict()


__all__ = [
    "AGENT_BIN",
    "AGENT_PROTOCOL",
    "CDP_SOCKET",
    "DEFAULT_AGENT_TIMEOUT",
    "DEFAULT_DISTRO",
    "DISPLAY",
    "FIT_INITIAL_GEOMETRY",
    "LINUX_USER",
    "MAX_PASSWORD_LENGTH",
    "MAX_VIEWERS",
    "MIN_PASSWORD_LENGTH",
    "MIN_WSL_VERSION",
    "OPT_DIR",
    "OWNER_FILE",
    "OrinPcAgentError",
    "OrinPcError",
    "OrinPcWslError",
    "PROVISION_VERSION",
    "PROVISION_VERSION_FILE",
    "PcErrorInfo",
    "PcInstallProgress",
    "PcResolution",
    "PcSessionInfo",
    "PcSettings",
    "PcState",
    "PcStatus",
    "PcUnavailableReason",
    "PcWslInfo",
    "RUN_DIR",
    "STAGING_DIR",
    "VALID_RESOLUTIONS",
    "VNC_SOCKET",
    "parse_resolution",
    "unavailable_status",
    "validate_password",
]
