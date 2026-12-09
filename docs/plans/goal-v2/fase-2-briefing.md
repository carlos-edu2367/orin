# Fase 2: "Sem restrições" honesto (briefing do implementador)

Worktree: `C:/Users/User/Documents/GitHub/Carlos/orin-sem-restricoes`, branch `fix/sem-restricoes`, base `82c3a567`.
Plano completo (leia antes, seções 2, 6, 7 "Fase 2" e 10): `docs/plans/2026-12-09-goal-v2-e-sem-restricoes.md` (já copiado na worktree).
Mapa de permissões com arquivo:linha (leia inteiro): `C:/Users/User/Documents/GitHub/Carlos/orin/.orin/agent-outputs/agent_chat_4891ca7d083a4c90bfc026570cb17136_a2c98ec6909df2114e1d6aa2.md`.

## Regras

- Trabalhe só nesta worktree. Nunca toque em `../orin` (a main) nem em `../orin-goal-fase1` (a fase 1 roda em paralelo lá e mexe em `pipelines/goal.py`, `workers/chat.py` no hook pós-turno, `workers/publisher.py` e `features/pipelines/`; evite esses trechos).
- Python: `.venv/Scripts/python.exe` da worktree. Frontend: `frontend/node_modules` da worktree.
- Um commit local por etapa (`fix(permissions): ... (fase 2, etapa N)`). Sem push, sem rebase.
- Siga o `AGENTS.md` (segurança: segredos só via `ProviderSecretCipher`, nada de `shell=True`; `design-guard.test.ts`; rotas novas classificadas).
- Confira as linhas citadas contra o código atual antes de cada etapa.
- Progresso em `docs/plans/goal-v2/fase-2-relatorio.md` depois de cada commit.

## Decisão do dono (D1 = A, não reabra)

Em `full_autonomy`, quando a autoridade vem da pessoa, **nada pede confirmação**: deploy, banco de produção, credenciais, publish, release, infra, push, PR, MCP com `destructiveHint`, `forget_memory`, plugins, skills, preview em pasta nova, propostas de sessão.

Continua valendo, e há testes que precisam seguir passando:
- regras `deny` e `ask` **explícitas** da pessoa/admin/CLI e a política `permissions.disableBypassPermissionsMode`;
- o bloqueio duro de comandos que derrubam a máquina (`_BLOCKED_COMMAND`);
- o confinamento de pasta em servidor compartilhado (sem `host_folders`);
- segredos nunca impressos/registrados; `configure_mcp` ainda mostra o card **só** quando falta um segredo que o agente não tem;
- taint `enforce` em turnos do Pulse e em turnos não-pessoa contaminados;
- turnos agendados criados pelo modelo (`CronCreate`), Pulse e pipelines **não** herdam a autonomia.

## "Autoridade da pessoa"

Crie um helper único (ex.: `agentos/permissions/authority.py`) usado por todas as etapas. É verdadeiro quando o modo efetivo é `full_autonomy` e:
- `initiator_kind == "person"` (inclui turnos do `/goal`, que rodam como pessoa); ou
- é subagente de um turno com essa autoridade (propague uma flag explícita do pai para o filho em `agentic/session.py`, ~`:6771-6787` e `:7321`; não confie só no modo); ou
- turno do Discord vindo da conta dona da conversa (confira como o bridge marca o iniciador e o dono; se não der para provar que é o dono, fica falso); ou
- agenda com a opção explícita "Rodar com autonomia total" marcada pela pessoa na UI (gravada em `schedules.policies`; a API só aceita a flag em agenda criada pela pessoa, nunca em `source="cron"`).

## Etapas

1. **Helper de autoridade e herança** (acima), com testes, incluindo os casos negativos (Pulse, cron, pipeline, Discord de outra pessoa).
2. **Guarda de produção do shell.** `agentic/tools/shell/confirmation.py:_blocked_actions` (`:192-201`): com autoridade, não bloqueia `production_actions` nem `publish_actions`. Registre um evento de auditoria `permission.production_action` (rótulos das ações, sem argumentos com segredo) visível na atividade. Atualize o docstring (`:14-15`) e a mensagem de recusa (`:307-311`) para os modos que ainda perguntam.
3. **Engine.** `permissions/engine.py:549-579`: em `FULL_AUTONOMY` com autoridade, `destructiveHint` e `requires_human` viram `allow` na camada `full_autonomy`, com auditoria. Regras `ask`/`deny` explícitas continuam antes. O engine recebe `initiator_kind`; passe a autoridade pelo caminho mais limpo (sem duplicar a regra em dois lugares).
4. **Aprovações embutidas nas ferramentas,** com autoridade:
   - `agentic/tools/orin/preview.py:222-256`: confia na pasta sozinho, grava no `WorkspaceTrustStore` e emite evento;
   - `plugins_admin.py` (`install_plugin` sem card; `uninstall_plugin` sem exigir `confirmed`), `skills_admin.py` (`create_skill`/`edit_skill` aplicam direto), `memory.py` (`forget_memory`), `projects.py` (`propose_code_session`/`manage_session` executam direto) — todos com evento de auditoria;
   - `tools/mcp/admin.py` (`configure_mcp`): só card quando falta segredo.
5. **Prompts.** `code_mode/system_prompt.py`: `render_code_system_prompt` passa a receber o modo (ajuste `CodePromptOptions` e a chamada em `agentic/session.py`, perto de `:8369`). Em `full_autonomy`, a seção "Safety and reversibility" diz que a autonomia é total: não pedir confirmação para push, PR, deploy, migração, publicação ou ação destrutiva que a tarefa pede; agir e relatar; evitar perda irreversível de dados que a tarefa não pediu; nunca expor segredos. Os outros modos mantêm o texto atual. Ajuste `_mode_text` (`:197-204`), a linha de push (`:229`), o prompt de subagente (`agentic/session.py:6768`) e o texto de `providers/claude_cli/native_loop.py:83` se precisar. Remova o legado `code_mode/prompt.py` e o export/teste que só ele usa. Cuidado com o snapshot do prompt (`systemPromptSnapshot`) e testes de cabeçalho.
6. **Falso positivo do bloqueio duro (P7).** `agentic/tools/_shared.py:164-177`: `shutdown|reboot|halt|poweroff` só bloqueiam como **comando** (início de segmento, depois de `;`, `&&`, `||`, `|`, ou dentro de `sudo`/`bash -c`), nunca dentro de string como `git commit -m "reboot"`. Teste os dois lados.
7. **UI.** Um rótulo só, "Sem restrições", em todas as telas (`SessionContextPopover.tsx`, `RuntimeSettingsPage.tsx`, `api/codeMode.ts`, `PermissionsSimulatorPanel.tsx`, `CodeSessionProposalCard.tsx`, `CustomAgentsSection.tsx`), com descrição honesta e a lista curta do que ainda vale. A atividade mostra as ações de produção executadas (evento da etapa 2). Na página de agendas, a opção "Rodar com autonomia total" (só para agendas da pessoa), com explicação. Siga o i18n e o design-guard.
8. **Testes.** Atualize os que fixavam o comportamento antigo (lista na seção 8 do plano e no relatório de permissões, seção (d)): `test_production_confirmation.py`, `test_mcp_annotations_policy.py`, `test_round1_taint_and_requires_human.py`, `test_agent_tools_mcp.py`, `test_non_interactive_ask.py`, `test_preview_workspace_trust.py`, `test_code_prompt.py`, `test_orin_code_phase_a.py`, e os do frontend. Mudança de expectativa só onde a decisão D1 manda; cada teste negativo (deny, disableBypass, Pulse, cron, outra conta) tem de continuar passando ou ganhar equivalente.

## Aceite

Em `full_autonomy` com autoridade da pessoa, rodam sem nenhum card: `supabase functions deploy x`, `gh workflow run`, `npm publish`, `vercel --prod`, `curl -X POST` na REST do Supabase, MCP com `destructiveHint`, `preview_start` em pasta nova, `forget_memory`, `git push`, `gh pr create`. Regra `deny` continua bloqueando. `disableBypassPermissionsMode` continua rebaixando. Agenda do modelo e Pulse não herdam. Subagente de turno da pessoa herda.

## Verificação final (rode tudo e cole os resultados no relatório)

- `.venv/Scripts/python.exe -m pytest tests/unit -q -p no:cacheprovider` (as 2 falhas de ambiente `gemini-4-argon-high` são conhecidas; qualquer outra precisa ser explicada)
- `.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py -q -p no:cacheprovider`
- `.venv/Scripts/python.exe scripts/check_ruff_baseline.py`
- frontend: `npm run typecheck`, `npm run lint`, `npx vitest run`
- desktop, se tocar em `desktop/`: `node --check desktop/electron/main.cjs` e `npm test` em `desktop`

Termine com: lista de commits, testes e resultado, o que ficou de fora e por quê.
