from __future__ import annotations

import base64
import threading
import time
from typing import Any

import numpy as np
import pytest

from agentos.live_voice.hardware_governor import (
    GPUDeviceInfo,
    VoiceHardwareGovernor,
)
from agentos.live_voice.workers import cohere_worker


def _pcm_b64_from_float(samples: np.ndarray) -> str:
    clipped = np.clip(samples, -1.0, 1.0)
    int16 = (clipped * 32767.0).astype("<i2")
    return base64.b64encode(int16.tobytes()).decode("ascii")


def _sine(freq_hz: float, duration_sec: float, amplitude: float = 0.15, sr: int = 16000) -> np.ndarray:
    t = np.linspace(0.0, duration_sec, int(round(duration_sec * sr)), endpoint=False, dtype=np.float32)
    return (amplitude * np.sin(2.0 * np.pi * freq_hz * t)).astype(np.float32)


def test_resolve_onnx_threads_default_and_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ORIN_COHERE_ONNX_THREADS", raising=False)
    for cores, expected in ((2, 2), (4, 2), (6, 3), (8, 4), (12, 4), (16, 4)):
        monkeypatch.setattr(cohere_worker.os, "cpu_count", lambda c=cores: c)
        assert cohere_worker.resolve_onnx_threads() == expected

    monkeypatch.setenv("ORIN_COHERE_ONNX_THREADS", "6")
    assert cohere_worker.resolve_onnx_threads() == 6

    monkeypatch.setenv("ORIN_COHERE_ONNX_THREADS", "invalid")
    monkeypatch.setattr(cohere_worker.os, "cpu_count", lambda: 12)
    assert cohere_worker.resolve_onnx_threads() == 4


def test_silence_gate_rejects_silence_dc_hum_ultrasonic_and_short_clicks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    encoder_called = False

    class _SentinelEngine:
        device = "cpu"
        backend = "onnx"
        repo_id = "fake/cohere"

        def transcribe_chunk(self, *_args: Any, **_kwargs: Any) -> tuple[str, bool]:
            nonlocal encoder_called
            encoder_called = True
            return "ALUCINACAO", False

    monkeypatch.setattr(cohere_worker, "_get_engine", lambda: _SentinelEngine())
    monkeypatch.setattr(cohere_worker, "_cancel_tracker", cohere_worker.CancelTracker())

    cases = [
        ("zeros", np.zeros(16000 * 2, dtype=np.float32)),
        ("dc_offset", np.full(16000 * 2, 500.0 / 32768.0, dtype=np.float32)),
        ("hum_60hz", _sine(60.0, 2.0, amplitude=0.2)),
        ("ultrasonic_5khz", _sine(5000.0, 2.0, amplitude=0.2)),
        ("too_quiet", _sine(300.0, 2.0, amplitude=0.002)),  # ~ -57 dBFS < -42 dBFS
        (
            "short_click_60ms",
            np.concatenate([np.zeros(8000, dtype=np.float32), _sine(440.0, 0.06, amplitude=0.3), np.zeros(8000, dtype=np.float32)]),
        ),
    ]

    for label, wav in cases:
        t0 = time.perf_counter()
        res = cohere_worker.transcribe({"pcm_base64": _pcm_b64_from_float(wav), "language": "pt"})
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert res["text"] == "", label
        assert res["filtered_silence"] is True, label
        assert res["chunks"] == 0, label
        assert encoder_called is False, label
        assert elapsed_ms < 50.0, f"{label} took {elapsed_ms:.2f}ms"


def test_silence_gate_accepts_vocal_sine_and_trims_edges_with_120ms_padding() -> None:
    sr = 16000
    leading = np.zeros(sr, dtype=np.float32)  # 1.0s silence
    speech = _sine(220.0, 0.6, amplitude=0.12, sr=sr)  # 0.6s speech
    trailing = np.zeros(sr, dtype=np.float32)  # 1.0s silence
    full = np.concatenate([leading, speech, trailing])

    trimmed, has_speech, stats = cohere_worker.detect_and_trim_vocal_silence(full, sample_rate=sr)
    assert has_speech is True
    assert stats["active_ms"] >= 540.0
    assert stats["peak_vocal_db"] > -30.0
    # Original is 2.6s (41600 samples); trimmed should be ~0.6s + 0.06s + 0.06s = ~0.72s (~11520 samples).
    assert 10500 <= trimmed.size <= 13000
    assert stats["trimmed_leading_ms"] >= 800.0
    assert stats["trimmed_trailing_ms"] >= 800.0


def test_compute_dynamic_max_new_tokens_and_applied_inside_onnx_engine() -> None:
    assert cohere_worker.compute_dynamic_max_new_tokens(448, 0.5) == 24
    assert cohere_worker.compute_dynamic_max_new_tokens(448, 2.0) == 40
    assert cohere_worker.compute_dynamic_max_new_tokens(448, 10.0) == 152
    assert cohere_worker.compute_dynamic_max_new_tokens(30, 10.0) == 30

    # Verify _OnnxCohereEngine.transcribe_chunk enforces dynamic cap internally.
    class _Meta:
        def __init__(self, name: str, shape: list[Any], typ: str = "tensor(float)") -> None:
            self.name = name
            self.shape = shape
            self.type = typ

    class _FakeEncoder:
        def get_inputs(self) -> list[_Meta]:
            return [_Meta("input_features", [1, "t", 128]), _Meta("attention_mask", [1, "t"], "tensor(bool)")]

        def get_outputs(self) -> list[_Meta]:
            return [_Meta("last_hidden_state", [1, 4, 8]), _Meta("attention_mask", [1, 4], "tensor(bool)")]

        def run(self, _out: list[str], _feeds: dict[str, Any]) -> list[np.ndarray]:
            return [np.zeros((1, 4, 8), dtype=np.float32), np.ones((1, 4), dtype=bool)]

    class _FakeCacheInit:
        def get_inputs(self) -> list[_Meta]:
            return [_Meta("encoder_outputs.last_hidden_state", [1, 4, 8])]

        def get_outputs(self) -> list[_Meta]:
            return [_Meta("cross_key_values.0.key", [1, 2, 4, 4])]

        def run(self, _out: list[str], _feeds: dict[str, Any]) -> list[np.ndarray]:
            return [np.zeros((1, 2, 4, 4), dtype=np.float32)]

    steps_run = 0

    class _EndlessDecoder:
        def get_inputs(self) -> list[_Meta]:
            return [
                _Meta("input_ids", [1, "s"], "tensor(int64)"),
                _Meta("position_ids", [1, "s"], "tensor(int64)"),
                _Meta("cross_bias", [1, 1, 1, 4]),
                _Meta("past_key_values.0.key", [1, 2, "p", 4]),
                _Meta("cross_key_values.0.key", [1, 2, 4, 4]),
            ]

        def get_outputs(self) -> list[_Meta]:
            return [_Meta("logits", [1, "s", 1000]), _Meta("present.0.key", [1, 2, "t", 4])]

        def run(self, _out: list[str], feeds: dict[str, Any]) -> list[np.ndarray]:
            nonlocal steps_run
            steps_run += 1
            seq_len = feeds["input_ids"].shape[1]
            past_len = feeds["past_key_values.0.key"].shape[2]
            logits = np.zeros((1, seq_len, 1000), dtype=np.float32)
            # Emit distinct non-EOS tokens so only the dynamic cap stops generation.
            logits[0, -1, 10 + (steps_run % 900)] = 10.0
            return [logits, np.zeros((1, 2, past_len + seq_len, 4), dtype=np.float32)]

    engine = cohere_worker._OnnxCohereEngine.__new__(cohere_worker._OnnxCohereEngine)
    engine.sample_rate = 16000
    engine.fft_size = 512
    engine.window_size = 400
    engine.hop_size = 160
    engine.feature_bins = 128
    engine.preemphasis = 0.97
    engine.dither = 0.0
    engine.log_zero_guard = float(2.0**-24)
    engine.max_length = 448
    engine.window = None
    engine.mel_basis = None
    engine.prompts = {"pt": {"clean": [1, 2, 3]}}
    engine.eos_token_id = 2
    engine.encoder = _FakeEncoder()
    engine.cache_init = _FakeCacheInit()
    engine.decoder = _EndlessDecoder()
    engine.tokenizer = type("_Tok", (), {"decode": lambda self, ids, **_k: f"len:{len(ids)}"})()

    # 1.0s audio -> dynamic cap = max(24, int(14) + 12) = 26 << 448!
    text, cancelled = engine.transcribe_chunk(_sine(220.0, 1.0), language="pt", mode="clean", max_new_tokens=448)
    assert cancelled is False
    assert steps_run == 26
    assert text == "len:26"


def test_detect_repetition_loop_stops_merged_and_single_token_decoders() -> None:
    assert cohere_worker.detect_repetition_loop([10, 5, 5, 5, 5, 5]) == 0
    assert cohere_worker.detect_repetition_loop([10, 5, 5, 5, 5, 5, 5]) == 5
    assert cohere_worker.detect_repetition_loop([1, 7, 8, 7, 8, 7, 8, 7, 8]) == 6
    assert cohere_worker.detect_repetition_loop([1, 7, 8, 9, 7, 8, 9, 7, 8, 9, 7, 8, 9]) == 9
    assert cohere_worker.detect_repetition_loop([3, 4, 5, 6] * 4) == 12

    class _Meta:
        def __init__(self, name: str, shape: list[Any], typ: str = "tensor(float)") -> None:
            self.name = name
            self.shape = shape
            self.type = typ

    def _run_sequence(token_stream: list[int], *, merged: bool) -> tuple[list[int], int]:
        step_counter = {"n": 0}

        class _LoopDecoder:
            def get_inputs(self) -> list[_Meta]:
                base = [
                    _Meta("input_ids", [1, "s"], "tensor(int64)"),
                    _Meta("cross_bias", [1, 1, 1, 4]),
                    _Meta("past_key_values.0.key", [1, 2, "p", 4]),
                    _Meta("cross_key_values.0.key", [1, 2, 4, 4]),
                ]
                if merged:
                    base.append(_Meta("position_ids", [1, "s"], "tensor(int64)"))
                else:
                    base.append(_Meta("position", [1], "tensor(int64)"))
                return base

            def get_outputs(self) -> list[_Meta]:
                return [_Meta("logits", [1, "s", 64]), _Meta("present.0.key", [1, 2, "t", 4])]

            def run(self, _out: list[str], feeds: dict[str, Any]) -> list[np.ndarray]:
                idx = step_counter["n"]
                step_counter["n"] += 1
                seq_len = feeds["input_ids"].shape[1]
                past_len = feeds["past_key_values.0.key"].shape[2]
                logits = np.zeros((1, seq_len, 64), dtype=np.float32)
                if merged:
                    tok = token_stream[min(idx, len(token_stream) - 1)]
                else:
                    # Single-token decoder feeds 2 prompt tokens first; logits from prompt[-1] pick token 0.
                    gen_idx = max(0, idx - 1)
                    tok = token_stream[min(gen_idx, len(token_stream) - 1)]
                logits[0, -1, tok] = 10.0
                return [logits, np.zeros((1, 2, past_len + seq_len, 4), dtype=np.float32)]

        cache = {"cross_key_values.0.key": np.zeros((1, 2, 4, 4), dtype=np.float32)}
        enc_mask = np.ones((1, 4), dtype=bool)
        if merged:
            gen, cancelled = cohere_worker._decode_merged(
                _LoopDecoder(), cache, enc_mask, [1, 2], eos_token_id=0, max_new_tokens=60
            )
        else:
            gen, cancelled = cohere_worker._decode_single_token(
                _LoopDecoder(), cache, enc_mask, [1, 2], eos_token_id=0, max_new_tokens=60
            )
        assert cancelled is False
        return gen, step_counter["n"]

    # Single token repeated 6x -> stops immediately at 7 tokens generated and trims to [11, 9]
    gen_single, steps_single = _run_sequence([11, 9, 9, 9, 9, 9, 9, 9, 9], merged=True)
    assert gen_single == [11, 9]
    assert steps_single == 7

    # 2-token pattern repeated 4x -> stops immediately and trims to [12, 7, 8]
    gen_ngram, steps_ngram = _run_sequence([12, 7, 8, 7, 8, 7, 8, 7, 8, 7, 8], merged=False)
    assert gen_ngram == [12, 7, 8]
    assert steps_ngram < 15


def test_onnx_prompt_auto_respects_default_language_instead_of_english_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = cohere_worker._OnnxCohereEngine.__new__(cohere_worker._OnnxCohereEngine)
    # Bundle without an "auto" key: previously fell back silently to "en"!
    engine.prompts = {
        "en": {"clean": [10, 62]},
        "pt": {"clean": [10, 149]},
        "es": {"clean": [10, 88]},
    }
    assert engine._build_prompt_ids(language=None, mode="clean", default_language="pt") == [10, 149]
    assert engine._build_prompt_ids(language=None, mode="clean", default_language="es-MX") == [10, 88]

    # When request passes >= 4.0s audio with language="auto" and default_language="pt", default_language is forwarded.
    captured: list[dict[str, Any]] = []

    class _CapturingEngine:
        device = "cpu"
        backend = "onnx"
        repo_id = "fake/cohere"

        def transcribe_chunk(
            self,
            _chunk: np.ndarray,
            *,
            language: str | None,
            mode: str,
            max_new_tokens: int,
            return_timestamps: bool = False,
            epoch: int | None = None,
            default_language: str = "pt",
        ) -> tuple[str, bool]:
            captured.append({"language": language, "default_language": default_language, "mode": mode})
            return "ok", False

    monkeypatch.setattr(cohere_worker, "_get_engine", lambda: _CapturingEngine())
    monkeypatch.setattr(cohere_worker, "_cancel_tracker", cohere_worker.CancelTracker())
    res = cohere_worker.transcribe(
        {
            "pcm_base64": _pcm_b64_from_float(_sine(220.0, 5.0)),
            "language": "auto",
            "default_language": "pt-BR",
        }
    )
    assert res["text"] == "ok"
    assert captured[-1]["language"] is None
    assert captured[-1]["default_language"] == "pt-BR"


def test_onnx_decoder_cooperative_cancel_via_cancel_event_mid_generation() -> None:
    class _Meta:
        def __init__(self, name: str, shape: list[Any], typ: str = "tensor(float)") -> None:
            self.name = name
            self.shape = shape
            self.type = typ

    cancel_ev = threading.Event()
    calls = 0

    class _SlowDecoder:
        def get_inputs(self) -> list[_Meta]:
            return [
                _Meta("input_ids", [1, "s"], "tensor(int64)"),
                _Meta("position_ids", [1, "s"], "tensor(int64)"),
                _Meta("cross_bias", [1, 1, 1, 4]),
                _Meta("past_key_values.0.key", [1, 2, "p", 4]),
                _Meta("cross_key_values.0.key", [1, 2, 4, 4]),
            ]

        def get_outputs(self) -> list[_Meta]:
            return [_Meta("logits", [1, "s", 32]), _Meta("present.0.key", [1, 2, "t", 4])]

        def run(self, _out: list[str], feeds: dict[str, Any]) -> list[np.ndarray]:
            nonlocal calls
            calls += 1
            if calls == 2:
                cancel_ev.set()
            seq_len = feeds["input_ids"].shape[1]
            past_len = feeds["past_key_values.0.key"].shape[2]
            logits = np.zeros((1, seq_len, 32), dtype=np.float32)
            logits[0, -1, 5 + calls] = 10.0
            return [logits, np.zeros((1, 2, past_len + seq_len, 4), dtype=np.float32)]

    cache = {"cross_key_values.0.key": np.zeros((1, 2, 4, 4), dtype=np.float32)}
    gen, cancelled = cohere_worker._decode_merged(
        _SlowDecoder(),
        cache,
        np.ones((1, 4), dtype=bool),
        [1, 2],
        eos_token_id=0,
        max_new_tokens=40,
        cancel_event=cancel_ev,
    )
    assert cancelled is True
    assert calls == 2
    assert len(gen) == 2


def test_load_runs_engine_warmup_once(monkeypatch: pytest.MonkeyPatch) -> None:
    warmups = 0

    class _WarmupEngine:
        device = "cpu"
        backend = "onnx"
        repo_id = "fake/cohere"
        _warmed_up = False

        def warmup(self) -> None:
            nonlocal warmups
            warmups += 1
            self._warmed_up = True

    inst = _WarmupEngine()
    monkeypatch.setattr(cohere_worker, "_get_engine", lambda: inst)
    cohere_worker.load({})
    cohere_worker.load({})
    assert warmups == 1


def test_hardware_governor_recommend_local_stack_three_tiers_and_legacy_compat() -> None:
    gov = VoiceHardwareGovernor(
        probe_fn=lambda: GPUDeviceInfo(
            has_cuda=True,
            device_name="NVIDIA GeForce RTX 4060",
            total_vram_gb=8.0,
            free_vram_gb=6.5,
            cpu_cores=12,
            ram_gb=32.0,
        )
    )

    # Legacy recommend() stays 100% backwards-compatible.
    legacy = gov.recommend()
    assert legacy.preset == "local_high_naturalness"
    assert legacy.primary_tts_model == "chatterbox-pt-br"

    # Tier 1: free_vram >= 4.2 GB -> full CUDA (or hybrid when prefer_hybrid_stt_cpu=True)
    full_cuda = gov.recommend_local_stack(
        GPUDeviceInfo(has_cuda=True, device_name="RTX 4060", total_vram_gb=8.0, free_vram_gb=5.0)
    )
    assert full_cuda.cohere_stt_backend == "cuda"
    assert full_cuda.libra_tts_backend == "cuda"
    assert full_cuda.mode == "full_cuda"
    assert full_cuda.fallback_applied is False

    hybrid_opt = gov.recommend_local_stack(
        GPUDeviceInfo(has_cuda=True, device_name="RTX 4060", total_vram_gb=8.0, free_vram_gb=5.0),
        prefer_hybrid_stt_cpu=True,
    )
    assert hybrid_opt.backends == {"cohere_stt": "onnx", "libra_tts": "cuda"}
    assert hybrid_opt.mode == "hybrid_stt_cpu_tts_cuda"

    # Tier 2: 2.2 <= free_vram < 4.2 GB -> hybrid Cohere ONNX CPU + Libra CUDA GPU
    mid_vram = gov.recommend_local_stack(
        GPUDeviceInfo(has_cuda=True, device_name="RTX 4060", total_vram_gb=8.0, free_vram_gb=3.1)
    )
    assert mid_vram.cohere_stt_backend == "onnx"
    assert mid_vram.libra_tts_backend == "cuda"
    assert mid_vram.mode == "hybrid_stt_cpu_tts_cuda"
    assert mid_vram.fallback_applied is True

    # Tier 3: free_vram < 2.2 GB -> ONNX + ONNX
    low_vram = gov.recommend_local_stack(
        GPUDeviceInfo(has_cuda=True, device_name="RTX 4060", total_vram_gb=8.0, free_vram_gb=1.9)
    )
    assert low_vram.backends == {"cohere_stt": "onnx", "libra_tts": "onnx"}
    assert low_vram.mode == "cpu_onnx_fallback"
    assert low_vram.fallback_applied is True

    # Apple Silicon & CPU-only
    mac_rec = gov.recommend_local_stack(GPUDeviceInfo(has_cuda=False), is_apple_silicon=True)
    assert mac_rec.backends == {"cohere_stt": "onnx", "libra_tts": "mlx"}
    cpu_rec = gov.recommend_local_stack(GPUDeviceInfo(has_cuda=False), is_apple_silicon=False)
    assert cpu_rec.backends == {"cohere_stt": "onnx", "libra_tts": "onnx"}

    # After CUDA OOM recovery -> forced CPU ONNX fallback
    gov.recover_from_oom("libra_tts")
    post_oom = gov.recommend_local_stack(
        GPUDeviceInfo(has_cuda=True, device_name="RTX 4060", total_vram_gb=8.0, free_vram_gb=6.0)
    )
    assert post_oom.backends == {"cohere_stt": "onnx", "libra_tts": "onnx"}
    assert post_oom.fallback_applied is True
