"""Add pulse_instances.session_permission_mode: the person's default mode for sessions they tell a Pulse to run.

NULL keeps the automatic choice (read-only for research, ask first for code).

Revision ID: 0093_pulse_session_permission_mode
Revises: 0092_user_themes
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0093_pulse_session_permission_mode"
down_revision = "0092_user_themes"
branch_labels = None
depends_on = None

_TABLE = "pulse_instances"
_COLUMN = "session_permission_mode"


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(_TABLE) and _COLUMN in {col["name"] for col in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE) and not _has_column():
        # A plain ADD COLUMN: rebuilding the table on SQLite would touch the rows that reference it.
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(32), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column(_TABLE, _COLUMN)
