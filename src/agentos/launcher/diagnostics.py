"""Parallel, deadline-bounded, redacted diagnostics collector for ``orin doctor`` and export (Onda 2 / R-31)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import time
from typing import Any, Callable, Mapping
import zipfile

from agentos.installation.paths import OrinPaths
from agentos.installation.profile import RuntimeProfile
from agentos.redaction import redact_text, redact_value

from .db_backup import current_alembic_revision, database_total_bytes
from .log_rotation import tail_file
from .probes import http_probe, readyz_probe

DIAGNOSTICS_DEADLINE_SECONDS = 20.0
DIAGNOSTICS_LOG_TAIL_LINES = 500
DB_SIZE_WARNING_BYTES = 500 * 1024 * 1024  # 500 MB (D-02)

_WINDOWS_USER_HOME_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"'<>|]+")
_POSIX_USER_HOME_RE = re.compile(r"/(?:home|Users)/[^/\s\"'<>|]+")
_FORBIDDEN_ARCHIVE_SUFFIXES = (".db", ".sqlite", ".sqlite3", "-wal", "-shm", ".env")


def _mask_user_home_in_text(text: str, *, user_home: Path | None = None) -> str:
    value = str(text or "")
    if not value:
        return ""
    homes: list[str] = []
    if user_home is not None:
        homes.append(str(user_home))
    try:
        homes.append(str(Path.home()))
    except Exception:
        pass
    for home in homes:
        clean = home.rstrip("/\\")
        if len(clean) >= 4:
            value = value.replace(clean, "<USER_HOME>")
            value = value.replace(clean.replace("\\", "/"), "<USER_HOME>")
    value = _WINDOWS_USER_HOME_RE.sub("<USER_HOME>", value)
    value = _POSIX_USER_HOME_RE.sub("<USER_HOME>", value)
    return value


def redact_diagnostic_text(text: str, *, user_home: Path | None = None) -> str:
    """Redact secrets and user home paths while preserving correlation IDs (UUID, conv_*, turn_*)."""
    if not text:
        return ""
    value = redact_text(str(text), keep_ids=True, mask_emails=True)
    return _mask_user_home_in_text(value, user_home=user_home)


def _mask_homes_in_obj(obj: Any, *, user_home: Path | None = None) -> Any:
    if isinstance(obj, str):
        return _mask_user_home_in_text(obj, user_home=user_home)
    if isinstance(obj, Mapping):
        return {
            _mask_user_home_in_text(str(k), user_home=user_home): _mask_homes_in_obj(v, user_home=user_home)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_mask_homes_in_obj(item, user_home=user_home) for item in obj]
    if isinstance(obj, tuple):
        return [_mask_homes_in_obj(item, user_home=user_home) for item in obj]
    return obj


def _redact_obj(obj: Any, *, user_home: Path | None = None) -> Any:
    """Redact structured diagnostic payloads via unified redaction (secret keys + env/headers containers) and mask home paths (B-11)."""
    redacted = redact_value(obj, keep_ids=True, mask_emails=True)
    return _mask_homes_in_obj(redacted, user_home=user_home)


def _collect_system_info(paths: OrinPaths, profile: RuntimeProfile | None) -> dict[str, Any]:
    disk_free = None
    disk_total = None
    try:
        usage = shutil.disk_usage(paths.data if paths.data.exists() else Path.cwd())
        disk_free = usage.free
        disk_total = usage.total
    except OSError:
        pass
    return {
        "collected_at": datetime.now(UTC).isoformat(),
        "version": profile.version if profile is not None else None,
        "installation_kind": profile.kind if profile is not None else None,
        "platform": platform.platform(),
        "python_version": sys.version.split()[0],
        "disk_free_bytes": disk_free,
        "disk_total_bytes": disk_total,
    }


def _collect_database_stats(paths: OrinPaths) -> dict[str, Any]:
    db_path = paths.data / "orin.db"
    if not db_path.is_file():
        return {
            "exists": False,
            "total_bytes": 0,
            "alembic_revision": None,
            "size_warning": False,
            "warnings": [],
        }
    total_bytes = database_total_bytes(db_path)
    rev = current_alembic_revision(db_path)
    warning = total_bytes >= DB_SIZE_WARNING_BYTES
    warnings: list[str] = []
    if warning:
        mb = total_bytes / (1024 * 1024)
        warnings.append(
            f"O banco SQLite local (orin.db + WAL/SHM) está com {mb:.1f} MB (>= 500 MB). "
            "Considere verificar o espaço em disco antes de atualizar."
        )
    return {
        "exists": True,
        "total_bytes": total_bytes,
        "alembic_revision": rev,
        "size_warning": warning,
        "warnings": warnings,
    }


def _collect_heartbeats(paths: OrinPaths) -> dict[str, Any]:
    db_path = paths.data / "orin.db"
    if not db_path.is_file():
        return {"components": {}}
    import sqlite3

    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    components: dict[str, str] = {}
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        try:
            rows = conn.execute("SELECT component, updated_at FROM runtime_heartbeats").fetchall()
            for comp, updated in rows:
                components[str(comp)] = str(updated)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return {"components": {}, "error": str(exc)}
    return {"components": components}


def _collect_desktop_status(paths: OrinPaths) -> dict[str, Any]:
    status_path = paths.run / "desktop-startup.json"
    if not status_path.is_file():
        return {"present": False}
    try:
        parsed = json.loads(status_path.read_text(encoding="utf-8"))
        return {"present": True, "status": parsed if isinstance(parsed, dict) else {}}
    except (OSError, ValueError) as exc:
        return {"present": True, "error": str(exc)}


def _collect_health_probes(base_url: str | None) -> dict[str, Any]:
    if not base_url:
        return {"skipped": "backend url unknown"}
    hz = http_probe(f"{base_url.rstrip('/')}/healthz", timeout=2.0)
    rz = readyz_probe(base_url, timeout=2.0)
    return {
        "healthz": {"ready": hz.ready, "detail": hz.detail},
        "readyz": {"ready": rz.ready, "detail": rz.detail},
    }


def _collect_logs(paths: OrinPaths, *, user_home: Path | None = None) -> dict[str, str]:
    result: dict[str, str] = {}
    if not paths.logs.is_dir():
        return result
    for entry in sorted(paths.logs.iterdir(), key=lambda p: p.name):
        if not entry.is_file() or not entry.name.endswith(".log"):
            continue
        try:
            lines = tail_file(entry, lines=DIAGNOSTICS_LOG_TAIL_LINES)
            result[entry.name] = redact_diagnostic_text("\n".join(lines), user_home=user_home)
        except OSError:
            continue
    return result


def collect_diagnostics(
    paths: OrinPaths,
    profile: RuntimeProfile | None = None,
    *,
    base_url: str | None = None,
    deadline_seconds: float = DIAGNOSTICS_DEADLINE_SECONDS,
    user_home: Path | None = None,
    extra_collectors: Mapping[str, Callable[[], Any]] | None = None,
) -> dict[str, Any]:
    """Run diagnostic collectors in parallel bounded by ``deadline_seconds``."""
    resolved_url = base_url
    if not resolved_url:
        state_path = paths.run / "instance.json"
        if state_path.is_file():
            try:
                parsed = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict) and isinstance(parsed.get("url"), str):
                    resolved_url = parsed["url"]
            except (OSError, ValueError):
                pass

    tasks: dict[str, Callable[[], Any]] = {
        "system_info": lambda: _collect_system_info(paths, profile),
        "database_stats": lambda: _collect_database_stats(paths),
        "runtime_heartbeats": lambda: _collect_heartbeats(paths),
        "desktop_status": lambda: _collect_desktop_status(paths),
        "health_probes": lambda: _collect_health_probes(resolved_url),
        "logs": lambda: _collect_logs(paths, user_home=user_home),
    }
    if extra_collectors:
        tasks.update(extra_collectors)

    started = time.monotonic()
    deadline = started + max(0.05, float(deadline_seconds))
    collected: dict[str, Any] = {}
    not_collected: list[dict[str, str]] = []

    executor = ThreadPoolExecutor(max_workers=min(8, max(1, len(tasks))))
    futures = {name: executor.submit(fn) for name, fn in tasks.items()}
    try:
        for name, future in futures.items():
            remaining = max(0.0, deadline - time.monotonic())
            try:
                value = future.result(timeout=remaining)
                collected[name] = value if name == "logs" else _redact_obj(value, user_home=user_home)
            except FutureTimeout:
                future.cancel()
                not_collected.append({"name": name, "reason": f"timeout after {deadline_seconds:.1f}s"})
            except Exception as exc:  # noqa: BLE001
                not_collected.append({"name": name, "reason": redact_diagnostic_text(f"{type(exc).__name__}: {exc}", user_home=user_home)})
    finally:
        # Never block waiting on timed-out collectors past the deadline.
        executor.shutdown(wait=False, cancel_futures=True)

    logs = collected.pop("logs", {})
    if not isinstance(logs, dict):
        logs = {}

    db_stats = collected.get("database_stats") if isinstance(collected.get("database_stats"), dict) else {}
    warnings = list(db_stats.get("warnings") or [])

    summary = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "duration_seconds": round(time.monotonic() - started, 3),
        "warnings": warnings,
        "sections": collected,
        "not_collected": not_collected,
        "log_files": sorted(logs.keys()),
    }
    return {"summary": summary, "logs": logs, "not_collected": not_collected}


def _assert_safe_zip_member(member_name: str) -> None:
    lowered = member_name.strip().lower()
    if any(lowered.endswith(suffix) for suffix in _FORBIDDEN_ARCHIVE_SUFFIXES):
        raise ValueError(f"forbidden diagnostics archive member: {member_name}")
    if "orin.db" in lowered or "orin.env" in lowered:
        raise ValueError(f"forbidden diagnostics archive member: {member_name}")


def export_diagnostics_zip(
    output_path: Path,
    paths: OrinPaths,
    profile: RuntimeProfile | None = None,
    *,
    base_url: str | None = None,
    deadline_seconds: float = DIAGNOSTICS_DEADLINE_SECONDS,
    user_home: Path | None = None,
    extra_collectors: Mapping[str, Callable[[], Any]] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Collect diagnostics and write a redacted ``.zip`` archive excluding databases and raw secrets."""
    bundle = collect_diagnostics(
        paths,
        profile,
        base_url=base_url,
        deadline_seconds=deadline_seconds,
        user_home=user_home,
        extra_collectors=extra_collectors,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = output_path.parent / f".{output_path.name}.{os.getpid()}.tmp"

    not_collected_lines = [
        f"- {item['name']}: {item['reason']}"
        for item in bundle["not_collected"]
    ] or ["Todos os coletores concluíram dentro do prazo."]

    readme_text = (
        "Orin — Pacote de Diagnóstico\n"
        "============================\n\n"
        "Este arquivo contém informações técnicas redigidas para suporte:\n"
        "- summary.json: estado do sistema, estatísticas do banco, heartbeats e sondas.\n"
        "- not_collected.txt: itens que não puderam ser coletados dentro do prazo.\n"
        "- logs/*.log: últimas linhas dos logs locais com segredos, e-mails e caminhos de usuário redigidos.\n\n"
        "O banco orin.db, arquivos WAL/SHM, orin.env e o conteúdo das suas conversas NUNCA são incluídos.\n"
    )

    try:
        with zipfile.ZipFile(tmp_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            entries: list[tuple[str, str]] = [
                ("README.txt", readme_text),
                ("summary.json", json.dumps(bundle["summary"], indent=2, ensure_ascii=False)),
                ("not_collected.txt", "\n".join(not_collected_lines) + "\n"),
            ]
            for log_name, log_body in sorted(bundle["logs"].items()):
                safe_name = Path(log_name).name
                entries.append((f"logs/{safe_name}", str(log_body)))
            for member_name, content in entries:
                _assert_safe_zip_member(member_name)
                zf.writestr(member_name, content.encode("utf-8"))
        os.replace(tmp_zip, output_path)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise

    return output_path, bundle["summary"]


__all__ = [
    "DB_SIZE_WARNING_BYTES",
    "DIAGNOSTICS_DEADLINE_SECONDS",
    "DIAGNOSTICS_LOG_TAIL_LINES",
    "collect_diagnostics",
    "export_diagnostics_zip",
    "redact_diagnostic_text",
]
