# Orin PC — Rodada de correções 1 (resposta ao Red Team r1)

Revisão: `docs/plans/orin-pc/redteam-r1.md` (veredito CHANGES_REQUIRED). Contrato: `docs/plans/2026-12-10-orin-pc-contrato.md`.
Três frentes com arquivos disjuntos. Ninguém edita arquivo de outra frente; mudança de contrato entre frentes está descrita aqui.

## Contratos novos entre frentes

1. **WS `/v1/orin-pc/screen` (A1)**: depois de autenticar o ticket, o backend faz `accept()` e só então `close(code, reason)` quando recusa por estado (4404 não instalado, 4409 desligado/relay indisponível, 4429 visualizadores demais), para o navegador receber o código. Falhas de autenticação/origem/borda remota (4401/4403) continuam recusadas antes do `accept` (nada é revelado a quem não se autenticou). O frontend trata `1006` antes de conectar consultando `GET /v1/orin-pc` e mapeando o estado (não instalado, desligado, visualizadores) e, se o estado for `running`, trata como falha de autenticação depois de 3 tentativas seguidas (mostra "tentar de novo" em vez de reconectar para sempre).
2. **Rede espelhada (M7)**: `POST /v1/orin-pc/start` e `restart` respondem `409 {"error":{"code":"networking_mirrored", ...}}` quando `wsl.networking_mode == "mirrored"`, a não ser que `settings.allow_mirrored_networking == true`. Novo campo em `PcSettings` e no `PATCH /v1/orin-pc/settings`: `allow_mirrored_networking: bool` (padrão `false`). A UI mostra o aviso com o risco e um botão "Ligar mesmo assim" que faz o PATCH e depois o start.
3. **CSRF nas rotas mutáveis (M9)**: todas as rotas `POST`/`PATCH` de `/v1/orin-pc/*` (incluindo `/v1/orin-pc/conversations`) exigem o cabeçalho `X-Orin-Request: 1` **e**, quando presentes, `Origin` igual ao host e `Sec-Fetch-Site` em `{same-origin, none}`. Sem isso: `403 {"error":{"code":"csrf_required"}}`. O frontend envia `X-Orin-Request: 1` em todas essas chamadas.
4. **Atalho global do Electron (M1)**: o preload expõe `window.orinDesktop.setPcKeyboardCapture(active: boolean)`; o `PcScreen` chama `true` no `focus` do contêiner e `false` no `blur`/unmount; o main desregistra os `globalShortcut` enquanto houver alguma janela com captura ativa e registra de novo ao soltar. A janela independente faz o mesmo.

## Frente B — backend do PC (Linux, manager, rotas)

Arquivos: `src/agentos/orin_pc/**` (exceto `capture.py`), `src/agentos/api/orin_pc_routes.py`, `src/agentos/api/auth_routes.py`, `src/agentos/api/security.py`, `tests/unit/orin_pc/**` (exceto `test_capture.py`, `test_tools_and_session.py`, `test_conversation_routes_and_send.py`), `tests/unit/api/test_orin_pc_routes.py`.

- A1 (backend): itens do contrato 1.
- A3 (parte Linux): `orin-pc-agent` nega também todo caminho com componente oculto (que começa com `.`) dentro de `$HOME`, salvo uma allowlist curta de arquivos de projeto (`.gitignore`, `.env.example`, `.editorconfig`, `.prettierrc*`, `.eslintrc*`, `.vscode/` de projetos fora de `~/.config`), e nega `~/.orin-pc/term` (logs brutos; o terminal chega pelo `terminal_tail`). Lista final documentada no contrato §3.
- M2: watchdog no provisionamento: prazo total 45 min e inatividade de 10 min sem linha nova no stdout; ao estourar, mata a árvore do `wsl.exe` e vai para `error` com `install_timeout`. Nova ação `POST /v1/orin-pc/install/cancel` (INSTANCE, classificar no teste de isolamento) que mata o processo e vai para `error` com `install_cancelled`. `shutdown()` cancela a instalação em andamento.
- M3: `_op_lock` (não reentrante) em `start`/`stop`/`restart`/`uninstall`/`install`/`_maybe_reattach`, com checagem e transição na mesma aquisição; `uninstall` recusa `STARTING`/`STOPPING` e passa por `UNINSTALLING` (novo estado, aparece no status; UI já trata estados transitórios genéricos — a Frente F mapeia o rótulo).
- M4: `browser_page` escolhe a aba visível com foco (via `Runtime.evaluate` de `document.visibilityState`/`document.hasFocus()` em cada alvo `page`; empate: a que casa com o título da janela ativa do Chromium); nunca a primeira da lista por padrão.
- M7: contrato 2 (backend).
- M8: o `__init__` do manager grava o estado observado (não confia no `state.json` antigo); `OrinPcClient.is_running()` exige `state.json` `running` **e** a distro em `Running` no `wsl -l -v` (sem iniciá-la); `OrinPcClient.call` recusa com `not_running` se a distro não estiver `Running` (nunca sobe a distro por efeito colateral); no reattach, `wsl.conf` divergente é restaurado sem `terminate` (aplica na próxima partida) e o status mostra `needs_restart: true`.
- M9: contrato 3 (backend), helper único em `orin_pc_routes.py` e exportado para a Frente C usar nas rotas de conversa.
- Baixos: marcador de propriedade (`/etc/orin-pc/owner` com o id da instalação gravado no provisionamento; `uninstall` e o reaproveitamento na instalação só aceitam distro com marcador igual, senão `409 distro_not_owned`); `PROVISION_VERSION` gravado só depois da senha (ordem: senha → versão → terminate); `.vsix` em diretório `mktemp -d` de root; `provision.sh` executado a partir do staging com stdin `/dev/null`; ticket `ws.orin_pc` não é emitido na borda remota; erros de WSL que não sejam "ausente" mapeados com o código certo (timeout ≠ desatualizado); `stderr=PIPE` nunca lido trocado por `DEVNULL` ou thread que drena (risco de travar o processo com o pipe cheio); cache de 2 s no `status()` para as consultas ao `wsl.exe`; logs de terminal com rotação (manter os 20 mais recentes, 2 MB cada).

## Frente C — agente e conversas

Arquivos: `src/agentos/agentic/**`, `src/agentos/orin_pc/capture.py`, `src/agentos/api/orin_pc_conversation_routes.py`, `src/agentos/api/gateway.py`, `src/agentos/conversations/**`, `tests/unit/orin_pc/test_capture.py`, `tests/unit/orin_pc/test_tools_and_session.py`, `tests/unit/orin_pc/test_conversation_routes_and_send.py`, outros testes em `tests/unit/agentic/**` se precisar.

- A3 (parte agente): em conversa vinculada ao Orin PC, o toolset nasce com `initial_turn_tainted=True` e `taint_policy="enforce"` (o contexto da tela é dado não confiável em todo turno), tanto no agente principal quanto em subagentes; as saídas das ferramentas `Pc*` marcam `untrusted_external=True`. Efeito: rede (`fetch_url`, `web_search`), shell, edição e MCP pedem confirmação humana nesse tipo de conversa (com `dontAsk`, são negados). Teste cobrindo os dois pontos.
- M5: o contexto da tela vai como bloco de dado não confiável no mesmo formato de `render_memory_data_reminder` (sem a tag externa de `system-reminder`), mantendo a escapada de `<orin_pc_context>`.
- M6: `.orin/orin-pc-queue/` passa por `ensure_orin_excluded`; o arquivo de contexto de um item de fila cancelado/descartado é apagado; screenshots `orin-pc-tela-*.jpg` em `.orin/uploads` com mais de 7 dias são apagadas a cada nova gravação; `redact_text` aplicado ao bloco de contexto antes de persistir em `conversation_messages.orin_pc_context` e no arquivo da fila.
- M9 (conversas): as rotas `POST /v1/orin-pc/conversations` usam o helper de CSRF da Frente B (importar de `orin_pc_routes`; se ainda não existir quando começar, implementar a mesma regra localmente e trocar pelo import no fim).

## Frente F — frontend e Electron

Arquivos: `frontend/**`, `desktop/**`.

- A1 (frontend): contrato 1.
- A2: `isInsideKeyboardCaptureSurface` exportado de um módulo pequeno (ex.: `frontend/src/features/keybindings/keyboardCapture.ts`) e usado no início de **todo** listener global de teclado (captura ou bolha) fora do engine: `CodePermissionDock`, `CommandPicker`, `FileMentionPicker`, `PulseStudioDrawer`, `CustomSelect`, `PreferencesModal` e qualquer outro `window/document.addEventListener('keydown'...)` encontrado por busca. Teste: com foco dentro da tela do PC e um pedido de permissão aberto, `1`/`Enter`/`Esc` não decidem a permissão.
- M1: contrato 4 (preload, main, `PcScreen`, testes do desktop).
- M7 (UI): contrato 2.
- M9 (UI): contrato 3.
- Estado `uninstalling` com rótulo; mensagens de erro do backend exibidas na língua da interface quando houver tradução do código (mapa por `error.code`).
