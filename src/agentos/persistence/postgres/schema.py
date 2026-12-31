from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    SmallInteger,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    desc,
    false,
    ForeignKeyConstraint,
    text,
    true,
)


metadata = MetaData()

persistence_clock = Table(
    "persistence_clock",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("revision", Integer, nullable=False),
    CheckConstraint("id = 1", name="ck_persistence_clock_singleton"),
    CheckConstraint("revision >= 0", name="ck_persistence_clock_revision_nonnegative"),
)

persistence_records = Table(
    "persistence_records",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("record_ref", String(255), nullable=False),
    Column("record_type", String(96), nullable=False),
    Column("version", Integer, nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("workspace_scope", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("correlation_id", String(255), nullable=False),
    Column("purpose", String(128), nullable=False),
    Column("actor", String(255), nullable=False),
    Column("classification", String(32), nullable=False),
    Column("data", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("record_ref", name="uq_persistence_records_record_ref"),
    UniqueConstraint(
        "record_ref", "user_id", "workspace_scope", "agent_id", "execution_id",
        "correlation_id", "purpose", "actor", name="uq_persistence_records_ownership",
    ),
    CheckConstraint("version > 0", name="ck_persistence_records_version_positive"),
    CheckConstraint(
        "classification IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'RESTRICTED')",
        name="ck_persistence_records_classification",
    ),
)
Index(
    "ix_persistence_records_scope",
    persistence_records.c.user_id,
    persistence_records.c.workspace_id,
    persistence_records.c.agent_id,
    persistence_records.c.execution_id,
    persistence_records.c.record_type,
)

persistence_audit = Table(
    "persistence_audit",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("audit_ref", String(128), nullable=False),
    Column("transaction_id", String(128), nullable=False),
    Column("record_ref", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("workspace_scope", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("correlation_id", String(255), nullable=False),
    Column("purpose", String(128), nullable=False),
    Column("actor", String(255), nullable=False),
    Column("decision", String(64), nullable=False),
    Column("resulting_version", Integer, nullable=False),
    Column("fields", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("audit_ref", name="uq_persistence_audit_ref"),
    ForeignKeyConstraint(
        ["record_ref", "user_id", "workspace_scope", "agent_id", "execution_id", "correlation_id", "purpose", "actor"],
        [
            "persistence_records.record_ref", "persistence_records.user_id",
            "persistence_records.workspace_scope", "persistence_records.agent_id",
            "persistence_records.execution_id", "persistence_records.correlation_id",
            "persistence_records.purpose", "persistence_records.actor",
        ],
        name="fk_persistence_audit_record_scope",
    ),
    CheckConstraint("resulting_version > 0", name="ck_persistence_audit_version_positive"),
)
Index("ix_persistence_audit_scope", persistence_audit.c.user_id, persistence_audit.c.workspace_id, persistence_audit.c.execution_id)

persistence_outbox = Table(
    "persistence_outbox",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("event_id", String(255), nullable=False),
    Column("transaction_id", String(128), nullable=False),
    Column("source_record_ref", String(255), nullable=False),
    Column("expected_source_version", Integer, nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("workspace_scope", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("correlation_id", String(255), nullable=False),
    Column("purpose", String(128), nullable=False),
    Column("actor", String(255), nullable=False),
    Column("classification", String(32), nullable=False),
    Column("event", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("event_id", name="uq_persistence_outbox_event_id"),
    ForeignKeyConstraint(
        ["source_record_ref", "user_id", "workspace_scope", "agent_id", "execution_id", "correlation_id", "purpose", "actor"],
        [
            "persistence_records.record_ref", "persistence_records.user_id",
            "persistence_records.workspace_scope", "persistence_records.agent_id",
            "persistence_records.execution_id", "persistence_records.correlation_id",
            "persistence_records.purpose", "persistence_records.actor",
        ],
        name="fk_persistence_outbox_source_scope",
    ),
    CheckConstraint("expected_source_version > 0", name="ck_persistence_outbox_version_positive"),
    CheckConstraint(
        "classification IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'RESTRICTED')",
        name="ck_persistence_outbox_classification",
    ),
)
Index("ix_persistence_outbox_pending", persistence_outbox.c.published_at, persistence_outbox.c.created_at)
Index("ix_persistence_outbox_scope", persistence_outbox.c.user_id, persistence_outbox.c.workspace_id, persistence_outbox.c.execution_id)

persistence_idempotency = Table(
    "persistence_idempotency",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("workspace_scope", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("correlation_id", String(255), nullable=False),
    Column("purpose", String(128), nullable=False),
    Column("actor", String(255), nullable=False),
    Column("idempotency_key", String(256), nullable=False),
    Column("fingerprint", String(128), nullable=False),
    Column("transaction_id", String(128), nullable=False),
    Column("commit_state", String(32), nullable=False),
    Column("receipt", JSON, nullable=False),
    Column("records", JSON, nullable=False),
    Column("store_revision", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint(
        "user_id",
        "workspace_scope",
        "agent_id",
        "execution_id",
        "correlation_id",
        "purpose",
        "actor",
        "idempotency_key",
        name="uq_persistence_idempotency_scope",
    ),
    CheckConstraint("store_revision >= 0", name="ck_persistence_idempotency_revision_nonnegative"),
    CheckConstraint(
        "workspace_scope = COALESCE(workspace_id, '')",
        name="ck_persistence_idempotency_workspace_scope",
    ),
    CheckConstraint(
        "commit_state IN ('COMMITTED', 'NOT_COMMITTED', 'UNKNOWN')",
        name="ck_persistence_idempotency_commit_state",
    ),
)
Index(
    "ix_persistence_idempotency_transaction",
    persistence_idempotency.c.transaction_id,
    persistence_idempotency.c.user_id,
    persistence_idempotency.c.execution_id,
)

# Operational state is explicit and durable. The local worker polls these
# records; it never decides their existence, version, or terminal state.
dispatches = Table(
    "worker_dispatches", metadata,
    Column("id", Integer, primary_key=True),
    Column("dispatch_id", String(255), nullable=False, unique=True),
    Column("execution_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("workspace_id", String(255)),
    Column("agent_id", String(255), nullable=False), Column("pool", String(32), nullable=False),
    Column("work_kind", String(64), nullable=False), Column("state", String(32), nullable=False),
    Column("version", Integer, nullable=False), Column("idempotency_key", String(256), nullable=False),
    Column("payload_ref", String(255), nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "workspace_id", "agent_id", "execution_id", "idempotency_key", name="uq_worker_dispatch_idempotency"),
    CheckConstraint("version > 0", name="ck_worker_dispatch_version"),
)
Index("ix_worker_dispatches_execution_state", dispatches.c.execution_id, dispatches.c.state)

dispatch_attempts = Table(
    "worker_dispatch_attempts", metadata,
    Column("id", Integer, primary_key=True), Column("dispatch_attempt_id", String(255), nullable=False, unique=True),
    Column("dispatch_id", String(255), nullable=False), Column("attempt_number", Integer, nullable=False),
    Column("state", String(32), nullable=False), Column("version", Integer, nullable=False),
    Column("lease_id", String(255)), Column("worker_id", String(255)), Column("fencing_token", Integer),
    Column("lease_expires_at", DateTime(timezone=True)), Column("reason_code", String(96)),
    Column("not_before", DateTime(timezone=True), nullable=False), Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["dispatch_id"], ["worker_dispatches.dispatch_id"], name="fk_worker_attempt_dispatch"),
    UniqueConstraint("dispatch_id", "attempt_number", name="uq_worker_attempt_number"),
    CheckConstraint("version > 0 AND attempt_number > 0", name="ck_worker_attempt_version"),
)
Index("ix_worker_attempts_recovery", dispatch_attempts.c.state, dispatch_attempts.c.lease_expires_at, dispatch_attempts.c.expires_at)

schedules = Table(
    "schedules", metadata,
    Column("id", Integer, primary_key=True), Column("schedule_id", String(255), nullable=False, unique=True),
    Column("user_id", String(255), nullable=False), Column("workspace_id", String(255)), Column("agent_id", String(255), nullable=False),
    Column("schedule_type", String(32), nullable=False), Column("target", JSON, nullable=False), Column("rule", JSON, nullable=False),
    Column("timezone", String(128), nullable=False), Column("policies", JSON, nullable=False), Column("state", String(32), nullable=False), Column("version", Integer, nullable=False),
    Column("next_fire_at", DateTime(timezone=True)), Column("starts_at", DateTime(timezone=True), nullable=False), Column("ends_at", DateTime(timezone=True)),
    Column("idempotency_key", String(256), nullable=False), Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("consecutive_failures", Integer, nullable=False, server_default="0"),
    Column("last_run_at", DateTime(timezone=True)),
    Column("last_status", String(32)),
    Column("last_error", String(512)),
    Column("last_turn_id", String(255)),
    Column("auto_paused_reason", String(64)),
    Column("enabled_at", DateTime(timezone=True)),
    CheckConstraint("version > 0", name="ck_schedule_version"),
)
Index("ix_schedules_due", schedules.c.state, schedules.c.next_fire_at)

schedule_occurrences = Table(
    "schedule_occurrences", metadata,
    Column("id", Integer, primary_key=True), Column("occurrence_id", String(512), nullable=False, unique=True), Column("schedule_id", String(255), nullable=False),
    Column("schedule_version", Integer, nullable=False), Column("logical_scheduled_at", DateTime(timezone=True), nullable=False),
    Column("state", String(32), nullable=False), Column("version", Integer, nullable=False), Column("state_fencing_token", Integer, nullable=False),
    Column("claim_id", String(512)), Column("claim_owner", String(255)), Column("claim_expires_at", DateTime(timezone=True)),
    Column("execution_id", String(255)), Column("dispatch_id", String(255)), Column("dispatch_attempt_count", Integer, nullable=False, server_default="0"),
    Column("reason_code", String(96)),
    Column("finished_at", DateTime(timezone=True)),
    Column("error_message", String(512)),
    Column("trigger_source", String(32), nullable=False, server_default="schedule"),
    Column("idempotency_key", String(256)),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["schedule_id"], ["schedules.schedule_id"], name="fk_occurrence_schedule"),
    UniqueConstraint("schedule_id", "schedule_version", "logical_scheduled_at", name="uq_schedule_occurrence_logical"),
    CheckConstraint("version > 0 AND state_fencing_token >= 0", name="ck_schedule_occurrence_version"),
)
Index("ix_schedule_occurrence_recovery", schedule_occurrences.c.state, schedule_occurrences.c.claim_expires_at)
Index(
    "uq_schedule_occurrence_idempotency",
    schedule_occurrences.c.schedule_id,
    schedule_occurrences.c.idempotency_key,
    unique=True,
    sqlite_where=schedule_occurrences.c.idempotency_key.is_not(None),
    postgresql_where=schedule_occurrences.c.idempotency_key.is_not(None),
)


security_pats = Table(
    "security_pats", metadata,
    Column("id", Integer, primary_key=True),
    Column("credential_ref", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("token_digest", String(64), nullable=False),
    Column("scopes", JSON, nullable=False),
    Column("revoked", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("name", String(128), nullable=False, server_default="API Key"),
    Column("token_prefix", String(24), nullable=False, server_default="orin_pat_"),
    Column("last_used_at", DateTime(timezone=True), nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("credential_ref", name="uq_security_pats_credential_ref"),
    UniqueConstraint("token_digest", name="uq_security_pats_token_digest"),
)
Index("ix_security_pats_user", security_pats.c.user_id)

security_sessions = Table(
    "security_sessions", metadata,
    Column("id", Integer, primary_key=True),
    Column("session_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("credential_ref", String(255), nullable=False),
    Column("csrf_digest", String(64), nullable=False),
    Column("scopes", JSON, nullable=False),
    Column("revoked", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True)),
    Column("last_seen_at", DateTime(timezone=True)),
    UniqueConstraint("session_id", name="uq_security_sessions_session_id"),
)
Index("ix_security_sessions_credential_ref", security_sessions.c.credential_ref)

security_revocations = Table(
    "security_revocations", metadata,
    Column("id", Integer, primary_key=True),
    Column("credential_ref", String(255), nullable=False),
    Column("epoch", Integer, nullable=False),
    UniqueConstraint("credential_ref", name="uq_security_revocations_credential_ref"),
    CheckConstraint("epoch >= 0", name="ck_security_revocations_epoch_nonnegative"),
)

security_rate_limit_hits = Table(
    "security_rate_limit_hits", metadata,
    Column("id", Integer, primary_key=True),
    Column("credential_ref", String(255), nullable=False),
    Column("action", String(128), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
)
Index("ix_security_rate_limit_window", security_rate_limit_hits.c.credential_ref, security_rate_limit_hits.c.action, security_rate_limit_hits.c.occurred_at)

users = Table(
    "users", metadata,
    Column("user_id", String(255), primary_key=True),
    Column("username", String(64), nullable=False),
    Column("display_name", String(128), nullable=False),
    Column("password_hash", String(255), nullable=False),
    Column("role", String(16), nullable=False),
    Column("active", Boolean, nullable=False, server_default="true"),
    Column("must_change_password", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("password_changed_at", DateTime(timezone=True), nullable=False),
    Column("ui_locale", String(16), nullable=False, server_default="en"),
    Column("preferred_language", String(32), nullable=False, server_default="auto"),
    Column("experience_mode", String(16), nullable=False, server_default="auto"),
    UniqueConstraint("username", name="uq_users_username"),
    CheckConstraint("role IN ('admin', 'member')", name="ck_users_role"),
    CheckConstraint("experience_mode IN ('auto', 'standard', 'developer')", name="ck_users_experience_mode"),
)

# At most one row: the digest of the one-time token that creates the first admin.
instance_setup = Table(
    "instance_setup", metadata,
    Column("id", Integer, primary_key=True),
    Column("token_digest", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

auth_login_attempts = Table(
    "auth_login_attempts", metadata,
    Column("id", Integer, primary_key=True),
    Column("key", String(320), nullable=False),
    Column("succeeded", Boolean, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
)
Index("ix_auth_login_attempts_key_time", auth_login_attempts.c.key, auth_login_attempts.c.occurred_at)


event_stream_bindings = Table(
    "event_stream_bindings", metadata,
    Column("id", Integer, primary_key=True),
    Column("stream_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("credential_ref", String(255), nullable=False),
    Column("execution_ids", JSON, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("epoch", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("stream_id", name="uq_event_stream_bindings_stream_id"),
)
Index("ix_event_stream_bindings_user", event_stream_bindings.c.user_id)


# Frontend Fase B: durable bridges for facts that do not flow through
# persistence_outbox today. Neither table has a FK to persistence_records:
# a delegation fact or a tool invocation is not a versioned "record" of an
# execution the way persistence_outbox's source_record_ref is (see
# docs/frontend/PROJECT_CLOSEOUT_ROADMAP.md, Fase B.1).
multi_agent_events = Table(
    "multi_agent_events", metadata,
    Column("id", Integer, primary_key=True),
    Column("event_id", String(255), nullable=False),
    Column("event_type", String(96), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("agent_id", String(255), nullable=True),
    Column("execution_id", String(255), nullable=True),
    Column("correlation_id", String(255), nullable=False),
    Column("causation_id", String(255), nullable=True),
    Column("sequence", Integer, nullable=True),
    Column("classification", String(32), nullable=False),
    Column("event", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("event_id", name="uq_multi_agent_events_event_id"),
)
Index("ix_multi_agent_events_scope", multi_agent_events.c.user_id, multi_agent_events.c.execution_id)

tool_activity_events = Table(
    "tool_activity_events", metadata,
    Column("id", Integer, primary_key=True),
    Column("event_id", String(255), nullable=False),
    Column("event_type", String(96), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("agent_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("correlation_id", String(255), nullable=False),
    Column("invocation_id", String(255), nullable=False),
    Column("conversation_id", String(255), nullable=True),
    Column("turn_id", String(255), nullable=True),
    Column("attempt_id", String(64), nullable=True),
    Column("initiator_kind", String(32), nullable=True),
    Column("event", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("event_id", name="uq_tool_activity_events_event_id"),
)
Index("ix_tool_activity_events_scope", tool_activity_events.c.user_id, tool_activity_events.c.execution_id)
Index("ix_tool_activity_attempt", tool_activity_events.c.conversation_id, tool_activity_events.c.attempt_id)
Index("ix_tool_activity_events_user_created", tool_activity_events.c.user_id, tool_activity_events.c.created_at)

tool_invocations = Table(
    "tool_invocations", metadata,
    Column("invocation_id", String(255), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("agent_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("correlation_id", String(255), nullable=False),
    Column("purpose", String(255), nullable=False),
    Column("actor", String(255), nullable=False),
    Column("tool_id", String(255), nullable=False),
    Column("tool_version", Integer, nullable=False),
    Column("state", String(32), nullable=False),
    Column("fingerprint", String(128), nullable=False),
    Column("outcome", JSON, nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
)
Index("ix_tool_invocations_scope", tool_invocations.c.user_id, tool_invocations.c.execution_id)


# Frontend Fase D: user-configured LLM provider credentials. There is no
# execution/agent scope for a provider configuration (it is set once per
# user, independent of any execution), so this is a dedicated table rather
# than a reuse of persistence_records's execution-shaped scope columns.
provider_configurations = Table(
    "provider_configurations", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("enabled", Boolean, nullable=False),
    # The person's name for a custom OpenAI-compatible provider; NULL for built-ins.
    Column("display_name", String(255), nullable=True),
    # Retained only for migration compatibility. New credential records never
    # store or interpret a selected model; agent revisions own that selection.
    Column("model", String(255), nullable=True),
    Column("base_url", String(2048), nullable=True),
    Column("secret_ref", String(255), nullable=False),
    # Applied to a key in provider_api_keys after a key-shaped failure
    # (401/403/429/timeout/connection) before it is tried again.
    Column("key_cooldown_seconds", Integer, nullable=False, server_default="60"),
    Column("catalog_refreshed_at", DateTime(timezone=True), nullable=True),
    Column("risk_acknowledged_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "provider", name="uq_provider_configurations_user_provider"),
)
Index("ix_provider_configurations_user", provider_configurations.c.user_id)


# Sibling of provider_configurations: N credentials per (user_id, provider),
# ordered by `position` (0 = principal, tried first on every new request).
# A key with status='cooldown' is skipped by
# PostgresProviderApiKeyAdapter.next_available_key until cooldown_until
# passes; see docs/superpowers/specs/
# 2026-08-18-multi-api-key-provider-fallback-design.md.
provider_api_keys = Table(
    "provider_api_keys", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("label", String(255), nullable=True),
    Column("api_key_ciphertext", String(8192), nullable=False),
    Column("secret_ref", String(255), nullable=False),
    Column("position", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("cooldown_until", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "provider", "position", name="uq_provider_api_keys_user_provider_position"),
)
Index("ix_provider_api_keys_user_provider", provider_api_keys.c.user_id, provider_api_keys.c.provider)


provider_model_catalog = Table(
    "provider_model_catalog", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("model_id", String(512), nullable=False),
    Column("catalog_base_url", String(2048), nullable=True),
    Column("display_name", String(512), nullable=False),
    Column("context_window", Integer, nullable=True),
    Column("capabilities", JSON, nullable=False),
    Column("input_modalities", JSON, nullable=False),
    Column("output_modalities", JSON, nullable=False),
    Column("input_per_million", String(64), nullable=True),
    Column("output_per_million", String(64), nullable=True),
    Column("route_kind", String(32), nullable=False, server_default="model"),
    Column("is_custom", Boolean, nullable=False, server_default="0"),
    Column("refreshed_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "provider", "model_id", name="uq_provider_model_catalog_scope"),
)
Index("ix_provider_model_catalog_scope", provider_model_catalog.c.user_id, provider_model_catalog.c.provider)
provider_models = provider_model_catalog


provider_model_favorites = Table(
    "provider_model_favorites", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("model_id", String(512), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "provider", "model_id", name="uq_provider_model_favorites_scope"),
)
Index("ix_provider_model_favorites_scope", provider_model_favorites.c.user_id, provider_model_favorites.c.provider)


provider_model_selections = Table(
    "provider_model_selections", metadata,
    Column("id", Integer, primary_key=True),
    Column("selection_ref", String(512), nullable=False, unique=True),
    Column("user_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("correlation_id", String(255), nullable=False),
    Column("purpose", String(128), nullable=False),
    Column("model_ref", String(1024), nullable=False),
    Column("model_revision", String(512), nullable=False),
    Column("selection", JSON, nullable=True),
    Column("requirements", JSON, nullable=True),
    Column("resolved_at", DateTime(timezone=True), nullable=False),
    Column("valid_until", DateTime(timezone=True), nullable=False),
)
Index("ix_provider_model_selections_scope", provider_model_selections.c.user_id, provider_model_selections.c.agent_id)


agent_model_configurations = Table(
    "agent_model_configurations", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("config_version", Integer, nullable=False),
    Column("provider", String(32), nullable=False),
    Column("model_id", String(512), nullable=False),
    Column("selection_ref", String(512), nullable=True),
    Column("model_revision", String(512), nullable=True),
    Column("model_profile_ref", String(1024), nullable=False),
    Column("catalog_refreshed_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "agent_id", "config_version", name="uq_agent_model_configuration_revision"),
)


conversation_prompts = Table(
    "conversation_prompts", metadata,
    Column("id", Integer, primary_key=True),
    Column("prompt_ref", String(255), nullable=False, unique=True),
    Column("user_id", String(255), nullable=False),
    Column("message", String(16000), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_conversation_prompts_user", conversation_prompts.c.user_id)

# The product conversation is deliberately separate from the opaque legacy
# prompt reference: it is the public, ordered history the chat UI rehydrates.
conversations = Table(
    "conversations", metadata,
    Column("id", Integer, primary_key=True), Column("conversation_id", String(255), nullable=False, unique=True),
    Column("user_id", String(255), nullable=False), Column("title", String(160), nullable=False),
    Column("provider", String(32), nullable=False), Column("model_id", String(512), nullable=False),
    Column("state", String(32), nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False), Column("project_id", String(255), nullable=True),
    Column("mode", String(16), nullable=False, server_default="chat"),
    Column("permission_mode", String(32), nullable=False, server_default="ask_permissions"),
    Column("orin_pc_linked", Boolean, nullable=False, server_default=false()),
)
Index("ix_conversations_user_updated", conversations.c.user_id, conversations.c.updated_at)
Index("ix_conversations_project_updated", conversations.c.project_id, conversations.c.updated_at)

projects = Table(
    "projects", metadata,
    Column("project_id", String(255), primary_key=True), Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=False, unique=True), Column("name", String(120), nullable=False),
    Column("description", String(2000), nullable=True), Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False), Column("archived_at", DateTime(timezone=True), nullable=True),
)
Index("ix_projects_user_active", projects.c.user_id, projects.c.archived_at, projects.c.updated_at)

workspace_roots = Table(
    "workspace_roots", metadata,
    Column("workspace_id", String(255), primary_key=True), Column("user_id", String(255), nullable=False),
    Column("root_path", String(4096), nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

conversation_messages = Table(
    "conversation_messages", metadata,
    Column("id", Integer, primary_key=True), Column("message_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("turn_id", String(255), nullable=True),
    Column("user_id", String(255), nullable=False), Column("role", String(16), nullable=False), Column("content", String(16000), nullable=False),
    Column("sequence", Integer, nullable=False), Column("status", String(32), nullable=False), Column("retryable", Boolean, nullable=False, server_default="false"),
    Column("metadata_json", Text(), nullable=True),
    Column("orin_pc_context", Text(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("conversation_id", "sequence", name="uq_conversation_message_sequence"),
    CheckConstraint("role IN ('user', 'assistant')", name="ck_conversation_message_role"),
)
Index("ix_conversation_messages_history", conversation_messages.c.conversation_id, conversation_messages.c.sequence)

conversation_message_commands = Table(
    "conversation_message_commands", metadata,
    Column("id", Integer, primary_key=True), Column("message_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False),
    Column("plugin_id", String(64), nullable=False), Column("command_id", String(255), nullable=False),
    Column("arguments", Text(), nullable=False), Column("expanded_body", Text(), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_conversation_message_commands_conversation", conversation_message_commands.c.conversation_id)

conversation_hook_context = Table(
    "conversation_hook_context", metadata,
    Column("id", Integer, primary_key=True), Column("conversation_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("plugin_id", String(64), nullable=False),
    Column("hook_id", String(255), nullable=False), Column("body", Text(), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("conversation_id", "hook_id", name="uq_conversation_hook_context"),
)

conversation_turns = Table(
    "conversation_turns", metadata,
    Column("id", Integer, primary_key=True), Column("turn_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False), Column("execution_id", String(255), nullable=False, unique=True),
    Column("user_message_id", String(255), nullable=False), Column("assistant_message_id", String(255), nullable=False),
    Column("provider", String(32), nullable=False), Column("model_id", String(512), nullable=False), Column("state", String(32), nullable=False),
    Column("idempotency_key", String(255), nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
    Column("scheduled_by_schedule_id", String(255), nullable=True),
    Column("initiator_kind", String(32), nullable=False, server_default="person"),
    Column("initial_turn_tainted", Boolean, nullable=False, server_default=false()),
    Column("code_mode", String(16), nullable=True),
    Column("turn_kind", String(16), nullable=True),
    # W6: the options `orin code` attached to the turn (agentos.code_mode.cli_options), as JSON; NULL otherwise.
    Column("cli_options", Text(), nullable=True),
    Column("effort", String(16), nullable=True),
    Column("started_at", DateTime(timezone=True)), Column("finished_at", DateTime(timezone=True)), Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "idempotency_key", name="uq_conversation_turn_idempotency"),
)
Index("ix_conversation_turns_conversation", conversation_turns.c.conversation_id, conversation_turns.c.created_at)
Index("ix_conversation_turns_schedule", conversation_turns.c.scheduled_by_schedule_id, conversation_turns.c.created_at)

conversation_permission_grants = Table(
    "conversation_permission_grants", metadata,
    Column("grant_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("conversation_id", String(255), nullable=False),
    Column("tool_name", String(128), nullable=False),
    Column("specifier", String(512), nullable=False),
    Column("workspace_root", String(512), nullable=False, server_default=""),
    Column("mcp_server", String(128), nullable=False, server_default=""),
    Column("rule_text", String(640), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("revoked_at", DateTime(timezone=True), nullable=True),
)
Index("ix_conv_perm_grants_conv", conversation_permission_grants.c.conversation_id, conversation_permission_grants.c.revoked_at)
Index(
    "uq_conv_perm_grant_active",
    conversation_permission_grants.c.conversation_id,
    conversation_permission_grants.c.tool_name,
    conversation_permission_grants.c.specifier,
    conversation_permission_grants.c.workspace_root,
    conversation_permission_grants.c.mcp_server,
    unique=True,
    sqlite_where=conversation_permission_grants.c.revoked_at.is_(None),
    postgresql_where=conversation_permission_grants.c.revoked_at.is_(None),
)

code_mode_runs = Table(
    "code_mode_runs", metadata,
    Column("run_id", String(255), primary_key=True), Column("execution_id", String(255), nullable=False, unique=True),
    Column("turn_id", String(255), nullable=False, unique=True), Column("conversation_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("work_kind", String(32), nullable=False),
    Column("stage", String(32), nullable=False), Column("autonomy", String(32), nullable=False),
    Column("plan_path", String(1024), nullable=True), Column("plan_versioned", Boolean(), nullable=True),
    Column("completion_kind", String(32), nullable=True), Column("caveats", Text(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index("ix_code_mode_runs_conversation", code_mode_runs.c.conversation_id, code_mode_runs.c.created_at)
Index("ix_code_mode_runs_execution", code_mode_runs.c.execution_id)

code_mode_checks = Table(
    "code_mode_checks", metadata,
    Column("check_id", String(255), primary_key=True), Column("run_id", String(255), nullable=False),
    Column("category", String(32), nullable=False), Column("label", String(512), nullable=False),
    Column("state", String(16), nullable=False), Column("evidence_ref", String(1024), nullable=True),
    Column("details", Text(), nullable=True), Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index("ix_code_mode_checks_run", code_mode_checks.c.run_id, code_mode_checks.c.created_at)

scheduled_chat_tasks = Table(
    "scheduled_chat_tasks", metadata,
    Column("task_id", String(255), primary_key=True), Column("schedule_id", String(255), nullable=False, unique=True),
    Column("user_id", String(255), nullable=False), Column("message", String(16000), nullable=False),
    Column("provider", String(32), nullable=False), Column("model_id", String(512), nullable=False),
    Column("project_id", String(255), nullable=True), Column("conversation_id", String(255), nullable=True),
    Column("goal_run_id", String(64), nullable=True),
    Column("auto_pause_on_goal_complete", Boolean(), nullable=False, server_default="1"),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["schedule_id"], ["schedules.schedule_id"], name="fk_scheduled_chat_schedule"),
)
Index("ix_scheduled_chat_user", scheduled_chat_tasks.c.user_id, scheduled_chat_tasks.c.updated_at)

conversation_tool_records = Table(
    "conversation_tool_records", metadata,
    Column("id", Integer, primary_key=True), Column("record_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("turn_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("sequence", Integer, nullable=False),
    Column("tool_name", String(64), nullable=False), Column("arguments", String(1000), nullable=False),
    Column("status", String(16), nullable=False), Column("summary", String(512), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("conversation_id", "sequence", name="uq_conversation_tool_record_sequence"),
)
Index("ix_conversation_tool_records_conversation", conversation_tool_records.c.conversation_id, conversation_tool_records.c.sequence)

conversation_message_attachments = Table(
    "conversation_message_attachments", metadata,
    Column("id", Integer, primary_key=True), Column("attachment_id", String(255), nullable=False, unique=True),
    Column("message_id", String(255), nullable=False), Column("conversation_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("path", String(1024), nullable=False),
    Column("original_name", String(255), nullable=False), Column("media_type", String(128), nullable=False),
    Column("kind", String(16), nullable=False), Column("bytes", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_conversation_message_attachments_message", conversation_message_attachments.c.message_id)

vision_model_selections = Table(
    "vision_model_selections", metadata,
    Column("id", Integer, primary_key=True), Column("user_id", String(255), nullable=False, unique=True),
    Column("provider", String(32), nullable=False), Column("model_id", String(512), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

media_model_selections = Table(
    "media_model_selections", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("modality", String(32), nullable=False),
    Column("provider", String(64), nullable=False),
    Column("model_id", String(512), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "modality", name="uq_media_model_selections_user_modality"),
    CheckConstraint("modality IN ('image', 'audio', 'video', 'stt')", name="ck_media_model_selections_modality"),
)

conversation_dispatches = Table(
    "conversation_dispatches", metadata,
    Column("id", Integer, primary_key=True), Column("turn_id", String(255), nullable=False, unique=True), Column("state", String(32), nullable=False),
    Column("attempts", Integer, nullable=False, server_default="0"), Column("last_error", String(96)), Column("queued_at", DateTime(timezone=True), nullable=False),
    Column("acquired_at", DateTime(timezone=True)), Column("lease_renewed_at", DateTime(timezone=True), nullable=True), Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index("ix_conversation_dispatch_state", conversation_dispatches.c.state, conversation_dispatches.c.queued_at)

# W3: input typed while a turn runs. Injected between tool rounds, or promoted to a turn of its own.
conversation_input_queue = Table(
    "conversation_input_queue", metadata,
    Column("id", Integer, primary_key=True), Column("queue_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False),
    Column("content", String(16000), nullable=False), Column("state", String(16), nullable=False),
    Column("turn_id", String(255), nullable=True), Column("idempotency_key", String(255), nullable=True),
    Column("origin", String(16), nullable=False, server_default="user"),
    Column("origin_conversation_id", String(255), nullable=True),
    Column("attachments_json", Text(), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
    # Whether the sender held the person's authority (0087); text without it never runs as the person's in full autonomy.
    Column("person_authority", Boolean(), nullable=False, server_default=false()),
)
Index("ix_conversation_input_queue_pending", conversation_input_queue.c.conversation_id, conversation_input_queue.c.state, conversation_input_queue.c.id)
Index("ux_conversation_input_queue_idempotency", conversation_input_queue.c.conversation_id, conversation_input_queue.c.idempotency_key, unique=True)

# W3: the stable system prompt a conversation runs with, reused byte for byte until its next compaction.
conversation_prompt_snapshots = Table(
    "conversation_prompt_snapshots", metadata,
    Column("conversation_id", String(255), primary_key=True), Column("user_id", String(255), nullable=False),
    Column("snapshot_key", String(64), nullable=False), Column("sha256", String(64), nullable=False),
    Column("content", Text(), nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
)

# W3: where a conversation was compacted. History up to ``through_sequence`` is replaced by ``summary``.
conversation_compact_boundaries = Table(
    "conversation_compact_boundaries", metadata,
    Column("id", Integer, primary_key=True), Column("boundary_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False),
    Column("turn_id", String(255), nullable=False), Column("kind", String(16), nullable=False),
    Column("compact_trigger", String(16), nullable=False), Column("pre_tokens", Integer, nullable=False),
    Column("post_tokens", Integer, nullable=True), Column("cumulative_dropped_tokens", Integer, nullable=True),
    Column("summary", Text(), nullable=True), Column("through_sequence", Integer, nullable=True),
    Column("context_window_tokens", Integer, nullable=True),
    Column("max_context_tokens", Integer, nullable=True),
    Column("char_cap", Integer, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_conversation_compact_boundaries_conversation", conversation_compact_boundaries.c.conversation_id, conversation_compact_boundaries.c.id)

# W3: the conversation's session as hooks see it (SessionStart source, W0-R14).
conversation_sessions = Table(
    "conversation_sessions", metadata,
    Column("conversation_id", String(255), primary_key=True), Column("user_id", String(255), nullable=False),
    Column("started_at", DateTime(timezone=True), nullable=False), Column("last_source", String(16), nullable=False),
    Column("start_count", Integer, nullable=False, server_default="1"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

# W4: folders a person added to a conversation with /add-dir (checked again by every turn that uses them).
conversation_directories = Table(
    "conversation_directories", metadata,
    Column("id", Integer, primary_key=True), Column("directory_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False),
    Column("path", String(1024), nullable=False), Column("path_key", String(1024), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("announced_at", DateTime(timezone=True), nullable=True),
)
Index("ux_conversation_directories_path", conversation_directories.c.conversation_id, conversation_directories.c.path_key, unique=True)

# W5: messages between the lead agent and its teammates (an agent team), per conversation.
agent_mailbox = Table(
    "agent_mailbox", metadata,
    Column("id", Integer, primary_key=True), Column("message_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False),
    Column("team_name", String(64), nullable=False), Column("sender", String(64), nullable=False),
    Column("recipient", String(64), nullable=False), Column("content", Text, nullable=False),
    Column("summary", String(200), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("delivered_at", DateTime(timezone=True), nullable=True),
)
Index("ix_agent_mailbox_pending", agent_mailbox.c.conversation_id, agent_mailbox.c.recipient, agent_mailbox.c.delivered_at)

# W5: a plugin's options (userConfig) for one person, all values encrypted together.
plugin_settings = Table(
    "plugin_settings", metadata,
    Column("user_id", String(255), primary_key=True), Column("plugin_id", String(64), primary_key=True),
    Column("values_ciphertext", Text, nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
)

# The chat transcript is a projection of an execution, not its recovery
# authority.  These records are deliberately narrow: they hold the durable
# decision boundary around an external effect and references to the private
# conversation material needed to rebuild context.  They never feed SSE or
# public event payloads directly.
execution_checkpoints = Table(
    "execution_checkpoints", metadata,
    Column("checkpoint_id", String(255), primary_key=True),
    Column("execution_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("workspace_id", String(255), nullable=True),
    Column("agent_id", String(255), nullable=False), Column("correlation_id", String(255), nullable=False),
    Column("sequence", Integer, nullable=False), Column("execution_state_version", Integer, nullable=False),
    Column("context_manifest_ref", String(255), nullable=False), Column("next_decision", String(64), nullable=False),
    Column("pending_effect_id", String(255), nullable=True), Column("is_safe", Boolean, nullable=False),
    Column("snapshot", JSON, nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("execution_id", "sequence", name="uq_execution_checkpoints_sequence"),
    CheckConstraint("sequence > 0", name="ck_execution_checkpoints_sequence_positive"),
)
Index("ix_execution_checkpoints_latest", execution_checkpoints.c.execution_id, execution_checkpoints.c.sequence)

execution_effects = Table(
    "execution_effects", metadata,
    Column("effect_id", String(255), primary_key=True),
    Column("execution_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("workspace_id", String(255), nullable=True),
    Column("agent_id", String(255), nullable=False), Column("correlation_id", String(255), nullable=False),
    Column("kind", String(32), nullable=False), Column("invocation_ref", String(255), nullable=False),
    Column("request_ref", String(255), nullable=False), Column("result_ref", String(255), nullable=True),
    Column("idempotency_key", String(255), nullable=False), Column("state", String(32), nullable=False),
    Column("retryability", String(32), nullable=False), Column("attempt", Integer, nullable=False),
    Column("result", JSON, nullable=True), Column("error_code", String(128), nullable=True),
    Column("prepared_at", DateTime(timezone=True), nullable=False), Column("started_at", DateTime(timezone=True), nullable=True),
    Column("resolved_at", DateTime(timezone=True), nullable=True), Column("reconciliation_ref", String(255), nullable=True),
    Column("version", Integer, nullable=False),
    UniqueConstraint("execution_id", "idempotency_key", name="uq_execution_effects_idempotency"),
    CheckConstraint("attempt > 0", name="ck_execution_effects_attempt_positive"),
    CheckConstraint("version > 0", name="ck_execution_effects_version_positive"),
)
Index("ix_execution_effects_recovery", execution_effects.c.execution_id, execution_effects.c.state, execution_effects.c.prepared_at)

# One row per finished turn, recording how well the turn spent its tool calls.
# It answers "did a change to the loop actually make the agent more efficient?"
# with a measurement instead of an impression, so it is written before any
# behavioural change lands and read as the baseline afterwards.
turn_quality_metrics = Table(
    "turn_quality_metrics", metadata,
    Column("turn_id", String(255), primary_key=True),
    Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False),
    Column("provider", String(32), nullable=False), Column("model_id", String(512), nullable=False),
    Column("tool_calls", Integer, nullable=False), Column("redundant_tool_calls", Integer, nullable=False),
    Column("iterations", Integer, nullable=False),
    Column("input_tokens", Integer, nullable=False), Column("output_tokens", Integer, nullable=False),
    # NULL means the provider never reported cache usage for this turn. Zero
    # would claim we measured and found none, which is a different fact.
    Column("cached_input_tokens", Integer, nullable=True),
    Column("outcome", String(32), nullable=False), Column("error_code", String(64), nullable=True),
    Column("duration_ms", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_turn_quality_metrics_model", turn_quality_metrics.c.user_id, turn_quality_metrics.c.provider, turn_quality_metrics.c.model_id, turn_quality_metrics.c.created_at)

# The agentic trajectory of a turn: which tools were called, with what, and
# what came back. ``conversation_messages`` deliberately cannot hold this --
# its role check exists to protect what the interface renders, and its
# content column is far too small for a tool result -- so the agent's memory
# lives in its own table rather than being welded to the chat projection.
#
# Without this, every tool call and result was discarded at the end of the
# turn, and a follow-up message ("now redo it with the new figures") began
# with no idea what had already been read or written.
conversation_turn_steps = Table(
    "conversation_turn_steps", metadata,
    Column("id", Integer, primary_key=True), Column("step_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False), Column("turn_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False), Column("agent_id", String(255), nullable=False),
    Column("sequence", Integer, nullable=False), Column("kind", String(24), nullable=False),
    Column("tool_name", String(64), nullable=True), Column("tool_call_id", String(255), nullable=True),
    Column("payload", Text(), nullable=False),
    # The size before any truncation, so a rehydrated result can say honestly
    # how much of it is missing instead of looking complete.
    Column("content_bytes", Integer, nullable=False), Column("truncated", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("turn_id", "agent_id", "sequence", name="uq_conversation_turn_step_sequence"),
)
Index("ix_conversation_turn_steps_turn", conversation_turn_steps.c.conversation_id, conversation_turn_steps.c.turn_id, conversation_turn_steps.c.sequence)

conversation_events = Table(
    "conversation_events", metadata,
    Column("id", Integer, primary_key=True), Column("conversation_id", String(255), nullable=False), Column("user_id", String(255), nullable=False),
    Column("event_type", String(64), nullable=False), Column("message_id", String(255)), Column("payload", JSON, nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_conversation_events_cursor", conversation_events.c.conversation_id, conversation_events.c.id)

conversation_activity_events = Table(
    "conversation_activity_events", metadata,
    Column("id", Integer, primary_key=True),
    Column("event_id", String(255), nullable=False),
    Column("conversation_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("workspace_id", String(255), nullable=True),
    Column("turn_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("parent_agent_id", String(255), nullable=True),
    Column("event_type", String(64), nullable=False),
    Column("sequence", Integer, nullable=False),
    Column("summary", String(512), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("visibility", String(16), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("event_id", name="uq_conversation_activity_event_id"),
    UniqueConstraint("user_id", "conversation_id", "turn_id", "sequence", name="uq_conversation_activity_sequence"),
    CheckConstraint("sequence > 0", name="ck_conversation_activity_sequence_positive"),
)
Index("ix_conversation_activity_conversation_cursor", conversation_activity_events.c.conversation_id, conversation_activity_events.c.id)
Index("ix_conversation_activity_conv_type_id", conversation_activity_events.c.conversation_id, conversation_activity_events.c.event_type, conversation_activity_events.c.id)
Index("ix_conversation_activity_user_created", conversation_activity_events.c.user_id, conversation_activity_events.c.created_at)
Index("ix_conversation_activity_user_id_cursor", conversation_activity_events.c.user_id, conversation_activity_events.c.id)
Index("ix_conversation_activity_turn_sequence", conversation_activity_events.c.turn_id, conversation_activity_events.c.sequence)

agent_memories = Table(
    "agent_memories", metadata,
    Column("memory_id", String(255), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("conversation_id", String(255), nullable=True),
    Column("scope_type", String(16), nullable=False, server_default="user"),
    Column("scope_id", String(255), nullable=False, server_default=""),
    Column("project_id", String(255), nullable=True),
    Column("source_message_id", String(255), nullable=True),
    Column("source_execution_id", String(255), nullable=True),
    Column("fact", String(4000), nullable=False),
    Column("tags", JSON, nullable=False, default=list),
    # What the fact is, which decides how it enters the prompt and what it can
    # contradict. A preference outranks an operational note for prompt space.
    Column("kind", String(16), nullable=False, server_default="fact"),
    Column("confidence", Float, nullable=False, server_default="1.0"),
    Column("emotional_valence", Float, nullable=False, server_default=text("0.0")),
    Column("salience", Float, nullable=False, server_default=text("0.5")),
    # Who produced it. Without this, a wrong memory is untraceable.
    Column("source", String(16), nullable=False, server_default="user_explicit"),
    Column("hit_count", Integer, nullable=False, server_default="0"),
    Column("last_used_at", DateTime(timezone=True), nullable=True),
    # A contradiction chains instead of deleting, so the history stays auditable.
    Column("superseded_by", String(255), nullable=True),
    Column("status", String(16), nullable=False, server_default="active"),
    Column("agent_key", String(64), nullable=True),
    Column("text_hash", String(64), nullable=False, server_default=""),
    Column("valid_from", DateTime(timezone=True), nullable=True),
    Column("invalid_at", DateTime(timezone=True), nullable=True),
    Column("source_kind", String(16), nullable=False, server_default="agent"),
    Column("source_ref", String(512), nullable=True),
    Column("trust", SmallInteger, nullable=False, server_default=text("1")),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index("ix_agent_memories_user_updated", agent_memories.c.user_id, agent_memories.c.updated_at)
# IMPORTANT (SQLite / Alembic batch_alter_table warning — Red Team #11):
# `uq_agent_memories_active_hash` is an expression-based partial unique index
# (`COALESCE(project_id, '')`, `COALESCE(agent_key, '')`). SQLAlchemy's SQLite
# dialect reflector skips expression-based indexes (emitting an SAWarning).
# Any future Alembic migration (0065+) running `op.batch_alter_table("agent_memories")`
# on SQLite MUST explicitly recreate this index afterwards by calling
# `agentos.persistence.postgres.migrate.ensure_agent_memories_active_hash_index(op.get_bind())`.
Index(
    "uq_agent_memories_active_hash",
    agent_memories.c.user_id,
    agent_memories.c.scope_type,
    agent_memories.c.scope_id,
    text("COALESCE(project_id, '')"),
    text("COALESCE(agent_key, '')"),
    agent_memories.c.text_hash,
    unique=True,
    sqlite_where=text("status = 'active'"),
    postgresql_where=text("status = 'active'"),
)
Index(
    "ix_agent_memories_scope_status",
    agent_memories.c.user_id,
    agent_memories.c.scope_type,
    agent_memories.c.project_id,
    agent_memories.c.agent_key,
    agent_memories.c.status,
)

memory_events = Table(
    "memory_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("memory_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("event", String(24), nullable=False),
    Column("old_text", String(4000), nullable=True),
    Column("new_text", String(4000), nullable=True),
    Column("related_id", String(255), nullable=True),
    Column("actor", String(80), nullable=False),
    Column("conversation_id", String(255), nullable=True),
    Column("turn_id", String(255), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_memory_events_memory_created", memory_events.c.memory_id, memory_events.c.created_at)

user_friend_personas = Table(
    "user_friend_personas", metadata,
    Column("user_id", String(255), primary_key=True),
    Column("version", Integer, nullable=False, server_default=text("1")),
    Column("bond_stage", String(32), nullable=False, server_default="acquaintance"),
    Column("affinity_score", Float, nullable=False, server_default=text("10.0")),
    Column("current_mood", String(64), nullable=False, server_default="sereno"),
    Column("traits_json", JSON, nullable=False, default=dict),
    Column("style_notes_json", JSON, nullable=False, default=list),
    Column("compiled_rubric", Text, nullable=False, server_default=""),
    Column("interaction_count", Integer, nullable=False, server_default=text("0")),
    Column("soul_sha256", String(64), nullable=False, server_default=""),
    Column("last_reflected_at", DateTime(timezone=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("display_name", String(40), nullable=False, server_default="Orin"),
    Column("user_nickname", String(40), nullable=False, server_default=""),
    Column("orb_theme", String(24), nullable=False, server_default="aurora"),
)

# A person's own subagents (specialised agents), made in the interface: what the Agent tool can start besides
# Orin's builtins and the agents defined in files. ``provider`` null means the parent's provider; ``models_json``
# lists the models it may run on, the first being the default.
user_agents = Table(
    "user_agents", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("name", String(64), nullable=False),
    Column("description", Text, nullable=False),
    Column("prompt", Text, nullable=False),
    Column("provider", String(64), nullable=True),
    Column("models_json", JSON, nullable=False, default=list),
    Column("tools_json", JSON, nullable=True),
    Column("disallowed_tools_json", JSON, nullable=False, default=list),
    Column("effort", String(16), nullable=True),
    Column("permission_mode", String(32), nullable=True),
    Column("max_turns", Integer, nullable=True),
    Column("memory", String(16), nullable=True),
    Column("isolation", String(16), nullable=True),
    Column("access_mode", String(32), nullable=True),
    Column("enabled", Boolean, nullable=False, server_default="true"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "name", name="uq_user_agents_user_name"),
)

# Agent Skills are procedural packages.  Keep identity, immutable published
# versions and execution evidence distinct: a current version may move while
# an execution must still explain exactly what it loaded.
skills = Table(
    "skills", metadata,
    Column("id", Integer, primary_key=True),
    Column("skill_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=True),
    Column("workspace_id", String(255), nullable=True),
    Column("scope", String(32), nullable=False),
    Column("source", String(32), nullable=False),
    Column("plugin_id", String(64), nullable=True),
    Column("enabled", Boolean, nullable=False, server_default="true"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index("ix_agent_memories_scope", agent_memories.c.user_id, agent_memories.c.scope_type, agent_memories.c.project_id, agent_memories.c.updated_at)
Index("ix_skills_scope", skills.c.scope, skills.c.user_id, skills.c.workspace_id)
Index("ix_skills_identity", skills.c.skill_id, skills.c.scope, skills.c.user_id, skills.c.workspace_id)

skill_versions = Table(
    "skill_versions", metadata,
    Column("id", Integer, primary_key=True),
    Column("skill_record_id", Integer, nullable=False),
    Column("version", String(64), nullable=False),
    Column("name", String(255), nullable=False),
    Column("description", Text, nullable=False),
    Column("metadata", JSON, nullable=False),
    Column("instructions", Text, nullable=False),
    Column("content_digest", String(64), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("skill_record_id", "version", name="uq_skill_versions_ref"),
)
Index("ix_skill_versions_skill", skill_versions.c.skill_record_id, skill_versions.c.published_at)

agent_skills = Table(
    "agent_skills", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("skill_version_id", Integer, nullable=False),
    Column("mode", String(32), nullable=False, server_default="pinned"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "agent_id", "skill_version_id", name="uq_agent_skills_ref"),
)
Index("ix_agent_skills_agent", agent_skills.c.user_id, agent_skills.c.agent_id)

execution_skills = Table(
    "execution_skills", metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("execution_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("skill_id", String(255), nullable=False),
    Column("version", String(64), nullable=False),
    Column("content_digest", String(64), nullable=False),
    Column("content_snapshot", Text, nullable=False),
    Column("loaded_at", DateTime(timezone=True), nullable=False),
    Column("load_count", Integer, nullable=False, server_default="1"),
    UniqueConstraint("execution_id", "skill_id", "version", name="uq_execution_skills_ref"),
)
Index("ix_execution_skills_execution", execution_skills.c.user_id, execution_skills.c.execution_id)

conversation_agents = Table(
    "conversation_agents", metadata,
    Column("agent_id", String(255), primary_key=True),
    Column("conversation_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("parent_agent_id", String(255), nullable=True),
    Column("name", String(120), nullable=False),
    Column("role", String(512), nullable=False),
    Column("provider", String(32), nullable=True),
    Column("model_id", String(512), nullable=True),
    Column("state", String(32), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("conversation_id", "name", name="uq_conversation_agents_name"),
)
Index("ix_conversation_agents_conversation", conversation_agents.c.conversation_id)

conversation_agent_usage = Table(
    "conversation_agent_usage", metadata,
    Column("conversation_id", String(255), primary_key=True),
    Column("agent_id", String(255), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("model_id", String(512), nullable=False),
    Column("input_tokens", Integer, nullable=True),
    Column("output_tokens", Integer, nullable=True),
    Column("total_tokens", Integer, nullable=True),
    Column("cached_input_tokens", Integer, nullable=True, server_default="0"),
    Column("usage_reported", Boolean, nullable=False, server_default="false"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index("ix_conversation_agent_usage_conversation", conversation_agent_usage.c.conversation_id)

conversation_agent_controls = Table(
    "conversation_agent_controls", metadata,
    Column("id", Integer, primary_key=True),
    Column("control_id", String(255), nullable=False, unique=True),
    Column("conversation_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("content", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
    Column("outcome", String(16), nullable=True),
    Column("sender_kind", String(16), nullable=False, server_default="user"),
    Column("sender_agent_id", String(255), nullable=True),
    Column("delivered_at", DateTime(timezone=True), nullable=True),
)
Index(
    "ix_conversation_agent_controls_pending",
    conversation_agent_controls.c.conversation_id,
    conversation_agent_controls.c.agent_id,
    conversation_agent_controls.c.consumed_at,
)

runtime_heartbeats = Table(
    "runtime_heartbeats", metadata,
    Column("component", String(64), primary_key=True), Column("updated_at", DateTime(timezone=True), nullable=False),
)

mcp_servers = Table(
    "mcp_servers", metadata,
    Column("server_id", String(255), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("slug", String(32), nullable=False),
    Column("display_name", String(255), nullable=False),
    Column("catalog_id", String(64)),
    Column("transport", String(16), nullable=False),
    Column("command", String(512)),
    Column("args", JSON(), nullable=False),
    Column("url", String(2048)),
    Column("secret_names", JSON(), nullable=False),
    Column("secrets_ciphertext", Text()),
    Column("tool_allowlist", JSON()),
    Column("state", String(32), nullable=False),
    Column("state_reason", String(512), nullable=False, server_default=""),
    Column("protocol_version", String(32), nullable=False, server_default=""),
    Column("tools_digest", String(64), nullable=False, server_default=""),
    Column("auth_kind", String(16), nullable=False, server_default="none"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "slug", name="uq_mcp_servers_slug"),
)
Index("ix_mcp_servers_user", mcp_servers.c.user_id, mcp_servers.c.state)

mcp_server_tools = Table(
    "mcp_server_tools", metadata,
    Column("id", Integer(), primary_key=True),
    Column("server_id", String(255), nullable=False),
    Column("name", String(64), nullable=False),
    Column("description", Text(), nullable=False),
    Column("input_schema", JSON(), nullable=False),
    Column("annotations", JSON(), nullable=True),
    Column("enabled", Boolean(), nullable=False, server_default="true"),
    Column("discovered_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("server_id", "name", name="uq_mcp_server_tools_ref"),
    ForeignKeyConstraint(["server_id"], ["mcp_servers.server_id"], name="fk_mcp_tools_server", ondelete="CASCADE"),
)
Index("ix_mcp_server_tools_server", mcp_server_tools.c.server_id, mcp_server_tools.c.enabled)

plugins = Table(
    "plugins", metadata,
    Column("plugin_id", String(64), primary_key=True), Column("user_id", String(255), primary_key=True),
    Column("version", String(64), nullable=False), Column("display_name", String(255), nullable=False),
    Column("description", Text, nullable=False, server_default=""), Column("author", String(255), nullable=False, server_default=""),
    Column("homepage", String(512)), Column("source_reference", String(1024), nullable=False),
    Column("install_path", String(1024), nullable=False), Column("package_digest", String(64), nullable=False),
    Column("state", String(32), nullable=False), Column("state_reason", String(512), nullable=False, server_default=""),
    Column("warnings", JSON, nullable=False), Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("plugin_id", "user_id", name="uq_plugins_identity"),
)
Index("ix_plugins_user", plugins.c.user_id, plugins.c.state)

plugin_contributions = Table(
    "plugin_contributions", metadata,
    Column("id", Integer, primary_key=True), Column("plugin_id", String(64), nullable=False), Column("user_id", String(255), nullable=False),
    Column("kind", String(32), nullable=False), Column("reference", String(255), nullable=False), Column("display_name", String(255), nullable=False),
    Column("enabled", Boolean, nullable=False, server_default="true"), Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("plugin_id", "user_id", "kind", "reference", name="uq_plugin_contributions_ref"),
)
Index("ix_plugin_contributions_plugin", plugin_contributions.c.user_id, plugin_contributions.c.plugin_id)

oauth_tokens = Table(
    "oauth_tokens", metadata,
    Column("user_id", String(255), primary_key=True), Column("provider_id", String(64), primary_key=True),
    Column("access_token_ciphertext", Text(), nullable=False), Column("refresh_token_ciphertext", Text(), nullable=True),
    Column("scope", String(1024), nullable=True), Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("version", Integer(), nullable=False, server_default="0"),
    Column("refresh_lease_until", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
)

mcp_oauth_clients = Table(
    "mcp_oauth_clients", metadata,
    Column("server_id", String(255), primary_key=True),
    Column("issuer", String(2048), nullable=False),
    Column("authorization_endpoint", String(2048), nullable=False),
    Column("token_endpoint", String(2048), nullable=False),
    Column("revocation_endpoint", String(2048)),
    Column("resource", String(2048), nullable=False),
    Column("scope", String(1024)),
    Column("client_id", String(512), nullable=False),
    Column("client_secret_ciphertext", Text()),
    Column("token_endpoint_auth_method", String(32), nullable=False),
    Column("redirect_uri", String(512), nullable=False),
    Column("iss_required", Boolean(), nullable=False, server_default="0"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["server_id"], ["mcp_servers.server_id"], name="fk_mcp_oauth_clients_server", ondelete="CASCADE"),
)

oauth_pending_authorizations = Table(
    "oauth_pending_authorizations", metadata,
    Column("state", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("server_id", String(255), nullable=False),
    Column("code_verifier_ciphertext", Text(), nullable=False),
    Column("redirect_uri", String(512), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(["server_id"], ["mcp_servers.server_id"], name="fk_oauth_pending_server", ondelete="CASCADE"),
)
Index("ix_oauth_pending_server", oauth_pending_authorizations.c.server_id)

plugin_marketplaces = Table(
    "plugin_marketplaces", metadata,
    Column("marketplace_id", String(64), primary_key=True), Column("user_id", String(255), primary_key=True),
    Column("name", String(255), nullable=False), Column("reference", String(1024), nullable=False),
    Column("clone_path", String(1024), nullable=False), Column("updated_at", DateTime(timezone=True), nullable=False),
)

discord_bot_configs = Table(
    "discord_bot_configs",
    metadata,
    Column("user_id", String(255), primary_key=True),
    Column("enabled", Boolean, nullable=False, server_default="false"),
    Column("bot_token_ciphertext", Text, nullable=True),
    Column("bot_token_hint", String(32), nullable=True),
    Column("allowed_discord_user_ids_json", Text, nullable=False, server_default="[]"),
    Column("allowed_channel_ids_json", Text, nullable=False, server_default="[]"),
    Column("default_notify_channel_id", String(64), nullable=True),
    Column("bot_application_id", String(64), nullable=True),
    Column("bot_user_id", String(64), nullable=True),
    Column("bot_username", String(120), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

friend_session_watches = Table(
    "friend_session_watches",
    metadata,
    Column("watch_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("friend_conversation_id", String(255), nullable=True),
    Column("target_conversation_id", String(255), nullable=False),
    Column("target_turn_id", String(255), nullable=False),
    Column("origin", String(32), nullable=False, server_default="friend"),
    Column("discord_channel_id", String(64), nullable=True),
    Column("discord_progress_message_id", String(64), nullable=True),
    Column("discord_prompt_message_id", String(64), nullable=True),
    Column("status", String(32), nullable=False, server_default="watching"),
    Column("last_activity_seq", Integer, nullable=False, server_default="0"),
    Column("last_digest_hash", String(64), nullable=True),
    Column("last_prompt_fingerprint", String(64), nullable=True),
    Column("last_patched_at", DateTime(timezone=True), nullable=True),
    Column("notified_terminal", Boolean, nullable=False, server_default="false"),
    Column("pulse_id", String(64), nullable=True),
    Column("initiative_id", String(64), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", "target_conversation_id", "target_turn_id", name="uq_friend_session_watches_turn"),
    CheckConstraint(
        "status IN ('watching', 'waiting_user', 'completed', 'failed', 'cancelled')",
        name="ck_friend_session_watches_status",
    ),
)
Index("ix_friend_session_watches_user_status", friend_session_watches.c.user_id, friend_session_watches.c.status)
Index("ix_friend_session_watches_target_conv", friend_session_watches.c.target_conversation_id)
Index("ix_friend_session_watches_pulse", friend_session_watches.c.pulse_id)

discord_interaction_bindings = Table(
    "discord_interaction_bindings",
    metadata,
    Column("binding_id", String(32), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("discord_channel_id", String(64), nullable=True),
    Column("discord_message_id", String(64), nullable=True),
    Column("target_conversation_id", String(255), nullable=True),
    Column("target_turn_id", String(255), nullable=True),
    Column("action_kind", String(32), nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint(
        "action_kind IN ('ask_user', 'plan_decision', 'tool_permission', 'stop_session', "
        "'pulse_initiative_decision', 'pulse_objective_confirm')",
        name="ck_discord_interaction_bindings_action_kind",
    ),
)
Index(
    "ix_discord_interaction_bindings_user_expires",
    discord_interaction_bindings.c.user_id,
    discord_interaction_bindings.c.expires_at,
)
Index(
    "ix_discord_interaction_bindings_target_turn",
    discord_interaction_bindings.c.target_conversation_id,
    discord_interaction_bindings.c.target_turn_id,
)
Index(
    "ix_discord_interaction_bindings_expires_at",
    discord_interaction_bindings.c.expires_at,
)
Index(
    "ix_discord_interaction_bindings_user_message",
    discord_interaction_bindings.c.user_id,
    discord_interaction_bindings.c.discord_message_id,
)

subscription_quota_snapshots = Table(
    "subscription_quota_snapshots",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("provider", String(64), nullable=False),
    Column("window_kind", String(32), nullable=False),
    Column("used_percent", Float, nullable=True),
    Column("status", String(24), nullable=False),
    Column("resets_at", DateTime(timezone=True), nullable=True),
    Column("source", String(32), nullable=False),
    Column("scope_model", String(64), nullable=True),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("raw", JSON, nullable=True),
)
Index(
    "ix_subscription_quota_snapshots_lookup",
    subscription_quota_snapshots.c.user_id,
    subscription_quota_snapshots.c.provider,
    subscription_quota_snapshots.c.window_kind,
    desc(subscription_quota_snapshots.c.observed_at),
)

model_context_observations = Table(
    "model_context_observations",
    metadata,
    Column("user_id", String(255), primary_key=True),
    Column("provider", String(64), primary_key=True),
    Column("model_id", String(128), primary_key=True),
    Column("observed_limit_tokens", Integer, nullable=False),
    Column("source", String(16), nullable=False),
    Column("first_message_tokens", Integer, nullable=True),
    Column("cli_version", String(32), nullable=True),
    Column("account_credits_on", Boolean, nullable=True),
    Column("observed_at", DateTime(timezone=True), nullable=False),
    Column("invalidated_at", DateTime(timezone=True), nullable=True),
)

verification_reviews = Table(
    "verification_reviews",
    metadata,
    Column("review_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("conversation_id", String(255), nullable=False),
    Column("turn_id", String(255), nullable=False),
    Column("agent_id", String(255), nullable=False, server_default=""),
    Column("round", SmallInteger, nullable=False),
    Column("trigger_reason", String(32), nullable=False),
    Column("files_changed", Integer, nullable=False, server_default="0"),
    Column("lines_changed", Integer, nullable=False, server_default="0"),
    Column("author_provider", String(64), nullable=False),
    Column("author_model", String(128), nullable=False),
    Column("author_effort", String(16), nullable=True),
    Column("reviewer_provider", String(64), nullable=True),
    Column("reviewer_model", String(128), nullable=True),
    Column("reviewer_effort", String(16), nullable=True),
    Column("policy", String(16), nullable=False),
    Column("fallback_step", SmallInteger, nullable=False),
    Column("verdict", String(16), nullable=False),
    Column("input_tokens", Integer, nullable=False, server_default="0"),
    Column("output_tokens", Integer, nullable=False, server_default="0"),
    Column("cost_usd", Numeric(12, 6), nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
)
Index(
    "ix_verification_reviews_user_started",
    verification_reviews.c.user_id,
    verification_reviews.c.started_at,
)
Index(
    "ix_verification_reviews_conversation_turn",
    verification_reviews.c.conversation_id,
    verification_reviews.c.turn_id,
)

verification_findings = Table(
    "verification_findings",
    metadata,
    Column("review_id", String(64), primary_key=True),
    Column("finding_id", String(64), primary_key=True),
    Column("severity", String(16), nullable=False),
    Column("category", String(16), nullable=False),
    Column("has_evidence", Boolean, nullable=False),
    Column("resolution", String(16), nullable=True),
    Column("resolution_reason", String(1000), nullable=True),
)

agent_runs = Table(
    "agent_runs",
    metadata,
    Column("agent_id", String(255), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("conversation_id", String(255), nullable=False),
    Column("turn_id", String(255), nullable=False),
    Column("parent_agent_id", String(255), nullable=True),
    Column("subagent_type", String(64), nullable=False),
    Column("provider", String(64), nullable=True),
    Column("model_id", String(128), nullable=True),
    Column("effort", String(16), nullable=True),
    Column("state", String(16), nullable=False),
    Column("task_digest", String(64), nullable=False, server_default=""),
    Column("history_path", String(512), nullable=True),
    Column("worktree_path", String(512), nullable=True),
    Column("pipeline_run_id", String(64), nullable=True),
    Column("last_activity_at", DateTime(timezone=True), nullable=False),
    Column("tool_calls", Integer, nullable=False, server_default="0"),
    Column("input_tokens", Integer, nullable=False, server_default="0"),
    Column("output_tokens", Integer, nullable=False, server_default="0"),
    Column("cost_usd", Numeric(12, 6), nullable=True),
    Column("result_ref", String(512), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
)
Index("ix_agent_runs_conversation_state", agent_runs.c.conversation_id, agent_runs.c.state)
Index("ix_agent_runs_state", agent_runs.c.state)

agent_worktrees = Table(
    "agent_worktrees",
    metadata,
    Column("agent_id", String(255), primary_key=True),
    Column("workspace_root", String(1024), nullable=False),
    Column("base_commit", String(64), nullable=False),
    Column("branch", String(255), nullable=False),
    Column("merge_state", String(16), nullable=False, server_default="pending"),
    Column("merge_detail", JSON, nullable=True),
    Column("queued_at", DateTime(timezone=True), nullable=True),
    Column("merged_at", DateTime(timezone=True), nullable=True),
)
Index("ix_agent_worktrees_workspace_root", agent_worktrees.c.workspace_root)

task_board_items = Table(
    "task_board_items",
    metadata,
    Column("item_id", String(64), primary_key=True),
    Column("conversation_id", String(255), nullable=False),
    Column("team_name", String(64), nullable=True),
    Column("title", String(500), nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("status", String(16), nullable=False, server_default="pending"),
    Column("owner_agent_id", String(255), nullable=True),
    Column("blocked_by", JSON, nullable=False, default=list),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("result_ref", String(512), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_task_board_items_conversation_status",
    task_board_items.c.conversation_id,
    task_board_items.c.status,
)

pipeline_runs = Table(
    "pipeline_runs",
    metadata,
    Column("run_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("conversation_id", String(255), nullable=False),
    Column("workspace_root", String(1024), nullable=False),
    Column("pipeline_id", String(64), nullable=False),
    Column("definition_hash", String(64), nullable=False),
    Column("source", String(16), nullable=False),
    Column("inputs", JSON, nullable=False),
    Column("state", String(16), nullable=False),
    Column("used_tokens", Integer, nullable=False, server_default="0"),
    Column("used_cost_usd", Numeric(12, 6), nullable=True),
    Column("used_seconds", Integer, nullable=False, server_default="0"),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("definition_snapshot", Text, nullable=False, server_default=""),
    Column("turn_id", String(255), nullable=True),
    Column("stop_reason", String(32), nullable=True),
)
Index(
    "ix_pipeline_runs_conversation_started",
    pipeline_runs.c.conversation_id,
    desc(pipeline_runs.c.started_at),
)
Index("ix_pipeline_runs_user_state", pipeline_runs.c.user_id, pipeline_runs.c.state)

pipeline_step_runs = Table(
    "pipeline_step_runs",
    metadata,
    Column("run_id", String(64), primary_key=True),
    Column("step_id", String(64), primary_key=True),
    Column("item_key", String(255), primary_key=True, server_default=""),
    Column("attempt", Integer, primary_key=True, autoincrement=False),
    Column("input_hash", String(64), nullable=False),
    Column("state", String(16), nullable=False),
    Column("agent_id", String(64), nullable=True),
    Column("output", JSON, nullable=True),
    Column("error", String(2000), nullable=True),
    Column("loop_count", SmallInteger, nullable=False, server_default="0"),
    Column("input_tokens", Integer, nullable=False, server_default="0"),
    Column("output_tokens", Integer, nullable=False, server_default="0"),
    Column("cost_usd", Numeric(12, 6), nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
)
Index(
    "ix_pipeline_step_runs_reuse",
    pipeline_step_runs.c.run_id,
    pipeline_step_runs.c.step_id,
    pipeline_step_runs.c.loop_count,
)
Index("ix_pipeline_step_runs_agent", pipeline_step_runs.c.agent_id)

web_search_settings = Table(
    "web_search_settings",
    metadata,
    Column("user_id", String(255), primary_key=True),
    Column("provider", String(32), nullable=False, server_default="brave"),
    Column("enabled", Boolean, nullable=False, server_default="false"),
    Column("api_key_ciphertext", Text, nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


instruction_lint_reports = Table(
    "instruction_lint_reports", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(255), nullable=False),
    Column("workspace_key", String(255), nullable=False),
    Column("contradiction_count", Integer, nullable=False, server_default="0"),
    Column("report_json", JSON, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_instruction_lint_reports_user_created",
    instruction_lint_reports.c.user_id,
    instruction_lint_reports.c.created_at,
)

browser_handoff_requests = Table(
    "browser_handoff_requests",
    metadata,
    Column("request_id", String(64), primary_key=True),
    Column("conversation_id", String(255), nullable=False),
    Column("turn_id", String(255), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("status", String(24), nullable=False),
    Column("source", String(16), nullable=False),
    Column("reason", Text, nullable=False),
    Column("field_label", String(255), nullable=True),
    Column("field_ref", String(128), nullable=True),
    Column("snapshot_id", String(64), nullable=True),
    Column("secret_ending", String(32), nullable=True),
    Column("held_by", String(255), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("resolved_at", DateTime(timezone=True), nullable=True),
)
Index(
    "ix_browser_handoff_requests_conv_status",
    browser_handoff_requests.c.conversation_id,
    browser_handoff_requests.c.status,
)

browser_cdp_sessions = Table(
    "browser_cdp_sessions",
    metadata,
    Column("conversation_id", String(255), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("cdp_port", Integer, nullable=False),
    Column("proxy_port", Integer, nullable=False),
    Column("worker_control_port", Integer, nullable=False),
    Column("control_token_ciphertext", Text, nullable=False),
    Column("latest_snapshot_id", String(64), nullable=True),
    Column("pid", Integer, nullable=False),
    Column("status", String(24), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

discord_channel_routes = Table(
    "discord_channel_routes",
    metadata,
    Column("user_id", String(255), nullable=False),
    Column("channel_id", String(64), nullable=False),
    Column("thread_id", String(64), nullable=False, server_default=""),
    Column("conversation_id", String(255), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("user_id", "channel_id", "thread_id", name="pk_discord_channel_routes"),
)
Index("ix_discord_channel_routes_conversation", discord_channel_routes.c.conversation_id)

security_devices = Table(
    "security_devices",
    metadata,
    Column("device_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("device_name", String(128), nullable=False),
    Column("platform", String(32), nullable=False),
    Column("public_key_pem", Text, nullable=True),
    Column("token_family_id", String(64), nullable=False),
    Column("current_refresh_digest", String(64), nullable=False),
    Column("previous_refresh_digest", String(64), nullable=True),
    Column("access_token_digest", String(64), nullable=False),
    Column("access_expires_at", DateTime(timezone=True), nullable=False),
    Column("refresh_expires_at", DateTime(timezone=True), nullable=False),
    Column("scopes", JSON, nullable=False),
    Column("push_token_ciphertext", Text, nullable=True),
    Column("push_mode", String(24), nullable=False, server_default="relay"),
    Column("push_endpoint_url", Text, nullable=True),
    Column("push_urgency_policy", String(24), nullable=False, server_default="all"),
    Column("push_locale", String(16), nullable=True),
    Column("push_updated_at", DateTime(timezone=True), nullable=True),
    Column("last_ip", String(64), nullable=True),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
    Column("revoked", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("current_refresh_digest", name="uq_security_devices_refresh"),
    CheckConstraint(
        "push_mode IN ('relay', 'unified_push', 'direct_sse', 'disabled')",
        name="ck_security_devices_push_mode",
    ),
    CheckConstraint(
        "push_urgency_policy IN ('all', 'approvals_only', 'urgent_only', 'muted')",
        name="ck_security_devices_push_urgency",
    ),
)
Index("ix_security_devices_user", security_devices.c.user_id)
Index("ix_security_devices_access", security_devices.c.access_token_digest)

security_pairing_codes = Table(
    "security_pairing_codes",
    metadata,
    Column("pairing_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("code_digest", String(64), nullable=False),
    Column("scopes", JSON, nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("code_digest", name="uq_security_pairing_codes_digest"),
)
Index("ix_security_pairing_codes_user", security_pairing_codes.c.user_id)

security_invites = Table(
    "security_invites",
    metadata,
    Column("invite_id", String(64), primary_key=True),
    Column("created_by_user_id", String(255), nullable=False),
    Column("token_digest", String(64), nullable=False),
    Column("suggested_display_name", String(128), nullable=True),
    Column("role", String(16), nullable=False, server_default="member"),
    Column("default_ui_locale", String(16), nullable=False, server_default="en"),
    Column("default_preferred_language", String(32), nullable=False, server_default="auto"),
    Column("use_shared_ai_pool", Boolean, nullable=False, server_default="true"),
    Column("daily_budget_usd", Numeric(10, 4), nullable=True),
    Column("max_uses", Integer, nullable=False, server_default="1"),
    Column("uses_count", Integer, nullable=False, server_default="0"),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("revoked", Boolean, nullable=False, server_default="false"),
    Column("accepted_user_id", String(255), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("token_digest", name="uq_security_invites_token"),
    CheckConstraint("role IN ('admin', 'member')", name="ck_security_invites_role"),
)

security_invite_acceptances = Table(
    "security_invite_acceptances",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("invite_id", String(64), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("use_shared_ai_pool", Boolean, nullable=False, server_default="true"),
    Column("daily_budget_usd", Numeric(10, 4), nullable=True),
    Column("accepted_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("user_id", name="uq_security_invite_acceptances_user"),
)
Index("ix_security_invite_acceptances_invite", security_invite_acceptances.c.invite_id)

security_stream_tickets = Table(
    "security_stream_tickets",
    metadata,
    Column("ticket_digest", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("credential_ref", String(255), nullable=False),
    Column("scopes", JSON, nullable=False),
    Column("purpose", String(64), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("consumed_at", DateTime(timezone=True), nullable=True),
)

instance_shared_providers = Table(
    "instance_shared_providers",
    metadata,
    Column("provider", String(32), primary_key=True),
    Column("enabled", Boolean, nullable=False, server_default="false"),
    Column("api_key_ciphertext", Text, nullable=True),
    Column("base_url", String(512), nullable=True),
    Column("default_fast_model", String(128), nullable=True),
    Column("default_smart_model", String(128), nullable=True),
    Column("default_vision_model", String(128), nullable=True),
    Column("default_stt_model", String(128), nullable=True),
    Column("default_tts_model", String(128), nullable=True),
    Column("member_daily_token_limit", Integer, nullable=False, server_default="500000"),
    Column("member_daily_cost_limit_usd", Numeric(10, 4), nullable=False, server_default="2.0000"),
    Column("updated_by_user_id", String(255), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

instance_shared_usage_daily = Table(
    "instance_shared_usage_daily",
    metadata,
    Column("user_id", String(255), nullable=False),
    Column("usage_date", String(10), nullable=False),
    Column("input_tokens", Integer, nullable=False, server_default="0"),
    Column("output_tokens", Integer, nullable=False, server_default="0"),
    Column("estimated_cost_usd", Numeric(12, 6), nullable=False, server_default="0"),
    Column("request_count", Integer, nullable=False, server_default="0"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("user_id", "usage_date", name="pk_instance_shared_usage_daily"),
)

user_language_preferences = Table(
    "user_language_preferences",
    metadata,
    Column("user_id", String(255), primary_key=True),
    Column("ui_locale", String(16), nullable=False, server_default="en"),
    Column("preferred_language", String(32), nullable=False, server_default="auto"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

pulse_instances = Table(
    "pulse_instances",
    metadata,
    Column("pulse_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("slug", String(64), nullable=False),
    Column("is_primary", Boolean, nullable=False, server_default=false()),
    Column("display_name", String(80), nullable=False, server_default="Pulse"),
    Column("user_nickname", String(80), nullable=True),
    Column("response_language", String(32), nullable=True),
    Column("template_id", String(48), nullable=True),
    Column("role_summary", String(280), nullable=True),
    Column("status", String(24), nullable=False, server_default="active"),
    Column("autonomy_level", Integer, nullable=False, server_default="2"),
    Column("mascot_family", String(24), nullable=False, server_default="orb"),
    Column("mascot_preset", String(48), nullable=False, server_default="aura"),
    Column("mascot_config_json", Text, nullable=False, server_default="{}"),
    Column("traits_json", Text, nullable=False, server_default="{}"),
    Column("bond_stage", String(32), nullable=False, server_default="buddy"),
    Column("affinity_score", Float, nullable=False, server_default="25.0"),
    Column("current_mood", String(32), nullable=False, server_default="calm"),
    Column("style_notes_json", Text, nullable=False, server_default="[]"),
    Column("compiled_rubric", Text, nullable=False, server_default=""),
    Column("interaction_count", Integer, nullable=False, server_default="0"),
    Column("soul_sha256", String(64), nullable=True),
    Column("scoped_project_ids_json", Text, nullable=False, server_default="[]"),
    Column("reflection_provider", String(64), nullable=True),
    Column("reflection_model_id", String(128), nullable=True),
    Column("daily_token_budget", Integer, nullable=False, server_default="250000"),
    Column("tokens_used_today", Integer, nullable=False, server_default="0"),
    Column("tokens_usage_date", String(10), nullable=True),
    Column("check_interval_minutes", Integer, nullable=False, server_default="15"),
    Column("deep_reflect_hours", Integer, nullable=False, server_default="6"),
    Column("quiet_hours_json", Text, nullable=True),
    Column("feed_instructions", Text, nullable=True),
    Column("feed_instructions_dismissed", Boolean, nullable=False, server_default=false()),
    Column("primary_conversation_id", String(255), nullable=True),
    Column("cycle_lease_owner", String(64), nullable=True),
    Column("cycle_lease_until", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("last_observed_at", DateTime(timezone=True), nullable=True),
    Column("last_reflected_at", DateTime(timezone=True), nullable=True),
    Column("last_deep_reflected_at", DateTime(timezone=True), nullable=True),
    Column("last_cycle_json", Text, nullable=True),
    Column("session_permission_mode", String(32), nullable=True),
    UniqueConstraint("user_id", "slug", name="uq_pulse_instances_user_slug"),
    CheckConstraint(
        "status IN ('active', 'paused', 'sleeping', 'quota_limited')",
        name="ck_pulse_instances_status",
    ),
    CheckConstraint(
        "autonomy_level >= 0 AND autonomy_level <= 4",
        name="ck_pulse_instances_autonomy_level",
    ),
    CheckConstraint(
        "mascot_family IN ('orb', 'mascot', 'plush')",
        name="ck_pulse_instances_mascot_family",
    ),
    CheckConstraint(
        "daily_token_budget >= 0",
        name="ck_pulse_instances_daily_token_budget",
    ),
    CheckConstraint(
        "check_interval_minutes >= 15",
        name="ck_pulse_instances_check_interval",
    ),
    CheckConstraint(
        "deep_reflect_hours >= 1",
        name="ck_pulse_instances_deep_reflect_hours",
    ),
)
Index("ix_pulse_instances_user", pulse_instances.c.user_id)
Index(
    "uq_pulse_instances_one_primary_per_user",
    pulse_instances.c.user_id,
    unique=True,
    sqlite_where=text("is_primary = 1"),
    postgresql_where=text("is_primary = true"),
)

pulse_objectives = Table(
    "pulse_objectives",
    metadata,
    Column("objective_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("pulse_id", String(64), nullable=False),
    Column("project_id", String(255), nullable=True),
    Column("title", String(160), nullable=False),
    Column("description", Text, nullable=False, server_default=""),
    Column("source_kind", String(24), nullable=False, server_default="declared"),
    Column("source_conversation_id", String(255), nullable=True),
    Column("tainted", Boolean, nullable=False, server_default=false()),
    Column("status", String(24), nullable=False, server_default="active"),
    Column("priority", String(16), nullable=False, server_default="normal"),
    Column("horizon", String(24), nullable=False, server_default="mid_term"),
    Column("autonomy_override", Integer, nullable=True),
    Column("freshness_score", Float, nullable=False, server_default="1.0"),
    Column("last_signal_at", DateTime(timezone=True), nullable=True),
    Column("target_date", DateTime(timezone=True), nullable=True),
    Column("category", String(32), nullable=False, server_default="custom"),
    Column("cadence_minutes", Integer, nullable=True),
    Column("last_checked_at", DateTime(timezone=True), nullable=True),
    Column("next_check_at", DateTime(timezone=True), nullable=True),
    Column("last_check_summary", String(500), nullable=True),
    Column("last_check_status", String(24), nullable=True),
    Column("last_check_evidence_json", Text, nullable=False, server_default="[]"),
    Column("tracking_config_json", Text, nullable=False, server_default="{}"),
    Column("origin", String(24), nullable=False, server_default="user"),
    Column("evidence_quote", String(240), nullable=True),
    Column("source_ref", String(500), nullable=True),
    Column("next_review_at", DateTime(timezone=True), nullable=True),
    Column("fingerprint", String(128), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_pulse_objectives_pulse_id",
        ondelete="CASCADE",
    ),
    CheckConstraint(
        "source_kind IN ('declared', 'inferred', 'goal_bridge')",
        name="ck_pulse_objectives_source_kind",
    ),
    CheckConstraint(
        "status IN ('suggested', 'active', 'paused', 'completed', 'archived', 'rejected')",
        name="ck_pulse_objectives_status",
    ),
    CheckConstraint(
        "origin IN ('instruction_file', 'memory', 'conversation', 'user', 'inferred')",
        name="ck_pulse_objectives_origin",
    ),
    CheckConstraint(
        "priority IN ('critical', 'high', 'normal', 'low')",
        name="ck_pulse_objectives_priority",
    ),
    CheckConstraint(
        "horizon IN ('short_term', 'mid_term', 'long_term', 'ongoing')",
        name="ck_pulse_objectives_horizon",
    ),
    CheckConstraint(
        "autonomy_override IS NULL OR (autonomy_override >= 0 AND autonomy_override <= 4)",
        name="ck_pulse_objectives_autonomy_override",
    ),
    CheckConstraint(
        "category IN ('health', 'relationships', 'finance', 'career', 'interests', 'productivity', 'custom')",
        name="ck_pulse_objectives_category",
    ),
    CheckConstraint(
        "cadence_minutes IS NULL OR (cadence_minutes >= 15 AND cadence_minutes <= 43200)",
        name="ck_pulse_objectives_cadence",
    ),
    CheckConstraint(
        "last_check_status IS NULL OR last_check_status IN "
        "('success', 'partial', 'failed', 'unsupported', 'needs_execution')",
        name="ck_pulse_objectives_check_status",
    ),
)
Index(
    "ix_pulse_objectives_user_pulse_status",
    pulse_objectives.c.user_id,
    pulse_objectives.c.pulse_id,
    pulse_objectives.c.status,
)
Index(
    "ix_pulse_objectives_due_check",
    pulse_objectives.c.user_id,
    pulse_objectives.c.status,
    pulse_objectives.c.next_check_at,
)
Index(
    "uq_pulse_objectives_user_pulse_fingerprint",
    pulse_objectives.c.user_id,
    pulse_objectives.c.pulse_id,
    pulse_objectives.c.fingerprint,
    unique=True,
    sqlite_where=text("fingerprint IS NOT NULL"),
    postgresql_where=text("fingerprint IS NOT NULL"),
)
Index(
    "ix_pulse_objectives_next_review",
    pulse_objectives.c.user_id,
    pulse_objectives.c.pulse_id,
    pulse_objectives.c.status,
    pulse_objectives.c.next_review_at,
)

pulse_initiatives = Table(
    "pulse_initiatives",
    metadata,
    Column("initiative_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("pulse_id", String(64), nullable=False),
    Column("objective_id", String(64), nullable=True),
    Column("project_id", String(255), nullable=True),
    Column("kind", String(32), nullable=False),
    Column("state", String(32), nullable=False, server_default="evaluating"),
    Column("urgency", String(16), nullable=False, server_default="normal"),
    Column("title", String(180), nullable=False),
    Column("summary_markdown", Text, nullable=False, server_default=""),
    Column("why_now", String(400), nullable=False, server_default=""),
    Column("dedupe_key", String(64), nullable=False),
    Column("scores_json", Text, nullable=False, server_default="{}"),
    Column("composite_score", Float, nullable=False, server_default="0.0"),
    Column("orchestrated_conversation_id", String(255), nullable=True),
    Column("worktree_branch", String(160), nullable=True),
    Column("agents_involved_json", Text, nullable=False, server_default="[]"),
    Column("topic_tags_json", Text, nullable=False, server_default="[]"),
    Column("tokens_spent", Integer, nullable=False, server_default="0"),
    Column("tainted", Boolean, nullable=False, server_default=false()),
    Column("actions_schema_json", Text, nullable=False, server_default="[]"),
    Column("metadata_json", Text, nullable=False, server_default="{}"),
    Column("resolved_via", String(24), nullable=True),
    Column("resolved_at", DateTime(timezone=True), nullable=True),
    Column("snoozed_until", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_pulse_initiatives_pulse_id",
        ondelete="CASCADE",
    ),
    CheckConstraint(
        "kind IN ('discovery', 'proposal', 'investigation', 'code_preparation', "
        "'blocked_followup', 'objective_suggestion', 'daily_digest', 'feed_item')",
        name="ck_pulse_initiatives_kind",
    ),
    CheckConstraint(
        "state IN ('evaluating', 'running', 'awaiting_approval', 'ready', 'approved', "
        "'rejected', 'snoozed', 'cancelled', 'failed')",
        name="ck_pulse_initiatives_state",
    ),
    CheckConstraint(
        "urgency IN ('immediate', 'normal', 'digest')",
        name="ck_pulse_initiatives_urgency",
    ),
)
Index("ix_pulse_initiatives_user_created", pulse_initiatives.c.user_id, pulse_initiatives.c.created_at)
Index("ix_pulse_initiatives_pulse_state", pulse_initiatives.c.pulse_id, pulse_initiatives.c.state)
Index(
    "ix_pulse_initiatives_dedupe",
    pulse_initiatives.c.pulse_id,
    pulse_initiatives.c.dedupe_key,
    pulse_initiatives.c.created_at,
)

pulse_observation_cursors = Table(
    "pulse_observation_cursors",
    metadata,
    Column("pulse_id", String(64), nullable=False),
    Column("collector_name", String(64), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("cursor_json", Text, nullable=False, server_default="{}"),
    Column("last_delta_count", Integer, nullable=False, server_default="0"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("pulse_id", "collector_name", name="pk_pulse_observation_cursors"),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_pulse_observation_cursors_pulse_id",
        ondelete="CASCADE",
    ),
)
Index("ix_pulse_observation_cursors_user", pulse_observation_cursors.c.user_id)

pulse_feedback_signals = Table(
    "pulse_feedback_signals",
    metadata,
    Column("signal_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("pulse_id", String(64), nullable=False),
    Column("initiative_id", String(64), nullable=True),
    Column("signal_kind", String(32), nullable=False),
    Column("topic_tags_json", Text, nullable=False, server_default="[]"),
    Column("note", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_pulse_feedback_signals_pulse_id",
        ondelete="CASCADE",
    ),
    CheckConstraint(
        "signal_kind IN ('approve', 'helpful', 'not_relevant', 'too_frequent', "
        "'snooze', 'reject', 'cancel', 'conversational')",
        name="ck_pulse_feedback_signals_kind",
    ),
)
Index("ix_pulse_feedback_signals_user", pulse_feedback_signals.c.user_id)

pulse_preference_weights = Table(
    "pulse_preference_weights",
    metadata,
    Column("pulse_id", String(64), nullable=False),
    Column("topic_tag", String(80), nullable=False),
    Column("user_id", String(255), nullable=False),
    Column("weight", Float, nullable=False, server_default="0.0"),
    Column("sample_count", Integer, nullable=False, server_default="0"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("pulse_id", "topic_tag", name="pk_pulse_preference_weights"),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_pulse_preference_weights_pulse_id",
        ondelete="CASCADE",
    ),
)
Index("ix_pulse_preference_weights_user", pulse_preference_weights.c.user_id)

pulse_events = Table(
    "pulse_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(255), nullable=False),
    Column("pulse_id", String(64), nullable=False),
    Column("event_type", String(64), nullable=False),
    Column("payload_json", Text, nullable=False, server_default="{}"),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_pulse_events_user_id", pulse_events.c.user_id, pulse_events.c.id)
Index("ix_pulse_events_created_at", pulse_events.c.created_at)

discord_pulse_routes = Table(
    "discord_pulse_routes",
    metadata,
    Column("route_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("pulse_id", String(64), nullable=False),
    Column("delivery_mode", String(16), nullable=False, server_default="dm"),
    Column("guild_id", String(64), nullable=True),
    Column("channel_id", String(64), nullable=True),
    Column("thread_id", String(64), nullable=True),
    Column("dedicated_bot_token_ciphertext", Text, nullable=True),
    Column("dedicated_bot_token_hint", String(32), nullable=True),
    Column("dedicated_bot_application_id", String(64), nullable=True),
    Column("dedicated_bot_user_id", String(64), nullable=True),
    Column("dedicated_bot_username", String(120), nullable=True),
    Column("voice_reply_enabled", Boolean, nullable=False, server_default=false()),
    Column("enabled", Boolean, nullable=False, server_default=true()),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_discord_pulse_routes_pulse",
        ondelete="CASCADE",
    ),
    UniqueConstraint("user_id", "pulse_id", name="uq_discord_pulse_routes_user_pulse"),
    CheckConstraint(
        "delivery_mode IN ('dm', 'channel', 'thread')",
        name="ck_discord_pulse_routes_mode",
    ),
)
Index("ix_discord_pulse_routes_user", discord_pulse_routes.c.user_id)
Index("ix_discord_pulse_routes_channel", discord_pulse_routes.c.user_id, discord_pulse_routes.c.channel_id)

pulse_notification_deliveries = Table(
    "pulse_notification_deliveries",
    metadata,
    Column("delivery_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("pulse_id", String(64), nullable=False),
    Column("initiative_id", String(64), nullable=True),
    Column("event_id", String(64), nullable=False),
    Column("channel_kind", String(24), nullable=False),
    Column("urgency", String(16), nullable=False, server_default="normal"),
    Column("target_ref", String(128), nullable=False),
    Column("status", String(24), nullable=False),
    Column("external_channel_id", String(64), nullable=True),
    Column("external_message_id", String(64), nullable=True),
    Column("payload_summary_json", Text, nullable=True),
    Column("scheduled_after", DateTime(timezone=True), nullable=True),
    Column("sent_at", DateTime(timezone=True), nullable=True),
    Column("resolved_at", DateTime(timezone=True), nullable=True),
    Column("resolved_via", String(24), nullable=True),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_pulse_notif_deliveries_pulse",
        ondelete="CASCADE",
    ),
    ForeignKeyConstraint(
        ["initiative_id"],
        ["pulse_initiatives.initiative_id"],
        name="fk_pulse_notif_deliveries_initiative",
        ondelete="SET NULL",
    ),
    UniqueConstraint("event_id", name="uq_pulse_notif_deliveries_event_id"),
    CheckConstraint(
        "channel_kind IN ('web', 'discord', 'mobile_push', 'mobile_stream')",
        name="ck_pulse_notif_deliveries_channel",
    ),
    CheckConstraint(
        "urgency IN ('immediate', 'normal', 'digest')",
        name="ck_pulse_notif_deliveries_urgency",
    ),
    CheckConstraint(
        "status IN ('pending', 'grace_delayed', 'queued_digest', 'sending', 'sent', "
        "'resolved', 'failed', 'suppressed')",
        name="ck_pulse_notif_deliveries_status",
    ),
)
Index(
    "uq_pulse_notif_deliveries_init_target",
    pulse_notification_deliveries.c.user_id,
    pulse_notification_deliveries.c.initiative_id,
    pulse_notification_deliveries.c.channel_kind,
    pulse_notification_deliveries.c.target_ref,
    unique=True,
    sqlite_where=text("initiative_id IS NOT NULL"),
    postgresql_where=text("initiative_id IS NOT NULL"),
)
Index(
    "ix_pulse_notif_deliveries_user_status",
    pulse_notification_deliveries.c.user_id,
    pulse_notification_deliveries.c.status,
    pulse_notification_deliveries.c.scheduled_after,
)
Index(
    "ix_pulse_notif_deliveries_initiative",
    pulse_notification_deliveries.c.user_id,
    pulse_notification_deliveries.c.initiative_id,
)

user_presence_heartbeats = Table(
    "user_presence_heartbeats",
    metadata,
    Column("user_id", String(255), nullable=False),
    Column("surface", String(32), nullable=False),
    Column("client_id", String(64), nullable=False),
    Column("active_conversation_id", String(255), nullable=True),
    Column("window_focused", Boolean, nullable=False, server_default=true()),
    Column("last_seen_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint("user_id", "surface", "client_id", name="pk_user_presence_heartbeats"),
    CheckConstraint(
        "surface IN ('web', 'desktop', 'mobile', 'discord')",
        name="ck_user_presence_surface",
    ),
)
Index(
    "ix_user_presence_user_surface_seen",
    user_presence_heartbeats.c.user_id,
    user_presence_heartbeats.c.surface,
    user_presence_heartbeats.c.last_seen_at,
)

pulse_action_resolutions = Table(
    "pulse_action_resolutions",
    metadata,
    Column("resolution_id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("pulse_id", String(64), nullable=False),
    Column("message_id", String(255), nullable=False),
    Column("group_id", String(64), nullable=False),
    Column("option_id", String(64), nullable=False),
    Column("lease_token", Text, nullable=False),
    Column("attempt_count", Integer, nullable=False, server_default="1"),
    Column("state_version", Integer, nullable=False, server_default="1"),
    Column("status", String(24), nullable=False),
    Column("execution_status", String(24), nullable=True),
    Column("result_json", Text, nullable=True),
    Column("error_message", String(500), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    ForeignKeyConstraint(
        ["pulse_id"],
        ["pulse_instances.pulse_id"],
        name="fk_pulse_action_resolutions_pulse_id",
        ondelete="CASCADE",
    ),
    UniqueConstraint(
        "message_id",
        "group_id",
        name="uq_pulse_action_resolutions_msg_group",
    ),
    CheckConstraint(
        "status IN ('processing', 'dispatch_pending', 'completed', 'failed')",
        name="ck_pulse_action_resolutions_status",
    ),
    CheckConstraint(
        "execution_status IS NULL OR execution_status IN ('approved', 'queued', 'running', 'failed')",
        name="ck_pulse_action_resolutions_exec_status",
    ),
)
Index(
    "ix_pulse_action_resolutions_user_pulse",
    pulse_action_resolutions.c.user_id,
    pulse_action_resolutions.c.pulse_id,
    pulse_action_resolutions.c.created_at,
)
Index(
    "ix_pulse_action_resolutions_dispatch_pending",
    pulse_action_resolutions.c.status,
    pulse_action_resolutions.c.updated_at,
)


cli_provider_accounts = Table(
    "cli_provider_accounts", metadata,
    Column("id", String(64), primary_key=True),
    Column("user_id", String(255), nullable=False),
    Column("provider", String(64), nullable=False),
    Column("label", String(120), nullable=False),
    Column("email", String(256), nullable=True),
    Column("account_kind", String(32), nullable=False),
    Column("position", Integer, nullable=False, server_default="0"),
    Column("enabled", Boolean, nullable=False, server_default=true()),
    Column("status", String(32), nullable=False, server_default="active"),
    Column("cooldown_until", DateTime(timezone=True), nullable=True),
    Column("config_json", Text, nullable=False, server_default="{}"),
    Column("proxy_url_ciphertext", Text, nullable=True),
    Column("last_quota_json", Text, nullable=True),
    Column("last_health_json", Text, nullable=True),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_cli_provider_accounts_user_provider",
    cli_provider_accounts.c.user_id,
    cli_provider_accounts.c.provider,
)


cli_account_routing_prefs = Table(
    "cli_account_routing_prefs", metadata,
    Column("user_id", String(255), primary_key=True),
    Column("provider", String(64), primary_key=True),
    Column("mode", String(16), nullable=False, server_default="auto"),
    Column("primary_account_id", String(64), nullable=True),
    Column("fixed_account_id", String(64), nullable=True),
    Column("weekly_switch_pct", Integer, nullable=False, server_default="85"),
    Column("five_hour_switch_pct", Integer, nullable=False, server_default="80"),
    Column("sticky_by_conversation", Boolean, nullable=False, server_default=true()),
    Column("fallback_to_local", Boolean, nullable=False, server_default=true()),
    Column("stage_media_to_remote", Boolean, nullable=False, server_default=true()),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


cli_conversation_account_bindings = Table(
    "cli_conversation_account_bindings", metadata,
    Column("user_id", String(255), primary_key=True),
    Column("conversation_id", String(128), primary_key=True),
    Column("provider", String(64), primary_key=True),
    Column("mode", String(16), nullable=False, server_default="inherit"),
    Column("fixed_account_id", String(64), nullable=True),
    Column("sticky_account_id", String(64), nullable=True),
    Column("last_used_account_id", String(64), nullable=True),
    Column("last_route", String(64), nullable=True),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_cli_conv_account_bindings_user_provider",
    cli_conversation_account_bindings.c.user_id,
    cli_conversation_account_bindings.c.provider,
)


user_theme_state = Table(
    "user_theme_state",
    metadata,
    Column("user_id", String(255), primary_key=True),
    Column("general_ref", String(80), nullable=True),
    Column("chat_ref", String(80), nullable=True),
    Column("code_ref", String(80), nullable=True),
    Column("pulse_ref", String(80), nullable=True),
    Column("use_theme_layout", Boolean, nullable=False, server_default=true()),
    Column("revision", Integer, nullable=False, server_default="0"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


user_theme_css_approvals = Table(
    "user_theme_css_approvals",
    metadata,
    Column("user_id", String(255), nullable=False),
    Column("theme_id", String(80), nullable=False),
    Column("css_sha256", String(64), nullable=False),
    Column("approved_at", DateTime(timezone=True), nullable=False),
    PrimaryKeyConstraint(
        "user_id",
        "theme_id",
        "css_sha256",
        name="pk_user_theme_css_approvals",
    ),
)


def create_engine_for_tests(url: str = "sqlite:///:memory:", **kwargs):
    return create_engine(url, future=True, **kwargs)


__all__ = [
    "metadata",
    "persistence_audit",
    "persistence_idempotency",
    "persistence_outbox",
    "persistence_records",
    "persistence_clock",
    "dispatches",
    "dispatch_attempts",
    "schedules",
    "schedule_occurrences",
    "scheduled_chat_tasks",
    "security_pats",
    "security_sessions",
    "security_revocations",
    "security_rate_limit_hits",
    "event_stream_bindings",
    "multi_agent_events",
    "tool_activity_events",
    "tool_invocations",
    "conversation_activity_events",
    "conversation_agents",
    "conversation_agent_usage",
    "conversation_agent_controls",
    "execution_checkpoints",
    "execution_effects",
    "turn_quality_metrics",
    "conversation_turn_steps",
    "conversations",
    "projects",
    "workspace_roots",
    "agent_memories",
    "memory_events",
    "user_friend_personas",
    "user_agents",
    "skills",
    "skill_versions",
    "agent_skills",
    "execution_skills",
    "provider_configurations",
    "provider_api_keys",
    "cli_provider_accounts",
    "cli_account_routing_prefs",
    "cli_conversation_account_bindings",
    "mcp_servers",
    "mcp_server_tools",
    "plugins",
    "plugin_contributions",
    "plugin_marketplaces",
    "oauth_tokens",
    "mcp_oauth_clients",
    "oauth_pending_authorizations",
    "discord_bot_configs",
    "friend_session_watches",
    "discord_interaction_bindings",
    "subscription_quota_snapshots",
    "model_context_observations",
    "verification_reviews",
    "verification_findings",
    "agent_runs",
    "agent_worktrees",
    "task_board_items",
    "pipeline_runs",
    "pipeline_step_runs",
    "web_search_settings",
    "instruction_lint_reports",
    "browser_handoff_requests",
    "browser_cdp_sessions",
    "discord_channel_routes",
    "security_devices",
    "security_pairing_codes",
    "security_invites",
    "security_invite_acceptances",
    "security_stream_tickets",
    "instance_shared_providers",
    "instance_shared_usage_daily",
    "user_language_preferences",
    "pulse_instances",
    "pulse_objectives",
    "pulse_initiatives",
    "pulse_observation_cursors",
    "pulse_feedback_signals",
    "pulse_preference_weights",
    "pulse_events",
    "discord_pulse_routes",
    "pulse_notification_deliveries",
    "user_presence_heartbeats",
    "pulse_action_resolutions",
    "user_theme_state",
    "user_theme_css_approvals",
    "create_engine_for_tests",
]
