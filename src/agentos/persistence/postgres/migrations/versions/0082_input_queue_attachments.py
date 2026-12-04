"""Add attachments_json column to conversation_input_queue so queued messages support file/media attachments.

Revision ID: 0082_input_queue_attachments
Revises: 0081_activity_user_id_index
Create Date: 2026-12-04
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0082_input_queue_attachments"
down_revision = "0081_activity_user_id_index"
branch_labels = None
depends_on = None

TABLE_NAME = "conversation_input_queue"
COLUMN_NAME = "attachments_json"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return
    cols = {col["name"] for col in inspector.get_columns(TABLE_NAME)}
    if COLUMN_NAME not in cols:
        op.add_column(TABLE_NAME, sa.Column(COLUMN_NAME, sa.Text(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return
    cols = {col["name"] for col in inspector.get_columns(TABLE_NAME)}
    if COLUMN_NAME in cols:
        with op.batch_alter_table(TABLE_NAME) as batch_op:
            batch_op.drop_column(COLUMN_NAME)
