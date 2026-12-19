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

from agentos.agentic.effort import LIVE_MODE_EFFORT, VOICE_CALL_IDEMPOTENCY_PREFIX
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
_SPEAK_SIGNAL_EVENT_TYPES = _SPEAK_CHUNK_EVENT_TYPES | frozenset(
    {
        "speak.block_started",
        "speak.delta",
        "speak.finished",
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
_TURN_START_EVENT_TYPES = frozenset({"turn.queued", "turn.running", "turn.started"})

# Idempotency prefix of input a voice call queues into a running turn; promotion keeps it a voice turn.
LIVE_QUEUED_INPUT_KEY_PREFIX = f"{VOICE_CALL_IDEMPOTENCY_PREFIX}q-"

# Spoken fillers while the agent works silently (seconds since the last audible speech / turn start).
FILLER_FIRST_AFTER_S = 1.8
FILLER_REPEAT_EVERY_S = 9.0
FILLER_MAX_PER_TURN = 4
FILLER_LONG_REPEAT_EVERY_S = 20.0

# Speech captured while the agent works (protected work): minimum voiced frames and closing silence.
SIDE_SPEECH_MIN_VOICED_FRAMES = 6
SIDE_SPEECH_END_SILENCE_MS = 600
# ~0.3 s of speech over Orin's voice: stop talking at once (the turn is kept; a backchannel replays the cut).
# Voiced frames in the last SIDE_SPEECH_WINDOW_FRAMES (a window, so scattered echo never adds up).
SIDE_SPEECH_EARLY_CUT_FRAMES = 8
SIDE_SPEECH_WINDOW_FRAMES = 12
# Client-VAD barge-in (browser STT): resume speaking the kept turn if no utterance follows.
KEPT_TURN_RESUME_AFTER_S = 3.0
BACKCHANNEL_AFTER_SPEECH_WINDOW_S = 3.0
KEPT_TURN_HOLD_RESUME_AFTER_S = 8.0
# A resume timer waits at most this long for the person to finish talking.
KEPT_TURN_RESUME_MAX_WAIT_S = 20.0
# Client speech without an end report (old clients) stops counting as "talking" after this long.
CLIENT_SPEECH_MAX_S = 6.0
SIDE_SPEECH_MAX_BYTES = 16000 * 2 * 30

# Spoken length cap per turn (~40 s of speech); the full answer is always in the conversation on screen.
SPOKEN_CHARS_CAP_PER_TURN = 700
SPOKEN_CAP_NOTICE = "O resto eu deixei escrito na tela."

_BACKCHANNEL_WORDS = frozenset(
    {
        "uhum", "aham", "uhm", "hum", "hm", "hmm", "mhm", "ok", "okay", "ta", "beleza", "blz",
        "certo", "sim", "entendi", "ah", "oh", "eh", "ahn", "show", "legal", "valeu", "opa", "isso",
        "bom", "entendo", "claro", "verdade", "pois", "perfeito", "otimo", "boa", "massa",
        "yeah", "yes", "right", "sure", "cool", "got", "it", "i", "see",
    }
)
# "Para/cancela/esquece": drop the work. "Espera/peraí/calma/pare de falar": just be quiet and listen.
_STOP_VERB = (
    r"(?:para|pare|parar|cancela|cancele|cancelar|esquece|esqueca|chega|stop|cancel|"
    r"deixa\s+pra\s+la|deixa\s+para\s+la|interrompe|interromper)"
)
_HOLD_VERB = (
    r"(?:espera|espere|pera|perai|calma|pare\s+de\s+falar|para\s+de\s+falar|"
    r"cala\s+a\s+boca|silencio|shh+|wait|hold\s+on)"
)
_INTENT_LEAD = r"^(?:(?:ok|ta|nao|ei|orin|pode|opa|hey)\s+)*"
_INTENT_TAIL = r"(?:\s+(?:isso|ai|tudo|ja|agora|um\s+pouco|por\s+favor|orin|ok|ai\s+mesmo))*$"
_STOP_INTENT_RE = re.compile(rf"{_INTENT_LEAD}{_STOP_VERB}(?:\s+{_STOP_VERB})*{_INTENT_TAIL}")
_HOLD_INTENT_RE = re.compile(rf"{_INTENT_LEAD}{_HOLD_VERB}(?:\s+(?:{_HOLD_VERB}|{_STOP_VERB}))*{_INTENT_TAIL}")


def _normalize_side_text(text: str) -> str:
    import unicodedata

    norm = unicodedata.normalize("NFD", (text or "").lower())
    no_accents = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", no_accents)).strip()


_INLINE_TAG_OR_WORD_RE = re.compile(r"<[^>]+>|[\wÀ-ÿ]+")
_CONSUMED_PREFIX_TRAIL_CHARS = frozenset(".,!?;:…—- \t\n\r\"'”’)]")


def _iter_non_tag_word_spans(text: str) -> list[tuple[int, int, str]]:
    """Return `(start, end, normalized_word)` spans outside inline `<tag>` markers."""
    spans: list[tuple[int, int, str]] = []
    for match in _INLINE_TAG_OR_WORD_RE.finditer(text or ""):
        token = match.group(0)
        if token.startswith("<"):
            continue
        norm = _normalize_side_text(token)
        if not norm:
            continue
        for sub in norm.split():
            spans.append((match.start(), match.end(), sub))
    return spans


def _record_delta_dispatched_words(spoken_words: deque[str], text: str) -> None:
    """Append normalized words already dispatched via `assistant.delta` fallback."""
    for _start, _end, word in _iter_non_tag_word_spans(text):
        spoken_words.append(word)


def _strip_delta_spoken_prefix(clause: str, spoken_words: deque[str]) -> str:
    """Strip any leading prefix from `clause` that was already dispatched via `assistant.delta`.

    Prevents repeating the opening words when `delta_parser` fires in an earlier poll batch
    before `speak.chunk_ready` arrives from the agent runtime.
    """
    if not clause or not spoken_words:
        return clause
    spans = _iter_non_tag_word_spans(clause)
    if not spans:
        return clause

    match_count = 0
    max_cmp = min(len(spans), len(spoken_words))
    while match_count < max_cmp and spans[match_count][2] == spoken_words[match_count]:
        match_count += 1

    if match_count == 0:
        # Unrelated later clause (e.g., new block or retraction): stop matching old delta words.
        spoken_words.clear()
        return clause

    for _ in range(match_count):
        spoken_words.popleft()

    if match_count == len(spans):
        return ""

    cut_pos = spans[match_count - 1][1]
    n = len(clause)
    while cut_pos < n and clause[cut_pos] in _CONSUMED_PREFIX_TRAIL_CHARS:
        cut_pos += 1
    return clause[cut_pos:].strip()


def classify_side_utterance(text: str) -> str:
    """Classify speech heard while the agent works: noise, backchannel, stop, hold or input.

    ``hold`` ("espera", "peraí") silences Orin but keeps the work; ``stop`` cancels it.

    Only short, explicit stop requests cancel the work ("para", "cancela isso"); "para o servidor" is a task.
    """
    norm = _normalize_side_text(text)
    if not norm:
        return "noise"
    words = norm.split()
    if len(words) <= 3 and all(word in _BACKCHANNEL_WORDS for word in words):
        return "backchannel"
    if len(words) <= 5 and _STOP_INTENT_RE.match(norm):
        return "stop"
    if len(words) <= 5 and _HOLD_INTENT_RE.match(norm):
        return "hold"
    return "input"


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
        observe_timeout_s: float = 3600.0,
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

        # Protected work: speech heard while a full-agent turn works is captured on the side and routed
        # (ignored / stop / queued into the running turn) instead of cancelling the work on raw VAD.
        self._side_pcm: bytearray = bytearray()
        self._side_voiced_frames: int = 0
        self._side_silence_ms: int = 0
        self._side_route_task: asyncio.Task[Any] | None = None
        self._audible_filler_only: bool = False
        self._side_audio_cut: bool = False
        self._kept_turn_id: str | None = None
        self._kept_turn_resume_task: asyncio.Task[Any] | None = None
        self._active_turn_has_tools: bool = False
        self._cut_unspoken_text: str = ""
        self._cut_receipt: str = ""
        self._cut_truncated_text: str = ""
        self._terminal_seen_turns: set[str] = set()
        self._seen_event_keys_by_turn: dict[str, set[str]] = {}
        self._turns_with_speak_events: set[str] = set()
        self._delta_dispatched_words_by_turn: dict[str, deque[str]] = {}
        self._side_window: deque[bool] = deque(maxlen=SIDE_SPEECH_WINDOW_FRAMES)
        self._progress_floor_seq: int = 0
        self._tts_task_texts: dict[asyncio.Task[Any], str] = {}
        self._filler_texts: list[str] = []
        self._client_speaking_since: float | None = None
        self._turn_inputs_enqueued: int = 0
        self._filler_sprite_bank: Any = None
        self._last_audible_dispatch_at: float = 0.0
        self._spoken_chars_turn_id: str | None = None
        self._spoken_chars: int = 0
        self._spoken_cap_hit: bool = False
        self._next_voice_interrupt_note: str | None = None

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
        if prev_state == LiveState.SPEAKING and new_state in {LiveState.LISTENING, LiveState.THINKING, LiveState.INTERRUPTED, LiveState.USER_SPEAKING}:
            # Audio ended (also when it returns to THINKING because the agent is still working).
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
        seq = max(0, int(chunk_seq))
        if seq < self._progress_floor_seq:
            # A late report about audio from before a cut: it must not move the "heard" position back.
            return
        self._last_playback_chunk_seq = seq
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
            if (
                self.state == LiveState.SPEAKING
                and self.active_turn_id is not None
                and not self._active_turn_is_fast
                and not any(not t.done() for t in self._turn_tts_tasks)
            ):
                # Spoke a preamble/filler and the agent is still working (tools): nothing is audible now,
                # so go back to THINKING, where the user's speech no longer cancels the work outright.
                self._audible_filler_only = False
                await self.set_state(LiveState.THINKING)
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

        side_route_pending = self._side_route_task is not None and not self._side_route_task.done()
        if self._side_pcm or side_route_pending or self._work_is_protected():
            # Also while a capture that started during the work is still open, so the start of the
            # person's sentence is never dropped when the turn ends mid-sentence.
            await self._handle_protected_work_audio(pcm_frame, is_voice=is_voice, sample_rate=sample_rate)
            await self._emit_vad_frame_change(is_voice)
            return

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

        await self._emit_vad_frame_change(is_voice)

    async def _emit_vad_frame_change(self, is_voice: bool) -> None:
        if is_voice != self._last_vad_state:
            self._last_vad_state = is_voice
            await self._send_json(
                {
                    "type": "vad.frame",
                    "is_speech": is_voice,
                    "buffered_bytes": len(self.session.pcm_input_buffer) + len(self._side_pcm),
                }
            )

    # ------------------------------------------------------------------
    # Protected work: the agent is working and nothing real is audible.
    # ------------------------------------------------------------------

    def _work_is_protected(self) -> bool:
        """Soft interrupt applies: speech is transcribed and classified before anything is cancelled.

        True while the call is THINKING or SPEAKING for a full-agent turn (or speaking the tail of a
        finished one). Only the old tool-less Fast-Path keeps the raw VAD barge-in.
        """
        if not self._barge_in_enabled or self._closed:
            return False
        if self._active_turn_is_fast:
            return False
        if self.state == LiveState.THINKING:
            return self.active_turn_id is not None
        return self.state == LiveState.SPEAKING

    def _reset_side_capture(self) -> None:
        self._side_window.clear()
        self._side_pcm = bytearray()
        self._side_voiced_frames = 0
        self._side_silence_ms = 0
        self._side_audio_cut = False

    async def _handle_protected_work_audio(self, pcm_frame: bytes, *, is_voice: bool, sample_rate: int) -> None:
        frame_ms = max(1, int(round(len(pcm_frame) / 2 / max(8000, sample_rate) * 1000.0)))
        if is_voice:
            if not self._side_pcm and self._pre_roll_frames:
                self._side_pcm.extend(b"".join(self._pre_roll_frames))
                self._pre_roll_frames.clear()
            self._side_pcm.extend(pcm_frame)
            self._side_voiced_frames += 1
            self._side_silence_ms = 0
            self._side_window.append(True)
            recent = sum(1 for v in self._side_window if v)
            recent_short = sum(1 for v in list(self._side_window)[-3:] if v)
            if self.state == LiveState.SPEAKING and recent_short >= 2:
                # Lower Orin's voice at once while the person talks; the transcript decides the rest.
                await self._emit_audio_duck()
            if (
                not self._side_audio_cut
                and self.state == LiveState.SPEAKING
                and not self._audible_filler_only
                and recent >= SIDE_SPEECH_EARLY_CUT_FRAMES
            ):
                # Longer than a quick "uhum": stop talking now, like a person would. The turn is kept and
                # what was not heard is remembered, so a backchannel after all loses nothing.
                self._side_audio_cut = True
                await self._cut_audio_keep_turn()
                await self.set_state(LiveState.USER_SPEAKING)
            if len(self._side_pcm) >= SIDE_SPEECH_MAX_BYTES:
                self._launch_side_route(sample_rate)
            return
        self._side_window.append(False)
        if not self._side_pcm:
            self._pre_roll_frames.append(pcm_frame)
            return
        self._side_pcm.extend(pcm_frame)
        self._side_silence_ms += frame_ms
        if (
            self._ducked_epoch is not None
            and not self._side_audio_cut
            and self._side_voiced_frames < SIDE_SPEECH_MIN_VOICED_FRAMES
            and self._side_silence_ms >= 3 * frame_ms
        ):
            # A short sound, not speech so far: bring Orin's voice back up right away.
            await self._emit_audio_unduck()
        if self._side_silence_ms < SIDE_SPEECH_END_SILENCE_MS:
            return
        if self._side_voiced_frames < SIDE_SPEECH_MIN_VOICED_FRAMES and not self._side_audio_cut:
            # A cough, a click or a short noise: never worth a transcription, never cancels the work.
            self._reset_side_capture()
            await self._emit_audio_unduck()
            return
        self._launch_side_route(sample_rate)

    def _launch_side_route(self, sample_rate: int) -> None:
        if self._side_route_task is not None and not self._side_route_task.done():
            return
        pcm = bytes(self._side_pcm)
        audio_cut = self._side_audio_cut
        self._reset_side_capture()
        self._side_route_task = asyncio.create_task(
            self._route_side_utterance(pcm, sample_rate=sample_rate, audio_cut=audio_cut)
        )

    async def _route_side_utterance(self, pcm: bytes, *, sample_rate: int, audio_cut: bool) -> None:
        try:
            text = str(await self._transcribe_fn(pcm, sample_rate, "") or "").strip()
        except asyncio.CancelledError:
            return
        except Exception:  # noqa: BLE001
            logger.warning("Live voice side-utterance transcription failed", exc_info=True)
            text = ""
        if self._closed:
            return
        if text and is_echo_of_recent_tts(
            text,
            self.session.recent_tts_texts,
            threshold=0.65,
            assistant_idle_for_s=self._assistant_idle_for_s(),
        ):
            await self._send_json({"type": "vad.echo_discarded", "text": text, "audio_epoch": self.session.audio_epoch})
            text = ""
        await self._route_text_during_work(text, audio_cut=audio_cut)

    def _is_backchannel_after_speech(self, text: str) -> bool:
        """An "uhum"/"tá" right after Orin finished talking is listening, not a new request."""
        idle_s = self._assistant_idle_for_s()
        return (
            idle_s is not None
            and idle_s <= BACKCHANNEL_AFTER_SPEECH_WINDOW_S
            and classify_side_utterance(text) == "backchannel"
        )

    def _running_turn_id(self) -> str | None:
        """The agent turn still working for this call: the observed one, or one whose audio we cut."""
        return self.active_turn_id if self.active_turn_id is not None else self._kept_turn_id

    async def _route_text_during_work(self, text: str, *, audio_cut: bool) -> None:
        """Decide what speech heard while Orin works or talks means: nothing, hold, stop, or input."""
        kind = classify_side_utterance(text)
        running = self._running_turn_id()
        if kind in {"noise", "backchannel"}:
            if text:
                await self._send_json({"type": "vad.backchannel_ignored", "text": text, "audio_epoch": self.session.audio_epoch})
            await self._emit_audio_unduck()
            if audio_cut or self._kept_turn_id is not None or self._cut_unspoken_text:
                # It was only "uhum": say again what was cut and carry on, nothing is lost.
                await self._continue_after_cut(replay=True)
            elif self.state not in {LiveState.SPEAKING, LiveState.THINKING} and running is None:
                await self.set_state(LiveState.LISTENING)
            return

        if kind == "hold":
            # Be quiet and listen; the work goes on and is spoken again if nothing else is said.
            if self.state == LiveState.SPEAKING:
                await self._cut_audio_keep_turn()
            await self._emit_audio_unduck()
            if self._kept_turn_id is not None or self._cut_unspoken_text:
                self._schedule_kept_turn_resume(KEPT_TURN_HOLD_RESUME_AFTER_S)
            if self.active_turn_id is None:
                await self.set_state(LiveState.LISTENING)
            return

        if kind == "stop":
            await self._send_json(
                {
                    "type": "stt.transcript",
                    "is_end_of_utterance": True,
                    "text": text,
                    "audio_epoch": self.session.audio_epoch,
                    "intent": "stop",
                    "orchestrated": True,
                }
            )
            kept = self._kept_turn_id
            self._kept_turn_id = None
            self._clear_cut_info()
            self._cancel_kept_turn_resume_timer()
            if self.state in {LiveState.SPEAKING, LiveState.THINKING} or self.active_turn_id is not None:
                await self.handle_barge_in(
                    epoch=self.session.audio_epoch,
                    chunk_seq=self._last_playback_chunk_seq,
                    played_ms=float(self._last_playback_played_ms),
                )
            if kept is not None:
                await self._cancel_conversation_turns()
            await self.set_state(LiveState.LISTENING)
            return

        # Real input. While the agent is doing tool work, it joins that work.
        if running is not None and self._active_turn_has_tools:
            if self.state == LiveState.SPEAKING and not self._audible_filler_only:
                await self._cut_audio_keep_turn()
            await self._send_json(
                {
                    "type": "stt.transcript",
                    "is_end_of_utterance": True,
                    "text": text,
                    "audio_epoch": self.session.audio_epoch,
                    "delivery": "queued_to_running_turn",
                    "turn_id": running,
                    "orchestrated": True,
                }
            )
            if await self._enqueue_into_running_turn(text):
                await self._emit_audio_unduck()
                self._clear_cut_info()
                if self._kept_turn_id is not None:
                    await self._resume_kept_turn()
                await self._speak_filler(
                    "backchannel",
                    target_epoch=self.session.audio_epoch,
                    turn_id=str(self._running_turn_id() or running),
                )
                return

        # A plain answer (or nothing) was running: interrupt it for real and answer the new words,
        # keeping what the person had heard as the turn's interruption note.
        kept = self._kept_turn_id
        self._kept_turn_id = None
        self._cancel_kept_turn_resume_timer()
        cut_receipt = self._cut_receipt
        cut_truncated = self._cut_truncated_text
        self._clear_cut_info()
        if self.active_turn_id is not None or self.state in {LiveState.SPEAKING, LiveState.THINKING}:
            await self.handle_barge_in(
                epoch=self.session.audio_epoch,
                chunk_seq=self._last_playback_chunk_seq,
                played_ms=float(self._last_playback_played_ms),
            )
        elif kept is not None:
            await self._cancel_conversation_turns()
        if cut_receipt and not self.pending_barge_receipt:
            self.pending_barge_receipt = cut_receipt[:1500]
            self.pending_truncated_text = cut_truncated
        await self.handle_user_utterance(text, is_end_of_utterance=True)

    async def _cut_audio_keep_turn(self) -> None:
        """Stop talking now (new epoch) but keep the agent turn and remember what was not heard."""
        pending_texts = self._pending_tts_texts()
        barge = await self.handle_barge_in(
            epoch=self.session.audio_epoch,
            chunk_seq=self._last_playback_chunk_seq,
            played_ms=float(self._last_playback_played_ms),
            cancel_agent_turn=False,
        )
        if not barge.ignored_stale_epoch:
            self._remember_cut(barge, pending_texts)

    def _pending_tts_texts(self) -> list[str]:
        """Clauses handed to TTS whose synthesis had not finished (not yet in the ledger), in order."""
        return [text for task, text in list(self._tts_task_texts.items()) if not task.done()]

    def _remember_cut(self, barge: Any, pending_texts: list[str] | None = None) -> None:
        unspoken = str(barge.unspoken_text or "").strip()
        filler_norms = {_normalize_side_text(f) for f in self._filler_texts if _normalize_side_text(f)}
        if filler_norms:
            # Fillers ("Deixa eu ver aqui...") are never worth repeating, whatever TTS normalisation did.
            parts = re.split(r"(?<=[.!?…])\s+", unspoken)
            unspoken = " ".join(part for part in parts if _normalize_side_text(part) not in filler_norms)
        unspoken_norm = _normalize_side_text(unspoken)
        extra: list[str] = []
        for text in pending_texts or ():
            head = _normalize_side_text(text)[:24]
            if head and head not in unspoken_norm:
                extra.append(text)
        self._cut_unspoken_text = re.sub(r"\s+", " ", " ".join([unspoken, *extra])).strip()
        self._cut_receipt = str(barge.system_receipt or "")
        self._cut_truncated_text = str(barge.truncated_text or "")

    def _clear_cut_info(self) -> None:
        self._cut_unspoken_text = ""
        self._cut_receipt = ""
        self._cut_truncated_text = ""

    async def _continue_after_cut(self, *, replay: bool) -> None:
        """After a cut that turned out to be nothing (backchannel, silence after "espera"): say again the
        part that was not heard, then keep following the turn."""
        unspoken = self._cut_unspoken_text if replay else ""
        self._clear_cut_info()
        target_epoch = self.session.audio_epoch
        replay_turn_id = self._kept_turn_id or self.active_turn_id or "replay"
        replayed = False
        if unspoken and not self._closed:
            replayed = await self._dispatch_spoken_clause(unspoken, target_epoch=target_epoch, turn_id=str(replay_turn_id))
        if self._kept_turn_id is not None:
            await self._resume_kept_turn(audio_pending=replayed)
        elif self.active_turn_id is None:
            await self._finish_speaking_turn(target_epoch, replayed)

    async def _cancel_conversation_turns(self) -> None:
        cancel_fn = getattr(self.app_service, "cancel", None)
        if not callable(cancel_fn):
            return
        try:
            await run_in_threadpool(cancel_fn, self.conversation_id, self.effective_user_id)
        except Exception:  # noqa: BLE001
            logger.debug("cancel of the kept voice turn failed", exc_info=True)

    async def _turn_already_finished(self, turn_id: str) -> bool:
        if turn_id in self._terminal_seen_turns:
            return True
        engine = self._engine
        if engine is None:
            return False

        def _state() -> str | None:
            from sqlalchemy import select

            from agentos.persistence.postgres.schema import conversation_turns

            with engine.connect() as conn:
                return conn.execute(
                    select(conversation_turns.c.state).where(conversation_turns.c.turn_id == str(turn_id))
                ).scalar_one_or_none()

        try:
            state = await run_in_threadpool(_state)
        except Exception:  # noqa: BLE001
            return False
        return str(state or "") in {"completed", "failed", "cancelled", "waiting_user"}

    async def _resume_kept_turn(self, *, audio_pending: bool = False) -> None:
        """Keep speaking the turn whose audio was cut (the agent never stopped working)."""
        turn_id = self._kept_turn_id
        self._kept_turn_id = None
        self._cancel_kept_turn_resume_timer()
        if turn_id is None or self._closed:
            return
        target_epoch = self.session.audio_epoch
        self._cancel_observe_turn_task()
        if await self._turn_already_finished(turn_id):
            # It ended while its audio was cut: never wait for a terminal event that was already read.
            if self._turn_inputs_enqueued > 0:
                self.active_turn_id = turn_id
                self._observe_turn_task = asyncio.create_task(
                    self._follow_up_after_finished_turn(turn_id, target_epoch, audio_pending)
                )
            else:
                self.active_turn_id = None
                await self._finish_speaking_turn(target_epoch, audio_pending)
            return
        self.active_turn_id = turn_id
        self._active_turn_is_fast = False
        if not audio_pending:
            await self.set_state(LiveState.THINKING)
        self._observe_turn_task = asyncio.create_task(
            self._observe_turn_and_speak(
                turn_id=turn_id,
                target_epoch=target_epoch,
                start_cursor=self._last_cursor,
                turn_started_monotonic=time.monotonic(),
                resumed=True,
                dispatched_before=audio_pending,
            )
        )

    async def _follow_up_after_finished_turn(self, turn_id: str, target_epoch: int, audio_pending: bool) -> None:
        try:
            events_fn = getattr(self.app_service, "events", None)
            found = None
            if callable(events_fn):
                found = await self._find_follow_up_turn(events_fn, self._last_cursor, previous_turn_id=turn_id)
            self._turn_inputs_enqueued = 0
            if self._closed or self.session.audio_epoch != target_epoch:
                return
            if found is None:
                self.active_turn_id = None
                await self._finish_speaking_turn(target_epoch, audio_pending)
                return
            next_turn, cursor = found
            self.active_turn_id = next_turn
            await self._send_json({"type": "turn.started", "turn_id": next_turn, "epoch": target_epoch, "path": "follow_up"})
            if self.state != LiveState.SPEAKING:
                await self.set_state(LiveState.THINKING)
            await self._observe_turn_and_speak(
                turn_id=next_turn,
                target_epoch=target_epoch,
                start_cursor=cursor,
                turn_started_monotonic=time.monotonic(),
                dispatched_before=audio_pending,
            )
        except asyncio.CancelledError:
            return

    def _user_is_talking(self) -> bool:
        """Whether the person may still be mid-sentence (server capture, STT, or the client's VAD)."""
        if self._side_pcm or (self._side_route_task is not None and not self._side_route_task.done()):
            return True
        if self.state in {LiveState.USER_SPEAKING, LiveState.PROCESSING_STT}:
            return True
        if self._listening_voiced_streak > 0:
            return True
        if self.session.pcm_input_buffer and self.state != LiveState.LISTENING:
            # In LISTENING the buffer may only hold leftovers already sent to STT.
            return True
        if self._vad_eou_task is not None and not self._vad_eou_task.done():
            return True
        since = self._client_speaking_since
        return since is not None and (time.monotonic() - since) < CLIENT_SPEECH_MAX_S

    def note_client_vad(self, speaking: bool) -> None:
        """Client VAD (browser-STT path) reports speech start/end, so resume timers never talk over it."""
        self._client_speaking_since = time.monotonic() if speaking else None

    def _cancel_kept_turn_resume_timer(self) -> None:
        task = self._kept_turn_resume_task
        self._kept_turn_resume_task = None
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    async def handle_client_barge_in(self, *, epoch: int, chunk_seq: int = 0, played_ms: float = 0.0) -> BargeInResult:
        """Barge-in reported by the client VAD (browser STT path): stop the audio, keep tool work alive.

        The client sends it on any speech start, before the words are known. Work in progress is never
        cancelled here; the utterance that follows (``handle_browser_user_utterance``) decides.
        """
        running = self.active_turn_id
        working = running is not None and not self._active_turn_is_fast
        if working and self.state == LiveState.THINKING:
            # Nothing is audible while the agent works: there is nothing to stop.
            from agentos.live_voice.session import BargeInResult

            return BargeInResult(
                previous_epoch=self.session.audio_epoch,
                new_epoch=self.session.audio_epoch,
                interrupted_chunk_seq=int(chunk_seq),
                played_ms=int(played_ms),
                truncated_text="",
                unspoken_text="",
                system_receipt="",
                ignored_stale_epoch=True,
            )
        # The words are not known yet: stop the audio but keep the turn; the utterance decides.
        keep = working
        pending_texts = self._pending_tts_texts()
        self._client_speaking_since = time.monotonic()
        barge = await self.handle_barge_in(
            epoch=epoch,
            chunk_seq=chunk_seq,
            played_ms=played_ms,
            cancel_agent_turn=not keep,
        )
        if keep and not barge.ignored_stale_epoch:
            self._remember_cut(barge, pending_texts)
        if keep and not barge.ignored_stale_epoch and self._kept_turn_id is not None:
            self._schedule_kept_turn_resume(KEPT_TURN_RESUME_AFTER_S)
        return barge

    def _schedule_kept_turn_resume(self, delay_s: float) -> None:
        self._cancel_kept_turn_resume_timer()

        async def _resume_if_silent() -> None:
            try:
                await asyncio.sleep(delay_s)
                waited = 0.0
                while self._user_is_talking() and waited < KEPT_TURN_RESUME_MAX_WAIT_S:
                    # Never talk over the person: wait until they are done (or clearly not talking).
                    await asyncio.sleep(0.3)
                    waited += 0.3
            except asyncio.CancelledError:
                return
            if self._closed:
                return
            if self._user_is_talking():
                # Still "talking" after the max wait (steady noise, a stuck client VAD): try again later
                # rather than leaving the cut answer unspoken.
                if self._kept_turn_id is not None or self._cut_unspoken_text:
                    self._schedule_kept_turn_resume(KEPT_TURN_HOLD_RESUME_AFTER_S)
                return
            if self._kept_turn_id is not None or self._cut_unspoken_text:
                await self._continue_after_cut(replay=True)

        self._kept_turn_resume_task = asyncio.create_task(_resume_if_silent())

    async def _enqueue_into_running_turn(self, text: str) -> bool:
        enqueue_fn = getattr(self.app_service, "enqueue", None)
        if not callable(enqueue_fn):
            return False
        key = f"{LIVE_QUEUED_INPUT_KEY_PREFIX}{self.session.voice_session_key}-{uuid4().hex[:10]}"
        try:
            result = await run_in_threadpool(
                enqueue_fn,
                self.effective_user_id,
                self.conversation_id,
                text,
                key,
            )
        except Exception:  # noqa: BLE001
            logger.warning("Live voice could not queue input into the running turn", exc_info=True)
            return False
        # Queued for the running turn, or (turn just ended) sent as the next turn: either way the
        # observer follows the conversation's next turn and speaks its answer.
        self._turn_inputs_enqueued += 1
        _ = result
        return True

    def _pick_filler_text(self, category: str) -> str:
        from agentos.live_voice.sprites import AudioSpriteBank, SpriteCategory

        if self._filler_sprite_bank is None:
            self._filler_sprite_bank = AudioSpriteBank()
        cat = {
            "ack": SpriteCategory.TOOL_ACK_FAST,
            "hold": SpriteCategory.TOOL_HOLD_LONG,
            "backchannel": SpriteCategory.BACKCHANNEL,
            "thinking": SpriteCategory.THINKING_SHORT,
        }[category]
        return str(self._filler_sprite_bank.pick(cat).label_ptbr or "").strip()

    async def _speak_filler(self, category: str, *, target_epoch: int, turn_id: str) -> bool:
        """Speak a short filler without making the turn 'audible' for barge-in purposes."""
        if self._closed or self.session.audio_epoch != target_epoch:
            return False
        text = self._pick_filler_text(category)
        if not text:
            return False
        was_speaking = self.state == LiveState.SPEAKING
        dispatched = await self._dispatch_spoken_clause(
            text, target_epoch=target_epoch, turn_id=turn_id, is_filler=True
        )
        if dispatched and not was_speaking:
            self._audible_filler_only = True
        return dispatched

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
        cancel_agent_turn: bool = True,
    ) -> BargeInResult:
        """Full 3-stage server barge-in: validate epoch -> duck -> clear/cancel TTS & turn -> store receipt.

        With ``cancel_agent_turn=False`` only the audio stops: the agent turn keeps working (tools,
        subagents) and is remembered in ``_kept_turn_id`` so the call can resume speaking it.
        """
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
        self._audible_filler_only = False
        if not cancel_agent_turn and turn_to_cancel and not was_fast_turn:
            self._kept_turn_id = turn_to_cancel
            turn_to_cancel = None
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
        if barge.system_receipt and (barge.played_ms > 0 or has_ledger_chunks) and cancel_agent_turn:
            self.pending_barge_receipt = barge.system_receipt[:1500]
            self.pending_truncated_text = barge.truncated_text
            self.pending_unspoken_text = barge.unspoken_text
        else:
            self.pending_barge_receipt = None
            self.pending_truncated_text = ""
            self.pending_unspoken_text = ""

        if cancel_agent_turn:
            self._last_playback_chunk_seq = 0
            self._last_playback_played_ms = 0
        else:
            # The kept turn goes on in the new epoch: everything before the cut counts as settled, so a
            # second cut before the client reports progress never marks the whole turn as unheard.
            self._last_playback_chunk_seq = max(0, int(self.session.next_chunk_seq) - 1)
            self._last_playback_played_ms = 10**9
        self._progress_floor_seq = max(self._progress_floor_seq, int(self.session.next_chunk_seq))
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
            if self._kept_turn_id is not None:
                # After "espera" (or a cut) the next sentence decides about the kept turn too.
                self._cancel_kept_turn_resume_timer()
                await self._route_text_during_work(transcript, audio_cut=True)
                return
            if self._is_backchannel_after_speech(transcript):
                await self._send_json(
                    {"type": "vad.backchannel_ignored", "text": transcript, "audio_epoch": self.session.audio_epoch}
                )
                await self.set_state(LiveState.LISTENING)
                return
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
        self._client_speaking_since = None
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

        if self._kept_turn_id is not None or (
            self.state in {LiveState.SPEAKING, LiveState.THINKING} and not self._active_turn_is_fast
        ):
            # Same rules as server-side capture: backchannels are ignored, "para" stops, other input
            # joins tool work in progress instead of cancelling it.
            self._cancel_kept_turn_resume_timer()
            await self._route_text_during_work(cleaned, audio_cut=self._kept_turn_id is not None)
            return
        if self._is_backchannel_after_speech(cleaned):
            await self._send_json({"type": "vad.backchannel_ignored", "text": cleaned, "audio_epoch": self.session.audio_epoch})
            return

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
            # The barge-in note is turn metadata (a system reminder for the agent), never part of the
            # person's message: the chat history and memory only keep what they actually said.
            self._next_voice_interrupt_note = receipt_text
        else:
            self._next_voice_interrupt_note = None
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

        self._active_turn_has_tools = False
        self._kept_turn_id = None
        self._cancel_kept_turn_resume_timer()
        # H3: reset SpokenTranscriptLedger chunks for the new turn before starting app_service.send.
        self.session.ledger.reset_for_new_turn()
        self._last_playback_chunk_seq = 0
        self._last_playback_played_ms = 0
        self._client_playback_idle_epoch = None

        start_cursor = await self._capture_start_cursor()
        idempotency_key = (
            f"{VOICE_CALL_IDEMPOTENCY_PREFIX}{self.session.voice_session_key}-{target_epoch}-{uuid4().hex[:8]}"
        )

        voice_note = self._next_voice_interrupt_note
        self._next_voice_interrupt_note = None
        try:
            receipt = await run_in_threadpool(
                self._invoke_chat_send,
                outbound_message,
                idempotency_key,
                voice_note,
            )
            try:
                from agentos.workers.publisher import notify_pending_turn

                notify_pending_turn()
            except Exception:  # noqa: BLE001
                pass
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

    def _invoke_chat_send(
        self,
        message: str,
        idempotency_key: str,
        voice_interrupt_note: str | None = None,
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if voice_interrupt_note:
            kwargs["voice_interrupt_note"] = voice_interrupt_note
        return self.app_service.send(
            user_id=self.effective_user_id,
            conversation_id=self.conversation_id,
            message=message,
            idempotency_key=idempotency_key,
            live_mode=True,
            # Same agent as a typed turn, but low reasoning so the spoken reply starts fast.
            effort=LIVE_MODE_EFFORT,
            **kwargs,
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
        resumed: bool = False,
        dispatched_before: bool = False,
    ) -> None:
        if not resumed:
            self._active_turn_has_tools = False
        try:
            events_fn = getattr(self.app_service, "events", None)
            if not callable(events_fn):
                self.active_turn_id = None
                await self.set_state(LiveState.LISTENING)
                return

            t0 = time.monotonic() if turn_started_monotonic is None else float(turn_started_monotonic)
            cursor: int | str = start_cursor
            seen_event_keys = self._seen_keys_for(turn_id)
            received_speak_chunks = str(turn_id) in self._turns_with_speak_events
            delta_dispatched_words = self._delta_words_for(turn_id)
            dispatched_any = dispatched_before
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
            fillers_spoken = 0
            tool_activity_seen = False
            filler_clock_start = t0
            replay_items: list[Any] = []
            leftover_items: list[Any] = []

            while not self._closed and self.session.audio_epoch == target_epoch:
                if (
                    self.state == LiveState.THINKING
                    and not any(not t.done() for t in self._turn_tts_tasks)
                ):
                    quiet_since = max(filler_clock_start, self._last_audible_dispatch_at)
                    if fillers_spoken == 0 and not dispatched_any:
                        # First filler: quick ack once a tool runs, a short "hmm" if the model is just slow.
                        wait_s = FILLER_FIRST_AFTER_S if tool_activity_seen else FILLER_FIRST_AFTER_S + 1.7
                        category = "ack" if tool_activity_seen else "thinking"
                    else:
                        # Long jobs (a full test run) keep a sign of life, sparser over time.
                        wait_s = FILLER_REPEAT_EVERY_S if fillers_spoken < FILLER_MAX_PER_TURN else FILLER_LONG_REPEAT_EVERY_S
                        category = "hold"
                    if time.monotonic() - quiet_since >= wait_s:
                        if await self._speak_filler(category, target_epoch=target_epoch, turn_id=turn_id):
                            fillers_spoken += 1
                            dispatched_any = True
                        else:
                            filler_clock_start = time.monotonic()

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

                if replay_items:
                    # Events that arrived in the same batch as the previous turn's terminal event.
                    batch_items = replay_items
                    replay_items = []
                else:
                    batch, next_cursor = await run_in_threadpool(
                        events_fn,
                        self.conversation_id,
                        self.effective_user_id,
                        cursor,
                    )

                    if next_cursor is not None:
                        cursor = next_cursor

                    batch_items = list(batch or ())
                # Pre-scan batch so assistant.delta in the same batch never double-speaks alongside speak.* (M1).
                if not received_speak_chunks:
                    for raw_ev in batch_items:
                        if not isinstance(raw_ev, Mapping):
                            continue
                        ev_type_scan = str(raw_ev.get("event_type") or "").strip().lower()
                        if ev_type_scan not in _SPEAK_SIGNAL_EVENT_TYPES:
                            continue
                        ev_tid_scan = raw_ev.get("turn_id")
                        if turn_id and (ev_tid_scan is None or not str(ev_tid_scan).strip()):
                            continue
                        if ev_tid_scan is not None and str(ev_tid_scan) and str(ev_tid_scan) != str(turn_id):
                            continue
                        received_speak_chunks = True
                        self._mark_turn_has_speak_events(turn_id)
                        break

                for item_index, raw_ev in enumerate(batch_items):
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
                        self._mark_turn_has_speak_events(turn_id)
                        clause = self._extract_speak_chunk_text(payload_map)
                        if clause and delta_dispatched_words:
                            clause = _strip_delta_spoken_prefix(clause, delta_dispatched_words)
                        if clause:
                            if t_llm_first_clause_ms is None:
                                t_llm_first_clause_ms = (time.monotonic() - t0) * 1000.0
                            if await self._dispatch_spoken_clause(
                                clause,
                                target_epoch=target_epoch,
                                turn_id=turn_id,
                            ):
                                dispatched_any = True

                    elif event_type in _SPEAK_SIGNAL_EVENT_TYPES:
                        if turn_id and (ev_turn_id is None or not str(ev_turn_id).strip()):
                            continue
                        received_speak_chunks = True
                        self._mark_turn_has_speak_events(turn_id)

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
                                            _record_delta_dispatched_words(delta_dispatched_words, clause)
                                            dispatched_any = True

                    elif event_type in _WORK_STATUS_EVENT_TYPES:
                        self._active_turn_has_tools = True
                        if not tool_activity_seen:
                            tool_activity_seen = True
                            filler_clock_start = time.monotonic()
                        if not received_speak_chunks and delta_fed_any:
                            # Plain preamble text before a tool call ("vou abrir a sessão"): say it now,
                            # not after the tool finishes.
                            res_pre = delta_parser.finish(live_voice_enabled=True)
                            delta_parser = SpeakStreamParser(
                                live_voice_enabled=True,
                                preserve_libra_tags=preserve_tags,
                                fast_first_chunk=True,
                            )
                            delta_fed_any = False
                            for ch in res_pre.chunks:
                                clause = ch.tts_text if preserve_tags else ch.clean_text
                                if clause.strip() and await self._dispatch_spoken_clause(
                                    clause,
                                    target_epoch=target_epoch,
                                    turn_id=turn_id,
                                ):
                                    _record_delta_dispatched_words(delta_dispatched_words, clause)
                                    dispatched_any = True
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
                        self._terminal_seen_turns.add(str(turn_id))
                        leftover_items = list(batch_items[item_index + 1 :])
                        break

                # Only now is the batch fully handled: a cut mid-batch resumes from the previous cursor
                # and the shared seen-keys keep anything already spoken from being spoken twice.
                self._last_cursor = cursor
                self._has_cursor = True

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

                    if self._turn_inputs_enqueued > 0:
                        # The user spoke while the agent worked and it was queued; if the turn ended
                        # before reading it, it became the next turn: keep the call on that turn.
                        self._turn_inputs_enqueued = 0
                        found = await self._find_follow_up_turn(
                            events_fn, cursor, previous_turn_id=turn_id, already_fetched=leftover_items
                        )
                        if self._closed or self.session.audio_epoch != target_epoch:
                            return
                        if found is not None:
                            turn_id, cursor = found
                            replay_items = leftover_items
                            seen_event_keys = self._seen_keys_for(turn_id)
                            self.active_turn_id = turn_id
                            self._last_cursor = cursor
                            await self._send_json(
                                {
                                    "type": "turn.started",
                                    "turn_id": turn_id,
                                    "epoch": target_epoch,
                                    "path": "follow_up",
                                }
                            )
                            received_speak_chunks = str(turn_id) in self._turns_with_speak_events
                            delta_dispatched_words = self._delta_words_for(turn_id)
                            delta_parser = SpeakStreamParser(
                                live_voice_enabled=True,
                                preserve_libra_tags=preserve_tags,
                                fast_first_chunk=True,
                            )
                            delta_fed_any = False
                            terminal_event_type = None
                            terminal_payload = {}
                            t0 = time.monotonic()
                            t_llm_first_clause_ms = None
                            deadline = time.monotonic() + self.observe_timeout_s
                            fillers_spoken = 0
                            tool_activity_seen = False
                            self._active_turn_has_tools = False
                            filler_clock_start = t0
                            if self.state != LiveState.SPEAKING:
                                await self.set_state(LiveState.THINKING)
                            continue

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

    async def _find_follow_up_turn(
        self,
        events_fn: Callable[..., Any],
        cursor: int | str,
        *,
        previous_turn_id: str,
        already_fetched: list[Any] | None = None,
        settle_s: float = 0.8,
        timeout_s: float = 6.0,
    ) -> tuple[str, int | str] | None:
        """Return ``(turn_id, cursor)`` of the conversation's next turn when queued input was promoted.

        Waits only while the conversation still has a live turn, so the common case (the running turn
        read the queued input itself) costs at most ``settle_s``.
        """
        for raw_ev in list(already_fetched or ()):
            if not isinstance(raw_ev, Mapping):
                continue
            ev_type = str(raw_ev.get("event_type") or "").strip().lower()
            ev_tid = str(raw_ev.get("turn_id") or "").strip()
            if (
                ev_type in _TURN_START_EVENT_TYPES
                and ev_tid
                and ev_tid != str(previous_turn_id)
                and await self._is_call_follow_up_turn(ev_tid)
            ):
                return ev_tid, cursor
        has_live_fn = getattr(self.app_service, "_has_live_turn", None)
        started = time.monotonic()
        live_seen = False
        while not self._closed and time.monotonic() - started < timeout_s:
            before_cursor = cursor
            batch, next_cursor = await run_in_threadpool(
                events_fn,
                self.conversation_id,
                self.effective_user_id,
                cursor,
            )
            if next_cursor is not None:
                cursor = next_cursor
            for raw_ev in list(batch or ()):
                if not isinstance(raw_ev, Mapping):
                    continue
                ev_type = str(raw_ev.get("event_type") or "").strip().lower()
                ev_tid = str(raw_ev.get("turn_id") or "").strip()
                if (
                    ev_type in _TURN_START_EVENT_TYPES
                    and ev_tid
                    and ev_tid != str(previous_turn_id)
                    and await self._is_call_follow_up_turn(ev_tid)
                ):
                    # Re-read that batch from the new turn's observer (seen keys dedupe), so its first
                    # speech in the same batch as the start event is not skipped.
                    return ev_tid, before_cursor
            if not live_seen:
                if callable(has_live_fn):
                    try:
                        live_seen = bool(
                            await run_in_threadpool(has_live_fn, self.conversation_id, self.effective_user_id)
                        )
                    except Exception:  # noqa: BLE001
                        live_seen = False
                if not live_seen and time.monotonic() - started >= settle_s:
                    return None
            await asyncio.sleep(max(self.poll_interval_s, 0.05))
        return None

    def _seen_keys_for(self, turn_id: str) -> set[str]:
        """Event keys already handled for ``turn_id``, shared by every observer of that turn."""
        key = str(turn_id)
        seen = self._seen_event_keys_by_turn.get(key)
        if seen is None:
            while len(self._seen_event_keys_by_turn) >= 8:
                self._seen_event_keys_by_turn.pop(next(iter(self._seen_event_keys_by_turn)))
            seen = self._seen_event_keys_by_turn[key] = set()
        return seen

    def _delta_words_for(self, turn_id: str) -> deque[str]:
        """Normalized words already dispatched via ``assistant.delta`` fallback for ``turn_id``."""
        key = str(turn_id)
        words = self._delta_dispatched_words_by_turn.get(key)
        if words is None:
            while len(self._delta_dispatched_words_by_turn) >= 8:
                self._delta_dispatched_words_by_turn.pop(next(iter(self._delta_dispatched_words_by_turn)))
            words = self._delta_dispatched_words_by_turn[key] = deque()
        return words

    def _mark_turn_has_speak_events(self, turn_id: str) -> None:
        key = str(turn_id)
        if key:
            if len(self._turns_with_speak_events) >= 16 and key not in self._turns_with_speak_events:
                self._turns_with_speak_events.clear()
            self._turns_with_speak_events.add(key)

    async def _is_call_follow_up_turn(self, turn_id: str) -> bool:
        """Only a turn made from this call's queued speech (``live-q-`` key) is adopted and spoken.

        A Pulse proactive turn, a Friend delivery or a turn typed meanwhile is never taken over.
        Without a database handle (tests, legacy wiring) the start event is trusted.
        """
        engine = self._engine
        if engine is None:
            return True

        def _key() -> str | None:
            from sqlalchemy import select

            from agentos.persistence.postgres.schema import conversation_turns

            with engine.connect() as conn:
                return conn.execute(
                    select(conversation_turns.c.idempotency_key).where(conversation_turns.c.turn_id == str(turn_id))
                ).scalar_one_or_none()

        try:
            key = await run_in_threadpool(_key)
        except Exception:  # noqa: BLE001
            logger.debug("could not read the follow-up turn key", exc_info=True)
            return False
        return str(key or "").startswith(LIVE_QUEUED_INPUT_KEY_PREFIX)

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
        is_filler: bool = False,
    ) -> bool:
        if self._closed or self.session.audio_epoch != target_epoch:
            return False
        cleaned = _SPEAK_TAG_RE.sub("", clause_text).strip()
        if not cleaned:
            return False
        if not is_filler:
            if self._spoken_chars_turn_id != turn_id:
                self._spoken_chars_turn_id = turn_id
                self._spoken_chars = 0
                self._spoken_cap_hit = False
            if self._spoken_cap_hit:
                return False
            if self._spoken_chars + len(cleaned) > SPOKEN_CHARS_CAP_PER_TURN and self._spoken_chars > 0:
                # A long answer (lists, reports) stays readable on screen instead of a minute of audio.
                self._spoken_cap_hit = True
                cleaned = SPOKEN_CAP_NOTICE
            self._spoken_chars += len(cleaned)
            # Real content is now audible: a barge-in from here on interrupts it normally.
            self._audible_filler_only = False
        self._last_audible_dispatch_at = time.monotonic()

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
        if is_filler:
            self._filler_texts.append(cleaned)
            del self._filler_texts[:-8]
        if task is not None:
            self._turn_tts_tasks.add(task)
            task.add_done_callback(self._turn_tts_tasks.discard)
            if not is_filler:
                self._tts_task_texts[task] = cleaned
                task.add_done_callback(lambda t: self._tts_task_texts.pop(t, None))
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
        self._cancel_kept_turn_resume_timer()
        self._kept_turn_id = None
        if self._side_route_task is not None and not self._side_route_task.done():
            self._side_route_task.cancel()
        self._side_route_task = None
        self._reset_side_capture()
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
