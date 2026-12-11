claude-8 reported:

## Revisão Red Team r5 (confirmação) do Orin PC

**Veredito: aprovado com ressalvas.** As cinco correções estão certas e não encontrei nada MÉDIO ou acima. Há um achado BAIXO novo, que essas mudanças introduziram (R5-1). Revisei só lendo o código, sem executar testes.

### 1. MÉDIO 3.1: `_system32_path` (corrigido)
- **Código:** `src/agentos/orin_pc/wsl.py:228-233` usa `ntpath.join(root, "System32", name)`. O fallback é `r"C:\Windows"`, usado quando nem `SystemRoot` nem `SYSTEMROOT` estão definidos. É o caso do ubuntu do CI, onde `os.environ` diferencia maiúsculas.
- **Linux, sem SystemRoot:** o resultado é `C:\Windows\System32\cmd.exe`, que em minúsculas termina em `\system32\cmd.exe`. Os asserts de `tests/unit/orin_pc/test_wsl.py:166` e `:168` passam.
- **Windows:** com `SystemRoot=C:\WINDOWS`, ou com barra no final, `ntpath` normaliza o separador e os asserts também passam.
- **Allowlist:** `_CMD_SAFE_ARG_RE` (`wsl.py:225`) aceita letras, `:` e `\`, então o caminho passa em `:244` (wsl) e `:247` (cmd).
- **Teste de metacaracteres:** continua válido (`test_wsl.py:172-177`). Os testes que mexem em `SystemRoot` usam `monkeypatch`, então não vaza estado entre testes.

### 2. BAIXO 2.1: `--permission-prompts none` (corrigido)
- **Código:** `src/agentos/agentic/session.py:9296-9300`, `bool(x) or (x is not False and not is_non_person and linked)`.
- **Com `False` explícito:** as duas partes dão False, então o turno não fica interativo e `_non_interactive_ask` (`:9035`) recusa, como manda o W1-R9.
- **Com `None`, turno de pessoa e conversa vinculada:** fica interativo, que é o comportamento esperado.
- **Ressalva:** continua sem teste de sessão para isso (era o BAIXO 2.2 do r4). Não bloqueia.

### 3. BAIXO 6.1: guard em `_stop_op_locked` (corrigido, mas com efeito colateral, ver R5-1)
- **Guard antes de qualquer efeito:** está em `src/agentos/orin_pc/manager.py:642-644`, antes de `find_distro`, `STOPPING` e `terminate`.
- **`restart()`** (`:703-713`): depois do guard, nada mais roda antes de recusar.
- **Deadlock: não há.**
  - `_lock` é `RLock` (`manager.py:195`) e o helper (`:752-759`) não pega lock nenhum, só lê `_install_thread.is_alive()`.
  - A thread de instalação (`_run_install`, `:1025-1080`) não usa `_op_lock`, só `_lock` por pouco tempo.
  - `stop`/`restart` só recusam; nunca fazem `join` segurando o lock.
- **`shutdown()`** (`:971-1021`) não chama `stop()` nem pega `_op_lock`, então não foi afetado.
- **`uninstall()`** (`:812-821`) já tinha o guard e continua igual.
- **Teste:** `tests/unit/orin_pc/test_manager.py:838-865` cobre stop e restart. Confere que nenhum `--terminate` saiu e que o estado continua `running`.

### 4. BAIXO 3.4 e 4.1 em `provision.sh` (corrigidos)
- `procps` está na lista do apt em `src/agentos/orin_pc/assets/provision.sh:94`.
- `trap 'exit 129' HUP` está em `:32`. O `exit` dentro do trap dispara o trap EXIT, que roda `cleanup`.
- O subshell de heartbeat (`:57`) não trata HUP. Isso é aceitável, porque o `cleanup` do pai mata esse subshell.

### 5. Estabilização dos testes (ok, sem mexer em produção)
- **`test_manager.py:723-726`:** espera `_op_lock` ser liberado, com prazo de 5 s, antes de `stop()`. Isso elimina o 409 `operation_in_progress` que aparecia por causa da thread de reattach (`manager.py:1097-1106`).
- **`test_provisioner.py:426-435`:** só cancela depois do primeiro `spawn` que não é `--install Debian`. No provisioner só existem dois spawns (`provisioner.py:712`, `:847`), então essa condição significa "provision.sh já iniciou". O prazo de 10 s garante que o cancelamento acontece de qualquer forma.

### Achado novo

| Severidade | Onde | Achado | Correção sugerida |
|---|---|---|---|
| BAIXO R5-1 | `manager.py:644` vs `:645` | O guard foi colocado **antes** da checagem de `INSTALLING`. Durante uma instalação normal, a thread está viva. Por isso, `stop()`/`restart()` passaram a devolver `install_cancelling` ("O cancelamento da instalação anterior ainda está sendo finalizado") em vez de `installing`. O status HTTP (409) não muda e não há efeito colateral, mas a mensagem fica enganosa. A ordem também ficou diferente de `start` (`:545-547`) e `uninstall` (`:815-821`), que checam `INSTALLING` primeiro. Nenhum teste quebra: as rotas usam um manager fake. | Mover `self._raise_if_install_cancelling_locked()` para logo depois do `if self._state is PcState.INSTALLING`. Ele continua antes de qualquer efeito. |

### Pendências BAIXAS que vêm do r4 (não bloqueiam)
- **2.2:** falta um teste de sessão para a interatividade em conversa vinculada.
- **3.2:** `update_settings` chama `_sync_keep_alive` sem `_op_lock` (`manager.py:734-738`).
- **1.1, 4.2 e 5.1:** seguem como estavam no r4.

### Ações
1. (Opcional, recomendado) Corrigir a ordem do guard em `_stop_op_locked` (R5-1).
2. (Opcional) Adicionar o teste de sessão do 2.1/2.2.

VEREDICT: APPROVED