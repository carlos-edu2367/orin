"""Isolated real backend for theme-editor-real equivalence tests.

Uses a caller-supplied temp directory for ORIN_HOME and SQLite, plus a caller-supplied
ephemeral port and frontend dist directory. Never touches %LOCALAPPDATA%/Orin.
"""

import os
import sys
from pathlib import Path

if len(sys.argv) < 4:
    raise SystemExit("Usage: real-theme-server.py <port> <temp_root> <dist_dir>")

port = int(sys.argv[1])
root = Path(sys.argv[2]).resolve()
dist_dir = Path(sys.argv[3]).resolve()
root.mkdir(parents=True, exist_ok=True)

os.environ["ORIN_HOME"] = str(root / "home")
for key in (
    "ORIN_DATA_DIR",
    "ORIN_CONFIG_DIR",
    "ORIN_LOGS_DIR",
    "ORIN_CACHE_DIR",
    "ORIN_RUN_DIR",
    "AGENTOS_TEST_POSTGRES_DSN",
):
    os.environ.pop(key, None)

os.environ["AGENTOS_ENV"] = "development"
os.environ["ORIN_MODE"] = "local"
os.environ["LOCALHOST_TRUST_ENABLED"] = "true"
os.environ["AGENTOS_PROVIDER_ENCRYPTION_KEY"] = "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="
os.environ["DATABASE_URL"] = f"sqlite:///{(root / 'orin.db').as_posix()}"
os.environ["WEB_DIST_DIR"] = str(dist_dir)
os.environ["ORIN_BACKEND_PORT"] = str(port)

import uvicorn  # noqa: E402

from agentos.installation import reset_cached_paths  # noqa: E402
from agentos.persistence.postgres.migrate import upgrade  # noqa: E402
from agentos.persistence.sqlite import create_local_engine  # noqa: E402

reset_cached_paths()
upgrade(create_local_engine(os.environ["DATABASE_URL"]))
uvicorn.run("agentos.api.asgi:app", host="127.0.0.1", port=port, log_level="warning")
