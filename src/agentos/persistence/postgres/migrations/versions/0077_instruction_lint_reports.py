"""Add instruction_lint_reports table for periodic instruction lint persistence (Onda 3 / R-50).

Revision ID: 0077_instruction_lint_reports
Revises: 0076_tool_activity_user_created_idx
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0077_instruction_lint_reports"
down_revision = "0076_tool_activity_user_created_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("instruction_lint_reports"):
        op.create_table(
            "instruction_lint_reports",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("workspace_key", sa.String(255), nullable=False),
            sa.Column("contradiction_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("report_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
    existing = {
        idx["name"]
        for idx in inspector.get_indexes("instruction_lint_reports")
        if idx.get("name")
    }
    if "ix_instruction_lint_reports_user_created" not in existing:
        op.create_index(
            "ix_instruction_lint_reports_user_created",
            "instruction_lint_reports",
            ["user_id", "created_at"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("instruction_lint_reports"):
        existing = {
            idx["name"]
            for idx in inspector.get_indexes("instruction_lint_reports")
            if idx.get("name")
        }
        if "ix_instruction_lint_reports_user_created" in existing:
            op.drop_index("ix_instruction_lint_reports_user_created", table_name="instruction_lint_reports")
        op.drop_table("instruction_lint_reports")
