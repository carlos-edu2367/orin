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
