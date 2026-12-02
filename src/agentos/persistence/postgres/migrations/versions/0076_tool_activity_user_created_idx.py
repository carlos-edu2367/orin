"""Add composite index (user_id, created_at) on tool_activity_events (Onda 3 / R-65, R-66).

Revision ID: 0076_tool_activity_user_created_idx
Revises: 0075_mcp_oauth_iss_required
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0076_tool_activity_user_created_idx"
down_revision = "0075_mcp_oauth_iss_required"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_tool_activity_events_user_created"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("tool_activity_events"):
        return
    existing = {idx["name"] for idx in inspector.get_indexes("tool_activity_events") if idx.get("name")}
    if INDEX_NAME not in existing:
        op.create_index(INDEX_NAME, "tool_activity_events", ["user_id", "created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("tool_activity_events"):
        return
    existing = {idx["name"] for idx in inspector.get_indexes("tool_activity_events") if idx.get("name")}
    if INDEX_NAME in existing:
        op.drop_index(INDEX_NAME, table_name="tool_activity_events")
