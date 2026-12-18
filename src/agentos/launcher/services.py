"""Prepare the local SQLite datastore and bring its schema to head."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from agentos.installation import RuntimeProfile
from agentos.installation.versions import installation_root
from agentos.persistence.postgres.migrate import sqlite_foreign_keys_suspended
from agentos.persistence.sqlite import create_local_engine, optimize_database

from .db_backup import (
    _has_user_tables,
    create_verified_backup,
    current_alembic_revision,
    record_version_revision,
    sqlite_path_from_url,
    target_alembic_head,
)
from .environment import RuntimeEnvironment
from .probes import ProbeResult, sqlite_probe


class ServicesUnavailable(RuntimeError):
    """The local datastore could not be opened, with an actionable message."""


@dataclass(frozen=True, slots=True)
class DatastoreStatus:
    database: ProbeResult

    @property
    def ready(self) -> bool:
        return bool(self.database)


def probe_datastores(environment: RuntimeEnvironment) -> DatastoreStatus:
    return DatastoreStatus(sqlite_probe(environment.database_url))


def ensure_datastores(
    environment: RuntimeEnvironment,
    profile: RuntimeProfile,
    *,
    log,
) -> DatastoreStatus:
    """Open the user-owned SQLite database; no external service is started."""
    del profile
    status = probe_datastores(environment)
    if status.ready:
        log.debug("local SQLite datastore reachable")
        return status
    raise ServicesUnavailable(f"The local SQLite database could not be opened: {status.database.detail}")


def apply_migrations(
    environment: RuntimeEnvironment,
    profile: RuntimeProfile,
    *,
    log,
    previous_version: str | None = None,
    progress_cb: Callable[[str], None] | None = None,
    install_versions_root: Path | None = None,
) -> None:
    """Bring the local database schema to head from packaged migrations.

    When the local SQLite database exists and its Alembic revision differs from
    the packaged migration head, creates a verified online backup before running
    ``alembic upgrade head`` (R-26).
    """
    from alembic import command
    from alembic.config import Config

    migrations = profile.migrations
    if not (migrations / "env.py").is_file():
        raise ServicesUnavailable(
            f"Database migrations are missing from this installation (expected {migrations})."
        )

    db_path = sqlite_path_from_url(environment.database_url)
    head_rev: str | None = None
    if db_path is not None and db_path.is_file():
        head_rev = target_alembic_head(migrations)
        current_rev = current_alembic_revision(db_path)
        needs_backup = (
            (current_rev is not None and current_rev != head_rev)
            or (current_rev is None and _has_user_tables(db_path))
        )
        if needs_backup:
            log.info(
                "creating verified SQLite backup of %s before migration (%s -> %s)",
                db_path,
                current_rev or "unversioned",
                head_rev,
            )
            backup_path = create_verified_backup(
                db_path,
                previous_version=previous_version or "unknown",
                previous_revision=current_rev,
                progress_cb=progress_cb,
            )
            log.info("verified SQLite backup created at %s", backup_path)

    engine = create_local_engine(environment.database_url)
    try:
        # FK enforcement is suspended while Alembic batch-rebuilds tables, otherwise the
        # rebuild's DROP TABLE cascades into the child rows (see sqlite_foreign_keys_suspended).
        with engine.connect() as connection, sqlite_foreign_keys_suspended(connection):
            with connection.begin():
                config = Config()
                config.set_main_option("script_location", str(migrations))
                config.attributes["connection"] = connection
                log.info("applying local SQLite migrations from %s", migrations)
                command.upgrade(config, "head")
        # Fresh planner statistics once the schema is at head (a no-op when they are current); a
        # failure is logged by ``optimize_database`` and never blocks startup.
        optimize_database(engine)
    finally:
        engine.dispose()

    if head_rev is None:
        try:
            head_rev = target_alembic_head(migrations)
        except Exception:
            head_rev = None
    if head_rev is not None:
        root = install_versions_root if install_versions_root is not None else installation_root(profile)
        record_version_revision(root, profile.version, head_rev)


__all__ = [
    "DatastoreStatus",
    "ServicesUnavailable",
    "apply_migrations",
    "ensure_datastores",
    "probe_datastores",
]
