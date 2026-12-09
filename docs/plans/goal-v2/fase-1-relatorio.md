# Fase 1: relatório do implementador

Worktree `orin-goal-fase1`, branch `fix/goal-fase1`, base `82c3a567`. Atualizado depois de cada commit.

## Etapa 1: teto e contagem (G2, G3)

- `goal.defaultMaxTokens`: padrão vazio (sem teto). Valor abaixo de 1.000 sobe para 1.000; não há máximo (50.000.000 funciona). `keys_pipelines.py`, `pipelines/settings.py`.
- `GoalController.start/resume`: `max_tokens=None` = sem teto; sem checagem de orçamento quando não há teto. `--max-tokens` explícito abaixo de 1.000 continua recusado (422), sem máximo.
- Migração `0087_agent_usage_cached_tokens` (down_revision `0086_pulse_muse_experience`): `conversation_agent_usage.cached_input_tokens` (Integer, nullable, default 0), idempotente, `batch_alter_table`, `downgrade()` testado em SQLite.
- `record_usage` acumula `cached_input_tokens`; a origem é `StreamUsage.cached_input_tokens`/`cache_read_input_tokens` nos dois caminhos (`native_turn.py`, loop clássico de `runtime.py`) via `TurnSession.record_usage`.
- `StoreGoalEvidence.usage_total`: `input - cached` por agente, nunca negativo.
- Testes: `test_migration_0087_agent_usage_cached_tokens.py`, `test_goal_usage_without_cache.py`, ajustes em `test_settings.py`, `test_keys_pipelines.py`, `test_goal_controller.py`, e os dois testes que fixam o head (`test_migration_chain_013.py`, `test_w3_schema.py`).
- Correção posterior ao commit da etapa 1: o `FakeStore` de `tests/unit/agentic/test_native_turn.py` tinha assinatura fixa de `record_usage` e quebrava 4 testes quando o cache_read passou a ser repassado; ele agora aceita `cached_input_tokens`, e há asserção de que o cache viaja separado. Resultado: `tests/unit/agentic tests/unit/conversations tests/unit/workers` = 3008 passed depois do ajuste (a rodada anterior, com 4 falhas, só tinha esse motivo).
- Rodados na etapa 1: `tests/unit/pipelines tests/unit/settings tests/unit/persistence tests/unit/api/test_pipeline_routes.py` (1286 passed, 5 failed por head fixo e `1.5` aceito em chave sem inteiro; ajustados e passando), ruff baseline OK (1557 <= 1569), `alembic heads` = 1 head (`0087_agent_usage_cached_tokens`).

## Etapa 2: vida do run (G4, G7)

- `pipelines/recovery.py`: a varredura de órfãos ignora runs `pipeline_id='goal'`.
- `workers/chat.py`: `_run_after_failed_turn` (nunca levanta) roda o hook em: exceção do worker (`provider_unavailable`), parada do pool compartilhado, `_refuse`, turno `failed`/`cancelled`/`waiting_user`/`reconciliation_required` devolvido pelo runtime (`error_code` vai em `turn["error_code"]`), watchdog `worker_unavailable` e turno pausado expirado (`ABANDONED_PAUSED_TURN_EXPIRED`, via `recover_stale`).
- Testes: `test_after_turn_failure_paths.py` (7), `test_recovery.py` (goal ignorado).

## Etapa 3: ferramentas `GetGoal` e `UpdateGoal` (D3)

- `agentic/tools/orin/goal.py` (`GoalTools` + `SPECS`), registrado em `tools/registry.py` e no `AgentToolset`; nomes públicos `GetGoal`/`UpdateGoal` em `public_names.py`.
- Publicação: só para o líder do turno (`_team_sender == "lead"`, não subagente), com banco, e enquanto a conversa tem goal `running` (consulta no momento de montar as definições do turno).
- Chegada ao modelo e aos CLIs: o `_tool_schemas` do runtime (usado também pela ponte MCP do `native_turn`, que expõe `mcp__orin__*`) soma `GOAL_TOOL_NAMES` (`tool_deferral.py`) tanto no modo code sem fases quanto nas fases (menos RESPOND), igual ao handoff do navegador, para não estourar o teto de 39 ferramentas das fases (um primeiro teste acusou 41 ao pôr em `_ALWAYS`; revertido). Elas nunca ficam atrás do ToolSearch (`always_load`) e não são podadas pelo teto de ferramentas do provedor.
- Política: `get_goal` em `READ_ONLY_TOOLS`; `update_goal` em `NO_PROMPT_TOOLS` e `PLAN_MODE_NO_PROMPT_TOOLS` (só escreve o diário do próprio goal). Teste por modo (`ask_permissions`, `accept_edits`, `plan_mode`, `full_autonomy`).
- Controlador (`pipelines/goal.py`): `goal_info`, `declare_complete`, `declare_blocked`. `complete` recusa checklist vazio ou item sem `evidence` (o goal segue); aceito grava o step `concluir`, `succeeded`/`done`, `goal.finished`, notificação (`notification.pushed`) e pausa as agendas ligadas (`_stop`). `blocked` grava o step `bloqueio` (texto normalizado, similaridade >= 0,85) e só é aceito (`failed`/`blocked`, notificação) quando o mesmo bloqueio vem em 3 turnos seguidos do goal; antes responde "registrado; siga contornando". `blocked` é retomável ("Continuar mesmo assim").
- `nenhuma ferramenta inicia goal`: o teste agora afirma que as únicas ferramentas com "goal" são `get_goal`/`update_goal` e que `status` só aceita `complete|blocked`.
- Testes: `tests/unit/agentic/tools/test_goal_tools.py` (20).

## Etapa 4: controlador sem tetos e com diretiva (G5, G6, G11)

- `pipelines/goal.py` reescrito: sem `GOAL_MAX_TURNS`, `NO_PROGRESS_TURNS`, `EVALUATOR_FAILURES_TO_STOP` nem avaliador. `pipelines/goal_evaluator.py` e `test_goal_evaluator.py` removidos (o `orin.spec` coleta `agentos` por `collect_submodules`, sem entrada própria).
- Turno `completed` -> registra uso (`turno`) e envia a continuação; sem ferramenta no turno, a continuação traz "mude a estratégia". Orçamento só se a pessoa pediu: ao atingir, `budget_exceeded`/`budget` (resumível) com notificação.
- Falhas (`goal_errors.py`): transitório (inclui código desconhecido) agenda retomada com backoff 1, 5, 15, 30, 60, 60... min num step `retomada_agendada` (`next_attempt_at`), o run continua `running`; a 8ª falha seguida sem turno concluído vira `interrupted`/`retry_exhausted` com aviso. Limite de assinatura/cota espera o reset (lido da mensagem do erro, depois do módulo `quota/` via `QuotaService.status_for`, senão 30 min), sem teto de tentativas, avisa uma vez. Autenticação, modelo inexistente etc. -> `interrupted`/`unrecoverable` com aviso. Falha ao enviar a continuação também vira retomada agendada.
- `cancelled` -> `interrupted`/`turn_cancelled`; `waiting_user` e `reconciliation_required` -> como antes; `waiting_user` com `SAFETY_TOOL_ROUNDS` (o worker agora repassa o `error_code` do runtime) continua o goal.
- Diretiva (`goal_directive.py`, textos em `i18n/messages.py`, en e pt-BR; outro idioma pede a resposta nele): no início ela entra como contexto do turno (`TurnSession._apply_goal_directive` -> `goal_turn_context`, só no primeiro turno e nos turnos que a pessoa escreve); cada continuação traz a diretiva completa (objetivo intacto, não parar para perguntar, não reduzir o objetivo, auditoria de conclusão, `UpdateGoal(complete)` com checklist, tempo e número da continuação). A continuação começa com `[System · Goal]`/`[Sistema · Goal]`, prefixo que o `internal_messages.py` já reconhece, então vira chip de sistema; o turno segue com `initiator_kind="person"`.
- API: `GoalStatus` perde `max_turns`/`last_evaluation`/`evaluator_model` e ganha `next_attempt`, `last_update`, `idle_nudges`. Eventos novos `goal.retry_scheduled`, `goal.idle_nudged`; `goal.evaluated` saiu dos construtores (o valor do enum fica para linhas antigas).
- Também: `open_run`/`bind_first_turn`/`discard` no controlador (usados na etapa 6 para criar o goal junto da conversa).
- Testes: `test_goal_controller.py` reescrito (51), `test_goal_errors_and_directive.py`, ajustes em `test_runtime_no_hardcoded_ptbr.py`, `test_pipeline_events.py`, `test_schedule_guardrails_and_goal_bridge.py`.

## Etapa 5: tique de autocura e vigia de ociosidade (G8, D4, 5.10)

- `GoalController.heal()` roda em toda passada de `workers/publisher.py:recover_once` via `heal_goals(store)` (fora do bloco `_ORPHANS_SWEPT`; nunca levanta). Para cada goal `running` (`PipelineStore.list_running`):
  - retomada agendada vencida -> envia a continuação (step `retomada_enviada`);
  - sem turno vivo, sem retomada agendada e sem fila da pessoa há mais de 60 s (`HEAL_GRACE`) -> envia continuação (`recovered`), o que cobre o G8 e o reinício do Orin;
  - vigia: turno vivo do goal sem evento de atividade há `goal.idleNudgeMinutes` (nova chave USER_ONLY, padrão 10, mínimo 2), sem ferramenta em voo (`tool.requested/started` > `tool.finished`), sem aprovação/pergunta pendente e sem subagente `running/queued` -> injeta direcionamento pela fila de mensagens (`enqueue_input`, origem `goal`, idempotente por run+número), grava step `cutucada`, emite `goal.idle_nudged` e notifica (Central de Atividade, push; Discord). No máximo uma por janela; depois de 3 seguidas sem atividade só notifica.
- Atividade = eventos `assistant.*`, `agent.*`, `tool.*`, `filesystem.*`, `terminal.*` etc. (os do próprio goal e `notification.pushed` não contam). O piso é o `started_at` do turno.
- Discord: `discord/notify_user.py` (`send_discord_notice`) extraído de `workers/chat.py`; só envia com `schedules.notifyDiscordOnFailure` ligado (não há chave própria do goal).
- Correção no teste de ociosidade: ele reivindicava o turno agora e inseria eventos de 30 min atrás; o piso `started_at` (correto) escondia esses eventos. O teste passou a iniciar o turno 40 min antes.
- Docs: tabela de settings de `docs/PIPELINES.md` com `goal.idleNudgeMinutes` e `goal.defaultMaxTokens` sem teto (`test_docs_in_sync` agora espera 6 chaves).
- Testes: `tests/unit/pipelines/test_goal_heal.py` (17). Rodados: `tests/unit/pipelines tests/unit/settings tests/unit/workers tests/unit/discord tests/unit/agentic/test_text_sanitize_contract.py` = 1252 passed, 5 skipped, 1 xfailed; `test_packaging_hidden_imports.py`, `test_text_sanitize_contract.py`, `test_internal_messages.py` = 20 passed; ruff baseline OK (1556 <= 1569).

## Etapa 6: frontend (G1 e banner)

- Backend: `POST /v1/conversations` aceita `goal: {objective, max_tokens?}` (`CreateConversationGoal` em `api/gateway.py`; lógica em `api/conversation_goal.py`). O id da conversa é alocado antes; o run é aberto (`open_run`) antes de enfileirar o primeiro turno (`pipeline_runs.conversation_id` não tem FK), então o primeiro turno já lê a diretiva como contexto. A mensagem do turno é o objetivo (uma vez só). Depois liga o run ao turno (`bind_first_turn`, evento `goal.started`) e responde `goal: {run_id, max_tokens}`. Recusa (`GOAL_MAX_TOKENS_INVALID`/`GOAL_OBJECTIVE_INVALID`) volta antes de criar a conversa; falha ao criar a conversa descarta o run (`cancelled`/`send_failed`). Exige também `pipeline.run`. A rota não mudou: `test_profile_isolation.py` passa sem reclassificar.
- `gateway.py` passa de 260 KB e o editor recusou a edição; o patch foi aplicado com um script de substituição exata (`.orin/tmp/patch_gateway_goal.py`, cada âncora conferida 1 vez), fora do commit.
- Frontend: parser de `/goal` com `--max-tokens`/`--budget`, `2M`, `500k`, `1,5M`, `2.000.000`, mínimo 1.000 e sem máximo (`pipelineCommands.ts`); `/goal <objetivo>` na tela inicial cria a conversa com o goal pelo mesmo fluxo de uma mensagem normal (modelo, modo, esforço, pasta) e abre o chat (`app/Home.tsx`); `status/clear/resume` sem conversa pedem uma conversa. `api/pipelines.ts`: `GoalStatus` sem avaliador, com `maxTokens`/`remainingTokens` anuláveis, `lastUpdate`, `nextAttempt`, `idleNudges`. `format.ts`: todos os stop_reasons novos, `nextAttemptText`, `goalChipText`. `GoalBanner.tsx`: sem "Avaliador"; sem "restam" quando não há teto; próxima tentativa; último `UpdateGoal`/bloqueio; checklist com evidência no `succeeded`; campo de novo teto sem máximo; "Continuar mesmo assim" mantém o teto (inclusive nulo). Linha do tempo: chips de sistema para `goal.continued`, `goal.idle_nudged`, `goal.retry_scheduled` (`activitySummary.ts`, `turnTimelineFold.ts`, `TurnTimeline.tsx`), e texto `[Sistema · Goal]` na fila nunca vira bolha da pessoa.
- Parte do frontend foi escrita por um subagente (Sonnet), cuja chamada caiu por timeout do MCP depois de terminar as edições; revisei o diff e rodei todas as verificações.
- Testes: `tests/unit/api/test_create_conversation_with_goal.py` (4); `HomeGoalCommand.test.tsx` (6), `GoalChips.test.tsx` (7), `commands.test.ts` (28), `GoalBanner.test.tsx` (16). Rodados: `npm run typecheck` OK, `npm run lint` OK, `npx vitest run` = 306 arquivos, 1899 testes passados; `test_profile_isolation.py` + `tests/unit/api` = 315 passed.

## Etapa 7: testes e docs

- `docs/PIPELINES.md`, seção `/goal` reescrita: tela inicial, sem teto por padrão e sufixos `k`/`M`, contagem sem cache, diretiva e continuações como chip de sistema, `GetGoal`/`UpdateGoal` (checklist com evidência, `blocked` na 3ª), tabela do que acontece ao fim de cada turno (backoff 1/5/15/30/60, `retry_exhausted` na 8ª, cota, irrecuperável, cancelado, `waiting_user`/`SAFETY_TOOL_ROUNDS`), tique de autocura, vigia de ociosidade, subcomandos e retomáveis, banner. Rota `POST /v1/conversations` com `goal` na tabela da API; eventos novos (`goal.retry_scheduled`, `goal.idle_nudged`); limites conhecidos sem o avaliador e com o Discord e a lista de ferramentas do CLI persistente.
- Testes pedidos no briefing e onde estão: controlador novo (`tests/unit/pipelines/test_goal_controller.py`, 51), contagem sem cache (`test_goal_usage_without_cache.py`), recovery ignora goal (`test_recovery.py`), hook após exceção do worker (`test_after_turn_failure_paths.py`), backoff e cota (`test_goal_errors_and_directive.py` e `test_goal_controller.py`), `UpdateGoal` e ferramentas ausentes sem goal (`tests/unit/agentic/tools/test_goal_tools.py`), tique e vigia (`test_goal_heal.py`), tela inicial cria e inicia (`tests/unit/api/test_create_conversation_with_goal.py`, `HomeGoalCommand.test.tsx`), migração 0087 sobe/desce em SQLite (`test_migration_0087_agent_usage_cached_tokens.py`).
- `test_text_sanitize_contract.py::test_every_delta_call_site_is_in_a_file_known_to_sanitize`: já não cita `goal_evaluator.py` neste ramo e passa (rodado na etapa 5).
- `test_parallel_and_background_subagents.py::test_cannot_resume_background_subagent_while_still_running_and_polling_is_never_cached`: intermitente, sem relação com o goal. Isolado: 5/5 passaram na worktree; o arquivo inteiro passa (6); na main (`../orin`, só leitura) 3/3 passaram. O teste espera a thread filha com `child_started.wait(timeout=2.0)`, prazo que estoura com a máquina carregada pela suíte inteira.
- `tests/unit/pipelines/test_docs_in_sync.py`: 31 passed.

## Verificação final (rodada depois do commit `7be1db74`)

- `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider`: **9587 passed, 4 failed, 88 skipped, 1 xfailed** (47 min 13 s). As 4 falhas:
  - `provider_catalog/test_effort_levels_exposed.py::test_provider_catalog_exposes_supported_efforts_and_default_effort` (`KeyError: 'gemini-4-argon-high'`): falha de ambiente conhecida; falha igual na main.
  - `launcher/test_server_cli_commands.py::test_server_init_status_doctor_and_backup_roundtrip` (`orin server doctor` sai com 1 nesta máquina Windows): falha igual na main (`../orin`, só leitura), em `launcher`, que este ramo não toca. É a segunda falha de ambiente.
  - `providers/claude_cli/test_native_loop.py::test_idle_timeout_paused_while_tool_in_flight` e `::test_end_reason_for_idle_timeout_stdout_eof_and_error_result`: intermitentes por tempo (timeouts de 2 s do CLI falso com a máquina carregada). Isolados passam 2/2 na worktree e na main; este ramo não muda `providers/claude_cli`.
- `.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py` (junto com `tests/unit/api`): 315 passed.
- `scripts/check_ruff_baseline.py`: OK (1556 <= 1569).
- `alembic heads`: `0087_agent_usage_cached_tokens (head)`, um head só.
- Frontend: `npm run typecheck` OK, `npm run lint` OK (0 avisos), `npx vitest run` = 306 arquivos, 1899 testes passados.

## Red team, rodada 1 (correções)

Relatório do red team: 4 bloqueantes reproduzidos e uma lista de não bloqueantes. Os ataques ficaram em `C:/tmp/redteam-fase1/`; os casos relevantes viraram testes do repo em `tests/unit/pipelines/test_goal_red_team_round1.py` (45), `tests/unit/pipelines/test_goal_usage_cache_shapes.py` (5) e `tests/unit/api/test_create_conversation_with_goal.py::test_a_replayed_request_returns_the_first_goal_and_leaves_no_ghost`.

Bloqueantes:

1. **Cutucada presa na fila travava o goal.**
   - `StoreGoalEvidence.queued_input` e `has_pending_work` ignoram itens `origin="goal"`.
   - Nova `PostgresChatStore.cancel_goal_nudges`. O hook (`after_turn`, para qualquer fim de turno), `_park` e `_park_with` cancelam as cutucadas pendentes. O worker também as descarta em `_promote_queued_inputs` antes de promover a fila, para que uma cutucada nunca vire turno.
   - Texto da pessoa deixado na fila depois de um turno que falhou ou foi cancelado (ninguém o promove) é promovido pelo tique depois de 60 s de silêncio (`queue_promoted`), e o goal continua quando esse turno termina.
   - Prova: `test_attack_nudge.py` termina com a cutucada `cancelled`, `heal` = `retry_sent` e turno novo `queued`. Antes ficava `[]` para sempre.
2. **Botão Parar.**
   - `PostgresChatStore.request_cancel`, usado pela rota de cancel via `ChatApplication.cancel`, pelo Discord e pela ferramenta de projetos, chama `GoalController.stop_on_cancel`. O goal vai para `interrupted`/`turn_cancelled` na hora e as cutucadas são canceladas.
   - O `_heal_one` trata o último turno `cancelled` ou `waiting_user` (exceto `SAFETY_TOOL_ROUNDS`) como parada (`_park`), nunca como turno perdido.
   - Prova: com a continuação enfileirada (`test_attack_stop.py`), o goal fica `interrupted turn_cancelled` e `heal` = `[]`. Com o worker lento (`test_attack_stop2.py`), fica `interrupted` logo depois do Parar, `heal` = `[]` 90 s depois e nenhum turno novo aparece.
3. **Goal fantasma.**
   - `ConversationGoal.settle`: se `create` devolve outra conversa (replay da mesma `Idempotency-Key`), o run desta tentativa é descartado (`cancelled`/`superseded`) e a resposta traz o goal da primeira.
   - `_send_continuation` com `ApplicationNotFoundError` cancela o run (`cancelled`/`conversation_deleted`) em vez de agendar retomada.
   - `ChatApplication.delete` encerra os goals `running`/`interrupted` da conversa apagada (`end_for_deleted_conversation`).
   - Prova: no replay (`test_attack_api.py::test_replay_same_idempotency_key`), A e B têm o mesmo `run_id`, um só run `running` e o outro `cancelled`, e `heal` = `[]`. No delete (`test_attack_delete.py`), o run fica `cancelled conversation_deleted`, as 10 passadas do `heal` voltam `[]` e não sai Discord.
4. **`blocked` fora do alfabeto latino.**
   - `_normalize_blocker` faz NFKD e tira só as marcas combinantes (categoria `Mn`). Depois aplica NFKC e `casefold`, troca `[\W_]+` por espaço e remove os invisíveis.
   - Prova: russo, chinês, japonês e árabe agora dão `recorded`. Os testes do repo cobrem esses quatro e pt, com `recorded`, `recorded`, `accepted` em 3 turnos.

Não bloqueantes:

- **Evidência.**
  - Os caracteres invisíveis (`Cf`/`Cc`) são removidos antes de validar.
  - É recusada a evidência com menos de 3 letras ou dígitos (qualquer escrita), com marcador (`n/a`, `TODO`, `tbd`, `none`, `-`, `x`...) ou igual ao requisito.
  - Requisito vazio dá `requirement_required`. Lista com mais de 60 itens dá `checklist_too_long` (recusa, não trunca).
  - A descrição de `UpdateGoal` diz isso.
- **`quota_reset`:** o import passa a ser `QuotaSnapshotStore` em `pipelines/goal.py` e em `workers/publisher.py` (mesmo bug, anterior). Teste com snapshot real `rejected` mostra que o reset é lido.
- **Classificação** (`goal_errors.py`):
  - `_FATAL_TEXT` reconhece 401, `unauthorized`, chave inválida, `authentication_error`, token expirado, `/login`, `not logged in`, crédito insuficiente, `insufficient_quota` e modelo inexistente. Vale com código genérico (ou código fora da lista de transitórios), e o resultado é irrecuperável com aviso imediato.
  - O texto de cota exige palavra inteira: "quotation" não casa mais.
- **Turno `compact`, `shell` ou `pipeline` no meio do goal:** quando ele termina e o turno do goal tinha cedido a vez (concluído e não contado), o goal continua na hora (`_after_skipped`). O tique faz o mesmo para um turno concluído cujo gancho se perdeu, agora sem o aviso de "o Orin reiniciou". Por isso `test_goal_heal.py::test_the_workers_recovery_pass...` passou a esperar `continued` (o turno é contado) em vez de `recovered`.
- **Vigia:** depois da 3ª cutucada sem atividade, avisa uma vez (`idle_notified`) e fica em silêncio até haver atividade.
- **`blocked`:** a descrição do campo e da ferramenta e a mensagem "registrado (n de 3)" pedem o mesmo texto do bloqueio, palavra por palavra.
- **Cache:**
  - `ProviderUsage.cache_in_input` tem padrão `True` (formato OpenAI e CLIs, cujo `CliUsage.context_tokens` inclui o cache). `_usage` marca `False` no formato Anthropic: `cache_read_input_tokens` no topo e sem `prompt_tokens`.
  - O runtime clássico só grava `cached_input_tokens` (o que o goal desconta) quando o cache está dentro do input.
  - Testado nos dois formatos, no `CliUsage` e no runtime.
- **Frontend:** `format.ts` ganhou o rótulo `conversation_deleted`.

Ficaram como estavam (não pedidos nesta rodada):
- o objetivo no texto do Discord;
- `_goal_runs` limitado a 200 runs;
- a chave `goal:` vinda do cliente;
- flag no meio do objetivo;
- ferramentas fora da fase RESPOND.

`gateway.py`, `conversations/chat.py`, `workers/chat.py` e `agentic/runtime.py` passam do tamanho que o editor aceita. As edições foram feitas com um script de substituição exata (`.orin/tmp/xreplace.py`, cada âncora conferida 1 vez, preservando CRLF), que ficou fora do commit.

Commits da rodada: `1e9e0ccf` (código e testes) e `ad9f6778` (docs).

Testes rodados na rodada 1:
- `tests/unit/agentic tests/unit/conversations tests/unit/providers tests/unit/api tests/unit/pipelines tests/unit/workers tests/integration/api/test_profile_isolation.py`: **5008 passed, 1 failed, 12 skipped, 1 xfailed** (19 min 40 s). A falha é `providers/test_cli_registry.py::test_passo1_final_review_fixes` (`KeyError: 'gemini-4-argon-high'`), a falha de ambiente já prevista no briefing.
- Antes disso: `tests/unit/api/test_create_conversation_with_goal.py tests/unit/pipelines tests/unit/agentic/tools/test_goal_tools.py tests/unit/workers` deu 1132 passed e 1 failed. A falha era `test_goal_heal.py::test_the_workers_recovery_pass...`, que esperava `recovered` (mudança intencional, explicada acima); depois do ajuste, `test_goal_heal.py`, o teste da API do goal e `test_profile_isolation.py` deram 27 passed.
- Ataques do red team (`C:/tmp/redteam-fase1`): `test_attack_nudge`, `stop`, `stop2`, `delete`, `compact`, `api::test_replay_same_idempotency_key` e `tools` (3 casos de unicode e evidência) passam com o comportamento corrigido. `test_attack_quota.py` falha no próprio script, que importa `QuotaStore` (o nome errado) depois de imprimir `quota_reset`; o caminho real é coberto por `test_the_quota_reset_is_read_from_the_quota_module`.
- E2E em processo (`e2e_goal.py`): goal de 3 turnos até `succeeded/done` com checklist; falha transitória com `retry_sent` pelo `heal` e depois `succeeded`; contagem com cache igual à de antes (formato OpenAI).
- Ruff baseline OK (1556 <= 1569). `test_docs_in_sync.py`: 31 passed. Frontend: `npm run typecheck` OK, `npm run lint` OK, `npx vitest run src/features/pipelines` = 9 arquivos e 100 testes passados.

## Red team, rodada 2 (correções)

Testes do repo: `tests/unit/pipelines/test_goal_red_team_round2.py` (reproduções dos ataques `test_attack_r2_*`).

**Bloqueante: qualquer cancelamento parava o goal.** `request_cancel` passa a chamar `GoalController.on_cancel(conversa, usuário, turnos_cancelados, keep_subagents=...)` (`pipelines/goal.py`), seguindo a decisão do dono (só `/goal clear` e o botão Parar encerram):
- sem `keep_subagents`, para o goal na hora só se o cancelamento atingiu o turno do goal (`run.turn_id`) ou se não havia turno vivo;
- com `keep_subagents` ("Enviar agora") e atingindo o turno do goal, grava o step `cedeu` e não para. `after_turn` do turno cancelado devolve `deferred`; `_deferred` trata o turno cancelado que cedeu como turno que deu a vez; o tique não o estaciona e continua o goal 60 s depois se a pessoa não mandar nada;
- cancelar só turnos `compact`/`shell`/`pipeline`, ou o turno da própria pessoa enquanto o goal esperava, não para o goal; o `after_turn` desse turno cancelado continua o goal (`_resume_deferred`).
- Prova: `test_attack_r2_sendnow.py` agora imprime `run after sendNow cancel: running`, `late hook: deferred`, `person turn hook: continued`; `test_cancel_of_compact_turn_kills_goal` imprime `running` e `compact hook: continued`. Testes do repo: compact, Enviar agora (hook antes e depois do turno da pessoa começar), Enviar agora sem mensagem (tique continua após 60 s, sem aviso), Parar normal, Parar sem turno vivo, Parar no turno da pessoa.
- Ponto para o dono confirmar: pela regra literal, Parar no turno da pessoa enquanto o goal espera não encerra o goal (ele continua quando esse turno termina).

**Não bloqueantes:**
1. Tique concorrente: `threading.Lock` por processo em `heal()` e reserva otimista `PipelineStore.claim_turn` (compare-and-set do `turn_id` para `heal:<uuid>`, rechecagem de turno vivo e do estado do run, liberação no `finally` se nenhum turno foi ligado). Sem migração. Prova: o ataque de 3 threads deu `[['...:queue_promoted'], [], []]`; teste do repo com 4 threads e um turno vivo só.
2. Hook perdido após `waiting_user` com texto na fila: a checagem de `cancelled`/`waiting_user` vem antes da promoção da fila. O goal fica `interrupted/waiting_user` e o texto fica `pending`.
3. `_FATAL_TEXT`: 401 só com contexto (`HTTP 401`, `status 401`, `401 Unauthorized`, `error 401`), `/login` só em "run/please/claude /login", token expirado não casa com "refreshing", "model X not found" com janela de um token e sem "in registry". Os 9 falsos fatais do relatório viraram transitórios; os transitórios legítimos e os fatais reais seguem como estavam (testes parametrizados).
4. `_same_blocker`: tokens com dígito e tokens de 1 caractere têm de ser iguais. Servidor A/B/C e PR #12/#13 são bloqueios diferentes; o ataque dá `recorded` 1 de 3 nas três declarações. "repo foo"/"repo bar" continua igual (palavra comum, fora do pedido).
5. Evidência: aceita "#42", "v2", "42", "/a.b" (número ou referência com estrutura e 2+ alfanuméricos) e CJK de 2 caracteres (largura dupla conta 2). Continua recusando "ok", "Ok.", "Done", marcadores, "1", "ab" e invisíveis.
6. `control_code_session(action="stop")` recusa a própria conversa, como `_require_owned_session` já fazia.
7. `max_tokens` ficou como está (decisão do dono).

Testes rodados na rodada 2:
- `test_goal_red_team_round2.py` + `round1` + `test_goal_tools.py`: 133 passed.
- Ataques do red team (`C:/tmp/redteam-fase1/test_attack_*.py`, rodadas 1 e 2): 133 passed. E2E `e2e_goal.py`: exit 0.
- Ruff baseline OK (1556 <= 1569).
- `tests/unit/pipelines tests/unit/workers tests/unit/api tests/unit/conversations tests/unit/agentic/tools/test_goal_tools.py tests/integration/api/test_profile_isolation.py`: primeira rodada 1741 passed e 5 failed, todos fakes de `test_goal_controller.py`/`test_goal_heal.py` que cancelavam um turno com id diferente do `run.turn_id` (pela regra nova, cancelar um turno que não é do goal não o estaciona). Os fakes passaram a cancelar o turno ligado ao run, como o worker real entrega. Segunda rodada: **1746 passed, 2 skipped, 1 xfailed, 0 failed** (8 min 20 s).
- Ferramenta de projetos: `test_friend_session_orchestration.py`, `test_friend_send_message_delivery.py`, `test_code_milestone_watcher.py`, `test_text_sanitize_contract.py`: 37 passed.
- Frontend não foi tocado nesta rodada; typecheck, lint e vitest não foram rodados de novo.

Commits da rodada 2: `f852bdc1` (código e testes) e `0ac84d16` (docs).

## Red team, rodada 3 (correções)

Testes do repo: `tests/unit/pipelines/test_goal_red_team_round3.py` (reproduções de `test_attack_r3.py`).

**B1, Parar no turno da pessoa não parava o goal (D4).** `GoalController.on_cancel`: sem `keep_subagents`, o Parar sempre encerra o goal (`interrupted/turn_cancelled`), salvo quando todos os turnos cancelados são `compact`/`shell`/`pipeline` (lidos por `load_turn`; turno desconhecido conta como real). "Enviar agora" segue cedendo a vez. O teste da rodada 2 que esperava o goal seguir após Parar no turno da pessoa foi invertido, conforme a decisão do dono.
- Prova: `test_send_now_then_stop_person_turn` e `test_plain_deferred_then_stop_person_turn` agora passam (run `interrupted`, nenhum turno vivo, hook do turno da pessoa `no_goal`). `test_cancel_compact_keeps_goal` continua passando (goal `running`, hook do compact `continued`).

**B2, reserva do tique presa.** O token passou a ser `heal:<epoch>:<hex>:<turn_id anterior>` (`_claim_token`/`_parse_claim`, cabe em 255). A liberação vai para `_release_claim`: duas tentativas e, se falharem, o token fica em `_UNRELEASED_CLAIMS` e é liberado no início do tique seguinte. No `_heal_one`, uma reserva com mais de `CLAIM_TTL` (5 min) ou ilegível é tomada de volta por compare-and-set, restaurando o `turn_id` anterior, e o goal segue o caminho normal (retomada vencida → `retry_sent`; sem turno anterior → `recovered`). Reserva recente continua intocada.
- Prova: reprodução A (`test_claim_release_failure_leaves_goal_orphan`) e B (`test_stale_claim_after_crash`) passam. Testes do repo: liberação que falha é refeita no tique seguinte e o goal ganha um turno; reserva `heal:deadbeef` de 10 h dá `recovered`; reserva vencida com retomada agendada dá `retry_sent` sem aviso de reinício; reserva de 1 min fica com o dono.

**Não bloqueante 1.** `goal_errors._FATAL_TEXT`: a exceção do token expirado agora é `refreshing\b` (a mensagem OAuth real da Anthropic volta a ser fatal) e entraram `not_found_error[^\n]{0,80}\bmodel\b` e `issue with the selected model`. Os 11 transitórios da rodada 2 seguem transitórios, e um `not_found_error` de arquivo também.

**Registrados, sem mudança (decisão do dono):** `_same_blocker` ainda iguala "repo foo"/"repo bar" e "banco de produção"/"banco de homologação" e separa "fazer push"/"fazer o push" (as 3 falhas restantes de `test_attack_r3.py`); filtro de evidência aceita "verified", "nada" etc.; `max_tokens` sem teto nem tipo estrito; turno da pessoa conta para o goal.

Testes rodados na rodada 3:
- `test_goal_red_team_round3.py` + `round2` + `round1` + `test_goal_tools.py`: 194 passed.
- `C:/tmp/redteam-fase1/test_attack_r3.py`: 108 passed, 3 failed (só o não bloqueante 2, registrado). Ataques das rodadas 1 e 2: 133 passed. E2E `e2e_goal.py`: exit 0.
- `tests/unit/pipelines tests/unit/workers tests/unit/api tests/unit/conversations tests/unit/agentic/tools/test_goal_tools.py tests/integration/api/test_profile_isolation.py`: **1807 passed, 2 skipped, 1 xfailed, 0 failed** (5 min 46 s).
- Ruff baseline OK (1556 <= 1569). Frontend não foi tocado.

Commit da rodada 3: `5e3e1dc8` (código, testes e PIPELINES.md).


## Red team, rodada 4 (aprovada) e ajustes finais

A rodada 4 aprovou a fase 1. Dois ajustes baratos pedidos pelo dono:

1. **Reserva do tique com horário no futuro** (`pipelines/goal.py`, `_take_back_stale_claim`): a reserva vence quando `abs(now - taken) >= CLAIM_TTL`, então um relógio que voltou depois de uma queda não prende mais o goal. Reserva até 5 min à frente continua com o dono.
2. **Falsos fatais** (`pipelines/goal_errors.py`): o fatal de modelo passou a ser ancorado em `"message":"model:` (também com aspas escapadas), no lugar de `not_found_error ... model`; "issue with the selected model" continua fatal. Na exceção do token expirado, `refresh` e `refreshing` livram a mensagem, exceto quando vêm em "obtain a new token or refresh" (a mensagem OAuth real). Os 5 falsos fatais do relatório viraram transitórios; os 13 fatais reais e os transitórios da rodada 2 seguem iguais.

Testes: `tests/unit/pipelines/test_goal_red_team_round4.py` (reserva 1 dia e TTL+5 s no futuro, reserva 1 min no futuro intocada, 5 falsos fatais x 3 códigos, 3 fatais reais).
- `test_goal_red_team_round1..4.py`: 195 passed.
- `C:/tmp/redteam-fase1/test_attack_r4.py`: 33 passed (inclui `test_future_epoch_claim_sticks`).
- `tests/unit/pipelines`: 1166 passed, 2 skipped, 1 xfailed, 0 failed.
- Ruff baseline OK (1556 <= 1569).
