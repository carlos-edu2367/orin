# Fase 2: "Sem restrições" honesto: relatório de progresso

Worktree `orin-sem-restricoes`, branch `fix/sem-restricoes`, base `82c3a567`. Um commit local por etapa; sem push.

## Etapa 1: helper de autoridade e herança (concluída)

- `src/agentos/permissions/authority.py`: `has_person_authority(mode, initiator_kind, inherited=, schedule_full_autonomy=)` e
  `schedule_grants_full_autonomy(rule, policies)`. É a única definição; engine, guarda do shell e ferramentas só leem o resultado.
- `AgentToolset.person_authority` (property lida ao vivo: o modo pode mudar no turno). Parâmetros novos `authority_inherited` e
  `schedule_full_autonomy`, ligados só pela sessão confiável.
- `agentic/session.py`: `_toolset(authority_inherited=, main_agent=)`; `_inherited_code_grants(..., pipeline_step=)` propaga a flag do pai
  (a flag exige que o pai tenha a autoridade e que o filho continue em `full_autonomy`; passo de pipeline nunca herda).
  Correção embutida: o agente principal sem `enable_subagents` recebia `initiator_kind="subagent"`; agora `main_agent=True` no site do turno.
- Agendas: `ScheduledChatInput.full_autonomy` / `ScheduledChatUpdate.full_autonomy` gravam `schedules.policies.full_autonomy`; recusado
  (`ValueError`) fora de `source="user"` (CronCreate, wakeup, monitor, subagent). API `POST/PATCH /v1/schedules` aceita `full_autonomy`
  (a API só cria agendas com `source="user"`). `GET /v1/schedules` devolve `full_autonomy`.
- `workers/chat.py::_hydrate_scheduled_turn` marca `schedule_full_autonomy` e `permission_mode=full_autonomy` só quando
  `rule.source == "user"` + flag + turno não contaminado; `_hydrate_code_mode` respeita o modo.
- Discord: o bridge descarta autores fora de `allowed_discord_user_ids` (`discord/bridge_service.py:1647`, teste
  `test_bridge_blocks_unauthorized_users_and_bots...`), então um turno do Discord que chega a uma conversa vem da conta dona e nasce com
  `initiator_kind="person"`. Iniciador desconhecido/"discord" nunca é pessoa no helper.
- Testes: `tests/unit/permissions/test_person_authority.py` (58): matriz do helper, toolset, sessão (pessoa, /goal, Pulse, agenda,
  contaminado, `disableBypassPermissionsMode`), herança (filho, neto, modo estreitado, passo de pipeline) e agendas (opção da pessoa,
  cron/wakeup/monitor/subagent recusados, linha editada à mão ignorada, Pulse).
- Regressão: `tests/unit/scheduler tests/unit/code_mode tests/unit/permissions tests/unit/api tests/unit/agentic/test_subagent_same_freedom.py` verde.

## Etapa 2: guarda de produção do shell (concluída)

- `agentic/tools/shell/confirmation.py`: com `toolset.person_authority`, `_blocked_actions` não bloqueia nada (produção, publish, push, PR).
  `_sensitive_actions` separa "o que o comando faz" de "quem pode"; sem autoridade a semântica anterior é idêntica (push/PR seguem as flags
  do Code run). Docstring do módulo e mensagem de recusa atualizados (dizem que só "Sem restrições" em turno da pessoa dispensa a confirmação).
- Auditoria: evento `permission.production_action` (`AgentActivityEventType.PERMISSION_PRODUCTION_ACTION`) gravado por
  `ToolAuditMixin._audit_authority_action` (rótulos e tipos, nunca o comando; payload passa por `redact_value`). A sessão liga o callback
  `toolset._on_authority_action` a `session._record`. Segundo tipo `permission.authority_action` para o que não é shell (etapas 3 e 4).
- `person_authority` e o emissor moram em `agentic/tools/orin/audit.py` (o `test_split` limita `agent_tools.py` a 1700 linhas).
- Testes: `tests/unit/agentic/tools/test_production_confirmation.py` (o teste que fixava "full autonomy não libera deploy" virou a matriz:
  10 comandos rodam sem cartão com autoridade e geram 1 evento sem segredo; os mesmos 10 continuam bloqueados em accept_edits, ask, Pulse,
  agenda do modelo, subagente sem autoridade e iniciador desconhecido; subagente herdado e agenda marcada rodam; regra `deny` continua
  bloqueando; mensagem de recusa).

## Etapa 3: engine (concluída)

- `permissions/engine.py`: `decide(..., person_authority=None)`. Com autoridade em `FULL_AUTONOMY`, `destructiveHint` (MCP) e `requires_human`
  (`forget_memory`) deixam de perguntar e caem no allow do modo (camada `full_autonomy`); o `PermissionDecision` volta com
  `authority_note` (`destructive_hint` | `requires_human`) para a auditoria. Ordem preservada: `deny`, plano, `ask` explícito, caminho protegido,
  grants e a política de taint vêm antes/depois como antes. `None` deriva do modo + iniciador pelo mesmo helper (nada de regra duplicada);
  o toolset passa a resposta própria (herança de subagente).
- `code_mode/permissions.py` (`decide`/`evaluate`) repassa `person_authority`; `ToolAuditMixin._decide_permission` passa
  `self.person_authority`; `_audit_lifted_gate` grava `permission.authority_action` (`gate`) quando o allow veio de um gate levantado.
- Testes: `test_mcp_annotations_policy.py` (a expectativa "FULL_AUTONOMY continua em ask" mudou só para pessoa; Pulse, agenda, subagente,
  iniciador desconhecido e `person_authority=False` seguem em ask; o modo Chat não-interativo com Pulse segue recusando; novo caso de ask/deny
  explícitos em full autonomy; o hook de `PermissionRequest` agora é provado em `accept_edits`), `test_forget_and_pause_memory.py` (mesma
  mudança para `forget_memory`) e `test_person_authority_engine.py` (novo, 17: nota de auditoria, deny/ask explícitos, iniciadores,
  autoridade explícita, outros modos, dontAsk/plan, taint `enforce` rebaixando de novo).
- Regressão: `tests/unit/permissions tests/unit/agentic/tools tests/unit/memory/test_forget_and_pause_memory.py tests/unit/agentic/test_agent_tools_mcp.py
  tests/unit/agentic/test_http_runtime_mcp_governance.py tests/unit/code_mode`: 1357 passed, 10 skipped.

## Etapa 4: aprovações embutidas nas ferramentas (concluída)

Todas leem `toolset.person_authority`, gravam `permission.authority_action` (rótulos, sem segredos) e mantêm o cartão fora da autoridade da pessoa.

- `preview_start` (`orin/preview.py`): pasta nova é confiada sozinha, o `WorkspaceTrustStore` grava a confiança e o evento sai (`kind=workspace_trust`).
  Sem `user_id` não há onde gravar: segue falhando fechado. Regra `ask` explícita em `preview_start` continua perguntando; `deny` continua negando.
- `install_plugin` ativa o plugin inspecionado (`approve`); `uninstall_plugin` dispensa `confirmed`. O consentimento de hooks do plugin
  (`set_hooks_enabled`) continua separado, revogável e fora das ferramentas do agente.
- `propose_skill` aplica a proposta na hora (`approve_proposal`, a mesma validação da UI). `create_skill`/`edit_skill` já aplicavam direto.
- `forget_memory`: o gate `requires_human` do engine (etapa 3) sai; o handler não tinha mais nada.
- `propose_code_session` inicia a sessão em vez de mostrar o cartão. `manage_session` já executava direto; a recusa de aprovar pedidos de
  permissão de ferramenta de OUTRA sessão (`manage_session respond`, D-05/R-02) fica de propósito: é fronteira de segurança, não confirmação do agente (teste).
- `configure_mcp` aprova a conexão sozinho só quando o servidor não pede segredo; segredo faltando, login (OAuth) ou servidor que não
  responde mantêm o cartão, com a proposta pendente.
- Testes: `tests/unit/agentic/test_person_authority_tools.py` (novo, 30), ajustes em `test_preview_workspace_trust.py` (os fluxos do cartão agora provam-se em
  `accept_edits`/Pulse) e `test_propose_skill_tool.py` (+1 caso).

## Etapa 5: prompts (concluída)

- `code_mode/system_prompt.py`: `CodePromptOptions` ganha `permission_mode` e `person_authority` (`total_autonomy` = modo `full_autonomy` + autoridade da pessoa).
  `safety_section(total_autonomy=...)`: com autonomia total diz "autonomia total", sem confirmação para push, PR, deploy, migração, publicação ou
  ação destrutiva pedida; agir e relatar; evitar perda irreversível de dados não pedida; nunca expor segredos; o que segue bloqueado
  (deny, hook, política `disableBypass`, comandos que derrubam a máquina) segue. Os outros modos (e `full_autonomy` sem autoridade, ex.: Pulse) mantêm o texto de antes, byte a byte.
- `_mode_text` / `render_code_turn_context(person_authority=)`: a linha de `full_autonomy` deixa de prometer confirmação de deploy quando a autoridade é da pessoa
  (mantém a ressalva só para turnos sem ela); a linha "push autorizado... PR e deploy ainda pedem confirmação" some em autonomia total.
- `agentic/session.py`: a sessão passa modo e autoridade ao prompt estável e ao contexto do turno; `_snapshot_key` inclui `total_autonomy` (entrar ou sair
  da autonomia total re-renderiza o snapshot uma vez, as trocas entre os outros modos não); o prompt de subagente segue a autoridade herdada.
- `providers/claude_cli/native_loop.py`: o resumo de `bypassPermissions` diz que, no turno da pessoa, deploy/publicação/migração/push/PR não pedem confirmação.
- Legado `code_mode/prompt.py` removido (a sessão já não o chamava) junto com o export `code_mode_instructions`. Ao contrário do que o plano dizia ("só um teste usa"),
  7 arquivos de teste o usavam; as asserções que só provavam o legado saíram (`test_extension_tools_exposure`, `test_skill_prompt_induction`,
  `test_models`, `test_orin_code_phase_a`, `test_full_autonomy_unrestricted`) e as que valem foram portadas para `render_code_system_prompt`/`_mode_text`
  (`test_full_autonomy_host_folders`, `test_claude_code_plan_and_permissions`).
- Testes: `test_code_prompt.py` +8 (prompt estável só muda em autonomia total, texto da seção, mode+autoridade juntos, contexto do turno, sessão pessoa x Pulse,
  chave do snapshot, subagente, módulo legado ausente).

## Etapa 6: falso positivo do bloqueio duro (P7) (concluída)

- `agentic/tools/_shared.py`: a palavra solta saiu do `_BLOCKED_COMMAND`; `is_blocked_host_command(command)` = o regex (todo o resto, intacto) + `host_power_command`.
  `bash.py` passa a chamar essa função.
- `shell/production.py::host_power_command`: lê cada comando simples (mesmo analisador do guarda de produção) e só bloqueia o programa
  `shutdown|reboot|halt|poweroff` quando ele é o COMANDO: início de segmento, depois de `;`, `&&`, `||`, `|`, quebra de linha, `then`/`do`, atrás de `sudo`/`env`/`nohup`/`time`/`xargs`,
  como caminho (`/sbin/shutdown`, `C:\...\shutdown.exe`), dentro de `bash -c`/`cmd /c`/`pwsh -Command`/`eval`/`$(...)`/crases (3 níveis), e `systemctl|loginctl poweroff|reboot|halt`.
  Comando que a análise não lê, ou aninhado além de 3 níveis, é julgado pela palavra (falha fechada). Heredoc é dado.
- Mudança consciente: `ssh host <power-word>` deixa de ser bloqueado (a palavra não é o comando local; reinicia outra máquina).
  **Revertido na rodada 1 do red team** (critério invertido, ver abaixo): `ssh host reboot` volta a ser bloqueado.
- Testes: `tests/unit/agentic/tools/test_host_power_commands.py` (60): 30 formas bloqueadas, 18 textos que passam (mensagem de commit, grep, echo, heredoc,
  `bash -c 'git commit -m "..."'`), os demais bloqueios duros inalterados, falha fechada e o caminho `run_command` (com `subprocess.Popen` trocado, nada roda).

## Etapa 7: UI (concluída, commit `9b4c8296`)

- `frontend/src/api/codeMode.ts`: `FULL_AUTONOMY_LABEL = "Sem restrições"` (um rótulo só), `FULL_AUTONOMY_PROMISE` (nada pede confirmação; o que roda fica
  na atividade) e `FULL_AUTONOMY_STILL_APPLIES` (regras de negar/perguntar, política que desativa o bypass, bloqueio de desligar/reiniciar,
  sigilo de segredos; agenda do agente, Pulse e pipelines não herdam). `CODE_PERMISSION_MODES` usa o rótulo.
- Telas: `SessionContextPopover.tsx` (opção e detalhe local/servidor), `RuntimeSettingsPage.tsx` (antes dizia "deploy em produção sempre pede
  confirmação"), `PermissionsSimulatorPanel.tsx`, `CodeSessionProposalCard.tsx` (com `title` explicando) e `features/agents/CustomAgentsSection.tsx`
  (`bypassPermissions` era "Sem pedir permissão"). `pulse.json` mantém "Autonomia total" porque é o nível de autonomia do Pulse, outro conceito (Pulse não herda).
- Atividade: `AuthorityActionCard.tsx` mostra `permission.production_action` ("Ação de produção executada · Sem restrições · rótulos") e
  `permission.authority_action`; os dois tipos entraram em `activityTypes.ts` (estado `completed`) e no `ActivityStream.tsx`. Só rótulos.
- Agendas: `api/schedules.ts` lê `full_autonomy` (só `true` literal) e envia só quando marcado (criar) ou alterado (editar). `SchedulesPage.tsx`:
  caixa "Rodar com autonomia total" com explicação, só em agenda nova ou da pessoa (nunca nas do agente), e selo "autonomia total" na lista só
  para agendas da pessoa. O backend (etapa 1) recusa a flag fora de `source="user"`.
- Testes: `features/conversations/__tests__/SemRestricoesUi.test.tsx` (novo, 5) e `UiPolishFixesRound2.test.tsx` (o rótulo virou "Sem restrições"
  e a descrição honesta é verificada).

## Etapa 8: testes que fixavam o comportamento antigo

- Os da lista do briefing foram atualizados nas etapas 2 a 5 (ver acima). Nesta etapa: `tests/unit/pulse/test_pulse_engine_zero_llm_and_taint.py`
  importava `_permits_full_autonomy`, removido na etapa 2, e quebrava na coleta. Passou a provar a mesma coisa pela regra única:
  `has_person_authority("full_autonomy", "pulse")` é falso (também com `schedule_full_autonomy=True`), pessoa é verdadeiro, e o toolset real
  do turno Pulse em `full_autonomy` tem `person_authority is False` e `_has_person_authority(toolset) is False`. `tests/unit/pulse`: 57 passed.

## Verificação final (rodada em 2026-12-09, após a etapa 7, com a correção da etapa 8)

- `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider`: **3 failed, 9750 passed, 88 skipped, 1 xfailed** (35min31s).
  - `tests/unit/provider_catalog/test_effort_levels_exposed.py::test_provider_catalog_exposes_supported_efforts_and_default_effort` e
    `tests/unit/providers/test_cli_registry.py::test_passo1_final_review_fixes`: `KeyError: 'gemini-4-argon-high'`, as 2 falhas de ambiente conhecidas.
  - `tests/unit/launcher/test_server_cli_commands.py::test_server_init_status_doctor_and_backup_roundtrip`: ambiente. O shell que rodou a suíte
    herdou `LOCALHOST_TRUST_ENABLED=true` do Orin em execução e o `server doctor` reprova `env_config`. Com
    `env -u LOCALHOST_TRUST_ENABLED`, o arquivo passa (4 passed). A fase 2 não toca no launcher.
- `tests/integration/api/test_profile_isolation.py`: 5 passed (nenhuma rota nova; só campos em `/v1/schedules`).
- `scripts/check_ruff_baseline.py`: OK (1557 existentes <= 1569 baseline).
- Frontend: `npm run typecheck` OK; `npm run lint` OK (0 avisos); `npx vitest run`: 305 arquivos, 1870 testes, todos passando
  (rodada completa antes de um ajuste só de tipos no teste novo; depois do ajuste, typecheck OK, eslint do arquivo OK e o arquivo 5/5).
- Desktop: não tocado, não rodado.
- Alembic: nenhuma migração criada (a flag da agenda mora em `schedules.policies`, JSON existente).

## Rodada 1 do red team (3 bloqueantes)

Relatório do red team: `orin/.orin/agent-outputs/agent_chat_4891ca7d...eb771eb3b5c9aa8f41ef5dca.md`; scripts de ataque em `C:/tmp/redteam-fase2/`.

### Bloqueante 3: regressão do bloqueio duro de desligar/reiniciar

- Critério invertido em `shell/production.py::host_power_command`, como o red team sugeriu: bloqueia pela palavra, como a base
  (`shutdown|reboot|halt|poweroff`, agora também `init 0/6`, `telinit 0/6`, `rundll32 ... SetSuspendState`/`ExitWindowsEx`,
  `Win32Shutdown`, `/proc/sysrq-trigger`, `kill -9 1` e o payload decodificado de `powershell -EncodedCommand`). A palavra também é
  achada quando aspas ou escapes a partem (`sh"ut"down`, `sh\utdown`, `shut^down`).
- Isenta só quando TODAS as ocorrências estão em contexto de dado: valor de `git commit -m/--message` (inclusive `-am`, `--message=`),
  argumentos de `echo/printf/grep/egrep/fgrep/rg/cat/man/which/ls` (e equivalentes PowerShell `Write-Output/Select-String/...`), consulta
  só de leitura (`git log/show/grep/diff/status/blame`, `systemctl status/show/cat/is-*`), corpo de heredoc entregue a programa que não o
  executa, e o mesmo dentro de exatamente `bash -c "..."` (julgado recursivamente).
- Nunca isenta: substituição (`$(`, crase, `${`, `<(`, `>(`, `@(`), atribuição de variável, wrapper (`sudo -u`, `timeout`, `setsid`,
  `pkexec`, `su -c`), programa que executa texto de outro lugar presente no comando (shell lendo stdin/arquivo, `xargs`, `find`,
  interpretadores, `start`, `wmic`, `Invoke-Command`...), `rg --pre`, `man -P`, `printf -v`, operador que o analisador de cmd/PowerShell
  deixou dentro do segmento, ocorrência fora dos segmentos analisados, e análise que falha (falha fechada).
- Mudança de comportamento em relação à etapa 6: `ssh host reboot`, `npm run shutdown-hooks` e `python -c "print('shutdown')"` voltam a
  ser bloqueados (a base também bloqueava). Atribuição dividida (`a=shu; b=tdown; $a$b`) não é pega, como na base.
- Prova: `python -I C:/tmp/redteam-fase2/cmp_power.py src` dá BLOCK nas 15 formas da lista + `Stop-Computer`, `Restart-Computer`,
  `init 0`. `attack_power.py` (posix, powershell, cmd): restam só `sudo -s` (shell de root, sem desligar), `rundll32 ... LockWorkStation`
  (bloquear a tela) e a atribuição dividida; `git commit -m "reboot"`, `grep -r reboot`, `bash -c 'git commit -m "reboot"'`, `echo shutdown`,
  `man/which shutdown` passam nos 3 dialetos (o único "falso positivo" é `npm run shutdown-server`, bloqueado de propósito).
- Testes: `tests/unit/agentic/tools/test_host_power_commands.py` 101 passed (as 15 formas, heredoc para `sh`, `git commit -m "$(reboot)"`,
  `init/telinit`, `rundll32`, `-EncodedCommand`; textos seguros com `-am`, `--message=`, `rg`, `man`, `which`, `printf`).
  Regressão `tests/unit/agentic/tools tests/unit/agentic/test_subagents_and_permissions_v076.py tests/unit/permissions`: 1290 passed, 7 skipped.

### Bloqueante 2: segredo no rótulo da auditoria `permission.production_action`

- Caminho mais seguro, na origem: `ProductionAction.label` (`shell/production.py`) passa a ser só o tipo (`KIND_LABELS`) e um detalhe
  filtrado por `safe_detail`, que mantém apenas palavras de um vocabulário fixo (`_DETAIL_VOCAB`: nomes de programa, subcomandos e frases
  que o próprio módulo escreve), comparadas em caixa baixa. Nenhuma palavra do comando fora dessa lista chega ao rótulo: valor de flag,
  id de projeto, nome de função ou de script.
- O mesmo rótulo aparecia em outros três lugares: o cartão de aprovação dos outros modos (`sensitive.labels`), o `payload.sensitive_actions`
  e a mensagem ao modelo (linhas `- rótulo — trecho: ...`). Como a correção é na origem, os três ficam limpos. O `trecho` da mensagem ao
  modelo e do cartão continua sendo o próprio comando, de propósito: é o comando que o modelo escreveu e que a pessoa aprova, e ele já está
  nos argumentos da chamada; não vai para o evento de auditoria.
- Achado durante o teste, mais grave que o vazamento: o mesmo defeito escondia a ação. Em `fly --access-token X deploy`, `vercel -t X deploy`,
  `wrangler --api-token X deploy`, `kubectl --token X apply`, `npm --otp X publish` e outros, o valor da flag virava o "subcomando" e o deploy
  nem era detectado (nos outros modos passava sem cartão). `_positionals` agora pula o valor das flags globais conhecidas que recebem valor
  (`_VALUE_FLAGS`: `--token`, `-t`, `--project`, `--subscription`, `--profile`, `--access-token*`, `--api-token`, `--otp`, `-var`...).
  Uma flag com valor fora dessa lista ainda pode esconder o subcomando (risco residual).
- Prova: `python -I C:/tmp/redteam-fase2/leak2.py` sem nenhuma linha `LEAK` (35 comandos, todos agora reconhecidos com rótulo limpo,
  por exemplo `vercel --token X --prod` vira "Deploy em produção (vercel)" e `gcloud --project X functions deploy x` vira
  "Deploy em produção (gcloud functions deploy)"). `test_attack_audit_leak.py` do red team: 17 passed.
- Testes: `tests/unit/agentic/tools/test_production_audit_no_secret.py` (novo, 57): 23 comandos x maiúscula/minúscula sem segredo no rótulo,
  subcomandos conhecidos preservados, 5 casos em que a flag escondia a ação, evento de auditoria com autoridade (vercel, gcloud, az) e
  cartão/payload/mensagem nos outros modos. Regressão `tests/unit/agentic/tools`: 819 passed, 5 skipped.

### Bloqueante 1: escalada por sessão nova

- Decisão: **rebaixar**, não recusar. Sem a autoridade da pessoa, pedir `full_autonomy` em `manage_session start`, em `manage_session
  send_message` com `permission_mode` e em `propose_code_session action=start` inicia (ou mantém) a sessão em `accept_edits`; o resultado da
  ferramenta traz `permission_mode_downgraded_from: "full_autonomy"` e uma nota dizendo que deploy, push e o resto continuam pedindo. Rebaixar
  mantém o trabalho de Pulse e agendas fluindo sem dar a elas a autoridade. A proposta (`action=propose`, cartão) não é rebaixada: quem clica
  em iniciar é a pessoa.
- `ProjectTools._caller_initiator_kind()`: com autoridade da pessoa (ou turno da própria pessoa) o turno criado é da pessoa; senão carrega o
  `initiator_kind` do chamador (`pulse`, `schedule`, `subagent`; desconhecido vira `subagent`). Ligado em todos os `chat_store.create` da lista do
  red team: `propose_code_session` start (`projects.py` antigo :406) e `approve_or_answer` (:626), `manage_session` start (:1440), decisão de
  plano (:1648), resposta (:1790), e `session_delivery._create_turn` (:201) para todo turno que `deliver_to_session` cria.
- Injeção no turno em andamento: um chamador sem autoridade que escreve para uma sessão em `full_autonomy` nunca injeta o texto no turno
  vivo da pessoa (`enqueue_input`); vira o próximo turno, com o tipo do chamador (`deliver_to_session(allow_injection=False)` e o `respond`).
  O modo que a pessoa escolheu para a sessão não é alterado (só elevar exige autoridade).
- Consequência consciente: o turno da própria pessoa fora de "Sem restrições" (por exemplo o Friend em outro modo) também não eleva uma
  sessão para `full_autonomy` pelo agente (o modelo poderia fazer isso lendo conteúdo não confiável). Para isso a pessoa escolhe o modo na UI
  ou clica no cartão de `propose_code_session` (não rebaixado). Testes que fixavam o comportamento antigo foram ajustados para rodar com a
  autoridade da pessoa: `test_friend_session_orchestration.py`, `test_propose_code_session_project_and_autonomy.py` (+2 casos rebaixados) e
  `tests/unit/redteam/test_013_messages_redteam.py::test_redteam_09_...` (prova o fallback `model_change`; sem autoridade não há troca de modo).
- Prova: `pytest C:/tmp/redteam-fase2/test_attack_manage_session.py -s` 5 passed; os 3 casos (pulse, schedule, subagent) criam
  `permission_mode='accept_edits'` com `initiator_kind` do chamador, e `propose_code_session start` também.
- Testes: `tests/unit/agentic/test_session_tools_no_escalation.py` (novo, 26): Pulse, agenda do modelo e subagente sem herança em start,
  propose start, send_message elevando, mensagem e resposta para sessão viva em full autonomy, decisão de plano; pessoa, subagente herdado e
  agenda marcada pela pessoa continuam livres; turno da pessoa em outro modo não eleva; mensagem da pessoa continua sendo injetada.

### Itens baratos

- `forget_memory` (`tools/orin/memory.py`): a descrição deixou de dizer "Always requires explicit human confirmation"; diz que pede confirmação,
  exceto em "Sem restrições" no turno da pessoa, onde roda direto e fica na atividade.
- Prompt de autonomia total (`code_mode/system_prompt.py::safety_section`): linha nova com o que ainda espera a pessoa de propósito (cartão do
  `configure_mcp` quando falta segredo ou login; `manage_session respond` não aprova nem nega pedido de permissão de outra sessão).

### Commits da rodada 1

- `f2237099` bloqueio duro de desligar/reiniciar volta a bloquear pela palavra e isenta só contexto de dado (bloqueante 3).
- `8f7cd106` rótulo de ação de produção só com tipo e subcomando conhecido; valor de flag não esconde mais a ação (bloqueante 2).
- `e2a6d3df` sessão nova ou mensagem de turno sem autoridade da pessoa não abre `full_autonomy` e carrega o `initiator_kind` do chamador
  (bloqueante 1, `forget_memory`, linha do prompt).
- Commit seguinte: ajuste do `test_redteam_09` e verificação final abaixo.

### Verificação final da rodada 1 (2026-12-09)

- `env -u LOCALHOST_TRUST_ENABLED .venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider` (após `e2a6d3df`):
  **4 failed, 9875 passed, 88 skipped, 1 xfailed** (42min17s).
  - `test_effort_levels_exposed.py::test_provider_catalog_exposes_supported_efforts_and_default_effort` e
    `test_cli_registry.py::test_passo1_final_review_fixes`: `KeyError: 'gemini-4-argon-high'`, as 2 falhas de ambiente conhecidas.
  - `tests/unit/redteam/test_013_messages_redteam.py::test_redteam_09_manage_session_does_not_overwrite_permission_mode_before_model_change_fallback`:
    fixava o Friend sem autoridade elevando a sessão para `full_autonomy`; ajustado (ver bloqueante 1).
  - `tests/unit/agentic/test_tool_call_abandon.py::test_normal_exit_with_a_leftover_grandchild_returns_quickly`: tempo (9,3s > 8s) sob a carga
    da suíte inteira; não tocado pela rodada.
  - Rodada isolada depois do ajuste: `test_013_messages_redteam.py` + `test_tool_call_abandon.py` 20 passed.
- `tests/integration/api/test_profile_isolation.py`: 5 passed (nenhuma rota nova).
- `scripts/check_ruff_baseline.py`: OK (1557 existentes <= 1569 baseline).
- Scripts do red team: `cmp_power.py` BLOCK nas 15 formas + `init 0`; `attack_power.py` sem falso positivo além de `npm run shutdown-server`;
  `leak2.py` sem `LEAK`; `test_attack_audit_leak.py` 17 passed; `test_attack_manage_session.py` 5 passed com `accept_edits` + iniciador do chamador.
- Frontend e desktop: não tocados nesta rodada, não rodados.

### Riscos residuais registrados

- Flag de agenda gravável pela API loopback: `POST/PATCH /v1/schedules` aceita `full_autonomy` de qualquer principal `loopback`, sem CSRF
  (`api/security.py:96-99`, `accounts/session_security.py:446-448`). Um turno com shell e sem autoridade (por exemplo um Pulse não
  contaminado) poderia chamar `curl 127.0.0.1` e criar uma agenda `source="user"` com a flag, que fica persistente. Não provado ponta a
  ponta (só pelo código), e é a mesma classe de `goal_link_consent` e do próprio banco, que o shell já alcança. Mitigação futura: exigir um
  sinal de UI que o shell não tenha (token de sessão com CSRF) para gravar a flag.
- Bloqueio duro: atribuição dividida (`a=shu; b=tdown; $a$b now`) não é pega, como na base.
- Classificação de produção: uma flag global com valor fora de `_VALUE_FLAGS` ainda pode esconder o subcomando.
- Turno de pessoa contaminado com política `audit` (padrão) roda deploy e destrutivo sem cartão (decorre da D1); a política `enforce`
  continua rebaixando para `ask`.

## Avisos de subagente (bug visto em produção, 2026-12-09)

### Bug A: o aviso de subagente concluído rodava restrito

Causa raiz confirmada (linhas da base `61a81ca0`):
- `agentic/session.py:7514-7547` (`_subagent_waker`) e `:7549-7573` (`_user_message_waker`) criavam a agenda `once` com
  `source="subagent"` sem nada do turno de origem (nem modo, nem autoridade).
- `workers/chat.py:2903-2913` (`_hydrate_scheduled_turn`) marcava todo turno agendado como `initiator_kind="schedule"`,
  `interactive_permissions=False`, push/PR desligados; `:2946-2954` (`_hydrate_code_mode`) sem modo explícito caía em
  `ask_permissions`. Resultado: conversa em "Sem restrições", aviso em `ask_permissions` não interativo, Bash/Agent negados com
  `PERMISSION_DENIED_NON_INTERACTIVE`, e os subagentes desse turno herdavam o mesmo.

Correção:
- `permissions/wake_origin.py` (novo) define a origem do aviso, gravada só pelo servidor em `schedules.policies["wake_origin"]`:
  - `subagent_finished`: só quando o turno que lançou tinha a autoridade da pessoa pelo helper da etapa 1 **e** o próprio subagente
    a herdou (`BackgroundAgentEntry.person_authority`, falso em passo de pipeline; `session.py:7537` `_background_authority`).
    O instantâneo é lido no servidor quando o waker é criado (`session.py:7544` `_wake_origin_snapshot`), nunca de texto do modelo.
  - `person_message`: o texto da própria pessoa (`sender_kind="user"`, que só a rota da pessoa grava) enviado a um subagente já
    terminado. Mensagem de agente pai não leva marcador. `full_autonomy` sem autoridade vira `accept_edits`.
- `scheduler/scheduled_chats.py:332-340`: `create` recusa `wake_origin` fora de `source="subagent"` e recusa marcador inválido;
  `:972` qualquer edição da agenda apaga o marcador.
- `workers/chat.py:2835` remove sempre `wake_person_authority`/`wake_person_message` vindos de fora e só os põe depois de ler a agenda
  (`_wake_origin_fields`, `:2938`):
  - `subagent_finished`: `permission_mode=full_autonomy`, `interactive_permissions=True`, push/PR conforme o turno de origem,
    `initiator_kind` continua `schedule` (auditoria honesta) e o toolset principal recebe `authority_inherited`
    (`session.py:9057`), então subagentes lançados dele herdam pela regra da etapa 1.
  - `person_message`: `initiator_kind="person"`, interativo, modo do turno de origem; push só se o texto da pessoa autorizar.
- Taint: o relatório do subagente continua sendo dado. O turno de aviso com autoridade usa a política configurada (padrão `audit`),
  igual ao turno da pessoa; `enforce` forçado continua só para Pulse e turno não-pessoa contaminado (`session.py`, `turn_acts_for_person`).
- Sem marcador (Pulse, agenda do modelo, pipeline, turno sem autoridade, outros modos) o aviso fica exatamente como antes.

### Bug B: a mensagem da pessoa entrava num turno automático

Causa raiz confirmada: `conversations/chat.py:3109-3131` (`claim_queued_inputs`, base) pegava toda entrada pendente da conversa para o
turno vivo, qualquer que fosse o iniciador. Os três leitores entre rodadas de ferramenta (`session.py:4214`
`_claim_queued_user_inputs`, `runtime.py:732` `_inject_queued_inputs`, `native_turn.py:1593` `_claim_queued_texts`) injetavam o texto
da pessoa no turno agendado restrito.

Escolha: o texto da pessoa vira turno próprio dela; o turno automático nunca passa a ser dela. É a opção mais simples e não abre rota de
escalada (nada promove um turno não-pessoa; só um turno novo é criado com o texto real da pessoa).
- `conversations/chat.py:3117` `claim_queued_inputs` (estado `injected`) e `:2954` `has_queued_inputs` ignoram `origin="user"` quando o
  turno não age pela pessoa (`turn_acts_for_person`). Entregas de outras origens (friend/pulse) seguem como antes.
- `session.py:4195` `_has_queued_user_input` aplica o mesmo filtro, para o turno automático não acordar em laço por um texto que não
  pode pegar.
- `workers/chat.py:1027` `_promote_queued_inputs`: depois de um turno que não age pela pessoa, o texto pendente vira o próximo turno da
  pessoa também quando o automático terminou `failed` ou `waiting_user` (não quando foi cancelado). Turno da pessoa não muda.

### Commits

- `fix(permissions): aviso de subagente herda a autoridade da pessoa so quando o turno de origem a tinha e texto da pessoa nunca entra em turno automatico (fase 2, avisos de subagente)`
- `docs: relatorio dos avisos de subagente (fase 2, avisos de subagente)`

### Testes

- `tests/unit/permissions/test_subagent_wake_authority.py` (novo, 32 testes): aviso de subagente do turno da pessoa em `full_autonomy`
  acorda em `full_autonomy` interativo com autoridade; Pulse, agenda do modelo, pipeline, subagente sem autoridade e `accept_edits`/
  `ask_permissions` acordam como antes; agenda editada perde o marcador; flag forjada no turno é removida; `wake_origin` recusado em
  `user`/`cron`/`wakeup`/`monitor`; rotas públicas (`CreateScheduledChatRequest`/`UpdateScheduledChatRequest`) recusam `source`,
  `wake_origin` e `policies`; `CronCreate` com `source`/`wake_origin` falha e o normal grava `source="cron"` sem marcador; texto da
  pessoa não entra em turno agendado e vira turno da pessoa mesmo após `failed`; turno da pessoa e aviso com autoridade continuam
  pegando o texto.
- `test_subagent_user_controls.py`: o `wake_main` agora recebe `sender_kind` e o teste prova que é `"user"`.
- `tests/unit/agentic tests/unit/scheduler tests/unit/workers tests/unit/permissions tests/unit/conversations
  tests/integration/api/test_profile_isolation.py` (`-n 6`), rodada final com todas as mudanças: **3946 passed, 11 skipped, 0 failed**.
- Vizinhos (`pulse api redteam pipelines code_mode multi_agent discord` + arquivos de autonomia/Pulse da raiz): 1 failed, 1793 passed,
  16 skipped, 1 xfailed; a falha (`test_process_group_adopt_captures_already_spawned_descendants`, `int('')` ao ler grupo de processo)
  passou isolada e não toca o código mudado.
- `scripts/check_ruff_baseline.py`: OK (1557 <= 1569).
- Frontend não tocado; não rodado.

## Rodada 2 do red team (4 bloqueantes)

Commits: `6a47d8ee` (B1, B2 e itens do bloqueio de desligar), `0748b3da` (B3, B4 e itens dos avisos).

### B1: detecção de produção abaixo da base (`6a47d8ee`)
- Causa: `_positionals` pulava a palavra seguinte a `-r -g -n -p -f -a -o -u -t` (e às maiúsculas, por `.lower()`), então em
  `pnpm -r publish` o subcomando sumia.
- Correção: `_classify` (`agentic/tools/shell/production.py`) lê o comando duas vezes, pulando e sem pular valor de flag, e une por
  tipo (a segunda leitura só acrescenta tipos que a primeira não achou; um rótulo por tipo). O rótulo continua só com `_DETAIL_VOCAB`.
- Prova: `detect_dump.py` (16.895 variantes) contra `base.json` do red team: **0 detectados na base e não no head, 0 tipos perdidos**
  (base 11.031 detectados, head 14.243). `detect_cases.py`: 0 `LEAK`; `pnpm -r publish`, `npm -g publish`, `yarn -f publish`,
  `npm -a publish`, `make -n deploy` detectados. `leak_fuzz.py`: 20.928 variantes, 0 vazamentos.
- Testes: `tests/unit/agentic/tools/test_redteam_r2_shell.py` (flags booleanas, rótulo limpo nas duas leituras).

### B2: exceção de "dado" que executava (`6a47d8ee`)
- `grep` saiu de `_GIT_READ_ONLY` (`git grep -O<cmd>`/`--open-files-in-pager` executa programa); `rg --hostname-bin` entrou nas flags
  executáveis (com `--pre`).
- Palavra colada em flag curta conta (`git grep -Oreboot`, sem fronteira de palavra antes).
- Não bloqueantes do mesmo bloco:
  - redirecionamento para arquivo (`>`, `>>`, também na linha do heredoc) e `tee`/`Tee-Object`/`Out-File`/`Set-Content`/
    `Add-Content`/`dd`/`sponge` nunca são dado. Só `>/dev/null`, `> $null`, `>nul` e `N>&M` continuam isentos;
  - `(...)`/`{...}` sem aspas nunca é dado em nenhum dialeto (antes só PowerShell);
  - o texto decodificado de `-EncodedCommand` passa por `is_blocked_host_command` inteiro (`_BLOCKED_COMMAND` incluso: `Restart-Computer`,
    `Stop-Computer`); payload ilegível bloqueia;
  - `kill` virou parser: o primeiro argumento com `-` é o sinal (`kill -1 1234` = SIGHUP para 1234, passa), `-s/-n/--signal` levam valor
    (`kill -s KILL 1` e `kill -s TERM 1` bloqueiam), `kill -l` não conta;
  - `init 0/6/s` depois de CLI conhecida com subcomando `init` (`uv init s`, `git init 0`, `npm init 6`...) não conta; em início de
    segmento, atrás de `sudo`, como caminho (`/sbin/init 0`) ou após programa desconhecido continua contando.
- Prova: `attack_power2.py`: **139/139 bloqueados e 0/50 falsos positivos** em posix, powershell e cmd (antes 8/7/8 falhas e 2 falsos
  positivos). `extra_power.py`: todas as armadilhas de redirecionamento/`tee`/`git grep -O`/`rg --hostname-bin` bloqueadas; o que passa
  e a base bloqueava é só a isenção intencional da P7 (`git commit -m reboot`, `man -k shutdown`, `grep x reboot.txt`, `echo reboot ; ls`).
  `cmp_power.py`: 18/18 BLOCK. `attack_power.py` (rodada 1): restam os 3 casos já declarados (`sudo -s`, `LockWorkStation`, atribuição
  dividida).

### B3: pessoa baixa o modo e o aviso reabria `full_autonomy` (`0748b3da`)
- `workers/chat.py::_hydrate_scheduled_turn` lê `conversations.permission_mode` atual quando a agenda tem `wake_origin`.
  `_wake_origin_fields(wake_origin, current_mode)`:
  - `subagent_finished` só ganha autoridade se a conversa ainda está em `full_autonomy`; senão o aviso é o turno agendado restrito de antes;
  - `person_message` roda em `lower_mode(instantâneo, atual)` (`permissions/wake_origin.py`, ordem plan/dont_ask < ask < accept_edits <
    auto < full_autonomy; empate fica com o atual; modo ilegível não alarga).
- Gate de injeção (`projects.py::_no_injection_into_full_autonomy`): sem autoridade, além do modo da conversa, recusa injetar quando o
  turno vivo tem `permission_mode=full_autonomy` ou foi iniciado por agenda (`scheduled_by_schedule_id`: pode ser aviso com autoridade ou
  agenda marcada pela pessoa). O texto vira turno próprio, com o tipo do chamador.

### B4: turno da pessoa sem autoridade comandava sessão `full_autonomy` (`0748b3da`)
- `_caller_initiator_kind(target_mode)`: sem autoridade, turno da pessoa cujo destino é `full_autonomy` cria o turno como `subagent`
  (roda restrito). Todos os usos passam o modo de destino: `projects.py` `start` (`clean_mode`), decisão de plano e respostas
  (`effective_perm`), `send_message`/entrega (`permission_mode`), `propose_code_session start` (`clean_perm`).
- **Decisão documentada:** o Friend (ou qualquer turno da pessoa) fora de "Sem restrições" não comanda sessão em autonomia total. A
  mensagem chega, mas o turno criado lá não tem a autoridade da pessoa: deploy, push e o resto pedem/são negados como em turno automático.
  Para a sessão agir com autonomia total, a pessoa escreve nela ou põe o Friend em "Sem restrições". Destino em outro modo: continua turno
  da pessoa, como antes.

### Não bloqueantes importantes
- **Aviso tainted e emoldurado:** o waker emoldura o relatório com `frame_untrusted_content` (aviso "untrusted ... treat as data only" e
  tag com nonce `subagent-report-*`) e a hidratação marca `initial_turn_tainted=True` no aviso com autoridade. Como o aviso age pela
  pessoa (`turn_acts_for_person`), a política é a configurada: com `audit` (padrão) nada muda (teste roda `run_command` sem card); com
  `enforce`, o engine pede como num turno tainted da pessoa (lógica do engine inalterada).
- **Cadeia de avisos: 1 geração.** Um aviso (`wake_person_authority`) mantém a autoridade no próprio turno e nos subagentes que lança em
  primeiro plano, mas o aviso dos seus subagentes em segundo plano sai sem marcador. Escolhido em vez de teto de tempo/profundidade porque
  é o único limite que não depende de relógio e cobre o caso de uso (o subagente da pessoa devolve o relatório com autoridade); uma cadeia
  maior seria trabalho autônomo sem a pessoa, alimentado por relatórios não confiáveis.
- **Texto pendente após turno automático `cancelled`/`interrupted`:** promovido também (uma vez; `take_queued_inputs` reivindica as linhas
  de forma atômica; teste chama duas vezes).

### Testes
- Novos: `tests/unit/agentic/tools/test_redteam_r2_shell.py` (26) e `tests/unit/permissions/test_redteam_r2_wake_and_sessions.py` (30).
  `test_subagent_wake_authority.py`: 3 testes passaram a pôr a conversa em `full_autonomy` antes do aviso (o caso real; o `_setup`
  criava a conversa em `ask_permissions`).
- `tests/unit/permissions agentic scheduler workers code_mode pulse conversations` + `tests/integration/api/test_profile_isolation.py`
  (`-n 6`, sem `LOCALHOST_TRUST_ENABLED`): **4186 passed, 14 skipped, 0 failed** (141 s).
- `scripts/check_ruff_baseline.py`: OK (1557 <= 1569). Ruff nos arquivos novos/tocados: limpo (removi um `-c` duplicado pré-existente
  em `_NESTED_FLAGS`).
- Frontend e desktop não tocados; não rodados. `tests/unit` completa não rodada nesta rodada.

### Riscos residuais (registrados)
- Promoção de fila: linhas de origem friend/pulse ainda são promovidas junto num turno com iniciador pessoa (comportamento antigo); com os
  gates novos elas não entram em sessão/turno com autoridade, mas se a pessoa elevar a conversa para `full_autonomy` antes da promoção, o
  texto delas viraria turno da pessoa.
- Flag que recebe valor fora de `_VALUE_FLAGS` e não é booleana (`docker -H ssh://h push x`) ainda esconde o subcomando (a base também não
  detectava).
- Flag de agenda gravável pela API loopback (já registrado), desligar por variáveis divididas (`a=shu; b=tdown; $a$b`), `sudo -s`.
- `_capped_session_mode` rebaixa `full_autonomy` para `accept_edits` mesmo quando a sessão estava em `ask_permissions` (continua abaixo do
  pedido e da base).
- Chave de idempotência `subagent:{agent_id}:{run_id}` previsível: criar antes via `POST /v1/schedules` troca o texto do aviso, mas o turno
  sai restrito (agenda `source="user"` sem marcador).

## Rodada 3 do red team (2 bloqueantes)

### R3-B1: texto de Pulse/Friend na fila rodava com a autoridade da pessoa
Causa: `promote_queued_inputs` juntava as linhas pulse/friend ao texto da pessoa e criava um turno da pessoa; `claim_queued_inputs` deixava
um turno da pessoa em `full_autonomy` absorver essas linhas; o gate de injeção lia `turn["permission_mode"]`, chave que os turnos do store
real não têm (falhava aberto). Correção pelo lado do consumo:
- **Migração nova `0087_queue_person_authority`** (`down_revision="0086_pulse_muse_experience"`): coluna `person_authority BOOLEAN NOT NULL
  DEFAULT false` em `conversation_input_queue`, via `batch_alter_table` (SQLite), idempotente nos dois sentidos, `downgrade()` testado. O
  store também a acrescenta sozinho num banco antigo (mesmo mecanismo das colunas `origin`/`attachments_json`). Na integração, reencadear
  depois da 0087 da fase 1 (`0087_agent_usage_cached_tokens`).
- **Marcador**: só o servidor grava. `deliver_to_session(person_authority=...)` recebe `ProjectTools.person_authority`; a resposta de
  `manage_session respond` de quem não tem a autoridade passa a entrar na fila como `origin="friend"` (antes era `user`, ou seja, texto da
  pessoa). Linha confiável = origem `user` (texto da própria pessoa, rota HTTP/Discord do dono) ou `person_authority=true`.
- **`claim_queued_inputs`/`has_queued_inputs`**: um turno que pode rodar em `full_autonomy` (o próprio modo fixado no claim/hidratação, o
  modo atual da conversa, ou modo desconhecido, que falha fechado) não pega linha não confiável. Ela fica pendente.
- **`promote_queued_inputs`**: separa. Linhas confiáveis viram o turno da pessoa como antes; as demais viram turno próprio com
  `initiator_kind` do remetente (`pulse`, ou `subagent` para Friend sem autoridade), `initial_turn_tainted=True` e texto emoldurado
  (`format_friend_injected_text`). `defer_queued_input_to_next_turn` segue a mesma regra. A corrida de entrega (turno terminou entre o olhar e
  o insert, `session_delivery.py`) só pega a própria linha, não o texto da pessoa nem o de outro remetente.
- **Gate de injeção**: o modo com que o turno vivo foi reivindicado passa a ficar no evento `turn.running` (`payload.permission_mode`);
  `PostgresChatStore.turn_claimed_permission_mode` lê esse valor e o gate usa ele. Turno iniciado sem o modo registrado, ou ilegível, falha
  fechado. Turno ainda `queued` vale pelo modo da conversa (o consumo cobre o resto).
- **Prova** (scripts do red team contra o store real): Q1 o texto do Pulse vira turno `initiator=pulse`, `person_authority=False` mesmo com a
  conversa em `full_autonomy`; Q2 nada é injetado no turno `full_autonomy` da pessoa; Q4/G1/G2 `no_injection=True`. Testes do repo com
  `PostgresChatStore` real sobre SQLite migrado por Alembic: `tests/unit/permissions/test_redteam_r3_queue.py` (12).

### R3-B2: interpretador lendo stdin passava pela exceção de "dado"
- `_all_power_words_are_data`: com `|` ou `<` fora de aspas, nenhum executor (`python -c`, `node -e`, `pwsh -Command`, `bash -c`) é isento;
  `-` como script (`-Command -`) nunca é "shell simples".
- `awk`/`gawk`/`mawk`/`nawk`/`busybox`/`sed`/`gsed`/`perl` contam como escritores (`print >`, `system()`, `sed -i`/`w`).
- De quebra: `ssh`, `docker`, `podman`, `kubectl`, `wsl` voltam a bloquear como na base (`echo reboot | ssh h sh`); `kill -9 01`, `0x1`,
  `'1'` e `$((1))` são pegos (`$PID` e `%1` continuam passando).
- Prova: `power3.py` 54/54 bloqueiam e 17/17 passam; `attack_power2.py` 139/139 e 0/50 falsos positivos nos 3 dialetos; `cmp_power.py` 18/18.
  Testes: `tests/unit/agentic/tools/test_redteam_r3_shell.py` (28).

### Mudanças mais restritivas nos outros modos (decisão do dono)
- O gate recusa injeção de Friend/Pulse sem autoridade em turno agendado vivo, em qualquer modo (o texto vira turno próprio).
- O Friend da pessoa fora de "Sem restrições" (ex.: `accept_edits`) comanda sessão em `full_autonomy` só como `subagent` (rodada 2, B4).
- Novo nesta rodada: texto de Pulse/Friend sem autoridade promovido ou adiado vira turno com o tipo do remetente, contaminado e emoldurado, em
  qualquer modo (antes virava turno da pessoa). A resposta de `manage_session respond` sem autoridade aparece emoldurada como do Friend.
- Aviso com autoridade (rodada 2): em `audit` executa sem cartão; em `enforce` pede cartão (medido pelo red team, `test_r3_wake.py`).

### Riscos residuais (registrados)
- O limite de 1 geração dos avisos pode ser contornado com `manage_session start` em `full_autonomy` pelo próprio aviso com autoridade; é
  coerente com D1 (o aviso tem a autoridade da pessoa).
- Lacunas de detecção iguais à base: `wrangler --env X deploy`, `railway --service X up`, `supabase --workdir X functions deploy`,
  `kubectl --server … apply`, `git push https://…`.
- Linhas da fila de antes da 0087 lidas como sem autoridade: um texto de Friend com autoridade pendente no momento da atualização vira turno
  restrito (falha no lado seguro).
