"""Add server devices, pairing codes, magic invites, stream tickets, shared AI pool and user locale/mode preferences.

Revision ID: 0083_server_devices_invites_and_shared_pool
Revises: 0082_input_queue_attachments
Create Date: 2026-12-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0083_server_devices_invites_and_shared_pool"
down_revision = "0082_input_queue_attachments"
branch_labels = None
depends_on = None


def _column_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {col["name"] for col in inspector.get_columns(table_name)}


def _index_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {idx["name"] for idx in inspector.get_indexes(table_name) if idx.get("name")}


def _check_constraint_names(inspector: sa.Inspector, table_name: str) -> set[str]:
    return {ck["name"] for ck in inspector.get_check_constraints(table_name) if ck.get("name")}


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    # 1. Alter users: ui_locale, preferred_language, experience_mode + check constraint
    if inspector.has_table("users"):
        existing_user_cols = _column_names(inspector, "users")
        existing_checks = _check_constraint_names(inspector, "users")
        added_ui_locale = "ui_locale" not in existing_user_cols
        need_users_alter = (
            added_ui_locale
            or "preferred_language" not in existing_user_cols
            or "experience_mode" not in existing_user_cols
            or "ck_users_experience_mode" not in existing_checks
        )
        if need_users_alter:
            with op.batch_alter_table("users") as batch:
                if added_ui_locale:
                    batch.add_column(sa.Column("ui_locale", sa.String(16), nullable=False, server_default="en"))
                if "preferred_language" not in existing_user_cols:
                    batch.add_column(sa.Column("preferred_language", sa.String(32), nullable=False, server_default="auto"))
                if "experience_mode" not in existing_user_cols:
                    batch.add_column(sa.Column("experience_mode", sa.String(16), nullable=False, server_default="auto"))
                if "ck_users_experience_mode" not in existing_checks:
                    batch.create_check_constraint(
                        "ck_users_experience_mode",
                        "experience_mode IN ('auto', 'standard', 'developer')",
                    )
            if added_ui_locale:
                # Preserve visual compatibility for pre-existing 0.14.x accounts on upgrade.
                bind.execute(sa.text("UPDATE users SET ui_locale = 'pt-BR'"))

    # 2. Alter security_pats: name, token_prefix, last_used_at, expires_at
    if inspector.has_table("security_pats"):
        existing_pat_cols = _column_names(inspector, "security_pats")
        need_pats_alter = any(
            col not in existing_pat_cols for col in ("name", "token_prefix", "last_used_at", "expires_at")
        )
        if need_pats_alter:
            with op.batch_alter_table("security_pats") as batch:
                if "name" not in existing_pat_cols:
                    batch.add_column(sa.Column("name", sa.String(128), nullable=False, server_default="API Key"))
                if "token_prefix" not in existing_pat_cols:
                    batch.add_column(sa.Column("token_prefix", sa.String(24), nullable=False, server_default="orin_pat_"))
                if "last_used_at" not in existing_pat_cols:
                    batch.add_column(sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
                if "expires_at" not in existing_pat_cols:
                    batch.add_column(sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))

    # 3. Create security_devices
    if not inspector.has_table("security_devices"):
        op.create_table(
            "security_devices",
            sa.Column("device_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("device_name", sa.String(128), nullable=False),
            sa.Column("platform", sa.String(32), nullable=False),
            sa.Column("public_key_pem", sa.Text(), nullable=True),
            sa.Column("token_family_id", sa.String(64), nullable=False),
            sa.Column("current_refresh_digest", sa.String(64), nullable=False),
            sa.Column("previous_refresh_digest", sa.String(64), nullable=True),
            sa.Column("access_token_digest", sa.String(64), nullable=False),
            sa.Column("access_expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("refresh_expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("scopes", sa.JSON(), nullable=False),
            sa.Column("push_token_ciphertext", sa.Text(), nullable=True),
            sa.Column("last_ip", sa.String(64), nullable=True),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("current_refresh_digest", name="uq_security_devices_refresh"),
        )
        op.create_index("ix_security_devices_user", "security_devices", ["user_id"])
        op.create_index("ix_security_devices_access", "security_devices", ["access_token_digest"])

    # 4. Create security_pairing_codes
    if not inspector.has_table("security_pairing_codes"):
        op.create_table(
            "security_pairing_codes",
            sa.Column("pairing_id", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("code_digest", sa.String(64), nullable=False),
            sa.Column("scopes", sa.JSON(), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("code_digest", name="uq_security_pairing_codes_digest"),
        )
        op.create_index("ix_security_pairing_codes_user", "security_pairing_codes", ["user_id"])

    # 5. Create security_invites
    if not inspector.has_table("security_invites"):
        op.create_table(
            "security_invites",
            sa.Column("invite_id", sa.String(64), primary_key=True),
            sa.Column("created_by_user_id", sa.String(255), nullable=False),
            sa.Column("token_digest", sa.String(64), nullable=False),
            sa.Column("suggested_display_name", sa.String(128), nullable=True),
            sa.Column("role", sa.String(16), nullable=False, server_default="member"),
            sa.Column("default_ui_locale", sa.String(16), nullable=False, server_default="en"),
            sa.Column("default_preferred_language", sa.String(32), nullable=False, server_default="auto"),
            sa.Column("use_shared_ai_pool", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("daily_budget_usd", sa.Numeric(10, 4), nullable=True),
            sa.Column("max_uses", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("uses_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("accepted_user_id", sa.String(255), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("token_digest", name="uq_security_invites_token"),
            sa.CheckConstraint("role IN ('admin', 'member')", name="ck_security_invites_role"),
        )

    # 5b. Create security_invite_acceptances
    if not inspector.has_table("security_invite_acceptances"):
        op.create_table(
            "security_invite_acceptances",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("invite_id", sa.String(64), nullable=False),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("use_shared_ai_pool", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("daily_budget_usd", sa.Numeric(10, 4), nullable=True),
            sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("user_id", name="uq_security_invite_acceptances_user"),
        )
        op.create_index("ix_security_invite_acceptances_invite", "security_invite_acceptances", ["invite_id"])

    # 6. Create security_stream_tickets
    if not inspector.has_table("security_stream_tickets"):
        op.create_table(
            "security_stream_tickets",
            sa.Column("ticket_digest", sa.String(64), primary_key=True),
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("credential_ref", sa.String(255), nullable=False),
            sa.Column("scopes", sa.JSON(), nullable=False),
            sa.Column("purpose", sa.String(64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        )

    # 7. Create instance_shared_providers
    if not inspector.has_table("instance_shared_providers"):
        op.create_table(
            "instance_shared_providers",
            sa.Column("provider", sa.String(32), primary_key=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("api_key_ciphertext", sa.Text(), nullable=True),
            sa.Column("base_url", sa.String(512), nullable=True),
            sa.Column("default_fast_model", sa.String(128), nullable=True),
            sa.Column("default_smart_model", sa.String(128), nullable=True),
            sa.Column("default_vision_model", sa.String(128), nullable=True),
            sa.Column("default_stt_model", sa.String(128), nullable=True),
            sa.Column("default_tts_model", sa.String(128), nullable=True),
            sa.Column("member_daily_token_limit", sa.Integer(), nullable=False, server_default="500000"),
            sa.Column("member_daily_cost_limit_usd", sa.Numeric(10, 4), nullable=False, server_default="2.0000"),
            sa.Column("updated_by_user_id", sa.String(255), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )

    # 8. Create instance_shared_usage_daily
    if not inspector.has_table("instance_shared_usage_daily"):
        op.create_table(
            "instance_shared_usage_daily",
            sa.Column("user_id", sa.String(255), nullable=False),
            sa.Column("usage_date", sa.String(10), nullable=False),
            sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
            sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.PrimaryKeyConstraint("user_id", "usage_date", name="pk_instance_shared_usage_daily"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if inspector.has_table("instance_shared_usage_daily"):
        op.drop_table("instance_shared_usage_daily")

    if inspector.has_table("instance_shared_providers"):
        op.drop_table("instance_shared_providers")

    if inspector.has_table("security_stream_tickets"):
        op.drop_table("security_stream_tickets")

    if inspector.has_table("security_invite_acceptances"):
        if "ix_security_invite_acceptances_invite" in _index_names(inspector, "security_invite_acceptances"):
            op.drop_index("ix_security_invite_acceptances_invite", table_name="security_invite_acceptances")
        op.drop_table("security_invite_acceptances")

    if inspector.has_table("security_invites"):
        op.drop_table("security_invites")

    if inspector.has_table("security_pairing_codes"):
        if "ix_security_pairing_codes_user" in _index_names(inspector, "security_pairing_codes"):
            op.drop_index("ix_security_pairing_codes_user", table_name="security_pairing_codes")
        op.drop_table("security_pairing_codes")

    if inspector.has_table("security_devices"):
        dev_indexes = _index_names(inspector, "security_devices")
        if "ix_security_devices_access" in dev_indexes:
            op.drop_index("ix_security_devices_access", table_name="security_devices")
        if "ix_security_devices_user" in dev_indexes:
            op.drop_index("ix_security_devices_user", table_name="security_devices")
        op.drop_table("security_devices")

    if inspector.has_table("security_pats"):
        pat_cols = _column_names(inspector, "security_pats")
        drop_pat_cols = [c for c in ("expires_at", "last_used_at", "token_prefix", "name") if c in pat_cols]
        if drop_pat_cols:
            with op.batch_alter_table("security_pats") as batch:
                for col in drop_pat_cols:
                    batch.drop_column(col)

    if inspector.has_table("users"):
        user_cols = _column_names(inspector, "users")
        user_checks = _check_constraint_names(inspector, "users")
        drop_user_cols = [c for c in ("experience_mode", "preferred_language", "ui_locale") if c in user_cols]
        has_ck = "ck_users_experience_mode" in user_checks
        if drop_user_cols or has_ck:
            with op.batch_alter_table("users") as batch:
                if has_ck:
                    batch.drop_constraint("ck_users_experience_mode", type_="check")
                for col in drop_user_cols:
                    batch.drop_column(col)
