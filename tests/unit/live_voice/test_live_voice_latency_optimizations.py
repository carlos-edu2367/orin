from __future__ import annotations

from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agentos.agentic.compaction import (
    COMPACTION_HEADING,
    RETAINED_USER_REQUESTS_HEADING,
)
from agentos.agentic.effort import LIVE_MODE_EFFORT, VOICE_CALL_IDEMPOTENCY_PREFIX
from agentos.agentic.tool_deferral import VOICE_CALL_CORE_TOOLS
from agentos.agentic.voice_context import (
    VOICE_COMPACT_SUMMARY_MAX_CHARS,
    VOICE_MIDDLE_DIGEST_HEADING,
    VOICE_RECENT_MESSAGES_LIMIT,
    VOICE_REHYDRATION_BUDGET_TOKENS,
    compact_voice_history,
    compact_voice_summary,
)
from agentos.providers.claude_cli.native_loop import _SlotReleasingExecutor
from agentos.providers.claude_cli.warm_voice_pool import (
    WarmVoiceCliPool,
    WarmVoiceSessionKey,
    fingerprint_text,
    fingerprint_tool_names,
)
from agentos.providers.cli_tools_mcp.types import McpToolSpec, ToolCallRequest, ToolCallResult
from agentos.retrieval.embeddings.ollama import (
    EMBED_CONNECT_TIMEOUT_SECONDS,
    EMBED_LOOPBACK_CONNECT_TIMEOUT_SECONDS,
    MAX_TRANSIENT_FAILURE_COOLDOWN_SECONDS,
    OllamaEmbedder,
)
from agentos.retrieval.ports import EmbeddingUnavailable
from agentos.skills.disk import clear_disk_skills_cache, load_disk_skills
from agentos.workers.chat import _RuntimeStore
from agentos.workers.publisher import _wait_for_poll_or_wakeup, notify_pending_turn


# ---------------------------------------------------------------------------
# 1. OllamaEmbedder fast loopback connect + exponential cooldown
# ---------------------------------------------------------------------------


def test_ollama_loopback_uses_fast_connect_timeout_and_ipv4_request_url() -> None:
    local = OllamaEmbedder(base_url="http://localhost:11434")
    assert local._base_url == "http://localhost:11434"  # noqa: SLF001
    assert local._request_base_url == "http://127.0.0.1:11434"  # noqa: SLF001
    assert local._client.timeout.connect == pytest.approx(EMBED_LOOPBACK_CONNECT_TIMEOUT_SECONDS)  # noqa: SLF001

    remote = OllamaEmbedder(base_url="http://192.168.1.50:11434")
    assert remote._request_base_url == "http://192.168.1.50:11434"  # noqa: SLF001
    assert remote._client.timeout.connect == pytest.approx(EMBED_CONNECT_TIMEOUT_SECONDS)  # noqa: SLF001


def test_ollama_transient_failure_uses_exponential_cooldown_and_resets_on_success() -> None:
    now = [100.0]
    fail = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        if fail[0]:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0]]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    embedder = OllamaEmbedder(
        base_url="http://127.0.0.1:11434",
        client=client,
        clock=lambda: now[0],
    )

    with pytest.raises(EmbeddingUnavailable):
        embedder.embed(["a"])
    assert embedder._unavailable_until == pytest.approx(160.0)  # noqa: SLF001

    # Advance past 1st cooldown -> 2nd failure backs off to 120s
    now[0] = 161.0
    with pytest.raises(EmbeddingUnavailable):
        embedder.embed(["a"])
    assert embedder._unavailable_until == pytest.approx(281.0)  # noqa: SLF001

    # Advance past 2nd cooldown -> 3rd failure backs off to 240s, 4th caps at 300s
    now[0] = 282.0
    with pytest.raises(EmbeddingUnavailable):
        embedder.embed(["a"])
    assert embedder._unavailable_until == pytest.approx(522.0)  # noqa: SLF001

    now[0] = 523.0
    with pytest.raises(EmbeddingUnavailable):
        embedder.embed(["a"])
    assert embedder._unavailable_until == pytest.approx(523.0 + MAX_TRANSIENT_FAILURE_COOLDOWN_SECONDS)  # noqa: SLF001

    # Recovery resets consecutive failure counter
    now[0] = 900.0
    fail[0] = False
    assert embedder.embed(["a"]) == [[1.0, 0.0]]
    assert embedder._consecutive_failures == 0  # noqa: SLF001


# ---------------------------------------------------------------------------
# 2. Voice-call history & compact summary compaction
# ---------------------------------------------------------------------------


def test_compact_voice_summary_strips_verbatim_user_dump_and_bounds_length() -> None:
    narrative = f"{COMPACTION_HEADING}\nCarlos está otimizando o modo voz do Orin e usando Libra local."
    huge_dump = f"\n\n{RETAINED_USER_REQUESTS_HEADING}\n" + ("[ Turno #1 ]\n" + ("x" * 2000) + "\n\n") * 25
    full_summary = narrative + huge_dump
    assert len(full_summary) > 50_000

    compacted = compact_voice_summary(full_summary)
    assert RETAINED_USER_REQUESTS_HEADING not in compacted
    assert "Libra local" in compacted
    assert len(compacted) <= VOICE_COMPACT_SUMMARY_MAX_CHARS

    # Oversized narrative alone keeps both head and tail
    long_narrative = f"{COMPACTION_HEADING}\nINICIO_IMPORTANTE " + ("meio " * 3000) + " FINAL_RECENTE"
    bounded = compact_voice_summary(long_narrative, max_chars=2_000)
    assert len(bounded) <= 2_000
    assert "INICIO_IMPORTANTE" in bounded
    assert "FINAL_RECENTE" in bounded


def test_compact_voice_history_keeps_summary_middle_digest_recent_turns_and_current_utterance() -> None:
    huge_summary = (
        f"{COMPACTION_HEADING}\nResumo de longo prazo sobre Orin e KinoBy.\n\n"
        f"{RETAINED_USER_REQUESTS_HEADING}\n"
        + ("mensagem antiga repetida " * 2500)
    )
    history: list[dict[str, Any]] = [{"role": "system", "content": huge_summary}]
    for i in range(60):
        history.append({"role": "user", "content": f"Tópico antigo número {i} sobre o projeto."})
        history.append({"role": "assistant", "content": f"<speak>Resposta do tópico {i} com detalhes.</speak>"})
    history.append({"role": "tool", "content": "raw_orphan_tool_payload_that_should_not_orphan"})
    history.append({"role": "user", "content": "E agora, como ficou a latência?"})

    compacted = compact_voice_history(history)
    # 1. Summary kept without 64KB verbatim dump
    assert compacted[0]["role"] == "system"
    assert "KinoBy" in str(compacted[0]["content"])
    assert RETAINED_USER_REQUESTS_HEADING not in str(compacted[0]["content"])

    # 2. Middle digest inserted for older uncompacted turns
    assert compacted[1]["role"] == "system"
    assert VOICE_MIDDLE_DIGEST_HEADING in str(compacted[1]["content"])
    assert "Tópico antigo número 50" in str(compacted[1]["content"])

    # 3. Current utterance is untouched at the end
    assert compacted[-1] == {"role": "user", "content": "E agora, como ficou a latência?"}

    # 4. Verbatim recent messages bounded cleanly
    non_system_prior = [m for m in compacted[2:-1] if m["role"] != "system"]
    assert len(non_system_prior) <= VOICE_RECENT_MESSAGES_LIMIT
    assert non_system_prior[0]["role"] != "tool"

    # 5. Substantial overall size reduction
    orig_chars = sum(len(str(m.get("content") or "")) for m in history)
    new_chars = sum(len(str(m.get("content") or "")) for m in compacted)
    assert new_chars < orig_chars * 0.30


def test_runtime_store_compacts_and_caches_voice_call_history_only() -> None:
    calls: list[int] = []

    class _FakeStore:
        def history_for_turn(self, turn: dict[str, object], *, rehydration_budget_tokens: int = 0):
            calls.append(rehydration_budget_tokens)
            return [
                {"role": "system", "content": f"{COMPACTION_HEADING}\nResumo.\n\n{RETAINED_USER_REQUESTS_HEADING}\n" + ("a" * 20_000)},
                {"role": "user", "content": "oi"},
            ]

    worker = SimpleNamespace(store=_FakeStore(), _max_context_tokens_for=lambda _t: 256_000)

    voice_turn = {
        "turn_id": "turn-voice-1",
        "live_mode": True,
        "idempotency_key": f"{VOICE_CALL_IDEMPOTENCY_PREFIX}abc-1",
    }
    rt_voice = _RuntimeStore(worker, voice_turn)  # type: ignore[arg-type]
    h1 = rt_voice.history_for_turn(voice_turn)
    h2 = rt_voice.history_for_turn(voice_turn)
    assert calls == [VOICE_REHYDRATION_BUDGET_TOKENS]  # cached on 2nd call + capped budget!
    assert RETAINED_USER_REQUESTS_HEADING not in str(h1[0]["content"])
    assert h1 == h2

    # Typed turn keeps full budget and uncompacted summary
    calls.clear()
    typed_turn = {"turn_id": "turn-typed-1", "live_mode": True, "idempotency_key": "web-1"}
    rt_typed = _RuntimeStore(worker, typed_turn)  # type: ignore[arg-type]
    ht = rt_typed.history_for_turn(typed_turn)
    assert calls == [int(256_000 * 0.40)]
    assert RETAINED_USER_REQUESTS_HEADING in str(ht[0]["content"])


# ---------------------------------------------------------------------------
# 3. Lean voice skill catalog + mtime/size disk-skill cache
# ---------------------------------------------------------------------------


def test_disk_skills_only_matching_and_cache_invalidation(tmp_path: Path) -> None:
    clear_disk_skills_cache()
    skill_dir = tmp_path / ".orin" / "skills" / "godot-audio"
    skill_dir.mkdir(parents=True)
    skill_md = skill_dir / "SKILL.md"
    skill_md.write_text(
        "---\nname: godot-audio\ndescription: AudioServer and bus layout for Godot 4 games.\n---\nBody\n",
        encoding="utf-8",
    )

    cat1 = load_disk_skills(workspace_root=tmp_path, trusted=True, personal=False)
    assert "godot-audio" in cat1.skills
    # Casual voice greeting does not inject unrelated Godot skill when only_matching=True
    assert cat1.catalog_items(query="oi tudo bem", only_matching=True, max_items=4) == []
    # Relevant query surfaces it immediately
    matched = cat1.catalog_items(query="como configurar audio no godot", only_matching=True, max_items=4)
    assert [m.id for m in matched] == ["godot-audio"]

    # Editing SKILL.md invalidates the cache immediately via mtime/size check
    skill_md.write_text(
        "---\nname: godot-audio\ndescription: Updated Godot 4.7 audio bus mixing guide.\n---\nBody v2\n",
        encoding="utf-8",
    )
    cat2 = load_disk_skills(workspace_root=tmp_path, trusted=True, personal=False)
    assert "Updated Godot 4.7" in cat2.skills["godot-audio"].description
    clear_disk_skills_cache()


# ---------------------------------------------------------------------------
# 4. In-process worker wakeup
# ---------------------------------------------------------------------------


def test_worker_wakeup_returns_immediately_on_notify() -> None:
    stop = threading.Event()
    t0 = time.monotonic()

    def _wake() -> None:
        time.sleep(0.02)
        notify_pending_turn()

    th = threading.Thread(target=_wake, daemon=True)
    th.start()
    stopped = _wait_for_poll_or_wakeup(stop, poll_seconds=3.0)
    elapsed = time.monotonic() - t0
    th.join(timeout=1.0)
    assert stopped is False
    assert elapsed < 0.5


# ---------------------------------------------------------------------------
# 5. WarmVoiceCliPool & _SlotReleasingExecutor swap/detach
# ---------------------------------------------------------------------------


class _DummyExecutor:
    def __init__(self, tag: str) -> None:
        self.tag = tag
        self.calls: list[str] = []

    def list_tools(self) -> list[McpToolSpec]:
        return [McpToolSpec(name="Read", description="read", input_schema={"type": "object"})]

    def call_tool(self, request: ToolCallRequest) -> ToolCallResult:
        self.calls.append(request.name)
        return ToolCallResult(text=f"{self.tag}:{request.name}")


class _FakeWarmHandle:
    def __init__(self, *, alive: bool = True) -> None:
        self.alive = alive
        self.parked = False
        self.closed = False
        self.rebinds: list[Any] = []

    def is_alive(self) -> bool:
        return self.alive and not self.closed

    def park_for_reuse(self) -> bool:
        if not self.is_alive():
            return False
        self.parked = True
        return True

    def rebind_for_next_turn(self, *, executor: Any, cancel_check: Any, deadline_monotonic: float, on_waiting_slot: Any = None) -> bool:
        if not self.is_alive():
            return False
        self.parked = False
        self.rebinds.append((executor, deadline_monotonic))
        return True

    def close(self) -> None:
        self.closed = True


def test_slot_releasing_executor_swap_and_detach() -> None:
    ex1 = _DummyExecutor("turn1")
    ex2 = _DummyExecutor("turn2")
    wrapper = _SlotReleasingExecutor(ex1)

    res1 = wrapper.call_tool(ToolCallRequest(name="Read", arguments={}))
    assert res1.text == "turn1:Read"

    wrapper.detach_inner()
    idle_res = wrapper.call_tool(ToolCallRequest(name="Read", arguments={}))
    assert idle_res.is_error is True
    assert len(wrapper.list_tools()) == 1  # cached specs preserved while idle

    wrapper.swap_inner(ex2)
    res2 = wrapper.call_tool(ToolCallRequest(name="Read", arguments={}))
    assert res2.text == "turn2:Read"


def test_warm_voice_cli_pool_park_checkout_invalidate_and_ttl() -> None:
    now = [1000.0]
    pool = WarmVoiceCliPool(
        idle_ttl_seconds=60.0,
        max_reused_turns=2,
        max_pool_size=2,
        clock=lambda: now[0],
        enable_reaper_timer=False,
    )
    key = WarmVoiceSessionKey(
        conversation_id="conv-pulse-1",
        provider="google-antigravity",
        model_id="gemini-4-hydrogen-low",
        effort=LIVE_MODE_EFFORT,
        permission_mode="full_autonomy",
        access_mode="full",
        workspace_root="/tmp/ws",
        tools_fingerprint=fingerprint_tool_names(["manage_session", "recall"]),
    )
    h1 = _FakeWarmHandle()
    mem_fp = fingerprint_text("mem-a")
    assert pool.park(key, h1, reused_turns=0, last_memory_fingerprint=mem_fp) is True
    assert h1.parked is True
    assert pool.size() == 1

    # Matching checkout rebinds and increments reused_turns
    checked = pool.checkout(
        key,
        executor=_DummyExecutor("t2"),
        cancel_check=lambda: False,
        deadline_monotonic=now[0] + 60.0,
    )
    assert checked is not None
    got_handle, reused, got_mem_fp = checked
    assert got_handle is h1
    assert reused == 1
    assert got_mem_fp == mem_fp
    assert pool.size() == 0

    # Key mismatch (e.g. model changed) closes old handle and returns None
    assert pool.park(key, h1, reused_turns=1, last_memory_fingerprint=mem_fp) is True
    other_key = WarmVoiceSessionKey(
        conversation_id="conv-pulse-1",
        provider="google-antigravity",
        model_id="gemini-4-neon-high",
        effort=LIVE_MODE_EFFORT,
        permission_mode="full_autonomy",
        access_mode="full",
        workspace_root="/tmp/ws",
        tools_fingerprint=key.tools_fingerprint,
    )
    assert (
        pool.checkout(
            other_key,
            executor=_DummyExecutor("t3"),
            cancel_check=lambda: False,
            deadline_monotonic=now[0] + 60.0,
        )
        is None
    )
    assert h1.closed is True

    # TTL expiration closes idle handle
    h2 = _FakeWarmHandle()
    assert pool.park(key, h2, reused_turns=0) is True
    now[0] += 61.0
    assert pool.reap_expired() == 1
    assert h2.closed is True
    assert pool.size() == 0

    # Explicit invalidation (e.g. non-voice turn or WS close)
    h3 = _FakeWarmHandle()
    assert pool.park(key, h3, reused_turns=0) is True
    assert pool.invalidate_conversation("conv-pulse-1") is True
    assert h3.closed is True
    assert "manage_session" in VOICE_CALL_CORE_TOOLS
    assert "recall" in VOICE_CALL_CORE_TOOLS


def test_memories_for_friend_task_reuses_preloaded_layer1_without_second_rank() -> None:
    from agentos.agentic.session import memories_for_friend_task

    received: list[dict[str, Any]] = []

    class _FakeMemoryStore:
        def relevant_for_friend(
            self,
            task: str,
            *,
            limit: int = 18,
            conversation_id: str | None = None,
            preloaded_layer1: Any = None,
        ) -> list[dict[str, object]]:
            received.append(
                {
                    "task": task,
                    "limit": limit,
                    "conversation_id": conversation_id,
                    "preloaded_layer1": preloaded_layer1,
                }
            )
            return [
                *list(preloaded_layer1 or ()),
                {"memory_id": "fm1", "fact": "Carlos curte humor direto", "scope_type": "friend", "source_kind": "inferred"},
            ]

    layer1 = [{"memory_id": "m1", "fact": "Usa Gemini Neon", "scope_type": "user"}]
    result = memories_for_friend_task(
        _FakeMemoryStore(),
        "oi orin",
        conversation_id="conv-1",
        preloaded_layer1=layer1,
    )
    assert len(received) == 1
    assert received[0]["preloaded_layer1"] == layer1
    assert [m["memory_id"] for m in result] == ["fm1"]


def test_voice_call_tool_deferral_publishes_core_tools_only() -> None:
    from agentos.agentic.runtime import AgenticTurnRuntime

    seen_allowed: list[set[str] | None] = []

    class _FakeToolset:
        _code_mode_active = False
        discovered_tool_names: set[str] = set()
        active_mcp_tool_names: set[str] = set()
        _effective_settings = None

        def schemas(self, allowed: Any = None) -> list[dict[str, object]]:
            seen_allowed.append(set(allowed) if allowed is not None else None)
            names = sorted(allowed) if allowed is not None else ["manage_session", "recall", "notebook_edit", "write_contract"]
            return [{"type": "function", "function": {"name": nm}} for nm in names]

    rt = SimpleNamespace(
        model_calls_tools=True,
        toolset=_FakeToolset(),
        phases=None,
        offered_tools=None,
        withheld_tools=frozenset(),
        provider=SimpleNamespace(provider="openai"),
        _is_live_or_friend=lambda _t: True,
        _apply_provider_tool_cap=lambda _t, s: s,
    )
    voice_turn = {
        "live_mode": True,
        "idempotency_key": f"{VOICE_CALL_IDEMPOTENCY_PREFIX}sess-1",
        "provider": "openai",
    }
    schemas = AgenticTurnRuntime._tool_schemas(rt, voice_turn, allow_deferral=True)  # type: ignore[arg-type]
    assert seen_allowed[0] is not None
    assert "manage_session" in seen_allowed[0]
    assert "recall" in seen_allowed[0]
    assert "notebook_edit" not in seen_allowed[0]
    names = {s["function"]["name"] for s in schemas}  # type: ignore[index]
    assert "write_contract" not in names
    assert "manage_session" in names

    # Typed friend turn preserves full schema publication
    seen_allowed.clear()
    typed_turn = {"live_mode": True, "idempotency_key": "web-1", "provider": "openai"}
    AgenticTurnRuntime._tool_schemas(rt, typed_turn, allow_deferral=True)  # type: ignore[arg-type]
    assert seen_allowed[0] is None

