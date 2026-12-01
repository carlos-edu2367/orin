"""Add web_search_settings table for user-configurable web search (Onda 2 / R-38).

Revision ID: 0074_web_search_settings
Revises: 0073_schedule_fatigue_and_runs
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0074_web_search_settings"
down_revision = "0073_schedule_fatigue_and_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("web_search_settings"):
        op.create_table(
            "web_search_settings",
            sa.Column("user_id", sa.String(255), primary_key=True),
            sa.Column("provider", sa.String(32), nullable=False, server_default="brave"),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("api_key_ciphertext", sa.Text(), nullable=True),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("web_search_settings"):
        op.drop_table("web_search_settings")
