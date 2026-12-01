"""Add annotations JSON column to mcp_server_tools (Onda 2, R-18)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0070_mcp_tool_annotations"
down_revision = "0069_compaction_telemetry"
branch_labels = None
depends_on = None

TABLE_NAME = "mcp_server_tools"
COLUMN_NAME = "annotations"


def _column_names(bind, table: str) -> set[str]:
    inspector = sa.inspect(bind)
    if table not in inspector.get_table_names():
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    cols = _column_names(bind, TABLE_NAME)
    if not cols or COLUMN_NAME in cols:
        return
    op.add_column(TABLE_NAME, sa.Column(COLUMN_NAME, sa.JSON(), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    cols = _column_names(bind, TABLE_NAME)
    if COLUMN_NAME in cols:
        with op.batch_alter_table(TABLE_NAME) as batch_op:
            batch_op.drop_column(COLUMN_NAME)
