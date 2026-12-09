# Desempenho do banco e das buscas (briefing do implementador)

Worktree: `C:/Users/User/Documents/GitHub/Carlos/orin-perf`, branch `fix/perf-banco-buscas`, base `82c3a567` (v1.1.1).
Duas outras frentes rodam em paralelo em `../orin-goal-fase1` e `../orin-sem-restricoes`: não toque nelas nem em `../orin` (a main).

## Sintoma

Abrir uma conversa dá "Não foi possível abrir esta conversa: o carregamento demorou mais que o esperado" (timeout de 20 s do snapshot, `frontend/src/features/conversations/hooks/useConversationStream.ts:30,538`) ou demora muito. As buscas também são lentas.

## Evidência já medida (09/12/2026, banco real de 3 GB, `C:/Users/User/AppData/Local/Orin/data/orin.db`)

1. `GET /v1/conversations/{id}?message_limit=50` leva 1,5 a 3,2 s no backend vivo, até com `message_limit=1`. `/v1/instance` responde em 4 ms e `/v1/conversations?limit=200` em 10 ms. O TTFB é quase igual ao tempo total, então o custo está no servidor, não no tamanho da resposta.
2. Perfil de `ChatApplication.get` com o `PostgresAgenticActivityStore` ligado (como em `bootstrap/production.py:424`): cerca de 1,1 s de 1,2 s em `fetchall` dentro de `snapshot_queries.query_activity_window` (`:802`).
3. **Causa raiz:** a query da janela de atividades filtra `user_id = ? AND conversation_id = ?` e ordena por `id DESC`. O banco **não tem `sqlite_stat1`** (nunca rodou `ANALYZE`). O SQLite escolhe `ix_conversation_activity_user_id_cursor (user_id, id)` e varre eventos de todas as conversas do único usuário, que somam 612.851 linhas. A mesma query, com `INDEXED BY ix_conversation_activity_conversation_cursor`, devolve exatamente as mesmas linhas em 7 a 35 ms, contra 1,1 a 1,3 s. Conversas pequenas e antigas são as piores.
4. A busca de arquivos do `@` (`GET /v1/conversations/{id}/workspace-files?q=...`, `api/gateway.py:1732-1754`, `list_workspace_files`) leva de 1,3 a 2,0 s por consulta no repo do Orin.
5. Os `database is locked` são raros nos logs (14 no total em `C:/Users/User/AppData/Local/Orin/logs/*.log`); não são a causa principal, mas revise o `busy_timeout`.
6. Tamanho por linhas: `conversation_activity_events` 612k, `conversation_events` 352k, `conversation_turn_steps` 273k, `execution_checkpoints` 121k, `execution_effects` 61k, `tool_activity_events` 60k, `subscription_quota_snapshots` 45k. Só falta um índice declarado no banco vivo: `persistence_audit.ix_persistence_audit_scope`.

Scripts de diagnóstico prontos (somente leitura; o banco é aberto com `mode=ro`), em `C:/Users/User/Documents/GitHub/Carlos/orin/.orin/tmp/`:
- `profile_get_conversation.py <db> <src>`: tempo e perfil do snapshot das conversas recentes;
- `replay_snapshot_sql.py <db> <src> <conversation_id>`: captura o SQL exato do snapshot, repete cada statement com tempo e plano, e compara com o índice forçado;
- `explain_activity_window.py`, `missing_index_probe.py`.

Rode-os com o Python da worktree, apontando `<src>` para `src` da worktree. **Nunca abra o banco real em modo de escrita.** Para testar `ANALYZE`/`PRAGMA optimize`/migração, use uma **cópia** (`sqlite3 .backup` ou `VACUUM INTO` a partir de uma conexão `mode=ro`) em `C:/tmp/orin-perf/`, nunca o arquivo original.

## Regras

- Python: `.venv/Scripts/python.exe` da worktree. Frontend: `frontend/node_modules` da worktree.
- Um commit local por etapa (`perf(...): ... (etapa N)`). Sem push, sem rebase.
- Siga o `AGENTS.md`. Migração só se indispensável. Se precisar, crie `0088_<nome>` com `down_revision` no head atual (`0086_pulse_muse_experience`), idempotente, com `render_as_batch` e `downgrade()` testado. A fase 1 cria uma `0087`, e eu reencadeio na integração. Diga isso no relatório.
- Escreva o progresso em `docs/plans/goal-v2/perf-relatorio.md` depois de cada commit, com números antes e depois.
- Não apague dados do usuário. Retenção ou limpeza entra só como proposta no relatório.

## Etapas

1. **Benchmark reproduzível.** Crie `scripts/bench_snapshot.py`, que abre o banco somente leitura e mede o snapshot das N conversas mais recentes e das N com mais eventos, mais a busca de arquivos num caminho dado. Registre a linha de base.
2. **Janela de atividades.**
   - Faça `query_activity_window` e as queries irmãs usarem o índice da conversa: `list_older_activities`, a retomada do SSE por cursor, `query_conversation_header` e qualquer leitura de `conversation_activity_events`, `conversation_events`, `conversation_turn_steps` ou `tool_activity_events` por conversa.
   - Mecanismos possíveis: a propriedade da conversa já é verificada pela linha de `conversations` com `user_id`, então o predicado de `user_id` na tabela de eventos pode deixar de ser indexável (por exemplo `+user_id` ou um `with_hint` do dialeto SQLite). Também serve um índice composto `(conversation_id, user_id, id)`, se medir melhor.
   - O isolamento entre usuários **não pode** enfraquecer. `tests/integration/api/test_profile_isolation.py` e os testes de snapshot precisam passar. Escreva um teste que prove que um usuário não vê eventos de conversa alheia.
   - Revise também o laço que cresce o `fetch_limit` (400 → 1200 → 3600 → 6000) e evite repetir varredura.
3. **Estatísticas do planejador.** Rode `PRAGMA analysis_limit=400; PRAGMA optimize;` no boot do backend, depois das migrações, e periodicamente (por exemplo a cada 6 h, no worker ou no scheduler). Pode usar também `PRAGMA optimize=0x10002` ao abrir conexão, como recomenda a documentação do SQLite. Meça na cópia quanto tempo leva e confirme que não segura o lock de escrita por muito tempo. Crie o índice `ix_persistence_audit_scope` que falta no banco vivo, se a migração dele não for idempotente para bancos antigos.
4. **Configuração das conexões SQLite.** Revise onde o engine é criado: `busy_timeout`, `synchronous=NORMAL` com WAL, `cache_size`, `temp_store=MEMORY`, `mmap_size`. Mantenha só o que medir melhor e documente o motivo.
5. **Busca de arquivos do `@`.** Ache onde vai o tempo de `list_workspace_files` (varredura da árvore a cada tecla? `node_modules`, `.venv`, `.git`?). Meta: menos de 150 ms por consulta no repo do Orin. Opções:
   - índice em memória por workspace, com TTL ou invalidação por mtime;
   - `git ls-files` quando for repositório;
   - `rg --files` (o ripgrep empacotado da Onda 1), respeitando `.gitignore`.
   Mantenha o confinamento de pasta e os limites.
6. **Auditoria das rotas quentes.** Meça cada rota que a UI chama ao iniciar o app e ao abrir uma conversa: lista lateral, projetos, snapshot, páginas de turnos, atividades e mensagens antigas, goal, contexto, uso, retomada do SSE. Corrija qualquer uma acima de 200 ms no banco real. No frontend, confira se abas em segundo plano ficam recarregando o snapshot ou abrindo SSE em excesso; se ficarem, corrija.
7. **Crescimento do banco.** Só relatório: tamanho por tabela (estimado, ou com `dbstat` se houver), o que cresce mais rápido e uma proposta de retenção ou compactação (`conversation_events`, `conversation_turn_steps`, `execution_checkpoints`, `subscription_quota_snapshots`). Nada é apagado.

## Aceite

- Snapshot das 20 conversas mais recentes e das 20 com mais eventos abaixo de 200 ms cada no banco real (medido com o benchmark, `mode=ro`).
- Busca do `@` abaixo de 150 ms por consulta no repo do Orin.
- Isolamento entre usuários intacto e testado.

## Verificação final (rode tudo e cole os resultados no relatório)

- `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider` (as 2 falhas de ambiente `gemini-4-argon-high` são conhecidas; qualquer outra precisa ser explicada)
- `.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py -q -p no:cacheprovider`
- `.venv/Scripts/python.exe scripts/check_ruff_baseline.py`
- `.venv/Scripts/python.exe -m alembic heads`
- frontend, se tocar: `npm run typecheck`, `npm run lint`, `npx vitest run`
- O benchmark antes e depois.

Termine com: lista de commits, números antes e depois por rota, testes e resultado, o que ficou de fora e por quê.
