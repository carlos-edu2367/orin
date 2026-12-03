"""Add goal_run_id and auto_pause_on_goal_complete to scheduled_chat_tasks (Onda 3 / R-57).

Revision ID: 0078_scheduled_chat_tasks_goal_bridge
Revises: 0077_instruction_lint_reports
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0078_scheduled_chat_tasks_goal_bridge"
down_revision = "0077_instruction_lint_reports"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("scheduled_chat_tasks"):
        return
    cols = {col["name"] for col in inspector.get_columns("scheduled_chat_tasks")}
    if "goal_run_id" not in cols:
        op.add_column("scheduled_chat_tasks", sa.Column("goal_run_id", sa.String(64), nullable=True))
    if "auto_pause_on_goal_complete" not in cols:
        op.add_column(
            "scheduled_chat_tasks",
            sa.Column("auto_pause_on_goal_complete", sa.Boolean(), nullable=False, server_default=sa.true()),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("scheduled_chat_tasks"):
        return
    cols = {col["name"] for col in inspector.get_columns("scheduled_chat_tasks")}
    with op.batch_alter_table("scheduled_chat_tasks") as batch_op:
        if "auto_pause_on_goal_complete" in cols:
            batch_op.drop_column("auto_pause_on_goal_complete")
        if "goal_run_id" in cols:
            batch_op.drop_column("goal_run_id")
