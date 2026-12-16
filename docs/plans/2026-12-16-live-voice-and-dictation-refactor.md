# Plano Técnico — Refatoração do Modo Live Full-Duplex, Modo Ditado e Stack Local Padrão (Cohere Transcribe 2 Nano + Libra-TTS)

**Data:** 2026-12-16  
**Escopo:** Backend (`src/agentos/live_voice/`, `src/agentos/agentic/`), Frontend (`frontend/src/features/conversations/`, `frontend/src/features/settings/`, `frontend/src/api/`), Empacotamento (`packaging/orin.spec`) e Retrocompatibilidade (`mobile/src/api/liveVoiceSocket.ts`).

---

## Decisões Fechadas no Brainstorming

1. **Stack local padrão (setup 1-clique do Orin):**
   - **STT padrão:** `CohereLabs/cohere-transcribe-2.0-nano` (`cohere_local`).
     - NVIDIA CUDA → `transformers[torch,audio]>=5.27.0` + PyTorch CUDA (reaproveita `UV_CACHE_DIR` compartilhado).
     - CPU-only → `whisperian/cohere-transcribe-2.0-nano-onnx` (`onnxruntime` + `numpy`, ~284 MB, zero PyTorch, 0 erros em 23/23 amostras PT-BR vs original, mais rápido que tempo real).
     - macOS Apple Silicon → ONNX Runtime (ou MLX 8-bit quando disponível).
   - **TTS padrão:** `Ekam/Libra-TTS` (`libra_local`), 24 kHz PCM.
     - NVIDIA CUDA → PyTorch CUDA + `libra-tts[cuda]` (8.7× real-time, ~2.4 GB VRAM).
     - macOS Apple Silicon → `libra-tts` com MLX (7.7× real-time).
     - CPU-only → `libra-tts[onnx]` (2.4× real-time).
   - **Retrocompatibilidade:** `whisper` (`local_sidecar`), `kokoro`, `chatterbox`, `openai`, `groq`, `openrouter`, `deepgram`, `elevenlabs`, `cartesia`, `browser`/`system` permanecem 100% funcionais como providers alternativos selecionáveis.
2. **Modo Ditado (separado do Live):**
   - Clique esquerdo no botão de microfone do `Composer` inicia/finaliza **ditado inline** (nunca abre o Live).
   - **Preview parcial ao vivo** enquanto o usuário fala; ao finalizar, passe limpo (`transcript_mode="clean"`) inserido na posição exata do cursor.
   - **Clique com botão direito** no ícone de microfone abre popover ancorado no Composer com opção de **"Enviar automaticamente ao concluir ditado"**, preview ao vivo e modo (`Limpo` / `Literal`).
   - **Push-to-talk via teclado:** segurar `Alt+D` grava; soltar finaliza e transcreve (mantendo `Alt+L` para o Live).
3. **Capacidades completas do TTS:**
   - Expor as 8 vozes (`nina`, `sofia`, `aliya`, `maya`, `omar`, `jon`, `bob`, `sam`), 12 estilos (`warm`, `calm`, `cheerful`, `excited`, `serious`, `documentary`, `tender`, `wry`, `whispering`, `dramatic`, `sad`, `frightened`), ritmo (`slow`/`fast`) e 22 tags expressivas inline (`<laugh>`, `<sigh>`, `<short pause>`, etc.) sempre que o TTS ativo suportar.
   - Troca de voz/estilo **ao vivo durante uma sessão Live**, aplicada imediatamente na próxima frase sem reconectar o WebSocket.
   - Nunca enviar `lang="auto"` para português/idiomas latinos no Libra-TTS (ele assume inglês para alfabeto latino); resolver sempre para ISO explícito (`pt`, `en`, `es`, etc.).
4. **Gate Determinístico de Normalização TTS (`text_normalizer.py`):**
   - Estágio obrigatório e determinístico (< 2 ms) antes da síntese para `libra_local`, `kokoro` e `chatterbox` (perfil `strict_spoken`), com perfil `light` para cloud TTS.
   - Protege tags nativas `<...>` intactas; normaliza números, moedas, datas, horários, durações, percentuais, ordinais, frações, multiplicadores, unidades técnicas, versões, abreviações, símbolos e siglas (com mapa extensível).
5. **Modo Live Full-Duplex (Orquestração Backend-Driven):**
   - Orquestração de turno no backend para o web desktop (`orchestration: "server"`, `binary_tts: true`), mantendo 100% compatibilidade com `mobile/src/api/liveVoiceSocket.ts` quando o cliente usa o protocolo legado.
   - Audio capture & playback em `AudioWorklet`, VAD neural + EOU semântico PT-BR, barge-in real com cancelamento mid-generation no worker TTS + cancelamento do turno ativo + recibo exato (`truncated_text`/`unspoken_text`).

---

## Fases de Implementação

### Fase 1 — TTS Normalization Gate Determinístico & Mapeamento de Tags Expressivas
**Objetivo:** Blindar o TTS local (especialmente Libra-TTS em PT-BR) contra falhas em números, datas, moedas, horários, unidades e siglas, preservando tags vocais nativas.

**Arquivos principais:**
- Criar `src/agentos/live_voice/text_normalizer.py`
- Atualizar `src/agentos/agentic/speak_stream.py` (mapeamento opcional de markers `[riso]`, `[suspiro]`, `[pausa]` → `<laugh>`, `<sigh>`, `<short pause>` conforme capacidade do TTS)
- Criar `tests/unit/live_voice/test_text_normalizer.py`

**Entregas técnicas:**
- `normalize_for_tts(text, *, lang="pt", profile="strict_spoken", custom_pronunciations=None) -> str`.
- Preservação estrita de tags `<...>` (`outside_tags`).
- Pipeline ordenado sem conflitos de regex:
  1. Limpeza de blocos de código, markdown, links e resumo seguro de paths longos/URLs.
  2. Moedas (`R$`, `US$`, `$`, `€`, `£`, singular/plural, centavos, `mil`/`milhões`/`bilhões`).
  3. Datas e períodos (`DD/MM/AAAA`, `AAAA-MM-DD`, `DD/MM`, `01 a 15/10`, `Q4/2026`).
  4. Horários e durações (`15h30`, `14:00`, `250ms`, `2.4s`, `15min`).
  5. Percentuais e variações (`-30%`, `−30%`, `+12,5%`, `3,66%`).
  6. Unidades técnicas e versões (`16 kHz`, `2.4 GB`, `450M`, `0.3B`, `30°C`, `v1.2.3`, `localhost:8000`).
  7. Ordinais (`1º`, `2ª`), frações (`1/2`, `3/4`), multiplicadores (`8.7x`), romanos em contexto (`século XXI`).
  8. Números cardinais, decimais e separadores de milhar PT-BR/EN/ES, mais agrupamento de dígitos para telefones/CPFs/IDs longos.
  9. Abreviações (`Sr.`, `Sra.`, `Dr.`, `etc.`, `aprox.`, `nº`, `p.ex.`, `vs.`), símbolos (`&`, `>=`, `<=`, `≈`, `→`, `=`) e dicionário extensível de siglas (`API`, `SQL`, `GPU`, `STT`, `TTS`, `HTTP`, `CPF`, `PDF`, `VRAM`).
- Validação de performance (< 2 ms por frase típica) e cobertura exaustiva de testes unitários PT-BR/EN/ES.

---

### Fase 2 — Motores Locais Padrão (`cohere_stt` + `libra_tts`), Workers e Setup 1-Clique
**Objetivo:** Integrar Cohere Transcribe 2 Nano e Libra-TTS na infraestrutura de venvs isolados `uv` com detecção automática de hardware (CUDA / MLX / ONNX), streaming/cancelamento e metadados completos de capacidades.

**Arquivos principais:**
- Atualizar `src/agentos/live_voice/local_runtime.py`
- Criar `src/agentos/live_voice/workers/cohere_worker.py`
- Criar `src/agentos/live_voice/workers/libra_worker.py`
- Atualizar `src/agentos/live_voice/providers.py`, `src/agentos/live_voice/engines.py`, `src/agentos/live_voice/hardware_governor.py`
- Atualizar `src/agentos/live_voice/session.py` (capabilities, rotas de install/uninstall/default-stack)
- Atualizar `tests/integration/api/test_profile_isolation.py` (classificação de todas as novas rotas)
- Criar `tests/unit/live_voice/test_cohere_and_libra_runtime.py`

**Entregas técnicas:**
- `EngineSpec` dinâmico por hardware (CUDA vs MLX vs ONNX) em `local_runtime.py`:
  - `cohere_stt`: CUDA (`transformers[torch,audio]>=5.27.0` + `CohereLabs/cohere-transcribe-2.0-nano`) ou CPU/ONNX (`onnxruntime` + `numpy` + `tokenizers` + `huggingface_hub` + `whisperian/cohere-transcribe-2.0-nano-onnx` sem PyTorch).
  - `libra_tts`: CUDA (`torch` cu126 + `libra-tts[cuda]`), Apple Silicon (`libra-tts` MLX) ou CPU (`libra-tts[onnx]`).
- `cohere_worker.py`:
  - Operações `load`, `transcribe` (`mode`: `"clean"|"verbatim"`, `language` com heurística `< 4s` explícito / `>= 4s` auto, chunking > 35s, `return_timestamps` opcional).
  - Operação `transcribe_partial` otimizada para preview em tempo real do ditado.
- `libra_worker.py`:
  - Operações `load`, `synthesize`, `synthesize_stream` (streaming incremental em chunks causais do codec 12.5 Hz, 24 kHz PCM) e `cancel` cooperativo por `epoch` entre passos do talker para barge-in imediato.
  - Suporte completo a `voice` (8 vozes), `style` (12 estilos), `pace` (`slow`/`fast` com fallback de estilo neutro), `seed` consistente por sessão e resolução explícita de `lang` ISO (`pt`, `en`, `es` — nunca `auto` para texto latino).
- Novos endpoints:
  - `POST /v1/live-voice/engines/default-stack/install` (instala `cohere_stt` + `libra_tts` em sequência/paralelo seguro com status unificado).
  - `DELETE /v1/live-voice/engines/{engine}` (desinstala venv/artefatos limpo).
- `GET /v1/live-voice/capabilities` enriquecido com `voices`, `styles`, `paces`, `supports_inline_tags`, `supports_streaming`, `normalization_profile`, `backend_kind`, `default_stack`.
- Teste empírico real de síntese PT-BR no Libra-TTS para calibrar siglas e pausas do Normalization Gate da Fase 1.

---

### Fase 3 — Backend de Ditado Stateless & Streaming com Preview ao Vivo
**Objetivo:** Disponibilizar transcrição dedicada para o Composer que funciona inclusive na Home (sem `conversation_id`), com preview parcial ao vivo e suporte a gravações longas.

**Arquivos principais:**
- Criar `src/agentos/live_voice/dictation.py`
- Atualizar `src/agentos/live_voice/session.py` (registrar rotas de ditado)
- Atualizar `tests/integration/api/test_profile_isolation.py`
- Criar `tests/unit/live_voice/test_dictation_endpoints.py`

**Entregas técnicas:**
- `POST /v1/live-voice/transcribe`: transcrição HTTP one-shot (fallback e gravações curtas/arquivos), respeitando `stt_provider`, `stt_model`, `language`, `mode="clean"|"verbatim"`.
- `WS /v1/voice/dictate`:
  - Autenticação igual ao Live (`ws.live_voice` / CSRF), sem acoplar a `conversation_id`.
  - Protocolo:
    - Cliente envia `config` (`stt_provider`, `stt_model`, `language`, `mode`, `live_preview`) + frames binários PCM 16 kHz mono + `dictation.finish` ou `dictation.cancel`.
    - Servidor envia `dictation.ready`, `dictation.partial` (`committed_text`, `interim_text`, `audio_ms`), `dictation.final` (`text`, `duration_ms`, `provider`, `model_id`), `dictation.error`.
  - **Janelamento para ditados longos (> 35s):** quando há silêncio após ~20–30s, consolida `committed_text` e continua transcrevendo apenas a janela ativa (`interim_text`), mantendo preview rápido mesmo em ditados de vários minutos; no `dictation.finish`, finaliza a janela restante em `mode="clean"`.
  - Debounce/coalescing de inferências parciais (~900 ms) para nunca enfileirar fila crescente na CPU/GPU.

---

### Fase 4 — Frontend: Modo Ditado Inline no Composer, Menu Botão Direito e Push-to-Talk (`Alt+D`)
**Objetivo:** Corrigir o botão de microfone do Composer para operar como ditado real com preview ao vivo, popover de botão direito e push-to-talk por teclado.

**Arquivos principais:**
- Criar `frontend/src/api/voiceDictation.ts`
- Criar `frontend/src/features/conversations/live/useVoiceDictation.ts`
- Criar `frontend/src/features/conversations/DictationQuickPopover.tsx`
- Atualizar `frontend/src/features/conversations/Composer.tsx` e `ConversationPane.tsx` (e Home/qualquer lugar que renderize `Composer`)
- Atualizar `frontend/src/features/conversations/live/liveVoicePrefs.ts` e `frontend/src/api/liveVoice.ts`
- Atualizar i18n (`frontend/src/i18n/locales/pt-BR/*.json`, `en/*.json`)
- Criar `frontend/src/features/conversations/__tests__/ComposerDictation.test.tsx`

**Entregas técnicas:**
- `Composer.tsx`:
  - `composer-voice-dictation-button` aciona o hook `useVoiceDictation` (clique esquerdo = toggle gravar/concluir). Não abre mais o modo Live.
  - `onContextMenu` (botão direito) no botão de microfone abre `DictationQuickPopover` ancorado no Composer com:
    - Toggle **"Enviar automaticamente ao concluir"** (`dictationAutoSend`, padrão `false`)
    - Toggle **"Preview ao vivo enquanto falo"** (`dictationLivePreview`, padrão `true`)
    - Seletor **Modo** (`Limpo` / `Literal`)
    - Indicação do motor STT ativo + link para Configurações de Voz
  - Durante gravação: exibe indicador de gravação inline (LevelMeter compacto + timer + preview parcial do texto) com ações **Cancelar** (`Esc`) e **Concluir**.
  - **Inserção preservando cursor:** injeta o texto final no intervalo `selectionStart..selectionEnd` capturado ao iniciar; se `dictationAutoSend` estiver ativo e houver texto, dispara o envio automaticamente.
  - **Push-to-talk `Alt+D`:** `keydown` (ignorando `event.repeat` e `isKeyboardCaptureEvent`) inicia gravação; `keyup` finaliza e transcreve. `Alt+L` permanece exclusivo do Modo Live.
- Fallback gracioso para `BrowserRecognition` se o usuário escolheu `stt: "browser"` ou nenhum engine local/cloud estiver pronto (com CTA discreto para configurar voz local).

---

### Fase 5 — Refatoração Completa do Modo Live Full-Duplex (Backend-Driven + AudioWorklet + Barge-In Real)
**Objetivo:** Eliminar a fragilidade do ciclo texto↔áudio atual, reduzir latência de ponta a ponta e entregar full-duplex fluido com interrupção limpa e troca de voz/estilo ao vivo.

**Arquivos principais:**
- Criar `src/agentos/live_voice/orchestrator.py`
- Atualizar `src/agentos/live_voice/session.py`, `src/agentos/live_voice/vad_eou.py`
- Criar `frontend/src/features/conversations/live/livePlayback.ts` (`AudioPlaybackWorklet` 24 kHz ring buffer)
- Refatorar `frontend/src/features/conversations/live/useLiveVoice.ts`
- Atualizar `frontend/src/api/conversations.ts` (suporte a frames binários PCM 24 kHz + eventos `session.state`, `tts.meta`, `audio.duck`)
- Atualizar `frontend/src/features/conversations/LiveVoiceStage.tsx` (controles rápidos de voz/estilo ao vivo)
- Criar `tests/unit/live_voice/test_live_orchestrator.py`
- Criar `frontend/src/features/conversations/__tests__/LiveVoiceFullDuplex.test.tsx`

**Entregas técnicas:**
- **Orquestrador Backend-Driven (`orchestrator.py`):**
  - Ativado via `config.orchestration = "server"` (clientes legados como `mobile/src/api/liveVoiceSocket.ts` continuam funcionando sem mudanças no modo compatível).
  - FSM explícita e determinística: `listening` → `user_speaking` → `processing_stt` → `thinking` → `speaking` → `interrupted`.
  - VAD neural (`SileroVADDetector`) + `PTBRSemanticEOUDetector` (380 ms completo / 520 ms normal / 1400 ms em hold markers).
  - **Barge-in em 3 etapas:** detecção sustentada → ducking/fade-out imediato → confirmação anti-eco → cancelamento mid-generation no `libra_worker` (`cancel_epoch`) + cancelamento do turno ativo do agente + gravação do recibo exato (`truncated_text`/`unspoken_text`) no `SpokenTranscriptLedger` injetado na nova fala do usuário.
  - **Pipeline Streaming Turn → TTS:** subscreve diretamente aos eventos do turno no `ChatApplication` (criado com `live_mode=True`), passa cláusulas pelo `SpeakStreamParser` → `TTS Normalization Gate` → `libra_worker` (`synthesize_stream`) → frames binários PCM 24 kHz no WebSocket (header compacto 12 bytes: `epoch`, `chunk_seq`, `sample_rate`) + `tts.meta` com texto limpo e timings.
  - **Configuração dinâmica ao vivo:** mensagens `config` (troca de `voice_id`, `style`, `pace`, `speed`, `tts_provider`, `stt_provider`) entram em vigor já na próxima cláusula sem reconectar o socket.
- **AudioPlaybackWorklet (`livePlayback.ts`):**
  - Ring buffer PCM 24 kHz na thread de áudio, zero estalos entre cláusulas, fade-out de 20 ms no barge-in, `played_ms` exato por sample consumido e `outputLevel` real para o orb.
- **Limpeza de `useLiveVoice.ts`:** remove a lógica frágil de deduplicação de `assistantSpeech` no modo `orchestration: "server"`, mantendo apenas fallback para `ttsEngine === 'system'` e `sttEngine === 'browser'`.

---

### Fase 6 — UX Unificada de Configurações de Voz, Setup 1-Clique e Validação Completa
**Objetivo:** Unificar Configurações → Voz e o painel rápido do Live, oferecer setup 1-clique polido e validar toda a suíte do repositório + testes reais de áudio.

**Arquivos principais:**
- Criar `frontend/src/features/voice/VoiceConfigPanel.tsx` (+ CSS respeitando tokens e `design-guard.test.ts`)
- Atualizar `frontend/src/features/settings/VoiceSettingsSection.tsx` (reutiliza `VoiceConfigPanel`)
- Atualizar `frontend/src/features/conversations/LiveVoiceQuickSettings.tsx` (reutiliza `VoiceConfigPanel` em modo drawer/compacto)
- Atualizar `frontend/src/i18n/locales/pt-BR/*.json` e `en/*.json`
- Criar/atualizar testes de UI em `frontend/src/features/settings/__tests__/VoiceConfigPanel.test.tsx`

**Entregas técnicas:**
- Card **"Voz Local Padrão do Orin (Cohere 2 Nano + Libra-TTS)"**: detecção de hardware (`GPU CUDA` / `Apple Silicon MLX` / `CPU ONNX`), tamanho estimado, botão único **"Baixar e configurar tudo"**, progresso em tempo real por etapa, teste de microfone e botão **"Testar voz"** com frase PT-BR contendo data/valor/número para provar o Normalization Gate.
- Controles adaptativos por provider TTS:
  - `libra_local`: 8 vozes com preview, 12 estilos, ritmo (`Lento`/`Normal`/`Rápido`) e toggle de tags expressivas.
  - `chatterbox`: upload/gestão de clipes preservados.
  - Demais providers (`kokoro`, `openai`, `openrouter`, `elevenlabs`, `cartesia`, `system`): seletores nativos preservados.
- Seção de **Ditado** (auto-enviar, preview ao vivo, modo limpo/literal, lembrete do atalho `Alt+D`) e **Normalização TTS** (toggle + dicionário customizável de siglas/termos).
- **Portão de verificação final obrigatório:**
  - Backend unit: `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider`
  - Isolamento de perfil: `.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py -q -p no:cacheprovider`
  - Packaging: `.venv/Scripts/python.exe -m pytest tests/test_packaging_hidden_imports.py -q -p no:cacheprovider`
  - Ruff baseline: `.venv/Scripts/python.exe scripts/check_ruff_baseline.py`
  - Frontend: `cd frontend && npm run typecheck && npm run lint && npx vitest run`
  - Teste real end-to-end local (download/warmup do Cohere 2 Nano + Libra-TTS e validação de transcrição/síntese PT-BR).
