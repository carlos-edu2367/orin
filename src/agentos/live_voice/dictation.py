"""Stateless and streaming voice dictation backend for Orin.

Provides:
- `POST /v1/live-voice/transcribe`: one-shot HTTP transcription (up to 120s PCM16).
- `WS /v1/voice/dictate`: low-latency streaming dictation with live partial previews,
  automatic silence-based window rollover for long recordings (up to 5 minutes),
  cooperative cancellation, and zero coupling to `conversation_id`.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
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
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentos.api.contracts import ApplicationValidationError
from agentos.live_voice.credentials import (
    CLOUD_VOICE_PROVIDERS,
    record_cloud_voice_usage,
    resolve_cloud_credential,
)
from agentos.live_voice.engines import (
    LOCAL_WHISPER_MODEL_ALIASES,
    LocalWhisperEngine,
    OpenRouterVoiceCatalog,
    VoiceEngineError,
    transcribe_cohere_local,
    transcribe_openai_compatible,
    transcribe_openrouter,
)
from agentos.live_voice.hardware_governor import VoiceHardwareGovernor
from agentos.live_voice.local_runtime import LocalEngineRuntime
from agentos.live_voice.providers import SUPPORTED_STT_PROVIDERS

_LOGGER = logging.getLogger(__name__)

OPENROUTER_DEFAULT_STT_MODEL = "openai/whisper-large-v3-turbo"

# Safety ceilings
MAX_DICTATION_TOTAL_SECONDS = 300
MAX_TRANSCRIBE_HTTP_SECONDS = 120
MAX_TRANSCRIBE_HTTP_PCM_BYTES = 16000 * 2 * MAX_TRANSCRIBE_HTTP_SECONDS  # 3,840,000 bytes (120s @ 16kHz mono PCM16)
MAX_TRANSCRIBE_HTTP_BASE64_CHARS = 15_400_000  # Supports 120s @ 48kHz mono PCM16 (11,520,000 bytes -> 15,360,000 b64 chars)

# Speech energy & silence filtering (calibrated for quiet laptop microphones)
MIN_SPEECH_RMS = 0.0015
MIN_SPEECH_PEAK_FRAME_RMS = 0.003
TRAILING_SILENCE_MARGIN_SECONDS = 0.2

# Long-dictation active window rollover defaults
ROLLOVER_SOFT_SECONDS = 25.0
ROLLOVER_HARD_SECONDS = 32.0
ROLLOVER_TAIL_SEARCH_SECONDS = 6.0
ROLLOVER_WINDOW_SECONDS = 0.2
ROLLOVER_SILENCE_RMS_THRESHOLD = 0.004
ROLLOVER_RETRY_COOLDOWN_SECONDS = 5.0

# Finalization timeout ceiling
FINALIZE_TIMEOUT_SECONDS = 60.0

# VoiceEngineError codes that represent deterministic failures on finalize.
# These must NOT be marked retryable=True, otherwise the client loops in
# "Finalizando transcrição..." retrying a broken/uninstalled engine.
_NON_RETRYABLE_FINALIZE_ERROR_CODES: frozenset[str] = frozenset(
    {
        "local_engine_failed",
        "local_engine_not_installed",
        "stt_provider_unsupported",
        "cloud_stt_no_key",
        "cloud_stt_auth_error",
        "stt_not_configured",
    }
)

# Strict config validation patterns / allowlists
_LANGUAGE_RE = re.compile(r"^(auto|[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*)$")
LOCAL_SIDECAR_ALLOWED_MODELS: frozenset[str] = frozenset(
    {
        *(
            str(m.get("id") or "")
            for m in (SUPPORTED_STT_PROVIDERS.get("local_sidecar") or {}).get("models", [])
            if m.get("id")
        ),
        *LOCAL_WHISPER_MODEL_ALIASES.keys(),
        *LOCAL_WHISPER_MODEL_ALIASES.values(),
    }
)

# Partial preview coalescing / debounce defaults
PARTIAL_MIN_INITIAL_SECONDS = 0.45
PARTIAL_MIN_NEW_SECONDS = 0.55
PARTIAL_DEBOUNCE_SECONDS = 0.85

# Server-side STT provider priority for dictation
DICTATION_STT_PRIORITY: tuple[str, ...] = (
    "cohere_local",
    "local_sidecar",
    "openai",
    "openrouter",
    "groq",
)

_STT_NOT_AVAILABLE_HINT = "Instale o Cohere Transcribe 2 Nano em Configurações → Voz."


def _safe_int(value: Any, default: int, *, minimum: int | None = None, maximum: int | None = None) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    if minimum is not None and parsed < minimum:
        parsed = minimum
    if maximum is not None and parsed > maximum:
        parsed = maximum
    return parsed


def _normalize_mode(raw: Any) -> Literal["clean", "verbatim"]:
    return "verbatim" if str(raw or "").strip().lower() == "verbatim" else "clean"


def _parse_bool_strict(value: Any) -> bool:
    """Strictly parse a boolean from bool or canonical string ('true'/'false'/'1'/'0')."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1"}:
            return True
        if lowered in {"false", "0"}:
            return False
    raise ValueError(f"Valor booleano inválido: {value!r}")


def _validate_language(raw: Any) -> str:
    """Validate BCP-47-like language code or 'auto' (max 32 chars)."""
    if not isinstance(raw, str):
        raise ValueError("language deve ser uma string.")
    val = raw.strip() or "auto"
    if len(val) > 32 or not _LANGUAGE_RE.match(val):
        raise ValueError(f"Código de idioma inválido: {val!r}")
    return val


def trim_trailing_silence_pcm(
    pcm_bytes: bytes | bytearray | memoryview,
    sample_rate: int = 16000,
    *,
    margin_seconds: float = TRAILING_SILENCE_MARGIN_SECONDS,
    frame_seconds: float = 0.032,
    threshold_rms: float = MIN_SPEECH_RMS,
) -> bytes:
    """Trim prolonged trailing silence from PCM16 audio while keeping a safety margin (~200 ms)."""
    import numpy as np

    raw_len = len(pcm_bytes)
    aligned_len = raw_len - (raw_len % 2)
    if aligned_len < 2:
        return b""

    sr = max(8000, min(48000, int(sample_rate or 16000)))
    samples = np.frombuffer(pcm_bytes, dtype=np.int16, count=aligned_len // 2).astype(np.float32) / 32768.0
    if samples.size == 0:
        return b""

    frame_samples = max(1, int(round(sr * max(0.01, float(frame_seconds)))))
    full_frames = samples.size // frame_samples
    last_voiced_sample = 0

    if full_frames > 0:
        framed = samples[: full_frames * frame_samples].reshape(full_frames, frame_samples)
        frame_rms = np.sqrt(np.mean(np.square(framed), axis=1))
        voiced_indices = np.flatnonzero(frame_rms >= threshold_rms)
        if voiced_indices.size > 0:
            last_voiced_sample = int((voiced_indices[-1] + 1) * frame_samples)

    remainder = samples[full_frames * frame_samples :]
    if remainder.size > 0:
        rem_rms = float(np.sqrt(np.mean(np.square(remainder))))
        if rem_rms >= threshold_rms:
            last_voiced_sample = int(samples.size)

    if last_voiced_sample <= 0:
        return bytes(memoryview(pcm_bytes)[:aligned_len])

    margin_samples = max(0, int(round(sr * max(0.0, float(margin_seconds)))))
    end_sample = min(int(samples.size), last_voiced_sample + margin_samples)
    end_byte = min(aligned_len, end_sample * 2)
    end_byte -= end_byte % 2
    return bytes(memoryview(pcm_bytes)[:end_byte])


def pcm16_rms(pcm_bytes: bytes | bytearray | memoryview) -> float:
    """Return normalized RMS amplitude in [0.0, 1.0] for mono PCM16 little-endian audio."""
    import numpy as np

    raw_len = len(pcm_bytes)
    aligned_len = raw_len - (raw_len % 2)
    if aligned_len < 2:
        return 0.0
    samples = np.frombuffer(pcm_bytes, dtype=np.int16, count=aligned_len // 2).astype(np.float32) / 32768.0
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples))))


def has_dictation_speech_energy(pcm_bytes: bytes | bytearray | memoryview, sample_rate: int = 16000) -> bool:
    """Return True if PCM16 audio has energy above pure-silence floor.

    Uses both overall RMS and 32 ms peak-frame RMS so short utterances inside
    longer pauses are preserved while pure silence does not waste STT inference
    or trigger hallucinations.
    """
    import numpy as np

    raw_len = len(pcm_bytes)
    aligned_len = raw_len - (raw_len % 2)
    if aligned_len < 2:
        return False
    sr = max(8000, min(48000, int(sample_rate or 16000)))
    samples = np.frombuffer(pcm_bytes, dtype=np.int16, count=aligned_len // 2).astype(np.float32) / 32768.0
    if samples.size == 0:
        return False

    overall_rms = float(np.sqrt(np.mean(np.square(samples))))
    if overall_rms >= MIN_SPEECH_RMS:
        return True

    frame_samples = max(1, int(round(sr * 0.032)))
    if samples.size < frame_samples:
        return overall_rms >= MIN_SPEECH_PEAK_FRAME_RMS

    full_frames = samples.size // frame_samples
    if full_frames <= 0:
        return False
    framed = samples[: full_frames * frame_samples].reshape(full_frames, frame_samples)
    frame_rms = np.sqrt(np.mean(np.square(framed), axis=1))
    peak_rms = float(np.max(frame_rms)) if frame_rms.size else 0.0
    return peak_rms >= MIN_SPEECH_PEAK_FRAME_RMS


def _find_lowest_energy_split_stats(
    pcm_bytes: bytes | bytearray | memoryview,
    sample_rate: int,
    *,
    search_tail_seconds: float = ROLLOVER_TAIL_SEARCH_SECONDS,
    window_seconds: float = ROLLOVER_WINDOW_SECONDS,
) -> tuple[int, float, float]:
    """Find lowest-RMS 200 ms window in the last `search_tail_seconds`.

    Returns `(split_byte_offset, min_window_rms, median_window_rms)` where
    `split_byte_offset` is aligned to a 2-byte PCM16 sample boundary.
    """
    import numpy as np

    total_bytes = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if total_bytes < 4:
        return total_bytes, 0.0, 0.0

    sr = max(8000, min(48000, int(sample_rate or 16000)))
    bps = sr * 2
    search_bytes = max(4, int(round(bps * max(0.5, float(search_tail_seconds)))))
    search_bytes -= search_bytes % 2

    min_head_bytes = min(total_bytes // 2, max(2, bps))
    min_head_bytes -= min_head_bytes % 2
    search_start = max(min_head_bytes, total_bytes - search_bytes)
    search_start -= search_start % 2

    tail_len = total_bytes - search_start
    if tail_len < 4:
        rms = pcm16_rms(pcm_bytes[search_start:total_bytes])
        return total_bytes, rms, rms

    tail_samples = np.frombuffer(
        memoryview(pcm_bytes)[search_start:total_bytes],
        dtype=np.int16,
    ).astype(np.float32) / 32768.0

    win_samples = max(1, int(round(sr * max(0.02, float(window_seconds)))))
    if tail_samples.size <= win_samples:
        rms = float(np.sqrt(np.mean(np.square(tail_samples))))
        center = search_start + ((tail_len // 2) & ~1)
        return max(2, min(total_bytes, center)), rms, rms

    num_windows = tail_samples.size // win_samples
    framed = tail_samples[: num_windows * win_samples].reshape(num_windows, win_samples)
    rms_values = np.sqrt(np.mean(np.square(framed), axis=1))
    min_idx = int(np.argmin(rms_values))
    min_rms = float(rms_values[min_idx])
    median_rms = float(np.median(rms_values))

    center_sample = min_idx * win_samples + (win_samples // 2)
    split_byte = search_start + (center_sample * 2)
    split_byte -= split_byte % 2
    split_byte = max(2, min(total_bytes, split_byte))
    return split_byte, min_rms, median_rms


def find_lowest_energy_split_byte(
    pcm_bytes: bytes | bytearray | memoryview,
    sample_rate: int,
    *,
    search_tail_seconds: float = ROLLOVER_TAIL_SEARCH_SECONDS,
    window_seconds: float = ROLLOVER_WINDOW_SECONDS,
) -> tuple[int, float]:
    """Find the lowest-RMS 200 ms window within the last `search_tail_seconds`.

    Returns `(split_byte_offset, min_window_rms)` where `split_byte_offset` is
    aligned to a 2-byte PCM16 sample boundary.
    """
    split_byte, min_rms, _median_rms = _find_lowest_energy_split_stats(
        pcm_bytes,
        sample_rate,
        search_tail_seconds=search_tail_seconds,
        window_seconds=window_seconds,
    )
    return split_byte, min_rms


@dataclass(frozen=True, slots=True)
class ResolvedDictationSTT:
    provider: str
    model_id: str
    language: str
    mode: Literal["clean", "verbatim"]


def resolve_dictation_stt(
    caps: dict[str, Any],
    *,
    stt_provider: str = "auto",
    stt_model: str | None = None,
    language: str = "auto",
    mode: Literal["clean", "verbatim"] = "clean",
) -> ResolvedDictationSTT:
    """Resolve the active server-side STT provider and model for dictation."""
    stt_caps: dict[str, Any] = caps.get("stt") if isinstance(caps.get("stt"), dict) else {}
    req_provider = str(stt_provider or "auto").strip().lower()
    resolved_lang = str(language or "auto").strip() or "auto"
    resolved_mode = _normalize_mode(mode)

    chosen_provider: str | None = None
    if req_provider in {"", "auto"}:
        recommended = str(caps.get("recommended_stt") or "").strip().lower()
        if recommended in DICTATION_STT_PRIORITY and bool((stt_caps.get(recommended) or {}).get("available")):
            chosen_provider = recommended
        else:
            for candidate in DICTATION_STT_PRIORITY:
                if bool((stt_caps.get(candidate) or {}).get("available")):
                    chosen_provider = candidate
                    break
        if chosen_provider is None:
            raise VoiceEngineError(
                "stt_not_available",
                "Nenhum motor de transcrição configurado no servidor.",
                hint=_STT_NOT_AVAILABLE_HINT,
            )
    elif req_provider == "browser":
        raise VoiceEngineError(
            "stt_not_available",
            "Nenhum motor de transcrição configurado no servidor.",
            hint=_STT_NOT_AVAILABLE_HINT,
        )
    elif req_provider not in DICTATION_STT_PRIORITY:
        raise VoiceEngineError(
            "stt_provider_unsupported",
            f"O provedor de transcrição {req_provider!r} não é suportado no ditado.",
        )
    else:
        info = stt_caps.get(req_provider) or {}
        if not bool(info.get("available")):
            if req_provider in {"cohere_local", "local_sidecar"}:
                install_hint = "install:cohere_stt" if req_provider == "cohere_local" else "install:whisper"
                raise VoiceEngineError(
                    "local_stt_unavailable",
                    str(info.get("reason") or f"O provedor {req_provider} não está instalado."),
                    hint=install_hint,
                )
            raise VoiceEngineError(
                "cloud_stt_no_key",
                str(info.get("reason") or "Sem chave configurada para este provedor de transcrição."),
                hint="GROQ_API_KEY" if req_provider == "groq" else "Configurações → Provedores",
            )
        chosen_provider = req_provider

    provider_info = stt_caps.get(chosen_provider) or {}
    default_model = str(provider_info.get("model_id") or "").strip()
    if not default_model:
        provider_meta = SUPPORTED_STT_PROVIDERS.get(chosen_provider) or {}
        models_meta = provider_meta.get("models") or []
        if models_meta:
            default_model = str(models_meta[0].get("id") or "")

    requested_model = str(stt_model or "").strip()
    if chosen_provider == "openrouter":
        if requested_model and "/" in requested_model:
            resolved_model = requested_model
        elif default_model and "/" in default_model:
            resolved_model = default_model
        else:
            resolved_model = OPENROUTER_DEFAULT_STT_MODEL
    elif chosen_provider in {"openai", "groq"}:
        allowed_models = {
            str(m.get("id") or "")
            for m in (SUPPORTED_STT_PROVIDERS.get(chosen_provider) or {}).get("models", [])
        }
        if requested_model and (not allowed_models or requested_model in allowed_models):
            resolved_model = requested_model
        else:
            resolved_model = default_model
    elif chosen_provider == "local_sidecar":
        safe_default = (
            default_model
            if default_model in LOCAL_SIDECAR_ALLOWED_MODELS
            else "faster-whisper-large-v3-turbo"
        )
        if requested_model and requested_model in LOCAL_SIDECAR_ALLOWED_MODELS:
            resolved_model = requested_model
        else:
            resolved_model = safe_default
    else:
        resolved_model = requested_model or default_model

    return ResolvedDictationSTT(
        provider=chosen_provider,
        model_id=resolved_model,
        language=resolved_lang,
        mode=resolved_mode,
    )


def transcribe_dictation_pcm(
    pcm_bytes: bytes,
    *,
    sample_rate: int,
    resolved: ResolvedDictationSTT,
    engines_runtime: LocalEngineRuntime,
    whisper: LocalWhisperEngine,
    services: Any = None,
    user_id: str | None = None,
    is_partial: bool = False,
    epoch: int | None = None,
    session_key: str = "default",
) -> str:
    """Transcribe PCM16 dictation audio using the resolved STT provider."""
    if not pcm_bytes or not has_dictation_speech_energy(pcm_bytes, sample_rate):
        return ""

    provider = resolved.provider
    if provider == "cohere_local":
        return transcribe_cohere_local(
            engines_runtime,
            pcm_bytes,
            sample_rate=sample_rate,
            language=resolved.language,
            fallback_language="pt",
            mode=resolved.mode,
            partial=is_partial,
            epoch=epoch,
            session_key=session_key,
        ).strip()

    if provider == "local_sidecar":
        return whisper.transcribe(
            pcm_bytes,
            sample_rate=sample_rate,
            language=resolved.language,
            model_id=resolved.model_id,
        ).strip()

    if provider in CLOUD_VOICE_PROVIDERS:
        credential = resolve_cloud_credential(services, user_id, provider)
        if credential is None:
            raise VoiceEngineError(
                "cloud_stt_no_key",
                "Sem chave configurada para este provedor de transcrição.",
                hint="GROQ_API_KEY" if provider == "groq" else "Configurações → Provedores",
            )
        if provider == "openrouter":
            model_id = resolved.model_id if "/" in resolved.model_id else OPENROUTER_DEFAULT_STT_MODEL
            transcript = transcribe_openrouter(
                credential,
                pcm_bytes,
                sample_rate=sample_rate,
                language=resolved.language,
                model_id=model_id,
            ).strip()
        else:
            transcript = transcribe_openai_compatible(
                credential,
                pcm_bytes,
                sample_rate=sample_rate,
                language=resolved.language,
                model_id=resolved.model_id,
            ).strip()
        record_cloud_voice_usage(
            services,
            user_id,
            credential,
            kind="stt",
            audio_bytes=len(pcm_bytes),
            text_chars=len(transcript),
            sample_rate=sample_rate,
        )
        return transcript

    raise VoiceEngineError(
        "stt_provider_unsupported",
        f"O provedor de transcrição {provider!r} não é suportado no ditado.",
    )


def _join_text_parts(*parts: str) -> str:
    cleaned = [re.sub(r"\s+", " ", part.strip()) for part in parts if part and part.strip()]
    return " ".join(cleaned).strip()


@dataclass
class DictationSession:
    """Stateful windowing and coalescing manager for one streaming dictation session."""

    sample_rate: int = 16000
    stt_provider: str = "auto"
    stt_model: str | None = None
    language: str = "auto"
    mode: Literal["clean", "verbatim"] = "clean"
    live_preview: bool = True
    resolved_provider: str | None = None
    committed_parts: list[str] = field(default_factory=list)
    active_pcm: bytearray = field(default_factory=bytearray)
    _odd_byte_carry: bytes = field(default=b"", init=False, repr=False)
    total_audio_bytes: int = 0
    last_partial_audio_bytes: int = 0
    last_partial_at: float = 0.0
    session_key: str = field(default_factory=lambda: f"dictate-{uuid4().hex[:12]}")
    _epoch_seq: int = 0
    partial_epoch: int = 0
    rollover_epoch: int = 0
    finalize_epoch: int = 0
    generation: int = 0
    partial_in_flight: bool = False
    rollover_in_flight: bool = False
    rollover_retry_after: float = 0.0
    limit_exceeded: bool = False

    max_total_seconds: int = MAX_DICTATION_TOTAL_SECONDS
    rollover_soft_seconds: float = ROLLOVER_SOFT_SECONDS
    rollover_hard_seconds: float = ROLLOVER_HARD_SECONDS
    rollover_tail_search_seconds: float = ROLLOVER_TAIL_SEARCH_SECONDS
    rollover_window_seconds: float = ROLLOVER_WINDOW_SECONDS
    rollover_silence_rms_threshold: float = ROLLOVER_SILENCE_RMS_THRESHOLD
    partial_min_initial_seconds: float = PARTIAL_MIN_INITIAL_SECONDS
    partial_min_new_seconds: float = PARTIAL_MIN_NEW_SECONDS
    partial_debounce_seconds: float = PARTIAL_DEBOUNCE_SECONDS

    @property
    def bytes_per_second(self) -> int:
        return max(8000, min(48000, int(self.sample_rate or 16000))) * 2

    @property
    def max_total_bytes(self) -> int:
        return self.bytes_per_second * int(self.max_total_seconds)

    @property
    def active_duration_seconds(self) -> float:
        return len(self.active_pcm) / float(self.bytes_per_second)

    @property
    def total_duration_seconds(self) -> float:
        return self.total_audio_bytes / float(self.bytes_per_second)

    @property
    def total_duration_ms(self) -> int:
        return int(round(self.total_duration_seconds * 1000.0))

    @property
    def committed_text(self) -> str:
        return _join_text_parts(*self.committed_parts)

    @property
    def effective_live_preview(self) -> bool:
        """Disable continuous live preview on cloud providers to avoid API billing explosion."""
        if not self.live_preview:
            return False
        if self.resolved_provider in CLOUD_VOICE_PROVIDERS or self.resolved_provider == "browser":
            return False
        return True

    def append_pcm(self, chunk: bytes) -> bool:
        """Append PCM16 bytes preserving even Int16 alignment and prefix up to the 5-minute cap.

        Returns False if the 5-minute ceiling was reached/exceeded (truncated), True otherwise.
        """
        if not chunk:
            return not self.limit_exceeded
        if self.limit_exceeded:
            return False

        data = self._odd_byte_carry + chunk if self._odd_byte_carry else chunk
        aligned_len = len(data) & ~1
        aligned = data[:aligned_len]
        new_carry = data[aligned_len:]

        remaining = self.max_total_bytes - self.total_audio_bytes
        if remaining <= 0:
            self._odd_byte_carry = b""
            self.limit_exceeded = True
            return False

        if len(aligned) > remaining:
            fit_len = remaining & ~1
            if fit_len > 0:
                self.active_pcm.extend(aligned[:fit_len])
                self.total_audio_bytes += fit_len
            self._odd_byte_carry = b""
            self.limit_exceeded = True
            return False

        if len(aligned) == remaining and new_carry:
            if aligned:
                self.active_pcm.extend(aligned)
                self.total_audio_bytes += len(aligned)
            self._odd_byte_carry = b""
            self.limit_exceeded = True
            return False

        if aligned:
            self.active_pcm.extend(aligned)
            self.total_audio_bytes += len(aligned)
        self._odd_byte_carry = new_carry
        return True

    def should_run_partial(self, now: float) -> bool:
        """Return True when a live partial transcription should be dispatched."""
        if not self.effective_live_preview or self.partial_in_flight or self.rollover_in_flight:
            return False
        active_bytes = len(self.active_pcm)
        if active_bytes <= 0:
            return False
        bps = self.bytes_per_second
        if self.last_partial_at <= 0.0:
            return active_bytes >= int(bps * self.partial_min_initial_seconds)
        if (now - self.last_partial_at) < self.partial_debounce_seconds:
            return False
        new_bytes = self.total_audio_bytes - self.last_partial_audio_bytes
        return new_bytes >= int(bps * self.partial_min_new_seconds)

    def find_rollover_split_offset(self, now: float | None = None) -> int | None:
        """Return a safe byte offset (<= rollover_hard_seconds) to split `active_pcm`, or None."""
        if now is not None and now < self.rollover_retry_after:
            return None
        active_seconds = self.active_duration_seconds
        if active_seconds < self.rollover_soft_seconds:
            return None

        hard_max_bytes = max(4, int(round(self.bytes_per_second * self.rollover_hard_seconds)) & ~1)
        search_buf: bytearray | memoryview = (
            memoryview(self.active_pcm)[:hard_max_bytes]
            if len(self.active_pcm) > hard_max_bytes
            else self.active_pcm
        )
        split_byte, min_rms, median_rms = _find_lowest_energy_split_stats(
            search_buf,
            self.sample_rate,
            search_tail_seconds=self.rollover_tail_search_seconds,
            window_seconds=self.rollover_window_seconds,
        )
        relative_threshold = max(self.rollover_silence_rms_threshold, 0.3 * median_rms)
        if min_rms <= relative_threshold or active_seconds >= self.rollover_hard_seconds:
            return split_byte if split_byte > 0 else None
        return None

    def pop_rollover_pcm(self, now: float | None = None) -> bytes | None:
        """Extract the head segment for rollover consolidation, keeping only the tail active."""
        split_offset = self.find_rollover_split_offset(now=now)
        if split_offset is None:
            return None
        rollover_pcm = bytes(self.active_pcm[:split_offset])
        del self.active_pcm[:split_offset]
        self.last_partial_audio_bytes = self.total_audio_bytes - len(self.active_pcm)
        return rollover_pcm

    def restore_rollover_pcm(
        self,
        rollover_pcm: bytes,
        *,
        now: float | None = None,
        cooldown_seconds: float = ROLLOVER_RETRY_COOLDOWN_SECONDS,
    ) -> None:
        """Prepend failed rollover audio back to active_pcm and set retry cooldown."""
        if rollover_pcm:
            self.active_pcm[0:0] = rollover_pcm
        if now is not None and cooldown_seconds > 0.0:
            self.rollover_retry_after = now + cooldown_seconds

    def commit_part(self, text: str) -> None:
        cleaned = re.sub(r"\s+", " ", (text or "").strip())
        if cleaned:
            self.committed_parts.append(cleaned)

    def build_combined_text(self, interim_text: str) -> str:
        """Join committed rollover segments and interim text without duplicate spaces."""
        return _join_text_parts(self.committed_text, interim_text or "")

    def next_epoch(self) -> int:
        self._epoch_seq += 1
        return self._epoch_seq

    def next_partial_epoch(self) -> int:
        self.partial_epoch = self.next_epoch()
        return self.partial_epoch

    def reset(self) -> None:
        self.committed_parts.clear()
        self.active_pcm.clear()
        self._odd_byte_carry = b""
        self.total_audio_bytes = 0
        self.last_partial_audio_bytes = 0
        self.last_partial_at = 0.0
        self.partial_in_flight = False
        self.rollover_in_flight = False
        self.rollover_retry_after = 0.0
        self.limit_exceeded = False
        self.partial_epoch = self.next_epoch()
        self.rollover_epoch = 0
        self.finalize_epoch = 0
        self.generation += 1


class TranscribeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pcm_base64: str = Field(min_length=1, max_length=MAX_TRANSCRIBE_HTTP_BASE64_CHARS)
    sample_rate: int = Field(default=16000, ge=8000, le=48000)
    stt_provider: str = Field(default="auto", max_length=64)
    stt_model: str | None = Field(default=None, max_length=160)
    language: str = Field(default="auto", max_length=32)
    mode: Literal["clean", "verbatim"] = "clean"

    @field_validator("language")
    @classmethod
    def _check_language(cls, value: str) -> str:
        return _validate_language(value)


def _voice_error_http_response(exc: VoiceEngineError) -> JSONResponse:
    status_code = 400 if exc.code in {"stt_provider_unsupported"} else 503
    error_body: dict[str, Any] = {
        "code": exc.code,
        "message": exc.message,
    }
    if exc.hint:
        error_body["hint"] = exc.hint
    return JSONResponse({"error": error_body}, status_code=status_code)


def register_dictation_routes(
    app: FastAPI,
    *,
    governor: VoiceHardwareGovernor,
    services: Any = None,
    principal_for: Callable[..., Any] | None = None,
    principal_for_websocket: Callable[..., Any] | None = None,
    engines_runtime: LocalEngineRuntime,
    catalog: OpenRouterVoiceCatalog,
    whisper: LocalWhisperEngine,
    capabilities_fn: Callable[[VoiceHardwareGovernor, Any, str | None, LocalEngineRuntime, OpenRouterVoiceCatalog], dict[str, Any]],
) -> None:
    """Register stateless HTTP and streaming WebSocket dictation routes."""

    @app.post("/v1/live-voice/transcribe")
    async def transcribe_dictation_route(payload: TranscribeRequest, request: Request) -> JSONResponse:
        def _auth_transcribe() -> str | None:
            if principal_for is None:
                return None
            principal = principal_for(request, mutable=True)
            security = getattr(services, "security", None)
            if security is not None:
                security.authorize(
                    principal,
                    action="conversation.list",
                    resource_id=None,
                    purpose="live_voice.transcribe",
                )
            return str(principal.user_id)

        user_id = await run_in_threadpool(_auth_transcribe)

        raw_b64 = payload.pcm_base64.strip()
        if not raw_b64:
            raise ApplicationValidationError("Empty pcm_base64 payload")
        try:
            pcm_bytes = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise ApplicationValidationError("Invalid pcm_base64 payload") from exc

        max_bytes_for_rate = payload.sample_rate * 2 * MAX_TRANSCRIBE_HTTP_SECONDS
        if len(pcm_bytes) > max_bytes_for_rate:
            raise ApplicationValidationError(
                f"Dictation audio exceeds maximum allowed duration of {MAX_TRANSCRIBE_HTTP_SECONDS} seconds"
            )
        if len(pcm_bytes) % 2 != 0:
            raise ApplicationValidationError(
                "PCM16 audio payload must contain an even number of bytes"
            )

        duration_ms = int(round((len(pcm_bytes) / 2.0 / float(payload.sample_rate)) * 1000.0))

        def _run_http_transcribe() -> dict[str, Any]:
            caps = capabilities_fn(governor, services, user_id, engines_runtime, catalog)
            resolved = resolve_dictation_stt(
                caps,
                stt_provider=payload.stt_provider,
                stt_model=payload.stt_model,
                language=payload.language,
                mode=payload.mode,
            )
            text = transcribe_dictation_pcm(
                pcm_bytes,
                sample_rate=payload.sample_rate,
                resolved=resolved,
                engines_runtime=engines_runtime,
                whisper=whisper,
                services=services,
                user_id=user_id,
                is_partial=False,
                session_key=f"http-{uuid4().hex[:10]}",
            )
            return {
                "text": text,
                "duration_ms": duration_ms,
                "provider": resolved.provider,
                "model_id": resolved.model_id,
                "mode": resolved.mode,
            }

        try:
            result = await run_in_threadpool(_run_http_transcribe)
        except VoiceEngineError as exc:
            return _voice_error_http_response(exc)
        return JSONResponse(result)

    @app.websocket("/v1/voice/dictate")
    async def voice_dictation_websocket(websocket: WebSocket) -> None:
        from agentos.api.browser_control_routes import WebSocketAuthError

        user_id: str | None = None
        chosen_subprotocol: str | None = None
        if principal_for_websocket is not None:
            def _call_ws_auth() -> Any:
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
                        resource_id=None,
                        purpose="voice.dictate",
                    )
                return str(principal.user_id)

            try:
                user_id = await run_in_threadpool(_authorize_ws)
            except Exception:
                await websocket.close(code=4403, reason="forbidden")
                return
        elif principal_for is not None:
            def _auth_ws() -> str:
                principal = principal_for(websocket)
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
                        resource_id=None,
                        purpose="voice.dictate",
                    )
                return str(principal.user_id)

            try:
                user_id = await run_in_threadpool(_auth_ws)
            except Exception:
                await websocket.close(code=4401)
                return

        await websocket.accept(subprotocol=chosen_subprotocol)

        session = DictationSession()
        ws_send_lock = asyncio.Lock()
        caps_lock = threading.Lock()
        caps_cache: dict[str, Any] | None = None
        partial_task: asyncio.Task[None] | None = None
        rollover_task: asyncio.Task[None] | None = None
        finalize_task: asyncio.Task[None] | None = None
        background_cancel_tasks: set[asyncio.Task[Any]] = set()
        limit_notified = False

        async def _ws_send(payload: dict[str, Any]) -> bool:
            async with ws_send_lock:
                try:
                    await websocket.send_json(payload)
                    return True
                except (WebSocketDisconnect, RuntimeError):
                    return False

        def _schedule_cohere_cancel(epoch: int) -> None:
            if epoch <= 0:
                return

            async def _do_cancel() -> None:
                try:
                    await run_in_threadpool(
                        engines_runtime.cancel_engine,
                        "cohere_stt",
                        epoch,
                        session_key=session.session_key,
                    )
                except Exception:
                    _LOGGER.debug("cancel_engine failed for epoch=%s", epoch, exc_info=True)

            task = asyncio.create_task(_do_cancel())
            background_cancel_tasks.add(task)
            task.add_done_callback(background_cancel_tasks.discard)

        def _get_capabilities(*, refresh: bool = False) -> dict[str, Any]:
            nonlocal caps_cache
            with caps_lock:
                if refresh or caps_cache is None:
                    caps_cache = capabilities_fn(governor, services, user_id, engines_runtime, catalog)
                return caps_cache

        def _resolve_current_stt(
            *,
            mode_override: Literal["clean", "verbatim"] | None = None,
            refresh_caps: bool = False,
        ) -> ResolvedDictationSTT:
            caps = _get_capabilities(refresh=refresh_caps)
            resolved = resolve_dictation_stt(
                caps,
                stt_provider=session.stt_provider,
                stt_model=session.stt_model,
                language=session.language,
                mode=mode_override or session.mode,
            )
            session.resolved_provider = resolved.provider
            return resolved

        def _should_cancel_cohere_worker() -> bool:
            return session.resolved_provider in {None, "cohere_local"} or session.stt_provider in {
                "auto",
                "cohere_local",
            }

        def _cancel_partial_inference(*, force_worker_cancel: bool = False) -> None:
            nonlocal partial_task
            prev_epoch = session.partial_epoch
            session.next_partial_epoch()
            had_running = partial_task is not None and not partial_task.done()
            if had_running and partial_task is not None:
                partial_task.cancel()
            session.partial_in_flight = False
            if (had_running or force_worker_cancel) and _should_cancel_cohere_worker():
                _schedule_cohere_cancel(prev_epoch)

        def _cancel_rollover_inference(*, force_worker_cancel: bool = False) -> None:
            nonlocal rollover_task
            prev_epoch = session.rollover_epoch
            had_running = rollover_task is not None and not rollover_task.done()
            if had_running and rollover_task is not None:
                rollover_task.cancel()
            session.rollover_in_flight = False
            if (had_running or force_worker_cancel) and prev_epoch > 0 and _should_cancel_cohere_worker():
                _schedule_cohere_cancel(prev_epoch)

        def _cancel_finalize_inference(*, force_worker_cancel: bool = False) -> None:
            nonlocal finalize_task
            prev_epoch = session.finalize_epoch
            had_running = finalize_task is not None and not finalize_task.done()
            if had_running and finalize_task is not None:
                finalize_task.cancel()
            if (had_running or force_worker_cancel) and prev_epoch > 0 and _should_cancel_cohere_worker():
                _schedule_cohere_cancel(prev_epoch)

        # Initial capability probe (cached for session; refreshed only on `config`)
        def _probe_initial() -> tuple[str, str]:
            try:
                resolved = _resolve_current_stt(refresh_caps=True)
                return resolved.provider, resolved.model_id
            except VoiceEngineError:
                session.resolved_provider = "browser"
                return "browser", ""

        initial_provider, initial_model = await run_in_threadpool(_probe_initial)
        await _ws_send(
            {
                "type": "dictation.ready",
                "session_key": session.session_key,
                "stt_provider": initial_provider,
                "stt_model": initial_model,
                "live_preview": session.live_preview,
                "effective_live_preview": session.effective_live_preview,
                "max_duration_seconds": session.max_total_seconds,
            }
        )

        async def _run_rollover(
            rollover_pcm: bytes,
            rollover_epoch: int,
            expected_generation: int,
            sample_rate: int,
        ) -> None:
            try:
                def _transcribe_rollover() -> tuple[str, ResolvedDictationSTT]:
                    resolved = _resolve_current_stt(mode_override="clean")
                    text = transcribe_dictation_pcm(
                        rollover_pcm,
                        sample_rate=sample_rate,
                        resolved=resolved,
                        engines_runtime=engines_runtime,
                        whisper=whisper,
                        services=services,
                        user_id=user_id,
                        is_partial=False,
                        epoch=rollover_epoch,
                        session_key=session.session_key,
                    )
                    return text, resolved

                text, _resolved = await run_in_threadpool(_transcribe_rollover)
                if session.generation != expected_generation:
                    return
                if text:
                    session.commit_part(text)
                    await _ws_send(
                        {
                            "type": "dictation.partial",
                            "committed_text": session.committed_text,
                            "interim_text": "",
                            "text": session.committed_text,
                            "audio_ms": session.total_duration_ms,
                        }
                    )
            except asyncio.CancelledError:
                raise
            except VoiceEngineError as exc:
                _LOGGER.warning(
                    "Dictation rollover failed (%s); restoring %d bytes to active buffer",
                    exc.code,
                    len(rollover_pcm),
                )
                if session.generation == expected_generation:
                    session.restore_rollover_pcm(rollover_pcm, now=time.monotonic())
                    await _ws_send(exc.to_event("dictation.error"))
            except Exception:
                _LOGGER.warning(
                    "Dictation rollover encountered unexpected error; restoring %d bytes to active buffer",
                    len(rollover_pcm),
                    exc_info=True,
                )
                if session.generation == expected_generation:
                    session.restore_rollover_pcm(rollover_pcm, now=time.monotonic())
            finally:
                if session.generation == expected_generation and session.rollover_epoch == rollover_epoch:
                    session.rollover_in_flight = False

        async def _run_partial(
            pcm_snapshot: bytes,
            target_epoch: int,
            expected_generation: int,
            sample_rate: int,
            audio_ms: int,
        ) -> None:
            try:
                def _transcribe_partial() -> str:
                    resolved = _resolve_current_stt()
                    return transcribe_dictation_pcm(
                        pcm_snapshot,
                        sample_rate=sample_rate,
                        resolved=resolved,
                        engines_runtime=engines_runtime,
                        whisper=whisper,
                        services=services,
                        user_id=user_id,
                        is_partial=True,
                        epoch=target_epoch,
                        session_key=session.session_key,
                    )

                interim = await run_in_threadpool(_transcribe_partial)
                if session.generation != expected_generation or session.partial_epoch != target_epoch:
                    return
                combined = session.build_combined_text(interim)
                await _ws_send(
                    {
                        "type": "dictation.partial",
                        "committed_text": session.committed_text,
                        "interim_text": interim,
                        "text": combined,
                        "audio_ms": audio_ms,
                    }
                )
            except asyncio.CancelledError:
                raise
            except VoiceEngineError as exc:
                if session.generation == expected_generation and session.partial_epoch == target_epoch:
                    await _ws_send(exc.to_event("dictation.error"))
            except Exception:
                _LOGGER.warning("Dictation partial transcription failed", exc_info=True)
            finally:
                if session.generation == expected_generation and session.partial_epoch == target_epoch:
                    session.partial_in_flight = False

        async def _finalize_dictation(*, truncated: bool = False) -> None:
            nonlocal limit_notified
            expected_generation = session.generation
            _cancel_partial_inference()

            if rollover_task is not None and not rollover_task.done():
                try:
                    await asyncio.wait_for(rollover_task, timeout=FINALIZE_TIMEOUT_SECONDS)
                except asyncio.CancelledError:
                    raise
                except TimeoutError:
                    _LOGGER.warning("Timed out waiting for rollover during dictation finalization")
                    _cancel_rollover_inference(force_worker_cancel=True)
                except Exception:
                    _LOGGER.warning("Rollover task raised while awaiting in finalization", exc_info=True)

            if session.generation != expected_generation:
                return

            final_epoch = session.next_epoch()
            session.finalize_epoch = final_epoch
            raw_tail_pcm = bytes(session.active_pcm)
            duration_ms = session.total_duration_ms
            sample_rate = session.sample_rate
            tail_pcm = (
                trim_trailing_silence_pcm(raw_tail_pcm, sample_rate)
                if raw_tail_pcm
                else b""
            )

            def _transcribe_final() -> tuple[str, ResolvedDictationSTT]:
                resolved = _resolve_current_stt()
                tail_text = (
                    transcribe_dictation_pcm(
                        tail_pcm,
                        sample_rate=sample_rate,
                        resolved=resolved,
                        engines_runtime=engines_runtime,
                        whisper=whisper,
                        services=services,
                        user_id=user_id,
                        is_partial=False,
                        epoch=final_epoch,
                        session_key=session.session_key,
                    )
                    if tail_pcm
                    else ""
                )
                return tail_text, resolved

            try:
                tail_text, resolved = await asyncio.wait_for(
                    run_in_threadpool(_transcribe_final),
                    timeout=FINALIZE_TIMEOUT_SECONDS,
                )
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                _LOGGER.warning(
                    "Dictation finalization timed out after %.1fs; preserving session buffer",
                    FINALIZE_TIMEOUT_SECONDS,
                )
                if _should_cancel_cohere_worker():
                    _schedule_cohere_cancel(final_epoch)
                if session.generation == expected_generation:
                    await _ws_send(
                        {
                            "type": "dictation.error",
                            "code": "dictation_finalize_timeout",
                            "message": "A transcrição final excedeu o tempo limite. Tente finalizar novamente ou cancelar.",
                            "hint": "Tente novamente ou cancele a gravação.",
                            "committed_text": session.committed_text,
                            "retryable": True,
                        }
                    )
                return
            except VoiceEngineError as exc:
                _LOGGER.warning("Dictation finalization failed (%s); preserving session buffer", exc.code)
                if session.generation == expected_generation:
                    err_payload = exc.to_event("dictation.error")
                    err_payload.setdefault("hint", "")
                    err_payload["committed_text"] = session.committed_text
                    err_payload["retryable"] = exc.code not in _NON_RETRYABLE_FINALIZE_ERROR_CODES
                    await _ws_send(err_payload)
                return
            except Exception:
                _LOGGER.warning("Unexpected error during dictation finalization; preserving session buffer", exc_info=True)
                if session.generation == expected_generation:
                    await _ws_send(
                        {
                            "type": "dictation.error",
                            "code": "dictation_transcription_failed",
                            "message": "Falha ao concluir a transcrição do ditado.",
                            "hint": "Tente finalizar novamente ou cancelar a gravação.",
                            "committed_text": session.committed_text,
                            "retryable": True,
                        }
                    )
                return

            if session.generation != expected_generation:
                return

            committed_before_reset = session.committed_text
            final_text = session.build_combined_text(tail_text)
            payload: dict[str, Any] = {
                "type": "dictation.final",
                "text": final_text,
                "committed_text": committed_before_reset,
                "duration_ms": duration_ms,
                "provider": resolved.provider,
                "model_id": resolved.model_id,
                "mode": resolved.mode,
            }
            if truncated:
                payload["truncated"] = True
            session.reset()
            limit_notified = False
            await _ws_send(payload)

        try:
            while True:
                raw_msg = await websocket.receive()
                if raw_msg.get("type") == "websocket.disconnect":
                    break

                binary_chunk = raw_msg.get("bytes")
                if binary_chunk is not None:
                    if not binary_chunk:
                        continue
                    if finalize_task is not None and not finalize_task.done():
                        continue
                    if limit_notified:
                        continue
                    if not session.append_pcm(binary_chunk):
                        limit_notified = True
                        await _ws_send(
                            {
                                "type": "dictation.error",
                                "code": "dictation_limit_exceeded",
                                "message": f"Limite máximo de {session.max_total_seconds // 60} minutos de ditado atingido.",
                                "max_duration_seconds": session.max_total_seconds,
                            }
                        )
                        finalize_task = asyncio.create_task(_finalize_dictation(truncated=True))
                        continue

                    now = time.monotonic()

                    # 1. Check automatic rollover when active window exceeds soft/hard threshold
                    if not session.rollover_in_flight and (rollover_task is None or rollover_task.done()):
                        rollover_pcm = session.pop_rollover_pcm(now=now)
                        if rollover_pcm is not None:
                            _cancel_partial_inference()
                            rollover_epoch = session.next_epoch()
                            session.rollover_epoch = rollover_epoch
                            session.rollover_in_flight = True
                            rollover_task = asyncio.create_task(
                                _run_rollover(
                                    rollover_pcm,
                                    rollover_epoch,
                                    session.generation,
                                    session.sample_rate,
                                )
                            )

                    # 2. Check debounced / coalesced partial preview (local-only, at most 1 in-flight)
                    if (partial_task is None or partial_task.done()) and session.should_run_partial(now):
                        target_epoch = session.next_partial_epoch()
                        session.partial_in_flight = True
                        session.last_partial_at = now
                        session.last_partial_audio_bytes = session.total_audio_bytes
                        pcm_snapshot = bytes(session.active_pcm)
                        audio_ms = session.total_duration_ms
                        partial_task = asyncio.create_task(
                            _run_partial(
                                pcm_snapshot,
                                target_epoch,
                                session.generation,
                                session.sample_rate,
                                audio_ms,
                            )
                        )
                    continue

                text_payload = raw_msg.get("text")
                if not text_payload:
                    continue
                try:
                    msg = json.loads(text_payload)
                except ValueError:
                    await _ws_send(
                        {
                            "type": "dictation.error",
                            "code": "invalid_json",
                            "message": "Mensagem JSON inválida.",
                        }
                    )
                    continue
                if not isinstance(msg, dict):
                    continue

                msg_type = str(msg.get("type") or "").strip()
                if msg_type == "ping":
                    await _ws_send({"type": "pong"})
                elif msg_type == "config":
                    cand_provider = session.stt_provider
                    cand_model = session.stt_model
                    cand_language = session.language
                    cand_mode = session.mode
                    cand_live_preview = session.live_preview
                    cand_sample_rate = session.sample_rate
                    config_err: dict[str, Any] | None = None

                    if "stt_provider" in msg and msg["stt_provider"] is not None:
                        raw_prov = msg["stt_provider"]
                        if not isinstance(raw_prov, str):
                            config_err = {
                                "type": "dictation.error",
                                "code": "invalid_config",
                                "message": "stt_provider deve ser uma string.",
                            }
                        else:
                            stripped_prov = raw_prov.strip() or "auto"
                            if len(stripped_prov) > 64:
                                config_err = {
                                    "type": "dictation.error",
                                    "code": "invalid_config",
                                    "message": "stt_provider excede o limite de 64 caracteres.",
                                }
                            else:
                                cand_provider = stripped_prov

                    if config_err is None and "stt_model" in msg:
                        raw_model = msg["stt_model"]
                        if raw_model is None:
                            cand_model = None
                        elif not isinstance(raw_model, str):
                            config_err = {
                                "type": "dictation.error",
                                "code": "invalid_config",
                                "message": "stt_model deve ser uma string ou null.",
                            }
                        else:
                            stripped_model = raw_model.strip()
                            if len(stripped_model) > 160:
                                config_err = {
                                    "type": "dictation.error",
                                    "code": "invalid_config",
                                    "message": "stt_model excede o limite de 160 caracteres.",
                                }
                            else:
                                cand_model = stripped_model or None

                    if config_err is None and "language" in msg and msg["language"] is not None:
                        try:
                            cand_language = _validate_language(msg["language"])
                        except ValueError as exc:
                            config_err = {
                                "type": "dictation.error",
                                "code": "invalid_config",
                                "message": str(exc),
                            }

                    if config_err is None and "mode" in msg and msg["mode"] is not None:
                        raw_mode = msg["mode"]
                        if not isinstance(raw_mode, str) or raw_mode.strip().lower() not in {"clean", "verbatim"}:
                            config_err = {
                                "type": "dictation.error",
                                "code": "invalid_config",
                                "message": "mode deve ser 'clean' ou 'verbatim'.",
                            }
                        else:
                            cand_mode = _normalize_mode(raw_mode)

                    if config_err is None and "live_preview" in msg:
                        try:
                            cand_live_preview = _parse_bool_strict(msg["live_preview"])
                        except ValueError as exc:
                            config_err = {
                                "type": "dictation.error",
                                "code": "invalid_config",
                                "message": str(exc),
                            }

                    if config_err is None and "sample_rate" in msg and msg["sample_rate"] is not None:
                        raw_sr = msg["sample_rate"]
                        if isinstance(raw_sr, bool):
                            config_err = {
                                "type": "dictation.error",
                                "code": "invalid_config",
                                "message": "sample_rate deve ser um inteiro entre 8000 e 48000.",
                            }
                        else:
                            try:
                                parsed_sr = int(raw_sr)
                            except (TypeError, ValueError):
                                parsed_sr = -1
                            if parsed_sr < 8000 or parsed_sr > 48000:
                                config_err = {
                                    "type": "dictation.error",
                                    "code": "invalid_config",
                                    "message": "sample_rate deve ser um inteiro entre 8000 e 48000.",
                                }
                            elif session.total_audio_bytes > 0 and parsed_sr != session.sample_rate:
                                config_err = {
                                    "type": "dictation.error",
                                    "code": "sample_rate_locked",
                                    "message": "Não é possível alterar sample_rate com áudio já gravado.",
                                }
                            else:
                                cand_sample_rate = parsed_sr

                    if config_err is not None:
                        await _ws_send(config_err)
                        continue

                    def _validate_and_probe_config(
                        provider_val: str = cand_provider,
                        model_val: str | None = cand_model,
                        language_val: str = cand_language,
                        mode_val: Literal["clean", "verbatim"] = cand_mode,
                    ) -> tuple[ResolvedDictationSTT | None, VoiceEngineError | None]:
                        fresh_caps = _get_capabilities(refresh=True)
                        try:
                            resolved = resolve_dictation_stt(
                                fresh_caps,
                                stt_provider=provider_val,
                                stt_model=model_val,
                                language=language_val,
                                mode=mode_val,
                            )
                            return resolved, None
                        except VoiceEngineError as exc:
                            return None, exc

                    resolved_cfg, resolve_err = await run_in_threadpool(_validate_and_probe_config)
                    if resolve_err is not None and cand_provider.lower() != "auto":
                        await _ws_send(resolve_err.to_event("dictation.error"))
                        continue

                    session.stt_provider = cand_provider
                    session.stt_model = cand_model
                    session.language = cand_language
                    session.mode = cand_mode
                    session.live_preview = cand_live_preview
                    session.sample_rate = cand_sample_rate
                    if resolved_cfg is not None:
                        session.resolved_provider = resolved_cfg.provider
                        eff_provider = resolved_cfg.provider
                        eff_model = resolved_cfg.model_id
                    else:
                        session.resolved_provider = "browser"
                        eff_provider = session.stt_provider
                        eff_model = session.stt_model or ""

                    await _ws_send(
                        {
                            "type": "config.updated",
                            "stt_provider": eff_provider,
                            "stt_model": eff_model,
                            "language": session.language,
                            "mode": session.mode,
                            "live_preview": session.live_preview,
                            "effective_live_preview": session.effective_live_preview,
                            "sample_rate": session.sample_rate,
                        }
                    )
                elif msg_type == "dictation.finish":
                    if finalize_task is None or finalize_task.done():
                        finalize_task = asyncio.create_task(_finalize_dictation(truncated=False))
                elif msg_type == "dictation.cancel":
                    _cancel_partial_inference(force_worker_cancel=True)
                    _cancel_rollover_inference(force_worker_cancel=True)
                    _cancel_finalize_inference(force_worker_cancel=True)
                    session.reset()
                    limit_notified = False
                    if background_cancel_tasks:
                        try:
                            await asyncio.wait_for(
                                asyncio.gather(*list(background_cancel_tasks), return_exceptions=True),
                                timeout=1.0,
                            )
                        except (Exception, asyncio.CancelledError):
                            pass
                    await _ws_send({"type": "dictation.cancelled"})
        except (WebSocketDisconnect, asyncio.CancelledError):
            return
        finally:
            epochs_to_cancel: set[int] = set()
            pending_tasks: list[asyncio.Task[Any]] = []
            if partial_task is not None and not partial_task.done():
                if session.partial_epoch > 0:
                    epochs_to_cancel.add(session.partial_epoch)
                partial_task.cancel()
                pending_tasks.append(partial_task)
            if rollover_task is not None and not rollover_task.done():
                if session.rollover_epoch > 0:
                    epochs_to_cancel.add(session.rollover_epoch)
                rollover_task.cancel()
                pending_tasks.append(rollover_task)
            if finalize_task is not None and not finalize_task.done():
                if session.finalize_epoch > 0:
                    epochs_to_cancel.add(session.finalize_epoch)
                finalize_task.cancel()
                pending_tasks.append(finalize_task)

            session.reset()
            for active_epoch in epochs_to_cancel:
                try:
                    await run_in_threadpool(
                        engines_runtime.cancel_engine,
                        "cohere_stt",
                        active_epoch,
                        session_key=session.session_key,
                    )
                except (Exception, asyncio.CancelledError):
                    _LOGGER.debug("Disconnect cancel_engine failed for epoch=%s", active_epoch, exc_info=True)

            if pending_tasks:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*pending_tasks, return_exceptions=True),
                        timeout=2.0,
                    )
                except (Exception, asyncio.CancelledError):
                    pass

            if background_cancel_tasks:
                try:
                    await asyncio.wait_for(
                        asyncio.gather(*list(background_cancel_tasks), return_exceptions=True),
                        timeout=1.0,
                    )
                except (Exception, asyncio.CancelledError):
                    pass


__all__ = [
    "DICTATION_STT_PRIORITY",
    "DictationSession",
    "FINALIZE_TIMEOUT_SECONDS",
    "LOCAL_SIDECAR_ALLOWED_MODELS",
    "MAX_DICTATION_TOTAL_SECONDS",
    "MAX_TRANSCRIBE_HTTP_BASE64_CHARS",
    "MAX_TRANSCRIBE_HTTP_PCM_BYTES",
    "MAX_TRANSCRIBE_HTTP_SECONDS",
    "MIN_SPEECH_PEAK_FRAME_RMS",
    "MIN_SPEECH_RMS",
    "PARTIAL_DEBOUNCE_SECONDS",
    "PARTIAL_MIN_INITIAL_SECONDS",
    "PARTIAL_MIN_NEW_SECONDS",
    "ROLLOVER_HARD_SECONDS",
    "ROLLOVER_RETRY_COOLDOWN_SECONDS",
    "ROLLOVER_SILENCE_RMS_THRESHOLD",
    "ROLLOVER_SOFT_SECONDS",
    "ROLLOVER_TAIL_SEARCH_SECONDS",
    "ROLLOVER_WINDOW_SECONDS",
    "ResolvedDictationSTT",
    "TRAILING_SILENCE_MARGIN_SECONDS",
    "TranscribeRequest",
    "find_lowest_energy_split_byte",
    "has_dictation_speech_energy",
    "pcm16_rms",
    "register_dictation_routes",
    "resolve_dictation_stt",
    "transcribe_dictation_pcm",
    "trim_trailing_silence_pcm",
]
