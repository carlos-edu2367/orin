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
