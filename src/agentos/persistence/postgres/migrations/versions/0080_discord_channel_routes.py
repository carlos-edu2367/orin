"""Create discord_channel_routes table for persistent channel/thread conversation routing (Onda 3 / Etapa 3.22 / R-71).

Revision ID: 0080_discord_channel_routes
Revises: 0079_browser_handoff_requests
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0080_discord_channel_routes"
down_revision = "0079_browser_handoff_requests"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("discord_channel_routes"):
        op.create_table(
            "discord_channel_routes",
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("channel_id", sa.String(64), nullable=False),
            sa.Column("thread_id", sa.String(64), nullable=False, server_default=""),
            sa.Column("conversation_id", sa.String(255), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint(
                "user_id",
                "channel_id",
                "thread_id",
                name="pk_discord_channel_routes",
            ),
        )
        op.create_index(
            "ix_discord_channel_routes_conversation",
            "discord_channel_routes",
            ["conversation_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("discord_channel_routes"):
        op.drop_index("ix_discord_channel_routes_conversation", table_name="discord_channel_routes")
        op.drop_table("discord_channel_routes")
