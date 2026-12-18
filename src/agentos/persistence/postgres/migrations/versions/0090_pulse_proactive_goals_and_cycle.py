"""Add goal-mining provenance/fingerprint/review columns to pulse_objectives and last_cycle_json to pulse_instances.

Revision ID: 0090_pulse_proactive_goals_and_cycle
Revises: 0089_conversation_orin_pc
Create Date: 2026-12-18
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0090_pulse_proactive_goals_and_cycle"
down_revision = "0089_conversation_orin_pc"
branch_labels = None
depends_on = None

_INSTANCES_TABLE = "pulse_instances"
_OBJECTIVES_TABLE = "pulse_objectives"
_FINGERPRINT_INDEX = "uq_pulse_objectives_user_pulse_fingerprint"
_NEXT_REVIEW_INDEX = "ix_pulse_objectives_next_review"


def _has_column(table: str, column: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return False
    return any(col["name"] == column for col in inspector.get_columns(table))


def _has_index(table: str, index_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return False
    return any(idx.get("name") == index_name for idx in inspector.get_indexes(table))


def _has_check_constraint(table: str, constraint_name: str) -> bool:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return False
    return any(ck.get("name") == constraint_name for ck in inspector.get_check_constraints(table))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table(_INSTANCES_TABLE):
        with op.batch_alter_table(_INSTANCES_TABLE, recreate="auto") as batch:
            if not _has_column(_INSTANCES_TABLE, "last_cycle_json"):
                batch.add_column(sa.Column("last_cycle_json", sa.Text(), nullable=True))
            if _has_check_constraint(_INSTANCES_TABLE, "ck_pulse_instances_mascot_family"):
                batch.drop_constraint("ck_pulse_instances_mascot_family", type_="check")
            batch.create_check_constraint(
                "ck_pulse_instances_mascot_family",
                "mascot_family IN ('orb', 'mascot', 'plush')",
            )

    if inspector.has_table(_OBJECTIVES_TABLE):
        had_origin_col = _has_column(_OBJECTIVES_TABLE, "origin")
        # Use recreate="auto" so PostgreSQL applies native ALTER TABLE without full-table rewrite,
        # while SQLite transparently rebuilds when altering CHECK constraints.
        with op.batch_alter_table(_OBJECTIVES_TABLE, recreate="auto") as batch:
            if not had_origin_col:
                batch.add_column(
                    sa.Column(
                        "origin",
                        sa.String(24),
                        nullable=False,
                        server_default="user",
                    )
                )
            if not _has_column(_OBJECTIVES_TABLE, "evidence_quote"):
                batch.add_column(sa.Column("evidence_quote", sa.String(240), nullable=True))
            if not _has_column(_OBJECTIVES_TABLE, "source_ref"):
                batch.add_column(sa.Column("source_ref", sa.String(500), nullable=True))
            if not _has_column(_OBJECTIVES_TABLE, "next_review_at"):
                batch.add_column(sa.Column("next_review_at", sa.DateTime(timezone=True), nullable=True))
            if not _has_column(_OBJECTIVES_TABLE, "fingerprint"):
                batch.add_column(sa.Column("fingerprint", sa.String(128), nullable=True))

            if _has_check_constraint(_OBJECTIVES_TABLE, "ck_pulse_objectives_status"):
                batch.drop_constraint("ck_pulse_objectives_status", type_="check")
            batch.create_check_constraint(
                "ck_pulse_objectives_status",
                "status IN ('suggested', 'active', 'paused', 'completed', 'archived', 'rejected')",
            )
            if not _has_check_constraint(_OBJECTIVES_TABLE, "ck_pulse_objectives_origin"):
                batch.create_check_constraint(
                    "ck_pulse_objectives_origin",
                    "origin IN ('instruction_file', 'memory', 'conversation', 'user', 'inferred')",
                )

        # Backfill existing inferred objectives from default 'user' to 'inferred'.
        if not had_origin_col and _has_column(_OBJECTIVES_TABLE, "source_kind"):
            op.execute(
                sa.text(
                    "UPDATE pulse_objectives SET origin = 'inferred' "
                    "WHERE source_kind = 'inferred' AND origin = 'user'"
                )
            )

        if not _has_index(_OBJECTIVES_TABLE, _FINGERPRINT_INDEX):
            op.create_index(
                _FINGERPRINT_INDEX,
                _OBJECTIVES_TABLE,
                ["user_id", "pulse_id", "fingerprint"],
                unique=True,
                sqlite_where=sa.text("fingerprint IS NOT NULL"),
                postgresql_where=sa.text("fingerprint IS NOT NULL"),
            )
        if not _has_index(_OBJECTIVES_TABLE, _NEXT_REVIEW_INDEX):
            op.create_index(
                _NEXT_REVIEW_INDEX,
                _OBJECTIVES_TABLE,
                ["user_id", "pulse_id", "status", "next_review_at"],
                unique=False,
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table(_OBJECTIVES_TABLE):
        if _has_index(_OBJECTIVES_TABLE, _NEXT_REVIEW_INDEX):
            op.drop_index(_NEXT_REVIEW_INDEX, table_name=_OBJECTIVES_TABLE)
        if _has_index(_OBJECTIVES_TABLE, _FINGERPRINT_INDEX):
            op.drop_index(_FINGERPRINT_INDEX, table_name=_OBJECTIVES_TABLE)

        # Normalize any 'rejected' rows to 'archived' before restoring the narrower check constraint.
        op.execute(
            sa.text("UPDATE pulse_objectives SET status = 'archived' WHERE status = 'rejected'")
        )

        with op.batch_alter_table(_OBJECTIVES_TABLE, recreate="auto") as batch:
            if _has_check_constraint(_OBJECTIVES_TABLE, "ck_pulse_objectives_origin"):
                batch.drop_constraint("ck_pulse_objectives_origin", type_="check")
            if _has_check_constraint(_OBJECTIVES_TABLE, "ck_pulse_objectives_status"):
                batch.drop_constraint("ck_pulse_objectives_status", type_="check")
            batch.create_check_constraint(
                "ck_pulse_objectives_status",
                "status IN ('suggested', 'active', 'paused', 'completed', 'archived')",
            )
            for col in ("fingerprint", "next_review_at", "source_ref", "evidence_quote", "origin"):
                if _has_column(_OBJECTIVES_TABLE, col):
                    batch.drop_column(col)

    if inspector.has_table(_INSTANCES_TABLE):
        op.execute(
            sa.text("UPDATE pulse_instances SET mascot_family = 'mascot' WHERE mascot_family = 'plush'")
        )
        with op.batch_alter_table(_INSTANCES_TABLE, recreate="auto") as batch:
            if _has_check_constraint(_INSTANCES_TABLE, "ck_pulse_instances_mascot_family"):
                batch.drop_constraint("ck_pulse_instances_mascot_family", type_="check")
            batch.create_check_constraint(
                "ck_pulse_instances_mascot_family",
                "mascot_family IN ('orb', 'mascot')",
            )
            if _has_column(_INSTANCES_TABLE, "last_cycle_json"):
                batch.drop_column("last_cycle_json")
