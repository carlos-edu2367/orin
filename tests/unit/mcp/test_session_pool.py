"""Tests for McpSessionPool exclusive checkout, config fingerprinting, elicitation hygiene, LRU and idle reaping (R-41)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
from typing import Any, Callable, Mapping

import pytest

from agentos.mcp.client import McpCallResult
from agentos.mcp.models import McpServerConfig, McpServerState, McpToolDescriptor, McpTransport
from agentos.mcp.session_pool import (
    MAX_STDIO_MCP_SESSIONS,
    MCP_IDLE_TTL_SECONDS,
    McpSessionPool,
    compute_config_fingerprint,
    make_pool_key,
)
from agentos.mcp.toolset import McpToolProvider


class _FakeMcpClient:
    def __init__(self, instance_id: int) -> None:
        self.instance_id = instance_id
        self.initialized = False
        self.closed = False
        self.is_closed = False
        self.elicit_handler: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None
        self.elicit_history: list[Callable[[Mapping[str, Any]], Mapping[str, Any]] | None] = []
        self.active_calls = 0
        self.overlap_detected = False
        self._guard = threading.Lock()
        self.call_count = 0

    def initialize(self) -> None:
        self.initialized = True

    def set_elicitation_handler(
        self, handler: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None
    ) -> None:
        self.elicit_handler = handler
        self.elicit_history.append(handler)

    def call_tool(self, name: str, arguments: Mapping[str, Any]) -> McpCallResult:
        with self._guard:
            if self.active_calls > 0:
                self.overlap_detected = True
            self.active_calls += 1
            self.call_count += 1
        try:
            barrier = arguments.get("_barrier")
            if barrier is not None:
                barrier.wait(timeout=5.0)
            elicit_answer = None
            if self.elicit_handler is not None:
                elicit_answer = self.elicit_handler({"tool": name})
            text = f"id={self.instance_id}:tool={name}:elicit={elicit_answer}"
            return McpCallResult(content=({"type": "text", "text": text},), is_error=False)
        finally:
            with self._guard:
                self.active_calls -= 1

    def close(self) -> None:
        self.closed = True
        self.is_closed = True


def _stdio_config(
    *,
    server_id: str = "srv-1",
    user_id: str = "u1",
    slug: str = "demo",
    command: str = "node",
    args: tuple[str, ...] = ("server.js",),
    cwd: str | None = None,
) -> McpServerConfig:
    return McpServerConfig(
        server_id=server_id,
        user_id=user_id,
        slug=slug,
        display_name=slug.upper(),
        transport=McpTransport.STDIO,
        command=command,
        args=args,
        cwd=cwd,
        state=McpServerState.ACTIVE,
    )


def _tool(name: str = "ping") -> McpToolDescriptor:
    return McpToolDescriptor(
        name=name,
        description="Ping",
        input_schema={"type": "object", "properties": {}},
        read_only_hint=True,
    )


def test_sequential_reuse_and_exclusive_concurrent_checkout(tmp_path: Path) -> None:
    created: list[_FakeMcpClient] = []
    lock = threading.Lock()

    def factory(_cfg: McpServerConfig, _secrets: Mapping[str, str]) -> _FakeMcpClient:
        with lock:
            client = _FakeMcpClient(len(created) + 1)
            created.append(client)
            return client

    pool = McpSessionPool(start_reaper=False)
    try:
        cfg = _stdio_config(cwd=str(tmp_path))
        tool = _tool("ping")

        # Turn 1 and Turn 2 sequentially reuse the exact same stdio client instance
        p1 = McpToolProvider([(cfg, (tool,), {"TOKEN": "a"})], client_factory=factory, user_id="u1", workspace_root=tmp_path, session_pool=pool)
        out1 = p1.definitions()[0].handler()
        assert "id=1:" in out1.content
        assert pool.stats()["idle"] == 1
        assert pool.stats()["checked_out"] == 0

        p2 = McpToolProvider([(cfg, (tool,), {"TOKEN": "a"})], client_factory=factory, user_id="u1", workspace_root=tmp_path, session_pool=pool)
        out2 = p2.definitions()[0].handler()
        assert "id=1:" in out2.content
        assert len(created) == 1

        # Two concurrent calls MUST check out two distinct instances (never sharing stdin/stdout)
        barrier = threading.Barrier(2)
        p_par = McpToolProvider([(cfg, (tool,), {"TOKEN": "a"})], client_factory=factory, user_id="u1", workspace_root=tmp_path, session_pool=pool)
        fn = p_par.definitions()[0].handler
        with ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(fn, _barrier=barrier)
            f2 = ex.submit(fn, _barrier=barrier)
            r1, r2 = f1.result(), f2.result()

        assert len(created) == 2
        import re as _re
        ids = {
            _re.search(r"id=\d+", r.content).group(0)  # type: ignore[union-attr]
            for r in (r1, r2)
        }
        assert ids == {"id=1", "id=2"}
        assert all(not c.overlap_detected for c in created)
        assert pool.stats()["idle"] == 2
        assert pool.stats()["checked_out"] == 0
    finally:
        pool.close()
    assert all(c.closed for c in created)


def test_config_fingerprint_isolates_secrets_args_command_and_cwd(tmp_path: Path) -> None:
    base = _stdio_config(command="node", args=("a.js",), cwd=str(tmp_path / "ws1"))
    fp_base = compute_config_fingerprint(base, {"API_KEY": "secret-1"})
    assert fp_base == compute_config_fingerprint(base, {"API_KEY": "secret-1"})
    assert fp_base != compute_config_fingerprint(base, {"API_KEY": "secret-2"})
    assert fp_base != compute_config_fingerprint(_stdio_config(command="node", args=("b.js",), cwd=str(tmp_path / "ws1")), {"API_KEY": "secret-1"})
    assert fp_base != compute_config_fingerprint(_stdio_config(command="python", args=("a.js",), cwd=str(tmp_path / "ws1")), {"API_KEY": "secret-1"})
    assert fp_base != compute_config_fingerprint(_stdio_config(command="node", args=("a.js",), cwd=str(tmp_path / "ws2")), {"API_KEY": "secret-1"})

    k_u1 = make_pool_key(user_id="u1", config=base, workspace_root=tmp_path / "ws1", secrets={"K": "1"})
    k_u2 = make_pool_key(user_id="u2", config=base, workspace_root=tmp_path / "ws1", secrets={"K": "1"})
    k_ws2 = make_pool_key(user_id="u1", config=base, workspace_root=tmp_path / "ws2", secrets={"K": "1"})
    assert k_u1 != k_u2
    assert k_u1 != k_ws2


def test_elicitation_handler_cleared_on_release_and_rebound_on_next_turn(tmp_path: Path) -> None:
    created: list[_FakeMcpClient] = []

    def factory(_cfg: McpServerConfig, _secrets: Mapping[str, str]) -> _FakeMcpClient:
        c = _FakeMcpClient(len(created) + 1)
        created.append(c)
        return c

    pool = McpSessionPool(start_reaper=False)
    try:
        cfg = _stdio_config(cwd=str(tmp_path))
        tool = _tool("ask")
        turn1_calls: list[tuple[str, Mapping[str, Any]]] = []
        turn2_calls: list[tuple[str, Mapping[str, Any]]] = []

        p1 = McpToolProvider([(cfg, (tool,), {})], client_factory=factory, user_id="u1", workspace_root=tmp_path, session_pool=pool)
        p1.elicitation_handler = lambda slug, params: (turn1_calls.append((slug, params)) or {"turn": 1})
        out1 = p1.definitions()[0].handler()
        assert "turn': 1" in out1.content
        assert len(turn1_calls) == 1
        # Immediately after release, elicitation_handler must be cleared to None
        assert created[0].elicit_handler is None

        # Turn 2 with a different handler reuses the same client and never calls Turn 1's handler
        p2 = McpToolProvider([(cfg, (tool,), {})], client_factory=factory, user_id="u1", workspace_root=tmp_path, session_pool=pool)
        p2.elicitation_handler = lambda slug, params: (turn2_calls.append((slug, params)) or {"turn": 2})
        out2 = p2.definitions()[0].handler()
        assert "turn': 2" in out2.content
        assert len(created) == 1
        assert len(turn1_calls) == 1
        assert len(turn2_calls) == 1
        assert created[0].elicit_handler is None

        # Turn 3 without elicitation_handler gets None
        p3 = McpToolProvider([(cfg, (tool,), {})], client_factory=factory, user_id="u1", workspace_root=tmp_path, session_pool=pool)
        out3 = p3.definitions()[0].handler()
        assert "elicit=None" in out3.content
        assert len(turn2_calls) == 1
    finally:
        pool.close()


def test_reap_idle_closes_expired_idle_but_never_checked_out() -> None:
    now = [1000.0]
    created: list[_FakeMcpClient] = []

    def make_client() -> _FakeMcpClient:
        c = _FakeMcpClient(len(created) + 1)
        created.append(c)
        return c

    pool = McpSessionPool(
        idle_ttl_seconds=MCP_IDLE_TTL_SECONDS,
        clock=lambda: now[0],
        start_reaper=False,
    )
    try:
        s1 = pool.acquire(("u1", "s1", "/ws", "fp1"), make_client)
        s2 = pool.acquire(("u1", "s2", "/ws", "fp2"), make_client)
        pool.release(s1)  # idle at t=1000.0; s2 stays checked out

        now[0] = 1000.0 + MCP_IDLE_TTL_SECONDS - 1.0
        assert pool.reap_idle() == 0
        assert not created[0].closed

        now[0] = 1000.0 + MCP_IDLE_TTL_SECONDS + 1.0
        assert pool.reap_idle() == 1
        assert created[0].closed is True
        assert created[1].closed is False
        assert pool.stats()["reaped"] == 1
        assert pool.stats()["checked_out"] == 1

        pool.release(s2)
    finally:
        pool.close()
    assert created[1].closed is True


def test_lru_eviction_at_max_sessions_and_ephemeral_when_all_checked_out() -> None:
    now = [100.0]
    created: list[_FakeMcpClient] = []

    def make_client() -> _FakeMcpClient:
        c = _FakeMcpClient(len(created) + 1)
        created.append(c)
        return c

    assert MAX_STDIO_MCP_SESSIONS == 12
    pool = McpSessionPool(max_sessions=2, clock=lambda: now[0], start_reaper=False)
    try:
        s1 = pool.acquire(("u1", "s1", "/ws", "fp1"), make_client)
        now[0] = 101.0
        pool.release(s1)  # oldest idle (last_used_at=101)

        s2 = pool.acquire(("u1", "s2", "/ws", "fp2"), make_client)
        now[0] = 105.0
        pool.release(s2)  # newer idle (last_used_at=105)

        # Acquiring s3 evicts s1 (LRU) and keeps s2 alive
        now[0] = 110.0
        s3 = pool.acquire(("u1", "s3", "/ws", "fp3"), make_client)
        assert created[0].closed is True
        assert created[1].closed is False
        assert pool.stats()["evicted"] == 1

        # Check out s2 as well so both slots are busy; a 3rd concurrent checkout is ephemeral and closes on release
        s2_again = pool.acquire(("u1", "s2", "/ws", "fp2"), make_client)
        assert s2_again.client is created[1]
        s_ephemeral = pool.acquire(("u1", "s4", "/ws", "fp4"), make_client)
        assert s_ephemeral.poolable is False
        ephemeral_client = s_ephemeral.client
        pool.release(s_ephemeral)
        assert ephemeral_client.closed is True

        pool.release(s3)
        pool.release(s2_again)
    finally:
        pool.close()


def test_browser_server_never_enters_session_pool(tmp_path: Path) -> None:
    created: list[_FakeMcpClient] = []

    def factory(_cfg: McpServerConfig, _secrets: Mapping[str, str]) -> _FakeMcpClient:
        c = _FakeMcpClient(len(created) + 1)
        created.append(c)
        return c

    pool = McpSessionPool(start_reaper=False)
    try:
        browser_cfg = _stdio_config(
            server_id="srv-pw",
            slug="playwright",
            command="npx",
            args=("-y", "@playwright/mcp@0.0.28"),
        )
        tool = _tool("browser_snapshot")
        provider = McpToolProvider(
            [(browser_cfg, (tool,), {})],
            client_factory=factory,
            user_id="u1",
            workspace_root=tmp_path,
            session_pool=pool,
        )
        out = provider.definitions()[0].handler()
        assert out.status == "succeeded"
        assert pool.stats()["total"] == 0
        provider.close()
        assert created[0].closed is True
    finally:
        pool.close()


def test_chat_worker_mcp_pool_env_escape_hatch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from agentos.conversations.chat import PostgresChatStore
    from agentos.persistence.postgres.schema import metadata
    from agentos.persistence.sqlite import create_local_engine
    from agentos.workers.chat import ChatWorker

    engine = create_local_engine(f"sqlite+pysqlite:///{(tmp_path / 'worker.db').as_posix()}")
    try:
        metadata.create_all(engine)
        store = PostgresChatStore(engine)

        monkeypatch.setenv("ORIN_MCP_POOL_ENABLED", "0")
        w_disabled = ChatWorker(store)
        assert w_disabled._mcp_pool is None
        w_disabled.close()

        monkeypatch.setenv("ORIN_MCP_POOL_ENABLED", "1")
        w_enabled = ChatWorker(store)
        assert isinstance(w_enabled._mcp_pool, McpSessionPool)
        w_enabled.close()
        assert w_enabled._mcp_pool._closed is True
    finally:
        engine.dispose()
