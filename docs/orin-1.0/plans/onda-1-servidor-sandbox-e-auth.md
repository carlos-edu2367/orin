# Plano Tático de Implementação — Orin 1.0.0 · Onda 1 (Servidor VPS, Sandbox Multi-Perfil, Auth Mobile, Shared Pool & `Orin Auto`)

- **Data:** 2026-12-03
- **Versão de referência do código:** `0.14.2` (commit `de22c611`, Alembic head `0080_discord_channel_routes`)
- **Fontes de verdade arquiteturais:**
  - [`docs/orin-1.0/02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md`](../02-SERVIDOR-VPS-E-SEGURANCA-MULTIPERFIL.md)
  - [`docs/orin-1.0/06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md`](../06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md)
  - [`docs/orin-1.0/07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md`](../07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md)
- **Decisões táticas aprovadas (03/12/2026):**
  1. **Escopo de UI na Onda 1:** **UI funcional já na Onda 1** (`/invite/:token`, `/setup` evoluído, telas funcionais de QR Pairing, Dispositivos, API Keys, Convites Mágicos e Shared AI Pool integradas ao shell atual + opção `Auto (Smart)` no seletor de modelo; banho estético Liquid Glass entra na Onda 3).
  2. **Topologia de Runtime na VPS (`orin serve`):** **Processo unificado leve (`combined`)** — API + worker + scheduler no mesmo processo Python, eliminando contenção `SQLITE_BUSY` e reduzindo ~500 MB de RAM; `voice-sidecar` local desligado por padrão na VPS (usa STT/TTS cloud do perfil ou Shared Pool) e ativável sob demanda via `--local-voice` / `ORIN_LOCAL_VOICE=1`.
  3. **Rede do Sandbox por Perfil:** **`pasta` (`passt`) / `slirp4netns` user-mode networking + bloqueio LAN/Metadata** (`--disable-host-loopback`, bloqueando RFC1918, link-local e `169.254.0.0/16`) + **Bridge UDS dedicado por turno** para o `TurnToolServer` MCP do Orin (`claude`/`codex`/`agy`), preservando `git` via SSH (porta 22), `npm`, `pip`, `cargo` e TCP público sem abrir brecha SSRF para `127.0.0.1` do host.
  4. **`Orin Auto` na Onda 1:** **Incluir o resolvedor `Orin Auto` (`provider="auto"`) já na Onda 1** acoplado ao **Instance Shared AI Pool** e ao `fair_use_budget`, permitindo que convidados via Link Mágico conversem imediatamente sem configurar provedores ou modelos.

---

## 0. Regras Inegociáveis de Execução

1. **Proteção de arquivos locais não-versionados do usuário:**
   `docs/plans/openbot-ondas/`, `docs/reports/openbot-study/`, `docs/superpowers/plans/2026-11-06-prompt-antigravity.md`, `frontend/scripts/scene-art/source/` e `uploads/` pertencem ao usuário. Proibido `git reset --hard`, `git checkout -- .`, `git clean`, `git add -A` ou `git add .`.
2. **TDD estrito por Workstream:**
   Cada Workstream (`WS1.x`) escreve primeiro seus testes unitários/integração, confirma a falha pelo motivo esperado e só então implementa até ficar verde.
3. **Execução limpa da suíte Python (sem falsos positivos de env herdada do Orin):**
   Sempre rodar pytest limpando variáveis herdadas do processo pai:
   ```bash
   env -u LOCALHOST_TRUST_ENABLED -u AGENTOS_ENV -u WEB_DIST_DIR -u DATABASE_URL ./.venv/Scripts/python.exe -m pytest <alvos> -q -p no:cacheprovider
   ```
4. **Gates obrigatórios ao fim de cada Workstream:**
   - Alembic linear head: `./.venv/Scripts/python.exe -m alembic heads` (exatamente 1 único head: `0081_server_devices_invites_and_shared_pool`).
   - Lint baseline Python: `./.venv/Scripts/python.exe scripts/check_ruff_baseline.py`.
   - Isolamento de perfis: `env -u LOCALHOST_TRUST_ENABLED -u AGENTOS_ENV -u WEB_DIST_DIR -u DATABASE_URL ./.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py -q -p no:cacheprovider`.
   - Empacotamento: `./.venv/Scripts/python.exe -m pytest tests/test_packaging_hidden_imports.py -q -p no:cacheprovider`.
   - Frontend (nos WSs que tocam UI): `cd frontend && npm run typecheck && npm run lint && NODE_OPTIONS=--no-experimental-webstorage npx vitest run` (incluindo `design-guard.test.ts`: zero cores hex/Tailwind cruas e zero emojis).

---

## 1. Achados Reais do Código Atual (5 Correções de Segurança & Runtime em `WS1.1`/`WS1.6`)

O mapeamento do repositório revelou 5 problemas concretos no modo servidor atual que serão corrigidos na Onda 1:

| ID | Arquivo e Linha | Problema Encontrado | Correção na Onda 1 |
| --- | --- | --- | --- |
| **B1** | `src/agentos/launcher/serve.py:78` e `src/agentos/launcher/internal.py:19` | `ServeSupervisor` itera sobre todos os 5 itens de `SERVICES` (`backend`, `worker`, `scheduler`, `voice-sidecar`, `combined`). `backend` e `combined` disputam a mesma `ORIN_BACKEND_PORT`, e `voice-sidecar` sobe mesmo em VPS headless. | `command_serve` passa a subir `("combined",)` por padrão (e adiciona `"voice-sidecar"` apenas quando `--local-voice` ou `ORIN_LOCAL_VOICE=1`, com flag `--multiprocess` opcional para `backend+worker+scheduler`). |
| **B2** | `src/agentos/live_voice/session.py:1163-1169` | Os WebSockets `/v1/conversations/{conversation_id}/live` e `/live-voice` chamam `principal_for(websocket)` em vez de `principal_for_websocket` e **não verificam se `conversation_id` pertence a `principal.user_id`** (`PostgresSecurityService.authorize` ignora `resource_id`). | Migrar para `principal_for_websocket` (com suporte a `stream_ticket` de 30s) e validar `conversations.c.user_id == principal.user_id` antes de `websocket.accept()`, retornando close `4404` caso pertença a outro perfil. |
| **B3** | `src/agentos/persistence/postgres/security.py:78-82` e `src/agentos/accounts/session_security.py:80-81` | Autenticação via `Authorization: Bearer <pat>` não consulta a tabela `users`: um PAT de usuário desativado (`active=False`) ou em troca obrigatória de senha (`must_change_password=True`) continua autenticando. | Em `SessionSecurityService.authenticate`, validar `user = self._users.get(user_id)` (`active=True`, `must_change_password=False`), verificar expiração (`expires_at`) e interseção entre escopos do token/device e papel atual do usuário. |
| **B4** | `src/agentos/bootstrap/production.py:308-309` | `derive_csrf_secret(encryption_key)` lê apenas `AGENTOS_PROVIDER_ENCRYPTION_KEY` / `APP_MASTER_KEY`; quando a chave mestra vem de `load_master_key()` (`master.key`), deriva o segredo CSRF a partir de `""`. | Resolver a chave mestra unificada via helper `resolve_instance_master_secret()` (env -> `ORIN_MASTER_KEY` -> `load_master_key()`), falhando fechado em `RuntimeMode.SERVER` se ausente. |
| **B5** | `src/agentos/hooks/runners.py:66` e `src/agentos/providers/claude_cli/command.py:113-121` | `CommandHookRunner.run` repassa `dict(os.environ)` inteiro; `build_isolated_claude_env` filtra apenas `ANTHROPIC_*`/`OPENAI_*`/`CLAUDE_*`, vazando `AGENTOS_PROVIDER_ENCRYPTION_KEY`, `APP_MASTER_KEY`, `ORIN_*` e `DATABASE_URL` para processos filhos. | Centralizar sanitização em `sanitize_untrusted_child_env()` removendo todas as chaves `ORIN_*`, `AGENTOS_*`, `APP_MASTER_KEY`, `DATABASE_URL` e segredos do daemon em hooks, `Bash`, `VerifyProject`, `Preview`, `mcp_stdio` e nos 3 CLIs. |

---

## 2. Esquema de Banco de Dados — Migração `0081_server_devices_invites_and_shared_pool.py`

> **Nota sobre a cadeia linear do Alembic:** O head atual do repositório é `0080_discord_channel_routes`. Como a Onda 1 é implementada antes da Onda 2, esta migração assume o número **`0081`** (e a migração do motor Pulse na Onda 2 passa a ser `0082`).

Todas as alterações usam inspeção idempotente (`sa.inspect(op.get_bind())`) e `with op.batch_alter_table(...) as batch:` para compatibilidade total com SQLite + PostgreSQL:

### 2.1 Alterações em Tabelas Existentes
1. **`users` (`op.batch_alter_table("users")`)**:
   - `ui_locale`: `String(16)`, `nullable=False`, `server_default="en"` (contas pré-existentes no upgrade recebem `"pt-BR"` para zero quebra visual; novas instalações seguem escolha do setup/convite com default `"en"`).
   - `preferred_language`: `String(32)`, `nullable=False`, `server_default="auto"` (aceita qualquer tag BCP-47 ou nome natural de idioma).
   - `experience_mode`: `String(16)`, `nullable=False`, `server_default="auto"` (`'auto' | 'standard' | 'developer'`).
2. **`security_pats` (`op.batch_alter_table("security_pats")`)**:
   - `name`: `String(128)`, `nullable=False`, `server_default="API Key"`
   - `token_prefix`: `String(24)`, `nullable=False`, `server_default="orin_pat_"` (ex.: `"orin_pat_a1b2..."` para identificação visual segura na UI)
   - `last_used_at`: `DateTime(timezone=True)`, `nullable=True`
   - `expires_at`: `DateTime(timezone=True)`, `nullable=True`

### 2.2 Novas Tabelas
1. **`security_devices`** (sessões de dispositivos móveis e clientes pareados):
   - `device_id` (`String(64)`, PK — `dev_<uuid4>`)
   - `user_id` (`String(255)`, NOT NULL, index `ix_security_devices_user`)
   - `device_name` (`String(128)`, NOT NULL — ex.: `"Pixel 9 Pro"`)
   - `platform` (`String(32)`, NOT NULL — `'android' | 'ios' | 'desktop' | 'cli'`)
   - `public_key_pem` (`Text`, nullable — chave pública do Android Keystore para binding criptográfico)
   - `token_family_id` (`String(64)`, NOT NULL — para revogação atômica em detecção de reuso de refresh token)
   - `current_refresh_digest` (`String(64)`, NOT NULL, unique `uq_security_devices_refresh`)
   - `previous_refresh_digest` (`String(64)`, nullable — permite detecção imediata de replay/roubo)
   - `access_token_digest` (`String(64)`, NOT NULL, index `ix_security_devices_access`)
   - `access_expires_at` (`DateTime(timezone=True)`, NOT NULL — TTL curto de 15 min)
   - `refresh_expires_at` (`DateTime(timezone=True)`, NOT NULL — TTL deslizante de 90 dias)
   - `scopes` (`JSON`, NOT NULL — default `["api", "pulse:read", "pulse:interact", "pulse:approve"]`)
   - `push_token_ciphertext` (`Text`, nullable — cifrado via `ProviderSecretCipher` HKDF do `user_id`)
   - `last_ip` (`String(64)`, nullable), `last_seen_at` (`DateTime(timezone=True)`, NOT NULL)
   - `revoked` (`Boolean`, NOT NULL, `server_default="false"`)
   - `created_at` (`DateTime(timezone=True)`, NOT NULL)
2. **`security_pairing_codes`** (QR Code efêmero para parear celular em 5s):
   - `pairing_id` (`String(64)`, PK)
   - `user_id` (`String(255)`, NOT NULL, index)
   - `code_digest` (`String(64)`, NOT NULL, unique)
   - `scopes` (`JSON`, NOT NULL)
   - `expires_at` (`DateTime(timezone=True)`, NOT NULL — TTL estrito de 120s)
   - `consumed_at` (`DateTime(timezone=True)`, nullable)
   - `created_at` (`DateTime(timezone=True)`, NOT NULL)
3. **`security_invites`** (Links/QRs Mágicos para convidados não-técnicos):
   - `invite_id` (`String(64)`, PK — `inv_<uuid4>`)
   - `created_by_user_id` (`String(255)`, NOT NULL)
   - `token_digest` (`String(64)`, NOT NULL, unique `uq_security_invites_token`)
   - `suggested_display_name` (`String(128)`, nullable)
   - `role` (`String(16)`, NOT NULL, `server_default="member"`, check `role IN ('admin', 'member')`)
   - `default_ui_locale` (`String(16)`, NOT NULL, `server_default="en"`)
   - `default_preferred_language` (`String(32)`, NOT NULL, `server_default="auto"`)
   - `use_shared_ai_pool` (`Boolean`, NOT NULL, `server_default="true"`)
   - `daily_budget_usd` (`Numeric(10, 4)`, nullable — override opcional da cota padrão do pool)
   - `max_uses` (`Integer`, NOT NULL, `server_default="1"`), `uses_count` (`Integer`, NOT NULL, `server_default="0"`)
   - `expires_at` (`DateTime(timezone=True)`, NOT NULL — default 7 dias)
   - `revoked` (`Boolean`, NOT NULL, `server_default="false"`)
   - `accepted_user_id` (`String(255)`, nullable), `created_at` (`DateTime(timezone=True)`, NOT NULL)
4. **`security_stream_tickets`** (tickets de uso único de 30s para SSE e WebSockets sem expor Bearer em URL):
   - `ticket_digest` (`String(64)`, PK)
   - `user_id` (`String(255)`, NOT NULL)
   - `credential_ref` (`String(255)`, NOT NULL)
   - `scopes` (`JSON`, NOT NULL)
   - `purpose` (`String(64)`, NOT NULL — `'sse.global' | 'sse.stream' | 'ws.live_voice' | 'ws.browser'`)
   - `expires_at` (`DateTime(timezone=True)`, NOT NULL — TTL 30s)
   - `consumed_at` (`DateTime(timezone=True)`, nullable)
5. **`instance_shared_providers`** (Pool Compartilhado de IA, Voz e Pesquisa da Instância):
   - `provider` (`String(32)`, PK — ex.: `'openrouter' | 'openai' | 'anthropic' | 'nvidia' | 'brave_search'`)
   - `enabled` (`Boolean`, NOT NULL, `server_default="false"`)
   - `api_key_ciphertext` (`Text`, nullable — cifrado sob escopo HKDF `"instance:shared"`)
   - `base_url` (`String(512)`, nullable)
   - `default_fast_model` (`String(128)`, nullable)
   - `default_smart_model` (`String(128)`, nullable)
   - `default_vision_model` (`String(128)`, nullable)
   - `default_stt_model` (`String(128)`, nullable), `default_tts_model` (`String(128)`, nullable)
   - `member_daily_token_limit` (`Integer`, NOT NULL, `server_default="500000"`)
   - `member_daily_cost_limit_usd` (`Numeric(10, 4)`, NOT NULL, `server_default="2.0000"`)
   - `updated_by_user_id` (`String(255)`, NOT NULL), `updated_at` (`DateTime(timezone=True)`, NOT NULL)
6. **`instance_shared_usage_daily`** (contabilização leve de `fair_use_budget` por perfil e dia UTC):
   - `user_id` (`String(255)`, PK), `usage_date` (`String(10)`, PK — `'YYYY-MM-DD'`)
   - `input_tokens` (`Integer`, NOT NULL, `server_default="0"`)
   - `output_tokens` (`Integer`, NOT NULL, `server_default="0"`)
   - `estimated_cost_usd` (`Numeric(12, 6)`, NOT NULL, `server_default="0"`)
   - `request_count` (`Integer`, NOT NULL, `server_default="0"`)
   - `updated_at` (`DateTime(timezone=True)`, NOT NULL)

---

## 3. Criptografia HKDF por Perfil (`enc:v2:`) em `ProviderSecretCipher`

Evolução de `src/agentos/persistence/provider_secrets.py`:
- Novo método `cipher.for_scope(scope: str) -> ScopedSecretCipher` (atalhos `cipher.for_user(user_id)` -> `scope = f"user:{user_id}"` e `cipher.for_instance()` -> `scope = "instance:shared"`).
- **Derivação criptográfica:** `HKDF(algorithm=hashes.SHA256(), length=32, salt=b"orin-provider-secret-hkdf-v2", info=scope.encode("utf-8")).derive(master_key_bytes)` codificado em `urlsafe_b64encode` para `Fernet`.
- **Formato de armazenamento:** `"enc:v2:" + fernet_scoped.encrypt(plaintext).decode()`.
- **Retrocompatibilidade sem perda:** `decrypt(value, *, scope)` aceita:
  - `enc:v2:...`: decifra exclusivamente com a subchave HKDF do `scope` informado (tentar decifrar ciphertext do `user_A` passando `user_B` falha criptograficamente com `InvalidToken`!).
  - `enc:v1:...`: decifra com a chave legada de instância para não quebrar instalações `0.14.x` existentes, e regrava como `enc:v2:` na próxima atualização do registro.
- Atualização dos 8 adaptadores consumidores (`provider_api_keys.py`, `web_search.py`, `discord/store.py`, `oauth/token_store.py`, `mcp/service.py`, `mcp/oauth_records.py`, `plugins/user_config.py`, `browser/handoff_store.py`).

---

## 4. Contratos HTTP/WS, Escopos e Classificação em `test_profile_isolation.py`

### 4.1 Matriz de Escopos de Credenciais (`SessionSecurityService`)
- Sessão Cookie Web (`agentos_session`) e Device Token padrão: escopos completos do papel (`api`, `pulse:*`, `code:full`, e `admin` se `role == 'admin'`).
- Personal Access Tokens (`orin_pat_...`) e Devices restritos: validados por prefixo de rota/ação:
  - `pulse:read`: leitura de perfil, conversas/feed do Pulse e eventos SSE.
  - `pulse:interact`: enviar mensagens/voz ao Pulse, criar objetivos.
  - `pulse:approve`: aprovar/rejeitar propostas do Pulse.
  - `code:full`: criar/operar sessões `Orin Code` e `Orin Chat`, terminal, arquivos, pipelines e MCPs.
  - `admin`: rotas `/v1/admin/*` (sempre exige também `user.role == 'admin'` ativo no banco).

### 4.2 Novas Rotas e Classificação Obrigatória em `tests/integration/api/test_profile_isolation.py`

| Método & Rota | Descrição | Classe em `test_profile_isolation.py` |
| --- | --- | --- |
| `PATCH /v1/auth/preferences` | Atualiza `display_name`, `ui_locale`, `preferred_language`, `experience_mode` do próprio usuário | `SCOPED` |
| `POST /v1/auth/stream-ticket` | Emite ticket efêmero de 30s uso único para abrir SSE ou WebSocket | `SCOPED` |
| `POST /v1/auth/devices/pairing-code` | Gera QR payload efêmero (120s) para parear celular | `SCOPED` |
| `POST /v1/auth/devices/pair` | Troca `pairing_code` (ou `username+password`) por `access_token` + `refresh_token` | `AUTH` |
| `POST /v1/auth/devices/refresh` | Rotaciona `refresh_token` (revoga família inteira se detectar reuso) | `AUTH` |
| `GET /v1/auth/devices` | Lista aparelhos conectados do próprio perfil | `LISTING` |
| `DELETE /v1/auth/devices/{device_id}` | Revoga um aparelho do próprio perfil (`404` se de outro perfil) | `OWNED` |
| `GET /v1/auth/pats` | Lista API Keys (`orin_pat_...`) do próprio perfil (sem expor segredo) | `LISTING` |
| `POST /v1/auth/pats` | Cria nova API Key com escopos selecionados e validade opcional | `CREATE` |
| `DELETE /v1/auth/pats/{credential_ref}` | Revoga API Key do próprio perfil (`404` se de outro perfil) | `OWNED` |
| `GET /v1/auth/invites/{token}` | Inspeciona metadados públicos do convite mágico (nome do servidor, idioma sugerido) | `AUTH` |
| `POST /v1/auth/invites/{token}/accept` | Cria perfil convidado em 1 passo (nome, idioma preferido, senha) e já abre sessão | `AUTH` |
| `GET /v1/admin/invites` | Lista convites gerados na instância | `ADMIN` |
| `POST /v1/admin/invites` | Gera Link Mágico + QR payload de convite | `ADMIN` |
| `DELETE /v1/admin/invites/{invite_id}` | Revoga convite pendente | `ADMIN` |
| `GET /v1/admin/shared-pool` | Lê configuração e consumo por perfil do Instance Shared AI Pool | `ADMIN` |
| `PUT /v1/admin/shared-pool/{provider}` | Configura chave compartilhada, modelos padrão e `fair_use_budget` | `ADMIN` |
| `DELETE /v1/admin/shared-pool/{provider}` | Remove chave compartilhada de um provedor | `ADMIN` |
| `GET /v1/shared-pool/status` | Retorna ao perfil autenticado se há IA/Voz pronta de fábrica (`ready: bool`, ritmo restante em % amigável, zero chaves expostas) | `SCOPED` |
| `GET /v1/conversations/{conversation_id}/preview-proxy/{path:path}` | Túnel HTTP reverso autenticado para dev server rodando dentro do sandbox do dono | `OWNED` |

> Além das `APIRoute` acima, adicionaremos `tests/integration/api/test_websocket_profile_isolation.py` testando explicitamente que o Perfil B recebe close `4404` ao tentar abrir `/v1/conversations/{conv_A}/live`, `/live-voice` e `/browser/screen` com cookie, Bearer ou `stream_ticket`.

---

## 5. Arquitetura do `ProfileSandboxManager` (`src/agentos/sandbox/`)

### 5.1 Estrutura do Pacote `src/agentos/sandbox/`
- `models.py`: `SandboxMode` (`NONE | BWRAP | PODMAN`), `SandboxProfileLayout`, `SandboxLimits`, `SandboxSpawnSpec`.
- `layout.py`: provisiona `<data>/users/<user_id>/{home,workspaces,files,tmp,cli-cwd,run}` com permissões `0700`, `.gitconfig` limpo e `XDG_*` isolados.
- `network_guard.py`:
  - Inicia namespace de rede user-mode via **`pasta` (`passt`)** (preferencial se instalado) ou **`slirp4netns --disable-host-loopback --enable-sandbox`**, impedindo tráfego para `127.0.0.1` do host.
  - Configura regras de bloqueio para ranges internos RFC1918 (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), link-local/Cloud Metadata (`169.254.0.0/16`, `fe80::/10`) e CGNAT interna, liberando internet pública (`HTTPS`, `SSH` porta 22 para `git`, registros `npm`/`pypi`/`crates.io`).
  - Fallback seguro: se nem `pasta` nem `slirp4netns` estiverem presentes, cai para `--unshare-net` + `ProfileEgressProxy` HTTP/HTTPS via Unix Domain Socket (baseado em `src/agentos/browser/local_proxy.py`).
- `mcp_bridge.py` (`SandboxMcpBridge`):
  - Resolve o requisito dos CLIs (`claude`, `codex`, `agy`) que exigem `http://127.0.0.1:<port>/mcp`:
  - No host, um relay assíncrono liga um socket Unix exclusivo daquele turno (`<data>/users/<user_id>/run/mcp-<turn_id>.sock`, permissão `0600`) ao `TurnToolServer` (`127.0.0.1:<host_port>`).
  - Dentro do sandbox, um micro-forwarder Python (`python3 -m agentos.sandbox.uds_loopback_forwarder`) escuta em `127.0.0.1:<sandbox_port>` **dentro da loopback isolada do sandbox** e encaminha apenas para `/run/orin/mcp.sock`. Resultado: o CLI fala normalmente com `http://127.0.0.1:<sandbox_port>/mcp`, enquanto `49200`, `20129` e qualquer outra porta do host simplesmente não existem no namespace!
- `bwrap_backend.py`:
  - Monta `--ro-bind /usr /usr`, `--ro-bind /bin /bin`, `--ro-bind /lib /lib` (e `/lib64`, `/etc/resolv.conf`, `/etc/ssl`, `/opt/orin-toolchains` se existir), `--proc /proc`, `--dev /dev`, `--tmpfs /tmp`, `--bind <user_home> /home/orin`, `--bind <user_workspaces> /workspaces`, `--bind <user_files> /files`, `--unshare-user --unshare-pid --unshare-ipc --unshare-uts --die-with-parent --new-session`.
  - **Invisibilidade total:** `<data>/orin.db`, `master.key` e `<data>/users/<outro_user_id>` jamais são montados no mount namespace.
  - Aplica limites de recursos por perfil via `cgroups v2` (`systemd-run --user --scope -p MemoryMax=4G -p TasksMax=256 -p CPUQuota=200%` quando disponível, mais `prlimit` de `RLIMIT_NPROC` / `RLIMIT_NOFILE` garantido em qualquer kernel).
- `podman_backend.py`: backend opcional (`ORIN_SANDBOX_MODE=podman`) mantendo container rootless `orin-sbx-<user_hash>` com os mesmos mounts e rede user-mode sem loopback do host.
- `manager.py` (`ProfileSandboxManager`):
  - `self_test()` executado obrigatoriamente no boot quando `RuntimeMode.SERVER`:
    1. Tenta ler arquivo sentinela fora da jaula -> deve falhar (`ENOENT`).
    2. Tenta conectar em `127.0.0.1:<backend_port>` do host -> deve falhar (`ECONNREFUSED` / `ENETUNREACH`).
    3. Tenta conectar em `169.254.169.254:80` -> deve ser bloqueado imediatamente.
    4. Verifica escrita em `/workspaces` e `/home/orin` -> deve funcionar.
  - **Fail-Closed em `InstanceCapabilities`:** somente se `self_test()` passar 100%, `InstanceCapabilities.for_mode(RuntimeMode.SERVER, sandbox_verified=True)` habilita `shell=True` e `mcp_stdio=True` (mantendo `host_folders=False`, `omniroute=False`, `ui_updater=False`). Se `ORIN_REQUIRE_SANDBOX=1` (default em `orin serve`) e `self_test()` falhar, aborta o startup com diagnóstico claro do pacote/flag de kernel ausente.

---

## 6. `Instance Shared AI Pool` & Roteador `Orin Auto` (`provider="auto"`)

Novo pacote `src/agentos/shared_pool/` (`store.py`, `budget.py`, `auto_router.py`):
1. **Roteador `Orin Auto` (`resolve_orin_auto`)**:
   - Aceita `provider="auto"` (ou `model_id="auto"`) em conversas `chat`, `friend`/`pulse`, `/btw`, visão e subagentes.
   - **Prioridade de resolução:**
     1. Provedores próprios habilitados pelo próprio usuário (`provider_configurations` + `provider_api_keys` ou assinatura CLI autenticada no sandbox do usuário).
     2. Provedores compartilhados ativos na instância (`instance_shared_providers`) caso o usuário tenha `fair_use_budget` disponível no dia.
   - **Escolha automática de modelo por tarefa (`task_tier`):**
     - `fast` (títulos, compactação leve, `/btw` curto) -> `default_fast_model`
     - `smart` (chat geral, documentos, código, agentes) -> `default_smart_model`
     - `vision` (quando o turno contém imagens/PDF visual) -> `default_vision_model`
2. **Fallback Transparente por Provedor + Controle de `fair_use_budget`**:
   - Em `build_provider_transport` (`src/agentos/agentic/transport_factory.py`), `web_search.py` e `live_voice/credentials.py` (ajustando a chave do `_CREDENTIAL_CACHE` para incluir escopo e invalidar imediatamente ao estourar cota):
   - Se o perfil `member` não possui chave própria para aquele provedor e o provedor está habilitado em `instance_shared_providers`, verifica `SharedPoolBudgetService.check_allowance(user_id)`.
   - Ao concluir cada stream/chamada que usou credencial `instance:shared`, contabiliza tokens e custo estimado em `instance_shared_usage_daily`.
   - Se o membro atingir 100% do limite diário, retorna erro estruturado amigável (`shared_pool_daily_limit_reached`) sem expor detalhes internos da chave do admin.

---

## 7. Decomposição em 7 Workstreams Sequenciais (`WS1.1` → `WS1.7`)

```text
[WS1.1: Hardening + Migração 0081 + HKDF v2]
        |
        +-------------------------------+-------------------------------+
        v                               v                               v
[WS1.2: Devices, QR, PATs,      [WS1.3: Shared AI Pool          [WS1.4: ProfileSandboxManager
 Tickets SSE/WS & Invites]       + Budget + Orin Auto]           (bwrap + pasta + MCP Bridge)]
        |                               |                               |
        |                               |                               v
        |                               |                       [WS1.5: Integração Executores
        |                               |                        (Bash/CLIs/MCP/Preview Proxy)]
        +-------------------------------+-------------------------------+
                                        |
                                        v
                [WS1.6: Runtime Unificado VPS + CLI `orin server`
                 + `install-server.sh` + Templates Cloud `deploy/`]
                                        |
                                        v
                [WS1.7: UI Funcional Onda 1 (`/setup`, `/invite/:token`,
                 QR/Devices/PATs, Shared Pool, `Auto`) + Red Team Gate]
```

### WS1.1 — Correção dos Bugs Base, Migração `0081` e `ProviderSecretCipher` HKDF (`enc:v2:`)
- **Arquivos criados/modificados:**
  - `src/agentos/persistence/postgres/migrations/versions/0081_server_devices_invites_and_shared_pool.py`
  - `src/agentos/persistence/postgres/schema.py`
  - `src/agentos/persistence/provider_secrets.py` + `src/agentos/persistence/master_key.py`
  - Atualização dos 8 stores consumidores de `ProviderSecretCipher` para `cipher.for_user(user_id)`
  - `src/agentos/accounts/store.py` (campos `ui_locale`, `preferred_language`, `experience_mode`)
  - `src/agentos/bootstrap/production.py` (correção `B4` de `derive_csrf_secret`)
  - `src/agentos/live_voice/session.py` (correção `B2` de ownership + `principal_for_websocket`)
  - `src/agentos/hooks/runners.py`, `src/agentos/agentic/tools/shell/env.py`, `src/agentos/providers/claude_cli/command.py` (correção `B5` de sanitização de `os.environ`)
- **Testes TDD:**
  - `tests/unit/persistence/test_migration_0081.py` (upgrade + downgrade + idempotência em SQLite WAL)
  - `tests/unit/persistence/test_provider_secrets_hkdf.py` (isolamento criptográfico entre `user_a` e `user_b` + leitura legada `enc:v1:`)
  - `tests/unit/agentic/test_child_env_sanitization.py` (garante ausência de `ORIN_*`/`AGENTOS_*`/`APP_MASTER_KEY` em subprocessos)

### WS1.2 — Device Auth, Pareamento QR, Escopos PAT, Stream Tickets e Convites Mágicos
- **Arquivos criados/modificados:**
  - `src/agentos/accounts/devices.py` (`DeviceSessionStore`: QR pairing 120s, JWT/opaque access 15m + refresh 90d com rotação e revogação de `token_family_id` em replay)
  - `src/agentos/accounts/invites.py` (`InviteStore`: criação, validação, consumo atômico `max_uses` e expiração)
  - `src/agentos/accounts/pats.py` (`PatManagementService`: geração `orin_pat_<random>`, escopos granulares, `last_used_at`, `expires_at`)
  - `src/agentos/accounts/stream_tickets.py` (`StreamTicketStore`: emissão e consumo atômico 30s para SSE/WS)
  - `src/agentos/accounts/session_security.py` e `src/agentos/persistence/postgres/security.py` (correção `B3` + autenticação unificada Cookie / PAT / Device Access Token / Stream Ticket + checagem de escopos por rota)
  - `src/agentos/api/device_routes.py`, `src/agentos/api/invite_routes.py`, `src/agentos/api/auth_routes.py`, `src/agentos/api/gateway.py`
  - `tests/integration/api/test_profile_isolation.py` + `tests/integration/api/test_websocket_profile_isolation.py`
- **Testes TDD:**
  - `tests/unit/accounts/test_devices_and_replay.py`
  - `tests/unit/accounts/test_magic_invites_and_scopes.py`
  - `tests/integration/api/test_device_qr_and_stream_tickets.py`

### WS1.3 — `Instance Shared AI Pool`, `fair_use_budget` e Roteador `Orin Auto`
- **Arquivos criados/modificados:**
  - `src/agentos/shared_pool/__init__.py`, `store.py`, `budget.py`, `auto_router.py`
  - `src/agentos/api/shared_pool_routes.py` (`/v1/admin/shared-pool/*` e `/v1/shared-pool/status`)
  - `src/agentos/agentic/transport_factory.py`, `src/agentos/workers/chat.py` (`_transport_for`, `_provider_transport`, `_allowed_child_providers`), `src/agentos/conversations/btw.py`, `src/agentos/agentic/web_search.py`, `src/agentos/live_voice/credentials.py`
- **Testes TDD:**
  - `tests/unit/shared_pool/test_orin_auto_router.py`
  - `tests/unit/shared_pool/test_fair_use_budget.py`
  - `tests/integration/api/test_guest_zero_config_chat.py` (convidado aceita convite mágico sem nenhuma API key própria e conclui turno `provider="auto"` usando o pool da instância até o teto diário; zero vazamento da chave nos payloads)

### WS1.4 — `ProfileSandboxManager` (`bwrap` + `pasta`/`slirp4netns` + `SandboxMcpBridge` + `InstanceCapabilities`)
- **Arquivos criados/modificados:**
  - `src/agentos/sandbox/__init__.py`, `models.py`, `layout.py`, `network_guard.py`, `mcp_bridge.py`, `uds_loopback_forwarder.py`, `bwrap_backend.py`, `podman_backend.py`, `manager.py`
  - `src/agentos/configuration/capabilities.py` (`InstanceCapabilities.for_mode(mode, *, sandbox_verified: bool = False)`)
  - `src/agentos/bootstrap/production.py` (execução de `sandbox_manager.self_test()` no startup de `RuntimeMode.SERVER`)
- **Testes TDD:**
  - `tests/unit/sandbox/test_bwrap_command_builder.py` (roda em Windows e Linux validando mounts, env clean, cgroups, rede e fail-closed de capabilities)
  - `tests/unit/sandbox/test_mcp_uds_bridge.py` (testa relay TCP <-> socket/pipe local com token de turno)
  - `tests/integration/sandbox/test_linux_profile_sandbox.py` (executado em Linux/WSL/CI Ubuntu: prova que o perfil A não vê `orin.db`, não vê arquivos/PIDs do perfil B, falha ao conectar em `127.0.0.1:<backend_port>` e `169.254.169.254`, e alcança o `SandboxMcpBridge`)

### WS1.5 — Integração dos Executores ao Sandbox & Túnel Reverso Autenticado de Preview
- **Arquivos criados/modificados:**
  - `src/agentos/agentic/tools/shell/bash.py` (`BashTools` delegando ao `ProfileSandboxRunner(user_id)` em `RuntimeMode.SERVER`)
  - `src/agentos/agentic/tools/orin/verify.py` e `src/agentos/agentic/tools/orin/audit.py`
  - `src/agentos/terminal/local.py` e `src/agentos/api/conversation_routes.py` (`!cmd` shell turns e statusline)
  - `src/agentos/providers/claude_cli/native_loop.py` + `claude_cli/command.py` + `codex_cli/command.py` + `antigravity_cli/command.py` (`HOME=/home/orin` por perfil em `<data>/users/<user_id>/home`, `cwd` em `<data>/users/<user_id>/cli-cwd` e `SandboxMcpBridge`)
  - `src/agentos/mcp/transport_stdio.py` (`StdioTransport` nascendo dentro do sandbox do `user_id`)
  - `src/agentos/hooks/runners.py` (hooks rodando confinados ao sandbox do perfil quando habilitados)
  - `src/agentos/code_mode/preview_server.py` + `src/agentos/api/preview_proxy_routes.py` (`/v1/conversations/{conversation_id}/preview-proxy/{path:path}` autenticado pelo dono da conversa)
- **Testes TDD:**
  - `tests/unit/providers/test_cli_per_profile_sandbox_wiring.py`
  - `tests/integration/api/test_preview_proxy_isolation.py` (Perfil A abre dev server no sandbox; Perfil A acessa via proxy autenticado; Perfil B recebe `404`)

### WS1.6 — Runtime Unificado VPS (`orin serve`), CLI `orin server` e Automação de Deploy 1-Comando/1-Clique
- **Arquivos criados/modificados:**
  - `src/agentos/launcher/serve.py` (correção `B1`: default `combined` + `--local-voice` + `--multiprocess`)
  - `src/agentos/launcher/server_ops.py` (`orin server init | status | doctor | backup`)
  - `src/agentos/launcher/users.py` + `src/agentos/launcher/cli.py` (ampliação: `orin user list | disable | enable | quota`, `orin invite create | list | revoke`, `orin token create | list | revoke`, QR ASCII no terminal em `setup`/`invite`)
  - `scripts/install-server.sh` (Ubuntu 22.04/24.04 & Debian 12+, `x86_64` & `arm64`, checagem de userns/`bwrap`/`passt`, swap automático se RAM <= 4 GB, Caddy TLS automático opcional, usuário `orin-daemon`, `orin-server.service` + `orin-backup.timer`)
  - `deploy/docker-compose.yml`, `deploy/Dockerfile.server`, `deploy/Caddyfile`, `deploy/cloud-init.yaml`, `deploy/coolify-template.json`
  - `packaging/orin.spec` (validação de submódulos `agentos.sandbox` e `agentos.shared_pool`)
- **Testes TDD:**
  - `tests/unit/launcher/test_serve_unified_topology.py`
  - `tests/unit/launcher/test_server_cli_commands.py` (`init`, `doctor`, `backup --now` / `--restore`, `invite`, `token`)
  - `tests/unit/scripts/test_install_server_syntax.py` (`bash -n scripts/install-server.sh`)

### WS1.7 — UI Funcional da Onda 1 + Validação Ponta-a-Ponta & Red Team
- **Arquivos criados/modificados (`frontend/src/`):**
  - `frontend/src/api/auth.ts`, `frontend/src/api/devices.ts`, `frontend/src/api/invites.ts`, `frontend/src/api/sharedPool.ts`
  - `frontend/src/app/SessionGate.tsx` e `frontend/src/app/routes.tsx` (liberação da rota pública `/invite/:token` para visitantes anônimos)
  - `frontend/src/features/auth/SetupPage.tsx` (passo opcional rápido no setup inicial: escolha de idioma padrão + colar 1ª chave do Shared AI Pool + QR Code imediato para parear celular)
  - `frontend/src/features/auth/AcceptInvitePage.tsx` (`/invite/:token`: nome, seletor livre de idioma preferido de resposta e senha em 15 segundos, entrando direto no app já com `Orin Auto` pronto)
  - `frontend/src/features/settings/sections.ts`:
    - Nova seção `devices-access` (`/settings/devices-access`, visível em modo servidor para todos os perfis: **Parear Celular via QR Code**, lista de dispositivos conectados com botão Revogar e criação/revogação de **API Keys `orin_pat_...`** com escopos visuais).
    - Evolução de `frontend/src/features/users/UsersSection.tsx` (`/settings/users`, `admin`): geração em 1 clique de **Link/QR de Convite Mágico** + aba/card **Shared AI Pool** (ligar provedores para membros e ajustar `fair_use_budget`).
  - Seletor de modelo (`ModelPicker`): inclusão da opção de topo **`Auto (Smart)`** (`provider="auto"`, `model_id="auto"`), selecionada automaticamente para novos perfis que entram via Shared Pool.
- **Testes TDD & Gate Final da Onda 1:**
  - `frontend/src/features/auth/__tests__/AcceptInvitePage.test.tsx`
  - `frontend/src/features/settings/__tests__/DevicesAndKeysSection.test.tsx`
  - `frontend/src/features/users/__tests__/SharedPoolAndInvites.test.tsx`
  - Execução completa dos invariantes (`pytest tests/unit`, `test_profile_isolation.py`, `test_websocket_profile_isolation.py`, `check_ruff_baseline.py`, `alembic heads`, `test_packaging_hidden_imports.py`, `npm run typecheck`, `npm run lint`, `vitest run` com `design-guard.test.ts`).

---

## 8. Critérios Objetivos de Aceite da Onda 1 (Definition of Done)

1. **Zero-Config Real para Convidados Não-Técnicos:** Admin sobe instância, cola 1 chave no Shared AI Pool, gera 1 Link Mágico; convidado abre `/invite/:token`, preenche apenas nome + idioma preferido + senha em 15s e envia mensagem com `Auto (Smart)` recebendo resposta imediata sem configurar nenhuma chave.
2. **Sandbox Multi-Perfil Operacional & Fail-Closed:** Sessões `Orin Code` e ferramentas `Bash` / CLIs / `mcp_stdio` funcionam isoladas por perfil em modo servidor; qualquer tentativa de ler arquivos do host/`orin.db`/outro perfil ou conectar em `127.0.0.1:49200` / `169.254.169.254` a partir de um comando no sandbox é bloqueada.
3. **Pronto para o APK da Onda 6:** Pareamento QR (`120s`), rotação de `refresh_token` com detecção de replay, escopos granulares de `orin_pat_...` e `stream-ticket` (`30s`) de SSE/WebSocket testados de ponta a ponta.
4. **Criptografia e Isolamento 100% Verificados:** `ProviderSecretCipher` operando com HKDF `enc:v2:` por `user_id`, WebSockets validando ownership de conversa, `test_profile_isolation.py` 100% verde sem rotas órfãs e `alembic heads` com 1 único head linear (`0081`).
