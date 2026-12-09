# Fase 1: destravar o `/goal` (briefing do implementador)

Worktree: `C:/Users/User/Documents/GitHub/Carlos/orin-goal-fase1`, branch `fix/goal-fase1`, base `82c3a567`.
Plano completo (leia antes, seções 1, 4, 5.5, 5.6, 5.10, 7 "Fase 1" e 10): `docs/plans/2026-12-09-goal-v2-e-sem-restricoes.md` (já copiado na worktree).
Relatório de limites (evidência com arquivo:linha): `C:/Users/User/Documents/GitHub/Carlos/orin/.orin/agent-outputs/agent_chat_4891ca7d083a4c90bfc026570cb17136_b7588ead8a6e3c8d7d15b4e6.md`.

## Regras

- Trabalhe só nesta worktree. Nunca toque em `../orin` (a main) nem em `../orin-sem-restricoes` (a fase 2 roda em paralelo lá).
- Python: `.venv/Scripts/python.exe` da worktree. Frontend: `frontend/node_modules` da worktree. Não instale nada no venv da main.
- Um commit local por etapa (`fix(goal): ... (fase 1, etapa N)`). Sem push, sem rebase, sem reescrever histórico.
- Siga o `AGENTS.md` (migração linear e idempotente com `render_as_batch=True` e `downgrade()` testado; `packaging/orin.spec` para módulos novos; `design-guard.test.ts`; rota nova classificada em `tests/integration/api/test_profile_isolation.py`).
- Antes de cada etapa, confira as linhas citadas contra o código atual.
- Escreva o progresso em `docs/plans/goal-v2/fase-1-relatorio.md` depois de cada commit (o que fez, commit, testes rodados e resultado), para dar para retomar se você for interrompido.

## Decisões do dono (não reabra)

- **D3 = C:** não há avaliador separado. O agente encerra o goal pela ferramenta `UpdateGoal(status="complete")` com checklist de evidência. `pipelines/goal_evaluator.py` sai do fluxo (pode remover o arquivo e o teste, e tirar do `orin.spec` se estiver lá).
- **D4 = A + vigia:** sem teto de tokens, turnos ou tempo por padrão. Só para em: `complete` aceito, `blocked` aceito (mesmo bloqueio em 3 turnos seguidos), erro irrecuperável, ou ação da pessoa (`clear`, botão Parar). Agente ocioso é cutucado e a pessoa é avisada.
- Orçamento só se a pessoa pedir (`--max-tokens`/`--budget`).

## Etapas

1. **Teto e contagem (G2, G3).**
   - `goal.defaultMaxTokens`: padrão passa a ser vazio = sem teto (`keys_pipelines.py`, `pipelines/settings.py`). Valor configurado abaixo de 1.000 sobe para 1.000; não existe mais máximo (o valor do dono é 50.000.000 e precisa funcionar).
   - `GoalController.start/resume`: `max_tokens=None` = sem teto; nenhuma checagem de orçamento quando não há teto.
   - Migração `0087_agent_usage_cached_tokens` (down_revision = head atual, confira com `alembic heads`): coluna `cached_input_tokens` (Integer, nullable, default 0) em `conversation_agent_usage`. `record_usage` (`persistence/postgres/conversation_agents.py`) acumula o `cache_read` (`StreamUsage.cached_input_tokens`, origem em `providers/cli_adapter.py:38-54`). Siga o caminho de `session.py` que chama `record_usage`.
   - `StoreGoalEvidence.usage_total` devolve input real = `input_tokens - cached_input_tokens` (nunca negativo).
2. **Vida do run (G4, G7).**
   - `pipelines/recovery.py`: não mexe em runs `pipeline_id='goal'` (o goal se cuida pelo tique da etapa 5).
   - `workers/chat.py`: o hook `_run_after_turn` também roda nos caminhos de exceção (`:879-899`, com `result_state="failed"` e o código do erro no turno), em `_refuse` e quando um turno pausado expira (`conversations/chat.py`, procure `abandoned_paused_turn_expired`). Nunca pode levantar.
3. **Ferramentas `GetGoal` e `UpdateGoal` (D3), seção 5.5 do plano.**
   - Siga o padrão das ferramentas Orin nativas (`agentic/tools/orin/*.py`, registro no toolset, nomes públicos em `agentic/tools/public_names.py`, política: devem estar em `NO_PROMPT_TOOLS`/somente-leitura para nunca pedir permissão). Publicadas só quando a conversa tem goal `running` e o turno não é de subagente. Verifique que chegam aos três CLIs (as ferramentas `mcp__orin__*`).
   - `UpdateGoal(status: "complete"|"blocked", checklist: [{requirement, evidence}], summary, blocker?)`:
     - `complete`: recusa (resultado com motivo, goal segue) se `checklist` vazio ou algum item sem `evidence`. Aceito: run `succeeded`, `stop_reason="done"`, grava o checklist num step `concluir`, emite `goal.finished`, pausa agendas ligadas (já existe em `_stop`).
     - `blocked`: grava step `bloqueio` com o texto normalizado. Aceita (run `failed`/`blocked`, notifica) só quando o mesmo bloqueio foi declarado em 3 turnos seguidos do goal; antes responde "registrado; siga contornando".
   - Nada inicia goal a partir do modelo (o teste `nenhuma ferramenta inicia goal` continua).
4. **Controlador sem tetos e com diretiva (G5, G6, G11).** Reescreva `GoalController.after_turn`:
   - remove `GOAL_MAX_TURNS`, `NO_PROGRESS_TURNS`, `EVALUATOR_FAILURES_TO_STOP` como parada e o avaliador;
   - turno `completed` sem `complete` aceito → registra uso e envia continuação; se o turno não usou ferramenta, a continuação pede "mude a estratégia";
   - teto só se houver orçamento: ao atingir, `budget_exceeded` (resumível);
   - `failed` → classifique o `error_code`: transitório (idle/timeout do CLI, `PROVIDER_RETRY_EXHAUSTED`, `PROVIDER_STREAM_FAILED`, 5xx/overloaded, rede, `TURN_DEADLINE_EXCEEDED`, `REPEATED_TOOL_FAILURE`, `ITERATION_LIMIT`, `MAX_TURNS`, `provider_unavailable`) → agenda retomada com backoff 1, 5, 15, 30, 60 min e depois 60 min fixo (grave `next_attempt_at` num step `retomada_agendada`; o run continua `running`); depois de 8 seguidas sem turno concluído, `interrupted`/`retry_exhausted` com aviso. Limite de assinatura/cota → espera até o reset (leia do erro ou do módulo `quota/`; sem saber, 30 min), sem teto de tentativas. Irrecuperável (autenticação, modelo inexistente) → `interrupted` com aviso;
   - `cancelled` → `interrupted`/`turn_cancelled`; `waiting_user` → como hoje (a resposta da pessoa retoma sozinha);
   - `safetyMaxToolRounds` que termina em `waiting_user` num turno de goal: trate como transitório e continue (não espere a pessoa);
   - **diretiva** (início e toda continuação), no idioma da pessoa (use `agentos/i18n/messages.py` e o idioma efetivo do turno, como o código atual faz): objetivo original intacto; trabalhar até cumprir; não parar para perguntar nem pedir confirmação, escolher o caminho mais razoável e seguir; não reduzir o objetivo; auditoria de conclusão (reler o objetivo, listar entregáveis, conferir cada um contra evidência real, conclusão "não provada" até ter evidência); quando terminar, chamar `UpdateGoal(complete)` com o checklist; tempo decorrido e número da continuação. Inspire-se nos textos do agy/Codex no relatório `.../agent_chat_4891ca7d083a4c90bfc026570cb17136_7d838658c5e7b97881eb5c85.md` (seção 2 e 3);
   - a continuação **não aparece como mensagem da pessoa**: use o mecanismo de mensagens internas que já existe (`tests/unit/conversations/test_internal_messages.py`, `conversations/sequence.py`, release v1.0.3 "hide internal wakeups") para virar chip de sistema na UI. Mantenha `initiator_kind="person"` nos turnos do goal (a autonomia da conversa vale neles).
5. **Tique de autocura e vigia de ociosidade (G8, D4, seção 5.10).** Chamado de `workers/publisher.py:recover_once` (toda passada, sem depender de `_ORPHANS_SWEPT`), nunca levanta:
   - goal `running` com retomada vencida → envia a continuação;
   - goal `running` sem turno vivo, sem retomada agendada e sem fila da pessoa há mais de 60 s → envia continuação (cobre o G8 e o reinício do Orin);
   - vigia: setting `goal.idleNudgeMinutes` (USER_ONLY, padrão 10, mínimo 2). Turno vivo de goal sem nenhum evento de atividade há N min, sem ferramenta em voo, sem aprovação/pergunta pendente e sem subagente rodando → injeta uma mensagem de direcionamento pelo caminho da fila de mensagens já existente (`has_queued_inputs`/steering) e emite notificação (`notification.pushed`, Central de Atividade, push; Discord se `schedules.notifyDiscordOnFailure` ou equivalente estiver ligado). No máximo uma cutucada por N min; depois de 3 seguidas sem atividade, só notifica. Evento `goal.idle_nudged`.
6. **Frontend (G1 e banner).**
   - Tela inicial: `/goal <objetivo> [--max-tokens N|--budget N]` (aceite `2M`, `500k`, `2.000.000`) cria a conversa já com o goal numa ação só: campo opcional `goal: {objective, max_tokens?}` no corpo de `POST /v1/conversations` (`api/gateway.py`), que cria o run ligado ao primeiro turno sem reenviar a mensagem. A mensagem do primeiro turno é o objetivo; a diretiva vai como contexto. Rota não muda, então não precisa reclassificar, mas confirme.
   - `features/pipelines/`: parser sem máximo; `format.ts` cobre todos os stop_reasons novos (`turn_failed`, `turn_cancelled`, `waiting_user`, `retry_exhausted`, `blocked`, `budget`, `done`...); banner sem "restam" quando não há teto; sem "Avaliador"; mostra a próxima tentativa quando agendada, o último `UpdateGoal` e, no `succeeded`, o checklist com a evidência; "Continuar mesmo assim" continua.
   - Chips de sistema para as continuações e para `goal.idle_nudged` na linha do tempo.
   - Textos: siga o padrão de i18n que a pasta usa; nada de hex/cores soltas (design-guard).
7. **Testes e docs.**
   - Reescreva `tests/unit/pipelines/test_goal_controller.py` para o comportamento novo; testes novos: contagem sem cache, recovery ignora goal, hook após exceção do worker, backoff e cota, `UpdateGoal` (sem evidência recusado, com evidência conclui, `blocked` só na 3ª), ferramentas ausentes sem goal, tique de autocura, vigia (cutucada, notificação, limite), tela inicial cria e inicia, migração 0087 sobe/desce em SQLite.
   - Atualize a seção `/goal` de `docs/PIPELINES.md`.

## Verificação final (rode tudo e cole os resultados no relatório)

- `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider` (as 2 falhas de ambiente `gemini-4-argon-high` são conhecidas e também falham na main; qualquer outra precisa ser explicada)
- `.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py -q -p no:cacheprovider`
- `.venv/Scripts/python.exe scripts/check_ruff_baseline.py`
- `.venv/Scripts/python.exe -m alembic heads` (um head só)
- frontend: `npm run typecheck`, `npm run lint`, `npx vitest run` (rode com `--prefix frontend` ou de dentro de `frontend`)

Termine com: lista de commits, testes e resultado, o que ficou de fora e por quê.
