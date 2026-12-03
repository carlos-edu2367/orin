from agentos.persistence.postgres.schema import (
    mcp_oauth_clients, mcp_server_tools, mcp_servers, oauth_pending_authorizations, oauth_tokens,
)


def test_mcp_servers_declares_the_columns_the_service_needs():
    columns = set(mcp_servers.c.keys())
    assert {"server_id", "user_id", "slug", "display_name", "transport", "command", "args",
            "url", "secret_names", "secrets_ciphertext", "catalog_id", "tool_allowlist",
            "state", "state_reason", "protocol_version", "tools_digest",
            "created_at", "updated_at"} <= columns


def test_a_slug_is_unique_per_user():
    names = {constraint.name for constraint in mcp_servers.constraints if constraint.name}
    assert "uq_mcp_servers_slug" in names


def test_mcp_server_tools_keeps_the_discovered_schema():
    columns = set(mcp_server_tools.c.keys())
    assert {"id", "server_id", "name", "description", "input_schema", "annotations", "enabled", "discovered_at"} <= columns


def test_mcp_tool_annotations_round_trip_and_migration_upgrade_downgrade(tmp_path):
    from datetime import UTC, datetime
    from alembic import command
    from alembic.config import Config
    import sqlalchemy as sa
    from agentos.mcp.models import McpToolDescriptor
    from agentos.mcp.service import McpServerService
    from agentos.persistence.postgres.mcp import row_to_tool
    from agentos.persistence.sqlite import create_local_engine

    db_path = tmp_path / "mcp_annotations.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    command.upgrade(cfg, "0069_compaction_telemetry")
    command.upgrade(cfg, "0070_mcp_tool_annotations")

    engine = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        cols = {col["name"] for col in sa.inspect(engine).get_columns("mcp_server_tools")}
        assert "annotations" in cols
        now = datetime.now(UTC)
        with engine.begin() as conn:
            conn.execute(
                sa.insert(mcp_servers).values(
                    server_id="srv_ann",
                    user_id="u1",
                    slug="demo",
                    display_name="Demo",
                    transport="http",
                    args=[],
                    url="https://example.com/mcp",
                    secret_names=[],
                    tool_allowlist=[],
                    state="active",
                    state_reason="",
                    protocol_version="2025-03-26",
                    tools_digest="",
                    created_at=now,
                    updated_at=now,
                )
            )
            McpServerService._replace_tools(
                conn,
                "srv_ann",
                (
                    McpToolDescriptor(
                        name="list_items",
                        description="List",
                        input_schema={"type": "object"},
                        read_only_hint=True,
                        idempotent_hint=True,
                    ),
                    McpToolDescriptor(
                        name="drop_all",
                        description="Drop",
                        input_schema={"type": "object"},
                        destructive_hint=True,
                        open_world_hint=True,
                    ),
                    McpToolDescriptor(
                        name="plain",
                        description="Plain",
                        input_schema={"type": "object"},
                    ),
                ),
                now,
            )
            rows = conn.execute(
                sa.select(mcp_server_tools).where(mcp_server_tools.c.server_id == "srv_ann")
            ).mappings().all()
        by_name = {row["name"]: row_to_tool(row) for row in rows}
        assert by_name["list_items"].read_only_hint is True
        assert by_name["list_items"].idempotent_hint is True
        assert by_name["list_items"].destructive_hint is None
        assert by_name["drop_all"].destructive_hint is True
        assert by_name["drop_all"].open_world_hint is True
        assert by_name["plain"].annotations_dict == {}
    finally:
        engine.dispose()

    command.downgrade(cfg, "0069_compaction_telemetry")
    engine2 = create_local_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        cols_after = {col["name"] for col in sa.inspect(engine2).get_columns("mcp_server_tools")}
        assert "annotations" not in cols_after
        with engine2.connect() as conn:
            names = [r[0] for r in conn.execute(sa.text("SELECT name FROM mcp_server_tools")).fetchall()]
        assert sorted(names) == ["drop_all", "list_items", "plain"]
    finally:
        engine2.dispose()


def test_mcp_servers_records_how_the_server_authenticates():
    assert "auth_kind" in mcp_servers.c


def test_mcp_oauth_clients_keeps_the_registration_per_server():
    columns = set(mcp_oauth_clients.c.keys())
    assert {"server_id", "issuer", "authorization_endpoint", "token_endpoint", "revocation_endpoint", "resource",
            "scope", "client_id", "client_secret_ciphertext", "token_endpoint_auth_method", "redirect_uri",
            "created_at", "updated_at"} <= columns
    assert [key.column.table.name for key in mcp_oauth_clients.foreign_keys] == ["mcp_servers"]


def test_pending_authorizations_store_only_the_encrypted_verifier():
    columns = set(oauth_pending_authorizations.c.keys())
    assert {"state", "user_id", "server_id", "code_verifier_ciphertext", "redirect_uri", "expires_at", "created_at"} <= columns
    assert "code_verifier" not in columns


def test_oauth_tokens_carry_a_version_and_a_refresh_lease():
    assert {"version", "refresh_lease_until"} <= set(oauth_tokens.c.keys())
