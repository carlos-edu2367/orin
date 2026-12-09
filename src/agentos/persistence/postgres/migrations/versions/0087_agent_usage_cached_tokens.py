"""Add cached_input_tokens to conversation_agent_usage so /goal can count real (non-cached) input tokens.

Revision ID: 0087_agent_usage_cached_tokens
Revises: 0086_pulse_muse_experience
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0087_agent_usage_cached_tokens"
down_revision = "0086_pulse_muse_experience"
branch_labels = None
depends_on = None

TABLE_NAME = "conversation_agent_usage"
COLUMN_NAME = "cached_input_tokens"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return
    cols = {col["name"] for col in inspector.get_columns(TABLE_NAME)}
    if COLUMN_NAME not in cols:
        with op.batch_alter_table(TABLE_NAME) as batch_op:
            batch_op.add_column(sa.Column(COLUMN_NAME, sa.Integer(), nullable=True, server_default="0"))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if TABLE_NAME not in inspector.get_table_names():
        return
    cols = {col["name"] for col in inspector.get_columns(TABLE_NAME)}
    if COLUMN_NAME in cols:
        with op.batch_alter_table(TABLE_NAME) as batch_op:
            batch_op.drop_column(COLUMN_NAME)
