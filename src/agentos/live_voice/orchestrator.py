from __future__ import annotations

import asyncio
import inspect
import logging
import re
import struct
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi.concurrency import run_in_threadpool

from agentos.agentic.speak_stream import SpeakStreamParser
from agentos.live_voice.fast_llm import (
    FastDone,
    FastError,
    FastEscalate,
    FastSpeakChunk,
    FastTextDelta,
    FastVoiceTarget,
    build_compact_voice_messages,
    should_escalate_to_full_agent,
)
from agentos.live_voice.text_normalizer import (
    detect_text_language,
    map_vocal_markers_to_inline_tags,
    normalize_for_tts,
    resolve_normalization_profile,
)
from agentos.live_voice.vad_eou import is_echo_of_recent_tts

if TYPE_CHECKING:
    from agentos.live_voice.session import BargeInResult, LiveVoiceSession

BINARY_TTS_MAGIC = b"ORIN"
BINARY_TTS_HEADER_FMT = "<4sIII"
BINARY_TTS_HEADER_SIZE = struct.calcsize(BINARY_TTS_HEADER_FMT)
assert BINARY_TTS_HEADER_SIZE == 16

_UINT32_MAX = 0xFFFFFFFF

logger = logging.getLogger(__name__)

_SPEAK_CHUNK_EVENT_TYPES = frozenset(
    {
        "speak.chunk_ready",
        "speak.chunk",
        "assistant.speak_chunk",
    }
)
_DELTA_EVENT_TYPES = frozenset({"assistant.delta", "message.delta"})
_WORK_STATUS_EVENT_TYPES = frozenset(
    {
        "tool.started",
        "turn.tool_started",
        "tool.requested",
        "browser.started",
        "terminal.started",
        "delegation.created",
    }
)
_TERMINAL_TURN_EVENT_TYPES = frozenset(
    {
        "turn.completed",
        "turn.failed",
        "turn.cancelled",
        "turn.waiting_user",
    }
)
_SPEAK_TAG_RE = re.compile(r"</?speak>", re.IGNORECASE)


class LiveState(StrEnum):
    CONNECTING = "connecting"
    LISTENING = "listening"
    USER_SPEAKING = "user_speaking"
    PROCESSING_STT = "processing_stt"
    THINKING = "thinking"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class BinaryTTSFrame:
    epoch: int
    chunk_seq: int
    sample_rate: int
    pcm_bytes: bytes


def encode_binary_tts_frame(
    pcm_bytes: bytes,
    *,
    epoch: int,
    chunk_seq: int,
    sample_rate: int = 24000,
) -> bytes:
    """Pack a 16-byte little-endian header followed by raw PCM16 mono bytes.

    Header layout (16 bytes):
      - magic: 4 bytes (b"ORIN")
      - epoch: uint32 LE
      - chunk_seq: uint32 LE
      - sample_rate: uint32 LE
    """
    if epoch < 0 or epoch > _UINT32_MAX:
        raise ValueError(f"epoch out of uint32 range: {epoch}")
    if chunk_seq < 0 or chunk_seq > _UINT32_MAX:
        raise ValueError(f"chunk_seq out of uint32 range: {chunk_seq}")
    if sample_rate <= 0 or sample_rate > _UINT32_MAX:
        raise ValueError(f"sample_rate out of valid uint32 range: {sample_rate}")
    header = struct.pack(
        BINARY_TTS_HEADER_FMT,
        BINARY_TTS_MAGIC,
        int(epoch),
        int(chunk_seq),
        int(sample_rate),
    )
    return header + bytes(pcm_bytes)


def decode_binary_tts_frame(frame: bytes | bytearray | memoryview) -> BinaryTTSFrame:
    """Decode a 16-byte ORIN binary TTS frame into metadata + raw PCM16 bytes."""
    raw = bytes(frame)
    if len(raw) < BINARY_TTS_HEADER_SIZE:
        raise ValueError(
            f"Binary TTS frame too short: expected at least {BINARY_TTS_HEADER_SIZE} bytes, got {len(raw)}"
        )
    magic, epoch, chunk_seq, sample_rate = struct.unpack(
        BINARY_TTS_HEADER_FMT,
        raw[:BINARY_TTS_HEADER_SIZE],
    )
    if magic != BINARY_TTS_MAGIC:
        raise ValueError(f"Invalid binary TTS frame magic: {magic!r}")
    return BinaryTTSFrame(
        epoch=epoch,
        chunk_seq=chunk_seq,
        sample_rate=sample_rate,
        pcm_bytes=raw[BINARY_TTS_HEADER_SIZE:],
    )


def build_tts_meta_event(
    chunk_event: Mapping[str, Any],
    *,
    turn_id: str | None = None,
) -> dict[str, Any]:
    """Build the lightweight JSON metadata frame paired with a binary PCM frame."""
    epoch = int(chunk_event.get("audio_epoch") or chunk_event.get("epoch") or 0)
    meta: dict[str, Any] = {
        "type": "tts.meta",
        "epoch": epoch,
        "audio_epoch": epoch,
        "chunk_seq": int(chunk_event.get("chunk_seq") or 0),
        "sample_rate": int(chunk_event.get("sample_rate") or 24000),
        "duration_ms": int(chunk_event.get("duration_ms") or 0),
        "clean_text": str(chunk_event.get("clean_text") or ""),
        "word_timings": list(chunk_event.get("word_timings") or []),
        "provider": str(chunk_event.get("provider") or ""),
    }
    if chunk_event.get("model_id"):
        meta["model_id"] = str(chunk_event["model_id"])
    if chunk_event.get("is_continuation"):
        meta["is_continuation"] = True
    if turn_id is not None:
        meta["turn_id"] = turn_id
    return meta


def _parse_bool_flag(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in {"1", "true", "yes", "on"}:
            return True
        if norm in {"0", "false", "no", "off"}:
            return False
    return default


def resolve_chat_application(services: Any) -> Any:
    """Resolve ChatApplication from ApiServices or test doubles."""
    if services is None:
        return None
    for attr in ("conversation_application", "chat", "chat_application"):
        candidate = getattr(services, attr, None)
        if candidate is not None:
            return candidate
    return None


class LiveSessionOrchestrator:
    """Backend-driven full-duplex orchestrator for Live Voice WebSocket sessions.

    Active only when the client explicitly negotiates ``orchestration: "server"``
    via a ``config`` frame. Legacy clients (e.g. ``mobile/src/api/liveVoiceSocket.ts``)
    remain in ``orchestration: "client"`` with ``binary_tts = False``.
    """

    def __init__(
        self,
        *,
        session: LiveVoiceSession,
        conversation_id: str,
        user_id: str | None,
        app_service: Any,
        send_json: Callable[[dict[str, Any]], Awaitable[None]],
        transcribe_fn: Callable[[bytes, int, str], Awaitable[str]],
        enqueue_speak_fn: Callable[[str, int, str | None], Awaitable[asyncio.Task[Any] | None]],
        cancel_tts_fn: Callable[[], None],
        schedule_engine_cancel_fn: Callable[[str, int], None],
        on_barge_in_clear: Callable[[BargeInResult], Awaitable[None]],
        poll_interval_s: float = 0.025,
        barge_in_sustained_frames: int = 3,
        barge_in_window_size: int = 5,
        observe_timeout_s: float = 600.0,
        playback_idle_watchdog_min_s: float = 2.0,
        playback_idle_watchdog_margin_s: float = 1.5,
        fast_responder: Any = None,
        fast_target: FastVoiceTarget | None = None,
        fast_target_fn: Callable[[], FastVoiceTarget | None] | None = None,
        fast_turn_fn: Callable[..., AsyncIterator[Any]] | None = None,
        fast_messages_fn: Callable[[str, str], list[dict[str, str]]] | None = None,
        record_fast_turn_fn: Callable[..., Any] | None = None,
        engine: Any = None,
        secret_cipher: Any = None,
        on_config_updated: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self.session = session
        self.conversation_id = conversation_id
        self.user_id = user_id
        self.app_service = app_service
        self._send_json = send_json
        self._transcribe_fn = transcribe_fn
        self._enqueue_speak_fn = enqueue_speak_fn
        self._cancel_tts_fn = cancel_tts_fn
        self._schedule_engine_cancel_fn = schedule_engine_cancel_fn
        self._on_barge_in_clear = on_barge_in_clear
        self.poll_interval_s = max(0.005, float(poll_interval_s))
        self.barge_in_sustained_frames = max(1, int(barge_in_sustained_frames))
        self.barge_in_window_size = max(self.barge_in_sustained_frames, int(barge_in_window_size))
        self.observe_timeout_s = max(1.0, float(observe_timeout_s))
        self.playback_idle_watchdog_min_s = max(0.01, float(playback_idle_watchdog_min_s))
        self.playback_idle_watchdog_margin_s = max(0.0, float(playback_idle_watchdog_margin_s))
        self._fast_responder = fast_responder
        self._fast_target = fast_target
        self._fast_target_fn = fast_target_fn
        self._fast_turn_fn = fast_turn_fn
        self._fast_messages_fn = fast_messages_fn
        self._record_fast_turn_fn = record_fast_turn_fn
        self._engine = engine
        self._secret_cipher = secret_cipher
        self._on_config_updated = on_config_updated

        self.orchestration: str = "client"
        self.binary_tts: bool = False
        self.state: LiveState = LiveState.CONNECTING
        self.active_turn_id: str | None = None
        self.voice_llm_provider: str | None = None
        self.voice_llm_model: str | None = None

        self.pending_barge_receipt: str | None = None
        self.pending_truncated_text: str = ""
        self.pending_unspoken_text: str = ""

        self._last_emitted_state_key: tuple[LiveState, int, str | None] | None = None
        self._ducked_epoch: int | None = None
        self._last_cursor: int | str = 0
        self._has_cursor: bool = False

        self._barge_in_enabled: bool = True
        self._last_vad_state: bool | None = None
        self._silence_ms: int = 0
        self._eou_required_silence_ms: int = 0
        self._speech_during_stt: bool = False
        self._barge_in_window: deque[bool] = deque(maxlen=self.barge_in_window_size)
        self._barge_in_silence_streak: int = 0
        self._pre_roll_frames: deque[bytes] = deque(maxlen=12)
        self._listening_pre_roll: deque[bytes] = deque(maxlen=14)
        self._listening_voiced_streak: int = 0
        self._last_playback_chunk_seq: int = 0
        self._last_playback_played_ms: int = 0

        self._client_playback_idle_epoch: int | None = None
        self._last_tts_finished_at: float = 0.0
        self._first_tts_audio_ts_by_epoch: dict[int, float] = {}
        self._last_eou_silence_ms: float = 0.0
        self._last_stt_ms: float = 0.0

        self._turn_done_awaiting_idle: bool = False
        self._playback_idle_watchdog_task: asyncio.Task[Any] | None = None
        self._observe_turn_task: asyncio.Task[Any] | None = None
        self._fast_turn_task: asyncio.Task[Any] | None = None
        self._fast_cancel_event: threading.Event | None = None
        self._active_turn_is_fast: bool = False
        self._pending_persist_task: asyncio.Task[Any] | None = None
        self._vad_eou_task: asyncio.Task[Any] | None = None
        self._speculative_stt_task: asyncio.Task[Any] | None = None
        self._speculative_stt_voiced_len: int = 0
        self._speech_end_lock: asyncio.Lock = asyncio.Lock()
        self._turn_tts_tasks: set[asyncio.Task[Any]] = set()
        self._closed: bool = False

    @property
    def is_server_orchestrated(self) -> bool:
        return self.orchestration == "server"

    @property
    def effective_user_id(self) -> str:
        return str(self.user_id or "")

    def on_first_tts_audio(self, epoch: int, monotonic_ts: float | None = None) -> None:
        """Record the monotonic timestamp when the first TTS audio frame is emitted for ``epoch``."""
        ep = int(epoch)
        if ep not in self._first_tts_audio_ts_by_epoch:
            self._first_tts_audio_ts_by_epoch[ep] = (
                time.monotonic() if monotonic_ts is None else float(monotonic_ts)
            )
            if len(self._first_tts_audio_ts_by_epoch) > 16:
                for old_ep in sorted(self._first_tts_audio_ts_by_epoch.keys())[:-16]:
                    self._first_tts_audio_ts_by_epoch.pop(old_ep, None)

    def on_tts_audio_sent(self, epoch: int, monotonic_ts: float | None = None) -> None:
        """Record actual TTS audio emission for ``epoch`` and invalidate any stale playback_idle."""
        ep = int(epoch)
        if self._client_playback_idle_epoch == ep:
            self._client_playback_idle_epoch = None
        self.on_first_tts_audio(ep, monotonic_ts=monotonic_ts)

    def _assistant_idle_for_s(self) -> float | None:
        if self.state == LiveState.SPEAKING:
            return 0.0
        if self._last_tts_finished_at <= 0.0:
            return None
        return max(0.0, time.monotonic() - self._last_tts_finished_at)

    async def set_state(
        self,
        new_state: LiveState,
        *,
        turn_id: str | None = None,
        update_turn_id: bool = False,
    ) -> None:
        prev_state = self.state
        if update_turn_id:
            self.active_turn_id = turn_id
        self.state = new_state
        if prev_state == LiveState.SPEAKING and new_state == LiveState.LISTENING:
            self._last_tts_finished_at = time.monotonic()
        if not self.is_server_orchestrated:
            return
        effective_turn_id = self.active_turn_id
        epoch = self.session.audio_epoch
        key = (new_state, epoch, effective_turn_id)
        if key == self._last_emitted_state_key:
            return
        self._last_emitted_state_key = key
        await self._send_json(
            {
                "type": "session.state",
                "state": new_state.value,
                "epoch": epoch,
                "turn_id": effective_turn_id,
            }
        )

    async def apply_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Apply live configuration changes (voice/style/VAD/EOU/barge-in/fast-LLM) without reconnecting."""
        was_server = self.is_server_orchestrated
        if "orchestration" in payload and payload.get("orchestration") is not None:
            raw_orch = str(payload.get("orchestration") or "").strip().lower()
            if raw_orch in {"server", "client"}:
                self.orchestration = raw_orch
        if "binary_tts" in payload:
            self.binary_tts = _parse_bool_flag(payload.get("binary_tts"), self.binary_tts)
        if "barge_in" in payload and payload.get("barge_in") is not None:
            self._barge_in_enabled = _parse_bool_flag(payload.get("barge_in"), self._barge_in_enabled)

        if "sensitivity" in payload and payload.get("sensitivity") is not None:
            try:
                sens = float(payload["sensitivity"])
                self.session.vad_detector.configure(sensitivity=sens)
            except (TypeError, ValueError):
                pass

        if "end_silence_ms" in payload and payload.get("end_silence_ms") is not None:
            try:
                end_ms = int(round(float(payload["end_silence_ms"])))
                self.session.eou_detector.configure(end_silence_ms=end_ms)
            except (TypeError, ValueError):
                pass

        if "voice_llm_provider" in payload:
            raw_llm_prov = str(payload.get("voice_llm_provider") or "").strip().lower()
            self.voice_llm_provider = raw_llm_prov or None
        if "voice_llm_model" in payload:
            raw_llm_model = str(payload.get("voice_llm_model") or "").strip()
            self.voice_llm_model = raw_llm_model or None

        updated = self.session.update_config(payload)

        if self._on_config_updated is not None:
            try:
                res = self._on_config_updated(payload)
                if inspect.isawaitable(res):
                    await res
            except Exception:  # noqa: BLE001
                logger.debug("on_config_updated hook failed", exc_info=True)

        if self.is_server_orchestrated and (not was_server or self.state == LiveState.CONNECTING):
            self.state = LiveState.LISTENING

        config_event: dict[str, Any] = {
            "type": "config.updated",
            "voice_config": updated.to_dict(),
            "audio_epoch": self.session.audio_epoch,
            "orchestration": self.orchestration,
            "binary_tts": self.binary_tts,
            "barge_in": self._barge_in_enabled,
            "end_silence_ms": self.session.eou_detector.normal_timeout_ms,
            "voice_llm_provider": self.voice_llm_provider,
            "voice_llm_model": self.voice_llm_model,
            "state": self.state.value,
        }
        await self._send_json(config_event)

        if self.is_server_orchestrated and not was_server:
            await self.set_state(LiveState.LISTENING)
        return config_event

    def record_playback_progress(self, *, chunk_seq: int, played_ms: int) -> None:
        self._last_playback_chunk_seq = max(0, int(chunk_seq))
        self._last_playback_played_ms = max(0, int(played_ms))

    async def handle_playback_idle(self, epoch: int | None = None) -> None:
        if not self.is_server_orchestrated:
            return
        target_epoch = self.session.audio_epoch if epoch is None else int(epoch)
        if target_epoch != self.session.audio_epoch:
            return
        if not self._turn_done_awaiting_idle:
            # Never drop an early playback_idle: remember it for when the turn finishes.
            self._client_playback_idle_epoch = target_epoch
            return
        has_active_tts = any(not t.done() for t in self._turn_tts_tasks)
        if not has_active_tts and self.state == LiveState.SPEAKING:
            self._cancel_playback_idle_watchdog()
            self._turn_done_awaiting_idle = False
            self._client_playback_idle_epoch = None
            await self.set_state(LiveState.LISTENING)

    async def _finish_speaking_turn(self, target_epoch: int, dispatched_any: bool) -> None:
        if dispatched_any and self.state == LiveState.SPEAKING:
            if self._client_playback_idle_epoch == target_epoch:
                self._client_playback_idle_epoch = None
                self._turn_done_awaiting_idle = False
                self._cancel_playback_idle_watchdog()
                await self.set_state(LiveState.LISTENING)
            else:
                self._turn_done_awaiting_idle = True
                expected_duration_ms = self.session.ledger.total_duration_ms(target_epoch)
                self._schedule_playback_idle_watchdog(target_epoch, expected_duration_ms)
        else:
            self._client_playback_idle_epoch = None
            await self.set_state(LiveState.LISTENING)

    def _schedule_playback_idle_watchdog(self, target_epoch: int, expected_duration_ms: int) -> None:
        self._cancel_playback_idle_watchdog()
        delay_s = max(
            self.playback_idle_watchdog_min_s,
            (max(0, int(expected_duration_ms)) / 1000.0) + self.playback_idle_watchdog_margin_s,
        )

        async def _watchdog() -> None:
            try:
                await asyncio.sleep(delay_s)
                if (
                    not self._closed
                    and self.session.audio_epoch == target_epoch
                    and self.state == LiveState.SPEAKING
                    and self._turn_done_awaiting_idle
                ):
                    self._turn_done_awaiting_idle = False
                    await self.set_state(LiveState.LISTENING)
            except asyncio.CancelledError:
                return

        self._playback_idle_watchdog_task = asyncio.create_task(_watchdog())

    def _cancel_playback_idle_watchdog(self) -> None:
        task = self._playback_idle_watchdog_task
        self._playback_idle_watchdog_task = None
        if task is not None and not task.done():
            task.cancel()

    async def reset_audio_state(self) -> None:
        """Reset server-side VAD/EOU/barge-in/watchdog state and return to LISTENING."""
        self._cancel_playback_idle_watchdog()
        self._turn_done_awaiting_idle = False
        self._client_playback_idle_epoch = None
        if self._vad_eou_task is not None and not self._vad_eou_task.done():
            self._vad_eou_task.cancel()
        self._vad_eou_task = None
        self._cancel_speculative_stt()
        self._silence_ms = 0
        self._eou_required_silence_ms = 0
        self._speech_during_stt = False
        self._last_vad_state = None
        self._barge_in_window.clear()
        self._barge_in_silence_streak = 0
        self._pre_roll_frames.clear()
        self._listening_pre_roll.clear()
        self._listening_voiced_streak = 0
        self._ducked_epoch = None
        self._cancel_turn_tts_tasks()
        self._cancel_tts_fn()
        self.session.vad_detector.reset()
        self.session.clear_pcm_input()
        if self.is_server_orchestrated:
            await self.set_state(LiveState.LISTENING)

    def _consume_pcm_prefix(self, n_bytes: int) -> None:
        """Remove only the prefix of session.pcm_input_buffer already sent to STT."""
        if n_bytes <= 0:
            return
        buf = self.session.pcm_input_buffer
        if n_bytes >= len(buf):
            self.session.clear_pcm_input()
        else:
            del buf[:n_bytes]
            self.session._cached_stt_pcm_len = 0
            self.session._cached_stt_transcript = ""

    async def handle_binary_audio(self, pcm_frame: bytes, *, sample_rate: int = 16000) -> None:
        """Process incoming 16 kHz PCM16 frames in server-orchestrated full-duplex mode."""
        is_assistant_speaking = self.state == LiveState.SPEAKING
        is_assistant_active = self.state in {LiveState.SPEAKING, LiveState.THINKING}
        # Never apply ducking_multiplier during THINKING; only during active SPEAKING.
        is_voice = self.session.vad_detector.is_speech(
            pcm_frame,
            is_assistant_speaking=is_assistant_speaking,
        )

        if is_assistant_active:
            if not self._barge_in_enabled:
                if self._ducked_epoch is not None:
                    await self._emit_audio_unduck()
                self._barge_in_window.clear()
                self._barge_in_silence_streak = 0
                self._pre_roll_frames.clear()
            else:
                self._pre_roll_frames.append(pcm_frame)
                self._barge_in_window.append(is_voice)
                voiced_in_window = sum(1 for v in self._barge_in_window if v)

                if is_voice:
                    self._barge_in_silence_streak = 0
                    if voiced_in_window >= 2:
                        await self._emit_audio_duck()
                    if voiced_in_window >= self.barge_in_sustained_frames:
                        buffered = b"".join(self._pre_roll_frames)
                        self._barge_in_window.clear()
                        self._barge_in_silence_streak = 0
                        self._pre_roll_frames.clear()
                        barge = await self.handle_barge_in(
                            epoch=self.session.audio_epoch,
                            chunk_seq=self._last_playback_chunk_seq,
                            played_ms=float(self._last_playback_played_ms),
                        )
                        if not barge.ignored_stale_epoch:
                            self.session.clear_pcm_input()
                            self.session.append_pcm_input(buffered)
                            self._silence_ms = 0
                            self._eou_required_silence_ms = 0
                            await self.set_state(LiveState.USER_SPEAKING)
                else:
                    self._barge_in_silence_streak += 1
                    if self._ducked_epoch is not None and (
                        voiced_in_window == 0 or self._barge_in_silence_streak >= 3
                    ):
                        await self._emit_audio_unduck()
        else:
            if self._ducked_epoch is not None:
                await self._emit_audio_unduck()
            self._barge_in_window.clear()
            self._barge_in_silence_streak = 0
            if is_voice:
                if self.state in {LiveState.LISTENING, LiveState.INTERRUPTED, LiveState.ERROR}:
                    self._listening_voiced_streak += 1
                    prob = self.session.vad_detector.frame_probability(pcm_frame, freeze_floor=True)
                    if self._listening_voiced_streak >= 2 or prob >= 0.72:
                        self.session.clear_pcm_input()
                        if self._listening_pre_roll:
                            pre_roll_bytes = b"".join(self._listening_pre_roll)
                            self._listening_pre_roll.clear()
                            self.session.append_pcm_input(pre_roll_bytes)
                        self.session.append_pcm_input(pcm_frame)
                        self._silence_ms = 0
                        self._eou_required_silence_ms = 0
                        self._listening_voiced_streak = 0
                        await self.set_state(LiveState.USER_SPEAKING)
                    else:
                        self._listening_pre_roll.append(pcm_frame)
                else:
                    if self.state == LiveState.PROCESSING_STT:
                        self._speech_during_stt = True
                    self.session.append_pcm_input(pcm_frame)
                    self._silence_ms = 0
                    self._eou_required_silence_ms = 0
                    self._cancel_speculative_stt()
            else:
                self._listening_voiced_streak = 0
                if self.state in {LiveState.LISTENING, LiveState.INTERRUPTED, LiveState.ERROR}:
                    self._listening_pre_roll.append(pcm_frame)
                else:
                    frame_ms = max(1, int(round(len(pcm_frame) / 2 / max(8000, sample_rate) * 1000.0)))
                    if self.state == LiveState.PROCESSING_STT:
                        # H6: keep counting silence while STT is in flight.
                        self._silence_ms += frame_ms
                    elif self.state == LiveState.USER_SPEAKING:
                        if self._eou_required_silence_ms == 0:
                            self.session.append_pcm_input(pcm_frame)
                        self._silence_ms += frame_ms
                        required_silence = max(
                            self.session.eou_detector.fast_timeout_ms,
                            self._eou_required_silence_ms,
                        )
                        if (
                            self._silence_ms >= required_silence
                            and (self._vad_eou_task is None or self._vad_eou_task.done())
                        ):
                            sil_snapshot = self._silence_ms
                            self._vad_eou_task = asyncio.create_task(
                                self._finalize_vad_utterance(
                                    sample_rate=sample_rate,
                                    silence_ms=sil_snapshot,
                                )
                            )

        if is_voice != self._last_vad_state:
            self._last_vad_state = is_voice
            await self._send_json(
                {
                    "type": "vad.frame",
                    "is_speech": is_voice,
                    "buffered_bytes": len(self.session.pcm_input_buffer),
                }
            )

    def _cancel_speculative_stt(self) -> None:
        task = self._speculative_stt_task
        self._speculative_stt_task = None
        self._speculative_stt_voiced_len = 0
        if task is not None and not task.done():
            task.cancel()

    async def _run_speculative_stt(self, pcm_snapshot: bytes, sample_rate: int) -> tuple[int, str] | None:
        try:
            text = await self._transcribe_fn(pcm_snapshot, sample_rate, "")
            return (len(pcm_snapshot), str(text or ""))
        except asyncio.CancelledError:
            return None
        except Exception:  # noqa: BLE001
            return None

    async def _finalize_vad_utterance(self, *, sample_rate: int, silence_ms: int) -> None:
        try:
            await self.handle_audio_speech_end(
                pcm_payload=bytes(self.session.pcm_input_buffer),
                sample_rate=sample_rate,
                transcript_hint="",
                silence_ms=silence_ms,
                has_inline_pcm=False,
                echo_threshold=0.65,
                strong_barge_in_energy=False,
            )
        except asyncio.CancelledError:
            return

    async def _emit_audio_duck(self, *, epoch: int | None = None) -> None:
        target_epoch = self.session.audio_epoch if epoch is None else int(epoch)
        if self._ducked_epoch == target_epoch:
            return
        self._ducked_epoch = target_epoch
        await self._send_json({"type": "audio.duck", "epoch": target_epoch, "ducked": True})

    async def _emit_audio_unduck(self) -> None:
        if self._ducked_epoch is None:
            return
        epoch = self._ducked_epoch
        self._ducked_epoch = None
        await self._send_json({"type": "audio.duck", "epoch": epoch, "ducked": False})

    async def handle_barge_in(
        self,
        *,
        epoch: int,
        chunk_seq: int = 0,
        played_ms: float = 0.0,
    ) -> BargeInResult:
        """Full 3-stage server barge-in: validate epoch -> duck -> clear/cancel TTS & turn -> store receipt."""
        # H2: check stale epoch FIRST before cancelling observer, TTS, turn or sending audio.clear.
        has_ledger_chunks = self.session.ledger.has_chunks_for_epoch(self.session.audio_epoch)
        barge = self.session.ledger.on_barge_in(
            epoch=epoch,
            chunk_seq=chunk_seq,
            played_ms=played_ms,
        )
        if barge.ignored_stale_epoch:
            return barge

        if self.is_server_orchestrated:
            await self._emit_audio_duck(epoch=barge.previous_epoch)

        self._cancel_playback_idle_watchdog()
        self._turn_done_awaiting_idle = False
        self._client_playback_idle_epoch = None
        self._listening_pre_roll.clear()
        self._listening_voiced_streak = 0
        self._cancel_fast_turn_task()
        self._cancel_observe_turn_task()
        self._cancel_turn_tts_tasks()
        self._cancel_tts_fn()
        self.session.continuity_engine.reset()
        await self._on_barge_in_clear(barge)

        if self.session.voice_config.tts_provider == "libra_local":
            self._schedule_engine_cancel_fn("libra_tts", barge.previous_epoch)
        if self.session.voice_config.stt_provider == "cohere_local":
            self._schedule_engine_cancel_fn("cohere_stt", barge.previous_epoch)

        turn_to_cancel = self.active_turn_id
        was_fast_turn = self._active_turn_is_fast
        self.active_turn_id = None
        self._active_turn_is_fast = False
        if turn_to_cancel and not was_fast_turn and self.app_service is not None:
            cancel_fn = getattr(self.app_service, "cancel", None)
            if callable(cancel_fn):
                try:
                    await run_in_threadpool(
                        cancel_fn,
                        self.conversation_id,
                        self.effective_user_id,
                    )
                except Exception:  # noqa: BLE001
                    pass

        # H3: do not record a receipt if nothing was played or registered in the interrupted epoch,
        # and cap receipt length at 1500 chars.
        if barge.system_receipt and (barge.played_ms > 0 or has_ledger_chunks):
            self.pending_barge_receipt = barge.system_receipt[:1500]
            self.pending_truncated_text = barge.truncated_text
            self.pending_unspoken_text = barge.unspoken_text
        else:
            self.pending_barge_receipt = None
            self.pending_truncated_text = ""
            self.pending_unspoken_text = ""

        self._last_playback_chunk_seq = 0
        self._last_playback_played_ms = 0
        self._ducked_epoch = None

        if self.is_server_orchestrated:
            await self.set_state(LiveState.INTERRUPTED)

        return barge

    async def handle_audio_speech_end(
        self,
        *,
        pcm_payload: bytes,
        sample_rate: int,
        transcript_hint: str,
        silence_ms: int,
        has_inline_pcm: bool,
        echo_threshold: float,
        strong_barge_in_energy: bool,
    ) -> None:
        """Run STT + anti-eco + PT-BR EOU, and when complete trigger a voice turn."""
        async with self._speech_end_lock:
            if not has_inline_pcm and not transcript_hint:
                if not self.session.pcm_input_buffer:
                    return
                if pcm_payload and len(self.session.pcm_input_buffer) < len(pcm_payload):
                    pcm_payload = bytes(self.session.pcm_input_buffer)

            self._speech_during_stt = False
            silence_before_stt = self._silence_ms
            await self.set_state(LiveState.PROCESSING_STT)
            pcm_len_sent = 0 if has_inline_pcm else len(pcm_payload)
            stt_ms = 0.0

            if pcm_payload and not transcript_hint:
                spec_task = self._speculative_stt_task
                spec_used = False
                if not has_inline_pcm and spec_task is not None and not self._speech_during_stt:
                    spec_t0 = time.monotonic()
                    try:
                        spec_res = await spec_task
                    except asyncio.CancelledError:
                        spec_res = None
                    except Exception:  # noqa: BLE001
                        spec_res = None
                    finally:
                        self._speculative_stt_task = None
                        self._speculative_stt_voiced_len = 0
                    if spec_res is not None and not self._speech_during_stt:
                        spec_len, spec_text = spec_res
                        if spec_len > 0 and spec_len <= len(pcm_payload):
                            transcript = spec_text
                            stt_ms = (time.monotonic() - spec_t0) * 1000.0
                            self.session._cached_stt_pcm_len = pcm_len_sent
                            self.session._cached_stt_transcript = transcript
                            spec_used = True
                if spec_used:
                    pass
                elif (
                    not has_inline_pcm
                    and self.session._cached_stt_transcript
                    and len(pcm_payload) == self.session._cached_stt_pcm_len
                ):
                    transcript = self.session._cached_stt_transcript
                else:
                    await self._send_json(
                        {
                            "type": "stt.processing",
                            "provider": self.session.voice_config.stt_provider,
                            "audio_ms": int(len(pcm_payload) / 2 / max(1, sample_rate) * 1000),
                        }
                    )
                    stt_t0 = time.monotonic()
                    try:
                        transcript = await self._transcribe_fn(pcm_payload, sample_rate, transcript_hint)
                    except Exception as exc:  # noqa: BLE001
                        self._consume_pcm_prefix(pcm_len_sent)
                        self._eou_required_silence_ms = 0
                        to_event = getattr(exc, "to_event", None)
                        if callable(to_event):
                            await self._send_json(to_event("stt.error"))
                        else:
                            await self._send_json(
                                {
                                    "type": "stt.error",
                                    "code": "stt_failed",
                                    "message": str(exc),
                                    "retryable": True,
                                }
                            )
                        await self.set_state(LiveState.LISTENING)
                        return
                    stt_ms = (time.monotonic() - stt_t0) * 1000.0
                    if not has_inline_pcm:
                        self.session._cached_stt_pcm_len = pcm_len_sent
                        self.session._cached_stt_transcript = transcript
            else:
                transcript = transcript_hint

            if not transcript.strip():
                self._consume_pcm_prefix(pcm_len_sent)
                self._silence_ms = 0
                self._eou_required_silence_ms = 0
                await self._send_json({"type": "stt.empty", "audio_epoch": self.session.audio_epoch})
                await self.set_state(LiveState.LISTENING)
                return

            if is_echo_of_recent_tts(
                transcript,
                self.session.recent_tts_texts,
                threshold=echo_threshold,
                has_strong_barge_in_energy=strong_barge_in_energy,
                assistant_idle_for_s=self._assistant_idle_for_s(),
            ):
                self._consume_pcm_prefix(pcm_len_sent)
                self._silence_ms = 0
                self._eou_required_silence_ms = 0
                await self._send_json(
                    {
                        "type": "vad.echo_discarded",
                        "text": transcript,
                        "audio_epoch": self.session.audio_epoch,
                    }
                )
                await self.set_state(LiveState.LISTENING)
                return

            new_speech_during_stt = (
                self._speech_during_stt
                or (not has_inline_pcm and len(self.session.pcm_input_buffer) > pcm_len_sent)
                or (silence_before_stt > 0 and self._silence_ms == 0)
            )
            effective_silence_ms = (
                silence_ms if new_speech_during_stt else max(silence_ms, self._silence_ms)
            )
            eou = self.session.eou_detector.evaluate(transcript, silence_ms=effective_silence_ms)
            if not eou.is_end_of_utterance:
                # H6 / P0-5: record required silence threshold only when no new speech arrived
                # during PROCESSING_STT; if new speech arrived, keep 0 so it accumulates cleanly.
                if new_speech_during_stt:
                    self._eou_required_silence_ms = 0
                else:
                    self._eou_required_silence_ms = int(eou.required_silence_ms)
                await self._send_json(
                    {
                        "type": "vad.eou_wait",
                        "is_end_of_utterance": False,
                        "required_silence_ms": eou.required_silence_ms,
                        "silence_ms": eou.silence_ms,
                        "detected_hold_marker": eou.detected_hold_marker,
                        "partial_text": transcript,
                        "audio_epoch": self.session.audio_epoch,
                    }
                )
                await self.set_state(LiveState.USER_SPEAKING)
                return

            # M5: remove only the bytes already sent to STT, preserving any new speech captured during STT.
            self._consume_pcm_prefix(pcm_len_sent)
            self._silence_ms = 0
            self._eou_required_silence_ms = 0
            self._speech_during_stt = False
            self._last_eou_silence_ms = float(silence_before_stt if silence_before_stt > 0 else silence_ms)
            self._last_stt_ms = float(stt_ms)
            await self.handle_user_utterance(
                transcript,
                is_end_of_utterance=True,
                provider=self.session.voice_config.stt_provider,
                model_id=self.session.voice_config.stt_model,
                t_vad_silence_ms=float(effective_silence_ms),
                t_stt_ms=float(stt_ms),
            )

    async def handle_browser_user_utterance(
        self,
        text: str,
        *,
        skip_echo_check: bool = False,
        strong_barge_in_energy: bool = False,
        echo_threshold: float = 0.65,
    ) -> None:
        """Accept direct text utterances (e.g. Web Speech API STT + server orchestration)."""
        if self.state == LiveState.PROCESSING_STT:
            return
        cleaned = str(text or "").strip()[:4000]
        if not cleaned:
            await self._send_json({"type": "stt.empty", "audio_epoch": self.session.audio_epoch})
            await self.set_state(LiveState.LISTENING)
            return

        if not skip_echo_check and is_echo_of_recent_tts(
            cleaned,
            self.session.recent_tts_texts,
            threshold=echo_threshold,
            has_strong_barge_in_energy=strong_barge_in_energy,
            assistant_idle_for_s=self._assistant_idle_for_s(),
        ):
            await self._send_json(
                {
                    "type": "vad.echo_discarded",
                    "text": cleaned,
                    "audio_epoch": self.session.audio_epoch,
                }
            )
            if self.state not in {LiveState.SPEAKING, LiveState.THINKING}:
                await self.set_state(LiveState.LISTENING)
            return

        if self.state in {LiveState.SPEAKING, LiveState.THINKING}:
            await self.handle_barge_in(
                epoch=self.session.audio_epoch,
                chunk_seq=self._last_playback_chunk_seq,
                played_ms=float(self._last_playback_played_ms),
            )

        await self.handle_user_utterance(
            cleaned,
            is_end_of_utterance=True,
            provider="browser",
            model_id="web-speech",
        )

    def _resolve_fast_target(self) -> FastVoiceTarget | None:
        if self._fast_target_fn is not None:
            try:
                resolved = self._fast_target_fn()
                if resolved is not None:
                    return resolved
            except Exception:  # noqa: BLE001
                logger.debug("fast_target_fn failed", exc_info=True)
        return self._fast_target

    def _build_fast_messages(
        self,
        transcript: str,
        *,
        interrupted_receipt: str = "",
    ) -> list[dict[str, str]]:
        if self._fast_messages_fn is not None:
            return self._fast_messages_fn(transcript, interrupted_receipt)
        return build_compact_voice_messages(
            self._engine,
            user_id=self.effective_user_id,
            conversation_id=self.conversation_id,
            user_text=transcript,
            interrupted_receipt=interrupted_receipt,
            preserve_libra_tags=self._should_preserve_libra_tags(),
        )

    def _schedule_fast_persist(
        self,
        *,
        user_text: str,
        assistant_text: str,
        provider: str,
        model_id: str,
        idempotency_key: str,
        state: str = "completed",
        interrupted: bool = False,
    ) -> None:
        persist_fn = self._record_fast_turn_fn
        if persist_fn is None and self.app_service is not None:
            candidate = getattr(self.app_service, "record_fast_voice_turn", None)
            if callable(candidate):
                persist_fn = candidate
        if persist_fn is None:
            return

        async def _persist() -> None:
            try:
                if inspect.iscoroutinefunction(persist_fn):
                    await persist_fn(
                        self.effective_user_id,
                        self.conversation_id,
                        user_text=user_text,
                        assistant_text=assistant_text,
                        provider=provider,
                        model_id=model_id,
                        idempotency_key=idempotency_key,
                        state=state,
                        interrupted=interrupted,
                    )
                else:
                    res = await run_in_threadpool(
                        persist_fn,
                        self.effective_user_id,
                        self.conversation_id,
                        user_text=user_text,
                        assistant_text=assistant_text,
                        provider=provider,
                        model_id=model_id,
                        idempotency_key=idempotency_key,
                        state=state,
                        interrupted=interrupted,
                    )
                    if inspect.isawaitable(res):
                        await res
            except Exception:  # noqa: BLE001
                logger.warning("Failed to persist fast voice turn for %s", self.conversation_id, exc_info=True)

        self._pending_persist_task = asyncio.create_task(_persist())

    async def handle_user_utterance(
        self,
        transcript: str,
        *,
        is_end_of_utterance: bool = True,
        provider: str | None = None,
        model_id: str | None = None,
        t_vad_silence_ms: float = 0.0,
        t_stt_ms: float = 0.0,
    ) -> str | None:
        """Emit stt.transcript, route via Fast-Path LLM or ChatApplication, and stream speech."""
        cleaned = str(transcript or "").strip()[:4000]
        if not cleaned:
            await self.set_state(LiveState.LISTENING)
            return None

        if self._pending_persist_task is not None and not self._pending_persist_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(self._pending_persist_task), timeout=2.0)
            except Exception:  # noqa: BLE001
                pass

        self._cancel_playback_idle_watchdog()
        self._turn_done_awaiting_idle = False
        self._client_playback_idle_epoch = None
        self._cancel_fast_turn_task()
        self._cancel_observe_turn_task()
        target_epoch = self.session.audio_epoch
        self._first_tts_audio_ts_by_epoch.pop(target_epoch, None)

        await self._send_json(
            {
                "type": "stt.transcript",
                "is_end_of_utterance": bool(is_end_of_utterance),
                "text": cleaned,
                "audio_epoch": target_epoch,
                "provider": provider or self.session.voice_config.stt_provider,
                "model_id": model_id if model_id is not None else self.session.voice_config.stt_model,
                "orchestrated": True,
            }
        )

        interrupted_receipt = ""
        if self.pending_barge_receipt:
            receipt_text = self.pending_barge_receipt[:1500]
            interrupted_receipt = (self.pending_truncated_text or receipt_text).strip()
            self.pending_barge_receipt = None
            self.pending_truncated_text = ""
            self.pending_unspoken_text = ""
            outbound_message = f"{receipt_text}\n{cleaned}"
        else:
            outbound_message = cleaned

        turn_started_monotonic = time.monotonic()

        fast_target = self._resolve_fast_target()
        can_use_fast_path = (
            (self._fast_turn_fn is not None)
            or (self._fast_responder is not None and fast_target is not None)
        )
        if can_use_fast_path and should_escalate_to_full_agent(cleaned) is None:
            self.session.ledger.reset_for_new_turn()
            self._last_playback_chunk_seq = 0
            self._last_playback_played_ms = 0
            turn_id = f"fast-{uuid4().hex[:12]}"
            self.active_turn_id = turn_id
            self._active_turn_is_fast = True
            await self._send_json(
                {
                    "type": "turn.started",
                    "turn_id": turn_id,
                    "epoch": target_epoch,
                    "path": "fast",
                }
            )
            await self.set_state(LiveState.THINKING)
            self._fast_turn_task = asyncio.create_task(
                self._run_fast_voice_turn(
                    transcript=cleaned,
                    outbound_message=outbound_message,
                    interrupted_receipt=interrupted_receipt,
                    fast_target=fast_target,
                    target_epoch=target_epoch,
                    turn_id=turn_id,
                    turn_started_monotonic=turn_started_monotonic,
                    t_vad_silence_ms=t_vad_silence_ms,
                    t_stt_ms=t_stt_ms,
                )
            )
            return turn_id

        return await self._dispatch_full_agent_turn(
            outbound_message=outbound_message,
            target_epoch=target_epoch,
            turn_started_monotonic=turn_started_monotonic,
            t_vad_silence_ms=t_vad_silence_ms,
            t_stt_ms=t_stt_ms,
        )

    async def _dispatch_full_agent_turn(
        self,
        *,
        outbound_message: str,
        target_epoch: int,
        turn_started_monotonic: float,
        t_vad_silence_ms: float = 0.0,
        t_stt_ms: float = 0.0,
    ) -> str | None:
        if self.app_service is None or not callable(getattr(self.app_service, "send", None)):
            await self._send_json(
                {
                    "type": "error",
                    "code": "orchestrator_unavailable",
                    "message": "ChatApplication unavailable for server orchestration",
                }
            )
            await self.set_state(LiveState.ERROR)
            return None

        # H3: reset SpokenTranscriptLedger chunks for the new turn before starting app_service.send.
        self.session.ledger.reset_for_new_turn()
        self._last_playback_chunk_seq = 0
        self._last_playback_played_ms = 0
        self._client_playback_idle_epoch = None

        start_cursor = await self._capture_start_cursor()
        idempotency_key = f"live-{self.session.voice_session_key}-{target_epoch}-{uuid4().hex[:8]}"

        try:
            receipt = await run_in_threadpool(
                self._invoke_chat_send,
                outbound_message,
                idempotency_key,
            )
        except Exception as exc:  # noqa: BLE001
            await self._send_json(
                {
                    "type": "turn.failed",
                    "epoch": target_epoch,
                    "code": "turn_send_failed",
                    "message": str(exc),
                }
            )
            await self.set_state(LiveState.ERROR)
            return None

        turn_id = self._extract_turn_id(receipt)
        self.active_turn_id = turn_id
        self._active_turn_is_fast = False

        await self._send_json(
            {
                "type": "turn.started",
                "turn_id": turn_id,
                "epoch": target_epoch,
            }
        )
        await self.set_state(LiveState.THINKING)

        self._observe_turn_task = asyncio.create_task(
            self._observe_turn_and_speak(
                turn_id=turn_id,
                target_epoch=target_epoch,
                start_cursor=start_cursor,
                turn_started_monotonic=turn_started_monotonic,
                t_vad_silence_ms=t_vad_silence_ms,
                t_stt_ms=t_stt_ms,
            )
        )
        return turn_id

    async def _run_fast_voice_turn(
        self,
        *,
        transcript: str,
        outbound_message: str,
        interrupted_receipt: str,
        fast_target: FastVoiceTarget | None,
        target_epoch: int,
        turn_id: str,
        turn_started_monotonic: float,
        t_vad_silence_ms: float = 0.0,
        t_stt_ms: float = 0.0,
    ) -> None:
        cancel_event = threading.Event()
        self._fast_cancel_event = cancel_event
        dispatched_any = False
        persisted = False
        spoken_clauses: list[str] = []
        full_text_parts: list[str] = []
        t_llm_ttft_ms: float | None = None
        t_llm_first_clause_ms: float | None = None
        fast_provider = str(getattr(fast_target, "provider", "") or "")
        fast_model_id = str(getattr(fast_target, "model_id", "") or "")

        try:
            messages = await run_in_threadpool(
                self._build_fast_messages,
                transcript,
                interrupted_receipt=interrupted_receipt,
            )
            if self._closed or self.session.audio_epoch != target_epoch or cancel_event.is_set():
                return

            if self._fast_turn_fn is not None:
                event_stream = self._fast_turn_fn(
                    transcript=transcript,
                    messages=messages,
                    target=fast_target,
                    preserve_libra_tags=self._should_preserve_libra_tags(),
                    cancel_event=cancel_event,
                )
            else:
                assert self._fast_responder is not None and fast_target is not None
                event_stream = self._fast_responder.stream_turn(
                    target=fast_target,
                    messages=messages,
                    engine=self._engine,
                    user_id=self.effective_user_id,
                    secret_cipher=self._secret_cipher,
                    preserve_libra_tags=self._should_preserve_libra_tags(),
                    cancel_event=cancel_event,
                )

            async for event in event_stream:
                if self._closed or self.session.audio_epoch != target_epoch or cancel_event.is_set():
                    return

                if isinstance(event, FastTextDelta):
                    if t_llm_ttft_ms is None:
                        t_llm_ttft_ms = (time.monotonic() - turn_started_monotonic) * 1000.0
                    if event.delta:
                        full_text_parts.append(event.delta)

                elif isinstance(event, FastSpeakChunk):
                    if t_llm_ttft_ms is None:
                        t_llm_ttft_ms = (time.monotonic() - turn_started_monotonic) * 1000.0
                    if t_llm_first_clause_ms is None:
                        t_llm_first_clause_ms = (time.monotonic() - turn_started_monotonic) * 1000.0
                    preserve_tags = self._should_preserve_libra_tags()
                    clause = event.chunk.tts_text if preserve_tags else event.chunk.clean_text
                    if clause and clause.strip():
                        if await self._dispatch_spoken_clause(
                            clause,
                            target_epoch=target_epoch,
                            turn_id=turn_id,
                        ):
                            dispatched_any = True
                            spoken_clauses.append((event.chunk.clean_text or clause).strip())

                elif isinstance(event, FastEscalate):
                    if not dispatched_any:
                        self.active_turn_id = None
                        self._active_turn_is_fast = False
                        await self._dispatch_full_agent_turn(
                            outbound_message=outbound_message,
                            target_epoch=target_epoch,
                            turn_started_monotonic=turn_started_monotonic,
                            t_vad_silence_ms=t_vad_silence_ms,
                            t_stt_ms=t_stt_ms,
                        )
                        return
                    break

                elif isinstance(event, FastError):
                    if not dispatched_any:
                        self.active_turn_id = None
                        self._active_turn_is_fast = False
                        if self.app_service is not None and callable(getattr(self.app_service, "send", None)):
                            await self._dispatch_full_agent_turn(
                                outbound_message=outbound_message,
                                target_epoch=target_epoch,
                                turn_started_monotonic=turn_started_monotonic,
                                t_vad_silence_ms=t_vad_silence_ms,
                                t_stt_ms=t_stt_ms,
                            )
                        else:
                            await self._send_json(
                                {
                                    "type": "turn.failed",
                                    "turn_id": turn_id,
                                    "epoch": target_epoch,
                                    "code": "fast_turn_failed",
                                    "message": event.message,
                                }
                            )
                            await self.set_state(LiveState.LISTENING)
                        return
                    break

                elif isinstance(event, FastDone):
                    if event.provider:
                        fast_provider = event.provider
                    if event.model_id:
                        fast_model_id = event.model_id
                    if event.ttft_ms is not None and t_llm_ttft_ms is None:
                        t_llm_ttft_ms = float(event.ttft_ms)
                    if event.first_clause_ms is not None and t_llm_first_clause_ms is None:
                        t_llm_first_clause_ms = float(event.first_clause_ms)
                    final_text = (
                        event.full_text
                        or "".join(full_text_parts)
                        or " ".join(spoken_clauses)
                    ).strip()

                    await self._await_turn_tts_tasks(target_epoch)
                    if self._closed or self.session.audio_epoch != target_epoch:
                        return

                    if final_text:
                        self._schedule_fast_persist(
                            user_text=transcript,
                            assistant_text=final_text,
                            provider=fast_provider,
                            model_id=fast_model_id,
                            idempotency_key=f"fast-voice:{self.conversation_id}:{turn_id}",
                            state="completed",
                            interrupted=False,
                        )
                        persisted = True

                    if dispatched_any:
                        await self._await_turn_tts_tasks(target_epoch)
                        if self._closed or self.session.audio_epoch != target_epoch:
                            return

                    first_audio_ts = self._first_tts_audio_ts_by_epoch.get(target_epoch)
                    if first_audio_ts is not None:
                        llm_to_audio_ms = max(0.0, (first_audio_ts - turn_started_monotonic) * 1000.0)
                        t_tts_ttfa_ms: float | None = max(
                            0.0,
                            llm_to_audio_ms - (t_llm_first_clause_ms or 0.0),
                        )
                        t_total_e2e_ms = t_vad_silence_ms + t_stt_ms + llm_to_audio_ms
                    else:
                        t_tts_ttfa_ms = None
                        t_total_e2e_ms = (
                            t_vad_silence_ms
                            + t_stt_ms
                            + (t_llm_first_clause_ms or t_llm_ttft_ms or 0.0)
                        )

                    await self._send_json(
                        {
                            "type": "turn.metrics",
                            "turn_id": turn_id,
                            "epoch": target_epoch,
                            "path": "fast",
                            "provider": fast_provider,
                            "model_id": fast_model_id,
                            "t_vad_silence_ms": round(t_vad_silence_ms, 1),
                            "t_stt_ms": round(t_stt_ms, 1),
                            "t_llm_ttft_ms": round(t_llm_ttft_ms, 1) if t_llm_ttft_ms is not None else None,
                            "t_llm_first_clause_ms": (
                                round(t_llm_first_clause_ms, 1) if t_llm_first_clause_ms is not None else None
                            ),
                            "t_tts_ttfa_ms": round(t_tts_ttfa_ms, 1) if t_tts_ttfa_ms is not None else None,
                            "t_total_e2e_ms": round(t_total_e2e_ms, 1),
                        }
                    )

                    self.active_turn_id = None
                    self._active_turn_is_fast = False
                    await self._send_json(
                        {
                            "type": "turn.completed",
                            "turn_id": turn_id,
                            "epoch": target_epoch,
                            "status": "turn.completed",
                            "path": "fast",
                            "text": final_text,
                        }
                    )
                    await self._finish_speaking_turn(target_epoch, dispatched_any)
                    return

            # Stream ended without explicit FastDone (e.g., partial error after speaking)
            await self._await_turn_tts_tasks(target_epoch)
            if self._closed or self.session.audio_epoch != target_epoch:
                return
            if self.active_turn_id == turn_id:
                self.active_turn_id = None
            self._active_turn_is_fast = False
            final_partial = (
                " ".join(spoken_clauses) or "".join(full_text_parts)
            ).strip()
            await self._send_json(
                {
                    "type": "turn.completed",
                    "turn_id": turn_id,
                    "epoch": target_epoch,
                    "status": "turn.completed",
                    "path": "fast",
                    "text": final_partial,
                }
            )
            await self._finish_speaking_turn(target_epoch, dispatched_any)
        except asyncio.CancelledError:
            if self.active_turn_id == turn_id:
                self.active_turn_id = None
                self._active_turn_is_fast = False
            return
        except Exception as exc:  # noqa: BLE001
            logger.exception("Error while running fast voice turn %s", turn_id)
            if self.active_turn_id == turn_id:
                self.active_turn_id = None
            self._active_turn_is_fast = False
            if not self._closed and self.session.audio_epoch == target_epoch:
                if not dispatched_any:
                    if self.app_service is not None and callable(getattr(self.app_service, "send", None)):
                        await self._dispatch_full_agent_turn(
                            outbound_message=outbound_message,
                            target_epoch=target_epoch,
                            turn_started_monotonic=turn_started_monotonic,
                            t_vad_silence_ms=t_vad_silence_ms,
                            t_stt_ms=t_stt_ms,
                        )
                        return
                    try:
                        await self._send_json(
                            {
                                "type": "turn.failed",
                                "turn_id": turn_id,
                                "epoch": target_epoch,
                                "code": "fast_turn_failed",
                                "message": str(exc),
                            }
                        )
                        await self.set_state(LiveState.LISTENING)
                    except Exception:  # noqa: BLE001
                        pass
                else:
                    # P0-2: Audio for at least one clause was already dispatched.
                    # Never deadlock in SPEAKING: await pending TTS, emit turn.failed, and finish speaking.
                    try:
                        await self._await_turn_tts_tasks(target_epoch)
                    except Exception:  # noqa: BLE001
                        pass
                    if not self._closed and self.session.audio_epoch == target_epoch:
                        try:
                            await self._send_json(
                                {
                                    "type": "turn.failed",
                                    "turn_id": turn_id,
                                    "epoch": target_epoch,
                                    "code": "fast_turn_failed",
                                    "message": str(exc),
                                }
                            )
                        except Exception:  # noqa: BLE001
                            pass
                        try:
                            has_sent_audio = (
                                target_epoch in self._first_tts_audio_ts_by_epoch
                                or self.session.ledger.total_duration_ms(target_epoch) > 0
                            )
                            if has_sent_audio and self.state == LiveState.SPEAKING:
                                await self._finish_speaking_turn(target_epoch, True)
                            else:
                                await self.set_state(LiveState.LISTENING)
                        except Exception:  # noqa: BLE001
                            self._client_playback_idle_epoch = None
                            self._turn_done_awaiting_idle = False
                            self.state = LiveState.LISTENING
        finally:
            cancel_event.set()
            if self._fast_cancel_event is cancel_event:
                self._fast_cancel_event = None
            if self.active_turn_id == turn_id:
                self.active_turn_id = None
                self._active_turn_is_fast = False
            if not persisted and dispatched_any:
                truncated = (
                    self.pending_truncated_text
                    or " ".join(spoken_clauses)
                    or "".join(full_text_parts)
                ).strip()
                if truncated:
                    self._schedule_fast_persist(
                        user_text=transcript,
                        assistant_text=truncated,
                        provider=fast_provider,
                        model_id=fast_model_id,
                        idempotency_key=f"fast-voice:{self.conversation_id}:{turn_id}",
                        state="cancelled",
                        interrupted=True,
                    )

    def _invoke_chat_send(self, message: str, idempotency_key: str) -> Any:
        return self.app_service.send(
            user_id=self.effective_user_id,
            conversation_id=self.conversation_id,
            message=message,
            idempotency_key=idempotency_key,
            live_mode=True,
        )

    @staticmethod
    def _extract_turn_id(receipt: Any) -> str:
        if receipt is None:
            return f"turn-{uuid4().hex[:8]}"
        attr_val = getattr(receipt, "turn_id", None)
        if attr_val:
            return str(attr_val)
        if isinstance(receipt, Mapping) and receipt.get("turn_id"):
            return str(receipt["turn_id"])
        return str(receipt)

    async def _capture_start_cursor(self) -> int | str:
        get_fn = getattr(self.app_service, "get", None)
        if callable(get_fn):
            def _fetch_snapshot() -> Any:
                try:
                    return get_fn(
                        self.conversation_id,
                        self.effective_user_id,
                        message_limit=1,
                        activity_limit=1,
                    )
                except TypeError:
                    return get_fn(self.conversation_id, self.effective_user_id)

            try:
                snapshot = await run_in_threadpool(_fetch_snapshot)
                if isinstance(snapshot, Mapping):
                    cursor = snapshot.get("activity_cursor")
                    if cursor is not None:
                        self._last_cursor = cursor
                        self._has_cursor = True
                        return cursor
            except Exception:  # noqa: BLE001
                pass
        if self._has_cursor:
            return self._last_cursor
        return 0

    async def _observe_turn_and_speak(
        self,
        *,
        turn_id: str,
        target_epoch: int,
        start_cursor: int | str,
        turn_started_monotonic: float | None = None,
        t_vad_silence_ms: float = 0.0,
        t_stt_ms: float = 0.0,
    ) -> None:
        try:
            events_fn = getattr(self.app_service, "events", None)
            if not callable(events_fn):
                self.active_turn_id = None
                await self.set_state(LiveState.LISTENING)
                return

            t0 = time.monotonic() if turn_started_monotonic is None else float(turn_started_monotonic)
            cursor: int | str = start_cursor
            seen_event_keys: set[str] = set()
            received_speak_chunks = False
            dispatched_any = False
            preserve_tags = self._should_preserve_libra_tags()
            delta_parser = SpeakStreamParser(
                live_voice_enabled=True,
                preserve_libra_tags=preserve_tags,
                fast_first_chunk=True,
            )
            delta_fed_any = False
            t_llm_first_clause_ms: float | None = None
            terminal_event_type: str | None = None
            terminal_payload: Mapping[str, Any] = {}
            deadline = time.monotonic() + self.observe_timeout_s

            while not self._closed and self.session.audio_epoch == target_epoch:
                if time.monotonic() >= deadline:
                    logger.warning(
                        "Live voice turn observation timed out after %.1fs (turn_id=%s)",
                        self.observe_timeout_s,
                        turn_id,
                    )
                    self.active_turn_id = None
                    await self._send_json(
                        {
                            "type": "turn.failed",
                            "turn_id": turn_id,
                            "epoch": target_epoch,
                            "code": "turn_observe_timeout",
                            "message": "Timed out waiting for assistant turn completion",
                        }
                    )
                    await self.set_state(LiveState.LISTENING)
                    return

                batch, next_cursor = await run_in_threadpool(
                    events_fn,
                    self.conversation_id,
                    self.effective_user_id,
                    cursor,
                )

                if next_cursor is not None:
                    cursor = next_cursor
                    self._last_cursor = next_cursor
                    self._has_cursor = True

                batch_items = list(batch or ())
                # Pre-scan batch so assistant.delta in the same batch never double-speaks alongside speak.* (M1).
                if not received_speak_chunks:
                    for raw_ev in batch_items:
                        if not isinstance(raw_ev, Mapping):
                            continue
                        ev_type_scan = str(raw_ev.get("event_type") or "").strip().lower()
                        if ev_type_scan not in _SPEAK_CHUNK_EVENT_TYPES:
                            continue
                        ev_tid_scan = raw_ev.get("turn_id")
                        if turn_id and (ev_tid_scan is None or not str(ev_tid_scan).strip()):
                            continue
                        if ev_tid_scan is not None and str(ev_tid_scan) and str(ev_tid_scan) != str(turn_id):
                            continue
                        received_speak_chunks = True
                        break

                for raw_ev in batch_items:
                    if self._closed or self.session.audio_epoch != target_epoch:
                        return
                    if not isinstance(raw_ev, Mapping):
                        continue

                    ev_turn_id = raw_ev.get("turn_id")
                    if ev_turn_id is not None and str(ev_turn_id) and str(ev_turn_id) != str(turn_id):
                        continue

                    ev_key = str(
                        raw_ev.get("event_id")
                        or raw_ev.get("id")
                        or f"{raw_ev.get('sequence', '')}:{raw_ev.get('event_type', '')}:{raw_ev.get('cursor', '')}"
                    )
                    if ev_key in seen_event_keys:
                        continue
                    seen_event_keys.add(ev_key)

                    event_type = str(raw_ev.get("event_type") or "").strip().lower()
                    payload = raw_ev.get("payload")
                    payload_map: Mapping[str, Any] = payload if isinstance(payload, Mapping) else {}

                    if event_type in _SPEAK_CHUNK_EVENT_TYPES:
                        # L1: ignore speak events whose turn_id is None/empty when observing a specific turn.
                        if turn_id and (ev_turn_id is None or not str(ev_turn_id).strip()):
                            continue
                        received_speak_chunks = True
                        clause = self._extract_speak_chunk_text(payload_map)
                        if clause:
                            if t_llm_first_clause_ms is None:
                                t_llm_first_clause_ms = (time.monotonic() - t0) * 1000.0
                            if await self._dispatch_spoken_clause(
                                clause,
                                target_epoch=target_epoch,
                                turn_id=turn_id,
                            ):
                                dispatched_any = True

                    elif event_type in _DELTA_EVENT_TYPES:
                        # Stream assistant.delta incrementally via SpeakStreamParser when no speak.* arrived.
                        if not received_speak_chunks:
                            delta_text = str(
                                payload_map.get("delta")
                                or payload_map.get("text")
                                or payload_map.get("content")
                                or ""
                            )
                            if delta_text:
                                delta_fed_any = True
                                res_feed = delta_parser.feed(delta_text)
                                for ch in res_feed.chunks:
                                    clause = ch.tts_text if preserve_tags else ch.clean_text
                                    if clause.strip():
                                        if t_llm_first_clause_ms is None:
                                            t_llm_first_clause_ms = (time.monotonic() - t0) * 1000.0
                                        if await self._dispatch_spoken_clause(
                                            clause,
                                            target_epoch=target_epoch,
                                            turn_id=turn_id,
                                        ):
                                            dispatched_any = True

                    elif event_type in _WORK_STATUS_EVENT_TYPES:
                        label = str(
                            payload_map.get("label")
                            or payload_map.get("tool_name")
                            or raw_ev.get("summary")
                            or "Trabalhando..."
                        ).strip()
                        await self._send_json(
                            {
                                "type": "assistant.status",
                                "status": "working",
                                "label": label,
                                "tool_name": payload_map.get("tool_name"),
                                "turn_id": turn_id,
                                "epoch": target_epoch,
                            }
                        )

                    elif event_type in _TERMINAL_TURN_EVENT_TYPES:
                        terminal_event_type = event_type
                        terminal_payload = payload_map
                        break

                if terminal_event_type is not None:
                    # Flush any remaining buffered tail from delta_parser when no speak.* events arrived.
                    if (
                        not received_speak_chunks
                        and delta_fed_any
                        and terminal_event_type in {"turn.completed", "turn.waiting_user"}
                    ):
                        res_fin = delta_parser.finish(live_voice_enabled=True)
                        for ch in res_fin.chunks:
                            clause = ch.tts_text if preserve_tags else ch.clean_text
                            if clause.strip():
                                if t_llm_first_clause_ms is None:
                                    t_llm_first_clause_ms = (time.monotonic() - t0) * 1000.0
                                if await self._dispatch_spoken_clause(
                                    clause,
                                    target_epoch=target_epoch,
                                    turn_id=turn_id,
                                ):
                                    dispatched_any = True

                    await self._await_turn_tts_tasks(target_epoch)

                    if self._closed or self.session.audio_epoch != target_epoch:
                        return

                    self.active_turn_id = None
                    if terminal_event_type == "turn.failed":
                        fail_code = str(
                            terminal_payload.get("code")
                            or terminal_payload.get("error_code")
                            or ""
                        ).strip()
                        is_cancelled = (
                            fail_code.upper() == "TURN_CANCELLED"
                            or fail_code.lower() == "cancelled"
                            or bool(terminal_payload.get("cancelled"))
                        )
                        if is_cancelled:
                            # M3: treat TURN_CANCELLED as a clean cancellation back to LISTENING.
                            await self._send_json(
                                {
                                    "type": "turn.completed",
                                    "turn_id": turn_id,
                                    "epoch": target_epoch,
                                    "status": "turn.cancelled",
                                }
                            )
                            await self.set_state(LiveState.LISTENING)
                        else:
                            await self._send_json(
                                {
                                    "type": "turn.failed",
                                    "turn_id": turn_id,
                                    "epoch": target_epoch,
                                    "code": fail_code or "turn_failed",
                                    "message": str(
                                        terminal_payload.get("message")
                                        or terminal_payload.get("summary")
                                        or "Turn failed"
                                    ),
                                }
                            )
                            await self.set_state(LiveState.ERROR)
                    elif terminal_event_type == "turn.cancelled":
                        await self._send_json(
                            {
                                "type": "turn.completed",
                                "turn_id": turn_id,
                                "epoch": target_epoch,
                                "status": "turn.cancelled",
                            }
                        )
                        await self.set_state(LiveState.LISTENING)
                    else:
                        first_audio_ts = self._first_tts_audio_ts_by_epoch.get(target_epoch)
                        if first_audio_ts is not None:
                            llm_to_audio_ms = max(0.0, (first_audio_ts - t0) * 1000.0)
                            t_tts_ttfa_ms = max(0.0, llm_to_audio_ms - (t_llm_first_clause_ms or 0.0))
                            t_total_e2e_ms = t_vad_silence_ms + t_stt_ms + llm_to_audio_ms
                        else:
                            t_tts_ttfa_ms = None
                            t_total_e2e_ms = t_vad_silence_ms + t_stt_ms + (t_llm_first_clause_ms or 0.0)
                        await self._send_json(
                            {
                                "type": "turn.metrics",
                                "turn_id": turn_id,
                                "epoch": target_epoch,
                                "path": "full_agent",
                                "t_vad_silence_ms": round(t_vad_silence_ms, 1),
                                "t_stt_ms": round(t_stt_ms, 1),
                                "t_llm_first_clause_ms": (
                                    round(t_llm_first_clause_ms, 1) if t_llm_first_clause_ms is not None else None
                                ),
                                "t_tts_ttfa_ms": round(t_tts_ttfa_ms, 1) if t_tts_ttfa_ms is not None else None,
                                "t_total_e2e_ms": round(t_total_e2e_ms, 1),
                            }
                        )
                        await self._send_json(
                            {
                                "type": "turn.completed",
                                "turn_id": turn_id,
                                "epoch": target_epoch,
                                "status": terminal_event_type,
                            }
                        )
                        # C1 + playback_idle race fix: return immediately if playback_idle already arrived.
                        await self._finish_speaking_turn(target_epoch, dispatched_any)
                    return

                await asyncio.sleep(self.poll_interval_s)
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            # M2: log unexpected errors, emit turn.failed, and return cleanly to LISTENING.
            logger.exception("Error while observing live voice turn %s", turn_id)
            self.active_turn_id = None
            if not self._closed and self.session.audio_epoch == target_epoch:
                try:
                    await self._send_json(
                        {
                            "type": "turn.failed",
                            "turn_id": turn_id,
                            "epoch": target_epoch,
                            "code": "observe_turn_failed",
                            "message": str(exc),
                        }
                    )
                    await self.set_state(LiveState.LISTENING)
                except Exception:  # noqa: BLE001
                    pass

    def _should_preserve_libra_tags(self) -> bool:
        return (
            self.session.voice_config.tts_provider == "libra_local"
            and bool(self.session.voice_config.expressive_tags)
        )

    def _extract_speak_chunk_text(self, payload: Mapping[str, Any]) -> str:
        preserve_tags = self._should_preserve_libra_tags()
        if preserve_tags:
            raw = str(
                payload.get("raw_tts_text")
                or payload.get("raw_text")
                or payload.get("tts_text")
                or payload.get("clean_text")
                or payload.get("text")
                or ""
            ).strip()
            if raw:
                raw = map_vocal_markers_to_inline_tags(raw, supports_inline_tags=True)
        else:
            raw = str(
                payload.get("clean_text")
                or payload.get("tts_text")
                or payload.get("text")
                or ""
            ).strip()
        return _SPEAK_TAG_RE.sub("", raw).strip()

    async def _dispatch_spoken_clause(
        self,
        clause_text: str,
        *,
        target_epoch: int,
        turn_id: str,
    ) -> bool:
        if self._closed or self.session.audio_epoch != target_epoch:
            return False
        cleaned = _SPEAK_TAG_RE.sub("", clause_text).strip()
        if not cleaned:
            return False

        # New audio dispatched in this epoch invalidates any prior playback_idle signal.
        if self._client_playback_idle_epoch == target_epoch:
            self._client_playback_idle_epoch = None

        await self.set_state(LiveState.SPEAKING)

        provider = self.session.voice_config.tts_provider
        if provider == "system":
            raw_lang = (self.session.voice_config.language or "").strip()
            norm_lang = (
                detect_text_language(cleaned, fallback="pt")
                if not raw_lang or raw_lang.lower() == "auto"
                else raw_lang
            )
            norm_profile = resolve_normalization_profile("system")
            spoken_system_text = normalize_for_tts(
                cleaned,
                lang=norm_lang,
                profile=norm_profile,
                supports_inline_tags=False,
                custom_pronunciations=self.session.voice_config.custom_pronunciations or None,
            ).strip() or cleaned

            seq = self.session.next_chunk_seq
            self.session.next_chunk_seq += 1
            est_duration_ms = max(400, len(spoken_system_text.split()) * 330)
            self.session.ledger.register_chunk(
                chunk_seq=seq,
                clean_text=spoken_system_text,
                duration_ms=est_duration_ms,
                epoch=target_epoch,
            )
            record_fn = getattr(self.session, "record_recent_tts_text", None)
            if callable(record_fn):
                record_fn(spoken_system_text)
            else:
                self.session.recent_tts_texts.append((spoken_system_text, time.monotonic()))
                if len(self.session.recent_tts_texts) > 8:
                    self.session.recent_tts_texts = self.session.recent_tts_texts[-8:]
            self.on_tts_audio_sent(target_epoch)

            await self._send_json(
                {
                    "type": "tts.system_speak",
                    "epoch": target_epoch,
                    "audio_epoch": target_epoch,
                    "chunk_seq": seq,
                    "text": spoken_system_text,
                    "clean_text": spoken_system_text,
                    "turn_id": turn_id,
                }
            )
            return True

        task = await self._enqueue_speak_fn(cleaned, target_epoch, turn_id)
        if task is not None:
            self._turn_tts_tasks.add(task)
            task.add_done_callback(self._turn_tts_tasks.discard)
        return True

    async def _await_turn_tts_tasks(self, target_epoch: int) -> None:
        while self._turn_tts_tasks and not self._closed and self.session.audio_epoch == target_epoch:
            pending = [t for t in list(self._turn_tts_tasks) if not t.done()]
            if not pending:
                break
            await asyncio.gather(*pending, return_exceptions=True)

    def _cancel_observe_turn_task(self) -> None:
        task = self._observe_turn_task
        self._observe_turn_task = None
        if task is not None and not task.done():
            task.cancel()

    def _cancel_fast_turn_task(self) -> None:
        ev = self._fast_cancel_event
        self._fast_cancel_event = None
        if ev is not None:
            ev.set()
        task = self._fast_turn_task
        self._fast_turn_task = None
        if task is not None and not task.done():
            task.cancel()

    def _cancel_turn_tts_tasks(self) -> None:
        for t in list(self._turn_tts_tasks):
            if not t.done():
                t.cancel()
        self._turn_tts_tasks.clear()

    def close(self) -> None:
        """Non-blocking cleanup invoked in the WebSocket finally block."""
        self._closed = True
        self._cancel_playback_idle_watchdog()
        self._turn_done_awaiting_idle = False
        self._client_playback_idle_epoch = None
        self._cancel_fast_turn_task()
        self._cancel_observe_turn_task()
        if self._vad_eou_task is not None and not self._vad_eou_task.done():
            self._vad_eou_task.cancel()
        self._vad_eou_task = None
        self._cancel_speculative_stt()
        self._cancel_turn_tts_tasks()
        self._cancel_tts_fn()
        if self.session.voice_config.tts_provider == "libra_local":
            try:
                self._schedule_engine_cancel_fn("libra_tts", self.session.audio_epoch)
            except Exception:  # noqa: BLE001
                pass
        if self.session.voice_config.stt_provider == "cohere_local":
            try:
                self._schedule_engine_cancel_fn("cohere_stt", self.session.audio_epoch)
            except Exception:  # noqa: BLE001
                pass


__all__ = [
    "BINARY_TTS_HEADER_FMT",
    "BINARY_TTS_HEADER_SIZE",
    "BINARY_TTS_MAGIC",
    "BinaryTTSFrame",
    "LiveSessionOrchestrator",
    "LiveState",
    "build_tts_meta_event",
    "decode_binary_tts_frame",
    "encode_binary_tts_frame",
    "resolve_chat_application",
]
