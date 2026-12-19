from __future__ import annotations

from agentos.agentic.speak_stream import (
    BoundaryKind,
    PTBRProsodicChunker,
    SpeakStreamParser,
)


def test_gear0_opt_in_emits_short_first_clause_immediately_then_returns_to_gear1() -> None:
    chunker = PTBRProsodicChunker(fast_first_chunk=True)

    # First clause "Opa, alô!" has 8 chars & 2 words (>= GEAR_0_STRONG_MIN_CHARS=7, WORDS=2)
    chunks_step1 = chunker.feed("Opa, alô! T")
    assert len(chunks_step1) == 1
    assert chunks_step1[0].chunk_index == 0
    assert chunks_step1[0].clean_text == "Opa, alô"
    assert chunks_step1[0].tts_text == "Opa, alô!"
    assert chunks_step1[0].boundary_kind == BoundaryKind.EXCLAMATION

    # Next short clause ("Tudo bem! ") has chunk_index == 1 -> MUST follow normal Gear 1/2 (NOT split prematurely)
    chunks_step2 = chunker.feed("udo bem! Como posso te ajudar hoje com o projeto inteiro?")
    # "Tudo bem!" alone (8 chars, 2 words) is NOT emitted as an isolated fragment when chunk_index >= 1
    assert all(c.clean_text != "Tudo bem" for c in chunks_step2)

    flushed = chunker.flush()
    all_chunks = chunks_step1 + chunks_step2 + flushed
    assert len(all_chunks) >= 2
    assert all_chunks[0].clean_text == "Opa, alô"
    assert "Tudo bem" in all_chunks[1].clean_text


def test_gear0_does_not_split_mid_sentence_on_comma() -> None:
    chunker = PTBRProsodicChunker(fast_first_chunk=True)
    # Must NEVER split on comma even when > 16 chars / 3 words; waits for terminal punctuation (. ! ?)
    chunks = chunker.feed("Opa, tô te ouvindo, pode falar o que você precisa agora mesmo.")
    assert chunks == []
    flushed = chunker.flush()
    assert len(flushed) == 1
    assert flushed[0].clean_text == "Opa, tô te ouvindo, pode falar o que você precisa agora mesmo"
    assert flushed[0].boundary_kind == BoundaryKind.PERIOD


def test_gear0_does_not_soft_split_mid_sentence_without_terminal_punctuation() -> None:
    chunker = PTBRProsodicChunker(fast_first_chunk=True)
    text = (
        "Eu estou aqui ouvindo cada detalhe da sua pergunta sobre arquitetura "
        "para responder de um jeito claro e direto "
    )
    # No terminal punctuation (. ! ?) yet -> must NOT cut mid-sentence
    chunks = chunker.feed(text)
    assert chunks == []
    # Once terminal punctuation arrives and next sentence starts, emits the complete first sentence
    chunks_after = chunker.feed("sem cortes. Agora sim segunda frase.")
    assert len(chunks_after) == 1
    assert chunks_after[0].boundary_kind == BoundaryKind.PERIOD
    assert chunks_after[0].tts_text.endswith(".")
    assert "claro e direto sem cortes." in chunks_after[0].tts_text
    flushed = chunker.flush()
    assert len(flushed) == 1
    assert flushed[0].tts_text == "Agora sim segunda frase."


def test_default_chunker_keeps_original_gear1_behavior_when_fast_first_chunk_is_false() -> None:
    chunker = PTBRProsodicChunker()
    assert chunker.fast_first_chunk is False
    # Without opt-in, "Opa, alô! Tudo bem?" stays cohesive in one chunk
    c_feed = chunker.feed("Opa, alô! Tudo bem?")
    c_flush = chunker.flush()
    all_chunks = c_feed + c_flush
    assert len(all_chunks) == 1
    assert all_chunks[0].clean_text == "Opa, alô! Tudo bem"


def test_speak_stream_parser_fast_first_chunk_uses_24_char_auto_fallback_and_preserves_libra_tags() -> None:
    parser = SpeakStreamParser(
        live_voice_enabled=True,
        preserve_libra_tags=True,
        fast_first_chunk=True,
    )
    assert parser.FAST_REALTIME_FALLBACK_CHAR_THRESHOLD == 24

    # 30 chars plain text without <speak> activates auto-fallback at >= 24 chars and emits Gear-0 chunk
    res = parser.feed("Opa, alô! <laugh> Tô te ouvindo sim, pode mandar!")
    assert res.speak_opened is True
    assert res.used_zero_speak_fallback is True
    assert len(res.chunks) >= 1
    assert res.chunks[0].clean_text == "Opa, alô"

    fin = parser.finish(live_voice_enabled=True)
    all_tts = " ".join(c.tts_text for c in (res.chunks + fin.chunks))
    assert "<laugh>" in all_tts
