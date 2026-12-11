# Orin PC — Rodada de correções 2 (resposta ao Red Team r2)

Revisão: `docs/plans/orin-pc/redteam-r2.md` (CHANGES_REQUIRED: N1 a N5 MÉDIO, B1 a B8 BAIXO). Contrato: `docs/plans/2026-12-10-orin-pc-contrato.md`.
Três frentes com arquivos disjuntos. Quem precisar mudar arquivo de outra frente avisa no relatório em vez de editar.

## Contratos entre frentes (fixos nesta rodada)

1. **`unavailable_reason`** (N2): o backend pode devolver `server_mode`, `not_windows`, `wsl_missing`, `wsl_outdated`, `wsl_timeout`, `wsl_unavailable`. O frontend aceita esses 6 e trata qualquer valor desconhecido como `wsl_unavailable` (nunca derruba o parse).
2. **Distro sem marcador** (N5):
   - Sem `/etc/orin-pc/owner` e com `/opt/orin-pc/PROVISION_VERSION`: o backend adota (grava o marcador) em `install`, `start` e `uninstall`.
   - Sem marcador e sem `PROVISION_VERSION`: `install` e `uninstall` respondem `409 distro_unrecognized`. `POST /v1/orin-pc/uninstall` aceita `{"confirm": "orin-pc", "remove_unrecognized": true}` para remover essa distro; a UI mostra a ação "Remover distro não reconhecida" com aviso e confirmação digitada.
   - Marcador diferente: continua `409 distro_not_owned`, sem ação na UI além da mensagem.
3. **Cancelamento** (N4): enquanto o worker de instalação anterior ainda está vivo, `POST /v1/orin-pc/install` responde `409 install_cancelling`. A UI mostra a mensagem traduzida e tenta de novo pelo polling normal.
4. **`needs_restart`** (B6): já existe em `GET /v1/orin-pc`. A UI mostra um aviso com botão "Reiniciar o PC" quando verdadeiro.
5. Códigos de erro novos que a UI precisa traduzir: `wsl_timeout`, `wsl_unavailable`, `wsl_exec_failed`, `owner_marker_failed`, `provision_version_failed`, `x11_dir_failed`, `wsl_conf_restore_failed`, `install_cancelling`, `distro_unrecognized`, `distro_not_owned`.

## Frente B (backend): N3, N4, N5, B1, B2, B3, B7, B8
Arquivos: `src/agentos/orin_pc/**` (inclusive assets), `src/agentos/api/orin_pc_routes.py`, testes em `tests/unit/orin_pc/test_{manager,provisioner,client,wsl,settings,agent_*}.py`, `tests/unit/api/test_orin_pc_routes.py`.

## Frente C (agente e memória): N1
Arquivos: `src/agentos/permissions/taint.py`, `src/agentos/agentic/session.py`, `src/agentos/memory/**` se necessário, testes em `tests/unit/permissions/`, `tests/unit/memory/`, `tests/unit/orin_pc/test_tools_and_session.py`.

## Frente F (frontend e Electron): N2, B4, B6, UI dos contratos 2 a 5
Arquivos: `frontend/**`, `desktop/**`.
