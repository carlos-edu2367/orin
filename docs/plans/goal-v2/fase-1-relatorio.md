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
