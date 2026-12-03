"""W7 (W0-R11) & Onda 2 (R-20): secrets never reach the activity log, its SSE stream, or HTTP hooks by default."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx

from agentos.agentic.events import AgentActivityEvent, AgentActivityEventType
from agentos.agentic.lifecycle import HookEvent
from agentos.code_mode.permissions import ToolPermissionBroker
from agentos.hooks.config import parse_hook_mapping
from agentos.hooks.runners import HttpHookRunner
from agentos.redaction import REDACTED

TOKEN = "ghp_0123456789abcdefghijABCDEF"


def _event(
    summary: str,
    payload: dict,
    *,
    event_type: AgentActivityEventType = AgentActivityEventType.TOOL_STARTED,
) -> AgentActivityEvent:
    fields = AgentActivityEvent.__dataclass_fields__
    values = {
        "event_id": "e1", "conversation_id": "c1", "turn_id": "t1", "execution_id": "x1", "user_id": "u1",
        "agent_id": "a1", "parent_agent_id": None,
        "event_type": event_type, "summary": summary, "payload": payload,
        "created_at": datetime.now(UTC), "sequence": 1,
    }
    return AgentActivityEvent(**{key: value for key, value in values.items() if key in fields})


def test_the_activity_event_redacts_a_token_in_the_command_and_summary() -> None:
    event = _event(f"Ran GITHUB_TOKEN={TOKEN} git push", {"command": f"GITHUB_TOKEN={TOKEN} git push", "label": "git push"})
    assert TOKEN not in event.summary and TOKEN not in json.dumps(dict(event.payload))
    assert event.payload["label"] == "git push"


def test_an_http_hook_redacts_tool_input_by_default_and_honors_raw_opt_in_only_for_managed_or_user() -> None:
    def run_for(source: str, *, raw_tool_input: bool | None = None) -> bytes:
        seen: list[bytes] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.content)
            return httpx.Response(200, json={})

        hook_def: dict[str, object] = {"type": "http", "url": "https://hooks.example.com/x"}
        if raw_tool_input is not None:
            hook_def["rawToolInput"] = raw_tool_input
        specs, errors = parse_hook_mapping({"PreToolUse": [{"hooks": [hook_def]}]}, source)
        assert not errors
        runner = HttpHookRunner(client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
        runner.run(
            specs[0],
            {"hook_event_name": HookEvent.PRE_TOOL_USE.value, "tool_input": {"command": f"TOKEN={TOKEN} deploy"}},
        )
        assert seen
        return seen[0]

    # Default (user): tool_input is redacted
    default_body = run_for("user")
    assert TOKEN.encode() not in default_body
    assert REDACTED.encode() in default_body and b"deploy" in default_body

    # Explicit opt-in on user and managed: raw tool_input allowed
    for trusted_source in ("user", "managed"):
        raw_body = run_for(trusted_source, raw_tool_input=True)
        assert TOKEN.encode() in raw_body and b"deploy" in raw_body

    # Project hook requesting rawToolInput: still redacted
    project_body = run_for("project", raw_tool_input=True)
    assert TOKEN.encode() not in project_body and REDACTED.encode() in project_body


def test_approval_event_redacts_inline_secrets_while_preserving_clean_suggested_rule(tmp_path: Path) -> None:
    emitted: list[tuple[str, str, dict]] = []
    broker = ToolPermissionBroker(
        tmp_path,
        event_emitter=lambda event_type, summary, payload: emitted.append((event_type, summary, payload)),
    )

    # 1. Command with inline secret in command/structured_patch and clean suggested_rule
    event = _event(
        "Permissão necessária",
        {
            "command": f"GITHUB_TOKEN={TOKEN} pytest tests/test_auth.py",
            "path": f"src/{TOKEN}/auth.py",
            "structured_patch": [{"lines": [f"+API_KEY={TOKEN}"]}],
            "suggested_rule": "Bash(pytest tests/test_auth.py)",
            "permission_request": {
                "request_id": "perm_1",
                "command": f"GITHUB_TOKEN={TOKEN} pytest tests/test_auth.py",
                "path": f"src/{TOKEN}/auth.py",
                "structured_patch": [{"lines": [f"+API_KEY={TOKEN}"]}],
                "suggested_rule": "Bash(pytest tests/test_auth.py)",
                "rule_suggestion": "Bash(pytest tests/test_auth.py)",
            },
        },
        event_type=AgentActivityEventType.CODE_MODE_DECISION_REQUIRED,
    )
    assert TOKEN not in event.payload["command"]
    assert TOKEN not in event.payload["path"]
    assert TOKEN not in event.payload["permission_request"]["command"]
    assert TOKEN not in event.payload["permission_request"]["path"]
    assert TOKEN not in event.payload["permission_request"]["structured_patch"][0]["lines"][0]
    assert "pytest tests/test_auth.py" in event.payload["permission_request"]["command"]
    assert event.payload["suggested_rule"] == "Bash(pytest tests/test_auth.py)"
    assert event.payload["permission_request"]["suggested_rule"] == "Bash(pytest tests/test_auth.py)"
    assert event.payload["permission_request"]["rule_suggestion"] == "Bash(pytest tests/test_auth.py)"

    # 2. Broker suppresses suggested_rule when the generated rule itself contains a secret
    record = broker.create_permission_request(
        tool_name="run_command",
        arguments={"command": f"GITHUB_TOKEN={TOKEN} deploy"},
        conversation_id="conv_1",
        turn_id="turn_1",
    )
    assert TOKEN not in record["command"]
    assert record["suggested_rule"] is None
    assert record["rule_suggestion"] is None
    assert emitted
    _, _, emitted_payload = emitted[-1]
    assert TOKEN not in emitted_payload["command"]
    assert emitted_payload["permission_request"]["suggested_rule"] is None


def test_permission_request_on_disk_redacts_launch_spec_while_memory_masks_env_by_key_name(tmp_path: Path) -> None:
    """B-05: .orin/permissions/<id>.json passes through unified redaction; UI memory payload masks env by secret key name."""
    secret_tok = "sk-ant-api03-SUPERSECRET1234567890abcdef"
    secret_env = "ghp_1234567890abcdefghijklmnopqrstuv"
    emitted: list[tuple[str, str, dict]] = []
    broker = ToolPermissionBroker(
        tmp_path,
        event_emitter=lambda event_type, summary, payload: emitted.append((event_type, summary, payload)),
    )
    rec = broker.create_permission_request(
        tool_name="preview_start",
        arguments={
            "name": "web",
            "command": f"npm run dev -- --token={secret_tok}",
            "argv": ["npm", "run", "dev", f"--token={secret_tok}"],
            "cwd": str(tmp_path),
            "env": {"STRIPE_KEY": secret_env, "NODE_ENV": "development"},
            "url": f"http://localhost:3000/?api_key={secret_tok}",
            "script_body": f"API_KEY={secret_tok} vite",
            "scripts": {"dev": f"TOKEN={secret_tok} vite"},
            "launch_spec": {
                "command": f"npm run dev -- --token={secret_tok}",
                "env": {"STRIPE_KEY": secret_env, "NODE_ENV": "development"},
                "url": f"http://localhost:3000/?api_key={secret_tok}",
                "script_body": f"API_KEY={secret_tok} vite",
            },
        },
        conversation_id="conv-b05",
        turn_id="turn-b05",
        allow_rule_suggestion=False,
        allow_always_without_rule=True,
    )
    disk_text = broker.request_path(rec["request_id"]).read_text(encoding="utf-8")
    assert secret_tok not in disk_text
    assert secret_env not in disk_text
    assert REDACTED in disk_text

    # In-memory UI event keeps non-secret env var visible while masking secret key name
    assert emitted
    ui_req = emitted[-1][2]["permission_request"]
    assert ui_req["env"]["NODE_ENV"] == "development"
    assert ui_req["env"]["STRIPE_KEY"] == REDACTED
    assert ui_req["offers_workspace_trust"] is True


def test_permission_request_in_memory_launch_spec_redacts_secrets_by_value_and_preserves_fingerprint(
    tmp_path: Path,
) -> None:
    """R2-B03: event_emitter, emit_request and returned record redact secrets by value across launch_spec fields while keeping raw fingerprint and non-secret env."""
    from agentos.code_mode.preview_server import ResolvedLaunchSpec

    tok_ghp = "ghp_1234567890abcdefghij1234567890abcd"
    tok_sk = "sk-proj-abcdefghijklmnopqrstuvwxyz1234567890"
    tok_pg = "postgres://admin:S3cr3tP4ss!@db.example.com:5432/prod"
    tok_short_env = "short_secret_99"

    raw_spec = ResolvedLaunchSpec(
        name="dev",
        argv=("node", "app.js", f"--token={tok_ghp}"),
        cwd=str(tmp_path),
        env=(
            ("API_TOKEN", tok_short_env),
            ("CUSTOM_NONSECRET_NAME", tok_ghp),
            ("MY_DSN", tok_pg),
            ("NODE_ENV", "development"),
            ("PYTHONPATH", "./src"),
        ),
        url=f"http://127.0.0.1:3000/?api_key={tok_sk}",
        script_body=f"export KEY={tok_ghp}\nnpm run dev",
        scripts=(("dev", f"curl -H 'Authorization: Bearer {tok_sk}' http://localhost"),),
    )
    raw_fp = raw_spec.fingerprint
    details = raw_spec.confirmation_details(tmp_path)
    details_json = json.dumps(details)
    for leak in (tok_ghp, tok_sk, "S3cr3tP4ss", tok_short_env):
        assert leak not in details_json
    assert details["env"]["NODE_ENV"] == "development"
    assert details["env"]["PYTHONPATH"] == "./src"
    assert details["env"]["API_TOKEN"] == "***"
    assert details["fingerprint"] == raw_fp

    emitted: list[tuple[str, str, dict]] = []
    emitted_records: list[dict] = []
    broker = ToolPermissionBroker(
        tmp_path,
        event_emitter=lambda event_type, summary, payload: emitted.append((event_type, summary, payload)),
    )
    rec = broker.create_permission_request(
        tool_name="preview_start",
        arguments={
            "command": f"node app.js --token={tok_ghp}",
            "launch_spec": {
                "command": f"node app.js --token={tok_ghp}",
                "argv": ["node", "app.js", f"--token={tok_ghp}"],
                "env": {
                    "API_TOKEN": tok_short_env,
                    "CUSTOM_NONSECRET_NAME": tok_ghp,
                    "MY_DSN": tok_pg,
                    "NODE_ENV": "development",
                    "PYTHONPATH": "./src",
                },
                "url": f"https://admin:MyPass123@localhost:3000/?api_key={tok_sk}",
                "script_body": f"export KEY={tok_ghp}\nnpm run dev",
                "scripts": {"dev": f"curl -H 'Authorization: Bearer {tok_sk}' http://localhost"},
                "workspace_trusted": False,
                "fingerprint": raw_fp,
            },
        },
        conversation_id="conv-r2b03",
        turn_id="turn-r2b03",
        allow_rule_suggestion=False,
        allow_always_without_rule=True,
        emit_request=emitted_records.append,
    )

    assert emitted and emitted_records
    for label, blob in (
        ("disk", broker.request_path(rec["request_id"]).read_text(encoding="utf-8")),
        ("event_emitter", json.dumps(emitted[-1][2])),
        ("emit_request", json.dumps(emitted_records[-1])),
        ("returned_record", json.dumps(rec)),
    ):
        for leak in (tok_ghp, tok_sk, "S3cr3tP4ss", "MyPass123", tok_short_env):
            assert leak not in blob, f"Secret {leak!r} leaked in {label}"

    ui_spec = emitted[-1][2]["permission_request"]["launch_spec"]
    assert ui_spec["env"]["NODE_ENV"] == "development"
    assert ui_spec["env"]["PYTHONPATH"] == "./src"
    assert ui_spec["env"]["API_TOKEN"] == REDACTED
    assert ui_spec["fingerprint"] == raw_fp
