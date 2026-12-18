from __future__ import annotations

import numpy as np
import pytest

from agentos.live_voice.vad_eou import (
    PTBRSemanticEOUDetector,
    SileroVADDetector,
    is_echo_of_recent_tts,
)


def _sine_frame(freq_hz: float, amplitude: float, *, n: int = 512, sr: int = 16000) -> bytes:
    t = np.linspace(0.0, n / sr, n, endpoint=False, dtype=np.float32)
    wave = np.sin(2.0 * np.pi * freq_hz * t) * amplitude
    return (np.clip(wave, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def _dc_frame(level: float, *, n: int = 512) -> bytes:
    arr = np.full(n, int(np.clip(level, -1.0, 1.0) * 32767.0), dtype=np.int16)
    return arr.tobytes()


def _band_limited_noise_frame(
    low_hz: float,
    high_hz: float,
    rms_target: float,
    *,
    seed: int = 42,
    n: int = 512,
    sr: int = 16000,
) -> bytes:
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(n).astype(np.float32)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / sr)
    mask = (freqs >= low_hz) & (freqs <= high_hz)
    spec[~mask] = 0.0
    sig = np.fft.irfft(spec, n=n).astype(np.float32)
    cur_rms = float(np.sqrt(np.mean(np.square(sig)))) or 1.0
    sig = sig * (rms_target / cur_rms)
    return (np.clip(sig, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


# ===========================================================================
# 1. SileroVADDetector — Spectral Band 100-3400Hz, Adaptive Frozen Floor, Hangover
# ===========================================================================


def test_spectral_vad_rejects_dc_and_60hz_hum_accepts_male_f0_and_180hz() -> None:
    vad = SileroVADDetector(sample_rate=16000)

    dc = _dc_frame(0.35)
    hum_50 = _sine_frame(50.0, 0.30)
    hum_60 = _sine_frame(60.0, 0.30)
    high_hiss = _sine_frame(6200.0, 0.30)

    assert vad.is_speech(dc) is False
    assert vad.is_speech(hum_50) is False
    assert vad.is_speech(hum_60) is False
    assert vad.is_speech(high_hiss) is False

    # Male fundamental frequency (~115 Hz) and test sine (180 Hz) must be accepted
    male_f0 = _sine_frame(115.0, 0.25)
    tone_180 = _sine_frame(180.0, 14000 / 32768.0)
    assert vad.is_speech(male_f0) is True
    vad.reset()
    assert vad.is_speech(tone_180) is True


def test_spectral_vad_preserves_soft_fricatives_and_consonants() -> None:
    vad = SileroVADDetector(sample_rate=16000)
    # Soft fricative ("s"/"f"/"ch") concentrates energy in 1800-4500 Hz
    fricative = _band_limited_noise_frame(1800.0, 4200.0, rms_target=0.055, seed=7)
    assert vad.is_speech(fricative, is_assistant_speaking=False) is True


def test_spectral_vad_adaptive_noise_floor_freezes_during_tts_playback() -> None:
    vad = SileroVADDetector(sample_rate=16000, initial_noise_floor_rms=0.005)
    initial_floor = vad.noise_floor_rms

    # Stationary background noise causes slow upward adaptation when assistant is silent
    for idx in range(25):
        bg = _band_limited_noise_frame(150.0, 3200.0, rms_target=0.015, seed=idx + 1)
        vad.frame_probability(bg, freeze_floor=False)
    adapted_floor = vad.noise_floor_rms
    assert adapted_floor > initial_floor

    # Silence makes floor descend faster
    silence = np.zeros(512, dtype=np.int16).tobytes()
    for _ in range(5):
        vad.frame_probability(silence, freeze_floor=False)
    after_silence_floor = vad.noise_floor_rms
    assert after_silence_floor < adapted_floor

    # When assistant is speaking (or freeze_floor=True), TTS leakage MUST NOT move noise floor
    frozen_before = vad.noise_floor_rms
    loud_tts_leak = _sine_frame(320.0, 0.28)
    for _ in range(15):
        vad.frame_probability(loud_tts_leak, freeze_floor=True)
        vad.is_speech(loud_tts_leak, is_assistant_speaking=True)
    assert vad.noise_floor_rms == pytest.approx(frozen_before)


def test_spectral_vad_hangover_holds_4_frames_on_brief_mid_sentence_pause() -> None:
    vad = SileroVADDetector(sample_rate=16000, hangover_frames=4)
    voice = _sine_frame(220.0, 0.25)
    silence = np.zeros(512, dtype=np.int16).tobytes()

    assert vad.is_speech(voice) is True
    # 4 silent frames (128 ms) stay active via hangover
    for _ in range(4):
        assert vad.is_speech(silence) is True
    # 5th silent frame drops cleanly
    assert vad.is_speech(silence) is False


def test_spectral_vad_configure_and_reset() -> None:
    vad = SileroVADDetector(sample_rate=16000)
    vad.configure(sensitivity=0.95, ducking_multiplier=3.2)
    assert vad.base_rms_threshold < 0.015
    assert vad.ducking_multiplier == pytest.approx(3.2)

    # Low-level speech passes with high sensitivity
    soft_voice = _sine_frame(240.0, 0.025)
    assert vad.is_speech(soft_voice) is True

    vad.reset()
    assert vad.in_speech is False
    vad.configure(sensitivity=0.05)
    assert vad.base_rms_threshold > 0.035
    assert vad.is_speech(soft_voice) is False


# ===========================================================================
# 2. PTBRSemanticEOUDetector — No Premature Mid-Sentence Cutoff
# ===========================================================================


def test_eou_v2_defaults_fast_only_on_terminal_punct_and_normal_without_punct() -> None:
    eou = PTBRSemanticEOUDetector()
    assert eou.fast_timeout_ms == 450
    assert eou.normal_timeout_ms == 750
    assert eou.hold_timeout_ms >= 1350

    # A breath after an ASR-punctuated clause must not close the turn.
    r_breath = eou.evaluate("Abre a sessão do projeto.", silence_ms=300)
    assert r_breath.is_end_of_utterance is False

    # Complete phrase WITH terminal punctuation closes in fast_timeout_ms (450 ms)
    r_fast = eou.evaluate("Qual a capital da França?", silence_ms=450)
    assert r_fast.is_end_of_utterance is True
    assert r_fast.required_silence_ms == 450

    # Long phrase WITHOUT terminal punctuation MUST NOT cut at 340-600 ms (needs 750 ms!)
    r_mid = eou.evaluate("Eu estava pensando em mudar o layout da tela", silence_ms=500)
    assert r_mid.is_end_of_utterance is False
    assert r_mid.required_silence_ms == 750

    r_done = eou.evaluate("Eu estava pensando em mudar o layout da tela", silence_ms=750)
    assert r_done.is_end_of_utterance is True
    assert r_done.required_silence_ms == 750


@pytest.mark.parametrize(
    "phrase",
    [
        "Eu quero",
        "Preciso",
        "Vou fazer",
        "Tô tentando",
        "Estava falando",
        "Só que",
        "Na verdade eu acho assim",
        "Bom",
        "Olha",
        "Tipo",
        "Né",
        "Aí",
        "Eu preciso de um",
        "Muda a",
        "Vamos olhar",
        "Vou ver",
        "Então.",
        "Mas.",
    ],
)
def test_eou_v2_holds_1350ms_on_expanded_ptbr_continuation_and_pending_verbs(phrase: str) -> None:
    eou = PTBRSemanticEOUDetector()
    res_800 = eou.evaluate(phrase, silence_ms=800)
    assert res_800.is_end_of_utterance is False
    assert res_800.required_silence_ms >= 1350
    assert res_800.detected_hold_marker is not None

    res_done = eou.evaluate(phrase, silence_ms=res_800.required_silence_ms)
    assert res_done.is_end_of_utterance is True


def test_eou_v2_configure_respects_user_end_silence_slider() -> None:
    eou = PTBRSemanticEOUDetector()
    eou.configure(end_silence_ms=1000)
    assert eou.normal_timeout_ms == 1000
    assert eou.fast_timeout_ms >= 350
    assert eou.hold_timeout_ms >= 1300

    # Phrase without punctuation respects 1000 ms slider
    assert eou.evaluate("Quero testar esse ajuste agora", silence_ms=800).is_end_of_utterance is False
    assert eou.evaluate("Quero testar esse ajuste agora", silence_ms=1000).is_end_of_utterance is True


def test_p0_5_eou_configure_preserves_safe_floors_for_frontend_default_600ms() -> None:
    eou = PTBRSemanticEOUDetector()
    # Frontend default end_silence_ms=600 keeps calibrated PT-BR defaults (450/750/1400)
    eou.configure(end_silence_ms=600)
    assert eou.fast_timeout_ms == 450
    assert eou.normal_timeout_ms == 750
    assert eou.hold_timeout_ms == 1400

    # Values >= 400 keep safe floors (fast >= 450, normal >= 650)
    eou.configure(end_silence_ms=500)
    assert eou.fast_timeout_ms >= 450
    assert eou.normal_timeout_ms >= 650
    assert eou.hold_timeout_ms >= 1400

    # Explicit aggressive user value < 400 is still respected
    eou.configure(end_silence_ms=300)
    assert eou.normal_timeout_ms == 300
    assert eou.fast_timeout_ms >= 220


# ===========================================================================
# 3. is_echo_of_recent_tts — Backwards Compatibility, TTL 8s, Short Replies
# ===========================================================================


def test_echo_guard_supports_timestamped_tuples_with_ttl_and_short_reply_protection() -> None:
    now = 100.0
    recent = [
        ("Sim, tudo bem por aqui, posso ajudar agora.", now - 12.0),  # expired (> 8s)
        ("Claro, vou abrir o resumo completo pra você.", now - 2.0),  # fresh
    ]

    # Expired entry (> 8s) is ignored
    assert is_echo_of_recent_tts("tudo bem por aqui", recent, now=now, ttl_seconds=8.0) is False

    # Fresh entry is still caught as echo
    assert (
        is_echo_of_recent_tts(
            "vou abrir o resumo completo pra você",
            recent,
            now=now,
            ttl_seconds=8.0,
        )
        is True
    )

    # Short legitimate replies (<= 2 words) when assistant has been idle > 1.5s are NEVER discarded
    recent_with_short = [("Sim, tudo bem, pode cancelar se quiser.", now - 1.0)]
    for short_reply in ("sim", "não", "tudo bem", "cancelar"):
        assert (
            is_echo_of_recent_tts(
                short_reply,
                recent_with_short,
                now=now,
                assistant_idle_for_s=2.0,
            )
            is False
        )
