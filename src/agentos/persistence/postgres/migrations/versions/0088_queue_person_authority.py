"""Record, per queued input, whether the sender held the person's authority (fase 2, rodada 3 do red team, R3-B1).

Text that Pulse or the Friend queues into a conversation must never run with the person's authority unless the sender
had it. The column says so for each row; rows from before this revision read as without it.

Revision ID: 0088_queue_person_authority
Revises: 0087_agent_usage_cached_tokens
Create Date: 2026-12-09
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0088_queue_person_authority"
down_revision = "0087_agent_usage_cached_tokens"
branch_labels = None
depends_on = None

_TABLE = "conversation_input_queue"
_COLUMN = "person_authority"


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(_TABLE):
        return False
    return any(col["name"] == _COLUMN for col in inspector.get_columns(_TABLE))


def upgrade() -> None:
    if _has_column():
        return
    with op.batch_alter_table(_TABLE, recreate="auto") as batch:
        batch.add_column(sa.Column(_COLUMN, sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    if not _has_column():
        return
    with op.batch_alter_table(_TABLE, recreate="auto") as batch:
        batch.drop_column(_COLUMN)
