# Base dos gates: Temas personalizados

- **Commit:** `1297db7b` (1.5.6), sem nenhuma mudança de código
- **Data:** 2026-12-22
- **Máquina:** Windows 11, 32 GB, com CPU em 100% por outros trabalhos durante a medição

| Gate | Resultado na base |
|---|---|
| `npm run typecheck` | passou |
| `npm run lint` | passou |
| `npx vitest run` | 2.133 passaram, 4 falharam; os 4 arquivos, repetidos isolados com 2 workers, passaram (18 de 18) |
| `npm run build` | passou |
| `desktop`: `node --check` e `npm test` | passou (52 de 52) |
| `npm run test:visual` | **67 falharam** |
| `pytest tests/unit` | 11.243 passaram, 7 falharam; repetidas isoladas, 3 passaram e **4 continuam falhando** |
| `test_profile_isolation.py` | passou (5 de 5) |
| `check_ruff_baseline.py` | passou (1.554, limite 1.569) |
| `alembic heads` | `0091_cli_provider_accounts`, head único |

## Vitest: falhas por sobrecarga

`QueuedMessagesLifecycle`, `SceneAgentModal`, `activeSessionSync` e `design-guard` falharam por tempo com as suítes de backend e frontend rodando juntas. Nas próximas ondas, os gates rodam um por vez.

## Pytest: falhas da base que se repetem

Estas 4 falham isoladas no commit original e não contam como regressão:

| Teste | Erro |
|---|---|
| `launcher/test_server_cli_commands.py::test_server_init_status_doctor_and_backup_roundtrip` | o `doctor` acusa `LOCALHOST_TRUST_ENABLED` ligado |
| `provider_catalog/test_effort_levels_exposed.py::test_provider_catalog_exposes_supported_efforts_and_default_effort` | `KeyError: 'gemini-4-argon-high'` |
| `providers/test_cli_registry.py::test_passo1_final_review_fixes` | `KeyError: 'gemini-4-argon-high'` |
| `providers/claude_cli/test_native_loop.py::test_end_reason_for_idle_timeout_stdout_eof_and_error_result` | saída vazia em vez de `NON_JSON_BEFORE_IDLE` |

A causa não foi investigada; nenhuma envolve temas.

## `test:visual` não serve como gate

Os snapshots do repositório estão vencidos em relação ao próprio commit-base. Entre as mensagens de falha há 42 de `toHaveScreenshot` (imagem diferente), 19 de elemento não encontrado e 6 de conexão recusada pelo servidor de desenvolvimento.

A prova de que a onda 1 não muda o visual é o comparador de estilo computado (`frontend/scripts/css-equivalence.mjs`). Os snapshots do repositório não foram regravados.
