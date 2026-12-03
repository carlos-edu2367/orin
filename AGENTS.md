# Orin — Instruções para Agentes de Engenharia

## Visão geral
- Workspace local-first: backend Python 3.13 (`src/agentos/`), frontend React/TypeScript (`frontend/`), host Electron (`desktop/`), empacotamento PyInstaller (`packaging/`).
- Sempre trabalhe na worktree ativa; nunca misture commits entre ramos nem rode `git push --force` ou `git rebase` destrutivo.

## Comandos de validação
- Backend (unit): `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider`
- Isolamento de perfil: `.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py -q -p no:cacheprovider`
- Lint Python (baseline): `.venv/Scripts/python.exe scripts/check_ruff_baseline.py`
- Frontend: `cd frontend && npm run typecheck && npm run lint && npx vitest run`
- Desktop Electron: `node --check desktop/electron/main.cjs && cd desktop && npm test`
- Alembic linear head: `.venv/Scripts/python.exe -m alembic heads`

## Invariantes obrigatórios
- **Migrações Alembic**: cadeia linear estrita (1 único head), idempotentes e compatíveis com SQLite (`render_as_batch=True` quando alterar tabela existente), com `downgrade()` testado.
- **Classificação de rotas**: toda rota nova em `gateway.py` ou routers registrados deve ser classificada em `tests/integration/api/test_profile_isolation.py` (`OWNED`, `LISTING`, `SCOPED`, `CREATE`, `INSTANCE`, `AUTH` ou `ADMIN`).
- **Segurança & permissões**: segredos criptografados via `ProviderSecretCipher` (nunca em plaintext); ferramentas destrutivas/sensíveis via `PermissionEngine` e `ToolPermissionBroker`; zero `shell=True` ou interpolação de JS/SQL.
- **Empacotamento & release**: versões alinhadas em `pyproject.toml`, `src/agentos/version.py`, `frontend/package.json` e `desktop/package.json`; `packaging/orin.spec` coberto por `tests/test_packaging_hidden_imports.py`; actions em `release.yml` pinadas por SHA de 40 caracteres.
- **Frontend**: respeitar `design-guard.test.ts` (tokens CSS, zero hex/cores Tailwind soltas ou emojis); manter `WorkspaceShell` como layout pai único.
