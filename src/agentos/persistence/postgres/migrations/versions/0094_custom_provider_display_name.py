"""Add provider_configurations.display_name: the name the person gave to a custom OpenAI-compatible provider.

NULL for the built-in providers, whose names live in the code.

Revision ID: 0094_custom_provider_display_name
Revises: 0093_pulse_session_permission_mode
Create Date: 2026-12-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0094_custom_provider_display_name"
down_revision = "0093_pulse_session_permission_mode"
branch_labels = None
depends_on = None

_TABLE = "provider_configurations"
_COLUMN = "display_name"


def _has_column() -> bool:
    inspector = sa.inspect(op.get_bind())
    return inspector.has_table(_TABLE) and _COLUMN in {col["name"] for col in inspector.get_columns(_TABLE)}


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table(_TABLE) and not _has_column():
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.String(255), nullable=True))


def downgrade() -> None:
    if _has_column():
        op.drop_column(_TABLE, _COLUMN)
