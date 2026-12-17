from __future__ import annotations

import base64
import json
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from agentos.live_voice import local_runtime as runtime_module
from agentos.live_voice.engines import (
    VoiceEngineError,
    synthesize_libra_local,
    synthesize_libra_local_stream,
    transcribe_cohere_local,
)
from agentos.live_voice.local_runtime import (
    DEFAULT_STACK_ENGINES,
    ENGINE_SPECS,
    LIBRA_DEFAULT_VOICE,
    LIBRA_PACES,
    LIBRA_STYLES,
    LIBRA_TTS_REPO_URL,
    LIBRA_VOICES,
    PYTORCH_CUDA_INDEX,
    LocalEngineError,
    LocalEngineRuntime,
    WorkerProcess,
)
from agentos.live_voice.session import LiveVoiceSession, register_live_voice_routes
from agentos.live_voice.text_normalizer import detect_text_language, normalize_for_tts
from agentos.live_voice.workers import cohere_worker, libra_worker
from agentos.live_voice.workers._protocol import CancelTracker, pcm16_base64

STREAM_AND_CANCEL_WORKER = '''
import time
from _protocol import CancelTracker, pcm16_base64, serve

tracker = CancelTracker()

def load(_req):
    return {"device": "cpu", "backend": "onnx"}

def synthesize(req):
    return {
        "pcm_base64": pcm16_base64([0.1] * 2400),
        "sample_rate": 24000,
        "echo": req,
    }

def synthesize_stream(req, emit):
    epoch = req.get("epoch")
    session_key = str(req.get("session_key") or "default")
    count = int(req.get("chunks") or 6)
    delay = float(req.get("delay") or 0.05)
    emitted = 0
    for idx in range(count):
        if tracker.is_cancelled(epoch, session_key):
            return {"cancelled": True, "chunks_emitted": emitted, "epoch": epoch, "session_key": session_key}
        emit({
            "pcm_base64": pcm16_base64([0.1] * 480),
            "sample_rate": 24000,
            "chunk_index": idx,
            "epoch": epoch,
            "session_key": session_key,
        })
        emitted += 1
        time.sleep(delay)
    return {"cancelled": False, "chunks_emitted": emitted, "epoch": epoch, "session_key": session_key}

def transcribe(req):
    return {"text": f"echo:{req.get('mode')}:{req.get('language')}", "device": "cpu", "backend": "onnx"}

def transcribe_partial(req):
    return {"text": "parcial ao vivo", "device": "cpu", "backend": "onnx"}

serve(
    {"load": load, "synthesize": synthesize, "transcribe": transcribe, "transcribe_partial": transcribe_partial},
    stream_handlers={"synthesize_stream": synthesize_stream},
    cancel_hook=tracker.cancel,
)
'''


@pytest.fixture()
def mock_workers_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    workers = tmp_path / "workers"
    workers.mkdir()
    shutil.copy(runtime_module.WORKERS_DIR / "_protocol.py", workers / "_protocol.py")
    for spec in ENGINE_SPECS.values():
        (workers / spec.worker).write_text(STREAM_AND_CANCEL_WORKER, encoding="utf-8")
    monkeypatch.setattr(runtime_module, "WORKERS_DIR", workers)
    return workers


def _make_installed_runtime(
    root: Path,
    *engines: str,
    has_cuda: bool = False,
    is_apple_silicon: bool = False,
) -> LocalEngineRuntime:
    runtime = LocalEngineRuntime(
        root=root,
        gpu_probe=lambda: has_cuda,
        apple_silicon_probe=lambda: is_apple_silicon,
    )
    runtime.python_path = lambda _eng: Path(sys.executable)  # type: ignore[method-assign]
    for eng in engines:
        resolved = runtime.resolve_engine_backend(eng)
        runtime.engine_dir(eng).mkdir(parents=True, exist_ok=True)
        (runtime.engine_dir(eng) / "installed.json").write_text(
            json.dumps({"device": "cuda" if has_cuda else "cpu", "backend_kind": resolved.backend_kind}),
            encoding="utf-8",
        )
    return runtime


# ===========================================================================
# 1. Hardware Backend Selection (CUDA vs MLX vs ONNX)
# ===========================================================================


def test_engine_spec_hardware_selection_for_cohere_and_libra() -> None:
    cohere_spec = ENGINE_SPECS["cohere_stt"]
    libra_spec = ENGINE_SPECS["libra_tts"]

    # CUDA (NVIDIA GPU)
    cohere_cuda = cohere_spec.resolve_for_hardware(has_cuda=True, is_apple_silicon=False)
    assert cohere_cuda.backend_kind == "cuda"
    assert cohere_cuda.torch_cuda_index is True
    assert any("transformers[torch,audio]" in p for p in cohere_cuda.packages)
    assert "CUDA" in cohere_cuda.size_hint

    libra_cuda = libra_spec.resolve_for_hardware(has_cuda=True, is_apple_silicon=False)
    assert libra_cuda.backend_kind == "cuda"
    assert libra_cuda.torch_cuda_index is True
    assert "torch" in libra_cuda.packages
    assert any("libra-tts[cuda]" in p for p in libra_cuda.packages)
    assert "CUDA" in libra_cuda.size_hint

    # Apple Silicon (Darwin arm64, no CUDA)
    cohere_mac = cohere_spec.resolve_for_hardware(has_cuda=False, is_apple_silicon=True)
    assert cohere_mac.backend_kind == "onnx"
    assert cohere_mac.torch_cuda_index is False
    assert any("onnxruntime" in p for p in cohere_mac.packages)
    assert not any("torch" in p for p in cohere_mac.packages)

    libra_mlx = libra_spec.resolve_for_hardware(has_cuda=False, is_apple_silicon=True)
    assert libra_mlx.backend_kind == "mlx"
    assert libra_mlx.torch_cuda_index is False
    assert any("libra-tts @" in p for p in libra_mlx.packages)
    assert not any("[cuda]" in p or "[onnx]" in p for p in libra_mlx.packages)
    assert "MLX" in libra_mlx.size_hint

    # CPU-only (Windows/Linux without NVIDIA GPU)
    cohere_cpu = cohere_spec.resolve_for_hardware(has_cuda=False, is_apple_silicon=False)
    assert cohere_cpu.backend_kind == "onnx"
    assert cohere_cpu.torch_cuda_index is False
    assert any("onnxruntime" in p for p in cohere_cpu.packages)
    assert any("tokenizers" in p for p in cohere_cpu.packages)
    assert "ONNX" in cohere_cpu.size_hint

    libra_cpu = libra_spec.resolve_for_hardware(has_cuda=False, is_apple_silicon=False)
    assert libra_cpu.backend_kind == "onnx"
    assert libra_cpu.torch_cuda_index is False
    assert any("libra-tts[onnx]" in p for p in libra_cpu.packages)
    assert "ONNX" in libra_cpu.size_hint

    assert PYTORCH_CUDA_INDEX == "https://download.pytorch.org/whl/cu126"


# ===========================================================================
# 2. WorkerProcess.request_stream & non-blocking cancel(epoch) via subprocess
# ===========================================================================


def test_worker_process_request_stream_and_cooperative_cancel(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    worker = WorkerProcess(
        [sys.executable, str(mock_workers_dir / "libra_worker.py")],
        log_path=tmp_path / "worker.log",
    )
    try:
        # Full stream without cancellation yields all 4 chunks.
        chunks = list(
            worker.request_stream(
                {"op": "synthesize_stream", "text": "a b c d", "chunks": 4, "delay": 0.01, "epoch": 1},
                timeout=15.0,
            )
        )
        assert len(chunks) == 4
        assert [c["chunk_index"] for c in chunks] == [0, 1, 2, 3]

        # Mid-stream cooperative cancel via separate thread (must NOT block on _request_lock).
        received: list[dict[str, Any]] = []
        cancel_sent = threading.Event()

        def trigger_cancel() -> None:
            # Wait briefly so chunk 0 arrives, then cancel epoch 2 while stream is running.
            time.sleep(0.08)
            ok = worker.cancel(2)
            assert ok is True
            cancel_sent.set()

        canceller = threading.Thread(target=trigger_cancel, daemon=True)
        canceller.start()

        for ch in worker.request_stream(
            {"op": "synthesize_stream", "text": "long stream", "chunks": 20, "delay": 0.06, "epoch": 2},
            timeout=15.0,
        ):
            received.append(ch)

        canceller.join(timeout=5.0)
        assert cancel_sent.is_set()
        assert 1 <= len(received) < 20

        # Worker stays warm and serves epoch 3 normally after epoch 2 cancellation.
        next_chunks = list(
            worker.request_stream(
                {"op": "synthesize_stream", "text": "after cancel", "chunks": 2, "delay": 0.01, "epoch": 3},
                timeout=15.0,
            )
        )
        assert len(next_chunks) == 2
    finally:
        worker.stop()


# ===========================================================================
# 3. cohere_worker.py (Language heuristic, Pure-NumPy Mel, Chunking, Modes)
# ===========================================================================


def test_cohere_language_heuristic_short_vs_long_audio() -> None:
    # < 4.0s with auto -> fallback_language
    assert cohere_worker.resolve_cohere_language("auto", 1.5, fallback_language="pt") == "pt"
    assert cohere_worker.resolve_cohere_language("", 3.9, fallback_language="en-US") == "en"
    # >= 4.0s with auto -> None (model auto-detect)
    assert cohere_worker.resolve_cohere_language("auto", 4.0, fallback_language="pt") is None
    assert cohere_worker.resolve_cohere_language(None, 8.2, fallback_language="pt") is None
    # Explicit language always normalized to ISO base
    assert cohere_worker.resolve_cohere_language("pt-BR", 1.0) == "pt"
    assert cohere_worker.resolve_cohere_language("es-MX", 12.0) == "es"


def test_cohere_pure_numpy_mel_spectrogram_and_frontend_f32(tmp_path: Path) -> None:
    sr = 16000
    t = np.linspace(0.0, 1.0, sr, endpoint=False, dtype=np.float32)
    sine = 0.25 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)

    features, num_frames = cohere_worker.compute_log_mel_spectrogram(sine, sample_rate=sr)
    assert features.dtype == np.float32
    assert features.shape == (1, 128, num_frames)
    assert num_frames == 101
    assert np.all(np.isfinite(features))
    # Per-feature normalization produces ~zero mean per mel bin
    assert float(np.max(np.abs(features[0].mean(axis=1)))) < 1e-4

    # Verify loading custom frontend.f32
    win = np.hanning(401)[:-1].astype("<f4")
    mel_b = cohere_worker.build_slaney_mel_filterbank(sample_rate=sr, n_fft=512, n_mels=128).astype("<f4")
    np.concatenate([win, mel_b.reshape(-1)]).tofile(tmp_path / "frontend.f32")
    loaded_win, loaded_mel = cohere_worker.load_frontend_assets(tmp_path)
    assert loaded_win.shape == (400,)
    assert loaded_mel.shape == (128, 257)
    assert np.allclose(loaded_win, win)


def test_cohere_energy_chunking_splits_at_quiet_window_preserving_all_samples() -> None:
    sr = 16000
    # 50 seconds of loud tone, with a silent gap at 32.0s..32.5s (inside [30s, 35s])
    audio = 0.4 * np.ones(50 * sr, dtype=np.float32)
    audio[int(32.0 * sr) : int(32.5 * sr)] = 0.0

    chunks = cohere_worker.chunk_audio_by_energy(audio, sample_rate=sr, max_chunk_sec=35.0, search_window_sec=5.0)
    assert len(chunks) == 2
    assert sum(c.size for c in chunks) == audio.size
    split_sec = chunks[0].size / float(sr)
    assert 31.9 <= split_sec <= 32.6


def test_cohere_worker_clean_verbatim_partial_and_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    class FakeCohereEngine:
        device = "cpu"
        backend = "onnx"
        repo_id = "fake/cohere"

        def transcribe_chunk(
            self,
            chunk_16k: np.ndarray,
            *,
            language: str | None,
            mode: str,
            max_new_tokens: int,
            return_timestamps: bool = False,
            epoch: int | None = None,
        ) -> tuple[str, bool]:
            seen.append(
                {
                    "len": chunk_16k.size,
                    "language": language,
                    "mode": mode,
                    "max_new_tokens": max_new_tokens,
                    "epoch": epoch,
                }
            )
            if cohere_worker._cancel_tracker.is_cancelled(epoch):
                return "", True
            return ("Olá, mundo." if mode == "clean" else "eh ola mundo"), False

    monkeypatch.setattr(cohere_worker, "_get_engine", lambda: FakeCohereEngine())
    monkeypatch.setattr(cohere_worker, "_cancel_tracker", cohere_worker.CancelTracker())

    t_short = np.linspace(0.0, 2.0, 16000 * 2, endpoint=False, dtype=np.float32)
    short_wave = (np.sin(2.0 * np.pi * 220.0 * t_short) * 2000.0).astype(np.int16)
    short_pcm = base64.b64encode(short_wave.tobytes()).decode("ascii")
    res_clean = cohere_worker.transcribe({"pcm_base64": short_pcm, "language": "auto", "mode": "clean"})
    assert res_clean["text"] == "Olá, mundo."
    assert seen[-1]["language"] == "pt"  # < 4s fallback
    assert seen[-1]["mode"] == "clean"

    t_long = np.linspace(0.0, 5.0, 16000 * 5, endpoint=False, dtype=np.float32)
    long_wave = (np.sin(2.0 * np.pi * 220.0 * t_long) * 2000.0).astype(np.int16)
    long_pcm = base64.b64encode(long_wave.tobytes()).decode("ascii")
    res_verbatim = cohere_worker.transcribe({"pcm_base64": long_pcm, "language": "auto", "mode": "verbatim"})
    assert res_verbatim["text"] == "eh ola mundo"
    assert seen[-1]["language"] is None  # >= 4s auto-detect
    assert seen[-1]["mode"] == "verbatim"

    res_partial = cohere_worker.transcribe_partial({"pcm_base64": short_pcm, "language": "pt-BR", "epoch": 10})
    assert res_partial["text"] == "Olá, mundo."
    assert seen[-1]["max_new_tokens"] == 128

    # Cooperative cancel before inference
    cohere_worker._cancel_tracker.cancel(11)
    res_cancelled = cohere_worker.transcribe_partial({"pcm_base64": short_pcm, "language": "pt", "epoch": 11})
    assert res_cancelled["cancelled"] is True
    assert res_cancelled["text"] == ""


# ===========================================================================
# 4. libra_worker.py (Explicit lang, style/pace fallback, streaming + cancel)
# ===========================================================================


def test_libra_language_never_auto_for_latin_text() -> None:
    assert libra_worker.resolve_libra_language("pt-BR", "Olá tudo bem") == "pt"
    assert libra_worker.resolve_libra_language("en-US", "Hello world") == "en"
    assert libra_worker.resolve_libra_language("es-ES", "Hola amigo") == "es"
    # Critical: "auto" MUST resolve explicitly and never return "auto"
    assert libra_worker.resolve_libra_language("auto", "Você está aí?") == "pt"
    assert libra_worker.resolve_libra_language("auto", "Simple latin text", default_language="pt") == "pt"
    assert libra_worker.resolve_libra_language("auto", "Hello world today", default_language="en") == "en"
    assert libra_worker.resolve_libra_language("", "", default_language="pt") == "pt"


def test_libra_params_validation_and_pace_style_fallback() -> None:
    # Pace without style -> automatic style="calm"
    p1 = libra_worker.resolve_libra_params({"text": "Oi", "voice": "invalid", "pace": "fast", "language": "auto"})
    assert p1["voice"] == LIBRA_DEFAULT_VOICE
    assert p1["pace"] == "fast"
    assert p1["style"] == "calm"
    assert p1["language"] == "pt"

    # Speed <= 0.88 without pace -> pace="slow" and style="calm"
    p2 = libra_worker.resolve_libra_params({"text": "Oi", "voice": "nina", "speed": 0.85, "language": "pt-BR"})
    assert p2["voice"] == "nina"
    assert p2["pace"] == "slow"
    assert p2["style"] == "calm"

    # Explicit style preserved with pace
    p3 = libra_worker.resolve_libra_params(
        {"text": "Oi", "voice": "omar", "style": "dramatic", "pace": "slow", "seed": 77, "language": "en-US"}
    )
    assert p3["voice"] == "omar"
    assert p3["style"] == "dramatic"
    assert p3["pace"] == "slow"
    assert p3["seed"] == 77
    assert p3["language"] == "en"


def test_libra_worker_streaming_and_epoch_cancellation(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    tracker = libra_worker.CancelTracker()

    class FakeFront:
        @staticmethod
        def utterances(text: str, lang: str) -> list[str]:
            assert lang != "auto"
            return [part.strip() for part in text.split("|") if part.strip()]

    class FakeLibraTTS:
        voices = LIBRA_VOICES
        styles = LIBRA_STYLES
        front = FakeFront()

        def synthesize(
            self,
            text: str,
            *,
            voice: str,
            lang: str,
            style: str | None,
            pace: str | None,
            seed: int,
        ) -> np.ndarray:
            calls.append({"text": text, "voice": voice, "lang": lang, "style": style, "pace": pace, "seed": seed})
            if len(calls) == 2 and text == "terceira":
                pass
            return np.full(480, 0.2, dtype=np.float32)

    monkeypatch.setattr(libra_worker, "_get_tts", lambda: FakeLibraTTS())
    monkeypatch.setattr(libra_worker, "_cancel_tracker", tracker)

    emitted: list[dict[str, Any]] = []

    def on_emit(chunk: dict[str, Any]) -> None:
        emitted.append(chunk)
        # Simulate barge-in right after first utterance chunk is emitted!
        if len(emitted) == 1:
            tracker.cancel(5)

    res = libra_worker.synthesize_stream(
        {"text": "primeira | segunda | terceira", "voice": "sofia", "language": "auto", "pace": "fast", "epoch": 5},
        on_emit,
    )
    assert res["cancelled"] is True
    assert res["chunks_emitted"] == 1
    assert len(emitted) == 1
    assert emitted[0]["sample_rate"] == 24000
    assert emitted[0]["language"] == "pt"
    assert emitted[0]["style"] == "calm"
    assert len(calls) == 1


# ===========================================================================
# 5. LocalEngineRuntime default-stack install, status, uninstall
# ===========================================================================


def test_default_stack_install_status_and_uninstall(tmp_path: Path, mock_workers_dir: Path) -> None:
    uv_calls: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        uv_calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    runtime = LocalEngineRuntime(
        root=tmp_path,
        runner=runner,
        gpu_probe=lambda: False,
        apple_silicon_probe=lambda: False,
    )
    runtime.python_path = lambda _eng: Path(sys.executable)  # type: ignore[method-assign]
    runtime.ensure_uv = lambda: Path("/usr/bin/uv")  # type: ignore[method-assign]

    try:
        initial = runtime.default_stack_status()
        assert initial["installed"] is False
        assert initial["state"] == "idle"
        assert initial["percent"] == 0
        assert set(initial["engines"]) == set(DEFAULT_STACK_ENGINES)

        started = runtime.start_default_stack_install()
        assert started["state"] == "running"

        deadline = time.monotonic() + 30.0
        while runtime.default_stack_status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)

        final = runtime.default_stack_status()
        assert final["installed"] is True, final
        assert final["state"] == "installed"
        assert final["percent"] == 100
        assert final["engines"]["cohere_stt"]["backend_kind"] == "onnx"
        assert final["engines"]["libra_tts"]["backend_kind"] == "onnx"
        assert final["engines"]["cohere_stt"]["percent"] == 100
        assert final["engines"]["libra_tts"]["percent"] == 100

        # Ensure CPU ONNX install did not use CUDA index.
        pip_calls = [argv for argv in uv_calls if argv[1:3] == ["pip", "install"]]
        assert len(pip_calls) == 2
        assert all("--extra-index-url" not in cmd for cmd in pip_calls)

        # Streaming helper and Cohere helper work cleanly against installed runtime.
        assert transcribe_cohere_local(runtime, b"\x00\x01" * 1600, mode="verbatim", language="pt-BR") == "echo:verbatim:pt-BR"
        streamed = list(synthesize_libra_local_stream(runtime, "Oi", epoch=9))
        assert len(streamed) == 6
        assert all(len(c["pcm_bytes"]) == 960 and c["sample_rate"] == 24000 for c in streamed)

        # Uninstall cleans engine dir and resets status.
        after_uninstall = runtime.uninstall("libra_tts")
        assert after_uninstall["installed"] is False
        assert after_uninstall["state"] == "idle"
        assert after_uninstall["percent"] == 0
        assert not runtime.engine_dir("libra_tts").exists()
        assert runtime.default_stack_status()["installed"] is False

        with pytest.raises(VoiceEngineError) as missing:
            synthesize_libra_local(runtime, "Olá")
        assert missing.value.code == "local_tts_unavailable"
        assert missing.value.hint == "install:libra_tts"
    finally:
        runtime.stop_all()


# ===========================================================================
# 6. _synthesize TTS Normalization Gate + Capabilities + HTTP Routes
# ===========================================================================


def test_websocket_libra_local_applies_normalization_gate_preserving_inline_tags(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    runtime = _make_installed_runtime(tmp_path, "cohere_stt", "libra_tts", has_cuda=False)
    captured_requests: list[dict[str, Any]] = []
    orig_stream = runtime.synthesize_libra_stream

    def spy_synthesize_libra_stream(text: str, **kwargs: Any) -> Any:
        captured_requests.append({"text": text, **kwargs})
        return orig_stream(text, **kwargs)

    runtime.synthesize_libra_stream = spy_synthesize_libra_stream  # type: ignore[method-assign]

    app = FastAPI()
    register_live_voice_routes(app, runtime=runtime)
    client = TestClient(app)

    try:
        with client.websocket_connect("/v1/conversations/conv_norm_gate/live") as ws:
            ws.receive_json()  # session.ready
            ws.send_json(
                {
                    "type": "config",
                    "tts_provider": "libra_local",
                    "tts_model": "libra-tts",
                    "voice_id": "sofia",
                    "tts_style": "warm",
                    "tts_pace": "normal",
                    "expressive_tags": True,
                    "language": "pt-BR",
                }
            )
            cfg_ev = ws.receive_json()
            assert cfg_ev["type"] == "config.updated"
            assert cfg_ev["voice_config"]["tts_provider"] == "libra_local"
            assert cfg_ev["voice_config"]["tts_style"] == "warm"

            ws.send_json({"type": "speak_text", "text": "O valor é R$ 1.250,50 às 14h30 <laugh>."})
            chunk = ws.receive_json()
            assert chunk["type"] == "tts.chunk"
            assert chunk["provider"] == "libra_local"
            assert chunk["sample_rate"] == 24000

        assert len(captured_requests) == 1
        spoken = captured_requests[0]["text"]
        assert "<laugh>" in spoken
        assert "R$" not in spoken
        assert "1.250,50" not in spoken
        assert "14h30" not in spoken
        assert "mil duzentos e cinquenta reais e cinquenta centavos" in spoken.lower()
        assert "quatorze horas e trinta" in spoken.lower() or "catorze horas e trinta" in spoken.lower()
        assert captured_requests[0]["voice"] == "sofia"
        assert captured_requests[0]["style"] == "warm"
        assert captured_requests[0]["epoch"] is not None
        assert captured_requests[0]["session_key"]
    finally:
        runtime.stop_all()


def test_capabilities_and_default_stack_and_uninstall_routes(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    runtime = _make_installed_runtime(tmp_path, "cohere_stt", "libra_tts", has_cuda=False)
    app = FastAPI()
    register_live_voice_routes(app, runtime=runtime)
    client = TestClient(app)

    try:
        caps = client.get("/v1/live-voice/capabilities").json()
        assert caps["recommended_stt"] == "cohere_local"
        assert caps["recommended_tts"] == "libra_local"
        assert caps["stt"]["cohere_local"]["available"] is True
        assert caps["stt"]["cohere_local"]["backend_kind"] == "onnx"
        assert caps["tts"]["libra_local"]["available"] is True
        assert caps["tts"]["libra_local"]["voices"] == list(LIBRA_VOICES)
        assert caps["tts"]["libra_local"]["styles"] == list(LIBRA_STYLES)
        assert caps["tts"]["libra_local"]["paces"] == list(LIBRA_PACES)
        assert caps["tts"]["libra_local"]["supports_inline_tags"] is True
        assert caps["tts"]["libra_local"]["supports_streaming"] is True
        assert caps["tts"]["libra_local"]["normalization_profile"] == "strict_spoken"
        assert caps["default_stack"]["installed"] is True

        # GET /v1/live-voice/engines/default-stack/install
        ds_get = client.get("/v1/live-voice/engines/default-stack/install")
        assert ds_get.status_code == 200
        assert ds_get.json()["installed"] is True

        # POST /v1/live-voice/engines/default-stack/install -> 202
        ds_post = client.post("/v1/live-voice/engines/default-stack/install")
        assert ds_post.status_code == 202
        assert ds_post.json()["installed"] is True

        # DELETE /v1/live-voice/engines/libra_tts -> 200
        del_res = client.delete("/v1/live-voice/engines/libra_tts")
        assert del_res.status_code == 200
        body = del_res.json()
        assert body["deleted"] is True
        assert body["installed"] is False

        # Capabilities now reflects libra_tts uninstalled
        caps_after = client.get("/v1/live-voice/capabilities").json()
        assert caps_after["tts"]["libra_local"]["available"] is False
        assert caps_after["recommended_tts"] != "libra_local"
        assert caps_after["default_stack"]["installed"] is False

        # Wake-check routes through cohere_local when recommended/requested
        voiced_pcm = (np.sin(np.linspace(0.0, 200.0, 16000, dtype=np.float32)) * 12000).astype(np.int16).tobytes()
        wake_res = client.post(
            "/v1/live-voice/wake-check",
            json={
                "pcm_base64": base64.b64encode(voiced_pcm).decode("ascii"),
                "sample_rate": 16000,
                "stt_provider": "cohere_local",
                "language": "pt-BR",
            },
        )
        assert wake_res.status_code == 200
        assert "error_code" not in wake_res.json()
    finally:
        runtime.stop_all()


# ===========================================================================
# 7. Red Team Phase 2 Regression Tests (C1-C3, H1-H9, M1-M9, L1-L5)
# ===========================================================================


def test_c1_c2_session_scoped_cancel_tracker_and_lru_eviction(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    tracker = CancelTracker(max_sessions=256)
    tracker.cancel(5, session_key="s1")
    assert tracker.is_cancelled(5, session_key="s1") is True
    assert tracker.is_cancelled(3, session_key="s1") is True
    assert tracker.is_cancelled(6, session_key="s1") is False
    # New session starting at epoch 1 must NEVER be cancelled by old session s1's epoch 5.
    assert tracker.is_cancelled(1, session_key="s2") is False
    assert tracker.is_cancelled(None, session_key="s1") is False

    # Verify LRU cap bounds memory at 256 sessions.
    for i in range(300):
        tracker.cancel(1, session_key=f"sess_{i}")
    assert len(tracker._cancelled) <= 256

    # End-to-end subprocess check: s1 cancels epoch 5, s2 streams epoch 1 unaffected.
    worker = WorkerProcess(
        [sys.executable, str(mock_workers_dir / "libra_worker.py")],
        log_path=tmp_path / "worker.log",
    )
    try:
        assert worker.request({"op": "load"}, timeout=15.0)["backend"] == "onnx"
        assert worker.cancel(5, session_key="s1") is True
        s1_chunks = list(
            worker.request_stream(
                {"op": "synthesize_stream", "text": "cancelled", "chunks": 4, "delay": 0.01, "epoch": 5, "session_key": "s1"},
                timeout=15.0,
            )
        )
        assert s1_chunks == []

        s2_chunks = list(
            worker.request_stream(
                {"op": "synthesize_stream", "text": "fresh session", "chunks": 3, "delay": 0.01, "epoch": 1, "session_key": "s2"},
                timeout=15.0,
            )
        )
        assert len(s2_chunks) == 3

        # M4: abandoning generator early triggers cancel in finally without hanging.
        gen = worker.request_stream(
            {"op": "synthesize_stream", "text": "abort", "chunks": 10, "delay": 0.05, "epoch": 2, "session_key": "s2"},
            timeout=15.0,
        )
        first = next(gen)
        assert first["chunk_index"] == 0
        gen.close()

        after_abort = list(
            worker.request_stream(
                {"op": "synthesize_stream", "text": "next", "chunks": 2, "delay": 0.01, "epoch": 3, "session_key": "s2"},
                timeout=15.0,
            )
        )
        assert len(after_abort) == 2
    finally:
        worker.stop()


def test_c1_c2_h8_websocket_barge_in_cancels_libra_local_stream(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    runtime = _make_installed_runtime(tmp_path, "cohere_stt", "libra_tts", has_cuda=False)
    cancel_calls: list[tuple[str, int, str]] = []
    orig_cancel = runtime.cancel_engine
    orig_stream = runtime.synthesize_libra_stream

    def spy_cancel(engine: str, epoch: int, *, session_key: str = "default") -> bool:
        cancel_calls.append((engine, epoch, session_key))
        return orig_cancel(engine, epoch, session_key=session_key)

    def slow_stream(text: str, **kwargs: Any) -> Any:
        # Override payload to emit 25 slow chunks so barge_in definitely interrupts mid-stream.
        payload: dict[str, Any] = {
            "op": "synthesize_stream",
            "text": text,
            "chunks": 25,
            "delay": 0.05,
            "epoch": kwargs.get("epoch"),
            "session_key": kwargs.get("session_key") or "default",
        }
        yield from runtime.call_stream("libra_tts", payload)

    runtime.cancel_engine = spy_cancel  # type: ignore[method-assign]
    runtime.synthesize_libra_stream = slow_stream  # type: ignore[method-assign]

    app = FastAPI()
    register_live_voice_routes(app, runtime=runtime)
    client = TestClient(app)

    try:
        with client.websocket_connect("/v1/conversations/conv_barge_stream/live") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "session.ready"
            ws.send_json({"type": "config", "tts_provider": "libra_local", "language": "pt-BR"})
            assert ws.receive_json()["type"] == "config.updated"

            ws.send_json({"type": "speak_text", "text": "Primeira frase longa para testar barge-in no streaming."})
            first_chunk = ws.receive_json()
            assert first_chunk["type"] == "tts.chunk"
            assert first_chunk["provider"] == "libra_local"

            ws.send_json({"type": "barge_in", "epoch": first_chunk["audio_epoch"], "chunk_seq": 0, "played_ms": 100.0})
            got_clear = False
            chunks_after_first = 0
            for _ in range(10):
                ev = ws.receive_json()
                if ev["type"] == "audio.clear":
                    got_clear = True
                    break
                if ev["type"] == "tts.chunk":
                    chunks_after_first += 1
            assert got_clear is True
            assert chunks_after_first < 10

        # Wait briefly for async threadpool cancel_engine task to complete.
        deadline = time.monotonic() + 3.0
        while not cancel_calls and time.monotonic() < deadline:
            time.sleep(0.02)
        assert cancel_calls
        assert cancel_calls[0][0] == "libra_tts"
        assert cancel_calls[0][1] == first_chunk["audio_epoch"]
        assert cancel_calls[0][2] != "default"
    finally:
        runtime.synthesize_libra_stream = orig_stream  # type: ignore[method-assign]
        runtime.stop_all()


def test_c3_m1_m2_m7_h9_sha_pin_concurrent_install_uninstall_409_and_stop_worker(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    # Pin SHA verified
    assert "700cd13010f71a99f0ae8e84910351fcafff9fe7.zip" in LIBRA_TTS_REPO_URL

    # H9: cohere_stt CUDA includes onnxruntime & tokenizers fallback
    cohere_cuda = ENGINE_SPECS["cohere_stt"].resolve_for_hardware(has_cuda=True, is_apple_silicon=False)
    assert any("onnxruntime" in p for p in cohere_cuda.packages)
    assert any("tokenizers" in p for p in cohere_cuda.packages)

    # M7: worker() sets HF_HUB_CACHE instead of overwriting HF_HOME
    rt_env = _make_installed_runtime(tmp_path / "env_check", "libra_tts")
    w = rt_env.worker("libra_tts")
    assert w._env is not None
    assert "HF_HUB_CACHE" in w._env
    assert "HF_HOME" not in w._env

    # C3 + M1 + M2: concurrent install deduplication, HTTP 409 on uninstall during install, stop_worker before pip
    install_gate = threading.Event()
    install_started = threading.Event()
    install_counts: dict[str, int] = {"cohere_stt": 0, "libra_tts": 0}
    event_order: list[str] = []

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[1:3] == ["pip", "install"]:
            event_order.append("pip_install")
            if not install_started.is_set():
                install_started.set()
                install_gate.wait(timeout=10.0)
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    runtime = LocalEngineRuntime(
        root=tmp_path / "race",
        runner=runner,
        gpu_probe=lambda: False,
        apple_silicon_probe=lambda: False,
    )
    runtime.python_path = lambda _eng: Path(sys.executable)  # type: ignore[method-assign]
    runtime.ensure_uv = lambda: Path("/usr/bin/uv")  # type: ignore[method-assign]

    orig_stop = runtime.stop_worker
    orig_install = runtime._install

    def spy_stop(engine: str) -> None:
        event_order.append(f"stop_worker:{engine}")
        orig_stop(engine)

    def spy_install(engine: str) -> None:
        install_counts[engine] = install_counts.get(engine, 0) + 1
        orig_install(engine)

    runtime.stop_worker = spy_stop  # type: ignore[method-assign]
    runtime._install = spy_install  # type: ignore[method-assign]

    app = FastAPI()
    register_live_voice_routes(app, runtime=runtime)
    client = TestClient(app)

    try:
        runtime.start_install("cohere_stt")
        assert install_started.wait(timeout=5.0)

        # C3: default-stack install while cohere_stt is already running must NOT run _install("cohere_stt") twice.
        runtime.start_default_stack_install()

        # M1: uninstall while running raises LocalEngineError and HTTP DELETE returns 409 Conflict.
        with pytest.raises(LocalEngineError) as exc_info:
            runtime.uninstall("cohere_stt")
        assert exc_info.value.code == "engine_install_in_progress"

        resp_409 = client.delete("/v1/live-voice/engines/cohere_stt")
        assert resp_409.status_code == 409
        assert resp_409.json()["error"] == "engine_install_in_progress"

        # Release install gate and wait for completion.
        install_gate.set()
        deadline = time.monotonic() + 20.0
        while runtime.default_stack_status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)

        assert runtime.default_stack_status()["installed"] is True
        assert install_counts["cohere_stt"] == 1
        assert install_counts["libra_tts"] == 1
        # M2: stop_worker was called before the first pip_install
        assert event_order.index("stop_worker:cohere_stt") < event_order.index("pip_install")
    finally:
        install_gate.set()
        runtime.stop_all()


def test_h1_l2_language_detection_and_auto_normalization() -> None:
    # H1: resolve_libra_language distinguishes EN, ES, PT accurately
    assert libra_worker.resolve_libra_language("auto", "Hello, how are you?") == "en"
    assert libra_worker.resolve_libra_language("auto", "Hola, ¿cómo estás?") == "es"
    assert libra_worker.resolve_libra_language("auto", "Olá, você está bem?") == "pt"
    assert libra_worker.resolve_libra_language("auto", "Bonjour, merci beaucoup") == "fr"
    assert libra_worker.resolve_libra_language("auto", "Hallo, danke für alles") == "de"
    assert libra_worker.resolve_libra_language("auto", "Ciao, grazie mille") == "it"

    # L2: detect_text_language and normalize_for_tts(lang="auto") normalize English with EN rules
    assert detect_text_language("The total is $100 today") == "en"
    assert detect_text_language("Hola, ¿cómo estás hoy?") == "es"
    assert detect_text_language("Olá, você está bem?") == "pt"
    spoken_en = normalize_for_tts("The total is $100 today", lang="auto", profile="strict_spoken")
    assert "one hundred dollars" in spoken_en.lower()
    assert "cem" not in spoken_en.lower()


def test_m8_m9_l4_l5_libra_worker_and_session_update_config(monkeypatch: pytest.MonkeyPatch) -> None:
    # L5: update_config boolean string parsing
    sess = LiveVoiceSession(conversation_id="conv_bool")
    cfg_false = sess.update_config({"expressive_tags": "false"})
    assert cfg_false.expressive_tags is False
    cfg_zero = sess.update_config({"expressive_tags": "0"})
    assert cfg_zero.expressive_tags is False
    cfg_true = sess.update_config({"expressive_tags": "true"})
    assert cfg_true.expressive_tags is True

    # L5: pace="normal" is NOT overwritten by speed; speed=1.05 does NOT force style="calm"
    p_norm = libra_worker.resolve_libra_params({"text": "Oi", "pace": "normal", "speed": 0.75, "language": "pt"})
    assert p_norm["pace"] is None
    assert p_norm["style"] is None
    p_mild = libra_worker.resolve_libra_params({"text": "Oi", "speed": 1.05, "language": "pt"})
    assert p_mild["pace"] is None
    assert p_mild["style"] is None

    # L4: _to_float32_audio handles int16 scaling, stereo->mono averaging, bfloat16 .float(), and NaN/Inf
    int16_arr = np.array([32767, -32768, 0], dtype=np.int16)
    f32_from_i16, _ = libra_worker._to_float32_audio(int16_arr)
    assert np.allclose(f32_from_i16, [32767 / 32768.0, -1.0, 0.0], atol=1e-4)

    stereo_cf = np.array([[1.0, 0.5, -1.0, 0.0], [0.0, 0.5, 1.0, 0.0]], dtype=np.float32)  # [2, 4]
    mono_cf, _ = libra_worker._to_float32_audio(stereo_cf)
    assert mono_cf.shape == (4,)
    assert np.allclose(mono_cf, [0.5, 0.5, 0.0, 0.0])

    stereo_cl = np.zeros((100, 2), dtype=np.float32)
    stereo_cl[:, 0] = 0.8
    stereo_cl[:, 1] = 0.2
    mono_cl, _ = libra_worker._to_float32_audio(stereo_cl)
    assert mono_cl.shape == (100,)
    assert np.allclose(mono_cl, 0.5)

    class FakeBf16Tensor:
        dtype = "torch.bfloat16"

        def detach(self) -> Any:
            return self

        def cpu(self) -> Any:
            return self

        def float(self) -> Any:
            self.converted = True
            return self

        def numpy(self) -> np.ndarray:
            assert getattr(self, "converted", False) is True
            return np.array([0.25, float("nan"), float("inf")], dtype=np.float32)

    bf_out, _ = libra_worker._to_float32_audio(FakeBf16Tensor())
    assert np.all(np.isfinite(bf_out))
    assert np.allclose(bf_out, [0.25, 0.0, 1.0])
    # pcm16_base64 also sanitizes NaN/Inf safely
    encoded = pcm16_base64(np.array([0.0, float("nan"), float("inf"), float("-inf")], dtype=np.float32))
    assert len(base64.b64decode(encoded)) == 8

    # M8: _call_tts_synthesize must NOT catch runtime TypeError/ValueError and re-run synthesis
    synth_calls = 0

    class FailingTTS:
        def synthesize(self, text: str, *, voice: str, lang: str, style: str | None, pace: str | None, seed: int) -> Any:
            nonlocal synth_calls
            synth_calls += 1
            raise ValueError("synthesis boom")

    with pytest.raises(ValueError, match="synthesis boom"):
        libra_worker._call_tts_synthesize(
            FailingTTS(),
            "teste",
            voice="sofia",
            lang="pt",
            style=None,
            pace=None,
            seed=42,
        )
    assert synth_calls == 1

    # M9: synthesize_stream closes generator in finally when cancelled mid-stream
    gen_closed = False
    tracker = CancelTracker()

    class StreamingTTS:
        voices = LIBRA_VOICES
        styles = LIBRA_STYLES

        def stream(self, text: str, *, voice: str, lang: str, style: str | None, pace: str | None, seed: int) -> Any:
            nonlocal gen_closed
            try:
                for _ in range(5):
                    yield np.full(160, 0.1, dtype=np.float32)
            finally:
                gen_closed = True

    monkeypatch.setattr(libra_worker, "_get_tts", lambda: StreamingTTS())
    monkeypatch.setattr(libra_worker, "_cancel_tracker", tracker)

    def cancel_on_first(_chunk: dict[str, Any]) -> None:
        tracker.cancel(7, session_key="sess_m9")

    res = libra_worker.synthesize_stream(
        {"text": "Ola mundo", "voice": "sofia", "language": "pt", "epoch": 7, "session_key": "sess_m9"},
        cancel_on_first,
    )
    assert res["cancelled"] is True
    assert res["chunks_emitted"] == 1
    assert gen_closed is True


def test_h2_h3_cohere_decode_merged_position_ids_and_exact_kv_update() -> None:
    class _Meta:
        def __init__(self, name: str, shape: list[Any], dtype: str = "tensor(float)") -> None:
            self.name = name
            self.shape = shape
            self.type = dtype

    observed_steps: list[dict[str, Any]] = []
    cross_key_orig = np.full((1, 4, 10, 8), 7.5, dtype=np.float32)
    cross_val_orig = np.full((1, 4, 10, 8), 3.25, dtype=np.float32)

    class FakeMergedDecoder:
        def get_inputs(self) -> list[_Meta]:
            return [
                _Meta("input_ids", [1, "seq"], "tensor(int64)"),
                _Meta("position_ids", [1, "seq"], "tensor(int64)"),
                _Meta("cross_bias", [1, 1, 1, "enc"], "tensor(float)"),
                _Meta("past_key_values.0.key", [1, 4, "past", 8], "tensor(float)"),
                _Meta("past_key_values.0.value", [1, 4, "past", 8], "tensor(float)"),
                _Meta("cross_key_values.0.key", [1, 4, 10, 8], "tensor(float)"),
                _Meta("cross_key_values.0.value", [1, 4, 10, 8], "tensor(float)"),
            ]

        def get_outputs(self) -> list[_Meta]:
            return [
                _Meta("output.logits", [1, "seq", 10]),
                _Meta("output.present.0.key", [1, 4, "total", 8]),
                _Meta("output.present.0.value", [1, 4, "total", 8]),
            ]

        def run(self, _output_names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
            step_idx = len(observed_steps)
            observed_steps.append(
                {
                    "input_ids": feeds["input_ids"].copy(),
                    "position_ids": feeds["position_ids"].copy(),
                    "past_k_shape": feeds["past_key_values.0.key"].shape,
                    "cross_k_intact": bool(np.array_equal(feeds["cross_key_values.0.key"], cross_key_orig)),
                    "cross_v_intact": bool(np.array_equal(feeds["cross_key_values.0.value"], cross_val_orig)),
                }
            )
            seq_len = feeds["input_ids"].shape[1]
            past_len = feeds["past_key_values.0.key"].shape[2]
            logits = np.zeros((1, seq_len, 10), dtype=np.float32)
            # Emit tokens 5, 6, then EOS=2
            next_tok = [5, 6, 2][step_idx]
            logits[0, -1, next_tok] = 10.0
            new_k = np.full((1, 4, past_len + seq_len, 8), float(step_idx + 1), dtype=np.float32)
            new_v = np.full((1, 4, past_len + seq_len, 8), float(step_idx + 10), dtype=np.float32)
            return [logits, new_k, new_v]

    cache = {
        "cross_key_values.0.key": cross_key_orig,
        "cross_key_values.0.value": cross_val_orig,
    }
    enc_mask = np.ones((1, 10), dtype=bool)
    prompt_ids = [101, 102, 103, 104]

    generated, cancelled = cohere_worker._decode_merged(
        FakeMergedDecoder(),
        cache,
        enc_mask,
        prompt_ids,
        eos_token_id=2,
        max_new_tokens=16,
    )
    assert cancelled is False
    assert generated == [5, 6]
    assert len(observed_steps) == 3

    # H2: position_ids has shape (1, len(prompt)) on step 0, and (1, 1) on subsequent steps
    assert observed_steps[0]["position_ids"].shape == (1, 4)
    assert observed_steps[0]["position_ids"].tolist() == [[0, 1, 2, 3]]
    assert observed_steps[1]["position_ids"].shape == (1, 1)
    assert observed_steps[1]["position_ids"].tolist() == [[4]]
    assert observed_steps[2]["position_ids"].shape == (1, 1)
    assert observed_steps[2]["position_ids"].tolist() == [[5]]

    # H3: self-KV grows (0 -> 4 -> 5) while cross-KV remains 100% intact across all steps
    assert observed_steps[0]["past_k_shape"] == (1, 4, 0, 8)
    assert observed_steps[1]["past_k_shape"] == (1, 4, 4, 8)
    assert observed_steps[2]["past_k_shape"] == (1, 4, 5, 8)
    assert all(step["cross_k_intact"] and step["cross_v_intact"] for step in observed_steps)

    # Also verify valid_frames masking in compute_onnx_features (16000 // 160 = 100, frame 100 masked to 0)
    t = np.linspace(0.0, 1.0, 16000, endpoint=False, dtype=np.float32)
    sine = 0.25 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)
    vals, mask, valid_frames = cohere_worker.compute_onnx_features(sine)
    assert vals.shape == (1, 101, 128)
    assert mask.shape == (1, 101)
    assert valid_frames == 100
    assert bool(mask[0, 99]) is True
    assert bool(mask[0, 100]) is False
    assert np.all(vals[0, 100, :] == 0.0)


# ===========================================================================
# 8. Force-CPU Mode & Red Team Phase 6 Fixes (C1, M1)
# ===========================================================================


def test_force_cpu_resolve_for_hardware_and_workers_env(monkeypatch: pytest.MonkeyPatch) -> None:
    cohere_cpu = ENGINE_SPECS["cohere_stt"].resolve_for_hardware(
        has_cuda=True,
        is_apple_silicon=False,
        force_cpu=True,
    )
    assert cohere_cpu.backend_kind == "onnx"
    assert cohere_cpu.torch_cuda_index is False
    assert "onnxruntime>=1.22.0" in cohere_cpu.packages
    assert not any("transformers" in pkg for pkg in cohere_cpu.packages)

    libra_cpu = ENGINE_SPECS["libra_tts"].resolve_for_hardware(
        has_cuda=True,
        is_apple_silicon=False,
        force_cpu=True,
    )
    assert libra_cpu.backend_kind == "onnx"
    assert libra_cpu.torch_cuda_index is False
    assert libra_cpu.packages == ("tokenizers>=0.20,<1.0", f"libra-tts[onnx] @ {LIBRA_TTS_REPO_URL}")
    assert "torch" not in libra_cpu.packages

    libra_mac_force_cpu = ENGINE_SPECS["libra_tts"].resolve_for_hardware(
        has_cuda=False,
        is_apple_silicon=True,
        force_cpu=True,
    )
    assert libra_mac_force_cpu.backend_kind == "onnx"
    assert libra_mac_force_cpu.torch_cuda_index is False

    whisper_cpu = ENGINE_SPECS["whisper"].resolve_for_hardware(
        has_cuda=True,
        is_apple_silicon=False,
        force_cpu=True,
    )
    assert whisper_cpu.backend_kind == "cpu"
    assert whisper_cpu.torch_cuda_index is False
    assert whisper_cpu.packages == ("faster-whisper==1.2.1", "tokenizers>=0.20,<1.0")

    chatterbox_cpu = ENGINE_SPECS["chatterbox"].resolve_for_hardware(
        has_cuda=True,
        is_apple_silicon=False,
        force_cpu=True,
    )
    assert chatterbox_cpu.backend_kind == "cpu"
    assert chatterbox_cpu.torch_cuda_index is False

    # Workers respect ORIN_VOICE_FORCE_CPU=1 even when CUDA/MLX would otherwise be selected.
    monkeypatch.setenv("ORIN_VOICE_FORCE_CPU", "1")
    monkeypatch.delenv("ORIN_COHERE_BACKEND", raising=False)
    monkeypatch.delenv("ORIN_LIBRA_BACKEND", raising=False)
    assert cohere_worker.detect_backend() == "onnx"
    assert libra_worker.detect_backend() == ("onnx", "cpu")

    # Whisper worker also forces CPU int8 when ORIN_VOICE_FORCE_CPU=1.
    import types

    created_whisper_calls: list[tuple[str, str, str]] = []

    class _FakeWhisperModel:
        def __init__(self, name: str, *, device: str, compute_type: str) -> None:
            self.model_size_or_path = name
            created_whisper_calls.append((name, device, compute_type))

    fake_ctranslate2 = types.SimpleNamespace(get_cuda_device_count=lambda: 1)
    fake_faster_whisper = types.SimpleNamespace(WhisperModel=_FakeWhisperModel)
    monkeypatch.setitem(sys.modules, "ctranslate2", fake_ctranslate2)
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_faster_whisper)
    # Import whisper_worker with workers dir on sys.path (uses `from _protocol import ...`).
    workers_dir_str = str(runtime_module.WORKERS_DIR)
    monkeypatch.syspath_prepend(workers_dir_str)
    from agentos.live_voice.workers import whisper_worker

    whisper_worker._models.clear()
    _model, device = whisper_worker._model("")
    assert device == "cpu"
    assert created_whisper_calls == [("small", "cpu", "int8")]
    whisper_worker._models.clear()


def test_force_cpu_default_stack_install_and_switch_auto_to_cpu_recreates_venv(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    uv_calls: list[list[str]] = []

    def runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        uv_calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    runtime = LocalEngineRuntime(
        root=tmp_path,
        runner=runner,
        gpu_probe=lambda: True,
        apple_silicon_probe=lambda: False,
    )
    runtime.python_path = lambda _eng: Path(sys.executable)  # type: ignore[method-assign]
    runtime.ensure_uv = lambda: Path("/usr/bin/uv")  # type: ignore[method-assign]

    try:
        # 1. Install in default ("auto") mode on a GPU machine -> installs CUDA torch.
        started_auto = runtime.start_default_stack_install(device_mode="auto")
        assert started_auto["state"] == "running"
        assert started_auto["device_mode"] == "auto"
        assert started_auto["size_hint_cpu"]
        assert started_auto["size_hint_gpu"]

        deadline = time.monotonic() + 30.0
        while runtime.default_stack_status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)

        after_auto = runtime.default_stack_status()
        assert after_auto["installed"] is True
        assert after_auto["device_mode"] == "auto"
        assert any(PYTORCH_CUDA_INDEX in cmd for cmd in uv_calls)

        # Simulate CUDA venv directories with sentinel files (~3 GB torch wheels).
        sentinels: dict[str, Path] = {}
        for eng in DEFAULT_STACK_ENGINES:
            info_auto = runtime.installed_info(eng)
            assert info_auto["device_mode"] == "auto"
            venv_dir = runtime.engine_dir(eng) / "venv"
            venv_dir.mkdir(parents=True, exist_ok=True)
            sentinel = venv_dir / "cuda_torch_sentinel.bin"
            sentinel.write_text("cuda-wheels", encoding="utf-8")
            sentinels[eng] = sentinel
            # Worker in auto mode must NOT force CPU.
            w_auto = runtime.worker(eng)
            assert "ORIN_VOICE_FORCE_CPU" not in (w_auto._env or {})
            assert "CUDA_VISIBLE_DEVICES" not in (w_auto._env or {})

        # 2. Switch from "auto" (CUDA) to "cpu" (ONNX, 0 VRAM).
        uv_calls.clear()
        started_cpu = runtime.start_default_stack_install(device_mode="cpu")
        assert started_cpu["state"] == "running"
        assert started_cpu["device_mode"] == "cpu"

        deadline = time.monotonic() + 30.0
        while runtime.default_stack_status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)

        after_cpu = runtime.default_stack_status()
        assert after_cpu["installed"] is True
        assert after_cpu["device_mode"] == "cpu"

        # Old CUDA venv directories must have been wiped cleanly.
        for eng in DEFAULT_STACK_ENGINES:
            assert not sentinels[eng].exists(), f"old CUDA venv was not removed for {eng}"
            info_cpu = runtime.installed_info(eng)
            assert info_cpu["device_mode"] == "cpu"
            assert info_cpu["backend_kind"] == "onnx"
            st = runtime.status(eng)
            assert st["device_mode"] == "cpu"
            assert st["backend_kind"] == "onnx"
            assert st["size_hint_cpu"]
            assert st["size_hint_gpu"]

            # Worker in cpu mode injects ORIN_VOICE_FORCE_CPU=1 and CUDA_VISIBLE_DEVICES="".
            w_cpu = runtime.worker(eng)
            assert (w_cpu._env or {}).get("ORIN_VOICE_FORCE_CPU") == "1"
            assert (w_cpu._env or {}).get("CUDA_VISIBLE_DEVICES") == ""

        # CPU install must NOT pull from PyTorch CUDA index.
        pip_calls = [cmd for cmd in uv_calls if cmd[1:3] == ["pip", "install"]]
        assert len(pip_calls) == 2
        assert all(PYTORCH_CUDA_INDEX not in cmd for cmd in pip_calls)
        assert all("--extra-index-url" not in cmd for cmd in pip_calls)
    finally:
        runtime.stop_all()


def test_default_stack_install_route_accepts_device_mode_and_empty_body(
    tmp_path: Path,
) -> None:
    recorded_stack_modes: list[str] = []
    recorded_engine_modes: list[tuple[str, str]] = []

    runtime = LocalEngineRuntime(
        root=tmp_path,
        gpu_probe=lambda: True,
        apple_silicon_probe=lambda: False,
    )

    def fake_start_default_stack(*, device_mode: str = "auto") -> dict[str, Any]:
        recorded_stack_modes.append(device_mode)
        return {**runtime.default_stack_status(), "state": "running", "device_mode": device_mode}

    def fake_start_engine(engine: str, *, device_mode: str = "auto") -> dict[str, Any]:
        recorded_engine_modes.append((engine, device_mode))
        return {**runtime.status(engine), "state": "running", "device_mode": device_mode}

    runtime.start_default_stack_install = fake_start_default_stack  # type: ignore[method-assign]
    runtime.start_install = fake_start_engine  # type: ignore[method-assign]

    app = FastAPI()
    register_live_voice_routes(app, runtime=runtime)
    client = TestClient(app)

    res_cpu = client.post("/v1/live-voice/engines/default-stack/install", json={"device_mode": "cpu"})
    assert res_cpu.status_code == 202
    assert res_cpu.json()["device_mode"] == "cpu"

    res_empty_obj = client.post("/v1/live-voice/engines/default-stack/install", json={})
    assert res_empty_obj.status_code == 202
    assert res_empty_obj.json()["device_mode"] == "auto"

    res_no_body = client.post("/v1/live-voice/engines/default-stack/install")
    assert res_no_body.status_code == 202
    assert res_no_body.json()["device_mode"] == "auto"

    res_single_cpu = client.post("/v1/live-voice/engines/cohere_stt/install", json={"device_mode": "cpu"})
    assert res_single_cpu.status_code == 202
    assert res_single_cpu.json()["device_mode"] == "cpu"

    res_single_no_body = client.post("/v1/live-voice/engines/libra_tts/install")
    assert res_single_no_body.status_code == 202
    assert res_single_no_body.json()["device_mode"] == "auto"

    assert recorded_stack_modes == ["cpu", "auto", "auto"]
    assert recorded_engine_modes == [("cohere_stt", "cpu"), ("libra_tts", "auto")]


def test_red_team_c1_voice_preview_ws_authenticated_allowed_and_other_conv_4404(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    import types
    from sqlalchemy import create_engine
    from starlette.websockets import WebSocketDisconnect

    from agentos.persistence.postgres import schema

    engine = create_engine(f"sqlite:///{tmp_path / 'preview_auth.db'}")
    schema.metadata.create_all(engine)

    services = types.SimpleNamespace(engine=engine, security=None)
    runtime = _make_installed_runtime(tmp_path, "cohere_stt", "libra_tts", has_cuda=False)

    def _ws_principal(_ws: Any, expected_purpose: str | None = None) -> tuple[Any, str | None]:
        return types.SimpleNamespace(user_id="user-1"), None

    app = FastAPI()
    register_live_voice_routes(
        app,
        services=services,
        principal_for_websocket=_ws_principal,
        runtime=runtime,
    )
    client = TestClient(app)

    try:
        # Authenticated WS to "voice-preview" is accepted and synthesizes speak_text.
        with client.websocket_connect("/v1/conversations/voice-preview/live") as ws:
            ready = ws.receive_json()
            assert ready["type"] == "session.ready"
            assert ready["conversation_id"] == "voice-preview"

            # Preview session must never allow server orchestration.
            ws.send_json(
                {
                    "type": "config",
                    "orchestration": "server",
                    "tts_provider": "libra_local",
                    "tts_model": "libra-tts",
                    "voice_id": "sofia",
                    "language": "pt-BR",
                }
            )
            cfg = ws.receive_json()
            assert cfg["type"] == "config.updated"
            assert cfg["orchestration"] == "client"

            ws.send_json({"type": "speak_text", "text": "Teste rápido de voz."})
            chunk = ws.receive_json()
            assert chunk["type"] == "tts.chunk"
            assert chunk["provider"] == "libra_local"

        # Any other non-existent/foreign conversation_id still fails with 4404.
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect("/v1/conversations/other-conv/live"):
                pass
        assert exc_info.value.code == 4404
    finally:
        runtime.stop_all()
        engine.dispose()


def test_red_team_m1_normalization_profile_off_preserves_raw_text(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    session = LiveVoiceSession(conversation_id="conv_norm_off_unit")
    cfg = session.update_config({"normalization_profile": "off"})
    assert cfg.normalization_profile == "off"
    cfg_reset = session.update_config({"normalization_profile": None})
    assert cfg_reset.normalization_profile is None

    runtime = _make_installed_runtime(tmp_path, "cohere_stt", "libra_tts", has_cuda=False)
    captured_texts: list[str] = []
    orig_stream = runtime.synthesize_libra_stream

    def spy_stream(text: str, **kwargs: Any) -> Any:
        captured_texts.append(text)
        return orig_stream(text, **kwargs)

    runtime.synthesize_libra_stream = spy_stream  # type: ignore[method-assign]

    app = FastAPI()
    register_live_voice_routes(app, runtime=runtime)
    client = TestClient(app)

    try:
        with client.websocket_connect("/v1/conversations/conv_norm_off/live") as ws:
            ws.receive_json()  # session.ready
            ws.send_json(
                {
                    "type": "config",
                    "tts_provider": "libra_local",
                    "tts_model": "libra-tts",
                    "voice_id": "sofia",
                    "expressive_tags": True,
                    "normalization_profile": "off",
                    "language": "pt-BR",
                }
            )
            cfg_ev = ws.receive_json()
            assert cfg_ev["type"] == "config.updated"
            assert cfg_ev["voice_config"]["normalization_profile"] == "off"

            ws.send_json({"type": "speak_text", "text": "<speak>R$ 1.250,50 às 14h30 [riso]</speak>"})
            chunk = ws.receive_json()
            assert chunk["type"] == "tts.chunk"

        assert len(captured_texts) == 1
        assert captured_texts[0] == "R$ 1.250,50 às 14h30 <laugh>"
    finally:
        runtime.stop_all()


def test_tokenizers_v1_compat_and_hybrid_stt_cpu_tts_gpu_install(
    tmp_path: Path,
    mock_workers_dir: Path,
) -> None:
    import types

    from agentos.live_voice.local_runtime import ENGINE_SPECS
    from agentos.live_voice.workers import libra_worker

    # Both cohere_stt and libra_tts pin tokenizers<1.0 so fresh venvs avoid tokenizers 1.0 breaking API.
    for eng_id in ("cohere_stt", "libra_tts", "whisper"):
        spec = ENGINE_SPECS[eng_id]
        cpu_resolved = spec.resolve_for_hardware(has_cuda=False, is_apple_silicon=False, force_cpu=True)
        gpu_resolved = spec.resolve_for_hardware(has_cuda=True, is_apple_silicon=False, force_cpu=False)
        assert any("tokenizers" in pkg and "<1.0" in pkg for pkg in cpu_resolved.packages), eng_id
        assert any("tokenizers" in pkg and "<1.0" in pkg for pkg in gpu_resolved.packages), eng_id

    # libra_worker compiles pre-existing tokenizers>=1.0 Tokenizer instances lacking .encode().
    class _CompiledFake:
        def encode(self, text: str, **_kw: Any) -> Any:
            return types.SimpleNamespace(ids=[1, 2])

    class _BuilderFake:
        def compile(self) -> _CompiledFake:
            return _CompiledFake()

    fake_tts = types.SimpleNamespace(front=types.SimpleNamespace(tok=types.SimpleNamespace(tok=_BuilderFake())))
    libra_worker._ensure_libra_tokenizer_compiled(fake_tts)
    assert hasattr(fake_tts.front.tok.tok, "encode")

    # Hybrid default stack install: STT on CPU, TTS on GPU (CUDA).
    def fake_runner(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    runtime = LocalEngineRuntime(
        root=tmp_path / "engines",
        runner=fake_runner,
        gpu_probe=lambda: True,
        apple_silicon_probe=lambda: False,
    )
    runtime.python_path = lambda _eng: Path(sys.executable)  # type: ignore[method-assign]
    runtime.ensure_uv = lambda: Path("/usr/bin/uv")  # type: ignore[method-assign]

    try:
        started = runtime.start_default_stack_install(
            device_mode="auto",
            engine_device_modes={"cohere_stt": "cpu", "libra_tts": "auto"},
        )
        assert started["state"] == "running"
        deadline = time.monotonic() + 15.0
        while runtime.default_stack_status()["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.05)

        final = runtime.default_stack_status()
        assert final["installed"] is True
        assert final["engine_device_modes"] == {"cohere_stt": "cpu", "libra_tts": "auto"}
        assert final["engines"]["cohere_stt"]["device_mode"] == "cpu"
        assert final["engines"]["libra_tts"]["device_mode"] == "auto"
        assert final["size_hint_hybrid"]

        # Route forwards engine_device_modes to runtime.
        recorded: list[tuple[str, dict[str, str] | None]] = []

        def fake_start(
            *,
            device_mode: str = "auto",
            engine_device_modes: dict[str, str] | None = None,
        ) -> dict[str, Any]:
            recorded.append((device_mode, engine_device_modes))
            return runtime.default_stack_status()

        runtime.start_default_stack_install = fake_start  # type: ignore[method-assign]
        app = FastAPI()
        register_live_voice_routes(app, runtime=runtime)
        client = TestClient(app)
        res = client.post(
            "/v1/live-voice/engines/default-stack/install",
            json={
                "device_mode": "auto",
                "engine_device_modes": {"cohere_stt": "cpu", "libra_tts": "auto"},
            },
        )
        assert res.status_code == 202
        assert recorded == [("auto", {"cohere_stt": "cpu", "libra_tts": "auto"})]
    finally:
        runtime.stop_all()
