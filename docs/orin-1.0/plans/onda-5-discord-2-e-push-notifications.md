# Plano Tático (v2) — Onda 5: Discord 2.0, NotificationRouter Cross-Channel e Infraestrutura de Push Notifications

- **Versão alvo:** Orin `1.0.0` (Fase 5 / Onda 5)
- **Revisão do plano:** `v2` (incorporando 100% dos achados `B1–B6`, `M1–M7` e `m1–m5` da Rodada 1 Red Team)
- **Branch ativa:** `orin-1.0.0`
- **Base verificada:** Commit `253d0ffb` (Ondas 1–4 concluídas e aprovadas), head Alembic atual `0082_pulse_core_and_friend_migration`
- **Referências normativas:**
  - `docs/orin-1.0/05-DISCORD-2.0-E-CANAIS-PROATIVOS.md`
  - `docs/orin-1.0/04-APP-ANDROID-APK-PULSE.md` (Seções 5 e 6)
  - `docs/orin-1.0/06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md`
  - `docs/orin-1.0/07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md`
  - `AGENTS.md`

---

## 1. Diagnóstico do Código Atual e Lacunas a Resolver na Onda 5

A auditoria do código-fonte atual (`253d0ffb`) identificou exatamente o que já existe e o que precisa ser construído ou corrigido:

1. **Alembic & Schema (`schema.py`, head `0082`):**
   - `discord_bot_configs` (`schema.py:1340`) armazena 1 bot global por `user_id` com `bot_token_ciphertext` cifrado via `ProviderSecretCipher.for_user(user_id)`.
   - `discord_interaction_bindings` (`schema.py:1389-1407`):
     - `CheckConstraint("action_kind IN ('ask_user', 'plan_decision', 'tool_permission', 'stop_session')")` não aceita `'pulse_initiative_decision'` nem `'pulse_objective_confirm'`.
     - `target_conversation_id` e `target_turn_id` são `NOT NULL` (`schema.py:1396-1397`) e validados como não-vazios em `PostgresDiscordStore.create_binding()` (`discord/store.py:864-865`), mas iniciativas e objetivos inferidos do Pulse frequentemente ainda não têm conversa/turno associados.
     - Falta índice `ix_discord_interaction_bindings_user_message` em `(user_id, discord_message_id)` para lookup eficiente ao editar/invalidar cards resolvidos.
   - `security_devices` (`schema.py:1711`) possui apenas `push_token_ciphertext` — faltam `push_mode`, `push_endpoint_url`, `push_urgency_policy`, `push_locale` e `push_updated_at`.
   - Faltam as tabelas `discord_pulse_routes`, `pulse_notification_deliveries` e `user_presence_heartbeats`.
2. **Discord REST, Slash Commands e Bridge (`src/agentos/discord/`, `src/agentos/api/discord_routes.py`):**
   - `DiscordRestClient` (`rest_client.py`) ainda não expõe `get_current_application()`, `list_bot_guilds()`, `list_guild_channels()`, `list_guild_members()` nem `create_thread_from_message()`.
   - `DISCORD_TEST_CONFIRMATION_MESSAGE` (`discord_routes.py:27`) é uma string `pt-BR` hardcoded.
   - `/v1/integrations/discord` (`GET`/`PUT`/`POST /test`/`DELETE`) ainda usa ações `conversation.create`/`conversation.delete` (`code:full`), bloqueando o controle do Discord a partir do app Mobile (que tem escopos `pulse:read|interact|approve`).
   - `SLASH_COMMAND_DEFINITIONS` (`slash_commands.py:17`) só registra `/status`, `/model`, `/code` em `pt-BR` hardcoded.
   - `DiscordBridgeService` (`bridge_service.py`) ainda acopla `handle_interaction_create` ao `self._get_rest_client(user_id)` global (`:2537`) e bloqueia canais não listados em `config.allowed_channel_ids` (`B-15`, `:1314-1317`, `:2572-2582`) sem reconhecer canais configurados em `discord_pulse_routes`.
3. **Topologia de Processos, Concorrência e Push Notifications:**
   - `run_combined()` (`src/agentos/launcher/internal.py:158-197`) chama `run_scheduler_loop(ev, engine=shared_engine, configure_logging=False)` sem injetar `notification_router`; e `workers/scheduler.py:186-191` cria `PulseEngine(engine, ...)` sem `notification_router`. Além disso, em `ORIN_SERVE_MULTIPROCESS=1`, `scheduler` roda em processo OS separado do `backend` (onde `DiscordBridgeService` vive).
   - `PulseStore.update_initiative()` (`pulse/store.py:1447-1535`) não faz CAS atômico (`WHERE state IN (...)`), permitindo duplo dispatch em cliques simultâneos Web/Mobile + Discord.
   - `StreamTicketRequest.purpose` (`src/agentos/api/auth_routes.py:151-152`) tem regex Pydantic hardcoded sem `sse.mobile`.
   - `_authenticate_sse_request` (`gateway.py:3869`) é uma closure local dentro de `create_app()` e precisa ser passada explicitamente para `register_mobile_push_routes(...)`.
   - `InitiativeDecisionRequest.resolved_via` (`pulse_routes.py:124`) é `str` livre sem `Literal` allowlist.
4. **Frontend Web/Desktop (`DiscordConnectionPanel.tsx`, `ChannelsMobileHub.tsx`, `DevicesAndKeysSection.tsx`):**
   - `DiscordConnectionPanel.tsx` ainda exige digitar Snowflakes manualmente, não exibe `invite_url` 1-clique nem status de `Message Content Intent` nem mapeamento visual Multi-Pulse.
   - `DevicesAndKeysSection.tsx` ainda possui literais `pt-BR` fora de `useI18n()` e ainda não exibe modo de push, teste de push nem compatibilidade/QR de download do APK.
   - `WorkspaceShell.tsx` ainda não envia heartbeat de presença ativa enquanto a aba/janela está em foco.

---

## 2. Invariantes de Segurança, Isolamento, Concorrência e Compatibilidade

1. **Alembic Linear Head Único:** `0083_discord_multi_pulse_and_mobile_push.py` (`down_revision = "0082_pulse_core_and_friend_migration"`), usando `sa.false()` / `sa.true()` para defaults booleanos cross-engine (`SQLite` + `Postgres`), `render_as_batch=True` em toda alteração de tabela existente, `ForeignKeyConstraint(..., ondelete="CASCADE"|"SET NULL")` alinhado ao `0082`, e `downgrade()` testado com `PRAGMA foreign_keys=ON`.
2. **Zero-Knowledge Push — Separação Explícita entre `WakePayload` e `RelayEnvelope`:**
   - **`WakePayload` (estritamente 6 campos opacos, zero PII/texto/título/resumo/user_id):**
     `{ "protocol_version": 1, "server_id_hash": "<sha256_hex>", "event_id": "ev_<csprng>", "urgency": "immediate|normal|digest", "kind": "wake|dismiss", "sent_at": "<iso8601_utc>" }`.
   - **Modo A (`relay`):** envia o `RelayEnvelope` `{"push_token": "<decrypted_fcm_token>", "payload": <WakePayload>}` apenas para `ORIN_PUSH_RELAY_URL` (variável de ambiente do servidor, **nunca** fornecida pelo usuário, sujeita à mesma política HTTPS + anti-SSRF + IP pinning). Quando `ORIN_PUSH_RELAY_URL` não está configurada, `GET /v1/mobile/compatibility` omite `"relay"` de `supported_push_modes` e `MobilePushDispatcher` retorna `status="unconfigured"` de forma limpa sem erro ruidoso.
   - **Modo B (`unified_push`):** envia **apenas** `<WakePayload>` (sem `push_token`) para o `push_endpoint_url` do dispositivo (validado por anti-SSRF + IP pinning).
   - **Modo C (`direct_sse`):** 100% soberano sem relay/Google — entrega via `GET /v1/events/mobile-stream`.
   - Ao acordar de um wake, o APK autentica-se diretamente na VPS do usuário e baixa os detalhes reais em `GET /v1/mobile/notifications/{event_id}` (isolado por `user_id` + `event_id` CSPRNG único por linha de entrega).
3. **Anti-SSRF Sem TOCTOU (DNS Pinning no Socket):**
   - Validação de URL (`src/agentos/mobile_push/ssrf.py`): apenas `https://`, sem `username`/`password`, porta estritamente em `{443, 8443}` (ou `None` → 443), hostname válido.
   - Resolução DNS via `socket.getaddrinfo`: para **todos** os registros A e AAAA retornados, desempacotar `addr.ipv4_mapped` quando IPv6 mapeado (`::ffff:127.0.0.1`, `::ffff:169.254.169.254`), exigir `addr.is_global is True` e rejeitar `is_private`, `is_loopback`, `is_link_local`, `is_multicast`, `is_reserved`, `is_unspecified` (incluindo CGNAT `100.64.0.0/10` e metadata `169.254.169.254`).
   - **Pinning real de conexão (`PinnedHttpsTransport`):** transporte `httpx`/`httpcore` customizado (subclasse de `httpcore.SyncNetworkBackend` / `AsyncNetworkBackend`) que conecta o socket TCP diretamente ao IP validado preservando `sni_hostname=hostname`, verificação de certificado TLS e header `Host`, com `follow_redirects=False` e timeout de 5s. Isso elimina completamente DNS rebinding (TOCTOU). (Em testes unitários, transporte mock injetado continua permitido.)
4. **Criptografia HKDF por Perfil (`enc:v2:`):** `dedicated_bot_token_ciphertext` em `discord_pulse_routes` e `push_token_ciphertext` em `security_devices` sempre cifrados via `ProviderSecretCipher.for_user(user_id)`. Nunca expor plaintext em respostas HTTP, exceções ou logs.
5. **Fail-Closed em Permissões, Escopos e Ownership de Dispositivo (`B3`, `M1`, `M2`):**
   - `AuthenticatedPrincipal` (`src/agentos/api/security.py`) ganha campo opcional `device_id: str | None = None` (populado por `SessionSecurityService._authenticate_device_token`, preservando compatibilidade retroativa com default `None`).
   - **Regras de autorização de Push (`mobile.push.write` = `{"pulse:interact", "code:full"}` — NUNCA `pulse:read`!):**
     - `credential_kind == "device"`: **só pode** registrar, atualizar, desregistrar ou testar o **próprio** `device_id == principal.device_id` (`403` se tentar outro `device_id` do mesmo usuário; `404` se `device_id` for de outro usuário ou inexistente — mantendo `test_profile_isolation.py`).
     - `credential_kind == "pat"`: requer escopo `"code:full"` para gerenciar dispositivos do usuário (`pulse:read` e `pulse:interact` PATs não podem sobrescrever push de dispositivos pareados!).
     - `credential_kind in {"session", "loopback", "cli_token"}`: pode gerenciar qualquer dispositivo pertencente a `principal.user_id`.
   - `presence.write` (`POST /v1/presence/heartbeat`): requer `{"pulse:interact", "code:full"}` (nunca `pulse:read`, impedindo DoS de supressão de notificações por token somente-leitura).
   - `discord.read` (`GET /v1/integrations/discord`, `GET /v1/discord/guilds`, `GET /v1/discord/guilds/{guild_id}/channels`, `GET /v1/discord/pulse-routes`): `{"pulse:read", "code:full"}`.
   - `discord.write` (`PUT/DELETE /v1/integrations/discord`, `POST /v1/integrations/discord/test`, `PUT/DELETE /v1/discord/pulse-routes/{pulse_id}`): `{"pulse:interact", "code:full"}` (habilita controle completo do Discord também pelo App Android pareado).
   - `GET /v1/mobile/compatibility`: **endpoint público de metadados não-sensíveis da instância** (sem exigir autenticação nem `code:full`, classificado em `INSTANCE` em `test_profile_isolation.py`, retornando apenas `min_apk_version`, `latest_apk_version`, `apk_download_url`, `sha256`, `supported_push_modes`, `server_version`).
6. **Segurança e Atomicidade de Decisões & Entregas (`M3`, `M4`, `B6`):**
   - `PulseStore.transition_initiative_state(...)`: compare-and-swap atômico (`UPDATE pulse_initiatives SET ... WHERE initiative_id = :id AND user_id = :uid AND state IN (:allowed)`) compartilhado entre `pulse_routes.py` e Discord `pulse_handlers.py` — impede duplo dispatch concorrente de worktrees/conversas.
   - `pulse_notification_deliveries.status` inclui estado intermediário `'sending'`: `flush_due_deliveries()` faz claim atômico `'grace_delayed'|'queued_digest' -> 'sending'`, re-checa o estado da iniciativa antes de chamar Discord/Push **e** após persistir `external_message_id` (se foi resolvida *in-flight*, edita/desabilita o card imediatamente e consome bindings), só então finalizando `'sent'` ou `'failed'`.
   - `InitiativeDecisionRequest.resolved_via`: restrito a `Literal["web", "desktop", "android", "mobile", "discord", "api"]`, renderizado exclusivamente via chaves de tradução i18n (`pulse.resolved_via.*`), nunca interpolado diretamente.
   - **Taint Warning no Discord (`M4`):** quando `initiative.tainted=True`, `build_pulse_initiative_card` renderiza alerta explícito localizado (*"External source — review carefully before approving"* / *"Fonte externa — revise com atenção antes de aprovar"*).
   - **Bots Dedicados & Allowlist (`B6`):**
     - `DiscordBridgeService` propaga `rest_client` originário e `route_pulse_id` para `handle_message_create` e `handle_interaction_create`.
     - Autorização de canal em guildas (`B-15`) permite canal (ou thread cujo `parent_id` bate) se estiver em `config.allowed_channel_ids` **OU** em qualquer `discord_pulse_routes` ativa (`enabled=True`) do `user_id`, mantendo `config.allowed_discord_user_ids` estritamente fail-closed.
     - Rejeitar (`409` / `400`) bot dedicado cujo `bot_user_id` validado colida com o bot global ou com outro Pulse do mesmo usuário; nunca iniciar runner dedicado se `allowed_discord_user_ids` estiver vazio.
     - Ao deletar um Pulse (`DELETE /v1/pulses/{pulse_id}`), parar imediatamente seu runner dedicado (`discord_bridge.stop_pulse_runner(user_id, pulse_id)`), além do `ON DELETE CASCADE` no banco.
7. **Suporte Nativo a `combined` E `ORIN_SERVE_MULTIPROCESS=1` (`B4`):**
   - `run_combined()` (`src/agentos/launcher/internal.py`) passa `notification_router=services.notification_router` para `run_scheduler_loop(...)`.
   - `workers/scheduler.py` aceita `notification_router` opcional e, quando `None` (ex.: processo `scheduler` isolado sob `ORIN_SERVE_MULTIPROCESS=1`), constrói um `PulseNotificationRouter` standalone apoiado no banco compartilhado (`PostgresDiscordStore` + `ProviderSecretCipher` + `MobilePushDispatcher` + `PresenceStore`), passando-o a `PulseEngine(..., notification_router=router)`.
   - Quando `discord_bridge` está in-process (`combined`), o router usa o bridge thread-safe (`run_coroutine_threadsafe`); quando `discord_bridge` é `None` (processo `scheduler` separado), o router usa `DiscordRestClient` efêmero com o token cifrado da tabela `discord_bot_configs`/`discord_pulse_routes` e grava os `discord_interaction_bindings` no banco compartilhado (o processo `backend` recebe os cliques via Gateway e resolve os bindings do mesmo banco!).

---

## 3. Esquema de Banco de Dados — Migração `0083_discord_multi_pulse_and_mobile_push.py`

**Arquivo:** `src/agentos/persistence/postgres/migrations/versions/0083_discord_multi_pulse_and_mobile_push.py`  
**Espelho em:** `src/agentos/persistence/postgres/schema.py`

### 3.1 Novas Tabelas

1. **`discord_pulse_routes`**
   - `route_id`: `String(64)` PK
   - `user_id`: `String(255)` NOT NULL
   - `pulse_id`: `String(64)` NOT NULL
   - `delivery_mode`: `String(16)` NOT NULL, `server_default="dm"` — `CheckConstraint("delivery_mode IN ('dm', 'channel', 'thread')", name="ck_discord_pulse_routes_mode")`
   - `guild_id`: `String(64)` NULL
   - `channel_id`: `String(64)` NULL
   - `thread_id`: `String(64)` NULL
   - `dedicated_bot_token_ciphertext`: `Text` NULL
   - `dedicated_bot_token_hint`: `String(32)` NULL
   - `dedicated_bot_application_id`: `String(64)` NULL
   - `dedicated_bot_user_id`: `String(64)` NULL
   - `dedicated_bot_username`: `String(120)` NULL
   - `voice_reply_enabled`: `Boolean` NOT NULL, `server_default=sa.false()`
   - `enabled`: `Boolean` NOT NULL, `server_default=sa.true()`
   - `created_at`: `DateTime(timezone=True)` NOT NULL
   - `updated_at`: `DateTime(timezone=True)` NOT NULL
   - Constraints/Indexes:
     - `ForeignKeyConstraint(["pulse_id"], ["pulse_instances.pulse_id"], ondelete="CASCADE", name="fk_discord_pulse_routes_pulse")`
     - `UniqueConstraint("user_id", "pulse_id", name="uq_discord_pulse_routes_user_pulse")`
     - `Index("ix_discord_pulse_routes_user", "user_id")`
     - `Index("ix_discord_pulse_routes_channel", "user_id", "channel_id")`

2. **`pulse_notification_deliveries`**
   - `delivery_id`: `String(64)` PK
   - `user_id`: `String(255)` NOT NULL
   - `pulse_id`: `String(64)` NOT NULL
   - `initiative_id`: `String(64)` NULL
   - `event_id`: `String(64)` NOT NULL (CSPRNG `ev_<token_urlsafe(24)>`, único globalmente)
   - `channel_kind`: `String(24)` NOT NULL — `CheckConstraint("channel_kind IN ('web', 'discord', 'mobile_push', 'mobile_stream')", name="ck_pulse_notif_deliveries_channel")`
   - `urgency`: `String(16)` NOT NULL, `server_default="normal"` — `CheckConstraint("urgency IN ('immediate', 'normal', 'digest')", name="ck_pulse_notif_deliveries_urgency")`
   - `target_ref`: `String(128)` NOT NULL (ex.: `device:<device_id>`, `discord:<channel_id>`, `web:sse`)
   - `status`: `String(24)` NOT NULL — `CheckConstraint("status IN ('pending', 'grace_delayed', 'queued_digest', 'sending', 'sent', 'resolved', 'failed', 'suppressed')", name="ck_pulse_notif_deliveries_status")`
   - `external_channel_id`: `String(64)` NULL
   - `external_message_id`: `String(64)` NULL
   - `payload_summary_json`: `Text` NULL
   - `scheduled_after`: `DateTime(timezone=True)` NULL
   - `sent_at`: `DateTime(timezone=True)` NULL
   - `resolved_at`: `DateTime(timezone=True)` NULL
   - `resolved_via`: `String(24)` NULL (alinhado com `pulse_initiatives.resolved_via`)
   - `last_error`: `Text` NULL
   - `created_at`: `DateTime(timezone=True)` NOT NULL
   - `updated_at`: `DateTime(timezone=True)` NOT NULL
   - Constraints/Indexes:
     - `ForeignKeyConstraint(["pulse_id"], ["pulse_instances.pulse_id"], ondelete="CASCADE", name="fk_pulse_notif_deliveries_pulse")`
     - `ForeignKeyConstraint(["initiative_id"], ["pulse_initiatives.initiative_id"], ondelete="SET NULL", name="fk_pulse_notif_deliveries_initiative")`
     - `UniqueConstraint("event_id", name="uq_pulse_notif_deliveries_event_id")`
     - `Index("uq_pulse_notif_deliveries_init_target", "user_id", "initiative_id", "channel_kind", "target_ref", unique=True, sqlite_where=text("initiative_id IS NOT NULL"), postgresql_where=text("initiative_id IS NOT NULL"))`
     - `Index("ix_pulse_notif_deliveries_user_status", "user_id", "status", "scheduled_after")`
     - `Index("ix_pulse_notif_deliveries_initiative", "user_id", "initiative_id")`

3. **`user_presence_heartbeats`** (`M5` — multi-tab & multi-surface safe)
   - `user_id`: `String(255)` NOT NULL
   - `surface`: `String(32)` NOT NULL — `CheckConstraint("surface IN ('web', 'desktop', 'mobile', 'discord')", name="ck_user_presence_surface")`
   - `client_id`: `String(64)` NOT NULL (UUID por aba/janela/app)
   - `active_conversation_id`: `String(255)` NULL
   - `window_focused`: `Boolean` NOT NULL, `server_default=sa.true()`
   - `last_seen_at`: `DateTime(timezone=True)` NOT NULL
   - `updated_at`: `DateTime(timezone=True)` NOT NULL
   - Constraints/Indexes:
     - `PrimaryKeyConstraint("user_id", "surface", "client_id", name="pk_user_presence_heartbeats")`
     - `Index("ix_user_presence_user_surface_seen", "user_id", "surface", "last_seen_at")`

### 3.2 Alterações em Tabelas Existentes (`batch_alter_table`)

1. **`discord_interaction_bindings` (`B1`):**
   - Alterar `target_conversation_id` para `nullable=True` e `target_turn_id` para `nullable=True`.
   - Recriar `CheckConstraint` `ck_discord_interaction_bindings_action_kind`:
     `action_kind IN ('ask_user', 'plan_decision', 'tool_permission', 'stop_session', 'pulse_initiative_decision', 'pulse_objective_confirm')`.
   - Adicionar `Index("ix_discord_interaction_bindings_user_message", "user_id", "discord_message_id")`.
   - No `downgrade()`: remover linhas onde `action_kind IN ('pulse_initiative_decision', 'pulse_objective_confirm') OR target_conversation_id IS NULL OR target_turn_id IS NULL`, remover índice `ix_discord_interaction_bindings_user_message`, restaurar `nullable=False` em ambas as colunas e restaurar o `CheckConstraint` original.
2. **`security_devices`:**
   - Adicionar colunas com `batch_alter_table`:
     - `push_mode`: `String(24)` NOT NULL, `server_default="relay"` (`CheckConstraint("push_mode IN ('relay', 'unified_push', 'direct_sse', 'disabled')", name="ck_security_devices_push_mode")`)
     - `push_endpoint_url`: `Text` NULL
     - `push_urgency_policy`: `String(24)` NOT NULL, `server_default="all"` (`CheckConstraint("push_urgency_policy IN ('all', 'approvals_only', 'urgent_only', 'muted')", name="ck_security_devices_push_urgency")`)
     - `push_locale`: `String(16)` NULL
     - `push_updated_at`: `DateTime(timezone=True)` NULL

---

## 4. Contratos de API, Escopos e Classificação de Isolamento

### 4.1 Novos & Atualizados Endpoints REST & SSE

| Método e Rota | Ação / Escopos (`session_security.py`) | Classificação `test_profile_isolation.py` | Descrição |
| --- | --- | --- | --- |
| `GET /v1/integrations/discord` *(atualizado)* | `discord.read` → `{"pulse:read", "code:full"}` | `SCOPED` *(já existe)* | Inclui `invite_url` (calculado localmente de `bot_application_id`, **sem** chamar Discord REST no polling de 5s!) e `message_content_intent` em cache (`enabled\|limited\|disabled\|unknown`). |
| `PUT/DELETE /v1/integrations/discord`, `POST /v1/integrations/discord/test` *(atualizado)* | `discord.write` → `{"pulse:interact", "code:full"}` | `SCOPED` *(já existe)* | Mensagem de teste localizada pelo `ui_locale` do perfil; `POST /test` atualiza cache de `message_content_intent`. |
| `GET /v1/discord/guilds` | `discord.read` → `{"pulse:read", "code:full"}` | `SCOPED` | Consulta guildas do bot (aceita `?pulse_id=` opcional validando ownership para bot dedicado), retorna `invite_url` e atualiza cache (>= 60s TTL) de `message_content_intent`. |
| `GET /v1/discord/guilds/{guild_id}/channels` | `discord.read` → `{"pulse:read", "code:full"}` | `SCOPED` | Valida `guild_id` como Snowflake (`normalize_optional_snowflake_id`), aceita `?pulse_id=` opcional, lista canais elegíveis + membros (fallback gracioso `members_intent_missing: true` se 403). |
| `GET /v1/discord/pulse-routes` | `discord.read` → `{"pulse:read", "code:full"}` | `LISTING` | Lista `discord_pulse_routes` do usuário autenticado (sem expor tokens; apenas `has_dedicated_bot_token` e `dedicated_bot_token_hint`). |
| `PUT /v1/discord/pulse-routes/{pulse_id}` | `discord.write` → `{"pulse:interact", "code:full"}` | `OWNED` | Upsert de rota Multi-Pulse. Valida ownership do `pulse_id` (`404`), coerência `delivery_mode` ↔ Snowflakes (`channel` exige `channel_id`, `thread` exige `thread_id`), e duplicidade de `bot_user_id` se bot dedicado informado. |
| `DELETE /v1/discord/pulse-routes/{pulse_id}` | `discord.write` → `{"pulse:interact", "code:full"}` | `OWNED` | Remove rota customizada e encerra runner dedicado (se ativo). Valida ownership (`404`). |
| `POST /v1/mobile/push/register` | `mobile.push.write` → `{"pulse:interact", "code:full"}` + regra por `credential_kind` (`B3`) | `SCOPED` | Registra/atualiza `push_mode`, `push_token` (HKDF), `push_endpoint_url` (anti-SSRF), `push_urgency_policy` e `push_locale`. Device token só pode atualizar o próprio `device_id` (`403` para outro do mesmo user; `404` se de outro user). PAT precisa de `code:full`. |
| `DELETE /v1/mobile/push/register/{device_id}` | `mobile.push.write` → `{"pulse:interact", "code:full"}` + regra `B3` | `OWNED` | Limpa `push_token_ciphertext`/`push_endpoint_url` e define `push_mode='disabled'`. |
| `POST /v1/mobile/push/test` | `mobile.push.write` → `{"pulse:interact", "code:full"}` + regra `B3` | `SCOPED` | Envia wake push de teste para o `device_id` (ou relata estado `direct_sse`/`unconfigured`). |
| `GET /v1/mobile/notifications/{notification_event_id}` | `pulse.read` → `{"pulse:read", "code:full"}` | `OWNED` (com seed real em `pulse_notification_deliveries`!) | Retorna payload completo da notificação (título, resumo, pulse_name, `actions`, `tainted`, `urgency`, `initiative_id`) pertencente a `principal.user_id`. |
| `GET /v1/mobile/compatibility` | Público não-sensível (`M1`) | `INSTANCE` | Retorna `{ "min_apk_version", "latest_apk_version", "apk_download_url", "sha256", "supported_push_modes", "server_version" }`. `supported_push_modes` inclui `"relay"` apenas se `ORIN_PUSH_RELAY_URL` estiver configurada e passar validação anti-SSRF. |
| `GET /v1/events/mobile-stream` | `events.read` (`sse.mobile`) → `{"pulse:read", "pulse:interact", "code:full"}` | `SCOPED` | Stream SSE soberano (Modo B sem Google/relay) recebendo `authenticate_sse_request` de `gateway.py`, replicando `_still_authorized()` (`revocation_epoch` + `is_credential_active`), `Last-Event-ID` (`pulse:<id>`) e `ActivitySignalBus` (`user:<user_id>`), emitindo eventos `pulse.*` + `notification.dismiss`. |
| `POST /v1/presence/heartbeat` | `presence.write` → `{"pulse:interact", "code:full"}` | `SCOPED` | Upsert em `user_presence_heartbeats` com `(user_id, surface, client_id)`. |

### 4.2 Ajustes em `stream_tickets.py`, `auth_routes.py`, `security.py` e `session_security.py`
- `src/agentos/accounts/stream_tickets.py`: adicionar `"sse.mobile"` a `VALID_STREAM_PURPOSES` (`m1`).
- `src/agentos/api/auth_routes.py:151`: adicionar `sse\.mobile` ao pattern de `StreamTicketRequest.purpose` (`B2`).
- `src/agentos/api/security.py`: adicionar `device_id: str | None = None` a `AuthenticatedPrincipal` (`B3`).
- `src/agentos/accounts/session_security.py`:
  - Popular `device_id=device.device_id` em `_authenticate_device_token`.
  - Mapear `discord.read` → `{"pulse:read", "code:full"}`, `discord.write` → `{"pulse:interact", "code:full"}`, `mobile.push.write` → `{"pulse:interact", "code:full"}`, `presence.write` → `{"pulse:interact", "code:full"}`, `("auth.stream_ticket", "sse.mobile")` → `{"pulse:read", "pulse:interact", "code:full"}`.
- `tests/integration/api/test_profile_isolation.py`:
  - Classificar todas as 12 novas rotas.
  - Seedar uma linha real de `pulse_notification_deliveries` para o usuário A (`notification_event_id`) para validar isolamento real em `GET /v1/mobile/notifications/{notification_event_id}` (`M6`), além de cobertura cross-user para `pulse-routes`, `mobile/push/register/{device_id}` e `mobile-stream`.

---

## 5. Arquitetura dos Workstreams (Execução Paralela sem Colisão de Arquivos)

```text
Fase A (Fundação)   : WS5.1 (Migração 0083 + Schema + Stores + Auth/Scopes/StreamTickets + i18n backend)
                          │
Fase B (Paralelo)   : WS5.2 (Mobile Push + Anti-SSRF IP Pinning + PresenceStore + Mobile API/SSE)
                    │ WS5.3 (Discord 2.0 REST Discovery + Slash Commands EN/PT-BR + Cards Formatter + Voice Reply + Discord Routes)
                          │
Fase C (Integração) : WS5.4 (NotificationRouter Cross-Channel + Discord pulse_handlers/Bridge Multi-Pulse + PulseEngine/Scheduler/Internal/Gateway Wiring + Isolation Tests)
                          │
Fase D (Frontend)   : WS5.5 (Discord 2.0 UI 3 Cards + Multi-Pulse Routing + Channels/Push/APK UI + Presence Heartbeat + i18n EN/PT-BR + Legacy Tests Updated)
                          │
Fase E (Validação)  : WS5.6 (Teste E2E Cross-Channel + Gates Packaging/Ruff/Alembic/Frontend + Loop Red Team)
```

---

### `WS5.1` — Migração `0083`, Schema, Stores Base, Escopos e i18n Backend
**Arquivos de responsabilidade exclusiva:**
- `src/agentos/persistence/postgres/migrations/versions/0083_discord_multi_pulse_and_mobile_push.py` (novo)
- `src/agentos/persistence/postgres/schema.py` (editar)
- `src/agentos/api/security.py` (adicionar `device_id: str | None = None` em `AuthenticatedPrincipal`)
- `src/agentos/accounts/stream_tickets.py` (adicionar `"sse.mobile"` em `VALID_STREAM_PURPOSES`)
- `src/agentos/api/auth_routes.py` (atualizar pattern `StreamTicketRequest.purpose` com `sse.mobile`)
- `src/agentos/accounts/session_security.py` (popular `device_id` em `_authenticate_device_token`, mapear `discord.read`, `discord.write`, `mobile.push.write`, `presence.write`, `sse.mobile`)
- `src/agentos/accounts/devices.py` (estender `DeviceRecord` com `push_mode`, `has_push_endpoint`, `push_urgency_policy`, `push_locale`, `push_updated_at`; adicionar `update_push_config`, `clear_push_config`, `list_push_eligible_devices`, `get_decrypted_push_token`, `get_device_for_user`)
- `src/agentos/discord/store.py` (atualizar `ALLOWED_BINDING_ACTION_KINDS` com `'pulse_initiative_decision'` e `'pulse_objective_confirm'`; permitir `target_conversation_id`/`target_turn_id` `None` para os 2 action kinds do Pulse em `DiscordInteractionBinding` e `create_binding`; adicionar `consume_bindings_for_message`; adicionar `DiscordPulseRoute` + CRUD `list_pulse_routes`, `get_pulse_route`, `upsert_pulse_route` com coerência `delivery_mode` ↔ Snowflakes (`m3`) e HKDF `for_user`, `delete_pulse_route`, `get_decrypted_dedicated_bot_token`, `list_enabled_dedicated_routes`, `find_route_by_bot_user_id`)
- `src/agentos/pulse/store.py` (adicionar método CAS atômico `transition_initiative_state(user_id, initiative_id, *, expected_states, new_state, ...)` para `M3`)
- `src/agentos/i18n/messages.py` (adicionar chaves `en` e `pt-BR` para Discord 2.0: `discord.test_confirmation`, cards de iniciativa/objetivo/digest, aviso `tainted`, labels `pulse.resolved_via.{web,desktop,android,mobile,discord,api}`, respostas dos comandos `/pulse` e `/chat`)
- **Testes:**
  - `tests/unit/persistence/test_migration_0083.py` (upgrade `0082→0083`, `downgrade 0083→0082`, `upgrade` novamente, `PRAGMA foreign_keys=ON`, nullability de `discord_interaction_bindings`, FKs CASCADE/SET NULL, unique constraints)
  - Extensão de `tests/unit/discord/test_discord_store_and_migrations.py`
  - Extensão de `tests/unit/accounts/test_devices_and_replay.py` e `tests/unit/accounts/test_magic_invites_and_scopes.py` (verificar `pulse:read` bloqueado em `mobile.push.write`/`presence.write` e `discord.write` aceito para `pulse:interact`)

**Gate `WS5.1`:** `alembic heads` = `0083_discord_multi_pulse_and_mobile_push (head)`, Ruff baseline OK, testes `0083` + `discord_store` + `devices` + `magic_invites_and_scopes` + `pulse_store` 100% verdes.

---

### `WS5.2` — Infraestrutura de Mobile Push (Zero-Knowledge + Anti-SSRF Pinning + Presence + Mobile API/SSE)
**Arquivos de responsabilidade exclusiva:**
- `src/agentos/mobile_push/__init__.py` (novo)
- `src/agentos/mobile_push/models.py` (novo — `PushMode`, `PushUrgency`, `WakePayload` estrito 6 campos, `RelayEnvelope`, `PushDeliveryResult`, `MobileNotificationPayload`)
- `src/agentos/mobile_push/ssrf.py` (novo — `validate_push_url`, resolução DNS com unwrap `ipv4_mapped` + `is_global`, porta `{443, 8443}`, e `PinnedHttpsTransport` em cima de `httpcore.SyncNetworkBackend` / `AsyncNetworkBackend` conectando ao IP validado com TLS SNI + `Host` + `follow_redirects=False`)
- `src/agentos/mobile_push/dispatcher.py` (novo — `MobilePushDispatcher` Dual-Mode `relay` / `unified_push` / `direct_sse` + verificação limpa `ORIN_PUSH_RELAY_URL` unconfigured + validação anti-SSRF do próprio relay URL + filtro por `push_urgency_policy`)
- `src/agentos/mobile_push/presence.py` (novo — `PresenceStore` sobre `user_presence_heartbeats` com PK `(user_id, surface, client_id)`: `record_heartbeat`, `is_user_actively_present(user_id, *, surfaces=("web", "desktop"), window_seconds=45)`, `prune_stale_heartbeats(max_age_hours=24)`)
- `src/agentos/api/mobile_push_routes.py` (novo — `register_mobile_push_routes(app, services, principal_for, *, authenticate_sse_request=None)` expondo os 7 endpoints: `POST /v1/mobile/push/register`, `DELETE /v1/mobile/push/register/{device_id}`, `POST /v1/mobile/push/test`, `GET /v1/mobile/notifications/{notification_event_id}`, `GET /v1/mobile/compatibility`, `GET /v1/events/mobile-stream` com `_still_authorized()` + `Last-Event-ID` + `ActivitySignalBus`, e `POST /v1/presence/heartbeat`)
- **Testes:**
  - `tests/unit/mobile_push/test_push_ssrf_and_zero_knowledge.py` (IPv4/IPv6 privados, `::ffff:127.0.0.1`, `::ffff:169.254.169.254`, CGNAT `100.64.0.1`, porta não-443/8443, redirects rejeitados, IP pinning no socket, garantia Zero-Knowledge de `WakePayload` sem vazamento de título/resumo/user_id, `ORIN_PUSH_RELAY_URL` não configurada)
  - `tests/unit/mobile_push/test_presence_store.py` (multi-tab focus, blur de aba secundária não apaga foco da principal, `surface="mobile"` não atrasa Web/Desktop, janela 45s, pruning)
  - `tests/integration/api/test_mobile_push_and_stream.py` (regras `B3` para `device`/`pat`/`session`, `pulse:read` 403, `GET /v1/mobile/notifications/{notification_event_id}` cross-user 404, `GET /v1/mobile/compatibility` público, `GET /v1/events/mobile-stream` com ticket `sse.mobile`, `Last-Event-ID`, revogação em tempo real e isolamento)

**Gate `WS5.2`:** Ruff baseline OK e toda suíte `mobile_push` + `test_mobile_push_and_stream.py` verde.

---

### `WS5.3` — Discord 2.0: REST Discovery, Slash Commands Bilíngues (`/pulse`, `/chat`), Cards Interativos e Áudio Bidirecional
**Arquivos de responsabilidade exclusiva:**
- `src/agentos/discord/rest_client.py` (adicionar `get_current_application`, `list_bot_guilds`, `list_guild_channels`, `list_guild_members`, `create_thread_from_message`, `build_bot_invite_url(application_id)`, `inspect_message_content_intent(application_info)`)
- `src/agentos/discord/formatter.py` (adicionar `build_pulse_initiative_card` incluindo aviso proeminente localizado quando `initiative.tainted=True`, `build_pulse_initiative_resolved_components` usando apenas lookup keys de `resolved_via`, `build_pulse_objective_card`, `build_pulse_objective_resolved_components`, `build_pulse_daily_digest_embed`)
- `src/agentos/discord/slash_commands.py` (converter `SLASH_COMMAND_DEFINITIONS` para `en-US` nativo com `name_localizations`/`description_localizations` `pt-BR`; adicionar `/pulse` (`status`, `ask`, `goal`, `pause`, `resume`) e `/chat`; manter retrocompatibilidade de `/status`, `/model` com opção `model|modelo` e `/code`)
- `src/agentos/discord/voice_reply.py` (novo — `synthesize_discord_voice_reply(engine, user_id, text, *, response_language=...) -> DiscordFileAttachment | None` com fallback silencioso se TTS não disponível)
- `src/agentos/api/discord_routes.py` (migrar `/v1/integrations/discord` para `discord.read`/`discord.write`; adicionar `invite_url` local e `message_content_intent` em cache TTL >= 60s — zero chamada Discord REST no polling de 5s; localizar `DISCORD_TEST_CONFIRMATION_MESSAGE` via `ui_locale`; adicionar `GET /v1/discord/guilds`, `GET /v1/discord/guilds/{guild_id}/channels` com validação Snowflake + `?pulse_id=` opcional, `GET /v1/discord/pulse-routes`, `PUT /v1/discord/pulse-routes/{pulse_id}` com validação ownership + duplicidade `bot_user_id`, `DELETE /v1/discord/pulse-routes/{pulse_id}`)
- **Testes:**
  - `tests/unit/discord/test_discord_2_formatter_and_rest.py`
  - Extensão de `tests/unit/discord/test_discord_slash_commands.py`
  - `tests/integration/api/test_discord_2_routes.py`
  - Atualização explícita de `tests/integration/api/test_discord_routes.py` (`M6` — validar mensagem localizada em `en` e `pt-BR` e novos campos `invite_url`/`message_content_intent`)

**Gate `WS5.3`:** Ruff baseline OK e toda suíte `tests/unit/discord/` + `tests/integration/api/test_discord*_routes.py` verde.

---

### `WS5.4` — `NotificationRouter` Cross-Channel, `DiscordBridgeService` Multi-Pulse & Wiring Runtime
**Arquivos de responsabilidade exclusiva:**
- `src/agentos/pulse/notification_router.py` (novo — `NotificationDeliveryStore` + `PulseNotificationRouter`:
  - `dispatch_initiative(...)`: checa `quiet_hours` → `queued_digest` (salvo `immediate`), checa `PresenceStore.is_user_actively_present(user_id, surfaces=("web", "desktop"), window_seconds=45)` → `grace_delayed` (`scheduled_after = now + 45s`) para `normal`, ou envia imediatamente.
  - `flush_due_deliveries(...)`: claim atômico `grace_delayed|queued_digest -> sending`, re-verifica estado da iniciativa antes e após persistir `external_message_id` (`M3`), consolida `queued_digest` em 1 único digest por Pulse ao sair de `quiet_hours`, suporta tanto `discord_bridge` in-process quanto `DiscordRestClient` efêmero em multiprocess (`B4`), e prune periódico (> 30 dias) + `purge_expired_bindings()` (`m4`).
  - `on_initiative_resolved(...)`: suprime entregas pendentes, emite `pulse.initiative.resolved`, edita automaticamente mensagens Discord correspondentes com botões desabilitados e origem localizada, consome bindings abertos da mensagem, e dispara wake `dismiss` no push mobile.
  - `dispatch_daily_digest(...)`.)
- `src/agentos/discord/pulse_handlers.py` (novo — módulo coeso extraído do bridge contendo handlers de interação `pulse_initiative_decision` (`approve` com CAS atômico + `PulseOrchestrator`, `discuss_thread` criando thread vinculada em `discord_channel_routes`, `snooze`, `reject`), `pulse_objective_confirm` (`confirm`, `dismiss`), publicação de cards/digests e edição de resolução cross-channel)
- `src/agentos/discord/bridge_service.py` (integrar `pulse_store`, `notification_router` e `pulse_handlers`; propagar `rest_client` originário + `route_pulse_id` em `handle_message_create`/`handle_interaction_create`; autorizar canais de `discord_pulse_routes` no `B-15` mantendo `allowed_discord_user_ids` fail-closed; gerenciar runners dedicados por `(user_id, pulse_id)` + `stop_pulse_runner(user_id, pulse_id)`; integrar `synthesize_discord_voice_reply` quando `voice_reply_enabled=True`)
- `src/agentos/pulse/engine.py` (aceitar `notification_router` opcional; chamar `dispatch_initiative` ao criar iniciativa e `dispatch_daily_digest` no digest)
- `src/agentos/api/pulse_routes.py` (restringir `InitiativeDecisionRequest.resolved_via` a `Literal["web", "desktop", "android", "mobile", "discord", "api"]`; usar CAS atômico `transition_initiative_state`; chamar `notification_router.on_initiative_resolved(...)`; em `DELETE /v1/pulses/{pulse_id}`, chamar `discord_bridge.stop_pulse_runner(user_id, pulse_id)`)
- `src/agentos/workers/scheduler.py` (aceitar `notification_router` opcional ou construir fallback DB-backed em multiprocess; injetar no `PulseEngine`; rodar `flush_due_deliveries()` a cada 15s e pruning a cada 6h no `ThreadPoolExecutor`)
- `src/agentos/launcher/internal.py` (`run_combined` passa `notification_router=services.notification_router` para `run_scheduler_loop`)
- `src/agentos/bootstrap/production.py` & `src/agentos/api/gateway.py` (instanciar `MobilePushDispatcher`, `PresenceStore`, `PulseNotificationRouter`, injetar em `PulseEngine`, `DiscordBridgeService` e `ApiServices`, registrar `register_mobile_push_routes(app, services, principal_for, authenticate_sse_request=_authenticate_sse_request)`)
- `tests/integration/api/test_profile_isolation.py` (classificar todas as 12 novas rotas + seed real de `pulse_notification_deliveries` para `{notification_event_id}` + testes cross-user de `pulse-routes`, `mobile/push` e `mobile-stream`)
- **Testes:**
  - `tests/unit/pulse/test_notification_router.py`
  - `tests/unit/discord/test_discord_pulse_interactions.py`

**Gate `WS5.4`:** `test_profile_isolation.py` 100% verde, toda suíte `pulse/`, `discord/`, `mobile_push/` e `test_pulse_routes_and_sse.py` verde, Ruff baseline OK.

---

### `WS5.5` — Frontend Web/Desktop: Discord 2.0 Visual (3 Cards), Multi-Pulse Routing, Push & Channels Hub, Presence Heartbeat e i18n
**Arquivos de responsabilidade exclusiva:**
- `frontend/src/api/discord.ts` (adicionar `invite_url`, `message_content_intent`, `listDiscordGuilds`, `listDiscordGuildChannels`, `listDiscordPulseRoutes`, `upsertDiscordPulseRoute`, `deleteDiscordPulseRoute`)
- `frontend/src/api/mobilePush.ts` (novo — `getMobileCompatibility`, `testMobilePush`, `unregisterMobilePush`, `sendPresenceHeartbeat`)
- `frontend/src/features/mcp/DiscordConnectionPanel.tsx` + `frontend/src/features/mcp/discordConnection.css` (novo CSS com tokens `--orin-*` / Liquid Glass, zero hex/Tailwind solto):
  - **Card 1 — Instant Bot Connection & Illustrated Guide:** guia visual 3 passos com link ao Discord Developer Portal, campo seguro de Bot Token, botão 1-clique **"Add Bot to My Server"** (`invite_url`) e alerta em tempo real de `Message Content Intent`.
  - **Card 2 — Visual Server, Channel & Member Picker:** dropdown de servidores, chips/checkboxes com busca por nome para canais e membros (com aviso amigável quando `members_intent_missing`). **Compatibilidade garantida (`M6`):** quando nenhuma guilda foi carregada/descoberta (ou em estado inicial sem bot conectado), os campos `discord-allowed-users-input` e `discord-allowed-channels-input` permanecem diretamente visíveis e acessíveis (colapsando em acordeão *"Advanced: manual IDs"* apenas quando o seletor visual de servidores está populado); queries extras (`/v1/discord/guilds`, `/v1/discord/pulse-routes`) só disparam quando o bot está configurado (`has_bot_token`) e engolem erros silenciosamente sem quebrar mocks mínimos!
  - **Card 3 — Multi-Pulse → Discord Routing:** lista os Pulses do usuário com `<PulseAvatar />`, seletor de destino (`DM` / `#channel` / `Thread`), toggle *"Reply to voice notes with audio"* e acordeão opcional *"Dedicated bot token (optional)"*, persistindo via `PUT /v1/discord/pulse-routes/{pulse_id}`.
- `frontend/src/features/settings/DevicesAndKeysSection.tsx` & `frontend/src/features/settings/hubs/ChannelsMobileHub.tsx`:
  - Migrar 100% dos literais de `DevicesAndKeysSection.tsx` para `useI18n()`.
  - Exibir modo de push de cada dispositivo (`Zero-Knowledge Relay`, `Direct Stream`, `UnifiedPush`, `Disabled`), botão *"Send test push"* com feedback real e card de compatibilidade/download do APK com `<QrCodeSvg />` (preservando comportamento limpo em modo local onde `user_admin=false` — `m5`).
- `frontend/src/features/realtime/usePresenceHeartbeat.ts` (novo hook montado em `WorkspaceShell.tsx`):
  - Gera `client_id` estável por aba (`sessionStorage`), envia `POST /v1/presence/heartbeat` (`surface: isDesktop ? 'desktop' : 'web'`) a cada 30s somente enquanto `document.visibilityState === 'visible'` e janela focada, e envia 1 pulso `window_focused: false` em `blur`/`visibilitychange` oculto (tolerando falhas silenciosamente em modo offline/local).
- `frontend/src/i18n/locales/en/{settings,pulse}.json` & `frontend/src/i18n/locales/pt-BR/{settings,pulse}.json` — 100% paridade de chaves, zero emojis.
- **Testes Frontend:**
  - Extensão de `frontend/src/features/mcp/__tests__/DiscordConnection.test.tsx` (preservando os testes legados intactos + novos testes para os 3 cards, invite button, intent alert, dropdown de servidores/canais e Multi-Pulse routing)
  - Atualização explícita de `frontend/src/features/settings/__tests__/DevicesAndKeysSection.test.tsx` (`M6` — envolto em `<I18nProvider>` cobrindo `en` e `pt-BR`, mais status de push, botão test push e compatibilidade APK)
  - `frontend/src/features/realtime/__tests__/usePresenceHeartbeat.test.ts`
  - Ampliação de `frontend/tests/unit/i18n-guard.test.ts` incluindo `src/features/settings/DevicesAndKeysSection.tsx`, `src/features/mcp/DiscordConnectionPanel.tsx` e novos arquivos da Onda 5.

**Gate `WS5.5`:** `npm run typecheck`, `npm run lint`, `npm run build`, `design-guard.test.ts`, `i18n-guard.test.ts` e toda a suíte `npx vitest run` verdes.

---

### `WS5.6` — Validação End-to-End Cross-Channel, Empacotamento e Loop Red Team
- Teste de integração E2E `tests/integration/discord/test_wave5_cross_channel_sync.py`:
  1. Usuário ativo na Web (heartbeat < 45s) → iniciativa `normal` entra em `grace_delayed` (zero spam Discord/Mobile) → resolvida na Web antes dos 45s → entregas viram `suppressed`.
  2. Usuário ausente (sem heartbeat) → iniciativa `awaiting_approval` (incluindo cenário `tainted=True`) → entregue na rota Discord do Pulse Extra (com aviso de fonte externa + 4 botões) + Wake Payload Zero-Knowledge no Mobile (validando ausência de título/resumo/user_id no HTTP body enviado ao relay) → APK baixa detalhes em `GET /v1/mobile/notifications/{notification_event_id}` → usuário aprova via Mobile (`resolved_via='android'`) → SSE Web + Mobile recebem `pulse.initiative.resolved` **E** a mensagem no Discord é editada automaticamente com botões desabilitados + `"Approved via Mobile App at ..."`.
  3. Iniciativa durante `quiet_hours` → retida em `queued_digest` → ao sair de `quiet_hours`, `flush_due_deliveries()` consolida em 1 único embed Discord + 1 único wake `digest`.
  4. Clique concorrente `Approve` (Web + Discord) → CAS atômico garante exatamente 1 único dispatch no `PulseOrchestrator` (o segundo retorna conflito/consumido).
- Gates globais obrigatórios:
  - `alembic heads` → `0083_discord_multi_pulse_and_mobile_push (head)`
  - `scripts/check_ruff_baseline.py` → OK
  - `tests/test_packaging_hidden_imports.py` → OK
  - `tests/integration/api/test_profile_isolation.py` → OK
  - Suíte pytest (unit + integration Onda 5 e regressão Discord/Pulse/Accounts) → 100% verde
  - `cd frontend && npm run typecheck && npm run lint && npm run build && npx vitest run` → 100% verde
- **Loop de Auditoria Red Team (`gemini-4-neon-high`)** até `VEREDICT: APPROVED`.
