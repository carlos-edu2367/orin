"""Add multi-account CLI provider storage, routing preferences and conversation bindings.

Revision ID: 0091_cli_provider_accounts
Revises: 0090_pulse_proactive_goals_and_cycle
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0091_cli_provider_accounts"
down_revision = "0090_pulse_proactive_goals_and_cycle"
branch_labels = None
depends_on = None


def _has_table(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def _has_index(table: str, index_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return False
    return any(idx.get("name") == index_name for idx in inspector.get_indexes(table))


def upgrade() -> None:
    if not _has_table("cli_provider_accounts"):
        op.create_table(
            "cli_provider_accounts",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("provider", sa.String(64), nullable=False),
            sa.Column("label", sa.String(120), nullable=False),
            sa.Column("email", sa.String(256), nullable=True),
            sa.Column("account_kind", sa.String(32), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("status", sa.String(32), nullable=False, server_default="active"),
            sa.Column("cooldown_until", sa.DateTime(timezone=True), nullable=True),
            sa.Column("config_json", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("proxy_url_ciphertext", sa.Text(), nullable=True),
            sa.Column("last_quota_json", sa.Text(), nullable=True),
            sa.Column("last_health_json", sa.Text(), nullable=True),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    if not _has_index("cli_provider_accounts", "ix_cli_provider_accounts_user_provider"):
        op.create_index(
            "ix_cli_provider_accounts_user_provider",
            "cli_provider_accounts",
            ["user_id", "provider"],
        )

    if not _has_table("cli_account_routing_prefs"):
        op.create_table(
            "cli_account_routing_prefs",
            sa.Column("user_id", sa.String(255), primary_key=True),
            sa.Column("provider", sa.String(64), primary_key=True),
            sa.Column("mode", sa.String(16), nullable=False, server_default="auto"),
            sa.Column("primary_account_id", sa.String(64), nullable=True),
            sa.Column("fixed_account_id", sa.String(64), nullable=True),
            sa.Column("weekly_switch_pct", sa.Integer(), nullable=False, server_default="85"),
            sa.Column("five_hour_switch_pct", sa.Integer(), nullable=False, server_default="80"),
            sa.Column("sticky_by_conversation", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("fallback_to_local", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("stage_media_to_remote", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    if not _has_table("cli_conversation_account_bindings"):
        op.create_table(
            "cli_conversation_account_bindings",
            sa.Column("user_id", sa.String(255), primary_key=True),
            sa.Column("conversation_id", sa.String(128), primary_key=True),
            sa.Column("provider", sa.String(64), primary_key=True),
            sa.Column("mode", sa.String(16), nullable=False, server_default="inherit"),
            sa.Column("fixed_account_id", sa.String(64), nullable=True),
            sa.Column("sticky_account_id", sa.String(64), nullable=True),
            sa.Column("last_used_account_id", sa.String(64), nullable=True),
            sa.Column("last_route", sa.String(64), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    if not _has_index(
        "cli_conversation_account_bindings",
        "ix_cli_conv_account_bindings_user_provider",
    ):
        op.create_index(
            "ix_cli_conv_account_bindings_user_provider",
            "cli_conversation_account_bindings",
            ["user_id", "provider"],
        )


def downgrade() -> None:
    if _has_index(
        "cli_conversation_account_bindings",
        "ix_cli_conv_account_bindings_user_provider",
    ):
        op.drop_index(
            "ix_cli_conv_account_bindings_user_provider",
            table_name="cli_conversation_account_bindings",
        )
    if _has_table("cli_conversation_account_bindings"):
        op.drop_table("cli_conversation_account_bindings")

    if _has_table("cli_account_routing_prefs"):
        op.drop_table("cli_account_routing_prefs")

    if _has_index("cli_provider_accounts", "ix_cli_provider_accounts_user_provider"):
        op.drop_index(
            "ix_cli_provider_accounts_user_provider",
            table_name="cli_provider_accounts",
        )
    if _has_table("cli_provider_accounts"):
        op.drop_table("cli_provider_accounts")
