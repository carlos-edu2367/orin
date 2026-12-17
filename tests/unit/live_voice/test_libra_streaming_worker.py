from __future__ import annotations

import base64
import contextlib
import sys
import threading
import types
from dataclasses import dataclass
from typing import Any

import numpy as np
import pytest

from agentos.live_voice.workers import libra_worker


class _FakeTensor:
    """Minimal NumPy-backed tensor shim so CUDA streaming tests run without PyTorch installed."""

    def __init__(self, arr: Any, dtype: Any = None, device: str = "cuda") -> None:
        if isinstance(arr, _FakeTensor):
            data = arr._arr.copy()
        else:
            data = np.asarray(arr)
        if dtype is not None:
            data = data.astype(dtype, copy=False)
        self._arr = data
        self.dtype = self._arr.dtype
        self.device = device

    @property
    def shape(self) -> tuple[int, ...]:
        return self._arr.shape

    def to(self, *args: Any, **kwargs: Any) -> _FakeTensor:
        dtype = kwargs.get("dtype")
        device = kwargs.get("device", self.device)
        for arg in args:
            if isinstance(arg, str):
                device = arg
            elif isinstance(arg, np.dtype) or arg in (np.int64, np.float32, np.bool_):
                dtype = arg
        return _FakeTensor(self._arr.astype(dtype, copy=False) if dtype is not None else self._arr.copy(), device=device)

    def detach(self) -> _FakeTensor:
        return self

    def clone(self) -> _FakeTensor:
        return _FakeTensor(self._arr.copy(), device=self.device)

    def clamp(self, *, min: int | float | None = None, max: int | float | None = None) -> _FakeTensor:  # noqa: A002
        return _FakeTensor(np.clip(self._arr, min, max), device=self.device)

    def cpu(self) -> _FakeTensor:
        return _FakeTensor(self._arr.copy(), device="cpu")

    def float(self) -> _FakeTensor:
        return _FakeTensor(self._arr.astype(np.float32), device=self.device)

    def numpy(self) -> np.ndarray:
        return self._arr.copy()

    def item(self) -> Any:
        return self._arr.item()

    def fill_(self, value: Any) -> _FakeTensor:
        self._arr.fill(value)
        return self

    def zero_(self) -> _FakeTensor:
        self._arr.fill(0)
        return self

    def copy_(self, other: Any) -> _FakeTensor:
        src = other._arr if isinstance(other, _FakeTensor) else np.asarray(other)
        self._arr[...] = src
        return self

    def __getitem__(self, idx: Any) -> _FakeTensor:
        return _FakeTensor(self._arr[idx], device=self.device)

    def __setitem__(self, idx: Any, val: Any) -> None:
        self._arr[idx] = val._arr if isinstance(val, _FakeTensor) else val

    def __mul__(self, other: Any) -> _FakeTensor:
        o = other._arr if isinstance(other, _FakeTensor) else other
        return _FakeTensor(self._arr * o, device=self.device)

    def __add__(self, other: Any) -> _FakeTensor:
        o = other._arr if isinstance(other, _FakeTensor) else other
        return _FakeTensor(self._arr + o, device=self.device)

    def __or__(self, other: Any) -> _FakeTensor:
        o = other._arr if isinstance(other, _FakeTensor) else other
        return _FakeTensor(self._arr | o, device=self.device)


def _install_fake_torch(monkeypatch: pytest.MonkeyPatch, *, initial_tf32: bool = True) -> types.SimpleNamespace:
    cudnn = types.SimpleNamespace(allow_tf32=initial_tf32)
    backends = types.SimpleNamespace(cudnn=cudnn)
    fake_torch = types.SimpleNamespace(
        long=np.int64,
        int64=np.int64,
        float32=np.float32,
        bool=np.bool_,
        backends=backends,
        inference_mode=contextlib.nullcontext,
        from_numpy=lambda arr: _FakeTensor(np.asarray(arr), device="cpu"),
        tensor=lambda data, dtype=None, device="cuda": _FakeTensor(data, dtype=dtype, device=device),
        ones=lambda *shape, dtype=np.float32, device="cuda": _FakeTensor(np.ones(shape, dtype=dtype), device=device),
        tril=lambda t: _FakeTensor(np.tril(t._arr), device=t.device),
        eye=lambda n, dtype=np.bool_, device="cuda": _FakeTensor(np.eye(n, dtype=dtype), device=device),
        arange=lambda n, device="cuda": _FakeTensor(np.arange(n, dtype=np.int64), device=device),
        stack=lambda items, dim=0: _FakeTensor(
            np.stack([i._arr for i in items], axis=dim),
            device=items[0].device if items else "cuda",
        ),
    )
    fake_nn_functional = types.SimpleNamespace(
        rms_norm=lambda x, _shape, _w, _eps: x,
    )
    fake_nn = types.SimpleNamespace(functional=fake_nn_functional)
    fake_torch.nn = fake_nn
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    monkeypatch.setitem(sys.modules, "torch.nn", fake_nn)
    monkeypatch.setitem(sys.modules, "torch.nn.functional", fake_nn_functional)
    return fake_torch


@dataclass
class _FakePrompt:
    text_ids: np.ndarray
    text_mask: np.ndarray
    codec_ids: np.ndarray
    codec_mask: np.ndarray

    def __len__(self) -> int:
        return int(self.text_ids.shape[0])


def _make_fake_cuda_tts(
    *,
    total_frames: int = 15,
    negative_code_on_frame: int | None = None,
    decode_raise_on_call: int | None = None,
    silent_after_frame: int | None = None,
    use_back_dec_aliases: bool = False,
) -> tuple[Any, dict[str, Any]]:
    telemetry: dict[str, Any] = {
        "frame_state_calls": [],
        "graph_replays": 0,
        "decode_calls": [],
        "frames_generated": 0,
    }

    class _FakeGraph:
        def __init__(self, st: Any, step_fn: Any) -> None:
            self._st = st
            self._step_fn = step_fn

        def replay(self) -> None:
            telemetry["graph_replays"] += 1
            self._step_fn(self._st)

    class _FakeState:
        def __init__(self, n: int, s_size: int) -> None:
            self.K = [_FakeTensor(np.zeros((n, 2, s_size, 4), dtype=np.float32))]
            self.V = [_FakeTensor(np.zeros((n, 2, s_size, 4), dtype=np.float32))]
            self.h = _FakeTensor(np.zeros((n, 4), dtype=np.float32))
            self.seen = _FakeTensor(np.zeros((n, 16), dtype=np.bool_))
            self.seed = _FakeTensor(np.zeros((n,), dtype=np.int64))
            self.frame = _FakeTensor(np.zeros((n,), dtype=np.int64))
            self.pos = _FakeTensor(np.zeros((n,), dtype=np.int64))
            self.codes = _FakeTensor(np.zeros((n, 16), dtype=np.int64))
            self.eos = _FakeTensor(np.zeros((n,), dtype=np.bool_))
            self.graph: Any = None

    class _FakeTalker:
        layers = [object()]
        norm = _FakeTensor(np.ones((4,), dtype=np.float32))
        eps = 1e-6

        def rope(self, pos: Any) -> tuple[Any, Any]:
            return pos, pos

        def layer(self, idx: int, x: Any, _cs: Any, kv_write: Any, _mask: Any) -> Any:
            p_len = x.shape[1]
            k = _FakeTensor(np.zeros((1, 2, p_len, 4), dtype=np.float32))
            v = _FakeTensor(np.zeros((1, 2, p_len, 4), dtype=np.float32))
            kv_write(idx, k, v)
            return x

    class _FakeDecoder:
        device = "cuda"
        params = {"head": {}, "body": {}}
        c = {"codebook_size": 2048}

        def initial_state(self) -> dict[str, int]:
            return {"frames_seen": 0}

        def aux(self, start: int, n: int) -> tuple[int, int, int]:
            return start, n, start + n

        def _decode_step(
            self,
            _params: Any,
            state: dict[str, int],
            codes: _FakeTensor,
            cos: int,
            sin: int,
            _mask: int,
            _cfg: Any,
        ) -> tuple[_FakeTensor, dict[str, int]]:
            import torch  # type: ignore[import-not-found]

            call_idx = len(telemetry["decode_calls"])
            telemetry["decode_calls"].append(
                {
                    "start": cos,
                    "n_frames": sin,
                    "shape": codes.shape,
                    "dtype": codes.dtype,
                    "min_code": int(np.min(codes._arr)),
                    "allow_tf32_during_decode": bool(torch.backends.cudnn.allow_tf32),
                }
            )
            if decode_raise_on_call is not None and call_idx == decode_raise_on_call:
                raise RuntimeError("injected decode error")

            samples_per_frame = 1920
            out_chunks: list[np.ndarray] = []
            for local_f in range(sin):
                global_f = state["frames_seen"] + local_f
                if silent_after_frame is not None and global_f >= silent_after_frame:
                    out_chunks.append(np.zeros(samples_per_frame, dtype=np.float32))
                else:
                    t = np.linspace(0.0, 0.08, samples_per_frame, endpoint=False, dtype=np.float32)
                    out_chunks.append((0.25 * np.sin(2.0 * np.pi * 300.0 * t)).astype(np.float32))
            wav = np.concatenate(out_chunks)[None, :]
            return _FakeTensor(wav, dtype=np.float32), {"frames_seen": state["frames_seen"] + sin}

    class _FakeBackend:
        device = "cuda"
        dtype = np.float32
        talker = _FakeTalker()

        def __init__(self) -> None:
            self.decoder = _FakeDecoder()
            self._frames: dict[tuple[int, int], _FakeState] = {}

        def _rms(self, x: Any, _w: Any, _eps: float) -> Any:
            return x

        def text_embed(self, ti: _FakeTensor) -> _FakeTensor:
            return _FakeTensor(np.ones((ti.shape[0], ti.shape[1], 4), dtype=np.float32))

        def codec_emb(self, ci: _FakeTensor) -> _FakeTensor:
            return _FakeTensor(np.ones((ci.shape[0], ci.shape[1], 4), dtype=np.float32))

        def _frame_state(self, n: int, s_size: int, _sampling: Any) -> _FakeState:
            telemetry["frame_state_calls"].append((n, s_size))
            key = (n, s_size)
            if key not in self._frames:
                st = _FakeState(n, s_size)
                st.graph = _FakeGraph(st, lambda s: self._step(s, _sampling))
                self._frames[key] = st
            return self._frames[key]

        def _step(self, st: _FakeState, _sampling: Any) -> None:
            f_idx = int(st.frame[0].item())
            if f_idx >= total_frames:
                st.eos.fill_(True)
                return
            telemetry["frames_generated"] += 1
            st.eos.fill_(False)
            row = np.full((1, 16), f_idx + 1, dtype=np.int64)
            if negative_code_on_frame is not None and f_idx == negative_code_on_frame:
                row[0, 3] = -7
            st.codes.copy_(row)

    class _FakeFront:
        @staticmethod
        def utterances(text: str, _lang: str) -> list[str]:
            return [p.strip() for p in text.split("|") if p.strip()]

        @staticmethod
        def encode(text: str, _lang: str) -> list[int]:
            return [10] * max(4, min(20, len(text)))

    class _FakeTok:
        @staticmethod
        def encode_style(instruction: str) -> list[int]:
            return [1, 2] if instruction else []

    class _FakeCfg:
        default_voice = "sofia"
        sample_rate = 24000
        frame_rate = 12.5
        max_frames = 800
        sampling = types.SimpleNamespace(min_new_frames=2)

        @staticmethod
        def style_text(style: str | None, pace: str | None = None) -> str | None:
            if style is None and pace is not None:
                raise ValueError("pace needs a style")
            if style is None:
                return None
            return f"{style},{pace}" if pace else style

        @staticmethod
        def language(_lang: str) -> dict[str, Any]:
            return {"chars_per_second": 12.0, "id": 1}

    backend_inst = _FakeBackend()
    tts = types.SimpleNamespace(
        backend_name="cuda",
        voices=libra_worker.VOICES,
        styles=libra_worker.STYLES,
        tags=libra_worker.INLINE_TAGS,
        front=_FakeFront(),
        cfg=_FakeCfg(),
        tok=_FakeTok(),
        _build_prompt=lambda _cfg, ids, _v, _l, _s: _FakePrompt(
            text_ids=np.array(ids, dtype=np.int32),
            text_mask=np.ones(len(ids), dtype=bool),
            codec_ids=np.zeros(len(ids), dtype=np.int32),
            codec_mask=np.ones(len(ids), dtype=bool),
        ),
    )
    if use_back_dec_aliases:
        tts.back = backend_inst
        tts.dec = backend_inst.decoder
    else:
        tts.backend = backend_inst
    return tts, telemetry


def test_can_stream_torch_cuda_feature_detection() -> None:
    tts_cuda, _ = _make_fake_cuda_tts()
    assert libra_worker._can_stream_torch_cuda(tts_cuda) is True

    tts_alias, _ = _make_fake_cuda_tts(use_back_dec_aliases=True)
    assert libra_worker._can_stream_torch_cuda(tts_alias) is True

    tts_onnx = types.SimpleNamespace(backend_name="onnx", backend=tts_cuda.backend, front=tts_cuda.front, cfg=tts_cuda.cfg)
    assert libra_worker._can_stream_torch_cuda(tts_onnx) is False

    tts_mlx = types.SimpleNamespace(backend_name="mlx", backend=tts_cuda.backend, front=tts_cuda.front, cfg=tts_cuda.cfg)
    assert libra_worker._can_stream_torch_cuda(tts_mlx) is False

    assert libra_worker._can_stream_torch_cuda(types.SimpleNamespace(synthesize=lambda t: t)) is False


def test_compute_stream_cap_and_s_prevents_cuda_graph_eviction() -> None:
    # Any prompt_len < 380 must keep S strictly inside {256, 512} to avoid GRAPHS=2 LRU thrashing.
    for prompt_len in (20, 60, 150, 250, 350, 379):
        cap, s_size = libra_worker._compute_stream_cap_and_s(
            prompt_len=prompt_len,
            est_frames=220.0,
            max_frames=1200,
        )
        assert cap <= 512 - prompt_len - 1
        assert s_size in {256, 512}

    # Short utterance fits in S=256.
    cap_short, s_short = libra_worker._compute_stream_cap_and_s(prompt_len=24, est_frames=10.0, max_frames=800)
    assert s_short == 256
    assert cap_short == 100

    # Very long prompt (>= 380) is allowed to exceed 512 cleanly.
    _cap_long, s_long = libra_worker._compute_stream_cap_and_s(prompt_len=400, est_frames=120.0, max_frames=800)
    assert s_long > 512


def test_stream_libra_cuda_emits_first_subchunk_early_causal_and_restores_tf32(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_torch = _install_fake_torch(monkeypatch, initial_tf32=True)
    tts, tel = _make_fake_cuda_tts(total_frames=15, negative_code_on_frame=2)

    params = libra_worker.resolve_libra_params(
        {"text": "Olá, tudo bem por aí?", "voice": "sofia", "language": "pt-BR", "pace": "fast"}
    )
    chunks = list(libra_worker._stream_libra_cuda(tts, params["text"], params, cancel_event=None))

    # 15 frames -> [3, 8, 4] causal sub-chunks!
    assert len(chunks) == 3
    assert [c["sub_chunk_index"] for c in chunks] == [0, 1, 2]
    assert [c["is_first_sub_chunk"] for c in chunks] == [True, False, False]
    assert [c["is_final_sub_chunk"] for c in chunks] == [False, False, True]
    assert [c["frames_decoded"] for c in chunks] == [3, 11, 15]
    assert [d["n_frames"] for d in tel["decode_calls"]] == [3, 8, 4]
    assert [d["start"] for d in tel["decode_calls"]] == [0, 3, 11]

    # Codes must be int64 and clamped >= 0; cudnn.allow_tf32 False during decode and restored to True after.
    assert all(d["dtype"] == np.int64 for d in tel["decode_calls"])
    assert all(d["min_code"] >= 0 for d in tel["decode_calls"])
    assert all(d["allow_tf32_during_decode"] is False for d in tel["decode_calls"])
    assert fake_torch.backends.cudnn.allow_tf32 is True
    assert tel["graph_replays"] == 16  # 15 frames + 1 EOS step


def test_stream_libra_cuda_restores_tf32_on_decode_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_torch = _install_fake_torch(monkeypatch, initial_tf32=True)
    tts, _tel = _make_fake_cuda_tts(total_frames=10, decode_raise_on_call=0)
    params = libra_worker.resolve_libra_params({"text": "Teste erro decode.", "language": "pt"})

    with pytest.raises(RuntimeError, match="injected decode error"):
        list(libra_worker._stream_libra_cuda(tts, params["text"], params))

    assert fake_torch.backends.cudnn.allow_tf32 is True


def test_stream_libra_cuda_midstream_cancel_stops_immediately(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_torch(monkeypatch, initial_tf32=True)
    tts, tel = _make_fake_cuda_tts(total_frames=60)
    cancel_ev = threading.Event()
    params = libra_worker.resolve_libra_params({"text": "Uma frase longa para cancelar no meio.", "language": "pt"})

    received: list[dict[str, Any]] = []
    for sub in libra_worker._stream_libra_cuda(tts, params["text"], params, cancel_event=cancel_ev):
        received.append(sub)
        if len(received) == 1:
            cancel_ev.set()

    assert len(received) == 1
    assert received[0]["is_first_sub_chunk"] is True
    assert received[0]["is_final_sub_chunk"] is False
    # Cancelled immediately after first sub-chunk (exact FIRST_STREAM_FRAMES = 4 frames generated).
    assert tel["frames_generated"] == libra_worker.FIRST_STREAM_FRAMES


def test_stream_libra_cuda_early_silence_cutoff_trims_silent_tail(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_torch(monkeypatch, initial_tf32=True)
    # 4 voiced frames followed by long silent tail (never hitting EOS up to 80 frames).
    tts, tel = _make_fake_cuda_tts(total_frames=80, silent_after_frame=4)
    params = libra_worker.resolve_libra_params({"text": "Oi.", "language": "pt"})

    chunks = list(libra_worker._stream_libra_cuda(tts, params["text"], params))
    assert len(chunks) >= 2
    assert chunks[0]["is_first_sub_chunk"] is True
    assert chunks[-1]["is_final_sub_chunk"] is True
    # Stopped early via silent_s=1.5 (~19 silent frames) well before cap / 80 frames!
    assert tel["frames_generated"] < 35


def test_load_warms_up_both_s256_and_s512_cuda_graphs(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_torch(monkeypatch, initial_tf32=True)
    tts, tel = _make_fake_cuda_tts(total_frames=3)
    monkeypatch.setattr(libra_worker, "_get_tts", lambda: tts)
    monkeypatch.setattr(libra_worker, "_backend", "cuda")
    monkeypatch.setattr(libra_worker, "_device", "cuda")

    res = libra_worker.load({})
    assert res["streaming_cuda"] is True
    warmed_sizes = {s_size for _n, s_size in tel["frame_state_calls"]}
    assert 256 in warmed_sizes
    assert 512 in warmed_sizes


def test_synthesize_stream_emits_subchunk_metadata_across_all_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_torch(monkeypatch, initial_tf32=True)

    # Path 1: CUDA frame streaming + mid-stream epoch cancellation
    tts_cuda, tel = _make_fake_cuda_tts(total_frames=14)
    tracker = libra_worker.CancelTracker()
    monkeypatch.setattr(libra_worker, "_get_tts", lambda: tts_cuda)
    monkeypatch.setattr(libra_worker, "_cancel_tracker", tracker)

    emitted_cuda: list[dict[str, Any]] = []
    res_cuda = libra_worker.synthesize_stream(
        {"text": "Primeira frase.", "voice": "sofia", "language": "pt", "pace": "fast", "epoch": 1},
        emitted_cuda.append,
    )
    assert res_cuda["cancelled"] is False
    assert len(emitted_cuda) == 3  # 4 + 8 + 2 frames
    assert [c["sub_chunk_index"] for c in emitted_cuda] == [0, 1, 2]
    assert [c["chunk_index"] for c in emitted_cuda] == [0, 1, 2]
    assert [c["is_first_sub_chunk"] for c in emitted_cuda] == [True, False, False]
    assert [c["is_final_sub_chunk"] for c in emitted_cuda] == [False, False, True]
    assert emitted_cuda[0]["style"] == "calm"
    assert emitted_cuda[0]["pace"] == "fast"
    assert len(base64.b64decode(emitted_cuda[0]["pcm_base64"])) > 0
    assert tel["graph_replays"] == 15

    # Path 2: Future tts.stream() fallback
    class _StreamFallbackTTS:
        voices = libra_worker.VOICES
        styles = libra_worker.STYLES

        def stream(self, _text: str, **_kw: Any) -> Any:
            yield np.full(480, 0.1, dtype=np.float32)
            yield np.full(480, 0.2, dtype=np.float32)

    monkeypatch.setattr(libra_worker, "_get_tts", lambda: _StreamFallbackTTS())
    emitted_stream: list[dict[str, Any]] = []
    res_stream = libra_worker.synthesize_stream(
        {"text": "Olá mundo.", "language": "pt", "epoch": 2},
        emitted_stream.append,
    )
    assert res_stream["cancelled"] is False
    assert [c["sub_chunk_index"] for c in emitted_stream] == [0, 1]
    assert [c["is_first_sub_chunk"] for c in emitted_stream] == [True, False]
    assert [c["is_final_sub_chunk"] for c in emitted_stream] == [False, True]

    # Path 3: Legacy _call_tts_synthesize() fallback (ONNX/CPU)
    class _SyncFallbackTTS:
        voices = libra_worker.VOICES
        styles = libra_worker.STYLES

        def synthesize(self, _text: str, **_kw: Any) -> np.ndarray:
            return np.full(960, 0.15, dtype=np.float32)

    monkeypatch.setattr(libra_worker, "_get_tts", lambda: _SyncFallbackTTS())
    emitted_sync: list[dict[str, Any]] = []
    res_sync = libra_worker.synthesize_stream(
        {"text": "Oi.", "language": "pt", "epoch": 3},
        emitted_sync.append,
    )
    assert res_sync["cancelled"] is False
    assert len(emitted_sync) == 1
    assert emitted_sync[0]["sub_chunk_index"] == 0
    assert emitted_sync[0]["is_first_sub_chunk"] is True
    assert emitted_sync[0]["is_final_sub_chunk"] is True


def test_resolve_libra_language_conservative_ptbr_with_english_tech_terms() -> None:
    # Mixed PT-BR + English engineering/DevOps terms stay PT-BR
    assert (
        libra_worker.resolve_libra_language(
            "auto",
            "Vamos rodar o build with Docker and check the logs no servidor.",
            default_language="pt",
        )
        == "pt"
    )
    assert (
        libra_worker.resolve_libra_language(
            "auto",
            "Configuração de timeout for the worker",
            default_language="pt",
        )
        == "pt"
    )
    assert (
        libra_worker.resolve_libra_language(
            "auto",
            "O cache do Redis with TTL",
            default_language="pt",
        )
        == "pt"
    )
    assert (
        libra_worker.resolve_libra_language(
            "auto",
            "Pode fazer o deploy for production with the new API",
            default_language="pt",
        )
        == "pt"
    )

    # Pure English / Spanish / French still resolve accurately
    assert libra_worker.resolve_libra_language("auto", "Hello, how are you doing today?") == "en"
    assert libra_worker.resolve_libra_language("auto", "Hola, ¿cómo estás hoy?") == "es"
    assert libra_worker.resolve_libra_language("auto", "Bonjour, merci beaucoup") == "fr"
