"""Add schedule fatigue counters, run observability fields and run-now idempotency key (Onda 2 / R-24, R-25).

Revision ID: 0073_schedule_fatigue_and_runs
Revises: 0072_conversation_permission_grants
Create Date: 2026-12-01
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0073_schedule_fatigue_and_runs"
down_revision = "0072_conversation_permission_grants"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    sched_cols = {col["name"] for col in inspector.get_columns("schedules")}
    for name, col in (
        ("consecutive_failures", sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0")),
        ("last_run_at", sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True)),
        ("last_status", sa.Column("last_status", sa.String(32), nullable=True)),
        ("last_error", sa.Column("last_error", sa.String(512), nullable=True)),
        ("last_turn_id", sa.Column("last_turn_id", sa.String(255), nullable=True)),
        ("auto_paused_reason", sa.Column("auto_paused_reason", sa.String(64), nullable=True)),
        ("enabled_at", sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True)),
    ):
        if name not in sched_cols:
            op.add_column("schedules", col)

    occ_cols = {col["name"] for col in inspector.get_columns("schedule_occurrences")}
    for name, col in (
        ("finished_at", sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True)),
        ("error_message", sa.Column("error_message", sa.String(512), nullable=True)),
        ("trigger_source", sa.Column("trigger_source", sa.String(32), nullable=False, server_default="schedule")),
        ("idempotency_key", sa.Column("idempotency_key", sa.String(256), nullable=True)),
    ):
        if name not in occ_cols:
            op.add_column("schedule_occurrences", col)

    existing_indexes = {idx["name"] for idx in inspector.get_indexes("schedule_occurrences")}
    if "uq_schedule_occurrence_idempotency" not in existing_indexes:
        op.create_index(
            "uq_schedule_occurrence_idempotency",
            "schedule_occurrences",
            ["schedule_id", "idempotency_key"],
            unique=True,
            sqlite_where=sa.text("idempotency_key IS NOT NULL"),
            postgresql_where=sa.text("idempotency_key IS NOT NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_indexes = {idx["name"] for idx in inspector.get_indexes("schedule_occurrences")}
    if "uq_schedule_occurrence_idempotency" in existing_indexes:
        op.drop_index("uq_schedule_occurrence_idempotency", table_name="schedule_occurrences")

    occ_cols = {col["name"] for col in inspector.get_columns("schedule_occurrences")}
    with op.batch_alter_table("schedule_occurrences") as batch_op:
        for name in ("idempotency_key", "trigger_source", "error_message", "finished_at"):
            if name in occ_cols:
                batch_op.drop_column(name)

    sched_cols = {col["name"] for col in inspector.get_columns("schedules")}
    with op.batch_alter_table("schedules") as batch_op:
        for name in (
            "enabled_at",
            "auto_paused_reason",
            "last_turn_id",
            "last_error",
            "last_status",
            "last_run_at",
            "consecutive_failures",
        ):
            if name in sched_cols:
                batch_op.drop_column(name)
