"""Cohere Transcribe 2 Nano speech-to-text worker (isolated `cohere_stt` env).

Automatically selects:
- CUDA mode (`transformers` + PyTorch) on machines with an NVIDIA CUDA GPU.
- Pure-NumPy ONNX mode (`onnxruntime` + `numpy` + `tokenizers`, zero PyTorch)
  using `whisperian/cohere-transcribe-2.0-nano-onnx` on CPU-only machines.

Usage: cohere_worker.py [engine_dir]
"""
from __future__ import annotations

import inspect
import json
import os
import shutil
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np

try:
    from _protocol import CancelTracker, expose_windows_dll_directories, pcm16_from_base64, serve
except ImportError:  # pragma: no cover - imported as package in tests
    from agentos.live_voice.workers._protocol import (
        CancelTracker,
        expose_windows_dll_directories,
        pcm16_from_base64,
        serve,
    )

expose_windows_dll_directories()

TARGET_SAMPLE_RATE = 16000
SHORT_AUDIO_AUTO_LANG_THRESHOLD_SEC = 4.0
MAX_CHUNK_SECONDS = 35.0
CHUNK_SEARCH_WINDOW_SECONDS = 5.0
VOCAL_BAND_LOW_HZ = 100.0
VOCAL_BAND_HIGH_HZ = 3400.0
SILENCE_MIN_ACTIVE_MS = 140.0
SILENCE_PEAK_DBFS = -42.0
EDGE_TRIM_PADDING_MS = 60.0
REPETITION_SINGLE_TOKEN_LIMIT = 6
REPETITION_NGRAM_LIMIT = 4
REPETITION_NGRAM_SIZES: tuple[int, ...] = (2, 3, 4)
COHERE_CUDA_REPO = "CohereLabs/cohere-transcribe-2.0-nano"
COHERE_ONNX_REPO = "whisperian/cohere-transcribe-2.0-nano-onnx"
ONNX_DEFAULT_IGNORE_PATTERNS = [
    "alignment/*",
    "alignment_tokenizer/*",
    "encoder/model_with_timestamps.onnx",
    "encoder/model_with_timestamps.onnx*",
]

_model_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
_cancel_tracker = CancelTracker()
_engine: Any = None


def _normalize_iso_language(raw: str | None) -> str | None:
    cleaned = str(raw or "").strip().lower()
    if not cleaned or cleaned == "auto":
        return None
    base = cleaned.replace("_", "-").split("-")[0].strip()
    return base or None


def resolve_cohere_language(
    language: str | None,
    duration_seconds: float,
    *,
    fallback_language: str = "pt",
) -> str | None:
    """Resolve the language argument passed to Cohere Transcribe 2 Nano.

    Per Cohere's guidance, audio shorter than 4 seconds has unreliable automatic
    language detection, so `"auto"` falls back to `fallback_language` when
    `duration_seconds < 4.0`, and passes `None` (auto-detect) for `>= 4.0s`.
    """
    explicit = _normalize_iso_language(language)
    if explicit is not None:
        return explicit
    if float(duration_seconds) < SHORT_AUDIO_AUTO_LANG_THRESHOLD_SEC:
        return _normalize_iso_language(fallback_language) or "pt"
    return None


def resolve_onnx_threads() -> int:
    """Resolve optimal intra-op CPU threads for ONNX Runtime (`ORIN_COHERE_ONNX_THREADS` override)."""
    raw = str(os.environ.get("ORIN_COHERE_ONNX_THREADS") or "").strip()
    if raw:
        try:
            val = int(raw)
            if val >= 1:
                return val
        except ValueError:
            pass
    return min(4, max(2, (os.cpu_count() or 4) // 2))


def compute_dynamic_max_new_tokens(max_new_tokens: int, duration_sec: float) -> int:
    """Bound decoder steps dynamically by audio duration to prevent silence hallucination loops."""
    dur = max(0.0, float(duration_sec))
    dynamic_cap = max(24, int(dur * 14.0) + 12)
    return max(1, min(int(max_new_tokens), dynamic_cap))


def detect_repetition_loop(tokens: list[int]) -> int:
    """Detect degenerate greedy repetition loops; return redundant trailing token count to drop (0 = ok).

    Triggers when:
    - The exact same token repeats >= 6 consecutive times, OR
    - A 2..4 token n-gram repeats >= 4 consecutive times.
    """
    n = len(tokens)
    if n >= REPETITION_SINGLE_TOKEN_LIMIT:
        last = tokens[-1]
        if all(tok == last for tok in tokens[-REPETITION_SINGLE_TOKEN_LIMIT:]):
            return REPETITION_SINGLE_TOKEN_LIMIT - 1
    for pat_len in REPETITION_NGRAM_SIZES:
        needed = pat_len * REPETITION_NGRAM_LIMIT
        if n >= needed:
            tail = tokens[-needed:]
            pat = tail[:pat_len]
            if tail == pat * REPETITION_NGRAM_LIMIT:
                return pat_len * (REPETITION_NGRAM_LIMIT - 1)
    return 0


def _is_cancel_requested(
    tracker: CancelTracker,
    epoch: int | None,
    session_key: str,
    cancel_event: Any = None,
) -> bool:
    if tracker.is_cancelled(epoch, session_key):
        return True
    if cancel_event is not None:
        is_set = getattr(cancel_event, "is_set", None)
        if callable(is_set):
            return bool(is_set())
        if callable(cancel_event):
            return bool(cancel_event())
        return bool(cancel_event)
    return False


def detect_and_trim_vocal_silence(
    audio_16k: np.ndarray,
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
    vocal_low_hz: float = VOCAL_BAND_LOW_HZ,
    vocal_high_hz: float = VOCAL_BAND_HIGH_HZ,
    min_active_ms: float = SILENCE_MIN_ACTIVE_MS,
    peak_threshold_dbfs: float = SILENCE_PEAK_DBFS,
    padding_ms: float = EDGE_TRIM_PADDING_MS,
) -> tuple[np.ndarray, bool, dict[str, float]]:
    """Fast pure-NumPy vocal-band (`100-3400 Hz`) silence gate and edge trimmer.

    Rejects DC offsets, 50/60 Hz hum, ultrasonic noise, ultra-short clicks (< 140 ms),
    and quiet background (< -42 dBFS in vocal band) in < 4 ms without invoking the encoder.
    When speech is present, trims leading/trailing silence while preserving `padding_ms` (120 ms).
    """
    audio = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
    sr = max(1, int(sample_rate or TARGET_SAMPLE_RATE))
    if audio.size == 0:
        return audio, False, {"active_ms": 0.0, "peak_vocal_db": -120.0}

    frame_ms = 20.0
    frame_len = max(16, int(round(sr * (frame_ms / 1000.0))))  # 320 samples @ 16 kHz
    n_frames = (audio.size + frame_len - 1) // frame_len
    padded_len = n_frames * frame_len
    if padded_len > audio.size:
        padded = np.pad(audio, (0, padded_len - audio.size), mode="constant")
    else:
        padded = audio
    frames = padded.reshape(n_frames, frame_len)
    # Remove per-frame DC offset so constant DC bias never passes as vocal energy.
    frames = frames - frames.mean(axis=1, keepdims=True)

    win = np.blackman(frame_len).astype(np.float32)
    win_power = float(np.sum(win.astype(np.float64) ** 2))
    n_fft = 1
    while n_fft < frame_len:
        n_fft <<= 1

    spec = np.fft.rfft(frames * win[None, :], n=n_fft, axis=1)
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / float(sr))
    vocal_mask = (freqs >= float(vocal_low_hz)) & (freqs <= float(vocal_high_hz))
    if not np.any(vocal_mask):
        return audio, True, {"active_ms": float(audio.size) * 1000.0 / float(sr), "peak_vocal_db": 0.0}

    mag2 = (spec.real.astype(np.float64) ** 2) + (spec.imag.astype(np.float64) ** 2)
    # Parseval scaling for one-sided rfft interior bins (factor of 2).
    denom = max(float(n_fft) * win_power, 1e-12)
    band_power = (2.0 * np.sum(mag2[:, vocal_mask], axis=1)) / denom
    total_power = (mag2[:, 0] + mag2[:, -1] + 2.0 * np.sum(mag2[:, 1:-1], axis=1)) / denom
    vocal_ratio = band_power / np.maximum(total_power, 1e-12)
    vocal_db = 10.0 * np.log10(np.maximum(band_power, 1e-12))

    active_mask = (vocal_db >= float(peak_threshold_dbfs)) & (vocal_ratio >= 0.20)
    peak_vocal_db = float(np.max(vocal_db[vocal_ratio >= 0.20])) if np.any(vocal_ratio >= 0.20) else -120.0
    active_ms = float(np.sum(active_mask)) * frame_ms

    if peak_vocal_db < float(peak_threshold_dbfs) or active_ms < float(min_active_ms):
        return (
            np.zeros(0, dtype=np.float32),
            False,
            {"active_ms": active_ms, "peak_vocal_db": peak_vocal_db},
        )

    active_indices = np.flatnonzero(active_mask)
    first_frame = int(active_indices[0])
    last_frame = int(active_indices[-1])
    pad_samples = int(round((float(padding_ms) / 1000.0) * float(sr)))
    start_sample = max(0, first_frame * frame_len - pad_samples)
    end_sample = min(audio.size, (last_frame + 1) * frame_len + pad_samples)
    trimmed = audio[start_sample:end_sample]
    return (
        trimmed,
        True,
        {
            "active_ms": active_ms,
            "peak_vocal_db": peak_vocal_db,
            "trimmed_leading_ms": float(start_sample) * 1000.0 / float(sr),
            "trimmed_trailing_ms": float(audio.size - end_sample) * 1000.0 / float(sr),
        },
    )


def normalize_transcript_mode(mode: str | None) -> str:
    return "verbatim" if str(mode or "").strip().lower() == "verbatim" else "clean"


def resample_to_16k(audio: np.ndarray, sample_rate: int) -> np.ndarray:
    arr = np.asarray(audio, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr.mean(axis=-1).astype(np.float32)
    else:
        arr = arr.reshape(-1).astype(np.float32, copy=False)
    sr = max(1, int(sample_rate or TARGET_SAMPLE_RATE))
    if sr == TARGET_SAMPLE_RATE or arr.size == 0:
        return arr
    duration = arr.size / float(sr)
    target_len = max(1, int(round(duration * TARGET_SAMPLE_RATE)))
    src_x = np.linspace(0.0, duration, num=arr.size, endpoint=False)
    dst_x = np.linspace(0.0, duration, num=target_len, endpoint=False)
    return np.interp(dst_x, src_x, arr).astype(np.float32)


def _read_audio_file(audio_path: str) -> tuple[np.ndarray, int]:
    try:
        import soundfile as sf  # type: ignore[import-not-found]

        data, sr = sf.read(audio_path, dtype="float32", always_2d=False)
        return np.asarray(data, dtype=np.float32), int(sr)
    except Exception:
        pass
    with wave.open(audio_path, "rb") as wf:
        sr = wf.getframerate()
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        frames = wf.readframes(wf.getnframes())
    if sampwidth != 2:
        raise ValueError(f"Unsupported WAV sample width {sampwidth}; install soundfile.")
    arr = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        arr = arr.reshape(-1, channels).mean(axis=1)
    return arr, sr


def load_audio_from_request(request: dict[str, Any]) -> np.ndarray:
    audio_path = str(request.get("audio_path") or "").strip()
    if audio_path:
        data, sr = _read_audio_file(audio_path)
        return resample_to_16k(data, sr)
    audio = pcm16_from_base64(str(request.get("pcm_base64") or ""))
    rate = int(request.get("sample_rate") or TARGET_SAMPLE_RATE)
    return resample_to_16k(audio, rate)


def chunk_audio_by_energy(
    audio_16k: np.ndarray,
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
    max_chunk_sec: float = MAX_CHUNK_SECONDS,
    search_window_sec: float = CHUNK_SEARCH_WINDOW_SECONDS,
    max_chunk_samples: int | None = None,
    boundary_search_samples: int | None = None,
    energy_window_samples: int | None = None,
) -> list[np.ndarray]:
    """Split audio longer than `max_chunk_sec` at the lowest-energy point inside
    the trailing `[max_chunk_sec - search_window_sec, max_chunk_sec]` window."""
    audio = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
    max_samples = max(
        1,
        int(max_chunk_samples) if max_chunk_samples is not None else int(round(max_chunk_sec * sample_rate)),
    )
    if audio.size <= max_samples:
        return [audio]

    raw_search = (
        int(boundary_search_samples)
        if boundary_search_samples is not None
        else int(round(search_window_sec * sample_rate))
    )
    search_samples = max(1, min(max_samples // 2, raw_search))
    frame_len = max(
        1,
        int(energy_window_samples) if energy_window_samples is not None else int(round(0.05 * sample_rate)),
    )
    frame_hop = max(1, frame_len // 2)

    chunks: list[np.ndarray] = []
    start = 0
    total = audio.size
    while start < total:
        remaining = total - start
        if remaining <= max_samples:
            chunks.append(audio[start:total])
            break
        window_end = start + max_samples
        window_start = max(start + frame_len, window_end - search_samples)
        best_split = window_end
        best_energy = float("inf")
        pos = window_start
        while pos + frame_len <= window_end:
            seg = audio[pos : pos + frame_len]
            energy = float(np.mean(seg * seg))
            if energy < best_energy:
                best_energy = energy
                best_split = pos + frame_len // 2
            pos += frame_hop
        if best_split <= start:
            best_split = window_end
        chunks.append(audio[start:best_split])
        start = best_split
    return chunks


# ── Pure-NumPy Mel Spectrogram (Zero PyTorch) ────────────────────────────────


def _hz_to_mel_slaney(freqs_hz: np.ndarray) -> np.ndarray:
    f_min = 0.0
    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = np.log(6.4) / 27.0
    freqs = np.asarray(freqs_hz, dtype=np.float64)
    mels = (freqs - f_min) / f_sp
    log_mask = freqs >= min_log_hz
    mels = np.where(log_mask, min_log_mel + np.log(np.maximum(freqs, min_log_hz) / min_log_hz) / logstep, mels)
    return mels


def _mel_to_hz_slaney(mels: np.ndarray) -> np.ndarray:
    f_min = 0.0
    f_sp = 200.0 / 3.0
    min_log_hz = 1000.0
    min_log_mel = (min_log_hz - f_min) / f_sp
    logstep = np.log(6.4) / 27.0
    m = np.asarray(mels, dtype=np.float64)
    freqs = f_min + f_sp * m
    log_mask = m >= min_log_mel
    freqs = np.where(log_mask, min_log_hz * np.exp(logstep * np.maximum(m - min_log_mel, 0.0)), freqs)
    return freqs


def build_slaney_mel_filterbank(
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
    n_fft: int = 512,
    n_mels: int = 128,
    fmin: float = 0.0,
    fmax: float | None = None,
) -> np.ndarray:
    """Build a Slaney-normalized Mel filterbank `(n_mels, n_fft // 2 + 1)` in pure NumPy."""
    fmax_val = float(sample_rate / 2.0) if fmax is None else float(fmax)
    n_freqs = n_fft // 2 + 1
    fft_freqs = np.linspace(0.0, sample_rate / 2.0, n_freqs, dtype=np.float64)

    mel_min = float(_hz_to_mel_slaney(np.array([fmin]))[0])
    mel_max = float(_hz_to_mel_slaney(np.array([fmax_val]))[0])
    mel_points = np.linspace(mel_min, mel_max, n_mels + 2, dtype=np.float64)
    hz_points = _mel_to_hz_slaney(mel_points)
    fdiff = np.diff(hz_points)

    ramps = hz_points[:, None] - fft_freqs[None, :]
    weights = np.zeros((n_mels, n_freqs), dtype=np.float64)
    for i in range(n_mels):
        lower = -ramps[i] / max(fdiff[i], 1e-12)
        upper = ramps[i + 2] / max(fdiff[i + 1], 1e-12)
        weights[i] = np.maximum(0.0, np.minimum(lower, upper))

    enorm = 2.0 / np.maximum(hz_points[2 : n_mels + 2] - hz_points[:n_mels], 1e-12)
    weights *= enorm[:, None]
    return weights.astype(np.float32)


def load_frontend_assets(
    model_dir: Path,
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
    n_fft: int = 512,
    win_length: int = 400,
    n_mels: int = 128,
) -> tuple[np.ndarray, np.ndarray]:
    """Load precomputed `(window, mel_basis)` from `frontend.f32` or synthesize in pure NumPy."""
    n_freqs = n_fft // 2 + 1
    expected_len = win_length + n_mels * n_freqs
    frontend_path = model_dir / "frontend.f32"
    if frontend_path.is_file():
        tables = np.fromfile(frontend_path, dtype="<f4")
        if tables.size >= expected_len:
            window = tables[:win_length].astype(np.float32, copy=True)
            mel_basis = (
                tables[win_length : win_length + n_mels * n_freqs]
                .reshape(n_mels, -1)
                .astype(np.float32, copy=True)
            )
            return window, mel_basis
    window = np.hanning(win_length + 1)[:-1].astype(np.float32)  # periodic Hann matching torch.hann_window
    mel_basis = build_slaney_mel_filterbank(
        sample_rate=sample_rate,
        n_fft=n_fft,
        n_mels=n_mels,
    )
    return window, mel_basis


def compute_onnx_features(
    audio_16k: np.ndarray,
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
    fft_size: int = 512,
    window_size: int = 400,
    hop_size: int = 160,
    feature_bins: int = 128,
    preemphasis: float = 0.97,
    dither: float = 0.0,
    log_zero_guard: float = float(2.0**-24),
    window: np.ndarray | None = None,
    mel_basis: np.ndarray | None = None,
    normalize: bool = True,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Compute Cohere ONNX features `(1, T, feature_bins)`, boolean mask `(1, T)`, and `valid_frames`.

    Matches `whisperian/cohere-transcribe-2.0-nano-onnx` (`transcribe.py`):
    - `valid_frames = count // hop_size` (excluding the extra `center=True` boundary frame).
    - `mask = np.arange(T)[None, :] < valid_frames` (shape `(1, T)`, bool).
    - Mean and variance (`ddof=1`, denominator `valid_frames - 1`) computed strictly over
      the masked `valid_frames`, then `values *= mask[..., None]`.
    """
    x = np.asarray(audio_16k, dtype=np.float32).reshape(-1)
    count = int(x.size)
    if count == 0:
        return np.zeros((1, 1, feature_bins), dtype=np.float32), np.zeros((1, 1), dtype=bool), 0

    if dither > 0.0:
        rng = np.random.default_rng(0)
        x = x + (np.float32(dither) * rng.standard_normal(count).astype(np.float32))

    if preemphasis > 0.0 and count > 1:
        x = np.concatenate((x[:1], x[1:] - np.float32(preemphasis) * x[:-1])).astype(np.float32, copy=False)

    pad = fft_size // 2
    x_pad = np.pad(x, (pad, pad), mode="constant")
    if x_pad.size < fft_size:
        x_pad = np.pad(x_pad, (0, fft_size - x_pad.size), mode="constant")

    num_frames = 1 + (x_pad.size - fft_size) // hop_size
    stride = x_pad.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        x_pad,
        shape=(num_frames, fft_size),
        strides=(hop_size * stride, stride),
    )

    if window is None:
        win_base = np.hanning(window_size + 1)[:-1].astype(np.float32)
    else:
        win_base = np.asarray(window, dtype=np.float32).reshape(-1)
    if win_base.size < fft_size:
        pad_left = (fft_size - win_base.size) // 2
        pad_right = fft_size - win_base.size - pad_left
        win_padded = np.pad(win_base, (pad_left, pad_right), mode="constant")
    else:
        win_padded = win_base[:fft_size]

    windowed = frames * win_padded[None, :]
    spec = np.fft.rfft(windowed, n=fft_size, axis=-1)
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)

    if mel_basis is None:
        mel_basis = build_slaney_mel_filterbank(
            sample_rate=sample_rate,
            n_fft=fft_size,
            n_mels=feature_bins,
        )

    # (num_frames, feature_bins) -> (1, num_frames, feature_bins)
    mel = power @ mel_basis.T
    values = np.log(np.maximum(mel, np.float32(0.0)) + np.float32(log_zero_guard)).astype(np.float32)[np.newaxis, :, :]

    valid_frames = min(num_frames, count // max(1, int(hop_size)))
    mask = np.arange(values.shape[1])[None, :] < valid_frames

    if normalize:
        if valid_frames > 0:
            mask_f = mask[..., None]
            masked = values * mask_f
            mean = masked.sum(axis=1, keepdims=True) / np.float32(valid_frames)
            if valid_frames > 1:
                diff = (values - mean) * mask_f
                var = (diff * diff).sum(axis=1, keepdims=True) / np.float32(valid_frames - 1)
                std = np.sqrt(var) + np.float32(1e-5)
                values = (values - mean) / std
            else:
                values = values - mean
            values = (values * mask_f).astype(np.float32, copy=False)
        else:
            values = np.zeros_like(values, dtype=np.float32)

    return values.astype(np.float32, copy=False), mask, int(valid_frames)


def compute_log_mel_spectrogram(
    audio_16k: np.ndarray,
    *,
    sample_rate: int = TARGET_SAMPLE_RATE,
    n_fft: int = 512,
    win_length: int = 400,
    hop_length: int = 160,
    n_mels: int = 128,
    preemph: float = 0.97,
    dither: float = 0.0,
    log_zero_guard: float = float(2.0**-24),
    window: np.ndarray | None = None,
    mel_basis: np.ndarray | None = None,
    normalize: bool = True,
) -> tuple[np.ndarray, int]:
    """Pure-NumPy log-Mel spectrogram (`(1, n_mels, num_frames)`, `num_frames`)."""
    values, _mask, _valid_frames = compute_onnx_features(
        audio_16k,
        sample_rate=sample_rate,
        fft_size=n_fft,
        window_size=win_length,
        hop_size=hop_length,
        feature_bins=n_mels,
        preemphasis=preemph,
        dither=dither,
        log_zero_guard=log_zero_guard,
        window=window,
        mel_basis=mel_basis,
        normalize=normalize,
    )
    # Transpose (1, T, n_mels) -> (1, n_mels, T)
    transposed = np.transpose(values, (0, 2, 1)).astype(np.float32, copy=False)
    return transposed, int(transposed.shape[2])


# ── Backend Detection & Engines ──────────────────────────────────────────────


def detect_backend() -> str:
    if str(os.environ.get("ORIN_VOICE_FORCE_CPU") or "").strip().lower() in {"1", "true", "yes"}:
        return "onnx"
    forced = str(os.environ.get("ORIN_COHERE_BACKEND") or "").strip().lower()
    if forced in {"cuda", "onnx"}:
        return forced
    try:
        import torch  # type: ignore[import-not-found]
        import transformers  # type: ignore[import-not-found]  # noqa: F401

        if torch.cuda.is_available():
            return "cuda"
    except Exception:
        pass
    return "onnx"


def canonical(name: str) -> str:
    return name.removeprefix("input.").removeprefix("output.")


def run_ort_session(session: Any, values: dict[str, Any]) -> dict[str, np.ndarray]:
    """Run an ONNX Runtime session matching inputs and outputs by canonical name."""
    feeds: dict[str, Any] = {}
    for item in session.get_inputs():
        cname = canonical(item.name)
        if item.name in values:
            val = values[item.name]
        elif cname in values:
            val = values[cname]
        else:
            raise KeyError(f"Missing ONNX input {item.name!r} (canonical={cname!r})")
        item_type = str(getattr(item, "type", "") or "").lower()
        if isinstance(val, np.ndarray):
            if "bool" in item_type and val.dtype != np.bool_:
                val = val.astype(np.bool_)
            elif "int64" in item_type and val.dtype != np.int64:
                val = val.astype(np.int64)
            elif "float" in item_type and val.dtype != np.float32:
                val = val.astype(np.float32)
        feeds[item.name] = val
    output_names = [o.name for o in session.get_outputs()]
    raw_outputs = session.run(output_names, feeds)
    return {canonical(name): value for name, value in zip(output_names, raw_outputs, strict=True)}


def _has_all_onnx_graphs(directory: Path) -> bool:
    return (
        (directory / "encoder" / "model.onnx").is_file()
        and (directory / "cache_init" / "model.onnx").is_file()
        and (directory / "decoder" / "model.onnx").is_file()
    )


class _CudaCohereEngine:
    backend = "cuda"

    def __init__(self, repo_id: str = COHERE_CUDA_REPO) -> None:
        expose_windows_dll_directories()
        import torch  # type: ignore[import-not-found]
        from transformers import (  # type: ignore[import-not-found]
            AutoModelForSpeechSeq2Seq,
            AutoProcessor,
        )

        self.repo_id = repo_id
        self.sample_rate = TARGET_SAMPLE_RATE
        self._warmed_up = False
        self.device = "cuda" if torch.cuda.is_available() else "cpu"
        if self.device == "cuda":
            self.dtype = torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
        else:
            self.dtype = torch.float32
        self.processor = AutoProcessor.from_pretrained(repo_id)
        load_kwargs: dict[str, Any] = {"torch_dtype": self.dtype}
        if self.device == "cuda":
            load_kwargs["attn_implementation"] = "sdpa"
        try:
            self.model = AutoModelForSpeechSeq2Seq.from_pretrained(repo_id, **load_kwargs)
        except TypeError:
            load_kwargs.pop("attn_implementation", None)
            self.model = AutoModelForSpeechSeq2Seq.from_pretrained(repo_id, **load_kwargs)
        if self.device == "cuda":
            self.model = self.model.to("cuda", dtype=self.dtype)
        else:
            self.model = self.model.to(self.device)
        self.model.eval()

        # Introspect apply_transcription_request once at load time (H7).
        self._apply_req_has_var_kw = False
        self._apply_req_params: set[str] = set()
        apply_fn = getattr(self.processor, "apply_transcription_request", None)
        if callable(apply_fn):
            try:
                sig = inspect.signature(apply_fn)
                self._apply_req_params = set(sig.parameters.keys())
                self._apply_req_has_var_kw = any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
            except (TypeError, ValueError):
                self._apply_req_has_var_kw = True
        if not self._apply_req_has_var_kw and "transcript_mode" not in self._apply_req_params:
            print(
                f"[cohere_worker] processor.apply_transcription_request does not accept 'transcript_mode' "
                f"(supported={sorted(self._apply_req_params)}); mode parameter will be omitted.",
                file=sys.stderr,
                flush=True,
            )

        self._decode_accepts_chunk_index = False
        decode_fn = getattr(self.processor, "decode", None)
        if callable(decode_fn):
            try:
                dec_sig = inspect.signature(decode_fn)
                self._decode_accepts_chunk_index = "audio_chunk_index" in dec_sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in dec_sig.parameters.values()
                )
            except (TypeError, ValueError):
                self._decode_accepts_chunk_index = False

    def warmup(self) -> None:
        if self._warmed_up:
            return
        try:
            t = np.linspace(0.0, 0.5, TARGET_SAMPLE_RATE // 2, endpoint=False, dtype=np.float32)
            dummy = (0.05 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
            self.transcribe_chunk(dummy, language="pt", mode="clean", max_new_tokens=4)
        except Exception as exc:  # noqa: BLE001
            print(
                f"[cohere_worker] CUDA warmup skipped ({type(exc).__name__}: {exc})",
                file=sys.stderr,
                flush=True,
            )
        finally:
            self._warmed_up = True

    def transcribe_chunk(
        self,
        chunk_16k: np.ndarray,
        *,
        language: str | None,
        mode: str,
        max_new_tokens: int,
        return_timestamps: bool = False,
        epoch: int | None = None,
        session_key: str = CancelTracker.DEFAULT_SESSION_KEY,
        default_language: str = "pt",
        cancel_event: Any = None,
    ) -> tuple[str, bool]:
        if _is_cancel_requested(_cancel_tracker, epoch, session_key, cancel_event):
            return "", True
        import torch  # type: ignore[import-not-found]

        effective_lang = language if language is not None else (_normalize_iso_language(default_language) or "pt")
        desired_kwargs: dict[str, Any] = {"language": effective_lang, "transcript_mode": mode}
        if return_timestamps:
            desired_kwargs["return_timestamps"] = True
        if self._apply_req_has_var_kw:
            req_kwargs = desired_kwargs
        else:
            req_kwargs = {k: v for k, v in desired_kwargs.items() if k in self._apply_req_params}
        inputs = self.processor.apply_transcription_request(chunk_16k, **req_kwargs)

        # Extract audio_chunk_index before model.generate and convert float tensors to self.dtype (H6).
        audio_chunk_index = inputs.get("audio_chunk_index") if hasattr(inputs, "get") else None
        raw_items = dict(inputs).items() if hasattr(inputs, "items") else []
        gen_inputs: dict[str, Any] = {}
        for key, val in raw_items:
            if key == "audio_chunk_index":
                continue
            if hasattr(val, "to"):
                is_float_fn = getattr(val, "is_floating_point", None)
                if callable(is_float_fn) and is_float_fn():
                    val = val.to(device=self.device, dtype=self.dtype)
                else:
                    val = val.to(device=self.device)
            gen_inputs[key] = val

        duration_sec = float(chunk_16k.size) / float(self.sample_rate) if chunk_16k.size else 0.0
        effective_max_tokens = compute_dynamic_max_new_tokens(max_new_tokens, duration_sec)
        with torch.inference_mode():
            generated = self.model.generate(**gen_inputs, max_new_tokens=int(effective_max_tokens))
        if _is_cancel_requested(_cancel_tracker, epoch, session_key, cancel_event):
            return "", True

        if audio_chunk_index is not None and self._decode_accepts_chunk_index:
            decoded = self.processor.decode(
                generated,
                skip_special_tokens=True,
                audio_chunk_index=audio_chunk_index,
            )
            if isinstance(decoded, (list, tuple)):
                text = " ".join(str(part).strip() for part in decoded if str(part).strip())
            else:
                text = str(decoded).strip()
        elif hasattr(self.processor, "batch_decode"):
            decoded = self.processor.batch_decode(generated, skip_special_tokens=True)
            text = " ".join(str(part).strip() for part in decoded if str(part).strip())
        else:
            text = str(self.processor.decode(generated[0], skip_special_tokens=True)).strip()
        return text.strip(), False


def _unpack_onnx_4bit_weights(raw_dir: Path, unpacked_dir: Path) -> Path:
    """Safely unpack 4-bit quantized ONNX bundle from ``raw_dir`` into a clean ``unpacked_dir`` (M5)."""
    marker = unpacked_dir / ".unpacked.ok"
    if marker.is_file() and _has_all_onnx_graphs(unpacked_dir):
        return unpacked_dir
    unpack_script = raw_dir / "unpack.py"
    if unpack_script.is_file():
        # unpack.py calls mkdir(exist_ok=False), so remove any partial/stale output dir first.
        shutil.rmtree(unpacked_dir, ignore_errors=True)
        subprocess.run(
            [
                sys.executable,
                str(unpack_script),
                "--source",
                str(raw_dir),
                "--output",
                str(unpacked_dir),
            ],
            cwd=str(raw_dir),
            stdout=sys.stderr,
            stdin=subprocess.DEVNULL,
            timeout=300,
            check=True,
        )
        if not _has_all_onnx_graphs(unpacked_dir):
            raise RuntimeError(
                f"unpack.py did not produce encoder/cache_init/decoder ONNX graphs in {unpacked_dir}"
            )
        marker.write_text("ok\n", encoding="utf-8")
        return unpacked_dir
    if _has_all_onnx_graphs(unpacked_dir):
        marker.write_text("ok\n", encoding="utf-8")
        return unpacked_dir
    if _has_all_onnx_graphs(raw_dir):
        return raw_dir
    raise FileNotFoundError(f"Cohere ONNX graphs missing in {unpacked_dir} and {raw_dir}")


def _decode_merged(
    decoder: Any,
    cache: dict[str, np.ndarray],
    enc_mask: np.ndarray,
    prompt_ids: list[int],
    *,
    eos_token_id: int,
    max_new_tokens: int,
    epoch: int | None = None,
    session_key: str = CancelTracker.DEFAULT_SESSION_KEY,
    cancel_tracker: CancelTracker | None = None,
    cancel_event: Any = None,
) -> tuple[list[int], bool]:
    """Autoregressive merged KV-cache decoder matching `whisperian/cohere-transcribe-2.0-nano-onnx` (H2/H3)."""
    tracker = cancel_tracker or _cancel_tracker
    values: dict[str, Any] = dict(
        cache,
        cross_bias=np.where(np.asarray(enc_mask, dtype=bool)[:, None, None, :], np.float32(0.0), np.float32(-1e4)),
    )
    for item in decoder.get_inputs():
        cname = canonical(item.name)
        if cname.startswith("past_key_values.") and cname not in values:
            values[cname] = np.empty((1, int(item.shape[1]), 0, int(item.shape[3])), dtype=np.float32)

    tokens = list(prompt_ids)
    position = 0
    generated_ids: list[int] = []
    cancelled = False

    for _step in range(int(max_new_tokens)):
        if _is_cancel_requested(tracker, epoch, session_key, cancel_event):
            cancelled = True
            break
        values["input_ids"] = np.asarray([tokens], dtype=np.int64)
        values["position_ids"] = np.arange(position, position + len(tokens), dtype=np.int64)[None]
        outputs = run_ort_session(decoder, values)
        logits = outputs["logits"] if "logits" in outputs else next(iter(outputs.values()))
        next_id = int(np.argmax(logits[0, -1]))
        if next_id == eos_token_id:
            break
        generated_ids.append(next_id)
        redundant = detect_repetition_loop(generated_ids)
        if redundant > 0:
            del generated_ids[-redundant:]
            break
        position += len(tokens)
        tokens = [next_id]
        for name, value in outputs.items():
            if name.startswith("present."):
                values["past_key_values." + name.removeprefix("present.")] = value

    return generated_ids, cancelled


def _decode_single_token(
    decoder: Any,
    cache: dict[str, np.ndarray],
    enc_mask: np.ndarray,
    prompt_ids: list[int],
    *,
    eos_token_id: int,
    max_new_tokens: int,
    epoch: int | None = None,
    session_key: str = CancelTracker.DEFAULT_SESSION_KEY,
    cancel_tracker: CancelTracker | None = None,
    cancel_event: Any = None,
) -> tuple[list[int], bool]:
    """Single-token KV-cache decoder branch matching `transcribe.py`'s `decode_single_token`."""
    tracker = cancel_tracker or _cancel_tracker
    values: dict[str, Any] = dict(
        cache,
        cross_bias=np.where(np.asarray(enc_mask, dtype=bool)[:, None, None, :], np.float32(0.0), np.float32(-1e4)),
    )
    input_names = {canonical(item.name) for item in decoder.get_inputs()}
    for item in decoder.get_inputs():
        cname = canonical(item.name)
        if cname.startswith("past_key_values.") and cname not in values:
            values[cname] = np.empty((1, int(item.shape[1]), 0, int(item.shape[3])), dtype=np.float32)

    position = 0
    generated_ids: list[int] = []
    cancelled = False
    logits: np.ndarray | None = None

    for tok in prompt_ids:
        if _is_cancel_requested(tracker, epoch, session_key, cancel_event):
            return generated_ids, True
        values["input_ids"] = np.asarray([[int(tok)]], dtype=np.int64)
        if "position" in input_names:
            values["position"] = np.asarray([position], dtype=np.int64)
        elif "cache_position" in input_names:
            values["cache_position"] = np.asarray([position], dtype=np.int64)
        outputs = run_ort_session(decoder, values)
        logits = outputs["logits"] if "logits" in outputs else next(iter(outputs.values()))
        position += 1
        for name, value in outputs.items():
            if name.startswith("present."):
                values["past_key_values." + name.removeprefix("present.")] = value

    for _step in range(int(max_new_tokens)):
        if _is_cancel_requested(tracker, epoch, session_key, cancel_event):
            cancelled = True
            break
        if logits is None:
            break
        next_id = int(np.argmax(logits[0, -1]))
        if next_id == eos_token_id:
            break
        generated_ids.append(next_id)
        redundant = detect_repetition_loop(generated_ids)
        if redundant > 0:
            del generated_ids[-redundant:]
            break
        values["input_ids"] = np.asarray([[next_id]], dtype=np.int64)
        if "position" in input_names:
            values["position"] = np.asarray([position], dtype=np.int64)
        elif "cache_position" in input_names:
            values["cache_position"] = np.asarray([position], dtype=np.int64)
        outputs = run_ort_session(decoder, values)
        logits = outputs["logits"] if "logits" in outputs else next(iter(outputs.values()))
        position += 1
        for name, value in outputs.items():
            if name.startswith("present."):
                values["past_key_values." + name.removeprefix("present.")] = value

    return generated_ids, cancelled


class _OnnxCohereEngine:
    backend = "onnx"
    device = "cpu"

    def __init__(self, base_dir: Path, repo_id: str = COHERE_ONNX_REPO) -> None:
        expose_windows_dll_directories()
        import onnxruntime as ort  # type: ignore[import-not-found]
        from huggingface_hub import snapshot_download  # type: ignore[import-not-found]
        from tokenizers import Tokenizer  # type: ignore[import-not-found]

        self.repo_id = repo_id
        raw_dir = base_dir / "onnx-raw"
        unpacked_dir = base_dir / "onnx-model"
        unpacked_ready = (unpacked_dir / ".unpacked.ok").is_file() and _has_all_onnx_graphs(unpacked_dir)

        if not unpacked_ready and not _has_all_onnx_graphs(unpacked_dir):
            if not _has_all_onnx_graphs(raw_dir) and not (raw_dir / "unpack.py").is_file():
                raw_dir.mkdir(parents=True, exist_ok=True)
                snapshot_download(
                    repo_id=repo_id,
                    local_dir=str(raw_dir),
                    ignore_patterns=ONNX_DEFAULT_IGNORE_PATTERNS,
                )
            self.onnx_dir = _unpack_onnx_4bit_weights(raw_dir, unpacked_dir)
        else:
            self.onnx_dir = unpacked_dir

        cfg_path = self.onnx_dir / "config.json"
        raw_cfg: dict[str, Any] = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
        bundle = raw_cfg.get("onnx_bundle") if isinstance(raw_cfg.get("onnx_bundle"), dict) else raw_cfg
        fe_cfg = raw_cfg.get("frontend") if isinstance(raw_cfg.get("frontend"), dict) else {}

        self.config = raw_cfg
        self.bundle = bundle
        self.prompts: dict[str, Any] = bundle.get("prompts") if isinstance(bundle.get("prompts"), dict) else {}
        self.sample_rate = int(bundle.get("sample_rate") or TARGET_SAMPLE_RATE)
        self.fft_size = int(bundle.get("fft_size") or fe_cfg.get("n_fft") or 512)
        self.window_size = int(bundle.get("window_size") or fe_cfg.get("win_length") or 400)
        self.hop_size = int(bundle.get("hop_size") or fe_cfg.get("hop_length") or 160)
        self.feature_bins = int(bundle.get("feature_bins") or fe_cfg.get("n_mels") or 128)
        self.preemphasis = float(
            bundle.get("preemphasis")
            if bundle.get("preemphasis") is not None
            else (fe_cfg.get("preemph") if fe_cfg.get("preemph") is not None else 0.97)
        )
        self.dither = float(bundle.get("dither") if bundle.get("dither") is not None else 0.0)
        self.log_zero_guard = float(bundle.get("log_zero_guard") or fe_cfg.get("log_zero_guard") or (2.0**-24))
        self.max_length = int(bundle.get("max_length") or 448)
        self.max_chunk_samples = int(
            bundle.get("max_chunk_samples") or int(round(MAX_CHUNK_SECONDS * self.sample_rate))
        )
        self.boundary_search_samples = int(
            bundle.get("boundary_search_samples") or int(round(CHUNK_SEARCH_WINDOW_SECONDS * self.sample_rate))
        )
        self.energy_window_samples = int(
            bundle.get("energy_window_samples") or int(round(0.05 * self.sample_rate))
        )

        self.window, self.mel_basis = load_frontend_assets(
            self.onnx_dir,
            sample_rate=self.sample_rate,
            n_fft=self.fft_size,
            win_length=self.window_size,
            n_mels=self.feature_bins,
        )

        tokenizer_path = self.onnx_dir / "tokenizer.json"
        raw_tokenizer = Tokenizer.from_file(str(tokenizer_path))
        if not hasattr(raw_tokenizer, "decode") and callable(getattr(raw_tokenizer, "compile", None)):
            raw_tokenizer = raw_tokenizer.compile()
        self.tokenizer = raw_tokenizer

        self._warmed_up = False
        self.onnx_threads = resolve_onnx_threads()
        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = self.onnx_threads
        sess_opts.inter_op_num_threads = 1
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        providers = ["CPUExecutionProvider"]
        self.encoder = ort.InferenceSession(str(self.onnx_dir / "encoder" / "model.onnx"), sess_opts, providers=providers)
        cache_init_path = self.onnx_dir / "cache_init" / "model.onnx"
        self.cache_init = (
            ort.InferenceSession(str(cache_init_path), sess_opts, providers=providers)
            if cache_init_path.is_file()
            else None
        )
        self.decoder = ort.InferenceSession(str(self.onnx_dir / "decoder" / "model.onnx"), sess_opts, providers=providers)
        raw_eos = bundle.get("eos_token_id")
        if raw_eos is not None:
            self.eos_token_id = int(raw_eos)
        else:
            self.eos_token_id = int(self._lookup_token_id(["<|endoftext|>", "<|eot|>", "</s>"], default=2) or 2)
        # Validate tokenizer decode early during `load` warmup so broken tokenizer builds fail fast.
        self.tokenizer.decode([self.eos_token_id], skip_special_tokens=True)

    def warmup(self) -> None:
        if self._warmed_up:
            return
        try:
            t = np.linspace(0.0, 0.5, max(1, self.sample_rate // 2), endpoint=False, dtype=np.float32)
            dummy = (0.05 * np.sin(2.0 * np.pi * 220.0 * t)).astype(np.float32)
            self.transcribe_chunk(dummy, language="pt", mode="clean", max_new_tokens=4)
        except Exception as exc:  # noqa: BLE001
            print(
                f"[cohere_worker] ONNX warmup skipped ({type(exc).__name__}: {exc})",
                file=sys.stderr,
                flush=True,
            )
        finally:
            self._warmed_up = True

    def _lookup_token_id(self, candidates: list[str], default: int | None = None) -> int | None:
        for tok in candidates:
            tid = self.tokenizer.token_to_id(tok)
            if tid is not None:
                return int(tid)
        return default

    def _build_prompt_ids(
        self,
        *,
        language: str | None,
        mode: str,
        default_language: str = "pt",
    ) -> list[int]:
        default_key = _normalize_iso_language(default_language) or "pt"
        if self.prompts:
            lang_key = language or "auto"
            lang_map = self.prompts.get(lang_key)
            if not isinstance(lang_map, dict) and language is None:
                lang_map = (
                    self.prompts.get(default_key)
                    or self.prompts.get("pt")
                    or self.prompts.get("en")
                    or next((v for v in self.prompts.values() if isinstance(v, dict)), None)
                )
            elif not isinstance(lang_map, dict):
                lang_map = (
                    self.prompts.get(default_key)
                    or self.prompts.get("pt")
                    or self.prompts.get("en")
                    or next((v for v in self.prompts.values() if isinstance(v, dict)), None)
                )
            if isinstance(lang_map, dict):
                prompt_val = lang_map.get(mode) or lang_map.get("clean") or next(iter(lang_map.values()), None)
                if isinstance(prompt_val, list) and prompt_val:
                    return [int(x) for x in prompt_val]

        ids: list[int] = []
        for tok in ("<|startofcontext|>", "<|startoftranscript|>"):
            tid = self.tokenizer.token_to_id(tok)
            if tid is not None:
                ids.append(int(tid))
        emo = self.tokenizer.token_to_id("<|emo:undefined|>")
        if emo is not None:
            ids.append(int(emo))
        target_lang = language or default_key
        if target_lang:
            lang_tid = self.tokenizer.token_to_id(f"<|{target_lang}|>")
            if lang_tid is not None:
                ids.append(int(lang_tid))
                ids.append(int(lang_tid))
        pnc_tok = "<|nopnc|>" if mode == "verbatim" else "<|pnc|>"
        itn_tok = "<|noitn|>" if mode == "verbatim" else "<|itn|>"
        for tok in (pnc_tok, itn_tok, "<|notimestamp|>", "<|nodiarize|>"):
            tid = self.tokenizer.token_to_id(tok)
            if tid is not None:
                ids.append(int(tid))
        if not ids:
            bos = self._lookup_token_id(["<s>", "<|startoftranscript|>"], default=1)
            if bos is not None:
                ids.append(bos)
        return ids

    def transcribe_chunk(
        self,
        chunk_16k: np.ndarray,
        *,
        language: str | None,
        mode: str,
        max_new_tokens: int,
        return_timestamps: bool = False,
        epoch: int | None = None,
        session_key: str = CancelTracker.DEFAULT_SESSION_KEY,
        default_language: str = "pt",
        cancel_event: Any = None,
    ) -> tuple[str, bool]:
        _ = return_timestamps
        if _is_cancel_requested(_cancel_tracker, epoch, session_key, cancel_event):
            return "", True

        features, feature_mask, valid_frames = compute_onnx_features(
            chunk_16k,
            sample_rate=self.sample_rate,
            fft_size=self.fft_size,
            window_size=self.window_size,
            hop_size=self.hop_size,
            feature_bins=self.feature_bins,
            preemphasis=self.preemphasis,
            dither=self.dither,
            log_zero_guard=self.log_zero_guard,
            window=self.window,
            mel_basis=self.mel_basis,
            normalize=True,
        )
        encoded = run_ort_session(
            self.encoder,
            {
                "input_features": features,
                "attention_mask": feature_mask,
                "audio_signal": np.transpose(features, (0, 2, 1)),
                "length": np.asarray([valid_frames], dtype=np.int64),
            },
        )
        enc_hidden = encoded["last_hidden_state"] if "last_hidden_state" in encoded else next(iter(encoded.values()))
        enc_mask = encoded.get("attention_mask", feature_mask)

        if _is_cancel_requested(_cancel_tracker, epoch, session_key, cancel_event):
            return "", True

        prompt_ids = self._build_prompt_ids(
            language=language,
            mode=mode,
            default_language=default_language,
        )
        duration_sec = float(chunk_16k.size) / float(self.sample_rate) if chunk_16k.size else 0.0
        dynamic_cap = compute_dynamic_max_new_tokens(max_new_tokens, duration_sec)
        effective_max_tokens = min(int(dynamic_cap), int(self.max_length))

        if self.cache_init is not None:
            cache = run_ort_session(
                self.cache_init,
                {
                    "encoder_outputs.last_hidden_state": enc_hidden,
                    "encoder_outputs.attention_mask": enc_mask,
                    "last_hidden_state": enc_hidden,
                    "attention_mask": enc_mask,
                },
            )
            dec_input_names = {canonical(item.name) for item in self.decoder.get_inputs()}
            if "position_ids" in dec_input_names:
                generated_ids, cancelled = _decode_merged(
                    self.decoder,
                    cache,
                    enc_mask,
                    prompt_ids,
                    eos_token_id=self.eos_token_id,
                    max_new_tokens=effective_max_tokens,
                    epoch=epoch,
                    session_key=session_key,
                    cancel_event=cancel_event,
                )
            else:
                generated_ids, cancelled = _decode_single_token(
                    self.decoder,
                    cache,
                    enc_mask,
                    prompt_ids,
                    eos_token_id=self.eos_token_id,
                    max_new_tokens=effective_max_tokens,
                    epoch=epoch,
                    session_key=session_key,
                    cancel_event=cancel_event,
                )
        else:
            # Fallback stateless decoder session (input_ids + encoder_hidden_states).
            seq = list(prompt_ids)
            generated_ids = []
            cancelled = False
            dec_inputs_meta = self.decoder.get_inputs()
            for _step in range(effective_max_tokens):
                if _is_cancel_requested(_cancel_tracker, epoch, session_key, cancel_event):
                    cancelled = True
                    break
                feed = {
                    dec_inputs_meta[0].name: np.array([seq], dtype=np.int64),
                    dec_inputs_meta[1].name: enc_hidden,
                }
                logits = self.decoder.run(None, feed)[0]
                next_id = int(np.argmax(logits[0, -1]))
                if next_id == self.eos_token_id:
                    break
                seq.append(next_id)
                generated_ids.append(next_id)
                redundant = detect_repetition_loop(generated_ids)
                if redundant > 0:
                    del generated_ids[-redundant:]
                    break

        text = self.tokenizer.decode(generated_ids, skip_special_tokens=True).strip()
        return text, cancelled


def _get_engine() -> Any:
    global _engine
    if _engine is None:
        forced = str(os.environ.get("ORIN_COHERE_BACKEND") or "").strip().lower()
        backend = detect_backend()
        if backend == "cuda":
            try:
                _engine = _CudaCohereEngine(COHERE_CUDA_REPO)
            except Exception as exc:  # noqa: BLE001
                if forced == "cuda":
                    raise
                print(
                    f"[cohere_worker] CUDA initialization failed ({type(exc).__name__}: {exc}); falling back to ONNX.",
                    file=sys.stderr,
                    flush=True,
                )
                _engine = _OnnxCohereEngine(_model_dir, COHERE_ONNX_REPO)
        else:
            _engine = _OnnxCohereEngine(_model_dir, COHERE_ONNX_REPO)
    return _engine


def load(_request: dict[str, Any]) -> dict[str, Any]:
    engine = _get_engine()
    warmup_fn = getattr(engine, "warmup", None)
    if callable(warmup_fn) and not getattr(engine, "_warmed_up", False):
        warmup_fn()
    return {
        "device": getattr(engine, "device", "cpu"),
        "backend": getattr(engine, "backend", "onnx"),
        "model": getattr(engine, "repo_id", COHERE_ONNX_REPO),
    }


def _run_transcribe(
    request: dict[str, Any],
    *,
    max_new_tokens: int,
    forced_mode: str | None = None,
) -> dict[str, Any]:
    engine = _get_engine()
    audio_16k = load_audio_from_request(request)
    duration_sec = float(audio_16k.size) / float(TARGET_SAMPLE_RATE) if audio_16k.size else 0.0
    default_lang = str(request.get("default_language") or request.get("fallback_language") or "pt")
    lang = resolve_cohere_language(
        request.get("language"),
        duration_sec,
        fallback_language=default_lang,
    )
    mode = forced_mode or normalize_transcript_mode(request.get("mode"))
    return_timestamps = bool(request.get("return_timestamps", False))
    raw_epoch = request.get("epoch")
    epoch = int(raw_epoch) if raw_epoch is not None else None
    session_key = str(request.get("session_key") or CancelTracker.DEFAULT_SESSION_KEY)

    if audio_16k.size == 0:
        return {
            "text": "",
            "language": lang or "auto",
            "mode": mode,
            "device": getattr(engine, "device", "cpu"),
            "backend": getattr(engine, "backend", "onnx"),
            "chunks": 0,
            "cancelled": False,
            "filtered_silence": True,
        }

    if _cancel_tracker.is_cancelled(epoch, session_key):
        return {
            "text": "",
            "language": lang or "auto",
            "mode": mode,
            "device": getattr(engine, "device", "cpu"),
            "backend": getattr(engine, "backend", "onnx"),
            "chunks": 0,
            "cancelled": True,
            "filtered_silence": False,
        }

    trimmed_audio, has_speech, _silence_stats = detect_and_trim_vocal_silence(
        audio_16k,
        sample_rate=TARGET_SAMPLE_RATE,
    )
    if not has_speech or trimmed_audio.size == 0:
        return {
            "text": "",
            "language": lang or "auto",
            "mode": mode,
            "device": getattr(engine, "device", "cpu"),
            "backend": getattr(engine, "backend", "onnx"),
            "chunks": 0,
            "cancelled": False,
            "filtered_silence": True,
        }

    chunks = chunk_audio_by_energy(
        trimmed_audio,
        sample_rate=int(getattr(engine, "sample_rate", TARGET_SAMPLE_RATE) or TARGET_SAMPLE_RATE),
        max_chunk_samples=getattr(engine, "max_chunk_samples", None),
        boundary_search_samples=getattr(engine, "boundary_search_samples", None),
        energy_window_samples=getattr(engine, "energy_window_samples", None),
    )
    parts: list[str] = []
    cancelled = False
    chunk_fn = engine.transcribe_chunk
    try:
        chunk_sig = inspect.signature(chunk_fn)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in chunk_sig.parameters.values())
        accepts_session_key = "session_key" in chunk_sig.parameters or has_var_kw
        accepts_default_language = "default_language" in chunk_sig.parameters or has_var_kw
    except (TypeError, ValueError):
        accepts_session_key = False
        accepts_default_language = False

    for chunk in chunks:
        if _cancel_tracker.is_cancelled(epoch, session_key):
            cancelled = True
            break
        extra_kw: dict[str, Any] = {}
        if accepts_session_key:
            extra_kw["session_key"] = session_key
        if accepts_default_language:
            extra_kw["default_language"] = default_lang
        piece, chunk_cancelled = chunk_fn(
            chunk,
            language=lang,
            mode=mode,
            max_new_tokens=max_new_tokens,
            return_timestamps=return_timestamps,
            epoch=epoch,
            **extra_kw,
        )
        if piece:
            parts.append(piece)
        if chunk_cancelled:
            cancelled = True
            break

    return {
        "text": " ".join(parts).strip(),
        "language": lang or "auto",
        "mode": mode,
        "device": getattr(engine, "device", "cpu"),
        "backend": getattr(engine, "backend", "onnx"),
        "chunks": len(chunks),
        "cancelled": cancelled,
        "filtered_silence": False,
    }


def transcribe(request: dict[str, Any]) -> dict[str, Any]:
    max_tokens = int(request.get("max_new_tokens") or 448)
    return _run_transcribe(request, max_new_tokens=max_tokens)


def transcribe_partial(request: dict[str, Any]) -> dict[str, Any]:
    max_tokens = int(request.get("max_new_tokens") or 128)
    return _run_transcribe(request, max_new_tokens=max_tokens, forced_mode="clean")


if __name__ == "__main__":
    serve(
        {
            "load": load,
            "transcribe": transcribe,
            "transcribe_partial": transcribe_partial,
        },
        cancel_hook=_cancel_tracker.cancel,
    )
