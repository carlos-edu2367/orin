"""Add Pulse Muse experience schema: message metadata, feed instructions, objective tracking, feed_item kind, and pulse_action_resolutions.

Revision ID: 0086_pulse_muse_experience
Revises: 0085_discord_multi_pulse_and_mobile_push
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0086_pulse_muse_experience"
down_revision = "0085_discord_multi_pulse_and_mobile_push"
branch_labels = None
depends_on = None

_OLD_INITIATIVE_KIND_CK = (
    "kind IN ('discovery', 'proposal', 'investigation', 'code_preparation', "
    "'blocked_followup', 'objective_suggestion', 'daily_digest')"
)
_NEW_INITIATIVE_KIND_CK = (
    "kind IN ('discovery', 'proposal', 'investigation', 'code_preparation', "
    "'blocked_followup', 'objective_suggestion', 'daily_digest', 'feed_item')"
)
_OBJ_CATEGORY_CK = (
    "category IN ('health', 'relationships', 'finance', 'career', 'interests', 'productivity', 'custom')"
)
_OBJ_CADENCE_CK = "cadence_minutes IS NULL OR (cadence_minutes >= 15 AND cadence_minutes <= 43200)"
_OBJ_CHECK_STATUS_CK = (
    "last_check_status IS NULL OR last_check_status IN "
    "('success', 'partial', 'failed', 'unsupported', 'needs_execution')"
)
_ACTION_RES_STATUS_CK = "status IN ('processing', 'dispatch_pending', 'completed', 'failed')"
_ACTION_RES_EXEC_STATUS_CK = (
    "execution_status IS NULL OR execution_status IN ('approved', 'queued', 'running', 'failed')"
)


def _column_map(inspector: sa.Inspector, table_name: str) -> dict[str, dict[str, object]]:
    return {col["name"]: col for col in inspector.get_columns(table_name)}


def _index_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}


def _check_constraints(inspector: sa.Inspector, table_name: str) -> dict[str, str]:
    return {
        str(ck["name"]): str(ck.get("sqltext") or "")
        for ck in inspector.get_check_constraints(table_name)
        if ck.get("name")
    }


def _create_pulse_action_resolutions_table() -> None:
    op.create_table(
        "pulse_action_resolutions",
        sa.Column("resolution_id", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(255), nullable=False),
        sa.Column("pulse_id", sa.String(64), nullable=False),
        sa.Column("message_id", sa.String(255), nullable=False),
        sa.Column("group_id", sa.String(64), nullable=False),
        sa.Column("option_id", sa.String(64), nullable=False),
        sa.Column("lease_token", sa.Text(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("state_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("execution_status", sa.String(24), nullable=True),
        sa.Column("result_json", sa.Text(), nullable=True),
        sa.Column("error_message", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["pulse_id"],
            ["pulse_instances.pulse_id"],
            name="fk_pulse_action_resolutions_pulse_id",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "message_id",
            "group_id",
            name="uq_pulse_action_resolutions_msg_group",
        ),
        sa.CheckConstraint(
            _ACTION_RES_STATUS_CK,
            name="ck_pulse_action_resolutions_status",
        ),
        sa.CheckConstraint(
            _ACTION_RES_EXEC_STATUS_CK,
            name="ck_pulse_action_resolutions_exec_status",
        ),
    )


def _pulse_objectives_table(*, with_0086: bool) -> sa.Table:
    md = sa.MetaData()
    cols: list[sa.SchemaItem] = [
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
    ]
    if with_0086:
        cols.extend(
            [
                sa.Column("category", sa.String(32), nullable=False, server_default="custom"),
                sa.Column("cadence_minutes", sa.Integer(), nullable=True),
                sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
                sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True),
                sa.Column("last_check_summary", sa.String(500), nullable=True),
                sa.Column("last_check_status", sa.String(24), nullable=True),
                sa.Column("last_check_evidence_json", sa.Text(), nullable=False, server_default="[]"),
                sa.Column("tracking_config_json", sa.Text(), nullable=False, server_default="{}"),
            ]
        )
    cols.extend(
        [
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
        ]
    )
    if with_0086:
        cols.extend(
            [
                sa.CheckConstraint(_OBJ_CATEGORY_CK, name="ck_pulse_objectives_category"),
                sa.CheckConstraint(_OBJ_CADENCE_CK, name="ck_pulse_objectives_cadence"),
                sa.CheckConstraint(_OBJ_CHECK_STATUS_CK, name="ck_pulse_objectives_check_status"),
            ]
        )
    tbl = sa.Table("pulse_objectives", md, *cols)
    sa.Index(
        "ix_pulse_objectives_user_pulse_status",
        tbl.c.user_id,
        tbl.c.pulse_id,
        tbl.c.status,
    )
    return tbl


def _pulse_initiatives_table(*, with_0086: bool) -> sa.Table:
    md = sa.MetaData()
    cols: list[sa.SchemaItem] = [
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
    ]
    if with_0086:
        cols.append(sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"))
    cols.extend(
        [
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_pulse_initiatives_pulse_id",
                ondelete="CASCADE",
            ),
            sa.CheckConstraint(
                _NEW_INITIATIVE_KIND_CK if with_0086 else _OLD_INITIATIVE_KIND_CK,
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
        ]
    )
    tbl = sa.Table("pulse_initiatives", md, *cols)
    sa.Index("ix_pulse_initiatives_user_created", tbl.c.user_id, tbl.c.created_at)
    sa.Index("ix_pulse_initiatives_pulse_state", tbl.c.pulse_id, tbl.c.state)
    sa.Index("ix_pulse_initiatives_dedupe", tbl.c.pulse_id, tbl.c.dedupe_key, tbl.c.created_at)
    return tbl


def _pulse_instances_table_0086() -> sa.Table:
    md = sa.MetaData()
    tbl = sa.Table(
        "pulse_instances",
        md,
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
        sa.Column("feed_instructions", sa.Text(), nullable=True),
        sa.Column("feed_instructions_dismissed", sa.Boolean(), nullable=False, server_default=sa.false()),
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
    sa.Index("ix_pulse_instances_user", tbl.c.user_id)
    sa.Index(
        "uq_pulse_instances_one_primary_per_user",
        tbl.c.user_id,
        unique=True,
        sqlite_where=sa.text("is_primary = 1"),
        postgresql_where=sa.text("is_primary = true"),
    )
    return tbl


def _conversation_messages_table_0086() -> sa.Table:
    md = sa.MetaData()
    tbl = sa.Table(
        "conversation_messages",
        md,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("message_id", sa.String(255), nullable=False, unique=True),
        sa.Column("conversation_id", sa.String(255), nullable=False),
        sa.Column("turn_id", sa.String(255), nullable=True),
        sa.Column("user_id", sa.String(255), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.String(16000), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("retryable", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=True),
        sa.UniqueConstraint("conversation_id", "sequence", name="uq_conversation_message_sequence"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_conversation_message_role"),
    )
    sa.Index("ix_conversation_messages_history", tbl.c.conversation_id, tbl.c.sequence)
    return tbl


def _upgrade_offline_sqlite() -> None:
    # 1. conversation_messages
    op.add_column("conversation_messages", sa.Column("metadata_json", sa.Text(), nullable=True))

    # 2. pulse_instances
    op.add_column("pulse_instances", sa.Column("feed_instructions", sa.Text(), nullable=True))
    op.add_column(
        "pulse_instances",
        sa.Column("feed_instructions_dismissed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    # 3. pulse_objectives (batch recreate so SQLite never emits ALTER TABLE ... ADD CONSTRAINT)
    with op.batch_alter_table(
        "pulse_objectives",
        recreate="always",
        copy_from=_pulse_objectives_table(with_0086=False),
    ) as batch:
        batch.add_column(sa.Column("category", sa.String(32), nullable=False, server_default="custom"))
        batch.add_column(sa.Column("cadence_minutes", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("last_check_summary", sa.String(500), nullable=True))
        batch.add_column(sa.Column("last_check_status", sa.String(24), nullable=True))
        batch.add_column(
            sa.Column("last_check_evidence_json", sa.Text(), nullable=False, server_default="[]")
        )
        batch.add_column(
            sa.Column("tracking_config_json", sa.Text(), nullable=False, server_default="{}")
        )
        batch.create_check_constraint("ck_pulse_objectives_category", _OBJ_CATEGORY_CK)
        batch.create_check_constraint("ck_pulse_objectives_cadence", _OBJ_CADENCE_CK)
        batch.create_check_constraint("ck_pulse_objectives_check_status", _OBJ_CHECK_STATUS_CK)
    op.create_index(
        "ix_pulse_objectives_due_check",
        "pulse_objectives",
        ["user_id", "status", "next_check_at"],
    )

    # 4. pulse_initiatives (batch recreate so SQLite never emits ALTER TABLE ... DROP/ADD CONSTRAINT)
    with op.batch_alter_table(
        "pulse_initiatives",
        recreate="always",
        copy_from=_pulse_initiatives_table(with_0086=False),
    ) as batch:
        batch.add_column(sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"))
        batch.drop_constraint("ck_pulse_initiatives_kind", type_="check")
        batch.create_check_constraint("ck_pulse_initiatives_kind", _NEW_INITIATIVE_KIND_CK)

    # 5. pulse_action_resolutions
    _create_pulse_action_resolutions_table()
    op.create_index(
        "ix_pulse_action_resolutions_user_pulse",
        "pulse_action_resolutions",
        ["user_id", "pulse_id", "created_at"],
    )
    op.create_index(
        "ix_pulse_action_resolutions_dispatch_pending",
        "pulse_action_resolutions",
        ["status", "updated_at"],
    )


def _upgrade_offline() -> None:
    if context.get_context().dialect.name == "sqlite":
        _upgrade_offline_sqlite()
        return

    # 1. conversation_messages
    op.add_column("conversation_messages", sa.Column("metadata_json", sa.Text(), nullable=True))

    # 2. pulse_instances
    op.add_column("pulse_instances", sa.Column("feed_instructions", sa.Text(), nullable=True))
    op.add_column(
        "pulse_instances",
        sa.Column("feed_instructions_dismissed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )

    # 3. pulse_objectives
    op.add_column(
        "pulse_objectives",
        sa.Column("category", sa.String(32), nullable=False, server_default="custom"),
    )
    op.add_column("pulse_objectives", sa.Column("cadence_minutes", sa.Integer(), nullable=True))
    op.add_column("pulse_objectives", sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pulse_objectives", sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pulse_objectives", sa.Column("last_check_summary", sa.String(500), nullable=True))
    op.add_column("pulse_objectives", sa.Column("last_check_status", sa.String(24), nullable=True))
    op.add_column(
        "pulse_objectives",
        sa.Column("last_check_evidence_json", sa.Text(), nullable=False, server_default="[]"),
    )
    op.add_column(
        "pulse_objectives",
        sa.Column("tracking_config_json", sa.Text(), nullable=False, server_default="{}"),
    )
    op.create_check_constraint("ck_pulse_objectives_category", "pulse_objectives", _OBJ_CATEGORY_CK)
    op.create_check_constraint("ck_pulse_objectives_cadence", "pulse_objectives", _OBJ_CADENCE_CK)
    op.create_check_constraint("ck_pulse_objectives_check_status", "pulse_objectives", _OBJ_CHECK_STATUS_CK)
    op.create_index(
        "ix_pulse_objectives_due_check",
        "pulse_objectives",
        ["user_id", "status", "next_check_at"],
    )

    # 4. pulse_initiatives
    op.add_column(
        "pulse_initiatives",
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
    )
    op.drop_constraint("ck_pulse_initiatives_kind", "pulse_initiatives", type_="check")
    op.create_check_constraint("ck_pulse_initiatives_kind", "pulse_initiatives", _NEW_INITIATIVE_KIND_CK)

    # 5. pulse_action_resolutions
    _create_pulse_action_resolutions_table()
    op.create_index(
        "ix_pulse_action_resolutions_user_pulse",
        "pulse_action_resolutions",
        ["user_id", "pulse_id", "created_at"],
    )
    op.create_index(
        "ix_pulse_action_resolutions_dispatch_pending",
        "pulse_action_resolutions",
        ["status", "updated_at"],
    )


def _downgrade_offline_sqlite() -> None:
    # 5. Drop pulse_action_resolutions
    op.drop_index("ix_pulse_action_resolutions_dispatch_pending", table_name="pulse_action_resolutions")
    op.drop_index("ix_pulse_action_resolutions_user_pulse", table_name="pulse_action_resolutions")
    op.drop_table("pulse_action_resolutions")

    # 4. pulse_initiatives (convert feed_item -> discovery before restoring constraint in batch)
    op.execute(sa.text("UPDATE pulse_initiatives SET kind = 'discovery' WHERE kind = 'feed_item'"))
    with op.batch_alter_table(
        "pulse_initiatives",
        recreate="always",
        copy_from=_pulse_initiatives_table(with_0086=True),
    ) as batch:
        batch.drop_constraint("ck_pulse_initiatives_kind", type_="check")
        batch.create_check_constraint("ck_pulse_initiatives_kind", _OLD_INITIATIVE_KIND_CK)
        batch.drop_column("metadata_json")

    # 3. pulse_objectives
    op.drop_index("ix_pulse_objectives_due_check", table_name="pulse_objectives")
    with op.batch_alter_table(
        "pulse_objectives",
        recreate="always",
        copy_from=_pulse_objectives_table(with_0086=True),
    ) as batch:
        batch.drop_constraint("ck_pulse_objectives_check_status", type_="check")
        batch.drop_constraint("ck_pulse_objectives_cadence", type_="check")
        batch.drop_constraint("ck_pulse_objectives_category", type_="check")
        batch.drop_column("tracking_config_json")
        batch.drop_column("last_check_evidence_json")
        batch.drop_column("last_check_status")
        batch.drop_column("last_check_summary")
        batch.drop_column("next_check_at")
        batch.drop_column("last_checked_at")
        batch.drop_column("cadence_minutes")
        batch.drop_column("category")

    # 2. pulse_instances
    with op.batch_alter_table(
        "pulse_instances",
        recreate="always",
        copy_from=_pulse_instances_table_0086(),
    ) as batch:
        batch.drop_column("feed_instructions_dismissed")
        batch.drop_column("feed_instructions")

    # 1. conversation_messages
    with op.batch_alter_table(
        "conversation_messages",
        recreate="always",
        copy_from=_conversation_messages_table_0086(),
    ) as batch:
        batch.drop_column("metadata_json")


def _downgrade_offline() -> None:
    if context.get_context().dialect.name == "sqlite":
        _downgrade_offline_sqlite()
        return

    # 5. Drop pulse_action_resolutions
    op.drop_index("ix_pulse_action_resolutions_dispatch_pending", table_name="pulse_action_resolutions")
    op.drop_index("ix_pulse_action_resolutions_user_pulse", table_name="pulse_action_resolutions")
    op.drop_table("pulse_action_resolutions")

    # 4. pulse_initiatives (convert feed_item -> discovery before restoring constraint)
    op.execute(sa.text("UPDATE pulse_initiatives SET kind = 'discovery' WHERE kind = 'feed_item'"))
    op.drop_constraint("ck_pulse_initiatives_kind", "pulse_initiatives", type_="check")
    op.create_check_constraint("ck_pulse_initiatives_kind", "pulse_initiatives", _OLD_INITIATIVE_KIND_CK)
    op.drop_column("pulse_initiatives", "metadata_json")

    # 3. pulse_objectives
    op.drop_index("ix_pulse_objectives_due_check", table_name="pulse_objectives")
    op.drop_constraint("ck_pulse_objectives_check_status", "pulse_objectives", type_="check")
    op.drop_constraint("ck_pulse_objectives_cadence", "pulse_objectives", type_="check")
    op.drop_constraint("ck_pulse_objectives_category", "pulse_objectives", type_="check")
    op.drop_column("pulse_objectives", "tracking_config_json")
    op.drop_column("pulse_objectives", "last_check_evidence_json")
    op.drop_column("pulse_objectives", "last_check_status")
    op.drop_column("pulse_objectives", "last_check_summary")
    op.drop_column("pulse_objectives", "next_check_at")
    op.drop_column("pulse_objectives", "last_checked_at")
    op.drop_column("pulse_objectives", "cadence_minutes")
    op.drop_column("pulse_objectives", "category")

    # 2. pulse_instances
    op.drop_column("pulse_instances", "feed_instructions_dismissed")
    op.drop_column("pulse_instances", "feed_instructions")

    # 1. conversation_messages
    op.drop_column("conversation_messages", "metadata_json")


def upgrade() -> None:
    if context.is_offline_mode():
        _upgrade_offline()
        return

    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. conversation_messages
    if inspector.has_table("conversation_messages"):
        msg_cols = _column_map(inspector, "conversation_messages")
        if "metadata_json" not in msg_cols:
            with op.batch_alter_table("conversation_messages", recreate="auto") as batch:
                batch.add_column(sa.Column("metadata_json", sa.Text(), nullable=True))

    # 2. pulse_instances
    if inspector.has_table("pulse_instances"):
        inst_cols = _column_map(inspector, "pulse_instances")
        need_inst = "feed_instructions" not in inst_cols or "feed_instructions_dismissed" not in inst_cols
        if need_inst:
            with op.batch_alter_table("pulse_instances", recreate="auto") as batch:
                if "feed_instructions" not in inst_cols:
                    batch.add_column(sa.Column("feed_instructions", sa.Text(), nullable=True))
                if "feed_instructions_dismissed" not in inst_cols:
                    batch.add_column(
                        sa.Column(
                            "feed_instructions_dismissed",
                            sa.Boolean(),
                            nullable=False,
                            server_default=sa.false(),
                        )
                    )

    # 3. pulse_objectives
    if inspector.has_table("pulse_objectives"):
        obj_cols = _column_map(inspector, "pulse_objectives")
        obj_checks = _check_constraints(inspector, "pulse_objectives")
        new_obj_cols = (
            "category",
            "cadence_minutes",
            "last_checked_at",
            "next_check_at",
            "last_check_summary",
            "last_check_status",
            "last_check_evidence_json",
            "tracking_config_json",
        )
        need_obj_alter = (
            any(col not in obj_cols for col in new_obj_cols)
            or "ck_pulse_objectives_category" not in obj_checks
            or "ck_pulse_objectives_cadence" not in obj_checks
            or "ck_pulse_objectives_check_status" not in obj_checks
        )
        if need_obj_alter:
            with op.batch_alter_table("pulse_objectives", recreate="auto") as batch:
                if "category" not in obj_cols:
                    batch.add_column(
                        sa.Column("category", sa.String(32), nullable=False, server_default="custom")
                    )
                if "cadence_minutes" not in obj_cols:
                    batch.add_column(sa.Column("cadence_minutes", sa.Integer(), nullable=True))
                if "last_checked_at" not in obj_cols:
                    batch.add_column(sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True))
                if "next_check_at" not in obj_cols:
                    batch.add_column(sa.Column("next_check_at", sa.DateTime(timezone=True), nullable=True))
                if "last_check_summary" not in obj_cols:
                    batch.add_column(sa.Column("last_check_summary", sa.String(500), nullable=True))
                if "last_check_status" not in obj_cols:
                    batch.add_column(sa.Column("last_check_status", sa.String(24), nullable=True))
                if "last_check_evidence_json" not in obj_cols:
                    batch.add_column(
                        sa.Column("last_check_evidence_json", sa.Text(), nullable=False, server_default="[]")
                    )
                if "tracking_config_json" not in obj_cols:
                    batch.add_column(
                        sa.Column("tracking_config_json", sa.Text(), nullable=False, server_default="{}")
                    )
                if "ck_pulse_objectives_category" not in obj_checks:
                    batch.create_check_constraint("ck_pulse_objectives_category", _OBJ_CATEGORY_CK)
                if "ck_pulse_objectives_cadence" not in obj_checks:
                    batch.create_check_constraint("ck_pulse_objectives_cadence", _OBJ_CADENCE_CK)
                if "ck_pulse_objectives_check_status" not in obj_checks:
                    batch.create_check_constraint("ck_pulse_objectives_check_status", _OBJ_CHECK_STATUS_CK)

        inspector = sa.inspect(bind)
        if "ix_pulse_objectives_due_check" not in _index_names(inspector, "pulse_objectives"):
            op.create_index(
                "ix_pulse_objectives_due_check",
                "pulse_objectives",
                ["user_id", "status", "next_check_at"],
            )

    # 4. pulse_initiatives
    if inspector.has_table("pulse_initiatives"):
        init_cols = _column_map(inspector, "pulse_initiatives")
        init_checks = _check_constraints(inspector, "pulse_initiatives")
        kind_ck_sql = init_checks.get("ck_pulse_initiatives_kind", "")
        need_kind_ck = "feed_item" not in kind_ck_sql
        need_meta = "metadata_json" not in init_cols
        if need_meta or need_kind_ck:
            with op.batch_alter_table("pulse_initiatives", recreate="auto") as batch:
                if need_meta:
                    batch.add_column(
                        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}")
                    )
                if need_kind_ck:
                    if "ck_pulse_initiatives_kind" in init_checks:
                        batch.drop_constraint("ck_pulse_initiatives_kind", type_="check")
                    batch.create_check_constraint("ck_pulse_initiatives_kind", _NEW_INITIATIVE_KIND_CK)

    # 5. pulse_action_resolutions
    inspector = sa.inspect(bind)
    if not inspector.has_table("pulse_action_resolutions"):
        _create_pulse_action_resolutions_table()

    inspector = sa.inspect(bind)
    res_indexes = _index_names(inspector, "pulse_action_resolutions")
    if "ix_pulse_action_resolutions_user_pulse" not in res_indexes:
        op.create_index(
            "ix_pulse_action_resolutions_user_pulse",
            "pulse_action_resolutions",
            ["user_id", "pulse_id", "created_at"],
        )
    if "ix_pulse_action_resolutions_dispatch_pending" not in res_indexes:
        op.create_index(
            "ix_pulse_action_resolutions_dispatch_pending",
            "pulse_action_resolutions",
            ["status", "updated_at"],
        )


def downgrade() -> None:
    if context.is_offline_mode():
        _downgrade_offline()
        return

    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 5. Drop pulse_action_resolutions
    if inspector.has_table("pulse_action_resolutions"):
        res_indexes = _index_names(inspector, "pulse_action_resolutions")
        if "ix_pulse_action_resolutions_dispatch_pending" in res_indexes:
            op.drop_index("ix_pulse_action_resolutions_dispatch_pending", table_name="pulse_action_resolutions")
        if "ix_pulse_action_resolutions_user_pulse" in res_indexes:
            op.drop_index("ix_pulse_action_resolutions_user_pulse", table_name="pulse_action_resolutions")
        op.drop_table("pulse_action_resolutions")

    # 4. pulse_initiatives (convert feed_item -> discovery before restoring constraint)
    inspector = sa.inspect(bind)
    if inspector.has_table("pulse_initiatives"):
        op.execute(sa.text("UPDATE pulse_initiatives SET kind = 'discovery' WHERE kind = 'feed_item'"))
        init_cols = _column_map(inspector, "pulse_initiatives")
        init_checks = _check_constraints(inspector, "pulse_initiatives")
        kind_ck_sql = init_checks.get("ck_pulse_initiatives_kind", "")
        need_kind_restore = "feed_item" in kind_ck_sql
        need_drop_meta = "metadata_json" in init_cols
        if need_drop_meta or need_kind_restore:
            with op.batch_alter_table("pulse_initiatives", recreate="auto") as batch:
                if need_kind_restore:
                    batch.drop_constraint("ck_pulse_initiatives_kind", type_="check")
                    batch.create_check_constraint("ck_pulse_initiatives_kind", _OLD_INITIATIVE_KIND_CK)
                if need_drop_meta:
                    batch.drop_column("metadata_json")

    # 3. pulse_objectives
    inspector = sa.inspect(bind)
    if inspector.has_table("pulse_objectives"):
        if "ix_pulse_objectives_due_check" in _index_names(inspector, "pulse_objectives"):
            op.drop_index("ix_pulse_objectives_due_check", table_name="pulse_objectives")
        obj_cols = _column_map(inspector, "pulse_objectives")
        obj_checks = _check_constraints(inspector, "pulse_objectives")
        drop_cols = [
            col
            for col in (
                "tracking_config_json",
                "last_check_evidence_json",
                "last_check_status",
                "last_check_summary",
                "next_check_at",
                "last_checked_at",
                "cadence_minutes",
                "category",
            )
            if col in obj_cols
        ]
        drop_cks = [
            ck
            for ck in (
                "ck_pulse_objectives_check_status",
                "ck_pulse_objectives_cadence",
                "ck_pulse_objectives_category",
            )
            if ck in obj_checks
        ]
        if drop_cols or drop_cks:
            with op.batch_alter_table("pulse_objectives", recreate="auto") as batch:
                for ck in drop_cks:
                    batch.drop_constraint(ck, type_="check")
                for col in drop_cols:
                    batch.drop_column(col)

    # 2. pulse_instances
    inspector = sa.inspect(bind)
    if inspector.has_table("pulse_instances"):
        inst_cols = _column_map(inspector, "pulse_instances")
        drop_inst_cols = [
            col for col in ("feed_instructions_dismissed", "feed_instructions") if col in inst_cols
        ]
        if drop_inst_cols:
            with op.batch_alter_table("pulse_instances", recreate="auto") as batch:
                for col in drop_inst_cols:
                    batch.drop_column(col)

    # 1. conversation_messages
    inspector = sa.inspect(bind)
    if inspector.has_table("conversation_messages"):
        msg_cols = _column_map(inspector, "conversation_messages")
        if "metadata_json" in msg_cols:
            with op.batch_alter_table("conversation_messages", recreate="auto") as batch:
                batch.drop_column("metadata_json")
