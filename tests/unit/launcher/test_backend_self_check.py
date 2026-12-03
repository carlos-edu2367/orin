"""`orin internal-service backend --self-check` must pass without DATABASE_URL (release 0.14).

The updater (``Updater._run_backend_self_check``) and the release smoke (``scripts/smoke_bundle.py``)
both run it with DATABASE_URL removed from the environment. Importing ``agentos.api.asgi`` used to
build the app from the environment and fail with "DATABASE_URL Field required", which would block
the release smoke and every future in-app update.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

SRC = Path(__file__).resolve().parents[3] / "src"


def test_backend_self_check_passes_in_a_fresh_process_without_database_url(tmp_path: Path) -> None:
    stripped = {"DATABASE_URL", "AGENTOS_PROVIDER_ENCRYPTION_KEY", "APP_MASTER_KEY"}
    env = {key: value for key, value in os.environ.items() if key not in stripped}
    env["PYTHONPATH"] = str(SRC)
    env["ORIN_HOME"] = str(tmp_path)
    for name, sub in (
        ("ORIN_DATA_DIR", "data"),
        ("ORIN_CONFIG_DIR", "config"),
        ("ORIN_LOGS_DIR", "logs"),
        ("ORIN_CACHE_DIR", "cache"),
        ("ORIN_RUN_DIR", "run"),
    ):
        env[name] = str(tmp_path / sub)

    done = subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, sys\n"
            "from agentos.launcher.internal import run_backend_self_check\n"
            "code = run_backend_self_check()\n"
            "assert 'DATABASE_URL' not in os.environ, 'self-check leaked DATABASE_URL into the environment'\n"
            "assert 'AGENTOS_PROVIDER_ENCRYPTION_KEY' not in os.environ, (\n"
            "    'self-check leaked AGENTOS_PROVIDER_ENCRYPTION_KEY into the environment'\n"
            ")\n"
            "sys.exit(code)\n",
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    assert "backend self-check ok" in done.stdout
    assert not any(tmp_path.rglob("selfcheck.db")), "self-check must not write into the isolated Orin home"
