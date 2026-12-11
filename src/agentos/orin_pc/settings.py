"""Atomic local persistence for Orin PC settings.json and state.json."""
from __future__ import annotations

import json
import os
import secrets
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any

from agentos.installation import orin_paths

from .models import VALID_RESOLUTIONS, OrinPcError, PcSettings


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    data = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    try:
        tmp_path.write_text(data, encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class OrinPcSettingsStore:
    """Atomic reader/writer for ``orin-pc/settings.json``."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else orin_paths().data / "orin-pc" / "settings.json"
        self._lock = RLock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> PcSettings:
        with self._lock:
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return PcSettings()
            except (OSError, json.JSONDecodeError):
                return PcSettings()
            return PcSettings.from_dict(raw if isinstance(raw, dict) else None)

    def save(self, settings: PcSettings) -> PcSettings:
        with self._lock:
            _atomic_write_json(self._path, settings.to_dict())
            return settings

    def update(
        self,
        *,
        resolution: str | None = None,
        context_sharing: bool | None = None,
        keep_running_on_exit: bool | None = None,
        allow_mirrored_networking: bool | None = None,
    ) -> PcSettings:
        with self._lock:
            current = self.load()
            new_resolution = current.resolution
            if resolution is not None:
                if resolution not in VALID_RESOLUTIONS:
                    raise OrinPcError(
                        "invalid_resolution",
                        f"Resolução inválida. Use uma de: {', '.join(VALID_RESOLUTIONS)}.",
                        status_code=400,
                    )
                new_resolution = resolution  # type: ignore[assignment]
            new_context_sharing = current.context_sharing
            if context_sharing is not None:
                if not isinstance(context_sharing, bool):
                    raise OrinPcError("invalid_settings", "context_sharing deve ser booleano.", status_code=400)
                new_context_sharing = context_sharing
            new_keep_running = current.keep_running_on_exit
            if keep_running_on_exit is not None:
                if not isinstance(keep_running_on_exit, bool):
                    raise OrinPcError("invalid_settings", "keep_running_on_exit deve ser booleano.", status_code=400)
                new_keep_running = keep_running_on_exit
            new_allow_mirrored = current.allow_mirrored_networking
            if allow_mirrored_networking is not None:
                if not isinstance(allow_mirrored_networking, bool):
                    raise OrinPcError(
                        "invalid_settings",
                        "allow_mirrored_networking deve ser booleano.",
                        status_code=400,
                    )
                new_allow_mirrored = allow_mirrored_networking
            updated = PcSettings(
                resolution=new_resolution,
                context_sharing=new_context_sharing,
                keep_running_on_exit=new_keep_running,
                allow_mirrored_networking=new_allow_mirrored,
            )
            return self.save(updated)


class OrinPcStateStore:
    """Atomic reader/writer for ``orin-pc/state.json`` shared across processes."""

    def __init__(self, path: str | Path | None = None) -> None:
        self._path = Path(path) if path is not None else orin_paths().data / "orin-pc" / "state.json"
        self._lock = RLock()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> dict[str, Any] | None:
        with self._lock:
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None
            except (OSError, json.JSONDecodeError):
                return None
            if not isinstance(raw, dict):
                return None
            state = raw.get("state")
            if not isinstance(state, str) or not state:
                return None
            geometry = raw.get("geometry")
            if geometry is not None and not isinstance(geometry, str):
                geometry = None
            provision_version = raw.get("provision_version")
            if not isinstance(provision_version, int) or isinstance(provision_version, bool):
                provision_version = None
            updated_at = raw.get("updated_at")
            if not isinstance(updated_at, str) or not updated_at:
                updated_at = None
            return {
                "state": state,
                "updated_at": updated_at,
                "geometry": geometry,
                "provision_version": provision_version,
            }

    def write(
        self,
        *,
        state: str,
        geometry: str | None = None,
        provision_version: int | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": str(state),
            "updated_at": updated_at or datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "geometry": geometry,
            "provision_version": provision_version,
        }
        with self._lock:
            _atomic_write_json(self._path, payload)
            return payload


__all__ = ["OrinPcSettingsStore", "OrinPcStateStore"]
