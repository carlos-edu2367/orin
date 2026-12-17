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

FIRST_STREAM_FRAMES = 3
NEXT_STREAM_FRAMES = 8
STREAM_SILENCE_DB = -50.0
STREAM_SILENT_S = 1.5
STREAM_MIN_FRACTION = 0.3
STREAM_TAIL_S = 0.35
CUDA_GRAPH_SINGLE_TARGET_S = 512
CUDA_GRAPH_PROMPT_CAP_THRESHOLD = 380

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
    r"\b(?:não|nao|você|voce|vocês|voces|olá|ola|oi|estou|está|esta|estão|estao|também|tambem|"
    r"isso|aqui|então|entao|obrigado|obrigada|tudo|agora|hoje|muito|mais|com|são|sao|pelo|pela|"
    r"bem|para|como|pode|vamos|fazer|falar|esse|essa|este|esta|quando|onde|porque|uma|uns|umas|"
    r"meu|minha|seu|sua|dele|dela|tem|ter|foi|era|vai|vou|sobre|entre|depois|antes|ainda|sempre|"
    r"servidor|arquivo|código|codigo|teste|sistema|erro|dados|tela|voz|modo|usar|rodar|abrir|"
    r"fechar|criar|preciso|quero|posso|tenho|beleza|certo|claro|pronto|legal|ótimo|otimo|perfeito|"
    r"problema|solução|solucao|configuração|configuracao|aplicação|aplicacao|banco|rede|porta|"
    r"rota|função|funcao|classe|módulo|modulo|sim|nada|melhor|pior|menos|pouco)\b",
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
        pt_diacritics = len(_PT_DIACRITIC_RE.findall(sample))
        es_diacritics = len(_ES_DIACRITIC_RE.findall(sample))
        fr_diacritics = len(_FR_DIACRITIC_RE.findall(sample))
        de_diacritics = len(_DE_DIACRITIC_RE.findall(sample))
        scores: dict[str, int] = {
            "pt": 3 * pt_diacritics + 2 * len(_PT_WORD_RE.findall(sample)),
            "es": 3 * es_diacritics + 2 * len(_ES_WORD_RE.findall(sample)),
            "en": 2 * len(_EN_WORD_RE.findall(sample)),
            "fr": 3 * fr_diacritics + 2 * len(_FR_WORD_RE.findall(sample)),
            "de": 3 * de_diacritics + 2 * len(_DE_WORD_RE.findall(sample)),
            "it": 2 * len(_IT_WORD_RE.findall(sample)),
        }
        best_score = max(scores.values())
        if best_score > 0:
            winners = [code for code, score in scores.items() if score == best_score]
            if fallback in winners:
                return fallback
            winner = winners[0]
            fallback_score = scores.get(fallback, 0)
            # Be conservative in favor of default_language (especially PT-BR with
            # English technical loanwords/code terms): require strong evidence to
            # switch away from fallback.
            if fallback_score > 0:
                if best_score >= (fallback_score * 2 + 2):
                    return winner
                return fallback
            # When fallback has zero hits, still require >= 4 points (e.g. >= 2
            # clear words or diacritics + word) to switch away from fallback so a
            # single English tech preposition ("with", "for", "from") does not
            # flip PT-BR utterances to English.
            if best_score >= 4:
                return winner
            return fallback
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


def _is_cancel_requested(cancel_event: Any) -> bool:
    if cancel_event is None:
        return False
    is_set = getattr(cancel_event, "is_set", None)
    if callable(is_set):
        return bool(is_set())
    if callable(cancel_event):
        return bool(cancel_event())
    return bool(cancel_event)


class _TrackerCancelEvent:
    """Adapter exposing `.is_set()` over `CancelTracker` for `(epoch, session_key)`."""

    __slots__ = ("_tracker", "_epoch", "_session_key")

    def __init__(self, tracker: CancelTracker, epoch: int | None, session_key: str) -> None:
        self._tracker = tracker
        self._epoch = epoch
        self._session_key = session_key

    def is_set(self) -> bool:
        return self._tracker.is_cancelled(self._epoch, self._session_key)


def _resolve_torch_stream_components(tts: Any) -> tuple[Any, Any, Any, Any, Any] | None:
    backend = getattr(tts, "backend", None) or getattr(tts, "back", None)
    front = getattr(tts, "front", None)
    cfg = getattr(tts, "cfg", None) or getattr(backend, "cfg", None)
    tok = getattr(tts, "tok", None)
    decoder = getattr(backend, "decoder", None) or getattr(tts, "dec", None)
    if backend is None or front is None or cfg is None or decoder is None:
        return None
    return backend, front, cfg, tok, decoder


def _can_stream_torch_cuda(tts: Any) -> bool:
    """Feature-detect whether `tts` exposes Libra-TTS's TorchBackend + causal CodecDecoder."""
    if tts is None:
        return False
    backend_name = getattr(tts, "backend_name", None)
    if backend_name is not None and str(backend_name).strip().lower() != "cuda":
        return False
    comps = _resolve_torch_stream_components(tts)
    if comps is None:
        return False
    backend, front, cfg, _tok, decoder = comps
    has_backend_api = (
        hasattr(backend, "talker")
        and callable(getattr(backend, "text_embed", None))
        and callable(getattr(backend, "codec_emb", None))
        and callable(getattr(backend, "_frame_state", None))
        and callable(getattr(backend, "_step", None))
        and hasattr(backend, "device")
        and hasattr(backend, "dtype")
    )
    has_front_api = callable(getattr(front, "encode", None)) or callable(
        getattr(front, "tokenize_utterance", None)
    )
    has_decoder_api = (
        hasattr(decoder, "params")
        and hasattr(decoder, "c")
        and callable(getattr(decoder, "initial_state", None))
        and callable(getattr(decoder, "aux", None))
    )
    has_cfg_api = (
        callable(getattr(cfg, "style_text", None))
        and callable(getattr(cfg, "language", None))
        and hasattr(cfg, "sampling")
        and hasattr(cfg, "frame_rate")
        and hasattr(cfg, "max_frames")
    )
    return bool(has_backend_api and has_front_api and has_decoder_api and has_cfg_api)


def _compute_stream_cap_and_s(
    prompt_len: int,
    est_frames: float,
    max_frames: int,
    min_new_frames: int = 2,
) -> tuple[int, int]:
    """Compute `(cap, S)` keeping `S` in `{256, 512}` for `prompt_len < 380` to prevent CUDA graph thrashing."""
    cap = min(int(max_frames), int(est_frames * 2.5) + 75)
    if int(prompt_len) < CUDA_GRAPH_PROMPT_CAP_THRESHOLD:
        max_for_512 = CUDA_GRAPH_SINGLE_TARGET_S - int(prompt_len) - 1
        cap = min(cap, max_for_512)
    cap = max(max(1, int(min_new_frames) + 1), int(cap))
    s_size = int(((int(prompt_len) + cap + 1 + 255) // 256) * 256)
    return cap, s_size


def _decode_codec_frames(
    decoder: Any,
    dec_state: Any,
    decoded_frames: int,
    frames_batch: list[Any],
    decode_step_fn: Callable[..., Any],
) -> tuple[np.ndarray, Any, int]:
    """Decode a batch of codec frames causally while preserving `cudnn.allow_tf32`."""
    import torch  # type: ignore[import-not-found]

    codes_tensor = (
        torch.stack(frames_batch, dim=0)
        .to(device=decoder.device, dtype=torch.long)
        .clamp(min=0)
    )
    n_frames = int(codes_tensor.shape[0])
    cudnn = getattr(torch.backends, "cudnn", None)
    has_tf32 = cudnn is not None and hasattr(cudnn, "allow_tf32")
    prev_tf32 = bool(cudnn.allow_tf32) if has_tf32 else None
    if has_tf32:
        cudnn.allow_tf32 = False
    try:
        cos, sin, dec_mask = decoder.aux(decoded_frames, n_frames)
        y, next_state = decode_step_fn(
            decoder.params,
            dec_state,
            codes_tensor[None],
            cos,
            sin,
            dec_mask,
            decoder.c,
        )
        audio = y[0].float().cpu().numpy().astype(np.float32, copy=False)
    finally:
        if has_tf32 and prev_tf32 is not None:
            cudnn.allow_tf32 = prev_tf32
    return audio, next_state, decoded_frames + n_frames


def _stream_libra_cuda(
    tts: Any,
    text: str,
    params: dict[str, Any],
    cancel_event: Any = None,
    *,
    utt_index: int = 0,
) -> Iterable[dict[str, Any]]:
    """True frame-level streaming over Libra-TTS `TorchBackend` + causal `CodecDecoder`.

    Yields sub-chunk dicts with:
      `audio`, `sample_rate`, `sub_chunk_index`, `is_first_sub_chunk`, `is_final_sub_chunk`, `frames_decoded`.
    """
    import torch  # type: ignore[import-not-found]
    import torch.nn.functional as F  # type: ignore[import-not-found]

    comps = _resolve_torch_stream_components(tts)
    if comps is None:
        raise RuntimeError("Libra-TTS Torch CUDA streaming components unavailable")
    backend, front, cfg, tok, decoder = comps

    build_prompt_fn = getattr(tts, "_build_prompt", None) or getattr(front, "build_prompt", None)
    if not callable(build_prompt_fn):
        from libra_tts.prompt import build_prompt as build_prompt_fn  # type: ignore[import-not-found]

    decode_step_fn = getattr(decoder, "_decode_step", None)
    if not callable(decode_step_fn):
        from libra_tts.torch_backend import _decode_step as decode_step_fn  # type: ignore[import-not-found]

    rms_fn = getattr(backend, "_rms", None)
    if not callable(rms_fn):
        try:
            from libra_tts.torch_backend import _rms as rms_fn  # type: ignore[import-not-found]
        except Exception:
            rms_fn = lambda x, w, eps: F.rms_norm(x, (x.shape[-1],), w, eps)  # noqa: E731

    if _is_cancel_requested(cancel_event):
        return

    voice = str(params.get("voice") or getattr(cfg, "default_voice", DEFAULT_VOICE))
    lang = str(params.get("language") or "pt")
    style = params.get("style")
    pace = params.get("pace")
    seed = int(params.get("seed") if params.get("seed") is not None else DEFAULT_SEED)
    sampling = cfg.sampling

    instruction = cfg.style_text(style, pace)
    style_ids = tok.encode_style(instruction) if (instruction and tok is not None) else None

    encode_fn = getattr(front, "encode", None) or getattr(front, "tokenize_utterance", None)
    encoded_ids = encode_fn(text, lang)
    prompt = build_prompt_fn(cfg, encoded_ids, voice, lang, style_ids)

    sample_rate = int(getattr(cfg, "sample_rate", SAMPLE_RATE) or SAMPLE_RATE)
    frame_rate = float(getattr(cfg, "frame_rate", 12.5) or 12.5)
    lang_info = cfg.language(lang)
    cps = float(lang_info.get("chars_per_second", 12.0) or 12.0)
    est_frames = float(len(text)) / max(cps, 1e-3) * frame_rate

    prompt_len = int(len(prompt))
    cap, s_size = _compute_stream_cap_and_s(
        prompt_len=prompt_len,
        est_frames=est_frames,
        max_frames=int(getattr(cfg, "max_frames", 512)),
        min_new_frames=int(getattr(sampling, "min_new_frames", 2)),
    )
    utt_seed = (seed * 1000003 + 7919 * int(utt_index)) & 0x7FFFFFFF

    samples_per_frame = max(1, int(round(sample_rate / frame_rate)))
    silence_power_thresh = 10.0 ** (STREAM_SILENCE_DB / 10.0)
    need_silent_frames = max(1, int(round(STREAM_SILENT_S * frame_rate)))
    tail_samples = int(round(STREAM_TAIL_S * sample_rate))

    voiced = False
    silent_run = 0
    total_frames_checked = 0

    def _apply_incremental_silence_cutoff(audio_np: np.ndarray) -> tuple[np.ndarray, bool]:
        nonlocal voiced, silent_run, total_frames_checked
        if audio_np.size == 0:
            return audio_np, False
        n_frames_in_chunk = audio_np.size // samples_per_frame
        if n_frames_in_chunk <= 0:
            return audio_np, False
        prev_silent_run = silent_run
        last_voiced_in_chunk = 0
        for fi in range(n_frames_in_chunk):
            seg = audio_np[fi * samples_per_frame : (fi + 1) * samples_per_frame]
            power = float(np.mean(seg.astype(np.float64) ** 2))
            total_frames_checked += 1
            if power > silence_power_thresh:
                voiced = True
                silent_run = 0
                last_voiced_in_chunk = fi + 1
            elif voiced:
                silent_run += 1
                if (
                    silent_run >= need_silent_frames
                    and total_frames_checked >= STREAM_MIN_FRACTION * est_frames
                ):
                    if last_voiced_in_chunk > 0:
                        cut_samples = min(audio_np.size, last_voiced_in_chunk * samples_per_frame + tail_samples)
                    else:
                        remain_tail = max(0, tail_samples - prev_silent_run * samples_per_frame)
                        cut_samples = min(audio_np.size, remain_tail)
                    trimmed = audio_np[:cut_samples]
                    if trimmed.size > 16:
                        fade = min(64, trimmed.size)
                        trimmed = trimmed.copy()
                        trimmed[-fade:] *= np.linspace(1.0, 0.0, fade, dtype=np.float32)
                    return trimmed, True
        return audio_np, False

    with torch.inference_mode():
        T, dev, dt = backend.talker, backend.device, backend.dtype
        st = backend._frame_state(1, s_size, sampling)

        ti = torch.from_numpy(np.asarray(prompt.text_ids, dtype=np.int64)[None, :]).to(dev)
        ci = torch.from_numpy(np.asarray(prompt.codec_ids, dtype=np.int64)[None, :]).to(dev)
        tm = torch.from_numpy(np.asarray(prompt.text_mask, dtype=bool)[None, :]).to(dev)
        cm = torch.from_numpy(np.asarray(prompt.codec_mask, dtype=bool)[None, :]).to(dev)

        x = backend.text_embed(ti) * tm[..., None].to(dt) + backend.codec_emb(ci) * cm[..., None].to(dt)
        mask = (
            torch.tril(torch.ones(prompt_len, prompt_len, dtype=torch.bool, device=dev))[None, None]
            | torch.eye(prompt_len, dtype=torch.bool, device=dev)
        )

        def kv_pre(layer_idx: int, k: Any, v: Any) -> tuple[Any, Any]:
            st.K[layer_idx][:, :, :prompt_len] = k
            st.V[layer_idx][:, :, :prompt_len] = v
            return k, v

        cs = T.rope(torch.arange(prompt_len, device=dev)[None])
        for layer_idx in range(len(T.layers)):
            if _is_cancel_requested(cancel_event):
                return
            x = T.layer(layer_idx, x, cs, kv_pre, mask)

        st.h.copy_(rms_fn(x, T.norm, T.eps)[:, prompt_len - 1])
        st.seen.zero_()
        st.seed.copy_(torch.tensor([utt_seed & 0xFFFFFFFF], dtype=torch.int64, device=dev))

        dec_state = decoder.initial_state()
        decoded_frames = 0
        pending: list[Any] = []
        sub_chunk_index = 0
        target_frames = FIRST_STREAM_FRAMES

        for frame_idx in range(cap):
            if _is_cancel_requested(cancel_event):
                return

            st.frame.fill_(frame_idx)
            st.pos.fill_(prompt_len + frame_idx)
            if st.graph is not None:
                st.graph.replay()
            else:
                backend._step(st, sampling)

            is_eos = bool(st.eos[0].item())
            if is_eos:
                if pending:
                    audio_np, dec_state, decoded_frames = _decode_codec_frames(
                        decoder, dec_state, decoded_frames, pending, decode_step_fn
                    )
                    audio_np, _ = _apply_incremental_silence_cutoff(audio_np)
                    if not _is_cancel_requested(cancel_event):
                        final_audio = (
                            audio_np
                            if audio_np.size > 0
                            else np.zeros(max(1, sample_rate // 1000), dtype=np.float32)
                        )
                        yield {
                            "audio": final_audio,
                            "sample_rate": sample_rate,
                            "sub_chunk_index": sub_chunk_index,
                            "is_first_sub_chunk": sub_chunk_index == 0,
                            "is_final_sub_chunk": True,
                            "frames_decoded": decoded_frames,
                        }
                elif sub_chunk_index > 0 and not _is_cancel_requested(cancel_event):
                    # Exact multiple of FIRST_STREAM_FRAMES ended on next step EOS; emit 1ms final marker.
                    yield {
                        "audio": np.zeros(max(1, sample_rate // 1000), dtype=np.float32),
                        "sample_rate": sample_rate,
                        "sub_chunk_index": sub_chunk_index,
                        "is_first_sub_chunk": False,
                        "is_final_sub_chunk": True,
                        "frames_decoded": decoded_frames,
                    }
                return

            pending.append(st.codes[0].detach().clone().to(dtype=torch.long).clamp(min=0))

            if frame_idx + 1 >= cap:
                audio_np, dec_state, decoded_frames = _decode_codec_frames(
                    decoder, dec_state, decoded_frames, pending, decode_step_fn
                )
                audio_np, _ = _apply_incremental_silence_cutoff(audio_np)
                pending = []
                if audio_np.size > 0 and not _is_cancel_requested(cancel_event):
                    yield {
                        "audio": audio_np,
                        "sample_rate": sample_rate,
                        "sub_chunk_index": sub_chunk_index,
                        "is_first_sub_chunk": sub_chunk_index == 0,
                        "is_final_sub_chunk": True,
                        "frames_decoded": decoded_frames,
                    }
                return

            # Emit the first sub-chunk IMMEDIATELY at FIRST_STREAM_FRAMES (zero lookahead delay for TTFA);
            # subsequent sub-chunks use 1-frame lookahead so final sub-chunk tagging stays clean.
            should_emit_now = (
                len(pending) >= target_frames
                if sub_chunk_index == 0
                else len(pending) > target_frames
            )
            if should_emit_now:
                batch = pending[:target_frames]
                pending = pending[target_frames:]
                audio_np, dec_state, decoded_frames = _decode_codec_frames(
                    decoder, dec_state, decoded_frames, batch, decode_step_fn
                )
                audio_np, hit_cutoff = _apply_incremental_silence_cutoff(audio_np)
                if _is_cancel_requested(cancel_event):
                    return
                if hit_cutoff:
                    final_audio = audio_np if audio_np.size > 0 else np.zeros(max(1, sample_rate // 1000), dtype=np.float32)
                    yield {
                        "audio": final_audio,
                        "sample_rate": sample_rate,
                        "sub_chunk_index": sub_chunk_index,
                        "is_first_sub_chunk": sub_chunk_index == 0,
                        "is_final_sub_chunk": True,
                        "frames_decoded": decoded_frames,
                    }
                    return
                if audio_np.size > 0:
                    yield {
                        "audio": audio_np,
                        "sample_rate": sample_rate,
                        "sub_chunk_index": sub_chunk_index,
                        "is_first_sub_chunk": sub_chunk_index == 0,
                        "is_final_sub_chunk": False,
                        "frames_decoded": decoded_frames,
                    }
                    sub_chunk_index += 1
                    target_frames = NEXT_STREAM_FRAMES


def _warmup_cuda_graphs(tts: Any, *, warmup_voice: str) -> None:
    """Pre-capture both S=256 and S=512 CUDA graphs and warm CodecDecoder during `load()`."""
    import torch  # type: ignore[import-not-found]

    comps = _resolve_torch_stream_components(tts)
    if comps is None:
        return
    backend, _front, cfg, _tok, _decoder = comps
    sampling = cfg.sampling
    # Run one tiny streaming utterance to warm tokenizer, frontend, prefill, S=256 graph, and CodecDecoder.
    warmup_params = {
        "text": "Olá.",
        "voice": warmup_voice,
        "style": None,
        "pace": None,
        "speed": 1.0,
        "seed": DEFAULT_SEED,
        "language": "pt",
    }
    for _chunk in _stream_libra_cuda(tts, "Olá.", warmup_params, cancel_event=None):
        pass
    # Pre-capture both S=256 and S=512 (GRAPHS=2 LRU holds both with zero eviction).
    with torch.inference_mode():
        backend._frame_state(1, 256, sampling)
        backend._frame_state(1, CUDA_GRAPH_SINGLE_TARGET_S, sampling)


def load(_request: dict[str, Any]) -> dict[str, Any]:
    tts = _get_tts()
    voices = _available_voices(tts)
    styles = _available_styles(tts)
    tags = _available_tags(tts)
    warmup_voice = DEFAULT_VOICE if DEFAULT_VOICE in voices else voices[0]
    if _can_stream_torch_cuda(tts):
        _warmup_cuda_graphs(tts, warmup_voice=warmup_voice)
    else:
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
        "streaming_cuda": _can_stream_torch_cuda(tts),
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
    can_cuda_stream = _can_stream_torch_cuda(tts)
    stream_fn = getattr(tts, "stream", None) or getattr(tts, "synthesize_stream", None)
    cancel_event = _TrackerCancelEvent(_cancel_tracker, epoch, session_key)
    emitted = 0

    for utt_idx, utt_text in enumerate(utterances):
        if _cancel_tracker.is_cancelled(epoch, session_key):
            return {
                "cancelled": True,
                "chunks_emitted": emitted,
                "voice": params["voice"],
                "language": params["language"],
                "sample_rate": SAMPLE_RATE,
                "epoch": epoch,
            }

        if can_cuda_stream:
            for sub in _stream_libra_cuda(tts, utt_text, params, cancel_event, utt_index=utt_idx):
                if _cancel_tracker.is_cancelled(epoch, session_key):
                    return {
                        "cancelled": True,
                        "chunks_emitted": emitted,
                        "voice": params["voice"],
                        "language": params["language"],
                        "sample_rate": SAMPLE_RATE,
                        "epoch": epoch,
                    }
                audio = sub["audio"]
                sr = int(sub.get("sample_rate") or SAMPLE_RATE)
                if audio.size == 0:
                    continue
                emit(
                    {
                        "pcm_base64": pcm16_base64(audio),
                        "sample_rate": sr,
                        "chunk_index": emitted,
                        "sub_chunk_index": int(sub["sub_chunk_index"]),
                        "is_first_sub_chunk": bool(sub["is_first_sub_chunk"]),
                        "is_final_sub_chunk": bool(sub["is_final_sub_chunk"]),
                        "utterance_text": utt_text,
                        "voice": params["voice"],
                        "style": params["style"],
                        "pace": params["pace"],
                        "language": params["language"],
                        "epoch": epoch,
                    }
                )
                emitted += 1
            if _cancel_tracker.is_cancelled(epoch, session_key):
                return {
                    "cancelled": True,
                    "chunks_emitted": emitted,
                    "voice": params["voice"],
                    "language": params["language"],
                    "sample_rate": SAMPLE_RATE,
                    "epoch": epoch,
                }
            continue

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
            iterator = iter(stream_fn(utt_text, **call_kwargs))
            sub_idx = 0
            pending_chunk: tuple[np.ndarray, int] | None = None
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
                    if pending_chunk is not None:
                        prev_audio, prev_sr = pending_chunk
                        emit(
                            {
                                "pcm_base64": pcm16_base64(prev_audio),
                                "sample_rate": int(prev_sr or SAMPLE_RATE),
                                "chunk_index": emitted,
                                "sub_chunk_index": sub_idx,
                                "is_first_sub_chunk": sub_idx == 0,
                                "is_final_sub_chunk": False,
                                "utterance_text": utt_text,
                                "voice": params["voice"],
                                "style": params["style"],
                                "pace": params["pace"],
                                "language": params["language"],
                                "epoch": epoch,
                            }
                        )
                        emitted += 1
                        sub_idx += 1
                    pending_chunk = (audio, int(sr or SAMPLE_RATE))

                if pending_chunk is not None and not _cancel_tracker.is_cancelled(epoch, session_key):
                    last_audio, last_sr = pending_chunk
                    emit(
                        {
                            "pcm_base64": pcm16_base64(last_audio),
                            "sample_rate": last_sr,
                            "chunk_index": emitted,
                            "sub_chunk_index": sub_idx,
                            "is_first_sub_chunk": sub_idx == 0,
                            "is_final_sub_chunk": True,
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
                    "sub_chunk_index": 0,
                    "is_first_sub_chunk": True,
                    "is_final_sub_chunk": True,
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
