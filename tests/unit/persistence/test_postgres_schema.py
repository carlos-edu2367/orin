from agentos.persistence.postgres.schema import metadata


def test_persistence_schema_contains_only_the_durable_boundary_tables():
    assert set(metadata.tables) == {
        "persistence_records",
        "persistence_audit",
        "persistence_outbox",
        "persistence_idempotency",
        "persistence_clock",
        "worker_dispatches",
        "worker_dispatch_attempts",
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
        "provider_configurations",
        "provider_api_keys",
        "provider_model_catalog",
        "provider_model_favorites",
        "provider_model_selections",
        "agent_model_configurations",
            "conversation_prompts",
            "conversations",
            "projects",
            "workspace_roots",
            "conversation_messages",
            "conversation_message_attachments",
            "conversation_message_commands",
            "conversation_hook_context",
            "conversation_turns",
            "code_mode_runs",
            "code_mode_checks",
            "conversation_dispatches",
            "execution_checkpoints",
            "execution_effects",
            "turn_quality_metrics",
            "conversation_turn_steps",
            "conversation_events",
            "conversation_activity_events",
            "conversation_tool_records",
            "conversation_agents",
            "conversation_agent_usage",
            "conversation_agent_controls",
            "vision_model_selections",
            "media_model_selections",
            "agent_memories",
            "memory_events",
            "model_context_observations",
            "subscription_quota_snapshots",
            "user_friend_personas",
            "user_agents",
            "skills",
            "skill_versions",
            "agent_skills",
            "execution_skills",
            "runtime_heartbeats",
            "mcp_servers",
            "mcp_server_tools",
            "plugins",
            "plugin_contributions",
            "plugin_marketplaces",
            "oauth_tokens",
            "mcp_oauth_clients",
            "oauth_pending_authorizations",
            "users",
            "instance_setup",
            "auth_login_attempts",
            "conversation_input_queue",
            "conversation_prompt_snapshots",
            "conversation_compact_boundaries",
            "conversation_sessions",
            "conversation_directories",
            "agent_mailbox",
            "plugin_settings",
        "discord_bot_configs",
        "discord_channel_routes",
        "discord_interaction_bindings",
        "friend_session_watches",
        "verification_reviews",
        "verification_findings",
        "agent_runs",
        "agent_worktrees",
        "task_board_items",
        "pipeline_runs",
        "pipeline_step_runs",
        "conversation_permission_grants",
        "web_search_settings",
        "instruction_lint_reports",
        "browser_handoff_requests",
        "browser_cdp_sessions",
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
        "pulse_action_resolutions",
        "pulse_observation_cursors",
        "pulse_feedback_signals",
        "pulse_preference_weights",
        "pulse_events",
        "discord_pulse_routes",
        "pulse_notification_deliveries",
        "user_presence_heartbeats",
        "user_theme_css_approvals",
        "user_theme_state",
        "cli_provider_accounts",
        "cli_account_routing_prefs",
        "cli_conversation_account_bindings",
    }


def test_schema_has_ownership_versions_and_integrity_constraints():
    records = metadata.tables["persistence_records"]
    outbox = metadata.tables["persistence_outbox"]
    idempotency = metadata.tables["persistence_idempotency"]

    for column in ("record_ref", "record_type", "version", "user_id", "workspace_id", "agent_id", "execution_id", "classification"):
        assert column in records.c
    assert any(constraint.name == "uq_persistence_records_record_ref" for constraint in records.constraints)
    assert any(constraint.name == "uq_persistence_outbox_event_id" for constraint in outbox.constraints)
    assert any(constraint.name == "uq_persistence_idempotency_scope" for constraint in idempotency.constraints)
    assert idempotency.c.workspace_scope.nullable is False
    assert idempotency.c.correlation_id.nullable is False
    assert idempotency.c.records.nullable is False
    assert any(constraint.name == "ck_persistence_idempotency_revision_nonnegative" for constraint in idempotency.constraints)


def test_schema_keeps_code_mode_runs_and_validation_evidence_durable():
    turns = metadata.tables["conversation_turns"]
    runs = metadata.tables["code_mode_runs"]
    checks = metadata.tables["code_mode_checks"]

    assert "code_mode" in turns.c
    assert {"run_id", "execution_id", "turn_id", "stage", "autonomy", "plan_path", "completion_kind", "caveats"} <= set(runs.c.keys())
    assert {"check_id", "run_id", "category", "label", "state", "evidence_ref", "details"} <= set(checks.c.keys())


def test_schema_binds_audit_and_outbox_to_the_full_record_scope():
    records = metadata.tables["persistence_records"]
    audit = metadata.tables["persistence_audit"]
    outbox = metadata.tables["persistence_outbox"]

    assert "workspace_scope" in records.c
    assert "workspace_scope" in audit.c
    assert "workspace_scope" in outbox.c
    assert any(constraint.name == "uq_persistence_records_ownership" for constraint in records.constraints)
    assert any(len(constraint.column_keys) == 8 for constraint in audit.foreign_key_constraints)
    assert any(len(constraint.column_keys) == 8 for constraint in outbox.foreign_key_constraints)


def test_schema_includes_friend_persona_and_affective_memory_columns():
    memories = metadata.tables["agent_memories"]
    personas = metadata.tables["user_friend_personas"]

    assert {"emotional_valence", "salience"} <= set(memories.c.keys())
    assert {
        "user_id",
        "version",
        "bond_stage",
        "affinity_score",
        "current_mood",
        "traits_json",
        "style_notes_json",
        "compiled_rubric",
        "interaction_count",
        "soul_sha256",
        "last_reflected_at",
        "updated_at",
    } <= set(personas.c.keys())
