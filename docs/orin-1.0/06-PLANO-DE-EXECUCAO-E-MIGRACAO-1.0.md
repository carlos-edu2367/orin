# 06 — Plano Mestre de Execução, Migração `0.14.2 → 1.0.0` e Invariantes

## 1. Estratégia de Migração Sem Perda (`Orin Friend → Pulse`)

Usuários atuais do Orin `v0.14.x` não podem perder histórico, personalidade configurada, memórias afetivas nem vínculos do Discord ao atualizar para a `v1.0.0`.

### 1.1 Sequência Determinística nas Migrações Alembic (`0081+`)
Seguindo o protocolo existente de backup automático verificado antes de migrar (`src/agentos/launcher/db_backup.py`):

1. **Revisão `0081_server_devices_invites_and_shared_pool.py` (Onda 1):**
   - Estende `users` com `ui_locale` (`String(16)`, default `'en'`, suportando `'en'` e `'pt-BR'`), `preferred_language` (`String(32)`, default `'auto'` — aceita qualquer idioma humano/BCP-47 para as respostas do Orin) e `experience_mode` (`String(16)`, default `'auto'` — resolve para `'standard'` para não-técnicos ou `'developer'` quando há uso de `Orin Code` / CLIs). Para usuários pré-existentes migrados da `v0.14.x`, preserva `ui_locale = 'pt-BR'` e `preferred_language = 'pt-BR'` para zero choque na atualização, permitindo alterar em 1 clique!
   - Cria `security_devices` (sessões de aparelhos Android, chaves públicas/refresh digests com detecção de replay e push tokens cifrados), `security_pairing_codes` (códigos QR de uso único com TTL de 120s), `security_invites` (Links/QRs Mágicos de convite de 1 clique para novos perfis não-técnicos) e `security_stream_tickets` (tickets de uso único de 30s para SSE/WS).
   - Cria `instance_shared_providers` e `instance_shared_usage_daily` (configuração de *Shared Server AI & Voice Pool* com `fair_use_budget` por perfil `member`, permitindo uso imediato sem API Key pessoal).
   - Adiciona `name`, `token_prefix`, `last_used_at` e `expires_at` em `security_pats` para gestão visual amigável de API Keys.
   - Mantém `downgrade()` completo e testado em SQLite (`op.batch_alter_table`) e Postgres.
2. **Revisão `0082_pulse_core_and_friend_migration.py` (Onda 2):**
   - Cria `pulse_instances` (incluindo `response_language` e `template_id`), `pulse_objectives`, `pulse_initiatives`, `pulse_observation_cursors`, `pulse_feedback_signals` e `pulse_preference_weights`.
   - Migra cada linha existente de `user_friend_personas` para uma linha em `pulse_instances` com `is_primary = True`, `slug = "main"`, preservando `display_name` (trocando `"Orin"` padrão por `"Pulse"` apenas se nunca customizado, ou mantendo o nome customizado pelo usuário), `user_nickname`, `traits_json`, `bond_stage`, `affinity_score`, `style_notes_json`, convertendo `orb_theme` para `mascot_family = "orb"` / `mascot_preset = "aura"` (com paleta equivalente) e vinculando a conversa singleton `mode = 'friend'` existente como `primary_conversation_id` (atualizando/aceitando `mode = 'pulse'`).
   - Copia/vincula `<user_dir>/friend/SOUL.md` para `<user_dir>/pulses/main/SOUL.md` de forma idempotente.
   - Estende `friend_session_watches` (ou migra para `pulse_session_watches` com view/compatibilidade) adicionando `pulse_id` e `initiative_id`.
3. **Revisão `0083_discord_multi_pulse_routing.py`:**
   - Estende `discord_bot_configs` / cria `discord_pulse_routes` permitindo mapear cada `pulse_id` a canais/threads específicos ou bot dedicado opcional, além de ampliar o `CheckConstraint` de `discord_interaction_bindings.action_kind` para suportar decisões do Pulse.

---

## 2. Roadmap de Implementação em 6 Ondas

Para manter o repositório sempre verde, testável e revisável (seguindo o processo de ondas e Red Team consolidado na `0.14.0`), a construção da `1.0.0` é dividida em **6 ondas sequenciais com entregas independentes verificáveis**:

### Onda 1 — Servidor VPS, Sandbox Multi-Perfil, Auth Mobile, Shared Pool & `Orin Auto`
- **Plano Tático Detalhado:** [`plans/onda-1-servidor-sandbox-e-auth.md`](./plans/onda-1-servidor-sandbox-e-auth.md)
- **Escopo:**
  - Hardening imediato dos 5 bugs pré-existentes de modo servidor (`serve.py` topologia unificada `combined` com `--local-voice` opcional, ownership de WebSockets `live_voice`, checagem de `users.active` em PATs, `derive_csrf_secret` com `load_master_key()` e sanitização de `os.environ` em subprocessos) + Migração `0081`.
  - Implementar `src/agentos/sandbox/` (`ProfileSandboxManager` com backend `bwrap` + `cgroups v2`, rede user-mode `pasta`/`slirp4netns` bloqueando loopback/LAN/metadata, `SandboxMcpBridge` via UDS por turno, opção `podman` rootless e `self_test()` fail-closed no boot).
  - Integrar o sandbox aos executores de `Bash`, CLIs (`claude`, `codex`, `antigravity`), `mcp_stdio`, `VerifyProject`, `Hooks` e túnel reverso autenticado de `PreviewStart` quando `RuntimeMode.SERVER`.
  - Evoluir `ProviderSecretCipher` com derivação HKDF `enc:v2:` por `user_id` (com leitura transparente de `enc:v1:` legado).
  - Implementar `security_devices`, pareamento QR (`POST /v1/auth/devices/pair`), **Convites Mágicos (`security_invites`)**, **Instance Shared AI Pool + Roteador `Orin Auto` (`provider="auto"`)**, escopos granulares em `security_pats`, tickets efêmeros de SSE/WS (`30s`), CLI `orin server init | status | doctor | backup` + `install-server.sh` + `deploy/` e **UI funcional já na Onda 1** (`/invite/:token`, `/setup`, QR/Devices/PATs, Shared Pool e seletor `Auto (Smart)`).
- **Critério de Pronto:** Testes de integração provando que comandos shell e sessões `Orin Code` funcionam por perfil na VPS, que um perfil convidado não-técnico entra via convite mágico em 15s já conversando via `Orin Auto` sem chave própria, que qualquer tentativa de ler arquivos, processos ou `127.0.0.1` do host/outro perfil falha fechado, e `test_profile_isolation.py` + `test_websocket_profile_isolation.py` 100% verdes.

### Onda 2 — Motor Backend do Pulse (`agentos.pulse`) e Idioma Livre (`<LanguagePolicy>`)
- **Plano Tático Detalhado:** [`plans/onda-2-pulse-e-idioma-livre.md`](./plans/onda-2-pulse-e-idioma-livre.md) *(Aprovado e implementado — Red Team `VEREDICT: APPROVED`)*
- **Escopo:**
  - Migração Alembic `0082`, remoção completa de PT-BR hardcoded em `prompts.py`, `friend_persona.py`, `live_voice/`, `goal.py` e `discord/`, introduzindo `src/agentos/i18n/` + `<LanguagePolicy>` universal (`preferred_language` / `response_language` funcionando para qualquer idioma humano em Chat, Voz e Pulse).
  - Evolução do roteador **`Orin Auto`** para tiers proativos e multimodais do motor Pulse.
  - Pacote `src/agentos/pulse/` (`models.py`, `store.py`, `collectors.py`, `engine.py`, `orchestrator.py`, `templates.py`, `feedback.py`, `soul_sync.py`) com coletores tanto não-técnicos (arquivos, prazos, conversas, monitores web) quanto de código (Git/verificações).
  - Reflexão Incremental e Profunda, Matriz de Decisão de 7 critérios, Níveis de Autonomia `0–4` com bloqueio de *taint*, Templates Prontos de 1 clique e orquestração de subagentes (`initiator_kind = "pulse"`).
  - Rotas `/v1/pulses/*` + eventos SSE `pulse.*` + aliases de depreciação suave para `/v1/friend/*`.
- **Critério de Pronto:** Suíte unitária e de integração cobrindo migração de dados reais do Friend, respostas e iniciativas geradas fielmente em diferentes idiomas (`en`, `pt-BR`, `es`, `ja`, etc.), zero chamadas de LLM quando não há delta, bloqueio estrito de *taint* e isolamento total entre perfis.

### Onda 3 — Design System "Orin Liquid Glass", i18n (`EN` + `PT-BR`), Onboarding Zero-Config e Novo Settings
- **Plano Tático Detalhado:** [`plans/onda-3-liquid-glass-i18n-e-redesign-web.md`](./plans/onda-3-liquid-glass-i18n-e-redesign-web.md) *(Aprovado e implementado — Red Team `VEREDICT: APPROVED`)*
- **Escopo:**
  - Arquitetura `frontend/src/i18n/` com **inglês nativo (`en`)** + **português (`pt-BR`)** em 100% da interface + `i18n-guard.test.ts` na CI.
  - Tokens CSS `--orin-glass-*` em `frontend/src/styles/` compatíveis com todos os temas e validados pelo `design-guard.test.ts`.
  - Novo componente `<PulseAvatar />` unificando **Orbs Luminosos** e **Mascotes Figurativos** nos 9 estados semânticos.
  - Reconstrução do header em `WorkspaceShell.tsx` e `ChatPage.tsx` (3 zonas minimalistas com `Orin Auto` padrão + interface adaptativa `Standard Mode` não-técnico vs. `Developer Mode`).
  - Novo **Onboarding Zero-Config em 3 passos (< 60s)** e unificação de `PreferencesModal.tsx` + 25 rotas em **6 Hubs claros com Busca Instantânea** e Vocabulário Humano.
- **Critério de Pronto:** `npm run typecheck`, `npm run lint`, `design-guard.test.ts`, testes de acessibilidade/teclado e validação visual em todas as resoluções desktop/web.

### Onda 4 — Workspace Web/Desktop do Pulse (`/pulse`) e Transição de Voz
- **Plano tático aprovado & concluído:** [onda-4-workspace-pulse-e-voz.md](plans/onda-4-workspace-pulse-e-voz.md) (`VEREDICT: APPROVED`)
- **Escopo:**
  - Substituição do item `Orin Friend` na `WorkspaceNavigation` pela presença viva **Pulse**.
  - Página `/pulse`: seletor `Principal + Extras`, criação/edição de Pulses, Feed de Iniciativas em cards Liquid Glass, gestão de Objetivos (`suggested` / `active`), Studio de Personalização (Mascotes, `SOUL.md`, autonomia, orçamento) e transição fluida `[ Voz | Chat ]` com `<PulseAvatar />` compartilhado.
  - Remoção de código morto do antigo `FriendSoulDrawer` após paridade completa verificada.
- **Critério de Pronto:** Fluxo ponta a ponta Web/Desktop permitindo criar Pulses Extras, aprovar objetivos/iniciativas, abrir worktrees preparadas no `Orin Code` e conversar por voz ao vivo.

### Onda 5 — Discord 2.0 e Infraestrutura de Push Notifications
- **Plano tático aprovado & concluído:** [onda-5-discord-2-e-push-notifications.md](plans/onda-5-discord-2-e-push-notifications.md) (`VEREDICT: APPROVED`)
- **Escopo:**
  - Migração `0083`, seletor visual de servidores/canais/membros Discord sem IDs manuais, mapeamento Multi-Pulse → canais/threads, novos slash commands `/pulse` e cards interativos de aprovação.
  - `NotificationRouter` com coalescência cross-channel, sincronização de resolução (Web ↔ Mobile ↔ Discord) e Horário de Silêncio unificado.
  - Endpoints backend de Push (`/v1/mobile/push/register`, despacho Zero-Knowledge Wake Payload + stream direto opcional `/v1/events/mobile-stream`).
- **Critério de Pronto:** Aprovar uma iniciativa em um canal atualiza instantaneamente os demais sem duplicar alertas.

### Onda 6 — App Mobile Android (`mobile/` APK) e Release Engineering `1.0.0`
- **Plano tático aprovado & concluído:** [onda-6-mobile-apk-pulse-chat-e-release-1.0.md](plans/onda-6-mobile-apk-pulse-chat-e-release-1.0.md) (`VEREDICT: APPROVED`)
- **Escopo:**
  - Criação do workspace `mobile/` (React Native + Expo Prebuild + `@shopify/react-native-skia` + `Reanimated` v3).
  - Shaders SkSL de Liquid Glass e `<PulseAvatarSkia />` (Orbs + Mascotes a 60/120fps).
  - Onboarding com scanner de QR Code + conexão via URL/Login/API Key + `AccountSwitcherSheet` (múltiplos servidores e múltiplos perfis isolados no Keystore/MMKV).
  - Telas nativas: **Pulse Feed** (swipes hápticos), **Voice Stage** full-duplex, **Pulse Chat** com cards linkados, **Studio de Personalização & Discord Mobile** e Rich Push Notifications com botões de ação nativos.
  - Pipeline CI/CD em `.github/workflows/release.yml` (actions pinadas por SHA de 40 caracteres) gerando e assinando o `.apk`, **reescrita do `README.md` raiz nativamente em inglês com tradução espelhada `README.pt-BR.md`** (além de `docs/SERVER.md` e `docs/LAUNCHER.md`), alinhamento de versão `1.0.0` em todos os manifestos e rodada final de Red Team + auditoria de UX não-técnica.
- **Critério de Pronto:** APK instalável testado contra VPS real com múltiplos perfis, pareamento QR, voz ao vivo, push acionável com tela bloqueada e todos os gates de release verdes.

---

## 3. Mapa de Impacto no Repositório

| Área | Novos Diretórios / Arquivos Principais | Arquivos Existentes Refatorados / Substituídos |
| --- | --- | --- |
| **Backend Pulse & Idiomas** | `src/agentos/pulse/*`, `src/agentos/i18n/*`, `src/agentos/api/pulse_routes.py` | `friend_routes.py`, `friend_delivery_routes.py`, `memory/friend_persona.py`, `agentic/prompts.py`, `live_voice/*`, `pipelines/goal.py` |
| **Backend VPS & Zero-Config** | `src/agentos/sandbox/*`, `src/agentos/api/device_routes.py`, `scripts/install-server.sh`, `deploy/*` | `configuration/capabilities.py`, `launcher/serve.py`, `launcher/cli.py`, `accounts/session_security.py`, `persistence/provider_secrets.py` |
| **Banco de Dados** | `migrations/versions/0081_*.py`, `0082_*.py`, `0083_*.py` | `persistence/postgres/schema.py` |
| **Discord & Push** | `src/agentos/pulse/notification_router.py`, `src/agentos/mobile_push/*` | `discord/bridge_service.py`, `discord/slash_commands.py`, `discord/formatter.py`, `api/discord_routes.py` |
| **Frontend Web/Desktop & i18n** | `frontend/src/i18n/{en,pt-BR}/*`, `frontend/src/features/pulse/*`, `frontend/src/components/PulseAvatar/*`, `frontend/src/styles/liquidGlass.css`, `frontend/tests/unit/i18n-guard.test.ts` | `WorkspaceShell.tsx`, `ChatPage.tsx`, `WorkspaceNavigation.tsx`, `OnboardingWizard.tsx`, `features/settings/*`, `OrinMascot.tsx`, `FriendSoulDrawer.tsx` |
| **App Android (`.apk`) & Docs** | `mobile/` (Expo/RN + Skia + `i18n/{en,pt-BR}`), `README.pt-BR.md` | `README.md` (convertido para `en` nativo), `docs/SERVER.md`, `.github/workflows/release.yml` |

---

## 4. Checklist de Invariantes Obrigatórios (`AGENTS.md`)

Toda implementação derivada desta documentação deve validar continuamente:
1. **Alembic Linear Head:** `.venv/Scripts/python.exe -m alembic heads` retorna exatamente **1 único head**, com migrações idempotentes, `render_as_batch=True` no SQLite e `downgrade()` coberto por teste.
2. **Isolamento de Perfis:** toda nova rota em `pulse_routes.py`, `device_routes.py`, `discord_routes.py` e `mobile_push` devidamente classificada e testada em `tests/integration/api/test_profile_isolation.py`.
3. **Segurança e Permissões:** zero `shell=True`, zero segredos em texto plano (tudo sob `ProviderSecretCipher` com HKDF por perfil ou hash `SHA-256` para tokens), *taint propagation* impedindo auto-execução a partir de fontes externas.
4. **Frontend & i18n Guardrails:** `cd frontend && npm run typecheck && npm run lint && npx vitest run` verde, incluindo `design-guard.test.ts` (zero cores Tailwind soltas, zero hex cru, zero emojis na UI), **`i18n-guard.test.ts` (inglês `en` nativo com 100% de paridade de chaves em `pt-BR` e zero strings literais soltas na UI)** e `WorkspaceShell` preservado como layout pai único.
5. **Empacotamento e Versões:** versão `1.0.0` alinhada em `pyproject.toml`, `src/agentos/version.py`, `frontend/package.json`, `desktop/package.json` e `mobile/package.json` + `mobile/app.json`; novos módulos Python cobertos por `packaging/orin.spec` e `tests/test_packaging_hidden_imports.py`; todas as GitHub Actions em `release.yml` pinadas por SHA de 40 caracteres.
