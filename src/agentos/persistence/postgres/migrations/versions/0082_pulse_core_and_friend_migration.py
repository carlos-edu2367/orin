"""Add Pulse core tables, universal user language preferences, and migrate legacy Friend personas.

Revision ID: 0082_pulse_core_and_friend_migration
Revises: 0081_server_devices_invites_and_shared_pool
Create Date: 2026-12-04
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0082_pulse_core_and_friend_migration"
down_revision = "0081_server_devices_invites_and_shared_pool"
branch_labels = None
depends_on = None


def _column_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def _index_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}


def _serialize_json_col(value: object, default_json: str) -> str:
    """Serialize a JSON column safely across Postgres (dict/list) and SQLite (str) without double-encoding."""
    if value is None:
        return default_json
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return default_json
        try:
            json.loads(stripped)
        except (TypeError, ValueError):
            return default_json
        return stripped
    return json.dumps(value, ensure_ascii=False)


def _coerce_datetime(value: object, *, fallback: datetime | None = None) -> datetime | None:
    """Normalize raw SQLite ISO strings or Python datetimes into timezone-aware UTC datetimes."""
    if value is None:
        return fallback
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return fallback
        try:
            parsed = datetime.fromisoformat(stripped.replace("Z", "+00:00"))
        except ValueError:
            return fallback
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return fallback


def _migrate_friend_personas(bind: sa.Connection) -> None:
    """Pure-SQL idempotent migration from legacy ``user_friend_personas`` to primary ``pulse_instances``."""
    inspector = sa.inspect(bind)
    if not inspector.has_table("user_friend_personas") or not inspector.has_table("pulse_instances"):
        return

    has_conversations = inspector.has_table("conversations")
    has_watches = inspector.has_table("friend_session_watches")

    pulse_table = sa.table(
        "pulse_instances",
        sa.column("pulse_id", sa.String(64)),
        sa.column("user_id", sa.String(255)),
        sa.column("slug", sa.String(64)),
        sa.column("is_primary", sa.Boolean()),
        sa.column("display_name", sa.String(80)),
        sa.column("user_nickname", sa.String(80)),
        sa.column("mascot_family", sa.String(24)),
        sa.column("mascot_preset", sa.String(48)),
        sa.column("mascot_config_json", sa.Text()),
        sa.column("traits_json", sa.Text()),
        sa.column("bond_stage", sa.String(32)),
        sa.column("affinity_score", sa.Float()),
        sa.column("current_mood", sa.String(32)),
        sa.column("style_notes_json", sa.Text()),
        sa.column("compiled_rubric", sa.Text()),
        sa.column("interaction_count", sa.Integer()),
        sa.column("soul_sha256", sa.String(64)),
        sa.column("primary_conversation_id", sa.String(255)),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
        sa.column("last_reflected_at", sa.DateTime(timezone=True)),
    )

    legacy_rows = bind.execute(
        sa.text(
            "SELECT user_id, bond_stage, affinity_score, current_mood, traits_json, style_notes_json, "
            "compiled_rubric, interaction_count, soul_sha256, last_reflected_at, updated_at, "
            "display_name, user_nickname, orb_theme "
            "FROM user_friend_personas"
        )
    ).mappings().all()

    now_fallback = datetime.now(UTC)
    for row in legacy_rows:
        uid = str(row["user_id"])
        existing_pulse_id = bind.execute(
            sa.select(pulse_table.c.pulse_id).where(
                pulse_table.c.user_id == uid,
                pulse_table.c.is_primary.is_(True),
            )
        ).scalar_one_or_none()

        if existing_pulse_id is not None:
            primary_pulse_id = str(existing_pulse_id)
        else:
            primary_pulse_id = f"pulse_{uuid.uuid4().hex[:20]}"
            raw_display = str(row["display_name"] or "").strip()
            display_name = "Pulse" if (not raw_display or raw_display == "Orin") else raw_display[:80]

            raw_nickname = str(row["user_nickname"] or "").strip()
            user_nickname = raw_nickname[:80] if raw_nickname else None

            raw_sha = str(row["soul_sha256"] or "").strip()
            soul_sha256 = raw_sha[:64] if raw_sha else None

            orb_theme = str(row["orb_theme"] or "").strip() or "aurora"
            mascot_config_json = json.dumps(
                {
                    "palette": orb_theme,
                    "refraction": 0.65,
                    "particles": True,
                    "legacy_orb_theme": orb_theme,
                },
                ensure_ascii=False,
            )

            primary_conversation_id: str | None = None
            if has_conversations:
                conv_id = bind.execute(
                    sa.text(
                        "SELECT conversation_id FROM conversations "
                        "WHERE user_id = :uid AND mode = 'friend' "
                        "ORDER BY updated_at DESC, id DESC LIMIT 1"
                    ),
                    {"uid": uid},
                ).scalar_one_or_none()
                if conv_id is not None:
                    primary_conversation_id = str(conv_id)

            traits_json = _serialize_json_col(row["traits_json"], "{}")
            style_notes_json = _serialize_json_col(row["style_notes_json"], "[]")
            bond_stage = str(row["bond_stage"] or "").strip()[:32] or "buddy"
            affinity_score = float(row["affinity_score"]) if row["affinity_score"] is not None else 25.0
            current_mood = str(row["current_mood"] or "").strip()[:32] or "calm"
            compiled_rubric = str(row["compiled_rubric"] or "")
            interaction_count = int(row["interaction_count"] or 0)
            updated_at = _coerce_datetime(row["updated_at"], fallback=now_fallback) or now_fallback
            last_reflected_at = _coerce_datetime(row["last_reflected_at"], fallback=None)

            bind.execute(
                sa.insert(pulse_table).values(
                    pulse_id=primary_pulse_id,
                    user_id=uid,
                    slug="main",
                    is_primary=True,
                    display_name=display_name,
                    user_nickname=user_nickname,
                    mascot_family="orb",
                    mascot_preset="aura",
                    mascot_config_json=mascot_config_json,
                    traits_json=traits_json,
                    bond_stage=bond_stage,
                    affinity_score=affinity_score,
                    current_mood=current_mood,
                    style_notes_json=style_notes_json,
                    compiled_rubric=compiled_rubric,
                    interaction_count=interaction_count,
                    soul_sha256=soul_sha256,
                    primary_conversation_id=primary_conversation_id,
                    created_at=updated_at,
                    updated_at=updated_at,
                    last_reflected_at=last_reflected_at,
                )
            )

        if has_watches:
            bind.execute(
                sa.text(
                    "UPDATE friend_session_watches SET pulse_id = :pulse_id "
                    "WHERE user_id = :uid AND pulse_id IS NULL"
                ),
                {"pulse_id": primary_pulse_id, "uid": uid},
            )


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Create user_language_preferences
    if not inspector.has_table("user_language_preferences"):
        op.create_table(
            "user_language_preferences",
            sa.Column("user_id", sa.String(255), primary_key=True),
            sa.Column("ui_locale", sa.String(16), nullable=False, server_default="en"),
            sa.Column("preferred_language", sa.String(32), nullable=False, server_default="auto"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    # 2. Create pulse_instances
    if not inspector.has_table("pulse_instances"):
        op.create_table(
            "pulse_instances",
            sa.Column("pulse_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("slug", sa.String(64), nullable=False),
            sa.Column("is_primary", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("display_name", sa.String(80), nullable=False, server_default="Pulse"),
            sa.Column("user_nickname", sa.String(80), nullable=True),
            sa.Column("response_language", sa.String(32), nullable=True),
            sa.Column("template_id", sa.String(48), nullable=True),
            sa.Column("role_summary", sa.String(280), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="active"),
            sa.Column("autonomy_level", sa.Integer(), nullable=False, server_default="2"),
            sa.Column("mascot_family", sa.String(24), nullable=False, server_default="orb"),
            sa.Column("mascot_preset", sa.String(48), nullable=False, server_default="aura"),
            sa.Column("mascot_config_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("traits_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("bond_stage", sa.String(32), nullable=False, server_default="buddy"),
            sa.Column("affinity_score", sa.Float(), nullable=False, server_default="25.0"),
            sa.Column("current_mood", sa.String(32), nullable=False, server_default="calm"),
            sa.Column("style_notes_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("compiled_rubric", sa.Text(), nullable=False, server_default=""),
            sa.Column("interaction_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("soul_sha256", sa.String(64), nullable=True),
            sa.Column("scoped_project_ids_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("reflection_provider", sa.String(64), nullable=True),
            sa.Column("reflection_model_id", sa.String(128), nullable=True),
            sa.Column("daily_token_budget", sa.Integer(), nullable=False, server_default="250000"),
            sa.Column("tokens_used_today", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("tokens_usage_date", sa.String(10), nullable=True),
            sa.Column("check_interval_minutes", sa.Integer(), nullable=False, server_default="15"),
            sa.Column("deep_reflect_hours", sa.Integer(), nullable=False, server_default="6"),
            sa.Column("quiet_hours_json", sa.Text(), nullable=True),
            sa.Column("primary_conversation_id", sa.String(255), nullable=True),
            sa.Column("cycle_lease_owner", sa.String(64), nullable=True),
            sa.Column("cycle_lease_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_observed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_reflected_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("last_deep_reflected_at", sa.DateTime(timezone=True), nullable=True),
            sa.UniqueConstraint("user_id", "slug", name="uq_pulse_instances_user_slug"),
            sa.CheckConstraint(
                "status IN ('active', 'paused', 'sleeping', 'quota_limited')",
                name="ck_pulse_instances_status",
            ),
            sa.CheckConstraint(
                "autonomy_level >= 0 AND autonomy_level <= 4",
                name="ck_pulse_instances_autonomy_level",
            ),
            sa.CheckConstraint(
                "mascot_family IN ('orb', 'mascot')",
                name="ck_pulse_instances_mascot_family",
            ),
            sa.CheckConstraint(
                "daily_token_budget >= 0",
                name="ck_pulse_instances_daily_token_budget",
            ),
            sa.CheckConstraint(
                "check_interval_minutes >= 15",
                name="ck_pulse_instances_check_interval",
            ),
            sa.CheckConstraint(
                "deep_reflect_hours >= 1",
                name="ck_pulse_instances_deep_reflect_hours",
            ),
        )
    inspector = sa.inspect(bind)
    pulse_indexes = _index_names(inspector, "pulse_instances")
    if "ix_pulse_instances_user" not in pulse_indexes:
        op.create_index("ix_pulse_instances_user", "pulse_instances", ["user_id"])
    if "uq_pulse_instances_one_primary_per_user" not in pulse_indexes:
        op.create_index(
            "uq_pulse_instances_one_primary_per_user",
            "pulse_instances",
            ["user_id"],
            unique=True,
            sqlite_where=sa.text("is_primary = 1"),
            postgresql_where=sa.text("is_primary = true"),
        )

    # 3. Create pulse_objectives
    if not inspector.has_table("pulse_objectives"):
        op.create_table(
            "pulse_objectives",
            sa.Column("objective_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("project_id", sa.String(255), nullable=True),
            sa.Column("title", sa.String(160), nullable=False),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("source_kind", sa.String(24), nullable=False, server_default="declared"),
            sa.Column("source_conversation_id", sa.String(255), nullable=True),
            sa.Column("tainted", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("status", sa.String(24), nullable=False, server_default="active"),
            sa.Column("priority", sa.String(16), nullable=False, server_default="normal"),
            sa.Column("horizon", sa.String(24), nullable=False, server_default="mid_term"),
            sa.Column("autonomy_override", sa.Integer(), nullable=True),
            sa.Column("freshness_score", sa.Float(), nullable=False, server_default="1.0"),
            sa.Column("last_signal_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("target_date", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_pulse_objectives_pulse_id",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                "source_kind IN ('declared', 'inferred', 'goal_bridge')",
                name="ck_pulse_objectives_source_kind",
            ),
            sa.CheckConstraint(
                "status IN ('suggested', 'active', 'paused', 'completed', 'archived')",
                name="ck_pulse_objectives_status",
            ),
            sa.CheckConstraint(
                "priority IN ('critical', 'high', 'normal', 'low')",
                name="ck_pulse_objectives_priority",
            ),
            sa.CheckConstraint(
                "horizon IN ('short_term', 'mid_term', 'long_term', 'ongoing')",
                name="ck_pulse_objectives_horizon",
            ),
            sa.CheckConstraint(
                "autonomy_override IS NULL OR (autonomy_override >= 0 AND autonomy_override <= 4)",
                name="ck_pulse_objectives_autonomy_override",
            ),
        )
    inspector = sa.inspect(bind)
    if "ix_pulse_objectives_user_pulse_status" not in _index_names(inspector, "pulse_objectives"):
        op.create_index(
            "ix_pulse_objectives_user_pulse_status",
            "pulse_objectives",
            ["user_id", "pulse_id", "status"],
        )

    # 4. Create pulse_initiatives
    if not inspector.has_table("pulse_initiatives"):
        op.create_table(
            "pulse_initiatives",
            sa.Column("initiative_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("objective_id", sa.String(64), nullable=True),
            sa.Column("project_id", sa.String(255), nullable=True),
            sa.Column("kind", sa.String(32), nullable=False),
            sa.Column("state", sa.String(32), nullable=False, server_default="evaluating"),
            sa.Column("urgency", sa.String(16), nullable=False, server_default="normal"),
            sa.Column("title", sa.String(180), nullable=False),
            sa.Column("summary_markdown", sa.Text(), nullable=False, server_default=""),
            sa.Column("why_now", sa.String(400), nullable=False, server_default=""),
            sa.Column("dedupe_key", sa.String(64), nullable=False),
            sa.Column("scores_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("composite_score", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("orchestrated_conversation_id", sa.String(255), nullable=True),
            sa.Column("worktree_branch", sa.String(160), nullable=True),
            sa.Column("agents_involved_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("topic_tags_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("tokens_spent", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("tainted", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("actions_schema_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("resolved_via", sa.String(24), nullable=True),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("snoozed_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_pulse_initiatives_pulse_id",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                "kind IN ('discovery', 'proposal', 'investigation', 'code_preparation', "
                "'blocked_followup', 'objective_suggestion', 'daily_digest')",
                name="ck_pulse_initiatives_kind",
            ),
            sa.CheckConstraint(
                "state IN ('evaluating', 'running', 'awaiting_approval', 'ready', 'approved', "
                "'rejected', 'snoozed', 'cancelled', 'failed')",
                name="ck_pulse_initiatives_state",
            ),
            sa.CheckConstraint(
                "urgency IN ('immediate', 'normal', 'digest')",
                name="ck_pulse_initiatives_urgency",
            ),
        )
    inspector = sa.inspect(bind)
    init_indexes = _index_names(inspector, "pulse_initiatives")
    if "ix_pulse_initiatives_user_created" not in init_indexes:
        op.create_index("ix_pulse_initiatives_user_created", "pulse_initiatives", ["user_id", "created_at"])
    if "ix_pulse_initiatives_pulse_state" not in init_indexes:
        op.create_index("ix_pulse_initiatives_pulse_state", "pulse_initiatives", ["pulse_id", "state"])
    if "ix_pulse_initiatives_dedupe" not in init_indexes:
        op.create_index("ix_pulse_initiatives_dedupe", "pulse_initiatives", ["pulse_id", "dedupe_key", "created_at"])

    # 5. Create pulse_observation_cursors
    if not inspector.has_table("pulse_observation_cursors"):
        op.create_table(
            "pulse_observation_cursors",
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("collector_name", sa.String(64), nullable=False),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("cursor_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("last_delta_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("pulse_id", "collector_name", name="pk_pulse_observation_cursors"),
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_pulse_observation_cursors_pulse_id",
                ondelete="CASCADE",
            ),
        )
    inspector = sa.inspect(bind)
    if "ix_pulse_observation_cursors_user" not in _index_names(inspector, "pulse_observation_cursors"):
        op.create_index("ix_pulse_observation_cursors_user", "pulse_observation_cursors", ["user_id"])

    # 6. Create pulse_feedback_signals
    if not inspector.has_table("pulse_feedback_signals"):
        op.create_table(
            "pulse_feedback_signals",
            sa.Column("signal_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("initiative_id", sa.String(64), nullable=True),
            sa.Column("signal_kind", sa.String(32), nullable=False),
            sa.Column("topic_tags_json", sa.Text(), nullable=False, server_default="[]"),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_pulse_feedback_signals_pulse_id",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                "signal_kind IN ('approve', 'helpful', 'not_relevant', 'too_frequent', "
                "'snooze', 'reject', 'cancel', 'conversational')",
                name="ck_pulse_feedback_signals_kind",
            ),
        )
    inspector = sa.inspect(bind)
    if "ix_pulse_feedback_signals_user" not in _index_names(inspector, "pulse_feedback_signals"):
        op.create_index("ix_pulse_feedback_signals_user", "pulse_feedback_signals", ["user_id"])

    # 7. Create pulse_preference_weights
    if not inspector.has_table("pulse_preference_weights"):
        op.create_table(
            "pulse_preference_weights",
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("topic_tag", sa.String(80), nullable=False),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("weight", sa.Float(), nullable=False, server_default="0.0"),
            sa.Column("sample_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("pulse_id", "topic_tag", name="pk_pulse_preference_weights"),
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_pulse_preference_weights_pulse_id",
                ondelete="CASCADE",
            ),
        )
    inspector = sa.inspect(bind)
    if "ix_pulse_preference_weights_user" not in _index_names(inspector, "pulse_preference_weights"):
        op.create_index("ix_pulse_preference_weights_user", "pulse_preference_weights", ["user_id"])

    # 8. Create pulse_events
    if not inspector.has_table("pulse_events"):
        op.create_table(
            "pulse_events",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("payload_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    inspector = sa.inspect(bind)
    event_indexes = _index_names(inspector, "pulse_events")
    if "ix_pulse_events_user_id" not in event_indexes:
        op.create_index("ix_pulse_events_user_id", "pulse_events", ["user_id", "id"])
    if "ix_pulse_events_created_at" not in event_indexes:
        op.create_index("ix_pulse_events_created_at", "pulse_events", ["created_at"])

    # 9. Extend existing tables (friend_session_watches & conversation_turns)
    if inspector.has_table("friend_session_watches"):
        watch_cols = _column_names(inspector, "friend_session_watches")
        if "pulse_id" not in watch_cols or "initiative_id" not in watch_cols:
            with op.batch_alter_table("friend_session_watches") as batch:
                if "pulse_id" not in watch_cols:
                    batch.add_column(sa.Column("pulse_id", sa.String(64), nullable=True))
                if "initiative_id" not in watch_cols:
                    batch.add_column(sa.Column("initiative_id", sa.String(64), nullable=True))
        inspector = sa.inspect(bind)
        if "ix_friend_session_watches_pulse" not in _index_names(inspector, "friend_session_watches"):
            op.create_index("ix_friend_session_watches_pulse", "friend_session_watches", ["pulse_id"])

    if inspector.has_table("conversation_turns"):
        turn_cols = _column_names(inspector, "conversation_turns")
        if "initial_turn_tainted" not in turn_cols:
            with op.batch_alter_table("conversation_turns") as batch:
                batch.add_column(
                    sa.Column("initial_turn_tainted", sa.Boolean(), nullable=False, server_default=sa.false())
                )

    # 10. Automatic SQL-only data migration from user_friend_personas (zero disk I/O)
    _migrate_friend_personas(bind)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Drop pulse_events
    if inspector.has_table("pulse_events"):
        ev_indexes = _index_names(inspector, "pulse_events")
        if "ix_pulse_events_created_at" in ev_indexes:
            op.drop_index("ix_pulse_events_created_at", table_name="pulse_events")
        if "ix_pulse_events_user_id" in ev_indexes:
            op.drop_index("ix_pulse_events_user_id", table_name="pulse_events")
        op.drop_table("pulse_events")

    # 2. Drop pulse_preference_weights
    if inspector.has_table("pulse_preference_weights"):
        if "ix_pulse_preference_weights_user" in _index_names(inspector, "pulse_preference_weights"):
            op.drop_index("ix_pulse_preference_weights_user", table_name="pulse_preference_weights")
        op.drop_table("pulse_preference_weights")

    # 3. Drop pulse_feedback_signals
    if inspector.has_table("pulse_feedback_signals"):
        if "ix_pulse_feedback_signals_user" in _index_names(inspector, "pulse_feedback_signals"):
            op.drop_index("ix_pulse_feedback_signals_user", table_name="pulse_feedback_signals")
        op.drop_table("pulse_feedback_signals")

    # 4. Drop pulse_observation_cursors
    if inspector.has_table("pulse_observation_cursors"):
        if "ix_pulse_observation_cursors_user" in _index_names(inspector, "pulse_observation_cursors"):
            op.drop_index("ix_pulse_observation_cursors_user", table_name="pulse_observation_cursors")
        op.drop_table("pulse_observation_cursors")

    # 5. Drop pulse_initiatives
    if inspector.has_table("pulse_initiatives"):
        init_indexes = _index_names(inspector, "pulse_initiatives")
        if "ix_pulse_initiatives_dedupe" in init_indexes:
            op.drop_index("ix_pulse_initiatives_dedupe", table_name="pulse_initiatives")
        if "ix_pulse_initiatives_pulse_state" in init_indexes:
            op.drop_index("ix_pulse_initiatives_pulse_state", table_name="pulse_initiatives")
        if "ix_pulse_initiatives_user_created" in init_indexes:
            op.drop_index("ix_pulse_initiatives_user_created", table_name="pulse_initiatives")
        op.drop_table("pulse_initiatives")

    # 6. Drop pulse_objectives
    if inspector.has_table("pulse_objectives"):
        if "ix_pulse_objectives_user_pulse_status" in _index_names(inspector, "pulse_objectives"):
            op.drop_index("ix_pulse_objectives_user_pulse_status", table_name="pulse_objectives")
        op.drop_table("pulse_objectives")

    # 7. Revert friend_session_watches & conversation_turns
    if inspector.has_table("friend_session_watches"):
        if "ix_friend_session_watches_pulse" in _index_names(inspector, "friend_session_watches"):
            op.drop_index("ix_friend_session_watches_pulse", table_name="friend_session_watches")
        watch_cols = _column_names(inspector, "friend_session_watches")
        drop_watch_cols = [c for c in ("initiative_id", "pulse_id") if c in watch_cols]
        if drop_watch_cols:
            with op.batch_alter_table("friend_session_watches") as batch:
                for col in drop_watch_cols:
                    batch.drop_column(col)

    if inspector.has_table("conversation_turns"):
        turn_cols = _column_names(inspector, "conversation_turns")
        if "initial_turn_tainted" in turn_cols:
            with op.batch_alter_table("conversation_turns") as batch:
                batch.drop_column("initial_turn_tainted")

    # 8. Drop user_language_preferences
    if inspector.has_table("user_language_preferences"):
        op.drop_table("user_language_preferences")

    # 9 & 10. Drop pulse_instances indexes and table
    if inspector.has_table("pulse_instances"):
        pulse_indexes = _index_names(inspector, "pulse_instances")
        if "uq_pulse_instances_one_primary_per_user" in pulse_indexes:
            op.drop_index("uq_pulse_instances_one_primary_per_user", table_name="pulse_instances")
        if "ix_pulse_instances_user" in pulse_indexes:
            op.drop_index("ix_pulse_instances_user", table_name="pulse_instances")
        op.drop_table("pulse_instances")
