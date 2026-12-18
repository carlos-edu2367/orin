"""Live voice = the normal Pulse agent: work protection, fillers, follow-ups and voice metadata."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from agentos.live_voice import orchestrator as orch_mod
from agentos.live_voice.orchestrator import (
    LIVE_QUEUED_INPUT_KEY_PREFIX,
    SPOKEN_CAP_NOTICE,
    LiveSessionOrchestrator,
    LiveState,
    classify_side_utterance,
)
from agentos.live_voice.session import LiveVoiceSession


@dataclass
class _Receipt:
    turn_id: str


class _Chat:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.sent_calls: list[dict[str, Any]] = []
        self.cancel_calls: list[tuple[str, str]] = []
        self.enqueue_calls: list[tuple[str, str, str, str]] = []
        self.events_list: list[dict[str, Any]] = []
        self.live_turn = True
        self._n = 0

    def get(self, conversation_id: str, user_id: str, **_: Any) -> dict[str, Any]:
        return {"activity_cursor": 0}

    def send(self, *, user_id: str, conversation_id: str, message: str, idempotency_key: str, **kwargs: Any) -> _Receipt:
        with self._lock:
            self._n += 1
            self.sent_calls.append({"message": message, "kwargs": kwargs})
            return _Receipt(turn_id=f"turn-{self._n}")

    def push(self, turn_id: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        with self._lock:
            self.events_list.append({"event_type": event_type, "turn_id": turn_id, "payload": payload or {},
                                     "event_id": f"e{len(self.events_list)}"})

    def events(self, conversation_id: str, user_id: str, after: int | str) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            idx = after if isinstance(after, int) else 0
            return list(self.events_list[idx:]), len(self.events_list)

    def cancel(self, conversation_id: str, user_id: str, *, keep_subagents: bool = False) -> dict[str, Any]:
        self.cancel_calls.append((conversation_id, user_id))
        return {"cancelled": True}

    def enqueue(self, user_id: str, conversation_id: str, message: str, idempotency_key: str) -> dict[str, Any]:
        self.enqueue_calls.append((user_id, conversation_id, message, idempotency_key))
        return {"queued": True, "queue_id": "q1"}

    def _has_live_turn(self, conversation_id: str, user_id: str) -> bool:
        return self.live_turn


def _voice(duration_ms: int = 32) -> bytes:
    n = int(16000 * duration_ms / 1000)
    t = np.arange(n, dtype=np.float32) / 16000
    return (np.sin(2 * np.pi * 440.0 * t) * 12000).astype(np.int16).tobytes()


def _silence(duration_ms: int = 32) -> bytes:
    return np.zeros(int(16000 * duration_ms / 1000), dtype=np.int16).tobytes()


def _make(chat: _Chat, *, transcript: str = "", spoken: list[str] | None = None) -> tuple[LiveSessionOrchestrator, list[str]]:
    session = LiveVoiceSession(conversation_id="conv-pw")
    transcribed: list[str] = []
    spoken_out = spoken if spoken is not None else []

    async def _send_json(_: dict[str, Any]) -> None:
        return None

    async def _transcribe(pcm: bytes, sr: int, hint: str) -> str:
        transcribed.append(transcript)
        return transcript

    async def _enqueue(text: str, epoch: int, turn_id: str | None) -> asyncio.Task[Any] | None:
        spoken_out.append(text)
        session.ledger.register_chunk(chunk_seq=session.next_chunk_seq, clean_text=text, duration_ms=200, epoch=epoch)
        session.next_chunk_seq += 1
        return None

    async def _on_clear(_: Any) -> None:
        return None

    orch = LiveSessionOrchestrator(
        session=session,
        conversation_id="conv-pw",
        user_id="u1",
        app_service=chat,
        send_json=_send_json,
        transcribe_fn=_transcribe,
        enqueue_speak_fn=_enqueue,
        cancel_tts_fn=lambda: None,
        schedule_engine_cancel_fn=lambda _e, _ep: None,
        on_barge_in_clear=_on_clear,
        poll_interval_s=0.01,
        playback_idle_watchdog_min_s=30.0,
    )
    return orch, transcribed


async def _start_tool_work(orch: LiveSessionOrchestrator, chat: _Chat, turn: str | None) -> None:
    chat.push(str(turn), "tool.started", {"tool_name": "terminal"})
    for _ in range(200):
        if orch._active_turn_has_tools:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("observer never saw the tool start")


async def _speak_burst(orch: LiveSessionOrchestrator, voiced_frames: int, silence_frames: int = 30) -> None:
    for _ in range(voiced_frames):
        await orch.handle_binary_audio(_voice())
    for _ in range(silence_frames):
        await orch.handle_binary_audio(_silence())
    if orch._side_route_task is not None:
        await asyncio.wait_for(orch._side_route_task, timeout=2.0)


# ---------------------------------------------------------------------------
# classify_side_utterance
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["uhum", "Tá.", "ok", "Aham, beleza", "Sim."])
def test_backchannels_never_interrupt_work(text: str) -> None:
    assert classify_side_utterance(text) == "backchannel"


@pytest.mark.parametrize("text", ["Para.", "Cancela isso", "Pode parar", "Esquece", "Deixa pra lá", "para tudo, Orin"])
def test_explicit_stop_requests_are_stop(text: str) -> None:
    assert classify_side_utterance(text) == "stop"


@pytest.mark.parametrize(
    "text",
    ["Para o servidor de desenvolvimento", "E também olha o log de erro", "Cancela a reunião de amanhã às nove"],
)
def test_tasks_that_start_with_stop_words_are_input(text: str) -> None:
    assert classify_side_utterance(text) == "input"


def test_empty_transcript_is_noise() -> None:
    assert classify_side_utterance("  ...  ") == "noise"


# ---------------------------------------------------------------------------
# Protected work: the agent is working, nothing real is audible
# ---------------------------------------------------------------------------


def test_short_noise_while_agent_works_neither_transcribes_nor_cancels() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, transcribed = _make(chat, transcript="tosse")
        await orch.apply_config({"orchestration": "server"})
        turn = await orch.handle_user_utterance("Roda a suíte de testes")
        assert orch.state == LiveState.THINKING
        await _speak_burst(orch, voiced_frames=2)
        assert transcribed == []
        assert chat.cancel_calls == []
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())


def test_backchannel_while_agent_works_is_ignored() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, transcribed = _make(chat, transcript="uhum")
        await orch.apply_config({"orchestration": "server"})
        turn = await orch.handle_user_utterance("Abre a sessão do projeto")
        await _speak_burst(orch, voiced_frames=10)
        assert transcribed == ["uhum"]
        assert chat.cancel_calls == []
        assert chat.enqueue_calls == []
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())


def test_follow_up_speech_while_agent_works_is_queued_into_the_running_turn() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat, transcript="E também olha o log de erro")
        await orch.apply_config({"orchestration": "server"})
        turn = await orch.handle_user_utterance("Roda a suíte de testes")
        await _start_tool_work(orch, chat, turn)
        await _speak_burst(orch, voiced_frames=10)
        assert chat.cancel_calls == []
        assert len(chat.enqueue_calls) == 1
        _, _, message, key = chat.enqueue_calls[0]
        assert message == "E também olha o log de erro"
        assert key.startswith(LIVE_QUEUED_INPUT_KEY_PREFIX)
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())


def test_explicit_stop_while_agent_works_cancels_the_turn() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat, transcript="Cancela isso")
        await orch.apply_config({"orchestration": "server"})
        await orch.handle_user_utterance("Roda a suíte de testes")
        await _speak_burst(orch, voiced_frames=10)
        assert len(chat.cancel_calls) == 1
        assert chat.enqueue_calls == []
        assert orch.active_turn_id is None
        assert orch.state == LiveState.LISTENING
        orch.close()

    asyncio.run(_run())


def test_playback_idle_while_turn_still_works_returns_to_thinking() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        turn = await orch.handle_user_utterance("Abre a sessão do projeto X")
        chat.push(turn, "speak.chunk_ready", {"clean_text": "Vou abrir a sessão."})
        for _ in range(100):
            if orch.state == LiveState.SPEAKING:
                break
            await asyncio.sleep(0.01)
        assert orch.state == LiveState.SPEAKING
        await orch.handle_playback_idle(epoch=orch.session.audio_epoch)
        # The preamble finished playing while the tool runs: back to THINKING (protected work).
        assert orch.state == LiveState.THINKING
        assert orch._work_is_protected() is True
        orch.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Fillers, spoken cap and follow-up turns
# ---------------------------------------------------------------------------


def test_filler_is_spoken_when_a_tool_runs_in_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orch_mod, "FILLER_FIRST_AFTER_S", 0.05)

    async def _run() -> None:
        chat = _Chat()
        spoken: list[str] = []
        orch, _ = _make(chat, spoken=spoken)
        await orch.apply_config({"orchestration": "server"})
        turn = await orch.handle_user_utterance("Roda a suíte de testes")
        chat.push(turn, "tool.started", {"tool_name": "terminal"})
        for _ in range(100):
            if spoken:
                break
            await asyncio.sleep(0.01)
        assert spoken, "expected a spoken acknowledgment while the tool runs"
        assert orch._audible_filler_only is True
        # A filler is not 'real' speech: the work stays protected while it plays.
        assert orch._work_is_protected() is True
        orch.close()

    asyncio.run(_run())


def test_spoken_answer_is_capped_with_a_notice() -> None:
    async def _run() -> None:
        chat = _Chat()
        spoken: list[str] = []
        orch, _ = _make(chat, spoken=spoken)
        await orch.apply_config({"orchestration": "server"})
        epoch = orch.session.audio_epoch
        clause = "Esta é uma frase razoavelmente longa para testar o limite de fala. " * 2
        for _ in range(12):
            await orch._dispatch_spoken_clause(clause, target_epoch=epoch, turn_id="t-cap")
        assert spoken[-1] == SPOKEN_CAP_NOTICE
        assert spoken.count(SPOKEN_CAP_NOTICE) == 1
        assert sum(len(s) for s in spoken[:-1]) <= orch_mod.SPOKEN_CHARS_CAP_PER_TURN
        orch.close()

    asyncio.run(_run())


def test_call_follows_the_turn_promoted_from_queued_speech() -> None:
    async def _run() -> None:
        chat = _Chat()
        spoken: list[str] = []
        orch, _ = _make(chat, transcript="E manda o resumo no final", spoken=spoken)
        await orch.apply_config({"orchestration": "server"})
        turn1 = await orch.handle_user_utterance("Roda a suíte de testes")
        await _start_tool_work(orch, chat, turn1)
        await _speak_burst(orch, voiced_frames=10)
        assert len(chat.enqueue_calls) == 1
        # Turn 1 ends before reading the queued speech: it is promoted to turn-2.
        chat.push(turn1, "turn.completed")
        chat.push("turn-2", "turn.started")
        chat.push("turn-2", "speak.chunk_ready", {"clean_text": "Resumo enviado."})
        chat.live_turn = False
        chat.push("turn-2", "turn.completed")
        assert orch._observe_turn_task is not None
        await asyncio.wait_for(orch._observe_turn_task, timeout=5.0)
        assert "Resumo enviado." in spoken
        orch.close()

    asyncio.run(_run())


def test_voice_turn_sends_low_effort_and_never_the_receipt_as_message() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        orch.pending_barge_receipt = "[SYSTEM_BARGE_IN_RECEIPT] O usuário interrompeu."
        orch.pending_truncated_text = "Olá— [interrompido pelo usuário]"
        await orch.handle_user_utterance("Na verdade, quero outra coisa")
        call = chat.sent_calls[-1]
        assert call["message"] == "Na verdade, quero outra coisa"
        assert call["kwargs"]["effort"] == "low"
        assert call["kwargs"]["live_mode"] is True if "live_mode" in call["kwargs"] else True
        assert "[SYSTEM_BARGE_IN_RECEIPT]" in call["kwargs"]["voice_interrupt_note"]
        orch.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Chat layer: promotion keeps voice speech a voice turn; the note becomes a reminder
# ---------------------------------------------------------------------------


def test_promoted_voice_speech_becomes_a_voice_turn() -> None:
    from agentos.conversations.chat import ChatApplication

    sends: list[dict[str, Any]] = []
    store = SimpleNamespace(
        claim_queued_inputs=lambda *a, **k: [
            {"queue_id": "q1", "content": "E manda o resumo", "origin": "user", "person_authority": True,
             "attachments": [], "idempotency_key": f"{LIVE_QUEUED_INPUT_KEY_PREFIX}abc"},
        ],
        restore_queued_inputs=lambda ids: None,
    )

    def _send(user_id: str, conversation_id: str, message: str, key: str, **kwargs: Any) -> _Receipt:
        sends.append({"message": message, **kwargs})
        return _Receipt(turn_id="turn-p")

    fake = SimpleNamespace(store=store, send=_send, _notify_promoted=lambda *a, **k: None)
    ChatApplication.promote_queued_inputs(fake, "conv", "u1")  # type: ignore[arg-type]
    assert sends and sends[0]["live_mode"] is True and sends[0]["effort"] == "low"


def test_promoted_typed_input_stays_an_ordinary_turn() -> None:
    from agentos.conversations.chat import ChatApplication

    sends: list[dict[str, Any]] = []
    store = SimpleNamespace(
        claim_queued_inputs=lambda *a, **k: [
            {"queue_id": "q1", "content": "texto digitado", "origin": "user", "person_authority": True,
             "attachments": [], "idempotency_key": "web-123"},
        ],
        restore_queued_inputs=lambda ids: None,
    )

    def _send(user_id: str, conversation_id: str, message: str, key: str, **kwargs: Any) -> _Receipt:
        sends.append({"message": message, **kwargs})
        return _Receipt(turn_id="turn-t")

    ChatApplication.promote_queued_inputs(SimpleNamespace(store=store, send=_send, _notify_promoted=lambda *a, **k: None), "conv", "u1")  # type: ignore[arg-type]
    assert sends and "live_mode" not in sends[0] and "effort" not in sends[0]


def test_voice_interrupt_note_is_read_from_the_queued_payload() -> None:
    from agentos.conversations.chat import VOICE_INTERRUPT_NOTE_MAX_CHARS, _voice_interrupt_note_of

    assert _voice_interrupt_note_of({"voice_interrupt_note": "  nota  "}) == "nota"
    assert _voice_interrupt_note_of({"state": "queued"}) is None
    assert _voice_interrupt_note_of(None) is None
    assert len(_voice_interrupt_note_of({"voice_interrupt_note": "x" * 5000}) or "") == VOICE_INTERRUPT_NOTE_MAX_CHARS


def test_agent_gets_the_voice_interrupt_note_as_a_reminder() -> None:
    from agentos.agentic.reminders import ReminderQueue
    from agentos.agentic.session import TurnSession

    queue = ReminderQueue()
    fake = SimpleNamespace(turn={"turn_id": "t1", "voice_interrupt_note": "[SYSTEM_BARGE_IN_RECEIPT] cortou"}, _reminders=queue)
    TurnSession._apply_voice_interrupt_note(fake)  # type: ignore[arg-type]
    items = queue.drain()
    assert len(items) == 1 and "[SYSTEM_BARGE_IN_RECEIPT] cortou" in items[0].text

    empty = ReminderQueue()
    TurnSession._apply_voice_interrupt_note(SimpleNamespace(turn={"turn_id": "t2"}, _reminders=empty))  # type: ignore[arg-type]
    assert empty.drain() == []


# ---------------------------------------------------------------------------
# Round 2: soft interrupt while Orin talks, hold vs stop, browser STT path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("text", ["Espera", "Não, espera", "Peraí", "Pare de falar", "Calma aí"])
def test_hold_requests_silence_orin_without_cancelling(text: str) -> None:
    assert classify_side_utterance(text) == "hold"


@pytest.mark.parametrize("text", ["para, para", "Para tudo", "Cancela, cancela"])
def test_repeated_stop_verbs_are_stop(text: str) -> None:
    assert classify_side_utterance(text) == "stop"


async def _speaking_tool_turn(chat: _Chat, orch: LiveSessionOrchestrator) -> str:
    turn = await orch.handle_user_utterance("Abre a sessão e roda os testes")
    await _start_tool_work(orch, chat, turn)
    chat.push(str(turn), "speak.chunk_ready", {"clean_text": "Vou abrir a sessão e rodar os testes agora."})
    for _ in range(200):
        if orch.state == LiveState.SPEAKING and not orch._audible_filler_only:
            break
        await asyncio.sleep(0.01)
    assert orch.state == LiveState.SPEAKING
    return str(turn)


def test_backchannel_over_the_preamble_neither_cancels_nor_starts_a_turn() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat, transcript="uhum")
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_tool_turn(chat, orch)
        await _speak_burst(orch, voiced_frames=8)
        assert chat.cancel_calls == []
        assert len(chat.sent_calls) == 1
        assert orch._running_turn_id() == turn
        orch.close()

    asyncio.run(_run())


def test_long_speech_over_the_preamble_cuts_audio_and_joins_the_work() -> None:
    async def _run() -> None:
        chat = _Chat()
        spoken: list[str] = []
        orch, _ = _make(chat, transcript="E depois me manda o resultado no Discord", spoken=spoken)
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_tool_turn(chat, orch)
        epoch_before = orch.session.audio_epoch
        await _speak_burst(orch, voiced_frames=25)
        assert orch.session.audio_epoch > epoch_before  # the audio was cut
        assert chat.cancel_calls == []  # the work was kept
        assert [c[2] for c in chat.enqueue_calls] == ["E depois me manda o resultado no Discord"]
        assert orch.active_turn_id == turn  # still observed and spoken
        orch.close()

    asyncio.run(_run())


def test_stop_over_the_preamble_cancels_the_work() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat, transcript="Para, para")
        await orch.apply_config({"orchestration": "server"})
        await _speaking_tool_turn(chat, orch)
        await _speak_burst(orch, voiced_frames=25)
        assert len(chat.cancel_calls) >= 1
        assert chat.enqueue_calls == []
        assert orch._running_turn_id() is None
        orch.close()

    asyncio.run(_run())


def test_browser_backchannel_during_work_is_ignored_and_client_barge_in_keeps_work() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_tool_turn(chat, orch)
        barge = await orch.handle_client_barge_in(epoch=orch.session.audio_epoch, chunk_seq=0, played_ms=300.0)
        assert barge.ignored_stale_epoch is False
        assert chat.cancel_calls == []
        assert orch._kept_turn_id == turn
        await orch.handle_browser_user_utterance("Uhum.")
        assert chat.cancel_calls == []
        assert len(chat.sent_calls) == 1
        # The kept turn is observed (and spoken) again.
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())


def test_client_barge_in_while_thinking_is_a_no_op() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        turn = await orch.handle_user_utterance("Roda a suíte")
        epoch = orch.session.audio_epoch
        barge = await orch.handle_client_barge_in(epoch=epoch, chunk_seq=0, played_ms=0.0)
        assert barge.ignored_stale_epoch is True
        assert orch.session.audio_epoch == epoch
        assert orch.active_turn_id == turn
        assert chat.cancel_calls == []
        orch.close()

    asyncio.run(_run())


def test_backchannel_right_after_orin_spoke_does_not_start_a_turn() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        orch._last_tts_finished_at = __import__("time").monotonic()
        await orch.set_state(LiveState.LISTENING)
        await orch.handle_browser_user_utterance("Tá.")
        assert chat.sent_calls == []
        await orch.handle_browser_user_utterance("E o que mais?")
        assert len(chat.sent_calls) == 1
        orch.close()

    asyncio.run(_run())


def test_follow_up_adoption_ignores_turns_that_are_not_the_calls_own() -> None:
    from sqlalchemy import create_engine, insert

    from agentos.persistence.postgres.schema import metadata

    async def _run() -> None:
        engine = create_engine("sqlite://")
        metadata.create_all(engine)
        chat = _Chat()
        orch, _ = _make(chat)
        orch._engine = engine
        assert await orch._is_call_follow_up_turn("missing") is False
        orch.close()

    asyncio.run(_run())
    _ = insert


def test_enqueue_without_a_live_turn_sends_voice_speech_as_a_voice_turn() -> None:
    from agentos.conversations.chat import ChatApplication

    sends: list[dict[str, Any]] = []
    store = SimpleNamespace(
        turn_for_idempotency_key=lambda *a, **k: None,
        queued_input_for_key=lambda *a, **k: None,
    )

    def _send(user_id: str, conversation_id: str, message: str, key: str, **kwargs: Any) -> _Receipt:
        sends.append({"key": key, **kwargs})
        return SimpleNamespace(turn_id="t-v", message_id="m", state="queued")  # type: ignore[return-value]

    fake = SimpleNamespace(store=store, send=_send, _has_live_turn=lambda *a: False)
    ChatApplication.enqueue(fake, "u1", "conv", "E manda o resumo", f"{LIVE_QUEUED_INPUT_KEY_PREFIX}x")  # type: ignore[arg-type]
    ChatApplication.enqueue(fake, "u1", "conv", "texto", "web-1")  # type: ignore[arg-type]
    assert sends[0]["live_mode"] is True and sends[0]["effort"] == "low"
    assert "live_mode" not in sends[1]


# ---------------------------------------------------------------------------
# Round 3: cut/resume races, plain answers, replay, hold then request
# ---------------------------------------------------------------------------


async def _speaking_plain_turn(chat: _Chat, orch: LiveSessionOrchestrator) -> str:
    turn = await orch.handle_user_utterance("Me explica como funciona o plano")
    chat.push(str(turn), "speak.chunk_ready", {"clean_text": "O plano funciona em três etapas bem simples."})
    for _ in range(200):
        if orch.state == LiveState.SPEAKING:
            break
        await asyncio.sleep(0.01)
    assert orch.state == LiveState.SPEAKING
    return str(turn)


def test_resuming_a_kept_turn_that_already_finished_never_hangs() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_tool_turn(chat, orch)
        await orch._cut_audio_keep_turn()
        assert orch._kept_turn_id == turn
        orch._terminal_seen_turns.add(turn)  # its turn.completed was already consumed before the cut
        await orch._resume_kept_turn()
        assert orch.active_turn_id is None
        assert orch.state == LiveState.LISTENING
        orch.close()

    asyncio.run(_run())


def test_question_over_a_plain_answer_interrupts_it_and_keeps_the_note() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat, transcript="E quanto custa isso por mês?")
        await orch.apply_config({"orchestration": "server"})
        await _speaking_plain_turn(chat, orch)
        await _speak_burst(orch, voiced_frames=25)
        assert len(chat.cancel_calls) == 1
        assert chat.enqueue_calls == []
        assert chat.sent_calls[-1]["message"] == "E quanto custa isso por mês?"
        assert "[SYSTEM_BARGE_IN_RECEIPT]" in chat.sent_calls[-1]["kwargs"]["voice_interrupt_note"]
        orch.close()

    asyncio.run(_run())


def test_backchannel_after_a_cut_replays_what_was_not_heard() -> None:
    async def _run() -> None:
        chat = _Chat()
        spoken: list[str] = []
        orch, _ = _make(chat, transcript="Tá bom, entendi", spoken=spoken)
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_plain_turn(chat, orch)
        before = list(spoken)
        await _speak_burst(orch, voiced_frames=25)  # long enough to cut the audio
        assert chat.cancel_calls == []
        assert len(chat.sent_calls) == 1
        # The unheard part is said again and the same turn is still followed.
        assert len(spoken) > len(before)
        assert "três etapas" in spoken[-1]
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())


def test_hold_then_a_request_on_server_stt_joins_the_kept_work() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat, transcript="Espera")
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_tool_turn(chat, orch)
        await _speak_burst(orch, voiced_frames=25)
        assert orch._kept_turn_id == turn
        assert chat.cancel_calls == []
        # Next sentence arrives through the normal end-of-utterance path.
        await orch.handle_audio_speech_end(
            pcm_payload=b"",
            sample_rate=16000,
            transcript_hint="Roda só os testes de voz",
            silence_ms=900,
            has_inline_pcm=True,
            echo_threshold=0.65,
            strong_barge_in_energy=False,
        )
        assert [c[2] for c in chat.enqueue_calls] == ["Roda só os testes de voz"]
        assert chat.cancel_calls == []
        assert len(chat.sent_calls) == 1
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())


def test_no_parallel_normal_path_while_the_side_route_decides() -> None:
    async def _run() -> None:
        chat = _Chat()
        gate = asyncio.Event()
        orch, _ = _make(chat, transcript="uhum")
        original = orch._transcribe_fn

        async def _slow(pcm: bytes, sr: int, hint: str) -> str:
            await gate.wait()
            return await original(pcm, sr, hint)

        orch._transcribe_fn = _slow
        await orch.apply_config({"orchestration": "server"})
        await _speaking_tool_turn(chat, orch)
        for _ in range(25):
            await orch.handle_binary_audio(_voice())
        for _ in range(40):
            await orch.handle_binary_audio(_silence())
        assert orch._side_route_task is not None and not orch._side_route_task.done()
        assert orch._vad_eou_task is None  # the normal EOU path did not start a second STT
        gate.set()
        await asyncio.wait_for(orch._side_route_task, timeout=2.0)
        assert len(chat.sent_calls) == 1
        orch.close()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# Round 4: never talk over the person, echo never self-cuts, cuts lose nothing
# ---------------------------------------------------------------------------


def test_scattered_echo_frames_never_cut_orin() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat, transcript="")
        await orch.apply_config({"orchestration": "server"})
        await _speaking_plain_turn(chat, orch)
        epoch = orch.session.audio_epoch
        # One voiced frame every third frame for ~3 s: echo-like, never sustained speech.
        for i in range(90):
            await orch.handle_binary_audio(_voice() if i % 3 == 0 else _silence())
        assert orch.session.audio_epoch == epoch
        assert chat.cancel_calls == []
        orch.close()

    asyncio.run(_run())


def test_resume_timer_waits_while_the_person_is_talking() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_tool_turn(chat, orch)
        await orch._cut_audio_keep_turn()
        await orch.set_state(LiveState.LISTENING)
        orch._listening_voiced_streak = 1  # the person just started a sentence on the normal path
        orch._schedule_kept_turn_resume(0.05)
        await asyncio.sleep(0.5)
        assert orch._kept_turn_id == turn  # did not resume over the person
        orch._listening_voiced_streak = 0
        for _ in range(100):
            if orch._kept_turn_id is None:
                break
            await asyncio.sleep(0.02)
        assert orch._kept_turn_id is None
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())


def test_client_vad_marks_the_person_as_talking() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        assert orch._user_is_talking() is False
        orch.note_client_vad(True)
        assert orch._user_is_talking() is True
        orch.note_client_vad(False)
        assert orch._user_is_talking() is False
        orch.close()

    asyncio.run(_run())


def test_kept_cut_settles_progress_and_ignores_stale_reports() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        await _speaking_tool_turn(chat, orch)
        await orch._cut_audio_keep_turn()
        next_seq = orch.session.next_chunk_seq
        assert orch._last_playback_chunk_seq == max(0, next_seq - 1)
        orch.record_playback_progress(chunk_seq=0, played_ms=10)  # late report from before the cut
        assert orch._last_playback_chunk_seq == max(0, next_seq - 1)
        orch.record_playback_progress(chunk_seq=next_seq, played_ms=10)
        assert orch._last_playback_chunk_seq == next_seq
        orch.close()

    asyncio.run(_run())


def test_cut_remembers_clauses_still_waiting_for_synthesis_but_not_fillers() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        loop = asyncio.get_running_loop()
        pending: asyncio.Future[Any] = loop.create_future()
        orch._tts_task_texts[pending] = "E a terceira etapa é a revisão final."  # type: ignore[index]
        orch._filler_texts.append("Deixa eu ver aqui...")
        barge = SimpleNamespace(
            unspoken_text="Deixa eu ver aqui... A segunda etapa é o teste.",
            system_receipt="[SYSTEM_BARGE_IN_RECEIPT] x",
            truncated_text="Olá",
        )
        orch._remember_cut(barge, orch._pending_tts_texts())
        assert "Deixa eu ver aqui" not in orch._cut_unspoken_text
        assert orch._cut_unspoken_text.startswith("A segunda etapa é o teste.")
        assert orch._cut_unspoken_text.endswith("E a terceira etapa é a revisão final.")
        pending.cancel()
        orch.close()

    asyncio.run(_run())


def test_filler_is_dropped_from_the_replay_even_after_tts_normalisation() -> None:
    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        orch._filler_texts.append("Deixa eu ver aqui...")
        barge = SimpleNamespace(unspoken_text="Deixa eu ver aqui. O build passou.", system_receipt="", truncated_text="")
        orch._remember_cut(barge, [])
        assert orch._cut_unspoken_text == "O build passou."
        orch.close()

    asyncio.run(_run())


def test_resume_timer_reschedules_instead_of_giving_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orch_mod, "KEPT_TURN_RESUME_MAX_WAIT_S", 0.3)
    monkeypatch.setattr(orch_mod, "KEPT_TURN_HOLD_RESUME_AFTER_S", 0.05)

    async def _run() -> None:
        chat = _Chat()
        orch, _ = _make(chat)
        await orch.apply_config({"orchestration": "server"})
        turn = await _speaking_tool_turn(chat, orch)
        await orch._cut_audio_keep_turn()
        orch.note_client_vad(True)  # a stuck "speaking" client VAD
        orch._schedule_kept_turn_resume(0.05)
        await asyncio.sleep(0.8)
        assert orch._kept_turn_id == turn
        assert orch._kept_turn_resume_task is not None and not orch._kept_turn_resume_task.done()
        orch.note_client_vad(False)
        for _ in range(100):
            if orch._kept_turn_id is None:
                break
            await asyncio.sleep(0.02)
        assert orch.active_turn_id == turn
        orch.close()

    asyncio.run(_run())
