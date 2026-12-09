# Fase 1: relatório do implementador

Worktree `orin-goal-fase1`, branch `fix/goal-fase1`, base `82c3a567`. Atualizado depois de cada commit.

## Etapa 1: teto e contagem (G2, G3)

- `goal.defaultMaxTokens`: padrão vazio (sem teto). Valor abaixo de 1.000 sobe para 1.000; não há máximo (50.000.000 funciona). `keys_pipelines.py`, `pipelines/settings.py`.
- `GoalController.start/resume`: `max_tokens=None` = sem teto; sem checagem de orçamento quando não há teto. `--max-tokens` explícito abaixo de 1.000 continua recusado (422), sem máximo.
- Migração `0087_agent_usage_cached_tokens` (down_revision `0086_pulse_muse_experience`): `conversation_agent_usage.cached_input_tokens` (Integer, nullable, default 0), idempotente, `batch_alter_table`, `downgrade()` testado em SQLite.
- `record_usage` acumula `cached_input_tokens`; a origem é `StreamUsage.cached_input_tokens`/`cache_read_input_tokens` nos dois caminhos (`native_turn.py`, loop clássico de `runtime.py`) via `TurnSession.record_usage`.
- `StoreGoalEvidence.usage_total`: `input - cached` por agente, nunca negativo.
- Testes: `test_migration_0087_agent_usage_cached_tokens.py`, `test_goal_usage_without_cache.py`, ajustes em `test_settings.py`, `test_keys_pipelines.py`, `test_goal_controller.py`, e os dois testes que fixam o head (`test_migration_chain_013.py`, `test_w3_schema.py`).
