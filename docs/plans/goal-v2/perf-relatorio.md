# Relatório — desempenho do banco e das buscas

Worktree `orin-perf`, branch `fix/perf-banco-buscas`, base `82c3a567` (v1.1.1). Medições no banco real
(`C:/Users/User/AppData/Local/Orin/data/orin.db`, aberto só com `mode=ro`) com `scripts/bench_snapshot.py`.
Tempos são da primeira chamada de cada conversa (cache frio do processo), em ms. O backend vivo do usuário
continua rodando em paralelo, então há ruído de alguns por cento.

## Etapa 1 — benchmark reproduzível e linha de base

Comando:

```
.venv/Scripts/python.exe scripts/bench_snapshot.py --db C:/Users/User/AppData/Local/Orin/data/orin.db \
  --recent 20 --biggest 20 --files-root . --files-query main --files-query chat --files-query snapshot --files-query ""
```

Linha de base (antes de qualquer correção):

| Medida | mediana | p95 | máx | limite |
|---|---|---|---|---|
| Snapshot, 20 mais recentes | 1592 ms | 4507 ms | 5368 ms | 200 ms |
| Snapshot, 20 com mais eventos | 2585 ms | 4756 ms | 4878 ms | 200 ms |
| Busca do `@` (4 consultas, repo do Orin) | 1560 ms | 1795 ms | 1795 ms | 150 ms |

## Etapa 2 — janela de atividades

Causa raiz confirmada no banco real: sem `sqlite_stat1`, a query `user_id = ? AND conversation_id = ? ORDER BY id DESC` escolhe
`ix_conversation_activity_user_id_cursor`. `EXPLAIN QUERY PLAN` com `user_id=?` usa o índice de usuário; com `+user_id=?` usa
`ix_conversation_activity_conversation_cursor`. O mesmo vale para `tool_activity_events` (`user_id` + `conversation_id`): 4593 ms
com o índice de usuário, 3 ms com a dica.

O que mudou:

1. `persistence/postgres/query_hints.py` (novo): `owner_eq(coluna, user_id)`. Mantém o filtro de dono (o isolamento não muda), mas no
   SQLite escreve `+user_id` (soma unária, que o planejador nunca usa como chave de índice). Em outros dialetos gera a coluna normal.
   Aplicado a toda leitura de `conversation_activity_events` por conversa: `query_activity_window` (snapshot, páginas de atividades
   antigas, página de turnos), `query_pending_interactive_state`, máximo/cursor do snapshot, `context.updated`, `chat.py`
   (`context_usage`, contagem do overview, último evento do turno), `agentic_activity.replay` (retomada do SSE por cursor) e
   `cursor_for_event`, além de `friend_delivery_watch`, `projects` e `discord/bridge_service`. Em `tool_activity.list_global_activity`
   só quando há filtro de conversa (sem filtro o índice `(user_id, created_at)` é o certo). As leituras só por usuário em
   `global_events.py` não mudam.
2. Payload enxuto na varredura (`snapshot_queries._activity_scan_columns`): só as 10 colunas que a compactação usa, e no SQLite as
   chaves volumosas (`output_tail`, `artifacts`, `structured_patch`, `stdout`, `stderr`, `matches`, `todos`) saem por `json_remove`.
   A compactação nunca lê essas chaves. Depois que a janela final é escolhida, `_restore_heavy_payload_keys` busca o payload completo só
   das linhas que sobreviveram e devolve essas chaves. Eventos `assistant.delta` e `agent.thought_delta` não são alterados.
   Conversa de 10 mil eventos: de 19 MB para 3,4 MB lidos e decodificados em Python.
3. `MAX_INITIAL_SCAN_ROWS` de 15.000 para 3.000. O custo é linear nas linhas varridas (cerca de 25 µs por linha). Acima do teto o
   snapshot devolve `has_older_activities=True` e o resto vem por `query_older_activities` (botão "carregar atividades antigas" que já
   existe na UI). O laço de `fetch_limit` (2400 → 6000) não repete varredura: cada lote usa `id < cursor_before`.

Testes novos: `tests/unit/conversations/test_activity_scan_scope.py` (5 testes): SQL gerado com `+user_id` (e sem ele no PostgreSQL),
plano da query da janela usa o índice da conversa, usuário B não vê eventos da conversa do usuário A (snapshot, `query_activity_window`,
`replay`, `list_older_activities`), payload volumoso volta íntegro depois do `json_remove`, teto de varredura com paginação
completa e sem repetição.

Números no banco real (`scripts/bench_snapshot.py`, 20 + 20; na primeira chamada o cache do SO varia com o uso do app em paralelo):

| Medida | antes (1a chamada) | depois (1a chamada) | depois (melhor de 3) |
|---|---|---|---|
| Snapshot, 20 mais recentes: mediana / p95 / máx | 1592 / 4507 / 5368 ms | 45 / 109 / 124 ms | 36 / 82 / 96 ms |
| Snapshot, 20 com mais eventos: mediana / p95 / máx | 2585 / 4756 / 4878 ms | 103 / 172 / 208 ms | 91 / 107 / 114 ms |

Achado que contradiz a hipótese do briefing: o `ANALYZE` com `analysis_limit=400` NÃO conserta o plano. Na cópia, as estatísticas saem
`ix_conversation_activity_user_id_cursor '618834 401 1'` e `ix_conversation_activity_conversation_cursor '618834 401 1'`: a amostra
de 400 linhas só enxerga um usuário e declara 401 linhas por usuário, igual à conversa, e o desempate continua no índice de usuário
(o código da base, com estatísticas na cópia, segue em cerca de 1 s por snapshot). Por isso a dica `owner_eq` é a correção; as
estatísticas ficam como complemento (etapa 3).

## Etapa 3 — estatísticas do planejador (`PRAGMA optimize`)

- `persistence/sqlite.py`: `optimize_database(engine)` roda `PRAGMA analysis_limit=400` + `PRAGMA optimize=0x10002` (0x10000 = todas as
  tabelas, 0x02 = rodar o ANALYZE), restaura `analysis_limit=0` e nunca levanta exceção (devolve `OptimizeResult`). Não é aplicado em
  cada conexão do pool (até 96 conexões); roda em dois pontos:
  1. depois das migrações no boot: `launcher/services.apply_migrations`;
  2. no `workers/scheduler.run_scheduler_loop`, em thread própria (`orin-db-optimize`, não bloqueia o tick), na partida e a cada 6 h
     (`OPTIMIZE_INTERVAL_SECONDS`).
- Medido numa cópia (`VACUUM INTO` a partir de conexão `mode=ro`, 2,9 GB) com um escritor concorrente tentando `BEGIN IMMEDIATE`:
  primeira execução 613 ms (62 tabelas analisadas, 612 mil linhas em `conversation_activity_events`), segunda execução 3 ms (nada a
  fazer). O escritor concorrente esperou no máximo 673 ms uma única vez (a primeira execução), p95 3 ms, mediana 0,7 ms. O
  `busy_timeout` é 30 s, então ninguém falha por isso.
- Efeito no benchmark (cópia, código novo): com estatísticas, snapshot das 20 com mais eventos mediana 138 ms, máx 187 ms; sem
  estatísticas mediana 156 ms, máx 225 ms; ou seja, não piora e não é o que resolve (ver a observação sobre amostragem na etapa 2).
- `ix_persistence_audit_scope`: declarado em `schema.py:113` mas ausente no banco vivo (a migração 0002 recria a tabela com
  `batch_alter_table` e não o recria). A tabela é só de escrita (6.288 linhas, nenhum `SELECT` no código: `adapter.py:183` só faz
  `INSERT`), então o índice só custaria escrita. Decisão: não criar migração (o briefing pede migração só se indispensável).
  Nenhuma `0088` foi criada, então não há reencadeamento a fazer na integração com a `0087` da fase 1.
- Testes: `tests/unit/persistence/test_sqlite_optimize.py` (5 testes): cria `sqlite_stat1`, não deixa `analysis_limit` vazar,
  nunca levanta com banco inacessível, no-op em outros dialetos, agendamento do scheduler (na partida e só depois do intervalo).

## Etapa 4 — configuração das conexões SQLite

`create_local_engine` (`persistence/sqlite.py`) já aplica: `foreign_keys=ON`, `journal_mode=WAL`, `busy_timeout=30000` (e `timeout=30` no
driver), `synchronous=NORMAL`, `wal_autocheckpoint=4000`, `journal_size_limit=64 MiB`, `temp_store=MEMORY`, `cache_size=-32768`
(32 MiB por conexão). Medido no banco real (`mode=ro`), snapshot das 12 conversas com mais eventos, melhor de 3 chamadas por conversa,
duas rodadas (mediana por conversa / soma):

| Configuração | rodada 1 | rodada 2 |
|---|---|---|
| atual (cache 32 MiB, sem mmap) | 96 ms / 1022 ms | 87 ms / 1106 ms |
| `mmap_size=1 GiB` | 93 ms / 1107 ms | 84 ms / 940 ms |
| `cache_size` 128 MiB | 108 ms / 1249 ms | 94 ms / 1087 ms |
| `cache_size` 2 MiB (padrão do SQLite) | 117 ms / 1357 ms | 108 ms / 1296 ms |
| sem `temp_store=MEMORY` | 113 ms / 1359 ms | 118 ms / 1372 ms |

Conclusão: a configuração atual já é a melhor ou está empatada dentro do ruído (cerca de 10%). `mmap_size` não mostra ganho consistente
(uma rodada melhor, outra pior), então não foi adotado. Cache menor e sem `temp_store=MEMORY` pioram 15 a 20%. `busy_timeout`
fica em 30 s: os 14 `database is locked` dos logs (`worker.log` 10, `backend.log` 2, `scheduler.log` 2, `launcher.log` 1) são raros e
datam de períodos em que algum escritor segurou o banco por mais de 30 s ou de uma promoção de leitura para escrita (que o SQLite
recusa na hora, sem esperar o timeout); nada indica falta de timeout. Risco anotado, sem mudança: até 96 conexões (32 + 64 de
overflow) com 32 MiB cada permitem em teoria 3 GiB de cache; só chega perto sob carga paralela alta.

Nenhuma mudança de comportamento. `tests/unit/persistence/test_sqlite_engine_config.py` passa a travar esses valores.

## Etapa 5 — busca de arquivos do `@`

Onde ia o tempo (`list_workspace_files`, `GET /v1/conversations/{id}/workspace-files`): a cada tecla o código percorria a árvore inteira
com `os.walk` e, para cada um dos ~4.000 arquivos, fazia `Path.resolve()` (chamada de sistema cara no Windows), `ws.relative()` e
`PathIgnorePolicy.ignores()` (cerca de 60 `fnmatch` por arquivo, do `.gitignore`), e ainda parava em 2.000 arquivos em ordem de
diretório (arquivos de `src/` além disso nunca apareciam: a busca por `chat` não achava `src/agentos/workers/chat.py`).

O que mudou (`code_mode/workspace_files.py`, novo; `mentions.list_workspace_files` agora só delega):

- Índice em memória por raiz de workspace, com TTL de 5 s e no máximo 16 raízes. A chave é a raiz já autorizada pelo gateway
  (`conversation_workspace(...)` depois de `security.authorize`), então o índice não cruza usuários nem conversas de outra raiz.
- Montagem: `git ls-files -s -z` (rastreados, sem submódulos) e `git ls-files -o --exclude-standard -z` (não rastreados e não
  ignorados) em paralelo, sem shell e com `GIT_OPTIONAL_LOCKS=0`. Fora de um repositório git, ou se o git falhar, cai num
  `os.scandir` podado (`DENIED_SEGMENTS` e `.gitignore` da raiz cortam diretórios inteiros; links nunca são seguidos).
- O índice só guarda caminhos candidatos (até 20.000, antes 2.000). O que decide o que aparece continua sendo aplicado por consulta, só
  nos candidatos ranqueados: `PathIgnorePolicy`, `.git/` e `.orin/`, existência em disco (arquivo rastreado apagado não aparece) e
  confinamento (um link cujo destino sai da raiz é descartado por `resolve_contained`). **Corrigido na rodada 1 do red team:**
  na versão desta etapa só o último componente era checado com `is_symlink()`, o que deixava passar junction do Windows e
  link em diretório intermediário; agora todo candidato é resolvido (ver "Rodada 1 do red team").
- Ordem e ranking preservados: consulta vazia segue a ordem do `os.walk` (arquivos do diretório antes dos subdiretórios);
  com consulta vale exato, prefixo do nome, prefixo do caminho, resto, por tamanho e depois alfabético. Limite de resultados (1 a 100)
  igual.

Números (`scripts/bench_snapshot.py --skip-snapshots --files-root .`, repo do Orin, 3.801 arquivos):

| Consulta | antes | depois |
|---|---|---|
| `main` (primeira, monta o índice) | 1578 ms | 94 a 108 ms (3 execuções) |
| `chat` | 1795 ms | 4 a 5 ms |
| `snapshot` | 1313 ms | 5 a 6 ms |
| vazia | 1542 ms | 2 ms |
| `frontend/src` | n/d | 4 a 6 ms |
| mediana das consultas | 1560 ms | 4 a 6 ms |

Testes novos: `tests/unit/code_mode/test_workspace_files.py` (11 testes, 1 pulado onde o Windows não cria symlink; o descarte de link
que sai da raiz também é coberto sem symlink real): regras do walk, git com não rastreados, rastreado apagado, ranking, ordem da
consulta vazia, symlink fora da raiz, cache sem reler a árvore, atualização após TTL, limite do índice e das raízes em cache.

## Etapa 6 — auditoria das rotas quentes

Comando (sobe a app FastAPI real sobre uma **cópia** do banco, `VACUUM INTO` a partir de conexão `mode=ro`; o script recusa
o banco vivo, porque a app escreve heartbeats e `ensure_*`):

```
.venv/Scripts/python.exe scripts/bench_routes.py --db C:/tmp/orin-perf/orin-copy.db            # melhor de 2 chamadas
.venv/Scripts/python.exe scripts/bench_routes.py --db C:/tmp/orin-perf/orin-copy.db --repeat 1 # 1ª chamada (fria)
ORIN_BENCH_SRC=<src exportado de afa8710c> ...                                                  # "antes" (código da etapa 5)
```

60 rotas: 43 da abertura do app e 17 de conversa aberta. As de conversa são medidas nas 4 mais recentes e nas 4 com mais
eventos, 7 conversas distintas, incluindo a de 84.944 eventos. O "antes" é o código da etapa 5 no mesmo banco e no mesmo
script. O antes e o depois foram medidos com a máquina livre. Numa rodada com o vitest em paralelo as rotas de disco passaram
de 200 ms, e ela foi descartada.

| Rota | Antes (pior caso; mediana) | Depois (pior caso; mediana) | Depois, 1ª chamada |
|---|---|---|---|
| `/conversations/{id}/overview` | **818 ms**; 67 ms | 53 ms; 25 ms | 399 ms; 66 ms |
| `/providers/claude-cli/status` | **348 ms** | 7 ms | 586 ms |
| `/providers/google-antigravity/status` | **225 ms** | 14 ms | 264 ms |
| `/conversations/{id}?message_limit=50` (snapshot) | 145 ms; 112 ms | 159 ms; 101 ms | — |
| `/conversations/{id}/turns?limit=20` | 155 ms; 107 ms | 166 ms; 109 ms | — |
| `/conversations/{id}/file-history` | 148 ms; 100 ms | 151 ms; 119 ms (melhor de 3) | — |
| `/conversations/{id}/directories` | 143 ms; 114 ms | 146 ms; 135 ms (melhor de 3) | — |
| `/conversations/{id}/worktree` | 115 ms; 93 ms | 134 ms; 88 ms (melhor de 3) | — |
| `/conversations/{id}/tasks` | 112 ms; 89 ms | 115 ms; 94 ms (melhor de 3) | — |
| `/conversations/{id}/activities?limit=150` | ≤ 10 ms | ≤ 10 ms | — |
| demais 50 rotas | ≤ 70 ms | ≤ 95 ms | — |

Resultado: antes, 3 rotas passavam de 200 ms. Depois, nenhuma rota de conversa passa de 200 ms em chamada repetida. A
única que ainda passa na primeira chamada é o `/overview` da conversa de 85 mil eventos. As rotas de status também passam
na primeira chamada, mas porque esperam a CLI responder, sem nenhuma consulta ao banco.

### O que foi corrigido

1. **`/overview`** (`src/agentos/conversations/chat.py`, `_overview_activity_sqlite`, `_OverviewToolTally`):
   - **Antes.** A rota lia para o Python todas as linhas `tool.finished`, `agent.message_*` e `turn.failed` da conversa,
     extraindo campos do JSON, só para contar. Na conversa maior isso dava cerca de 20 mil linhas a cada 3–4 s de polling.
   - **Agregação no SQLite.** O SQLite agora agrega ferramentas com `GROUP BY tool_name`. Para mensagens e erros, lê só as
     últimas 200 linhas, com `ORDER BY id+0 DESC LIMIT 200`.
     - O `+0` força o índice `(conversation_id, event_type, id)`. Sem ele, o SQLite caminharia pelo índice
       `(conversation_id, id)` de trás para frente, testando o tipo de 85 mil linhas.
     - O teste existente `test_overview_sql_uses_conv_type_id_composite_index` continua exigindo esse plano.
   - **Contagem total.** Passou a ser feita só por conversa, pelo índice de cobertura: 6 a 13 ms, contra cerca de 260 ms. A
     posse da conversa já é verificada na linha de `conversations`.
   - **Tally incremental.**
     - O agrupamento por ferramenta precisa abrir o payload. Na conversa maior são 18.887 eventos `tool.finished` e 46 MB de
       JSON, cerca de 460 ms.
     - Como esses eventos só crescem (`tool.finished` não está em `TRANSIENT_SETTLED_EVENT_TYPES`), o tally fica em memória
       por `(user_id, conversation_id)`, no máximo 64 conversas.
     - A cada chamada ele é validado por `count(*)` e `max(id)` pelo índice, em cerca de 2 ms. As linhas novas entram a
       partir de `id > max` anterior. Qualquer outra mudança (linha apagada, conversa apagada) força recálculo completo.
       **Corrigido na rodada 1 do red team:** `count`/`max` não pegavam rowid reaproveitado; a assinatura agora inclui
       `sum(id)` e o `event_id` da linha do `max(id)`.
     - O filtro de dono (`owner_eq`) vale em toda agregação.
   - **Resultado.** No polling, a conversa maior caiu de cerca de 700 ms para 24–37 ms. A primeira abertura do painel em cada
     processo ainda paga o parse uma vez (cerca de 400 ms nessa conversa; mediana de 66 ms).
2. **`/providers/{claude-cli,google-antigravity}/status`** (`src/agentos/api/gateway.py`):
   - **Causa.** O custo não estava no banco. A cada render das telas de configuração ou onboarding, as rotas abriam
     `claude auth status` e `agy --version`, cerca de 350 ms e 225 ms de criação de processo no Windows.
   - **Versão.** Na entrega da etapa 6 isso só valia para o Antigravity: a versão do Claude continuava no `_VERSION_CACHE`
     de `claude_cli/command.py`, por caminho, e uma CLI atualizada no lugar mostrava a versão velha até reiniciar (já era
     assim na base). **Corrigido na rodada 1 do red team:** o `_VERSION_CACHE` do Claude agora usa a identidade do binário
     (caminho, `mtime` e tamanho), o que vale também para adapter, provider e worker. Falha de sondagem não entra no cache.
   - **Autenticação.** Um resultado positivo de `claude auth status` vale por 15 s. Um resultado negativo nunca fica em cache,
     então o `claude auth login` aparece na hora.
   - **Primeira chamada.** Continua pagando o processo.
3. **Frontend: abas em segundo plano.**
   - **Auditoria.**
     - Nenhum polling pausava com a aba oculta.
     - O pior caso de uma aba oculta, com uma conversa rodando e os painéis de overview e tarefas abertos, era cerca de
       120 requisições por minuto: overview 15, tarefas 60, menu lateral 40 e meta 6.
     - Não há polling de snapshot.
     - O SSE é uma conexão por `ChatPage` montado e é abortado quando a conversa muda, então não abre conexões demais.
   - **Correção.** `frontend/src/lib/visibleInterval.ts` (`setVisibleInterval`) pula o tick enquanto
     `document.visibilityState === 'hidden'`. Ao voltar a ficar visível, roda uma vez na hora, para não mostrar dado velho.
     - Aplicado em `OverviewPanel.tsx`, `TasksPanel.tsx`, `WorkspaceNavigation.tsx`, `GoalBanner.tsx` e
       `usePipelineRun.ts`.
     - O fallback de polling do SSE global (`globalEventsClient.ts`) ganhou a mesma guarda. **Revertido na rodada 1 do
       red team:** com o app na bandeja a notificação de aprovação pendente depende desse tick; ele volta a rodar oculto e
       ganhou um tick imediato ao ficar visível.
     - Uma aba oculta passa de cerca de 120 para 5 requisições por minuto de polling (só o fallback do SSE global, e só
       quando o SSE não está ativo).

### Testes da etapa 6

- `tests/unit/conversations/test_overview_sqlite_aggregate.py` (2 testes):
  - paridade exata com o laço Python antigo: nome vazio ou nulo vira `tool` com `kind` e `agent_id` da primeira ocorrência,
    falhas, ordem e teto de 200 mensagens, e veracidade de `error_code` com `""`, `0`, `false`, `[]`, `{}` e `"0"`;
  - **isolamento**: linhas de outro dono na mesma conversa não aparecem, e o outro dono recebe 404;
  - tally incremental sem reagregar quando nada muda, e recálculo quando uma linha é apagada e outra inserida com a mesma
    contagem.
- `tests/unit/api/test_cli_status_cache.py` (3 testes): cache da versão por identidade do binário, invalidação ao trocar o
  binário, falha não cacheada, autenticação positiva reutilizada e negativa sempre reconsultada.
- `frontend/src/lib/__tests__/visibleInterval.test.ts` (4 testes).
- Rodados juntos: `test_chat_store.py`, `test_overview_prune_and_paused.py`, `test_forensic_stability_2026_11_17.py`,
  `test_activity_scan_scope.py` e os novos: 61 passaram. Status das CLIs, incluindo `test_antigravity_cli_status.py` e
  `test_codex_cli_status.py`: 21 passaram. Frontend: `typecheck` OK, `eslint` sem erros nos arquivos tocados e vitest nas
  pastas tocadas com 145 testes passando em 14 arquivos.

### Rotas que ficaram entre 100 e 200 ms, e por quê

Nenhuma delas depende do banco. O SQL de cada uma leva menos de 10 ms.

| Rota | Onde vai o tempo |
|---|---|
| `/tasks` | Cerca de 75 ms em `shell_tasks`, que lê o fim de 50 logs de shell do disco e aplica a redação (`redact_text`) a cada um (cProfile). |
| `/file-history`, `/directories`, `/worktree` | `resolve()`/`realpath` do workspace no disco. |
| snapshot, `/turns` | Serialização das mensagens e dos turnos. |

Não mexi nelas porque estão dentro do limite e o ganho seria pequeno diante do risco.

`/v1/capabilities` responde 500 e `/v1/auth/me` responde 404 no ambiente do benchmark, sem `ORIN_HOME` real nem conta.
Isso acontece também no código-base e não tem relação com esta frente.

A retomada do SSE (`/events?after=`) não é medida por tempo de resposta, porque é um stream longo. As consultas dela por
cursor usam a dica `owner_eq` desde a etapa 2.

## Etapa 7 — crescimento do banco (só relatório; nada foi apagado)

Medido no banco real em 09/12/2026, só leitura (`mode=ro`). O tamanho por tabela vem de `dbstat`, que levou 119 s de leitura.
Os scripts estão em `C:/tmp/orin-perf/db_growth.py` e `db_growth2.py`.

**Visão geral.** O arquivo tem 2.975 MiB, com 12 MiB de páginas livres (`VACUUM` hoje não ganharia nada). O banco começou em
30/10/2026, o que dá cerca de 74 MiB por dia em média em 40 dias. O ritmo está acelerando: `conversation_turn_steps` recebeu
de 8 mil a 20 mil linhas por dia na última semana.

| Tabela | Linhas | Dados | Índices | Total | B/linha (dados) | Linhas nos últimos 7 d | Linhas nos últimos 30 d |
|---|---|---|---|---|---|---|---|
| `conversation_activity_events` | 614.648 | 960 MiB | 316 MiB | **1.275 MiB** | 1.637 | 281.635 | 613.619 |
| `conversation_turn_steps` | 276.558 | 1.005 MiB | 85 MiB | **1.090 MiB** | 3.810 | 79.394 | 275.982 |
| `execution_effects` | 61.184 | 233 MiB | 24 MiB | 257 MiB | 4.000 | 17.519 | — |
| `execution_checkpoints` | 122.176 | 69 MiB | 28 MiB | 96 MiB | 589 | 34.982 | 121.552 |
| `conversation_events` | 355.188 | 63 MiB | 19 MiB | 83 MiB | 187 | 94.935 | 352.311 |
| `tool_activity_events` (desde 03/12) | 63.118 | 57 MiB | 17 MiB | 74 MiB | 947 | 63.118 | 63.118 |
| `persistence_idempotency` + `outbox` + `audit` + `records` | 20.466 | 39 MiB | 5 MiB | 46 MiB | — | 4.244 | 20.277 |
| `subscription_quota_snapshots` | 44.348 | 11 MiB | 4 MiB | 15 MiB | 268 | (14 d de retenção) | — |
| demais tabelas (soma) | — | — | — | cerca de 25 MiB | — | — | — |

### Onde está o volume

1. **A saída das ferramentas é guardada três vezes.**
   - Em `conversation_turn_steps.payload`, que é a transcrição enviada de volta ao provedor: `tool_result` ocupa 669 MiB em
     138.520 linhas e `assistant_tool_call` ocupa 167 MiB.
   - Em `conversation_activity_events`, no payload de `tool.finished`: 307 MiB em 138.509 linhas.
   - Em `execution_effects.result` do tipo `TOOL`: 163 MiB em 58.507 linhas.
   - Somando, são cerca de 1,1 GiB do mesmo conteúdo, ou 38% do arquivo.
2. **`conversation_activity_events`** tem mais 82 MiB em `artifact.created` e 36 MiB em `tool.started`.
   - Os tipos transitórios estão sob controle. `assistant.delta`, `tool.progressed` e `tool.requested` têm quase todas as
     linhas nos últimos 7 dias, porque `prune_transient_activity_events` (7 dias, no scheduler) remove o resto.
   - O que cresce sem limite são os tipos duráveis.
3. **Tabelas que só crescem e não têm retenção:** `conversation_turn_steps`, `execution_effects`, `execution_checkpoints`,
   `conversation_events`, `persistence_audit`, `persistence_idempotency` e `persistence_outbox`.
4. **Tabelas que já têm retenção:**
   - `subscription_quota_snapshots`, com 14 dias (`QUOTA_SNAPSHOT_RETENTION_DAYS`). A linha mais antiga é de 25/11, então a
     retenção está funcionando.
   - Eventos transitórios de atividade, com 7 dias.
   - Pipelines (90 dias), tombstones de memória (90 dias) e agendamentos finalizados (7 dias).

### Proposta de retenção e compactação (não implementada)

A ordem é por ganho em relação ao risco. Tudo em lotes pequenos pelo scheduler, como `prune_transient_activity_events`, e
sempre restrito a turnos encerrados (`completed`, `failed` ou `cancelled`).

1. **`conversation_turn_steps` (cerca de 600 MiB de ganho).**
   - Para turnos encerrados há mais de 30 dias, cortar o `payload` de `tool_result` para cabeça e cauda de 4 KiB e marcar
     `truncated=1`. A coluna já existe.
   - A estrutura do replay fica intacta, com `tool_call_id` e ordem preservados. Só o conteúdo bruto antigo sai, e a
     compactação de contexto já resume essas partes.
   - Antes de implementar, confirmar que nenhuma retomada de turno antigo lê o resultado integral.
2. **`execution_effects.result` (cerca de 150 MiB).** Para efeitos `TOOL` resolvidos (`resolved_at` com mais de 14 dias), zerar
   `result` e manter a linha, por causa da idempotência e da reconciliação. A saída continua em `turn_steps` e na atividade.
3. **`conversation_activity_events` `tool.finished` / `artifact.created` (cerca de 300 MiB).**
   - Depois de 30 dias, remover do payload as chaves volumosas (`stdout`, `stderr`, `output`, `content` e afins). São as
     mesmas que o snapshot já descarta com `json_remove` na etapa 2.
   - `tool_name`, `status`, `command` e `path` ficam, então o overview e o snapshot continuam iguais.
4. **`execution_checkpoints`.** Para execuções encerradas há mais de 7 dias, manter só o checkpoint mais recente de cada
   execução.
5. **`persistence_outbox` e `persistence_idempotency`.** Fazer retenção de 90 dias nas linhas entregues ou expiradas.
   `persistence_audit` fica como está, porque é trilha de auditoria e ocupa só 4 MiB.
6. **Compactação.**
   - Depois da primeira retenção, o espaço liberado vira página livre e o arquivo não encolhe sozinho.
   - Proposta: um `VACUUM` único, feito no boot com o backup que já existe (`launcher/db_backup.py`), seguido de
     `PRAGMA auto_vacuum=INCREMENTAL`, que só passa a valer depois de um `VACUUM`.
   - Daí em diante, `PRAGMA incremental_vacuum(N)` no mesmo tick de 6 h do `PRAGMA optimize` (etapa 3).
   - O `VACUUM` de 3 GB precisa de cerca de 3 GB livres em disco e segura o banco por dezenas de segundos. Por isso fica
     fora do caminho quente e é opcional.
7. **Na origem.** Deduplicar a saída de ferramenta, de modo que a atividade e o efeito guardem uma referência ao step em vez
   de cópias. É a mudança de maior ganho (cerca de 450 MiB, e corta o crescimento futuro em cerca de 40%), mas exige migração
   e mexe em três caminhos de escrita. Fica para uma frente própria.

Ganho estimado com os itens 1 a 4: de 1,0 a 1,1 GiB, cerca de 35% do arquivo atual. Nenhum desses itens precisa de migração.

## Verificação final (09/12/2026, HEAD `246e9e8f` + este relatório)

| Verificação | Resultado |
|---|---|
| `pytest tests/unit -q -p no:cacheprovider` | **9527 passaram, 8 falharam, 89 pulados, 1 xfail** (841 s). Rodado com `-n 6` (xdist) para caber no tempo da ferramenta. Análise das falhas abaixo. |
| `pytest tests/integration/api/test_profile_isolation.py` | **5 passaram** |
| `scripts/check_ruff_baseline.py` | **OK**: 1557 existentes, dentro do baseline de 1569 |
| `alembic heads` | **`0086_pulse_muse_experience (head)`**, um único head. **Nenhuma migração criada**: não há `0088` nem `down_revision` a reencadear com a `0087` da fase 1. |
| frontend `npm run typecheck` | OK |
| frontend `npm run lint` (`--max-warnings=0`) | OK |
| frontend `npx vitest run` | **305 arquivos, 1869 testes, todos passaram** |

**Correção de número da sessão anterior.** O "1899 testes em 306 arquivos" citado antes não era desta worktree.
- Esta árvore versiona 335 arquivos de teste no frontend: os 334 da base mais o `visibleInterval.test.ts`.
- Uma árvore irmã versiona 336, o que bate com aquela contagem.
- O vitest daqui roda 305 desses arquivos.

**As 8 falhas da suíte unitária.** Os tempos de "base" vêm de `git archive 82c3a567`, rodado com o mesmo Python.

| # | Teste | Situação |
|---|---|---|
| 1 | `provider_catalog/test_effort_levels_exposed.py::test_provider_catalog_exposes_supported_efforts_and_default_effort` | `KeyError: 'gemini-4-argon-high'`. É a falha de ambiente conhecida e também falha na base. |
| 2–5 | `agentic/test_native_turn.py::test_parallel_calls_of_one_message_run_as_one_batch`, `mcp/test_w5_review_fixes.py::test_stdio_polite_server_still_gets_its_answer_after_several_pings`, `providers/claude_cli/test_native_loop.py::test_cancel_during_slow_tool_kills_tree_and_closes_server` (5,5 s contra o limite de 3,5 s), `test_redaction_linear.py::...adversarial_inputs` (0,082 s contra o limite de 0,08 s) | Falharam só sob `-n 6`. Em série **passam**. São limites de tempo apertados sob carga. |
| 6–8 | `mcp/test_w5_review_fixes.py::test_stdio_server_pinging_forever_is_cut_at_the_call_ceiling`, `providers/claude_cli/test_native_loop.py::{test_idle_timeout_paused_while_tool_in_flight, test_end_reason_for_idle_timeout_stdout_eof_and_error_result}` | Testes com timeout de subprocesso real (0,3 a 2 s) que **oscilam**. Na worktree, 3 de 4 rodadas em série passaram inteiras. Na base, 8 rodadas desses três: 7 passaram e 1 falhou em `test_end_reason_for_idle_timeout...`, o mesmo teste. Nenhum módulo alterado por esta frente está no caminho: carregando `native_loop` e `transport_stdio`, os únicos módulos tocados que entram são `query_hints`, `tool_activity` e `projects`, nenhum ligado a timeout. |

O `LOCALHOST_TRUST_ENABLED` do shell foi removido antes de rodar. Ele quebrava
`test_server_init_status_doctor_and_backup_roundtrip`, como registrado na etapa 5.

### Benchmark final

As rodadas finais saíram durante uso pesado do Orin vivo: dois backends `orin` e o Orin Desktop entre os processos de maior
CPU, por causa das frentes paralelas, com WAL do banco vivo de 50 MB. Por isso repeti e incluí uma comparação intercalada na
cópia estática.

**Snapshot, banco real (`mode=ro`, `scripts/bench_snapshot.py`, 20 mais recentes e 20 com mais eventos):**

| Medida | Base (antes de tudo) | Etapa 5 | Final, rodada 1 | Final, rodada 2 |
|---|---|---|---|---|
| 20 mais recentes, melhor de 3 (mediana / máx) | 1592 / 5368 ms (1ª chamada) | 36 / 96 ms | 54 / 116 ms | 71 / 191 ms |
| 20 com mais eventos, melhor de 3 (mediana / máx) | 2585 / 4878 ms (1ª chamada) | 91 / 114 ms | 114 / 167 ms | 157 / **350 ms** |
| 20 mais recentes, 1ª chamada (mediana / máx) | 1592 / 5368 ms | 45 / 124 ms | 73 / 192 ms | 86 / **249 ms** |
| 20 com mais eventos, 1ª chamada (mediana / máx) | 2585 / 4878 ms | 103 / 208 ms | **210 / 559 ms** | **223 / 456 ms** |

**A/B intercalado na cópia estática** (`orin-copy.db`, sem escritor concorrente, melhor de 3, mediana / máx):
- código da etapa 5 (`afa8710c`): mais recentes 42/110 e 48/146; mais eventos 139/181 e 109/142;
- HEAD: mais recentes 66/163 e 64/131; mais eventos 169/199 e 111/148.

A etapa 6 não toca no caminho do snapshot, e as rodadas alternadas empatam. A variação entre as rodadas finais vem da carga
da máquina e do escritor concorrente no banco vivo, não do código.

**Veredito honesto do aceite do snapshot.**
- Na melhor de 3 passa na rodada 1 (máximo de 167 ms) e na cópia estática (máximo de 199 ms ou menos).
- Na rodada 2 do banco vivo sob carga, o grupo "mais eventos" chegou a 350 ms.
- A primeira chamada, com cache frio e o app vivo escrevendo, passa de 200 ms nas conversas com mais de 10 mil eventos (até
  559 ms).
- Contra a base, a queda é de 10 a 30 vezes, mas o limite de 200 ms **não é garantido na primeira chamada sob carga**.

**Busca do `@`** (repo do Orin, 4 consultas):

| Rodada | Montagem do índice (consulta `main`) | Consultas seguintes |
|---|---|---|
| Final, rodada 1 | 187 ms | 3 a 15 ms |
| Final, rodada 2 | 161 ms | 3 a 10 ms |
| Etapa 5 (máquina livre) | 94 a 108 ms | — |
| Base | 1313 a 1795 ms | 1313 a 1795 ms |

A montagem do índice, um `git ls-files` a cada 5 s de TTL, passou de 150 ms nas rodadas sob carga.

**Rotas** (`scripts/bench_routes.py` na cópia):

| Rodada | Rotas acima de 200 ms |
|---|---|
| Final, melhor de 2 | 3: snapshot 289, `/turns` 217 e `/directories` 208 ms, todas de disco ou serialização |
| Final, melhor de 3 | **0 de 60**. Pior: `/file-history` 155 ms, `/turns` 149 ms, snapshot 140 ms e `/overview` 36 ms |
| Antes da etapa 6 | 3: `/overview` 818 ms e status das CLIs 348 e 225 ms |

## Rodada 1 do red team (09/12/2026)

O red team apontou 1 bloqueante e 5 não bloqueantes. Todos foram corrigidos com teste. Scripts de prova em
`C:/tmp/orin-perf/rt1/`; os de ataque do red team em `C:/tmp/redteam-perf/`. O banco vivo não foi aberto para escrita: as
medições de paginação usam a cópia `C:/tmp/redteam-perf/copy.db` em `mode=ro` e as de rota a `C:/tmp/orin-perf/orin-copy.db`.
Nenhuma migração nova; `alembic heads` continua `0086_pulse_muse_experience`.

### 1. Bloqueante: junction do Windows na busca do `@` (`f5143a3b`)

- **Causa.** `_visible` só chamava `resolve_contained` quando o último componente era symlink. `Path.is_symlink()` é `False`
  para junction e para link em diretório intermediário, e o `git ls-files -o` do Git for Windows atravessa junction.
- **Correção.** `code_mode/workspace_files.py`, `_visible`: todo candidato passa por `resolve_contained(root / rel, root)` e
  precisa dar `resolved is not None and resolved.is_file()`. `list_files` resolve a raiz uma vez antes.
- **Prova** (`rt1/wf_attack_run.py`, cópia do `wf_attack.py` com diretório novo, junction real com `mklink /J`):
  - antes: `['a.txt', 'new.txt', 'jn/secret.txt', 'jn/sub/deep.txt']`, vazamento de 2 nomes;
  - depois: `['a.txt', 'new.txt']`, sem vazamento. O walk fora de git devolve só `['b.txt']` nos dois casos.
- **Testes novos:** junction real pelo git e pelo walk, junction em diretório intermediário com o índice contendo
  `jn/sub/deep-chat.txt`, e symlink de diretório intermediário (pulado aqui: o Windows não cria symlink sem privilégio).
- **Custo:** A/B intercalado da montagem do índice no repo do Orin, 10 rodadas (`rt1/ab_index.py`): antes 93 ms de mediana
  (81–111), depois 104 ms (90–159). A diferença vem do item 2; a resolução por candidato custa no máximo 100 chamadas por
  consulta.

### 2. Workspace dentro de pasta ignorada por repositório pai (`f5143a3b`)

- **Correção.** `_paths_from_git` roda `git rev-parse --show-toplevel` em paralelo com os dois `ls-files` e só aceita a
  listagem quando o topo do repositório é a própria raiz (comparação com `resolve()` e `os.path.normcase`). Caso contrário,
  usa o walk.
- **Prova:** `parent/.gitignore` com `data/` e workspace `parent/data/ws`. Antes: `[]` (fonte `git`). Depois: `['hello.py']`
  (fonte `walk`).
- **Testes novos:** workspace em pasta ignorada pelo pai usa o walk; subdiretório comum de repositório usa o walk e a raiz do
  repositório continua usando git.
- **Custo:** um processo git a mais, em paralelo: +11 ms de mediana na montagem (ver item 1).

### 3. Buraco de paginação das atividades antigas (`b9a25ed6`)

- **Causa.** No caminho não inicial, `window = compacted[-limit:]` e o cursor seguinte é o mínimo dos ids da janela,
  incluindo os `tool.started` absorvidos. Quando as ferramentas rodam em paralelo, os `started` ficam bem antes do primeiro item
  da janela, e os sobreviventes entre esse `started` e a janela não caíam em nenhuma página.
- **Por que não usei a correção sugerida.** Fazer o cursor ser o menor `_db_id` próprio da janela faria a página seguinte reler
  os `tool.started` já absorvidos e mostrá-los como ferramentas ainda rodando.
- **Correção.** `snapshot_queries._older_page_window` estende a janela para trás até que todo sobrevivente com id maior ou igual
  ao cursor esteja nela. Isso é um ponto fixo, porque um item novo pode absorver um `started` ainda mais antigo. O cursor
  continua sendo o mínimo com os absorvidos, então nada é relido. A página pode passar de `limit`: na cópia a maior página
  foi de 396 itens para `limit=150`.
- **Prova com `hole4.py`** (conversa `chat_37e4…`, `before=1151588`):
  - antes: 50 `tool.finished` do intervalo ficavam fora da página;
  - depois: **0** de 185, numa página de 200 itens.
- **Prova nas 81 conversas do `base.json` do red team** (`rt1/pages_tally.py` e `rt1/stray_where.py`):

  | Medida | Antes | Depois |
  |---|---|---|
  | `tool.finished` inalcançáveis, total (de 88.741) | 11.805 | 7.378 |
  | … na faixa das páginas antigas | 4.427 | **0** |
  | … na faixa do snapshot inicial | 7.378 | 7.378 |
  | `event_id` duplicado entre páginas | 0 | 0 |
  | `tool.started` devolvido para invocação também devolvida como finished | 98 | 131 |

- **O resto.** Os 7.378 que sobram ficam todos na faixa do snapshot inicial, idênticos antes e depois. Eles vêm da seleção em
  dois níveis da janela inicial (`_select_two_tier_window`): eventos de subagentes (nível 2) são amostrados por rodízio e os
  não escolhidos acima do cursor não são devolvidos. Isso é desenho da janela inicial, fora deste item, e precisa de decisão de
  produto antes de mudar.
- **Os `tool.started` soltos (98 → 131).** Todos são do mesmo turno e de página diferente do `finished`: a página mais nova
  trouxe o `finished` mas não alcançou o `started`, que reaparece na página seguinte como ferramenta em andamento. Isso já
  existia na base. A subida vem do realinhamento das páginas maiores, sem duplicata de `event_id`. Corrigir exigiria buscar o
  `invocation_id` dentro do JSON fora da faixa da página, e não fiz.
- **Teste novo:** 30 ferramentas paralelas (todos os `started` antes dos `finished`) paginadas com `limit=10`. Todos os
  `finished` são alcançáveis, sem duplicata e sem `started` solto. Antes da correção só os 10 últimos apareciam.

### 4. Cache do tally do overview (`864eb8f4`)

- **Por que `sum(id)` sozinho não basta.** O reaproveitamento de rowid devolve o mesmo id, então `count`, `max` e `sum` ficam
  iguais no cenário do ataque.
- **Correção.** A assinatura passa a ser `count(*)`, `max(id)` e `sum(id)` pelo índice de cobertura, mais o `event_id` da linha
  do `max(id)` (uma busca por chave primária). Um id reaproveitado fica sempre acima de toda linha sobrevivente, então cai no
  `max(id)` da conversa e o `event_id` muda. No caminho incremental, as linhas até o `max` antigo precisam bater com a
  assinatura guardada antes de somar as novas.
- **Prova:** `test_attack_tally.py` do red team: `test_rowid_reuse_stale_tally` agora devolve `[('Read', 1), ('Edit', 1)]`
  (antes `Bash`).
- **Testes novos:** reaproveitamento exato (o teste confere que o id é o mesmo) e reaproveitamento com linha nova acima.
- **Limite que continua.** Um `UPDATE` de payload no lugar não é detectado: `test_inplace_update_stale_tally` ainda mostra
  `failures 0`. Detectar exigiria ler todos os payloads, que é justamente o custo que o cache remove. Nenhum código atualiza
  `conversation_activity_events`; o `grep` em `src/` não acha `update` nessa tabela, só inserção e remoção.
- **Custo:** `/overview` na cópia, melhor de 3: pior caso 49 ms, mediana 33 ms, 0 rotas acima de 200 ms. Antes desta rodada:
  36–53 ms.

### 5. Fallback de polling do SSE global (`a077545e`, ajuste de lint no commit de documentação)

- **Correção.** `globalEventsClient.ts`: o tick do fallback volta a rodar com a janela oculta, porque a notificação nativa de
  aprovação pendente com o app na bandeja depende dele. Um listener de `visibilitychange` roda `onPollTick` na hora ao ficar
  visível, só no modo polling. O listener é removido no `stop()`. Com SSE ativo nada muda.
- **Testes novos** (`frontend/src/features/realtime/__tests__/globalEventsClient.test.ts`, 4 testes): polling continua oculto,
  tick imediato ao voltar, `stop` remove intervalo e listener, e com SSE ativo voltar a ficar visível não dispara polling.

### 6. Versão do Claude CLI em cache (`d81775e9`)

- **Correção.** `providers/claude_cli/command.py`: o `_VERSION_CACHE` usa a chave (caminho, `mtime_ns`, tamanho). Um caminho
  sem `stat` mantém a chave por caminho. Vale para todos os chamadores de `claude_cli_version` (status, adapter, provider e
  worker).
- **Teste novo:** trocar o binário no lugar (conteúdo e `mtime`) faz a próxima chamada sondar de novo e devolver a versão nova.
- **Relatório:** corrigido na etapa 6, onde afirmava que a versão do Claude já usava a identidade do binário.
- **Custo:** `/providers/claude-cli/status` na cópia, melhor de 3: 9 ms; `google-antigravity`: 13 ms.

### Testes da rodada

- `pytest tests/unit/code_mode tests/unit/conversations tests/unit/providers/claude_cli tests/unit/api/test_cli_status_cache.py
  tests/unit/api/test_codex_cli_status.py tests/unit/api/test_antigravity_cli_status.py
  tests/integration/api/test_profile_isolation.py -n 6`: **613 passaram, 6 pulados, 0 falhas.**
- Os pulados aqui incluem os 2 de symlink real, que o Windows sem privilégio não cria. Junction real foi testado.
- `test_attack_tally.py` do red team: 2 passaram. O segundo só imprime; o `UPDATE` no lugar continua não detectado.
- Frontend: `typecheck` OK, `eslint src/features/realtime` OK, e vitest de `src/features/realtime`, `src/lib` e
  `src/components/__tests__`: **121 testes passaram em 13 arquivos.**
- `check_ruff_baseline.py`: OK, 1557 de no máximo 1569.

### Busca do `@` depois da rodada (repo do Orin, `bench_snapshot.py --skip-snapshots`)

- **Montagem do índice (consulta `main`), 3 execuções:** 253, 190 e 156 ms, com a máquina sob carga das outras frentes.
- **Consultas seguintes:** 3 a 16 ms.
- **A/B intercalado:** isola o custo do código em +11 ms de mediana (ver item 1).
- **Limite:** a montagem do índice continua passando de 150 ms sob carga, como já constava na verificação final.

## Rodada 2 do red team (09/12/2026)

### Bloqueante: corrida no tally do overview (commit `fix(perf): tally do overview le grupos ate o max(id) da assinatura`)

- **Problema.** `_OverviewToolTally.groups` lia a assinatura (`count`/`max`/`sum`/`event_id`) e os grupos de `tool.finished`
  em comandos separados, sem um retrato comum do banco: no modo padrão do pysqlite não há `BEGIN` antes de SELECT. Um
  `tool.finished` gravado entre as duas leituras entrava nos grupos e ficava em cache com a assinatura antiga. A chamada
  seguinte somava de novo as linhas `id > max antigo`, e a contagem ficava inflada até o processo reiniciar.
- **Correção.** `_tool_finished_groups` ganhou `up_to_id`. O cálculo completo e o incremental passam o `max(id)` da assinatura
  lida na mesma chamada (`id <= max_id`). Os grupos em cache descrevem exatamente as linhas da assinatura em cache. Uma linha
  gravada no meio fica para a próxima chamada, que a soma uma única vez. Escolhi o limite por id em vez de uma transação de
  leitura porque vale igual no SQLite e no PostgreSQL, sem depender do nível de isolamento nem do modo de transação do driver.
- **Prova.** Os 2 testes do red team viraram `tests/unit/conversations/test_overview_tally_race.py`, com o `racing` aceitando
  `**kwargs`. No HEAD anterior: **2 falharam** (`Bash: 2` esperado, `3` obtido). Com a correção: **2 passaram**. Os testes também
  conferem que a chamada durante a corrida devolve o retrato coerente com a assinatura (`Bash: 1`) e que as duas seguintes
  devolvem `Bash: 2`.
- **Scripts originais do red team.** `C:/tmp/redteam-perf/r2/test_tally_race.py` agora falha com `TypeError`, porque o
  `racing` dele só aceita `after_id` e a função passou a receber `up_to_id`. Não é regressão: a versão no repositório é o mesmo
  cenário com a assinatura ajustada. `test_attack_tally.py`: 2 passaram, e o reaproveitamento de rowid continua fechado.
- **Custo.** A condição `id <= max_id` é um intervalo no mesmo índice `(conversation_id, event_type, id)`. Não medi o `/overview`
  de novo nesta rodada.

### Não bloqueantes da rodada 2: aceitos como estão

1. Workspace que é subpasta não ignorada de um repositório usa o walk, que respeita só o `.gitignore` da própria raiz. Arquivos
   ignorados pelo repositório pai podem aparecer no `@`, exceto os de `DENIED_SEGMENTS`. A base também usava walk, então não
   há regressão.
2. Arquivos de submódulo, worktree git e repositório aninhado não ignorado dentro da raiz não aparecem no `@`, porque
   `ls-files -o` não entra neles. É perda funcional, sem vazamento.
3. Páginas antigas maiores que `limit`: 177 de 404 passaram de 150 itens, com máximo de 396. O tempo ficou em mediana de
   28,8 ms e máximo de 298 ms. O tamanho é limitado pelo teto de varredura.
4. Os 131 `tool.started` soltos têm o `finished` em outra página. O frontend junta os dois por `invocationId` ao anexar a página.
5. O Chromium pode espaçar os timers do polling com a janela oculta para cerca de 1 por minuto, igual à base.
6. Um `UPDATE` de payload no lugar continua sem invalidar o tally. Está documentado e nenhum código faz esse `UPDATE`.

### Testes da rodada 2

- `pytest tests/unit/conversations tests/integration/api/test_profile_isolation.py -n 6`: **251 passaram, 0 falhas**, incluindo
  os 2 testes novos da corrida e o isolamento entre perfis.
- `check_ruff_baseline.py`: OK, 1557 de no máximo 1569. `ruff check` do teste novo: OK.
