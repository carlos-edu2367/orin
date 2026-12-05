"""Add Discord Multi-Pulse routing, cross-channel notification deliveries, presence heartbeats, and mobile push columns.

Revision ID: 0085_discord_multi_pulse_and_mobile_push
Revises: 0084_pulse_core_and_friend_migration
Create Date: 2026-12-04
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0085_discord_multi_pulse_and_mobile_push"
down_revision = "0084_pulse_core_and_friend_migration"
branch_labels = None
depends_on = None

_OLD_BINDING_ACTION_CK = "action_kind IN ('ask_user', 'plan_decision', 'tool_permission', 'stop_session')"
_NEW_BINDING_ACTION_CK = (
    "action_kind IN ('ask_user', 'plan_decision', 'tool_permission', 'stop_session', "
    "'pulse_initiative_decision', 'pulse_objective_confirm')"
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


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Create discord_pulse_routes
    if not inspector.has_table("discord_pulse_routes"):
        op.create_table(
            "discord_pulse_routes",
            sa.Column("route_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("delivery_mode", sa.String(16), nullable=False, server_default="dm"),
            sa.Column("guild_id", sa.String(64), nullable=True),
            sa.Column("channel_id", sa.String(64), nullable=True),
            sa.Column("thread_id", sa.String(64), nullable=True),
            sa.Column("dedicated_bot_token_ciphertext", sa.Text(), nullable=True),
            sa.Column("dedicated_bot_token_hint", sa.String(32), nullable=True),
            sa.Column("dedicated_bot_application_id", sa.String(64), nullable=True),
            sa.Column("dedicated_bot_user_id", sa.String(64), nullable=True),
            sa.Column("dedicated_bot_username", sa.String(120), nullable=True),
            sa.Column("voice_reply_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_discord_pulse_routes_pulse",
                ondelete="CASCADE",
            ),
            sa.UniqueConstraint("user_id", "pulse_id", name="uq_discord_pulse_routes_user_pulse"),
            sa.CheckConstraint(
                "delivery_mode IN ('dm', 'channel', 'thread')",
                name="ck_discord_pulse_routes_mode",
            ),
        )
    inspector = sa.inspect(bind)
    route_indexes = _index_names(inspector, "discord_pulse_routes")
    if "ix_discord_pulse_routes_user" not in route_indexes:
        op.create_index("ix_discord_pulse_routes_user", "discord_pulse_routes", ["user_id"])
    if "ix_discord_pulse_routes_channel" not in route_indexes:
        op.create_index("ix_discord_pulse_routes_channel", "discord_pulse_routes", ["user_id", "channel_id"])

    # 2. Create pulse_notification_deliveries
    if not inspector.has_table("pulse_notification_deliveries"):
        op.create_table(
            "pulse_notification_deliveries",
            sa.Column("delivery_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("pulse_id", sa.String(64), nullable=False),
            sa.Column("initiative_id", sa.String(64), nullable=True),
            sa.Column("event_id", sa.String(64), nullable=False),
            sa.Column("channel_kind", sa.String(24), nullable=False),
            sa.Column("urgency", sa.String(16), nullable=False, server_default="normal"),
            sa.Column("target_ref", sa.String(128), nullable=False),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("external_channel_id", sa.String(64), nullable=True),
            sa.Column("external_message_id", sa.String(64), nullable=True),
            sa.Column("payload_summary_json", sa.Text(), nullable=True),
            sa.Column("scheduled_after", sa.DateTime(timezone=True), nullable=True),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("resolved_via", sa.String(24), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(
                ["pulse_id"],
                ["pulse_instances.pulse_id"],
                name="fk_pulse_notif_deliveries_pulse",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["initiative_id"],
                ["pulse_initiatives.initiative_id"],
                name="fk_pulse_notif_deliveries_initiative",
                ondelete="SET NULL",
            ),
            sa.UniqueConstraint("event_id", name="uq_pulse_notif_deliveries_event_id"),
            sa.CheckConstraint(
                "channel_kind IN ('web', 'discord', 'mobile_push', 'mobile_stream')",
                name="ck_pulse_notif_deliveries_channel",
            ),
            sa.CheckConstraint(
                "urgency IN ('immediate', 'normal', 'digest')",
                name="ck_pulse_notif_deliveries_urgency",
            ),
            sa.CheckConstraint(
                "status IN ('pending', 'grace_delayed', 'queued_digest', 'sending', 'sent', "
                "'resolved', 'failed', 'suppressed')",
                name="ck_pulse_notif_deliveries_status",
            ),
        )
    inspector = sa.inspect(bind)
    delivery_indexes = _index_names(inspector, "pulse_notification_deliveries")
    if "uq_pulse_notif_deliveries_init_target" not in delivery_indexes:
        op.create_index(
            "uq_pulse_notif_deliveries_init_target",
            "pulse_notification_deliveries",
            ["user_id", "initiative_id", "channel_kind", "target_ref"],
            unique=True,
            sqlite_where=sa.text("initiative_id IS NOT NULL"),
            postgresql_where=sa.text("initiative_id IS NOT NULL"),
        )
    if "ix_pulse_notif_deliveries_user_status" not in delivery_indexes:
        op.create_index(
            "ix_pulse_notif_deliveries_user_status",
            "pulse_notification_deliveries",
            ["user_id", "status", "scheduled_after"],
        )
    if "ix_pulse_notif_deliveries_initiative" not in delivery_indexes:
        op.create_index(
            "ix_pulse_notif_deliveries_initiative",
            "pulse_notification_deliveries",
            ["user_id", "initiative_id"],
        )

    # 3. Create user_presence_heartbeats
    if not inspector.has_table("user_presence_heartbeats"):
        op.create_table(
            "user_presence_heartbeats",
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("surface", sa.String(32), nullable=False),
            sa.Column("client_id", sa.String(64), nullable=False),
            sa.Column("active_conversation_id", sa.String(255), nullable=True),
            sa.Column("window_focused", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("user_id", "surface", "client_id", name="pk_user_presence_heartbeats"),
            sa.CheckConstraint(
                "surface IN ('web', 'desktop', 'mobile', 'discord')",
                name="ck_user_presence_surface",
            ),
        )
    inspector = sa.inspect(bind)
    if "ix_user_presence_user_surface_seen" not in _index_names(inspector, "user_presence_heartbeats"):
        op.create_index(
            "ix_user_presence_user_surface_seen",
            "user_presence_heartbeats",
            ["user_id", "surface", "last_seen_at"],
        )

    # 4. Alter discord_interaction_bindings
    if inspector.has_table("discord_interaction_bindings"):
        binding_cols = _column_map(inspector, "discord_interaction_bindings")
        binding_checks = _check_constraints(inspector, "discord_interaction_bindings")
        conv_not_null = binding_cols.get("target_conversation_id", {}).get("nullable") is False
        turn_not_null = binding_cols.get("target_turn_id", {}).get("nullable") is False
        action_ck_sql = binding_checks.get("ck_discord_interaction_bindings_action_kind", "")
        need_ck_update = (
            "pulse_initiative_decision" not in action_ck_sql
            or "pulse_objective_confirm" not in action_ck_sql
        )
        if conv_not_null or turn_not_null or need_ck_update:
            with op.batch_alter_table("discord_interaction_bindings", recreate="auto") as batch:
                if conv_not_null:
                    batch.alter_column(
                        "target_conversation_id",
                        existing_type=sa.String(255),
                        nullable=True,
                    )
                if turn_not_null:
                    batch.alter_column(
                        "target_turn_id",
                        existing_type=sa.String(255),
                        nullable=True,
                    )
                if need_ck_update:
                    if "ck_discord_interaction_bindings_action_kind" in binding_checks:
                        batch.drop_constraint(
                            "ck_discord_interaction_bindings_action_kind",
                            type_="check",
                        )
                    batch.create_check_constraint(
                        "ck_discord_interaction_bindings_action_kind",
                        _NEW_BINDING_ACTION_CK,
                    )
        inspector = sa.inspect(bind)
        if "ix_discord_interaction_bindings_user_message" not in _index_names(
            inspector, "discord_interaction_bindings"
        ):
            op.create_index(
                "ix_discord_interaction_bindings_user_message",
                "discord_interaction_bindings",
                ["user_id", "discord_message_id"],
            )

    # 5. Alter security_devices
    if inspector.has_table("security_devices"):
        dev_cols = _column_map(inspector, "security_devices")
        dev_checks = _check_constraints(inspector, "security_devices")
        need_dev_alter = (
            any(
                col not in dev_cols
                for col in (
                    "push_mode",
                    "push_endpoint_url",
                    "push_urgency_policy",
                    "push_locale",
                    "push_updated_at",
                )
            )
            or "ck_security_devices_push_mode" not in dev_checks
            or "ck_security_devices_push_urgency" not in dev_checks
        )
        if need_dev_alter:
            with op.batch_alter_table("security_devices", recreate="auto") as batch:
                if "push_mode" not in dev_cols:
                    batch.add_column(
                        sa.Column("push_mode", sa.String(24), nullable=False, server_default="relay")
                    )
                if "push_endpoint_url" not in dev_cols:
                    batch.add_column(sa.Column("push_endpoint_url", sa.Text(), nullable=True))
                if "push_urgency_policy" not in dev_cols:
                    batch.add_column(
                        sa.Column(
                            "push_urgency_policy", sa.String(24), nullable=False, server_default="all"
                        )
                    )
                if "push_locale" not in dev_cols:
                    batch.add_column(sa.Column("push_locale", sa.String(16), nullable=True))
                if "push_updated_at" not in dev_cols:
                    batch.add_column(
                        sa.Column("push_updated_at", sa.DateTime(timezone=True), nullable=True)
                    )
                if "ck_security_devices_push_mode" not in dev_checks:
                    batch.create_check_constraint(
                        "ck_security_devices_push_mode",
                        "push_mode IN ('relay', 'unified_push', 'direct_sse', 'disabled')",
                    )
                if "ck_security_devices_push_urgency" not in dev_checks:
                    batch.create_check_constraint(
                        "ck_security_devices_push_urgency",
                        "push_urgency_policy IN ('all', 'approvals_only', 'urgent_only', 'muted')",
                    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Revert security_devices
    if inspector.has_table("security_devices"):
        dev_cols = _column_map(inspector, "security_devices")
        dev_checks = _check_constraints(inspector, "security_devices")
        drop_cols = [
            col
            for col in (
                "push_updated_at",
                "push_locale",
                "push_urgency_policy",
                "push_endpoint_url",
                "push_mode",
            )
            if col in dev_cols
        ]
        drop_cks = [
            ck
            for ck in ("ck_security_devices_push_urgency", "ck_security_devices_push_mode")
            if ck in dev_checks
        ]
        if drop_cols or drop_cks:
            with op.batch_alter_table("security_devices", recreate="auto") as batch:
                for ck in drop_cks:
                    batch.drop_constraint(ck, type_="check")
                for col in drop_cols:
                    batch.drop_column(col)

    # 2. Revert discord_interaction_bindings
    inspector = sa.inspect(bind)
    if inspector.has_table("discord_interaction_bindings"):
        bind.execute(
            sa.text(
                "DELETE FROM discord_interaction_bindings "
                "WHERE action_kind IN ('pulse_initiative_decision', 'pulse_objective_confirm') "
                "OR target_conversation_id IS NULL "
                "OR target_turn_id IS NULL"
            )
        )
        if "ix_discord_interaction_bindings_user_message" in _index_names(
            inspector, "discord_interaction_bindings"
        ):
            op.drop_index(
                "ix_discord_interaction_bindings_user_message",
                table_name="discord_interaction_bindings",
            )
        inspector = sa.inspect(bind)
        binding_cols = _column_map(inspector, "discord_interaction_bindings")
        binding_checks = _check_constraints(inspector, "discord_interaction_bindings")
        conv_nullable = binding_cols.get("target_conversation_id", {}).get("nullable") is not False
        turn_nullable = binding_cols.get("target_turn_id", {}).get("nullable") is not False
        action_ck_sql = binding_checks.get("ck_discord_interaction_bindings_action_kind", "")
        need_ck_revert = (
            "pulse_initiative_decision" in action_ck_sql
            or "pulse_objective_confirm" in action_ck_sql
            or "ck_discord_interaction_bindings_action_kind" not in binding_checks
        )
        if conv_nullable or turn_nullable or need_ck_revert:
            with op.batch_alter_table("discord_interaction_bindings", recreate="auto") as batch:
                if "ck_discord_interaction_bindings_action_kind" in binding_checks:
                    batch.drop_constraint(
                        "ck_discord_interaction_bindings_action_kind",
                        type_="check",
                    )
                if conv_nullable:
                    batch.alter_column(
                        "target_conversation_id",
                        existing_type=sa.String(255),
                        nullable=False,
                    )
                if turn_nullable:
                    batch.alter_column(
                        "target_turn_id",
                        existing_type=sa.String(255),
                        nullable=False,
                    )
                batch.create_check_constraint(
                    "ck_discord_interaction_bindings_action_kind",
                    _OLD_BINDING_ACTION_CK,
                )

    # 3. Drop user_presence_heartbeats
    inspector = sa.inspect(bind)
    if inspector.has_table("user_presence_heartbeats"):
        if "ix_user_presence_user_surface_seen" in _index_names(inspector, "user_presence_heartbeats"):
            op.drop_index("ix_user_presence_user_surface_seen", table_name="user_presence_heartbeats")
        op.drop_table("user_presence_heartbeats")

    # 4. Drop pulse_notification_deliveries
    inspector = sa.inspect(bind)
    if inspector.has_table("pulse_notification_deliveries"):
        delivery_indexes = _index_names(inspector, "pulse_notification_deliveries")
        for idx_name in (
            "ix_pulse_notif_deliveries_initiative",
            "ix_pulse_notif_deliveries_user_status",
            "uq_pulse_notif_deliveries_init_target",
        ):
            if idx_name in delivery_indexes:
                op.drop_index(idx_name, table_name="pulse_notification_deliveries")
        op.drop_table("pulse_notification_deliveries")

    # 5. Drop discord_pulse_routes
    inspector = sa.inspect(bind)
    if inspector.has_table("discord_pulse_routes"):
        route_indexes = _index_names(inspector, "discord_pulse_routes")
        for idx_name in ("ix_discord_pulse_routes_channel", "ix_discord_pulse_routes_user"):
            if idx_name in route_indexes:
                op.drop_index(idx_name, table_name="discord_pulse_routes")
        op.drop_table("discord_pulse_routes")
