"""Isolated local voice engines: install on demand, run as warm worker processes.

Each engine (Whisper, Kokoro, Chatterbox) lives in its own virtual environment
under ``~/.orin/voice-engines/<engine>``, created by ``uv``. Orin's own
interpreter is never modified: Chatterbox pins torch/transformers/gradio
versions that would otherwise replace the backend's dependencies, and a frozen
release (``orin.exe``) cannot install packages into itself at all. ``uv`` is
used from PATH, or downloaded once as a standalone binary.

A worker is a small script (``agentos/live_voice/workers``) speaking one JSON
object per line over stdin/stdout. It is started on first use and kept warm so
models stay loaded in VRAM between utterances.
"""
from __future__ import annotations

import base64
import io
import itertools
import json
import logging
import os
import platform
import queue
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

_HostPath = type(Path())

import httpx

from agentos.settings.paths import orin_user_dir

_LOGGER = logging.getLogger("agentos.live_voice.local_runtime")

UV_VERSION = "0.13.6"
PYTORCH_CUDA_INDEX = "https://download.pytorch.org/whl/cu126"
LIBRA_TTS_REPO_URL = "https://github.com/ekambrar100/Libra-TTS/archive/700cd13010f71a99f0ae8e84910351fcafff9fe7.zip"
COHERE_STT_HF_REPO = "CohereLabs/cohere-transcribe-2.0-nano"
COHERE_STT_ONNX_HF_REPO = "whisperian/cohere-transcribe-2.0-nano-onnx"
DEFAULT_STACK_ENGINES: tuple[str, ...] = ("cohere_stt", "libra_tts")
DEFAULT_STACK_SIZE_HINT_CPU = "~2,1 GB (CPU ONNX, 0 VRAM)"
DEFAULT_STACK_SIZE_HINT_GPU = "~6,9 GB (GPU CUDA)"
DEFAULT_STACK_SIZE_HINT_HYBRID = "~3,9 GB (STT CPU · TTS GPU)"

DeviceMode = Literal["auto", "cpu"]


def _normalize_device_mode(raw: Any) -> DeviceMode:
    return "cpu" if str(raw or "").strip().lower() == "cpu" else "auto"

LIBRA_VOICES: tuple[str, ...] = ("nina", "sofia", "aliya", "maya", "omar", "jon", "bob", "sam")
LIBRA_STYLES: tuple[str, ...] = (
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
LIBRA_PACES: tuple[str, ...] = ("slow", "normal", "fast")
LIBRA_DEFAULT_VOICE = "sofia"

INSTALL_STEP_PERCENTS: dict[str, int] = {
    "preparando": 5,
    "preparing": 5,
    "uv": 15,
    "python": 30,
    "packages": 60,
    "download": 75,
    "warmup": 90,
    "installed": 100,
}

KOKORO_MODEL_FILES = (
    ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/kokoro-v1.0.onnx", "kokoro-v1.0.onnx"),
    ("https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.1/voices-v1.0.bin", "voices-v1.0.bin"),
)
WORKERS_DIR = Path(__file__).resolve().parent / "workers"
VOICE_CLIP_EXTENSIONS = (".wav", ".mp3", ".flac", ".ogg", ".m4a")
MAX_VOICE_CLIP_BYTES = 12 * 1024 * 1024
INSTALL_TIMEOUT_SECONDS = 3600
REQUEST_TIMEOUT_SECONDS = {
    "load": 1800.0,
    "transcribe": 120.0,
    "transcribe_partial": 30.0,
    "synthesize": 180.0,
    "synthesize_stream": 180.0,
}
_WINDOWS_MSVC_DLL_GLOBS = (
    "msvcp140*.dll",
    "vcomp140*.dll",
    "concrt140*.dll",
    "vcruntime140*.dll",
    "vcamp140*.dll",
    "vccorlib140*.dll",
)

# Voices shipped in Kokoro v1.0's voices-v1.0.bin; Brazilian Portuguese first.
KOKORO_VOICES: tuple[str, ...] = (
    "pf_dora", "pm_alex", "pm_santa",
    "af_alloy", "af_aoede", "af_bella", "af_heart", "af_jessica", "af_kore", "af_nicole", "af_nova",
    "af_river", "af_sarah", "af_sky", "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam",
    "am_michael", "am_onyx", "am_puck", "am_santa", "bf_alice", "bf_emma", "bf_isabella", "bf_lily",
    "bm_daniel", "bm_fable", "bm_george", "bm_lewis", "ef_dora", "em_alex", "em_santa", "ff_siwis",
    "hf_alpha", "hf_beta", "hm_omega", "hm_psi", "if_sara", "im_nicola", "jf_alpha", "jf_gongitsune",
    "jf_nezumi", "jf_tebukuro", "jm_kumo", "zf_xiaobei", "zf_xiaoni", "zf_xiaoxiao", "zf_xiaoyi",
    "zm_yunjian", "zm_yunxi", "zm_yunxia", "zm_yunyang",
)


class LocalEngineError(RuntimeError):
    """A local engine is missing or failed; the message is safe to show the person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ResolvedEngineBackend:
    packages: tuple[str, ...]
    torch_cuda_index: bool
    size_hint: str
    backend_kind: str  # "cuda" | "mlx" | "onnx" | "cpu"


@dataclass(frozen=True, slots=True)
class EngineSpec:
    id: str
    label: str
    worker: str
    packages: tuple[str, ...]
    cuda_packages: tuple[str, ...] = ()
    torch_cuda_index: bool = False
    downloads: tuple[tuple[str, str], ...] = ()
    size_hint: str = ""
    python: str = "3.12"
    cuda_only_packages: tuple[str, ...] | None = None
    mlx_packages: tuple[str, ...] | None = None
    onnx_packages: tuple[str, ...] | None = None
    cuda_size_hint: str = ""
    mlx_size_hint: str = ""
    onnx_size_hint: str = ""
    default_backend_kind: str = "cpu"

    def resolve_for_hardware(
        self,
        *,
        has_cuda: bool,
        is_apple_silicon: bool = False,
        force_cpu: bool = False,
    ) -> ResolvedEngineBackend:
        effective_cuda = False if force_cpu else has_cuda
        effective_apple_silicon = False if force_cpu else is_apple_silicon
        if effective_cuda:
            if self.cuda_only_packages is not None:
                return ResolvedEngineBackend(
                    packages=self.cuda_only_packages,
                    torch_cuda_index=self.torch_cuda_index,
                    size_hint=self.cuda_size_hint or self.size_hint,
                    backend_kind="cuda",
                )
            return ResolvedEngineBackend(
                packages=self.packages + self.cuda_packages,
                torch_cuda_index=self.torch_cuda_index,
                size_hint=self.cuda_size_hint or self.size_hint,
                backend_kind="cuda" if (self.cuda_packages or self.torch_cuda_index) else self.default_backend_kind,
            )
        if effective_apple_silicon and self.mlx_packages is not None:
            return ResolvedEngineBackend(
                packages=self.mlx_packages,
                torch_cuda_index=False,
                size_hint=self.mlx_size_hint or self.size_hint,
                backend_kind="mlx",
            )
        if self.onnx_packages is not None:
            return ResolvedEngineBackend(
                packages=self.onnx_packages,
                torch_cuda_index=False,
                size_hint=self.onnx_size_hint or self.size_hint,
                backend_kind="onnx",
            )
        return ResolvedEngineBackend(
            packages=self.packages,
            torch_cuda_index=False,
            size_hint=self.size_hint,
            backend_kind=self.default_backend_kind,
        )


ENGINE_SPECS: dict[str, EngineSpec] = {
    "cohere_stt": EngineSpec(
        id="cohere_stt",
        label="Cohere Transcribe 2 Nano",
        worker="cohere_worker.py",
        packages=(
            "onnxruntime>=1.22.0",
            "numpy>=1.26",
            "tokenizers>=0.20,<1.0",
            "huggingface_hub>=0.24",
            "soundfile>=0.12",
        ),
        cuda_only_packages=(
            "transformers[torch,audio]>=5.27.0",
            "accelerate",
            "soundfile",
            "numpy",
            "onnxruntime>=1.22.0",
            "tokenizers>=0.20,<1.0",
            "huggingface_hub>=0.24",
        ),
        onnx_packages=(
            "onnxruntime>=1.22.0",
            "numpy>=1.26",
            "tokenizers>=0.20,<1.0",
            "huggingface_hub>=0.24",
            "soundfile>=0.12",
        ),
        torch_cuda_index=True,
        size_hint="~350 MB (CPU ONNX, sem PyTorch)",
        cuda_size_hint="~3,4 GB (GPU CUDA)",
        onnx_size_hint="~350 MB (CPU ONNX, sem PyTorch)",
        default_backend_kind="onnx",
    ),
    "libra_tts": EngineSpec(
        id="libra_tts",
        label="Libra-TTS",
        worker="libra_worker.py",
        packages=("tokenizers>=0.20,<1.0", f"libra-tts[onnx] @ {LIBRA_TTS_REPO_URL}"),
        cuda_only_packages=("torch", "tokenizers>=0.20,<1.0", f"libra-tts[cuda] @ {LIBRA_TTS_REPO_URL}"),
        mlx_packages=("tokenizers>=0.20,<1.0", f"libra-tts @ {LIBRA_TTS_REPO_URL}"),
        onnx_packages=("tokenizers>=0.20,<1.0", f"libra-tts[onnx] @ {LIBRA_TTS_REPO_URL}"),
        torch_cuda_index=True,
        size_hint="~1,7 GB (CPU ONNX)",
        cuda_size_hint="~3,5 GB (GPU CUDA)",
        mlx_size_hint="~1,1 GB (Apple Silicon MLX)",
        onnx_size_hint="~1,7 GB (CPU ONNX)",
        default_backend_kind="onnx",
    ),
    "whisper": EngineSpec(
        id="whisper",
        label="Whisper local",
        worker="whisper_worker.py",
        packages=("faster-whisper==1.2.1", "tokenizers>=0.20,<1.0"),
        # CTranslate2 loads cuBLAS/cuDNN at runtime; these wheels carry them.
        cuda_packages=("nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*"),
        size_hint="~1,6 GB com o modelo",
        default_backend_kind="cpu",
    ),
    "kokoro": EngineSpec(
        id="kokoro",
        label="Kokoro",
        worker="kokoro_worker.py",
        packages=("kokoro-onnx==0.6.1",),
        downloads=KOKORO_MODEL_FILES,
        size_hint="~400 MB",
        default_backend_kind="onnx",
    ),
    "chatterbox": EngineSpec(
        id="chatterbox",
        label="Chatterbox Multilingual",
        worker="chatterbox_worker.py",
        packages=("chatterbox-tts==0.1.7", "setuptools<81"),
        torch_cuda_index=True,
        size_hint="~6 GB com PyTorch e o modelo",
        default_backend_kind="cpu",
    ),
}


def nvidia_gpu_present() -> bool:
    if platform.system() == "Darwin":
        return False
    return shutil.which("nvidia-smi") is not None


def apple_silicon_present() -> bool:
    return platform.system() == "Darwin" and platform.machine().lower() in {"arm64", "aarch64"}


def _uv_asset() -> tuple[str, str]:
    machine = platform.machine().lower()
    arch = "aarch64" if machine in {"arm64", "aarch64"} else "x86_64"
    system = platform.system()
    if system == "Windows":
        return f"uv-{arch}-pc-windows-msvc.zip", "uv.exe"
    if system == "Darwin":
        return f"uv-{arch}-apple-darwin.tar.gz", "uv"
    return f"uv-{arch}-unknown-linux-gnu.tar.gz", "uv"


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@dataclass(slots=True)
class InstallJob:
    state: str = "idle"  # idle | running | installed | failed
    step: str = ""
    message: str = ""
    percent: int = 0
    started_at: float | None = None
    device_mode: DeviceMode = "auto"

    def to_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "step": self.step,
            "message": self.message,
            "percent": self.percent,
            "device_mode": self.device_mode,
        }


class WorkerProcess:
    """One warm worker, spoken to by one caller at a time, with non-blocking cancel."""

    def __init__(self, argv: list[str], *, log_path: Path, env: dict[str, str] | None = None) -> None:
        self._argv = argv
        self._log_path = log_path
        self._env = env
        self._proc: subprocess.Popen[str] | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._request_lock = threading.Lock()
        self._lock = self._request_lock  # backwards-compatible alias
        self._write_lock = threading.Lock()
        self._ids = itertools.count(1)

    def _start(self) -> None:
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(self._log_path, "a", encoding="utf-8")  # noqa: SIM115 - owned by the child for its lifetime
        env = {**os.environ, **(self._env or {}), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
        self._proc = subprocess.Popen(
            self._argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
            creationflags=_no_window(),
        )
        log.close()
        q: queue.Queue[str | None] = queue.Queue()
        self._lines = q
        stdout = self._proc.stdout
        assert stdout is not None

        def pump(target_q: queue.Queue[str | None] = q) -> None:
            for line in stdout:
                target_q.put(line)
            target_q.put(None)

        threading.Thread(target=pump, name="orin-voice-worker-stdout", daemon=True).start()
        ready = self._next_line(60.0)
        if not ready or '"ready"' not in ready:
            self.stop()
            raise LocalEngineError("local_engine_start_failed", "O motor de voz local não iniciou. Veja o log do motor.")

    def _next_line(self, timeout: float) -> str | None:
        try:
            return self._lines.get(timeout=timeout)
        except queue.Empty:
            return None

    def _write_json(self, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload) + "\n"
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.stdin is None:
                raise BrokenPipeError("worker stdin unavailable")
            proc.stdin.write(raw)
            proc.stdin.flush()

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def cancel(self, epoch: int, session_key: str = "default") -> bool:
        """Send a non-blocking cooperative cancel frame to the running worker.

        Uses ``_write_lock`` rather than ``_request_lock`` so cancellation reaches
        the worker immediately even while ``request`` or ``request_stream`` holds
        ``_request_lock``.
        """
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            return False
        try:
            self._write_json(
                {
                    "op": "cancel",
                    "epoch": int(epoch),
                    "session_key": str(session_key or "default"),
                }
            )
            return True
        except (BrokenPipeError, OSError, ValueError):
            return False

    def request(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        with self._request_lock:
            for attempt in range(2):
                if not self.alive():
                    self._start()
                request_id = next(self._ids)
                try:
                    self._write_json({**payload, "id": request_id})
                except (BrokenPipeError, OSError):
                    self.stop()
                    if attempt == 0:
                        continue
                    raise LocalEngineError("local_engine_crashed", "O motor de voz local parou inesperadamente.")
                deadline = time.monotonic() + timeout
                while True:
                    line = self._next_line(max(0.1, deadline - time.monotonic()))
                    if line is None:
                        timed_out = (time.monotonic() >= deadline) and self.alive()
                        self.stop()
                        if timed_out:
                            raise LocalEngineError("local_engine_timeout", "O motor de voz local demorou demais para responder.")
                        break  # crashed mid-request: retry once on a fresh process
                    try:
                        response = json.loads(line)
                    except ValueError:
                        continue
                    if response.get("id") != request_id:
                        continue
                    if not response.get("ok"):
                        raise LocalEngineError("local_engine_failed", str(response.get("error") or "falha no motor local"))
                    return response
            raise LocalEngineError("local_engine_crashed", "O motor de voz local parou inesperadamente. Veja o log do motor.")

    def request_stream(self, payload: dict[str, Any], timeout: float) -> Iterator[dict[str, Any]]:
        """Send a streaming request and yield each intermediate chunk as it arrives."""
        with self._request_lock:
            if not self.alive():
                self._start()
            request_id = next(self._ids)
            try:
                self._write_json({**payload, "id": request_id})
            except (BrokenPipeError, OSError):
                self.stop()
                self._start()
                try:
                    self._write_json({**payload, "id": request_id})
                except (BrokenPipeError, OSError) as exc:
                    self.stop()
                    raise LocalEngineError("local_engine_crashed", "O motor de voz local parou inesperadamente.") from exc

            finished = False
            raw_epoch = payload.get("epoch")
            session_key = str(payload.get("session_key") or "default")
            deadline = time.monotonic() + timeout
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self.stop()
                        finished = True
                        raise LocalEngineError("local_engine_timeout", "O motor de voz local demorou demais para responder.")
                    line = self._next_line(min(remaining, max(0.05, remaining)))
                    if line is None:
                        timed_out = (time.monotonic() >= deadline) and self.alive()
                        self.stop()
                        finished = True
                        if timed_out:
                            raise LocalEngineError("local_engine_timeout", "O motor de voz local demorou demais para responder.")
                        raise LocalEngineError("local_engine_crashed", "O motor de voz local parou inesperadamente.")
                    try:
                        response = json.loads(line)
                    except ValueError:
                        continue
                    if response.get("id") != request_id:
                        continue
                    if not response.get("ok"):
                        finished = True
                        raise LocalEngineError("local_engine_failed", str(response.get("error") or "falha no motor local"))
                    if response.get("stream"):
                        # Idle timeout: reset deadline on every received chunk.
                        deadline = time.monotonic() + timeout
                        chunk = response.get("chunk")
                        if isinstance(chunk, dict):
                            yield chunk
                        continue
                    if response.get("done"):
                        finished = True
                        return
            finally:
                if not finished and raw_epoch is not None:
                    self.cancel(int(raw_epoch), session_key=session_key)

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            with self._write_lock:
                if proc.stdin:
                    proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                pass
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass


@dataclass
class LocalEngineRuntime:
    root: Path = field(default_factory=lambda: orin_user_dir() / "voice-engines")
    downloader: Callable[[str, Path], None] | None = None
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    gpu_probe: Callable[[], bool] = nvidia_gpu_present
    apple_silicon_probe: Callable[[], bool] = apple_silicon_present
    _jobs: dict[str, InstallJob] = field(default_factory=dict)
    _workers: dict[str, WorkerProcess] = field(default_factory=dict)
    _engine_install_locks: dict[str, threading.Lock] = field(default_factory=dict)
    _prewarm_locks: dict[str, threading.Lock] = field(default_factory=dict)
    _warm_engines: set[str] = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _default_stack_running: bool = False

    def _install_lock_for(self, engine: str) -> threading.Lock:
        with self._lock:
            lock = self._engine_install_locks.get(engine)
            if lock is None:
                lock = threading.Lock()
                self._engine_install_locks[engine] = lock
            return lock

    def _prewarm_lock_for(self, engine: str) -> threading.Lock:
        with self._lock:
            lock = self._prewarm_locks.get(engine)
            if lock is None:
                lock = threading.Lock()
                self._prewarm_locks[engine] = lock
            return lock

    # ── layout ──
    def engine_dir(self, engine: str) -> Path:
        return self.root / engine

    def python_path(self, engine: str) -> Path:
        venv = self.engine_dir(engine) / "venv"
        return venv / "Scripts" / "python.exe" if os.name == "nt" else venv / "bin" / "python"

    def _marker(self, engine: str) -> Path:
        return self.engine_dir(engine) / "installed.json"

    def is_installed(self, engine: str) -> bool:
        return self._marker(engine).is_file() and self.python_path(engine).exists()

    def installed_info(self, engine: str) -> dict[str, Any]:
        try:
            return json.loads(self._marker(engine).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def resolve_engine_backend(self, engine: str, *, device_mode: str = "auto") -> ResolvedEngineBackend:
        spec = ENGINE_SPECS[engine]
        mode = _normalize_device_mode(device_mode)
        return spec.resolve_for_hardware(
            has_cuda=bool(self.gpu_probe()),
            is_apple_silicon=bool(self.apple_silicon_probe()),
            force_cpu=(mode == "cpu"),
        )

    def _needs_install_for_mode(self, engine: str, mode: DeviceMode) -> bool:
        if not self.is_installed(engine):
            return True
        installed_mode = _normalize_device_mode(self.installed_info(engine).get("device_mode"))
        return installed_mode != mode

    def _safe_rmtree(self, target_dir: Path) -> None:
        try:
            root_resolved = self.root.resolve()
            target_resolved = target_dir.resolve()
            is_inside = root_resolved == target_resolved.parent or root_resolved in target_resolved.parents
        except OSError:
            is_inside = False
        if not is_inside or not target_dir.exists():
            return
        last_exc: OSError | None = None
        for attempt in range(8):
            try:
                shutil.rmtree(target_dir)
                last_exc = None
                break
            except OSError as exc:
                last_exc = exc
                if attempt < 7:
                    time.sleep(0.1)
        if last_exc is not None and target_dir.exists():
            raise last_exc

    def status(self, engine: str) -> dict[str, Any]:
        spec = ENGINE_SPECS[engine]
        job = self._jobs.get(engine) or InstallJob()
        installed = self.is_installed(engine)
        state = "running" if job.state == "running" else ("installed" if installed else job.state)
        info = self.installed_info(engine) if installed else {}
        device_mode: DeviceMode = (
            _normalize_device_mode(job.device_mode)
            if state == "running"
            else _normalize_device_mode(info.get("device_mode"))
        )
        resolved = self.resolve_engine_backend(engine, device_mode=device_mode)
        resolved_cpu = spec.resolve_for_hardware(has_cuda=False, is_apple_silicon=False, force_cpu=True)
        resolved_gpu = spec.resolve_for_hardware(has_cuda=True, is_apple_silicon=False, force_cpu=False)
        if state == "installed":
            percent = 100
        elif state == "running":
            percent = int(job.percent or INSTALL_STEP_PERCENTS.get(job.step.lower(), 5))
        elif state == "failed":
            percent = int(job.percent or 0)
        else:
            percent = 0
        backend_kind = (
            str(info.get("backend_kind") or resolved.backend_kind)
            if (installed and state != "running")
            else resolved.backend_kind
        )
        return {
            "engine": engine,
            "label": spec.label,
            "installed": installed,
            "state": state,
            "step": job.step if state == "running" else "",
            "message": job.message,
            "percent": percent,
            "device": info.get("device"),
            "device_mode": device_mode,
            "backend_kind": backend_kind,
            "size_hint": resolved.size_hint or spec.size_hint,
            "size_hint_cpu": resolved_cpu.size_hint or spec.size_hint,
            "size_hint_gpu": resolved_gpu.size_hint or spec.size_hint,
            "gpu": bool(self.gpu_probe()),
        }

    # ── install / uninstall ──
    def start_install(self, engine: str, *, device_mode: str = "auto") -> dict[str, Any]:
        if engine not in ENGINE_SPECS:
            raise KeyError(engine)
        mode = _normalize_device_mode(device_mode)
        with self._lock:
            job = self._jobs.setdefault(engine, InstallJob())
            if job.state == "running":
                return self.status(engine)
            job.state = "running"
            job.step = "Preparando"
            job.message = "Preparando a instalação…"
            job.percent = INSTALL_STEP_PERCENTS["preparando"]
            job.started_at = time.time()
            job.device_mode = mode
        threading.Thread(
            target=self._install,
            args=(engine,),
            kwargs={"device_mode": mode} if mode != "auto" else {},
            name=f"orin-install-{engine}",
            daemon=True,
        ).start()
        return self.status(engine)

    def uninstall(self, engine: str) -> dict[str, Any]:
        if engine not in ENGINE_SPECS:
            raise KeyError(engine)
        with self._lock:
            job = self._jobs.get(engine)
            install_lock = self._engine_install_locks.get(engine)
            installing_in_stack = (
                self._default_stack_running
                and engine in DEFAULT_STACK_ENGINES
                and not self.is_installed(engine)
            )
            if (
                (job is not None and job.state == "running")
                or installing_in_stack
                or (install_lock is not None and install_lock.locked())
            ):
                raise LocalEngineError(
                    "engine_install_in_progress",
                    "Aguarde a instalação terminar antes de remover este motor.",
                )
        self.stop_worker(engine)
        self._safe_rmtree(self.engine_dir(engine))
        with self._lock:
            self._jobs[engine] = InstallJob()
        return self.status(engine)

    def default_stack_status(self) -> dict[str, Any]:
        engines = {eng: self.status(eng) for eng in DEFAULT_STACK_ENGINES}
        installed = all(item["installed"] for item in engines.values())
        any_running = self._default_stack_running or any(item["state"] == "running" for item in engines.values())
        any_failed = any(item["state"] == "failed" for item in engines.values())
        if any_running:
            state = "running"
        elif installed:
            state = "installed"
        elif any_failed:
            state = "failed"
        else:
            state = "idle"
        running_items = [item for item in engines.values() if item["state"] == "running"]
        installed_items = [item for item in engines.values() if item["installed"]]
        if running_items:
            stack_device_mode: DeviceMode = (
                "cpu" if all(item["device_mode"] == "cpu" for item in running_items) else "auto"
            )
        elif installed_items:
            stack_device_mode = (
                "cpu" if all(item["device_mode"] == "cpu" for item in installed_items) else "auto"
            )
        else:
            stack_device_mode = "auto"
        percent = int(round(sum(int(item["percent"]) for item in engines.values()) / max(1, len(engines))))
        return {
            "installed": installed,
            "state": state,
            "percent": 100 if installed and not any_running else percent,
            "device_mode": stack_device_mode,
            "engine_device_modes": {eng: item["device_mode"] for eng, item in engines.items()},
            "size_hint_cpu": DEFAULT_STACK_SIZE_HINT_CPU,
            "size_hint_gpu": DEFAULT_STACK_SIZE_HINT_GPU,
            "size_hint_hybrid": DEFAULT_STACK_SIZE_HINT_HYBRID,
            "engines": engines,
        }

    def start_default_stack_install(
        self,
        *,
        device_mode: str = "auto",
        engine_device_modes: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        mode = _normalize_device_mode(device_mode)
        overrides = engine_device_modes if isinstance(engine_device_modes, dict) else {}
        per_engine_mode: dict[str, DeviceMode] = {
            eng: _normalize_device_mode(overrides.get(eng, mode))
            for eng in DEFAULT_STACK_ENGINES
        }
        with self._lock:
            if self._default_stack_running:
                return self.default_stack_status()
            already_running = [
                eng
                for eng in DEFAULT_STACK_ENGINES
                if self._jobs.get(eng) is not None and self._jobs[eng].state == "running"
            ]
            to_install = [
                eng
                for eng in DEFAULT_STACK_ENGINES
                if eng not in already_running and self._needs_install_for_mode(eng, per_engine_mode[eng])
            ]
            if not to_install and not already_running:
                return self.default_stack_status()
            self._default_stack_running = True
            for eng in to_install:
                job = self._jobs.setdefault(eng, InstallJob())
                job.state = "running"
                job.step = "Preparando"
                job.message = "Na fila para instalação da stack local padrão…"
                job.percent = INSTALL_STEP_PERCENTS["preparando"]
                job.started_at = time.time()
                job.device_mode = per_engine_mode[eng]

        def _install_stack() -> None:
            try:
                # Observe any engine already installing without launching a duplicate _install (C3).
                for eng in already_running:
                    with self._install_lock_for(eng):
                        pass
                for eng in to_install:
                    target_mode = per_engine_mode[eng]
                    if self._needs_install_for_mode(eng, target_mode):
                        if target_mode != "auto":
                            self._install(eng, device_mode=target_mode)
                        else:
                            self._install(eng)
            finally:
                with self._lock:
                    self._default_stack_running = False

        threading.Thread(
            target=_install_stack,
            name="orin-install-default-stack",
            daemon=True,
        ).start()
        return self.default_stack_status()

    def _step(self, engine: str, step: str, message: str) -> None:
        job = self._jobs.setdefault(engine, InstallJob(state="running"))
        job.step = step
        job.message = message
        pct = INSTALL_STEP_PERCENTS.get(step.strip().lower())
        if pct is not None:
            job.percent = pct

    def _run(self, argv: list[str], *, log: Path, timeout: float = INSTALL_TIMEOUT_SECONDS, env: dict[str, str] | None = None) -> None:
        completed = self.runner(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, **(env or {})},
            creationflags=_no_window(),
        )
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(f"$ {' '.join(argv)}\n{completed.stdout or ''}{completed.stderr or ''}\n")
        if completed.returncode != 0:
            tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or ["sem detalhes"]
            raise LocalEngineError("install_failed", f"Falhou: {tail[0][:240]}")

    def _find_uv_binary(self) -> Path | None:
        _, binary = _uv_asset()
        for candidate in (self.root / "tools" / binary, self.root / "tools" / "uv.exe"):
            if candidate.is_file():
                return candidate
        found = shutil.which("uv")
        return _HostPath(found) if found else None

    def _ensure_windows_msvc_runtime(self, engine_id: str, venv: Path) -> None:
        """Ensure ``msvc-runtime`` DLLs exist in ``venv`` and base Python on Windows.

        Standalone CPython distributions downloaded by ``uv`` do not ship ``msvcp140.dll``,
        ``msvcp140_1.dll``, ``vcomp140.dll``, or ``concrt140.dll``. When Windows lacks the
        system-wide VC++ Redistributable, native wheels (``ctranslate2.dll``, ``c10.dll``)
        fail with ``WinError 126``. Installing ``msvc-runtime`` and mirroring its DLLs into
        ``venv`` and the base Python ``home`` directory makes ``LoadLibraryExW`` resolve them
        directly from the application directory.
        """
        if os.name != "nt":
            return
        scripts = venv / "Scripts"
        pyvenv_cfg = venv / "pyvenv.cfg"
        has_msvcp = (scripts / "msvcp140.dll").is_file() or (venv / "msvcp140.dll").is_file()
        if not has_msvcp and pyvenv_cfg.is_file():
            uv = self._find_uv_binary()
            venv_python = scripts / "python.exe"
            if uv is not None and venv_python.is_file():
                env = {
                    **os.environ,
                    "UV_CACHE_DIR": str(self.root / "uv-cache"),
                    "UV_PYTHON_INSTALL_DIR": str(self.root / "python"),
                }
                argv = [str(uv), "pip", "install", "--python", str(venv_python), "msvc-runtime"]
                try:
                    self.runner(
                        argv,
                        capture_output=True,
                        text=True,
                        timeout=INSTALL_TIMEOUT_SECONDS,
                        check=False,
                        env=env,
                        creationflags=_no_window(),
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.debug("could not auto-install msvc-runtime for %s", engine_id, exc_info=True)

        source_dirs = [d for d in (scripts, venv) if d.is_dir()]
        if not source_dirs:
            return
        dll_files: list[Path] = []
        for src_dir in source_dirs:
            for pattern in _WINDOWS_MSVC_DLL_GLOBS:
                dll_files.extend(src_dir.glob(pattern))
        if not dll_files:
            return

        targets: list[Path] = [venv]
        if pyvenv_cfg.is_file():
            try:
                for raw_line in pyvenv_cfg.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if raw_line.strip().lower().startswith("home"):
                        _, _, val = raw_line.partition("=")
                        home_dir = _HostPath(val.strip())
                        if home_dir.is_dir() and home_dir not in targets:
                            targets.append(home_dir)
            except OSError:
                pass
        python_root = self.root / "python"
        if python_root.is_dir():
            for py_dir in python_root.glob("cpython-*"):
                if py_dir.is_dir() and py_dir not in targets:
                    targets.append(py_dir)

        for dll in dll_files:
            for target_dir in targets:
                dest = target_dir / dll.name
                if dest == dll or dest.is_file():
                    continue
                try:
                    shutil.copy2(dll, dest)
                except OSError:
                    pass

    def _install(self, engine: str, *, device_mode: str = "auto") -> None:
        spec = ENGINE_SPECS[engine]
        mode = _normalize_device_mode(device_mode)
        engine_dir = self.engine_dir(engine)
        log = engine_dir / "install.log"
        with self._install_lock_for(engine):
            try:
                job = self._jobs.setdefault(engine, InstallJob(state="running"))
                job.device_mode = mode
                prev_info = self.installed_info(engine)
                resolved = self.resolve_engine_backend(engine, device_mode=mode)
                prev_mode = _normalize_device_mode(prev_info.get("device_mode"))
                prev_backend = str(prev_info.get("backend_kind") or "").strip().lower()
                switched_backend = bool(prev_info) and (
                    prev_mode != mode or (bool(prev_backend) and prev_backend != resolved.backend_kind)
                )
                # Release any warm worker and locked Windows DLLs before touching the venv (M2).
                self.stop_worker(engine)
                engine_dir.mkdir(parents=True, exist_ok=True)
                self._marker(engine).unlink(missing_ok=True)
                venv_dir = engine_dir / "venv"
                if switched_backend and venv_dir.exists():
                    self._step(engine, "preparando", "Removendo ambiente anterior para trocar entre CPU e GPU…")
                    self._safe_rmtree(venv_dir)
                self._step(engine, "uv", "Preparando o gerenciador de pacotes (uv)…")
                uv = self.ensure_uv()
                env = {"UV_CACHE_DIR": str(self.root / "uv-cache"), "UV_PYTHON_INSTALL_DIR": str(self.root / "python")}
                python = self.python_path(engine)
                if not python.exists():
                    self._step(engine, "python", f"Criando um Python {spec.python} isolado…")
                    self._run([str(uv), "venv", "--python", spec.python, str(venv_dir)], log=log, env=env)
                packages = list(resolved.packages)
                if os.name == "nt" and "msvc-runtime" not in packages:
                    packages.append("msvc-runtime")
                if resolved.torch_cuda_index:
                    # Install CUDA PyTorch strictly from PyTorch CUDA index first so PyPI CPU torch never wins (H9).
                    self._step(engine, "packages", f"Instalando PyTorch CUDA para {spec.label}…")
                    torch_argv = [
                        str(uv),
                        "pip",
                        "install",
                        "--python",
                        str(python),
                        "--index-url",
                        PYTORCH_CUDA_INDEX,
                        "torch",
                    ]
                    self._run(torch_argv, log=log, env=env)
                remaining_packages = [
                    pkg for pkg in packages if not (resolved.torch_cuda_index and pkg.strip().lower() == "torch")
                ]
                argv = [str(uv), "pip", "install", "--python", str(python), *remaining_packages]
                if resolved.torch_cuda_index:
                    argv += ["--extra-index-url", PYTORCH_CUDA_INDEX, "--index-strategy", "unsafe-best-match"]
                self._step(engine, "packages", f"Instalando {spec.label} ({resolved.size_hint or spec.size_hint}) — pode levar alguns minutos…")
                self._run(argv, log=log, env=env)
                self._ensure_windows_msvc_runtime(engine, venv_dir)
                for url, name in spec.downloads:
                    target = engine_dir / name
                    if not target.is_file():
                        self._step(engine, "download", f"Baixando {name}…")
                        self._download(url, target)
                self._step(engine, "warmup", "Baixando o modelo e testando o motor (primeira vez demora)…")
                self.stop_worker(engine)
                response = self.worker(engine).request({"op": "load", "model": ""}, timeout=REQUEST_TIMEOUT_SECONDS["load"])
                backend_kind = str(response.get("backend") or resolved.backend_kind)
                info = {
                    "engine": engine,
                    "packages": packages,
                    "device": response.get("device"),
                    "backend_kind": backend_kind,
                    "device_mode": mode,
                    "installed_at": time.time(),
                }
                self._marker(engine).write_text(json.dumps(info), encoding="utf-8")
                job = self._jobs.setdefault(engine, InstallJob())
                job.state, job.step, job.percent = "installed", "", 100
                job.device_mode = mode
                device_label = "GPU" if response.get("device") in {"cuda", "mps", "mlx"} else "CPU"
                job.message = f"{spec.label} pronto ({device_label} · {backend_kind})."
            except Exception as exc:  # noqa: BLE001 - the job reports every failure
                _LOGGER.warning("voice engine %s install failed", engine, exc_info=True)
                job = self._jobs.setdefault(engine, InstallJob())
                job.state, job.step = "failed", ""
                job.message = exc.message if isinstance(exc, LocalEngineError) else f"A instalação falhou: {exc.__class__.__name__}. Veja {log}."
                self.stop_worker(engine)

    def ensure_uv(self) -> Path:
        found = shutil.which("uv")
        if found:
            return _HostPath(found)
        asset, binary = _uv_asset()
        target = self.root / "tools" / binary
        if target.is_file():
            return target
        target.parent.mkdir(parents=True, exist_ok=True)
        archive = target.parent / asset
        self._download(f"https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/{asset}", archive)
        data = archive.read_bytes()
        if asset.endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(data)) as bundle:
                member = next(name for name in bundle.namelist() if name.rsplit("/", 1)[-1] == binary)
                target.write_bytes(bundle.read(member))
        else:
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as bundle:
                member = next(item for item in bundle.getmembers() if item.name.rsplit("/", 1)[-1] == binary)
                extracted = bundle.extractfile(member)
                assert extracted is not None
                target.write_bytes(extracted.read())
        target.chmod(0o755)
        archive.unlink(missing_ok=True)
        return target

    def _download(self, url: str, target: Path) -> None:
        if self.downloader is not None:
            self.downloader(url, target)
            return
        partial = target.with_name(target.name + ".part")
        with httpx.stream("GET", url, follow_redirects=True, timeout=httpx.Timeout(60.0, read=300.0)) as response:
            response.raise_for_status()
            with open(partial, "wb") as handle:
                for chunk in response.iter_bytes(1 << 20):
                    handle.write(chunk)
        os.replace(partial, target)

    # ── workers ──
    def worker(self, engine: str) -> WorkerProcess:
        with self._lock:
            existing = self._workers.get(engine)
            if existing is not None:
                return existing
            venv = self.engine_dir(engine) / "venv"
            argv = [str(self.python_path(engine)), str(WORKERS_DIR / ENGINE_SPECS[engine].worker)]
            if engine in {"kokoro", "cohere_stt", "libra_tts"}:
                argv.append(str(self.engine_dir(engine)))
            # Redirect only HF_HUB_CACHE so HF_HOME and user's HF token remain intact (M7).
            env = {
                "HF_HUB_DISABLE_TELEMETRY": "1",
                "HF_HUB_CACHE": str(self.root / "hf-cache"),
            }
            info = self.installed_info(engine)
            job = self._jobs.get(engine)
            effective_mode = (
                _normalize_device_mode(info.get("device_mode"))
                if "device_mode" in info
                else (
                    _normalize_device_mode(job.device_mode)
                    if job is not None and job.state == "running"
                    else "auto"
                )
            )
            if effective_mode == "cpu":
                env["ORIN_VOICE_FORCE_CPU"] = "1"
                env["CUDA_VISIBLE_DEVICES"] = ""
            if not os.environ.get("HF_TOKEN") and not os.environ.get("HF_TOKEN_PATH"):
                default_token = _HostPath.home() / ".cache" / "huggingface" / "token"
                if default_token.is_file():
                    env["HF_TOKEN_PATH"] = str(default_token)
            if os.name == "nt":
                current_path = os.environ.get("PATH", "")
                prefix_paths = f"{venv / 'Scripts'}{os.pathsep}{venv}"
                env["PATH"] = f"{prefix_paths}{os.pathsep}{current_path}" if current_path else prefix_paths
            created = WorkerProcess(argv, log_path=self.engine_dir(engine) / "worker.log", env=env)
            self._workers[engine] = created
            return created

    def stop_worker(self, engine: str) -> None:
        with self._lock:
            worker = self._workers.pop(engine, None)
            self._warm_engines.discard(engine)
        if worker is not None:
            worker.stop()

    def stop_all(self) -> None:
        for engine in list(self._workers):
            self.stop_worker(engine)

    def is_engine_warm(self, name: str) -> bool:
        with self._lock:
            if name not in self._warm_engines:
                return False
            worker = self._workers.get(name)
            if worker is None or not worker.alive():
                self._warm_engines.discard(name)
                return False
            return True

    def prewarm_engine(self, name: str, **kwargs: Any) -> bool:
        """Idempotently start the isolated worker and invoke ``load`` if not already warm."""
        if name not in ENGINE_SPECS or not self.is_installed(name):
            return False
        if self.is_engine_warm(name):
            return True
        with self._prewarm_lock_for(name):
            if self.is_engine_warm(name):
                return True
            try:
                self.call(name, {"op": "load", **kwargs})
            except Exception:  # noqa: BLE001
                _LOGGER.debug("prewarm_engine(%s) failed", name, exc_info=True)
                return False
            with self._lock:
                self._warm_engines.add(name)
            return True

    def call(self, engine: str, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.is_installed(engine):
            raise LocalEngineError("local_engine_not_installed", f"{ENGINE_SPECS[engine].label} ainda não está instalado.")
        op = str(payload.get("op") or "")
        result = self.worker(engine).request(payload, timeout=REQUEST_TIMEOUT_SECONDS.get(op, 120.0))
        if op == "load":
            with self._lock:
                self._warm_engines.add(engine)
        return result

    def call_stream(self, engine: str, payload: dict[str, Any]) -> Iterator[dict[str, Any]]:
        if not self.is_installed(engine):
            raise LocalEngineError("local_engine_not_installed", f"{ENGINE_SPECS[engine].label} ainda não está instalado.")
        op = str(payload.get("op") or "")
        yield from self.worker(engine).request_stream(payload, timeout=REQUEST_TIMEOUT_SECONDS.get(op, 180.0))

    def cancel_engine(self, engine: str, epoch: int, *, session_key: str = "default") -> bool:
        with self._lock:
            worker = self._workers.get(engine)
        if worker is None or not worker.alive():
            return False
        return worker.cancel(epoch, session_key=session_key)

    def transcribe_cohere(
        self,
        pcm_bytes: bytes = b"",
        *,
        sample_rate: int = 16000,
        language: str = "auto",
        fallback_language: str = "pt",
        mode: str = "clean",
        return_timestamps: bool = False,
        audio_path: str | None = None,
        epoch: int | None = None,
        session_key: str = "default",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": "transcribe",
            "sample_rate": int(sample_rate or 16000),
            "language": str(language or "auto"),
            "fallback_language": str(fallback_language or "pt"),
            "mode": "verbatim" if str(mode or "").strip().lower() == "verbatim" else "clean",
            "return_timestamps": bool(return_timestamps),
            "session_key": str(session_key or "default"),
        }
        if audio_path:
            payload["audio_path"] = str(audio_path)
        else:
            payload["pcm_base64"] = base64.b64encode(pcm_bytes).decode("ascii")
        if epoch is not None:
            payload["epoch"] = int(epoch)
        return self.call("cohere_stt", payload)

    def transcribe_cohere_partial(
        self,
        pcm_bytes: bytes,
        *,
        sample_rate: int = 16000,
        language: str = "auto",
        fallback_language: str = "pt",
        epoch: int | None = None,
        session_key: str = "default",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": "transcribe_partial",
            "pcm_base64": base64.b64encode(pcm_bytes).decode("ascii"),
            "sample_rate": int(sample_rate or 16000),
            "language": str(language or "auto"),
            "fallback_language": str(fallback_language or "pt"),
            "session_key": str(session_key or "default"),
        }
        if epoch is not None:
            payload["epoch"] = int(epoch)
        return self.call("cohere_stt", payload)

    def synthesize_libra(
        self,
        text: str,
        *,
        voice: str = LIBRA_DEFAULT_VOICE,
        language: str = "pt",
        style: str | None = None,
        pace: str | None = None,
        speed: float = 1.0,
        seed: int = 0,
        epoch: int | None = None,
        session_key: str = "default",
        default_language: str = "pt",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": "synthesize",
            "text": str(text or ""),
            "voice": str(voice or LIBRA_DEFAULT_VOICE),
            "language": str(language or "pt"),
            "default_language": str(default_language or "pt"),
            "speed": float(speed or 1.0),
            "seed": int(seed or 0),
            "session_key": str(session_key or "default"),
        }
        if style:
            payload["style"] = str(style)
        if pace:
            payload["pace"] = str(pace)
        if epoch is not None:
            payload["epoch"] = int(epoch)
        return self.call("libra_tts", payload)

    def synthesize_libra_stream(
        self,
        text: str,
        *,
        voice: str = LIBRA_DEFAULT_VOICE,
        language: str = "pt",
        style: str | None = None,
        pace: str | None = None,
        speed: float = 1.0,
        seed: int = 0,
        epoch: int | None = None,
        session_key: str = "default",
        default_language: str = "pt",
    ) -> Iterator[dict[str, Any]]:
        payload: dict[str, Any] = {
            "op": "synthesize_stream",
            "text": str(text or ""),
            "voice": str(voice or LIBRA_DEFAULT_VOICE),
            "language": str(language or "pt"),
            "default_language": str(default_language or "pt"),
            "speed": float(speed or 1.0),
            "seed": int(seed or 0),
            "session_key": str(session_key or "default"),
        }
        if style:
            payload["style"] = str(style)
        if pace:
            payload["pace"] = str(pace)
        if epoch is not None:
            payload["epoch"] = int(epoch)
        for chunk in self.call_stream("libra_tts", payload):
            if isinstance(chunk, dict):
                normalized = dict(chunk)
                sub_idx = int(normalized.get("sub_chunk_index", 0) or 0)
                normalized["sub_chunk_index"] = sub_idx
                normalized.setdefault("is_first_sub_chunk", sub_idx == 0)
                normalized.setdefault("is_final_sub_chunk", True)
                yield normalized
            else:
                yield chunk

    # ── chatterbox voice clips ──
    def voice_clips_dir(self) -> Path:
        return self.engine_dir("chatterbox") / "voices"

    def list_voice_clips(self) -> list[dict[str, str]]:
        directory = self.voice_clips_dir()
        if not directory.is_dir():
            return []
        return [
            {"id": path.name, "name": path.stem}
            for path in sorted(directory.iterdir())
            if path.is_file() and path.suffix.lower() in VOICE_CLIP_EXTENSIONS
        ]

    def voice_clip_path(self, clip_id: str) -> Path | None:
        if not clip_id or "/" in clip_id or "\\" in clip_id or clip_id.startswith("."):
            return None
        path = self.voice_clips_dir() / clip_id
        return path if path.is_file() else None

    def save_voice_clip(self, name: str, filename: str, data_base64: str) -> dict[str, str]:
        suffix = Path(filename or "").suffix.lower()
        if suffix not in VOICE_CLIP_EXTENSIONS:
            raise ValueError("use um arquivo .wav, .mp3, .flac, .ogg ou .m4a")
        try:
            data = base64.b64decode(data_base64, validate=True)
        except ValueError as exc:
            raise ValueError("arquivo de áudio inválido") from exc
        if not data or len(data) > MAX_VOICE_CLIP_BYTES:
            raise ValueError("o clipe precisa ter até 12 MB")
        stem = re.sub(r"[^\w\- ]+", "", str(name or Path(filename).stem), flags=re.UNICODE).strip()[:40] or "voz"
        directory = self.voice_clips_dir()
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{stem}{suffix}"
        counter = 2
        while target.exists():
            target = directory / f"{stem} {counter}{suffix}"
            counter += 1
        target.write_bytes(data)
        return {"id": target.name, "name": target.stem}

    def delete_voice_clip(self, clip_id: str) -> bool:
        path = self.voice_clip_path(clip_id)
        if path is None:
            return False
        path.unlink()
        return True


_RUNTIME: LocalEngineRuntime | None = None


def local_runtime() -> LocalEngineRuntime:
    global _RUNTIME
    if _RUNTIME is None:
        _RUNTIME = LocalEngineRuntime()
    return _RUNTIME


__all__ = [
    "COHERE_STT_HF_REPO",
    "COHERE_STT_ONNX_HF_REPO",
    "DEFAULT_STACK_ENGINES",
    "DeviceMode",
    "ENGINE_SPECS",
    "EngineSpec",
    "KOKORO_VOICES",
    "LIBRA_DEFAULT_VOICE",
    "LIBRA_PACES",
    "LIBRA_STYLES",
    "LIBRA_TTS_REPO_URL",
    "LIBRA_VOICES",
    "LocalEngineError",
    "LocalEngineRuntime",
    "PYTORCH_CUDA_INDEX",
    "ResolvedEngineBackend",
    "WorkerProcess",
    "apple_silicon_present",
    "local_runtime",
    "nvidia_gpu_present",
]
