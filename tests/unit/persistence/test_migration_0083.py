"""Tests for Alembic migration 0083 (Discord Multi-Pulse routing, notification deliveries, presence, mobile push)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

from agentos.persistence.postgres.migrate import downgrade, upgrade
from agentos.persistence.postgres.schema import metadata

REV_0082 = "0082_pulse_core_and_friend_migration"
REV_0083 = "0083_discord_multi_pulse_and_mobile_push"

NEW_TABLES = {
    "discord_pulse_routes",
    "pulse_notification_deliveries",
    "user_presence_heartbeats",
}


def _fk_engine(db_path: Path):
    engine = create_engine(f"sqlite+pysqlite:///{db_path.as_posix()}", future=True)

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def test_migration_0083_upgrade_constraints_fks_downgrade_and_reupgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "orin_0083.db"
    engine = _fk_engine(db_path)
    created_engine = create_engine("sqlite:///:memory:", future=True)
    now = datetime(2026, 12, 4, 15, 0, 0, tzinfo=UTC)
    later = now + timedelta(days=1)

    try:
        # 1. Start at 0082 and seed existing rows in pulse_instances, pulse_initiatives,
        #    security_devices, and discord_interaction_bindings.
        upgrade(engine, REV_0082)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO pulse_instances ("
                    "pulse_id, user_id, slug, is_primary, display_name, created_at, updated_at"
                    ") VALUES ('pulse_1', 'user-a', 'main', 1, 'Pulse', :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_initiatives ("
                    "initiative_id, user_id, pulse_id, kind, title, dedupe_key, created_at, updated_at"
                    ") VALUES ('init_1', 'user-a', 'pulse_1', 'proposal', 'Deploy fix', 'dk_1', :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO security_devices ("
                    "device_id, user_id, device_name, platform, token_family_id, "
                    "current_refresh_digest, access_token_digest, access_expires_at, "
                    "refresh_expires_at, scopes, last_seen_at, revoked, created_at"
                    ") VALUES ("
                    "'dev_1', 'user-a', 'Pixel 9', 'android', 'fam_1', "
                    "'ref_hash_1', 'acc_hash_1', :later, :later, '[\"api\"]', :ts, 0, :ts"
                    ")"
                ),
                {"ts": now.isoformat(), "later": later.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO discord_interaction_bindings ("
                    "binding_id, user_id, target_conversation_id, target_turn_id, "
                    "action_kind, payload_json, expires_at, created_at"
                    ") VALUES ("
                    "'dbnd_legacy_1', 'user-a', 'conv_1', 'turn_1', "
                    "'tool_permission', '{}', :later, :ts"
                    ")"
                ),
                {"ts": now.isoformat(), "later": later.isoformat()},
            )

        # 2. Upgrade 0082 -> 0083
        upgrade(engine, REV_0083)

        # 3. Verify schema parity with metadata.create_all for all new & altered tables
        metadata.create_all(created_engine)
        mig_insp = inspect(engine)
        ref_insp = inspect(created_engine)

        assert NEW_TABLES <= set(mig_insp.get_table_names())
        for table_name in sorted(NEW_TABLES | {"discord_interaction_bindings", "security_devices"}):
            mig_cols = {c["name"]: c for c in mig_insp.get_columns(table_name)}
            ref_cols = {c["name"]: c for c in ref_insp.get_columns(table_name)}
            assert set(mig_cols.keys()) == set(ref_cols.keys()), f"Column mismatch on {table_name}"
            for col_name in mig_cols:
                assert mig_cols[col_name]["nullable"] == ref_cols[col_name]["nullable"], (
                    f"Nullability mismatch on {table_name}.{col_name}"
                )
            mig_indexes = {idx["name"] for idx in mig_insp.get_indexes(table_name) if idx.get("name")}
            ref_indexes = {idx["name"] for idx in ref_insp.get_indexes(table_name) if idx.get("name")}
            assert mig_indexes == ref_indexes, f"Index mismatch on {table_name}"

            mig_uqs = {uq["name"] for uq in mig_insp.get_unique_constraints(table_name) if uq.get("name")}
            ref_uqs = {uq["name"] for uq in ref_insp.get_unique_constraints(table_name) if uq.get("name")}
            assert mig_uqs == ref_uqs, f"UniqueConstraint mismatch on {table_name}"

        # 4. Verify security_devices defaults and check constraints
        with engine.connect() as conn:
            dev = conn.execute(
                text(
                    "SELECT push_mode, push_endpoint_url, push_urgency_policy, push_locale, push_updated_at "
                    "FROM security_devices WHERE device_id = 'dev_1'"
                )
            ).mappings().one()
            assert dev["push_mode"] == "relay"
            assert dev["push_endpoint_url"] is None
            assert dev["push_urgency_policy"] == "all"
            assert dev["push_locale"] is None
            assert dev["push_updated_at"] is None

        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE security_devices SET push_mode = 'invalid_mode' WHERE device_id = 'dev_1'")
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text("UPDATE security_devices SET push_urgency_policy = 'bogus' WHERE device_id = 'dev_1'")
                )

        # 5. Verify discord_interaction_bindings accepts NULL conv/turn and new Pulse action kinds
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO discord_interaction_bindings ("
                    "binding_id, user_id, discord_channel_id, discord_message_id, "
                    "target_conversation_id, target_turn_id, action_kind, payload_json, expires_at, created_at"
                    ") VALUES ("
                    "'dbnd_pulse_1', 'user-a', '123456789012345678', '223456789012345678', "
                    "NULL, NULL, 'pulse_initiative_decision', '{\"initiative_id\":\"init_1\"}', :later, :ts"
                    "), ("
                    "'dbnd_pulse_2', 'user-a', '123456789012345678', '223456789012345679', "
                    "NULL, NULL, 'pulse_objective_confirm', '{\"objective_id\":\"obj_1\"}', :later, :ts"
                    ")"
                ),
                {"ts": now.isoformat(), "later": later.isoformat()},
            )

        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO discord_interaction_bindings ("
                        "binding_id, user_id, action_kind, payload_json, expires_at, created_at"
                        ") VALUES ('dbnd_bad', 'user-a', 'unknown_kind', '{}', :later, :ts)"
                    ),
                    {"ts": now.isoformat(), "later": later.isoformat()},
                )

        # 6. Verify discord_pulse_routes unique (user_id, pulse_id) & check constraint
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO discord_pulse_routes ("
                    "route_id, user_id, pulse_id, delivery_mode, channel_id, created_at, updated_at"
                    ") VALUES ('dpr_1', 'user-a', 'pulse_1', 'channel', '123456789012345678', :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO discord_pulse_routes ("
                        "route_id, user_id, pulse_id, delivery_mode, created_at, updated_at"
                        ") VALUES ('dpr_dup', 'user-a', 'pulse_1', 'dm', :ts, :ts)"
                    ),
                    {"ts": now.isoformat()},
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO discord_pulse_routes ("
                        "route_id, user_id, pulse_id, delivery_mode, created_at, updated_at"
                        ") VALUES ('dpr_bad_mode', 'user-a', 'pulse_1', 'webhook', :ts, :ts)"
                    ),
                    {"ts": now.isoformat()},
                )

        # 7. Verify pulse_notification_deliveries constraints, partial unique index, and FK SET NULL / CASCADE
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO pulse_notification_deliveries ("
                    "delivery_id, user_id, pulse_id, initiative_id, event_id, channel_kind, "
                    "urgency, target_ref, status, created_at, updated_at"
                    ") VALUES ("
                    "'del_1', 'user-a', 'pulse_1', 'init_1', 'ev_unique_1', 'discord', "
                    "'immediate', 'discord:123456789012345678', 'sending', :ts, :ts"
                    ")"
                ),
                {"ts": now.isoformat()},
            )

        # Duplicate event_id rejected
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO pulse_notification_deliveries ("
                        "delivery_id, user_id, pulse_id, initiative_id, event_id, channel_kind, "
                        "urgency, target_ref, status, created_at, updated_at"
                        ") VALUES ("
                        "'del_dup_ev', 'user-a', 'pulse_1', NULL, 'ev_unique_1', 'mobile_push', "
                        "'normal', 'device:dev_1', 'pending', :ts, :ts"
                        ")"
                    ),
                    {"ts": now.isoformat()},
                )

        # Partial unique index blocks duplicate (user_id, initiative_id, channel_kind, target_ref) when initiative_id IS NOT NULL
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO pulse_notification_deliveries ("
                        "delivery_id, user_id, pulse_id, initiative_id, event_id, channel_kind, "
                        "urgency, target_ref, status, created_at, updated_at"
                        ") VALUES ("
                        "'del_dup_target', 'user-a', 'pulse_1', 'init_1', 'ev_unique_2', 'discord', "
                        "'immediate', 'discord:123456789012345678', 'pending', :ts, :ts"
                        ")"
                    ),
                    {"ts": now.isoformat()},
                )

        # Multiple rows with initiative_id IS NULL (e.g. daily digests) for same target_ref MUST succeed
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO pulse_notification_deliveries ("
                    "delivery_id, user_id, pulse_id, initiative_id, event_id, channel_kind, "
                    "urgency, target_ref, status, created_at, updated_at"
                    ") VALUES "
                    "('del_digest_1', 'user-a', 'pulse_1', NULL, 'ev_digest_1', 'discord', "
                    "'digest', 'discord:123456789012345678', 'sent', :ts, :ts),"
                    "('del_digest_2', 'user-a', 'pulse_1', NULL, 'ev_digest_2', 'discord', "
                    "'digest', 'discord:123456789012345678', 'sent', :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )

        # Deleting initiative sets initiative_id = NULL on delivery (ON DELETE SET NULL)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM pulse_initiatives WHERE initiative_id = 'init_1'"))
            init_val = conn.execute(
                text("SELECT initiative_id FROM pulse_notification_deliveries WHERE delivery_id = 'del_1'")
            ).scalar_one()
            assert init_val is None

        # Deleting pulse cascades to discord_pulse_routes and pulse_notification_deliveries (ON DELETE CASCADE)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM pulse_instances WHERE pulse_id = 'pulse_1'"))
            assert conn.execute(text("SELECT COUNT(*) FROM discord_pulse_routes")).scalar_one() == 0
            assert conn.execute(text("SELECT COUNT(*) FROM pulse_notification_deliveries")).scalar_one() == 0

        # 8. Verify user_presence_heartbeats composite PK and surface check constraint
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO user_presence_heartbeats ("
                    "user_id, surface, client_id, active_conversation_id, window_focused, last_seen_at, updated_at"
                    ") VALUES "
                    "('user-a', 'web', 'tab-1', 'conv-1', 1, :ts, :ts),"
                    "('user-a', 'web', 'tab-2', NULL, 0, :ts, :ts)"
                ),
                {"ts": now.isoformat()},
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO user_presence_heartbeats ("
                        "user_id, surface, client_id, last_seen_at, updated_at"
                        ") VALUES ('user-a', 'web', 'tab-1', :ts, :ts)"
                    ),
                    {"ts": now.isoformat()},
                )
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO user_presence_heartbeats ("
                        "user_id, surface, client_id, last_seen_at, updated_at"
                        ") VALUES ('user-a', 'watchos', 'w-1', :ts, :ts)"
                    ),
                    {"ts": now.isoformat()},
                )

        # 9. Downgrade 0083 -> 0082 with PRAGMA foreign_keys=ON
        downgrade(engine, REV_0082)
        insp_down = inspect(engine)
        assert NEW_TABLES.isdisjoint(set(insp_down.get_table_names()))
        dev_cols_down = {c["name"] for c in insp_down.get_columns("security_devices")}
        assert {"push_mode", "push_endpoint_url", "push_urgency_policy", "push_locale", "push_updated_at"}.isdisjoint(
            dev_cols_down
        )
        binding_cols_down = {c["name"]: c for c in insp_down.get_columns("discord_interaction_bindings")}
        assert binding_cols_down["target_conversation_id"]["nullable"] is False
        assert binding_cols_down["target_turn_id"]["nullable"] is False
        assert "ix_discord_interaction_bindings_user_message" not in {
            idx["name"] for idx in insp_down.get_indexes("discord_interaction_bindings")
        }

        # Legacy binding survived downgrade; pulse bindings were pruned; new action kinds rejected again.
        with engine.connect() as conn:
            remaining = conn.execute(text("SELECT binding_id FROM discord_interaction_bindings")).scalars().all()
            assert remaining == ["dbnd_legacy_1"]
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO discord_interaction_bindings ("
                        "binding_id, user_id, target_conversation_id, target_turn_id, "
                        "action_kind, payload_json, expires_at, created_at"
                        ") VALUES ('dbnd_fail', 'user-a', 'c1', 't1', 'pulse_initiative_decision', '{}', :later, :ts)"
                    ),
                    {"ts": now.isoformat(), "later": later.isoformat()},
                )

        # 10. Re-upgrade 0082 -> 0083 succeeds cleanly and restores tables & columns
        upgrade(engine, REV_0083)
        insp_reup = inspect(engine)
        assert NEW_TABLES <= set(insp_reup.get_table_names())
        assert "push_mode" in {c["name"] for c in insp_reup.get_columns("security_devices")}
        reup_binding_cols = {c["name"]: c for c in insp_reup.get_columns("discord_interaction_bindings")}
        assert reup_binding_cols["target_conversation_id"]["nullable"] is True
        assert reup_binding_cols["target_turn_id"]["nullable"] is True
    finally:
        engine.dispose()
        created_engine.dispose()


def test_migration_0083_is_idempotent_on_already_upgraded_schema(tmp_path: Path) -> None:
    import importlib
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    db_path = tmp_path / "orin_0083_idem.db"
    engine = _fk_engine(db_path)
    try:
        upgrade(engine, REV_0083)
        mod = importlib.import_module(
            "agentos.persistence.postgres.migrations.versions.0083_discord_multi_pulse_and_mobile_push"
        )
        # Running upgrade() a second time against an already-0083 database must be a clean no-op
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mod.upgrade()

        insp = inspect(engine)
        assert NEW_TABLES <= set(insp.get_table_names())
        binding_cols = {c["name"]: c for c in insp.get_columns("discord_interaction_bindings")}
        assert binding_cols["target_conversation_id"]["nullable"] is True
        assert binding_cols["target_turn_id"]["nullable"] is True
    finally:
        engine.dispose()

