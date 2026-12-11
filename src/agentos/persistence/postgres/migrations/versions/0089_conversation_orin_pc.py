"""Link conversations to Orin PC and store per-turn Orin PC context on user messages.

Revision ID: 0089_conversation_orin_pc
Revises: 0088_queue_person_authority
Create Date: 2026-12-10
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0089_conversation_orin_pc"
down_revision = "0088_queue_person_authority"
branch_labels = None
depends_on = None

_CONVERSATIONS_TABLE = "conversations"
_CONVERSATIONS_COLUMN = "orin_pc_linked"
_MESSAGES_TABLE = "conversation_messages"
_MESSAGES_COLUMN = "orin_pc_context"


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return False
    return any(col["name"] == column for col in inspector.get_columns(table))


def upgrade() -> None:
    if not _has_column(_CONVERSATIONS_TABLE, _CONVERSATIONS_COLUMN):
        with op.batch_alter_table(_CONVERSATIONS_TABLE, recreate="auto") as batch:
            batch.add_column(
                sa.Column(
                    _CONVERSATIONS_COLUMN,
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                )
            )
    if not _has_column(_MESSAGES_TABLE, _MESSAGES_COLUMN):
        with op.batch_alter_table(_MESSAGES_TABLE, recreate="auto") as batch:
            batch.add_column(
                sa.Column(
                    _MESSAGES_COLUMN,
                    sa.Text(),
                    nullable=True,
                )
            )


def downgrade() -> None:
    if _has_column(_MESSAGES_TABLE, _MESSAGES_COLUMN):
        with op.batch_alter_table(_MESSAGES_TABLE, recreate="auto") as batch:
            batch.drop_column(_MESSAGES_COLUMN)
    if _has_column(_CONVERSATIONS_TABLE, _CONVERSATIONS_COLUMN):
        with op.batch_alter_table(_CONVERSATIONS_TABLE, recreate="auto") as batch:
            batch.drop_column(_CONVERSATIONS_COLUMN)
