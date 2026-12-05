"""Add composite (user_id, id) index on conversation_activity_events for global SSE high-water queries.

Revision ID: 0081_activity_user_id_index
Revises: 0080_discord_channel_routes
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0081_activity_user_id_index"
down_revision = "0080_discord_channel_routes"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_conversation_activity_user_id_cursor"
TABLE_NAME = "conversation_activity_events"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return
    existing = {ix["name"] for ix in inspector.get_indexes(TABLE_NAME)}
    if INDEX_NAME not in existing:
        op.create_index(INDEX_NAME, TABLE_NAME, ["user_id", "id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return
    existing = {ix["name"] for ix in inspector.get_indexes(TABLE_NAME)}
    if INDEX_NAME in existing:
        op.drop_index(INDEX_NAME, table_name=TABLE_NAME)
