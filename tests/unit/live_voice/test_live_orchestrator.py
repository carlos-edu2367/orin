from __future__ import annotations

import asyncio
import base64
import json
import struct
import threading
import time
from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentos.live_voice.orchestrator import (
    BINARY_TTS_HEADER_SIZE,
    BINARY_TTS_MAGIC,
    LiveSessionOrchestrator,
    LiveState,
    decode_binary_tts_frame,
    encode_binary_tts_frame,
)
from agentos.live_voice.session import LiveVoiceSession, register_live_voice_routes


# ===========================================================================
# Helpers & Test Doubles
# ===========================================================================


@dataclass
class _FakeReceipt:
    turn_id: str


class _FakeChatApplication:
    """Thread-safe mock of ChatApplication for full-duplex WebSocket tests."""

    def __init__(self, *, initial_cursor: str = "cursor-0") -> None:
        self._lock = threading.Lock()
        self.initial_cursor = initial_cursor
        self.sent_calls: list[dict[str, Any]] = []
        self.cancel_calls: list[tuple[str, str]] = []
        self._events_by_turn: dict[str, list[dict[str, Any]]] = {}
        self._turn_counter = 0
        self._hold_turn_events: dict[str, threading.Event] = {}
        self.on_send: Any = None

    def get(
        self,
        conversation_id: str,
        user_id: str,
        *,
        message_limit: int | None = None,
        activity_limit: int = 600,
    ) -> dict[str, object]:
        return {
            "conversation_id": conversation_id,
            "user_id": user_id,
            "activity_cursor": self.initial_cursor,
        }

    def send(
        self,
        *,
        user_id: str,
        conversation_id: str,
        message: str,
        idempotency_key: str,
        live_mode: bool = False,
        **kwargs: Any,
    ) -> _FakeReceipt:
        with self._lock:
            self._turn_counter += 1
            turn_id = f"turn-{self._turn_counter}"
            self.sent_calls.append(
                {
                    "user_id": user_id,
                    "conversation_id": conversation_id,
                    "message": message,
                    "idempotency_key": idempotency_key,
                    "live_mode": live_mode,
                    "kwargs": kwargs,
                    "turn_id": turn_id,
                }
            )
            self._events_by_turn.setdefault(turn_id, [])
        if callable(self.on_send):
            self.on_send(turn_id, message)
        return _FakeReceipt(turn_id=turn_id)

    def push_event(self, turn_id: str, event: dict[str, Any]) -> None:
        with self._lock:
            self._events_by_turn.setdefault(turn_id, []).append(event)

    def events(
        self,
        conversation_id: str,
        user_id: str,
        after: int | str,
    ) -> tuple[list[dict[str, Any]], int | str]:
        with self._lock:
            idx = 0
            if isinstance(after, int):
                idx = after
            elif isinstance(after, str) and after.startswith("idx:"):
                idx = int(after.split(":", 1)[1])
            flat: list[dict[str, Any]] = []
            for tid, evs in self._events_by_turn.items():
                for pos, ev in enumerate(evs):
                    item = dict(ev)
                    item.setdefault("turn_id", tid)
                    item.setdefault("event_id", f"{tid}-{pos}")
                    flat.append(item)
            batch = flat[idx:]
            next_cursor = f"idx:{len(flat)}"
            return batch, next_cursor

    def cancel(self, conversation_id: str, user_id: str, *, keep_subagents: bool = False) -> dict[str, Any]:
        with self._lock:
            self.cancel_calls.append((conversation_id, user_id))
        return {"cancelled": True}


class _FakeServices:
    def __init__(self, chat_app: _FakeChatApplication) -> None:
        self.conversation_application = chat_app


class _FakeLibraRuntime:
    """Fake LocalEngineRuntime for deterministic Cohere STT + Libra-TTS streaming."""

    def __init__(
        self,
        *,
        stt_text: str = "Qual o resumo de hoje?",
        pcm_sample_rate: int = 24000,
        stream_delay_s: float = 0.0,
        chunks_per_clause: int = 1,
    ) -> None:
        self.stt_text = stt_text
        self.pcm_sample_rate = pcm_sample_rate
        self.stream_delay_s = stream_delay_s
        self.chunks_per_clause = chunks_per_clause
        self.libra_requests: list[dict[str, Any]] = []
        self.cohere_requests: list[dict[str, Any]] = []
        self.cancel_calls: list[dict[str, Any]] = []
        self._cancel_event = threading.Event()
        self.first_chunk_emitted = threading.Event()

    def is_installed(self, engine: str) -> bool:
        return engine in {"libra_tts", "cohere_stt"}

    def transcribe_cohere(self, pcm_bytes: bytes = b"", **kwargs: Any) -> dict[str, Any]:
        self.cohere_requests.append({"pcm_len": len(pcm_bytes), **kwargs})
        return {"text": self.stt_text, "language": "pt"}

    def synthesize_libra(self, text: str, **kwargs: Any) -> dict[str, Any]:
        self.libra_requests.append({"text": text, **kwargs})
        n_samples = int(self.pcm_sample_rate * 0.25)
        pcm = (np.ones(n_samples, dtype=np.int16) * 1200).tobytes()
        return {
            "pcm_base64": base64.b64encode(pcm).decode("ascii"),
            "sample_rate": self.pcm_sample_rate,
        }

    def synthesize_libra_stream(self, text: str, **kwargs: Any):
        self.libra_requests.append({"text": text, **kwargs})
        self._cancel_event.clear()
        n_samples = int(self.pcm_sample_rate * 0.25)  # 250ms PCM16 mono
        pcm = (np.ones(n_samples, dtype=np.int16) * 1200).tobytes()
        for idx in range(self.chunks_per_clause):
            if self._cancel_event.is_set():
                break
            yield {
                "event": "chunk",
                "pcm_base64": base64.b64encode(pcm).decode("ascii"),
                "sample_rate": self.pcm_sample_rate,
                "utterance_text": text,
                "chunk_index": idx,
            }
            self.first_chunk_emitted.set()
            if self.stream_delay_s > 0:
                self._cancel_event.wait(self.stream_delay_s)

    def cancel_engine(self, engine: str, epoch: int, *, session_key: str | None = None) -> None:
        self.cancel_calls.append(
            {"engine": engine, "epoch": epoch, "session_key": session_key}
        )
        self._cancel_event.set()


def _make_voice_pcm(duration_ms: int = 32, amplitude: int = 12000, sample_rate: int = 16000) -> bytes:
    n_samples = max(1, int(sample_rate * duration_ms / 1000))
    t = np.arange(n_samples, dtype=np.float32) / sample_rate
    wave = (np.sin(2 * np.pi * 440.0 * t) * amplitude).astype(np.int16)
    return wave.tobytes()


def _recv_until(
    ws: Any,
    predicate: Any,
    *,
    max_messages: int = 60,
) -> list[tuple[str, Any]]:
    """Receive WS JSON and binary frames until predicate(collected) returns True."""
    collected: list[tuple[str, Any]] = []
    for _ in range(max_messages):
        raw = ws.receive()
        if raw.get("text") is not None:
            collected.append(("json", json.loads(raw["text"])))
        elif raw.get("bytes") is not None:
            collected.append(("bytes", raw["bytes"]))
        else:
            break
        if predicate(collected):
            break
    return collected


# ===========================================================================
# 1. Binary TTS Frame Encode / Decode
# ===========================================================================


def test_binary_tts_frame_round_trip_and_header_layout() -> None:
    pcm = struct.pack("<8h", -1000, -500, 0, 500, 1000, 1500, -1500, 42)
    encoded = encode_binary_tts_frame(pcm, epoch=7, chunk_seq=19, sample_rate=24000)

    assert len(encoded) == BINARY_TTS_HEADER_SIZE + len(pcm)
    assert BINARY_TTS_HEADER_SIZE == 16
    assert encoded[:4] == BINARY_TTS_MAGIC == b"ORIN"
    magic, epoch, seq, sr = struct.unpack("<4sIII", encoded[:16])
    assert (magic, epoch, seq, sr) == (b"ORIN", 7, 19, 24000)

    decoded = decode_binary_tts_frame(encoded)
    assert decoded.epoch == 7
    assert decoded.chunk_seq == 19
    assert decoded.sample_rate == 24000
    assert decoded.pcm_bytes == pcm


def test_binary_tts_frame_rejects_invalid_magic_and_short_frames() -> None:
    bad_magic = struct.pack("<4sIII", b"NOPE", 1, 0, 24000) + b"\x00\x00"
    with pytest.raises(ValueError, match="magic"):
        decode_binary_tts_frame(bad_magic)

    with pytest.raises(ValueError, match="too short"):
        decode_binary_tts_frame(b"ORIN\x01\x00")

    with pytest.raises(ValueError, match="epoch"):
        encode_binary_tts_frame(b"\x00\x00", epoch=-1, chunk_seq=0, sample_rate=24000)

    with pytest.raises(ValueError, match="sample_rate"):
        encode_binary_tts_frame(b"\x00\x00", epoch=1, chunk_seq=0, sample_rate=0)


# ===========================================================================
# 2. Full FSM: Audio -> STT -> ChatApplication -> Normalization -> Binary 24kHz TTS
# ===========================================================================


def test_server_orchestration_full_turn_binary_tts_and_fsm_transitions() -> None:
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime(stt_text="Qual foi o faturamento de ontem?")

    def _on_send(turn_id: str, message: str) -> None:
        chat.push_event(
            turn_id,
            {
                "event_type": "tool.started",
                "payload": {"tool_name": "query_sales", "label": "Consultando vendas"},
            },
        )
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {
                    "clean_text": "O total deu R$ 150 em 02/10.",
                    "tts_text": "O total deu R$ 150 em 02/10.",
                    "raw_tts_text": "O total deu R$ 150 em 02/10.",
                },
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=_FakeServices(chat),
        runtime=runtime,  # type: ignore[arg-type]
    )
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-1/live") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "session.ready"

        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "stt_provider": "cohere_local",
                "tts_provider": "libra_local",
                "voice_id": "sofia",
                "tts_style": "warm",
                "language": "pt",
            }
        )
        cfg = ws.receive_json()
        assert cfg["type"] == "config.updated"
        assert cfg["orchestration"] == "server"
        assert cfg["binary_tts"] is True
        assert cfg["state"] == LiveState.LISTENING.value

        init_state = ws.receive_json()
        assert init_state == {
            "type": "session.state",
            "state": "listening",
            "epoch": 1,
            "turn_id": None,
        }

        # Send inline PCM + audio_speech_end
        pcm = _make_voice_pcm(duration_ms=200)
        ws.send_json(
            {
                "type": "audio_speech_end",
                "pcm_base64": base64.b64encode(pcm).decode("ascii"),
                "sample_rate": 16000,
                "silence_ms": 500,
            }
        )

        frames = _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "turn.completed"
                for k, v in items
            ),
        )

        # C1: after turn.completed with spoken audio, FSM remains in SPEAKING until playback_idle
        pre_idle_states = [v["state"] for k, v in frames if k == "json" and v.get("type") == "session.state"]
        assert pre_idle_states == ["processing_stt", "thinking", "speaking"]

        ws.send_json({"type": "playback_idle", "epoch": 1})
        idle_ev = ws.receive_json()
        assert idle_ev == {
            "type": "session.state",
            "state": "listening",
            "epoch": 1,
            "turn_id": None,
        }
        frames.append(("json", idle_ev))

        json_events = [v for k, v in frames if k == "json"]
        bin_frames = [v for k, v in frames if k == "bytes"]

        # Verify ChatApplication.send called with live_mode=True
        assert len(chat.sent_calls) == 1
        assert chat.sent_calls[0]["conversation_id"] == "conv-1"
        assert chat.sent_calls[0]["message"] == "Qual foi o faturamento de ontem?"
        assert chat.sent_calls[0]["live_mode"] is True

        # Verify stt.transcript emitted with orchestrated=True
        transcript_ev = next(e for e in json_events if e["type"] == "stt.transcript")
        assert transcript_ev["text"] == "Qual foi o faturamento de ontem?"
        assert transcript_ev["orchestrated"] is True
        assert transcript_ev["is_end_of_utterance"] is True

        # Verify working status forwarded
        status_ev = next(e for e in json_events if e["type"] == "assistant.status")
        assert status_ev["status"] == "working"
        assert status_ev["label"] == "Consultando vendas"

        # Verify TTS Normalization Gate normalized currency & date before Libra-TTS
        assert len(runtime.libra_requests) == 1
        libra_text = runtime.libra_requests[0]["text"]
        assert "cento e cinquenta reais" in libra_text.lower()
        assert "R$" not in libra_text
        assert "02/10" not in libra_text

        # Verify tts.meta + binary PCM 24 kHz frame
        meta_ev = next(e for e in json_events if e["type"] == "tts.meta")
        assert meta_ev["sample_rate"] == 24000
        assert meta_ev["epoch"] == 1
        assert meta_ev["provider"] == "libra_local"
        assert meta_ev["turn_id"] == "turn-1"
        assert not any(e["type"] == "tts.chunk" for e in json_events)

        assert len(bin_frames) == 1
        decoded = decode_binary_tts_frame(bin_frames[0])
        assert decoded.epoch == 1
        assert decoded.chunk_seq == meta_ev["chunk_seq"]
        assert decoded.sample_rate == 24000
        assert len(decoded.pcm_bytes) == int(24000 * 0.25) * 2

        # Verify FSM state transitions in order and without consecutive duplicates
        states = [e["state"] for e in json_events if e["type"] == "session.state"]
        assert states == ["processing_stt", "thinking", "speaking", "listening"]


# ===========================================================================
# 3. Barge-In: Cancel TTS Worker + Cancel Turn + Receipt Injection on Next Turn
# ===========================================================================


def test_server_orchestration_barge_in_cancels_worker_and_turn_and_injects_receipt() -> None:
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime(stream_delay_s=0.4, chunks_per_clause=3)

    def _on_send(turn_id: str, message: str) -> None:
        if turn_id == "turn-1":
            chat.push_event(
                turn_id,
                {
                    "event_type": "speak.chunk_ready",
                    "payload": {
                        "clean_text": "Primeiro bloco muito longo que sera interrompido no meio pelo usuario.",
                        "tts_text": "Primeiro bloco muito longo que sera interrompido no meio pelo usuario.",
                    },
                },
            )
            # Do NOT push turn.completed yet: turn-1 stays active while speaking!
        else:
            chat.push_event(
                turn_id,
                {
                    "event_type": "speak.chunk_ready",
                    "payload": {"clean_text": "Entendido, indo direto ao ponto."},
                },
            )
            chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=_FakeServices(chat),
        runtime=runtime,  # type: ignore[arg-type]
    )
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-barge/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "tts_provider": "libra_local",
                "stt_provider": "browser",
                "language": "pt",
            }
        )
        ws.receive_json()  # config.updated
        ws.receive_json()  # session.state=listening

        # Start turn 1
        ws.send_json({"type": "user_utterance", "text": "Me explica tudo com detalhes."})
        pre_barge = _recv_until(
            ws,
            lambda items: any(k == "bytes" for k, _ in items),
        )
        meta1 = next(v for k, v in pre_barge if k == "json" and v.get("type") == "tts.meta")

        # Send barge-in mid-speech
        ws.send_json(
            {
                "type": "barge_in",
                "epoch": meta1["epoch"],
                "chunk_seq": meta1["chunk_seq"],
                "played_ms": 120,
            }
        )

        barge_frames = _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "session.state" and v.get("state") == "listening"
                for k, v in items
            ),
        )
        barge_json = [v for k, v in barge_frames if k == "json"]

        assert any(e["type"] == "audio.duck" and e.get("ducked") is True for e in barge_json)
        barge_states = [e["state"] for e in barge_json if e["type"] == "session.state"]
        assert barge_states == ["interrupted", "listening"]
        clear_ev = next(e for e in barge_json if e["type"] == "audio.clear")
        assert clear_ev["previous_epoch"] == 1
        assert clear_ev["new_epoch"] == 2
        assert clear_ev["ignored_stale_epoch"] is False
        assert clear_ev["truncated_text"]
        assert clear_ev["unspoken_text"]
        assert "[SYSTEM_BARGE_IN_RECEIPT]" in clear_ev["system_receipt"]

        # Soft interrupt: the raw barge-in stops the audio but the words decide about the turn.
        assert chat.cancel_calls == []

        # Wait briefly for background cancel_engine task
        deadline = time.monotonic() + 2.0
        while not runtime.cancel_calls and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(c["engine"] == "libra_tts" and c["epoch"] == 1 for c in runtime.cancel_calls)

        # Next user utterance must inject the barge-in receipt into ChatApplication.send,
        # while stt.transcript emitted to the UI stays clean!
        ws.send_json({"type": "user_utterance", "text": "Pode resumir em uma frase?"})
        turn2_frames = _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "turn.completed" and v.get("turn_id") == "turn-2"
                for k, v in items
            ),
        )
        ws.send_json({"type": "playback_idle", "epoch": 2})
        turn2_idle = ws.receive_json()
        assert turn2_idle["type"] == "session.state"
        assert turn2_idle["state"] == "listening"
        turn2_json = [v for k, v in turn2_frames if k == "json"]

        t2_transcript = next(e for e in turn2_json if e["type"] == "stt.transcript")
        assert t2_transcript["text"] == "Pode resumir em uma frase?"
        assert "[SYSTEM_BARGE_IN_RECEIPT]" not in t2_transcript["text"]

        assert len(chat.sent_calls) == 2
        # Real input over a plain answer cancels it (now, once the words are known).
        assert len(chat.cancel_calls) == 1
        assert chat.cancel_calls[0][0] == "conv-barge"
        sent_msg_2 = chat.sent_calls[1]["message"]
        # The barge-in receipt travels as turn metadata, never inside the person's stored message.
        assert sent_msg_2 == "Pode resumir em uma frase?"
        assert "[SYSTEM_BARGE_IN_RECEIPT]" in chat.sent_calls[1]["kwargs"]["voice_interrupt_note"]
        assert chat.sent_calls[1]["kwargs"]["effort"] == "low"

        # Third utterance should NOT re-inject the already consumed receipt
        ws.send_json({"type": "user_utterance", "text": "Obrigado!"})
        _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "turn.completed" and v.get("turn_id") == "turn-3"
                for k, v in items
            ),
        )
        assert len(chat.sent_calls) == 3
        assert "[SYSTEM_BARGE_IN_RECEIPT]" not in chat.sent_calls[2]["message"]


# ===========================================================================
# 4. Server-Side Sustained Voice Barge-In via Binary Audio Stream
# ===========================================================================


def test_server_side_vad_sustained_voice_triggers_barge_in() -> None:
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime(stream_delay_s=0.3, chunks_per_clause=4)

    def _on_send(turn_id: str, message: str) -> None:
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Falando continuamente enquanto o usuario ouve."},
            },
        )

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=_FakeServices(chat),
        runtime=runtime,  # type: ignore[arg-type]
    )
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-vad-barge/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "tts_provider": "libra_local",
                "language": "pt",
            }
        )
        ws.receive_json()  # config.updated
        ws.receive_json()  # session.state=listening

        ws.send_json({"type": "user_utterance", "text": "Comece a leitura."})
        _recv_until(ws, lambda items: any(k == "bytes" for k, _ in items))

        # ~0.8 s of loud speech over Orin: duck at once, then cut the audio (soft interrupt).
        loud_frame = _make_voice_pcm(duration_ms=32, amplitude=22000)
        for _ in range(25):
            ws.send_bytes(loud_frame)

        frames = _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "session.state" and v.get("state") == "user_speaking"
                for k, v in items
            ),
        )
        json_evs = [v for k, v in frames if k == "json"]
        assert any(e["type"] == "audio.duck" for e in json_evs)
        assert any(e["type"] == "audio.clear" for e in json_evs)
        # The agent turn is not cancelled on raw voice: only once the words say so.
        assert chat.cancel_calls == []


# ===========================================================================
# 5. Live Voice / Style Switch Mid-Session Without Reconnecting
# ===========================================================================


def test_live_voice_and_style_switch_applies_immediately_without_reconnect() -> None:
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime()

    def _on_send(turn_id: str, message: str) -> None:
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": f"Resposta para {turn_id}."},
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=_FakeServices(chat),
        runtime=runtime,  # type: ignore[arg-type]
    )
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-voice-switch/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "tts_provider": "libra_local",
                "voice_id": "sofia",
                "tts_style": "warm",
                "tts_pace": "slow",
                "language": "pt",
            }
        )
        ws.receive_json()  # config.updated
        ws.receive_json()  # session.state=listening

        # Turn 1 with sofia / warm / slow
        ws.send_json({"type": "user_utterance", "text": "Primeira pergunta."})
        _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "turn.completed" and v.get("turn_id") == "turn-1"
                for k, v in items
            ),
        )
        assert len(runtime.libra_requests) == 1
        assert runtime.libra_requests[0]["voice"] == "sofia"
        assert runtime.libra_requests[0]["style"] == "warm"
        assert runtime.libra_requests[0]["pace"] == "slow"

        # Switch voice & style live on the SAME WebSocket
        ws.send_json(
            {
                "type": "config",
                "voice_id": "jon",
                "tts_style": "wry",
                "tts_pace": "fast",
            }
        )
        updated_frames = _recv_until(
            ws,
            lambda items: any(k == "json" and v.get("type") == "config.updated" for k, v in items),
        )
        cfg_ev = next(v for k, v in updated_frames if k == "json" and v.get("type") == "config.updated")
        assert cfg_ev["voice_config"]["voice_id"] == "jon"
        assert cfg_ev["voice_config"]["tts_style"] == "wry"
        assert cfg_ev["voice_config"]["tts_pace"] == "fast"
        assert cfg_ev["orchestration"] == "server"
        assert cfg_ev["binary_tts"] is True

        # Turn 2 immediately uses jon / wry / fast
        ws.send_json({"type": "user_utterance", "text": "Segunda pergunta."})
        _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "turn.completed" and v.get("turn_id") == "turn-2"
                for k, v in items
            ),
        )
        assert len(runtime.libra_requests) == 2
        assert runtime.libra_requests[1]["voice"] == "jon"
        assert runtime.libra_requests[1]["style"] == "wry"
        assert runtime.libra_requests[1]["pace"] == "fast"


# ===========================================================================
# 6. tts_provider == "system" in Server Orchestration
# ===========================================================================


def test_server_orchestration_system_tts_emits_tts_system_speak() -> None:
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime()

    def _on_send(turn_id: str, message: str) -> None:
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Tudo pronto por aqui!"},
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=_FakeServices(chat),
        runtime=runtime,  # type: ignore[arg-type]
    )
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-sys-tts/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "tts_provider": "system",
                "stt_provider": "browser",
                "language": "pt",
            }
        )
        cfg = ws.receive_json()
        assert cfg["voice_config"]["tts_provider"] == "system"
        assert cfg["voice_config"]["stt_provider"] == "browser"
        ws.receive_json()  # session.state=listening

        ws.send_json({"type": "user_utterance", "text": "Verifica isso pra mim."})
        frames = _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "turn.completed"
                for k, v in items
            ),
        )
        ws.send_json({"type": "playback_idle", "epoch": 1})
        idle_ev = ws.receive_json()
        assert idle_ev["type"] == "session.state"
        assert idle_ev["state"] == "listening"
        json_evs = [v for k, v in frames if k == "json"]
        bin_frames = [v for k, v in frames if k == "bytes"]

        sys_ev = next(e for e in json_evs if e["type"] == "tts.system_speak")
        assert sys_ev["text"] == "Tudo pronto por aqui!"
        assert sys_ev["epoch"] == 1
        assert sys_ev["turn_id"] == "turn-1"
        assert bin_frames == []
        assert runtime.libra_requests == []


# ===========================================================================
# 7. Fallback assistant.delta Streaming with Expressive Tag Preservation
# ===========================================================================


def test_server_orchestration_parses_assistant_delta_and_preserves_libra_tags() -> None:
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime()

    def _on_send(turn_id: str, message: str) -> None:
        chat.push_event(
            turn_id,
            {
                "event_type": "assistant.delta",
                "payload": {"delta": "<speak>Oi [riso], tudo certo por ai!</speak>"},
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=_FakeServices(chat),
        runtime=runtime,  # type: ignore[arg-type]
    )
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-delta/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "tts_provider": "libra_local",
                "expressive_tags": True,
                "language": "pt",
            }
        )
        ws.receive_json()  # config.updated
        ws.receive_json()  # session.state=listening

        ws.send_json({"type": "user_utterance", "text": "Tudo bem?"})
        _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "turn.completed"
                for k, v in items
            ),
        )
        assert len(runtime.libra_requests) == 1
        assert "<laugh>" in runtime.libra_requests[0]["text"]


# ===========================================================================
# 8. 100% Backwards Compatibility (Mobile / Client-Orchestrated Protocol)
# ===========================================================================


def test_legacy_client_protocol_remains_100_percent_backwards_compatible() -> None:
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime()

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=_FakeServices(chat),
        runtime=runtime,  # type: ignore[arg-type]
    )
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-mobile/live") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "session.ready"
        assert ready["audio_epoch"] == 1

        # Mobile client does NOT set orchestration="server" or binary_tts=true
        ws.send_json({"type": "config", "tts_provider": "local_sidecar", "language": "pt"})
        cfg = ws.receive_json()
        assert cfg["type"] == "config.updated"
        assert cfg["orchestration"] == "client"
        assert cfg["binary_tts"] is False

        # speak_text returns JSON tts.chunk with pcm_base64 (no binary frames, no session.state)
        ws.send_json({"type": "speak_text", "text": "Oi mobile!"})
        chunk = ws.receive_json()
        assert chunk["type"] == "tts.chunk"
        assert chunk["audio_epoch"] == 1
        assert "pcm_base64" in chunk

        # barge_in returns audio.clear directly without audio.duck or ChatApplication.cancel
        ws.send_json({"type": "barge_in", "epoch": 1, "chunk_seq": 0, "played_ms": 50})
        cleared = ws.receive_json()
        assert cleared["type"] == "audio.clear"
        assert cleared["new_epoch"] == 2
        assert chat.cancel_calls == []

        # audio_speech_end returns plain stt.transcript without triggering ChatApplication.send
        ws.send_json(
            {
                "type": "audio_speech_end",
                "transcript_hint": "Mensagem do mobile.",
                "silence_ms": 500,
            }
        )
        tr = ws.receive_json()
        assert tr["type"] == "stt.transcript"
        assert tr["text"] == "Mensagem do mobile."
        assert "orchestrated" not in tr
        assert chat.sent_calls == []


# ===========================================================================
# 9. Red Team Phase 5 Regression Tests (C1, H1, H2, H3, H6/M5, M1-M8, L1/L5/L7)
# ===========================================================================


def _make_silence_pcm(duration_ms: int = 32, sample_rate: int = 16000) -> bytes:
    n_samples = max(1, int(sample_rate * duration_ms / 1000))
    return np.zeros(n_samples, dtype=np.int16).tobytes()


def test_c1_remains_speaking_until_playback_idle_and_watchdog_recovers() -> None:
    """C1: FSM stays in SPEAKING after turn.completed until matching playback_idle,
    and watchdog forces LISTENING if playback_idle never arrives.
    """
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-c1")
        chat = _FakeChatApplication()

        def _on_send(turn_id: str, message: str) -> None:
            chat.push_event(
                turn_id,
                {
                    "event_type": "speak.chunk_ready",
                    "payload": {"clean_text": "Audio pronto para tocar."},
                },
            )
            chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

        chat.on_send = _on_send
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            session.ledger.register_chunk(
                chunk_seq=session.next_chunk_seq,
                clean_text=text,
                duration_ms=50,
                epoch=epoch,
            )
            session.next_chunk_seq += 1
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-c1",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
            playback_idle_watchdog_min_s=0.08,
            playback_idle_watchdog_margin_s=0.02,
        )
        await orch.apply_config({"orchestration": "server", "tts_provider": "libra_local"})

        # Part A: stays in SPEAKING until matching playback_idle arrives
        await orch.handle_user_utterance("Teste C1 parte A")
        assert orch._observe_turn_task is not None
        await orch._observe_turn_task
        assert orch.state == LiveState.SPEAKING
        assert orch._turn_done_awaiting_idle is True

        # Stale epoch playback_idle is ignored
        await orch.handle_playback_idle(epoch=999)
        assert orch.state == LiveState.SPEAKING

        # Matching epoch transitions cleanly to LISTENING and cancels watchdog
        await orch.handle_playback_idle(epoch=session.audio_epoch)
        assert orch.state == LiveState.LISTENING
        assert orch._turn_done_awaiting_idle is False

        # Part B: watchdog forces LISTENING when client never sends playback_idle
        await orch.handle_user_utterance("Teste C1 parte B")
        assert orch._observe_turn_task is not None
        await orch._observe_turn_task
        assert orch.state == LiveState.SPEAKING
        await asyncio.sleep(0.15)
        assert orch.state == LiveState.LISTENING
        assert orch._turn_done_awaiting_idle is False
        orch.close()

    asyncio.run(_run())


def test_c1_empty_turn_transitions_immediately_to_listening() -> None:
    """C1: turn completing without any spoken clause returns immediately to LISTENING."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-c1-empty")
        chat = _FakeChatApplication()

        def _on_send(turn_id: str, message: str) -> None:
            chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

        chat.on_send = _on_send
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-c1-empty",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
        )
        await orch.apply_config({"orchestration": "server"})
        await orch.handle_user_utterance("Turno sem fala")
        assert orch._observe_turn_task is not None
        await orch._observe_turn_task
        assert orch.state == LiveState.LISTENING
        assert orch._turn_done_awaiting_idle is False
        orch.close()

    asyncio.run(_run())


def test_h1_ducking_unducks_on_false_alarm_silence() -> None:
    """H1: ducking emitted on brief noise is undone with ducked=False when silence follows."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-h1")
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            sent.append({"type": "audio.clear"})

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-h1",
            user_id="u1",
            app_service=None,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})
        await orch.set_state(LiveState.SPEAKING)

        loud = _make_voice_pcm(duration_ms=32, amplitude=22000)
        silence = _make_silence_pcm(duration_ms=32)

        # 2 loud frames trigger ducked=True, below 3-of-5 barge-in threshold
        await orch.handle_binary_audio(loud)
        await orch.handle_binary_audio(loud)
        duck_events = [e for e in sent if e.get("type") == "audio.duck"]
        assert duck_events == [{"type": "audio.duck", "epoch": 1, "ducked": True}]
        assert orch._ducked_epoch == 1
        assert orch.state == LiveState.SPEAKING

        # Silence frames abort the false alarm and emit ducked=False without audio.clear
        for _ in range(3):
            await orch.handle_binary_audio(silence)

        duck_events = [e for e in sent if e.get("type") == "audio.duck"]
        assert duck_events == [
            {"type": "audio.duck", "epoch": 1, "ducked": True},
            {"type": "audio.duck", "epoch": 1, "ducked": False},
        ]
        assert orch._ducked_epoch is None
        assert not any(e.get("type") == "audio.clear" for e in sent)
        assert orch.state == LiveState.SPEAKING
        orch.close()

    asyncio.run(_run())


def test_h2_stale_epoch_barge_in_does_not_cancel_observer_tts_or_turn_or_emit_clear() -> None:
    """H2: barge_in with stale epoch returns immediately without cancelling anything or sending audio.clear."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-h2")
        session.ledger.audio_epoch = 3
        chat = _FakeChatApplication()
        sent: list[dict[str, Any]] = []
        tts_cancelled = False
        clear_sent = False
        engine_cancelled = False

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        def _cancel_tts() -> None:
            nonlocal tts_cancelled
            tts_cancelled = True

        def _cancel_engine(_eng: str, _ep: int) -> None:
            nonlocal engine_cancelled
            engine_cancelled = True

        async def _on_clear(barge: Any) -> None:
            nonlocal clear_sent
            clear_sent = True

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-h2",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=_cancel_tts,
            schedule_engine_cancel_fn=_cancel_engine,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.05,
        )
        await orch.apply_config({"orchestration": "server", "tts_provider": "libra_local"})
        # Start an active turn on epoch 3 that stays alive
        await orch.handle_user_utterance("Turno ativo na epoca 3")
        observe_task = orch._observe_turn_task
        assert observe_task is not None and not observe_task.done()
        active_tid = orch.active_turn_id
        assert active_tid == "turn-1"

        # Late/stale barge_in for epoch 1 MUST be completely ignored
        barge = await orch.handle_barge_in(epoch=1, chunk_seq=0, played_ms=50.0)
        assert barge.ignored_stale_epoch is True
        assert session.audio_epoch == 3
        assert not observe_task.cancelled() and not observe_task.done()
        assert orch.active_turn_id == active_tid
        assert tts_cancelled is False
        assert clear_sent is False
        assert engine_cancelled is False
        assert chat.cancel_calls == []
        assert not any(e.get("type") == "audio.duck" for e in sent)

        orch.close()
        await asyncio.sleep(0)

    asyncio.run(_run())


def test_h3_ledger_reset_per_turn_receipt_cap_and_empty_barge_no_receipt() -> None:
    """H3: ledger resets per turn, pending_barge_receipt <= 1500 chars,
    and no receipt is stored when played_ms == 0 with no chunks registered.
    """
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-h3")
        chat = _FakeChatApplication()
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-h3",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})

        # Case 1: barge-in with played_ms == 0 and no registered chunks -> NO pending_barge_receipt
        barge_empty = await orch.handle_barge_in(epoch=session.audio_epoch, chunk_seq=0, played_ms=0.0)
        assert barge_empty.ignored_stale_epoch is False
        assert orch.pending_barge_receipt is None

        # Case 2: huge chunk registered -> pending_barge_receipt truncated to <= 1500 chars
        huge_text = " ".join(f"palavra{i}" for i in range(400))
        session.ledger.register_chunk(
            chunk_seq=0,
            clean_text=huge_text,
            duration_ms=20000,
            epoch=session.audio_epoch,
        )
        barge_huge = await orch.handle_barge_in(epoch=session.audio_epoch, chunk_seq=0, played_ms=500.0)
        assert barge_huge.ignored_stale_epoch is False
        assert orch.pending_barge_receipt is not None
        assert len(orch.pending_barge_receipt) <= 1500

        # Case 3: starting a new turn calls ledger.reset_for_new_turn() clearing prior chunks
        assert session.ledger.has_chunks_for_epoch() is True
        await orch.handle_user_utterance("Novo turno limpa ledger")
        assert session.ledger.has_chunks_for_epoch() is False
        assert len(chat.sent_calls) == 1
        assert chat.sent_calls[0]["message"] == "Novo turno limpa ledger"
        assert "[SYSTEM_BARGE_IN_RECEIPT]" in chat.sent_calls[0]["kwargs"]["voice_interrupt_note"]
        orch.close()

    asyncio.run(_run())


def test_h6_and_m5_eou_wait_avoids_stt_loop_and_preserves_pcm_during_processing() -> None:
    """H6: vad.eou_wait records required_silence_ms and prevents repeated STT calls until reached.
    M5: new audio arriving while PROCESSING_STT is preserved after STT completes.
    """
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-h6-m5")
        chat = _FakeChatApplication()
        sent: list[dict[str, Any]] = []
        transcribe_calls: list[int] = []
        stt_started = asyncio.Event()
        stt_release = asyncio.Event()
        next_transcript = "eu quero mas"  # PT-BR hold marker -> required_silence_ms = 1400

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            transcribe_calls.append(len(pcm))
            stt_started.set()
            await stt_release.wait()
            return next_transcript

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-h6-m5",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})

        voice = _make_voice_pcm(duration_ms=32, amplitude=12000)
        silence = _make_silence_pcm(duration_ms=32)

        # User speaks, then pauses until hangover (4 x 32ms) + fast_timeout_ms (450ms -> 15 x 32ms)
        await orch.handle_binary_audio(voice)
        await orch.handle_binary_audio(voice)
        stt_release.set()
        for _ in range(20):
            await orch.handle_binary_audio(silence)
        assert orch._vad_eou_task is not None
        await orch._vad_eou_task

        # H6: received vad.eou_wait with required_silence_ms=1400; PCM buffer NOT cleared
        assert len(transcribe_calls) == 1
        assert any(e.get("type") == "vad.eou_wait" for e in sent)
        assert orch._eou_required_silence_ms == session.eou_detector.hold_timeout_ms
        assert orch.state == LiveState.USER_SPEAKING
        assert len(session.pcm_input_buffer) > 0

        # Sending 10 more silence frames (320ms, total ~704ms < 1400ms) MUST NOT trigger another STT call!
        for _ in range(10):
            await orch.handle_binary_audio(silence)
        await asyncio.sleep(0.02)
        assert len(transcribe_calls) == 1

        # M5: now test speech arriving during PROCESSING_STT is preserved when STT succeeds
        stt_started.clear()
        stt_release.clear()
        next_transcript = "Frase completa agora."
        session.clear_pcm_input()
        session.append_pcm_input(voice)
        sent_len = len(session.pcm_input_buffer)

        stt_task = asyncio.create_task(
            orch.handle_audio_speech_end(
                pcm_payload=bytes(session.pcm_input_buffer),
                sample_rate=16000,
                transcript_hint="",
                silence_ms=500,
                has_inline_pcm=False,
                echo_threshold=0.65,
                strong_barge_in_energy=False,
            )
        )
        await stt_started.wait()
        assert orch.state == LiveState.PROCESSING_STT
        # New voice frame arrives while STT is running
        extra_voice = _make_voice_pcm(duration_ms=32, amplitude=14000)
        await orch.handle_binary_audio(extra_voice)
        assert len(session.pcm_input_buffer) == sent_len + len(extra_voice)

        stt_release.set()
        await stt_task
        # Only the sent prefix was deleted; the new voice frame remains intact!
        assert bytes(session.pcm_input_buffer) == extra_voice
        orch.close()

    asyncio.run(_run())


def test_m1_assistant_delta_ignored_when_speak_chunks_present_and_l1_ignores_none_turn_id() -> None:
    """M1: assistant.delta does NOT double-speak when speak.chunk_ready arrives.
    L1: speak.chunk_ready with turn_id=None is ignored when observing a specific turn.
    """
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime()

    def _on_send(turn_id: str, message: str) -> None:
        # Parallel notification with turn_id=None (e.g. code_milestone_watcher) -> must be ignored (L1)
        chat.push_event(
            turn_id,
            {
                "turn_id": None,
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Notificacao paralela sem turn id."},
            },
        )
        # Delta arrives BEFORE speak.chunk_ready -> must NOT be dispatched incrementally (M1)
        chat.push_event(
            turn_id,
            {
                "event_type": "assistant.delta",
                "payload": {"delta": "<speak>Texto do delta que nao deve duplicar.</speak>"},
            },
        )
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Apenas este chunk oficial."},
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(app, services=_FakeServices(chat), runtime=runtime)  # type: ignore[arg-type]
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-m1-l1/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "tts_provider": "libra_local",
                "language": "pt",
            }
        )
        ws.receive_json()  # config.updated
        ws.receive_json()  # session.state=listening

        ws.send_json({"type": "user_utterance", "text": "Teste M1 e L1"})
        _recv_until(
            ws,
            lambda items: any(k == "json" and v.get("type") == "turn.completed" for k, v in items),
        )
        assert len(runtime.libra_requests) == 1
        assert "oficial" in runtime.libra_requests[0]["text"].lower()
        assert "paralela" not in runtime.libra_requests[0]["text"].lower()
        assert "duplicar" not in runtime.libra_requests[0]["text"].lower()


def test_m2_observe_turn_handles_unexpected_exception_and_timeout() -> None:
    """M2: unexpected errors and timeouts in _observe_turn_and_speak emit turn.failed and return to LISTENING."""
    async def _run() -> None:
        class _ExplodingChat(_FakeChatApplication):
            def events(self, conversation_id: str, user_id: str, after: int | str) -> tuple[list[dict[str, Any]], int | str]:
                raise RuntimeError("db exploded")

        session = LiveVoiceSession(conversation_id="conv-m2-err")
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-m2-err",
            user_id="u1",
            app_service=_ExplodingChat(),
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
        )
        await orch.apply_config({"orchestration": "server"})
        await orch.handle_user_utterance("Teste erro")
        assert orch._observe_turn_task is not None
        await orch._observe_turn_task
        assert any(e.get("type") == "turn.failed" for e in sent)
        assert orch.state == LiveState.LISTENING
        assert orch.active_turn_id is None
        orch.close()

        # Timeout test (never emits terminal event)
        chat_hang = _FakeChatApplication()
        sent2: list[dict[str, Any]] = []

        async def _send_json2(ev: dict[str, Any]) -> None:
            sent2.append(ev)

        orch2 = LiveSessionOrchestrator(
            session=LiveVoiceSession(conversation_id="conv-m2-to"),
            conversation_id="conv-m2-to",
            user_id="u1",
            app_service=chat_hang,
            send_json=_send_json2,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
            observe_timeout_s=1.0,
        )
        orch2.observe_timeout_s = 0.05  # shorten for fast deterministic unit test
        await orch2.apply_config({"orchestration": "server"})
        await orch2.handle_user_utterance("Teste timeout")
        assert orch2._observe_turn_task is not None
        await orch2._observe_turn_task
        assert any(
            e.get("type") == "turn.failed" and e.get("code") == "turn_observe_timeout"
            for e in sent2
        )
        assert orch2.state == LiveState.LISTENING
        orch2.close()

    asyncio.run(_run())


def test_m3_m4_m8_l5_turn_cancelled_manual_barge_audio_reset_and_truncation() -> None:
    """M3: TURN_CANCELLED returns to LISTENING without error.
    M4: manual barge_in transitions interrupted -> listening.
    M8: audio_reset resets server orchestrator FSM to listening.
    L5: user_utterance text truncated to 4000 chars.
    """
    chat = _FakeChatApplication()
    runtime = _FakeLibraRuntime()

    def _on_send(turn_id: str, message: str) -> None:
        if turn_id == "turn-1":
            chat.push_event(
                turn_id,
                {
                    "event_type": "turn.failed",
                    "payload": {"code": "TURN_CANCELLED", "message": "Cancelled by user"},
                },
            )
        else:
            chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(app, services=_FakeServices(chat), runtime=runtime)  # type: ignore[arg-type]
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-m348/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json({"type": "config", "orchestration": "server", "tts_provider": "libra_local"})
        ws.receive_json()  # config.updated
        ws.receive_json()  # session.state=listening

        # M3: TURN_CANCELLED returns cleanly to listening with NO turn.failed and NO error state
        ws.send_json({"type": "user_utterance", "text": "Cancelar este turno"})
        frames = _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "session.state" and v.get("state") == "listening"
                for k, v in items
            ),
        )
        json_evs = [v for k, v in frames if k == "json"]
        assert not any(e["type"] == "turn.failed" for e in json_evs)
        assert not any(e["type"] == "session.state" and e.get("state") == "error" for e in json_evs)
        assert any(e["type"] == "turn.completed" and e.get("status") == "turn.cancelled" for e in json_evs)

        # M4: manual barge_in transitions interrupted -> listening (does not hang in interrupted)
        ws.send_json({"type": "barge_in", "epoch": 1, "chunk_seq": 0, "played_ms": 0})
        barge_frames = _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "session.state" and v.get("state") == "listening"
                for k, v in items
            ),
        )
        barge_states = [
            v["state"] for k, v in barge_frames if k == "json" and v.get("type") == "session.state"
        ]
        assert barge_states == ["interrupted", "listening"]

        # M8: audio_reset resets FSM from user_speaking back to listening
        ws.send_bytes(_make_voice_pcm(duration_ms=32, amplitude=15000))
        _recv_until(
            ws,
            lambda items: any(
                k == "json" and v.get("type") == "session.state" and v.get("state") == "user_speaking"
                for k, v in items
            ),
        )
        ws.send_json({"type": "audio_reset"})
        reset_frames = _recv_until(
            ws,
            lambda items: any(k == "json" and v.get("type") == "audio.reset" for k, v in items),
        )
        reset_evs = [v for k, v in reset_frames if k == "json"]
        assert any(e["type"] == "session.state" and e.get("state") == "listening" for e in reset_evs)

        # L5: user_utterance > 4000 chars is truncated to exactly 4000 chars
        long_text = "a" * 5500
        ws.send_json({"type": "user_utterance", "text": long_text})
        long_frames = _recv_until(
            ws,
            lambda items: any(k == "json" and v.get("type") == "turn.completed" for k, v in items),
        )
        tr_ev = next(v for k, v in long_frames if k == "json" and v.get("type") == "stt.transcript")
        assert len(tr_ev["text"]) == 4000
        assert len(chat.sent_calls[-1]["message"]) == 4000


def test_m6_sliding_window_barge_in_with_dip_and_pre_roll() -> None:
    """M6: sliding window of 5 frames (>=3 voiced) confirms barge-in across a 1-frame dip
    and preserves pre-roll audio in session.pcm_input_buffer.
    """
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-m6")
        assert session.vad_detector.ducking_multiplier == 2.0
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            sent.append({"type": "audio.clear"})

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-m6",
            user_id="u1",
            app_service=None,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})
        await orch.set_state(LiveState.SPEAKING)

        loud = _make_voice_pcm(duration_ms=32, amplitude=22000)
        silence = _make_silence_pcm(duration_ms=32)

        # Leading silence pre-roll + [voice, voice, silence dip, voice]: ducked, not cut yet.
        await orch.handle_binary_audio(silence)
        await orch.handle_binary_audio(loud)
        await orch.handle_binary_audio(loud)
        await orch.handle_binary_audio(silence)
        assert orch.state == LiveState.SPEAKING  # not yet confirmed
        await orch.handle_binary_audio(loud)
        assert orch.state == LiveState.SPEAKING  # a short burst may still be a backchannel
        assert not any(e.get("type") == "audio.clear" for e in sent)

        # Sustained speech over Orin cuts the audio (soft interrupt) and keeps every captured frame.
        for _ in range(15):
            await orch.handle_binary_audio(loud)
        assert orch.state == LiveState.USER_SPEAKING
        assert any(e.get("type") == "audio.clear" for e in sent)
        # Leading silence, the dip and all voiced frames are preserved for the transcription.
        assert len(orch._side_pcm) == 20 * len(loud)
        orch.close()

    asyncio.run(_run())


def test_l5_user_utterance_ignored_during_processing_stt() -> None:
    """L5: browser user_utterance is ignored while orchestrator is in PROCESSING_STT."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-l5")
        chat = _FakeChatApplication()
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return ""

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-l5",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})
        await orch.set_state(LiveState.PROCESSING_STT)
        await orch.handle_browser_user_utterance("Deve ser ignorado")
        assert chat.sent_calls == []
        assert orch.state == LiveState.PROCESSING_STT
        orch.close()

    asyncio.run(_run())


def test_l7_libra_stream_unexpected_exception_emits_structured_tts_error() -> None:
    """L7: unexpected exception in _stream_libra_clause emits structured tts.error instead of swallowing."""
    class _CrashingLibraRuntime(_FakeLibraRuntime):
        def synthesize_libra_stream(self, text: str, **kwargs: Any):
            raise RuntimeError("libra worker pipe crashed")
            yield  # pragma: no cover

    chat = _FakeChatApplication()
    runtime = _CrashingLibraRuntime()

    def _on_send(turn_id: str, message: str) -> None:
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Frase que vai falhar no stream."},
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})

    chat.on_send = _on_send

    app = FastAPI()
    register_live_voice_routes(app, services=_FakeServices(chat), runtime=runtime)  # type: ignore[arg-type]
    client = TestClient(app)

    with client.websocket_connect("/v1/conversations/conv-l7/live") as ws:
        ws.receive_json()  # session.ready
        ws.send_json(
            {
                "type": "config",
                "orchestration": "server",
                "binary_tts": True,
                "tts_provider": "libra_local",
                "language": "pt",
            }
        )
        ws.receive_json()  # config.updated
        ws.receive_json()  # session.state=listening

        ws.send_json({"type": "user_utterance", "text": "Dispara erro libra"})
        frames = _recv_until(
            ws,
            lambda items: any(k == "json" and v.get("type") == "turn.completed" for k, v in items),
        )
        json_evs = [v for k, v in frames if k == "json"]
        err_ev = next(e for e in json_evs if e["type"] == "tts.error")
        assert err_ev["code"] == "tts_unexpected_error"
        assert "libra worker pipe crashed" in err_ev["message"]
        assert err_ev["provider"] == "libra_local"


# ===========================================================================
# 11. WS-3 Full-Duplex Fixes, Fast-Path LLM, Pre-Roll, Config & Streaming Delta
# ===========================================================================


def test_ws3_early_playback_idle_before_turn_completed_transitions_immediately_and_allows_second_turn() -> None:
    """Bug #1 fix: playback_idle arriving BEFORE turn.completed must be remembered so the
    orchestrator immediately returns to LISTENING and accepts the next turn without muting."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-idle-race")
        chat = _FakeChatApplication()
        sent: list[dict[str, Any]] = []
        release_turn1 = asyncio.Event()

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            session.ledger.register_chunk(chunk_seq=session.next_chunk_seq, clean_text=text, duration_ms=150, epoch=epoch)
            session.next_chunk_seq += 1
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-idle-race",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
            playback_idle_watchdog_min_s=30.0,
        )
        await orch.apply_config({"orchestration": "server"})

        turn1 = await orch.handle_user_utterance("Primeira pergunta")
        assert turn1 is not None
        chat.push_event(turn1, {"event_type": "speak.chunk_ready", "payload": {"clean_text": "Curta."}})
        # Wait until SPEAKING is reached while turn.completed has NOT arrived yet.
        for _ in range(40):
            if orch.state == LiveState.SPEAKING:
                break
            await asyncio.sleep(0.01)
        assert orch.state == LiveState.SPEAKING

        # Client finishes playing the short audio BEFORE turn.completed arrives!
        await orch.handle_playback_idle(epoch=session.audio_epoch)
        assert orch._client_playback_idle_epoch == session.audio_epoch

        # Now turn.completed arrives: must transition IMMEDIATELY to LISTENING (no 30s watchdog wait!)
        chat.push_event(turn1, {"event_type": "turn.completed", "payload": {}})
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)

        assert orch.state == LiveState.LISTENING
        assert orch._playback_idle_watchdog_task is None
        assert orch._last_tts_finished_at > 0.0

        # Second turn works cleanly right away!
        turn2 = await orch.handle_user_utterance("Segunda pergunta")
        assert turn2 is not None and turn2 != turn1
        chat.push_event(turn2, {"event_type": "speak.chunk_ready", "payload": {"clean_text": "Segunda resposta."}})
        chat.push_event(turn2, {"event_type": "turn.completed", "payload": {}})
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)
        assert len(chat.sent_calls) == 2
        _ = release_turn1
        orch.close()

    asyncio.run(_run())


def test_ws3_thinking_state_does_not_apply_ducking_multiplier() -> None:
    """Bug #2 fix: THINKING passes is_assistant_speaking=False to VAD (no 2x ducking multiplier),
    while SPEAKING passes is_assistant_speaking=True."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-thinking")
        chat = _FakeChatApplication()
        vad_calls: list[bool] = []
        orig_is_speech = session.vad_detector.is_speech

        def _spy_is_speech(pcm_frame: bytes, *, is_assistant_speaking: bool = False) -> bool:
            vad_calls.append(is_assistant_speaking)
            return orig_is_speech(pcm_frame, is_assistant_speaking=is_assistant_speaking)

        session.vad_detector.is_speech = _spy_is_speech  # type: ignore[method-assign]

        async def _send_json(ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-thinking",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})

        # Normal amplitude frame (RMS ~0.045): voiced without ducking, rejected with 2.0x ducking
        mid_voice = _make_voice_pcm(duration_ms=32, amplitude=2200)
        await orch.set_state(LiveState.THINKING)
        await orch.handle_binary_audio(mid_voice)
        assert vad_calls[-1] is False

        await orch.set_state(LiveState.SPEAKING)
        await orch.handle_binary_audio(mid_voice)
        assert vad_calls[-1] is True
        orch.close()

    asyncio.run(_run())


def test_ws3_listening_pre_roll_preserves_speech_onset_and_ignores_single_weak_click() -> None:
    """Bug #2 fix: LISTENING keeps 320ms pre-roll and prepends it on speech onset;
    a single low-confidence voiced click does not start USER_SPEAKING."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-preroll")
        chat = _FakeChatApplication()

        async def _send_json(ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-preroll",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})

        silence = _make_silence_pcm(duration_ms=32)
        strong_voice = _make_voice_pcm(duration_ms=32, amplitude=12000)

        # Single weak click (simulate is_speech=True with prob=0.40 < 0.72) -> stays LISTENING!
        orig_is_speech = session.vad_detector.is_speech
        orig_prob = session.vad_detector.frame_probability
        session.vad_detector.is_speech = lambda _f, **_k: True  # type: ignore[method-assign]
        session.vad_detector.frame_probability = lambda _f, **_k: 0.40  # type: ignore[method-assign]
        await orch.handle_binary_audio(silence)
        assert orch.state == LiveState.LISTENING
        assert len(session.pcm_input_buffer) == 0

        # Restore real VAD and send 3 silence frames then a strong voice frame
        session.vad_detector.is_speech = orig_is_speech  # type: ignore[method-assign]
        session.vad_detector.frame_probability = orig_prob  # type: ignore[method-assign]
        await orch.reset_audio_state()
        for _ in range(3):
            await orch.handle_binary_audio(silence)
        assert orch.state == LiveState.LISTENING
        assert len(orch._listening_pre_roll) == 3

        await orch.handle_binary_audio(strong_voice)
        assert orch.state == LiveState.USER_SPEAKING
        # 3 pre-roll silence frames + 1 voice frame = 4 frames preserved!
        assert len(session.pcm_input_buffer) == 4 * len(strong_voice)
        orch.close()

    asyncio.run(_run())


def test_ws3_speech_end_reentrancy_lock_prevents_duplicate_turns() -> None:
    """Bug #3 fix: concurrent handle_audio_speech_end calls do not duplicate STT or turns."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-lock")
        chat = _FakeChatApplication()
        stt_calls = 0

        async def _send_json(ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            nonlocal stt_calls
            stt_calls += 1
            await asyncio.sleep(0.03)
            return "Qual o status do servidor?"

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-lock",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})
        pcm = _make_voice_pcm(duration_ms=256, amplitude=12000)
        session.append_pcm_input(pcm)

        await asyncio.gather(
            orch.handle_audio_speech_end(
                pcm_payload=bytes(session.pcm_input_buffer),
                sample_rate=16000,
                transcript_hint="",
                silence_ms=500,
                has_inline_pcm=False,
                echo_threshold=0.65,
                strong_barge_in_energy=False,
            ),
            orch.handle_audio_speech_end(
                pcm_payload=bytes(session.pcm_input_buffer),
                sample_rate=16000,
                transcript_hint="",
                silence_ms=500,
                has_inline_pcm=False,
                echo_threshold=0.65,
                strong_barge_in_energy=False,
            ),
        )
        assert stt_calls == 1
        assert len(chat.sent_calls) == 1
        orch.close()

    asyncio.run(_run())


def test_ws3_config_propagates_sensitivity_end_silence_ms_barge_in_and_voice_llm() -> None:
    """Bug #4 fix: config updates propagate sensitivity, end_silence_ms, barge_in and voice_llm_*."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-cfg")
        chat = _FakeChatApplication()
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-cfg",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        initial_thresh = session.vad_detector.base_rms_threshold
        cfg_ev = await orch.apply_config(
            {
                "orchestration": "server",
                "sensitivity": 0.95,
                "end_silence_ms": 1100,
                "barge_in": False,
                "voice_llm_provider": "openrouter",
                "voice_llm_model": "openai/gpt-4o-mini",
            }
        )
        assert session.vad_detector.base_rms_threshold < initial_thresh
        assert session.eou_detector.normal_timeout_ms == 1100
        assert orch._barge_in_enabled is False
        assert orch.voice_llm_provider == "openrouter"
        assert orch.voice_llm_model == "openai/gpt-4o-mini"
        assert cfg_ev["barge_in"] is False
        assert cfg_ev["end_silence_ms"] == 1100
        assert cfg_ev["voice_llm_provider"] == "openrouter"
        assert cfg_ev["voice_llm_model"] == "openai/gpt-4o-mini"

        # With barge_in=False, loud voice frames during SPEAKING must NOT trigger barge-in
        await orch.set_state(LiveState.SPEAKING)
        loud = _make_voice_pcm(duration_ms=32, amplitude=20000)
        for _ in range(5):
            await orch.handle_binary_audio(loud)
        assert orch.state == LiveState.SPEAKING
        assert not any(e.get("type") == "audio.clear" for e in sent)
        orch.close()

    asyncio.run(_run())


def test_ws3_fast_path_speaks_without_app_send_persists_and_emits_turn_metrics() -> None:
    """Bug #5 fix: Fast-Path delivers TTS without calling app_service.send(), persists via
    record_fast_voice_turn, and emits real turn.metrics."""
    from agentos.agentic.speak_stream import BoundaryKind, ProsodicChunk
    from agentos.live_voice.fast_llm import (
        FastDone,
        FastSpeakChunk,
        FastTextDelta,
        FastVoiceTarget,
    )

    class _FakeFastResponder:
        async def stream_turn(self, **kwargs: Any):
            yield FastTextDelta(delta="Oi! Tudo ótimo por aqui.")
            yield FastSpeakChunk(
                chunk=ProsodicChunk(
                    chunk_index=0,
                    clean_text="Oi! Tudo ótimo por aqui.",
                    tts_text="Oi! Tudo ótimo por aqui.",
                    boundary_kind=BoundaryKind.PERIOD,
                    is_first_in_block=True,
                    is_last_in_block=True,
                )
            )
            yield FastDone(
                full_text="Oi! Tudo ótimo por aqui.",
                provider="openrouter",
                model_id="openai/gpt-4o-mini",
                ttft_ms=110.0,
                first_clause_ms=185.0,
            )

    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-fast")
        chat = _FakeChatApplication()
        sent: list[dict[str, Any]] = []
        enqueued: list[str] = []
        persisted_calls: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            enqueued.append(text)
            session.ledger.register_chunk(chunk_seq=session.next_chunk_seq, clean_text=text, duration_ms=300, epoch=epoch)
            session.next_chunk_seq += 1
            orch.on_first_tts_audio(epoch)
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        def _record_fast(user_id: str, conv_id: str, **kwargs: Any) -> None:
            persisted_calls.append({"user_id": user_id, "conversation_id": conv_id, **kwargs})

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-fast",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            fast_responder=_FakeFastResponder(),
            fast_target=FastVoiceTarget(provider="openrouter", model_id="openai/gpt-4o-mini"),
            record_fast_turn_fn=_record_fast,
        )
        await orch.apply_config({"orchestration": "server"})

        turn_id = await orch.handle_user_utterance("Oi, tudo bem por aí?", t_vad_silence_ms=340.0, t_stt_ms=160.0)
        assert turn_id is not None and turn_id.startswith("fast-")
        assert orch._fast_turn_task is not None
        await asyncio.wait_for(orch._fast_turn_task, timeout=2.0)
        if orch._pending_persist_task is not None:
            await asyncio.wait_for(orch._pending_persist_task, timeout=2.0)

        assert chat.sent_calls == []
        assert enqueued == ["Oi! Tudo ótimo por aqui."]
        assert len(persisted_calls) == 1
        assert persisted_calls[0]["user_text"] == "Oi, tudo bem por aí?"
        assert persisted_calls[0]["assistant_text"] == "Oi! Tudo ótimo por aqui."
        assert persisted_calls[0]["state"] == "completed"
        assert persisted_calls[0]["interrupted"] is False

        metrics = next(e for e in sent if e.get("type") == "turn.metrics")
        assert metrics["path"] == "fast"
        assert metrics["provider"] == "openrouter"
        assert metrics["model_id"] == "openai/gpt-4o-mini"
        assert metrics["t_vad_silence_ms"] == 340.0
        assert metrics["t_stt_ms"] == 160.0
        assert metrics["t_tts_ttfa_ms"] is not None
        assert metrics["t_total_e2e_ms"] >= 500.0
        orch.close()

    asyncio.run(_run())


def test_ws3_fast_path_escalates_on_marker_and_preflight_to_full_agent() -> None:
    """Bug #5 fix: [ESCALATE_AGENT] and preflight tool intents transparently escalate to app_service.send()."""
    from agentos.live_voice.fast_llm import FastEscalate, FastVoiceTarget

    class _EscalatingFastResponder:
        def __init__(self) -> None:
            self.calls = 0

        async def stream_turn(self, **kwargs: Any):
            self.calls += 1
            yield FastEscalate(reason="model_requested_escalation", raw_prefix="[ESCALATE_AGENT]")

    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-escalate")
        chat = _FakeChatApplication()
        responder = _EscalatingFastResponder()
        enqueued: list[str] = []

        def _on_send(tid: str, message: str) -> None:
            chat.push_event(tid, {"event_type": "speak.chunk_ready", "payload": {"clean_text": "Agente completo respondeu."}})
            chat.push_event(tid, {"event_type": "turn.completed", "payload": {}})

        chat.on_send = _on_send

        async def _send_json(ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            enqueued.append(text)
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-escalate",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            fast_responder=responder,
            fast_target=FastVoiceTarget(provider="openrouter", model_id="openai/gpt-4o-mini"),
            poll_interval_s=0.01,
        )
        await orch.apply_config({"orchestration": "server"})

        # Case 1: Model-requested escalation via FastEscalate
        await orch.handle_user_utterance("Qual o valor exato naquela tabela?")
        assert orch._fast_turn_task is not None
        await asyncio.wait_for(orch._fast_turn_task, timeout=2.0)
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)
        assert responder.calls == 1
        assert len(chat.sent_calls) == 1
        assert "Agente completo respondeu." in enqueued

        # Case 2: Preflight heuristic ("roda pytest") bypasses FastResponder directly
        await orch.handle_user_utterance("Roda pytest no terminal por favor")
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)
        assert responder.calls == 1  # NOT incremented!
        assert len(chat.sent_calls) == 2
        orch.close()

    asyncio.run(_run())


def test_ws3_assistant_delta_streams_incrementally_before_turn_completed() -> None:
    """Bug #5 fix: assistant.delta without speak.chunk_ready streams clauses during the turn
    without waiting for turn.completed."""
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-delta-stream")
        chat = _FakeChatApplication()
        enqueued: list[str] = []
        first_clause_dispatched = asyncio.Event()

        async def _send_json(ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            enqueued.append(text)
            first_clause_dispatched.set()
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-delta-stream",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
        )
        await orch.apply_config({"orchestration": "server"})

        turn_id = await orch.handle_user_utterance("Me dê uma atualização")
        assert turn_id is not None

        # Push assistant.delta WITHOUT turn.completed yet!
        chat.push_event(
            turn_id,
            {"event_type": "assistant.delta", "payload": {"delta": "Tudo certo por aqui! Vamos continuar "}},
        )
        await asyncio.wait_for(first_clause_dispatched.wait(), timeout=2.0)
        assert len(enqueued) >= 1
        assert "Tudo certo por aqui" in enqueued[0]

        # Now push remaining tail + turn.completed
        chat.push_event(
            turn_id,
            {"event_type": "assistant.delta", "payload": {"delta": "o projeto agora."}},
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)
        assert any("projeto agora" in c for c in enqueued)
        orch.close()

    asyncio.run(_run())


def test_ws3_barge_in_and_close_cancel_cohere_stt_and_fast_turn() -> None:
    """Bug #3 fix: handle_barge_in and close cancel cohere_stt and any active fast_turn_task."""
    from agentos.live_voice.fast_llm import FastVoiceTarget

    class _SlowFastResponder:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.cancelled = False

        async def stream_turn(self, **kwargs: Any):
            cancel_ev = kwargs.get("cancel_event")
            self.started.set()
            try:
                while not (cancel_ev is not None and cancel_ev.is_set()):
                    await asyncio.sleep(0.01)
                self.cancelled = True
            except asyncio.CancelledError:
                self.cancelled = True
                raise
            if False:
                yield None

    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-ws3-cancel")
        chat = _FakeChatApplication()
        engine_cancels: list[tuple[str, int]] = []
        responder = _SlowFastResponder()

        async def _send_json(ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-ws3-cancel",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda eng, ep: engine_cancels.append((eng, ep)),
            on_barge_in_clear=_on_clear,
            fast_responder=responder,
            fast_target=FastVoiceTarget(provider="openrouter", model_id="openai/gpt-4o-mini"),
        )
        await orch.apply_config(
            {
                "orchestration": "server",
                "stt_provider": "cohere_local",
                "tts_provider": "libra_local",
            }
        )
        await orch.handle_user_utterance("Conta uma história")
        await asyncio.wait_for(responder.started.wait(), timeout=2.0)

        await orch.handle_barge_in(epoch=session.audio_epoch)
        await asyncio.sleep(0.02)
        assert ("cohere_stt", 1) in engine_cancels
        assert ("libra_tts", 1) in engine_cancels
        assert responder.cancelled is True

        engine_cancels.clear()
        orch.close()
        assert ("cohere_stt", 2) in engine_cancels
        assert ("libra_tts", 2) in engine_cancels

    asyncio.run(_run())


def test_p0_2_fast_turn_exception_after_first_clause_never_deadlocks_in_speaking() -> None:
    """P0-2: Exception in _run_fast_voice_turn after 1st clause cleans active_turn_id, emits turn.failed, and exits SPEAKING."""
    from agentos.agentic.speak_stream import BoundaryKind, ProsodicChunk
    from agentos.live_voice.fast_llm import FastSpeakChunk, FastVoiceTarget

    class _CrashingAfterFirstClauseResponder:
        async def stream_turn(self, **kwargs: Any):
            yield FastSpeakChunk(
                chunk=ProsodicChunk(
                    chunk_index=0,
                    clean_text="Primeira cláusula falada.",
                    tts_text="Primeira cláusula falada.",
                    boundary_kind=BoundaryKind.PERIOD,
                    is_first_in_block=True,
                    is_last_in_block=False,
                )
            )
            raise RuntimeError("boom_mid_stream")

    async def _run(*, emit_audio: bool) -> None:
        session = LiveVoiceSession(conversation_id="conv-p0-2")
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            if emit_audio:
                session.ledger.register_chunk(
                    chunk_seq=session.next_chunk_seq,
                    clean_text=text,
                    duration_ms=400,
                    epoch=epoch,
                )
                session.next_chunk_seq += 1
                orch.on_tts_audio_sent(epoch)
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-p0-2",
            user_id="u1",
            app_service=None,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            fast_responder=_CrashingAfterFirstClauseResponder(),
            fast_target=FastVoiceTarget(provider="openrouter", model_id="google/gemini-2.5-flash"),
            playback_idle_watchdog_min_s=0.1,
            playback_idle_watchdog_margin_s=0.05,
        )
        await orch.apply_config({"orchestration": "server"})

        turn_id = await orch.handle_user_utterance("Teste de erro pós-cláusula")
        assert turn_id is not None
        assert orch._fast_turn_task is not None
        await asyncio.wait_for(orch._fast_turn_task, timeout=2.0)

        assert orch.active_turn_id is None
        assert any(e.get("type") == "turn.failed" and e.get("turn_id") == turn_id for e in sent)

        if emit_audio:
            # Waiting for playback_idle (not deadlocked!) and transitions cleanly on playback_idle
            assert orch._turn_done_awaiting_idle is True
            await orch.handle_playback_idle(epoch=session.audio_epoch)
            assert orch.state == LiveState.LISTENING
        else:
            # No actual audio emitted -> immediately back to LISTENING
            assert orch.state == LiveState.LISTENING

        orch.close()

    asyncio.run(_run(emit_audio=True))
    asyncio.run(_run(emit_audio=False))


def test_p0_3_on_tts_audio_sent_invalidates_premature_playback_idle_between_clauses() -> None:
    """P0-3: Premature playback_idle between Clause 1 and Clause 2 is cleared when Clause 2 audio is sent."""

    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-p0-3")
        sent: list[dict[str, Any]] = []

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-p0-3",
            user_id="u1",
            app_service=None,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            playback_idle_watchdog_min_s=5.0,
        )
        await orch.apply_config({"orchestration": "server"})
        epoch = session.audio_epoch
        await orch.set_state(LiveState.SPEAKING)

        # Clause 1 finishes playing before Clause 2 audio arrives -> premature playback_idle
        await orch.handle_playback_idle(epoch=epoch)
        assert orch._client_playback_idle_epoch == epoch

        # Clause 2 audio is actually sent -> invalidates premature playback_idle
        orch.on_tts_audio_sent(epoch)
        assert orch._client_playback_idle_epoch is None
        assert epoch in orch._first_tts_audio_ts_by_epoch

        # Turn completes -> MUST stay in SPEAKING waiting for Clause 2's playback_idle
        await orch._finish_speaking_turn(epoch, dispatched_any=True)
        assert orch.state == LiveState.SPEAKING
        assert orch._turn_done_awaiting_idle is True

        # Real playback_idle after Clause 2 -> transitions cleanly to LISTENING
        await orch.handle_playback_idle(epoch=epoch)
        assert orch.state == LiveState.LISTENING
        orch.close()

    asyncio.run(_run())


def test_p0_5_orchestrator_eou_effective_silence_new_speech_guard_and_pcm_clear() -> None:
    """P0-5: effective_silence_ms uses max during STT, preserves new speech without corrupting _eou_required_silence_ms, and clears residual PCM on LISTENING->USER_SPEAKING."""
    import numpy as np

    def _voice_frame() -> bytes:
        t = np.linspace(0.0, 512 / 16000.0, 512, endpoint=False, dtype=np.float32)
        wave = np.sin(2.0 * np.pi * 240.0 * t) * 0.45
        return (wave * 32767.0).astype(np.int16).tobytes()

    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-p0-5")
        sent: list[dict[str, Any]] = []
        stt_started = asyncio.Event()
        stt_release = asyncio.Event()
        stt_text = ["Eu quero"]

        async def _send_json(ev: dict[str, Any]) -> None:
            sent.append(ev)

        async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
            stt_started.set()
            await stt_release.wait()
            return stt_text[0]

        async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
            return None

        async def _on_clear(barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-p0-5",
            user_id="u1",
            app_service=None,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
        )
        await orch.apply_config({"orchestration": "server"})

        # Case 1: New speech arrives during PROCESSING_STT -> _eou_required_silence_ms stays 0
        initial_pcm = _voice_frame() * 4
        session.append_pcm_input(initial_pcm)
        orch._silence_ms = 350
        task = asyncio.create_task(
            orch.handle_audio_speech_end(
                pcm_payload=initial_pcm,
                sample_rate=16000,
                transcript_hint="",
                silence_ms=350,
                has_inline_pcm=False,
                echo_threshold=0.65,
                strong_barge_in_energy=False,
            )
        )
        await asyncio.wait_for(stt_started.wait(), timeout=2.0)
        assert orch.state == LiveState.PROCESSING_STT
        # User resumes speaking while STT is in flight
        await orch.handle_binary_audio(_voice_frame(), sample_rate=16000)
        stt_release.set()
        await asyncio.wait_for(task, timeout=2.0)
        assert orch.state == LiveState.USER_SPEAKING
        assert orch._eou_required_silence_ms == 0

        # Case 2: No new speech during PROCESSING_STT, silence accumulates -> effective_silence_ms closes EOU
        stt_started.clear()
        stt_release.clear()
        stt_text[0] = "Eu estava pensando em mudar o layout"
        session.clear_pcm_input()
        pcm2 = _voice_frame() * 4
        session.append_pcm_input(pcm2)
        orch._silence_ms = 400
        task2 = asyncio.create_task(
            orch.handle_audio_speech_end(
                pcm_payload=pcm2,
                sample_rate=16000,
                transcript_hint="",
                silence_ms=400,
                has_inline_pcm=False,
                echo_threshold=0.65,
                strong_barge_in_energy=False,
            )
        )
        await asyncio.wait_for(stt_started.wait(), timeout=2.0)
        # Simulate extra silence accumulating during STT (total 800 ms >= normal_timeout_ms 750 ms)
        orch._silence_ms = 800
        stt_release.set()
        await asyncio.wait_for(task2, timeout=2.0)
        assert any(
            e.get("type") == "stt.transcript"
            and e.get("text") == "Eu estava pensando em mudar o layout"
            for e in sent
        )

        # Case 3: Residual PCM in LISTENING is cleared before prepending pre-roll + new frame
        await orch.set_state(LiveState.LISTENING)
        orch._listening_pre_roll.clear()
        stale_bytes = b"\x01\x02" * 512
        session.clear_pcm_input()
        session.append_pcm_input(stale_bytes)
        fresh = _voice_frame()
        await orch.handle_binary_audio(fresh, sample_rate=16000)
        await orch.handle_binary_audio(fresh, sample_rate=16000)
        assert orch.state == LiveState.USER_SPEAKING
        assert not bytes(session.pcm_input_buffer).startswith(stale_bytes)
        assert fresh in bytes(session.pcm_input_buffer)
        orch.close()

    asyncio.run(_run())


def test_no_first_word_duplication_when_assistant_delta_precedes_speak_chunk_ready_across_batches() -> None:
    """Regression: when assistant.delta arrives in poll batch 1 (triggering delta_parser)
    and speak.chunk_ready arrives in poll batch 2 with the same opening words (or a merged
    chunk containing them), the opening words must NEVER be dispatched twice to TTS.
    """
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-no-dup-batches")
        chat = _FakeChatApplication()
        enqueued: list[str] = []
        first_dispatched = asyncio.Event()

        async def _send_json(_ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(_pcm: bytes, _sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, _epoch: int, _turn_id: str | None) -> asyncio.Task[Any] | None:
            enqueued.append(text)
            first_dispatched.set()
            return None

        async def _on_clear(_barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-no-dup-batches",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
        )
        await orch.apply_config({"orchestration": "server"})

        turn_id = await orch.handle_user_utterance("Oi Orin")
        assert turn_id is not None

        # Batch 1: ONLY assistant.delta arrives (>= 24 chars with terminal punctuation + next words)
        chat.push_event(
            turn_id,
            {"event_type": "assistant.delta", "payload": {"delta": "Opa, alô! Como posso te ajudar "}},
        )
        await asyncio.wait_for(first_dispatched.wait(), timeout=2.0)
        assert enqueued == ["Opa, alô"]

        # Batch 2: speak.chunk_ready arrives later with the SAME opening words + continuation
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Opa, alô! Como posso te ajudar hoje?"},
            },
        )
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Me conta o que você precisa."},
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)

        joined = " ".join(enqueued).lower()
        assert joined.count("opa, alô") == 1, f"Repeated opening words in: {enqueued}"
        assert enqueued == [
            "Opa, alô",
            "Como posso te ajudar hoje?",
            "Me conta o que você precisa.",
        ]
        orch.close()

    asyncio.run(_run())


def test_speak_block_started_and_speak_delta_suppress_delta_parser_before_chunk_ready() -> None:
    """When speak.block_started / speak.delta arrive alongside assistant.delta in batch 1
    and speak.chunk_ready arrives only in batch 2, delta_parser must stand down so the
    opening chunk is never spoken twice.
    """
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-speak-signal")
        chat = _FakeChatApplication()
        enqueued: list[str] = []

        async def _send_json(_ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(_pcm: bytes, _sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, _epoch: int, _turn_id: str | None) -> asyncio.Task[Any] | None:
            enqueued.append(text)
            return None

        async def _on_clear(_barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-speak-signal",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
        )
        await orch.apply_config({"orchestration": "server"})

        turn_id = await orch.handle_user_utterance("Tudo certo?")
        assert turn_id is not None

        # Batch 1: speak.block_started + assistant.delta (no speak.chunk_ready yet)
        chat.push_event(turn_id, {"event_type": "speak.block_started", "payload": {"block_index": 0}})
        chat.push_event(
            turn_id,
            {"event_type": "assistant.delta", "payload": {"delta": "Tudo ótimo por aqui! Vou verificar "}},
        )
        await asyncio.sleep(0.06)
        assert enqueued == [], f"delta_parser must not fire after speak.block_started: {enqueued}"

        # Batch 2: official speak.chunk_ready arrives
        chat.push_event(
            turn_id,
            {
                "event_type": "speak.chunk_ready",
                "payload": {"clean_text": "Tudo ótimo por aqui! Vou verificar agora."},
            },
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)

        assert enqueued == ["Tudo ótimo por aqui! Vou verificar agora."]
        orch.close()

    asyncio.run(_run())


def test_tool_started_preamble_not_duplicated_when_speak_chunk_ready_arrives_later() -> None:
    """If assistant.delta + tool.started flush a preamble before speak.chunk_ready arrives,
    the matching speak.chunk_ready arriving in a subsequent poll batch must be skipped.
    """
    async def _run() -> None:
        session = LiveVoiceSession(conversation_id="conv-tool-no-dup")
        chat = _FakeChatApplication()
        enqueued: list[str] = []
        preamble_sent = asyncio.Event()

        async def _send_json(_ev: dict[str, Any]) -> None:
            pass

        async def _transcribe(_pcm: bytes, _sr: int, hint: str) -> str:
            return hint

        async def _enqueue(text: str, _epoch: int, _turn_id: str | None) -> asyncio.Task[Any] | None:
            enqueued.append(text)
            preamble_sent.set()
            return None

        async def _on_clear(_barge: Any) -> None:
            pass

        orch = LiveSessionOrchestrator(
            session=session,
            conversation_id="conv-tool-no-dup",
            user_id="u1",
            app_service=chat,
            send_json=_send_json,
            transcribe_fn=_transcribe,
            enqueue_speak_fn=_enqueue,
            cancel_tts_fn=lambda: None,
            schedule_engine_cancel_fn=lambda _e, _ep: None,
            on_barge_in_clear=_on_clear,
            poll_interval_s=0.01,
        )
        await orch.apply_config({"orchestration": "server"})

        turn_id = await orch.handle_user_utterance("Abre o log")
        assert turn_id is not None

        # Batch 1: preamble delta + tool.started (flushed via delta_parser)
        chat.push_event(turn_id, {"event_type": "assistant.delta", "payload": {"delta": "Vou abrir o log agora."}})
        chat.push_event(turn_id, {"event_type": "tool.started", "payload": {"tool_name": "Read"}})
        await asyncio.wait_for(preamble_sent.wait(), timeout=2.0)
        assert enqueued == ["Vou abrir o log agora"]

        # Batch 2: runtime emits speak.chunk_ready for the exact same preamble, then final answer
        chat.push_event(
            turn_id,
            {"event_type": "speak.chunk_ready", "payload": {"clean_text": "Vou abrir o log agora."}},
        )
        chat.push_event(
            turn_id,
            {"event_type": "speak.chunk_ready", "payload": {"clean_text": "Pronto, achei o erro."}},
        )
        chat.push_event(turn_id, {"event_type": "turn.completed", "payload": {}})
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=2.0)

        assert enqueued == ["Vou abrir o log agora", "Pronto, achei o erro."]
        orch.close()

    asyncio.run(_run())
