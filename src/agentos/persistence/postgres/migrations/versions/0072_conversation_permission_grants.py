"""Add conversation_permission_grants table with active partial unique index (R-22)."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0072_conversation_permission_grants"
down_revision = "0071_audit_attempts_and_initiator_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "conversation_permission_grants" not in tables:
        op.create_table(
            "conversation_permission_grants",
            sa.Column("grant_id", sa.String(length=64), primary_key=True),
            sa.Column("user_id", sa.String(length=255), nullable=False),
            sa.Column("conversation_id", sa.String(length=255), nullable=False),
            sa.Column("tool_name", sa.String(length=128), nullable=False),
            sa.Column("specifier", sa.String(length=512), nullable=False),
            sa.Column("workspace_root", sa.String(length=512), nullable=False, server_default=""),
            sa.Column("mcp_server", sa.String(length=128), nullable=False, server_default=""),
            sa.Column("rule_text", sa.String(length=640), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        )
    indexes = {idx["name"] for idx in inspector.get_indexes("conversation_permission_grants")}
    if "ix_conv_perm_grants_conv" not in indexes:
        op.create_index(
            "ix_conv_perm_grants_conv",
            "conversation_permission_grants",
            ["conversation_id", "revoked_at"],
        )
    if "uq_conv_perm_grant_active" not in indexes:
        op.create_index(
            "uq_conv_perm_grant_active",
            "conversation_permission_grants",
            ["conversation_id", "tool_name", "specifier", "workspace_root", "mcp_server"],
            unique=True,
            sqlite_where=sa.text("revoked_at IS NULL"),
            postgresql_where=sa.text("revoked_at IS NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "conversation_permission_grants" in set(inspector.get_table_names()):
        indexes = {idx["name"] for idx in inspector.get_indexes("conversation_permission_grants")}
        if "uq_conv_perm_grant_active" in indexes:
            op.drop_index("uq_conv_perm_grant_active", table_name="conversation_permission_grants")
        if "ix_conv_perm_grants_conv" in indexes:
            op.drop_index("ix_conv_perm_grants_conv", table_name="conversation_permission_grants")
        op.drop_table("conversation_permission_grants")
