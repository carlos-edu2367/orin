"""Tests for lazy heavy imports and packaging exclusions (Onda 2 / R-40)."""
from __future__ import annotations

from pathlib import Path
import os
import secrets
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]


def _imported_modules_after(
    module_name: str,
    check: tuple[str, ...],
    *,
    env: dict[str, str] | None = None,
) -> list[str]:
    code = (
        "import json, sys\n"
        f"import {module_name}\n"
        f"found = [m for m in {list(check)!r} if m in sys.modules]\n"
        "print(json.dumps(found))\n"
    )
    import json

    out = subprocess.check_output([sys.executable, "-c", code], text=True, env=env)
    return json.loads(out.strip())


def test_api_contracts_and_bootstrap_settings_do_not_pull_fastapi_or_heavy_libs() -> None:
    forbidden = ("fastapi", "agentos.api.gateway", "numpy", "jsonschema", "PIL", "alembic", "mako", "pygments")
    assert _imported_modules_after("agentos.api.contracts", forbidden) == []
    assert _imported_modules_after("agentos.bootstrap.settings", forbidden) == []


def test_workers_chat_does_not_pull_fastapi_gateway_numpy_jsonschema_pil_or_alembic() -> None:
    # Note: httpx==0.28.1 optionally imports pygments._lexers inside its CLI helper when pygments is installed in dev venv;
    # agentos itself must never pull fastapi, gateway, numpy, jsonschema, PIL, alembic or mako on worker startup.
    forbidden = ("fastapi", "agentos.api.gateway", "numpy", "jsonschema", "PIL", "alembic", "mako")
    assert _imported_modules_after("agentos.workers.chat", forbidden) == []


def test_api_asgi_does_not_pull_numpy_jsonschema_pil_or_alembic_at_boot(tmp_path: Path) -> None:
    from agentos.persistence.postgres.schema import metadata
    from agentos.persistence.sqlite import create_local_engine

    db_url = f"sqlite+pysqlite:///{(tmp_path / 'asgi-boot.db').as_posix()}"
    engine = create_local_engine(db_url)
    try:
        metadata.create_all(engine)
    finally:
        engine.dispose()

    forbidden = ("numpy", "jsonschema", "PIL", "alembic", "mako")
    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    env["AGENTOS_PROVIDER_ENCRYPTION_KEY"] = secrets.token_urlsafe(32)
    env.pop("LOCALHOST_TRUST_ENABLED", None)
    env.pop("ORIN_MODE", None)
    assert _imported_modules_after("agentos.api.asgi", forbidden, env=env) == []


def test_lazy_pep562_exports_still_resolve_on_demand() -> None:
    import agentos.api as api_pkg
    import agentos.bootstrap as boot_pkg
    import agentos.fast_json as fj

    assert callable(api_pkg.create_app)
    assert api_pkg.ApiServices is not None
    assert boot_pkg.ProductionSettings is not None
    assert callable(boot_pkg.create_production_app)
    assert fj.OrinORJSONResponse is not None


def test_orin_spec_excludes_tkinter_and_duplicate_public_logo_is_removed() -> None:
    spec_text = (REPO_ROOT / "packaging" / "orin.spec").read_text(encoding="utf-8")
    for token in ("tkinter", "_tkinter", "Tkinter", "tcl", "tk"):
        assert f'"{token}"' in spec_text
    assert not (REPO_ROOT / "frontend" / "public" / "orin-logo.png").exists()
    assert (REPO_ROOT / "frontend" / "src" / "assets" / "orin-logo.png").is_file()
