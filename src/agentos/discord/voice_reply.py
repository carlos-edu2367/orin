"""Bidirectional voice-note synthesis for Discord replies (TTS audio attachment builder)."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
import inspect
import logging
import os
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine

from agentos.i18n.language import normalize_response_language
from agentos.i18n.store import UserLanguageStore
from agentos.live_voice.credentials import (
    OPENAI_DEFAULT_BASE_URL,
    OPENROUTER_DEFAULT_BASE_URL,
)
from agentos.live_voice.engines import (
    OPENAI_TTS_SAMPLE_RATE,
    OPENAI_TTS_VOICES,
    CloudCredential,
    pcm16_to_wav,
    synthesize_local,
    synthesize_openai_speech,
    synthesize_openrouter_speech,
)
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.schema import provider_configurations
from agentos.persistence.provider_secrets import ProviderSecretCipher

from .formatter import strip_residual_speak_tags
from .rest_client import DiscordFileAttachment

_LOGGER = logging.getLogger("agentos.discord.voice_reply")

MAX_VOICE_REPLY_CHARS = 800

_FENCED_CODE_RE = re.compile(r"(```[\s\S]*?```|~~~[\s\S]*?~~~)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_LINK_RE = re.compile(r"!?\[([^\]]+)\]\([^)]+\)")
_BARE_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"(?m)^\s{0,3}#{1,6}\s+")
_MD_QUOTE_OR_BULLET_RE = re.compile(r"(?m)^\s*(?:>+|[-*+]\s+|\d+\.\s+)")
_MD_EMPHASIS_RE = re.compile(r"[*_~]+")
_WHITESPACE_RE = re.compile(r"\s+")


def prepare_tts_text(raw_text: str, *, max_chars: int = MAX_VOICE_REPLY_CHARS) -> str:
    """Strip markdown/code blocks/URLs and cap text cleanly for spoken Discord audio notes."""
    text = strip_residual_speak_tags(str(raw_text or ""))
    text = _FENCED_CODE_RE.sub(" ", text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _BARE_URL_RE.sub("", text)
    text = _MD_HEADING_RE.sub("", text)
    text = _MD_QUOTE_OR_BULLET_RE.sub("", text)
    text = _MD_EMPHASIS_RE.sub("", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    if not text:
        return ""
    limit = max(1, int(max_chars))
    if len(text) <= limit:
        return text
    window = text[:limit]
    # Prefer ending on a sentence boundary when available in the latter half of the window.
    for sep in (". ", "! ", "? "):
        idx = window.rfind(sep)
        if idx >= limit // 2:
            return window[: idx + 1].strip()
    space_idx = window.rfind(" ")
    if space_idx >= limit // 2:
        return window[:space_idx].rstrip(" ,;:") + "…"
    return window.rstrip() + "…"


def _detect_audio_format(audio_bytes: bytes) -> tuple[str, str]:
    if audio_bytes.startswith(b"RIFF") and audio_bytes[8:12] == b"WAVE":
        return "orin-voice-reply.wav", "audio/wav"
    if audio_bytes.startswith(b"OggS"):
        return "orin-voice-reply.ogg", "audio/ogg"
    return "orin-voice-reply.mp3", "audio/mpeg"


def _coerce_tts_result(result: Any) -> DiscordFileAttachment | None:
    if result is None:
        return None
    if isinstance(result, DiscordFileAttachment):
        return result if result.content else None
    if isinstance(result, (bytes, bytearray)):
        raw = bytes(result)
        if not raw:
            return None
        filename, content_type = _detect_audio_format(raw)
        return DiscordFileAttachment(filename=filename, content=raw, content_type=content_type)
    if isinstance(result, tuple):
        if len(result) == 2:
            raw_data, hint = result
            if not isinstance(raw_data, (bytes, bytearray)) or not raw_data:
                return None
            raw = bytes(raw_data)
            hint_str = str(hint or "").strip().lower()
            if hint_str in {"wav", "audio/wav"} or hint_str.endswith(".wav"):
                name = hint if "." in str(hint) else "orin-voice-reply.wav"
                return DiscordFileAttachment(filename=str(name), content=raw, content_type="audio/wav")
            if hint_str in {"ogg", "opus", "audio/ogg"} or hint_str.endswith((".ogg", ".opus")):
                name = hint if "." in str(hint) else "orin-voice-reply.ogg"
                return DiscordFileAttachment(filename=str(name), content=raw, content_type="audio/ogg")
            name = hint if "." in str(hint) else "orin-voice-reply.mp3"
            return DiscordFileAttachment(filename=str(name), content=raw, content_type="audio/mpeg")
        if len(result) == 3:
            raw_data, encoding, sample_rate = result
            if not isinstance(raw_data, (bytes, bytearray)) or not raw_data:
                return None
            raw = bytes(raw_data)
            enc = str(encoding or "").strip().lower()
            if enc in {"pcm", "pcm16"}:
                wav_bytes = pcm16_to_wav(raw, int(sample_rate or OPENAI_TTS_SAMPLE_RATE))
                return DiscordFileAttachment(
                    filename="orin-voice-reply.wav",
                    content=wav_bytes,
                    content_type="audio/wav",
                )
            if enc in {"ogg", "opus"}:
                return DiscordFileAttachment(
                    filename="orin-voice-reply.ogg",
                    content=raw,
                    content_type="audio/ogg",
                )
            if enc == "wav":
                return DiscordFileAttachment(
                    filename="orin-voice-reply.wav",
                    content=raw,
                    content_type="audio/wav",
                )
            return DiscordFileAttachment(
                filename="orin-voice-reply.mp3",
                content=raw,
                content_type="audio/mpeg",
            )
    return None


def _resolve_effective_language(
    engine: Engine | None,
    user_id: str,
    response_language: str | None,
) -> str:
    if response_language is not None and str(response_language).strip():
        return normalize_response_language(response_language)
    if engine is not None and user_id:
        try:
            prefs = UserLanguageStore(engine).get(user_id)
            if prefs.preferred_language and prefs.preferred_language != "auto":
                return prefs.preferred_language
            if prefs.ui_locale:
                return prefs.ui_locale
        except Exception:
            pass
    return "auto"


def _resolve_tts_credentials(engine: Engine | None, user_id: str) -> list[CloudCredential]:
    creds: list[CloudCredential] = []
    seen: set[str] = set()

    if engine is not None and user_id:
        try:
            cipher = ProviderSecretCipher.from_environment(required=False)
            pool = PostgresProviderApiKeyAdapter(engine, cipher=cipher)
            with engine.connect() as conn:
                rows = (
                    conn.execute(
                        select(
                            provider_configurations.c.provider,
                            provider_configurations.c.base_url,
                            provider_configurations.c.enabled,
                            provider_configurations.c.secret_ref,
                        ).where(
                            provider_configurations.c.user_id == user_id,
                            provider_configurations.c.provider.in_(("openai", "openrouter")),
                        )
                    )
                    .mappings()
                    .all()
                )
            by_provider = {str(r["provider"]).strip().lower(): dict(r) for r in rows}
            defaults = {
                "openai": OPENAI_DEFAULT_BASE_URL,
                "openrouter": OPENROUTER_DEFAULT_BASE_URL,
            }
            for prov in ("openai", "openrouter"):
                cfg = by_provider.get(prov)
                if cfg is None or not cfg.get("enabled"):
                    continue
                plaintext = ""
                chosen = pool.next_available_key(user_id, prov)
                if chosen is not None and chosen.plaintext:
                    plaintext = chosen.plaintext.strip()
                elif cfg.get("secret_ref"):
                    try:
                        plaintext = cipher.for_user(user_id).decrypt(str(cfg["secret_ref"])).strip()
                    except Exception:
                        plaintext = ""
                if plaintext:
                    base_url = str(cfg.get("base_url") or "").strip() or defaults[prov]
                    creds.append(CloudCredential(prov, base_url, plaintext))
                    seen.add(prov)
        except Exception:
            _LOGGER.debug("Could not load TTS cloud credentials for user %s", user_id, exc_info=True)

    for prov, env_name, default_url in (
        ("openai", "OPENAI_API_KEY", OPENAI_DEFAULT_BASE_URL),
        ("openrouter", "OPENROUTER_API_KEY", OPENROUTER_DEFAULT_BASE_URL),
    ):
        if prov in seen:
            continue
        env_val = os.getenv(env_name, "").strip()
        if env_val:
            creds.append(CloudCredential(prov, default_url, env_val))
            seen.add(prov)

    return creds


def _synthesize_blocking(
    engine: Engine | None,
    user_id: str,
    spoken_text: str,
    *,
    language: str,
    voice_hint: str | None,
) -> DiscordFileAttachment | None:
    clean_voice = str(voice_hint or "").strip() or None

    # 1. Try configured cloud TTS engines (OpenAI / OpenRouter)
    for cred in _resolve_tts_credentials(engine, user_id):
        try:
            if cred.provider == "openai":
                openai_voice = clean_voice if clean_voice in OPENAI_TTS_VOICES else "coral"
                pcm_bytes = synthesize_openai_speech(
                    cred,
                    spoken_text,
                    voice=openai_voice,
                    language=language,
                )
                wav_bytes = pcm16_to_wav(pcm_bytes, OPENAI_TTS_SAMPLE_RATE)
                return DiscordFileAttachment(
                    filename="orin-voice-reply.wav",
                    content=wav_bytes,
                    content_type="audio/wav",
                )
            if cred.provider == "openrouter":
                model_id = (
                    "openai/gpt-4o-mini-tts"
                    if language.lower().startswith("pt")
                    else "openai/gpt-4o-mini-tts"
                )
                audio_bytes, encoding, sample_rate = synthesize_openrouter_speech(
                    cred,
                    spoken_text,
                    model_id=model_id,
                    voice=clean_voice or "coral",
                    language=language,
                )
                return _coerce_tts_result((audio_bytes, encoding, sample_rate))
        except Exception:
            _LOGGER.debug(
                "Cloud TTS provider %s failed for Discord voice reply (user=%s)",
                cred.provider,
                user_id,
                exc_info=True,
            )

    # 2. Try isolated local TTS engines (kokoro / chatterbox) when installed
    try:
        from agentos.live_voice.local_runtime import local_runtime

        runtime = local_runtime()
        for local_engine in ("kokoro", "chatterbox"):
            if not runtime.is_installed(local_engine):
                continue
            try:
                pcm_bytes, sample_rate = synthesize_local(
                    runtime,
                    local_engine,
                    spoken_text,
                    voice=clean_voice or "",
                    speed=1.0,
                    language=language,
                )
                if pcm_bytes:
                    wav_bytes = pcm16_to_wav(pcm_bytes, sample_rate)
                    return DiscordFileAttachment(
                        filename="orin-voice-reply.wav",
                        content=wav_bytes,
                        content_type="audio/wav",
                    )
            except Exception:
                _LOGGER.debug(
                    "Local TTS engine %s failed for Discord voice reply",
                    local_engine,
                    exc_info=True,
                )
    except Exception:
        _LOGGER.debug("Local TTS runtime unavailable for Discord voice reply", exc_info=True)

    return None


async def synthesize_discord_voice_reply(
    engine: Engine | None,
    user_id: str,
    text: str,
    *,
    response_language: str | None = None,
    voice_hint: str | None = None,
    tts_fn: Callable[..., Any] | None = None,
) -> DiscordFileAttachment | None:
    """Synthesize a concise audio note attachment for a Discord reply, failing gracefully to ``None``."""
    spoken_text = prepare_tts_text(text, max_chars=MAX_VOICE_REPLY_CHARS)
    if not spoken_text:
        return None

    eff_language = await asyncio.to_thread(
        _resolve_effective_language,
        engine,
        user_id,
        response_language,
    )

    if tts_fn is not None:
        try:
            if inspect.iscoroutinefunction(tts_fn):
                raw_result = await tts_fn(
                    spoken_text,
                    language=eff_language,
                    voice=voice_hint,
                )
            else:
                raw_result = await asyncio.to_thread(
                    tts_fn,
                    spoken_text,
                    language=eff_language,
                    voice=voice_hint,
                )
                if inspect.isawaitable(raw_result):
                    raw_result = await raw_result
            return _coerce_tts_result(raw_result)
        except Exception:
            _LOGGER.debug("Injected tts_fn failed for Discord voice reply", exc_info=True)
            return None

    try:
        return await asyncio.to_thread(
            _synthesize_blocking,
            engine,
            user_id,
            spoken_text,
            language=eff_language,
            voice_hint=voice_hint,
        )
    except Exception:
        _LOGGER.debug("Discord voice reply synthesis failed unexpectedly", exc_info=True)
        return None


__all__ = [
    "MAX_VOICE_REPLY_CHARS",
    "prepare_tts_text",
    "synthesize_discord_voice_reply",
]
