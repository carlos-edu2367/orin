"""The small, local contract between the Orin supervisor and Electron.

Electron is deliberately a display host, not another process supervisor.  The
launcher writes one complete JSON snapshot atomically whenever startup changes;
the splash reads that snapshot on a short polling interval.  A snapshot is more
robust than a pipe or a localhost server: it survives an Electron restart and
also leaves a useful final error for the user to act on.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from agentos.installation import OrinPaths

StartupState = Literal["pending", "starting", "ready", "error", "stopped"]

# Electron polls the snapshot, and on Windows replacing a file that another
# process has open fails with WinError 5. Retry briefly; if it stays locked the
# next write publishes the newer state anyway.
_REPLACE_ATTEMPTS = 5
_REPLACE_BACKOFF_SECONDS = 0.02

SERVICE_ORDER = (
    "database",
    "migrations",
    "backend",
    "health",
    "ready",
    "worker",
    "scheduler",
    "frontend",
)


@dataclass(slots=True)
class StartupService:
    state: StartupState = "pending"
    detail: str = ""


@dataclass(slots=True)
class StartupSnapshot:
    version: int
    mode: StartupState
    message: str
    updated_at: str
    url: str | None
    logs_dir: str
    shutdown_file: str
    restart_command: list[str]
    services: dict[str, StartupService]
    db_warning: str | None = None


def _detect_db_warning(paths: OrinPaths) -> str | None:
    try:
        from agentos.persistence.db_maintenance import get_db_size_status

        info = get_db_size_status(paths.data / "orin.db")
        if info.get("alert"):
            total_mb = round(int(info.get("total_bytes") or 0) / (1024 * 1024), 1)
            return (
                f"O banco local está usando {total_mb} MB. "
                "Recomendamos compactar em Configurações → Sobre ou rodar 'orin db compact'."
            )
    except Exception:
        return None
    return None


class DesktopStatusWriter:
    """Publish human-safe desktop startup state without touching service logic."""

    filename = "desktop-startup.json"

    def __init__(self, paths: OrinPaths, *, restart_command: tuple[str, ...]) -> None:
        self.path = paths.run / self.filename
        self._snapshot = StartupSnapshot(
            version=1,
            mode="starting",
            message="Preparando seu ambiente",
            updated_at=_now(),
            url=None,
            logs_dir=str(paths.logs),
            shutdown_file=str(paths.stop_request),
            restart_command=list(restart_command),
            services={service: StartupService() for service in SERVICE_ORDER},
            db_warning=_detect_db_warning(paths),
        )
        self._write()

    @property
    def snapshot(self) -> StartupSnapshot:
        return self._snapshot

    def set_url(self, url: str) -> None:
        self._snapshot.url = url
        self._touch()

    def service(self, name: str, state: StartupState, detail: str = "") -> None:
        # Pre-standalone development snapshots used ``docker``. Accept it only
        # while reading/testing old callers; published snapshots expose the
        # accurate local ``database`` stage.
        if name == "docker":
            name = "database"
        if name not in self._snapshot.services:
            raise ValueError(f"unknown desktop startup service: {name}")
        self._snapshot.services[name] = StartupService(state, _brief(detail))
        self._touch()

    def ready(self, url: str) -> None:
        self._snapshot.mode = "ready"
        self._snapshot.message = "Orin está pronto"
        self._snapshot.url = url
        self._touch()

    @classmethod
    def write_ready_snapshot(
        cls,
        paths: OrinPaths,
        *,
        url: str,
        restart_command: tuple[str, ...],
        detail: str = "Servidor Orin já ativo",
    ) -> Path:
        """Publish a fresh ready snapshot for an already-running Orin instance.

        Prevents Electron from reading stale ``stopped``/``starting``/``error``
        snapshots when reopened while the backend is already running.
        """
        writer = cls.__new__(cls)
        writer.path = paths.run / cls.filename
        writer._snapshot = StartupSnapshot(
            version=1,
            mode="ready",
            message="Orin está pronto",
            updated_at=_now(),
            url=url,
            logs_dir=str(paths.logs),
            shutdown_file=str(paths.stop_request),
            restart_command=list(restart_command),
            services={service: StartupService("ready", detail) for service in SERVICE_ORDER},
            db_warning=_detect_db_warning(paths),
        )
        writer._write()
        return writer.path

    def failed(self, service: str, message: str) -> None:
        self.service(service, "error", message)
        self._snapshot.mode = "error"
        self._snapshot.message = _brief(message)
        self._touch()

    def stopped(self, message: str = "A inicialização foi cancelada.") -> None:
        self._snapshot.mode = "stopped"
        self._snapshot.message = message
        self._touch()

    def _touch(self) -> None:
        self._snapshot.updated_at = _now()
        self._write()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(self._snapshot), ensure_ascii=False, indent=2), encoding="utf-8")
        for attempt in range(1, _REPLACE_ATTEMPTS + 1):
            try:
                temporary.replace(self.path)
                return
            except PermissionError:
                # The snapshot is a display aid: a locked file must never abort startup.
                if attempt == _REPLACE_ATTEMPTS:
                    return
                time.sleep(_REPLACE_BACKOFF_SECONDS * attempt)


def _brief(message: str, maximum: int = 500) -> str:
    """Keep a splash useful without leaking a traceback or overwhelming it."""
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    value = " ".join(lines)
    return value[:maximum] + ("…" if len(value) > maximum else "")


def _now() -> str:
    return datetime.now(UTC).isoformat()


__all__ = ["DesktopStatusWriter", "SERVICE_ORDER", "StartupService", "StartupSnapshot", "StartupState"]
