"""Libra-TTS text-to-speech worker (runs in Orin's isolated `libra_tts` env).

Auto-detects hardware backend (`mlx` on Apple Silicon, `cuda` on NVIDIA GPU,
`onnx` on CPU), exposes all 8 voices, 12 styles, paces, and 24 inline vocal
tags, streams PCM16 24 kHz utterances incrementally, and supports cooperative
mid-generation cancellation by `epoch` for instant barge-in.

Usage: libra_worker.py [engine_dir]
"""
from __future__ import annotations

import inspect
import os
import platform
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import numpy as np

try:
    from _protocol import CancelTracker, expose_windows_dll_directories, pcm16_base64, serve
except ImportError:  # pragma: no cover - imported as package in tests
    from agentos.live_voice.workers._protocol import (
        CancelTracker,
        expose_windows_dll_directories,
        pcm16_base64,
        serve,
    )

expose_windows_dll_directories()

SAMPLE_RATE = 24000
DEFAULT_VOICE = "sofia"
DEFAULT_SEED = 42

VOICES: tuple[str, ...] = ("nina", "sofia", "aliya", "maya", "omar", "jon", "bob", "sam")
STYLES: tuple[str, ...] = (
    "warm",
    "cheerful",
    "excited",
    "sad",
    "frightened",
    "calm",
    "serious",
    "wry",
    "tender",
    "whispering",
    "dramatic",
    "documentary",
)
PACES: tuple[str, ...] = ("slow", "normal", "fast")
INLINE_TAGS: tuple[str, ...] = (
    "<laugh>",
    "<chuckle>",
    "<giggle>",
    "<snicker>",
    "<sigh>",
    "<gasp>",
    "<breath>",
    "<exhales>",
    "<inhales>",
    "<cough>",
    "<throat-clearing>",
    "<short pause>",
    "<long pause>",
    "<pause>",
    "<yawn>",
    "<sniff>",
    "<snort>",
    "<groan>",
    "<grunt>",
    "<pant>",
    "<sob>",
    "<cry>",
    "<whimper>",
    "<scream>",
)

_PT_DIACRITIC_RE = re.compile(r"[ãõçâêôà]", re.IGNORECASE)
_ES_DIACRITIC_RE = re.compile(r"[ñ¿¡]", re.IGNORECASE)
_FR_DIACRITIC_RE = re.compile(r"[œæùûîïëè]", re.IGNORECASE)
_DE_DIACRITIC_RE = re.compile(r"[ßäöü]", re.IGNORECASE)

_PT_WORD_RE = re.compile(
    r"\b(?:não|você|vocês|olá|oi|estou|estão|também|isso|aqui|então|obrigado|obrigada|tudo|agora|hoje|muito|mais|com|são|pelo|pela|bem)\b",
    re.IGNORECASE,
)
_EN_WORD_RE = re.compile(
    r"\b(?:the|and|you|your|are|how|that|this|with|from|have|has|was|were|will|would|could|should|hello|please|thank|thanks|today|what|where|when|why|who|not|but|for|can|about|there|their|they|good|morning|sorry|yes)\b",
    re.IGNORECASE,
)
_ES_WORD_RE = re.compile(
    r"\b(?:hola|cómo|estás|también|gracias|pero|aquí|buenos|buenas|mañana|usted|ustedes|nosotros|esto|estos|estas|muy|más|ahora|hoy|tengo|tiene|quiero|necesito|dónde|cuándo|quién|aunque|además)\b",
    re.IGNORECASE,
)
_FR_WORD_RE = re.compile(
    r"\b(?:bonjour|merci|beaucoup|vous|avec|pour|dans|très|être|nous|mais|tout|salut|voilà|aujourd)\b",
    re.IGNORECASE,
)
_DE_WORD_RE = re.compile(
    r"\b(?:hallo|danke|bitte|nicht|und|der|die|das|ich|wir|ist|sind|haben|werden|aber|auch|für|mit|über|gut|sehr)\b",
    re.IGNORECASE,
)
_IT_WORD_RE = re.compile(
    r"\b(?:ciao|grazie|prego|sono|siamo|questo|questa|molto|bene|tutto|anche|perché|dopo|sempre|buongiorno|buonasera)\b",
    re.IGNORECASE,
)

_engine_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()
_cancel_tracker = CancelTracker()
_tts: Any = None
_backend: str = "onnx"
_device: str = "cpu"


def _normalize_iso_code(raw: str | None) -> str | None:
    cleaned = str(raw or "").strip().lower()
    if not cleaned or cleaned == "auto":
        return None
    base = cleaned.replace("_", "-").split("-")[0].strip()
    return base or None


def resolve_libra_language(
    language: str | None,
    text: str = "",
    *,
    default_language: str = "pt",
) -> str:
    """Resolve an explicit ISO language code for Libra-TTS.

    CRITICAL: Libra-TTS assumes English for Latin-script text when `lang="auto"`
    is passed. This resolver therefore NEVER returns `"auto"` for Latin-script
    text (or Portuguese); it always resolves to an explicit ISO code (`pt`, `en`,
    `es`, etc.).
    """
    explicit = _normalize_iso_code(language)
    if explicit is not None:
        return explicit

    sample = str(text or "")
    # Detect unambiguous non-Latin scripts first.
    if sample:
        if any("\u3040" <= ch <= "\u30ff" for ch in sample):
            return "ja"
        if any("\uac00" <= ch <= "\ud7af" for ch in sample):
            return "ko"
        if any("\u4e00" <= ch <= "\u9fff" for ch in sample):
            return "zh"
        if any("\u0400" <= ch <= "\u04ff" for ch in sample):
            return "ru"
        if any("\u0600" <= ch <= "\u06ff" for ch in sample):
            return "ar"
        if any("\u0900" <= ch <= "\u097f" for ch in sample):
            return "hi"

    fallback = _normalize_iso_code(default_language) or "pt"
    if sample:
        scores: dict[str, int] = {
            "pt": 3 * len(_PT_DIACRITIC_RE.findall(sample)) + 2 * len(_PT_WORD_RE.findall(sample)),
            "es": 3 * len(_ES_DIACRITIC_RE.findall(sample)) + 2 * len(_ES_WORD_RE.findall(sample)),
            "en": 2 * len(_EN_WORD_RE.findall(sample)),
            "fr": 3 * len(_FR_DIACRITIC_RE.findall(sample)) + 2 * len(_FR_WORD_RE.findall(sample)),
            "de": 3 * len(_DE_DIACRITIC_RE.findall(sample)) + 2 * len(_DE_WORD_RE.findall(sample)),
            "it": 2 * len(_IT_WORD_RE.findall(sample)),
        }
        best_score = max(scores.values())
        if best_score > 0:
            winners = [code for code, score in scores.items() if score == best_score]
            if len(winners) == 1:
                return winners[0]
            if fallback in winners:
                return fallback
            return winners[0]
    return fallback


def resolve_libra_params(
    request: dict[str, Any],
    *,
    available_voices: Iterable[str] = VOICES,
    available_styles: Iterable[str] = STYLES,
) -> dict[str, Any]:
    """Normalize and validate voice, style, pace, speed, seed and explicit language."""
    voices_tuple = tuple(str(v).strip().lower() for v in available_voices if str(v).strip()) or VOICES
    styles_set = {str(s).strip().lower() for s in available_styles if str(s).strip()} or set(STYLES)

    raw_voice = str(request.get("voice") or "").strip().lower()
    if raw_voice in voices_tuple:
        voice = raw_voice
    elif DEFAULT_VOICE in voices_tuple:
        voice = DEFAULT_VOICE
    else:
        voice = voices_tuple[0]

    raw_style = str(request.get("style") or "").strip().lower()
    style: str | None = raw_style if raw_style in styles_set else None

    raw_pace = str(request.get("pace") or "").strip().lower()
    explicit_normal_pace = raw_pace == "normal"
    pace: str | None = raw_pace if raw_pace in {"slow", "fast"} else None

    raw_speed = request.get("speed")
    try:
        speed = max(0.5, min(2.0, float(raw_speed if raw_speed is not None else 1.0)))
    except (TypeError, ValueError):
        speed = 1.0

    # Map speed to Libra's native pace only when no explicit pace (including "normal") was requested.
    if pace is None and not explicit_normal_pace:
        if speed <= 0.88:
            pace = "slow"
        elif speed >= 1.15:
            pace = "fast"

    # LibraTTS.Config.style_text requires a style whenever pace ("slow"/"fast") is active.
    if pace in {"slow", "fast"} and style is None:
        style = "calm"

    raw_seed = request.get("seed")
    try:
        seed = int(raw_seed) if raw_seed is not None and int(raw_seed) > 0 else DEFAULT_SEED
    except (TypeError, ValueError):
        seed = DEFAULT_SEED

    text = str(request.get("text") or "")
    lang = resolve_libra_language(
        request.get("language"),
        text,
        default_language=str(request.get("default_language") or "pt"),
    )

    return {
        "text": text,
        "voice": voice,
        "style": style,
        "pace": pace,
        "speed": speed,
        "seed": seed,
        "language": lang,
    }


def detect_backend() -> tuple[str, str]:
    """Return `(backend, device)` among `('mlx', 'mlx')`, `('cuda', 'cuda')`, `('onnx', 'cpu')`."""
    if str(os.environ.get("ORIN_VOICE_FORCE_CPU") or "").strip().lower() in {"1", "true", "yes"}:
        return "onnx", "cpu"
    forced = str(os.environ.get("ORIN_LIBRA_BACKEND") or "").strip().lower()
    if forced == "mlx":
        return "mlx", "mlx"
    if forced == "cuda":
        return "cuda", "cuda"
    if forced == "onnx":
        return "onnx", "cpu"

    if platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}:
        try:
            import mlx  # type: ignore[import-not-found]  # noqa: F401

            return "mlx", "mlx"
        except Exception:
            pass

    try:
        import torch  # type: ignore[import-not-found]

        if torch.cuda.is_available():
            return "cuda", "cuda"
    except Exception:
        pass

    return "onnx", "cpu"


def _ensure_libra_tokenizer_compiled(tts: Any) -> None:
    """Compile HuggingFace `tokenizers>=1.0` Tokenizer instances inside Libra-TTS if needed."""
    front = getattr(tts, "front", None)
    tok_wrapper = getattr(front, "tok", None) if front is not None else None
    raw_tok = getattr(tok_wrapper, "tok", None) if tok_wrapper is not None else None
    if (
        raw_tok is not None
        and not hasattr(raw_tok, "encode")
        and callable(getattr(raw_tok, "compile", None))
    ):
        tok_wrapper.tok = raw_tok.compile()


def _get_tts() -> Any:
    global _tts, _backend, _device
    if _tts is None:
        expose_windows_dll_directories()
        _backend, _device = detect_backend()
        from libra_tts import LibraTTS  # type: ignore[import-not-found]

        _tts = LibraTTS(backend=_backend)
        _ensure_libra_tokenizer_compiled(_tts)
    return _tts


def _available_voices(tts: Any) -> tuple[str, ...]:
    raw = getattr(tts, "voices", None)
    if callable(raw):
        raw = raw()
    if raw:
        return tuple(str(v) for v in raw)
    return VOICES


def _available_styles(tts: Any) -> tuple[str, ...]:
    raw = getattr(tts, "styles", None)
    if callable(raw):
        raw = raw()
    if raw:
        return tuple(str(s) for s in raw)
    return STYLES


def _available_tags(tts: Any) -> tuple[str, ...]:
    raw = getattr(tts, "tags", None)
    if callable(raw):
        raw = raw()
    if raw:
        return tuple(str(t) for t in raw)
    return INLINE_TAGS


def _to_float32_audio(raw: Any) -> tuple[np.ndarray, int]:
    """Normalize outputs from LibraTTS (`ndarray`, `Tensor`, `(audio, sr)`, or result object)."""
    sample_rate = SAMPLE_RATE
    audio = raw
    if isinstance(raw, tuple) and len(raw) == 2:
        audio, sr = raw
        if isinstance(sr, (int, float)) and sr > 0:
            sample_rate = int(sr)
    elif hasattr(raw, "audio"):
        audio = raw.audio
        sr = getattr(raw, "sample_rate", None) or getattr(raw, "sr", None)
        if isinstance(sr, (int, float)) and sr > 0:
            sample_rate = int(sr)
    if hasattr(audio, "detach"):
        audio = audio.detach()
    if hasattr(audio, "cpu"):
        audio = audio.cpu()
    dtype_name = str(getattr(audio, "dtype", "")).lower()
    if hasattr(audio, "float") and ("bfloat16" in dtype_name or "bf16" in dtype_name):
        audio = audio.float()
    if hasattr(audio, "numpy"):
        audio = audio.numpy()
    arr = np.asarray(audio)
    if arr.dtype == np.int16:
        arr = arr.astype(np.float32) / 32768.0
    else:
        arr = arr.astype(np.float32, copy=False)
    if arr.ndim == 2:
        if arr.shape[0] <= 8 and arr.shape[0] < arr.shape[1]:
            arr = arr.mean(axis=0, dtype=np.float32)
        else:
            arr = arr.mean(axis=-1, dtype=np.float32)
    elif arr.ndim > 2:
        arr = arr.reshape(-1, arr.shape[-1]).mean(axis=0, dtype=np.float32)
    arr = np.nan_to_num(arr.reshape(-1), nan=0.0, posinf=1.0, neginf=-1.0).astype(np.float32, copy=False)
    return arr, sample_rate


def _build_libra_config(tts: Any, *, voice: str, lang: str, style: str | None, pace: str | None, seed: int) -> Any:
    config_cls = getattr(tts, "Config", None)
    if config_cls is None:
        return None
    kwargs: dict[str, Any] = {"voice": voice, "lang": lang, "seed": seed}
    if style is not None:
        kwargs["style"] = style
    if pace is not None:
        kwargs["pace"] = pace
    try:
        sig = inspect.signature(config_cls)
        valid = {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (TypeError, ValueError):
        valid = kwargs
    return config_cls(**valid)


def _select_call_kwargs(
    fn: Any,
    *,
    config: Any,
    voice: str,
    lang: str,
    style: str | None,
    pace: str | None,
    seed: int,
) -> dict[str, Any]:
    """Introspect ``fn`` signature once and build exact kwargs without swallowing runtime errors."""
    kwargs: dict[str, Any] = {
        "voice": voice,
        "lang": lang,
        "style": style,
        "pace": pace,
        "seed": seed,
    }
    try:
        sig = inspect.signature(fn)
        params = sig.parameters
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        return kwargs

    if config is not None and "config" in params:
        return {"config": config}
    if has_var_kw:
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


def _call_tts_synthesize(
    tts: Any,
    text: str,
    *,
    voice: str,
    lang: str,
    style: str | None,
    pace: str | None,
    seed: int,
) -> tuple[np.ndarray, int]:
    fn = getattr(tts, "synthesize", None) or getattr(tts, "generate", None) or tts
    config = _build_libra_config(tts, voice=voice, lang=lang, style=style, pace=pace, seed=seed)
    call_kwargs = _select_call_kwargs(
        fn,
        config=config,
        voice=voice,
        lang=lang,
        style=style,
        pace=pace,
        seed=seed,
    )
    raw = fn(text, **call_kwargs)
    return _to_float32_audio(raw)


def _split_utterances(tts: Any, text: str, lang: str) -> list[str]:
    cleaned = (text or "").strip()
    if not cleaned:
        return []
    front = getattr(tts, "front", None)
    utterances_fn = getattr(front, "utterances", None) if front is not None else None
    if callable(utterances_fn):
        try:
            items = list(utterances_fn(cleaned, lang))
            normalized = [str(item).strip() for item in items if str(item).strip()]
            if normalized:
                return normalized
        except Exception:
            pass
    parts = [s.strip() for s in re.split(r"(?<=[.!?…])\s+", cleaned) if s.strip()]
    return parts or [cleaned]


def load(_request: dict[str, Any]) -> dict[str, Any]:
    tts = _get_tts()
    voices = _available_voices(tts)
    styles = _available_styles(tts)
    tags = _available_tags(tts)
    warmup_voice = DEFAULT_VOICE if DEFAULT_VOICE in voices else voices[0]
    _call_tts_synthesize(
        tts,
        "Olá.",
        voice=warmup_voice,
        lang="pt",
        style=None,
        pace=None,
        seed=DEFAULT_SEED,
    )
    return {
        "device": _device,
        "backend": _backend,
        "voices": list(voices),
        "styles": list(styles),
        "paces": list(PACES),
        "tags": list(tags),
        "sample_rate": SAMPLE_RATE,
    }


def synthesize(request: dict[str, Any]) -> dict[str, Any]:
    tts = _get_tts()
    params = resolve_libra_params(
        request,
        available_voices=_available_voices(tts),
        available_styles=_available_styles(tts),
    )
    raw_epoch = request.get("epoch")
    epoch = int(raw_epoch) if raw_epoch is not None else None
    session_key = str(request.get("session_key") or CancelTracker.DEFAULT_SESSION_KEY)
    if _cancel_tracker.is_cancelled(epoch, session_key):
        return {
            "pcm_base64": "",
            "sample_rate": SAMPLE_RATE,
            "voice": params["voice"],
            "style": params["style"],
            "pace": params["pace"],
            "language": params["language"],
            "backend": _backend,
            "cancelled": True,
        }
    if not params["text"].strip():
        return {
            "pcm_base64": "",
            "sample_rate": SAMPLE_RATE,
            "voice": params["voice"],
            "style": params["style"],
            "pace": params["pace"],
            "language": params["language"],
            "backend": _backend,
            "cancelled": False,
        }
    audio, sr = _call_tts_synthesize(
        tts,
        params["text"],
        voice=params["voice"],
        lang=params["language"],
        style=params["style"],
        pace=params["pace"],
        seed=params["seed"],
    )
    if _cancel_tracker.is_cancelled(epoch, session_key):
        return {
            "pcm_base64": "",
            "sample_rate": int(sr or SAMPLE_RATE),
            "voice": params["voice"],
            "style": params["style"],
            "pace": params["pace"],
            "language": params["language"],
            "backend": _backend,
            "cancelled": True,
        }
    return {
        "pcm_base64": pcm16_base64(audio),
        "sample_rate": int(sr or SAMPLE_RATE),
        "voice": params["voice"],
        "style": params["style"],
        "pace": params["pace"],
        "language": params["language"],
        "backend": _backend,
        "cancelled": False,
    }


def synthesize_stream(
    request: dict[str, Any],
    emit: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    tts = _get_tts()
    params = resolve_libra_params(
        request,
        available_voices=_available_voices(tts),
        available_styles=_available_styles(tts),
    )
    raw_epoch = request.get("epoch")
    epoch = int(raw_epoch) if raw_epoch is not None else None
    session_key = str(request.get("session_key") or CancelTracker.DEFAULT_SESSION_KEY)
    text = params["text"].strip()
    if not text:
        return {
            "cancelled": False,
            "chunks_emitted": 0,
            "voice": params["voice"],
            "language": params["language"],
            "sample_rate": SAMPLE_RATE,
            "epoch": epoch,
        }

    utterances = _split_utterances(tts, text, params["language"])
    stream_fn = getattr(tts, "stream", None) or getattr(tts, "synthesize_stream", None)
    emitted = 0

    for utt_text in utterances:
        if _cancel_tracker.is_cancelled(epoch, session_key):
            return {
                "cancelled": True,
                "chunks_emitted": emitted,
                "voice": params["voice"],
                "language": params["language"],
                "sample_rate": SAMPLE_RATE,
                "epoch": epoch,
            }

        if callable(stream_fn):
            config = _build_libra_config(
                tts,
                voice=params["voice"],
                lang=params["language"],
                style=params["style"],
                pace=params["pace"],
                seed=params["seed"],
            )
            call_kwargs = _select_call_kwargs(
                stream_fn,
                config=config,
                voice=params["voice"],
                lang=params["language"],
                style=params["style"],
                pace=params["pace"],
                seed=params["seed"],
            )
            iterator = stream_fn(utt_text, **call_kwargs)
            try:
                for raw_chunk in iterator:
                    if _cancel_tracker.is_cancelled(epoch, session_key):
                        return {
                            "cancelled": True,
                            "chunks_emitted": emitted,
                            "voice": params["voice"],
                            "language": params["language"],
                            "sample_rate": SAMPLE_RATE,
                            "epoch": epoch,
                        }
                    audio, sr = _to_float32_audio(raw_chunk)
                    if audio.size == 0:
                        continue
                    emit(
                        {
                            "pcm_base64": pcm16_base64(audio),
                            "sample_rate": int(sr or SAMPLE_RATE),
                            "chunk_index": emitted,
                            "utterance_text": utt_text,
                            "voice": params["voice"],
                            "style": params["style"],
                            "pace": params["pace"],
                            "language": params["language"],
                            "epoch": epoch,
                        }
                    )
                    emitted += 1
            finally:
                close_fn = getattr(iterator, "close", None)
                if callable(close_fn):
                    close_fn()
            continue

        audio, sr = _call_tts_synthesize(
            tts,
            utt_text,
            voice=params["voice"],
            lang=params["language"],
            style=params["style"],
            pace=params["pace"],
            seed=params["seed"],
        )
        if _cancel_tracker.is_cancelled(epoch, session_key):
            return {
                "cancelled": True,
                "chunks_emitted": emitted,
                "voice": params["voice"],
                "language": params["language"],
                "sample_rate": SAMPLE_RATE,
                "epoch": epoch,
            }
        if audio.size > 0:
            emit(
                {
                    "pcm_base64": pcm16_base64(audio),
                    "sample_rate": int(sr or SAMPLE_RATE),
                    "chunk_index": emitted,
                    "utterance_text": utt_text,
                    "voice": params["voice"],
                    "style": params["style"],
                    "pace": params["pace"],
                    "language": params["language"],
                    "epoch": epoch,
                }
            )
            emitted += 1

    return {
        "cancelled": False,
        "chunks_emitted": emitted,
        "voice": params["voice"],
        "language": params["language"],
        "sample_rate": SAMPLE_RATE,
        "epoch": epoch,
    }


if __name__ == "__main__":
    serve(
        {"load": load, "synthesize": synthesize},
        stream_handlers={"synthesize_stream": synthesize_stream},
        cancel_hook=_cancel_tracker.cancel,
    )
