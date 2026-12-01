"""Add audit attempt columns to tool_activity_events and initiator_kind to conversation_turns (R-21/R-23)."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0071_audit_attempts_and_initiator_kind"
down_revision = "0070_mcp_tool_annotations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    turn_cols = {col["name"] for col in inspector.get_columns("conversation_turns")}
    if "initiator_kind" not in turn_cols:
        op.add_column(
            "conversation_turns",
            sa.Column("initiator_kind", sa.String(length=32), nullable=False, server_default="person"),
        )

    tool_cols = {col["name"] for col in inspector.get_columns("tool_activity_events")}
    for col_name, col_type in (
        ("conversation_id", sa.String(length=255)),
        ("turn_id", sa.String(length=255)),
        ("attempt_id", sa.String(length=64)),
        ("initiator_kind", sa.String(length=32)),
    ):
        if col_name not in tool_cols:
            op.add_column("tool_activity_events", sa.Column(col_name, col_type, nullable=True))

    indexes = {idx["name"] for idx in inspector.get_indexes("tool_activity_events")}
    if "ix_tool_activity_attempt" not in indexes:
        op.create_index(
            "ix_tool_activity_attempt",
            "tool_activity_events",
            ["conversation_id", "attempt_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    indexes = {idx["name"] for idx in inspector.get_indexes("tool_activity_events")}
    if "ix_tool_activity_attempt" in indexes:
        op.drop_index("ix_tool_activity_attempt", table_name="tool_activity_events")

    tool_cols = {col["name"] for col in inspector.get_columns("tool_activity_events")}
    to_drop = [c for c in ("initiator_kind", "attempt_id", "turn_id", "conversation_id") if c in tool_cols]
    if to_drop:
        with op.batch_alter_table("tool_activity_events") as batch_op:
            for col_name in to_drop:
                batch_op.drop_column(col_name)

    turn_cols = {col["name"] for col in inspector.get_columns("conversation_turns")}
    if "initiator_kind" in turn_cols:
        with op.batch_alter_table("conversation_turns") as batch_op:
            batch_op.drop_column("initiator_kind")
