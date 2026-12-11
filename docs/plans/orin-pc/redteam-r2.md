claude-4 reported:

# Revisão Red Team, rodada 2: Orin PC (Observador)

**Veredito: CHANGES_REQUIRED.** Os 3 ALTO e os 9 MÉDIO da rodada 1 estão resolvidos, exceto M2, que está parcial. Mas as correções introduziram 1 MÉDIO de segurança aberto (N1) e 3 regressões funcionais MÉDIO (N2, N3, N4). Não há CRÍTICO nem ALTO novo.

**Limites da revisão.** Só tive ferramentas de leitura e busca. Não rodei `git status`, `git diff` nem pytest. Tudo abaixo vem de leitura estática do código atual, com arquivo:linha. Um aviso do ambiente informou 48 testes passando numa repetição do teste do M2, mas eu não os executei.

## (a) Achados da rodada 1

| # | Status | Evidência |
|---|---|---|
| **A1** WS 4404/4409/4429 e loop de reconexão | RESOLVIDO | `orin_pc_routes.py:433-453` faz `accept()` depois da autenticação e só então `close(code)`. 4401/4403 continuam antes do `accept` (`:383-431`). `PcScreen.tsx:412` trata 1006 antes de conectar consultando `GET /v1/orin-pc` (`:292-324`). Depois de `PC_SCREEN_MAX_PRECONNECT_RUNNING_FAILURES` falhas vira "unauthorized" com botão de retry (`:483-488`). O `defaultRfbFactory` registra o `close` antes do `new RFB`, então `lastCloseCode` chega antes do evento `disconnect` do noVNC. |
| **A2** Teclas do PC acionam o dock de permissão | RESOLVIDO | `keyboardCapture.ts:7-20`. Contei 31 arquivos de produção com `keydown`/`keyup`, e todos chamam `isKeyboardCaptureEvent`, inclusive os de dois listeners (`LiveVoiceStage`, `useBtwSession`, `WorkspaceNavigation`) e o `liveAudio.ts:331`. Nenhum listener ficou de fora. `CodePermissionDock.tsx:266` faz `return` logo no início. |
| **A3** Injeção de prompt, leitura ampla e rede | RESOLVIDO, com a ressalva N1 | Taint forçado: `session.py:7279-7289` (enforce sempre que vinculado), `:5190-5203` (subagentes), `:7399` (`schedule_full_autonomy` desligado se tainted), `:9249-9262`. O único ponto de construção de `AgentToolset` é `session._toolset` (`:7295`), então não há caminho que escape. `engine.py:433-466` transforma rede, shell, edição e MCP em `ask` com `requires_human`, ou `deny` em `dontAsk`. A lista de negação do agente é `orin-pc-agent:232-284` (detalhes abaixo). |
| **M1** `Ctrl+Shift+L` global | RESOLVIDO | `pc_keyboard_capture.cjs` (contagem por webContents), `main.cjs:331-338` (IPC protegido por `fromApp`), `:176-186` e `:64-70` (release no `blur` e no `closed`), `PcScreen.tsx:204-224,447-462` (captura no foco, solta no blur e no unmount). Sobra um BAIXO (B4). |
| **M2** Instalação trava e não cancela | PARCIAL | Existem watchdog de 45 min e 10 min de inatividade (`provisioner.py:673-705`), `cancel()` e a rota `POST /v1/orin-pc/install/cancel`. Faltam: heartbeat no `provision.sh` (N3), `wsl --terminate` depois do kill (N3), e a fase `wsl --install` não é cancelável (N4). |
| **M3** Corridas de estado | RESOLVIDO para start/stop/restart/uninstall | `_op_lock` não bloqueante (`manager.py:357-370`), checagem e transição na mesma aquisição, estado `UNINSTALLING` (`:723-812`), `restart` com mirrored checado antes do stop (`:662-676`). Sem deadlock: `_acquire_op_lock_or_raise` nunca bloqueia, `cancel_install` não pega `_op_lock`, e nenhum caminho pega `_op_lock` segurando `_lock`. A instalação ainda tem o problema N4. |
| **M4** Aba ativa do browser | RESOLVIDO | `orin-pc-agent:1196-1228,1253-1305,1322-1380`: escolhe a aba visível e com foco, desempata pelo título da janela, e nunca pega a primeira por padrão. Sobra um BAIXO (B8). |
| **M5** Contexto como `<system-reminder>` | RESOLVIDO | `reminders.py:128-143,146-159` usa `<untrusted_data source="orin_pc">` sem a tag externa. O escape cobre `[\s/]*untrusted\s*[-_]\s*data\b[^>]*>` sem diferenciar maiúsculas, e `system-reminder` também é neutralizado. Não achei bypass: a moldura é anexada depois do escape, e uma tag sem `>` não fecha nada. Também há escape em `capture.py:37-55`. |
| **M6** Retenção do contexto | RESOLVIDO | `capture.py:322-331` (redação antes de gravar), `:334-358` (`ensure_orin_excluded`), `:361-378` e `:381-413` (limpeza de fila e de screenshots de mais de 7 dias). `delete_queued_context` é chamado em `gateway.py:2335`, `runtime.py:770`, `native_turn.py:1626` e `session.py:4297`. `chat.py:1786-1789` redige no banco. A retenção no banco fica atrelada à vida da conversa. |
| **M7** Rede `mirrored` | RESOLVIDO | `manager.py:372-384`, chamado em `start` (`:524`) e `restart` (`:667`). Há o campo `allow_mirrored_networking` em `models.py:116` e no PATCH (`orin_pc_routes.py:147`). A UI trata `networking_mirrored` (`OrinPcPage.tsx:292,323`). |
| **M8** `wsl.conf` e estado obsoleto | RESOLVIDO | `manager.py:205-213` grava o estado observado no `__init__`. `client.py:60-73,84-95` só considera `running` se `state.json` diz `running` e o `wsl -l -v` mostra `Running`, e `call` nunca sobe a distro. `manager.py:550,570` e `provisioner.py:501-541` restauram no reattach sem `terminate` e marcam `needs_restart`. A UI não mostra `needs_restart` (B6). |
| **M9** CSRF | RESOLVIDO | `require_orin_pc_csrf` (`orin_pc_routes.py:59-128`) exige o cabeçalho, `Sec-Fetch-Site` em {same-origin, none} e `Origin` igual ao Host. É usado em `_authorize_local` e em `orin_pc_conversation_routes.py:181`. O frontend manda o cabeçalho em todas as mutações (`orinPc.ts:34-35`, linhas `390-502`). O proxy do Vite (`vite.config.ts:27-28`) não reescreve o Host, então não quebra o dev. Sobra um BAIXO (B7). |

### BAIXOS da rodada 1

| Item | Status |
|---|---|
| Extensão do VS Code | PARCIAL. `deactivate` apaga o estado (`extension.js:135-148`), mas `VSCODE_MAX_AGE_SECONDS = 600` (`orin-pc-agent:37`) ainda faz o contexto sumir com o editor aberto e parado. |
| Rotação do log de terminal | RESOLVIDO. `terminal-log.sh:37-59` rotaciona e `~/.orin-pc/term` está negado. Só rotaciona ao abrir um novo shell. |
| `.vsix` previsível | RESOLVIDO. `provision.sh:199-210` usa `mktemp -d`. |
| GPG da Microsoft sem fingerprint | NÃO RESOLVIDO (`provision.sh:66-72`). |
| `sh -s` herdando stdin | RESOLVIDO. `provisioner.py:626-631` executa do staging com `DEVNULL`. |
| `PROVISION_VERSION` antes da senha e duplicado | RESOLVIDO. A ordem agora é senha → versão → terminate (`provisioner.py:437-448`), e o `provision.sh` não grava mais a versão. |
| `reprovision()` órfão e banner sem ação | NÃO RESOLVIDO. Aceitável como BAIXO. |
| `uninstall` sem marcador | RESOLVIDO (`manager.py:760-763`), mas veja N5. |
| WS fora da classificação de isolamento | NÃO RESOLVIDO. `test_profile_isolation.py` ainda só itera `APIRoute`. As rotas HTTP novas, incluindo `/install/cancel`, estão classificadas (`:256-265`). |
| Ticket `ws.orin_pc` na borda remota | RESOLVIDO na emissão (`auth_routes.py:421-424`). O consumo ainda faz fallback ao atributo privado `_stream_tickets` (`security.py:192-194`). |
| Mapeamento de erro do WSL | RESOLVIDO no backend (`provisioner.py:376-383`), mas gerou N2. |
| Cache de `status()` | RESOLVIDO (TTL de 2 s, `manager.py:231-261`). |
| Ponte CDP com respostas antigas | RESOLVIDO (`orin-pc-chromium:233-235,272,315`). |
| `stderr=PIPE` nunca lido | RESOLVIDO (`DEVNULL` em `agent_client.py:209` e `manager.py:881`; thread que drena em `provisioner.py:638-650`). |
| Erros em inglês na UI | PARCIAL. Há mapa por código (`orinPcErrors.ts`) e paridade de chaves em/pt-BR (193 cada), mas faltam códigos novos (B6). |

## (b) Achados novos

### CRÍTICO / ALTO
Nenhum.

### MÉDIO

**N1 (segurança). Conversas vinculadas ao PC não marcam a memória como contaminada.**
- **Onde:** `permissions/taint.py:11-43`, `conversations/chat.py:1359-1386`, `session.py:8916-8925`, `memory/consolidation.py:478-500`.
- **Problema:** `UNTRUSTED_EXTERNAL_TOOLS` não contém `orin_pc_*`, e o contexto da tela entra como lembrete, não como chamada de ferramenta. `has_external_tool_calls` e `is_turn_tainted` devolvem `False` numa conversa de PC.
- **Efeito:** a consolidação automática de memória (`autoDreamEnabled`) trata o turno como limpo. O digest inclui conclusões do assistente e ações verificadas, influenciadas por conteúdo de página, terminal ou editor. `orin_pc_browser_page` é conteúdo web puro, e o app o tratar como confiável para memória contradiz o tratamento de `fetch_url` e `browser_*`.
- **Mitigações que limitam o dano:** `_sanitize_digest_text` e a moldura `untrusted_data` das memórias.
- **Correção:**
  - Em `session.py` perto de `:8923`, fazer `external_taint = external_taint or self._resolve_orin_pc_linked()`.
  - Opcionalmente, incluir os 6 nomes `orin_pc_*` em `UNTRUSTED_EXTERNAL_TOOLS`.
  - Adicionar teste: conversa vinculada gera digest só com mensagens de usuário.

**N2. O frontend rejeita `unavailable_reason` novos do backend.**
- **Onde:** `models.py:45-51` e `manager.py:275-292` emitem `wsl_timeout` e `wsl_unavailable`. `frontend/src/api/orinPc.ts:18-25,204-209` só aceita 4 valores e faz `throw invalidResponseError()` nos demais.
- **Efeito:** qualquer timeout de 10 s do `wsl --version`, ou falha de exec, derruba o parse de `GET /v1/orin-pc`. A UI cai em erro genérico, e a sonda do `PcScreen` também falha.
- **Origem:** regressão da correção BAIXA do `check_wsl`.
- **Correção:**
  - Incluir os 2 valores em `ORIN_PC_UNAVAILABLE_REASONS`, no `renderUnavailableCard` (`OrinPcPage.tsx:754`) e no i18n.
  - Tornar o parse tolerante: um valor desconhecido vira `wsl_unavailable`.
  - Adicionar teste de parse.

**N3. O watchdog de inatividade gera falso positivo, e o kill não derruba os processos Linux.**
- **Falso positivo:**
  - `provision.sh:43,47,53,58,62,78-79,207` manda toda a saída do apt para `$LOG_FILE`. O stdout só recebe linhas `ORIN_PC_PROGRESS` nas fronteiras de fase (`:34,42,45,49,55,61,64,70,119,145,162,216-218`).
  - `provisioner.py:693-699` mata a instalação após 10 min sem linha no stdout. Fases como o desktop XFCE (30→45) ou o `apt upgrade` passam disso em rede lenta.
  - A instalação saudável vira `install_timeout`. O limite total de 45 min tem o mesmo risco.
- **Processos órfãos:**
  - `_kill_process_tree` (`provisioner.py:77-108`) mata só a árvore Windows do `wsl.exe`. O `apt`/`dpkg` dentro da distro, que escreve em arquivo e não em pipe, provavelmente continua. Não verifiquei empiricamente.
  - Não há `wsl --terminate` em nenhum caminho de erro ou cancelamento. As únicas chamadas estão em `provisioner.py:448,473,540` e `manager.py`.
  - A nova tentativa então esbarra no lock do apt, e a mensagem vira `provision_failed`.
- **Correção:**
  - Heartbeat no `provision.sh`, por exemplo um `while sleep 30; do echo ORIN_PC_HEARTBEAT; done &` morto no `trap`. Alternativa: o Python observar o tamanho de `/var/log/orin-pc-provision.log`.
  - Chamar `self._runner.terminate(self._distro)` depois do kill, em cancelamento ou timeout.
  - Teste: um progresso que fica 11 min só com heartbeat não pode estourar o timeout.

**N4. Depois de cancelar a instalação, o worker antigo continua vivo e sobrescreve o estado.**
- **Onde:** `manager.py:453-482`, `:943-988`, `:386-451`, e `provisioner.py:413-424`.
- **Problema:** `cancel_install` espera 5 s e força `ERROR`, mas a fase `wsl --install` (`runner.run`, timeout de 900 s) não é rastreada por `_active_proc` e não é cancelável. É justamente a fase de download, a mais longa e a mais natural para cancelar.
- **Sequência:**
  1. O estado vira `ERROR` com o worker 1 ainda vivo.
  2. O usuário clica em instalar de novo. `install()` aceita (`:399-413`, `:427`) e cria o worker 2, com outro `cancel_event`.
  3. Dois `wsl --install --name orin-pc` correm em paralelo.
  4. O worker 1 termina, vê o cancelamento e executa `_run_install` `:955-969`, que grava `ERROR` e `install_cancelled` incondicionalmente, sobre o `INSTALLING` do worker 2 (`_run_install` não confere se `cancel_event` é o atual).
- **Correção:**
  - `install()` recusa nova instalação enquanto `_install_thread.is_alive()`, com o código `install_cancelling`.
  - `_run_install` só escreve estado se `self._install_cancel_event is cancel_event`.
  - Tornar `--install` cancelável: rastrear o `Popen` em vez de `run`, ou gravar um flag e abortar no retorno.

**N5. O marcador de propriedade pode trancar um PC legítimo sem saída pela UI.**
- **Onde:** `provisioner.py:272-286,288-300,327-336,408-431`, `manager.py:415-418,760-763`.
- **Casos:**
  - **Distro anterior ao marcador** (as de desenvolvimento e as do E2E do §10 do doc), ou criada sem o `write_owner_id` completar. O `status()` considera o PC instalado e `start()` funciona (não checa propriedade). Mas `uninstall` e `install` respondem `409 distro_not_owned`, sem caminho de recuperação. Só `wsl --unregister` manual resolve.
  - **`write_owner_id` falha logo após o `wsl --install`** (`:431`, timeout de 15 s no primeiro boot da distro). Fica uma distro sem marcador e a reinstalação é bloqueada.
  - **`owner_id` local perdido** (apagar `data/orin-pc`): `get_owner_id` gera um uuid novo e a distro fica órfã.
  - **`get_owner_id` (`:279-286`) trata qualquer `OSError` de leitura como "inexistente"** e sobrescreve o arquivo válido com um uuid novo, órfãndo a distro.
  - **`read_owner_id` engole `OrinPcWslError`** (`:295-296`), então um timeout de 10 s vira `distro_not_owned`.
- **Correção:**
  - Só gerar um id novo em `FileNotFoundError`.
  - `read_owner_id` deve propagar o timeout.
  - Adotar a distro quando não há marcador **e** `/opt/orin-pc/PROVISION_VERSION` existe, gravando o marcador. Recusar só quando há marcador diferente.
  - Para uma distro `orin-pc` sem marcador e sem provisionamento, oferecer uma ação explícita "remover distro não reconhecida", com confirmação.
  - Dar mais tempo e retry ao primeiro `write_owner_id`.

### BAIXO

- **B1.** `provisioner.py:82`: `taskkill` é resolvido com `shutil.which`, que no Windows pode considerar a pasta atual. Usar `%SystemRoot%\System32\taskkill.exe` direto.
- **B2.** `_kill_process_tree` fecha `proc.stdout`/`stderr` de forma síncrona na thread chamadora, que pode ser a de uma requisição em `cancel_install`. Se algum descendente segurar o pipe, o `close()` do `BufferedReader` bloqueia até a leitura da outra thread retornar. Não verifiquei na prática. Deixar o fechamento para as threads leitoras.
- **B3.** O construtor do `OrinPcManager` grava `state.json` (`manager.py:213`). O self-check do launcher (`launcher/internal.py:321`) e os testes de composição também constroem o manager, e podem sobrescrever o estado de um PC em execução.
- **B4.** O Electron não chama `pcKeyboardCapture.disable()` nem `globalShortcut.unregisterAll()` em `will-quit` (`main.cjs`).
- **B5.** `provisioner.py:81` e o fallback `shutil.which` convivem com outros itens da lista da rodada 1 ainda abertos: GPG sem fingerprint, `reprovision()` sem uso, WS fora do isolamento.
- **B6.** O frontend não exibe `needs_restart`, e o mapa de erros não traz `wsl_unavailable`, `wsl_exec_failed`, `owner_marker_failed`, `provision_version_failed`, `x11_dir_failed` nem `wsl_conf_restore_failed`.
- **B7.** `require_orin_pc_csrf` compara `Origin` com `Host`, mas não restringe o `Host` a loopback. Num DNS rebinding os dois coincidem e o cabeçalho é setado por JS do mesmo "site". É postura herdada do app, sem validação de Host no HTTP. Barato de endurecer: exigir que o hostname seja `127.0.0.1`, `localhost` ou `[::1]`.
- **B8.** `select_active_browser_target` (`orin-pc-agent:1214-1218`) devolve `candidates[0]` quando várias abas ficam visíveis (multi-janela) e o título não casa.

## O que verifiquei e está correto

- **Lista de negação do agente** (`orin-pc-agent:232-284`): usa `realpath`, então `..`, caminho relativo e symlink resolvem antes da checagem.
  - O Linux é sensível a maiúsculas, então `normcase` é neutro e não há bypass por caixa.
  - Qualquer componente oculto sob `$HOME` é negado. Exceções: `.vscode` em `idx >= 1` e 5 nomes de arquivo na allowlist.
  - `/proc`, `/sys` e `/dev` estão negados, então `/proc/self/root/...` não escapa.
  - Fora do `$HOME`, o usuário `orin` só lê o que o próprio Linux permite. `automount` e `interop` estão desligados em `wsl.conf`, então `/mnt/c` não existe.
- **`LoopbackSecurityService`** (`security.py:188-215`): só aceita `loopback-local`/`loopback-cli`, e o ticket é de uso único e de propósito fixo. A emissão recusa a borda remota. Os dois lados usam o mesmo `StreamTicketStore` (`production.py:396,405,415`).
- **Exception handler** (`orin_pc_routes.py:214-216`): `OrinPcError` só é levantado dentro do módulo `orin_pc`, e todas as rotas já capturam o erro. O handler é efetivamente inerte nas demais rotas do app.
- **Fluxo de taint:** o elo taint → engine está correto.
  - `orin_pc_*` em `READ_ONLY_TOOLS` (`engine.py:47-48`) não pula o taint: `_apply_taint_policy` só olha rede, shell, edição e MCP, e as leituras do PC passam por design.
  - `_resolve_orin_pc_linked` lê o banco e é cacheado. O mesmo resolvedor governa a injeção de contexto e o taint, então não há divergência fail-open.
  - Subagentes, `run_subagent` e filas herdam o taint. `schedule_full_autonomy` é desligado.
  - A fila injeta o contexto via `_inject_queued_orin_pc_context` (`session.py:4316-4317`).
- **`_op_lock` e deadlock:** nenhum deadlock estrutural. O risco real é o worker de instalação órfão (N4).

## (c) Veredito formal: CHANGES_REQUIRED

**Bloqueante pela regra** (MÉDIO de segurança aberto): **N1**.

**Correções que peço antes de aprovar** (regressões das próprias correções):
- **N2:** o contrato de `unavailable_reason` quebra o parse no frontend.
- **N3:** a instalação saudável pode ser morta por inatividade, sem heartbeat, e o kill deixa processos órfãos.
- **N4:** nova instalação durante o cancelamento e worker antigo sobrescrevendo o estado.
- **N5:** a distro legítima pode ficar trancada sem saída pela UI.

**Opcionais:** B1 a B8.

Para a próxima rodada, bastam testes direcionados:
- N1: digest sem conclusões do assistente em conversa vinculada.
- N2: parse com `wsl_timeout`.
- N3: heartbeat evitando timeout.
- N4: instalação durante o cancelamento é recusada, e um worker antigo não sobrescreve o estado.
- N5: adoção de distro sem marcador, com `PROVISION_VERSION` presente.