"""Tests for fast_json (orjson), SQLite engine pool_pre_ping=False, HMAC cursors, and CLI streams (R-17)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import sqlite3
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum, StrEnum
from pathlib import Path
from types import MappingProxyType
from uuid import UUID, uuid4

import orjson
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import JSON, Column, Integer, MetaData, Table, event, insert, select

from agentos import fast_json
from agentos.api.events import CursorError, StreamBinding
from agentos.api.gateway import json_dumps as gateway_json_dumps
from agentos.api.security import AuthenticatedPrincipal
from agentos.conversations.btw import BtwEvent, format_sse_event
from agentos.fast_json import OrinORJSONResponse
from agentos.persistence.postgres.agentic_activity import (
    ActivityCursorError,
    PostgresAgenticActivityStore,
)
from agentos.persistence.postgres.event_stream import PostgresClientEventStream
from agentos.persistence.sqlite import create_local_engine, sqlite_url
from agentos.providers.antigravity_cli.stream import AntigravityStreamTranslator
from agentos.providers.claude_cli.stream import StreamJsonParser
from agentos.providers.codex_cli.stream import CodexJsonlTranslator


class _SampleEnum(Enum):
    ALPHA = "alpha"
    COUNT = 7


class _SampleStrEnum(StrEnum):
    READY = "ready"


def test_local_sqlite_engine_disables_pool_pre_ping_and_uses_orjson(tmp_path: Path) -> None:
    # In-memory engine checks
    mem_engine = create_local_engine("sqlite+pysqlite:///:memory:")
    try:
        assert mem_engine.pool._pre_ping is False  # type: ignore[attr-defined]
        assert mem_engine.dialect._json_serializer is fast_json.dumps_str  # type: ignore[attr-defined]
        assert mem_engine.dialect._json_deserializer is fast_json.loads  # type: ignore[attr-defined]
    finally:
        mem_engine.dispose()

    # File-backed engine checks with real pool checkouts and trace verification
    db_path = tmp_path / "local.db"
    engine = create_local_engine(sqlite_url(db_path))
    try:
        assert engine.pool._pre_ping is False  # type: ignore[attr-defined]
        assert engine.dialect._json_serializer is fast_json.dumps_str  # type: ignore[attr-defined]
        assert engine.dialect._json_deserializer is fast_json.loads  # type: ignore[attr-defined]

        metadata = MetaData()
        items = Table(
            "items",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("payload", JSON, nullable=False),
        )
        metadata.create_all(engine)

        original = {
            "texto": "ação, coração, verificação — café pt-BR",
            "contagem": 42,
            "itens": [1, 2, {"aninhado": True, "nulo": None}],
            "decimal": Decimal("1234567890.123456789"),
        }
        with engine.begin() as conn:
            conn.execute(insert(items).values(id=1, payload=original))

        # Dispose connections created during setup so trace callback attaches to fresh pooled connections
        engine.dispose()

        traced_sql: list[str] = []
        cursor_sql: list[str] = []

        @event.listens_for(engine, "connect")
        def _attach_trace(dbapi_conn, _record) -> None:
            dbapi_conn.set_trace_callback(traced_sql.append)

        @event.listens_for(engine, "before_cursor_execute")
        def _record_cursor(_conn, _cursor, statement, _params, _ctx, _execmany) -> None:
            cursor_sql.append(statement)

        for _ in range(10):
            with engine.connect() as conn:
                loaded = conn.execute(select(items.c.payload).where(items.c.id == 1)).scalar_one()

        assert loaded == {
            "texto": "ação, coração, verificação — café pt-BR",
            "contagem": 42,
            "itens": [1, 2, {"aninhado": True, "nulo": None}],
            "decimal": "1234567890.123456789",
        }
        assert not any(sql.strip().upper() == "SELECT 1" for sql in traced_sql)
        assert not any(sql.strip().upper() == "SELECT 1" for sql in cursor_sql)
    finally:
        engine.dispose()


def test_fast_json_roundtrip_and_orjson_response() -> None:
    uid = UUID("12345678-1234-5678-1234-567812345678")
    now = datetime(2026, 12, 1, 10, 30, 45, tzinfo=UTC)
    sample = {
        "dt": now,
        "day": date(2026, 12, 1),
        "clock": time(10, 30, 45),
        "uuid": uid,
        "path": Path("/tmp/orin/arquivo.txt"),
        "decimal": Decimal("98765432109876543210.000000000123456789"),
        "enum": _SampleEnum.ALPHA,
        "enum_int": _SampleEnum.COUNT,
        "str_enum": _SampleStrEnum.READY,
        "set_val": {"único"},
        "frozenset_val": frozenset({"imutável"}),
        "proxy": MappingProxyType({"k": "v"}),
        "int_keys": {1: "um", 2: "dois"},
        "pt_br": "café com acentuação: ação, coração, órgão",
    }

    raw_bytes = fast_json.dumps_bytes(sample)
    raw_str = fast_json.dumps_str(sample)
    assert raw_bytes.decode("utf-8") == raw_str
    # Must preserve UTF-8 directly without ASCII escaping
    assert "café com acentuação" in raw_str
    assert "\\u00e9" not in raw_str

    decoded = fast_json.loads(raw_bytes)
    assert decoded["uuid"] == str(uid)
    assert decoded["path"] == str(Path("/tmp/orin/arquivo.txt"))
    assert decoded["decimal"] == "98765432109876543210.000000000123456789"
    assert decoded["enum"] == "alpha"
    assert decoded["enum_int"] == 7
    assert decoded["str_enum"] == "ready"
    assert decoded["set_val"] == ["único"]
    assert decoded["frozenset_val"] == ["imutável"]
    assert decoded["proxy"] == {"k": "v"}
    assert decoded["int_keys"] == {"1": "um", "2": "dois"}
    assert decoded["pt_br"] == "café com acentuação: ação, coração, órgão"
    assert datetime.fromisoformat(decoded["dt"]) == now

    # sort_keys option
    assert fast_json.dumps_str({"b": 1, "a": 2}, sort_keys=True) == '{"a":2,"b":1}'

    # OrinORJSONResponse
    resp = OrinORJSONResponse(sample)
    assert resp.media_type == "application/json"
    assert resp.body == raw_bytes
    assert fast_json.loads(resp.body) == decoded

    # SSE helpers delegate to fast_json
    assert gateway_json_dumps({"msg": "olá", "dec": Decimal("1.50")}) == '{"msg":"olá","dec":"1.50"}'
    sse = format_sse_event(BtwEvent(event="delta", data={"text": "ação", "n": Decimal("2.05")}))
    assert sse == 'event: delta\ndata: {"text":"ação","n":"2.05"}\n\n'

    # Compatibility with except json.JSONDecodeError
    assert issubclass(orjson.JSONDecodeError, json.JSONDecodeError)
    assert issubclass(orjson.JSONDecodeError, ValueError)
    with pytest.raises(json.JSONDecodeError):
        fast_json.loads("{invalid json")


def test_cursor_hmac_encode_remains_canonical_ascii() -> None:
    engine = create_local_engine("sqlite+pysqlite:///:memory:")
    try:
        # 1. PostgresAgenticActivityStore cursor
        secret = b"test-activity-secret"
        activity_store = PostgresAgenticActivityStore(engine, cursor_secret=secret)
        user_id = "usuário-1"
        conv_id = "conv_ação_123"
        position = 42

        cursor = activity_store._encode_cursor(user_id, conv_id, position)
        expected_body = json.dumps(
            {"v": 1, "u": user_id, "c": conv_id, "p": position},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        expected_sig = hmac.new(secret, expected_body, hashlib.sha256).digest()
        expected_cursor = "a." + base64.urlsafe_b64encode(expected_body + b"." + expected_sig).decode().rstrip("=")
        assert cursor == expected_cursor
        # Canonical ASCII escapes non-ASCII characters identically to stdlib json.dumps default ensure_ascii=True
        assert b"\\u" in expected_body
        assert activity_store._decode_cursor(cursor, user_id, conv_id) == position

        with pytest.raises(ActivityCursorError):
            activity_store._decode_cursor(cursor + "tampered", user_id, conv_id)

        # 2. PostgresClientEventStream cursor
        signing_key = b"test-stream-signing-key"
        stream = PostgresClientEventStream(engine, signing_key=signing_key)
        principal = AuthenticatedPrincipal(
            user_id="usuário-stream",
            credential_ref="cred_1",
            scopes=frozenset({"events.read"}),
        )
        binding = StreamBinding(
            stream_id=f"stream_{uuid4().hex}",
            user_id=principal.user_id,
            credential_ref=principal.credential_ref,
            execution_ids=("exec_1",),
            digest="digest_abc",
            epoch=1,
        )
        positions = {"outbox": 10, "multi_agent": 3, "tool_activity": 7}
        stream_cursor = stream._cursor(principal, binding, positions)

        expected_payload = json.dumps(
            {"u": principal.user_id, "d": binding.digest, "p": positions},
            separators=(",", ":"),
            sort_keys=True,
        ).encode()
        expected_encoded = base64.urlsafe_b64encode(expected_payload).decode().rstrip("=")
        expected_stream_sig = hmac.new(signing_key, expected_encoded.encode(), hashlib.sha256).hexdigest()
        assert stream_cursor == f"c.{expected_encoded}.{expected_stream_sig}"
        assert stream._parse_cursor(principal, binding, stream_cursor) == positions

        with pytest.raises(CursorError):
            stream._parse_cursor(principal, binding, stream_cursor[:-1] + ("0" if stream_cursor[-1] != "0" else "1"))
    finally:
        engine.dispose()


def test_stream_parsers_work_with_orjson() -> None:
    claude = StreamJsonParser()
    assert claude.feed_line("{not valid json") == []
    events = claude.feed_line(
        '{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"olá mundo"}}}'
    )
    assert any(ev.text == "olá mundo" for ev in events)

    agy = AntigravityStreamTranslator()
    assert agy.feed_line("{malformed") == []
    agy_events = agy.feed_line('{"event":"init","conversation_id":"c1","init":{"model":"gemini-test"}}')
    assert len(agy_events) == 1

    codex = CodexJsonlTranslator()
    assert codex.feed_line("not-json-at-all") == []
    codex_events = codex.feed_line('{"type":"thread.started","thread_id":"thr_1"}')
    assert len(codex_events) == 1

    # Escaped lone surrogate accepted by stdlib json.loads must NOT be silently dropped by NDJSON parsers
    surrogate_claude_line = (
        '{"type":"stream_event","event":{"type":"content_block_delta","index":0,'
        '"delta":{"type":"text_delta","text":"prefix \\ud83d suffix"}}}'
    )
    surrogate_events = claude.feed_line(surrogate_claude_line)
    assert any(ev.text == "prefix \ud83d suffix" for ev in surrogate_events)

    surrogate_codex_line = '{"type":"thread.started","thread_id":"thr_\\ud800_1"}'
    assert len(codex.feed_line(surrogate_codex_line)) == 1

    surrogate_agy_line = '{"event":"init","conversation_id":"c_\\ud800","init":{"model":"gemini-test"}}'
    assert len(agy.feed_line(surrogate_agy_line)) == 1


class _FloatSubclass(float):
    pass


class _IntSubclass(int):
    pass


def _stdlib_equiv_default(obj: object) -> object:
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (datetime, date, time)):
        return obj.isoformat()
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    return str(obj)


@pytest.mark.parametrize(
    ("label", "value"),
    [
        ("bigint_2_64", {"v": 2**64}),
        ("bigint_2_64_plus_1", {"v": 2**64 + 1}),
        ("bigint_neg_below_i64", {"v": -(2**63) - 1}),
        ("bigint_1e30", {"v": 10**30}),
        ("bigint_neg_1e30", {"v": -(10**30)}),
        ("lone_surrogate_high", {"v": "a\ud800b"}),
        ("lone_surrogate_low", {"v": "x\udfffy"}),
        ("time_aware_utc", {"v": time(12, 30, 0, tzinfo=UTC)}),
        ("float_subclass", {"v": _FloatSubclass(1.5)}),
        ("int_subclass", {"v": _IntSubclass(42)}),
        ("int_subclass_bigint", {"v": _IntSubclass(2**65)}),
        ("decimal", {"v": Decimal("123.456789")}),
        ("uuid", {"v": UUID("12345678-1234-5678-1234-567812345678")}),
        ("enum_str", {"v": _SampleEnum.ALPHA}),
        ("enum_int", {"v": _SampleEnum.COUNT}),
        ("strenum", {"v": _SampleStrEnum.READY}),
        ("set_single", {"v": {"only"}}),
    ],
)
def test_fast_json_dumps_and_loads_match_stdlib_table(label: str, value: dict[str, object]) -> None:
    std_str = json.dumps(value, default=_stdlib_equiv_default, separators=(",", ":"))
    std_decoded = json.loads(std_str)

    fast_bytes = fast_json.dumps_bytes(value)
    fast_str = fast_json.dumps_str(value)
    assert fast_bytes.decode("utf-8") == fast_str

    for raw in (fast_str, fast_bytes, bytearray(fast_bytes), memoryview(fast_bytes)):
        decoded = fast_json.loads(raw)
        assert decoded == std_decoded, label
        assert type(decoded["v"]) is type(std_decoded["v"]), label


def test_fast_json_numpy_float64_and_non_finite_floats() -> None:
    np = pytest.importorskip("numpy")
    payload = {"v": np.float64(1.5), "arr": [np.float64(-0.25)]}
    encoded = fast_json.dumps_str(payload)
    decoded = fast_json.loads(encoded)
    assert decoded == {"v": 1.5, "arr": [-0.25]}
    assert type(decoded["v"]) is float
    assert type(decoded["arr"][0]) is float

    # Non-finite floats never raise on dumps_bytes/dumps_str and round-trip on loads
    for bad_float in (float("nan"), float("inf"), float("-inf")):
        out = fast_json.dumps_str({"v": bad_float})
        assert fast_json.loads(out) == {"v": None}

    # Stdlib non-finite JSON tokens remain readable by fast_json.loads across all input types
    raw_non_finite = '{"nan":NaN,"inf":Infinity,"ninf":-Infinity}'
    for inp in (
        raw_non_finite,
        raw_non_finite.encode("utf-8"),
        bytearray(raw_non_finite.encode("utf-8")),
        memoryview(raw_non_finite.encode("utf-8")),
    ):
        parsed = fast_json.loads(inp)
        assert math.isnan(parsed["nan"])
        assert math.isinf(parsed["inf"]) and parsed["inf"] > 0
        assert math.isinf(parsed["ninf"]) and parsed["ninf"] < 0


def test_orin_orjson_response_handles_edge_types_without_http_500() -> None:
    app = FastAPI(default_response_class=OrinORJSONResponse)

    @app.get("/bigint")
    def _bigint():
        return OrinORJSONResponse({"id": 2**64, "neg": -(2**63) - 1})

    @app.get("/surrogate")
    def _surrogate():
        return {"text": "a\ud800b"}

    @app.get("/aware-time")
    def _aware_time():
        return {"t": time(12, 30, 0, tzinfo=UTC)}

    @app.get("/float-sub")
    def _float_sub():
        return {"v": _FloatSubclass(3.25)}

    client = TestClient(app, raise_server_exceptions=False)

    r1 = client.get("/bigint")
    assert r1.status_code == 200
    assert fast_json.loads(r1.content) == {"id": 2**64, "neg": -(2**63) - 1}

    r2 = client.get("/surrogate")
    assert r2.status_code == 200
    assert fast_json.loads(r2.content) == {"text": "a\ud800b"}

    r3 = client.get("/aware-time")
    assert r3.status_code == 200
    assert fast_json.loads(r3.content) == {"t": "12:30:00+00:00"}

    r4 = client.get("/float-sub")
    assert r4.status_code == 200
    decoded_r4 = fast_json.loads(r4.content)
    assert decoded_r4 == {"v": 3.25} and type(decoded_r4["v"]) is float


def test_legacy_sqlite_json_rows_with_nan_bigints_and_surrogates(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_orin.db"
    con = sqlite3.connect(db_path)
    try:
        con.execute("CREATE TABLE legacy_items (id INTEGER PRIMARY KEY, payload JSON NOT NULL)")
        con.execute(
            "INSERT INTO legacy_items VALUES (1, ?)",
            (json.dumps({"score": float("nan"), "hi": float("inf"), "lo": float("-inf")}),),
        )
        con.execute(
            "INSERT INTO legacy_items VALUES (2, ?)",
            (json.dumps({"pos": 2**64 + 1, "neg": -(2**63) - 1, "huge": 10**30}),),
        )
        con.execute(
            "INSERT INTO legacy_items VALUES (3, ?)",
            (json.dumps({"text": "a\ud800b", "pair_broken": "\udfff"}),),
        )
        con.commit()
    finally:
        con.close()

    engine = create_local_engine(sqlite_url(db_path))
    try:
        meta = MetaData()
        tbl = Table(
            "legacy_items",
            meta,
            Column("id", Integer, primary_key=True),
            Column("payload", JSON, nullable=False),
        )
        with engine.connect() as conn:
            row1 = conn.execute(select(tbl.c.payload).where(tbl.c.id == 1)).scalar_one()
            assert math.isnan(row1["score"])
            assert math.isinf(row1["hi"]) and row1["hi"] > 0
            assert math.isinf(row1["lo"]) and row1["lo"] < 0

            row2 = conn.execute(select(tbl.c.payload).where(tbl.c.id == 2)).scalar_one()
            assert row2 == {"pos": 2**64 + 1, "neg": -(2**63) - 1, "huge": 10**30}
            assert type(row2["pos"]) is int
            assert type(row2["neg"]) is int
            assert type(row2["huge"]) is int

            row3 = conn.execute(select(tbl.c.payload).where(tbl.c.id == 3)).scalar_one()
            assert row3 == {"text": "a\ud800b", "pair_broken": "\udfff"}

        # Writing back those values through create_local_engine also succeeds without error
        with engine.begin() as conn:
            conn.execute(
                insert(tbl).values(
                    id=4,
                    payload={"big": 2**64 + 7, "sur": "x\ud800y", "t": time(9, 15, tzinfo=UTC)},
                )
            )
        with engine.connect() as conn:
            row4 = conn.execute(select(tbl.c.payload).where(tbl.c.id == 4)).scalar_one()
            assert row4 == {"big": 2**64 + 7, "sur": "x\ud800y", "t": "09:15:00+00:00"}
            assert type(row4["big"]) is int
    finally:
        engine.dispose()


def test_fast_json_fallback_consistent_nan_and_dataclass() -> None:
    import dataclasses

    @dataclasses.dataclass
    class _Item:
        name: str
        score: float
        _secret: str = "hidden"

    def _reject_nonstandard_constant(token: str) -> None:
        raise ValueError(f"Non-RFC8259 JSON token emitted: {token}")

    fast_payload = {"item": _Item("ok", float("nan")), "inf": float("inf"), "ninf": float("-inf")}
    fallback_big = {"item": _Item("big", float("nan")), "inf": float("inf"), "ninf": float("-inf"), "big": 2**65}
    fallback_sur = {"item": _Item("sur", float("nan")), "inf": float("inf"), "s": "a\ud800b"}

    for payload in (fast_payload, fallback_big, fallback_sur):
        raw = fast_json.dumps_str(payload)
        parsed = json.loads(raw, parse_constant=_reject_nonstandard_constant)
        assert parsed["item"] == {"name": payload["item"].name, "score": None}
        assert parsed["inf"] is None

    app = FastAPI(default_response_class=OrinORJSONResponse)

    @app.get("/mixed")
    def _mixed():
        return OrinORJSONResponse(fallback_big)

    @app.get("/mixed-dict")
    def _mixed_dict():
        return {"v": float("nan"), "inf": float("inf"), "big": 2**65}

    client = TestClient(app)
    resp = client.get("/mixed")
    assert resp.status_code == 200
    parsed_resp = json.loads(resp.text, parse_constant=_reject_nonstandard_constant)
    assert parsed_resp == {"item": {"name": "big", "score": None}, "inf": None, "ninf": None, "big": 2**65}

    resp2 = client.get("/mixed-dict")
    assert resp2.status_code == 200
    assert json.loads(resp2.text, parse_constant=_reject_nonstandard_constant) == {
        "v": None,
        "inf": None,
        "big": 2**65,
    }

    # Circular references must still raise ValueError rather than looping infinitely
    cyc: dict[str, object] = {}
    cyc["self"] = cyc
    with pytest.raises(ValueError, match="Circular"):
        fast_json.dumps_bytes(cyc)
