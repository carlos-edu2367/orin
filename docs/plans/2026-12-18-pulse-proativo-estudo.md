# Pulse proativo — estudo e plano (18/12/2026)

Worktree: `../orin-pulse-proativo`, branch `feat/pulse-proativo`, base `origin/main` 10374d93 (1.4.5).
Ponto de partida: a 1.3.0 (15/12) já entregou chat-first, corte de ruído e UserDossier com curadoria web opt-in.
Relatórios completos das três investigações ficam em `orin/.orin/agent-outputs/` (backend, frontend, pesquisa externa).

## 1. Diagnóstico com dados reais (banco local, somente leitura, 18/12)

| Indicador | Valor | Leitura |
|---|---|---|
| Iniciativas desde 16/12 | 2 (1 `discovery` de update, 1 `feed_item`) | Saiu do spam (50 em 7 dias) para o silêncio |
| `pulse_objectives` | 0 | Nunca existiu meta ativa útil |
| Fonte de metas lida pelo Pulse | nenhuma (`ORIN.md`/`CLAUDE.md` não são lidos em `src/agentos/pulse/`) | As metas Q4 e Nov/2026 são invisíveis para ele |
| Dossier, seção Goals | só `kind` goal/milestone ou tag `meta`/`goal`; a memória de metas usa a tag `metas` | `dossier.py:63-66` não casa plural |
| Agendas | 1 (expirada); sucesso nunca avisa o Pulse | `workers/chat.py:631-690` só notifica falha |
| Reflexão | falha no Ollama local a cada ciclo (83x desde 15/12), cai para OpenRouter | gasto e latência inúteis |
| Curadoria web | desligada (sem opt-in) | sem descobertas externas, que eram o diferencial do Dot |
| Locks SQLite no ciclo | 09, 11, 14 e 18/12 | ciclos perdidos |
| `bond_stage` / `interaction_count` | `buddy` / 19 | corrigido na 1.3.0 |

### Causas-raiz
1. **Metas**: não existe extrator. A única via é o campo opcional `suggested_objectives` dentro de um prompt "silêncio por padrão" (`engine.py:492-534`), que só roda com deltas novos e nunca vê os arquivos de instrução.
2. **Tarefas concluídas**: `ConversationsCollector` vê o turno agendado como `turn_completed` genérico e o prompt proíbe recontar (`engine.py:533`). Não há evento estruturado nem gatilho imediato. O ciclo mínimo é de 15 min.
3. **Proatividade sem âncora**: sem metas e sem web, o LLM não tem com o que cruzar os sinais, e o resultado é ruído ou silêncio.
4. **Visual**: o avatar é SVG paramétrico (forma x cor x olhos x acessório), com gradiente radial e um especular. Esse formato não chega ao acabamento de feltro/clay. Os estados trocam por corte seco, e o turno vivo só chega como `orchestrating`/`speaking`.
5. **Notificação**: `OrinActivityCenter.tsx:1070-1097` sempre dispara a notificação nativa e não há toast in-app com o personagem. O evento global `pulse.initiative.created` já carrega `conversation_id`/`message_id`.

## 2. Referências externas (o que copiar)

- **OpenAI dots (set/2026), a referência dos prints**: pesquisa proativa com ferramentas somente leitura, numa cadência; Activity View ("o que estou acompanhando"); regras de aprovação. Saiu conservador e foi recalibrado para "saber quando avisar".
- **OpenClaw**: saída tipada "nada a dizer" (`NO_REPLY`/`no_change`); checklist vazio pula o LLM; `activeHours` + `idleOnly`; "inferred commitments" foi removido, o que serve de alerta contra meta inferida sem confirmação.
- **Hermes Agent**: o agente não envia nada, o sistema entrega o resultado; `[SILENT]`; incidente com dedup (mesmo erro avisa uma vez e relembra em 6 h); cron não cria cron.
- **Letta**: blocos de memória com limite (`human`, `persona`); o agente "sleep-time" escreve e o chat só lê.
- **ChatGPT Pulse**: edição diária única, válida por um dia; "curate" vira instrução permanente.
- **dots-agent (OSS)**: meta derivada pelo agente nasce `pending` e precisa de OK; meta escrita pelo usuário nasce `ready`; o que foi rejeitado não volta.
- **ProactiveBench (arXiv 2410.12361)**: aceitar, rejeitar ou ignorar, e ignorar reduz a frequência; os melhores modelos ainda têm 50-65% de falso alarme, por isso o filtro antes do envio importa.
- **Horvitz (alerting)**: só interromper quando valor > custo (janela ativa, chat aberto, horário, histórico de ignorados).

## 3. Plano proposto

### F1 — Proatividade ancorada em metas e eventos (backend)
1. **Garimpeiro de metas** (`pulse/goal_miner.py`)
   - Fontes: `~/.orin/ORIN.md`, `~/.claude/CLAUDE.md` e `AGENTS.md`/`CLAUDE.md` dos projetos, reprocessados quando o hash muda; memórias com tag `meta*`/`goal*` ou `kind` goal; mensagem do usuário com lista de metas ("ata", "metas de...") detectada no fim do turno.
   - Extração por LLM barato com saída estrita: título, métrica, linha de base, alvo, prazo, projeto, evidência (`path:linha` ou `memory_id`).
   - `pulse_objectives` ganha `origin`, `evidence_quote`, `due_at`, `next_review_at`, `fingerprint` (dedup, e rejeitada não volta). Migração Alembic linear.
   - O Pulse manda **uma** mensagem: "Encontrei N metas suas (Q4/2026...). Confirmo?", com chips Confirmar todas / Revisar.
   - Corrigir as tags `metas` no dossier.
2. **Acompanhamento de meta**: cadência que aperta perto do prazo, "o que falta", e ligação com sinais (commits, conversas, agendas) por projeto. Cada mensagem proativa precisa apontar uma meta ou interesse (filtro de vínculo), e a UI mostra "por causa da meta X".
3. **Eventos de conclusão → Pulse**
   - Nos ganchos de fim de agenda (`workers/chat.py:631`), `/goal` (`pipelines/goal.py:1216-1246`), pipeline e subagente: emitir `pulse.task.finished` e disparar ciclo leve imediato (o lease já evita concorrência).
   - Proposta determinística: título da agenda, resultado em 2-4 frases (resumo do último turno), link para a conversa.
   - Anti-spam: janela de coalescência de 10 min (uma mensagem por grupo); recorrente só avisa com novidade (hash do resultado) ou falha; falha com dedup de 6 h; teto próprio, fora do `max_daily_proactive=2`; `wakeup`/`monitor` só quando o agente marcar "reportar".
4. **Saída "nada a dizer" tipada** e estado visível na UI ("olhei às 14:30, nada a dizer").
5. **Correções**: circuit breaker de provedor indisponível na reflexão (Ollama); retry em `set_cursor`/`acquire_cycle_lease` e `PRAGMA optimize` fora do caminho crítico; dedup de update por versão; falha de agenda com título e link.
6. **Curadoria web**: oferecer o opt-in no chat, com pesquisa ligada às metas ativas.

### F2 — Personagem e notificação (frontend)
1. **Família `plush`**: 8 personagens originais em feltro/clay 3D, gerados por IA num único lote de estilo, com 6-8 poses cada (idle, blink, thinking, working, speaking, happy, sleeping, alert).
   - Pipeline `frontend/scripts/plush-art/` (padrão de `scene-art`): recorte com alfa, WebP de 256 px (~23 KB por pose) e manifesto TS gerado.
   - Protótipo validado: `orin/.orin/tmp/pulse-art-proto/`.
2. **`PlushAvatar`**: crossfade entre poses e `motion` (respiração, bob, squash/stretch, inclinação ao pensar, piscar, boca pelo `audioLevel`), `prefers-reduced-motion` e o contrato `data-pulse-*`. O SVG atual fica como fallback e para os Pulses já configurados.
3. **Estado vivo**: função pura `eventos do turno → estado` (`tool.started` → working, sem delta → thinking, `assistant.delta` → speaking), baseada no mapa que o mobile já tem.
4. **Herói do chat**: personagem de ~64 px no topo centralizado, com o nome clicável que abre "o que estou acompanhando". Remover o avatar de 28 px por mensagem no modo Pulse.
5. **Toast in-app**: no canto inferior direito, com o personagem entrando e o preview de 2 linhas.
   - Dedup por `message_id`, máximo de 3 empilhados, auto-dismiss em 8 s com pausa no hover, Esc para fechar.
   - Regra: janela oculta → notificação nativa; visível e chat fechado → toast; chat aberto → nada.
   - Evento `pulse.message.delivered` no backend.

### F3 — Extras
- Tela "o que estou acompanhando": metas, fontes, último ciclo e o que foi descartado e por quê.
- Reações rápidas: útil, depois, "não me fale disso"; responder à mensagem ajusta o dossier.
- Briefing diário opcional, gate de interrupção (valor x custo) e portar o avatar `plush` para o mobile.

## 3.1 Decisões aprovadas (18/12)
- F1 e F2 em paralelo, em arquivos separados (backend em `src/` e `tests/`, frontend em `frontend/`). Red team em cada fase antes de liberar.
- Personagens originais gerados por IA (família `plush`), 8 personagens x 8 poses.
- Meta vinda de arquivo de instrução (`ORIN.md`, `CLAUDE.md`, `AGENTS.md`) nasce `active`; as demais nascem `suggested` e pedem confirmação em uma única mensagem.
- Tarefa recorrente só avisa quando há novidade (hash do resultado) ou falha.
- **Modelo único do Pulse**: reflexão, garimpeiro de metas, resumo de tarefas e curadoria usam o mesmo modelo do chat do Pulse. Ordem: (1) provider/model da conversa principal do Pulse; (2) `reflection_provider`/`reflection_model_id`; (3) auto-router, registrando que caiu no fallback. O dossier continua sem LLM.

## 3.2 Contratos entre F1 e F2
- **Evento global `pulse.message.delivered`** (SSE global + push mobile), emitido sempre que o Pulse grava uma mensagem proativa no chat principal:
  `{pulse_id, pulse_name, conversation_id, message_id, preview, kind, anchor_label, occurred_at}`; `preview` em texto puro, até 280 caracteres; `kind` em `proactive | task_report | goal_confirmation | system_alert`; `anchor_label` opcional ("meta Reclamação de acesso").
- **Metadado da mensagem proativa**: `metadata.pulse_anchor = {kind: "objective"|"interest"|"task", id, label}`. A UI mostra "por causa de {label}" abaixo da mensagem.
- **Último ciclo** no payload do Pulse (`GET /v1/pulses` e `GET /v1/pulses/{id}`): `last_cycle = {at, outcome: "silent"|"delivered"|"skipped"|"failed", note}` ou `null`. A UI mostra "olhei às HH:MM, nada a dizer".
- Chips de confirmação de metas usam o mecanismo existente de `proactive_actions`.

## 4. Riscos
- Consistência da arte entre poses: a pose inteira é regenerada e o contorno varia um pouco. Mitigar com crossfade + escala, ou gerar o rosto em camada separada.
- Meta inferida errada: só nasce ativa direto o que o usuário escreveu em arquivo de instrução; o resto pede OK (lição do OpenClaw).
- Custo de tokens: extrator e resumo usam modelo barato e só rodam com mudança de hash ou evento.
