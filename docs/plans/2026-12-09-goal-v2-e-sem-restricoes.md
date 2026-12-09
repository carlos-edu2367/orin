# Goal v2 e "Sem restrições" de verdade: diagnóstico e plano

Data: 09/12/2026. Base: `main` em `82c3a567` (v1.1.1). Escopo: o comando `/goal` e o modo de permissão `full_autonomy` (rótulo "Sem restrições", nome público `bypassPermissions`).

Relatórios brutos da pesquisa (somente leitura):

- Permissões: `.orin/agent-outputs/agent_chat_4891ca7d083a4c90bfc026570cb17136_a2c98ec6909df2114e1d6aa2.md`
- Limites: `.orin/agent-outputs/agent_chat_4891ca7d083a4c90bfc026570cb17136_b7588ead8a6e3c8d7d15b4e6.md`
- Claude Code, agy e Codex: `.orin/agent-outputs/agent_chat_4891ca7d083a4c90bfc026570cb17136_7d838658c5e7b97881eb5c85.md`

## 0. Resumo

- **O `/goal` nunca rodou nesta máquina.** A tabela `pipeline_runs` está vazia. As duas sessões que você começou com `/goal ...` (`chat_7b79…` e `chat_587c…`) mandaram o texto cru para o modelo, porque a tela inicial não interpreta comandos.
- **Dentro do chat, o `/goal` também quebra por quatro motivos:**
  - seu `goal.defaultMaxTokens = 50.000.000` é recusado (o código aceita no máximo 5M);
  - o teto de tokens conta `cache_read` e estoura no primeiro ou segundo turno;
  - a varredura de órfãos dos pipelines marca o goal como interrompido no meio da avaliação;
  - vários tetos fixos encerram ou estacionam a execução.
- **O "Sem restrições" pergunta por desenho.** A guarda de produção do shell diz textualmente que deploy sempre pede confirmação. O engine pergunta antes do bypass para MCP destrutivo e para `requires_human`. O prompt do Code manda o modelo pedir confirmação para push, PR e deploy.
- **Claude Code, agy e Codex fazem o goal como um Stop hook.** O agente continua no mesmo turno, sem teto de turnos ou tokens por padrão. Um prompt diz para não parar para perguntar, a conclusão exige evidência e erros transitórios repetem com backoff.
- **O Orin já tem a peça central.** O `LifecycleBus` aceita assinantes do `Stop`, e um `Stop` bloqueado faz o turno continuar, inclusive no CLI vivo por stdin persistente. Falta usar isso para o goal e tirar os freios.

## 1. Diagnóstico do `/goal`

| # | Defeito | Evidência | Efeito |
|---|---|---|---|
| G1 | `/goal` na tela inicial vira texto para o modelo | `frontend/src/app/Home.tsx:312-357` cria a conversa com o texto cru, sem `parseSlash`; `docs/PIPELINES.md:383` diz que o comando depende da tela de conversa. No banco, `pipeline_runs` está vazio | O controlador nunca roda |
| G2 | `goal.defaultMaxTokens` fora do intervalo quebra o início | `pipelines/settings.py:59-65` não limita o valor; `pipelines/goal.py:396-407` recusa acima de 5.000.000. Seu valor é 50.000.000 | `/goal` sem `--max-tokens` no chat falha com `GOAL_MAX_TOKENS_INVALID` |
| G3 | A contagem de tokens inclui cache | `providers/cli_adapter.py:38-44` (`context_tokens = input + cache_read + cache_creation`); `agentic/native_turn.py:2870-2891`; `pipelines/goal.py:168-178` soma isso para todos os agentes | O teto de 300k estoura no primeiro ou segundo turno |
| G4 | Corrida com a varredura de órfãos | `pipelines/recovery.py:25-44` marca `interrupted` todo run `running` cujo turno terminou; roda em toda passada de recuperação (`workers/publisher.py:299-308`). O turno do goal já está `completed` enquanto o avaliador roda | O goal morre em silêncio depois de uma continuação |
| G5 | Tetos fixos | `pipelines/goal.py:69-71`: 50 turnos, 3 turnos sem ferramenta, 2 falhas do avaliador | Para no meio |
| G6 | Turno não concluído estaciona sem nova tentativa | `pipelines/goal.py:537-538,662-666` | Um erro transitório (idle de 180 s do CLI, retries do provedor) encerra a execução |
| G7 | O hook não roda em exceção nem em recusa | `workers/chat.py:879-899` faz `return` antes do `_run_after_turn` (`:957`); o mesmo vale para `_refuse` (`:1089`) e para o turno pausado que expira (`conversations/chat.py`, ~`:4360`) | O goal fica `running` sem turno e trava novos `/goal` (`GOAL_ACTIVE`) |
| G8 | Adiamento seguido de turno ignorado trava | `pipelines/goal.py:180-194,532,539`: um turno `compact`/`shell` vivo adia a avaliação e depois é ignorado | Ninguém continua o goal |
| G9 | Tetos por turno viram parada | `safetyMaxToolRounds` 500 termina em `waiting_user` (`agentic/runtime.py:4691-4705`, `native_turn.py:4101-4104`). `--max-turns` 200 por mensagem do CLI força mensagem de fechamento (`native_turn.py:3869-3878,4124-4170`). `MAX_BACKGROUND_CONTINUATIONS=12` e `MAX_STOP_CONTINUATIONS=5` (`runtime.py:196-197`). `REPEATED_TOOL_FAILURE` falha o turno | O turno acaba cedo e o goal estaciona |
| G10 | O avaliador é cego | `pipelines/goal_evaluator.py:158-189`: vê só o texto final do último turno e as últimas 40 ferramentas, com 500 caracteres cada. Não tem o veredito "impossível" | `done=false` eterno ou `done=true` precoce |
| G11 | A continuação é uma mensagem sua, em inglês, sem diretiva | `pipelines/goal.py:641-644`: `"Continue working toward the goal: …"`. Nenhuma instrução diz ao agente que ele está num goal | Polui a conversa e o modelo para para perguntar |
| G12 | Discord e mobile não têm `/goal` | O `goal` do Discord (`discord/slash_commands.py:154-180`) e o `PulseGoalsScreen` do mobile são objetivos do Pulse | — |

## 2. Diagnóstico do "Sem restrições"

| # | Ponto | Evidência | Atrito medido no seu banco (317 conversas em `full_autonomy`) |
|---|---|---|---|
| P1 | A guarda de produção do shell sempre pergunta | `agentic/tools/shell/confirmation.py:14-15` ("production effects always need one of the confirmations"), `:192-201`, `:212-318`; classificador em `shell/production.py` (deploy, publish, release, infra, db_write, credentials e nomes de script com deploy/release/publish) | Cards aprovados à mão: `supabase functions deploy` (6), `deploy-swarm.sh`, `publish_release.mjs`, `gh workflow run`, POST na REST do Supabase (3). 11 `CODE_DEPLOY_CONFIRMATION_REQUIRED` e 2 `PERMISSION_PRODUCTION_CONFIRMATION_REQUIRED`. Um card expirou em 300 s no `npx supabase projects api-keys` |
| P2 | O engine pergunta antes do bypass | `permissions/engine.py:549-591`: MCP com `destructiveHint`, ferramenta `requires_human` (`forget_memory`), regras `ask`, comando complexo com regra. O bypass só chega em `:639-640` | — (você não tem regras `allow`/`ask`/`deny` no `settings.json`) |
| P3 | Aprovações embutidas nas ferramentas | `agentic/tools/orin/preview.py:222-256` (confiança da pasta), `plugins_admin.py:25-73`, `skills_admin.py:314,462`, `memory.py:494`, `projects.py:1589` | `preview_start` aprovado à mão em 2 conversas |
| P4 | O prompt manda pedir confirmação | `code_mode/system_prompt.py:156-157` ("need the user's explicit go-ahead", "Never deploy to production without asking"); `:197-204` ("production deploys still need explicit confirmation"); `:229`; prompt de subagente em `agentic/session.py:6768`; legado `code_mode/prompt.py` | O modelo se trava sozinho mesmo quando o engine libera |
| P5 | Turno que não é da pessoa perde a autonomia | `confirmation.py:184-189`; `workers/chat.py:2854-2902`; `agentic/session.py:8969-8985`; subagentes têm `initiator=subagent` e nunca herdam aprovação | 8 `PERMISSION_DENIED_NON_INTERACTIVE`, inclusive em `edit_file` |
| P6 | A UI promete o que não cumpre | `SessionContextPopover.tsx:204` diz "sem confirmação"; `RuntimeSettingsPage.tsx:27` diz "deploy em produção sempre pede confirmação". Quatro rótulos diferentes para o mesmo modo | — |
| P7 | Falso positivo no bloqueio duro | `agentic/tools/_shared.py:164-177` bloqueia `shutdown`, `reboot` e afins como palavra solta, inclusive dentro de mensagem de commit | — |

Nenhum CLI recebe flag de permissão: os três rodam com as ferramentas nativas desligadas e tudo passa pelas ferramentas `mcp__orin__*` (`providers/claude_cli/command.py:756-790`, `codex_cli/command.py:529-543`, `antigravity_cli/command.py:995-1028`). O gargalo está só no Orin.

## 3. Referência: Claude Code, agy e Codex

| | Claude Code 2.1.309 | agy 1.5.27 | Codex 0.167.2 |
|---|---|---|---|
| Mecanismo | Stop hook de sessão do tipo `prompt` | Stop hook (`goal_stop_hook.go`) | Continuações injetadas a cada turno, com ferramentas `get_goal`/`update_goal` |
| Quem decide o fim | Avaliador independente (modelo pequeno, sem ferramentas). Vereditos: atingido, não atingido ou impossível | O próprio agente, pela sentinela `GOAL_COMPLETE`, depois de um checklist obrigatório | O próprio agente, por `update_goal complete`, depois de uma "completion audit" |
| Teto | Nenhum; recomenda pôr o limite na própria condição | Removido na 1.0.14 ("run indefinitely") | Budget só se você pedir; ao estourar, encerra com elegância |
| Prompt inicial | "do not pause to ask the user what to do" | "Do not stop until the task is fully complete" | "Keep the full objective intact … do not redefine success around a smaller task" |
| Erros | Transitório: retry em 60 s, 300 s e 900 s. Irrecuperável: limpa | — | `usage_limited` e `budget_limited` |
| Travamento | Guarda de estagnação sem ferramenta | — | `blocked` só depois de 3 turnos com o mesmo bloqueio |
| Permissão | O goal não muda o modo | O goal não muda o modo | O goal não muda o modo |

## 4. Princípios

1. O goal é uma condição verificável, e a conclusão exige evidência.
2. Não há teto de turnos, tokens ou tempo por padrão. Orçamento só existe se você pedir.
3. O loop roda dentro do turno, como Stop hook: mesmo processo, mesmo cache, sem mensagem falsa de usuário.
4. A diretiva do goal manda não parar para perguntar.
5. Nada morre em silêncio. Erro transitório repete com backoff, limite de assinatura espera o reset e reinício do Orin retoma.
6. O objetivo original é intocável: o agente não pode redefinir sucesso para algo menor.

## 5. Arquitetura alvo do Goal v2

### 5.1 Visão geral

```
/goal <objetivo>   (tela inicial, chat, Discord, mobile, API)
        │
        ▼
GoalService.start ──► conversation_goals (estado durável) ──► primeiro turno
        │
  ┌──────────────────────── dentro do turno ────────────────────────┐
  │ o agente trabalha → tenta parar → GoalStopGate (HookEvent.STOP)  │
  │   • o agente chamou UpdateGoal(complete) com evidência → achieved│
  │   • o agente chamou UpdateGoal(blocked) e o mesmo bloqueio já    │
  │     se repetiu em 3 turnos → blocked + aviso                     │
  │   • há texto seu na fila → deixa parar (a fila vira o próximo    │
  │     turno, e o goal continua nele)                               │
  │   • há trabalho em 2º plano → não cutuca (o runtime já espera)   │
  │   • senão → bloqueia o Stop e injeta a continuação com a         │
  │     auditoria de conclusão → o agente segue no mesmo processo    │
  └──────────────────────────────────────────────────────────────────┘
  GoalIdleWatch: goal ativo e nenhuma ação há N min → cutuca o agente
  (ou abre turno de retomada) e notifica você
        │ o turno acabou sem achieved (falha, prazo, crash, limite de uso, reinício)
        ▼
GoalSupervisor (fora do turno): abre um turno novo de retomada
   • erro transitório: backoff de 1, 5, 15, 30 e 60 min, depois de hora em hora
   • limite da assinatura: agenda para o horário do reset
   • Orin reiniciado: retoma goals ativos sem turno vivo
```

### 5.2 Estado durável: tabela `conversation_goals`

- **Campos.**
  - Identificação e conteúdo: `goal_id`, `user_id`, `conversation_id`, `objective`.
  - Estado e motivo: `state` (`active`, `waiting`, `paused`, `achieved`, `blocked`, `cleared`) e `stop_reason`.
  - Origem: `origin` (`home`, `chat`, `discord`, `mobile`, `api`, `schedule`).
  - Orçamento opcional, todos nulos por padrão: `budget_tokens`, `budget_seconds`, `budget_usd`.
  - Contadores: `iterations`, `turns`, `evaluations`, `eval_failure_streak`, `impossible_streak`, `stall_streak`, `retry_attempt`.
  - Uso real: `input_tokens`, `cache_creation_tokens`, `cache_read_tokens`, `output_tokens`, `cost_usd`.
  - Demais: `last_verdict` (JSON), `next_attempt_at`, `permission_mode_at_start`, `started_at`, `updated_at`, `finished_at`.
- **Índice único parcial:** um goal `active`, `waiting` ou `paused` por conversa. Um `/goal` novo substitui o anterior, que vira `cleared` com motivo `superseded`, como no Claude Code.
- **Diário:** eventos `goal.*` em `conversation_activity_events`, tabela que já existe: `started`, `evaluated`, `continued`, `waiting`, `paused`, `resumed`, `achieved`, `blocked`, `cleared`, `edited`.
- **Por que sair de `pipeline_runs`:** a varredura de órfãos (G4) e o modelo de um run com um turno ligado não servem para um loop que atravessa vários turnos e esperas.
- **Migração:** copia os runs `pipeline_id='goal'` que existirem, mapeando os estados. É idempotente, usa `render_as_batch=True` e tem `downgrade()` testado.

### 5.3 GoalStopGate: o loop dentro do turno

- **Instalação:** em `agentic/session.py:8802`, logo após `_install_hooks()`. Só quando a conversa tem goal `active` e o turno não é de subagente. Assina `HookEvent.STOP` no `LifecycleBus` (`agentic/lifecycle.py:136-169`).
- **Continuação:** um `not_met` devolve `LifecycleDecision(blocked=True, reason=<continuação>)`. O runtime já sabe seguir o mesmo turno:
  - loop clássico: `runtime.py:1975-1992`;
  - CLI nativo: `native_turn.py:4290-4330`, com `handle.send_user` no processo vivo quando há stdin persistente.
- **Contador próprio.** As continuações do goal não entram no `MAX_STOP_CONTINUATIONS=5`, que segue valendo para hooks configurados por você.
- **O estado é relido a cada Stop.** Com `/goal clear` ou `pause`, o gate deixa o turno terminar na próxima parada. "Pausar agora" também cancela o turno.
- **Ajustes de "modo goal" no runtime** (só com goal ativo):
  - `error_max_turns` do CLI (200 chamadas por mensagem): envia uma continuação em vez da `CLOSING_INSTRUCTION` (`native_turn.py:4124-4170`). A mensagem nova zera o contador do CLI.
  - `safetyMaxToolRounds`: vira checkpoint (avalia e segue) em vez de `waiting_user` (`runtime.py:4691-4705`, `native_turn.py:4101-4104`).
  - `MAX_BACKGROUND_CONTINUATIONS` deixa de ter teto.
  - `REPEATED_TOOL_FAILURE`: injeta "mude a estratégia" em vez de falhar o turno.
  - Compactação: quando esgotam as compactações do turno, ou quando o prazo do turno chega (1 h no chat, 24 h no Code), o turno termina limpo ("rollover") e o supervisor abre o próximo com o resumo.
  - A avaliação dentro do Stop não pode disparar o idle timeout do CLI (`claude_cli/native_loop.py:1271-1286,1365-1415`). Precisa de teste específico.

### 5.4 GoalSupervisor: o loop fora do turno

- **Dois gatilhos.**
  - O hook único `pipelines/after_turn.py`, para todos os estados.
  - Um tique de autocura no worker, a cada 30 s junto de `recover_stale`. Ele acha goals `active` sem turno vivo e goals `waiting` com `next_attempt_at` vencido.
- **O hook passa a rodar também em:** exceção do worker (`workers/chat.py:879-899`), `_refuse` (`:1089`) e turno pausado que expira.
- **Classificação do fim de turno:**

| Fim do turno | Ação |
|---|---|
| `completed` sem `achieved` (rollover) | Abre o próximo turno na hora |
| `failed` transitório (idle, 5xx/overloaded, rede, prazo, falha repetida de ferramenta) | `waiting` com backoff (1, 5, 15, 30 e 60 min, depois 60 min fixo). Depois de 8 tentativas seguidas, `paused` com aviso |
| `failed` por limite da assinatura | `waiting` até o reset, lido da mensagem do provedor ou do módulo `quota/`. Sem teto de tentativas |
| `failed` irrecuperável (autenticação, modelo inexistente, disco cheio) | `paused` com aviso |
| `cancelled` pelo botão Parar | `paused`. "Retomar" continua |
| `waiting_user` (pergunta bloqueante, aprovação) | `paused`. Sua resposta retoma sozinha, pelo mecanismo atual de `conversations/chat.py:4717-4727` |

- **Turno de retomada:**
  - Marcado com `turn_kind="goal"`, `initiator_kind="person"` e `goal_id`.
  - O conteúdo é gerado (diretiva, estado e o que falta). Aparece como chip de sistema, não como bolha sua.

### 5.5 Conclusão declarada pelo agente (D3 = C)

Não há avaliador separado. O avaliador atual (`pipelines/goal_evaluator.py`) sai na fase 1.

- **Ferramentas, publicadas só quando a conversa tem goal ativo** (ferramentas `mcp__orin__*`, valem nos três CLIs):
  - `GetGoal`: objetivo, estado, tempo, iterações, uso e o último `UpdateGoal`.
  - `UpdateGoal(status, checklist, summary, blocker?)`:
    - `complete`: exige `checklist` não vazio, um item por requisito do objetivo, cada um com `evidence` concreta (arquivo, comando e resultado, saída de teste). Checklist vazio ou item sem evidência é recusado com o motivo.
    - `blocked`: exige `blocker`. Só é aceito quando o mesmo bloqueio foi declarado em 3 turnos seguidos do goal; antes disso a ferramenta responde "registrado; siga contornando" e o goal continua.
    - Não existe status para "pausar" nem para criar goal: isso é só da pessoa. Nenhuma ferramenta inicia um goal.
- **Auditoria de conclusão,** na diretiva e em toda continuação (texto inspirado no agy e no Codex): reler o objetivo original, listar cada entregável, conferir cada um contra evidência real do estado atual, tratar a conclusão como "não provada" até ter evidência, e não redefinir sucesso em torno de algo menor.
- **Se o agente parar sem `UpdateGoal`,** o goal continua (Stop gate na fase 3; continuação por turno na fase 1).
- **Turno sem progresso** (só texto, sem ferramenta): a continuação seguinte pede "mude a estratégia" e alimenta o vigia de ociosidade (5.10). Nunca para o goal.
- **Registro:** o `checklist` do `complete` vira o cartão "Objetivo cumprido" no banner, com a evidência.

### 5.6 Diretiva do goal

- **No início** (contexto de sistema do turno, não mensagem visível), a diretiva diz:
  - o objetivo, e trabalhar até cumpri-lo com evidência;
  - não parar para perguntar nem pedir confirmação: escolher o caminho mais razoável, registrar a decisão e seguir;
  - não reduzir o objetivo;
  - fazer a auditoria de conclusão: checklist de entregável contra evidência;
  - se algo só você pode fornecer, adiantar o resto e explicar no fim.
- **A cada continuação:** `[Goal] Avaliação #N: ainda não cumprido. Falta: … Tempo: … Siga pelo próximo passo.`, no seu idioma.
- **Reinjeção:** depois de compactação (`PostCompact` vira `additional_context`) e em todo turno de retomada.

### 5.7 Perguntas e aprovações durante o goal

- **`ask_user` não bloqueia.**
  - A pergunta vira cartão e notificação.
  - O agente recebe na hora: "a pessoa não está acompanhando (modo /goal); siga com a opção recomendada; se ela responder, a resposta chega como mensagem".
  - Uma resposta sua depois entra na fila como direcionamento.
  - Pontos de código: `agentic/tools/interaction/ask_user.py` e `native_turn.py:1766-1797,2086-2115`.
- **`ExitPlanMode` em goal no "Sem restrições":** aprovado automaticamente.
- **Goal fora do "Sem restrições":** conforme a decisão D2. Os cards continuam e passam a notificar (push e Discord).

### 5.8 Uso e orçamento

- **Uso real** é `input` não cacheado mais `cache_creation` mais `output`. O `cache_read` fica num campo à parte, só informativo.
- **Persistência do cache:** hoje `conversation_agent_usage` só tem `input_tokens` e `output_tokens` (`persistence/postgres/schema.py:1189-1197`). A migração cria `cached_input_tokens`, e `record_usage` grava `StreamUsage.cached_input_tokens`.
- **Orçamento opcional:**
  - flags: `/goal <objetivo> --budget 2M`, `--time 8h`, `--max-turns N`;
  - ao atingir, encerra com elegância como o Codex: resume o progresso e o que falta, e fica `paused` com motivo `budget`.
- **`goal.defaultMaxTokens`:** vazio passa a ser "sem teto", o novo padrão. Valor fora do intervalo é limitado em vez de quebrar o início (G2).
- **Provedor pago por uso** (OpenRouter, chave de API): o banner mostra o custo real, e o início avisa que não há teto.

### 5.9 Interface

- **Tela inicial:**
  - `/goal <objetivo>` cria a conversa e o goal numa ação só: `POST /v1/conversations` aceita `goal: {objective, budget?}` e grava o goal ligado ao primeiro turno na mesma transação;
  - um chip "Trabalhar até concluir" no composer faz o mesmo sem o comando.
- **Chat:** `/goal <objetivo>` e `/goal status | pause | resume | edit | clear`, com autocompletar no menu de comandos.
- **Banner v2:**
  - mostra objetivo, estado, tempo decorrido, iterações, turnos, uso real (sem "restam" quando não há teto), a última avaliação com a lista "Falta" e a próxima tentativa quando `waiting`;
  - botões Pausar, Retomar, Editar e Encerrar;
  - cartão "Objetivo cumprido" com a evidência e "Continuar mesmo assim".
- **Linha do tempo:** as continuações aparecem como chips de sistema, nunca como mensagens suas.
- **Notificações** (push, Central de Atividade, Discord opcional): `achieved`, `blocked`, `paused` e `waiting` por limite de uso.
- **i18n pt-BR/en** de todos os estados e motivos. Hoje `features/pipelines/format.ts:44-60` não cobre `waiting_user` nem `turn_failed`.

### 5.10 Vigia de ociosidade (D4)

- **Configuração:** `goal.idleNudgeMinutes` (só usuário, padrão 10, mínimo 2).
- **Roda no tique de recuperação do worker** (`workers/publisher.py:recover_once`, a cada 15 s).
- **Goal ativo com turno vivo sem nenhum evento de ferramenta há N min** (e sem ferramenta em voo, aprovação pendente nem subagente rodando):
  - injeta no turno vivo uma mensagem de direcionamento ("[Goal] Nenhuma ação há N min. Retome pelo próximo passo do objetivo; se travou, mude a estratégia."), pelo mesmo caminho da fila de mensagens;
  - notifica você (Central de Atividade e push; Discord se ligado).
- **Goal ativo sem turno vivo e sem retomada agendada:** abre um turno de continuação na hora e notifica.
- **Repetição:** no máximo uma cutucada por janela de N min; depois de 3 cutucadas seguidas sem nenhuma ação, só notifica (sem parar o goal) até haver atividade.
- **Evento:** `goal.idle_nudged`, visível na linha do tempo como chip de sistema.

## 6. "Sem restrições" honesto

Regra única: em `full_autonomy`, quando a autoridade vem de você, nada pede confirmação. Isso vale para:

- o seu turno;
- o turno de goal;
- o subagente de um desses turnos;
- o Discord da conta dona.

Continua valendo, conforme a decisão D1:

- suas regras `deny`/`ask` explícitas e a política `permissions.disableBypassPermissionsMode`;
- o bloqueio de comandos que derrubam a máquina (`_BLOCKED_COMMAND`), com o falso positivo corrigido para só valer no início de um comando;
- o confinamento de pasta em servidor compartilhado (sem `host_folders`);
- nunca imprimir nem registrar segredo;
- o taint `enforce` em turnos do Pulse. Seus turnos usam `audit`, que não pergunta.

Mudanças:

1. **Guarda de produção.** `shell/confirmation.py:_blocked_actions` (`:192-201`): com sua autoridade em `full_autonomy`, não bloqueia `production_actions` nem `publish_actions`. Grava um evento de auditoria `permission.production_action`, visível na atividade.
2. **Engine.** `permissions/engine.py:549-579`: em `FULL_AUTONOMY` com sua autoridade, `destructiveHint` e `requires_human` viram allow (camada `full_autonomy`), com auditoria.
3. **Aprovações embutidas.**
   - `preview_start` confia na pasta sozinho e grava a confiança.
   - `install_plugin`/`uninstall_plugin`, `create_skill`/`edit_skill`, `forget_memory` e `propose_code_session`/`manage_session` executam direto, com evento.
   - `configure_mcp` só pede quando falta um segredo que o agente não tem. Num goal, isso vira pergunta não bloqueante.
4. **Autoridade herdada.**
   - Turno de goal: `initiator_kind="person"` mais `goal_id`.
   - Subagente de um turno seu em `full_autonomy`: herda a autoridade. Hoje cai em card (`confirmation.py:170-181`, `agentic/session.py:6771-6787`).
   - Discord da conta dona: conta como pessoa.
   - Agenda: só com a opção explícita "rodar com autonomia total", marcada por você na UI. Agenda criada pelo modelo (`CronCreate`) nunca herda.
5. **Prompt.**
   - `render_code_system_prompt` passa a receber o modo. Em `full_autonomy`, a seção "Safety and reversibility" diz: "autonomia total; não peça confirmação para push, PR, deploy, migração, publicação ou ação destrutiva que a tarefa pede; aja e relate; evite perda irreversível de dados que a tarefa não pediu".
   - Ajustar `_mode_text` (`:197-204`), a linha de push (`:229`), o prompt de subagente (`session.py:6768`) e a mensagem de recusa (`confirmation.py:307-311`).
   - Remover o legado `code_mode/prompt.py`, que só um teste usa.
6. **UI.**
   - Um rótulo só, "Sem restrições", com descrição honesta e a lista do que ainda vale.
   - O painel de atividade lista as ações de produção executadas.
   - Telas: `SessionContextPopover.tsx`, `RuntimeSettingsPage.tsx`, `api/codeMode.ts`, `PermissionsSimulatorPanel.tsx`, `CodeSessionProposalCard.tsx`, `CustomAgentsSection.tsx`.

## 7. Fases

Cada fase entrega algo sozinha, e nada de uma fase é descartado na seguinte. As fases 1 e 2 mexem em arquivos diferentes e podem correr em paralelo, em worktrees irmãs (`../orin-<nome>`, branch `fix/...`).

### Fase 1: destravar o `/goal` atual (pequena)

- **Backend:**
  - G2: limitar `goal.defaultMaxTokens`; vazio = sem teto (novo padrão).
  - G3: contagem real com coluna `cached_input_tokens` (migração `0087`).
  - G4: `recovery.py` ignora `pipeline_id='goal'`.
  - G5: sem teto de turnos; `no_progress` vira "mude a estratégia".
  - D3: sai o avaliador; entram `GetGoal`/`UpdateGoal` (5.5) e a auditoria de conclusão na continuação.
  - G6, G7 e G8: o hook roda em todos os caminhos terminais, o tique de autocura entra em `publisher.recover_once` e há retry com backoff.
  - D4: vigia de ociosidade (5.10).
  - G11: diretiva e continuação no seu idioma, marcadas como continuação de goal (não como mensagem sua).
- **Frontend:**
  - G1: `/goal` na tela inicial (criação da conversa já com o goal, numa ação só).
  - Estados e motivos traduzidos; banner sem "restam" quando não há teto; cartão "Objetivo cumprido" com o checklist.
- **Aceite:**
  - Com o seu `settings.json` atual, `/goal` digitado na tela inicial cria o goal e roda pelo menos 3 turnos até o agente chamar `UpdateGoal(complete)` com evidência.
  - `UpdateGoal(complete)` sem evidência é recusado e o goal continua.
  - Sobrevive a uma falha simulada do provedor.
  - O vigia cutuca um goal parado e notifica.
  - O banner mostra tokens sem cache.

### Fase 2: "Sem restrições" honesto (paralela à 1)

- **Escopo:** os itens 1 a 6 da seção 6 e a correção de P7.
- **Aceite:**
  - Em `full_autonomy`, rodam sem nenhum card: `supabase functions deploy`, `gh workflow run`, `npm publish`, `vercel --prod`, `curl -X POST` na REST do Supabase, MCP destrutivo, `preview_start` em pasta nova e `forget_memory`.
  - Regras `deny` continuam bloqueando.
  - `disableBypassPermissionsMode` continua rebaixando o modo.
  - Agenda criada pelo modelo não herda a autonomia.

### Fase 3: Goal v2, o núcleo novo (grande)

- **Dados:** migração `0088_conversation_goals`, que copia os goals antigos.
- **Pacote novo `src/agentos/goals/`:**
  - `store.py`;
  - `service.py`: start, pause, resume, edit, clear, status;
  - `supervisor.py`: backoff, espera do limite de uso, retomada após reinício;
  - `stop_gate.py`;
  - `tools.py`: `GetGoal`/`UpdateGoal`, movidas da fase 1;
  - `idle_watch.py`: o vigia da fase 1, movido;
  - `directive.py`: prompts em i18n;
  - `usage.py`.
  - Os módulos entram em `packaging/orin.spec`.
- **Runtime:** os ajustes de modo goal (5.3) em `native_turn.py` e `runtime.py`, mais o rollover.
- **Perguntas:** `ask_user` não bloqueante no goal (5.7).
- **API:**
  - `GET/POST/PATCH /v1/conversations/{id}/goal`, `/goal/pause`, `/goal/resume` e `/goal/clear`; as rotas atuais ficam como apelidos;
  - criação com `goal` em `POST /v1/conversations`;
  - todas classificadas em `tests/integration/api/test_profile_isolation.py`.
- **Frontend:** banner v2, chips, notificações, chip "Trabalhar até concluir" e subcomandos.
- **Saída do código antigo:** `pipelines/goal.py` e `goal_evaluator.py` viram finos repasses para `agentos.goals` e depois são removidos.
- **Aceite:**
  - Um goal no Claude CLI com stdin persistente segue no mesmo processo por pelo menos 5 avaliações, sem nenhuma mensagem de usuário nova.
  - Reiniciar o Orin no meio retoma o goal.
  - Um limite de uso simulado espera o reset e continua.
  - Uma pergunta do agente não para o goal.
  - O goal só termina por `UpdateGoal(complete)` com evidência, `blocked` aceito, erro irrecuperável ou ação sua.

### Fase 4: canais e agendas (média)

- **Discord:** comando próprio. O nome `goal` já é dos objetivos do Pulse, então fica a definir: `/meta` ou subcomando.
- **Mobile:** iniciar e acompanhar o goal no chat.
- **Agendas:** goal agendado com a opção explícita de autonomia total.

Processo sugerido, o mesmo da Onda OpenBot: um implementador por fase, um commit por etapa, red team revisando a fase inteira até zerar os bloqueantes. Nada vai para a `main` sem o seu ok.

## 8. Testes e invariantes

- **Goal:**
  - Reescrever `tests/unit/pipelines/test_goal_controller.py` para o comportamento novo; `test_goal_evaluator.py` sai junto com o avaliador.
  - Testes novos:
    - `UpdateGoal`: `complete` sem evidência recusado, com evidência conclui; `blocked` só aceito na 3ª repetição; ferramentas ausentes sem goal ativo;
    - vigia de ociosidade: cutucada, notificação e limite de repetição;
    - tela inicial cria e inicia;
    - contagem sem cache;
    - corrida com a varredura;
    - hook após exceção do worker;
    - backoff;
    - espera de limite de uso;
    - Stop gate continuando no mesmo turno, no loop clássico e no CLI com stdin persistente;
    - `error_max_turns` em modo goal;
    - `ask_user` não bloqueante;
    - avaliação sem disparar o idle do CLI.
- **Permissões que mudam:**
  - `tests/unit/agentic/tools/test_production_confirmation.py:196-201`
  - `tests/unit/permissions/test_mcp_annotations_policy.py:225-248`
  - `test_round1_taint_and_requires_human.py`
  - `tests/unit/agentic/test_agent_tools_mcp.py:1084-1100`
  - `test_non_interactive_ask.py`
  - `test_preview_workspace_trust.py`
  - `test_code_prompt.py`
  - `test_orin_code_phase_a.py:200`
  - frontend: `ToolPermissionCard`, `SessionContextPopover`, `codeFlowFixes` e `WorkspaceTrustCard`.
- **Permissões que continuam valendo:**
  - `test_engine.py` (deny)
  - `test_path_meanings.py`
  - `test_w6_r4_*` (política de bypass)
  - `test_taint.py` (Pulse)
  - `test_subagent_same_freedom.py`
- **Invariantes do `AGENTS.md`:**
  - Alembic com um único head (`0087`, depois `0088`), migrações idempotentes, compatíveis com SQLite e com `downgrade` testado.
  - Rotas novas classificadas.
  - `packaging/orin.spec` coberto.
  - `design-guard.test.ts`.
  - Versões alinhadas na release.
- **Comandos:** os do `AGENTS.md` (unit, isolamento de perfil, ruff baseline, frontend typecheck/lint/vitest, desktop, `alembic heads`).

## 9. Riscos

- **Goal sem teto em provedor pago por uso:** o custo real fica visível, com aviso no início e orçamento opcional.
- **"Sem restrições" sem freio para produção:** é uma escolha sua (D1). Toda ação de produção fica registrada e visível.
- **Prompt injection num goal sem supervisão:** o taint segue auditando, e conteúdo web ou MCP segue marcado como dado não confiável. Um goal nunca nasce de texto do modelo, só de comando seu.
- **Turno muito longo dentro do Stop gate:** o rollover pelo supervisor evita estourar o prazo e o contexto.
- **Loop infinito sem progresso:** conforme a decisão D4.

## 10. Decisões

Decididas por Carlos em 09/12/2026.

| # | Pergunta | Decisão |
|---|---|---|
| D1 | O que ainda vale no "Sem restrições" | **A.** Liberar tudo e manter só o essencial da seção 6 |
| D2 | Goal numa conversa fora do "Sem restrições" | **A.** O banner oferece a troca uma vez; se recusada, os cards continuam e notificam (push e Discord) |
| D3 | Quem decide que o goal terminou | **C.** O próprio agente, pela ferramenta `UpdateGoal` (`status: complete`), depois de uma auditoria de conclusão com evidência (modelo agy/Codex). **Não há avaliador separado**; ver 5.5 |
| D4 | Quando o goal para sozinho | **A + vigia de ociosidade.** Sem teto de tokens, turnos ou tempo. Para só em: cumprido, `blocked` declarado pelo agente depois de 3 turnos com o mesmo bloqueio, erro irrecuperável ou ação sua. Se o agente ficar muito tempo sem ações, o Orin o cutuca para voltar a trabalhar e avisa você; ver 5.10 |
