from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import threading
import time
from typing import Any, Iterator, Mapping

import pytest
from sqlalchemy import create_engine, insert, select

from agentos.agentic.effort import EFFORT_LEVELS, apply_effort
from agentos.agentic.events import AgentActivityEventType
from agentos.agentic.provider_stream import (
    HTTPProviderStreamTransport,
    NormalizedStreamItem,
    StreamKind,
)
from agentos.agentic.transport_factory import PROVIDER_BASE_URLS
from agentos.conversations.chat import ChatApplication, PostgresChatStore
from agentos.live_voice.fast_llm import (
    ESCALATE_MARKER,
    FastDone,
    FastEscalate,
    FastSpeakChunk,
    FastTextDelta,
    FastVoiceTarget,
    LiveVoiceFastResponder,
    _build_voice_system_prompt,
    build_compact_voice_messages,
    resolve_fast_voice_provider,
    should_escalate_to_full_agent,
)
from agentos.persistence.postgres.agentic_activity import PostgresAgenticActivityStore
from agentos.persistence.postgres.provider_api_keys import PostgresProviderApiKeyAdapter
from agentos.persistence.postgres.schema import (
    conversation_activity_events,
    conversation_messages,
    conversation_turns,
    conversations,
    metadata,
    provider_configurations,
    provider_model_catalog,
    provider_model_favorites,
)
from agentos.persistence.provider_secrets import ProviderSecretCipher


def _make_engine():
    engine = create_engine("sqlite:///:memory:", future=True)
    metadata.create_all(engine)
    return engine


def _seed_provider(
    engine,
    cipher: ProviderSecretCipher,
    *,
    user_id: str,
    provider: str,
    api_key: str,
    enabled: bool = True,
    base_url: str | None = None,
    catalog_models: tuple[str, ...] = (),
) -> None:
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(provider_configurations).values(
                user_id=user_id,
                provider=provider,
                enabled=enabled,
                model=None,
                base_url=base_url,
                secret_ref=f"secret:{provider}",
                key_cooldown_seconds=60,
                created_at=now,
                updated_at=now,
            )
        )
        for model_id in catalog_models:
            conn.execute(
                insert(provider_model_catalog).values(
                    user_id=user_id,
                    provider=provider,
                    model_id=model_id,
                    catalog_base_url=base_url,
                    display_name=model_id,
                    context_window=128000,
                    capabilities=[],
                    input_modalities=["text"],
                    output_modalities=["text"],
                    refreshed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
    PostgresProviderApiKeyAdapter(engine, cipher=cipher).add_key(
        {"user_id": user_id, "provider": provider, "api_key": api_key}
    )


# ===========================================================================
# 1. transport_factory & effort='none' / disable_thinking
# ===========================================================================


def test_groq_base_url_and_effort_none_disable_thinking_payloads() -> None:
    assert PROVIDER_BASE_URLS["groq"] == "https://api.groq.com/openai/v1"
    # UI EFFORT_LEVELS remains untouched
    assert "none" not in EFFORT_LEVELS

    or_payload = apply_effort("openrouter", {"model": "google/gemini-2.5-flash"}, "none")
    assert or_payload["reasoning"] == {"effort": "none"}

    nv_payload = apply_effort("nvidia", {"model": "qwen/qwen3-235b"}, "none")
    assert nv_payload["chat_template_kwargs"] == {"enable_thinking": False}

    # Verify HTTPProviderStreamTransport._request_for forwards disable_thinking / effort="none"
    transport = HTTPProviderStreamTransport(
        provider="openrouter",
        base_url="https://openrouter.ai/api/v1",
        api_key="sk-test",
        model="google/gemini-2.5-flash",
    )
    _ep, _hdrs, payload = transport._request_for(
        [{"role": "user", "content": "oi"}],
        [],
        None,
        120,
        effort="none",
        disable_thinking=True,
    )
    assert payload["reasoning"] == {"effort": "none"}
    transport.close()


def test_p0_1_apply_effort_only_injects_thinking_off_where_supported() -> None:
    # OpenRouter: inject reasoning={"effort":"none"} ONLY on known reasoning/thinking models
    for reasoning_model in (
        "google/gemini-2.5-flash",
        "qwen/qwen3-32b",
        "deepseek/deepseek-r1",
        "openai/o3-mini",
        "openai/gpt-5",
        "anthropic/claude-3.7-sonnet",
        "anthropic/claude-sonnet-4-5",
        "anthropic/claude-opus-5-5",
        "z-ai/glm-4.5",
        "moonshotai/kimi-k2-thinking",
    ):
        payload = apply_effort(
            "openrouter",
            {"model": reasoning_model},
            "none",
            model_id=reasoning_model,
            disable_thinking=True,
        )
        assert payload.get("reasoning") == {"effort": "none"}, reasoning_model

    for non_reasoning_model in (
        "openai/gpt-4o-mini",
        "meta-llama/llama-3.1-8b-instruct",
        "anthropic/claude-3-5-haiku-latest",
    ):
        payload = apply_effort(
            "openrouter",
            {"model": non_reasoning_model},
            "none",
            model_id=non_reasoning_model,
            disable_thinking=True,
        )
        assert "reasoning" not in payload, non_reasoning_model
        assert "chat_template_kwargs" not in payload, non_reasoning_model

    # Groq: inject reasoning_effort="none" ONLY on qwen/deepseek models, NEVER llama
    for groq_reasoning in ("qwen/qwen3-32b", "deepseek-r1-distill-llama-70b"):
        payload = apply_effort(
            "groq",
            {"model": groq_reasoning},
            "none",
            model_id=groq_reasoning,
            disable_thinking=True,
        )
        assert payload.get("reasoning_effort") == "none", groq_reasoning

    for groq_llama in ("llama-3.1-8b-instant", "llama-3.3-70b-versatile"):
        payload = apply_effort(
            "groq",
            {"model": groq_llama},
            "none",
            model_id=groq_llama,
            disable_thinking=True,
        )
        assert "reasoning_effort" not in payload, groq_llama
        assert "chat_template_kwargs" not in payload, groq_llama

    # NVIDIA: inject chat_template_kwargs ONLY when provider == "nvidia"
    nv_payload = apply_effort(
        "nvidia",
        {"model": "meta/llama-3.1-8b-instruct"},
        "none",
        disable_thinking=True,
    )
    assert nv_payload["chat_template_kwargs"] == {"enable_thinking": False}

    # NEVER inject chat_template_kwargs on openai, gemini, or google (including via transport)
    for provider_name, model_name in (
        ("openai", "gpt-4o-mini"),
        ("openai", "gemini-2.5-flash"),
        ("gemini", "gemini-2.5-flash"),
        ("google", "gemini-2.5-flash"),
        ("anthropic", "claude-haiku-4-5-20251001"),
    ):
        payload = apply_effort(
            provider_name,
            {"model": model_name},
            "none",
            model_id=model_name,
            disable_thinking=True,
        )
        assert "chat_template_kwargs" not in payload, (provider_name, model_name)
        assert "reasoning_effort" not in payload, (provider_name, model_name)
        assert "reasoning" not in payload, (provider_name, model_name)

    oai_transport = HTTPProviderStreamTransport(
        provider="openai",
        base_url="https://api.openai.com/v1",
        api_key="sk-test",
        model="gpt-4o-mini",
    )
    _ep, _hdrs, oai_payload = oai_transport._request_for(
        [{"role": "user", "content": "oi"}],
        [],
        None,
        120,
        effort="none",
        disable_thinking=True,
    )
    assert "chat_template_kwargs" not in oai_payload
    assert "reasoning_effort" not in oai_payload
    oai_transport.close()


def test_p0_1_fast_model_swap_for_anthropic_sonnet_and_nvidia_slow_via_catalog_or_favorites() -> None:
    engine = _make_engine()
    cipher = ProviderSecretCipher.from_environment(required=False)
    user_id = "u_swap"
    now = datetime.now(UTC)

    # Anthropic with claude-sonnet-4-5 in conversation + claude-haiku in favorites -> swaps to haiku
    _seed_provider(
        engine,
        cipher,
        user_id=user_id,
        provider="anthropic",
        api_key="sk-ant-test",
    )
    with engine.begin() as conn:
        conn.execute(
            insert(provider_model_favorites).values(
                user_id=user_id,
                provider="anthropic",
                model_id="claude-haiku-4-5-20251001",
                created_at=now,
            )
        )

    target_ant = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="anthropic",
        conversation_model_id="claude-sonnet-4-5",
        secret_cipher=cipher,
    )
    assert target_ant is not None
    assert target_ant.provider == "anthropic"
    assert target_ant.model_id == "claude-haiku-4-5-20251001"
    assert target_ant.source == "conversation"

    # NVIDIA with slow non-fast model + meta/llama-3.1-8b-instruct in catalog -> swaps to fast model
    _seed_provider(
        engine,
        cipher,
        user_id=user_id,
        provider="nvidia",
        api_key="nvapi-test",
        catalog_models=("moonshotai/kimi-k2-instruct", "meta/llama-3.1-8b-instruct"),
    )
    target_nv = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="nvidia",
        conversation_model_id="moonshotai/kimi-k2-instruct",
        secret_cipher=cipher,
    )
    assert target_nv is not None
    assert target_nv.provider == "nvidia"
    assert target_nv.model_id == "meta/llama-3.1-8b-instruct"
    assert target_nv.source == "conversation"

    # OpenRouter still defaults to google/gemini-2.5-flash when falling back
    _seed_provider(
        engine,
        cipher,
        user_id=user_id,
        provider="openrouter",
        api_key="sk-or-test",
    )
    target_or = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="google-antigravity",
        conversation_model_id="gemini-3-pro",
        secret_cipher=cipher,
    )
    assert target_or is not None
    assert target_or.provider == "openrouter"
    assert target_or.model_id == "google/gemini-2.5-flash-lite"


# ===========================================================================
# 2. resolve_fast_voice_provider
# ===========================================================================


def test_resolve_fast_voice_provider_cli_fallback_priority_and_override() -> None:
    engine = _make_engine()
    cipher = ProviderSecretCipher.from_environment(required=False)
    user_id = "u_voice"

    # Nothing configured -> None (graceful fallback)
    assert (
        resolve_fast_voice_provider(
            engine,
            user_id=user_id,
            conversation_provider="google-antigravity",
            conversation_model_id="claude-sonnet-4-6",
            secret_cipher=cipher,
        )
        is None
    )

    # Seed OpenRouter + NVIDIA; conversation is CLI subprocess (google-antigravity) -> picks OpenRouter
    _seed_provider(engine, cipher, user_id=user_id, provider="nvidia", api_key="nvapi-test-key", catalog_models=("meta/llama-3.1-8b-instruct",))
    _seed_provider(engine, cipher, user_id=user_id, provider="openrouter", api_key="sk-or-test-key")

    target_or = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="google-antigravity",
        conversation_model_id="gemini-3-pro",
        secret_cipher=cipher,
    )
    assert target_or is not None
    assert target_or.provider == "openrouter"
    assert target_or.model_id == "google/gemini-2.5-flash-lite"
    assert target_or.effort == "none"
    assert target_or.disable_thinking is True
    assert target_or.source == "auto_fallback"

    # Seed Groq -> Groq outranks OpenRouter for CLI auto-fallback
    _seed_provider(engine, cipher, user_id=user_id, provider="groq", api_key="gsk_test_key")
    target_groq = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="openai-codex",
        conversation_model_id="gpt-5",
        secret_cipher=cipher,
    )
    assert target_groq is not None
    assert target_groq.provider == "groq"
    assert target_groq.model_id == "llama-3.1-8b-instant"

    # Explicit preferred_provider overrides conversation and auto order
    target_pref = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="openrouter",
        conversation_model_id="openai/gpt-4o-mini",
        secret_cipher=cipher,
        preferred_provider="nvidia",
        preferred_model="meta/llama-3.3-70b-instruct",
    )
    assert target_pref is not None
    assert target_pref.provider == "nvidia"
    assert target_pref.model_id == "meta/llama-3.3-70b-instruct"
    assert target_pref.source == "preferred"

    # Conversation on HTTP provider with heavy reasoning model -> swaps to fast model on same provider
    target_conv_heavy = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="openrouter",
        conversation_model_id="deepseek/deepseek-r1",
        secret_cipher=cipher,
    )
    assert target_conv_heavy is not None
    assert target_conv_heavy.provider == "openrouter"
    assert target_conv_heavy.model_id == "google/gemini-2.5-flash-lite"
    assert target_conv_heavy.source == "conversation"

    # Conversation on HTTP provider with fast model -> preserves conversation model
    target_conv_fast = resolve_fast_voice_provider(
        engine,
        user_id=user_id,
        conversation_provider="openrouter",
        conversation_model_id="openai/gpt-4o-mini",
        secret_cipher=cipher,
    )
    assert target_conv_fast is not None
    assert target_conv_fast.provider == "openrouter"
    assert target_conv_fast.model_id == "openai/gpt-4o-mini"


# ===========================================================================
# 3. should_escalate_to_full_agent
# ===========================================================================


@pytest.mark.parametrize(
    "text",
    [
        "Alô?",
        "Tudo bem por aí?",
        "Me explica o que é um container Docker",
        "Qual a capital da França?",
        "Como funciona async e await em Python?",
        "Me dá uma ideia de nome legal pro meu projeto",
    ],
)
def test_should_not_escalate_conversational_queries(text: str) -> None:
    assert should_escalate_to_full_agent(text) is None


@pytest.mark.parametrize(
    "text",
    [
        "Abre o arquivo src/main.py pra mim",
        "Roda o teste do backend agora",
        "Edita o código do componente de login",
        "Agenda um lembrete pra amanhã às nove",
        "Pesquisa na internet o preço do dólar hoje",
        "Cria um arquivo novo chamado notas.txt",
        "Manda no ClickUp essa tarefa",
        "Olha minha tela e vê o erro",
        "Faz um git push na branch atual",
        "Tira um print da tela agora",
    ],
)
def test_should_escalate_tool_and_action_requests(text: str) -> None:
    reason = should_escalate_to_full_agent(text)
    assert reason is not None and len(reason) > 0


# ===========================================================================
# 4. build_compact_voice_messages (ordered by sequence DESC, reversed, <= 12)
# ===========================================================================


def test_build_compact_voice_messages_orders_by_sequence_not_created_at() -> None:
    engine = _make_engine()
    base_time = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id="conv_seq",
                user_id="u1",
                title="Voz",
                provider="openrouter",
                model_id="openai/gpt-4o-mini",
                state="completed",
                created_at=base_time,
                updated_at=base_time,
            )
        )
        # Insert 15 messages with INTENTIONALLY inverted created_at timestamps to prove sequence DESC is used!
        for seq in range(1, 16):
            conn.execute(
                insert(conversation_messages).values(
                    message_id=f"m_{seq}",
                    conversation_id="conv_seq",
                    turn_id="t1",
                    user_id="u1",
                    role="user" if seq % 2 == 1 else "assistant",
                    content=f"msg_{seq}",
                    sequence=seq,
                    status="completed",
                    retryable=False,
                    created_at=base_time - timedelta(seconds=seq * 10),  # inverted!
                    updated_at=base_time - timedelta(seconds=seq * 10),
                )
            )

    msgs = build_compact_voice_messages(
        engine,
        user_id="u1",
        conversation_id="conv_seq",
        user_text="Pergunta atual",
        memory_snippets=("Usuário prefere respostas diretas",),
        interrupted_receipt="Eu ia te explicar que",
    )
    assert msgs[0]["role"] == "system"
    assert ESCALATE_MARKER in msgs[0]["content"]
    assert "Usuário prefere respostas diretas" in msgs[0]["content"]
    assert "Eu ia te explicar que" in msgs[0]["content"]

    history_contents = [m["content"] for m in msgs[1:-1]]
    # Must contain the last 12 messages by sequence (seq 4..15) in chronological order!
    assert len(history_contents) == 12
    assert history_contents == [f"msg_{i}" for i in range(4, 16)]
    assert msgs[-1] == {"role": "user", "content": "Pergunta atual"}


# ===========================================================================
# 5. LiveVoiceFastResponder — Streaming, Zero-Delay Escalation, Barge-In Cancel
# ===========================================================================


class _FakeStreamTransport:
    def __init__(self, deltas: list[str], *, delay_s: float = 0.0) -> None:
        self._deltas = deltas
        self._delay_s = delay_s
        self.captured_request: dict[str, Any] | None = None
        self.was_cancelled = False

    def stream(
        self,
        request: Mapping[str, object],
        *,
        cancel_check=None,
    ) -> Iterator[NormalizedStreamItem]:
        self.captured_request = dict(request)
        for idx, d in enumerate(self._deltas, start=1):
            if cancel_check is not None and cancel_check():
                self.was_cancelled = True
                return
            if self._delay_s > 0:
                time.sleep(self._delay_s)
            yield NormalizedStreamItem(kind=StreamKind.TEXT, sequence=idx, text=d)


def test_fast_responder_streams_gear0_chunks_with_zero_delay_for_normal_text() -> None:
    transport = _FakeStreamTransport(
        ["Opa, alô! ", "Tô te ouvindo ", "super bem por aqui, ", "pode mandar o que precisa."]
    )
    responder = LiveVoiceFastResponder()
    target = FastVoiceTarget(provider="openrouter", model_id="google/gemini-2.5-flash")

    async def _run():
        events = []
        async for ev in responder.stream_turn(
            target=target,
            messages=[{"role": "user", "content": "Alô?"}],
            transport=transport,
        ):
            events.append(ev)
        return events

    try:
        events = asyncio.run(_run())
    finally:
        responder.close()

    assert transport.captured_request is not None
    assert transport.captured_request["effort"] == "none"
    assert transport.captured_request["disable_thinking"] is True

    # First FastTextDelta must arrive immediately on the very first token ("Opa, alô! ")
    text_deltas = [e for e in events if isinstance(e, FastTextDelta)]
    assert text_deltas[0].delta == "Opa, alô! "

    speak_chunks = [e for e in events if isinstance(e, FastSpeakChunk)]
    assert len(speak_chunks) >= 2
    assert speak_chunks[0].chunk.clean_text == "Opa, alô"

    done_events = [e for e in events if isinstance(e, FastDone)]
    assert len(done_events) == 1
    assert done_events[0].provider == "openrouter"
    assert done_events[0].model_id == "google/gemini-2.5-flash"
    assert done_events[0].ttft_ms is not None and done_events[0].ttft_ms >= 0.0
    assert done_events[0].first_clause_ms is not None and done_events[0].first_clause_ms >= 0.0


def test_fast_responder_detects_escalate_marker_without_speaking_anything() -> None:
    transport = _FakeStreamTransport(["[ESCA", "LATE_", "AGENT] Vou abrir o arquivo."])
    responder = LiveVoiceFastResponder()
    target = FastVoiceTarget(provider="groq", model_id="llama-3.1-8b-instant")

    async def _run():
        events = []
        async for ev in responder.stream_turn(
            target=target,
            messages=[{"role": "user", "content": "Me ajuda com um arquivo"}],
            transport=transport,
        ):
            events.append(ev)
        return events

    try:
        events = asyncio.run(_run())
    finally:
        responder.close()

    assert any(isinstance(e, FastEscalate) for e in events)
    assert not any(isinstance(e, FastSpeakChunk) for e in events)
    assert not any(isinstance(e, FastTextDelta) for e in events)
    assert not any(isinstance(e, FastDone) for e in events)


@pytest.mark.parametrize(
    "text",
    [
        "Controla as outras sessões pra mim",
        "Manda mensagem pra outra sessão",
        "Abre um agente novo no workspace",
        "Lista minhas sessões",
    ],
)
def test_should_escalate_session_control_requests(text: str) -> None:
    assert should_escalate_to_full_agent(text) == "session_or_agent_control"


def test_voice_prompt_lists_capabilities_and_handles_incomplete_speech() -> None:
    prompt = _build_voice_system_prompt()
    assert "controlar e acompanhar outras sessões" in prompt
    assert "incompleta" in prompt


def test_fast_responder_does_not_block_normal_bracket_marker_like_hmm() -> None:
    transport = _FakeStreamTransport(["[hmm] ", "Olha, ", "entendi perfeitamente o seu ponto."])
    responder = LiveVoiceFastResponder()
    target = FastVoiceTarget(provider="openrouter", model_id="google/gemini-2.5-flash")

    async def _run():
        events = []
        async for ev in responder.stream_turn(
            target=target,
            messages=[{"role": "user", "content": "Entendeu?"}],
            transport=transport,
        ):
            events.append(ev)
        return events

    try:
        events = asyncio.run(_run())
    finally:
        responder.close()

    assert not any(isinstance(e, FastEscalate) for e in events)
    assert any(isinstance(e, FastDone) for e in events)
    spoken = " ".join(e.chunk.clean_text for e in events if isinstance(e, FastSpeakChunk))
    assert "entendi perfeitamente" in spoken


def test_fast_responder_cancels_cooperatively_on_barge_in() -> None:
    transport = _FakeStreamTransport(
        ["Primeira frase longa. ", "Segunda frase longa. ", "Terceira frase longa."],
        delay_s=0.05,
    )
    cancel_event = threading.Event()
    responder = LiveVoiceFastResponder()
    target = FastVoiceTarget(provider="openrouter", model_id="google/gemini-2.5-flash")

    async def _run():
        events = []
        async for ev in responder.stream_turn(
            target=target,
            messages=[{"role": "user", "content": "Fala aí"}],
            transport=transport,
            cancel_event=cancel_event,
        ):
            events.append(ev)
            cancel_event.set()
        return events

    try:
        events = asyncio.run(_run())
    finally:
        responder.close()

    assert not any(isinstance(e, FastDone) for e in events)


# ===========================================================================
# 6. ChatApplication.record_fast_voice_turn — Atomic Persistence + TURN_COMPLETED
# ===========================================================================


def test_record_fast_voice_turn_persists_atomically_validates_ownership_and_emits_activity() -> None:
    engine = _make_engine()
    activity_store = PostgresAgenticActivityStore(engine, cursor_secret="test-cursor-secret")
    store = PostgresChatStore(engine, activity_store=activity_store)
    app = ChatApplication(store)

    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(
            insert(conversations).values(
                conversation_id="conv_fast_1",
                user_id="owner_1",
                title="Live Voice",
                provider="openrouter",
                model_id="google/gemini-2.5-flash",
                state="queued",
                mode="chat",
                permission_mode="ask_permissions",
                created_at=now,
                updated_at=now,
            )
        )

    # Wrong user_id must be rejected (ownership check)
    from agentos.api.contracts import ApplicationNotFoundError

    with pytest.raises(ApplicationNotFoundError):
        app.record_fast_voice_turn(
            "intruder_2",
            "conv_fast_1",
            user_text="Alô?",
            assistant_text="Oi!",
        )

    receipt = app.record_fast_voice_turn(
        "owner_1",
        "conv_fast_1",
        user_text="Alô, tá me ouvindo?",
        assistant_text="Opa, tô te ouvindo perfeitamente!",
        provider="groq",
        model_id="llama-3.1-8b-instant",
        idempotency_key="fast-key-1",
    )
    assert receipt.conversation_id == "conv_fast_1"
    assert receipt.state == "completed"

    # Idempotent replay returns same turn without inserting duplicate messages
    replay = app.record_fast_voice_turn(
        "owner_1",
        "conv_fast_1",
        user_text="Alô, tá me ouvindo?",
        assistant_text="Opa, tô te ouvindo perfeitamente!",
        provider="groq",
        model_id="llama-3.1-8b-instant",
        idempotency_key="fast-key-1",
    )
    assert replay.turn_id == receipt.turn_id

    with engine.connect() as conn:
        msgs = conn.execute(
            select(conversation_messages)
            .where(conversation_messages.c.conversation_id == "conv_fast_1")
            .order_by(conversation_messages.c.sequence.asc())
        ).mappings().all()
        assert len(msgs) == 2
        assert msgs[0]["role"] == "user"
        assert msgs[0]["sequence"] == 1
        assert msgs[0]["content"] == "Alô, tá me ouvindo?"
        assert msgs[1]["role"] == "assistant"
        assert msgs[1]["sequence"] == 2
        assert msgs[1]["content"] == "Opa, tô te ouvindo perfeitamente!"

        turn = conn.execute(
            select(conversation_turns).where(conversation_turns.c.turn_id == receipt.turn_id)
        ).mappings().one()
        assert turn["execution_id"].startswith("exec_fast_")
        assert turn["state"] == "completed"
        assert turn["user_message_id"] == msgs[0]["message_id"]
        assert turn["assistant_message_id"] == msgs[1]["message_id"]
        assert turn["idempotency_key"] == "fast-key-1"

        conv = conn.execute(
            select(conversations).where(conversations.c.conversation_id == "conv_fast_1")
        ).mappings().one()
        assert conv["state"] == "completed"

        activities = conn.execute(
            select(conversation_activity_events).where(
                conversation_activity_events.c.conversation_id == "conv_fast_1",
                conversation_activity_events.c.event_type == AgentActivityEventType.TURN_COMPLETED.value,
            )
        ).mappings().all()
        assert len(activities) == 1
        assert activities[0]["turn_id"] == receipt.turn_id
        assert activities[0]["execution_id"] == turn["execution_id"]
