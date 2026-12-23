"""Add user_theme_state and user_theme_css_approvals tables for custom themes.

Revision ID: 0092_user_themes
Revises: 0091_cli_provider_accounts
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0092_user_themes"
down_revision = "0091_cli_provider_accounts"
branch_labels = None
depends_on = None


def _has_table(table: str) -> bool:
    return sa.inspect(op.get_bind()).has_table(table)


def upgrade() -> None:
    if not _has_table("user_theme_state"):
        op.create_table(
            "user_theme_state",
            sa.Column("user_id", sa.String(255), primary_key=True),
            sa.Column("general_ref", sa.String(80), nullable=True),
            sa.Column("chat_ref", sa.String(80), nullable=True),
            sa.Column("code_ref", sa.String(80), nullable=True),
            sa.Column("pulse_ref", sa.String(80), nullable=True),
            sa.Column(
                "use_theme_layout",
                sa.Boolean(),
                nullable=False,
                server_default=sa.true(),
            ),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    if not _has_table("user_theme_css_approvals"):
        op.create_table(
            "user_theme_css_approvals",
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("theme_id", sa.String(80), nullable=False),
            sa.Column("css_sha256", sa.String(64), nullable=False),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint(
                "user_id",
                "theme_id",
                "css_sha256",
                name="pk_user_theme_css_approvals",
            ),
        )


def downgrade() -> None:
    if _has_table("user_theme_css_approvals"):
        op.drop_table("user_theme_css_approvals")

    if _has_table("user_theme_state"):
        op.drop_table("user_theme_state")
