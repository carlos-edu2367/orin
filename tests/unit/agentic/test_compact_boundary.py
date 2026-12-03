from __future__ import annotations

from sqlalchemy import create_engine

from agentos.agentic.compaction import COMPACTION_HEADER, COMPACTION_HEADING, COMPACTION_INSTRUCTION, COMPACTION_SECTIONS
from agentos.agentic.provider_stream import NormalizedStreamItem, StreamKind
from agentos.agentic.runtime import AgenticLimits, AgenticTurnRuntime
from agentos.conversations.chat import PostgresChatStore
from agentos.persistence.postgres.schema import metadata

NINE = "\n".join(f"### {section}\n- detail" for section in COMPACTION_SECTIONS)


class Summarizer:
    def __init__(self, text: str = NINE) -> None:
        self.text = text
        self.requests: list[dict] = []

    def stream(self, request):
        self.requests.append(request)
        return iter([NormalizedStreamItem(StreamKind.TEXT, 1, text=self.text)])


class Store:
    def __init__(self) -> None:
        self.boundaries: list[dict] = []

    def record_compact_boundary(self, turn, **values):
        self.boundaries.append(dict(values))
        return values


def _bulky() -> list[dict[str, object]]:
    # Each message carries the stored sequence the runtime reads when it persists the boundary.
    messages: list[dict[str, object]] = [
        {"role": "user", "content": f"step {index} " + "x" * 600, "_sequence": index + 1} for index in range(10)
    ]
    messages.append({"role": "user", "content": "current request", "_sequence": 11})
    return messages


def test_the_sections_are_standard_and_the_header_never_invites_rework() -> None:
    assert len(COMPACTION_SECTIONS) == 9
    for section in COMPACTION_SECTIONS:
        assert section in COMPACTION_INSTRUCTION
    assert "language" in COMPACTION_INSTRUCTION.lower()
    for phrase in ("re-read", "re-run", "confirm details"):
        assert phrase not in COMPACTION_HEADER.lower()


def test_chat_and_code_share_the_sections_and_the_boundary_is_persisted() -> None:
    store = Store()
    runtime = AgenticTurnRuntime(store=store, provider=Summarizer(), limits=AgenticLimits(max_context_tokens=1_000))
    messages = _bulky()
    runtime._pinned_index = len(messages) - 1
    assert runtime._run_compaction(messages, {"turn_id": "t"}) is True
    replacement = next(item for item in messages if str(item.get("content", "")).startswith(COMPACTION_HEADING))
    for section in COMPACTION_SECTIONS:
        assert f"### {section}" in str(replacement["content"])
    boundary = store.boundaries[-1]
    assert boundary["kind"] == "compact" and boundary["trigger"] == "auto"
    assert boundary["pre_tokens"] > boundary["post_tokens"] > 0
    assert COMPACTION_HEADING not in boundary["summary"] and "### Primary Request and Intent" in boundary["summary"]
    assert runtime._last_compaction == {"pre_tokens": boundary["pre_tokens"], "post_tokens": boundary["post_tokens"]}


def test_a_prose_summary_falls_back_to_the_nine_sections() -> None:
    runtime = AgenticTurnRuntime(store=Store(), provider=Summarizer("just prose"), limits=AgenticLimits(max_context_tokens=1_000))
    messages = _bulky()
    runtime._pinned_index = len(messages) - 1
    runtime._run_compaction(messages, {"turn_id": "t"})
    replacement = next(item for item in messages if str(item.get("content", "")).startswith(COMPACTION_HEADING))
    for section in COMPACTION_SECTIONS:
        assert f"### {section}" in str(replacement["content"])


def _db_store() -> PostgresChatStore:
    engine = create_engine("sqlite://", future=True)
    metadata.create_all(engine)
    return PostgresChatStore(engine)


def _turn(store: PostgresChatStore, message: str, key: str, conversation_id: str | None = None) -> dict:
    receipt = store.create(user_id="u", message=message, provider="openrouter", model_id="m", idempotency_key=key, conversation_id=conversation_id)
    turn = store.claim(receipt.turn_id)
    assert turn is not None
    return turn


def test_history_after_a_boundary_starts_from_its_summary() -> None:
    store = _db_store()
    first = _turn(store, "one", "k1")
    store.delta(first, "answer one")
    store.finish(first)
    conversation_id = str(first["conversation_id"])
    second = _turn(store, "two", "k2", conversation_id)
    recorded = store.record_compact_boundary(second, kind="compact", trigger="auto", pre_tokens=1000, post_tokens=200, summary="SUMMARY")
    assert recorded is not None and recorded["cumulative_dropped_tokens"] == 800
    history = store.history_for_turn(second)
    assert history[0]["role"] == "system" and str(history[0]["content"]).startswith(f"{COMPACTION_HEADER}\nSUMMARY")
    assert "### Verbatim User Requests (authoritative)\n[ Turno #1 ]\none" in str(history[0]["content"])
    assert [item["content"] for item in history[1:]] == ["two"]
    store.finish(second)
    third = _turn(store, "three", "k3", conversation_id)
    assert [item["content"] for item in store.history_for_turn(third)[1:]] == ["two", "", "three"]
    again = store.record_compact_boundary(third, kind="compact", trigger="manual", pre_tokens=500, post_tokens=100, summary="S2")
    assert again is not None and again["cumulative_dropped_tokens"] == 1200


def test_a_microcompact_boundary_does_not_replace_history() -> None:
    store = _db_store()
    first = _turn(store, "one", "k1")
    store.record_compact_boundary(first, kind="microcompact", trigger="auto", pre_tokens=900, post_tokens=400)
    assert [item["content"] for item in store.history_for_turn(first)] == ["one"]


def _fact_numbers(messages: list[dict[str, object]]) -> set[int]:
    import re

    text = "\n".join(str(item.get("content", "")) for item in messages)
    return {int(match) for match in re.findall(r"FACT-(\d+)", text)}


class FactSummarizer:
    """Lists the FACT markers it was given, so the test can tell what the summary covers."""

    def stream(self, request):
        import re

        source = "\n".join(str(m.get("content")) for m in request["messages"])
        facts = ", ".join(sorted({f"FACT-{n}" for n in re.findall(r"FACT-(\d+)", source)}, key=lambda f: int(f.split("-")[1])))
        body = "\n".join(f"### {section}\n- " + (facts if section == "All user messages" else "none") for section in COMPACTION_SECTIONS)
        return iter([NormalizedStreamItem(StreamKind.TEXT, 1, text=body)])


def _nine_turns_then_compact(*, force: bool) -> PostgresChatStore:
    """Eight finished turns carrying FACT-1..8, then a ninth turn whose history is compacted in-turn."""
    store = _db_store()
    conversation_id = None
    for index in range(1, 9):
        turn = _turn(store, f"user says FACT-{index}", f"k{index}", conversation_id)
        conversation_id = str(turn["conversation_id"])
        store.delta(turn, f"assistant ack FACT-{index}")
        store.finish(turn)
    ninth = _turn(store, "current request FACT-9", "k9", conversation_id)
    messages = list(store.history_for_turn(ninth))
    runtime = AgenticTurnRuntime(store=store, provider=FactSummarizer(), limits=AgenticLimits(max_context_tokens=1_000))
    runtime._pinned_index = len(messages) - 1
    if force:
        runtime._force_compact(messages, ninth, [])
    else:
        assert runtime._run_compaction(messages, ninth) is True  # the default keep_units
    store.delta(ninth, "done")
    store.finish(ninth)
    store.test_conversation_id = conversation_id
    return store


def _facts_in_next_turn(store: PostgresChatStore) -> set[int]:
    conversation_id = store.test_conversation_id
    tenth = _turn(store, "next request FACT-10", "k10", conversation_id)
    return _fact_numbers(store.history_for_turn(tenth))


def test_auto_compaction_never_drops_retained_turns() -> None:
    # The newest six units stay verbatim in memory; the boundary must not claim them as summarised.
    store = _nine_turns_then_compact(force=False)
    assert _facts_in_next_turn(store) == set(range(1, 11))


def test_reactive_compaction_never_drops_retained_turns() -> None:
    # The reactive path keeps only two units verbatim.
    store = _nine_turns_then_compact(force=True)
    assert _facts_in_next_turn(store) == set(range(1, 11))


def test_a_compaction_that_folds_no_stored_message_persists_no_boundary() -> None:
    # Nothing folded has a stored sequence, so no history row is summarized: writing a boundary would be a lie.
    store = Store()
    runtime = AgenticTurnRuntime(store=store, provider=Summarizer(), limits=AgenticLimits(max_context_tokens=1_000))
    messages: list[dict[str, object]] = [{"role": "user", "content": f"step {index} " + "x" * 600} for index in range(10)]
    messages.append({"role": "user", "content": "current request"})
    runtime._pinned_index = len(messages) - 1
    assert runtime._run_compaction(messages, {"turn_id": "t"}) is True
    assert store.boundaries == []


class _Loads:
    """The chat store, plus the turn lookup the runtime expects from a worker's store."""

    def __init__(self, store: PostgresChatStore, turn: dict) -> None:
        self._store, self._turn = store, turn

    def __getattr__(self, name: str):
        return getattr(self._store, name)

    def load(self, turn_id: str) -> dict:
        return self._turn


def test_a_manual_compaction_still_covers_the_whole_history() -> None:
    store = _db_store()
    conversation_id = None
    for index in range(1, 4):
        turn = _turn(store, f"user FACT-{index}", f"k{index}", conversation_id)
        conversation_id = str(turn["conversation_id"])
        store.delta(turn, f"assistant ack FACT-{index}")
        store.finish(turn)
    command = _turn(store, "/compact", "kc", conversation_id)
    runtime = AgenticTurnRuntime(store=_Loads(store, command), provider=FactSummarizer(), limits=AgenticLimits(max_context_tokens=1_000), compact_request="")
    assert runtime.run(str(command["turn_id"])).state == "completed"
    nxt = _turn(store, "next request FACT-9", "kn", conversation_id)
    history = store.history_for_turn(nxt)
    assert history[0]["role"] == "system" and _fact_numbers(history[:1]) == {1, 2, 3}
    assert not [item for item in history[1:] if "FACT-1" in str(item["content"]) or "FACT-2" in str(item["content"]) or "FACT-3" in str(item["content"])]


def test_compaction_records_real_trigger_window_max_context_and_char_cap() -> None:
    """R-11: every compaction path records real trigger, context_window_tokens, max_context_tokens and char_cap."""
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from sqlalchemy import select

    from agentos.agentic.native_turn import NativeTurnRunner, _RunnerSink
    from agentos.agentic.runtime import COMPACTION_TRIGGERS
    from agentos.persistence.postgres.schema import conversation_compact_boundaries

    assert {"char_cap", "threshold", "pre85", "overflow", "manual", "cli", "auto"} <= COMPACTION_TRIGGERS

    class _TelemetryStore(_Loads):
        def __init__(self, chat_store: PostgresChatStore, turn: dict) -> None:
            super().__init__(chat_store, turn)
            self.events: list[tuple[str, dict]] = []

        def lifecycle(self, turn, state, **payload) -> None:
            self.events.append((state, dict(payload)))

        def effect_finished(self, *args, **kwargs) -> None:
            pass

    def _seed_conversation(chat_store: PostgresChatStore, prefix: str, turns: int = 8, payload_chars: int = 1200) -> tuple[str, dict]:
        conv_id = None
        for idx in range(1, turns + 1):
            t = _turn(chat_store, f"{prefix}-user-{idx} " + "x" * payload_chars, f"{prefix}-k-{idx}", conv_id)
            conv_id = str(t["conversation_id"])
            chat_store.delta(t, f"{prefix}-assistant-{idx} " + "y" * payload_chars)
            chat_store.finish(t)
        active = _turn(chat_store, f"{prefix}-current", f"{prefix}-k-cur", conv_id)
        return str(conv_id), active

    def _boundary_rows(chat_store: PostgresChatStore, conversation_id: str) -> list[dict]:
        with chat_store._engine.connect() as conn:
            rows = conn.execute(
                select(conversation_compact_boundaries)
                .where(conversation_compact_boundaries.c.conversation_id == conversation_id)
                .order_by(conversation_compact_boundaries.c.id.asc())
            ).mappings().all()
            return [dict(r) for r in rows]

    # 1) threshold (via _maybe_compact: microcompact + compact, char_cap=None)
    db1 = _db_store()
    conv1, turn1 = _seed_conversation(db1, "thr", turns=8, payload_chars=800)
    wrap1 = _TelemetryStore(db1, turn1)
    rt1 = AgenticTurnRuntime(
        store=wrap1,
        provider=Summarizer(),
        context_reporting=True,
        limits=AgenticLimits(max_context_tokens=3_000, context_window_tokens=10_000),
    )
    msgs1 = list(db1.history_for_turn(turn1))
    # Insert 20 distinct bulky tool results so _dedupe_stale_reads leaves them intact and _microcompact fires
    tool_msgs: list[dict[str, object]] = []
    for idx in range(20):
        tool_msgs.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": f"tc{idx}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": f'{{"path": "f{idx}.py"}}'},
                    }
                ],
            }
        )
        tool_msgs.append({"role": "tool", "tool_call_id": f"tc{idx}", "content": f"tool-{idx} " + "z" * 600})
    msgs1 = msgs1[:-1] + tool_msgs + msgs1[-1:]
    rt1._pinned_index = len(msgs1) - 1
    rt1._maybe_compact(msgs1, turn1, [])

    rows1 = _boundary_rows(db1, conv1)
    micro_rows = [r for r in rows1 if r["kind"] == "microcompact"]
    compact_rows = [r for r in rows1 if r["kind"] == "compact"]
    assert micro_rows and micro_rows[0]["compact_trigger"] == "threshold"
    assert micro_rows[0]["context_window_tokens"] == 10_000
    assert micro_rows[0]["max_context_tokens"] == 3_000
    assert micro_rows[0]["char_cap"] is None
    assert compact_rows and compact_rows[0]["compact_trigger"] == "threshold"
    assert compact_rows[0]["context_window_tokens"] == 10_000
    assert compact_rows[0]["max_context_tokens"] == 3_000
    assert compact_rows[0]["char_cap"] is None
    ev1 = [p for s, p in wrap1.events if s == "context_compacted"]
    assert ev1 and ev1[0]["trigger"] == "threshold"
    assert ev1[0]["context_window_tokens"] == 10_000
    assert ev1[0]["max_context_tokens"] == 3_000
    assert ev1[0]["char_cap"] is None
    assert ev1[0]["provider"] == turn1["provider"] and ev1[0]["model_id"] == turn1["model_id"]

    # 2) char_cap (via NativeTurnRunner._compact_prior_history: prior_chars > char_cap, estimate < trigger)
    db2 = _db_store()
    conv2, turn2 = _seed_conversation(db2, "cap", turns=8, payload_chars=2_500)
    wrap2 = _TelemetryStore(db2, turn2)
    caps_provider = SimpleNamespace(
        stream=Summarizer().stream,
        adapter=SimpleNamespace(capabilities=SimpleNamespace(max_user_message_bytes=30_000, history_in_system_prompt=False)),
    )
    rt2 = AgenticTurnRuntime(
        store=wrap2,
        provider=caps_provider,
        context_reporting=True,
        limits=AgenticLimits(max_context_tokens=200_000, context_window_tokens=250_000),
    )
    msgs2 = list(db2.history_for_turn(turn2))
    rt2._pinned_index = len(msgs2) - 1
    runner2 = NativeTurnRunner(
        rt2, caps_provider, turn2, turn_id=str(turn2["turn_id"]), messages=msgs2, deadline=datetime.now(UTC) + timedelta(minutes=5)
    )
    expected_cap2 = runner2._prior_history_char_cap()
    assert expected_cap2 is not None
    assert runner2._compact_prior_history([]) is True
    rows2 = _boundary_rows(db2, conv2)
    assert rows2 and rows2[-1]["compact_trigger"] == "char_cap"
    assert rows2[-1]["context_window_tokens"] == 250_000
    assert rows2[-1]["max_context_tokens"] == 200_000
    assert rows2[-1]["char_cap"] == expected_cap2
    ev2 = [p for s, p in wrap2.events if s == "context_compacted"]
    assert ev2 and ev2[-1]["trigger"] == "char_cap" and ev2[-1]["char_cap"] == expected_cap2

    # 3) pre85 (via NativeTurnRunner._build_initial_user_content)
    db3 = _db_store()
    conv3, turn3 = _seed_conversation(db3, "pre", turns=8, payload_chars=1_200)
    wrap3 = _TelemetryStore(db3, turn3)
    provider3 = SimpleNamespace(
        stream=Summarizer().stream,
        adapter=SimpleNamespace(capabilities=SimpleNamespace(max_user_message_bytes=None, history_in_system_prompt=False)),
    )
    rt3 = AgenticTurnRuntime(
        store=wrap3,
        provider=provider3,
        context_reporting=True,
        autocompact=2_000,
        limits=AgenticLimits(max_context_tokens=6_000, context_window_tokens=8_000),
    )
    msgs3 = list(db3.history_for_turn(turn3))
    rt3._pinned_index = len(msgs3) - 1
    runner3 = NativeTurnRunner(
        rt3, provider3, turn3, turn_id=str(turn3["turn_id"]), messages=msgs3, deadline=datetime.now(UTC) + timedelta(minutes=5)
    )
    runner3._build_initial_user_content([])
    rows3 = _boundary_rows(db3, conv3)
    assert rows3 and rows3[-1]["compact_trigger"] == "pre85"
    assert rows3[-1]["context_window_tokens"] == 8_000
    assert rows3[-1]["max_context_tokens"] == 6_000
    assert rows3[-1]["char_cap"] is None
    ev3 = [p for s, p in wrap3.events if s == "context_compacted"]
    assert ev3 and ev3[-1]["trigger"] == "pre85" and ev3[-1]["context_window_tokens"] == 8_000

    # 4a) overflow via runtime._force_compact (char_cap=None)
    db4a = _db_store()
    conv4a, turn4a = _seed_conversation(db4a, "ovf-rt", turns=8, payload_chars=600)
    wrap4a = _TelemetryStore(db4a, turn4a)
    rt4a = AgenticTurnRuntime(
        store=wrap4a,
        provider=Summarizer(),
        context_reporting=True,
        limits=AgenticLimits(max_context_tokens=16_000, context_window_tokens=32_000),
    )
    msgs4a = list(db4a.history_for_turn(turn4a))
    rt4a._pinned_index = len(msgs4a) - 1
    assert rt4a._force_compact(msgs4a, turn4a, []) is True
    rows4a = _boundary_rows(db4a, conv4a)
    assert rows4a and rows4a[-1]["compact_trigger"] == "overflow"
    assert rows4a[-1]["context_window_tokens"] == 32_000
    assert rows4a[-1]["max_context_tokens"] == 16_000
    assert rows4a[-1]["char_cap"] is None
    ev4a = [p for s, p in wrap4a.events if s == "context_compacted"]
    assert ev4a and ev4a[-1]["trigger"] == "overflow" and ev4a[-1]["char_cap"] is None

    # 4b) overflow via native_turn._recover_context_overflow (with char_cap)
    db4b = _db_store()
    conv4b, turn4b = _seed_conversation(db4b, "ovf-nt", turns=8, payload_chars=600)
    wrap4b = _TelemetryStore(db4b, turn4b)
    provider4b = SimpleNamespace(
        stream=Summarizer().stream,
        adapter=SimpleNamespace(capabilities=SimpleNamespace(max_user_message_bytes=40_000, history_in_system_prompt=False)),
    )
    rt4b = AgenticTurnRuntime(
        store=wrap4b,
        provider=provider4b,
        context_reporting=True,
        limits=AgenticLimits(max_context_tokens=24_000, context_window_tokens=32_000),
    )
    msgs4b = list(db4b.history_for_turn(turn4b))
    rt4b._pinned_index = len(msgs4b) - 1
    runner4b = NativeTurnRunner(
        rt4b, provider4b, turn4b, turn_id=str(turn4b["turn_id"]), messages=msgs4b, deadline=datetime.now(UTC) + timedelta(minutes=5)
    )
    fake_executor = SimpleNamespace(drain=lambda **_: None, handle=None, _in_flight=0)
    real_sink = _RunnerSink(runner4b, fake_executor)  # type: ignore[arg-type]
    assert runner4b._recover_context_overflow(
        RuntimeError("prompt is too long: 35000 tokens > 32000 maximum"),
        fake_executor,  # type: ignore[arg-type]
        real_sink,
        None,
        [],
    ) is True
    rows4b = _boundary_rows(db4b, conv4b)
    expected_cap4b = runner4b._prior_history_char_cap()
    assert rows4b and rows4b[-1]["compact_trigger"] == "overflow"
    assert rows4b[-1]["context_window_tokens"] == 32_000
    assert rows4b[-1]["max_context_tokens"] == 24_000
    assert rows4b[-1]["char_cap"] == expected_cap4b
    ev4b = [p for s, p in wrap4b.events if s == "context_compacted"]
    assert ev4b and ev4b[-1]["trigger"] == "overflow" and ev4b[-1]["char_cap"] == expected_cap4b

    # 5) manual (via /compact turn)
    db5 = _db_store()
    conv5, prev5 = _seed_conversation(db5, "man", turns=4, payload_chars=400)
    db5.finish(prev5)
    cmd5 = _turn(db5, "/compact", "man-cmd", conv5)
    wrap5 = _TelemetryStore(db5, cmd5)
    rt5 = AgenticTurnRuntime(
        store=wrap5,
        provider=Summarizer(),
        compact_request="",
        context_reporting=True,
        limits=AgenticLimits(max_context_tokens=50_000, context_window_tokens=100_000),
    )
    assert rt5.run(str(cmd5["turn_id"])).state == "completed"
    rows5 = _boundary_rows(db5, conv5)
    assert rows5 and rows5[-1]["compact_trigger"] == "manual"
    assert rows5[-1]["context_window_tokens"] == 100_000
    assert rows5[-1]["max_context_tokens"] == 50_000
    assert rows5[-1]["char_cap"] is None
    ev5 = [p for s, p in wrap5.events if s == "context_compacted"]
    assert ev5 and ev5[-1]["trigger"] == "manual" and ev5[-1]["context_window_tokens"] == 100_000

    # 6) cli (via _RunnerSink.on_compacted: records boundary with summary=None, through_sequence=None)
    db6 = _db_store()
    conv6, turn6 = _seed_conversation(db6, "cli", turns=3, payload_chars=300)
    wrap6 = _TelemetryStore(db6, turn6)
    provider6 = SimpleNamespace(
        stream=Summarizer().stream,
        adapter=SimpleNamespace(capabilities=SimpleNamespace(max_user_message_bytes=50_000, history_in_system_prompt=False)),
    )
    rt6 = AgenticTurnRuntime(
        store=wrap6,
        provider=provider6,
        context_reporting=True,
        limits=AgenticLimits(max_context_tokens=180_000, context_window_tokens=200_000),
    )
    msgs6 = list(db6.history_for_turn(turn6))
    runner6 = NativeTurnRunner(
        rt6, provider6, turn6, turn_id=str(turn6["turn_id"]), messages=msgs6, deadline=datetime.now(UTC) + timedelta(minutes=5)
    )
    sink6 = _RunnerSink(runner6, SimpleNamespace(_in_flight=0, handle=None))  # type: ignore[arg-type]
    sink6.on_compacted()
    rows6 = _boundary_rows(db6, conv6)
    expected_cap6 = runner6._prior_history_char_cap()
    assert rows6 and rows6[-1]["compact_trigger"] == "cli"
    assert rows6[-1]["summary"] is None
    assert rows6[-1]["through_sequence"] is None
    assert rows6[-1]["post_tokens"] is None
    assert rows6[-1]["pre_tokens"] > 0
    assert rows6[-1]["context_window_tokens"] == 200_000
    assert rows6[-1]["max_context_tokens"] == 180_000
    assert rows6[-1]["char_cap"] == expected_cap6
    # Verify summary=None/through_sequence=None does NOT interfere with history_for_turn reconstruction
    history6 = db6.history_for_turn(turn6)
    assert any("cli-user-1" in str(m.get("content") or "") for m in history6)
    ev6 = [p for s, p in wrap6.events if s == "context_compacted"]
    assert ev6 and ev6[-1]["trigger"] == "cli"
    assert ev6[-1]["context_window_tokens"] == 200_000
    assert ev6[-1]["max_context_tokens"] == 180_000
    assert ev6[-1]["char_cap"] == expected_cap6
