claude-5 reported:

# Red Team, rodada 3: Orin PC (Observador)

**Veredito: APPROVED.** N1 a N5 estão resolvidos. A rodada 2 não trouxe regressão MÉDIO funcional nem falha de segurança MÉDIO ou acima. Ficaram só BAIXOs, que não bloqueiam.

**Limites da revisão.** Fiz só leitura e busca. Não rodei pytest, vitest nem o `provision.sh` em dash real. A análise do shell é estática.

## (a) Itens da rodada 2

| # | Status | Evidência |
|---|---|---|
| **N1** Memória não contaminada em conversa vinculada | RESOLVIDO | `taint.py:43-49` inclui os 6 `orin_pc_*`. `chat.py:1359-1394` faz `has_external_tool_calls` devolver `True` quando a conversa tem `orin_pc_linked`. Isso vale também para o lote (`chat.py:2864`) e para a rota manual (`memory_consolidation_routes.py:225-235`). `session.py:8926` soma `_resolve_orin_pc_linked()`. `consolidation.py:1007` aceita `orin_pc_linked`. O `_RuntimeStore` do worker repassa a chamada ao store real (`workers/chat.py:363-365`). Teste em `tests/unit/memory/test_batch_consolidation_taint.py`. Conversas não vinculadas não mudam de comportamento. |
| **N2** Frontend rejeita `unavailable_reason` novo | RESOLVIDO | `orinPc.ts:18-27` lista os 6 valores. `orinPc.ts:206-213` trata valor desconhecido ou não string como `wsl_unavailable`. A UI cobre os dois casos novos (`OrinPcPage.tsx:803-833`). Testes em `orinPc.test.ts:102-122`. |
| **N3** Watchdog com falso positivo e processos órfãos | RESOLVIDO (resíduos em B-R3-2) | Heartbeat em `provision.sh:50-62`, desligado por `cleanup` (`:16-28`). O Python renova `last_activity` com o heartbeat sem emitir progresso (`provisioner.py:928-933`). `_terminate_best_effort` roda em todo caminho de cancelamento ou timeout (`:752,762,892,904,912,952,964,973`). |
| **N4** Worker antigo sobrescreve o estado | RESOLVIDO (resíduo em B-R3-4) | `install()` recusa com `install_cancelling` enquanto a thread está viva, nas duas checagens (`manager.py:423-428,450-455`). A guarda `_install_cancel_event is cancel_event` está em `:502,943,1002,1012,1024` e no `_on_progress` (`:979-984`). O `wsl --install` agora roda via `spawn` e é cancelável (`provisioner.py:704-801`). |
| **N5** Marcador tranca o PC sem saída pela UI | RESOLVIDO (resíduo em B-R3-3) | `get_owner_id` só gera id novo em `FileNotFoundError` (`provisioner.py:293-302`). `read_owner_id` propaga o erro de WSL (`:316-329`). `verify_ownership` adota quando existe `PROVISION_VERSION` e responde `distro_unrecognized` ou `distro_not_owned` nos outros casos (`:391-428`). O primeiro `write_owner_id` tem 60 s e 3 tentativas (`:513-517`). A adoção roda em install, start e uninstall (`manager.py:441,574,796`). A UI tem a remoção com confirmação digitada (`OrinPcPage.tsx:442-466,969-1014`). |
| **B1** `taskkill` via `shutil.which` | RESOLVIDO | Caminho fixo em `%SystemRoot%\System32` (`provisioner.py:82-87`). |
| **B2** `close()` síncrono dos pipes | RESOLVIDO | `_kill_process_tree` não fecha mais os pipes (`provisioner.py:90-118`). |
| **B3** Construtor sobrescreve `state.json` | RESOLVIDO | Só grava quando o estado observado diverge do salvo (`manager.py:205-230`). |
| **B4** Electron sem limpeza no `will-quit` | RESOLVIDO | `main.cjs:204-213`. |
| **B5** Itens antigos ainda abertos | NÃO RESOLVIDO (aceitável) | GPG da Microsoft sem fingerprint (`provision.sh:97-102`). `reprovision()` continua sem uso (`provisioner.py:545`). O WS continua fora de `test_profile_isolation.py`. |
| **B6** UI sem `needs_restart` e sem códigos novos | RESOLVIDO | Banner com o botão "Reiniciar o PC" em `OrinPcPage.tsx:1262-1284`. Os 10 códigos estão em `orinPcErrors.ts:18-42` e no i18n en e pt-BR (12 ocorrências em cada). |
| **B7** Host fora de loopback no CSRF | RESOLVIDO | `orin_pc_routes.py:43,82-91`. |
| **B8** `candidates[0]` com várias abas visíveis | RESOLVIDO | Devolve `None` no empate (`orin-pc-agent:1214-1218`). |

## (b) Achados novos

### CRÍTICO / ALTO / MÉDIO
Nenhum.

### BAIXO

**B-R3-1. O `trap` de INT/TERM não encerra o script** (`provision.sh:28`).
- **Efeito:** em sh POSIX, depois de rodar `cleanup` o script continua executando, agora sem heartbeat. Na prática o kill vem por `taskkill` mais `wsl --terminate`, então o caso é raro.
- **Correção:** `trap cleanup EXIT`, `trap 'exit 143' TERM` e `trap 'exit 130' INT`.
- **Verificado sem problema no resto do heartbeat:**
  - Com `set -eu`, as falhas dentro do loop estão protegidas por `|| break`.
  - O `sleep` filho manda a saída para `/dev/null` e não segura o pipe.
  - O EXIT trap mata e espera o subshell antes do EOF.
  - Não achei processo órfão segurando o stdout nos caminhos normais. A exceção é o `sh` principal morrer por SIGKILL; nesse caso só o limite total de 45 min encerra a instalação.

**B-R3-2. O heartbeat comprova que o shell está vivo, não que a instalação progride.**
- **Efeito:** um travamento real fica 45 min sem ser detectado. Exemplos: o `curl` sem `--max-time` (`provision.sh:98`), ou o `code --install-extension`.
- **Resíduo da r2 ainda aberto:** em rede lenta, o limite de 45 min (`provisioner.py:44`) ainda pode matar uma instalação saudável. É recuperável, porque a nova tentativa reaproveita o cache do apt e o marcador.
- **Correção:**
  - No `curl`, usar `--connect-timeout 30 --max-time 300`. No apt, usar `-o Acquire::http::Timeout=60`.
  - Opcionalmente, medir inatividade pelo crescimento do `/var/log/orin-pc-provision.log` em vez do heartbeat.

**B-R3-3. Falha de leitura é tratada como "sem marcador"** (`provisioner.py:326-327,662-663`).
- **Efeito:** quando a distro não consegue subir e o `wsl.exe` devolve código diferente de zero (não timeout), `read_owner_id` e `read_installed_provision_version` devolvem `None`.
  - Uma distro com marcador de outra instalação vira `distro_unrecognized`, e a UI oferece removê-la.
  - Isso contraria o contrato 2 ("Marcador diferente ... sem ação na UI").
  - O diagnóstico mostrado ao usuário também fica errado.
  - O dano depende de confirmação digitada e de duas instalações do Orin no mesmo usuário do Windows, por isso fica em BAIXO.
- **Correção:** ler com `sh -c '[ -f F ] || exit 3; cat F'`. Tratar só o código 3 como ausente; qualquer outro código levanta `wsl_exec_failed`.

**B-R3-4. Worker cancelado ainda pode sobrescrever estado vindo de start ou uninstall** (`manager.py:1001-1006`).
- **Problema:** só `install()` checa se a thread antiga ainda está viva.
- **Sequência:**
  1. O cancelamento deixa o estado em `ERROR`, com o worker ainda dentro de `write_owner_id` ou `set_password`.
  2. O usuário faz uninstall, e o estado vira `NOT_INSTALLED`. Ou faz start pela API, e o estado vira `RUNNING`.
  3. O worker termina, passa na guarda (o evento continua o mesmo) e grava `ERROR install_cancelled` por cima.
- **Efeito:** é recuperável, mas pode deixar `ERROR` com o desktop ligado.
- **Correção:** `start`, `restart` e `uninstall` também respondem `409 install_cancelling` enquanto `_install_thread.is_alive()`.

**B-R3-5. As tentativas de `write_owner_id` ignoram o `cancel_event`** (`provisioner.py:343-389`).
- **Efeito:** o estado `install_cancelling` pode durar cerca de 3 min (60 s × 3 tentativas).
- **Correção:** passar o `cancel_event` e checá-lo entre as tentativas.

**B-R3-6. Fail-open na consolidação em lote** (`chat.py:2863-2866`).
- **Problema:** se `has_external_tool_calls` levantar exceção, `ext_taint = False`.
- **Efeito:** o dano é limitado, porque a falha vem do banco e o histórico provavelmente também falharia.
- **Correção:** usar fail-closed (`True`).

**Riscos avaliados e aceitos:**
- **Adoção sem marcador.** Só o próprio Orin grava `/opt/orin-pc/PROVISION_VERSION` (como root, depois da senha). Uma distro de terceiro chamada `orin-pc` com esse arquivo exigiria alguém que já executa código como o usuário. Na adoção:
  - O `start` restaura o `wsl.conf` por sha256 antes do agente.
  - A saída do agente continua tratada como dado não confiável.
  - O uninstall continua exigindo confirmação digitada.
  - O único efeito colateral é a "posse" alternar entre duas instalações do Orin anteriores ao marcador. Risco real baixo.
- **`remove_unrecognized`.** O backend exige `confirm == "orin-pc"`. A flag só dispensa o caso "sem marcador e sem `PROVISION_VERSION`". Marcador diferente continua `distro_not_owned`, salvo a exceção B-R3-3.

## (c) Verificado e correto

- **CSRF com Host de loopback** (`orin_pc_routes.py:63-147`):
  - O Electron carrega `http://127.0.0.1` (`main.cjs:748`).
  - O Vite roda em `127.0.0.1:4173`, com proxy sem `changeOrigin` (`vite.config.ts:25-28`), então Host e Origin coincidem.
  - `[::1]` resolve para `::1`.
  - O acesso remoto já é recusado antes, por `is_remote_boundary` (`:244`).
  - Nada quebra no dev nem no Electron.
- **WS com ticket:** rejeições antes do `accept` (`:406-454`). Ticket `ws.orin_pc` de uso único, só nas credenciais `loopback-local` e `loopback-cli` (`security.py:191-205`). A emissão recusa a borda remota (`auth_routes.py:421`). Sem mudança.
- **Lista de negação do agente:** sem mudança (`orin-pc-agent:232-284`). Usa `realpath`, nega `/proc`, `/sys` e `/dev`, e nega pastas ocultas do `$HOME`, com allowlist mínima.
- **Taint forçado em conversa vinculada:** o mesmo resolvedor governa injeção, ferramentas, taint e memória (`session.py:7279,5190,9254,8273,8926`). Não há caminho fail-open que deixe entrar dado do PC sem taint.
- **Isolamento do `wsl.conf`:** `automount` e `interop` desligados, sem GUI e sem GPU (`assets/wsl.conf`). O sha256 é checado em todo start (`manager.py:582`).
- **Cancelamento do `wsl --install`:** `_active_proc` é rastreado e o `cancel_event` é checado a cada 0,2 s, com `taskkill /T` mais `--terminate`. O `finally` limpa só o próprio processo.
- **Parse tolerante no frontend:** nenhum valor desconhecido de `unavailable_reason` derruba mais o parse, e o `needs_restart` não booleano vira `false`.

VEREDICT: APPROVED