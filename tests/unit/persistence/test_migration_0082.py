"""TDD tests for Alembic migration 0082 (Pulse core tables, i18n preferences, and legacy Friend migration)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

from agentos.persistence.postgres.migrate import downgrade, upgrade
from agentos.persistence.postgres.schema import metadata

REV_0081 = "0083_server_devices_invites_and_shared_pool"
REV_0082 = "0084_pulse_core_and_friend_migration"

NEW_TABLES = {
    "user_language_preferences",
    "pulse_instances",
    "pulse_objectives",
    "pulse_initiatives",
    "pulse_observation_cursors",
    "pulse_feedback_signals",
    "pulse_preference_weights",
    "pulse_events",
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


def test_migration_0082_migrates_friend_personas_watches_and_enforces_constraints(tmp_path: Path) -> None:
    db_path = tmp_path / "orin_0082.db"
    engine = _fk_engine(db_path)
    ts_old = datetime(2026, 12, 1, 10, 0, 0, tzinfo=UTC)
    ts_new = datetime(2026, 12, 3, 18, 30, 0, tzinfo=UTC)
    try:
        upgrade(engine, REV_0081)

        # Seed realistic 0081 data:
        # - user-default: display_name='Orin' (must become 'Pulse'), empty nickname/sha -> None
        # - user-custom: custom display_name='Luna' (must be preserved!), custom orb_theme='ember'
        # - friend conversations (2 for user-default to verify latest is picked, 1 for user-custom)
        # - friend_session_watches rows (must get pulse_id backfilled)
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO user_friend_personas ("
                    "user_id, version, bond_stage, affinity_score, current_mood, traits_json, style_notes_json, "
                    "compiled_rubric, interaction_count, soul_sha256, last_reflected_at, updated_at, "
                    "display_name, user_nickname, orb_theme"
                    ") VALUES ("
                    "'user-default', 2, 'close', 64.5, 'curious', :traits1, :notes1, "
                    "'Be concise and direct.', 42, '', :reflected, :updated, 'Orin', '', 'aurora'"
                    ")"
                ),
                {
                    "traits1": json.dumps({"candor": 0.8, "warmth": 0.7}),
                    "notes1": json.dumps(["Prefers bullet points"]),
                    "reflected": ts_new.isoformat(),
                    "updated": ts_new.isoformat(),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO user_friend_personas ("
                    "user_id, version, bond_stage, affinity_score, current_mood, traits_json, style_notes_json, "
                    "compiled_rubric, interaction_count, soul_sha256, last_reflected_at, updated_at, "
                    "display_name, user_nickname, orb_theme"
                    ") VALUES ("
                    "'user-custom', 1, 'buddy', 31.0, 'warm', :traits2, :notes2, "
                    "'Creative partner.', 11, 'abc123sha', NULL, :updated, 'Luna', 'Carlos', 'ember'"
                    ")"
                ),
                {
                    "traits2": json.dumps({"candor": 0.65}),
                    "notes2": json.dumps(["Likes analogies"]),
                    "updated": ts_new.isoformat(),
                },
            )
            conn.execute(
                text(
                    "INSERT INTO conversations ("
                    "conversation_id, user_id, title, provider, model_id, state, created_at, updated_at, mode"
                    ") VALUES "
                    "('conv-friend-old', 'user-default', 'Old Friend', 'openai', 'gpt-4o', 'active', :t1, :t1, 'friend'),"
                    "('conv-friend-new', 'user-default', 'New Friend', 'openai', 'gpt-4o', 'active', :t1, :t2, 'friend'),"
                    "('conv-chat-newer', 'user-default', 'Regular Chat', 'openai', 'gpt-4o', 'active', :t2, :t2, 'chat'),"
                    "('conv-luna-friend', 'user-custom', 'Luna Thread', 'openai', 'gpt-4o', 'active', :t1, :t2, 'friend')"
                ),
                {"t1": ts_old.isoformat(), "t2": ts_new.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO friend_session_watches ("
                    "watch_id, user_id, friend_conversation_id, target_conversation_id, target_turn_id, "
                    "origin, status, last_activity_seq, notified_terminal, created_at, updated_at"
                    ") VALUES "
                    "('watch_1', 'user-default', 'conv-friend-new', 'conv-chat-newer', 'turn_1', 'friend', 'watching', 0, 0, :t2, :t2),"
                    "('watch_2', 'user-custom', 'conv-luna-friend', 'conv-chat-newer', 'turn_2', 'friend', 'watching', 0, 0, :t2, :t2)"
                ),
                {"t2": ts_new.isoformat()},
            )

        # Upgrade 0081 -> 0082
        upgrade(engine, REV_0082)

        insp = inspect(engine)
        assert NEW_TABLES <= set(insp.get_table_names())

        # Columns added by later migrations (0086_pulse_muse_experience and
        # 0090_pulse_proactive_goals_and_cycle, 0093_pulse_session_permission_mode) are not present at 0084.
        post_0084_columns: dict[str, set[str]] = {
            "pulse_instances": {"feed_instructions", "feed_instructions_dismissed", "last_cycle_json", "session_permission_mode"},
            "pulse_objectives": {
                "category",
                "cadence_minutes",
                "last_checked_at",
                "next_check_at",
                "last_check_summary",
                "last_check_status",
                "last_check_evidence_json",
                "tracking_config_json",
                "origin",
                "evidence_quote",
                "source_ref",
                "next_review_at",
                "fingerprint",
            },
            "pulse_initiatives": {"metadata_json"},
        }

        # Verify column parity with schema.metadata (minus post-0084 columns) for all 0084 tables
        for table_name in NEW_TABLES | {"friend_session_watches", "conversation_turns"}:
            assert table_name in metadata.tables
            actual_cols = {c["name"] for c in insp.get_columns(table_name)}
            expected_cols = set(metadata.tables[table_name].c.keys()) - post_0084_columns.get(
                table_name, set()
            )
            assert actual_cols == expected_cols, f"column mismatch in {table_name}: {actual_cols} vs {expected_cols}"

        # Verify migrated Pulse instances
        with engine.connect() as conn:
            pulses = {
                row["user_id"]: dict(row)
                for row in conn.execute(text("SELECT * FROM pulse_instances")).mappings().all()
            }

            assert set(pulses.keys()) == {"user-default", "user-custom"}

            p_default = pulses["user-default"]
            assert p_default["pulse_id"].startswith("pulse_")
            assert p_default["slug"] == "main"
            assert bool(p_default["is_primary"]) is True
            assert p_default["display_name"] == "Pulse"
            assert p_default["user_nickname"] is None
            assert p_default["soul_sha256"] is None
            assert p_default["mascot_family"] == "orb"
            assert p_default["mascot_preset"] == "aura"
            assert json.loads(p_default["mascot_config_json"]) == {
                "palette": "aurora",
                "refraction": 0.65,
                "particles": True,
                "legacy_orb_theme": "aurora",
            }
            assert json.loads(p_default["traits_json"]) == {"candor": 0.8, "warmth": 0.7}
            assert json.loads(p_default["style_notes_json"]) == ["Prefers bullet points"]
            assert p_default["bond_stage"] == "close"
            assert p_default["affinity_score"] == pytest.approx(64.5)
            assert p_default["current_mood"] == "curious"
            assert p_default["compiled_rubric"] == "Be concise and direct."
            assert p_default["interaction_count"] == 42
            assert p_default["primary_conversation_id"] == "conv-friend-new"
            assert p_default["last_reflected_at"] is not None

            p_custom = pulses["user-custom"]
            assert p_custom["display_name"] == "Luna"
            assert p_custom["user_nickname"] == "Carlos"
            assert p_custom["soul_sha256"] == "abc123sha"
            assert json.loads(p_custom["mascot_config_json"])["palette"] == "ember"
            assert json.loads(p_custom["mascot_config_json"])["legacy_orb_theme"] == "ember"
            assert p_custom["primary_conversation_id"] == "conv-luna-friend"

            # Verify friend_session_watches backfilled with primary pulse_id
            watches = {
                row["watch_id"]: dict(row)
                for row in conn.execute(text("SELECT watch_id, pulse_id, initiative_id FROM friend_session_watches")).mappings().all()
            }
            assert watches["watch_1"]["pulse_id"] == p_default["pulse_id"]
            assert watches["watch_1"]["initiative_id"] is None
            assert watches["watch_2"]["pulse_id"] == p_custom["pulse_id"]

        # Verify partial unique index prevents a second primary Pulse for the same user
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO pulse_instances ("
                        "pulse_id, user_id, slug, is_primary, display_name, created_at, updated_at"
                        ") VALUES ('pulse_dup_primary', 'user-default', 'second', 1, 'Duplicate', :ts, :ts)"
                    ),
                    {"ts": ts_new.isoformat()},
                )

        # Extra (non-primary) Pulses for the same user MUST succeed
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO pulse_instances ("
                    "pulse_id, user_id, slug, is_primary, display_name, created_at, updated_at"
                    ") VALUES ('pulse_extra_1', 'user-default', 'research', 0, 'Research Pulse', :ts, :ts)"
                ),
                {"ts": ts_new.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_objectives ("
                    "objective_id, user_id, pulse_id, title, created_at, updated_at"
                    ") VALUES ('obj_1', 'user-default', 'pulse_extra_1', 'Track AI papers', :ts, :ts)"
                ),
                {"ts": ts_new.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_initiatives ("
                    "initiative_id, user_id, pulse_id, kind, title, dedupe_key, created_at, updated_at"
                    ") VALUES ('init_1', 'user-default', 'pulse_extra_1', 'discovery', 'Found paper', 'hash123', :ts, :ts)"
                ),
                {"ts": ts_new.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_observation_cursors ("
                    "pulse_id, collector_name, user_id, updated_at"
                    ") VALUES ('pulse_extra_1', 'conversations', 'user-default', :ts)"
                ),
                {"ts": ts_new.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_feedback_signals ("
                    "signal_id, user_id, pulse_id, signal_kind, created_at"
                    ") VALUES ('sig_1', 'user-default', 'pulse_extra_1', 'helpful', :ts)"
                ),
                {"ts": ts_new.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_preference_weights ("
                    "pulse_id, topic_tag, user_id, weight, sample_count, updated_at"
                    ") VALUES ('pulse_extra_1', 'research', 'user-default', 0.4, 2, :ts)"
                ),
                {"ts": ts_new.isoformat()},
            )

        # Verify ON DELETE CASCADE removes child rows when deleting extra Pulse
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM pulse_instances WHERE pulse_id = 'pulse_extra_1'"))
            for child_table in (
                "pulse_objectives",
                "pulse_initiatives",
                "pulse_observation_cursors",
                "pulse_feedback_signals",
                "pulse_preference_weights",
            ):
                remaining = conn.execute(
                    text(f"SELECT COUNT(*) FROM {child_table} WHERE pulse_id = 'pulse_extra_1'")
                ).scalar_one()
                assert remaining == 0, f"expected CASCADE delete on {child_table}"

        # Verify CHECK constraint enforcement
        with pytest.raises(IntegrityError):
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "INSERT INTO pulse_instances ("
                        "pulse_id, user_id, slug, is_primary, check_interval_minutes, created_at, updated_at"
                        ") VALUES ('pulse_bad_interval', 'user-default', 'bad', 0, 5, :ts, :ts)"
                    ),
                    {"ts": ts_new.isoformat()},
                )

        # Re-running upgrade is idempotent and does not duplicate migrated primary Pulses
        upgrade(engine, REV_0082)
        with engine.connect() as conn:
            count = conn.execute(text("SELECT COUNT(*) FROM pulse_instances")).scalar_one()
            assert count == 2
    finally:
        engine.dispose()


def test_migration_0082_downgrade_with_foreign_keys_on_and_reupgrade(tmp_path: Path) -> None:
    db_path = tmp_path / "orin_0082_cycle.db"
    engine = _fk_engine(db_path)
    ts = datetime(2026, 12, 4, 1, 0, 0, tzinfo=UTC)
    try:
        upgrade(engine, REV_0081)
        insp_0081 = inspect(engine)
        tables_0081 = set(insp_0081.get_table_names())
        watches_cols_0081 = {c["name"] for c in insp_0081.get_columns("friend_session_watches")}
        turns_cols_0081 = {c["name"] for c in insp_0081.get_columns("conversation_turns")}

        upgrade(engine, REV_0082)

        # Populate child rows with FK references before downgrading under PRAGMA foreign_keys=ON
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO pulse_instances ("
                    "pulse_id, user_id, slug, is_primary, display_name, created_at, updated_at"
                    ") VALUES ('pulse_main_1', 'local-user', 'main', 1, 'Pulse', :ts, :ts)"
                ),
                {"ts": ts.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_objectives ("
                    "objective_id, user_id, pulse_id, title, created_at, updated_at"
                    ") VALUES ('obj_fk', 'local-user', 'pulse_main_1', 'Ship 1.0', :ts, :ts)"
                ),
                {"ts": ts.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_initiatives ("
                    "initiative_id, user_id, pulse_id, kind, title, dedupe_key, created_at, updated_at"
                    ") VALUES ('init_fk', 'local-user', 'pulse_main_1', 'proposal', 'Plan', 'dk1', :ts, :ts)"
                ),
                {"ts": ts.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_observation_cursors ("
                    "pulse_id, collector_name, user_id, updated_at"
                    ") VALUES ('pulse_main_1', 'conversations', 'local-user', :ts)"
                ),
                {"ts": ts.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_feedback_signals ("
                    "signal_id, user_id, pulse_id, signal_kind, created_at"
                    ") VALUES ('sig_fk', 'local-user', 'pulse_main_1', 'approve', :ts)"
                ),
                {"ts": ts.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_preference_weights ("
                    "pulse_id, topic_tag, user_id, updated_at"
                    ") VALUES ('pulse_main_1', 'release', 'local-user', :ts)"
                ),
                {"ts": ts.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO pulse_events ("
                    "user_id, pulse_id, event_type, payload_json, created_at"
                    ") VALUES ('local-user', 'pulse_main_1', 'pulse.status.changed', '{}', :ts)"
                ),
                {"ts": ts.isoformat()},
            )
            conn.execute(
                text(
                    "INSERT INTO user_language_preferences ("
                    "user_id, ui_locale, preferred_language, updated_at"
                    ") VALUES ('local-user', 'pt-BR', 'ja', :ts)"
                ),
                {"ts": ts.isoformat()},
            )

        # Downgrade 0082 -> 0081 with PRAGMA foreign_keys=ON active on every connection
        downgrade(engine, REV_0081)
        insp_down = inspect(engine)
        assert set(insp_down.get_table_names()) == tables_0081
        assert {c["name"] for c in insp_down.get_columns("friend_session_watches")} == watches_cols_0081
        assert {c["name"] for c in insp_down.get_columns("conversation_turns")} == turns_cols_0081
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == REV_0081

        # Re-upgrade to head and verify exact parity with schema.metadata
        upgrade(engine, "head")
        insp_head = inspect(engine)
        assert NEW_TABLES <= set(insp_head.get_table_names())
        for table_name, table in metadata.tables.items():
            assert {c["name"] for c in insp_head.get_columns(table_name)} == set(table.c.keys())
    finally:
        engine.dispose()
