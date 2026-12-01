"""Tests for `orin doctor`, diagnostics bundle export and redaction (Onda 2 / R-31)."""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import time
import zipfile

from fastapi.testclient import TestClient
import pytest

from agentos.bootstrap.production import DependencyProbe, ProductionSettings, compose_production_services, create_production_app
from agentos.installation import reset_cached_paths
from agentos.installation.paths import OrinPaths
from agentos.installation.profile import RuntimeProfile
from agentos.launcher import cli, diagnostics
from agentos.launcher.diagnostics import (
    DB_SIZE_WARNING_BYTES,
    collect_diagnostics,
    export_diagnostics_zip,
    redact_diagnostic_text,
)
from agentos.launcher.ui import Console
from agentos.persistence.postgres.schema import metadata
from agentos.persistence.sqlite import create_local_engine


def _paths(tmp_path: Path) -> OrinPaths:
    return OrinPaths(
        tmp_path / "config",
        tmp_path / "data",
        tmp_path / "logs",
        tmp_path / "cache",
        tmp_path / "run",
    ).ensure()


def test_redact_diagnostic_text_masks_secrets_emails_and_user_home_preserving_ids() -> None:
    sample = (
        "turn=turn_abc123 conv=conv_xyz789 uuid=123e4567-e89b-12d3-a456-426614174000 "
        "token=sk-proj-ABCDEF1234567890ABCDEF1234567890 "
        "gh=ghp_1234567890abcdef1234567890abcdef1234 "
        "jwt=eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U "
        "email=carlos.silva@example.com path=C:\\Users\\Carlos\\Documents\\secret.txt"
    )
    redacted = redact_diagnostic_text(sample, user_home=Path("C:/Users/Carlos"))

    assert "turn_abc123" in redacted
    assert "conv_xyz789" in redacted
    assert "123e4567-e89b-12d3-a456-426614174000" in redacted
    assert "sk-proj-" not in redacted
    assert "ghp_123456" not in redacted
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in redacted
    assert "carlos.silva@example.com" not in redacted
    assert "C:\\Users\\Carlos" not in redacted
    assert "<USER_HOME>" in redacted


def test_slow_collector_times_out_within_deadline_and_records_not_collected(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    started = time.monotonic()
    bundle = collect_diagnostics(
        paths,
        deadline_seconds=0.25,
        extra_collectors={
            "slow_probe": lambda: (time.sleep(2.0), {"ok": True})[1],
            "fast_probe": lambda: {"ok": True},
        },
    )
    elapsed = time.monotonic() - started
    assert elapsed < 1.2
    assert bundle["summary"]["sections"]["fast_probe"] == {"ok": True}
    assert any(item["name"] == "slow_probe" and "timeout" in item["reason"] for item in bundle["not_collected"])


def test_export_diagnostics_zip_redacts_logs_warns_large_db_and_excludes_db_and_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    (paths.data / "orin.db").write_bytes(b"SQLite placeholder")
    (paths.data / "orin.db-wal").write_bytes(b"wal")
    (paths.config / "orin.env").write_text("OPENAI_API_KEY=sk-1234567890abcdefghijklmnop\n", encoding="utf-8")
    (paths.logs / "backend.log").write_text(
        "line1 conv_keep999 email=alice@example.com key=sk-ant-api03-SECRETSECRETSECRETSECRET123456\n"
        "line2 path=C:\\Users\\Carlos\\AppData\\Local\\Orin\n",
        encoding="utf-8",
    )
    # B-11: structured JSON with short/plain values under secret keys and env/headers containers
    (paths.run / "desktop-startup.json").write_text(
        json.dumps(
            {
                "mode": "error",
                "api_key": "plain_short_secret_999",
                "token": "short_tok_123",
                "password": "plain_pw_val",
                "authorization": "raw_auth_val",
                "cookie": "sid=plain_cookie_val",
                "env": {"CUSTOM_SECRET": "hunter2_plain", "APP_ENV": "prod_val_hidden"},
                "headers": {"X-Api-Key": "hdr_secret_val", "X-Other": "hdr_other_val"},
                "conversation_id": "conv_keep999",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(diagnostics, "database_total_bytes", lambda _p: DB_SIZE_WARNING_BYTES + 1024)

    out_zip = tmp_path / "out" / "diag.zip"
    zip_path, summary = export_diagnostics_zip(out_zip, paths, RuntimeProfile("installed", tmp_path, "0.14.0", None))

    assert zip_path.is_file()
    assert summary["sections"]["database_stats"]["size_warning"] is True
    assert any("500 MB" in w for w in summary["warnings"])

    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert {"README.txt", "summary.json", "not_collected.txt", "logs/backend.log"} <= names
        assert not any(n.endswith((".db", ".sqlite", "-wal", "-shm", ".env")) for n in names)
        log_text = zf.read("logs/backend.log").decode("utf-8")
        assert "conv_keep999" in log_text
        assert "sk-ant-api03-" not in log_text
        assert "alice@example.com" not in log_text
        assert "C:\\Users\\Carlos" not in log_text
        summary_text = zf.read("summary.json").decode("utf-8")
        for leaked in (
            "plain_short_secret_999",
            "short_tok_123",
            "plain_pw_val",
            "raw_auth_val",
            "plain_cookie_val",
            "hunter2_plain",
            "prod_val_hidden",
            "hdr_secret_val",
            "hdr_other_val",
        ):
            assert leaked not in summary_text, f"{leaked!r} leaked into summary.json"
        assert "conv_keep999" in summary_text


def test_orin_doctor_cli_creates_zip_and_exits_zero(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    profile = RuntimeProfile("installed", tmp_path, "0.14.0", None)
    dest = tmp_path / "doctor.zip"
    parsed = cli.build_parser().parse_args(["doctor", "--output", str(dest), "--timeout", "5"])
    assert parsed.command == "doctor"
    stream = io.StringIO()
    code = cli.command_doctor(paths, profile, Console(stream, colour=False), parsed)
    assert code == 0
    assert dest.is_file()
    assert "Diagnóstico salvo em" in stream.getvalue()


def test_post_installation_diagnostics_returns_zip_and_cleans_temp_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORIN_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("ORIN_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("ORIN_LOGS_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("ORIN_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("ORIN_RUN_DIR", str(tmp_path / "run"))
    reset_cached_paths()

    created_temp_dirs: list[Path] = []
    import tempfile as _tf

    real_mkdtemp = _tf.mkdtemp

    def _spy_mkdtemp(*args, **kwargs):
        d = real_mkdtemp(*args, **kwargs)
        if str(kwargs.get("prefix") or "").startswith("orin-diag-"):
            created_temp_dirs.append(Path(d))
        return d

    monkeypatch.setattr(_tf, "mkdtemp", _spy_mkdtemp)

    db_url = f"sqlite+pysqlite:///{(tmp_path / 'api.db').as_posix()}"
    engine = create_local_engine(db_url)
    try:
        metadata.create_all(engine)
        settings = ProductionSettings(DATABASE_URL=db_url)
        services = compose_production_services(engine, localhost_trust_enabled=True, mode=settings.ORIN_MODE)
        app = create_production_app(settings, services=services, probe=DependencyProbe.from_engine(engine))
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            resp = client.post("/v1/installation/diagnostics", headers={"Accept": "application/zip"})
            assert resp.status_code == 200, resp.text
            assert resp.headers["content-type"] == "application/zip"
            with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                assert "summary.json" in zf.namelist()
        assert len(created_temp_dirs) == 1
        assert not created_temp_dirs[0].exists()
    finally:
        engine.dispose()
        reset_cached_paths()


def test_redact_obj_masks_user_home_in_mapping_keys() -> None:
    from agentos.launcher.diagnostics import _redact_obj

    fake_home = Path("C:/Users/alice")
    out = _redact_obj({r"C:\Users\alice\repo": r"C:\Users\alice\repo\app.py"}, user_home=fake_home)
    assert out == {r"<USER_HOME>\repo": r"<USER_HOME>\repo\app.py"}
