claude-7 reported:

# Revisão Red Team r4: Orin PC, modo Observador

**Veredito: CHANGES_REQUIRED.** Há um achado MÉDIO: um teste novo falha no job ubuntu do CI. O resto está correto ou é BAIXO. Revisei o código atual sem executar testes.

## 1. `_apply_taint_policy` (`src/agentos/permissions/engine.py:420-469`)

A lógica está correta. Um "ask" sem requires_human em ferramenta sensível vira ask com requires_human (layer `taint`); em dontAsk o core já nega antes (`engine.py:707`, retorno cedo em `:431`). Um "ask" que já tem requires_human passa intacto (`:433`). Regras de origem user/managed/cli continuam isentas (`:445`).

**Impacto fora do Orin PC.** `"enforce"` é aplicado em quatro casos:
- conversas vinculadas;
- `initiator_kind == "pulse"`;
- turno de não-pessoa já contaminado (`session.py:9256-9260` e `:5199-5202`);
- quem configurou `permissions.taintPolicy=enforce`. O padrão é `audit` (`settings/keys_permissions.py:11`).

**Pulse e agendamentos não sofrem regressão.**
- Todo turno de não-pessoa recebe `interactive_permissions=False` (`workers/chat.py:2896`, `:2955`, `:3114`).
- Com isso, `_non_interactive_ask()` devolve `"deny"`, a menos que o usuário tenha optado por `permissions.nonInteractiveAsk=allow` (`session.py:9031-9038`).
- Ou seja, um ask comum de Pulse já era recusado. O que muda é só o caso tainted + enforce + opt-in `allow`: antes rodava em silêncio, agora é recusado.

**O comportamento anterior era uma brecha.** O mesmo turno contaminado:
- em `full_autonomy`: allow → ask requires_human → recusado sem interação;
- em `ask_permissions`/`accept_edits`/`auto` com nonInteractiveAsk=allow: executava.

O modo mais restrito liberava o que o `full_autonomy` recusava. Também fechava um buraco que o próprio Orin PC tinha: subagentes de um turno vinculado no Chat (`session.py:5219`, não interativos e com `non_interactive_ask="allow"`) podiam rodar `run_command` em silêncio.

**Recomendação: manter global.** Restringir ao Orin PC reabriria a inversão de modos para quem usa enforce.

**BAIXO 1.1** (`engine.py:420-469`): quem configurou `enforce` globalmente e conversa no Chat comum (não interativo) passa a ter shell/rede/edição recusados sem card depois de um `fetch_url`. É o que "enforce" promete (e `tests/unit/permissions/test_taint.py:179` já espera isso), mas vale uma nota na descrição da configuração.

## 2. Turno interativo em conversa vinculada (`src/agentos/agentic/session.py:9293-9297`)

- **Broker:** existe nesse caminho. `ToolPermissionBroker` é criado em `:9226` e passado em `:9291`. O card sai por `event_emitter` (`:9206-9210`) e `request_and_wait` (`agent_tools.py:1410-1425`).
- **Não-pessoa:** não vira interativo. A condição usa `not is_non_person`, e `is_non_person = not turn_acts_for_person(...)` (`:9243`). Subagentes continuam não interativos (`:5219`): falham fechado e recusam.
- **Ninguém olhando:** o turno espera no máximo `timeout_seconds=300` e depois nega (`code_mode/permissions.py:357`, `:986-994`). Também respeita cancelamento (`:961`). É aceitável e igual ao modo Code.

**BAIXO 2.1** (`session.py:9295`): o `or` sobrescreve um `interactive_permissions=False` explícito. Isso acontece em `orin code --permission-prompts none` (`session.py:1999-2001`). Se esse turno cair numa conversa vinculada, ele espera 300 s por card em vez de recusar na hora, contra o contrato W1-R9. Sugestão: `self.turn.get("interactive_permissions") is not False and not is_non_person and linked`.

**BAIXO 2.2:** falta teste de sessão para "turno de pessoa vinculado é interativo; não-pessoa vinculado não é". O caso 2b em `tests/unit/orin_pc/test_tools_and_session.py:466` cobre só o toolset.

## 3. Guardião do "manter ligado ao fechar"

**Injeção no cmd: não vejo vetor.**
- Os argumentos são constantes, e a allowlist `^[A-Za-z0-9_./:\\-]+$` (`wsl.py:225`) barra aspas, `&|<>^%` e espaço. O teste de metacaracteres está em `tests/unit/orin_pc/test_wsl.py:172`.
- `/d` desativa o AutoRun, os caminhos de `cmd.exe`/`wsl.exe` são absolutos e não há PATH.
- `start` recebe caminho completo, então não faz busca de programa.
- Tecnicamente é `shell=False`, mas a linha é interpretada pelo cmd. É aceitável com essa allowlist, desde que fique restrito a constantes.

**Ciclo de vida: não sobra `wsl.exe` órfão.**
- stop: `--terminate` (`manager.py:688`).
- uninstall: `--unregister` (`:859`).
- shutdown com a opção desligada: terminate (`:1007-1011`).
- desligar a opção: `pkill -fx` (`:777-780`).
- Em todos os casos o `sleep` morre e o `wsl.exe` cliente sai.

| Severidade | Onde | Achado | Correção sugerida |
|---|---|---|---|
| **MÉDIO 3.1** | `wsl.py:228-230` + `tests/unit/orin_pc/test_wsl.py:166,168` | `_system32_path` usa `Path`. No job `ubuntu-latest` do backend (`.github/workflows/ci.yml:19`, roda a suíte inteira) isso gera `C:\Windows/System32/cmd.exe`, e o teste espera o final `\system32\cmd.exe`. O teste falha e o CI fica vermelho. Não há skipif nem conftest que exclua `orin_pc`. | Usar `ntpath.join`/`PureWindowsPath` em `_system32_path` (também é o mais correto, já que é só Windows), ou `skipif(os.name != "nt")`. |
| BAIXO 3.2 | `manager.py:732-736` | `update_settings` chama `_sync_keep_alive` sem `_op_lock`. Se um `stop()` concorrente entrar depois da checagem de RUNNING, o `wsl -d orin-pc --exec pgrep/sleep` religa a distro sem desktop, com o estado em STOPPED. A janela é estreita. | Pegar `_op_lock` sem bloquear, ou re-checar o estado sob lock. |
| BAIXO 3.3 | `manager.py:770-775` | A probe é assíncrona em relação ao `start` do cmd. Dois `_sync_keep_alive(True)` muito próximos podem empilhar dois `sleep`. É inofensivo, porque o `pkill -fx` mata todos. | — |
| BAIXO 3.4 | `manager.py:768,778` | Depende de `/usr/bin/pgrep`/`pkill` (procps), que não está explícito no `provision.sh:90-93`. O agente já depende de pgrep (`assets/orin-pc-agent:135`). | Incluir `procps` na lista do apt. |
| BAIXO 3.5 | `wsl.py:394` | Sem BREAKAWAY_OK, a segunda tentativa roda dentro do Job. Com KILL_ON_JOB_CLOSE, o keep-alive morre em silêncio. O código já documenta como best effort. | — |

## 4. `provision.sh` (`src/agentos/orin_pc/assets/provision.sh:16-31`)

- A sintaxe é POSIX válida.
- `exit` dentro do trap de INT/TERM dispara o trap EXIT (dash e bash), então `cleanup` roda.
- O subshell de heartbeat não herda o trap EXIT.
- Timeouts:
  - `curl --connect-timeout 30 --max-time 300` (`:108`);
  - apt via `/etc/apt/apt.conf.d/99orin-pc-timeouts` (`:76-80`), não via `-o` como foi descrito, mas com efeito equivalente.

**BAIXO 4.1:** não há trap para HUP. Se o cancelamento derrubar o cliente `wsl.exe` e o shell receber SIGHUP, o dash morre sem rodar o EXIT trap. Sugestão: `trap 'exit 129' HUP`.

**BAIXO 4.2:** o arquivo de timeouts do apt fica permanente na distro do usuário. É inofensivo, mas convém documentar.

## 5. Fail-closed em `src/agentos/conversations/chat.py:2863-2866`

Correto.

**BAIXO 5.1** (`session.py:8918-8921`): se `has_external_tool_calls` lança exceção, o código cai na heurística, que é fail-open. Isso é inconsistente com o item 5. Em conversa vinculada o `or` da linha `:8926` cobre o caso.

## 6. `install_cancelling` (`src/agentos/orin_pc/manager.py:750-757`; usado em `:547` e `:819`)

O bloqueio em start e uninstall está correto.

**BAIXO 6.1** (`manager.py:640-699`, `:709-711`): `_stop_op_locked` não chama `_raise_if_install_cancelling_locked`.
- `restart()` em estado ERROR com a thread de instalação viva executa o stop (terminate) e só depois recusa com 409. Ou seja, a recusa vem depois de um efeito colateral.
- `stop()` em si também não é bloqueado, e a thread que termina depois volta o estado de STOPPED para ERROR.
- Correção: adicionar o guard em `_stop_op_locked`.

## 7. Testes

Os testes cobrem a lógica nova. Ressalvas:
- O teste de `test_wsl.py:160` quebra no Linux (item 3.1).
- Falta teste de sessão para a interatividade em conversa vinculada (item 2.2).
- Falta teste de que `restart`/`stop` recusam durante o cancelamento (item 6.1).

## Ações necessárias

1. **(MÉDIO, bloqueante)** Tornar `_system32_path` independente da plataforma (`ntpath`/`PureWindowsPath`) ou marcar o teste como só Windows.
2. **(Opcional, recomendado)** Aplicar 2.1 (`is not False`), o guard de 6.1 em `_stop_op_locked`, `procps` (3.4) e o trap HUP (4.1).

VEREDICT: CHANGES_REQUIRED