"""Regression tests verifying removal of hardcoded PT-BR across WS2.2 runtime modules."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import insert

from agentos.agentic.prompts import (
    FRIEND_SYSTEM_PROMPT_SECTION,
    LIVE_MODE_SPEAK_GUIDANCE,
    PULSE_SYSTEM_PROMPT_SECTION,
)
from agentos.discord.audio_transcriber import DiscordAudioTranscriber
from agentos.discord.formatter import (
    AGENT_ANSWERS_HEADER,
    build_decision_card,
    build_live_progress_embed,
    build_progress_components,
    build_resolved_decision_components,
    format_agent_question_answers,
)
from agentos.i18n.store import UserLanguageStore
from agentos.live_voice import engines
from agentos.live_voice.providers import (
    MultiProviderSTTAdapter,
    STTTranscriptionResult,
    VoiceConfig,
)
from agentos.live_voice.session import (
    WakeCheckRequest,
    _resolve_initial_session_language,
)
from agentos.persistence.postgres.migrate import upgrade
from agentos.persistence.postgres.schema import pulse_instances
from agentos.persistence.sqlite import create_local_engine
from agentos.pipelines import events as pipeline_events
from agentos.pipelines.goal import (
    GoalController,
    GoalDeps,
    GoalError,
    TurnEvidence,
)
from agentos.pipelines.goal_evaluator import (
    EVALUATOR_SYSTEM,
    EvaluatorFailed,
    ModelChoice,
    ModelReply,
    evaluate,
    evaluate_goal,
)
from agentos.pipelines.store import PipelineStore


def test_prompts_are_neutral_english_and_preserve_aliases() -> None:
    assert FRIEND_SYSTEM_PROMPT_SECTION == PULSE_SYSTEM_PROMPT_SECTION
    assert "candor >= 0.50" in PULSE_SYSTEM_PROMPT_SECTION
    assert "manage_session" in PULSE_SYSTEM_PROMPT_SECTION
    assert 'delivery="queue"' in PULSE_SYSTEM_PROMPT_SECTION
    assert "tool_permission" in PULSE_SYSTEM_PROMPT_SECTION

    for forbidden in ("pt-BR", "português do Brasil", "Companheiro Pessoal", "Modo Voz Ao Vivo", "Você está"):
        assert forbidden.lower() not in PULSE_SYSTEM_PROMPT_SECTION.lower()
        assert forbidden.lower() not in LIVE_MODE_SPEAK_GUIDANCE.lower()

    assert "<LanguagePolicy>" in LIVE_MODE_SPEAK_GUIDANCE
    assert "<speak>" in LIVE_MODE_SPEAK_GUIDANCE
    assert "recall" in LIVE_MODE_SPEAK_GUIDANCE


def test_live_voice_defaults_are_auto_and_tts_instructions_respect_language() -> None:
    assert VoiceConfig().language == "auto"
    assert STTTranscriptionResult(text="hello").language == "auto"
    assert WakeCheckRequest().language == "auto"

    # Non-Portuguese languages must NEVER receive Portuguese guards
    for lang in ("auto", "en", "en-US", "es", "ja", "fr", "de"):
        out = engines.normalize_tts_instructions("speak calmly", language=lang)
        assert out == "speak calmly"
        assert "português" not in out.lower()
        assert "pt-br" not in out.lower()
        assert engines.normalize_tts_instructions(None, language=lang) == ""

    # Portuguese still receives Brazilian Portuguese guards via both new and alias helpers
    pt_out = engines.normalize_tts_instructions("tom calmo", language="pt-BR")
    assert "pt-BR" in pt_out
    assert "nunca use sotaque de portugal" in pt_out.lower()
    assert engines.normalize_ptbr_instructions("tom calmo", language="pt-BR") == pt_out


def test_stt_adapters_omit_language_in_auto_and_send_iso_when_explicit() -> None:
    cred = engines.CloudCredential("openai", "https://api.openai.com/v1", "sk-test")
    seen_openai: list[str] = []

    def openai_handler(request: httpx.Request) -> httpx.Response:
        seen_openai.append(request.content.decode("latin1"))
        return httpx.Response(200, json={"text": "hello world"})

    pcm = b"\x10\x20" * 400
    engines.transcribe_openai_compatible(
        cred, pcm, sample_rate=16000, language="auto", transport=httpx.MockTransport(openai_handler)
    )
    assert 'name="language"' not in seen_openai[-1]

    engines.transcribe_openai_compatible(
        cred, pcm, sample_rate=16000, language="Japanese", transport=httpx.MockTransport(openai_handler)
    )
    assert 'name="language"' in seen_openai[-1]
    assert "\r\n\r\nja\r\n" in seen_openai[-1]

    or_cred = engines.CloudCredential("openrouter", "https://openrouter.ai/api/v1", "sk-or-test")
    seen_or: list[dict[str, Any]] = []

    def or_handler(request: httpx.Request) -> httpx.Response:
        seen_or.append(json.loads(request.content))
        return httpx.Response(200, json={"text": "bonjour"})

    engines.transcribe_openrouter(
        or_cred, pcm, sample_rate=16000, language="auto", transport=httpx.MockTransport(or_handler)
    )
    assert "language" not in seen_or[-1]

    engines.transcribe_openrouter(
        or_cred, pcm, sample_rate=16000, language="fr-FR", transport=httpx.MockTransport(or_handler)
    )
    assert seen_or[-1]["language"] == "fr"

    # MultiProviderSTTAdapter passes None in auto mode and ISO code when explicit
    captured_langs: list[str | None] = []

    def fake_transport(_pcm: bytes, *, sample_rate: int, language: str | None, provider: str, model_id: str) -> str:
        captured_langs.append(language)
        return "ok"

    adapter = MultiProviderSTTAdapter(transport_fn=fake_transport)
    res_auto = adapter.transcribe(pcm, sample_rate=16000, language="auto")
    assert res_auto.language == "auto"
    assert captured_langs[-1] is None

    res_es = adapter.transcribe(pcm, sample_rate=16000, language="es-MX")
    assert res_es.language == "es-MX"
    assert captured_langs[-1] == "es"


def test_openrouter_tts_respects_non_pt_language_without_forcing_pt() -> None:
    or_cred = engines.CloudCredential("openrouter", "https://openrouter.ai/api/v1", "sk-or-test")
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=b"ID3fake", headers={"content-type": "audio/mpeg"})

    engines.synthesize_openrouter_speech(
        or_cred,
        "Hello there",
        model_id="elevenlabs/eleven-multilingual-v2",
        voice="sarah",
        language="en-US",
        transport=httpx.MockTransport(handler),
    )
    assert seen[-1]["language_code"] == "en"
    assert "instructions" not in seen[-1]

    engines.synthesize_openrouter_speech(
        or_cred,
        "Auto language",
        model_id="elevenlabs/eleven-multilingual-v2",
        voice="sarah",
        language="auto",
        transport=httpx.MockTransport(handler),
    )
    assert "language_code" not in seen[-1]
    assert "instructions" not in seen[-1]


def test_live_voice_session_resolves_initial_language_from_store_and_pulse_instances(tmp_path) -> None:
    engine = create_local_engine(f"sqlite:///{tmp_path / 'lv_lang.db'}")
    upgrade(engine)
    services = SimpleNamespace(engine=engine)

    # Default with no prefs -> "auto"
    assert _resolve_initial_session_language(services, "user-1", "conv-1") == "auto"

    # User preferred language set to Japanese -> "ja"
    UserLanguageStore(engine).set_preferred_language("user-1", "ja")
    assert _resolve_initial_session_language(services, "user-1", "conv-1") == "ja"

    # Pulse instance override on that conversation wins over user preference
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(pulse_instances).values(
                pulse_id="pulse_test_1",
                user_id="user-1",
                slug="main",
                display_name="Pulse",
                is_primary=True,
                status="active",
                response_language="es-MX",
                primary_conversation_id="conv-1",
                created_at=now,
                updated_at=now,
            )
        )
    assert _resolve_initial_session_language(services, "user-1", "conv-1") == "es-MX"


def test_goal_evaluator_and_pipelines_i18n(tmp_path) -> None:
    # 1. Evaluator injects <LanguagePolicy> when response_language is supplied and translates errors
    seen_messages: list[list[dict[str, str]]] = []

    class FakeModel:
        def __init__(self, reply_text: str) -> None:
            self.reply_text = reply_text

        def complete(self, choice: ModelChoice, messages: list[dict[str, str]]) -> ModelReply:
            seen_messages.append(messages)
            return ModelReply(self.reply_text, 10, 5)

    choice = ModelChoice("openai", "gpt-4o-mini", None, False)
    res = evaluate(
        FakeModel('```json\n{"done": true, "reason": "All tests passed."}\n```'),
        choice,
        "Run tests",
        "Tests passed",
        (),
        response_language="ja",
    )
    assert res.done is True
    assert "<LanguagePolicy>" in seen_messages[-1][0]["content"]
    assert "ja" in seen_messages[-1][0]["content"]
    assert EVALUATOR_SYSTEM in seen_messages[-1][0]["content"]

    with pytest.raises(EvaluatorFailed) as bad_en:
        evaluate_goal(FakeModel("not json"), choice, "Run tests", "out", ())
    assert bad_en.value.code == "EVALUATOR_INVALID_OUTPUT"
    assert "invalid response" in str(bad_en.value).lower()
    assert "avaliador" not in str(bad_en.value).lower()

    with pytest.raises(EvaluatorFailed) as bad_pt:
        evaluate_goal(FakeModel("not json"), choice, "Run tests", "out", (), locale="pt-BR")
    assert bad_pt.value.code == "EVALUATOR_INVALID_OUTPUT"
    assert "avaliador" in str(bad_pt.value).lower()

    # 2. GoalController errors default to English and respect user ui_locale
    engine = create_local_engine(f"sqlite:///{tmp_path / 'goal_i18n.db'}")
    upgrade(engine)
    runs = PipelineStore(engine)

    class DummyEvidence:
        def turn_evidence(self, turn: Any) -> TurnEvidence:
            return TurnEvidence("", (), 0, 0)

        def usage_total(self, conversation_id: str) -> tuple[int, int]:
            return (0, 0)

        def has_pending_work(self, turn: Any) -> bool:
            return False

    ctrl = GoalController(
        GoalDeps(
            runs=runs,
            evidence=DummyEvidence(),
            send=lambda *a, **kw: SimpleNamespace(turn_id="t-1"),
            emit=lambda *a, **kw: None,
        )
    )
    with pytest.raises(GoalError) as err_en:
        ctrl.start(user_id="u-en", conversation_id="c-1", objective="")
    assert err_en.value.code == "GOAL_OBJECTIVE_INVALID"
    assert "Objective must be between" in err_en.value.message

    UserLanguageStore(engine).set_ui_locale("u-pt", "pt-BR")
    with pytest.raises(GoalError) as err_pt:
        ctrl.start(user_id="u-pt", conversation_id="c-2", objective="")
    assert err_pt.value.code == "GOAL_OBJECTIVE_INVALID"
    assert "objetivo deve ter" in err_pt.value.message.lower()

    # 3. Pipeline events default to English and support pt-BR
    ev_en = pipeline_events.goal_evaluated(
        run_id="r-1", turn_index=2, met=True, reason="ok", evaluator_model="m"
    )
    assert "Evaluate" in ev_en.summary and "Turn 2" in ev_en.summary
    ev_pt = pipeline_events.goal_evaluated(
        run_id="r-1", turn_index=2, met=True, reason="ok", evaluator_model="m", locale="pt-BR"
    )
    assert "Avaliar" in ev_pt.summary and "Turno 2" in ev_pt.summary

    cont_en = pipeline_events.goal_continued(run_id="r-1", turn_index=3, used_tokens=100)
    assert "Running" in cont_en.summary and "Turn 3" in cont_en.summary


def test_discord_formatter_and_audio_transcriber_i18n(tmp_path) -> None:
    # Default canonical English
    assert AGENT_ANSWERS_HEADER == "Answers to agent questions:"
    embed_en = build_live_progress_embed({"state": "running", "title": "Build", "conversation_id": "c-1"})
    assert "Running" in embed_en["title"]
    assert embed_en["footer"]["text"] == "Session: c-1"
    comps_en = build_progress_components("bind-1", active=True)
    assert comps_en[0]["components"][0]["label"] == "Stop session"
    resolved_en = build_resolved_decision_components()
    assert resolved_en[0]["components"][0]["label"] == "✔ Answered"
    qa_en = format_agent_question_answers([("Pick DB", "Postgres")])
    assert qa_en.startswith("Answers to agent questions:")

    _, card_comps_en = build_decision_card(
        {"kind": "tool_permission", "request": {"tool_name": "bash"}},
        [
            {"binding_id": "b1", "action_kind": "tool_permission", "payload": {"decision": "allow_once"}},
            {"binding_id": "b2", "action_kind": "tool_permission", "payload": {"decision": "deny"}},
        ],
    )
    assert card_comps_en[0]["components"][0]["label"] == "Allow once"
    assert card_comps_en[0]["components"][1]["label"] == "Deny"

    # Explicit pt-BR support
    embed_pt = build_live_progress_embed(
        {"state": "running", "title": "Build", "conversation_id": "c-1"},
        locale="pt-BR",
    )
    assert "Em execução" in embed_pt["title"]
    assert embed_pt["footer"]["text"] == "Sessão: c-1"
    comps_pt = build_progress_components("bind-1", active=True, locale="pt-BR")
    assert comps_pt[0]["components"][0]["label"] == "Parar sessão"
    resolved_pt = build_resolved_decision_components(locale="pt-BR")
    assert resolved_pt[0]["components"][0]["label"] == "✔ Respondido"

    # DiscordAudioTranscriber resolves STT language via resolve_stt_language_code + UserLanguageStore
    engine = create_local_engine(f"sqlite:///{tmp_path / 'discord_stt.db'}")
    upgrade(engine)
    seen_whisper_langs: list[str | None] = []

    class FakeWhisper:
        def is_installed(self) -> bool:
            return True

        def transcribe_file(self, path: Any, *, language: str | None = None) -> str:
            seen_whisper_langs.append(language)
            return "hello from audio"

    transcriber = DiscordAudioTranscriber(engine=engine, whisper_engine=FakeWhisper())  # type: ignore[arg-type]
    assert transcriber.transcribe_audio(user_id="u-auto", audio_bytes=b"OggSfake") == "hello from audio"
    assert seen_whisper_langs[-1] is None  # auto -> multilingual detection

    UserLanguageStore(engine).set_preferred_language("u-ja", "Japanese")
    assert transcriber.transcribe_audio(user_id="u-ja", audio_bytes=b"OggSfake") == "hello from audio"
    assert seen_whisper_langs[-1] == "ja"
