# Plano Consolidado (Pós-Red Team) — Correção Completa do Modo Call / Live Voice Full-Duplex (Meta ≤ 1,0 s TTFA)

**Data:** 2026-12-16  
**Hardware alvo:** RTX 4060 8 GB + Ryzen 5 4600G  
**Stack de voz obrigatória:** `Cohere 2 Nano (local)` (STT ONNX CPU) + `Libra-TTS (local)` (TTS CUDA)

---

## Decisões Arquiteturais Fechadas (Pós-Red Team)

1. **Meta real `end_of_speech -> 1º som audível <= 1,0 s`:**
   - **VAD / EOU:** ~280–340 ms em frases completas (`.`, `?`, `!`); 750 ms sem pontuação; 1.350 ms em marcadores de continuação/hesitação (impede cortar o usuário no meio da frase!).
   - **STT (`Cohere 2 Nano` ONNX CPU):** `intra_op_num_threads=4`, warmup no `load()`, trim de silêncio nas pontas, cap dinâmico de `max_new_tokens` **dentro** de `transcribe_chunk()` (compatível com testes), filtro anti-silêncio/anti-loop → **~150–220 ms** (com STT especulativo durante a pausa EOU, custo residual pós-commit ≈ **0–80 ms**!).
   - **Fast-Path LLM HTTP In-Process (`src/agentos/live_voice/fast_llm.py`):**
     - Bypassa polling SQLite (`350 ms`) + `AgenticSession` pesado (`800–5.100 ms`) + CLI subprocess `agy.EXE` (`8.500 ms` com 252k tokens).
     - Usa `build_provider_transport` + `ProviderSecretCipher` apenas em providers já habilitados pelo usuário (`provider_configurations`).
     - Suporta `effort="none"` em `HTTPProviderStreamTransport` (`reasoning: {"effort": "none"}` no OpenRouter / `chat_template_kwargs: {"enable_thinking": False}` no NVIDIA/OpenAI-compat) e `"groq": "https://api.groq.com/openai/v1"` em `PROVIDER_BASE_URLS`.
     - Escolhe automaticamente modelo **não-reasoning ultra-rápido** quando o provider da conversa é CLI subprocess (ex.: `openrouter` → `openai/gpt-4o-mini` ou `google/gemini-2.5-flash` com `effort="none"`; `nvidia` → `meta/llama-3.1-8b-instruct` / `meta/llama-3.3-70b-instruct`), mantendo override via `config` (`voice_llm_provider`, `voice_llm_model`).
     - Janela compacta das últimas 12 mensagens ordenadas por `conversation_messages.c.sequence.desc()` (nunca `created_at`) + persona Pulse enxuta + instrução de escalação `[ESCALATE_AGENT]` (retém só se o 1º caractere for `[`; 0 ms de atraso para texto normal) + preflight heurístico para tarefas que exigem tools/código/arquivos.
     - Persistência via `ChatApplication.record_fast_voice_turn(...)`: valida ownership, calcula `sequence` serializado, insere `conversation_messages` + `conversation_turns` (`execution_id` único, `state="completed"`), atualiza `conversations.updated_at` e chama `self._activity(..., AgentActivityEventType.TURN_COMPLETED, ...)` para disparar SSE + atualização instantânea de `"Nesta conversa"`. Também persiste `(user_text, truncated_spoken_text)` se barge-in cancelar o turno após falar ≥ 1 chunk, e o orchestrator dá `await self._pending_persist_task` antes de montar o contexto do turno seguinte.
     - **Tempo até 1ª cláusula (Gear-0 opt-in):** **~220–360 ms**.
   - **Libra-TTS CUDA Frame-Streaming (`libra_worker.py`):**
     - Streaming real por frame de codec via `TorchBackend` + `CodecDecoder._decode_step` (100% causal): decodifica primeiro bloco aos **3–4 frames (240–320 ms de áudio)**, depois a cada **6–8 frames**, checando `cancel_event` a cada frame.
     - Mantém `codes` em `torch.long` (`int64`), restaura `torch.backends.cudnn.allow_tf32` em `try/finally`, limita `cap = min(cap, 512 - len(prompt) - 1)` quando `len(prompt) < 380` para **zero eviction** do LRU `GRAPHS = 2` (`S=256`, `S=512`), e pré-aquece `S=256` + `S=512` no `load()` via `_frame_state` sem gerar áudio descartado.
     - Mantém `style="calm"` quando `pace in {"slow", "fast"}` (contrato da `libra-tts==0.1.2` e teste existente).
     - **TTFA Libra-TTS CUDA:** **~90–160 ms** (vs `536 ms` hoje).
   - **Transporte WS binário `ORIN` + `AudioPlaybackWorklet` pré-aquecido:** **~25–40 ms**.

2. **Fix Definitivo dos 2 Bugs Relatados ao Vivo pelo Usuário:**
   - **Bug "para de ouvir após 1ª resposta até mutar e desmutar":**
     - `handle_playback_idle(epoch)` nunca mais descarta `playback_idle` que chegue antes de `_turn_done_awaiting_idle = True`: registra `self._client_playback_idle_epoch = target_epoch`. Quando o turno/TTS concluir, se `_client_playback_idle_epoch == target_epoch`, transita **imediatamente** para `LiveState.LISTENING`. Qualquer novo chunk TTS no epoch zera `_client_playback_idle_epoch`.
     - No frontend: `AudioPlaybackWorklet` nunca fica travado em `isPlaying=true` (prewarm no gesto de abrir o Call + jitter/idle hangover 80 ms + fix `pendingInitChunks`/`clearWithFade({ silent: true })`), e `useLiveVoice.ts` remove `setDucked(false)` indevido em `tts.binary`.
   - **Bug "corta metade da frase e envia antes de eu terminar":**
     - VAD server-side em banda vocal **`100–3.400 Hz`** (aceita F0 masculino 85–180 Hz e teste 180 Hz), noise floor adaptativo **congelado durante `is_assistant_speaking=True`**, hangover de 4 frames (`128 ms`) em `USER_SPEAKING`, pre-roll de `320 ms` sempre ativo em `LISTENING`, **nunca** aplicar `ducking_multiplier` em `THINKING`.
     - Frontend: `autoGainControl: true` por padrão, resampler FIR low-pass anti-aliasing 48→16 kHz sem GC pressure, worklet de 32 ms exatos com transferable, `EnergyVad` com floor congelado em ducking e janela deslizante (sem reset em 1 frame).
     - EOU PT-BR: rápido (`340 ms`) só em frases com completude/pontuação terminal clara; `750 ms` sem pontuação; `1.350 ms` em hesitação/continuação/verbos pendentes; respeita `end_silence_ms` enviado pelo cliente em `config`.

3. **Invariantes & Compatibilidade Verificados pelo Red Team:**
   - `PTBRProsodicChunker` **Gear 0** é **opt-in** (`fast_first_chunk=True`, `GEAR_0_STRONG_MIN_CHARS = 7`, `GEAR_0_STRONG_MIN_WORDS = 2`), mantendo comportamento default e `test_speak_stream_and_ptbr_chunker.py` 100% intactos.
   - `hardware_governor.py` preserva `recommend()` intacto (compatível com `test_live_voice_engine.py`) e expõe `recommend_local_stack()` para `cohere_stt` + `libra_tts`.
   - `activityReducer.ts` **não** altera `settleTodos(..., 'completed')` (compatível com `RedTeamFase3Group2.test.tsx`); o card travado `"1/3 · Em andamento"` é corrigido em `ConversationPane.tsx` + `LiveVoiceStage.tsx` (só mostra se `activeDelegatedCodeSession` ou `assistantBusy && effectiveTodos.length > 0`, recolhível/dispensável, e `"Abrir no Orin Code"` só quando `code_conversation_id` existir).
   - `live.css`: usar apenas tokens reais de `theme.css` (`--orin-bg-primary`, `--orin-bg-elevated`, `--orin-surface-2`, `--orin-surface-3`, `--orin-text-primary`, `--orin-text-secondary`, `--orin-text-muted`, `--orin-border-subtle`, `--orin-accent`, `--orin-accent-ink`, `--orin-success`, `--orin-warn`, `--orin-danger`), zero `@media (prefers-color-scheme)` e zero cores Tailwind cruas (`design-guard.test.ts`).
   - `LiveVoiceStage.tsx`: manter `data-testid="live-voice-captions"` montado (ocultando visualmente via CSS quando `data-captions-enabled="false"`) e manter `data-testid="live-voice-open-settings-button"` (`LiveVoiceStageRef04.test.tsx`).
   - Zero novas migrações Alembic; zero novas rotas HTTP/WS (`test_profile_isolation.py` intacto); mobile WS 100% retrocompatível.

---

## Workstreams Paralelos (Arquivos 100% Disjuntos)

- **WS-1 (Motores Locais):** `libra_worker.py`, `cohere_worker.py`, `hardware_governor.py`, `test_cohere_and_libra_runtime.py`, novos `test_libra_streaming_worker.py` e `test_cohere_worker_hardening.py`.
- **WS-2 (Fast-Path LLM, VAD/EOU, Gear-0, Chat Persistence):** `vad_eou.py`, `speak_stream.py`, `runtime.py` (`:1445`), `native_turn.py` (`:2416`), `effort.py`, `provider_stream.py`, `transport_factory.py`, novo `fast_llm.py`, `chat.py`, novos `test_vad_eou_v2.py`, `test_fast_llm.py`, `test_speak_stream_gear0.py`.
- **WS-3 (Orquestrador & Sessão WS — após contratos de WS-1/WS-2):** `orchestrator.py`, `session.py`, `local_runtime.py`, `test_live_orchestrator.py`, `test_live_voice_engine.py`.
- **WS-4 (Frontend Áudio, Playback & WS):** `liveAudio.ts`, `livePlayback.ts`, `liveSpeech.ts`, `echo.ts`, `useLiveVoice.ts`, `conversations.ts`, `voiceKeepAwake.ts`, `LiveVoiceFullDuplex.test.tsx`, novo `liveAudioAndPlayback.test.ts`.
- **WS-5 (Frontend UI do Modo Call):** `LiveVoiceStage.tsx`, `live.css`, `ConversationPane.tsx`, `useChatVoiceAndScene.ts`, `GlobalWakeWordListener.tsx`, `LiveVoiceStageRef04.test.tsx`.
