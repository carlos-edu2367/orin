"""Add iss_required column to mcp_oauth_clients for RFC 9207 issuer verification (R-62).

Revision ID: 0075_mcp_oauth_iss_required
Revises: 0074_web_search_settings
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0075_mcp_oauth_iss_required"
down_revision = "0074_web_search_settings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("mcp_oauth_clients"):
        cols = {col["name"] for col in inspector.get_columns("mcp_oauth_clients")}
        if "iss_required" not in cols:
            with op.batch_alter_table("mcp_oauth_clients") as batch:
                batch.add_column(
                    sa.Column("iss_required", sa.Boolean(), nullable=False, server_default=sa.false())
                )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("mcp_oauth_clients"):
        cols = {col["name"] for col in inspector.get_columns("mcp_oauth_clients")}
        if "iss_required" in cols:
            with op.batch_alter_table("mcp_oauth_clients") as batch:
                batch.drop_column("iss_required")
