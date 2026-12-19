from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal
from uuid import uuid4

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agentos.api.contracts import ApplicationNotFoundError, ApplicationValidationError
from agentos.agentic.speak_stream import BoundaryKind, PTBRProsodicChunker, ProsodicChunk, SpeakStreamParser
from agentos.live_voice.credentials import (
    CLOUD_VOICE_PROVIDERS,
    record_cloud_voice_usage,
    resolve_cloud_credential,
)
from agentos.live_voice.dictation import register_dictation_routes
from agentos.live_voice.engines import (
    OPENAI_TTS_SAMPLE_RATE,
    OPENAI_TTS_VOICES,
    LocalWhisperEngine,
    OpenRouterVoiceCatalog,
    VoiceEngineError,
    synthesize_libra_local,
    synthesize_libra_local_stream,
    synthesize_local,
    synthesize_openai_speech,
    synthesize_openrouter_speech,
    transcribe_cohere_local,
    transcribe_openai_compatible,
    transcribe_openrouter,
)
from agentos.live_voice.fast_llm import (
    FastVoiceTarget,
    LiveVoiceFastResponder,
    resolve_fast_voice_provider,
)
from agentos.live_voice.local_runtime import (
    ENGINE_SPECS,
    KOKORO_VOICES,
    LIBRA_DEFAULT_VOICE,
    LIBRA_PACES,
    LIBRA_STYLES,
    LIBRA_VOICES,
    LocalEngineError,
    LocalEngineRuntime,
    local_runtime,
)
from agentos.live_voice.hardware_governor import VoiceHardwareGovernor
from agentos.live_voice.orchestrator import (
    LiveSessionOrchestrator,
    LiveState,
    build_tts_meta_event,
    encode_binary_tts_frame,
    resolve_chat_application,
)
from agentos.live_voice.prosody_continuity import ProsodyContinuityEngine
from agentos.live_voice.providers import (
    SUPPORTED_STT_PROVIDERS,
    SUPPORTED_TTS_PROVIDERS,
    MultiProviderSTTAdapter,
    MultiProviderTTSAdapter,
    VoiceConfig,
    WordTiming,
    estimate_word_timings,
)
from agentos.live_voice.sidecar import DEFAULT_SIDECAR_PORT
from agentos.live_voice.sprites import AudioArbitrator, AudioSpriteBank
from agentos.live_voice.text_normalizer import (
    LIBRA_INLINE_TAGS,
    detect_text_language,
    map_vocal_markers_to_inline_tags,
    normalize_for_tts,
    resolve_normalization_profile,
)
from agentos.live_voice.vad_eou import (
    PTBRSemanticEOUDetector,
    SileroVADDetector,
    is_echo_of_recent_tts,
)
from agentos.live_voice.wake_word import (
    build_wake_prompt_hint,
    match_wake_word,
)

logger = logging.getLogger(__name__)

OPENROUTER_DEFAULT_STT_MODEL = "openai/whisper-large-v3-turbo"
LIVE_VOICE_PREVIEW_CONVERSATION_ID = "voice-preview"
MAX_WAKE_PCM_BYTES = 16000 * 2 * 6  # Máximo de 6s de áudio 16kHz PCM16 para wake word

# Limite máximo de 60 segundos de áudio PCM 16kHz mono Int16 (~1.92 MB) para prevenir DoS de memória
MAX_PCM_INPUT_BUFFER_BYTES = 16000 * 2 * 60


def _has_sufficient_wake_speech_energy(pcm_bytes: bytes, sample_rate: int = 16000) -> bool:
    """Require at least 6 voiced 32ms frames (RMS >= 0.020) and peak frame RMS >= 0.025
    before invoking Whisper on standby wake-word audio.
    """
    import numpy as np

    aligned = pcm_bytes if len(pcm_bytes) % 2 == 0 else pcm_bytes[:-1]
    if len(aligned) < 2:
        return False
    sr = max(8000, min(48000, int(sample_rate or 16000)))
    frame_samples = max(1, int(round(sr * 0.032)))
    samples = np.frombuffer(aligned, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size < frame_samples:
        return False
    voiced_frames = 0
    peak_rms = 0.0
    for offset in range(0, samples.size, frame_samples):
        frame = samples[offset : offset + frame_samples]
        if frame.size < frame_samples // 2:
            continue
        rms = float(np.sqrt(np.mean(np.square(frame))))
        if rms >= 0.020:
            voiced_frames += 1
        if rms > peak_rms:
            peak_rms = rms
    return voiced_frames >= 6 and peak_rms >= 0.025


def _split_terminal_sentences(text: str) -> list[str]:
    """Split text ONLY on terminal sentence punctuation (`.`, `!`, `?`, `…`),
    never mid-sentence on commas/colons/spaces, while guarding abbreviations
    (`Sr.`, `Av.`, `etc.`), decimals (`1.250`), versions (`v1.2`), and filenames (`app.py`).
    """
    sentences: list[str] = []
    n = len(text)
    start = 0
    i = 0
    while i < n:
        ch = text[i]
        if ch not in ".!?…":
            i += 1
            continue
        p_end = i + 1
        while p_end < n and text[p_end] in ".!?…":
            p_end += 1
        punct_run = text[i:p_end]
        if punct_run == ".":
            prev_ch = text[i - 1] if i > 0 else ""
            next_ch = text[p_end] if p_end < n else ""
            if prev_ch.isalnum() and next_ch.isalnum():
                i = p_end
                continue
            if PTBRProsodicChunker._is_abbreviation_at(text, p_end):
                i = p_end
                continue
        # Only split when followed by whitespace separating the next sentence
        if p_end < n and text[p_end].isspace():
            piece = text[start:p_end].strip()
            if piece:
                sentences.append(piece)
            j = p_end
            while j < n and text[j].isspace():
                j += 1
            start = j
            i = j
            continue
        i = p_end

    tail = text[start:].strip()
    if tail:
        sentences.append(tail)
    return sentences


def split_realtime_tts_clauses(
    text: str,
    *,
    max_chars: int = 120,
    min_chunk_chars: int = 38,
) -> list[str]:
    """Split text ONLY at terminal sentence boundaries (`.`, `!`, `?`, `…`) while merging
    short micro-fragments (`< min_chunk_chars`) into adjacent sentences so short openings/cognates
    are never isolated and no sentence is ever cut in half.
    """
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return []
    final_clauses = _split_terminal_sentences(cleaned)
    if not final_clauses:
        return []

    if min_chunk_chars > 0 and len(final_clauses) > 1:
        merged: list[str] = []
        i = 0
        while i < len(final_clauses):
            curr = final_clauses[i]
            while (
                len(curr) < min_chunk_chars
                and i + 1 < len(final_clauses)
                and len(curr) + 1 + len(final_clauses[i + 1]) <= max_chars
            ):
                i += 1
                curr = f"{curr} {final_clauses[i]}"
            if (
                len(curr) < min_chunk_chars
                and merged
                and len(merged[-1]) + 1 + len(curr) <= max_chars
            ):
                merged[-1] = f"{merged[-1]} {curr}"
            else:
                merged.append(curr)
            i += 1
        final_clauses = merged
    return final_clauses


def _safe_int(val: Any, default: int = 0, *, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        if val is None or isinstance(val, bool):
            out = default
        elif isinstance(val, float):
            if not math.isfinite(val):
                out = default
            else:
                out = int(round(val))
        else:
            out = int(round(float(str(val).strip())))
    except (ValueError, TypeError, OverflowError):
        out = default
    if minimum is not None:
        out = max(minimum, out)
    if maximum is not None:
        out = min(maximum, out)
    return out


def _safe_float(
    val: Any,
    default: float = 0.0,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    try:
        if val is None or isinstance(val, bool):
            out = default
        else:
            out = float(val)
            if not math.isfinite(out):
                out = default
    except (ValueError, TypeError, OverflowError):
        out = default
    if minimum is not None:
        out = max(minimum, out)
    if maximum is not None:
        out = min(maximum, out)
    return out


@dataclass(slots=True)
class LedgerChunkEntry:
    chunk_seq: int
    clean_text: str
    duration_ms: int
    word_timings: list[WordTiming]
    epoch: int = 1
    played_ms: int = 0


@dataclass(frozen=True, slots=True)
class BargeInResult:
    previous_epoch: int
    new_epoch: int
    interrupted_chunk_seq: int
    played_ms: int
    truncated_text: str
    unspoken_text: str
    system_receipt: str
    ignored_stale_epoch: bool = False


class SpokenTranscriptLedger:
    """Rastreador da palavra exata falada pelo TTS até o instante do Barge-in (`<80ms`).
    - Registra cada chunk enviada ao cliente com seus *word timings*.
    - No `barge_in`, incrementa `audio_epoch`, calcula quais palavras foram ouvidas antes de
      `played_ms` e gera `[SYSTEM_BARGE_IN_RECEIPT]` informando o que foi dito e o que ficou por dizer.
    """

    def __init__(self, *, initial_epoch: int = 1) -> None:
        self.audio_epoch: int = max(1, _safe_int(initial_epoch, 1))
        self._chunks: dict[int, LedgerChunkEntry] = {}
        self._last_barge_in: BargeInResult | None = None

    def reset_for_new_turn(self) -> None:
        self._chunks.clear()

    def has_chunks_for_epoch(self, epoch: int | None = None) -> bool:
        if epoch is None:
            return bool(self._chunks)
        return any(entry.epoch == epoch for entry in self._chunks.values())

    def total_duration_ms(self, epoch: int | None = None) -> int:
        if epoch is None:
            return sum(entry.duration_ms for entry in self._chunks.values())
        return sum(entry.duration_ms for entry in self._chunks.values() if entry.epoch == epoch)

    def register_chunk(
        self,
        *,
        chunk_seq: int,
        clean_text: str,
        duration_ms: int,
        word_timings: list[WordTiming] | None = None,
        epoch: int | None = None,
    ) -> LedgerChunkEntry:
        seq = _safe_int(chunk_seq, 0, minimum=0)
        dur = _safe_int(duration_ms, 1, minimum=1, maximum=300_000)
        timings = (
            list(word_timings)
            if word_timings is not None
            else estimate_word_timings(clean_text, dur)
        )
        entry = LedgerChunkEntry(
            chunk_seq=seq,
            clean_text=(clean_text or "").strip(),
            duration_ms=dur,
            word_timings=timings,
            epoch=self.audio_epoch if epoch is None else _safe_int(epoch, self.audio_epoch, minimum=1),
        )
        self._chunks[seq] = entry
        return entry

    def record_playback_progress(self, chunk_seq: int, played_ms: int) -> None:
        seq = _safe_int(chunk_seq, 0, minimum=0)
        entry = self._chunks.get(seq)
        if entry is not None:
            entry.played_ms = _safe_int(played_ms, 0, minimum=0, maximum=entry.duration_ms)

    def on_barge_in(
        self,
        *,
        epoch: int,
        chunk_seq: int,
        played_ms: int | float,
    ) -> BargeInResult:
        req_epoch = _safe_int(epoch, self.audio_epoch, minimum=0)
        target_seq = _safe_int(chunk_seq, 0, minimum=0)
        played = _safe_int(played_ms, 0, minimum=0, maximum=3_600_000)

        if req_epoch < self.audio_epoch:
            if self._last_barge_in is not None:
                return BargeInResult(
                    previous_epoch=self._last_barge_in.previous_epoch,
                    new_epoch=self.audio_epoch,
                    interrupted_chunk_seq=self._last_barge_in.interrupted_chunk_seq,
                    played_ms=self._last_barge_in.played_ms,
                    truncated_text=self._last_barge_in.truncated_text,
                    unspoken_text=self._last_barge_in.unspoken_text,
                    system_receipt=self._last_barge_in.system_receipt,
                    ignored_stale_epoch=True,
                )
            return BargeInResult(
                previous_epoch=req_epoch,
                new_epoch=self.audio_epoch,
                interrupted_chunk_seq=target_seq,
                played_ms=played,
                truncated_text="",
                unspoken_text="",
                system_receipt="",
                ignored_stale_epoch=True,
            )

        prev_epoch = self.audio_epoch
        self.audio_epoch += 1

        spoken_parts: list[str] = []
        unspoken_parts: list[str] = []

        for seq in sorted(self._chunks.keys()):
            entry = self._chunks[seq]
            if seq < target_seq:
                if entry.clean_text:
                    spoken_parts.append(entry.clean_text)
            elif seq == target_seq:
                heard_words: list[str] = []
                missed_words: list[str] = []
                for wt in entry.word_timings:
                    if played > 0 and wt.start_ms < played:
                        heard_words.append(wt.word)
                    else:
                        missed_words.append(wt.word)
                if heard_words:
                    spoken_parts.append(" ".join(heard_words))
                if missed_words:
                    unspoken_parts.append(" ".join(missed_words))
            else:
                if entry.clean_text:
                    unspoken_parts.append(entry.clean_text)

        spoken_joined = " ".join(spoken_parts).strip()
        unspoken_joined = " ".join(unspoken_parts).strip()

        if spoken_joined:
            spoken_clean_tail = spoken_joined.rstrip(",.;:!? ")
            truncated_text = f"{spoken_clean_tail}— [interrompido pelo usuário]"
        else:
            truncated_text = "[interrompido pelo usuário antes da primeira palavra]"

        receipt = (
            f"[SYSTEM_BARGE_IN_RECEIPT] O usuário interrompeu sua fala aos {played}ms "
            f"(epoch {prev_epoch} -> {self.audio_epoch}). "
            f'O que o usuário ouviu até o corte: "{truncated_text}". '
            f'O que ficou por dizer e NÃO foi ouvido: "{unspoken_joined}".'
        )

        result = BargeInResult(
            previous_epoch=prev_epoch,
            new_epoch=self.audio_epoch,
            interrupted_chunk_seq=target_seq,
            played_ms=played,
            truncated_text=truncated_text,
            unspoken_text=unspoken_joined,
            system_receipt=receipt,
            ignored_stale_epoch=False,
        )
        self._last_barge_in = result
        return result


def _parse_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "y", "on"}:
            return True
        if lowered in {"false", "0", "no", "n", "off", ""}:
            return False
    return default


@dataclass(slots=True)
class LiveVoiceSession:
    conversation_id: str
    voice_session_key: str = field(default_factory=lambda: uuid4().hex[:12])
    hardware_governor: VoiceHardwareGovernor = field(
        default_factory=VoiceHardwareGovernor
    )
    vad_detector: SileroVADDetector = field(
        default_factory=lambda: SileroVADDetector(ducking_multiplier=2.0)
    )
    eou_detector: PTBRSemanticEOUDetector = field(
        default_factory=PTBRSemanticEOUDetector
    )
    continuity_engine: ProsodyContinuityEngine = field(
        default_factory=ProsodyContinuityEngine
    )
    ledger: SpokenTranscriptLedger = field(default_factory=SpokenTranscriptLedger)
    stt_adapter: MultiProviderSTTAdapter = field(
        default_factory=MultiProviderSTTAdapter
    )
    tts_adapter: MultiProviderTTSAdapter = field(
        default_factory=MultiProviderTTSAdapter
    )
    arbitrator: AudioArbitrator = field(default_factory=AudioArbitrator)
    sprite_bank: AudioSpriteBank = field(default_factory=AudioSpriteBank)
    voice_config: VoiceConfig = field(default_factory=VoiceConfig)
    voice_llm_provider: str | None = None
    voice_llm_model: str | None = None
    recent_tts_texts: list[str | tuple[str, float]] = field(default_factory=list)
    pcm_input_buffer: bytearray = field(default_factory=bytearray)
    next_chunk_seq: int = 0
    _cached_stt_pcm_len: int = 0
    _cached_stt_transcript: str = ""

    @property
    def audio_epoch(self) -> int:
        return self.ledger.audio_epoch

    def record_recent_tts_text(self, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        self.recent_tts_texts.append((cleaned, time.monotonic()))
        if len(self.recent_tts_texts) > 8:
            self.recent_tts_texts = self.recent_tts_texts[-8:]

    def last_recent_tts_text(self) -> str | None:
        for entry in reversed(self.recent_tts_texts):
            if isinstance(entry, tuple) and len(entry) == 2:
                txt = str(entry[0] or "").strip()
            else:
                txt = str(entry or "").strip()
            if txt:
                return txt
        return None

    def clear_pcm_input(self) -> None:
        self.pcm_input_buffer.clear()
        self._cached_stt_pcm_len = 0
        self._cached_stt_transcript = ""

    def append_pcm_input(self, pcm_frame: bytes) -> None:
        if not pcm_frame:
            return
        self.pcm_input_buffer.extend(pcm_frame)
        self._cached_stt_pcm_len = 0
        self._cached_stt_transcript = ""
        if len(self.pcm_input_buffer) > MAX_PCM_INPUT_BUFFER_BYTES:
            overflow = len(self.pcm_input_buffer) - MAX_PCM_INPUT_BUFFER_BYTES
            # Mantém alinhamento par de 2 bytes (Int16)
            if overflow % 2 == 1:
                overflow += 1
            del self.pcm_input_buffer[:overflow]

    def update_config(self, payload: dict[str, Any]) -> VoiceConfig:
        tts_prov = str(payload.get("tts_provider") or self.voice_config.tts_provider).strip().lower()
        if tts_prov not in SUPPORTED_TTS_PROVIDERS and tts_prov != "system":
            tts_prov = self.voice_config.tts_provider

        stt_prov = str(payload.get("stt_provider") or self.voice_config.stt_provider).strip().lower()
        if stt_prov not in SUPPORTED_STT_PROVIDERS and stt_prov != "browser":
            stt_prov = self.voice_config.stt_provider

        speed = _safe_float(payload.get("speed"), self.voice_config.speed, minimum=0.5, maximum=2.0)

        if "tts_style" in payload or "style" in payload:
            raw_style = payload.get("tts_style") if "tts_style" in payload else payload.get("style")
            tts_style = str(raw_style).strip().lower() if raw_style else None
        else:
            tts_style = self.voice_config.tts_style

        if "tts_pace" in payload or "pace" in payload:
            raw_pace = payload.get("tts_pace") if "tts_pace" in payload else payload.get("pace")
            tts_pace = str(raw_pace).strip().lower() if raw_pace else None
        else:
            tts_pace = self.voice_config.tts_pace

        expressive_tags = (
            _parse_bool(payload["expressive_tags"], self.voice_config.expressive_tags)
            if "expressive_tags" in payload
            else self.voice_config.expressive_tags
        )

        if "normalization_profile" in payload:
            raw_np = payload.get("normalization_profile")
            cleaned_np = str(raw_np).strip().lower() if raw_np is not None else ""
            if cleaned_np in {"strict_spoken", "light", "off"}:
                normalization_profile = cleaned_np
            elif not cleaned_np:
                normalization_profile = None
            else:
                normalization_profile = self.voice_config.normalization_profile
        else:
            normalization_profile = self.voice_config.normalization_profile

        if "custom_pronunciations" in payload and isinstance(payload["custom_pronunciations"], dict):
            custom_pronunciations = {
                str(k): str(v) for k, v in payload["custom_pronunciations"].items() if str(k).strip()
            }
        else:
            custom_pronunciations = dict(self.voice_config.custom_pronunciations)

        raw_mode = str(payload.get("transcript_mode") or self.voice_config.transcript_mode or "clean").strip().lower()
        transcript_mode = "verbatim" if raw_mode == "verbatim" else "clean"
        tts_seed = _safe_int(payload.get("tts_seed"), self.voice_config.tts_seed, minimum=0, maximum=2_147_483_647)

        if "voice_llm_provider" in payload:
            raw_vprov = str(payload.get("voice_llm_provider") or "").strip().lower()
            self.voice_llm_provider = raw_vprov or None
        if "voice_llm_model" in payload:
            raw_vmodel = str(payload.get("voice_llm_model") or "").strip()
            self.voice_llm_model = raw_vmodel or None

        self.voice_config = VoiceConfig(
            tts_provider=tts_prov,
            tts_model=str(payload.get("tts_model") or self.voice_config.tts_model).strip()[:160],
            stt_provider=stt_prov,
            stt_model=str(payload.get("stt_model") or self.voice_config.stt_model).strip(),
            voice_id=str(payload.get("voice_id") or self.voice_config.voice_id).strip()[:160],
            reference_audio_path=payload.get(
                "reference_audio_path", self.voice_config.reference_audio_path
            ),
            speed=speed,
            language=str(payload.get("language") or self.voice_config.language or "auto").strip(),
            tts_style=tts_style,
            tts_pace=tts_pace,
            expressive_tags=expressive_tags,
            normalization_profile=normalization_profile,
            custom_pronunciations=custom_pronunciations,
            transcript_mode=transcript_mode,
            tts_seed=tts_seed,
        )
        return self.voice_config

    def synthesize_speak_text(
        self,
        raw_text: str,
        *,
        chunk_duration_override_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        text = (raw_text or "").strip()
        if not text:
            return []

        inner = re.sub(r"</?speak>", "", text, flags=re.IGNORECASE).strip()
        if not inner:
            return []

        chunks: list[ProsodicChunk] = []
        if chunk_duration_override_ms is not None:
            chunks.append(
                ProsodicChunk(
                    chunk_index=self.next_chunk_seq,
                    clean_text=inner,
                    tts_text=inner,
                    boundary_kind=BoundaryKind.PERIOD,
                    is_first_in_block=True,
                    is_last_in_block=True,
                )
            )
        else:
            parser = SpeakStreamParser()
            wrapped = text if "<speak>" in text.lower() else f"<speak>{inner}</speak>"
            res_feed = parser.feed(wrapped)
            res_flush = parser.finish(live_voice_enabled=True)
            chunks.extend(res_feed.chunks)
            chunks.extend(res_flush.chunks)
            if not chunks:
                chunks.append(
                    ProsodicChunk(
                        chunk_index=self.next_chunk_seq,
                        clean_text=inner,
                        tts_text=inner,
                        boundary_kind=BoundaryKind.PERIOD,
                        is_first_in_block=True,
                        is_last_in_block=True,
                    )
                )

        events: list[dict[str, Any]] = []
        for ch in chunks:
            seq = self.next_chunk_seq
            self.next_chunk_seq += 1

            synth = self.tts_adapter.synthesize_chunk(
                ch,
                voice_config=self.voice_config,
                continuity_state=self.continuity_engine.state,
                chunk_seq=seq,
                duration_override_ms=chunk_duration_override_ms,
            )
            processed_pcm = self.continuity_engine.process_chunk(
                synth.to_pcm_array(),
                ch.tts_text,
                ch.boundary_kind,
            )
            final_pcm_bytes = (
                synth.pcm_bytes
                if chunk_duration_override_ms is not None
                else processed_pcm.tobytes()
            )
            final_duration_ms = (
                int(chunk_duration_override_ms)
                if chunk_duration_override_ms is not None
                else int(round((len(processed_pcm) / synth.sample_rate) * 1000.0))
            )

            entry = self.ledger.register_chunk(
                chunk_seq=seq,
                clean_text=ch.clean_text,
                duration_ms=final_duration_ms,
                word_timings=synth.word_timings,
            )
            self.record_recent_tts_text(ch.clean_text)

            events.append(
                {
                    "type": "tts.chunk",
                    "audio_epoch": self.audio_epoch,
                    "chunk_seq": seq,
                    "clean_text": ch.clean_text,
                    "tts_text": ch.tts_text,
                    "boundary_kind": (
                        ch.boundary_kind.value
                        if isinstance(ch.boundary_kind, BoundaryKind)
                        else str(ch.boundary_kind)
                    ),
                    "sample_rate": synth.sample_rate,
                    "duration_ms": entry.duration_ms,
                    "pcm_base64": base64.b64encode(final_pcm_bytes).decode("ascii"),
                    "word_timings": [wt.to_dict() for wt in entry.word_timings],
                    "provider": synth.provider,
                    "model_id": synth.model_id,
                }
            )
        return events

    def register_audio_chunk(
        self,
        clean_text: str,
        audio_bytes: bytes,
        sample_rate: int,
        *,
        provider: str,
        encoding: str = "pcm16",
        is_continuation: bool = False,
    ) -> dict[str, Any]:
        """Ledger + echo bookkeeping for one chunk synthesized by a real engine.

        PCM carries its own length; an encoded chunk (MP3/WAV) is decoded by the
        browser, so its duration is estimated from the text for the ledger.
        """
        seq = self.next_chunk_seq
        self.next_chunk_seq += 1
        if encoding == "pcm16":
            payload = audio_bytes if len(audio_bytes) % 2 == 0 else audio_bytes[:-1]
            duration_ms = max(1, int(round(len(payload) / 2 / max(1, sample_rate) * 1000.0)))
        else:
            payload = audio_bytes
            duration_ms = max(400, len(clean_text.split()) * 330)
        effective_text = "" if is_continuation else (clean_text or "")
        entry = self.ledger.register_chunk(
            chunk_seq=seq,
            clean_text=effective_text,
            duration_ms=duration_ms,
            word_timings=[] if is_continuation else None,
        )
        if not is_continuation and effective_text.strip():
            self.record_recent_tts_text(effective_text)
        event: dict[str, Any] = {
            "type": "tts.chunk",
            "audio_epoch": self.audio_epoch,
            "epoch": self.audio_epoch,
            "chunk_seq": seq,
            "clean_text": effective_text,
            "tts_text": effective_text,
            "boundary_kind": BoundaryKind.PERIOD.value,
            "sample_rate": sample_rate,
            "duration_ms": entry.duration_ms,
            "encoding": encoding,
            "word_timings": [wt.to_dict() for wt in entry.word_timings],
            "provider": provider,
            "model_id": self.voice_config.tts_model,
        }
        if is_continuation:
            event["is_continuation"] = True
        if encoding == "pcm16":
            event["pcm_base64"] = base64.b64encode(payload).decode("ascii")
        else:
            event["audio_base64"] = base64.b64encode(payload).decode("ascii")
            event["mime"] = "audio/mpeg" if encoding == "mp3" else "audio/wav"
        return event

    def register_cloud_chunk(self, clean_text: str, pcm_bytes: bytes, sample_rate: int, *, provider: str) -> dict[str, Any]:
        return self.register_audio_chunk(clean_text, pcm_bytes, sample_rate, provider=provider)


REAL_TTS_PROVIDERS = frozenset({"libra_local", "openai", "openrouter", "kokoro", "chatterbox"})
LOCAL_TTS_PROVIDERS = frozenset({"libra_local", "kokoro", "chatterbox"})

# Live voice uses the same agent as a normal Pulse turn (low effort). The tool-less, memory-less
# Fast-Path LLM is kept behind this switch; it answered most turns and could not act on anything.
LIVE_VOICE_FAST_PATH_ENABLED = False

_OPENROUTER_PREFERRED_TTS_MODELS: tuple[str, ...] = (
    "elevenlabs/eleven-multilingual-v2",
    "elevenlabs/eleven-v3",
    "elevenlabs/eleven-flash-v2.5",
    "elevenlabs/eleven-turbo-v2.5",
    "openai/gpt-4o-mini-tts",
    "google/gemini-2.5-flash-preview-tts",
)
_OPENROUTER_ENGLISH_ONLY_TTS_MODELS: frozenset[str] = frozenset(
    {
        "elevenlabs/eleven-flash-v2",
        "elevenlabs/eleven-turbo-v2",
        "openai/tts-1",
        "openai/tts-1-hd",
    }
)
_OPENROUTER_PTBR_MODEL_UPGRADES: dict[str, str] = {
    "openai/tts-1": "openai/gpt-4o-mini-tts",
    "openai/tts-1-hd": "openai/gpt-4o-mini-tts",
    "elevenlabs/eleven-flash-v2": "elevenlabs/eleven-flash-v2.5",
    "elevenlabs/eleven-turbo-v2": "elevenlabs/eleven-turbo-v2.5",
}


def _select_default_openrouter_tts_model(speech_models: list[dict[str, Any]]) -> str | None:
    if not speech_models:
        return None
    available_ids = {str(m.get("id") or "") for m in speech_models}
    for preferred in _OPENROUTER_PREFERRED_TTS_MODELS:
        if preferred in available_ids:
            return preferred
    for m in speech_models:
        mid = str(m.get("id") or "")
        if mid and mid not in _OPENROUTER_ENGLISH_ONLY_TTS_MODELS:
            return mid
    return str(speech_models[0].get("id") or "") or None


def _select_preferred_voice(
    voices: list[str],
    requested_voice: str,
    *,
    language: str = "auto",
) -> str | None:
    req = (requested_voice or "").strip()
    if not voices:
        return req or None
    if req in voices:
        return req
    lang_norm = (language or "auto").strip().lower()
    if lang_norm.startswith("pt"):
        for v in voices:
            vl = v.lower()
            if "pt-br" in vl or "pt_br" in vl:
                return v
        for preferred_exact in ("pf_dora", "pm_alex"):
            for v in voices:
                if v.lower() == preferred_exact:
                    return v
        for v in voices:
            vl = v.lower()
            if vl.startswith(("pf_", "pm_")):
                return v
    for preferred_eleven in ("sarah", "aria", "brian"):
        for v in voices:
            if v.lower() == preferred_eleven:
                return v
    return voices[0]


def _select_preferred_ptbr_voice(voices: list[str], requested_voice: str) -> str | None:
    return _select_preferred_voice(voices, requested_voice, language="pt-BR")


def _resolve_openrouter_model_and_voice(
    session: LiveVoiceSession,
    catalog: OpenRouterVoiceCatalog,
) -> tuple[str, str | None]:
    model_id = (session.voice_config.tts_model or "").strip()
    lang_norm = (session.voice_config.language or "auto").strip().lower()
    if lang_norm.startswith("pt") and model_id in _OPENROUTER_PTBR_MODEL_UPGRADES:
        model_id = _OPENROUTER_PTBR_MODEL_UPGRADES[model_id]
    if "/" not in model_id:
        model_id = (
            _select_default_openrouter_tts_model(catalog.speech_models())
            or "elevenlabs/eleven-multilingual-v2"
        )
    model = catalog.model(model_id)
    if model is None and model_id in _OPENROUTER_PTBR_MODEL_UPGRADES.values():
        fallback_default = _select_default_openrouter_tts_model(catalog.speech_models())
        if fallback_default:
            model = catalog.model(fallback_default)
    voices = model["voices"] if model else []
    voice = _select_preferred_voice(voices, session.voice_config.voice_id, language=session.voice_config.language)
    return model_id, voice


def _voice_capabilities(
    governor: VoiceHardwareGovernor,
    services: Any,
    user_id: str | None,
    runtime: LocalEngineRuntime,
    catalog: OpenRouterVoiceCatalog,
) -> dict[str, Any]:
    """What can actually run for this person right now — never what merely could."""
    profile = governor.recommend()
    whisper = LocalWhisperEngine(runtime)
    whisper_installed = whisper.is_installed()
    whisper_device = whisper.device() if whisper_installed else ("cuda" if profile.has_cuda else "cpu")
    openai_ready = resolve_cloud_credential(services, user_id, "openai") is not None
    groq_ready = resolve_cloud_credential(services, user_id, "groq") is not None
    openrouter_ready = resolve_cloud_credential(services, user_id, "openrouter") is not None
    # The catalog is public, but it is only worth a request when the person can use it.
    speech_models = catalog.speech_models() if openrouter_ready else []
    transcription_models = catalog.transcription_models() if openrouter_ready else []
    engines = {engine: runtime.status(engine) for engine in ENGINE_SPECS}
    cohere_installed = bool(engines["cohere_stt"]["installed"])
    cohere_backend = str(engines["cohere_stt"]["backend_kind"])
    libra_installed = bool(engines["libra_tts"]["installed"])
    libra_backend = str(engines["libra_tts"]["backend_kind"])
    stt = {
        "cohere_local": {
            "available": cohere_installed,
            "device": engines["cohere_stt"]["device"] or ("cuda" if cohere_backend == "cuda" else "cpu"),
            "backend_kind": cohere_backend,
            "model_id": "cohere-transcribe-2.0-nano",
            "supports_streaming": True,
            "reason": (
                f"Cohere Transcribe 2 Nano pronto ({cohere_backend.upper()})."
                if cohere_installed
                else "Instale a stack local padrão para transcrição rápida e precisa em PT-BR."
            ),
            "install": engines["cohere_stt"],
        },
        "local_sidecar": {
            "available": whisper_installed,
            "device": whisper_device,
            "backend_kind": engines["whisper"]["backend_kind"],
            "model_id": "faster-whisper-large-v3-turbo" if whisper_device == "cuda" else "faster-whisper-small-int8",
            "reason": (
                f"Whisper local pronto ({'GPU' if whisper_device == 'cuda' else 'CPU'})."
                if whisper_installed
                else "Instale o Whisper local para transcrever sem nuvem."
            ),
            "install": engines["whisper"],
        },
        "openai": {
            "available": openai_ready,
            "model_id": "gpt-4o-mini-transcribe",
            "reason": "Usa a sua chave OpenAI." if openai_ready else "Configure uma chave OpenAI em Configurações → Provedores.",
        },
        "openrouter": {
            "available": openrouter_ready,
            "model_id": OPENROUTER_DEFAULT_STT_MODEL,
            "models": [{"id": m["id"], "name": m["name"]} for m in transcription_models],
            "reason": "Usa a sua chave OpenRouter." if openrouter_ready else "Configure uma chave OpenRouter em Configurações → Provedores.",
        },
        "groq": {
            "available": groq_ready,
            "model_id": "whisper-large-v3-turbo",
            "reason": "Usa GROQ_API_KEY." if groq_ready else "Defina GROQ_API_KEY no ambiente do Orin.",
        },
    }
    clips = [{"id": "default", "name": "Voz padrão do Chatterbox"}] + runtime.list_voice_clips()
    tts = {
        "libra_local": {
            "available": libra_installed,
            "model_id": "libra-tts",
            "models": [{"id": "libra-tts", "name": "Libra-TTS (24 kHz)", "voices": list(LIBRA_VOICES)}],
            "voices": list(LIBRA_VOICES),
            "default_voice": LIBRA_DEFAULT_VOICE,
            "styles": list(LIBRA_STYLES),
            "paces": list(LIBRA_PACES),
            "tags": sorted(LIBRA_INLINE_TAGS),
            "supports_inline_tags": True,
            "supports_streaming": True,
            "normalization_profile": resolve_normalization_profile("libra_local"),
            "backend_kind": libra_backend,
            "reason": (
                f"Libra-TTS pronto ({libra_backend.upper()}), 8 vozes, 12 estilos e tags expressivas."
                if libra_installed
                else "Instale a stack local padrão para voz 24 kHz natural com 8 vozes e 12 estilos."
            ),
            "install": engines["libra_tts"],
        },
        "openai": {
            "available": openai_ready,
            "model_id": "gpt-4o-mini-tts",
            "models": [{"id": m["id"], "name": m["label"], "voices": list(OPENAI_TTS_VOICES)} for m in SUPPORTED_TTS_PROVIDERS["openai"]["models"]],
            "voices": list(OPENAI_TTS_VOICES),
            "supports_inline_tags": False,
            "supports_streaming": False,
            "normalization_profile": resolve_normalization_profile("openai"),
            "reason": "Voz natural da OpenAI com a sua chave." if openai_ready else "Configure uma chave OpenAI em Configurações → Provedores.",
        },
        "openrouter": {
            "available": openrouter_ready and bool(speech_models),
            "model_id": _select_default_openrouter_tts_model(speech_models),
            "models": speech_models,
            "supports_inline_tags": False,
            "supports_streaming": False,
            "normalization_profile": resolve_normalization_profile("openrouter"),
            "reason": (
                "ElevenLabs, Gemini, Voxtral e outras vozes com a sua chave OpenRouter."
                if openrouter_ready
                else "Configure uma chave OpenRouter em Configurações → Provedores."
            ),
        },
        "kokoro": {
            "available": engines["kokoro"]["installed"],
            "model_id": "kokoro-82m-onnx",
            "models": [{"id": "kokoro-82m-onnx", "name": "Kokoro-82M v1.0", "voices": list(KOKORO_VOICES)}],
            "voices": list(KOKORO_VOICES),
            "supports_inline_tags": False,
            "supports_streaming": False,
            "normalization_profile": resolve_normalization_profile("kokoro"),
            "backend_kind": engines["kokoro"]["backend_kind"],
            "reason": "Leve, roda na CPU, sem internet." if engines["kokoro"]["installed"] else "Instale para ter uma voz local leve.",
            "install": engines["kokoro"],
        },
        "chatterbox": {
            "available": engines["chatterbox"]["installed"],
            "model_id": "chatterbox-multilingual",
            "models": [{"id": "chatterbox-multilingual", "name": "Chatterbox Multilingual", "voices": [c["id"] for c in clips]}],
            "voices": [c["id"] for c in clips],
            "voice_clips": clips,
            "supports_inline_tags": False,
            "supports_streaming": False,
            "normalization_profile": resolve_normalization_profile("chatterbox"),
            "backend_kind": engines["chatterbox"]["backend_kind"],
            "reason": (
                "Voz mais natural e clonável, roda na sua GPU."
                if engines["chatterbox"]["installed"]
                else "Instale para a voz local mais expressiva (recomenda GPU NVIDIA)."
            ),
            "install": engines["chatterbox"],
        },
    }
    if cohere_installed:
        recommended_stt = "cohere_local"
    elif whisper_installed:
        recommended_stt = "local_sidecar"
    elif openai_ready:
        recommended_stt = "openai"
    elif openrouter_ready:
        recommended_stt = "openrouter"
    elif groq_ready:
        recommended_stt = "groq"
    else:
        recommended_stt = "browser"
    if libra_installed:
        recommended_tts = "libra_local"
    elif engines["chatterbox"]["installed"] and profile.has_cuda:
        recommended_tts = "chatterbox"
    elif openai_ready:
        recommended_tts = "openai"
    elif tts["openrouter"]["available"]:
        recommended_tts = "openrouter"
    elif engines["kokoro"]["installed"]:
        recommended_tts = "kokoro"
    elif engines["chatterbox"]["installed"]:
        recommended_tts = "chatterbox"
    else:
        recommended_tts = "browser"
    return {
        "stt": stt,
        "tts": tts,
        "recommended_stt": recommended_stt,
        "recommended_tts": recommended_tts,
        "default_stack": runtime.default_stack_status(),
        "hardware": {
            "has_cuda": bool(profile.has_cuda),
            "device_name": profile.device_name,
            "total_vram_gb": profile.total_vram_gb,
            "free_vram_gb": profile.free_vram_gb,
        },
    }


class EngineInstallRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    device_mode: Literal["auto", "cpu"] = "auto"
    engine_device_modes: dict[str, Literal["auto", "cpu"]] | None = None


class VoiceClipUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=60)
    filename: str = Field(min_length=1, max_length=200)
    data_base64: str = Field(min_length=4, max_length=17_000_000)


class WakeCheckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pcm_base64: str | None = Field(default=None, max_length=320_000)
    sample_rate: int = Field(default=16000, ge=8000, le=48000)
    transcript_hint: str | None = Field(default=None, max_length=600)
    stt_provider: str | None = Field(default=None, max_length=64)
    stt_model: str | None = Field(default=None, max_length=160)
    language: str = Field(default="auto", max_length=32)
    custom_wake_words: list[str] | None = Field(default=None, max_length=8)
    custom_names: list[str] | None = Field(default=None, max_length=8)


def _verify_live_voice_conversation_owner(
    services: Any,
    user_id: str,
    conversation_id: str,
    *,
    require_engine: bool,
) -> None:
    """Verify ``conversation_id`` exists and belongs to ``user_id`` before accepting WS (B2)."""
    if str(conversation_id) == LIVE_VOICE_PREVIEW_CONVERSATION_ID:
        return

    from sqlalchemy import select

    from agentos.api.contracts import ApplicationNotFoundError
    from agentos.api.discord_routes import engine_from_services
    from agentos.persistence.postgres.schema import conversations

    engine = getattr(services, "engine", None) or (engine_from_services(services) if services is not None else None)
    if engine is None:
        if require_engine:
            raise ApplicationNotFoundError(conversation_id)
        return
    with engine.connect() as conn:
        row = conn.execute(
            select(conversations.c.conversation_id)
            .where(conversations.c.conversation_id == str(conversation_id))
            .where(conversations.c.user_id == str(user_id))
            .limit(1)
        ).first()
    if row is None:
        raise ApplicationNotFoundError(conversation_id)


def _resolve_initial_session_language(
    services: Any,
    user_id: str | None,
    conversation_id: str,
) -> str:
    """Resolve initial Live Voice language from ``UserLanguageStore`` + ``pulse_instances``."""
    from sqlalchemy import select

    from agentos.api.discord_routes import engine_from_services
    from agentos.i18n.language import resolve_effective_response_language
    from agentos.i18n.store import UserLanguageStore
    from agentos.persistence.postgres.schema import pulse_instances

    uid = str(user_id or "").strip()
    if not uid or services is None:
        return "auto"
    engine = getattr(services, "engine", None) or engine_from_services(services)
    if engine is None:
        return "auto"
    user_preferred: str | None = None
    pulse_language: str | None = None
    try:
        user_preferred = UserLanguageStore(engine).get(uid).preferred_language
    except Exception:
        user_preferred = None
    if str(conversation_id) != LIVE_VOICE_PREVIEW_CONVERSATION_ID:
        try:
            with engine.connect() as conn:
                pulse_language = conn.execute(
                    select(pulse_instances.c.response_language)
                    .where(pulse_instances.c.user_id == uid)
                    .where(pulse_instances.c.primary_conversation_id == str(conversation_id))
                    .limit(1)
                ).scalar_one_or_none()
        except Exception:
            pulse_language = None
    effective, auto_match = resolve_effective_response_language(
        pulse_language=pulse_language,
        user_preferred_language=user_preferred,
    )
    return "auto" if auto_match else effective


def register_live_voice_routes(
    app: FastAPI,
    services: Any = None,
    principal_for: Callable[..., Any] | None = None,
    *,
    principal_for_websocket: Callable[..., Any] | None = None,
    runtime: LocalEngineRuntime | None = None,
    openrouter_catalog: OpenRouterVoiceCatalog | None = None,
) -> None:
    """Registra as rotas HTTP e WebSocket do Motor de Áudio Full-Duplex do Orin:
    - `GET /v1/live-voice/hardware-status`
    - `GET /v1/live-voice/capabilities`
    - `GET|POST /v1/live-voice/engines/{engine}/install`
    - `POST|DELETE /v1/live-voice/engines/chatterbox/voices`
    - `WEBSOCKET /v1/conversations/{conversation_id}/live`
    """
    governor = VoiceHardwareGovernor()
    engines_runtime = runtime or local_runtime()
    catalog = openrouter_catalog or OpenRouterVoiceCatalog()
    whisper = LocalWhisperEngine(engines_runtime)

    def _optional_user_id(request: Request) -> str | None:
        if principal_for is None:
            return None
        try:
            return str(principal_for(request).user_id)
        except Exception:
            return None

    def _mutable(request: Request, purpose: str) -> None:
        if principal_for is None:
            return
        principal = principal_for(request, mutable=True)
        security = getattr(services, "security", None)
        if security is not None:
            security.authorize(principal, action="conversation.create", resource_id=None, purpose=purpose)

    @app.get("/v1/live-voice/hardware-status")
    @app.get("/v1/live-voice/hardware")
    async def get_live_voice_hardware_status(request: Request) -> JSONResponse:
        def _load_hardware_profile() -> HardwareProfile:
            _optional_user_id(request)
            return governor.recommend()

        profile = await run_in_threadpool(_load_hardware_profile)
        profile_dict = profile.to_dict()
        reason_text = (
            "; ".join(profile.warnings)
            if profile.warnings
            else f"Preset {profile.preset} ({profile.tier}) com {profile.primary_tts_model} + {profile.recommended_stt_model}"
        )
        return JSONResponse(
            {
                "gpu_available": bool(profile.has_cuda),
                "gpu_name": profile.device_name,
                "total_vram_gb": profile.total_vram_gb,
                "free_vram_gb": profile.free_vram_gb,
                "free_ram_gb": 16.0,
                "cpu_idle_percent": 80.0,
                "recommended_tts_provider": profile.primary_tts_provider,
                "recommended_tts_model": profile.primary_tts_model,
                "recommended_stt_provider": profile.recommended_stt_provider,
                "recommended_stt_model": profile.recommended_stt_model,
                "reason": reason_text,
                "hardware_profile": profile_dict,
                "stt_providers": SUPPORTED_STT_PROVIDERS,
                "tts_providers": SUPPORTED_TTS_PROVIDERS,
                "sidecar": {
                    "host": "127.0.0.1",
                    "port": DEFAULT_SIDECAR_PORT,
                    "service_name": "voice-sidecar",
                },
            }
        )

    @app.get("/v1/live-voice/capabilities")
    async def get_live_voice_capabilities(request: Request) -> JSONResponse:
        def _load_capabilities() -> dict[str, Any]:
            if principal_for is not None:
                principal = principal_for(request)
                user_id: str | None = str(principal.user_id)
            else:
                user_id = None
            return _voice_capabilities(governor, services, user_id, engines_runtime, catalog)

        payload = await run_in_threadpool(_load_capabilities)
        return JSONResponse(payload)

    def _known_engine(engine: str) -> str:
        if engine not in ENGINE_SPECS:
            raise ApplicationNotFoundError(engine)
        return engine

    @app.get("/v1/live-voice/engines/default-stack/install")
    async def get_default_stack_install(request: Request) -> JSONResponse:
        def _status() -> dict[str, Any]:
            if principal_for is not None:
                principal_for(request)
            return engines_runtime.default_stack_status()

        return JSONResponse(await run_in_threadpool(_status))

    @app.post("/v1/live-voice/engines/default-stack/install")
    async def start_default_stack_install(
        request: Request,
        payload: EngineInstallRequest | None = None,
    ) -> JSONResponse:
        device_mode = payload.device_mode if payload is not None else "auto"
        engine_device_modes = payload.engine_device_modes if payload is not None else None

        def _start() -> dict[str, Any]:
            _mutable(request, "live_voice.install_default_stack")
            if engine_device_modes is not None:
                return engines_runtime.start_default_stack_install(
                    device_mode=device_mode,
                    engine_device_modes=dict(engine_device_modes),
                )
            return engines_runtime.start_default_stack_install(device_mode=device_mode)

        return JSONResponse(await run_in_threadpool(_start), status_code=202)

    @app.get("/v1/live-voice/engines/{engine}/install")
    async def get_engine_install(engine: str, request: Request) -> JSONResponse:
        def _status() -> dict[str, Any]:
            if principal_for is not None:
                principal_for(request)
            return engines_runtime.status(_known_engine(engine))

        return JSONResponse(await run_in_threadpool(_status))

    @app.post("/v1/live-voice/engines/{engine}/install")
    async def start_engine_install(
        engine: str,
        request: Request,
        payload: EngineInstallRequest | None = None,
    ) -> JSONResponse:
        device_mode = payload.device_mode if payload is not None else "auto"

        def _start() -> dict[str, Any]:
            _mutable(request, f"live_voice.install_{engine}")
            return engines_runtime.start_install(_known_engine(engine), device_mode=device_mode)

        return JSONResponse(await run_in_threadpool(_start), status_code=202)

    @app.delete("/v1/live-voice/engines/{engine}")
    async def uninstall_engine(engine: str, request: Request) -> JSONResponse:
        def _uninstall() -> tuple[dict[str, Any], int]:
            _mutable(request, f"live_voice.uninstall_{engine}")
            known = _known_engine(engine)
            try:
                status = engines_runtime.uninstall(known)
            except LocalEngineError as exc:
                if exc.code == "engine_install_in_progress":
                    return {"error": exc.code, "message": exc.message}, 409
                raise
            return {**status, "deleted": True}, 200

        body, status_code = await run_in_threadpool(_uninstall)
        return JSONResponse(body, status_code=status_code)

    @app.post("/v1/live-voice/engines/chatterbox/voices")
    async def upload_chatterbox_voice(payload: VoiceClipUpload, request: Request) -> JSONResponse:
        def _upload() -> dict[str, Any]:
            _mutable(request, "live_voice.voice_clip")
            try:
                return engines_runtime.save_voice_clip(payload.name, payload.filename, payload.data_base64)
            except ValueError as exc:
                raise ApplicationValidationError(str(exc)) from exc

        clip = await run_in_threadpool(_upload)
        return JSONResponse(clip, status_code=201)

    @app.delete("/v1/live-voice/engines/chatterbox/voices/{clip_id}")
    async def delete_chatterbox_voice(clip_id: str, request: Request) -> JSONResponse:
        def _delete() -> dict[str, Any]:
            _mutable(request, "live_voice.voice_clip")
            if not engines_runtime.delete_voice_clip(clip_id):
                raise ApplicationNotFoundError(clip_id)
            return {"id": clip_id, "deleted": True}

        return JSONResponse(await run_in_threadpool(_delete))

    def _transcribe(
        session: LiveVoiceSession,
        user_id: str | None,
        pcm: bytes,
        sample_rate: int,
        hint: str,
        *,
        prompt_hint: str | None = None,
    ) -> str:
        provider = session.voice_config.stt_provider
        if provider == "cohere_local":
            return transcribe_cohere_local(
                engines_runtime,
                pcm,
                sample_rate=sample_rate,
                language=session.voice_config.language,
                fallback_language="pt",
                mode=session.voice_config.transcript_mode,
                epoch=session.audio_epoch,
                session_key=session.voice_session_key,
            )
        if provider == "local_sidecar":
            return whisper.transcribe(
                pcm,
                sample_rate=sample_rate,
                language=session.voice_config.language,
                model_id=session.voice_config.stt_model,
                prompt_hint=prompt_hint,
            )
        if provider in CLOUD_VOICE_PROVIDERS:
            credential = resolve_cloud_credential(services, user_id, provider)
            if credential is None:
                raise VoiceEngineError(
                    "cloud_stt_no_key",
                    "Sem chave configurada para este provedor de transcrição.",
                    hint="GROQ_API_KEY" if provider == "groq" else "Configurações → Provedores",
                )
            if provider == "openrouter":
                model_id = session.voice_config.stt_model
                if "/" not in model_id:
                    model_id = OPENROUTER_DEFAULT_STT_MODEL
                transcript = transcribe_openrouter(
                    credential,
                    pcm,
                    sample_rate=sample_rate,
                    language=session.voice_config.language,
                    model_id=model_id,
                    prompt_hint=prompt_hint,
                )
                record_cloud_voice_usage(
                    services,
                    user_id,
                    credential,
                    kind="stt",
                    audio_bytes=len(pcm),
                    text_chars=len(transcript),
                    sample_rate=sample_rate,
                )
                return transcript
            default_model = SUPPORTED_STT_PROVIDERS[provider]["models"][0]["id"]
            model_id = session.voice_config.stt_model
            if model_id not in {m["id"] for m in SUPPORTED_STT_PROVIDERS[provider]["models"]}:
                model_id = default_model
            transcript = transcribe_openai_compatible(
                credential,
                pcm,
                sample_rate=sample_rate,
                language=session.voice_config.language,
                model_id=model_id,
                prompt_hint=prompt_hint,
            )
            record_cloud_voice_usage(
                services,
                user_id,
                credential,
                kind="stt",
                audio_bytes=len(pcm),
                text_chars=len(transcript),
                sample_rate=sample_rate,
            )
            return transcript
        if hint:
            return hint
        raise VoiceEngineError("stt_provider_unsupported", f"O provedor de transcrição {provider!r} ainda não é suportado.")

    @app.post("/v1/live-voice/wake-check")
    async def check_wake_word_route(payload: WakeCheckRequest, request: Request) -> JSONResponse:
        def _auth_wake_check() -> str | None:
            if principal_for is None:
                return None
            principal = principal_for(request, mutable=True)
            security = getattr(services, "security", None)
            if security is not None:
                security.authorize(principal, action="conversation.list", resource_id=None, purpose="live_voice.wake_check")
            return str(principal.user_id)

        user_id = await run_in_threadpool(_auth_wake_check)

        raw_custom = list(payload.custom_wake_words or []) + list(payload.custom_names or [])
        custom_words = [str(w).strip()[:40] for w in raw_custom if str(w).strip()]
        hint_text = (payload.transcript_hint or "").strip()
        if hint_text:
            matched = match_wake_word(hint_text, custom_names=custom_words)
            return JSONResponse(matched.to_dict())

        raw_b64 = (payload.pcm_base64 or "").strip()
        if not raw_b64:
            return JSONResponse(match_wake_word("", custom_names=custom_words).to_dict())
        try:
            pcm_bytes = base64.b64decode(raw_b64, validate=False)
        except Exception as exc:
            raise ApplicationValidationError("Invalid pcm_base64 payload") from exc
        if len(pcm_bytes) > MAX_WAKE_PCM_BYTES:
            raise ApplicationValidationError("Wake check audio exceeds maximum allowed duration")
        if not _has_sufficient_wake_speech_energy(pcm_bytes, payload.sample_rate):
            return JSONResponse(match_wake_word("", custom_names=custom_words).to_dict())

        def _run_wake_stt() -> dict[str, object]:
            caps = _voice_capabilities(governor, services, user_id, engines_runtime, catalog)
            req_prov = (payload.stt_provider or "").strip().lower()
            if req_prov in SUPPORTED_STT_PROVIDERS and caps["stt"].get(req_prov, {}).get("available"):
                chosen_prov = req_prov
            else:
                rec = str(caps.get("recommended_stt") or "")
                chosen_prov = rec if rec in SUPPORTED_STT_PROVIDERS else "local_sidecar"
            default_stt_model = str(caps["stt"].get(chosen_prov, {}).get("model_id") or "")
            stt_model = (payload.stt_model or "").strip() or default_stt_model

            temp_session = LiveVoiceSession(
                conversation_id="wake-check",
                hardware_governor=governor,
                voice_config=VoiceConfig(
                    stt_provider=chosen_prov,
                    stt_model=stt_model,
                    language=payload.language or "auto",
                ),
            )
            prompt_hint: str | None = None
            try:
                transcript = _transcribe(
                    temp_session,
                    user_id,
                    pcm_bytes,
                    payload.sample_rate,
                    "",
                    prompt_hint=prompt_hint,
                )
            except VoiceEngineError as exc:
                return {
                    **match_wake_word("", custom_names=custom_words).to_dict(),
                    "error_code": exc.code,
                    "error_message": exc.message,
                }
            return match_wake_word(transcript, custom_names=custom_words).to_dict()

        result = await run_in_threadpool(_run_wake_stt)
        return JSONResponse(result)

    def _prepare_spoken_text(session: LiveVoiceSession, text: str) -> str:
        provider = session.voice_config.tts_provider
        raw_profile = (session.voice_config.normalization_profile or "").strip().lower()
        supports_inline_tags = provider == "libra_local" and bool(session.voice_config.expressive_tags)
        if raw_profile == "off":
            cleaned = re.sub(r"</?speak>", "", text or "", flags=re.IGNORECASE)
            cleaned = map_vocal_markers_to_inline_tags(
                cleaned,
                supports_inline_tags=supports_inline_tags,
            )
            cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
            return cleaned if cleaned else text
        norm_profile = (
            raw_profile
            if raw_profile in {"strict_spoken", "light"}
            else resolve_normalization_profile(provider)
        )
        raw_lang = (session.voice_config.language or "").strip()
        norm_lang = (
            detect_text_language(text, fallback="pt")
            if not raw_lang or raw_lang.lower() == "auto"
            else raw_lang
        )
        spoken_text = normalize_for_tts(
            text,
            lang=norm_lang,
            profile=norm_profile,  # type: ignore[arg-type]
            supports_inline_tags=supports_inline_tags,
            custom_pronunciations=session.voice_config.custom_pronunciations or None,
        )
        return spoken_text if spoken_text.strip() else text

    def _synthesize(
        session: LiveVoiceSession,
        user_id: str | None,
        text: str,
        instructions: str | None,
        previous_text: str | None = None,
        target_epoch: int | None = None,
    ) -> tuple[bytes, int, str]:
        """Return (audio, sample rate, encoding) from the engine the session chose."""
        provider = session.voice_config.tts_provider
        spoken_text = _prepare_spoken_text(session, text)

        if provider == "libra_local":
            pcm, rate = synthesize_libra_local(
                engines_runtime,
                spoken_text,
                voice=session.voice_config.voice_id or LIBRA_DEFAULT_VOICE,
                language=session.voice_config.language,
                style=session.voice_config.tts_style,
                pace=session.voice_config.tts_pace,
                speed=session.voice_config.speed,
                seed=session.voice_config.tts_seed,
                epoch=target_epoch,
                session_key=session.voice_session_key,
                default_language="pt",
            )
            return pcm, rate, "pcm16"
        if provider in LOCAL_TTS_PROVIDERS:
            pcm, rate = synthesize_local(
                engines_runtime,
                provider,
                spoken_text,
                voice=session.voice_config.voice_id,
                speed=session.voice_config.speed,
                language=session.voice_config.language,
            )
            return pcm, rate, "pcm16"
        credential = resolve_cloud_credential(services, user_id, provider)
        if credential is None:
            raise VoiceEngineError(
                "cloud_tts_no_key",
                f"Sem chave {'OpenRouter' if provider == 'openrouter' else 'OpenAI'} para essa voz; usando a voz do sistema.",
                hint="Configurações → Provedores",
            )
        if provider == "openrouter":
            model_id, voice = _resolve_openrouter_model_and_voice(session, catalog)
            audio, encoding, rate = synthesize_openrouter_speech(
                credential,
                spoken_text,
                model_id=model_id,
                voice=voice,
                speed=session.voice_config.speed,
                language=session.voice_config.language,
                instructions=instructions,
                previous_text=previous_text,
            )
            record_cloud_voice_usage(
                services,
                user_id,
                credential,
                kind="tts",
                audio_bytes=len(audio),
                text_chars=len(spoken_text),
            )
            return audio, rate, encoding
        model_id = session.voice_config.tts_model
        if model_id not in {m["id"] for m in SUPPORTED_TTS_PROVIDERS["openai"]["models"]}:
            model_id = "gpt-4o-mini-tts"
        pcm = synthesize_openai_speech(
            credential,
            spoken_text,
            model_id=model_id,
            voice=session.voice_config.voice_id,
            speed=session.voice_config.speed,
            language=session.voice_config.language,
            instructions=instructions,
            previous_text=previous_text,
        )
        record_cloud_voice_usage(
            services,
            user_id,
            credential,
            kind="tts",
            audio_bytes=len(pcm),
            text_chars=len(spoken_text),
        )
        return pcm, OPENAI_TTS_SAMPLE_RATE, "pcm16"

    @app.websocket("/v1/conversations/{conversation_id}/live")
    @app.websocket("/v1/conversations/{conversation_id}/live-voice")
    async def live_voice_websocket(
        websocket: WebSocket,
        conversation_id: str,
    ) -> None:
        from agentos.api.browser_control_routes import WebSocketAuthError
        from agentos.api.contracts import ApplicationNotFoundError

        user_id: str | None = None
        chosen_subprotocol: str | None = None
        if principal_for_websocket is not None:
            def _call_ws_auth():
                try:
                    return principal_for_websocket(websocket, expected_purpose="ws.live_voice")
                except TypeError:
                    return principal_for_websocket(websocket)

            try:
                auth_result = await run_in_threadpool(_call_ws_auth)
            except WebSocketAuthError as exc:
                await websocket.close(code=exc.code, reason=exc.reason)
                return
            except Exception:
                await websocket.close(code=4401, reason="unauthorized")
                return

            if isinstance(auth_result, tuple):
                principal, chosen_subprotocol = auth_result
            else:
                principal, chosen_subprotocol = auth_result, None

            def _authorize_ws() -> str:
                security = getattr(services, "security", None)
                if security is not None:
                    security.validate_csrf(
                        principal,
                        websocket.query_params.get("csrf"),
                        websocket.headers.get("origin"),
                    )
                    security.authorize(
                        principal,
                        action="conversation.list",
                        resource_id=conversation_id,
                        purpose="conversation.live_voice",
                    )
                return str(principal.user_id)

            try:
                user_id = await run_in_threadpool(_authorize_ws)
            except Exception:
                await websocket.close(code=4403, reason="forbidden")
                return

            try:
                await run_in_threadpool(
                    _verify_live_voice_conversation_owner,
                    services,
                    user_id,
                    conversation_id,
                    require_engine=True,
                )
            except ApplicationNotFoundError:
                await websocket.close(code=4404, reason="conversation not found")
                return
            except Exception:
                await websocket.close(code=4403, reason="forbidden")
                return
        elif principal_for is not None:
            def _auth_ws() -> str:
                principal = principal_for(websocket)
                security = getattr(services, "security", None)
                if security is not None:
                    # A browser sends cookies on a cross-site WebSocket too, so the
                    # session's CSRF token travels in the query string instead.
                    security.validate_csrf(principal, websocket.query_params.get("csrf"), websocket.headers.get("origin"))
                    security.authorize(principal, action="conversation.list", resource_id=conversation_id, purpose="conversation.live_voice")
                return str(principal.user_id)

            try:
                user_id = await run_in_threadpool(_auth_ws)
            except Exception:
                await websocket.close(code=4401)
                return

            try:
                await run_in_threadpool(
                    _verify_live_voice_conversation_owner,
                    services,
                    user_id,
                    conversation_id,
                    require_engine=False,
                )
            except ApplicationNotFoundError:
                await websocket.close(code=4404, reason="conversation not found")
                return
            except Exception:
                await websocket.close(code=4403, reason="forbidden")
                return
        await websocket.accept(subprotocol=chosen_subprotocol)
        session = LiveVoiceSession(
            conversation_id=conversation_id,
            hardware_governor=governor,
        )
        hw_profile = await run_in_threadpool(session.hardware_governor.recommend)
        initial_language = await run_in_threadpool(
            _resolve_initial_session_language,
            services,
            user_id,
            conversation_id,
        )
        session.voice_config = VoiceConfig(
            tts_provider=hw_profile.primary_tts_provider,
            tts_model=hw_profile.primary_tts_model,
            stt_provider=hw_profile.recommended_stt_provider,
            stt_model=hw_profile.recommended_stt_model,
            language=initial_language,
        )

        ws_send_lock = asyncio.Lock()
        speak_pipeline_lock = asyncio.Lock()
        pending_tts_tasks: set[asyncio.Task[Any]] = set()
        tts_pipeline_sem = asyncio.Semaphore(2)
        last_scheduled_text: list[str] = []

        async def _ws_send(payload: dict[str, Any]) -> None:
            async with ws_send_lock:
                await websocket.send_json(payload)

        async def _send_tts_event_unlocked(
            ev: dict[str, Any],
            raw_audio: bytes | None = None,
            encoding: str = "pcm16",
            *,
            turn_id: str | None = None,
        ) -> None:
            if orchestrator.binary_tts and encoding == "pcm16":
                pcm_payload = (
                    raw_audio
                    if raw_audio is not None
                    else base64.b64decode(str(ev.get("pcm_base64") or ""))
                )
                if len(pcm_payload) % 2 == 1:
                    pcm_payload = pcm_payload[:-1]
                meta = build_tts_meta_event(
                    ev,
                    turn_id=turn_id or orchestrator.active_turn_id,
                )
                await websocket.send_json(meta)
                await websocket.send_bytes(
                    encode_binary_tts_frame(
                        pcm_payload,
                        epoch=int(ev["audio_epoch"]),
                        chunk_seq=int(ev["chunk_seq"]),
                        sample_rate=int(ev["sample_rate"]),
                    )
                )
                orchestrator.on_tts_audio_sent(int(ev["audio_epoch"]))
            else:
                await websocket.send_json(ev)
                orchestrator.on_tts_audio_sent(
                    int(ev.get("audio_epoch") or ev.get("epoch") or session.audio_epoch)
                )

        background_cancel_tasks: set[asyncio.Task[Any]] = set()

        def _schedule_engine_cancel(engine: str, epoch: int) -> None:
            cancel_task = asyncio.create_task(
                run_in_threadpool(
                    engines_runtime.cancel_engine,
                    engine,
                    epoch,
                    session_key=session.voice_session_key,
                )
            )
            background_cancel_tasks.add(cancel_task)
            cancel_task.add_done_callback(background_cancel_tasks.discard)

        def _cancel_pending_tts() -> None:
            for t in list(pending_tts_tasks):
                if not t.done():
                    t.cancel()
            pending_tts_tasks.clear()
            last_scheduled_text.clear()

        async def _stream_libra_clause(
            clause_text: str,
            target_epoch: int,
            *,
            turn_id: str | None = None,
        ) -> bool:
            """Stream PCM16 chunks incrementally from Libra-TTS, aborting immediately on epoch change."""
            if session.audio_epoch != target_epoch:
                return False
            spoken_text = _prepare_spoken_text(session, clause_text)
            loop = asyncio.get_running_loop()
            chunk_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
            stop_flag = threading.Event()

            def _produce() -> None:
                stream_iter = synthesize_libra_local_stream(
                    engines_runtime,
                    spoken_text,
                    voice=session.voice_config.voice_id or LIBRA_DEFAULT_VOICE,
                    language=session.voice_config.language,
                    style=session.voice_config.tts_style,
                    pace=session.voice_config.tts_pace,
                    speed=session.voice_config.speed,
                    seed=session.voice_config.tts_seed,
                    epoch=target_epoch,
                    session_key=session.voice_session_key,
                    default_language="pt",
                )
                try:
                    for ch in stream_iter:
                        if stop_flag.is_set() or session.audio_epoch != target_epoch:
                            break
                        loop.call_soon_threadsafe(chunk_queue.put_nowait, ("chunk", ch))
                except VoiceEngineError as exc:
                    loop.call_soon_threadsafe(chunk_queue.put_nowait, ("error", exc))
                except Exception as exc:  # noqa: BLE001
                    loop.call_soon_threadsafe(chunk_queue.put_nowait, ("unexpected", exc))
                finally:
                    close_fn = getattr(stream_iter, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:  # noqa: BLE001
                            pass
                    loop.call_soon_threadsafe(chunk_queue.put_nowait, ("done", None))

            producer = loop.run_in_executor(None, _produce)
            completed_normally = False
            try:
                while True:
                    if session.audio_epoch != target_epoch:
                        stop_flag.set()
                        return False
                    kind, payload_item = await chunk_queue.get()
                    if kind == "done":
                        completed_normally = True
                        return True
                    if kind == "error":
                        completed_normally = True
                        async with ws_send_lock:
                            if session.audio_epoch == target_epoch:
                                await websocket.send_json({**payload_item.to_event("tts.error"), "text": clause_text})
                        return False
                    if kind == "unexpected":
                        completed_normally = True
                        raise payload_item
                    pcm_bytes: bytes = payload_item.get("pcm_bytes") or b""
                    if not pcm_bytes:
                        continue
                    rate = int(payload_item.get("sample_rate") or 24000)
                    sub_idx = int(payload_item.get("sub_chunk_index", 0) or 0)
                    is_first_sub = bool(payload_item.get("is_first_sub_chunk", sub_idx == 0))
                    is_continuation = (not is_first_sub) or (sub_idx > 0)
                    chunk_text = "" if is_continuation else str(payload_item.get("utterance_text") or clause_text)
                    async with ws_send_lock:
                        if session.audio_epoch != target_epoch:
                            stop_flag.set()
                            return False
                        ev = session.register_audio_chunk(
                            chunk_text,
                            pcm_bytes,
                            rate,
                            provider="libra_local",
                            encoding="pcm16",
                            is_continuation=is_continuation,
                        )
                        await _send_tts_event_unlocked(
                            ev,
                            pcm_bytes,
                            "pcm16",
                            turn_id=turn_id,
                        )
            finally:
                stop_flag.set()
                if not completed_normally and not producer.done():
                    _schedule_engine_cancel("libra_tts", target_epoch)

        async def _run_speak_pipeline(
            clause_pairs: list[tuple[str, str | None]],
            target_epoch: int,
            provider: str,
            instructions_arg: str | None,
            *,
            turn_id: str | None = None,
        ) -> None:
            async def _synth_clause(clause_text: str, prev_text: str | None) -> tuple[bytes, int, str]:
                async with tts_pipeline_sem:
                    if session.audio_epoch != target_epoch:
                        raise asyncio.CancelledError()
                    return await run_in_threadpool(
                        _synthesize,
                        session,
                        user_id,
                        clause_text,
                        instructions_arg,
                        prev_text,
                        target_epoch,
                    )

            async with speak_pipeline_lock:
                if session.audio_epoch != target_epoch:
                    return
                if provider == "libra_local":
                    for clause_text, _prev in clause_pairs:
                        if session.audio_epoch != target_epoch:
                            break
                        try:
                            ok = await _stream_libra_clause(
                                clause_text,
                                target_epoch,
                                turn_id=turn_id,
                            )
                        except asyncio.CancelledError:
                            break
                        except VoiceEngineError as exc:
                            async with ws_send_lock:
                                if session.audio_epoch == target_epoch:
                                    await websocket.send_json({**exc.to_event("tts.error"), "text": clause_text})
                            break
                        except Exception as exc:  # noqa: BLE001
                            async with ws_send_lock:
                                if session.audio_epoch == target_epoch:
                                    await websocket.send_json(
                                        {
                                            "type": "tts.error",
                                            "provider": provider,
                                            "code": "tts_unexpected_error",
                                            "message": str(exc) or "Unexpected TTS streaming error",
                                            "retryable": True,
                                            "text": clause_text,
                                        }
                                    )
                            break
                        if not ok:
                            break
                    return

                clause_tasks: list[tuple[str, asyncio.Task[tuple[bytes, int, str]]]] = []
                for clause, prev in clause_pairs:
                    t = asyncio.create_task(_synth_clause(clause, prev))
                    clause_tasks.append((clause, t))

                try:
                    for clause_text, c_task in clause_tasks:
                        if session.audio_epoch != target_epoch:
                            break
                        try:
                            audio, rate, encoding = await c_task
                        except asyncio.CancelledError:
                            break
                        except VoiceEngineError as exc:
                            async with ws_send_lock:
                                if session.audio_epoch == target_epoch:
                                    await websocket.send_json({**exc.to_event("tts.error"), "text": clause_text})
                            break
                        except Exception as exc:  # noqa: BLE001
                            async with ws_send_lock:
                                if session.audio_epoch == target_epoch:
                                    await websocket.send_json(
                                        {
                                            "type": "tts.error",
                                            "provider": provider,
                                            "code": "tts_unexpected_error",
                                            "message": str(exc) or "Unexpected TTS synthesis error",
                                            "retryable": True,
                                            "text": clause_text,
                                        }
                                    )
                            break
                        async with ws_send_lock:
                            if session.audio_epoch != target_epoch:
                                break
                            ev = session.register_audio_chunk(
                                clause_text,
                                audio,
                                rate,
                                provider=provider,
                                encoding=encoding,
                            )
                            await _send_tts_event_unlocked(
                                ev,
                                audio,
                                encoding,
                                turn_id=turn_id,
                            )
                finally:
                    for _c, c_task in clause_tasks:
                        if not c_task.done():
                            c_task.cancel()

        async def _transcribe_async(pcm_payload: bytes, sample_rate: int, hint: str) -> str:
            return await run_in_threadpool(
                _transcribe, session, user_id, pcm_payload, sample_rate, hint
            )

        async def _enqueue_speak_for_orchestrator(
            raw_text: str,
            target_epoch: int,
            turn_id: str | None,
        ) -> asyncio.Task[Any] | None:
            provider = session.voice_config.tts_provider
            if provider in LOCAL_TTS_PROVIDERS or (
                provider in REAL_TTS_PROVIDERS
                and (principal_for is not None or principal_for_websocket is not None)
            ):
                clean = re.sub(r"</?speak>", "", raw_text, flags=re.IGNORECASE).strip()[:2000]
                clause_max = 120 if provider in LOCAL_TTS_PROVIDERS else 280
                clause_min = 38 if provider in LOCAL_TTS_PROVIDERS else 80
                clauses = split_realtime_tts_clauses(
                    clean,
                    max_chars=clause_max,
                    min_chunk_chars=clause_min,
                )
                if not clauses:
                    return None
                prev_tail = (
                    last_scheduled_text[-1]
                    if last_scheduled_text
                    else session.last_recent_tts_text()
                )
                clause_pairs: list[tuple[str, str | None]] = []
                for clause in clauses:
                    clause_pairs.append((clause, prev_tail))
                    last_scheduled_text.append(clause)
                    prev_tail = clause
                if len(last_scheduled_text) > 16:
                    del last_scheduled_text[:-16]
                pipeline_task = asyncio.create_task(
                    _run_speak_pipeline(
                        clause_pairs,
                        target_epoch,
                        provider,
                        None,
                        turn_id=turn_id,
                    )
                )
                pending_tts_tasks.add(pipeline_task)
                pipeline_task.add_done_callback(pending_tts_tasks.discard)
                return pipeline_task

            chunk_events = session.synthesize_speak_text(raw_text)
            for ev in chunk_events:
                if session.audio_epoch != target_epoch:
                    break
                async with ws_send_lock:
                    if session.audio_epoch != target_epoch:
                        break
                    await _send_tts_event_unlocked(ev, None, "pcm16", turn_id=turn_id)
            return None

        async def _send_barge_in_clear(barge: BargeInResult) -> None:
            async with ws_send_lock:
                await websocket.send_json(
                    {
                        "type": "audio.clear",
                        "previous_epoch": barge.previous_epoch,
                        "new_epoch": barge.new_epoch,
                        "interrupted_chunk_seq": barge.interrupted_chunk_seq,
                        "played_ms": barge.played_ms,
                        "truncated_text": barge.truncated_text,
                        "unspoken_text": barge.unspoken_text,
                        "system_receipt": barge.system_receipt,
                        "ignored_stale_epoch": barge.ignored_stale_epoch,
                    }
                )

        is_preview_session = str(conversation_id) == LIVE_VOICE_PREVIEW_CONVERSATION_ID
        chat_app = None if is_preview_session else resolve_chat_application(services)

        def _resolve_engine_and_cipher() -> tuple[Any, Any]:
            if services is None:
                return None, None
            try:
                from agentos.api.discord_routes import engine_from_services
                from agentos.persistence.provider_secrets import ProviderSecretCipher

                eng = getattr(services, "engine", None) or engine_from_services(services)
                cipher = (
                    getattr(services, "secret_cipher", None)
                    or getattr(getattr(services, "provider_api_keys", None), "_cipher", None)
                )
                if cipher is None and eng is not None:
                    try:
                        cipher = ProviderSecretCipher.from_environment(required=False)
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "Failed to initialize ProviderSecretCipher from environment for live voice fast-path: %s",
                            exc,
                        )
                        cipher = None
                return eng, cipher
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to resolve DB engine/cipher for live voice fast-path: %s",
                    exc,
                )
                return None, None

        db_engine, secret_cipher = _resolve_engine_and_cipher()
        fast_responder: LiveVoiceFastResponder | None = None
        fast_target_holder: list[FastVoiceTarget | None] = [None]
        background_prewarm_tasks: set[asyncio.Task[Any]] = set()

        def _schedule_bg(coro: Any) -> None:
            task = asyncio.create_task(coro)
            background_prewarm_tasks.add(task)
            task.add_done_callback(background_prewarm_tasks.discard)

        def _resolve_fast_target_sync(
            preferred_provider: str | None = None,
            preferred_model: str | None = None,
        ) -> FastVoiceTarget | None:
            if not LIVE_VOICE_FAST_PATH_ENABLED:
                # Every live turn goes through the full Pulse agent (memories, tools, sessions)
                # with low effort; the tool-less Fast-Path stays available behind this switch.
                return None
            if is_preview_session or db_engine is None or not user_id:
                return None
            conv_provider: str | None = None
            conv_model_id: str | None = None
            try:
                from sqlalchemy import select
                from agentos.persistence.postgres.schema import conversations

                with db_engine.connect() as conn:
                    row = conn.execute(
                        select(conversations.c.provider, conversations.c.model_id)
                        .where(conversations.c.conversation_id == str(conversation_id))
                        .where(conversations.c.user_id == str(user_id))
                        .limit(1)
                    ).mappings().first()
                if row is not None:
                    conv_provider = str(row.get("provider") or "").strip() or None
                    conv_model_id = str(row.get("model_id") or "").strip() or None
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to load conversation provider/model for live voice fast-path (%s): %s",
                    conversation_id,
                    exc,
                )
            try:
                return resolve_fast_voice_provider(
                    db_engine,
                    user_id=str(user_id),
                    conversation_provider=conv_provider,
                    conversation_model_id=conv_model_id,
                    secret_cipher=secret_cipher,
                    preferred_provider=preferred_provider,
                    preferred_model=preferred_model,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to resolve live voice fast-path provider for conversation %s: %s",
                    conversation_id,
                    exc,
                )
                return None

        def _schedule_prewarm() -> None:
            prewarm_fn = getattr(engines_runtime, "prewarm_engine", None)
            if callable(prewarm_fn):
                if session.voice_config.stt_provider == "cohere_local":
                    _schedule_bg(run_in_threadpool(prewarm_fn, "cohere_stt"))
                if session.voice_config.tts_provider == "libra_local":
                    _schedule_bg(run_in_threadpool(prewarm_fn, "libra_tts"))
            target = fast_target_holder[0]
            if fast_responder is not None and target is not None:
                _schedule_bg(run_in_threadpool(fast_responder.prewarm, target))

        initial_fast_target = await run_in_threadpool(_resolve_fast_target_sync, None, None)
        if initial_fast_target is not None:
            fast_target_holder[0] = initial_fast_target
            fast_responder = LiveVoiceFastResponder()

        async def _on_orchestrator_config_updated(cfg_payload: dict[str, Any]) -> None:
            nonlocal fast_responder
            should_resolve_fast = (
                "voice_llm_provider" in cfg_payload
                or "voice_llm_model" in cfg_payload
                or (
                    str(cfg_payload.get("orchestration") or "").strip().lower() == "server"
                    and fast_target_holder[0] is None
                )
            )
            if should_resolve_fast:
                resolved = await run_in_threadpool(
                    _resolve_fast_target_sync,
                    orchestrator.voice_llm_provider,
                    orchestrator.voice_llm_model,
                )
                fast_target_holder[0] = resolved
                if resolved is not None and fast_responder is None:
                    fast_responder = LiveVoiceFastResponder()
                    orchestrator._fast_responder = fast_responder
            _schedule_prewarm()

        record_fast_turn_fn = (
            getattr(chat_app, "record_fast_voice_turn", None)
            if chat_app is not None
            else None
        )
        orchestrator = LiveSessionOrchestrator(
            session=session,
            conversation_id=conversation_id,
            user_id=user_id,
            app_service=chat_app,
            send_json=_ws_send,
            transcribe_fn=_transcribe_async,
            enqueue_speak_fn=_enqueue_speak_for_orchestrator,
            cancel_tts_fn=_cancel_pending_tts,
            schedule_engine_cancel_fn=_schedule_engine_cancel,
            on_barge_in_clear=_send_barge_in_clear,
            fast_responder=fast_responder,
            fast_target_fn=lambda: fast_target_holder[0],
            record_fast_turn_fn=record_fast_turn_fn if callable(record_fast_turn_fn) else None,
            engine=db_engine,
            secret_cipher=secret_cipher,
            on_config_updated=_on_orchestrator_config_updated,
        )

        _schedule_prewarm()

        await _ws_send(
            {
                "type": "session.ready",
                "conversation_id": conversation_id,
                "audio_epoch": session.audio_epoch,
                "hardware_profile": hw_profile.to_dict(),
                "voice_config": session.voice_config.to_dict(),
            }
        )

        last_vad_state: bool | None = None
        try:
            while True:
                raw_msg = await websocket.receive()
                if raw_msg.get("type") == "websocket.disconnect":
                    break

                if "bytes" in raw_msg and raw_msg["bytes"] is not None:
                    pcm_frame: bytes = raw_msg["bytes"]
                    if orchestrator.is_server_orchestrated:
                        await orchestrator.handle_binary_audio(pcm_frame)
                        continue
                    session.append_pcm_input(pcm_frame)
                    is_voice = session.vad_detector.is_speech(pcm_frame)
                    # Only state changes are acknowledged: answering every 32 ms
                    # frame doubles the socket traffic for no information.
                    if is_voice != last_vad_state:
                        last_vad_state = is_voice
                        await _ws_send(
                            {
                                "type": "vad.frame",
                                "is_speech": is_voice,
                                "buffered_bytes": len(session.pcm_input_buffer),
                            }
                        )
                    continue

                text_data = raw_msg.get("text")
                if not text_data:
                    continue

                try:
                    msg = json.loads(text_data)
                except ValueError:
                    await _ws_send(
                        {"type": "error", "code": "invalid_json", "message": "Invalid JSON frame"}
                    )
                    continue

                if not isinstance(msg, dict):
                    await _ws_send(
                        {"type": "error", "code": "invalid_payload", "message": "JSON object expected"}
                    )
                    continue

                msg_type = str(msg.get("type") or "").strip().lower()

                if msg_type == "ping":
                    await _ws_send({"type": "pong", "audio_epoch": session.audio_epoch})

                elif msg_type == "config":
                    config_payload = (
                        {**msg, "orchestration": "client"}
                        if is_preview_session and "orchestration" in msg
                        else msg
                    )
                    await orchestrator.apply_config(config_payload)

                elif msg_type == "audio_reset":
                    if orchestrator.is_server_orchestrated:
                        await orchestrator.reset_audio_state()
                    else:
                        _cancel_pending_tts()
                        session.clear_pcm_input()
                    await _ws_send({"type": "audio.reset", "audio_epoch": session.audio_epoch})

                elif msg_type == "speak_text":
                    raw_text = str(msg.get("text") or "")
                    provider = session.voice_config.tts_provider
                    # Cloud voices need the person's key, so they run only on an authenticated socket.
                    if provider in LOCAL_TTS_PROVIDERS or (
                        provider in REAL_TTS_PROVIDERS
                        and (principal_for is not None or principal_for_websocket is not None)
                    ):
                        clean = re.sub(r"</?speak>", "", raw_text, flags=re.IGNORECASE).strip()[:2000]
                        clause_max = 120 if provider in LOCAL_TTS_PROVIDERS else 280
                        clause_min = 38 if provider in LOCAL_TTS_PROVIDERS else 80
                        clauses = split_realtime_tts_clauses(
                            clean,
                            max_chars=clause_max,
                            min_chunk_chars=clause_min,
                        )
                        if not clauses:
                            continue
                        prev_tail = (
                            last_scheduled_text[-1]
                            if last_scheduled_text
                            else session.last_recent_tts_text()
                        )
                        clause_pairs: list[tuple[str, str | None]] = []
                        for clause in clauses:
                            clause_pairs.append((clause, prev_tail))
                            last_scheduled_text.append(clause)
                            prev_tail = clause
                        if len(last_scheduled_text) > 16:
                            del last_scheduled_text[:-16]
                        instructions_arg = str(msg.get("instructions") or "") or None
                        explicit_turn_id = str(msg.get("turn_id") or "").strip() or orchestrator.active_turn_id
                        pipeline_task = asyncio.create_task(
                            _run_speak_pipeline(
                                clause_pairs,
                                session.audio_epoch,
                                provider,
                                instructions_arg,
                                turn_id=explicit_turn_id,
                            )
                        )
                        pending_tts_tasks.add(pipeline_task)
                        pipeline_task.add_done_callback(pending_tts_tasks.discard)
                        continue
                    override_raw = msg.get("chunk_duration_override_ms")
                    dur_override = (
                        _safe_int(override_raw, 1000, minimum=20, maximum=120_000)
                        if override_raw is not None
                        else None
                    )
                    chunk_events = session.synthesize_speak_text(
                        raw_text,
                        chunk_duration_override_ms=dur_override,
                    )
                    for ev in chunk_events:
                        async with ws_send_lock:
                            await _send_tts_event_unlocked(ev, None, "pcm16")

                elif msg_type == "playback_progress":
                    c_seq = _safe_int(msg.get("chunk_seq"), 0, minimum=0)
                    p_ms = _safe_int(msg.get("played_ms"), 0, minimum=0)
                    session.ledger.record_playback_progress(
                        chunk_seq=c_seq,
                        played_ms=p_ms,
                    )
                    orchestrator.record_playback_progress(chunk_seq=c_seq, played_ms=p_ms)
                    await _ws_send(
                        {
                            "type": "playback.ack",
                            "chunk_seq": c_seq,
                            "played_ms": p_ms,
                        }
                    )

                elif msg_type == "playback_idle":
                    idle_epoch_raw = msg.get("epoch")
                    if idle_epoch_raw is None:
                        idle_epoch_raw = msg.get("audio_epoch")
                    idle_epoch = (
                        _safe_int(idle_epoch_raw, session.audio_epoch, minimum=0)
                        if idle_epoch_raw is not None
                        else session.audio_epoch
                    )
                    await orchestrator.handle_playback_idle(epoch=idle_epoch)

                elif msg_type == "client_vad":
                    # Browser-STT clients report speech start/end so the server never talks over them.
                    orchestrator.note_client_vad(bool(msg.get("speaking")))

                elif msg_type == "barge_in":
                    barge_epoch = _safe_int(msg.get("epoch"), session.audio_epoch, minimum=0)
                    barge_seq = _safe_int(msg.get("chunk_seq"), 0, minimum=0)
                    barge_played = _safe_float(msg.get("played_ms"), 0.0, minimum=0.0)
                    if orchestrator.is_server_orchestrated:
                        # Client VAD (browser STT) fires on any sound: stop the audio, never the work.
                        barge = await orchestrator.handle_client_barge_in(
                            epoch=barge_epoch,
                            chunk_seq=barge_seq,
                            played_ms=barge_played,
                        )
                        if not barge.ignored_stale_epoch and orchestrator.state == LiveState.INTERRUPTED:
                            await orchestrator.set_state(LiveState.LISTENING)
                        continue
                    async with ws_send_lock:
                        barge = session.ledger.on_barge_in(
                            epoch=barge_epoch,
                            chunk_seq=barge_seq,
                            played_ms=barge_played,
                        )
                        if not barge.ignored_stale_epoch:
                            _cancel_pending_tts()
                            session.continuity_engine.reset()
                        await websocket.send_json(
                            {
                                "type": "audio.clear",
                                "previous_epoch": barge.previous_epoch,
                                "new_epoch": barge.new_epoch,
                                "interrupted_chunk_seq": barge.interrupted_chunk_seq,
                                "played_ms": barge.played_ms,
                                "truncated_text": barge.truncated_text,
                                "unspoken_text": barge.unspoken_text,
                                "system_receipt": barge.system_receipt,
                                "ignored_stale_epoch": barge.ignored_stale_epoch,
                            }
                        )
                    # H8: never call cancel_engine synchronously under lock on the event loop.
                    if session.voice_config.tts_provider == "libra_local" and not barge.ignored_stale_epoch:
                        _schedule_engine_cancel("libra_tts", barge.previous_epoch)

                elif msg_type == "user_utterance":
                    text_val = str(msg.get("text") or "").strip()[:4000]
                    if orchestrator.is_server_orchestrated:
                        if orchestrator.state == LiveState.PROCESSING_STT:
                            continue
                        await orchestrator.handle_browser_user_utterance(
                            text_val,
                            skip_echo_check=bool(msg.get("skip_echo_check", False)),
                            strong_barge_in_energy=bool(msg.get("strong_barge_in_energy", False)),
                            echo_threshold=_safe_float(msg.get("echo_threshold"), 0.65, minimum=0.1, maximum=0.99),
                        )
                    elif text_val:
                        await _ws_send(
                            {
                                "type": "stt.transcript",
                                "is_end_of_utterance": True,
                                "text": text_val,
                                "audio_epoch": session.audio_epoch,
                                "provider": "browser",
                                "model_id": "web-speech",
                            }
                        )
                    else:
                        await _ws_send({"type": "stt.empty", "audio_epoch": session.audio_epoch})

                elif msg_type == "audio_speech_end":
                    hint = str(msg.get("transcript_hint") or "").strip()
                    pcm_payload = bytes(session.pcm_input_buffer)
                    has_inline_pcm = False
                    if msg.get("pcm_base64"):
                        try:
                            pcm_payload = base64.b64decode(str(msg["pcm_base64"]))
                            has_inline_pcm = True
                        except Exception:
                            pass
                    sample_rate = _safe_int(msg.get("sample_rate"), 16000, minimum=8000, maximum=48000)
                    silence_ms = _safe_int(msg.get("silence_ms"), 420, minimum=0, maximum=60_000)
                    echo_threshold = _safe_float(msg.get("echo_threshold"), 0.65, minimum=0.1, maximum=0.99)
                    strong_barge = bool(msg.get("strong_barge_in_energy", False))

                    if orchestrator.is_server_orchestrated:
                        await orchestrator.handle_audio_speech_end(
                            pcm_payload=pcm_payload,
                            sample_rate=sample_rate,
                            transcript_hint=hint,
                            silence_ms=silence_ms,
                            has_inline_pcm=has_inline_pcm,
                            echo_threshold=echo_threshold,
                            strong_barge_in_energy=strong_barge,
                        )
                        continue

                    if pcm_payload and not hint:
                        if (
                            not has_inline_pcm
                            and session._cached_stt_transcript
                            and len(pcm_payload) == session._cached_stt_pcm_len
                        ):
                            transcript = session._cached_stt_transcript
                        else:
                            await _ws_send(
                                {
                                    "type": "stt.processing",
                                    "provider": session.voice_config.stt_provider,
                                    "audio_ms": int(len(pcm_payload) / 2 / sample_rate * 1000),
                                }
                            )
                            try:
                                transcript = await run_in_threadpool(
                                    _transcribe, session, user_id, pcm_payload, sample_rate, hint
                                )
                            except VoiceEngineError as exc:
                                session.clear_pcm_input()
                                await _ws_send(exc.to_event("stt.error"))
                                continue
                            session._cached_stt_pcm_len = len(pcm_payload)
                            session._cached_stt_transcript = transcript
                    else:
                        transcript = hint

                    if not transcript.strip():
                        session.clear_pcm_input()
                        await _ws_send({"type": "stt.empty", "audio_epoch": session.audio_epoch})
                        continue

                    # 1. Guarda Anti-Eco Textual
                    if is_echo_of_recent_tts(
                        transcript,
                        session.recent_tts_texts,
                        threshold=echo_threshold,
                        has_strong_barge_in_energy=strong_barge,
                    ):
                        session.clear_pcm_input()
                        await _ws_send(
                            {
                                "type": "vad.echo_discarded",
                                "text": transcript,
                                "audio_epoch": session.audio_epoch,
                            }
                        )
                        continue

                    # 2. Avaliação semântica de fim de turno PT-BR
                    eou = session.eou_detector.evaluate(transcript, silence_ms=silence_ms)
                    if not eou.is_end_of_utterance:
                        await _ws_send(
                            {
                                "type": "vad.eou_wait",
                                "is_end_of_utterance": False,
                                "required_silence_ms": eou.required_silence_ms,
                                "silence_ms": eou.silence_ms,
                                "detected_hold_marker": eou.detected_hold_marker,
                                "partial_text": transcript,
                                "audio_epoch": session.audio_epoch,
                            }
                        )
                        continue

                    session.clear_pcm_input()
                    await _ws_send(
                        {
                            "type": "stt.transcript",
                            "is_end_of_utterance": True,
                            "text": transcript,
                            "audio_epoch": session.audio_epoch,
                            "provider": session.voice_config.stt_provider,
                            "model_id": session.voice_config.stt_model,
                        }
                    )
        except WebSocketDisconnect:
            return
        finally:
            orchestrator.close()
            try:
                from agentos.providers.claude_cli.warm_voice_pool import WARM_VOICE_CLI_POOL

                WARM_VOICE_CLI_POOL.invalidate_conversation(str(conversation_id))
            except Exception:  # noqa: BLE001
                pass
            if fast_responder is not None:
                try:
                    fast_responder.close()
                except Exception:  # noqa: BLE001
                    pass

    register_dictation_routes(
        app,
        governor=governor,
        services=services,
        principal_for=principal_for,
        principal_for_websocket=principal_for_websocket,
        engines_runtime=engines_runtime,
        catalog=catalog,
        whisper=whisper,
        capabilities_fn=_voice_capabilities,
    )


__all__ = [
    "BargeInResult",
    "EngineInstallRequest",
    "LIVE_VOICE_PREVIEW_CONVERSATION_ID",
    "LedgerChunkEntry",
    "LiveVoiceSession",
    "MAX_PCM_INPUT_BUFFER_BYTES",
    "SpokenTranscriptLedger",
    "register_live_voice_routes",
    "split_realtime_tts_clauses",
]
