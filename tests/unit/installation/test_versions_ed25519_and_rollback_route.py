from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agentos.api import ApiServices, AuthenticatedPrincipal, InMemorySecurityService, create_app
from agentos.api import gateway as gateway_module
from agentos.installation import versions as versions_mod
from agentos.installation.updater import Release, Updater


def test_latest_release_zero_arg_uses_ed25519_updater_and_cache_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    versions_mod.clear_latest_release_cache()
    calls = {"count": 0}

    def _fake_check(self, requested: str = "latest") -> Release:
        calls["count"] += 1
        assert requested == "latest"
        return Release(
            version="0.14.0",
            archive_url="https://releases.orin.test/Orin-0.14.0.zip",
            archive_sha256="a" * 64,
            release_url="https://releases.orin.test/v0.14.0",
        )

    monkeypatch.setattr(Updater, "check", _fake_check)

    # Direct 0-arg call works
    direct = versions_mod._latest_release()
    assert direct == {"version": "0.14.0", "url": "https://releases.orin.test/v0.14.0"}
    assert calls["count"] == 1

    # Cached calls within TTL hit memory cache
    first = versions_mod._cached_latest_release(refresh=False)
    second = versions_mod._cached_latest_release(refresh=False)
    assert first == second == {"version": "0.14.0", "url": "https://releases.orin.test/v0.14.0"}
    assert calls["count"] == 2

    # Explicit refresh=True bypasses TTL cache
    refreshed = versions_mod._cached_latest_release(refresh=True)
    assert refreshed == {"version": "0.14.0", "url": "https://releases.orin.test/v0.14.0"}
    assert calls["count"] == 3


def test_status_refresh_param_and_out_of_process_rollback_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    security = InMemorySecurityService()
    security.add_pat("pat-rb", AuthenticatedPrincipal("u1", "c1", frozenset({"api"})))

    refresh_flags: list[bool] = []

    def _fake_read_status(profile, *, refresh: bool = False):
        refresh_flags.append(refresh)
        return {
            "installation_kind": "installed",
            "current_version": "0.13.8",
            "installed_versions": [],
            "previous_version": "0.13.7",
            "latest_release": None,
            "latest_release_error": None,
            "update_available": False,
            "checked_at": "2026-12-02T00:00:00Z",
        }

    # Build a fake packaged installation root with previous version 0.13.7
    root = tmp_path / "versions"
    (root / "0.13.8" / "resources" / "runtime").mkdir(parents=True)
    (root / "0.13.7" / "resources" / "runtime").mkdir(parents=True)
    (root / "update-state.json").write_text('{"previous": "0.13.7"}', encoding="utf-8")

    fake_profile = SimpleNamespace(
        is_development=False,
        kind="installed",
        version="0.13.8",
        root=root / "0.13.8" / "resources" / "runtime",
        launcher_command=lambda: [str(root / "0.13.8" / "resources" / "runtime" / "orin.exe")],
    )

    monkeypatch.setattr(gateway_module, "runtime_profile", lambda: fake_profile)
    monkeypatch.setattr(gateway_module, "read_installation_status", _fake_read_status)
    monkeypatch.setattr("agentos.installation.versions.installation_root", lambda _p: root)
    monkeypatch.setattr(
        "agentos.installation.orin_paths",
        lambda: SimpleNamespace(data=tmp_path / "data", run=tmp_path / "run"),
    )
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "run").mkdir(parents=True, exist_ok=True)

    spawned: list[list[str]] = []
    monkeypatch.setattr(
        "agentos.launcher.cli._spawn_detached_apply",
        lambda argv, **kw: spawned.append(list(argv)) or True,
    )

    client = TestClient(create_app(ApiServices(security=security)))
    headers = {"Authorization": "Bearer pat-rb", "Idempotency-Key": "rb-k1"}

    # ?refresh=true passes refresh=True; default passes False
    assert client.get("/v1/installation/status", headers=headers).status_code == 200
    assert client.get("/v1/installation/status?refresh=true", headers=headers).status_code == 200
    assert refresh_flags == [False, True]

    # Legacy POST /v1/installation/update is removed (404)
    assert client.post("/v1/installation/update", headers=headers).status_code == 404

    # restore_db=True without confirm_data_loss=True is rejected with 400
    bad = client.post(
        "/v1/installation/rollback",
        headers={"Authorization": "Bearer pat-rb", "Idempotency-Key": "rb-k2"},
        json={"restore_db": True, "confirm_data_loss": False},
    )
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "confirm_data_loss_required"
    assert spawned == []

    # Valid rollback with restore_db=True & confirm_data_loss=True spawns detached process & returns 202
    ok = client.post(
        "/v1/installation/rollback",
        headers={"Authorization": "Bearer pat-rb", "Idempotency-Key": "rb-k3"},
        json={"restore_db": True, "confirm_data_loss": True},
    )
    assert ok.status_code == 202
    data = ok.json()
    assert data["scheduled"] is True
    assert data["target_version"] == "0.13.7"
    assert "--rollback" in spawned[0]
    assert "--restore-db" in spawned[0]
    assert "--yes" in spawned[0]
    assert "--restart" in spawned[0]
    assert "--detach" in spawned[0]


def test_update_apply_route_requires_prepared_release_and_spawns_detached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    security = InMemorySecurityService()
    security.add_pat("pat-apply", AuthenticatedPrincipal("u1", "c1", frozenset({"api"})))

    root = tmp_path / "versions"
    (root / "1.0.0" / "resources" / "runtime").mkdir(parents=True)
    fake_profile = SimpleNamespace(
        is_development=False,
        kind="installed",
        version="1.0.0",
        root=root / "1.0.0" / "resources" / "runtime",
        launcher_command=lambda: [str(root / "1.0.0" / "resources" / "runtime" / "orin.exe")],
    )
    monkeypatch.setattr(gateway_module, "runtime_profile", lambda: fake_profile)
    monkeypatch.setattr("agentos.installation.versions.installation_root", lambda _p: root)
    monkeypatch.setattr(
        "agentos.installation.orin_paths",
        lambda: SimpleNamespace(data=tmp_path / "data", run=tmp_path / "run"),
    )
    (tmp_path / "run").mkdir(parents=True, exist_ok=True)

    spawned: list[list[str]] = []
    monkeypatch.setattr(
        "agentos.launcher.cli._spawn_detached_apply",
        lambda argv, **kw: spawned.append(list(argv)) or True,
    )

    client = TestClient(create_app(ApiServices(security=security)))

    # Without prepared release -> 409
    r_none = client.post(
        "/v1/installation/update/apply",
        headers={"Authorization": "Bearer pat-apply", "Idempotency-Key": "ap-1"},
    )
    assert r_none.status_code == 409
    assert r_none.json()["error"]["code"] == "update_not_prepared"
    assert spawned == []

    # With prepared release -> 202 and detached apply command
    monkeypatch.setattr(
        Updater,
        "prepared_release",
        lambda self: Release(
            version="1.0.1",
            archive_url="https://releases.orin.test/Orin-1.0.1.zip",
            archive_sha256="b" * 64,
        ),
    )
    r_ok = client.post(
        "/v1/installation/update/apply",
        headers={"Authorization": "Bearer pat-apply", "Idempotency-Key": "ap-2"},
    )
    assert r_ok.status_code == 202
    body = r_ok.json()
    assert body["scheduled"] is True
    assert body["target_version"] == "1.0.1"
    assert spawned[0][-4:] == ["update", "--apply", "--restart", "--detach"]
