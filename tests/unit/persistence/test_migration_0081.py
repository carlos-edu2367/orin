"""TDD tests for Alembic migration 0081 (server devices, invites, shared pool, user preferences)."""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from agentos.accounts.store import UserStore
from agentos.persistence.postgres.migrate import downgrade, upgrade
from agentos.persistence.postgres.schema import metadata

REV_0080 = "0082_input_queue_attachments"
REV_0081 = "0083_server_devices_invites_and_shared_pool"

NEW_TABLES = {
    "security_devices",
    "security_pairing_codes",
    "security_invites",
    "security_invite_acceptances",
    "security_stream_tickets",
    "instance_shared_providers",
    "instance_shared_usage_daily",
}


def _wal_engine(db_path: Path):
    engine = create_engine(f"sqlite+pysqlite:///{db_path.as_posix()}", future=True)
    with engine.connect() as conn:
        conn.execute(text("PRAGMA journal_mode=WAL"))
        conn.execute(text("PRAGMA foreign_keys=ON"))
    return engine


def test_migration_0081_upgrade_preserves_existing_users_pt_br_and_creates_all_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "orin_0081.db"
    engine = _wal_engine(db_path)
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    try:
        upgrade(engine, REV_0080)

        # Seed a pre-existing user and PAT at revision 0080
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (user_id, username, display_name, password_hash, role, active, "
                    "must_change_password, created_at, updated_at, password_changed_at) "
                    "VALUES ('local-user', 'admin', 'Admin', 'hash-1', 'admin', 1, 0, :ts, :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO security_pats (credential_ref, user_id, token_digest, scopes, revoked, created_at) "
                    "VALUES ('pat:legacy-1', 'local-user', 'digest-1', '[\"api\"]', 0, :ts)"
                ),
                {"ts": now.isoformat()},
            )

        # Upgrade to 0081
        upgrade(engine, REV_0081)

        insp = inspect(engine)
        table_names = set(insp.get_table_names())
        assert NEW_TABLES <= table_names

        # Check users columns & pre-existing row upgraded to ui_locale='pt-BR'
        user_cols = {c["name"] for c in insp.get_columns("users")}
        assert {"ui_locale", "preferred_language", "experience_mode"} <= user_cols
        with engine.connect() as conn:
            existing_user = conn.execute(
                text("SELECT ui_locale, preferred_language, experience_mode FROM users WHERE user_id = 'local-user'")
            ).mappings().one()
            assert existing_user["ui_locale"] == "pt-BR"
            assert existing_user["preferred_language"] == "auto"
            assert existing_user["experience_mode"] == "auto"

            # New user inserted with SQL defaults gets ui_locale='en'
            conn.execute(
                text(
                    "INSERT INTO users (user_id, username, display_name, password_hash, role, active, "
                    "must_change_password, created_at, updated_at, password_changed_at) "
                    "VALUES ('usr_new', 'maria', 'Maria', 'hash-2', 'member', 1, 0, :ts, :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )
            new_user = conn.execute(
                text("SELECT ui_locale, preferred_language, experience_mode FROM users WHERE user_id = 'usr_new'")
            ).mappings().one()
            assert new_user["ui_locale"] == "en"
            assert new_user["preferred_language"] == "auto"
            assert new_user["experience_mode"] == "auto"

        # Check experience_mode CHECK constraint rejects invalid values
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO users (user_id, username, display_name, password_hash, role, active, "
                        "must_change_password, ui_locale, preferred_language, experience_mode, "
                        "created_at, updated_at, password_changed_at) "
                        "VALUES ('usr_bad', 'bad', 'Bad', 'hash-3', 'member', 1, 0, 'en', 'auto', 'hacker', :ts, :ts, :ts)"
                    ),
                    {"ts": now.isoformat()},
                )

        # Check security_pats new columns and defaults on pre-existing PAT
        pat_cols = {c["name"] for c in insp.get_columns("security_pats")}
        assert {"name", "token_prefix", "last_used_at", "expires_at"} <= pat_cols
        with engine.connect() as conn:
            pat_row = conn.execute(
                text("SELECT name, token_prefix, last_used_at, expires_at FROM security_pats WHERE credential_ref = 'pat:legacy-1'")
            ).mappings().one()
            assert pat_row["name"] == "API Key"
            assert pat_row["token_prefix"] == "orin_pat_"
            assert pat_row["last_used_at"] is None
            assert pat_row["expires_at"] is None

        # Check every new table matches SQLAlchemy schema.metadata columns
        # (excluding columns added by later migration 0085 on security_devices)
        later_push_cols = {
            "push_mode",
            "push_endpoint_url",
            "push_urgency_policy",
            "push_locale",
            "push_updated_at",
        }
        for table_name in NEW_TABLES:
            assert table_name in metadata.tables
            actual_cols = {c["name"] for c in insp.get_columns(table_name)}
            expected_cols = set(metadata.tables[table_name].c.keys())
            if table_name == "security_devices":
                expected_cols -= later_push_cols
            assert actual_cols == expected_cols, f"column mismatch in {table_name}: {actual_cols} vs {expected_cols}"

        # Check composite PK on instance_shared_usage_daily
        pk = insp.get_pk_constraint("instance_shared_usage_daily")
        assert pk["constrained_columns"] == ["user_id", "usage_date"]

        # Check UserStore read/write/public compatibility
        store = UserStore(engine)
        existing = store.get("local-user")
        assert existing is not None
        assert existing.ui_locale == "pt-BR"
        assert existing.preferred_language == "auto"
        assert existing.experience_mode == "auto"
        pub = existing.public()
        assert pub["ui_locale"] == "pt-BR"
        assert pub["preferred_language"] == "auto"
        assert pub["experience_mode"] == "auto"

        created = store.create(
            username="carlos.dev",
            password="StrongPassword123!",
            role="member",
            ui_locale="es",
            preferred_language="es-ES",
            experience_mode="developer",
        )
        assert created.ui_locale == "en"
        assert created.preferred_language == "es-ES"
        assert created.experience_mode == "developer"

        updated = store.update(
            created.user_id,
            ui_locale="pt-BR",
            preferred_language="Português",
            experience_mode="standard",
        )
        assert updated.ui_locale == "pt-BR"
        assert updated.preferred_language == "Português"
        assert updated.experience_mode == "standard"
    finally:
        engine.dispose()


def test_migration_0081_downgrade_to_0080_and_idempotent_reupgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "orin_0081_cycle.db"
    engine = _wal_engine(db_path)
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    try:
        upgrade(engine, REV_0080)
        insp_0080 = inspect(engine)
        tables_0080 = set(insp_0080.get_table_names())
        users_cols_0080 = {c["name"] for c in insp_0080.get_columns("users")}
        pats_cols_0080 = {c["name"] for c in insp_0080.get_columns("security_pats")}

        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO users (user_id, username, display_name, password_hash, role, active, "
                    "must_change_password, created_at, updated_at, password_changed_at) "
                    "VALUES ('local-user', 'admin', 'Admin', 'hash-1', 'admin', 1, 0, :ts, :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )

        upgrade(engine, REV_0081)
        assert NEW_TABLES <= set(inspect(engine).get_table_names())

        # Downgrade to 0080
        downgrade(engine, REV_0080)
        insp_down = inspect(engine)
        assert set(insp_down.get_table_names()) == tables_0080
        assert {c["name"] for c in insp_down.get_columns("users")} == users_cols_0080
        assert {c["name"] for c in insp_down.get_columns("security_pats")} == pats_cols_0080
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == REV_0080
            assert conn.execute(text("SELECT username FROM users WHERE user_id = 'local-user'")).scalar() == "admin"

        # Re-upgrade to 0081 and run upgrade a second time (idempotent)
        upgrade(engine, REV_0081)
        upgrade(engine, "head")
        insp_reup = inspect(engine)
        assert NEW_TABLES <= set(insp_reup.get_table_names())
        for table_name, table in metadata.tables.items():
            assert {c["name"] for c in insp_reup.get_columns(table_name)} == set(table.c.keys())
    finally:
        engine.dispose()
