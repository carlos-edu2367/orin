"""Profile B must never read, change or observe profile A's data.

Every /v1 route must be classified below. A new route without a class fails
``test_every_route_is_classified`` until someone decides how it is isolated.
"""
import json
from datetime import UTC, datetime

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import insert

from agentos.conversations.chat import PostgresChatStore
from agentos.installation import reset_cached_paths
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.schema import agent_memories, provider_configurations, provider_model_catalog, tool_activity_events
from agentos.projects.store import PostgresProjectStore
from agentos.scheduler.scheduled_chats import ScheduledChatInput, ScheduledChatService

from tests.integration.server_world import build_server_world

SECRET = "SEGREDO-A"

# A route is OWNED when its path names a resource that belongs to someone;
# B must get 404 (reads) or 404/422 (writes with a placeholder body) and A's
# data must be intact afterwards. LISTING routes must not mention A's data.
# The other classes hold no other profile's data by construction.
OWNED = {
    ("GET", "/v1/settings/permissions/explanations/{event_id}"),
    ("DELETE", "/v1/uploads/{upload_id}"),
    ("GET", "/v1/projects/{project_id}"), ("PATCH", "/v1/projects/{project_id}"),
    ("PUT", "/v1/projects/{project_id}/workspace"), ("DELETE", "/v1/projects/{project_id}/workspace"),
    ("POST", "/v1/projects/{project_id}/archive"), ("POST", "/v1/projects/{project_id}/conversations"),
    ("GET", "/v1/projects/{project_id}/memories"), ("DELETE", "/v1/projects/{project_id}/memories/{memory_id}"),
    ("PATCH", "/v1/schedules/{schedule_id}"), ("DELETE", "/v1/schedules/{schedule_id}"),
    ("GET", "/v1/schedules/{schedule_id}/runs"), ("POST", "/v1/schedules/{schedule_id}/run-now"),
    ("DELETE", "/v1/memories/{memory_id}"), ("PATCH", "/v1/memories/{memory_id}"),
    ("GET", "/v1/memory/{memory_id}/history"),
    ("POST", "/v1/memory/{memory_id}/approve"),
    ("POST", "/v1/memory/{memory_id}/reject"),
    ("POST", "/v1/memory/{memory_id}/resolve-conflict"),
    ("POST", "/v1/memory/{memory_id}/restore"),
    ("POST", "/v1/memory/{memory_id}/pause"),
    ("POST", "/v1/memory/{memory_id}/resume"),
    ("DELETE", "/v1/friend/memories/{memory_id}"),
    ("GET", "/v1/conversations/{conversation_id}"), ("DELETE", "/v1/conversations/{conversation_id}"),
    ("GET", "/v1/conversations/{conversation_id}/messages"),
    ("GET", "/v1/conversations/{conversation_id}/activities"),
    ("GET", "/v1/conversations/{conversation_id}/turns"),
    ("PATCH", "/v1/conversations/{conversation_id}/permission-mode"),
    ("PATCH", "/v1/conversations/{conversation_id}/project"),
    ("POST", "/v1/conversations/{conversation_id}/workspace/inspect"),
    ("PUT", "/v1/conversations/{conversation_id}/workspace"),
    ("DELETE", "/v1/conversations/{conversation_id}/workspace"),
    ("GET", "/v1/conversations/{conversation_id}/files/{path:path}"),
    ("POST", "/v1/conversations/{conversation_id}/files/{path:path}/open"),
    ("GET", "/v1/conversations/{conversation_id}/preview-proxy/{path:path}"),
    ("GET", "/v1/conversations/{conversation_id}/workspace-files"),
    ("GET", "/v1/conversations/{conversation_id}/worktree"),
    ("POST", "/v1/conversations/{conversation_id}/worktree"),
    ("POST", "/v1/conversations/{conversation_id}/messages"),
    ("POST", "/v1/conversations/{conversation_id}/cancel"),
    ("POST", "/v1/conversations/{conversation_id}/agents/{agent_id}/stop"),
    ("GET", "/v1/conversations/{conversation_id}/agents/{agent_id}/messages"),
    ("POST", "/v1/conversations/{conversation_id}/agents/{agent_id}/messages"),
    ("POST", "/v1/conversations/{conversation_id}/agents/{agent_id}/resume"),
    ("GET", "/v1/conversations/{conversation_id}/agent-runs"),
    ("GET", "/v1/conversations/{conversation_id}/subagents/mode"),
    ("PUT", "/v1/conversations/{conversation_id}/subagents/mode"),
    ("POST", "/v1/conversations/{conversation_id}/subagents/check-health"),
    ("GET", "/v1/conversations/{conversation_id}/agents/{agent_id}/transcript"),
    ("GET", "/v1/conversations/{conversation_id}/background-tasks"),
    ("POST", "/v1/conversations/{conversation_id}/background-tasks/{pid}/stop"),
    ("POST", "/v1/conversations/{conversation_id}/worktrees/{agent_id}/discard"),
    ("POST", "/v1/conversations/{conversation_id}/turns/{turn_id}/resume"),
    ("POST", "/v1/conversations/{conversation_id}/turns/{turn_id}/rewind"),
    ("POST", "/v1/conversations/{conversation_id}/messages/{message_id}/rewind"),
    ("GET", "/v1/conversations/{conversation_id}/file-history"),
    ("GET", "/v1/conversations/{conversation_id}/directories"), ("POST", "/v1/conversations/{conversation_id}/directories"),
    ("DELETE", "/v1/conversations/{conversation_id}/directories/{directory_id}"),
    ("POST", "/v1/conversations/{conversation_id}/queue"), ("GET", "/v1/conversations/{conversation_id}/queue"),
    ("DELETE", "/v1/conversations/{conversation_id}/queue/{queue_id}"),
    ("POST", "/v1/conversations/{conversation_id}/queue/{queue_id}/defer"),
    ("GET", "/v1/conversations/{conversation_id}/context"), ("POST", "/v1/conversations/{conversation_id}/compact"),
    ("GET", "/v1/conversations/{conversation_id}/workspace-trust"), ("POST", "/v1/conversations/{conversation_id}/workspace-trust"),
    ("POST", "/v1/conversations/{conversation_id}/turns/{turn_id}/tool-permission"),
    ("GET", "/v1/conversations/{conversation_id}/permission-grants"),
    ("DELETE", "/v1/conversations/{conversation_id}/permission-grants/{grant_id}"),
    ("POST", "/v1/conversations/{conversation_id}/turns/{turn_id}/cli-lease"),
    ("GET", "/v1/conversations/{conversation_id}/transcript/{entry_id}"),
    ("POST", "/v1/conversations/{conversation_id}/host-requests/{request_id}"),
    ("GET", "/v1/conversations/{conversation_id}/overview"),
    ("GET", "/v1/conversations/{conversation_id}/tasks"), ("POST", "/v1/conversations/{conversation_id}/tasks/{task_id}/stop"),
    ("GET", "/v1/conversations/{conversation_id}/commands"), ("POST", "/v1/conversations/{conversation_id}/statusline"),
    ("POST", "/v1/conversations/{conversation_id}/fork"), ("PATCH", "/v1/conversations/{conversation_id}/title"),
    ("POST", "/v1/conversations/{conversation_id}/shell"),
    ("POST", "/v1/conversations/{conversation_id}/btw"),
    ("POST", "/v1/conversations/{conversation_id}/preview/start"),
    ("GET", "/v1/conversations/{conversation_id}/browser/control"),
    ("POST", "/v1/conversations/{conversation_id}/browser/control/request"),
    ("POST", "/v1/conversations/{conversation_id}/browser/control/take"),
    ("POST", "/v1/conversations/{conversation_id}/browser/control/release"),
    ("POST", "/v1/conversations/{conversation_id}/browser/control/cancel"),
    ("POST", "/v1/conversations/{conversation_id}/browser/control/secret"),
    ("PUT", "/v1/custom-agents/{name}"), ("DELETE", "/v1/custom-agents/{name}"),
    ("PATCH", "/v1/scene/characters/{character_id}"), ("DELETE", "/v1/scene/characters/{character_id}"),
    ("GET", "/v1/scene/characters/{character_id}/{pose}.png"),
    ("GET", "/v1/conversations/{conversation_id}/events"),
    ("GET", "/v1/skills/{skill_id}"), ("PUT", "/v1/skills/{skill_id}"),
    ("DELETE", "/v1/skills/{skill_id}/versions/{version}"), ("GET", "/v1/skills/{skill_id}/agents"),
    ("PATCH", "/v1/skill-proposals/{proposal_id}"),
    ("POST", "/v1/skill-proposals/{proposal_id}/approve"),
    ("DELETE", "/v1/skill-proposals/{proposal_id}"),
    ("GET", "/v1/mcp/servers/{server_id}"), ("POST", "/v1/mcp/servers/{server_id}/approve"),
    ("POST", "/v1/mcp/servers/{server_id}/test"), ("POST", "/v1/mcp/servers/{server_id}/oauth/start"),
    ("POST", "/v1/mcp/servers/{server_id}/oauth/cancel"), ("PUT", "/v1/mcp/servers/{server_id}/enabled"),
    ("PUT", "/v1/mcp/servers/{server_id}/tools/{tool_name}/enabled"), ("DELETE", "/v1/mcp/servers/{server_id}"),
    ("POST", "/v1/executions/{execution_id}/control"), ("POST", "/v1/executions/{execution_id}/input"),
    ("GET", "/v1/executions/{execution_id}"),
    ("POST", "/v1/plugins/{plugin_id}/approve"), ("PUT", "/v1/plugins/{plugin_id}/enabled"),
    ("PUT", "/v1/plugins/{plugin_id}/hooks-enabled"), ("DELETE", "/v1/plugins/{plugin_id}"),
    ("GET", "/v1/plugins/{plugin_id}/config"), ("PUT", "/v1/plugins/{plugin_id}/config"),
    ("PATCH", "/v1/providers/{provider}/keys/{key_id}"), ("DELETE", "/v1/providers/{provider}/keys/{key_id}"),
    ("POST", "/v1/providers/{provider}/keys/{key_id}:activate"),
    ("PATCH", "/v1/providers/{provider}/accounts/{account_id}"), ("DELETE", "/v1/providers/{provider}/accounts/{account_id}"),
    ("POST", "/v1/providers/{provider}/accounts/{account_id}/test"),
    ("POST", "/v1/providers/{provider}/accounts/{account_id}/login/start"),
    ("POST", "/v1/providers/{provider}/accounts/{account_id}/login/complete"),
    ("POST", "/v1/events/streams/{stream_id}/read"), ("GET", "/v1/events/streams/{stream_id}"),
    # Pipelines (0.13.2): /goal hangs off A's conversation; a run, its steps and a pipeline file
    # are looked up through the caller's own conversations and folders.
    ("GET", "/v1/conversations/{conversation_id}/goal"), ("POST", "/v1/conversations/{conversation_id}/goal"),
    ("POST", "/v1/conversations/{conversation_id}/goal/clear"), ("POST", "/v1/conversations/{conversation_id}/goal/resume"),
    ("GET", "/v1/pipeline-runs/{run_id}"), ("GET", "/v1/pipeline-runs/{run_id}/steps/{step_id}/output"),
    ("POST", "/v1/pipeline-runs/{run_id}/pause"), ("POST", "/v1/pipeline-runs/{run_id}/cancel"),
    ("POST", "/v1/pipeline-runs/{run_id}/resume"),
    ("GET", "/v1/pipelines/{pipeline_id}"), ("PUT", "/v1/pipelines/{pipeline_id}"), ("DELETE", "/v1/pipelines/{pipeline_id}"),
    ("POST", "/v1/pipelines/{pipeline_id}/approve"), ("POST", "/v1/pipelines/{pipeline_id}/revoke"),
    ("POST", "/v1/pipelines/{pipeline_id}/estimate"),
    ("DELETE", "/v1/auth/devices/{device_id}"),
    ("DELETE", "/v1/auth/pats/{credential_ref}"),
    # Pulse (Onda 2 / WS2.5 & Onda 4 / WS4.1 & Pulse Muse): every pulse, objective, initiative, soul, library, and memory belongs strictly to its owner.
    ("PATCH", "/v1/pulses/objectives/{objective_id}"),
    ("DELETE", "/v1/pulses/objectives/{objective_id}"),
    ("POST", "/v1/pulses/objectives/{objective_id}/check-now"),
    ("POST", "/v1/pulses/initiatives/{initiative_id}/decision"),
    ("GET", "/v1/pulses/{pulse_id}"),
    ("PATCH", "/v1/pulses/{pulse_id}"),
    ("DELETE", "/v1/pulses/{pulse_id}"),
    ("POST", "/v1/pulses/{pulse_id}/soul/sync"),
    ("GET", "/v1/pulses/{pulse_id}/soul"),
    ("PUT", "/v1/pulses/{pulse_id}/soul"),
    ("GET", "/v1/pulses/{pulse_id}/memories"),
    ("DELETE", "/v1/pulses/{pulse_id}/memories/{memory_id}"),
    ("POST", "/v1/pulses/{pulse_id}/conversation/ensure"),
    ("POST", "/v1/pulses/{pulse_id}/reflect-now"),
    ("GET", "/v1/pulses/{pulse_id}/feed/instructions"),
    ("PATCH", "/v1/pulses/{pulse_id}/feed/instructions"),
    ("POST", "/v1/pulses/{pulse_id}/actions/resolve"),
    ("GET", "/v1/pulses/{pulse_id}/library"),
    ("GET", "/v1/pulses/{pulse_id}/library/content"),
    # Wave 5 (Discord 2.0 Multi-Pulse routing & Zero-Knowledge Mobile Push):
    ("PUT", "/v1/discord/pulse-routes/{pulse_id}"),
    ("DELETE", "/v1/discord/pulse-routes/{pulse_id}"),
    ("DELETE", "/v1/mobile/push/register/{device_id}"),
    ("GET", "/v1/mobile/notifications/{notification_event_id}"),
    # Custom themes (Wave 2B & Wave 4B): per-user theme files, assets, CSS, drafts and export.
    ("GET", "/v1/themes/{theme_id}"),
    ("PUT", "/v1/themes/{theme_id}"),
    ("DELETE", "/v1/themes/{theme_id}"),
    ("POST", "/v1/themes/{theme_id}/duplicate"),
    ("POST", "/v1/themes/{theme_id}/assets"),
    ("GET", "/v1/themes/{theme_id}/assets/{asset_name}"),
    ("GET", "/v1/themes/{theme_id}/css"),
    ("GET", "/v1/themes/{theme_id}/css/source"),
    ("POST", "/v1/themes/{theme_id}/css/check"),
    ("POST", "/v1/themes/{theme_id}/css/approve"),
    ("GET", "/v1/themes/{theme_id}/export"),
    ("GET", "/v1/themes/{theme_id}/draft"),
    ("PUT", "/v1/themes/{theme_id}/draft"),
    ("DELETE", "/v1/themes/{theme_id}/draft"),
    ("POST", "/v1/themes/{theme_id}/draft/publish"),
    *{("GET", f"/v1/{resource}/{{resource_id}}") for resource in ("agents", "capabilities", "tools", "workspaces", "artifacts")},
}
LISTING = {
    ("GET", "/v1/conversations"), ("GET", "/v1/schedules"), ("GET", "/v1/projects"), ("GET", "/v1/projects/sidebar"),
    ("GET", "/v1/memories"), ("GET", "/v1/friend/memories"), ("GET", "/v1/memory/review"),
    ("GET", "/v1/orchestration/verifier/metrics"), ("GET", "/v1/quota"), ("GET", "/v1/context/windows"), ("GET", "/v1/skills"), ("GET", "/v1/skill-proposals"), ("GET", "/v1/plugins"), ("GET", "/v1/plugins/commands"),
    ("GET", "/v1/plugins/marketplaces"), ("GET", "/v1/mcp/servers"), ("GET", "/v1/executions"),
    ("GET", "/v1/runtime/quality"), ("GET", "/v1/files"), ("GET", "/v1/custom-agents"),
    ("GET", "/v1/scene/characters"),
    ("GET", "/v1/pipelines"), ("GET", "/v1/pipeline-runs"),
    ("GET", "/v1/activity"), ("GET", "/v1/activity/export.csv"),
    ("GET", "/v1/auth/devices"), ("GET", "/v1/auth/pats"),
    ("GET", "/v1/pulses"), ("GET", "/v1/pulses/feed"), ("GET", "/v1/pulses/objectives"),
    ("GET", "/v1/discord/pulse-routes"),
    ("GET", "/v1/orin-pc/conversations"),
    ("GET", "/v1/themes"),
    *{("GET", f"/v1/{resource}") for resource in ("agents", "capabilities", "tools", "workspaces", "artifacts")},
}
SCOPED = {
    ("GET", "/v1/providers/{provider}"), ("PUT", "/v1/providers/{provider}"), ("DELETE", "/v1/providers/{provider}"),
    ("GET", "/v1/custom-providers"), ("POST", "/v1/custom-providers"), ("POST", "/v1/custom-providers/test"),
    ("DELETE", "/v1/custom-providers/{provider}"),
    ("GET", "/v1/providers/{provider}/keys"), ("POST", "/v1/providers/{provider}/keys"),
    ("PUT", "/v1/providers/{provider}/keys:reorder"), ("PUT", "/v1/providers/{provider}/keys:cooldown"),
    ("GET", "/v1/providers/{provider}/accounts"), ("POST", "/v1/providers/{provider}/accounts"),
    ("PUT", "/v1/providers/{provider}/accounts/routing"), ("POST", "/v1/providers/{provider}/accounts/refresh-quotas"),
    ("POST", "/v1/providers/{provider}/models:refresh"), ("GET", "/v1/providers/{provider}/models"),
    ("POST", "/v1/providers/{provider}/models"), ("DELETE", "/v1/providers/{provider}/custom-models/{model_id:path}"),
    ("PUT", "/v1/providers/{provider}/favorites/{model_id:path}"), ("DELETE", "/v1/providers/{provider}/favorites/{model_id:path}"),
    ("POST", "/v1/providers/ollama/test"), ("POST", "/v1/providers/opencode/test"), ("POST", "/v1/providers/nvidia/test"), ("POST", "/v1/providers/anthropic/test"),
    ("GET", "/v1/runtime/settings"), ("PUT", "/v1/runtime/settings"),
    ("GET", "/v1/code-mode/settings"), ("PUT", "/v1/code-mode/settings"),
    ("GET", "/v1/settings/vision-model"), ("PUT", "/v1/settings/vision-model"),
    ("GET", "/v1/settings/media-models"), ("PUT", "/v1/settings/media-models/{modality}"),
    ("GET", "/v1/friend/persona"), ("PUT", "/v1/friend/persona"), ("POST", "/v1/friend/soul/sync"),
    ("POST", "/v1/conversations/friend/ensure"),
    ("GET", "/v1/integrations/discord"), ("PUT", "/v1/integrations/discord"),
    ("POST", "/v1/integrations/discord/test"), ("DELETE", "/v1/integrations/discord"),
    ("GET", "/v1/live-voice/capabilities"),
    ("POST", "/v1/live-voice/wake-check"),
    ("POST", "/v1/live-voice/transcribe"),
    ("GET", "/v1/files/download"),
    ("PUT", "/v1/scene/characters/names"), ("PUT", "/v1/scene/characters/bindings"),
    # Skill preferences keyed by (caller, agent_id): an agent id names a role,
    # not a record someone owns, so every profile reads and writes its own row.
    ("GET", "/v1/agents/{agent_id}/skills"), ("PUT", "/v1/agents/{agent_id}/skills"),
    ("DELETE", "/v1/context/windows/{provider}/{model_id:path}"),
    ("GET", "/v1/quota/stream"),
    ("GET", "/v1/events/global"),
    ("POST", "/v1/memory/lint"),
    ("GET", "/v1/memory/lint/latest"),
    ("POST", "/v1/memory/consolidate"),
    ("GET", "/v1/memory/consolidate/status"),
    ("GET", "/v1/onboarding/status"),
    ("GET", "/v1/schedules/health"),
    ("GET", "/v1/settings/web-search"),
    ("PUT", "/v1/settings/web-search"),
    ("DELETE", "/v1/settings/web-search/key"),
    ("POST", "/v1/pipelines/validate"),  # stateless: checks the YAML text it receives
    ("GET", "/v1/auth/preferences"),
    ("PATCH", "/v1/auth/preferences"),
    ("POST", "/v1/auth/stream-ticket"),
    ("POST", "/v1/auth/devices/pairing-code"),
    ("GET", "/v1/shared-pool/status"),
    ("GET", "/v1/discord/guilds"),
    ("GET", "/v1/discord/guilds/{guild_id}/channels"),
    ("POST", "/v1/mobile/push/register"),
    ("POST", "/v1/mobile/push/test"),
    ("GET", "/v1/events/mobile-stream"),
    ("POST", "/v1/presence/heartbeat"),
    ("GET", "/v1/themes/active"),
    ("PUT", "/v1/themes/active"),
}
CREATE = {
    ("POST", "/v1/executions"), ("POST", "/v1/uploads"), ("POST", "/v1/workspaces/inspect"), ("POST", "/v1/conversations"),
    ("POST", "/v1/schedules"), ("POST", "/v1/projects"), ("POST", "/v1/skills"), ("POST", "/v1/plugins/inspect"),
    ("POST", "/v1/plugins/library/infer-mcp"), ("POST", "/v1/plugins/marketplaces"), ("POST", "/v1/mcp/servers"),
    ("POST", "/v1/events/streams"), ("POST", "/v1/files/folders"), ("POST", "/v1/files/import"),
    ("POST", "/v1/custom-agents"),
    ("POST", "/v1/scene/characters"),
    ("POST", "/v1/pipeline-runs"),
    ("POST", "/v1/auth/pats"),
    ("POST", "/v1/pulses"),
    ("POST", "/v1/pulses/objectives"),
    ("POST", "/v1/orin-pc/conversations"),
    ("POST", "/v1/themes"),
    ("POST", "/v1/themes/import"),
    ("POST", "/v1/theme-presets/{slug}/duplicate"),
}
INSTANCE = {
    ("GET", "/v1/plugins/library"), ("GET", "/v1/mcp/catalog"), ("GET", "/v1/installation/status"), ("GET", "/v1/instance"),
    ("GET", "/v1/pulses/templates"),
    ("GET", "/v1/mobile/compatibility"),
    ("GET", "/v1/live-voice/hardware"), ("GET", "/v1/live-voice/hardware-status"),
    # Local voice engines (and Chatterbox reference clips) are installed once per machine.
    ("GET", "/v1/live-voice/engines/default-stack/install"), ("POST", "/v1/live-voice/engines/default-stack/install"),
    ("GET", "/v1/live-voice/engines/{engine}/install"), ("POST", "/v1/live-voice/engines/{engine}/install"),
    ("DELETE", "/v1/live-voice/engines/{engine}"),
    ("POST", "/v1/live-voice/engines/chatterbox/voices"), ("DELETE", "/v1/live-voice/engines/chatterbox/voices/{clip_id}"),
    ("DELETE", "/v1/installation/versions/{version}"), ("POST", "/v1/installation/rollback"),
    ("GET", "/v1/installation/db/status"), ("POST", "/v1/installation/db/compact"),
    ("GET", "/v1/installation/update/status"), ("POST", "/v1/installation/update/prepare"),
    ("POST", "/v1/installation/update/apply"),
    ("POST", "/v1/installation/diagnostics"),
    ("GET", "/v1/installation/autostart"), ("PUT", "/v1/installation/autostart"),
    ("GET", "/v1/remote-access/status"),
    ("POST", "/v1/remote-access/password"),
    ("POST", "/v1/remote-access/start"),
    ("POST", "/v1/remote-access/stop"),
    ("POST", "/v1/remote-access/pairing-code"),
    ("GET", "/v1/remote-access/devices"),
    ("DELETE", "/v1/remote-access/devices/{device_id}"),
    ("GET", "/v1/orin-pc"),
    ("POST", "/v1/orin-pc/install"),
    ("POST", "/v1/orin-pc/install/cancel"),
    ("POST", "/v1/orin-pc/start"),
    ("POST", "/v1/orin-pc/stop"),
    ("POST", "/v1/orin-pc/restart"),
    ("PATCH", "/v1/orin-pc/settings"),
    ("POST", "/v1/orin-pc/password"),
    ("POST", "/v1/orin-pc/uninstall"),
    ("GET", "/v1/orin-pc/context"),
    ("POST", "/v1/providers/omniroute/test"), ("POST", "/v1/providers/omniroute/install"), ("GET", "/v1/providers/omniroute/install"),
    ("GET", "/v1/providers/omniroute/runtime"), ("PUT", "/v1/providers/omniroute/runtime"), ("POST", "/v1/providers/omniroute/runtime/actions"),
    # Whether a vendor CLI is installed and signed in is a fact about this machine, not about a profile.
    *{("GET", f"/v1/providers/{cli}/status") for cli in ("openai-codex", "codex-cli", "google-antigravity", "antigravity-cli", "claude-cli")},
    # Updating the Claude Code CLI changes this machine's binary, not a profile's data.
    ("POST", "/v1/providers/claude-cli/update"),
    # Unified CLI setup (install, passive status/test and guided login) operates on host CLIs.
    ("GET", "/v1/cli-setup/status"),
    ("GET", "/v1/cli-setup/{provider}/status"),
    ("POST", "/v1/cli-setup/{provider}/install"),
    ("POST", "/v1/cli-setup/{provider}/test"),
    ("POST", "/v1/cli-setup/{provider}/login/start"),
    ("GET", "/v1/cli-setup/{provider}/login/{session_id}"),
    ("POST", "/v1/cli-setup/{provider}/login/{session_id}/complete"),
    ("POST", "/v1/cli-setup/{provider}/login/{session_id}/cancel"),
    # Bound to a single-use state value created by the profile that started the sign-in.
    ("GET", "/v1/mcp/oauth/callback"),
    # W7: host settings files (local profile only; a shared server answers 404 to every one of them).
    ("GET", "/v1/settings/effective"), ("PUT", "/v1/settings/permissions"),
    ("POST", "/v1/settings/permissions/what-if"), ("POST", "/v1/settings/permissions/backtest"),
    ("GET", "/v1/settings/orchestration"), ("PUT", "/v1/settings/orchestration"),
    ("GET", "/v1/settings/hooks"), ("PUT", "/v1/settings/hooks"),
    ("GET", "/v1/settings/agents"), ("PUT", "/v1/settings/agents/{name}"), ("DELETE", "/v1/settings/agents/{name}"),
    ("GET", "/v1/settings/output-styles"), ("PUT", "/v1/settings/output-styles"),
    ("GET", "/v1/settings/keybindings"), ("PUT", "/v1/settings/keybindings"),
    ("GET", "/v1/settings/trusted-folders"), ("POST", "/v1/settings/trusted-folders/revoke"),
    ("GET", "/v1/settings/mcp"), ("PUT", "/v1/settings/mcp/approval"),
    ("GET", "/v1/settings/browser/profiles"),
    ("PUT", "/v1/settings/browser/profiles/mode"),
    ("DELETE", "/v1/settings/browser/profiles/{profile_id}"),
    # Built-in read-only theme presets shipped with the Orin instance.
    ("GET", "/v1/theme-presets"),
    ("GET", "/v1/theme-presets/{slug}"),
    ("GET", "/v1/theme-presets/{slug}/assets/{asset_name}"),
}
AUTH = {
    ("GET", "/v1/auth/me"),
    ("POST", "/v1/auth/setup"),
    ("POST", "/v1/auth/login"),
    ("POST", "/v1/auth/logout"),
    ("POST", "/v1/auth/password"),
    ("POST", "/v1/auth/devices/pair"),
    ("POST", "/v1/auth/devices/refresh"),
    ("GET", "/v1/auth/invites/{token}"),
    ("POST", "/v1/auth/invites/{token}/accept"),
}
ADMIN = {
    ("GET", "/v1/admin/users"),
    ("POST", "/v1/admin/users"),
    ("PATCH", "/v1/admin/users/{user_id}"),
    ("POST", "/v1/admin/users/{user_id}/reset-password"),
    ("GET", "/v1/admin/invites"),
    ("POST", "/v1/admin/invites"),
    ("DELETE", "/v1/admin/invites/{invite_id}"),
    ("GET", "/v1/admin/shared-pool"),
    ("PUT", "/v1/admin/shared-pool/{provider}"),
    ("DELETE", "/v1/admin/shared-pool/{provider}"),
}
CLASSIFIED = OWNED | LISTING | SCOPED | CREATE | INSTANCE | AUTH | ADMIN


@pytest.fixture()
def world(tmp_path, monkeypatch):
    yield build_server_world(tmp_path, monkeypatch)
    reset_cached_paths()


def _routes(app):
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/v1"):
            for method in route.methods - {"HEAD", "OPTIONS"}:
                yield method, route.path


def test_every_route_is_classified(world):
    unclassified = sorted(set(_routes(world.app)) - CLASSIFIED)
    assert not unclassified, f"classify these routes in test_profile_isolation.py: {unclassified}"
    stale = sorted(CLASSIFIED - set(_routes(world.app)))
    assert not stale, f"these classified routes no longer exist: {stale}"


def _seed(world, a):
    now = datetime.now(UTC)
    engine = world.engine
    project = PostgresProjectStore(engine).create(user_id=a.user_id, name=f"{SECRET} projeto", description=None)
    chat = PostgresChatStore(engine, PostgresAgenticActivityStore(engine, "cursor-secret"))
    conversation = chat.create(user_id=a.user_id, message=f"{SECRET} conversa", provider="openrouter", model_id="model-1", idempotency_key="seed-a")
    with engine.begin() as connection:
        connection.execute(insert(agent_memories).values(memory_id="mem_a", user_id=a.user_id, fact=f"{SECRET} memória", tags=[], created_at=now, updated_at=now))
        connection.execute(insert(tool_activity_events).values(
            event_id="tae_seed_a",
            event_type="tool.attempt_decided",
            user_id=a.user_id,
            workspace_id=None,
            agent_id="main",
            execution_id="exec_seed_a",
            correlation_id="corr_seed_a",
            invocation_id="inv_seed_a",
            conversation_id=conversation.conversation_id,
            turn_id="turn_seed_a",
            attempt_id="att_seed_a",
            initiator_kind="person",
            event={
                "event_type": "tool.attempt_decided",
                "occurred_at": now.isoformat(),
                "payload": {
                    "tool_name": "run_command",
                    "decision": "deny",
                    "layer": "deny",
                    "rule": "Bash(rm *)",
                    "reason": f"{SECRET} regra",
                    "initiator_kind": "person",
                },
            },
            created_at=now,
        ))
        connection.execute(insert(provider_model_catalog).values(
            user_id=a.user_id, provider="openrouter", model_id="model-1", display_name="Model",
            capabilities=[], input_modalities=[], output_modalities=[], refreshed_at=now, created_at=now, updated_at=now,
        ))
        connection.execute(insert(provider_configurations).values(
            user_id=a.user_id, provider="openrouter", enabled=True, model=None, base_url=None, secret_ref="test",
            key_cooldown_seconds=60, catalog_refreshed_at=now, created_at=now, updated_at=now,
        ))
    schedule = ScheduledChatService(engine).create(a.user_id, ScheduledChatInput(f"{SECRET} agenda", "openrouter", "model-1", "UTC", "hourly"), idempotency_key="seed-a")
    skill = a.api.post("/v1/skills", json={"name": f"{SECRET} skill", "description": "d", "instructions": "faça"}, headers=a.headers())
    assert skill.status_code == 201, skill.text
    server = a.api.post("/v1/mcp/servers", json={"display_name": f"{SECRET} mcp", "transport": "http", "url": "https://mcp.example.com/mcp"}, headers=a.headers())
    assert server.status_code == 201, server.text
    upload = a.api.post("/v1/uploads", files={"file": ("a.txt", f"{SECRET} upload".encode(), "text/plain")}, headers=a.headers())
    assert upload.status_code == 201, upload.text
    a.api.post("/v1/files/folders", json={"parent": "", "name": "segredo-a"}, headers=a.headers())
    agent = a.api.post("/v1/custom-agents", json={"name": "agente-a", "description": f"{SECRET} agente", "prompt": "faça"}, headers=a.headers())
    assert agent.status_code == 201, agent.text
    import io
    from PIL import Image
    png_buf = io.BytesIO()
    Image.new("RGBA", (2, 2), (255, 0, 0, 255)).save(png_buf, format="PNG")
    character = a.api.post(
        "/v1/scene/characters",
        data={"name": f"{SECRET} char"},
        files={"idle": ("idle.png", png_buf.getvalue(), "image/png")},
        headers=a.headers(),
    )
    assert character.status_code == 201, character.text
    from agentos.skills.proposals import SkillProposalStore

    proposal = SkillProposalStore().propose(
        a.user_id,
        {
            "action": "create",
            "name": f"{SECRET} proposta skill",
            "description": f"{SECRET} procedimento técnico",
            "when_to_use": ["quando precisar diagnosticar falha"],
            "when_not_to_use": ["quando for revisão simples"],
            "requires_tools": ["read_file"],
            "tags": ["diagnostico"],
            "instructions": "## Workflow\n1. Inspecione o arquivo.\n\n## Validation\n1. Rode o teste.",
        },
        conversation_id=conversation.conversation_id,
    )
    pairing = a.api.post("/v1/auth/devices/pairing-code", json={}, headers=a.headers())
    assert pairing.status_code == 201, pairing.text
    paired = world.client().post(
        "/v1/auth/devices/pair",
        json={
            "pairing_code": pairing.json()["pairing_code"],
            "device_name": f"{SECRET} celular",
            "platform": "android",
        },
    )
    assert paired.status_code == 201, paired.text
    pat_a = a.api.post(
        "/v1/auth/pats",
        json={"name": f"{SECRET} key", "scopes": ["pulse:read"]},
        headers=a.headers(),
    )
    assert pat_a.status_code == 201, pat_a.text
    from agentos.pulse.store import PulseStore

    pulse_a = a.api.post(
        "/v1/pulses",
        json={"display_name": f"{SECRET} Pulse", "template_id": "engineering"},
        headers=a.headers(),
    )
    assert pulse_a.status_code == 201, pulse_a.text
    pulse_a_id = pulse_a.json()["pulse_id"]
    objective_a = a.api.post(
        "/v1/pulses/objectives",
        json={"pulse_id": pulse_a_id, "title": f"{SECRET} objetivo"},
        headers=a.headers(),
    )
    assert objective_a.status_code == 201, objective_a.text
    objective_a_id = objective_a.json()["objective_id"]
    initiative_a = PulseStore(engine).create_initiative(
        a.user_id,
        pulse_a_id,
        kind="proposal",
        title=f"{SECRET} iniciativa",
        summary_markdown=f"{SECRET} resumo",
        dedupe_key="seed-init-a",
        state="awaiting_approval",
    )
    from agentos.pulse.notification_router import NotificationDeliveryStore

    notif_delivery_a = NotificationDeliveryStore(engine).create_delivery(
        user_id=a.user_id,
        pulse_id=pulse_a_id,
        initiative_id=initiative_a.initiative_id,
        channel_kind="mobile_push",
        target_ref=f"device:{paired.json()['device']['device_id']}",
        urgency="normal",
        status="sent",
        payload_summary={
            "title": f"{SECRET} notificacao",
            "summary": f"{SECRET} corpo",
            "pulse_name": f"{SECRET} Pulse",
            "actions": ["approve", "reject", "open"],
        },
        now=now,
    )
    route_a = a.api.put(
        f"/v1/discord/pulse-routes/{pulse_a_id}",
        json={"delivery_mode": "channel", "channel_id": "111222333444555666"},
        headers=a.headers(),
    )
    assert route_a.status_code == 200, route_a.text
    theme_a = a.api.post(
        "/v1/themes",
        json={
            "theme": {
                "schemaVersion": 1,
                "name": f"{SECRET} Tema",
                "author": "Carla",
                "description": f"{SECRET} desc",
                "variants": {
                    "dark": {
                        "palette": {
                            "background": "#101218",
                            "surface": "#1a1d26",
                            "text": "#f0f2f8",
                            "accent": "#7c5cff",
                        }
                    }
                },
            }
        },
        headers={**a.headers(), "X-Orin-Theme-Client": "1"},
    )
    assert theme_a.status_code == 201, theme_a.text
    theme_a_id = theme_a.json()["id"]
    theme_a_asset = a.api.post(
        f"/v1/themes/{theme_a_id}/assets",
        content=png_buf.getvalue(),
        headers={**a.headers(), "X-Orin-Theme-Client": "1", "Content-Type": "image/png"},
    )
    assert theme_a_asset.status_code == 201, theme_a_asset.text
    return {
        "project_id": project.project_id,
        "conversation_id": conversation.conversation_id,
        "memory_id": "mem_a",
        "schedule_id": schedule["schedule_id"],
        "skill_id": skill.json()["id"],
        "proposal_id": proposal["proposal_id"],
        "version": "1.0.0",
        "server_id": server.json()["server_id"],
        "tool_name": "anything",
        "upload_id": upload.json()["upload_id"],
        "path": "notes.md",
        "name": "agente-a",
        "character_id": character.json()["character"]["id"],
        "pose": "idle",
        "event_id": "tae_seed_a",
        "device_id": paired.json()["device"]["device_id"],
        "credential_ref": pat_a.json()["credential_ref"],
        "pulse_id": pulse_a_id,
        "objective_id": objective_a_id,
        "initiative_id": initiative_a.initiative_id,
        "notification_event_id": notif_delivery_a["event_id"],
        "theme_id": theme_a_id,
        "asset_name": theme_a_asset.json()["name"],
    }


SEEDED_PARAMS = {"project_id", "conversation_id", "memory_id", "schedule_id", "skill_id", "proposal_id", "version", "server_id", "tool_name", "upload_id", "path", "name", "character_id", "pose", "event_id", "device_id", "credential_ref", "pulse_id", "objective_id", "initiative_id", "notification_event_id", "theme_id", "asset_name"}


def _fill(path: str, seeds: dict[str, str]) -> tuple[str, bool]:
    seeded = True
    for segment in path.split("/"):
        if segment.startswith("{") and segment.endswith("}"):
            name = segment[1:-1].split(":")[0]
            value = seeds.get(name)
            if value is None:
                value, seeded = f"missing-{name}", False
            path = path.replace(segment, value)
    return path, seeded


def _snapshot(a, seeds):
    paths = [f"/v1/projects/{seeds['project_id']}", f"/v1/conversations/{seeds['conversation_id']}",
             f"/v1/skills/{seeds['skill_id']}", "/v1/skill-proposals", f"/v1/mcp/servers/{seeds['server_id']}", "/v1/memories", "/v1/schedules",
             "/v1/custom-agents", "/v1/auth/devices", "/v1/auth/pats",
             f"/v1/pulses/{seeds['pulse_id']}", "/v1/pulses/objectives", "/v1/pulses/feed",
             f"/v1/themes/{seeds['theme_id']}"]
    snapshot = {}
    for path in paths:
        response = a.api.get(path)
        assert response.status_code == 200, (path, response.text)
        snapshot[path] = response.json()
    return snapshot


def _without_volatile(value):
    if isinstance(value, dict):
        return {key: _without_volatile(item) for key, item in value.items() if key not in {"updated_at", "last_seen_at", "next_fire_at", "checked_at"}}
    if isinstance(value, list):
        return [_without_volatile(item) for item in value]
    return value


def test_profile_b_cannot_reach_profile_a(world):
    a = world.admin()
    b = world.member("bruno", admin=a)
    seeds = _seed(world, a)
    before = _without_volatile(_snapshot(a, seeds))
    leaks: list[str] = []

    for method, template in sorted(OWNED):
        path, seeded = _fill(template, seeds)
        headers = {**b.headers(), "Content-Type": "application/json"}
        if template.startswith("/v1/themes/") and method != "GET":
            headers["X-Orin-Theme-Client"] = "1"
            if method == "PUT" or template.endswith("/publish"):
                headers["If-Match"] = '"probe-etag"'
        if template.endswith("/events") or template == "/v1/events/streams/{stream_id}":
            with b.api.stream(method, path, headers=headers) as response:
                status, text = response.status_code, ""
        else:
            response = b.api.request(method, path, headers=headers, content=json.dumps({}) if method != "GET" else None)
            status, text = response.status_code, response.text
        if SECRET in text:
            leaks.append(f"{method} {template} leaked A's data")
        if seeded:
            allowed = {404} if method in {"GET", "DELETE"} else {404, 422}
        else:
            allowed = set(range(400, 600))
        if status not in allowed:
            leaks.append(f"{method} {template} answered {status} to profile B")

    for method, template in sorted(LISTING):
        response = b.api.request(method, template, params={"path": ""} if template == "/v1/files" else None)
        if SECRET in response.text or any(str(value) in response.text for key, value in seeds.items() if key in {"project_id", "conversation_id", "skill_id", "proposal_id", "server_id", "schedule_id", "device_id", "credential_ref", "pulse_id", "objective_id", "initiative_id", "notification_event_id", "theme_id"}):
            leaks.append(f"{method} {template} lists A's data")
        if template == "/v1/files" and "segredo-a" in response.text:
            leaks.append("B sees A's file area")

    assert not leaks, "\n".join(leaks)
    assert _without_volatile(_snapshot(a, seeds)) == before


def test_admin_routes_refuse_a_member(world):
    a = world.admin()
    b = world.member("bruno", admin=a)
    for method, template in sorted(ADMIN):
        path, _ = _fill(template, {"user_id": a.user_id})
        response = b.api.request(method, path, headers={**b.headers(), "Content-Type": "application/json"}, content=json.dumps({}) if method != "GET" else None)
        assert response.status_code in {403, 422}, (method, template, response.status_code)
        if response.status_code == 403:
            assert response.json()["error"]["code"] == "admin_required"


def test_per_profile_settings_do_not_cross(world):
    from agentos.memory.friend_persona import FriendPersonaStore
    from agentos.persistence.postgres.agent_memory import PostgresAgentMemoryStore
    from agentos.reading.store import PostgresMediaModelSettingsStore

    a = world.admin()
    b = world.member("bruno", admin=a)
    assert a.api.put("/v1/runtime/settings", json={"max_iterations": 7}, headers=a.headers()).status_code == 200
    assert b.api.get("/v1/runtime/settings").json().get("max_iterations") != 7

    persona_store = FriendPersonaStore(world.engine, soul_dir=world.home / "soul_isolation")
    persona_store.apply_reflection_deltas(
        a.user_id,
        {"warmth": 0.03},
        mood="radiante",
        new_style_notes=[f"{SECRET} nota de estilo"],
    )
    b_persona = persona_store.get_or_create(b.user_id)
    assert b_persona.current_mood != "radiante"
    assert all(SECRET not in note for note in b_persona.style_notes)

    mem_a = PostgresAgentMemoryStore(world.engine, a.user_id)
    mem_b = PostgresAgentMemoryStore(world.engine, b.user_id)
    mem_a.save(f"{SECRET} piada interna", kind="inside_joke", scope_type="friend")
    assert all(SECRET not in str(row["fact"]) for row in mem_b.relevant_for_friend("piada interna"))

    media_store = PostgresMediaModelSettingsStore(world.engine)
    media_store.set(a.user_id, "stt", "local", "faster-whisper-large-v3-turbo")
    assert media_store.get(b.user_id, "stt") is None

    # Discord integration config must stay strictly isolated per profile.
    discord_put_a = a.api.put(
        "/v1/integrations/discord",
        json={
            "enabled": False,
            "bot_token": f"MTIzNDU2Nzg5MDEyMzQ1Njc4.{SECRET}.tokA9Xz",
            "allowed_discord_user_ids": ["123456789012345678"],
            "allowed_channel_ids": ["987654321098765432"],
        },
        headers=a.headers(),
    )
    assert discord_put_a.status_code == 200, discord_put_a.text
    assert SECRET not in discord_put_a.text

    discord_get_b = b.api.get("/v1/integrations/discord")
    assert discord_get_b.status_code == 200, discord_get_b.text
    b_discord = discord_get_b.json()
    assert b_discord["has_bot_token"] is False
    assert b_discord["masked_token_hint"] is None
    assert b_discord["allowed_discord_user_ids"] == []
    assert b_discord["allowed_channel_ids"] == []
    assert "123456789012345678" not in discord_get_b.text

    # Profile B cannot test using Profile A's stored token or delete Profile A's config.
    discord_test_b = b.api.post("/v1/integrations/discord/test", json={}, headers=b.headers())
    assert discord_test_b.status_code == 400
    discord_del_b = b.api.delete("/v1/integrations/discord", headers=b.headers())
    assert discord_del_b.status_code == 200

    discord_get_a = a.api.get("/v1/integrations/discord").json()
    assert discord_get_a["has_bot_token"] is True
    assert discord_get_a["masked_token_hint"] == "...A9Xz"
    assert discord_get_a["allowed_discord_user_ids"] == ["123456789012345678"]

    # A custom provider has the same id in both profiles, but not the same address, name or key.
    custom_a = a.api.post(
        "/v1/custom-providers",
        json={"display_name": "Servidor", "base_url": "http://a.example.internal:1234", "api_key": SECRET},
        headers=a.headers(),
    )
    assert custom_a.status_code == 201, custom_a.text
    assert SECRET not in custom_a.text
    custom_id = custom_a.json()["provider"]
    assert b.api.get("/v1/custom-providers").json()["items"] == []
    assert b.api.get(f"/v1/providers/{custom_id}").status_code == 404
    assert b.api.put(f"/v1/providers/{custom_id}", json={"base_url": "http://b.example.internal"}, headers=b.headers()).status_code == 404
    assert b.api.post(f"/v1/providers/{custom_id}/keys", json={"api_key": "sk-b-key"}, headers=b.headers()).status_code == 404
    assert b.api.post(
        "/v1/custom-providers/test", json={"base_url": "http://a.example.internal:1234", "provider": custom_id}, headers=b.headers()
    ).status_code == 404
    assert b.api.delete(f"/v1/custom-providers/{custom_id}", headers=b.headers()).status_code == 404
    assert [item["base_url"] for item in a.api.get("/v1/custom-providers").json()["items"]] == ["http://a.example.internal:1234/v1"]
    bad = a.api.post("/v1/custom-providers", json={"display_name": "X", "base_url": "ftp://host/v1"}, headers=a.headers())
    assert bad.status_code == 422

    # CLI multi-account profiles and routing preferences must stay strictly isolated per profile.
    acct_a_resp = a.api.post(
        "/v1/providers/google-antigravity/accounts",
        json={
            "label": f"{SECRET} Conta Isolada",
            "account_kind": "local_isolated",
            "proxy_url": f"socks5://user:{SECRET}@proxy.example.internal:1080",
        },
        headers=a.headers(),
    )
    assert acct_a_resp.status_code == 201, acct_a_resp.text
    assert SECRET not in (acct_a_resp.json()["account"]["proxy_url_masked"] or "")
    acct_a_id = acct_a_resp.json()["account"]["id"]

    list_b = b.api.get("/v1/providers/google-antigravity/accounts")
    assert list_b.status_code == 200
    assert list_b.json()["accounts"] == []
    assert SECRET not in list_b.text

    assert b.api.patch(
        f"/v1/providers/google-antigravity/accounts/{acct_a_id}",
        json={"label": "hijacked"},
        headers=b.headers(),
    ).status_code == 404
    assert b.api.delete(
        f"/v1/providers/google-antigravity/accounts/{acct_a_id}",
        headers=b.headers(),
    ).status_code == 404
    assert b.api.post(
        f"/v1/providers/google-antigravity/accounts/{acct_a_id}/test",
        headers=b.headers(),
    ).status_code == 404
    assert b.api.put(
        "/v1/providers/google-antigravity/accounts/routing",
        json={"scope": "global", "mode": "fixed", "account_id": acct_a_id},
        headers=b.headers(),
    ).status_code == 404
    assert len(a.api.get("/v1/providers/google-antigravity/accounts").json()["accounts"]) == 1


def test_pulse_muse_cross_profile_and_strict_pulse_read_boundary(world):
    """P0-2 & P1-12: verify cross-profile isolation and strict mode='pulse' boundary under pulse:read."""
    from datetime import UTC, datetime
    from sqlalchemy import insert

    from agentos.agentic.workspace import UPLOAD_DIRECTORY, _directory_name
    from agentos.persistence.postgres.schema import (
        conversation_message_attachments,
        conversation_messages,
        conversations,
    )
    from agentos.pulse.proactive_delivery import deliver_proactive_chat_message
    from agentos.pulse.store import PulseStore

    a = world.admin()
    b = world.member("bruno", admin=a)
    store = PulseStore(world.engine)
    pulse_a = store.ensure_primary(a.user_id)
    pulse_b = store.ensure_primary(b.user_id)

    # Ensure primary pulse conversations exist
    ensured_a = a.api.post(f"/v1/pulses/{pulse_a.pulse_id}/conversation/ensure", headers=a.headers())
    assert ensured_a.status_code == 200, ensured_a.text
    pulse_a_conv_id = ensured_a.json()["conversation_id"]
    pulse_a = store.get_pulse(a.user_id, pulse_a.pulse_id)

    ensured_b = b.api.post(f"/v1/pulses/{pulse_b.pulse_id}/conversation/ensure", headers=b.headers())
    assert ensured_b.status_code == 200, ensured_b.text
    pulse_b = store.get_pulse(b.user_id, pulse_b.pulse_id)

    # Seed a project (Space) for Profile A
    proj_resp = a.api.post("/v1/projects", json={"name": f"Espaco {SECRET}"}, headers=a.headers())
    assert proj_resp.status_code in (200, 201), proj_resp.text
    project_a_id = proj_resp.json()["project_id"]

    # Seed promoted attachments for Profile A:
    # (1) mode='pulse' text file + SVG active file
    # (2) mode='chat' conversation attachment (MUST NOT leak under pulse:read)
    # (3) mode='code' orchestrated conversation linked to a Pulse initiative (MUST NOT leak under pulse:read!)
    now_db = datetime.now(UTC).replace(tzinfo=None)
    managed_root_a = world.services.managed_root_for(a.user_id)

    def _seed_attachment(conv_id: str, mode: str, att_id: str, filename: str, media_type: str, kind: str, body: bytes):
        ws_dir = managed_root_a / _directory_name(conv_id) / UPLOAD_DIRECTORY
        ws_dir.mkdir(parents=True, exist_ok=True)
        (ws_dir / filename).write_bytes(body)
        msg_id = f"msg_{att_id}"
        with world.engine.begin() as conn:
            exists_conv = conn.execute(
                conversations.select().where(conversations.c.conversation_id == conv_id)
            ).first()
            if exists_conv is None:
                conn.execute(
                    insert(conversations).values(
                        conversation_id=conv_id,
                        user_id=a.user_id,
                        title=f"Conv {mode}",
                        provider="openai",
                        model_id="gpt-4o-mini",
                        project_id=None,
                        mode=mode,
                        permission_mode="ask_permissions",
                        state="completed",
                        created_at=now_db,
                        updated_at=now_db,
                    )
                )
            conn.execute(
                insert(conversation_messages).values(
                    message_id=msg_id,
                    conversation_id=conv_id,
                    turn_id=None,
                    user_id=a.user_id,
                    role="user",
                    content=f"file {filename}",
                    sequence=900 + hash(att_id) % 5000,
                    status="completed",
                    retryable=False,
                    created_at=now_db,
                    updated_at=now_db,
                )
            )
            conn.execute(
                insert(conversation_message_attachments).values(
                    attachment_id=att_id,
                    message_id=msg_id,
                    conversation_id=conv_id,
                    user_id=a.user_id,
                    path=f"{UPLOAD_DIRECTORY}/{filename}",
                    original_name=filename,
                    media_type=media_type,
                    kind=kind,
                    bytes=len(body),
                    created_at=now_db,
                )
            )

    _seed_attachment(
        pulse_a_conv_id, "pulse", "att_pulse_note_a1", "nota-pulse.md", "text/markdown", "document",
        f"# Nota secreta {SECRET}".encode("utf-8"),
    )
    _seed_attachment(
        pulse_a_conv_id, "pulse", "att_pulse_svg_a2", "diagram.svg", "image/svg+xml", "image",
        b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>",
    )
    _seed_attachment(
        "chat_plain_a", "chat", "att_chat_secret_a3", "chat-privado.txt", "text/plain", "document",
        f"chat secret {SECRET}".encode("utf-8"),
    )
    _seed_attachment(
        "chat_orch_code_a", "code", "att_orch_code_a4", "code-orch.env", "text/plain", "document",
        f"DB_PASS={SECRET}".encode("utf-8"),
    )
    # Link chat_orch_code_a as orchestrated_conversation_id on a Pulse initiative of Profile A!
    store.create_initiative(
        a.user_id,
        pulse_a.pulse_id,
        kind="code_preparation",
        title="Orchestrated code prep",
        dedupe_key="orch-code-boundary-test",
        state="ready",
        orchestrated_conversation_id="chat_orch_code_a",
    )

    # Also stage an unpromoted upload (UploadStaging / upl_*) for Profile A
    staged_up = a.api.post(
        "/v1/uploads",
        files={"file": ("staged-secret.txt", f"STAGED {SECRET}".encode("utf-8"), "text/plain")},
        headers=a.headers(),
    )
    assert staged_up.status_code in (200, 201), staged_up.text
    staged_upload_id = staged_up.json()["upload_id"]

    # Seed an inline proactive action message on Profile A's Pulse chat
    delivered_a = deliver_proactive_chat_message(
        world.engine,
        user_id=a.user_id,
        pulse=pulse_a,
        content="Deseja prosseguir?",
        metadata={
            "proactive_actions": {
                "action_group_id": "actgrp_iso_a",
                "prompt": "Prosseguir?",
                "options": [
                    {
                        "id": "opt_dismiss",
                        "label": "Deixar como está",
                        "decision": "reject",
                        "action_type": "dismiss",
                        "style": "secondary",
                        "payload": {},
                    }
                ],
            }
        },
    )
    assert delivered_a is not None
    msg_a_id = str(delivered_a["message_id"])

    # 1. Profile B calling GET /v1/pulses/{pulse_id_B}/library NEVER sees Profile A's attachments or Spaces.
    lib_b = b.api.get(f"/v1/pulses/{pulse_b.pulse_id}/library?tab=files")
    assert lib_b.status_code == 200, lib_b.text
    assert SECRET not in lib_b.text
    assert "att_pulse_note_a1" not in lib_b.text
    assert project_a_id not in lib_b.text

    # 2. Profile B calling /library/content with Profile A's attachment gets 404.
    cont_b = b.api.get(f"/v1/pulses/{pulse_b.pulse_id}/library/content", params={"item_id": "att_pulse_note_a1"})
    assert cont_b.status_code == 404

    # 3. Profile B calling /actions/resolve with Profile A's message_id (using B's pulse_id or A's pulse_id) gets 404.
    res_b1 = b.api.post(
        f"/v1/pulses/{pulse_b.pulse_id}/actions/resolve",
        json={"message_id": msg_a_id, "group_id": "actgrp_iso_a", "option_id": "opt_dismiss", "resolved_via": "mobile"},
        headers=b.headers(),
    )
    assert res_b1.status_code == 404
    res_b2 = b.api.post(
        f"/v1/pulses/{pulse_a.pulse_id}/actions/resolve",
        json={"message_id": msg_a_id, "group_id": "actgrp_iso_a", "option_id": "opt_dismiss", "resolved_via": "mobile"},
        headers=b.headers(),
    )
    assert res_b2.status_code == 404

    # 4 & 5. Profile A using a STRICT pulse:read-only PAT (cookie-free anonymous TestClient):
    from fastapi.testclient import TestClient

    anon = TestClient(world.app)
    pat_resp = a.api.post(
        "/v1/auth/pats",
        json={"name": "pulse-read-only", "scopes": ["pulse:read"]},
        headers=a.headers(),
    )
    assert pat_resp.status_code in (200, 201), pat_resp.text
    pulse_read_token = pat_resp.json()["token"]
    read_headers = {"Authorization": f"Bearer {pulse_read_token}"}

    # List library with pulse:read: ONLY mode='pulse' promoted attachments + project metadata appear!
    lib_a_files = anon.get(f"/v1/pulses/{pulse_a.pulse_id}/library?tab=files", headers=read_headers)
    assert lib_a_files.status_code == 200, lib_a_files.text
    assert lib_a_files.headers.get("cache-control") == "private, no-store"
    item_ids = {item["item_id"] for item in lib_a_files.json()["items"]}
    assert "att_pulse_note_a1" in item_ids
    assert "att_pulse_svg_a2" in item_ids
    # STRICT P0-2 assertions: staged upload, mode='chat', and orchestrated mode='code' MUST NOT appear!
    assert staged_upload_id not in item_ids
    assert "att_chat_secret_a3" not in item_ids
    assert "att_orch_code_a4" not in item_ids

    # /library/content rejects staged upl_*, chat att_*, orchestrated code att_*, and proj_*!
    assert anon.get(
        f"/v1/pulses/{pulse_a.pulse_id}/library/content",
        params={"item_id": staged_upload_id},
        headers=read_headers,
    ).status_code in (403, 404)
    assert anon.get(
        f"/v1/pulses/{pulse_a.pulse_id}/library/content",
        params={"item_id": "att_chat_secret_a3"},
        headers=read_headers,
    ).status_code == 404
    assert anon.get(
        f"/v1/pulses/{pulse_a.pulse_id}/library/content",
        params={"item_id": "att_orch_code_a4"},
        headers=read_headers,
    ).status_code == 404
    proj_item_id = project_a_id if project_a_id.startswith("proj_") else f"proj_{project_a_id}"
    assert anon.get(
        f"/v1/pulses/{pulse_a.pulse_id}/library/content",
        params={"item_id": proj_item_id},
        headers=read_headers,
    ).status_code in (400, 404)

    # /library/content serves legitimate mode='pulse' text preview and safe streaming
    prev_ok = anon.get(
        f"/v1/pulses/{pulse_a.pulse_id}/library/content",
        params={"item_id": "att_pulse_note_a1", "preview": "true"},
        headers=read_headers,
    )
    assert prev_ok.status_code == 200, prev_ok.text
    assert SECRET in prev_ok.json()["content"]
    assert prev_ok.headers.get("x-content-type-options") == "nosniff"
    assert prev_ok.headers.get("cache-control") == "private, no-store"

    # Active content (.svg) MUST force Content-Disposition: attachment + application/octet-stream + nosniff
    svg_resp = anon.get(
        f"/v1/pulses/{pulse_a.pulse_id}/library/content",
        params={"item_id": "att_pulse_svg_a2"},
        headers=read_headers,
    )
    assert svg_resp.status_code == 200, svg_resp.text
    assert svg_resp.headers.get("content-type", "").startswith("application/octet-stream")
    assert svg_resp.headers.get("content-disposition", "").startswith("attachment;")
    assert svg_resp.headers.get("x-content-type-options") == "nosniff"
    assert svg_resp.headers.get("cache-control") == "private, no-store"

    # pulse:read token MUST get 403 on /v1/files, workspace files, and pulse:interact routes!
    assert anon.get("/v1/files", params={"path": ""}, headers=read_headers).status_code == 403
    assert anon.patch(
        f"/v1/pulses/{pulse_a.pulse_id}/feed/instructions",
        json={"dismissed": True},
        headers=read_headers,
    ).status_code == 403

    # Also verify pulse:interact PAT CAN upload via POST /v1/uploads without code:full!
    interact_pat = a.api.post(
        "/v1/auth/pats",
        json={"name": "pulse-interact-only", "scopes": ["pulse:interact"]},
        headers=a.headers(),
    )
    assert interact_pat.status_code in (200, 201), interact_pat.text
    interact_headers = {"Authorization": f"Bearer {interact_pat.json()['token']}"}
    up_with_interact = anon.post(
        "/v1/uploads",
        files={"file": ("mobile-note.txt", b"hello from mobile pulse", "text/plain")},
        headers=interact_headers,
    )
    assert up_with_interact.status_code in (200, 201), up_with_interact.text

