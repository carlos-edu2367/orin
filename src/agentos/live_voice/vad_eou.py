from __future__ import annotations

import math
import re
import time
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np
else:
    from ._lazy_numpy import np

PTBR_HOLD_MARKERS_MULTIWORD: tuple[str, ...] = (
    "ou seja",
    "só que",
    "so que",
    "é que",
    "e que",
    "isto é",
    "no entanto",
    "por exemplo",
    "a fim de",
    "para que",
    "pra que",
    "já que",
    "visto que",
    "desde que",
    "a gente",
    "no caso",
)

PTBR_HOLD_MARKERS_SINGLE: frozenset[str] = frozenset(
    {
        # Conjunções e conectivos
        "e",
        "mas",
        "porque",
        "porquê",
        "ou",
        "porém",
        "contudo",
        "entretanto",
        "portanto",
        "aliás",
        "se",
        "quando",
        "enquanto",
        "então",
        "entao",
        # Relativos e interrogativos pendentes
        "que",
        "quais",
        "quem",
        # Preposições e contrações
        "de",
        "do",
        "da",
        "dos",
        "das",
        "para",
        "pra",
        "pro",
        "pros",
        "pras",
        "com",
        "sem",
        "por",
        "em",
        "no",
        "na",
        "nos",
        "nas",
        "ao",
        "aos",
        "à",
        "às",
        # Artigos
        "um",
        "uma",
        "uns",
        "umas",
        "o",
        "a",
        "os",
        "as",
        # Hesitações e marcadores conversacionais PT-BR
        "tipo",
        "né",
        "ne",
        "é",
        "assim",
        "aí",
        "ai",
        "bom",
        "olha",
        "hum",
        "hmm",
        "ahn",
        "uhm",
        "eh",
        # Verbos pendentes / auxiliares sem complemento
        "quero",
        "preciso",
        "vou",
        "estou",
        "tô",
        "to",
        "fazer",
        "ver",
        "olhar",
        "tentando",
        "falando",
        "pensando",
        "querendo",
    }
)

_PTBR_COMPLETE_ENDINGS_EXEMPT: frozenset[str] = frozenset(
    {
        "qual é",
        "qual e",
        "deixar assim",
        "ficar assim",
        "continuar assim",
        "tá assim",
        "ta assim",
        "está assim",
        "esta assim",
    }
)


@dataclass(frozen=True, slots=True)
class EOUAssessment:
    is_end_of_utterance: bool
    required_silence_ms: int
    silence_ms: int
    reason: str
    detected_hold_marker: str | None = None
    confidence: float = 0.9


def _strip_accents_and_punct(text: str) -> str:
    if not text:
        return ""
    norm = unicodedata.normalize("NFD", text.lower())
    without_accents = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")
    cleaned = re.sub(r"[^a-z0-9\s]", " ", without_accents)
    return re.sub(r"\s+", " ", cleaned).strip()


def _char_trigrams(text: str) -> set[str]:
    padded = f"  {text}  "
    if len(padded) < 3:
        return {padded}
    return {padded[i : i + 3] for i in range(len(padded) - 2)}


def compute_lexical_echo_similarity(candidate: str, reference: str) -> float:
    norm_cand = _strip_accents_and_punct(candidate)
    norm_ref = _strip_accents_and_punct(reference)
    if not norm_cand or not norm_ref:
        return 0.0

    # Se a transcrição captada pelo microfone é substring direta do que o TTS acabou de falar
    if len(norm_cand) >= 6 and norm_cand in norm_ref:
        return 0.95

    cand_words = norm_cand.split()
    ref_words = set(norm_ref.split())
    if not cand_words or not ref_words:
        return 0.0

    # Proporção de palavras da transcrição presentes na fala recente do Orin (containment)
    word_containment = sum(1 for w in cand_words if w in ref_words) / len(cand_words)

    # Similaridade de trigramas de caracteres (Dice coefficient)
    tri_c = _char_trigrams(norm_cand)
    tri_r = _char_trigrams(norm_ref)
    dice_trigram = (2.0 * len(tri_c & tri_r)) / max(1, len(tri_c) + len(tri_r))

    return float(max(word_containment * 0.85 + dice_trigram * 0.15, dice_trigram))


def is_echo_of_recent_tts(
    transcript: str,
    recent_tts_texts: Sequence[str | tuple[str, float]],
    threshold: float = 0.65,
    *,
    has_strong_barge_in_energy: bool = False,
    ttl_seconds: float = 8.0,
    now: float | None = None,
    assistant_idle_for_s: float | None = None,
) -> bool:
    """Guarda Anti-Eco Textual:
    Se o microfone captar a própria voz do Orin (similaridade lexical/n-grama >= threshold
    com o que o Orin falou nos últimos segundos sem barge-in acústico forte), descarta como eco.

    Suporta ``Sequence[str]`` (retrocompatível) e ``Sequence[tuple[str, float]]`` com timestamp
    monotônico (expirando após ``ttl_seconds``, padrão 8.0s). Quando ``assistant_idle_for_s > 1.5``,
    respostas curtas legítimas (<= 2 palavras, ex.: "sim", "não", "tudo bem", "cancelar") nunca são
    descartadas como eco.
    """
    if has_strong_barge_in_energy:
        return False
    if not transcript or not transcript.strip() or not recent_tts_texts:
        return False

    if assistant_idle_for_s is not None and float(assistant_idle_for_s) > 1.5:
        norm_words = _strip_accents_and_punct(transcript).split()
        if len(norm_words) <= 2:
            return False

    current_now = time.monotonic() if now is None else float(now)
    clamped_threshold = float(min(max(threshold, 0.1), 0.99))

    for entry in recent_tts_texts:
        if isinstance(entry, tuple) and len(entry) == 2:
            tts_text, ts = entry
            if ttl_seconds > 0.0 and (current_now - float(ts)) > ttl_seconds:
                continue
        else:
            tts_text = entry  # type: ignore[assignment]
        if not tts_text or not isinstance(tts_text, str):
            continue
        sim = compute_lexical_echo_similarity(transcript, tts_text)
        if sim >= clamped_threshold:
            return True
    return False


# Silence that closes a turn whose transcript looks complete (ends in . ? !). ASR punctuation is not
# a reliable completeness signal, so this stays near the ~500 ms server-VAD default of realtime voice APIs.
FAST_TIMEOUT_FLOOR_MS = 450


class PTBRSemanticEOUDetector:
    """Detector semântico de fim de turno (End-of-Utterance) calibrado para Português Brasileiro
    sem cortes prematuros no meio da frase:
    - ``fast_timeout_ms`` (padrão 450 ms): usado SOMENTE quando a frase tem completude clara
      (pontuação terminal ``.``, ``?``, ``!`` ou queda prosódica de pitch) E não termina em
      marcador de hesitação/continuação. O STT põe ponto final em quase todo segmento, então
      esse piso não pode ser agressivo: cada corte falso dispara um turno do agente completo.
    - ``normal_timeout_ms`` (padrão 750 ms): usado quando NÃO há pontuação terminal (pausa no
      meio do pensamento/frase).
    - ``hold_timeout_ms`` (padrão 1350 ms): usado quando termina em marcador explícito de
      continuação/hesitação PT-BR (preposições, conjunções, artigos, pronomes relativos,
      hesitações e verbos pendentes).
    """

    def __init__(
        self,
        *,
        fast_timeout_ms: int = FAST_TIMEOUT_FLOOR_MS,
        normal_timeout_ms: int = 750,
        hold_timeout_ms: int = 1400,
    ) -> None:
        self.fast_timeout_ms = int(fast_timeout_ms)
        self.normal_timeout_ms = int(normal_timeout_ms)
        self.hold_timeout_ms = int(hold_timeout_ms)

    def configure(self, *, end_silence_ms: int | None = None) -> None:
        """Ajusta os timeouts respeitando o slider ``end_silence_ms`` configurado pelo usuário.

        Mantém pisos seguros (``fast_timeout_ms >= 450`` e ``normal_timeout_ms >= 650``) para não
        cortar frases no meio; para o default legado de ``600 ms`` enviado pelo frontend, preserva
        os timeouts calibrados PT-BR (``450 / 750 / 1400 ms``). Valores explicitamente abaixo de
        ``400 ms`` permitem ajuste agressivo voluntário pelo usuário.
        """
        if end_silence_ms is None:
            return
        raw = int(round(float(end_silence_ms)))
        if raw < 400:
            clamped = max(250, raw)
            self.normal_timeout_ms = clamped
            self.fast_timeout_ms = max(220, min(clamped, int(round(clamped * 0.55))))
            self.hold_timeout_ms = max(clamped + 300, int(round(clamped * 1.867)))
            return
        if raw == 600:
            self.fast_timeout_ms = FAST_TIMEOUT_FLOOR_MS
            self.normal_timeout_ms = 750
            self.hold_timeout_ms = 1400
            return
        clamped = max(650, min(3000, raw))
        self.normal_timeout_ms = clamped
        self.fast_timeout_ms = max(FAST_TIMEOUT_FLOOR_MS, min(clamped, int(round(clamped * 0.45))))
        self.hold_timeout_ms = max(1400, clamped + 300, int(round(clamped * 1.867)))

    @staticmethod
    def detect_hold_marker(transcript: str) -> str | None:
        stripped = (transcript or "").strip()
        if not stripped:
            return None

        # Reticências, vírgula ou travessão suspenso no fim da fala
        if stripped.endswith(("...", "…", "—", "--", ",")):
            return "..."

        # Remove pontuação terminal ou leve para inspecionar as palavras finais
        cleaned = re.sub(r"[,:;—\-!?.]+$", "", stripped).strip().lower()
        words = re.findall(r"[a-zA-ZÀ-ÿ0-9]+", cleaned)
        if not words:
            return None

        tail_two = " ".join(words[-2:]) if len(words) >= 2 else ""
        tail_three = " ".join(words[-3:]) if len(words) >= 3 else ""

        if tail_two in _PTBR_COMPLETE_ENDINGS_EXEMPT:
            return None

        for multi in PTBR_HOLD_MARKERS_MULTIWORD:
            if tail_three == multi or tail_two == multi:
                return multi

        last_word = words[-1]
        if last_word in PTBR_HOLD_MARKERS_SINGLE:
            return last_word

        return None

    def evaluate(
        self,
        transcript: str,
        silence_ms: int | float,
        *,
        pitch_slope: float | None = None,
    ) -> EOUAssessment:
        sil = int(round(max(0.0, float(silence_ms))))
        text = (transcript or "").strip()

        if not text:
            return EOUAssessment(
                is_end_of_utterance=False,
                required_silence_ms=self.normal_timeout_ms,
                silence_ms=sil,
                reason="empty_transcript",
                detected_hold_marker=None,
                confidence=0.0,
            )

        hold_marker = self.detect_hold_marker(text)
        if hold_marker is not None:
            is_eou = sil >= self.hold_timeout_ms
            return EOUAssessment(
                is_end_of_utterance=is_eou,
                required_silence_ms=self.hold_timeout_ms,
                silence_ms=sil,
                reason="hold_marker_timeout_reached" if is_eou else "holding_on_ptbr_connector",
                detected_hold_marker=hold_marker,
                confidence=0.88 if is_eou else 0.94,
            )

        has_terminal_punct = text.endswith((".", "?", "!")) and not text.endswith("...")
        has_falling_pitch = pitch_slope is not None and pitch_slope < -5.0

        if has_terminal_punct or has_falling_pitch:
            req = self.fast_timeout_ms
            is_eou = sil >= req
            return EOUAssessment(
                is_end_of_utterance=is_eou,
                required_silence_ms=req,
                silence_ms=sil,
                reason="terminal_punctuation_or_falling_pitch",
                detected_hold_marker=None,
                confidence=0.96,
            )

        # Sem pontuação terminal: usa sempre normal_timeout_ms (750 ms padrão) para não cortar no meio da frase
        req = self.normal_timeout_ms
        is_eou = sil >= req
        return EOUAssessment(
            is_end_of_utterance=is_eou,
            required_silence_ms=req,
            silence_ms=sil,
            reason="clause_complete",
            detected_hold_marker=None,
            confidence=0.85,
        )

    @staticmethod
    def is_echo_of_recent_tts(
        transcript: str,
        recent_tts_texts: Sequence[str | tuple[str, float]],
        threshold: float = 0.65,
        *,
        has_strong_barge_in_energy: bool = False,
        ttl_seconds: float = 8.0,
        now: float | None = None,
        assistant_idle_for_s: float | None = None,
    ) -> bool:
        return is_echo_of_recent_tts(
            transcript,
            recent_tts_texts,
            threshold=threshold,
            has_strong_barge_in_energy=has_strong_barge_in_energy,
            ttl_seconds=ttl_seconds,
            now=now,
            assistant_idle_for_s=assistant_idle_for_s,
        )


def _clamp01(value: float) -> float:
    if value <= 0.0:
        return 0.0
    if value >= 1.0:
        return 1.0
    return float(value)


class SileroVADDetector:
    """Detector de atividade de voz (VAD) espectral para janelas PCM 16 kHz (~32 ms = 512 samples):
    - Banda vocal 100–3.400 Hz (bins 3..109 @ 16 kHz / 512 samples): rejeita DC e hum 50/60 Hz,
      aceita F0 masculino (85–180 Hz) e fricativas/consoantes suaves sem corte rígido.
    - Adaptive Noise Floor (``noise_floor_rms``): desce rápido em silêncio, sobe devagar em ruído
      estacionário e fica CONGELADO durante ``freeze_floor=True`` / ``is_assistant_speaking=True``
      para que vazamento acústico do TTS nunca envenene o piso.
    - Hangover de 4 frames (128 ms) quando já está falando para atravessar pausas respiratórias
      e oclusivas curtas no meio da frase sem cortar o usuário.
    - Suporte a Audio Ducking via ``ducking_multiplier`` durante a fala do assistente.
    """

    VOCAL_BAND_LOW_HZ: float = 100.0
    VOCAL_BAND_HIGH_HZ: float = 3400.0
    MIN_NOISE_FLOOR_RMS: float = 0.001
    MAX_NOISE_FLOOR_RMS: float = 0.08
    FLOOR_DECAY_ALPHA: float = 0.25
    FLOOR_RISE_ALPHA: float = 0.025

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        base_rms_threshold: float = 0.022,
        ducking_multiplier: float = 2.6,
        hangover_frames: int = 1,
        initial_noise_floor_rms: float = 0.004,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.base_rms_threshold = float(base_rms_threshold)
        self.ducking_multiplier = float(ducking_multiplier)
        self.hangover_frames = max(0, int(hangover_frames))
        self._initial_noise_floor_rms = float(
            min(max(initial_noise_floor_rms, self.MIN_NOISE_FLOOR_RMS), self.MAX_NOISE_FLOOR_RMS)
        )
        self._noise_floor_rms: float = self._initial_noise_floor_rms
        self._in_speech: bool = False
        self._hangover_remaining: int = 0
        self._hann_cache: dict[int, Any] = {}

    @property
    def noise_floor_rms(self) -> float:
        return self._noise_floor_rms

    @property
    def in_speech(self) -> bool:
        return self._in_speech

    def reset(self) -> None:
        self._noise_floor_rms = self._initial_noise_floor_rms
        self._in_speech = False
        self._hangover_remaining = 0

    def configure(
        self,
        *,
        sensitivity: float | None = None,
        ducking_multiplier: float | None = None,
    ) -> None:
        """Ajusta sensibilidade (0.0 = menos sensível, 0.5 = padrão, 1.0 = máxima sensibilidade)
        e/ou ``ducking_multiplier`` em tempo real."""
        if sensitivity is not None:
            s = _clamp01(float(sensitivity))
            if s <= 0.5:
                self.base_rms_threshold = 0.042 - (0.042 - 0.022) * (s / 0.5)
            else:
                self.base_rms_threshold = 0.022 - (0.022 - 0.008) * ((s - 0.5) / 0.5)
        if ducking_multiplier is not None:
            self.ducking_multiplier = max(1.0, min(5.0, float(ducking_multiplier)))

    def _to_float32_samples(self, pcm_frame: bytes | np.ndarray) -> np.ndarray | None:
        if isinstance(pcm_frame, (bytes, bytearray, memoryview)):
            raw = bytes(pcm_frame)
            if len(raw) < 2:
                return None
            if len(raw) % 2 == 1:
                raw = raw[:-1]
            return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        arr = np.asarray(pcm_frame)
        if arr.size == 0:
            return None
        if np.issubdtype(arr.dtype, np.integer):
            return arr.astype(np.float32) / 32768.0
        return arr.astype(np.float32)

    def _hann_window(self, n: int) -> np.ndarray:
        win = self._hann_cache.get(n)
        if win is None:
            win = np.hanning(n).astype(np.float32)
            if len(self._hann_cache) >= 8:
                self._hann_cache.clear()
            self._hann_cache[n] = win
        return win

    def _update_noise_floor(self, vocal_rms: float, *, allow_rise: bool) -> None:
        if vocal_rms < self._noise_floor_rms:
            updated = (
                self._noise_floor_rms * (1.0 - self.FLOOR_DECAY_ALPHA)
                + vocal_rms * self.FLOOR_DECAY_ALPHA
            )
            self._noise_floor_rms = max(self.MIN_NOISE_FLOOR_RMS, updated)
        elif allow_rise:
            updated = (
                self._noise_floor_rms * (1.0 - self.FLOOR_RISE_ALPHA)
                + vocal_rms * self.FLOOR_RISE_ALPHA
            )
            self._noise_floor_rms = min(self.MAX_NOISE_FLOOR_RMS, updated)

    def _effective_threshold(self, *, is_assistant_speaking: bool) -> float:
        threshold = self.base_rms_threshold / 0.12
        if is_assistant_speaking:
            threshold = min(0.85, threshold * self.ducking_multiplier)
        return float(threshold)

    def frame_probability(
        self,
        pcm_frame: bytes | np.ndarray,
        *,
        freeze_floor: bool = False,
    ) -> float:
        samples = self._to_float32_samples(pcm_frame)
        if samples is None or samples.size == 0:
            return 0.0

        rms = float(np.sqrt(np.mean(np.square(samples))))
        if rms <= 1e-5:
            if not freeze_floor:
                self._update_noise_floor(0.0, allow_rise=False)
            return 0.0

        n = int(samples.size)
        if n >= 32 and self.sample_rate > 0:
            windowed = samples * self._hann_window(n)
            spec = np.fft.rfft(windowed)
            power = (spec.real * spec.real + spec.imag * spec.imag) + 1e-18
            # Banda vocal 100–3.400 Hz (para 512 samples @ 16 kHz -> bins 3..109)
            low_bin = max(1, int(self.VOCAL_BAND_LOW_HZ * n / self.sample_rate))
            high_bin = min(
                int(power.size) - 1,
                int(math.ceil(self.VOCAL_BAND_HIGH_HZ * n / self.sample_rate)),
            )
            if high_bin < low_bin:
                high_bin = low_bin
            total_power = float(np.sum(power))
            vocal_bins = power[low_bin : high_bin + 1]
            vocal_power = float(np.sum(vocal_bins))
            vocal_band_ratio = _clamp01(vocal_power / max(total_power, 1e-12))

            arith_mean = float(np.mean(vocal_bins))
            geom_mean = float(np.exp(np.mean(np.log(vocal_bins))))
            spectral_flatness = _clamp01(geom_mean / max(arith_mean, 1e-18))
        else:
            vocal_band_ratio = 1.0
            spectral_flatness = 0.1

        vocal_rms = rms * math.sqrt(vocal_band_ratio)
        snr_db = 20.0 * math.log10(max(vocal_rms, 1e-6) / max(self._noise_floor_rms, 1e-4))

        # Peso suave da banda vocal: bloqueia DC (0 Hz) e hum 50/60 Hz (incl. vazamento de lóbulo Hann), preserva fricativas
        band_weight = _clamp01((vocal_band_ratio - 0.16) / 0.24)
        # Penalidade suave para ruído branco plano sem eliminar fricativas suaves
        tonal_score = _clamp01((0.72 - spectral_flatness) / 0.52)
        flatness_weight = 0.42 + 0.58 * tonal_score
        spectral_factor = band_weight * flatness_weight

        snr_gate = _clamp01((snr_db - 1.5) / 8.5)
        raw_energy = _clamp01(vocal_rms / 0.12)
        # Pequeno ganho para consoantes/fricativas suaves com SNR claro acima do piso
        lifted_energy = raw_energy + 0.07 * snr_gate * band_weight * (1.0 - raw_energy)
        prob = _clamp01(lifted_energy * spectral_factor * (0.15 + 0.85 * snr_gate))

        if not freeze_floor:
            base_threshold = self._effective_threshold(is_assistant_speaking=False)
            is_noise_like = prob < base_threshold or spectral_flatness > 0.50
            self._update_noise_floor(vocal_rms, allow_rise=is_noise_like)

        return float(prob)

    def is_speech(
        self,
        pcm_frame: bytes | np.ndarray,
        *,
        is_assistant_speaking: bool = False,
    ) -> bool:
        prob = self.frame_probability(pcm_frame, freeze_floor=is_assistant_speaking)
        threshold = self._effective_threshold(is_assistant_speaking=is_assistant_speaking)
        if prob >= threshold:
            self._in_speech = True
            self._hangover_remaining = self.hangover_frames
            return True

        if self._in_speech and not is_assistant_speaking and self._hangover_remaining > 0:
            self._hangover_remaining -= 1
            return True

        self._in_speech = False
        self._hangover_remaining = 0
        return False


__all__ = [
    "EOUAssessment",
    "PTBR_HOLD_MARKERS_MULTIWORD",
    "PTBR_HOLD_MARKERS_SINGLE",
    "PTBRSemanticEOUDetector",
    "SileroVADDetector",
    "compute_lexical_echo_similarity",
    "is_echo_of_recent_tts",
]
