from __future__ import annotations

import base64
import json
import struct
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agentos.api.browser_control_routes import WebSocketAuthError
from agentos.api.contracts import ApplicationValidationError
from agentos.live_voice import dictation as dictation_mod
from agentos.live_voice.dictation import (
    LOCAL_SIDECAR_ALLOWED_MODELS,
    MAX_DICTATION_TOTAL_SECONDS,
    MAX_TRANSCRIBE_HTTP_PCM_BYTES,
    ROLLOVER_HARD_SECONDS,
    DictationSession,
    find_lowest_energy_split_byte,
    has_dictation_speech_energy,
    resolve_dictation_stt,
    trim_trailing_silence_pcm,
)
from agentos.live_voice.engines import CloudCredential, LocalWhisperEngine, VoiceEngineError
from agentos.live_voice.local_runtime import LocalEngineRuntime
from agentos.live_voice.session import register_live_voice_routes


def _voiced_pcm(duration_seconds: float, *, sample_rate: int = 16000, amplitude: int = 4096) -> bytes:
    """Generate deterministic non-silent mono PCM16 audio."""
    samples = int(round(duration_seconds * sample_rate))
    # Alternate positive/negative values so RMS == amplitude / 32768.0
    pair = struct.pack("<hh", amplitude, -amplitude)
    return pair * (samples // 2) + (struct.pack("<h", amplitude) if samples % 2 else b"")


def _silence_pcm(duration_seconds: float, *, sample_rate: int = 16000) -> bytes:
    samples = int(round(duration_seconds * sample_rate))
    return b"\x00\x00" * samples


def _make_runtime(root: Path, *installed_engines: str) -> LocalEngineRuntime:
    runtime = LocalEngineRuntime(
        root=root,
        gpu_probe=lambda: False,
        apple_silicon_probe=lambda: False,
    )
    runtime.python_path = lambda _eng: Path(sys.executable)  # type: ignore[method-assign]
    for engine in installed_engines:
        resolved = runtime.resolve_engine_backend(engine)
        runtime.engine_dir(engine).mkdir(parents=True, exist_ok=True)
        (runtime.engine_dir(engine) / "installed.json").write_text(
            json.dumps({"device": "cpu", "backend_kind": resolved.backend_kind}),
            encoding="utf-8",
        )
    return runtime


def _build_app(
    tmp_path: Path,
    *,
    installed_engines: tuple[str, ...] = ("cohere_stt",),
    services: Any = None,
    principal_for: Any = None,
    principal_for_websocket: Any = None,
) -> tuple[FastAPI, LocalEngineRuntime]:
    app = FastAPI()

    @app.exception_handler(ApplicationValidationError)
    async def _handle_validation(_req: Any, exc: ApplicationValidationError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    runtime = _make_runtime(tmp_path / "runtime", *installed_engines)
    register_live_voice_routes(
        app,
        services=services,
        principal_for=principal_for,
        principal_for_websocket=principal_for_websocket,
        runtime=runtime,
    )
    return app, runtime


# ===========================================================================
# 1. Pure Unit Tests: Speech Energy, Provider Resolution, DictationSession
# ===========================================================================


def test_speech_energy_filters_pure_silence_and_keeps_short_speech() -> None:
    assert has_dictation_speech_energy(b"", 16000) is False
    assert has_dictation_speech_energy(_silence_pcm(1.0), 16000) is False
    assert has_dictation_speech_energy(_voiced_pcm(0.5, amplitude=3000), 16000) is True
    # 0.1s speech buried inside 4.0s silence must still be kept via peak frame RMS
    mixed = _silence_pcm(2.0) + _voiced_pcm(0.1, amplitude=2500) + _silence_pcm(1.9)
    assert has_dictation_speech_energy(mixed, 16000) is True


def test_resolve_dictation_stt_priority_and_browser_only_error() -> None:
    caps_all = {
        "recommended_stt": "cohere_local",
        "stt": {
            "cohere_local": {"available": True, "model_id": "cohere-transcribe-2.0-nano"},
            "local_sidecar": {"available": True, "model_id": "faster-whisper-small-int8"},
            "openai": {"available": True, "model_id": "gpt-4o-mini-transcribe"},
            "openrouter": {"available": True, "model_id": "openai/whisper-large-v3-turbo"},
            "groq": {"available": True, "model_id": "whisper-large-v3-turbo"},
        },
    }
    r1 = resolve_dictation_stt(caps_all, stt_provider="auto", mode="verbatim", language="pt-BR")
    assert r1.provider == "cohere_local"
    assert r1.model_id == "cohere-transcribe-2.0-nano"
    assert r1.mode == "verbatim"
    assert r1.language == "pt-BR"

    # Explicit provider selection
    r2 = resolve_dictation_stt(caps_all, stt_provider="openai", stt_model="whisper-1")
    assert r2.provider == "openai"
    assert r2.model_id == "whisper-1"

    # Fallback priority when recommended_stt is missing/unavailable
    caps_openai_only = {
        "recommended_stt": "browser",
        "stt": {
            "cohere_local": {"available": False},
            "local_sidecar": {"available": False},
            "openai": {"available": True, "model_id": "gpt-4o-mini-transcribe"},
            "openrouter": {"available": True, "model_id": "openai/whisper-large-v3-turbo"},
            "groq": {"available": True, "model_id": "whisper-large-v3-turbo"},
        },
    }
    r3 = resolve_dictation_stt(caps_openai_only, stt_provider="auto")
    assert r3.provider == "openai"

    # Browser-only raises VoiceEngineError with exact actionable hint
    caps_browser_only = {
        "recommended_stt": "browser",
        "stt": {
            "cohere_local": {"available": False},
            "local_sidecar": {"available": False},
            "openai": {"available": False},
            "openrouter": {"available": False},
            "groq": {"available": False},
        },
    }
    with pytest.raises(VoiceEngineError) as exc_info:
        resolve_dictation_stt(caps_browser_only, stt_provider="auto")
    assert exc_info.value.code == "stt_not_available"
    assert "Cohere Transcribe 2 Nano" in (exc_info.value.hint or "")


def test_dictation_session_windowing_debounce_rollover_and_five_minute_cap() -> None:
    session = DictationSession(sample_rate=16000)
    assert session.max_total_seconds == MAX_DICTATION_TOTAL_SECONDS == 300

    # Debounce / coalescing checks
    assert session.should_run_partial(now=10.0) is False
    assert session.append_pcm(_voiced_pcm(0.30)) is True
    assert session.should_run_partial(now=10.0) is False  # < 0.45s initial
    assert session.append_pcm(_voiced_pcm(0.20)) is True  # total 0.50s
    assert session.should_run_partial(now=10.0) is True

    # Mark partial dispatched
    session.last_partial_at = 10.0
    session.last_partial_audio_bytes = session.total_audio_bytes
    session.partial_in_flight = True
    assert session.should_run_partial(now=15.0) is False  # in-flight guard

    session.partial_in_flight = False
    assert session.append_pcm(_voiced_pcm(0.60)) is True
    assert session.should_run_partial(now=10.50) is False  # < 0.85s debounce
    assert session.should_run_partial(now=10.90) is True   # >= 0.85s and >= 0.55s new audio

    # Rollover splits inside the lowest-energy silence gap in the last 6s
    rollover_session = DictationSession(sample_rate=16000)
    # 22.0s speech + 1.0s silence (22s..23s) + 3.0s speech (23s..26s) => total 26.0s
    audio = _voiced_pcm(22.0, amplitude=5000) + _silence_pcm(1.0) + _voiced_pcm(3.0, amplitude=5000)
    assert rollover_session.append_pcm(audio) is True
    split_byte, min_rms = find_lowest_energy_split_byte(rollover_session.active_pcm, 16000)
    assert min_rms < 0.001
    split_sec = split_byte / (16000 * 2)
    assert 22.0 <= split_sec <= 23.0

    head = rollover_session.pop_rollover_pcm()
    assert head is not None
    assert 22.0 <= len(head) / (16000 * 2) <= 23.0
    assert 3.0 <= rollover_session.active_duration_seconds <= 4.0

    rollover_session.commit_part("  Primeira frase consolidada.  ")
    assert rollover_session.build_combined_text("  segunda frase  ") == "Primeira frase consolidada. segunda frase"

    # Hard 5-minute ceiling preserves the even prefix that fits up to 300s (M3)
    cap_session = DictationSession(sample_rate=16000)
    assert cap_session.append_pcm(b"\x01\x00" * (16000 * 299)) is True
    assert cap_session.append_pcm(b"\x01\x00" * (16000 * 2)) is False
    assert cap_session.limit_exceeded is True
    assert cap_session.total_audio_bytes == 16000 * 2 * 300


# ===========================================================================
# 2. HTTP POST /v1/live-voice/transcribe
# ===========================================================================


def test_http_transcribe_cohere_local_and_silence_filter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))
    calls: list[dict[str, Any]] = []

    def fake_cohere(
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
        calls.append({"len": len(pcm_bytes), "mode": mode, "language": language})
        return {"text": f"texto {mode} em {language}"}

    monkeypatch.setattr(runtime, "transcribe_cohere", fake_cohere)
    client = TestClient(app)

    # 1. Voiced audio with cohere_local
    voiced_b64 = base64.b64encode(_voiced_pcm(1.0)).decode("ascii")
    resp = client.post(
        "/v1/live-voice/transcribe",
        json={
            "pcm_base64": voiced_b64,
            "sample_rate": 16000,
            "stt_provider": "auto",
            "language": "pt-BR",
            "mode": "clean",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["text"] == "texto clean em pt-BR"
    assert body["duration_ms"] == 1000
    assert body["provider"] == "cohere_local"
    assert body["model_id"] == "cohere-transcribe-2.0-nano"
    assert body["mode"] == "clean"
    assert len(calls) == 1

    # 2. Pure silence skips STT inference completely
    silent_b64 = base64.b64encode(_silence_pcm(1.0)).decode("ascii")
    resp_silent = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": silent_b64, "sample_rate": 16000, "mode": "verbatim"},
    )
    assert resp_silent.status_code == 200, resp_silent.text
    assert resp_silent.json()["text"] == ""
    assert resp_silent.json()["mode"] == "verbatim"
    assert len(calls) == 1  # Still 1 — silence never hit worker


def test_http_transcribe_local_sidecar_and_cloud_usage_recording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _runtime = _build_app(tmp_path, installed_engines=("whisper",))

    def fake_whisper(
        self: Any,
        pcm_bytes: bytes,
        *,
        sample_rate: int,
        language: str = "auto",
        model_id: str = "",
        prompt_hint: str | None = None,
    ) -> str:
        return f"whisper:{model_id}:{language}"

    monkeypatch.setattr(LocalWhisperEngine, "is_installed", lambda self: True)
    monkeypatch.setattr(LocalWhisperEngine, "transcribe", fake_whisper)
    client = TestClient(app)

    voiced_b64 = base64.b64encode(_voiced_pcm(0.5)).decode("ascii")
    resp = client.post(
        "/v1/live-voice/transcribe",
        json={
            "pcm_base64": voiced_b64,
            "sample_rate": 16000,
            "stt_provider": "local_sidecar",
            "language": "pt",
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["provider"] == "local_sidecar"
    assert data["text"].startswith("whisper:")
    assert data["duration_ms"] == 500

    # Cloud STT (OpenAI) records usage via record_cloud_voice_usage
    usage_records: list[dict[str, Any]] = []
    cred = CloudCredential(provider="openai", base_url="https://api.openai.com/v1", api_key="sk-test")
    monkeypatch.setattr(
        "agentos.live_voice.session.resolve_cloud_credential",
        lambda _s, _u, prov: cred if prov == "openai" else None,
    )
    monkeypatch.setattr(
        dictation_mod,
        "resolve_cloud_credential",
        lambda _s, _u, prov: cred if prov == "openai" else None,
    )
    monkeypatch.setattr(
        dictation_mod,
        "transcribe_openai_compatible",
        lambda _cred, _pcm, **kw: "transcrito na nuvem",
    )
    monkeypatch.setattr(
        dictation_mod,
        "record_cloud_voice_usage",
        lambda _s, _u, c, **kw: usage_records.append({"provider": c.provider, **kw}),
    )

    resp_cloud = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": voiced_b64, "sample_rate": 16000, "stt_provider": "openai"},
    )
    assert resp_cloud.status_code == 200, resp_cloud.text
    assert resp_cloud.json()["text"] == "transcrito na nuvem"
    assert resp_cloud.json()["provider"] == "openai"
    assert len(usage_records) == 1
    assert usage_records[0]["provider"] == "openai"
    assert usage_records[0]["kind"] == "stt"


def test_http_transcribe_validation_errors_provider_unavailable_and_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth_calls: list[dict[str, Any]] = []

    @dataclass
    class FakePrincipal:
        user_id: str

    class FakeSecurity:
        def authorize(self, principal: Any, *, action: str, resource_id: Any, purpose: str) -> None:
            auth_calls.append({"user_id": principal.user_id, "action": action, "purpose": purpose})

    def fake_principal_for(request: Any, *, mutable: bool = False) -> FakePrincipal:
        if request.headers.get("x-csrf-ok") != "1":
            raise HTTPException(status_code=403, detail="CSRF required")
        return FakePrincipal(user_id="user_42")

    # No engines installed & no cloud credentials -> stt_not_available
    monkeypatch.setattr(LocalWhisperEngine, "is_installed", lambda self: False)
    monkeypatch.setattr("agentos.live_voice.session.resolve_cloud_credential", lambda *_a, **_kw: None)

    app, _runtime = _build_app(
        tmp_path,
        installed_engines=(),
        services=SimpleNamespace(security=FakeSecurity()),
        principal_for=fake_principal_for,
    )
    client = TestClient(app)

    valid_b64 = base64.b64encode(_voiced_pcm(0.5)).decode("ascii")

    # 1. Missing CSRF / auth rejected with 403
    r_unauth = client.post("/v1/live-voice/transcribe", json={"pcm_base64": valid_b64})
    assert r_unauth.status_code == 403

    headers = {"x-csrf-ok": "1"}

    # 2. Invalid base64 -> 422
    r_bad_b64 = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": "!!!not-base64!!!"},
        headers=headers,
    )
    assert r_bad_b64.status_code == 422

    # 3. Extra field forbidden -> 422
    r_extra = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": valid_b64, "unexpected_field": True},
        headers=headers,
    )
    assert r_extra.status_code == 422

    # 4. Oversized PCM (> 120s @ 16kHz) -> 422
    oversized_pcm = b"\x00\x01" * ((MAX_TRANSCRIBE_HTTP_PCM_BYTES // 2) + 100)
    oversized_b64 = base64.b64encode(oversized_pcm).decode("ascii")
    r_big = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": oversized_b64, "sample_rate": 16000},
        headers=headers,
    )
    assert r_big.status_code == 422

    # 5. No STT provider configured -> 503 with structured error
    r_no_stt = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": valid_b64, "stt_provider": "auto"},
        headers=headers,
    )
    assert r_no_stt.status_code == 503
    err = r_no_stt.json()["error"]
    assert err["code"] == "stt_not_available"
    assert "Cohere Transcribe 2 Nano" in err["hint"]

    # 6. Unsupported provider -> 400 structured error
    r_unsup = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": valid_b64, "stt_provider": "unknown_engine"},
        headers=headers,
    )
    assert r_unsup.status_code == 400
    assert r_unsup.json()["error"]["code"] == "stt_provider_unsupported"

    # Confirm authorization was called with live_voice.transcribe purpose
    assert any(c["purpose"] == "live_voice.transcribe" and c["user_id"] == "user_42" for c in auth_calls)


# ===========================================================================
# 3. WebSocket /v1/voice/dictate
# ===========================================================================


def test_ws_dictate_auth_without_conversation_id(tmp_path: Path) -> None:
    events: list[tuple[str, Any]] = []

    class FakeSecurity:
        def validate_csrf(self, principal: Any, csrf: str | None, origin: str | None) -> None:
            events.append(("csrf", csrf))
            if csrf != "good-csrf":
                raise ValueError("bad csrf")

        def authorize(self, principal: Any, *, action: str, resource_id: Any, purpose: str) -> None:
            events.append(("authorize", (action, resource_id, purpose)))

    def fake_ws_principal(ws: Any, *, expected_purpose: str = "") -> tuple[Any, str | None]:
        events.append(("ws_auth", expected_purpose))
        if ws.query_params.get("token") != "ok":
            raise WebSocketAuthError(4401, "unauthorized")
        return SimpleNamespace(user_id="user_ws"), None

    app, _runtime = _build_app(
        tmp_path,
        installed_engines=("cohere_stt",),
        services=SimpleNamespace(security=FakeSecurity()),
        principal_for_websocket=fake_ws_principal,
    )
    client = TestClient(app)

    # Unauthorized rejected
    with pytest.raises(WebSocketDisconnect) as exc_unauth:
        with client.websocket_connect("/v1/voice/dictate?token=bad&csrf=good-csrf"):
            pass
    assert exc_unauth.value.code == 4401

    # Bad CSRF rejected with 4403
    with pytest.raises(WebSocketDisconnect) as exc_csrf:
        with client.websocket_connect("/v1/voice/dictate?token=ok&csrf=wrong"):
            pass
    assert exc_csrf.value.code == 4403

    # Valid auth works statelessly (resource_id=None, expected_purpose="ws.live_voice")
    with client.websocket_connect("/v1/voice/dictate?token=ok&csrf=good-csrf") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "dictation.ready"
        assert ready["max_duration_seconds"] == 300
        assert ready["stt_provider"] == "cohere_local"

    assert ("ws_auth", "ws.live_voice") in events
    assert ("authorize", ("conversation.list", None, "voice.dictate")) in events


def test_ws_dictate_full_flow_partial_coalescing_and_clean_finish(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    lock = threading.Lock()
    active_partials = 0
    max_concurrent_partials = 0
    partial_calls: list[dict[str, Any]] = []
    final_calls: list[dict[str, Any]] = []

    def fake_partial(
        pcm_bytes: bytes,
        *,
        sample_rate: int = 16000,
        language: str = "auto",
        fallback_language: str = "pt",
        epoch: int | None = None,
        session_key: str = "default",
    ) -> dict[str, Any]:
        nonlocal active_partials, max_concurrent_partials
        with lock:
            active_partials += 1
            max_concurrent_partials = max(max_concurrent_partials, active_partials)
            partial_calls.append({"len": len(pcm_bytes), "epoch": epoch})
        try:
            time.sleep(0.08)
            return {"text": "olá mundo parcial"}
        finally:
            with lock:
                active_partials -= 1

    def fake_final(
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
        final_calls.append({"len": len(pcm_bytes), "mode": mode, "language": language})
        return {"text": "Olá, mundo."}

    monkeypatch.setattr(runtime, "transcribe_cohere_partial", fake_partial)
    monkeypatch.setattr(runtime, "transcribe_cohere", fake_final)
    # Speed up debounce only for the coalescing test while still asserting concurrency == 1
    monkeypatch.setattr(dictation_mod, "PARTIAL_DEBOUNCE_SECONDS", 0.05)

    client = TestClient(app)
    with client.websocket_connect("/v1/voice/dictate") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "dictation.ready"
        assert ready["stt_provider"] == "cohere_local"
        assert ready["max_duration_seconds"] == 300

        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

        ws.send_json(
            {
                "type": "config",
                "stt_provider": "cohere_local",
                "language": "pt-BR",
                "mode": "clean",
                "live_preview": True,
                "sample_rate": 16000,
            }
        )
        cfg = ws.receive_json()
        assert cfg["type"] == "config.updated"
        assert cfg["mode"] == "clean"
        assert cfg["live_preview"] is True

        # Burst of binary frames while the first partial is still running
        ws.send_bytes(_voiced_pcm(0.5))
        ws.send_bytes(_voiced_pcm(0.3))
        ws.send_bytes(_voiced_pcm(0.3))

        partial_msg = ws.receive_json()
        assert partial_msg["type"] == "dictation.partial"
        assert partial_msg["interim_text"] == "olá mundo parcial"
        assert partial_msg["text"] == "olá mundo parcial"
        assert partial_msg["audio_ms"] >= 500

        ws.send_json({"type": "dictation.finish"})
        final_msg = ws.receive_json()
        assert final_msg["type"] == "dictation.final"
        assert final_msg["text"] == "Olá, mundo."
        assert final_msg["mode"] == "clean"
        assert final_msg["provider"] == "cohere_local"
        assert final_msg["model_id"] == "cohere-transcribe-2.0-nano"
        assert final_msg["duration_ms"] >= 1000

    assert max_concurrent_partials == 1
    assert len(partial_calls) >= 1
    assert len(final_calls) == 1
    assert final_calls[0]["mode"] == "clean"


def test_ws_dictate_cancel_aborts_inflight_partial_and_clears_buffer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    partial_started = threading.Event()
    allow_partial_finish = threading.Event()
    cancel_calls: list[tuple[str, int, str]] = []

    def slow_partial(
        pcm_bytes: bytes,
        *,
        sample_rate: int = 16000,
        language: str = "auto",
        fallback_language: str = "pt",
        epoch: int | None = None,
        session_key: str = "default",
    ) -> dict[str, Any]:
        partial_started.set()
        allow_partial_finish.wait(timeout=2.0)
        return {"text": "texto obsoleto que nao pode vazar"}

    def fake_cancel_engine(engine: str, epoch: int, *, session_key: str = "default") -> bool:
        cancel_calls.append((engine, epoch, session_key))
        allow_partial_finish.set()
        return True

    def fake_final(*args: Any, **kwargs: Any) -> dict[str, Any]:
        return {"text": "nao deveria ter audio"}

    monkeypatch.setattr(runtime, "transcribe_cohere_partial", slow_partial)
    monkeypatch.setattr(runtime, "cancel_engine", fake_cancel_engine)
    monkeypatch.setattr(runtime, "transcribe_cohere", fake_final)

    client = TestClient(app)
    with client.websocket_connect("/v1/voice/dictate") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "dictation.ready"

        ws.send_bytes(_voiced_pcm(0.6))
        assert partial_started.wait(timeout=2.0)

        ws.send_json({"type": "dictation.cancel"})
        cancelled = ws.receive_json()
        assert cancelled == {"type": "dictation.cancelled"}

        # Finishing immediately after cancel should yield empty text (buffer cleared)
        ws.send_json({"type": "dictation.finish"})
        final_after_cancel = ws.receive_json()
        assert final_after_cancel["type"] == "dictation.final"
        assert final_after_cancel["text"] == ""
        assert final_after_cancel["duration_ms"] == 0

    assert any(eng == "cohere_stt" for eng, _ep, _sk in cancel_calls)


def test_ws_dictate_long_audio_rollover_consolidates_committed_and_tail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    transcribe_invocations: list[dict[str, Any]] = []

    def fake_final(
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
        idx = len(transcribe_invocations)
        transcribe_invocations.append(
            {"idx": idx, "seconds": len(pcm_bytes) / (sample_rate * 2), "mode": mode}
        )
        if idx == 0:
            return {"text": "Primeira parte longa consolidada."}
        return {"text": "Segunda parte final."}

    monkeypatch.setattr(runtime, "transcribe_cohere", fake_final)

    client = TestClient(app)
    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"

        # Disable partial previews to test rollover + final deterministically
        ws.send_json({"type": "config", "live_preview": False, "mode": "verbatim"})
        assert ws.receive_json()["type"] == "config.updated"

        # 23s speech + 1s silence + 2.5s speech = 26.5s (> 25s soft rollover threshold)
        long_audio = _voiced_pcm(23.0, amplitude=4500) + _silence_pcm(1.0) + _voiced_pcm(2.5, amplitude=4500)
        ws.send_bytes(long_audio)

        # Rollover emits a partial update with committed_text once consolidated
        rollover_evt = ws.receive_json()
        assert rollover_evt["type"] == "dictation.partial"
        assert rollover_evt["committed_text"] == "Primeira parte longa consolidada."

        ws.send_json({"type": "dictation.finish"})
        final_evt = ws.receive_json()
        assert final_evt["type"] == "dictation.final"
        assert final_evt["committed_text"] == "Primeira parte longa consolidada."
        assert final_evt["text"] == "Primeira parte longa consolidada. Segunda parte final."
        assert final_evt["duration_ms"] == 26500

    assert len(transcribe_invocations) == 2
    # Rollover always consolidates in clean mode; final tail respects configured mode
    assert transcribe_invocations[0]["mode"] == "clean"
    assert 23.0 <= transcribe_invocations[0]["seconds"] <= 24.0
    assert transcribe_invocations[1]["mode"] == "verbatim"
    assert 2.5 <= transcribe_invocations[1]["seconds"] <= 3.5


def test_ws_dictate_five_minute_limit_returns_error_and_finalizes_without_crash(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    monkeypatch.setattr(runtime, "transcribe_cohere", lambda *a, **kw: {"text": "conteudo ate o limite"})

    client = TestClient(app)
    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"
        ws.send_json({"type": "config", "live_preview": False})
        assert ws.receive_json()["type"] == "config.updated"

        # Send 1s of voiced audio, then a single chunk that exceeds the 300s (5-minute) cap
        ws.send_bytes(_voiced_pcm(1.0))
        oversized_chunk = b"\x00\x00" * (16000 * 300)  # 300s more -> total 301s > 300s
        ws.send_bytes(oversized_chunk)

        err_evt = ws.receive_json()
        assert err_evt["type"] == "dictation.error"
        assert err_evt["code"] == "dictation_limit_exceeded"
        assert err_evt["max_duration_seconds"] == 300

        final_evt = ws.receive_json()
        assert final_evt["type"] == "dictation.final"
        assert final_evt["truncated"] is True
        assert final_evt["text"] == "conteudo ate o limite"
        assert final_evt["duration_ms"] == 300000

        # M3: after limit-triggered final, session auto-unlocks for a clean next recording
        ws.send_bytes(_voiced_pcm(0.5))
        ws.send_json({"type": "dictation.finish"})
        next_final = ws.receive_json()
        assert next_final["type"] == "dictation.final"
        assert next_final.get("truncated") is not True
        assert next_final["duration_ms"] == 500
        assert next_final["text"] == "conteudo ate o limite"


def test_ws_dictate_abrupt_disconnect_cancels_inflight_partial_without_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    partial_started = threading.Event()
    partial_unblocked = threading.Event()
    worker_cancel_called = threading.Event()

    def blocking_partial(
        pcm_bytes: bytes,
        *,
        sample_rate: int = 16000,
        language: str = "auto",
        fallback_language: str = "pt",
        epoch: int | None = None,
        session_key: str = "default",
    ) -> dict[str, Any]:
        partial_started.set()
        partial_unblocked.wait(timeout=3.0)
        return {"text": "nunca entregue"}

    def fake_cancel(engine: str, epoch: int, *, session_key: str = "default") -> bool:
        if engine == "cohere_stt":
            worker_cancel_called.set()
            partial_unblocked.set()
        return True

    monkeypatch.setattr(runtime, "transcribe_cohere_partial", blocking_partial)
    monkeypatch.setattr(runtime, "cancel_engine", fake_cancel)

    client = TestClient(app)
    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"
        ws.send_bytes(_voiced_pcm(0.6))
        assert partial_started.wait(timeout=2.0)
        # Abruptly close socket while partial inference is still running

    assert worker_cancel_called.wait(timeout=2.0), "cancel_engine was not called on WebSocketDisconnect"


# ===========================================================================
# 4. Red Team Phase 3 Regression Tests (H1–H3, M1–M7, L1–L5)
# ===========================================================================


def test_http_transcribe_48khz_duration_limit_and_odd_bytes_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M1 & L2: 48 kHz supports up to 120s (beyond 16kHz byte ceiling) and odd bytes return 422."""
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))
    captured: list[dict[str, Any]] = []

    def fake_cohere(pcm_bytes: bytes = b"", *, sample_rate: int = 16000, **kw: Any) -> dict[str, Any]:
        captured.append({"bytes": len(pcm_bytes), "sample_rate": sample_rate})
        return {"text": "audio quarenta e oito khz"}

    monkeypatch.setattr(runtime, "transcribe_cohere", fake_cohere)
    client = TestClient(app)

    # 45s @ 48kHz = 4,320,000 bytes (> 3,840,000 byte 16kHz cap, well within 120s @ 48kHz)
    pcm_48k_45s = _voiced_pcm(45.0, sample_rate=48000, amplitude=3000)
    assert len(pcm_48k_45s) == 48000 * 2 * 45 > MAX_TRANSCRIBE_HTTP_PCM_BYTES
    resp_48k = client.post(
        "/v1/live-voice/transcribe",
        json={
            "pcm_base64": base64.b64encode(pcm_48k_45s).decode("ascii"),
            "sample_rate": 48000,
        },
    )
    assert resp_48k.status_code == 200, resp_48k.text
    assert resp_48k.json()["duration_ms"] == 45000
    assert resp_48k.json()["text"] == "audio quarenta e oito khz"
    assert captured[0]["sample_rate"] == 48000

    # Odd PCM byte length must be rejected with 422
    odd_b64 = base64.b64encode(b"\x01\x02\x03").decode("ascii")
    resp_odd = client.post(
        "/v1/live-voice/transcribe",
        json={"pcm_base64": odd_b64, "sample_rate": 16000},
    )
    assert resp_odd.status_code == 422


def test_dictation_session_odd_byte_carry_giant_60s_chunk_and_quiet_mic() -> None:
    """M1/L2 odd-byte carry, L3 60s chunk rollover cap <= 32s, M7 quiet mic & relative pause, L5 trim."""
    # 1. Odd-byte carry preserves exact Int16 alignment across arbitrary chunk boundaries
    sess = DictationSession(sample_rate=16000)
    assert sess.append_pcm(b"\x01\x02\x03") is True
    assert len(sess.active_pcm) == 2
    assert bytes(sess.active_pcm) == b"\x01\x02"
    assert sess.append_pcm(b"\x04") is True
    assert len(sess.active_pcm) == 4
    assert bytes(sess.active_pcm) == b"\x01\x02\x03\x04"
    assert sess.append_pcm(b"\x05") is True
    assert len(sess.active_pcm) == 4
    assert sess.append_pcm(b"\x06\x07\x08") is True
    assert len(sess.active_pcm) == 8
    assert bytes(sess.active_pcm) == b"\x01\x02\x03\x04\x05\x06\x07\x08"

    # 2. L3: Single giant 60s chunk caps rollover segment at <= ROLLOVER_HARD_SECONDS (32s)
    giant_sess = DictationSession(sample_rate=16000)
    assert giant_sess.append_pcm(_voiced_pcm(60.0, amplitude=4000)) is True
    first_seg = giant_sess.pop_rollover_pcm(now=100.0)
    assert first_seg is not None
    first_sec = len(first_seg) / (16000 * 2)
    assert first_sec <= ROLLOVER_HARD_SECONDS
    assert giant_sess.active_duration_seconds >= 28.0

    # 3. M7: Low-volume laptop microphone (RMS ~0.006 -> amplitude ~200) passes speech energy filter
    quiet_speech = _voiced_pcm(1.0, amplitude=200)  # RMS = 200/32768 ~= 0.0061
    assert has_dictation_speech_energy(quiet_speech, 16000) is True
    # Continuous quiet speech at 26s (no pause) should NOT prematurely split before hard ceiling
    quiet_cont = DictationSession(sample_rate=16000)
    assert quiet_cont.append_pcm(_voiced_pcm(26.0, amplitude=200)) is True
    assert quiet_cont.find_rollover_split_offset(now=10.0) is None
    # Quiet speech with a real pause in the tail DOES split at the pause
    quiet_pause = DictationSession(sample_rate=16000)
    assert quiet_pause.append_pcm(
        _voiced_pcm(22.0, amplitude=200) + _silence_pcm(1.0) + _voiced_pcm(3.0, amplitude=200)
    ) is True
    split_off = quiet_pause.find_rollover_split_offset(now=10.0)
    assert split_off is not None
    assert 22.0 <= split_off / (16000 * 2) <= 23.0

    # 4. L5: Trailing silence trimmer strips prolonged silence keeping ~200 ms margin
    padded = _voiced_pcm(1.0, amplitude=2000) + _silence_pcm(4.0)
    trimmed = trim_trailing_silence_pcm(padded, 16000)
    trimmed_sec = len(trimmed) / (16000 * 2)
    assert 1.15 <= trimmed_sec <= 1.30


def test_resolve_dictation_stt_local_sidecar_model_allowlist() -> None:
    """M4: local_sidecar rejects arbitrary paths/repos and falls back to safe allowed model."""
    caps = {
        "recommended_stt": "local_sidecar",
        "stt": {
            "local_sidecar": {"available": True, "model_id": "faster-whisper-small-int8"},
        },
    }
    # Arbitrary path / repo falls back to safe default
    for bad_model in ("/etc/passwd", "../../evil/model", "attacker/malicious-whisper", "C:\\tmp\\evil"):
        res = resolve_dictation_stt(caps, stt_provider="local_sidecar", stt_model=bad_model)
        assert res.model_id in LOCAL_SIDECAR_ALLOWED_MODELS
        assert res.model_id == "faster-whisper-small-int8"

    # Explicit allowed models and aliases are accepted
    res_ok = resolve_dictation_stt(caps, stt_provider="local_sidecar", stt_model="faster-whisper-large-v3-turbo")
    assert res_ok.model_id == "faster-whisper-large-v3-turbo"
    res_alias = resolve_dictation_stt(caps, stt_provider="local_sidecar", stt_model="small")
    assert res_alias.model_id == "small"


def test_ws_dictate_rollover_failure_recovers_pcm_and_applies_cooldown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H1: Failed rollover restores rollover_pcm back to active_pcm and cools down before retry."""
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))
    rollover_failed = threading.Event()
    calls: list[dict[str, Any]] = []

    def flaky_transcribe(
        pcm_bytes: bytes = b"",
        *,
        sample_rate: int = 16000,
        epoch: int | None = None,
        **kw: Any,
    ) -> dict[str, Any]:
        idx = len(calls)
        calls.append({"idx": idx, "seconds": len(pcm_bytes) / (sample_rate * 2), "epoch": epoch})
        if idx == 0:
            rollover_failed.set()
            raise RuntimeError("transient worker crash during rollover")
        return {"text": "todo o audio recuperado sem perda"}

    monkeypatch.setattr(runtime, "transcribe_cohere", flaky_transcribe)
    client = TestClient(app)

    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"
        ws.send_json({"type": "config", "live_preview": False})
        assert ws.receive_json()["type"] == "config.updated"

        # 26.5s triggers rollover (first call fails with RuntimeError)
        long_audio = _voiced_pcm(23.0, amplitude=4500) + _silence_pcm(1.0) + _voiced_pcm(2.5, amplitude=4500)
        ws.send_bytes(long_audio)
        assert rollover_failed.wait(timeout=2.0)

        # Give rollover task a moment to finish restoring PCM & setting cooldown
        time.sleep(0.05)

        # Additional frame during 5s cooldown must NOT immediately trigger another failing rollover
        ws.send_bytes(_voiced_pcm(0.5, amplitude=4500))
        time.sleep(0.05)
        assert len(calls) == 1

        # Finishing transcribes the ENTIRE recovered audio (~27s) without losing the rollover segment
        ws.send_json({"type": "dictation.finish"})
        final_evt = ws.receive_json()
        assert final_evt["type"] == "dictation.final"
        assert final_evt["text"] == "todo o audio recuperado sem perda"
        assert final_evt["duration_ms"] == 27000

    assert len(calls) == 2
    assert calls[0]["epoch"] is not None and calls[0]["epoch"] > 0
    assert calls[1]["seconds"] >= 26.5


def test_ws_dictate_finish_during_inflight_rollover_and_rollover_cancel_epoch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H1 & M5: finish awaits in-flight rollover; cancel passes rollover's own epoch to cancel_engine."""
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    rollover_started = threading.Event()
    allow_rollover = threading.Event()
    recorded_epochs: list[int | None] = []
    cancel_calls: list[tuple[str, int, str]] = []

    def controlled_transcribe(
        pcm_bytes: bytes = b"",
        *,
        sample_rate: int = 16000,
        epoch: int | None = None,
        **kw: Any,
    ) -> dict[str, Any]:
        idx = len(recorded_epochs)
        recorded_epochs.append(epoch)
        if idx == 0:
            rollover_started.set()
            allow_rollover.wait(timeout=3.0)
            return {"text": "bloco rollover."}
        return {"text": "bloco final."}

    def fake_cancel(engine: str, epoch: int, *, session_key: str = "default") -> bool:
        cancel_calls.append((engine, epoch, session_key))
        allow_rollover.set()
        return True

    monkeypatch.setattr(runtime, "transcribe_cohere", controlled_transcribe)
    monkeypatch.setattr(runtime, "cancel_engine", fake_cancel)

    client = TestClient(app)

    # Part A: finish sent while rollover is still in-flight waits for rollover and combines both
    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"
        ws.send_json({"type": "config", "live_preview": False})
        assert ws.receive_json()["type"] == "config.updated"

        long_audio = _voiced_pcm(23.0, amplitude=4500) + _silence_pcm(1.0) + _voiced_pcm(2.5, amplitude=4500)
        ws.send_bytes(long_audio)
        assert rollover_started.wait(timeout=2.0)

        # Send finish while rollover is blocked, then unblock rollover
        ws.send_json({"type": "dictation.finish"})
        time.sleep(0.05)
        allow_rollover.set()

        evts = [ws.receive_json(), ws.receive_json()]
        types = [e["type"] for e in evts]
        assert "dictation.final" in types
        final_evt = next(e for e in evts if e["type"] == "dictation.final")
        assert final_evt["committed_text"] == "bloco rollover."
        assert final_evt["text"] == "bloco rollover. bloco final."

    # Part B: cancel while rollover is in-flight cancels the rollover's own epoch in cohere_stt
    rollover_started.clear()
    allow_rollover.clear()
    recorded_epochs.clear()
    cancel_calls.clear()

    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"
        ws.send_json({"type": "config", "live_preview": False})
        assert ws.receive_json()["type"] == "config.updated"

        long_audio = _voiced_pcm(23.0, amplitude=4500) + _silence_pcm(1.0) + _voiced_pcm(2.5, amplitude=4500)
        ws.send_bytes(long_audio)
        assert rollover_started.wait(timeout=2.0)

        ws.send_json({"type": "dictation.cancel"})
        assert ws.receive_json() == {"type": "dictation.cancelled"}

    assert recorded_epochs and recorded_epochs[0] is not None and recorded_epochs[0] > 0
    assert any(eng == "cohere_stt" and ep == recorded_epochs[0] for eng, ep, _sk in cancel_calls)


def test_ws_dictate_finish_error_is_nondestructive_and_retryable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2: VoiceEngineError and unexpected Exception on finish preserve buffer and keep WS open."""
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))
    attempt = 0

    def flaky_final(pcm_bytes: bytes = b"", **kw: Any) -> dict[str, Any]:
        nonlocal attempt
        attempt += 1
        if attempt == 1:
            raise RuntimeError("unexpected boom")
        if attempt == 2:
            raise VoiceEngineError("worker_busy", "Motor ocupado", hint="Tente novamente")
        return {"text": "transcricao apos retry"}

    monkeypatch.setattr(runtime, "transcribe_cohere", flaky_final)
    client = TestClient(app)

    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"
        ws.send_json({"type": "config", "live_preview": False})
        assert ws.receive_json()["type"] == "config.updated"

        ws.send_bytes(_voiced_pcm(1.0))

        # Attempt 1: generic RuntimeError must NOT close WS with 1011 and must NOT reset buffer
        ws.send_json({"type": "dictation.finish"})
        err1 = ws.receive_json()
        assert err1["type"] == "dictation.error"
        assert err1["code"] == "dictation_transcription_failed"
        assert err1["retryable"] is True
        assert err1["committed_text"] == ""
        assert "hint" in err1

        # Attempt 2: VoiceEngineError also preserves buffer with retryable=True
        ws.send_json({"type": "dictation.finish"})
        err2 = ws.receive_json()
        assert err2["type"] == "dictation.error"
        assert err2["code"] == "worker_busy"
        assert err2["hint"] == "Tente novamente"
        assert err2["retryable"] is True
        assert err2["committed_text"] == ""

        # Attempt 3: retry succeeds with the preserved 1.0s audio buffer
        ws.send_json({"type": "dictation.finish"})
        final_evt = ws.receive_json()
        assert final_evt["type"] == "dictation.final"
        assert final_evt["text"] == "transcricao apos retry"
        assert final_evt["duration_ms"] == 1000


def test_ws_dictate_nonblocking_finish_allows_ping_and_cancel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M2: Running _finalize_dictation as a task keeps WS responsive to ping and dictation.cancel."""
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    final_started = threading.Event()
    allow_final = threading.Event()
    final_epochs: list[int | None] = []
    cancel_calls: list[tuple[str, int, str]] = []

    def slow_final(pcm_bytes: bytes = b"", *, epoch: int | None = None, **kw: Any) -> dict[str, Any]:
        final_epochs.append(epoch)
        final_started.set()
        allow_final.wait(timeout=3.0)
        return {"text": "nao deve ser enviado"}

    def fake_cancel(engine: str, epoch: int, *, session_key: str = "default") -> bool:
        cancel_calls.append((engine, epoch, session_key))
        allow_final.set()
        return True

    monkeypatch.setattr(runtime, "transcribe_cohere", slow_final)
    monkeypatch.setattr(runtime, "cancel_engine", fake_cancel)

    client = TestClient(app)
    with client.websocket_connect("/v1/voice/dictate") as ws:
        assert ws.receive_json()["type"] == "dictation.ready"
        ws.send_json({"type": "config", "live_preview": False})
        assert ws.receive_json()["type"] == "config.updated"

        ws.send_bytes(_voiced_pcm(0.8))
        ws.send_json({"type": "dictation.finish"})
        assert final_started.wait(timeout=2.0)

        # WS loop is NOT blocked by finalize: ping replies immediately
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}

        # dictation.cancel aborts finalize and cancels worker epoch
        ws.send_json({"type": "dictation.cancel"})
        assert ws.receive_json() == {"type": "dictation.cancelled"}

    assert final_epochs and final_epochs[0] is not None and final_epochs[0] > 0
    assert any(eng == "cohere_stt" and ep == final_epochs[0] for eng, ep, _sk in cancel_calls)


def test_ws_dictate_cloud_provider_disables_live_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H3: Cloud STT providers report effective_live_preview=False and never fire continuous partials."""
    cred = CloudCredential(provider="openai", base_url="https://api.openai.com/v1", api_key="sk-test")
    monkeypatch.setattr(LocalWhisperEngine, "is_installed", lambda self: False)
    monkeypatch.setattr(
        "agentos.live_voice.session.resolve_cloud_credential",
        lambda _s, _u, prov: cred if prov == "openai" else None,
    )
    monkeypatch.setattr(
        dictation_mod,
        "resolve_cloud_credential",
        lambda _s, _u, prov: cred if prov == "openai" else None,
    )
    monkeypatch.setattr(dictation_mod, "record_cloud_voice_usage", lambda *_a, **_kw: None)

    cloud_calls: list[int] = []

    def fake_openai(_cred: Any, pcm_bytes: bytes, **kw: Any) -> str:
        cloud_calls.append(len(pcm_bytes))
        return "transcricao unica na nuvem"

    monkeypatch.setattr(dictation_mod, "transcribe_openai_compatible", fake_openai)

    app, _runtime = _build_app(tmp_path, installed_engines=())
    client = TestClient(app)

    with client.websocket_connect("/v1/voice/dictate") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "dictation.ready"
        assert ready["stt_provider"] == "openai"
        assert ready["effective_live_preview"] is False

        ws.send_json({"type": "config", "stt_provider": "openai", "live_preview": True})
        cfg = ws.receive_json()
        assert cfg["type"] == "config.updated"
        assert cfg["stt_provider"] == "openai"
        assert cfg["live_preview"] is True
        assert cfg["effective_live_preview"] is False

        # Send multiple voiced chunks — no cloud partials may be dispatched
        ws.send_bytes(_voiced_pcm(0.8))
        time.sleep(0.05)
        ws.send_bytes(_voiced_pcm(0.8))
        time.sleep(0.05)
        assert cloud_calls == []

        # Only dictation.finish invokes the cloud API once
        ws.send_json({"type": "dictation.finish"})
        final_evt = ws.receive_json()
        assert final_evt["type"] == "dictation.final"
        assert final_evt["text"] == "transcricao unica na nuvem"
        assert final_evt["provider"] == "openai"

    assert len(cloud_calls) == 1


def test_ws_dictate_config_strict_validation_and_capabilities_caching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H2, M4 & M6: strict live_preview/language/provider/sample_rate_locked validation + caps cache."""
    app, runtime = _build_app(tmp_path, installed_engines=("cohere_stt",))

    # Count capabilities probes (M6)
    from agentos.live_voice import session as live_session_mod

    caps_calls = 0
    orig_caps = live_session_mod._voice_capabilities

    def counting_caps(*args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal caps_calls
        caps_calls += 1
        return orig_caps(*args, **kwargs)

    monkeypatch.setattr(live_session_mod, "_voice_capabilities", counting_caps)
    monkeypatch.setattr(runtime, "transcribe_cohere_partial", lambda *a, **kw: {"text": "parcial"})
    monkeypatch.setattr(runtime, "transcribe_cohere", lambda *a, **kw: {"text": "final"})

    # Rebuild app so the closure picks up counting_caps
    app_cached = FastAPI()
    register_live_voice_routes(app_cached, runtime=runtime)
    client = TestClient(app_cached)

    with client.websocket_connect("/v1/voice/dictate") as ws:
        ready = ws.receive_json()
        assert ready["type"] == "dictation.ready"
        assert ready["effective_live_preview"] is True
        assert caps_calls == 1

        # 1. M4: live_preview="false" parses strictly to False (not bool("false") == True)
        ws.send_json({"type": "config", "live_preview": "false"})
        cfg_false = ws.receive_json()
        assert cfg_false["type"] == "config.updated"
        assert cfg_false["live_preview"] is False
        assert cfg_false["effective_live_preview"] is False
        assert caps_calls == 2

        # 2. M4: invalid live_preview type/value rejected with invalid_config
        ws.send_json({"type": "config", "live_preview": "maybe"})
        err_bool = ws.receive_json()
        assert err_bool["type"] == "dictation.error"
        assert err_bool["code"] == "invalid_config"

        # 3. M4: invalid language rejected
        ws.send_json({"type": "config", "language": "pt; drop table"})
        err_lang = ws.receive_json()
        assert err_lang["type"] == "dictation.error"
        assert err_lang["code"] == "invalid_config"

        # 4. H2: invalid/unsupported provider rejected immediately without overwriting session
        ws.send_json({"type": "config", "stt_provider": "nonexistent_engine"})
        err_prov = ws.receive_json()
        assert err_prov["type"] == "dictation.error"
        assert err_prov["code"] == "stt_provider_unsupported"

        # Re-enable live_preview with valid config (session stt_provider was NOT corrupted!)
        ws.send_json({"type": "config", "live_preview": "true", "language": "pt-BR"})
        cfg_ok = ws.receive_json()
        assert cfg_ok["type"] == "config.updated"
        assert cfg_ok["stt_provider"] == "cohere_local"
        assert cfg_ok["live_preview"] is True
        assert cfg_ok["effective_live_preview"] is True
        caps_after_config = caps_calls

        # 5. M6: partials and final reuse cached capabilities (no rescan on every frame)
        ws.send_bytes(_voiced_pcm(0.6))
        partial_evt = ws.receive_json()
        assert partial_evt["type"] == "dictation.partial"
        assert caps_calls == caps_after_config

        # 6. M4: changing sample_rate with buffered audio returns sample_rate_locked
        ws.send_json({"type": "config", "sample_rate": 48000})
        err_sr = ws.receive_json()
        assert err_sr["type"] == "dictation.error"
        assert err_sr["code"] == "sample_rate_locked"

        ws.send_json({"type": "dictation.finish"})
        final_evt = ws.receive_json()
        assert final_evt["type"] == "dictation.final"
        assert final_evt["text"] == "final"
        assert caps_calls == caps_after_config
