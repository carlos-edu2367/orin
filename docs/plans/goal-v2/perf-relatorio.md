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
  confinamento (um link cujo destino sai da raiz é descartado por `resolve_contained`).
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

Testes novos: `tests/unit/code_mode/test_workspace_files.py` (10 testes, 1 pulado onde o Windows não cria symlink; o descarte de link
que sai da raiz também é coberto sem symlink real): regras do walk, git com não rastreados, rastreado apagado, ranking, ordem da
consulta vazia, symlink fora da raiz, cache sem reler a árvore, atualização após TTL, limite do índice e das raízes em cache.
