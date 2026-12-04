# Plano Tático — Onda 2 (Orin 1.0.0): Motor Backend do Pulse (`agentos.pulse`), Idioma Livre Universal (`<LanguagePolicy>`) e Evolução Proativa do `Orin Auto`

**Status:** Aprovado pelo Red Team (`VEREDICT: APPROVED` — revisão v4)  
**Base de código:** `v0.14.2` + Onda 1 concluída (head Alembic `0081_server_devices_invites_and_shared_pool`, `Ruff baseline OK`, `test_profile_isolation.py` verde)  
**Referências canônicas:**
- [`../01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md`](../01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md)
- [`../05-DISCORD-2.0-E-CANAIS-PROATIVOS.md`](../05-DISCORD-2.0-E-CANAIS-PROATIVOS.md)
- [`../06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md`](../06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md)
- [`../07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md`](../07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md)

---

## 0. Objetivos, Escopo e Invariantes Não-Negociáveis

A Onda 2 entrega o motor cognitivo, linguístico e de persistência do **Pulse** no backend Python (`src/agentos/`), substituindo internamente o antigo **Orin Friend** sem quebra de retrocompatibilidade e removendo definitivamente o acoplamento a `pt-BR` hardcoded do runtime:

1. **Migração Sem Perda (`0082_pulse_core_and_friend_migration.py`)**:
   - Head linear estrito descendente de `0081_server_devices_invites_and_shared_pool`.
   - Cria todas as tabelas do domínio Pulse (`pulse_instances`, `pulse_objectives`, `pulse_initiatives`, `pulse_observation_cursors`, `pulse_feedback_signals`, `pulse_preference_weights`, `pulse_events`, `user_language_preferences`), estende `friend_session_watches` com `pulse_id` e `initiative_id`, migra automaticamente todas as linhas existentes de `user_friend_personas` para o Pulse Principal (`is_primary = True`, `slug = "main"`), preserva `display_name` customizado, converte `orb_theme` -> `mascot_family="orb"` + paleta equivalente, vincula `primary_conversation_id` e atualiza `friend_session_watches.pulse_id`.
   - **Zero I/O de disco na migração Alembic**: a cópia idempotente de `<user_dir>/friend/SOUL.md` para o caminho isolado do Pulse Principal ocorre exclusivamente em runtime no `PulseSoulSync`.
   - `downgrade()` 100% reversível com ordem estrita de remoção compatível com SQLite `PRAGMA foreign_keys=ON` (`render_as_batch=True`) e PostgreSQL.
2. **Arquitetura Universal de Idiomas (`src/agentos/i18n/` + `<LanguagePolicy>`)**:
   - Separação estrita entre `ui_locale` (`"en"` canônico + `"pt-BR"`) e `effective_response_language` (qualquer idioma humano / BCP-47, ex.: `"en"`, `"pt-BR"`, `"es"`, `"ja"`, `"fr"`, `"de"`, `"ko"`, `"zh-CN"`, `"ar"`, `"hi"`, ou `"auto"`).
   - Funciona tanto em **modo servidor** (tabela `users`) quanto em **modo local** (`user_id = "local-user"` sem linha em `users`) via `UserLanguageStore` respaldado por `user_language_preferences` + sincronização com `users`.
   - Remoção completa de `pt-BR` hardcoded nos prompts e mensagens do runtime (`prompts.py`, `session.py`, `friend_persona.py` / `pulse/persona.py`, `live_voice/*`, `pipelines/goal.py`, `pipelines/goal_evaluator.py`, `pipelines/service.py`, `pipelines/events.py`, `discord/bridge_service.py`, `discord/formatter.py`, `discord/rest_client.py`, `discord/audio_transcriber.py`, `accounts/store.py`).
   - Tools nativas `set_language_preference`, `declare_pulse_objective` e `list_pulse_objectives` em `src/agentos/agentic/tools/orin/pulse.py` (mantendo `src/agentos/agentic/agent_tools.py < 1700` linhas — +2 linhas apenas).
3. **Motor Proativo Multi-Pulse (`src/agentos/pulse/`)**:
   - Topologia `1 Pulse Principal + N Pulses Extras` por `user_id` com 6 Templates Prontos Zero-Config (`personal`, `business`, `research`, `creative`, `finance`, `engineering`) e criação livre em 1 frase (`from_prompt`).
   - Ciclo Cognitivo Auditável de 6 Etapas: **Observe (Zero-LLM Delta Gate)** -> **Reflect (Incremental + Deep + `daily_digest`)** -> **Decide (Matriz 7 Critérios + Contenção + Deduplicação + Quiet Hours + Log Auditável)** -> **Plan** -> **Act/Orchestrate (`initiator_kind = "pulse"`, worktree dedicada `pulse/<slug>`)** -> **Learn (`pulse_feedback_signals` + `pulse_preference_weights`)**.
   - **Invariantes de segurança absolutos:**
     - Zero chamadas de LLM quando `delta == 0`.
     - Objetivos inferidos (`source_kind="inferred"`) entram **obrigatoriamente** como `status="suggested"` (carregando flag `tainted`) e nunca autorizam execução autônoma antes de confirmação humana.
     - **Taint Propagation (`src/agentos/permissions/taint.py`)**: qualquer delta vindo de monitores externos, turnos com ferramentas externas não-confiáveis (`UNTRUSTED_EXTERNAL_TOOLS`) ou conteúdo textual de arquivos/repositórios externos marca o contexto/objetivo/iniciativa como `tainted=True` e recebe `frame_untrusted_content(...)` no prompt. Uma iniciativa `tainted=True` **jamais** dispara ferramentas `network`, `mcp` ou `mutates` (nem em Nível 2, nem em Nível 3/4) antes de aprovação humana explícita via `POST /v1/pulses/initiatives/{initiative_id}/decision` (com escopo `pulse:approve`). Ao ser orquestrada, a flag `initial_turn_tainted=True` é hidratada em `workers/chat.py` (via consulta a `pulse_initiatives.tainted` por `orchestrated_conversation_id` e/ou coluna `conversation_turns.initial_turn_tainted`), repassada em `session.py:8836` (`initial_turn_tainted=bool(self.turn.get("initial_turn_tainted"))`), preservada via OR lógico em `session.py:8896` (`toolset.set_turn_tainted(bool(self.turn.get("initial_turn_tainted")) or is_turn_tainted(history, ledger))`) e com `taint_policy="enforce"` forçado em `session.py:8838` e `:5088` (subagentes) sempre que `initiator_kind == "pulse"` (independente do default `"audit"`).
     - **Blindagem de turnos `initiator_kind="pulse"`**: em `ChatWorker._hydrate_code_mode` e `_hydrate_scheduled_turn`, `TurnSession` (`session.py:8842-8850`) e `shell/confirmation.py:172-186`, qualquer turno com `initiator_kind != "person"` força `interactive_permissions=False`, `code_mode_permits_push=False` e `code_mode_permits_pr=False` (mesmo sob `permission_mode == "full_autonomy"`, fazendo `_permits_full_autonomy(toolset)` retornar `False` quando `getattr(toolset, "_initiator_kind", "person") != "person"`), impedindo `git push` ou abertura automática de PR.
     - Aprendizado (`pulse_preference_weights`) ajusta **somente** relevância, frequência e estilo — **jamais** eleva `autonomy_level` nem altera `PermissionEngine`.
     - Isolamento multi-perfil absoluto: todo acesso cross-profile a `pulse_id`, `objective_id`, `initiative_id` ou `scoped_project_ids` retorna `404`; em modo servidor (`profile_files=True`), `SOUL.md`, `FilesAndProjectsCollector` e `PulseOrchestrator` operam estritamente dentro da jaula do perfil (`orin_paths().user_root(user_id)` / `resolve_inside(root, rel)` + travessia `os.walk(..., followlinks=False)` rejeitando `entry.is_symlink()`) e qualquer operação Git roda confinada ao `ProfileSandboxManager` com `-c core.hooksPath=/dev/null -c core.fsmonitor=false`.
4. **Evolução do Roteador `Orin Auto`**:
   - Extensão de `src/agentos/shared_pool/auto_router.py` e `store.py` para tiers proativos (`"pulse_reflect"`, `"pulse_deep"`, `"voice_stt"`, `"voice_tts"`) com `SHARED_VOICE_PROVIDERS` alinhado a `SUPPORTED_SHARED_POOL_PROVIDERS` (incluindo `elevenlabs` e `cartesia`), checagem de `QuotaSnapshotStore.latest(user_id, normalized_provider)` (`used_percent >= 85.0` quando `resets_at is None or resets_at > now`) e contabilização obrigatória via `SharedPoolBudgetService.record_usage(..., cost_usd=...)` no `PulseEngine` sempre que `route.source == "shared_pool"`.
5. **Contratos REST, Escopos, SSE Global e Aliases de Depreciação**:
   - Todas as **14 rotas `/v1/pulses/*`** registradas com classificação obrigatória em `tests/integration/api/test_profile_isolation.py`.
   - Alinhamento completo de escopos (`pulse:read`, `pulse:interact`, `pulse:approve`, `code:full`, `api`) em `session_security.py`, `pulse_routes.py`, `gateway.py` (permitindo `pulse:interact` ao enviar mensagens em conversas `mode in {"pulse", "friend"}`) e `friend_routes.py`.
   - Eventos `pulse.*` no SSE Global (`/v1/events/global`) via high-water cursor `last_pulse_event_id` na tabela `pulse_events` + `get_activity_signal_bus().notify(f"user:{user_id}")` (latência < 1s) + pruning periódico no `scheduler.py`.
   - Aliases legados `/v1/friend/*` e `/v1/conversations/friend/ensure` delegando ao Pulse Principal com cabeçalho `Deprecation: true` e `Link: </v1/pulses>; rel="successor-version"`.

---

## 1. Diagnóstico de Pontos Críticos do Código Atual (Incorporados na Onda 2)

| # | Localização Atual | Problema Real Encontrado | Solução na Onda 2 |
| --- | --- | --- | --- |
| **W2-D1** | `src/agentos/memory/friend_persona.py:355-361` & `src/agentos/memory/consolidation.py` | `soul_file_path(user_id)` ignora `user_id` (`_ = user_id`), gravando `SOUL.md` em `orin_user_dir()/friend/SOUL.md` compartilhado entre perfis em modo servidor; `autoDream` lê esse mesmo path legado. | `src/agentos/pulse/soul_sync.py` isola por perfil: em `profile_files=True` grava em `orin_paths().user_root(user_id) / "pulses" / slug / "SOUL.md"` com validação anti-traversal; em modo local grava em `<user_dir>/pulses/<slug>/SOUL.md` com cópia idempotente do antigo `friend/SOUL.md` na primeira leitura de `slug="main"`. `FriendPersonaStore.soul_file_path(user_id)` e `consolidation.py` passam a delegar para o path isolado. |
| **W2-D2** | `src/agentos/agentic/agent_tools.py` (`1.688` linhas) | `tests/unit/agentic/tools/test_split.py:76-78` exige `< 1700` linhas e `AgentToolset` não possui `self._engine`. | Novas tools (`set_language_preference`, `declare_pulse_objective`, `list_pulse_objectives`) ficam em `src/agentos/agentic/tools/orin/pulse.py`, resolvendo `Engine` via `getattr(self._chat_store, "_engine", None) or getattr(self._project_store, "_engine", None)`. Em `agent_tools.py`, adiciona-se **apenas +2 linhas** (1 import + 1 mixin em `AgentToolset`, total `1.690 < 1700`) e atualiza-se `FAMILIES` em `test_split.py`. |
| **W2-D3** | `workers/chat.py:2759-2837`, `session.py:1765,8836-8896`, `shell/confirmation.py:172-186`, `runtime.py:3997-4010`, `native_turn.py:1634-1702`, `gateway.py:201,303`, `conversations/chat.py:1454,1474,1918,2514,2884,2952`, `tools/orin/projects.py` | `_hydrate_code_mode` testa apenas `scheduled_by_schedule_id`; `session.py:8842-8850` e `shell/confirmation.py:172-186` liberam `push`/`pr` sob `full_autonomy` sem checar `initiator_kind != "person"`; `session.py:8896` sobrescreve `initial_turn_tainted=True` com `False` e `taintPolicy` default é `"audit"`; `session.py:1765` rebaixa `mode="pulse"` para `"chat"`; `gateway.py:201,303` rejeita `"pulse"` com HTTP `422`; `search_conversations`/`manage_session` protegem apenas `mode == "friend"`; entrega de watches e `native_turn.py` checam apenas `origin == "friend"`. | Unificar predicado `is_non_person = bool(turn.get("scheduled_by_schedule_id")) or str(turn.get("initiator_kind") or "person") != "person"` em `workers/chat.py`, `session.py:8842-8850` e `shell/confirmation.py:172-186` (forçando `interactive_permissions=False`, `code_mode_permits_push=False`, `code_mode_permits_pr=False` e `_permits_full_autonomy(toolset) == False`). Persistir `initial_turn_tainted` em `conversation_turns` (na `0082`), hidratar em `workers/chat.py`, preservar via OR lógico em `session.py:8896` e forçar `taint_policy="enforce"` em `session.py:8838` e `:5088` para `initiator_kind="pulse"`. Tratar `mode in {"friend", "pulse"}` em `gateway.py`, `session.py`, `runtime.py` (`:3997-4010`), `conversations/chat.py` (`:1474`) — sem forçar `live_mode=True` em `initiator_kind="pulse"` — e `tools/orin/projects.py`; tratar `origin in {"friend", "pulse"}` em `conversations/chat.py:2884,2952`, `session.py`, `runtime.py` e `native_turn.py:1634,1655,1659,1702`. |
| **W2-D4** | `src/agentos/accounts/session_security.py:128-169` & `src/agentos/api/gateway.py:1821` | `session_security.py` mapeava `pulse.reject` para `pulse:approve`, tinha código morto na linha `:166` porque `:143` (`purp.startswith("pulse.interact")`) capturava `conversation.send` + `pulse.interact` antes, e `friend_routes.py` exigia `code:full`. | Alinhar `session_security.py`: (1) mover o check `if act == "conversation.send" and purp in {"pulse.interact", "friend.send", "friend.delivery"}: return frozenset({"pulse:interact", "code:full"})` para **antes** do bloco `purp.startswith("pulse.interact")` (`:137-145`); (2) `pulse.read -> {"pulse:read"}`; `pulse.interact`/`pulse.write`/`pulse.create`/`pulse.delete`/`pulse.reject`/`pulse.snooze`/`pulse.cancel`/`pulse.feedback -> {"pulse:interact"}`; `pulse.approve` e `pulse.autonomy.elevate` (`>= 3`) `-> {"pulse:approve"}`; (3) manter `friend.read -> {"pulse:read", "code:full"}` e adicionar `friend.interact -> {"pulse:interact", "code:full"}`. Em `gateway.py:1821`, verificar ownership da conversa e usar `action="conversation.send", purpose="pulse.interact"` quando `conv.mode in {"pulse", "friend"}`. Em `friend_routes.py`, usar `friend.read`/`friend.interact` (compatível tanto com `pulse:*` quanto com `code:full`/`api`). |
| **W2-D5** | `src/agentos/api/security.py:158` (`local-user` sem linha em `users`) | Em modo local Windows, a tabela `users` normalmente está vazia (`user_id="local-user"`), logo `UPDATE users SET preferred_language=...` atualizaria 0 linhas e perderia a preferência. | Nova tabela `user_language_preferences(user_id PK, ui_locale, preferred_language, updated_at)` na `0082` + `UserLanguageStore` que lê `users` com fallback em `user_language_preferences` e grava em `user_language_preferences` (espelhando em `users` quando a linha existir). |
| **W2-D6** | `src/agentos/workers/scheduler.py:244-268` & `src/agentos/api/global_events.py:47` | Loop único síncrono no `scheduler.py` travaria heartbeats/schedules durante chamadas LLM do Pulse; risco de corrida entre `scheduler` e `reflect-now`; SSE global aguardaria 15s sem `notify()`. | Executar `run_due_pulses()` via `ThreadPoolExecutor(max_workers=2)` não-bloqueante com **claim/lease atômico** (`cycle_lease_owner`, `cycle_lease_until`) em `pulse_instances`, fechando transações SQLite antes de qualquer I/O LLM; `PulseStore.emit_event()` chama `get_activity_signal_bus().notify(f"user:{user_id}")`; `gateway.py` trata prefixo `"pulse:"` em `_parse_global_last_event_id` e expõe `last_pulse_event_id` no heartbeat; `scheduler.py` executa pruning periódico de `pulse_events`. |

---

## 2. Esquema de Banco de Dados — Migração Alembic `0082_pulse_core_and_friend_migration.py`

**Revisão:** `revision = "0082_pulse_core_and_friend_migration"`  
**Ancestral:** `down_revision = "0081_server_devices_invites_and_shared_pool"`  
**Compatibilidade:** SQLite (`PRAGMA foreign_keys=ON`, `op.batch_alter_table`, `sa.inspect(op.get_bind())` idempotente) + PostgreSQL.

### 2.1 Novas Tabelas (8 tabelas)

1. **`user_language_preferences`** (suporte universal local + servidor para preferências de idioma)
   - `user_id` (`String(255)`, PK)
   - `ui_locale` (`String(16)`, NOT NULL, `server_default="en"`)
   - `preferred_language` (`String(32)`, NOT NULL, `server_default="auto"`)
   - `updated_at` (`DateTime(timezone=True)`, NOT NULL)

2. **`pulse_instances`**
   - `pulse_id` (`String(64)`, PK — `pulse_<uuid4_hex[:20]>`)
   - `user_id` (`String(255)`, NOT NULL, index `ix_pulse_instances_user`)
   - `slug` (`String(64)`, NOT NULL — único por `(user_id, slug)` via `uq_pulse_instances_user_slug`)
   - `is_primary` (`Boolean`, NOT NULL, `server_default=sa.false()`)
   - Índice único parcial `uq_pulse_instances_one_primary_per_user` em `(user_id)` com `sqlite_where=sa.text("is_primary = 1")` e `postgresql_where=sa.text("is_primary = true")`
   - `display_name` (`String(80)`, NOT NULL, `server_default="Pulse"`)
   - `user_nickname` (`String(80)`, nullable)
   - `response_language` (`String(32)`, nullable — `NULL` herda preferência do perfil)
   - `template_id` (`String(48)`, nullable — `'personal' | 'business' | 'research' | 'creative' | 'finance' | 'engineering'`)
   - `role_summary` (`String(280)`, nullable)
   - `status` (`String(24)`, NOT NULL, `server_default="active"`, check `status IN ('active', 'paused', 'sleeping', 'quota_limited')`)
   - `autonomy_level` (`Integer`, NOT NULL, `server_default="2"`, check `autonomy_level >= 0 AND autonomy_level <= 4`)
   - `mascot_family` (`String(24)`, NOT NULL, `server_default="orb"`, check `mascot_family IN ('orb', 'mascot')`)
   - `mascot_preset` (`String(48)`, NOT NULL, `server_default="aura"`)
   - `mascot_config_json` (`Text`, NOT NULL, `server_default="{}"`)
   - `traits_json` (`Text`, NOT NULL, `server_default="{}"`)
   - `bond_stage` (`String(32)`, NOT NULL, `server_default="buddy"`)
   - `affinity_score` (`Float`, NOT NULL, `server_default="25.0"`)
   - `current_mood` (`String(32)`, NOT NULL, `server_default="calm"`)
   - `style_notes_json` (`Text`, NOT NULL, `server_default="[]"`)
   - `compiled_rubric` (`Text`, NOT NULL, `server_default=""`)
   - `interaction_count` (`Integer`, NOT NULL, `server_default="0"`)
   - `soul_sha256` (`String(64)`, nullable)
   - `scoped_project_ids_json` (`Text`, NOT NULL, `server_default="[]"`)
   - `reflection_provider` (`String(64)`, nullable)
   - `reflection_model_id` (`String(128)`, nullable)
   - `daily_token_budget` (`Integer`, NOT NULL, `server_default="250000"`, check `daily_token_budget >= 0`)
   - `tokens_used_today` (`Integer`, NOT NULL, `server_default="0"`)
   - `tokens_usage_date` (`String(10)`, nullable — `'YYYY-MM-DD'` UTC)
   - `check_interval_minutes` (`Integer`, NOT NULL, `server_default="15"`, check `check_interval_minutes >= 15`)
   - `deep_reflect_hours` (`Integer`, NOT NULL, `server_default="6"`, check `deep_reflect_hours >= 1`)
   - `quiet_hours_json` (`Text`, nullable)
   - `primary_conversation_id` (`String(255)`, nullable)
   - `cycle_lease_owner` (`String(64)`, nullable — claim/lease atômico anti-duplicação)
   - `cycle_lease_until` (`DateTime(timezone=True)`, nullable)
   - `created_at`, `updated_at` (`DateTime(timezone=True)`, NOT NULL)
   - `last_observed_at`, `last_reflected_at`, `last_deep_reflected_at` (`DateTime(timezone=True)`, nullable)

3. **`pulse_objectives`**
   - `objective_id` (`String(64)`, PK — `obj_<uuid4_hex[:20]>`)
   - `user_id` (`String(255)`, NOT NULL)
   - `pulse_id` (`String(64)`, FK `pulse_instances.pulse_id` ON DELETE CASCADE, NOT NULL)
   - `project_id` (`String(255)`, nullable)
   - `title` (`String(160)`, NOT NULL)
   - `description` (`Text`, NOT NULL, `server_default=""`)
   - `source_kind` (`String(24)`, NOT NULL, `server_default="declared"`, check `source_kind IN ('declared', 'inferred', 'goal_bridge')`)
   - `source_conversation_id` (`String(255)`, nullable)
   - `tainted` (`Boolean`, NOT NULL, `server_default=sa.false()` — marca objetivos inferidos a partir de conteúdo externo não confiável)
   - `status` (`String(24)`, NOT NULL, `server_default="active"`, check `status IN ('suggested', 'active', 'paused', 'completed', 'archived')`)
   - `priority` (`String(16)`, NOT NULL, `server_default="normal"`, check `priority IN ('critical', 'high', 'normal', 'low')`)
   - `horizon` (`String(24)`, NOT NULL, `server_default="mid_term"`, check `horizon IN ('short_term', 'mid_term', 'long_term', 'ongoing')`)
   - `autonomy_override` (`Integer`, nullable, check `autonomy_override IS NULL OR (autonomy_override >= 0 AND autonomy_override <= 4)`)
   - `freshness_score` (`Float`, NOT NULL, `server_default="1.0"`)
   - `last_signal_at`, `target_date` (`DateTime(timezone=True)`, nullable)
   - `created_at`, `updated_at` (`DateTime(timezone=True)`, NOT NULL)
   - Índice: `ix_pulse_objectives_user_pulse_status (user_id, pulse_id, status)`.

4. **`pulse_initiatives`**
   - `initiative_id` (`String(64)`, PK — `init_<uuid4_hex[:20]>`)
   - `user_id` (`String(255)`, NOT NULL)
   - `pulse_id` (`String(64)`, FK `pulse_instances.pulse_id` ON DELETE CASCADE, NOT NULL)
   - `objective_id` (`String(64)`, nullable)
   - `project_id` (`String(255)`, nullable)
   - `kind` (`String(32)`, NOT NULL, check `kind IN ('discovery', 'proposal', 'investigation', 'code_preparation', 'blocked_followup', 'objective_suggestion', 'daily_digest')`)
   - `state` (`String(32)`, NOT NULL, `server_default="evaluating"`, check `state IN ('evaluating', 'running', 'awaiting_approval', 'ready', 'approved', 'rejected', 'snoozed', 'cancelled', 'failed')`)
   - `urgency` (`String(16)`, NOT NULL, `server_default="normal"`, check `urgency IN ('immediate', 'normal', 'digest')`)
   - `title` (`String(180)`, NOT NULL)
   - `summary_markdown` (`Text`, NOT NULL, `server_default=""`)
   - `why_now` (`String(400)`, NOT NULL, `server_default=""`)
   - `dedupe_key` (`String(64)`, NOT NULL — SHA-256 canônico normalizado para anti-duplicação)
   - `scores_json` (`Text`, NOT NULL, `server_default="{}"`)
   - `composite_score` (`Float`, NOT NULL, `server_default="0.0"`)
   - `orchestrated_conversation_id` (`String(255)`, nullable)
   - `worktree_branch` (`String(160)`, nullable)
   - `agents_involved_json` (`Text`, NOT NULL, `server_default="[]"`)
   - `topic_tags_json` (`Text`, NOT NULL, `server_default="[]"`)
   - `tokens_spent` (`Integer`, NOT NULL, `server_default="0"`)
   - `tainted` (`Boolean`, NOT NULL, `server_default=sa.false()`)
   - `actions_schema_json` (`Text`, NOT NULL, `server_default="[]"`)
   - `resolved_via` (`String(24)`, nullable)
   - `resolved_at`, `snoozed_until` (`DateTime(timezone=True)`, nullable)
   - `created_at`, `updated_at` (`DateTime(timezone=True)`, NOT NULL)
   - Índices: `ix_pulse_initiatives_user_created (user_id, created_at)`, `ix_pulse_initiatives_pulse_state (pulse_id, state)`, `ix_pulse_initiatives_dedupe (pulse_id, dedupe_key, created_at)`.

5. **`pulse_observation_cursors`**
   - `pulse_id` (`String(64)`, FK `pulse_instances.pulse_id` ON DELETE CASCADE, PK)
   - `collector_name` (`String(64)`, PK — `'conversations' | 'files_projects' | 'objectives_goals' | 'external_monitors'`)
   - `user_id` (`String(255)`, NOT NULL, index)
   - `cursor_json` (`Text`, NOT NULL, `server_default="{}"`)
   - `last_delta_count` (`Integer`, NOT NULL, `server_default="0"`)
   - `updated_at` (`DateTime(timezone=True)`, NOT NULL)

6. **`pulse_feedback_signals`**
   - `signal_id` (`String(64)`, PK — `sig_<uuid4_hex[:20]>`)
   - `user_id` (`String(255)`, NOT NULL, index)
   - `pulse_id` (`String(64)`, FK `pulse_instances.pulse_id` ON DELETE CASCADE, NOT NULL)
   - `initiative_id` (`String(64)`, nullable)
   - `signal_kind` (`String(32)`, NOT NULL, check `signal_kind IN ('approve', 'helpful', 'not_relevant', 'too_frequent', 'snooze', 'reject', 'cancel', 'conversational')`)
   - `topic_tags_json` (`Text`, NOT NULL, `server_default="[]"`)
   - `note` (`Text`, nullable)
   - `created_at` (`DateTime(timezone=True)`, NOT NULL)

7. **`pulse_preference_weights`**
   - `pulse_id` (`String(64)`, FK `pulse_instances.pulse_id` ON DELETE CASCADE, PK)
   - `topic_tag` (`String(80)`, PK)
   - `user_id` (`String(255)`, NOT NULL, index)
   - `weight` (`Float`, NOT NULL, `server_default="0.0"` — clampado `[-1.0, +1.0]`)
   - `sample_count` (`Integer`, NOT NULL, `server_default="0"`)
   - `updated_at` (`DateTime(timezone=True)`, NOT NULL)

8. **`pulse_events`** (SSE Global + log auditável de transparência "Por que o Pulse não agiu")
   - `id` (`Integer`, PK autoincrement)
   - `user_id` (`String(255)`, NOT NULL)
   - `pulse_id` (`String(64)`, NOT NULL)
   - `event_type` (`String(64)`, NOT NULL — `'pulse.status.changed' | 'pulse.initiative.created' | 'pulse.initiative.updated' | 'pulse.initiative.resolved' | 'pulse.objective.suggested' | 'pulse.objective.updated' | 'pulse.cycle.skipped'`)
   - `payload_json` (`Text`, NOT NULL, `server_default="{}"`)
   - `created_at` (`DateTime(timezone=True)`, NOT NULL)
   - Índices: `ix_pulse_events_user_id (user_id, id)`, `ix_pulse_events_created_at (created_at)` (para pruning eficiente).

### 2.2 Extensão de Tabelas Existentes (`friend_session_watches` e `conversation_turns`)
- Via `op.batch_alter_table("friend_session_watches")` (idempotente):
  - `pulse_id` (`String(64)`, nullable) + índice `ix_friend_session_watches_pulse`
  - `initiative_id` (`String(64)`, nullable)
- Via `op.batch_alter_table("conversation_turns")` (idempotente):
  - `initial_turn_tainted` (`Boolean`, NOT NULL, `server_default=sa.false()`) — garante sobrevivência da marcação `tainted=True` na fila assíncrona até `ChatWorker` -> `TurnSession` -> `AgentToolset`.

### 2.3 Migração Automática de Dados em `0082.upgrade()` (Pura em SQL — Zero I/O de Disco)
Helper `_serialize_json_col(value, default_json)`: se `value is None` retorna `default_json`; se `isinstance(value, str)` valida/retorna `value` sem double-encoding; caso contrário (`dict`/`list` do Postgres `sa.JSON()`) serializa com `json.dumps(value, ensure_ascii=False)`.
Para cada linha em `user_friend_personas`:
1. Se ainda não existe `pulse_instances` com `(user_id, is_primary=True)`:
   - `display_name`: se `row.display_name` for `None`, vazio ou `"Orin"` -> `"Pulse"`; caso contrário mantém exatamente o nome customizado pelo usuário.
   - `user_nickname`: normaliza `""` -> `None`; `soul_sha256`: normaliza `""` -> `None`.
   - Mapeamento `orb_theme` -> `mascot_family="orb"`, `mascot_preset="aura"`, `mascot_config_json=json.dumps({"palette": orb_theme, "refraction": 0.65, "particles": True, "legacy_orb_theme": orb_theme})`.
   - Busca a conversa mais recente em `conversations` onde `user_id == row.user_id` e `mode == 'friend'` e vincula em `primary_conversation_id`.
   - Preserva `traits_json` e `style_notes_json` via `_serialize_json_col`, `bond_stage`, `affinity_score`, `current_mood`, `compiled_rubric`, `interaction_count`, `soul_sha256`, `last_reflected_at`.
   - Atualiza `friend_session_watches.pulse_id` existentes daquele `user_id` para o `pulse_id` primário migrado.

### 2.4 Ordem Estrita de `0082.downgrade()` (Compatível com `PRAGMA foreign_keys=ON`)
1. Dropar `pulse_events` (e seus índices)
2. Dropar `pulse_preference_weights`
3. Dropar `pulse_feedback_signals`
4. Dropar `pulse_observation_cursors`
5. Dropar `pulse_initiatives`
6. Dropar `pulse_objectives`
7. Remover índice `ix_friend_session_watches_pulse` e colunas `pulse_id` e `initiative_id` de `friend_session_watches` via `op.batch_alter_table`; remover coluna `initial_turn_tainted` de `conversation_turns` via `op.batch_alter_table`
8. Dropar `user_language_preferences`
9. Dropar índice parcial `uq_pulse_instances_one_primary_per_user` e `ix_pulse_instances_user`
10. Dropar `pulse_instances`

---

## 3. Arquitetura Universal de Idiomas (`src/agentos/i18n/`) e Remoção de PT-BR Hardcoded

### 3.1 Pacote `src/agentos/i18n/`
- `src/agentos/i18n/language.py`:
  - `normalize_ui_locale(value: str | None) -> Literal["en", "pt-BR"]` (default `"en"`; aceita `"pt"`, `"pt-br"`, `"pt_BR"` -> `"pt-BR"`, qualquer outro -> `"en"`).
  - `normalize_response_language(value: str | None) -> str` (aceita `"auto"` ou qualquer tag BCP-47 / nome humano sanitizado `<= 32` chars, sem allowlist restritiva; rejeita caracteres de controle/quebras de linha para evitar prompt injection no `<LanguagePolicy>`!).
  - `resolve_effective_response_language(*, pulse_language: str | None = None, user_preferred_language: str | None = None, message_language_hint: str | None = None, background: bool = False) -> tuple[str, bool]`:
    - Hierarquia: `pulse_language` (se não-nulo e != `"auto"`) -> `user_preferred_language` (se não-nulo e != `"auto"`) -> modo `"auto"`.
    - Em modo `"auto"` interativo (`background=False`): retorna `(message_language_hint or "auto", True)`.
    - Em modo `"auto"` de background (`background=True`, ex.: reflexão/iniciativa proativa): usa `message_language_hint` (última conversa) ou fallback `"en"`, com `auto_match=False` para garantir saída determinística.
  - `build_language_policy_block(effective_language: str, *, auto_match: bool = False, channel: str = "chat") -> str`:
    - Bloco determinístico `<LanguagePolicy>...</LanguagePolicy>` em inglês neutro (sanitizado contra injection).
  - `resolve_stt_language_code(effective_language: str, *, auto_match: bool = False) -> str | None`: `None` em `"auto"` (detecção multilíngue automática), código ISO-639-1 quando explícito.
- `src/agentos/i18n/store.py` (`UserLanguageStore`):
  - `get(user_id) -> UserLanguagePrefs(ui_locale, preferred_language)`: consulta `users` primeiro; se `user_id` não existir em `users` (modo local `"local-user"`), consulta `user_language_preferences`; default `("en", "auto")`.
  - `set_preferred_language(user_id, language)` e `set_ui_locale(user_id, ui_locale)`: faz upsert em `user_language_preferences` **e**, se existir linha em `users`, atualiza `users` na mesma transação.
- `src/agentos/i18n/messages.py`:
  - Catálogo backend `en` (canônico) + `pt-BR` com `translate(key, locale="en", **params)` cobrindo mensagens de `/goal`, `goal_evaluator`, `pipelines/service`, `pipelines/events`, chrome do Discord (`formatter.py`, `bridge_service.py`, `rest_client.py`) e erros amigáveis do Pulse/cota, com teste de 100% de paridade de chaves e placeholders.

### 3.2 Remoção Completa de PT-BR Hardcoded no Backend
1. **`src/agentos/accounts/store.py:67-75`**: `_clean_ui_locale` e `_clean_preferred_language` passam a usar `normalize_ui_locale` e `normalize_response_language`; `UserStore.update` sincroniza alterações de idioma com `user_language_preferences`.
2. **`src/agentos/agentic/prompts.py`**:
   - Novo `PULSE_SYSTEM_PROMPT_SECTION` em inglês neutro (mantendo `FRIEND_SYSTEM_PROMPT_SECTION = PULSE_SYSTEM_PROMPT_SECTION` como alias retrocompatível).
   - `LIVE_MODE_SPEAK_GUIDANCE` reescrito em inglês neutro removendo toda menção a `"pt-BR nativo"` e `"em português do Brasil"`, instruindo fala natural no idioma de `<LanguagePolicy>`.
3. **`src/agentos/live_voice/` (`providers.py`, `engines.py`, `session.py`)**:
   - `VoiceConfig.language` default = `"auto"`; `WakeCheckRequest.language` default = `"auto"`.
   - `normalize_tts_instructions(instructions, *, language="auto", ...)` (mantendo `normalize_ptbr_instructions` como alias que injeta guardas PT-BR **somente** quando `language` começa com `"pt"`, jamais forçando português para `"en"`, `"es"`, `"ja"`, etc.).
   - STT omite parâmetro `language` quando `"auto"` / `None` (detecção multilíngue), passando código ISO-639-1 quando explícito.
   - `LiveVoiceSession` resolve o idioma inicial a partir de `UserLanguageStore` + consulta direta à tabela `pulse_instances` (já entregue em `WS2.1`, sem depender de importação de `PulseStore` para manter `WS2.2 ∥ WS2.3` 100% paralelos!).
4. **`src/agentos/pipelines/` (`goal.py`, `goal_evaluator.py`, `service.py`, `events.py`)**:
   - Manter `STEP_TURN`, `STEP_EVALUATE`, `STEP_RESUME` estáveis na consulta de `pipeline_step_runs` legados (aceitando `("turno", "turn")`, `("avaliar", "evaluate")`, `("retomar", "resume")` na leitura para zero quebra em bancos antigos).
   - `GoalError` e `EvaluatorFailed` passam a usar `translate(code, locale=...)` com default canônico `"en"` mantendo todos os códigos `GOAL_*` e `EVALUATOR_INVALID_OUTPUT`; `EVALUATOR_SYSTEM` aceita `<LanguagePolicy>` para emitir justificativas no `effective_response_language`; remover PT-BR hardcoded de `pipelines/service.py:786` e `pipelines/events.py:327,335`.
5. **`src/agentos/discord/` (`formatter.py`, `bridge_service.py`, `rest_client.py`, `audio_transcriber.py`)**:
   - `formatter.py` (`_STATUS_BADGES`, `AGENT_ANSWERS_HEADER`, botões, labels, placeholders) e `bridge_service.py` (incluindo `:3865, :3918`) + `rest_client.py` (`:505, :514`) passam a usar `translate(..., locale=locale)` com default `"en"` e resolução pelo `ui_locale` do `user_id`.
   - `audio_transcriber.py` usa `resolve_stt_language_code(effective_response_language)` (detecção multilíngue em `"auto"`).

---

## 4. Evolução do Roteador `Orin Auto` para Tiers Proativos

Extensão de **`src/agentos/shared_pool/auto_router.py`**:
- Expandir `TaskTier`:
  ```python
  TaskTier = Literal[
      "fast",
      "smart",
      "vision",
      "pulse_reflect",   # reflexão incremental rápida e barata
      "pulse_deep",      # reflexão profunda / consolidação / digest
      "voice_stt",       # transcrição de áudio multilíngue
      "voice_tts",       # síntese de voz multilíngue
  ]
  ```
- Regras concretas de seleção:
  - **Consciência de Cota (`QuotaSnapshotStore`)**: antes de selecionar um provedor CLI/assinatura em `pulse_reflect` / `pulse_deep`, consulta `QuotaSnapshotStore(engine).latest(user_id, normalize_provider_name(provider))`; se `snapshot.used_percent >= 85.0` e `(snapshot.resets_at is None or snapshot.resets_at > now)`, pula esse provedor para ceder cota ao trabalho interativo do usuário (se nenhum alternativo existir, levanta `ValueError("pulse_quota_constrained")`).
  - **`pulse_reflect`**: prioriza provedor local/econômico habilitado (`ollama`, `omniroute`, ou `fast` do usuário), com fallback ao Shared Pool (`default_fast_model`).
  - **`pulse_deep`**: honra `preferred_provider` / `reflection_model_id` explícito quando disponível e dentro da cota, com fallback para tier `smart` do usuário ou Shared Pool (`default_smart_model`).
  - **`voice_stt` / `voice_tts`**: incluir `"elevenlabs"` e `"cartesia"` em `SUPPORTED_SHARED_POOL_PROVIDERS` em `src/agentos/shared_pool/store.py` (alinhando-o a `SHARED_VOICE_PROVIDERS = {"openai", "openrouter", "groq", "elevenlabs", "cartesia"}`), filtrando `instance_shared_providers` por `SHARED_VOICE_PROVIDERS` e retornando `default_stt_model` / `default_tts_model` após `SharedPoolBudgetService.check_allowance(...)`.
  - **Contabilização obrigatória**: o `PulseEngine` chama `SharedPoolBudgetService.record_usage(user_id, input_tokens=..., output_tokens=..., cost_usd=..., requests=1)` após toda reflexão/ciclo executado com `route.source == "shared_pool"`.

---

## 5. Pacote `src/agentos/pulse/` — Motor Cognitivo Proativo Completo

| Arquivo | Responsabilidade & Contratos Chave |
| --- | --- |
| `src/agentos/pulse/__init__.py` | Re-exports públicos do pacote. |
| `src/agentos/pulse/models.py` | Dataclasses tipadas (`PulseInstance`, `PulseObjective`, `PulseInitiative`, `ObservationDelta`, `ObservationBatch`, `DecisionScores`, `ReflectionProposal`, `PulseCycleResult`, `PulseTemplate`), constantes e exceções (`PulseError`, `PulseNotFoundError`, `PulsePrimaryDeleteError`, `PulseConflictError`, `PulseTaintBlockedError`). |
| `src/agentos/pulse/templates.py` | Galeria Zero-Config com 6 templates (`personal`, `business`, `research`, `creative`, `finance`, `engineering`) + `parse_pulse_from_prompt(prompt: str)` (parser determinístico de intenção em 1 frase que seleciona o template mais adequado, gera `display_name`, `role_summary` e o primeiro objetivo `declared` inicial). |
| `src/agentos/pulse/persona.py` | Rubrica de personalidade em inglês neutro (`compile_persona_rubric`), piso `candor >= 0.50`, `PULSE_REFLECTION_INSTRUCTION`, evolução suave de traits (`MAX_TRAIT_DELTA_PER_SESSION = 0.03`) e conversão legado `orb_theme -> mascot_config`. |
| `src/agentos/pulse/soul_sync.py` | `PulseSoulSync`: sincronização bidirecional de `SOUL.md` isolada por `(user_id, slug)`. Em modo servidor (`profile_files=True`): `resolve_inside(orin_paths().user_root(user_id) / "pulses", f"{slug}/SOUL.md")` (bloqueando path traversal). Em modo local: `orin_user_dir() / "pulses" / slug / "SOUL.md"`, copiando idempotentemente `friend/SOUL.md` na primeira leitura de `slug="main"` se o destino ainda não existir. |
| `src/agentos/pulse/store.py` | `PulseStore`: CRUD de `pulse_instances` (`ensure_primary(user_id)` idempotente, `409` ao deletar primário, validação de `scoped_project_ids` contra `projects(user_id, archived_at IS NULL)`), `pulse_objectives`, `pulse_initiatives` (feed paginado por cursor + deduplicação em janela de `K=7` dias), `pulse_observation_cursors`, `pulse_feedback_signals`, `pulse_preference_weights`, controle diário de `tokens_used_today`, **claim/lease atômico** (`acquire_cycle_lease` / `release_cycle_lease`), e `emit_event()` que grava em `pulse_events` e chama `get_activity_signal_bus().notify(f"user:{user_id}")` (com `prune_old_events()`). |
| `src/agentos/pulse/collectors.py` | **Etapa 1 — Observar (Zero-LLM Delta Gate):**<br>1. `ConversationsCollector`: novos turnos encerrados do `user_id` (escopados aos `scoped_project_ids` em Pulses Extras); inspeciona `conversation_activity_events` para propagar **`tainted=True`** se o turno invocou qualquer ferramenta em `UNTRUSTED_EXTERNAL_TOOLS`.<br>2. `FilesAndProjectsCollector`: arquivos/documentos novos (PDF, DOCX, XLSX, CSV, TXT, MD, imagens) em `profile_files` / workspaces do perfil + `code_mode_checks` falhos + status Git. Em modo servidor (`profile_files=True`): verifica estritamente confinamento em `orin_paths().user_root(user_id)` via `resolve_inside(root, rel)` + travessia `os.walk(..., followlinks=False)` rejeitando `entry.is_symlink()`, **nunca** executa `git` no host fora do `ProfileSandboxManager` (sempre `-c core.hooksPath=/dev/null -c core.fsmonitor=false`), e marca deltas de conteúdo textual externo como `tainted=True`.<br>3. `ObjectivesAndGoalsCollector`: objetivos `active` com `target_date <= 72h`, decaimento de `freshness_score` após `14` dias sem sinal (gerando delta de revisão/arquivamento), e `pipeline_runs` de `/goal` concluídas/estacionadas.<br>4. `ExternalMonitorsCollector`: monitores externos vinculados ao objetivo (sempre `tainted=True`). |
| `src/agentos/pulse/decision.py` | **Etapa 3 — Decidir:** Matriz de 7 critérios (`relevance`, `impact`, `urgency`, `confidence`, `cost_fit`, `reversibility`, `novelty`) modulada por `pulse_preference_weights` (clampado; **nunca** eleva `autonomy_level`), **contenção** (cede se houver turno `Orin Code` ativo no mesmo `project_id`/`workspace` ou cota crítica), **deduplicação** por `dedupe_key` em 7 dias, **Quiet Hours** (`ZoneInfo`, retendo itens não-`immediate` como `urgency="digest"`), **Taint Gate** (`tainted=True` bloqueia execução automática em Nível 2 com ferramentas `network`/`mcp`/`mutates` e em Nível 3/4, forçando `state="awaiting_approval"`), e registro auditável `pulse.cycle.skipped` ("Por que o Pulse não agiu") para decisões descartadas/adiadas sem notificar o usuário. |
| `src/agentos/pulse/orchestrator.py` | **Etapas 4 e 5 — Planejar & Agir:** materializa conversas/turnos isolados (`initiator_kind="pulse"`, `interactive_permissions=False`, `initial_turn_tainted=initiative.tainted`), escolhe o especialista certo (`Explorer` read-only sem rede se tainted, síntese read-only para documentos, `Claude` read-only/Plan para diagnóstico técnico, ou worktree dedicada `pulse/<slug>` dentro da área confinada do perfil para código Nível ≥ 3), registra em `friend_session_watches` com `(pulse_id, initiative_id, origin="pulse")`, e bloqueia com `PulseTaintBlockedError` qualquer tentativa de disparar Nível ≥ 3 ou mutação com `tainted=True` sem aprovação prévia. |
| `src/agentos/pulse/feedback.py` | **Etapa 6 — Aprender:** grava `pulse_feedback_signals` e atualiza `pulse_preference_weights` (EMA clampada `[-1.0, +1.0]`). Invariante testada: nunca altera `autonomy_level` nem `PermissionEngine`. |
| `src/agentos/pulse/engine.py` | `PulseEngine`: `run_cycle(user_id, pulse_id, *, force_reflect=False, deep=False)` e `run_due_pulses(now)`. Adquire lease atômico (`cycle_lease_owner`/`cycle_lease_until`), fecha transação DB antes de I/O LLM, aplica Zero-LLM Delta Gate (`delta == 0 -> llm_called=False, tokens_spent=0`), aplica `frame_untrusted_content` em deltas `tainted` + `<LanguagePolicy>` no idioma efetivo do Pulse, cria objetivos inferidos obrigatoriamente como `status="suggested"`, consolida `daily_digest` (1x/dia agrupando itens `urgency="digest"` retidos em Quiet Hours na reflexão profunda/despertar, coordenando com `autoDream`), contabiliza tokens no Pulse e no `SharedPoolBudgetService` (quando `shared_pool`), e publica eventos `pulse.*`. |

---

## 6. Contratos HTTP (14 Rotas), Escopos de Credencial e SSE Global

### 6.1 Novas Rotas em `src/agentos/api/pulse_routes.py`

> **Ordenação FastAPI obrigatória:** todas as rotas estáticas (`/v1/pulses/templates`, `/v1/pulses/feed`, `/v1/pulses/objectives*`, `/v1/pulses/initiatives/*`) são declaradas **antes** de `/v1/pulses/{pulse_id}`.

| # | Método & Rota | Classe Isolamento | Ação / Escopo Obrigatório | Comportamento & Regras |
| --- | --- | --- | --- | --- |
| 1 | `GET /v1/pulses` | `LISTING` | `pulse.read` (`pulse:read`) | Garante Pulse Principal (`ensure_primary`), retorna lista de Pulses com `status`, contadores (`pending_initiatives_count`, `active_objectives_count`, `suggested_objectives_count`), `effective_response_language` e opcional `?include_templates=true`. |
| 2 | `POST /v1/pulses` | `CREATE` | `pulse.create` (`pulse:interact`; se `autonomy_level >= 3`, exige também `pulse:approve`) | Cria Pulse Extra (`is_primary=False`) via campos estruturados, `template_id` ou frase livre `from_prompt`. Valida ownership de todo `project_id` em `scoped_project_ids` (`404` se alheio/inexistente). |
| 3 | `GET /v1/pulses/templates` | `INSTANCE` | `pulse.read` (`pulse:read`) | Catálogo dos 6 templates Zero-Config (read-only). |
| 4 | `GET /v1/pulses/feed` | `LISTING` | `pulse.read` (`pulse:read`) | Feed paginado por cursor (`pulse_id`, `state`, `project_id`, `cursor`, `limit <= 100`). |
| 5 | `GET /v1/pulses/objectives` | `LISTING` | `pulse.read` (`pulse:read`) | Lista objetivos do perfil (`pulse_id`, `status`, `project_id`). |
| 6 | `POST /v1/pulses/objectives` | `CREATE` | `pulse.interact` (`pulse:interact`; se `autonomy_override >= 3`, exige `pulse:approve`) | Declara objetivo explícito (`source_kind="declared"`, `status="active"`), validando ownership de `pulse_id` e `project_id` (`404` se alheios). |
| 7 | `PATCH /v1/pulses/objectives/{objective_id}` | `OWNED` | `pulse.interact` (`pulse:interact`; se elevar `autonomy_override >= 3`, exige `pulse:approve`) | Confirma `suggested -> active`, atualiza prioridade/horizonte/prazo/autonomia ou arquiva (`404` se alheio). Emite `pulse.objective.updated`. |
| 8 | `POST /v1/pulses/initiatives/{initiative_id}/decision` | `OWNED` | `decision="approve"` -> `pulse.approve` (`pulse:approve`); demais (`reject`, `snooze`, `cancel`, `feedback`) -> `pulse.interact` (`pulse:interact`) | Executa decisão 1-toque (`resolved_via`), desbloqueia iniciativa `awaiting_approval` (inclusive `tainted=True`) quando `approve`, registra feedback e emite `pulse.initiative.resolved`. |
| 9 | `GET /v1/pulses/{pulse_id}` | `OWNED` | `pulse.read` (`pulse:read`) | Detalhes completos, mascote, `SOUL` sync, orçamento, `effective_response_language`, objetivos ativos e opcional `?include_audit=true` (últimos eventos `pulse.cycle.skipped`). `404` se alheio. |
| 10 | `PATCH /v1/pulses/{pulse_id}` | `OWNED` | `pulse.write` (`pulse:interact`; se elevar `autonomy_level >= 3`, exige `pulse:approve`) | Atualiza personalização, `response_language`, `traits` (`candor >= 0.50`), `scoped_project_ids` (validando ownership `404`), orçamento, `check_interval_minutes >= 15`, `quiet_hours`, ou `status` (`active`/`paused`). |
| 11 | `DELETE /v1/pulses/{pulse_id}` | `OWNED` | `pulse.delete` (`pulse:interact`) | Remove Pulse Extra e seu diretório `pulses/<slug>/`; **`409 Conflict`** se `is_primary=True`; `404` se alheio. |
| 12 | `POST /v1/pulses/{pulse_id}/soul/sync` | `OWNED` | `pulse.interact` (`pulse:interact`) | Sincroniza `SOUL.md` bidirecional isolado do Pulse (`404` se alheio). |
| 13 | `POST /v1/pulses/{pulse_id}/conversation/ensure` | `OWNED` | `pulse.interact` (`pulse:interact`) | Garante/retorna a conversa contínua principal do Pulse (`mode="pulse"` para novos Pulses, preservando a conversa migrada no Pulse Principal). |
| 14 | `POST /v1/pulses/{pulse_id}/reflect-now` | `OWNED` | `pulse.interact` (`pulse:interact`) | Dispara ciclo imediato (`force_reflect=True`, opcional `deep=True`) respeitando lease atômico/orçamento/cota e retornando resumo do ciclo (`404` se alheio). |

### 6.2 Aliases Legados (`/v1/friend/*`) & Mensagens em Conversas do Pulse
- `src/agentos/api/friend_routes.py`: todas as rotas `/v1/friend/*` e `/v1/conversations/friend/ensure` delegam ao `PulseStore.ensure_primary(principal.user_id)` + `PulseSoulSync` (mantendo espelhamento com `user_friend_personas` para retrocompatibilidade), usam ações `friend.read` (`{"pulse:read", "code:full"}`) e `friend.interact` (`{"pulse:interact", "code:full"}`), e incluem os cabeçalhos `Deprecation: true` e `Link: </v1/pulses>; rel="successor-version"`.
- `src/agentos/api/gateway.py:1821` (`POST /v1/conversations/{conversation_id}/messages`): antes da autorização de escopo, verifica se a conversa pertence ao `principal.user_id` e se `mode in {"pulse", "friend"}`; nesse caso exige `action="conversation.send", purpose="pulse.interact"`, que após o reordenamento em `session_security.py` (check movido para antes de `:143`) aceita `{"pulse:interact", "code:full"}`, permitindo dispositivos/PATs `pulse:interact` conversarem no Pulse sem quebrar PATs `code:full`.

### 6.3 SSE Global (`/v1/events/global`)
- `src/agentos/api/global_events.py`: estende `GlobalEventCursors` com `last_pulse_event_id: int = 0` e consulta `pulse_events WHERE user_id = :uid AND id > :last_id AND event_type != 'pulse.cycle.skipped' ORDER BY id ASC LIMIT 100`.
- `src/agentos/api/gateway.py`: suporta `?last_pulse_event_id=` e `Last-Event-ID: pulse:<id>` em `_parse_global_last_event_id`, e inclui `"last_pulse_event_id"` em `hb_payload`.
- `PulseStore.emit_event()` chama `get_activity_signal_bus().notify(f"user:{user_id}")` imediatamente após o commit.

---

## 7. Grafo de Execução e Fronteiras dos Workstreams (`WS2.1` → `WS2.5`)

**Ordem estrita de execução (zero conflitos de arquivos entre agentes paralelos):**
`WS2.1` → (`WS2.2` **∥** `WS2.3`) → `WS2.4` → `WS2.5`

### WS2.1 — Migração `0082`, Schema SQLAlchemy & Pacote `src/agentos/i18n/`
- **Fronteira de arquivos:**
  - `src/agentos/persistence/postgres/migrations/versions/0082_pulse_core_and_friend_migration.py`
  - `src/agentos/persistence/postgres/schema.py`
  - `src/agentos/i18n/__init__.py`, `language.py`, `store.py`, `messages.py`
  - `src/agentos/accounts/store.py` (validação via `normalize_ui_locale`/`normalize_response_language` + sync `user_language_preferences`)
  - Testes: `tests/unit/persistence/test_migration_0082.py`, `tests/unit/i18n/test_language_policy_and_catalog.py`, atualização de `test_migration_chain_013.py`, `test_postgres_schema.py`, `test_w3_schema.py`.

### WS2.2 — Remoção de PT-BR Hardcoded no Runtime + Evolução de `Orin Auto` *(paralelo com WS2.3)*
- **Fronteira de arquivos:**
  - `src/agentos/agentic/prompts.py`
  - `src/agentos/live_voice/providers.py`, `engines.py`, `session.py`
  - `src/agentos/pipelines/goal.py`, `goal_evaluator.py`, `service.py`, `events.py`
  - `src/agentos/discord/bridge_service.py`, `formatter.py`, `rest_client.py`, `audio_transcriber.py`
  - `src/agentos/shared_pool/auto_router.py`, `store.py` (`SHARED_VOICE_PROVIDERS`)
  - Testes: `tests/unit/i18n/test_runtime_no_hardcoded_ptbr.py`, `tests/unit/shared_pool/test_orin_auto_proactive_tiers.py`, regressão de `tests/unit/live_voice/`, `tests/unit/pipelines/`, `tests/unit/discord/`.

### WS2.3 — Domínio Pulse, Store, Templates, Persona, `SOUL.md` Isolado & Tools Nativas *(paralelo com WS2.2)*
- **Fronteira de arquivos:**
  - `src/agentos/pulse/__init__.py`, `models.py`, `templates.py`, `persona.py`, `soul_sync.py`, `store.py`, `feedback.py`
  - `src/agentos/memory/friend_persona.py` (alinhamento com `pulse/persona.py` + `soul_file_path(user_id)` isolado por perfil)
  - `src/agentos/memory/consolidation.py` (`autoDream` usando `SOUL.md` isolado do Pulse Principal)
  - `src/agentos/agentic/tools/orin/pulse.py` (`set_language_preference`, `declare_pulse_objective`, `list_pulse_objectives` resolvendo `Engine` via `_chat_store`/`_project_store`)
  - `src/agentos/agentic/tools/registry.py`, `public_names.py`, `src/agentos/agentic/agent_tools.py` (+2 linhas apenas, `< 1700` linhas)
  - Testes: `tests/unit/pulse/test_pulse_store_and_soul_isolation.py`, `tests/unit/agentic/tools/test_pulse_language_tools.py`, `tests/unit/agentic/tools/test_split.py`, regressão `tests/unit/memory/test_friend_persona_and_dual_memory.py`.

### WS2.4 — Motor Cognitivo Proativo (`collectors`, `decision`, `orchestrator`, `engine`) + Wiring Runtime (`session`, `runtime`, `native_turn`, `confirmation`, `chat`, `workers`, `projects`, `scheduler`)
- **Fronteira de arquivos:**
  - `src/agentos/pulse/collectors.py`, `decision.py`, `orchestrator.py`, `engine.py`
  - `src/agentos/conversations/chat.py` (`initiator_kind="pulse"`, `initial_turn_tainted`, `mode="pulse"`, `ensure_pulse_conversation`, `search_conversations`, `mode in {"friend", "pulse"}` em `:1474` sem forçar `live_mode=True` em `initiator_kind="pulse"`, e `origin in {"friend", "pulse"}` em `:2884, :2952`)
  - `src/agentos/workers/chat.py` (`is_non_person` em `_hydrate_code_mode`/`_hydrate_scheduled_turn` bloqueando `interactive_permissions`/`push`/`PR`, hidratação de `initial_turn_tainted`, resolução de `effective_response_language` para todos os modos `chat`/`code`/`pulse`/`friend`, e rubrica do Pulse da conversa)
  - `src/agentos/agentic/session.py` (`<LanguagePolicy>` em `build_system_prompt`, `## Memory` em inglês neutro, suporte a `mode in {"friend", "pulse"}` sem forçar `live_mode=True` em `initiator_kind="pulse"`, `code_mode_permits_push=False` / `code_mode_permits_pr=False` em `:8842-8850` para `is_non_person`, `initial_turn_tainted` em `:8836` + OR lógico em `:8896`, `taint_policy="enforce"` em `:8838` e `:5088` para `initiator_kind="pulse"`, e `origin in {"friend", "pulse"}`)
  - `src/agentos/agentic/tools/shell/confirmation.py` (`_permits_full_autonomy(toolset)` retornando `False` quando `getattr(toolset, "_initiator_kind", "person") != "person"`)
  - `src/agentos/agentic/runtime.py` (`mode in {"friend", "pulse"}` sem forçar `live_mode=True` em `initiator_kind="pulse"`, e `origin in {"friend", "pulse"}`)
  - `src/agentos/agentic/native_turn.py` (`origin in {"friend", "pulse"}` em `:1634, :1655, :1659, :1702`)
  - `src/agentos/agentic/tools/orin/projects.py` (proteção de `mode in {"friend", "pulse"}` em `manage_session`)
  - `src/agentos/workers/scheduler.py` (`ThreadPoolExecutor(max_workers=2)` não-bloqueante para `run_due_pulses` + pruning de `pulse_events`)
  - Testes: `tests/unit/pulse/test_pulse_collectors.py`, `tests/unit/pulse/test_pulse_engine_zero_llm_and_taint.py`, regressão `tests/unit/agentic/test_friend_runtime_integration.py`, `tests/unit/agentic/test_friend_session_orchestration.py`, `tests/unit/conversations/test_code_milestone_watcher.py`.

### WS2.5 — API REST `/v1/pulses/*` (14 rotas), Aliases `/v1/friend/*`, Escopos, SSE Global e Gate de Isolamento
- **Fronteira de arquivos:**
  - `src/agentos/api/pulse_routes.py`
  - `src/agentos/api/friend_routes.py` (delegação ao Pulse Principal + `Deprecation: true` + `Link`)
  - `src/agentos/api/global_events.py` (`last_pulse_event_id`, emissão `pulse.*`, filtro de `pulse.cycle.skipped`)
  - `src/agentos/api/gateway.py` (registro `register_pulse_routes`, `code_mode` aceitando `"pulse"`, `POST /v1/conversations/{id}/messages` permitindo `pulse:interact` em conversas Pulse/Friend, `_parse_global_last_event_id` + `hb_payload` com `last_pulse_event_id`, `services.pulse_store` / `services.pulse_engine`)
  - `src/agentos/accounts/session_security.py` (reordenamento do check `conversation.send` + `pulse.interact` para antes de `:143`, mapeamento `pulse.read`, `pulse.interact`, `pulse.approve`, `pulse.autonomy.elevate`, `friend.read`, `friend.interact` + teste unitário validando tanto PAT `{"code:full"}` quanto `{"pulse:interact"}`)
  - `src/agentos/bootstrap/production.py` (composição de `PulseStore`, `PulseSoulSync` e `PulseEngine`)
  - `tests/integration/api/test_profile_isolation.py` (classificação das 14 novas rotas + seeds do Perfil A)
  - Testes: `tests/integration/api/test_pulse_routes_and_sse.py`, regressão `tests/unit/api/test_friend_routes.py`, `tests/integration/api/test_device_qr_and_stream_tickets.py`.

---

## 8. Gates Obrigatórios de Aprovação da Onda 2

A Onda 2 só será considerada concluída após **aprovação formal (`VERDICT: APPROVED`) do Auditor Red Team (`gemini-4-neon-high`)** com todos os gates verdes:
1. `./.venv/Scripts/python.exe -m alembic heads` -> exatamente `0082_pulse_core_and_friend_migration (head)` + `upgrade`/`downgrade` testados em SQLite com `PRAGMA foreign_keys=ON`.
2. `./.venv/Scripts/python.exe scripts/check_ruff_baseline.py` -> `exit=0`.
3. `tests/integration/api/test_profile_isolation.py` -> 100% verde (zero rotas não classificadas, zero vazamento cross-profile).
4. `tests/test_packaging_hidden_imports.py` -> 100% verde (`agentos.pulse` e `agentos.i18n` descobertos).
5. `tests/unit/agentic/tools/test_split.py` -> 100% verde (`agent_tools.py < 1700` linhas).
6. Suíte completa de testes novos e de regressão da Onda 2 (`tests/unit/pulse`, `tests/unit/i18n`, `tests/unit/persistence/test_migration_0082.py`, `tests/unit/shared_pool`, `tests/unit/live_voice`, `tests/unit/pipelines`, `tests/unit/discord`, `tests/unit/api/test_friend_routes.py`, `tests/integration/api/test_pulse_routes_and_sse.py`, `tests/unit/agentic/test_friend_runtime_integration.py`) -> 100% verde.
