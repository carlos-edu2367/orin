"""Unit tests for Orin PC atomic settings.json and state.json persistence."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentos.orin_pc.models import OrinPcError, PcSettings
from agentos.orin_pc.settings import OrinPcSettingsStore, OrinPcStateStore


def test_settings_store_defaults_update_and_atomic_reload(tmp_path: Path) -> None:
    path = tmp_path / "orin-pc" / "settings.json"
    store = OrinPcSettingsStore(path)

    defaults = store.load()
    assert defaults == PcSettings(
        resolution="fit",
        context_sharing=True,
        keep_running_on_exit=True,
        allow_mirrored_networking=False,
    )
    assert defaults.initial_geometry() == (1600, 900)

    updated = store.update(
        resolution="1920x1080",
        keep_running_on_exit=False,
        allow_mirrored_networking=True,
    )
    assert updated.resolution == "1920x1080"
    assert updated.context_sharing is True
    assert updated.keep_running_on_exit is False
    assert updated.allow_mirrored_networking is True
    assert updated.initial_geometry() == (1920, 1080)

    # Reload from disk
    reloaded = OrinPcSettingsStore(path).load()
    assert reloaded == updated
    # No leftover temporary files
    assert list(path.parent.glob("*.tmp")) == []


def test_settings_store_validates_inputs_and_handles_corrupt_json(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = OrinPcSettingsStore(path)

    with pytest.raises(OrinPcError) as exc:
        store.update(resolution="800x600")
    assert exc.value.code == "invalid_resolution"
    assert exc.value.status_code == 400

    path.write_text("{corrupt json", encoding="utf-8")
    assert store.load() == PcSettings()


def test_state_store_write_and_load(tmp_path: Path) -> None:
    path = tmp_path / "orin-pc" / "state.json"
    store = OrinPcStateStore(path)
    assert store.load() is None

    written = store.write(state="running", geometry="1600x900", provision_version=1)
    assert written["state"] == "running"
    assert written["geometry"] == "1600x900"
    assert written["provision_version"] == 1
    assert isinstance(written["updated_at"], str) and written["updated_at"].endswith("Z")

    loaded = store.load()
    assert loaded == written

    raw = json.loads(path.read_text(encoding="utf-8"))
    assert set(raw.keys()) == {"state", "updated_at", "geometry", "provision_version"}
    assert list(path.parent.glob("*.tmp")) == []
