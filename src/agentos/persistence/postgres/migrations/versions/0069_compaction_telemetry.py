"""Add compaction telemetry columns to conversation_compact_boundaries (Onda 1, R-11)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0069_compaction_telemetry"
down_revision = "0068_user_agent_access_mode"
branch_labels = None
depends_on = None

TABLE_NAME = "conversation_compact_boundaries"
COLUMNS = (
    "context_window_tokens",
    "max_context_tokens",
    "char_cap",
)


def _column_names(bind, table: str) -> set[str]:
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _column_names(bind, TABLE_NAME)
    if not cols:
        return
    for col_name in COLUMNS:
        if col_name not in cols:
            op.add_column(TABLE_NAME, sa.Column(col_name, sa.Integer(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    cols = _column_names(bind, TABLE_NAME)
    present = [col_name for col_name in COLUMNS if col_name in cols]
    if present:
        with op.batch_alter_table(TABLE_NAME) as batch_op:
            for col_name in reversed(present):
                batch_op.drop_column(col_name)
