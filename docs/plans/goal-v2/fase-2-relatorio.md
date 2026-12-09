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
