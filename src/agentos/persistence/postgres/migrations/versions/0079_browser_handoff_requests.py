"""Add browser_handoff_requests and browser_cdp_sessions tables (Onda 3 / Etapa 3.13 / R-42).

Revision ID: 0079_browser_handoff_requests
Revises: 0078_scheduled_chat_tasks_goal_bridge
Create Date: 2026-12-02
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0079_browser_handoff_requests"
down_revision = "0078_scheduled_chat_tasks_goal_bridge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("browser_handoff_requests"):
        op.create_table(
            "browser_handoff_requests",
            sa.Column("request_id", sa.String(64), primary_key=True),
            sa.Column("conversation_id", sa.String(255), nullable=False),
            sa.Column("turn_id", sa.String(255), nullable=False),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("kind", sa.String(16), nullable=False),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("source", sa.String(16), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("field_label", sa.String(255), nullable=True),
            sa.Column("field_ref", sa.String(128), nullable=True),
            sa.Column("snapshot_id", sa.String(64), nullable=True),
            sa.Column("secret_ending", sa.String(32), nullable=True),
            sa.Column("held_by", sa.String(255), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(
            "ix_browser_handoff_requests_conv_status",
            "browser_handoff_requests",
            ["conversation_id", "status"],
        )

    if not inspector.has_table("browser_cdp_sessions"):
        op.create_table(
            "browser_cdp_sessions",
            sa.Column("conversation_id", sa.String(255), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("cdp_port", sa.Integer(), nullable=False),
            sa.Column("proxy_port", sa.Integer(), nullable=False),
            sa.Column("worker_control_port", sa.Integer(), nullable=False),
            sa.Column("control_token_ciphertext", sa.Text(), nullable=False),
            sa.Column("latest_snapshot_id", sa.String(64), nullable=True),
            sa.Column("pid", sa.Integer(), nullable=False),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("browser_cdp_sessions"):
        op.drop_table("browser_cdp_sessions")
    if inspector.has_table("browser_handoff_requests"):
        op.drop_index("ix_browser_handoff_requests_conv_status", table_name="browser_handoff_requests")
        op.drop_table("browser_handoff_requests")
