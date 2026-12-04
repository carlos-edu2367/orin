# Plano Tático — Onda 3 (Orin 1.0.0): Design System "Orin Liquid Glass", i18n (`EN` + `PT-BR`), `<PulseAvatar />`, Header Minimalista, Onboarding Zero-Config e Settings em 6 Hubs

**Status:** Aprovado pelo Red Team (`VEREDICT: APPROVED` — revisão v3)  
**Base de código:** `v0.14.2` + Onda 1 (`0081`) + Onda 2 (`0082`, `VEREDICT: APPROVED`)  
**Especificações canônicas:**
- [`docs/orin-1.0/03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md`](../03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md)
- [`docs/orin-1.0/06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md`](../06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md)
- [`docs/orin-1.0/07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md`](../07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md)

---

## 1. Escopo Exato da Onda 3 vs. Fronteira da Onda 4

### O que ENTREGA a Onda 3
1. **Bridge Backend cirúrgico (zero nova migração Alembic — head permanece `0082_pulse_core_and_friend_migration`):**
   - `GET /v1/onboarding/status` passa a incluir `shared_pool_available: bool` em **todos** os caminhos de retorno, verificado via `bool(SharedPoolBudgetService(engine).member_status(principal.user_id)["ready"])` (que internamente verifica `SharedPoolStore(engine, cipher_required=False).list_providers(enabled_only=True)`, `rec.provider in SHARED_CHAT_PROVIDERS and rec.is_usable()` e `check_allowance(..., raise_on_exceeded=False)` respeitando `role == "admin"` e política de convite `use_shared_ai_pool`), permitindo pular o Passo 2 do Onboarding em 0s apenas quando o perfil realmente puder conversar via pool compartilhado.
   - `GET /v1/auth/preferences` + extensão de `PATCH /v1/auth/preferences` operando tanto em modo servidor (`users` + sincronia `user_language_preferences`) quanto em modo local (`UserLanguageStore` em `user_language_preferences` sem exigir `user_admin`, retornando `experience_mode: null` para não sobrescrever `localStorage`), com escopo `auth.preferences.read -> {"pulse:read", "pulse:interact", "code:full"}` em `session_security.py` e classificação `SCOPED` em `tests/integration/api/test_profile_isolation.py`.
2. **Camada `frontend/src/i18n/` + `i18n-guard.test.ts` + `UserPreferencesContext`:**
   - Catálogos tipados síncronos em **inglês nativo (`en`)** + espelho completo em **português (`pt-BR`)**, zero flash de chaves cruas.
   - `<I18nProvider>` montado **acima** de `<SessionGate>` (cobrindo `UpdateBanner`, `LoginPage`, `SetupPage`, `AcceptInvitePage`, `ChangePasswordPage` e toda a árvore do app), enquanto `<UserPreferencesProvider>` monta **dentro** de `<SessionGate>` sincronizando sessão/backend sem sobrescrever preferências explícitas locais com `null`.
   - Separação estrita dos dois eixos: `ui_locale` (`en` | `pt-BR`) vs. `preferred_language` (qualquer idioma humano / BCP-47 ou `auto`).
   - Modo adaptativo `experience_mode` (`auto` → `standard` | `developer`) com detecção automática e troca manual em 1 clique.
   - Gate `frontend/tests/unit/i18n-guard.test.ts` garantindo 100% de paridade de chaves e `{{placeholders}}` entre `en` e `pt-BR`, e ratchet AST proibindo tanto `JsxText` quanto atributos visíveis (`placeholder`, `aria-label`, `title`, `alt`) literais fora de `t(...)` nos módulos novos/redesenhados da Onda 3.
3. **Design System "Orin Liquid Glass" (`liquidGlass.css` + `ThemeContext` + `motion.ts`):**
   - Tokens `--orin-glass-blur-{sm,md,lg}`, `--orin-glass-fill-{subtle,elevated,pill}`, `--orin-glass-border`, `--orin-glass-highlight`, `--orin-glass-shadow`, `--orin-radius-{pill,card,sheet}`, `--orin-spring-snappy` definidos para todos os 5 temas (`dark`, `carbon`, `midnight`, `forest`, `light` → *Warm Frosted*), com `-webkit-backdrop-filter` e fallback `@supports not (backdrop-filter: blur(1px))` preservando contraste WCAG AA.
   - Controle `glassIntensity` (`subtle` | `standard` | `vivid`) em `ThemeContext` (`data-glass`), além de pausa segura de animações decorativas contínuas quando `document.visibilityState === 'hidden'` ou `blur` fora de `IFRAME` (sem aplicar `transition-duration: 0.01ms` em `blur` e sempre inicializando `data-window-active="true"`).
   - 100% conforme `design-guard.test.ts` (zero paleta crua Tailwind, zero `@media (prefers-color-scheme)` em CSS, zero `text-[Npx]`, zero copy "reload page") + atualização exata do `design-guard.allowlist.json`.
4. **Sistema Unificado `<PulseAvatar />` (`frontend/src/components/PulseAvatar/`):**
   - **Família A — Orbs Luminosos (5 presets):** `aura`, `prism`, `solar`, `nebula`, `monolith`.
   - **Família B — Mascotes Figurativos (4 presets):** `orin_glass`, `orin_soft_3d`, `spark_spirit`, `pixel_companion`.
   - **9 Estados Semânticos:** `idle`, `observing`, `reflecting`, `orchestrating`, `listening`, `speaking`, `needs_approval`, `celebrating`, `paused`.
   - Renderização GPU-leve em SVG/CSS + `motion/react` (sem criar múltiplos contextos WebGL).
   - Integração no `OrinActivityCenter` preservando os `data-testid`s existentes (`orin-activity-center-trigger`, `orin-mascot`, `orin-mascot-status-dot`).
5. **Reconstrução do Header (`WorkspaceShell.tsx` + `ChatPage.tsx`) + Modo Adaptativo + Composer Liquid Glass:**
   - `WorkspaceShell` permanece **layout pai único** (invariante obrigatório).
   - Header flutuante Liquid Glass (`52px`) com **apenas 3 zonas limpas**:
     - **Esquerda:** botão expandir rail (quando recolhido) + breadcrumb limpo `Project / Title` (+ indicador discreto de `Code` apenas em sessões `code`). *(Nota de escopo explícita: edição inline do título `PATCH /v1/conversations/:id/title` é deferida para a Onda 4 por exigir novo endpoint de mutação de conversa fora do bridge mínimo da Onda 3.)*
     - **Centro:** pílula Liquid Glass unificada `Orin Auto ▾` (ou `Pulse · <name> ▾` em conversas `pulse`/`friend`, ou modelo escolhido manualmente), consolidando `ModelPicker`, esforço e micro-indicador de contexto/cota (visível fora da pílula apenas se uso `>= 75%`).
     - **Direita:** no máximo 2 ações primárias + menu `⋯` Liquid Glass:
       - Chat / Pulse: switch pílula duplo `[ Voice | Chat ]` + `<OrinActivityCenter />` (com `<PulseAvatar />`) + menu `⋯` (`ChatHeaderOverflowMenu`).
       - Orin Code (`Developer Mode`): toggle pílula `Workbench` (com contador) + `<OrinActivityCenter />` + menu `⋯`.
     - Abas fixadas (`PinnedSessionTabs`) movidas para subfaixa compacta `.canvas-pinned-bar` abaixo do header renderizada **somente** quando houver abas fixadas (`fallback={null}`, zero duplicidade de `<h1>`).
   - `WorkspaceNavigation.tsx` adaptativa: em `Standard Mode`, `sidebar-new-code` permanece `visually-hidden` (como já é hoje na linha 585, oculto visualmente para não-técnicos); em `Developer Mode`, torna-se um botão visível na barra lateral.
   - `Composer.tsx` redesenhado como cápsula flutuante Liquid Glass (`.orin-glass-composer`), preservando `/`, `@`, anexos, `/btw`, voice e steering queue.
6. **Novo Onboarding Zero-Config em 3 Passos (< 60s):**
   - Substitui as 4 etapas antigas de `OnboardingWizard.tsx` por 3 passos Liquid Glass (`1. Welcome & Your Language`, `2. Instant AI Connection` com auto-ready 0s via Shared Pool ou CLI autenticada, `3. Meet Your Pulse` com todos os 5 Orbs + 4 Mascotes `<PulseAvatar />`, prévia de voz e 5 chips humanos de objetivo inicial), preservando o export `sanitizeOnboardingDisplayName` e usando apenas provedores reais de `PROVIDER_NAMES` (`openrouter`, `openai`, `anthropic`, `nvidia`, mais `ollama`/`omniroute`/`opencode` em acordeão avançado).
7. **Centro Único de Configurações em 6 Hubs com Busca Instantânea & Vocabulário Humano:**
   - Elimina a duplicidade entre `PreferencesModal.tsx` e as 25 páginas dispersas de Settings, mantendo `sections.ts` como camada de metadados/compatibilidade de deep-links e criando `hubs.ts` como fonte única dos **6 Hubs canônicos** (`general`, `pulse-voice`, `ai-models`, `channels-mobile`, `capabilities`, `privacy-server`).
   - `UnifiedSettingsCenter` compartilhado entre `PreferencesModal` (sheet Liquid Glass via `Ctrl+,` / engrenagem) e `/settings/:hub` (página dedicada), com busca instantânea bilíngue (`en` + `pt-BR` + sinônimos), navegação por teclado, *Progressive Disclosure* e vocabulário humano.
   - Extração de `DiscordConnectionPanel.tsx` a partir de `McpSection.tsx` para reutilização limpa no Hub 4 (`Channels & Mobile`) sem duplicar MCP nem quebrar `DiscordConnection.test.tsx`.
   - Helper `<LegacySettingsRedirect hub="..." anchor="..." />` preservando **integralmente** `location.search` (`?conversation=...`) e `:skillId`, cobrindo inclusive `/settings/omniroute`, respeitando guards `AdminSettingsRoute` / `ServerSessionSettingsRoute`, e mantendo `/settings/providers/:provider`, `/library/*`, `/integrations/*` e `SettingsPage.tsx` funcionalmente intactos.

### Fora do Escopo da Onda 3 (Deferido Explicitamente para a Onda 4)
- Criação da página dedicada `/pulse` (Feed de Iniciativas completo, Studio de criação de Pulses Extras, gestão completa de Objetivos e remoção final de `FriendSoulDrawer.tsx`).
- Edição inline do título da conversa no header (`PATCH /v1/conversations/:id/title`).
- Substituição do item lateral `Orin Friend` por navegação `/pulse` completa com badge SSE `pulse.*`.

---

## 2. Diagnóstico do Código Atual e Pontos Críticos a Respeitar

| ID | Arquivo / Ponto Real | Problema / Restrição Observada | Tratamento Obrigatório na Onda 3 |
| --- | --- | --- | --- |
| **W3-D1** | `src/agentos/api/auth_routes.py:66-70,185-206` & `frontend/src/api/auth.ts:142-154` | `PATCH /v1/auth/preferences` exige `user_admin` (falha em modo Local). `updatePreferences()` em `auth.ts` faz `parseUser(record(value).user)` (lança erro se `user: null` e é usado em `SetupPage.tsx:41-45`). Em modo local, `user_language_preferences` guarda apenas `ui_locale` e `preferred_language`. | Implementar `GET /v1/auth/preferences` e estender `PATCH /v1/auth/preferences` para modo local via `UserLanguageStore(engine)` retornando `experience_mode: null` (nunca `"auto"` hardcoded) e `user: null`. Em `session_security.py`, mapear `auth.preferences.read -> {"pulse:read", "pulse:interact", "code:full"}`. Em `auth.ts`, manter `updatePreferences()` retrocompatível e criar `getUserPreferences()` + `saveUserPreferences()` retornando `{ preferences, user }`. `UserPreferencesContext` faz merge sem sobrescrever valores válidos de `localStorage` com `null`/vazio. |
| **W3-D2** | `src/agentos/api/onboarding_routes.py:106-129` & `tests/unit/api/test_onboarding_status.py:48-99` | `GET /v1/onboarding/status` não verifica Shared Pool; query ingênua em `instance_shared_providers` pegaria voz/busca ou provedores sem chave ou convites com `use_shared_ai_pool=False`. `test_onboarding_status.py` testa igualdade exata do JSON retornado. | Reutilizar diretamente `bool(SharedPoolBudgetService(engine).member_status(principal.user_id)["ready"])` (que usa `SharedPoolStore(engine, cipher_required=False).list_providers(enabled_only=True)` + `SHARED_CHAT_PROVIDERS` + `rec.is_usable()` + `check_allowance(..., raise_on_exceeded=False)` com fallback `False` se engine/tabela indisponível). Retornar `shared_pool_available` em **todos** os ramos (inclusive early-return de `configured`). Atualizar `tests/unit/api/test_onboarding_status.py` em `WS3.1`. |
| **W3-D3** | `frontend/src/app/App.tsx:67-81` & `SessionGate.tsx:94-116` | `<UpdateBanner />` está fora de `<SessionGate>`, e `ServerSessionGate` renderiza `<SetupPage>`, `<AcceptInvitePage>`, `<LoginPage>` e `<ChangePasswordPage>` antes de `children`. | Montar `<I18nProvider>` **acima** de `<SessionGate>` (envolvendo `<UpdateBanner />` e todas as telas de auth), e `<UserPreferencesProvider>` **dentro** de `<SessionGate>` sincronizando com `I18nContext` (precedência: `localStorage['orin.ui.locale']` > `session.user.uiLocale` > `detectBrowserUiLocale()`). |
| **W3-D4** | `frontend/tests/unit/design-guard.test.ts` + `design-guard.allowlist.json` | Ratchet **bidirecional** (`found > allowed` OU `found < allowed` falha). Arquivos editados com entradas no allowlist: `ChatPage.tsx` (`arbitrary-text-px: 2` nas linhas `:2414,:2432`), `Composer.tsx` (`arbitrary-text-px: 2`), `WorkspaceNavigation.tsx` (`arbitrary-text-px: 3`). | Zero violações em arquivos novos. Em `WS3.4`, limpar **explicitamente** todas as 7 ocorrências acima (`ChatPage.tsx:2414,2432`, `Composer.tsx`, `WorkspaceNavigation.tsx`) e remover essas 3 chaves de `design-guard.allowlist.json`. |
| **W3-D5** | `frontend/tests/unit/chatHeaderStyles.test.ts`, `settingsStyles.test.ts`, `chatComposerMotion.test.ts`, `scrollbarStyles.test.ts` | Validam literalmente strings/regex contra `frontend/src/styles/agentos.css?raw` e `index.css?raw`. | **Não remover** essas regras base de `agentos.css`/`index.css`; adicionar o sistema Liquid Glass em `frontend/src/styles/liquidGlass.css` (carregado após `agentos.css` em `main.tsx`). |
| **W3-D6** | `OrinActivityCenter.tsx` & testes (`OrinActivityCenter.test.tsx`, `WorkspaceShell.test.tsx`, `SettingsPhase7NavAndMotion.test.tsx`, E2E) | O `data-testid` real do botão é `orin-activity-center-trigger` (não `orin-activity-trigger`) e múltiplos testes/E2E buscam `data-testid="orin-mascot"` (30×30) e `data-testid="orin-mascot-status-dot"` dentro dele. | `OrinActivityCenter` mantém `data-testid="orin-activity-center-trigger"` e envolve `<PulseAvatar size={30} ... />` com `data-testid="orin-mascot"` + o indicador `data-testid="orin-mascot-status-dot"` preservado — garantindo estética `<PulseAvatar />` sem quebrar contratos de teste/E2E! |
| **W3-D7** | Testes de `ChatPage` que clicam em ações movidas para `ChatHeaderOverflowMenu` (`⋯`) | 5 suites clicam diretamente em `workspace-files-drawer-toggle`, `code-open-history-button`, `open-friend-soul-drawer-button`, `chat-open-in-code-button`, `chat-view-switch`: `HomeAndChatRefactored.test.tsx:267`, `ChatPage.test.tsx:760`, `ChatPageCodePhase5.test.tsx:251`, `ChatPageFriendPhase4.test.tsx:227`, `ChatPageRef03AndTeam.test.tsx:174,185,435`. | Em `WS3.4`: (1) manter `Open in Orin Code` (`chat-open-in-code-button`) acessível dentro do menu `⋯` tanto em `Standard Mode` (como porta de entrada que ativa `devSignal`) quanto em `Developer Mode`; (2) atualizar os 5 arquivos listados para abrir `chat-header-more-button` antes de clicar nos itens de overflow e alinhar assertions de texto ao inglês nativo `'en'`. |
| **W3-D8** | `sections.ts` vs `hubs.ts` e testes legados de Settings | `settingsSections.test.ts`, `w7SettingsEditors.test.tsx` e `OrchestrationSectionMessages.test.tsx` exigem `SETTINGS_GROUPS`, `findSettingsItem('/settings/providers')`, `findSettingsItem('/settings/orchestration')`, `visibleSettingsGroups` com itens de `Orin Code` e `badge === 'mcp'`. `SettingsNav.test.tsx`, `SettingsShell.test.tsx`, `SettingsPhase7NavAndMotion.test.tsx` e `PreferencesAndHubs.test.tsx` testam labels PT-BR/estrutura antiga. | Manter `sections.ts` intacto com seus metadados de compatibilidade (preservando `settingsSections.test.ts`, `w7SettingsEditors.test.tsx` e `OrchestrationSectionMessages.test.tsx` 100% verdes!) e criar `hubs.ts` como fonte canônica dos **6 Hubs** do `UnifiedSettingsCenter`, `SettingsShell`, `SettingsNav` e `PreferencesModal`, atualizando nominalmente `SettingsNav.test.tsx`, `SettingsShell.test.tsx`, `PreferencesAndHubs.test.tsx` (`WS3.6`) e `SettingsPhase7NavAndMotion.test.tsx` (`WS3.7`). |
| **W3-D9** | `frontend/src/features/mcp/McpSection.tsx:1-92` & `DiscordConnection.test.tsx` | A UI de configuração do Discord hoje está embutida dentro de `McpSection.tsx` (não existe componente isolado). | Em `WS3.6`, extrair `frontend/src/features/mcp/DiscordConnectionPanel.tsx` reutilizado por `McpSection.tsx` (preservando `DiscordConnection.test.tsx`) e renderizado diretamente no Hub 4 (`ChannelsMobileHub.tsx`) sem duplicar servidores MCP. |
| **W3-D10** | Renderização isolada em testes unitários (sem Providers) | Testes unitários frequentemente montam `<ChatPage />`, `<WorkspaceShell />`, `<SettingsShell />` ou `<OnboardingWizard />` sem `<I18nProvider>` nem `<UserPreferencesProvider>`. | `I18nContext` e `UserPreferencesContext` devem fornecer valores default funcionais no `createContext(...)` (`locale: 'en'`, `t` funcional via `translate('en', ...)`, `resolvedExperienceMode: 'standard'`) e **nunca** lançar exceção fora do Provider. |

---

## 3. Contratos Detalhados por Área

### 3.1 Backend Bridge Cirúrgico (`WS3.1`)
1. **`src/agentos/api/onboarding_routes.py`**:
   - Adicionar `_has_usable_shared_chat_pool(services, user_id: str) -> bool`:
     - Obtém `engine` via helper já existente. Se `engine is None`, retorna `False`.
     - Reutiliza diretamente `bool(SharedPoolBudgetService(engine).member_status(user_id).get("ready", False))` (`src/agentos/shared_pool/budget.py:346-374`), que já verifica `SharedPoolStore(engine, cipher_required=False).list_providers(enabled_only=True)`, filtra `SHARED_CHAT_PROVIDERS` + `rec.is_usable()`, e executa `check_allowance(user_id, raise_on_exceeded=False)` (tratando `role == "admin"`, `use_shared_ai_pool=False`, limites diários e perfis locais sem linha em `users`). Envolvido em `try/except Exception: return False` para fail-safe em bancos/mocks mínimos.
   - `GET /v1/onboarding/status` retorna em **todos** os ramos (inclusive quando `configured` não é vazio):
     ```json
     {
       "has_configured_provider": true,
       "configured_providers": [],
       "available_clis": [],
       "shared_pool_available": true
     }
     ```
     com `has_configured_provider = bool(configured or available_clis or shared_pool_available)`.
2. **`src/agentos/accounts/session_security.py`**:
   - Mapear `if act == "auth.preferences.read": return frozenset({"pulse:read", "pulse:interact", "code:full"})` (evitando que PAT somente `pulse:interact` possa fazer `PATCH` mas leve `403` no `GET`).
3. **`src/agentos/api/auth_routes.py`**:
   - Helper `_engine_from_services(services)` (mesmo padrão de `onboarding_routes.py`).
   - **`GET /v1/auth/preferences`**:
     - `principal = principal_for(request)`
     - `services.security.authorize(principal, action="auth.preferences.read", resource_id=principal.user_id, purpose="auth.preferences.read")`
     - Se `services.capabilities.user_admin and services.accounts is not None`:
       - `user = current_user(principal)` → retorna `{"preferences": {"display_name": user.display_name, "ui_locale": user.ui_locale, "preferred_language": user.preferred_language, "experience_mode": user.experience_mode}, "user": user.public()}` com `_NO_STORE`.
     - Caso contrário (modo local):
       - Lê `UserLanguageStore(engine).get(principal.user_id)` (fallback `ui_locale="en"`, `preferred_language="auto"` se `engine is None`), lê `user_nickname` do Pulse Principal em `pulse_instances` (se existir e não vazio), e retorna:
         ```json
         {
           "preferences": {
             "display_name": null,
             "ui_locale": "en",
             "preferred_language": "auto",
             "experience_mode": null
           },
           "user": null
         }
         ```
         *(Retornar `experience_mode: null` e `display_name: null` quando ausente garante que o cliente local nunca sobrescreva valores salvos em `localStorage`.)*
   - **`PATCH /v1/auth/preferences`**:
     - `principal = principal_for(request, mutable=True)`
     - `services.security.authorize(principal, action="auth.preferences.write", resource_id=principal.user_id, purpose="auth.preferences.update")`
     - Se `services.capabilities.user_admin and services.accounts is not None`:
       - Comportamento existente via `bundle.users.update(...)`, retornando `{"user": updated.public(), "preferences": {"display_name": updated.display_name, "ui_locale": updated.ui_locale, "preferred_language": updated.preferred_language, "experience_mode": updated.experience_mode}}` (100% retrocompatível com testes existentes que leem `body["user"]`).
     - Caso contrário (modo local):
       - Se `engine is not None`: persiste `ui_locale` e `preferred_language` via `UserLanguageStore(engine).set_preferences(principal.user_id, ui_locale=payload.ui_locale, preferred_language=payload.preferred_language)` e, se `payload.display_name` for fornecido e houver linha primária em `pulse_instances` para `principal.user_id`, atualiza `user_nickname` de forma segura (best-effort).
       - Se `engine is None` (fixtures mínimos sem banco): normaliza `ui_locale` / `preferred_language` via `normalize_ui_locale` / `normalize_response_language` sem lançar `AttributeError` e retorna `{"preferences": {"display_name": payload.display_name, "ui_locale": ..., "preferred_language": ..., "experience_mode": payload.experience_mode}, "user": null}`.
   - Classificar `("GET", "/v1/auth/preferences")` como `SCOPED` em `tests/integration/api/test_profile_isolation.py` (junto de `("PATCH", "/v1/auth/preferences")` na linha 192).

### 3.2 Arquitetura `frontend/src/i18n/` e `i18n-guard.test.ts` (`WS3.1`)
- **Estrutura:**
  ```text
  frontend/src/i18n/
    locales/
      en/
        common.json
        header.json
        settings.json
        onboarding.json
        pulse.json
      pt-BR/
        common.json
        header.json
        settings.json
        onboarding.json
        pulse.json
    types.ts
    translator.ts
    I18nContext.tsx
    index.ts
  ```
- **Precedência de `ui_locale` (`'en' | 'pt-BR'`):**
  1. `localStorage['orin.ui.locale']` (quando válido).
  2. `session.user.uiLocale` (quando autenticado em servidor e ainda não há escolha explícita em `localStorage`).
  3. `detectBrowserUiLocale()` (`navigator.language` começando com `'pt'` → `'pt-BR'`; qualquer outro → `'en'`; em JSDOM/Vitest resolve deterministicamente para `'en'`).
- **Montagem em `frontend/src/app/App.tsx`:**
  ```tsx
  <I18nProvider>
    <KeybindingsProvider client={client}>
      <UpdateBanner />
      <BrowserRouter>
        <SessionGate>
          <UserPreferencesProvider client={client}>
            <OnboardingGate client={client}>
              ...
            </OnboardingGate>
          </UserPreferencesProvider>
        </SessionGate>
      </BrowserRouter>
    </KeybindingsProvider>
  </I18nProvider>
  ```
- **`LANGUAGE_PRESETS` (Eixo 2 — Idioma de Resposta Universal):** `'auto'`, `'en'`, `'pt-BR'`, `'es'`, `'fr'`, `'de'`, `'it'`, `'ja'`, `'ko'`, `'zh-CN'`, `'ar'`, `'hi'`, `'ru'`, `'nl'`, `'pl'`, `'tr'` + campo customizado livre (sanitizado `<= 32` chars).
- **`frontend/tests/unit/i18n-guard.test.ts`:**
  1. Verifica existência idêntica dos 5 arquivos namespace em `locales/en/` e `locales/pt-BR/`.
  2. Verifica paridade 100% de chaves (zero faltantes/extras, zero strings vazias/whitespace).
  3. Verifica paridade 100% dos placeholders `{{var}}` em todas as chaves.
  4. Varre via AST TypeScript (`ts.createSourceFile`) todos os arquivos `.tsx` dos módulos nativos da Onda 3 (`src/components/PulseAvatar`, `src/features/onboarding`, `src/features/settings/hubs`, `src/features/settings/UnifiedSettingsCenter.tsx`, `src/features/conversations/header`):
     - Rejeita `ts.isJsxText(node)` com palavras visíveis (`/[A-Za-zÀ-ÿ]{2,}/`) fora de allowlist mínima de nomes próprios técnicos (`Orin`, `Pulse`, `SOUL.md`, `JSON`, `QR`, `API`, `URL`, `CLI`, `Discord`, `Ollama`, `OpenRouter`, `OpenAI`, `Anthropic`, `NVIDIA`, `OmniRoute`, `OpenCode`, `English`, `Português`).
     - Rejeita `ts.isJsxAttribute(node)` para atributos visíveis (`placeholder`, `aria-label`, `title`, `alt`) cujo inicializador seja `StringLiteral` com palavras visíveis fora da mesma allowlist de nomes próprios (obrigando uso de `t(...)`).

### 3.3 `UserPreferencesContext` & API de Preferências (`WS3.1`)
- **`frontend/src/api/auth.ts`**:
  - Mantém `updatePreferences()` inalterado (retornando `SessionUser` para `SetupPage.tsx`).
  - Adiciona `UserPreferencesRecord = { displayName: string | null; uiLocale: string | null; preferredLanguage: string | null; experienceMode: ExperienceMode | null }`, `getUserPreferences(client, signal?)` (`GET /v1/auth/preferences`) e `saveUserPreferences(client, input)` (`PATCH /v1/auth/preferences`) retornando `{ preferences: UserPreferencesRecord; user: SessionUser | null }`.
- **`frontend/src/api/providers.ts`**:
  - Estende `OnboardingStatus` com `shared_pool_available?: boolean` (parseando `data.shared_pool_available === true`, retrocompatível com respostas sem o campo).
- **`frontend/src/api/pulses.ts`**:
  - Cliente tipado para `/v1/pulses` (`listPulses`, `getPulse`, `updatePulse`, `listPulseTemplates`, `createPulseObjective`) para consumo no Onboarding Passo 3 e no Hub `Pulse & Voice` (base pronta para a Onda 4).
- **`frontend/src/app/UserPreferencesContext.tsx`**:
  - Carrega valores iniciais de `localStorage` (`orin.ui.locale`, `orin.user.preferredLanguage`, `orin.user.experienceMode`, `orin.user.displayName`, `orin.experience.devSignal`).
  - Sincroniza com `SessionContext.user` (em modo servidor) e `GET /v1/auth/preferences` (fail-open), fazendo **merge seguro**: nunca sobrescreve um valor não-vazio de `localStorage` com `null` ou string vazia vindo do backend local.
  - Sincroniza `uiLocale` com `I18nContext` respeitando `localStorage` > `session.user.uiLocale` > `detectBrowserUiLocale()`.
  - Expõe `markDeveloperSignal()` (acionado ao criar/abrir sessão `code` ou escolher *Build software* no onboarding) que grava `orin.experience.devSignal = 'true'`, fazendo `experienceMode === 'auto'` resolver para `'developer'`.

### 3.4 Design System "Orin Liquid Glass" (`WS3.2`)
- **`frontend/src/styles/liquidGlass.css`** (importado em `frontend/src/main.tsx` após `agentos.css`):
  - Tokens `--orin-glass-blur-{sm,md,lg}`, `--orin-glass-saturate`, `--orin-glass-fill-{subtle,elevated,pill,top,bottom}`, `--orin-glass-border`, `--orin-glass-highlight`, `--orin-glass-shadow`, `--orin-glass-shadow-sm`, `--orin-radius-{pill,card,sheet}`, `--orin-spring-snappy` para `dark`, `carbon`, `midnight`, `forest` e `light` (*Warm Frosted*).
  - Todas as classes `.orin-glass-pill`, `.orin-glass-card`, `.orin-glass-sheet`, `.orin-glass-popover`, `.orin-glass-composer` usam **tanto `backdrop-filter` quanto `-webkit-backdrop-filter`**, acompanhadas de bloco `@supports not (backdrop-filter: blur(1px))` que eleva a opacidade de fundo para preservar contraste WCAG AA em navegadores/GPUs sem blur.
  - Modificadores `html[data-glass="subtle" | "standard" | "vivid"]`.
  - Pausa de GPU segura:
    - `html[data-reduce-motion="true"]` e `body.reduce-motion`: desativa animações e encurta transições (`0.01ms`).
    - `html[data-window-active="false"]`: aplica **exclusivamente** `animation-play-state: paused !important;` nas animações decorativas contínuas (`.orin-ambient-halo`, `.pulse-avatar--animated`), **nunca** `transition-duration: 0.01ms !important`.
- **`frontend/src/styles/motion.ts`**: constantes `ORIN_SPRING_SNAPPY`, `ORIN_SPRING_GENTLE`, `ORIN_FADE_BLUR` com helper `motionTransition(transition, reduceMotion)`.
- **`frontend/src/app/ThemeContext.tsx`**:
  - Adiciona `ThemeGlassIntensity = 'subtle' | 'standard' | 'vivid'`, `glassIntensity`, `setGlassIntensity`, `orin.theme.glassIntensity`, atributo `data-glass` no `<html>`.
  - Inicializa `data-window-active="true"` por padrão (inclusive em JSDOM). Atualiza para `"false"` em `document.visibilityState === 'hidden'` ou em `window.blur` **somente se** `document.activeElement?.tagName !== 'IFRAME'`; restaura `"true"` em `window.focus` e `visibilityState === 'visible'`.

### 3.5 Sistema Unificado `<PulseAvatar />` (`WS3.3`)
- **`frontend/src/components/PulseAvatar/`**:
  - `types.ts`: 5 Orbs (`aura`, `prism`, `solar`, `nebula`, `monolith`), 4 Mascotes (`orin_glass`, `orin_soft_3d`, `spark_spirit`, `pixel_companion`), 9 estados (`idle`, `observing`, `reflecting`, `orchestrating`, `listening`, `speaking`, `needs_approval`, `celebrating`, `paused`), helper `resolveMascotFromLegacyOrbTheme()`.
  - `OrbAvatar.tsx` & `MascotAvatar.tsx`: SVG/CSS GPU-leve com `useId()` único por instância (zero colisão de IDs de gradientes), brilho especular 1px, resposta a `audioLevel` (`0..1`) e todos os 9 estados semânticos.
  - `PulseAvatar.tsx` + `pulseAvatar.css` + `index.ts`: suporte a `layoutId` (`motion/react`), respeito a `reduceMotion`, `role="img"` e `aria-label` via `useI18n()`.
- **`frontend/src/components/OrinActivityCenter.tsx`**:
  - Mantém `data-testid="orin-activity-center"` e **`data-testid="orin-activity-center-trigger"`**.
  - Renderiza `<span data-testid="orin-mascot" data-status-dot={statusDot} ... style={{ width: '30px', height: '30px' }}>` envolvendo `<PulseAvatar size={30} state={mappedState} ... />` e preserva o indicador `data-testid="orin-mascot-status-dot"` com a classe `orin-mascot__status-dot--${statusDot}` (ex.: `orin-mascot__status-dot--online`) nos estados aplicáveis — garantindo 100% de compatibilidade com `OrinActivityCenter.test.tsx:115,228`, `WorkspaceShell.test.tsx`, `SettingsPhase7NavAndMotion.test.tsx` e E2E!

### 3.6 Header Minimalista de 3 Zonas + Modo Adaptativo + Composer Liquid Glass (`WS3.4`)
- **`frontend/src/features/conversations/header/`**:
  - `ChatHeaderLeft.tsx`: botão expandir rail (quando recolhido), breadcrumb limpo `Project / Title` (`<h1>` único da conversa), badge `>_` (`data-testid="orin-code-badge"`) apenas em `code` + `.visually-hidden` (`orin-code-workspace-chip`).
  - `ChatHeaderCenterPill.tsx`: pílula flutuante Liquid Glass (`.orin-glass-pill`) central com `<ModelPicker variant="unified" ... />` (`Orin Auto ▾` por padrão, `Pulse · <name> ▾` em conversas `pulse`/`friend`) + micro-arco de contexto apenas quando `usagePercent >= 75`.
  - `ChatHeaderRight.tsx` & `ChatHeaderOverflowMenu.tsx`:
    - **Chat / Friend / Pulse:** switch pílula duplo `[ Voice | Chat ]` (`data-testid="chat-voice-chat-switch"`, botão Voice mantendo `data-testid="chat-voice-button"`) + botão `⋯` (`data-testid="chat-header-more-button"`, `aria-haspopup="menu"`, `aria-expanded`, fechamento em `Escape` restaurando foco).
    - **Orin Code:** toggle pílula `Workbench` (`data-testid="code-workbench-toggle"`, com badge de arquivos) + botão `⋯` (`data-testid="chat-header-more-button"`).
    - **Popover `ChatHeaderOverflowMenu`:**
      - *Sempre visíveis:* `Move to Project` (preserva `conversation-project-control` e `create-project-from-session-form`), `Voice & Audio Settings` (`open-live-voice-settings-button`), `Conversation Overview`, `Customize Pulse` (`open-friend-soul-drawer-button` quando `friend`/`pulse`), `Multi-Agent Scene` (`chat-view-switch` / `chat-view-chat` / `chat-view-scene`), e `Open in Orin Code` (`chat-open-in-code-button`, quando fora de `code` — disponível também em `Standard Mode` como porta de entrada que chama `markDeveloperSignal()`).
      - *Quando `conversationMode === 'code'` ou `Developer Mode`:* `Version History (Rewind)` (`code-open-history-button`), `Workspace Files` (`workspace-files-drawer-toggle`), e `Context & Tokens` (`ContextIndicator`).
- **`PinnedSessionTabs` sem poluição e sem duplicar `<h1>`:**
  - Quando em `ChatPage`, `PinnedSessionTabs` passa a renderizar na subfaixa `.canvas-pinned-bar` abaixo do header com `fallback={null}` (ocultando-se completamente quando não há sessões fixadas e preservando 1 único `<h1>` no `ChatHeaderLeft`).
- **`WorkspaceShell.tsx` & `WorkspaceNavigation.tsx` & `Composer.tsx` & `ChatPage.tsx`:**
  - `WorkspaceShell.tsx`: header `52px` Liquid Glass de 3 zonas, labels via `useI18n()` (`en` nativo + `pt-BR`), respeita `slots.hideVoiceButton`.
  - `WorkspaceNavigation.tsx`: labels via `useI18n()`; em `Standard Mode`, `sidebar-new-code` permanece `visually-hidden` (oculto visualmente para não-técnicos); em `Developer Mode`, exibe o botão `Orin Code` estilizado na sidebar. Limpa as 3 violações `arbitrary-text-px`.
  - `ChatPage.tsx`: integra `ChatHeaderLeft`, `ChatHeaderCenterPill`, `ChatHeaderRight`, `slots.hideVoiceButton = true`, marca `markDeveloperSignal()` ao abrir sessão `code`, e limpa as 2 violações `arbitrary-text-px` nas linhas `:2414` e `:2432`.
  - `Composer.tsx`: estilização `.orin-glass-composer` (cápsula Liquid Glass) + limpeza das 2 violações `arbitrary-text-px`.
  - `design-guard.allowlist.json`: remove exatamente as 3 entradas limpas (`ChatPage.tsx`, `WorkspaceNavigation.tsx`, `Composer.tsx`).
- **Testes atualizados explicitamente em `WS3.4`:**
  - `frontend/tests/unit/ChatPage.test.tsx` (`:760` abrindo `chat-header-more-button` antes de `workspace-files-drawer-toggle`)
  - `frontend/src/app/__tests__/HomeAndChatRefactored.test.tsx` (`:267` abrindo `chat-header-more-button` antes de `workspace-files-drawer-toggle`)
  - `frontend/src/features/conversations/__tests__/ChatPageCodePhase5.test.tsx` (`:251-254` abrindo `chat-header-more-button` antes de `code-open-history-button` + labels `'en'`)
  - `frontend/src/features/conversations/__tests__/ChatPageFriendPhase4.test.tsx` (`:227` abrindo `chat-header-more-button` antes de `open-friend-soul-drawer-button`)
  - `frontend/src/features/conversations/__tests__/ChatPageRef03AndTeam.test.tsx` (`:174-185, :435` abrindo `chat-header-more-button` antes de `chat-open-in-code-button`/`chat-view-switch` + labels `'en'`)
  - Novo teste `frontend/src/features/conversations/header/__tests__/ChatHeader3Zones.test.tsx` + verificação de `frontend/src/features/sessions/__tests__/sessions.test.tsx`.

### 3.7 Onboarding Zero-Config em 3 Passos (`WS3.5`)
- **`frontend/src/features/onboarding/OnboardingGate.tsx`**:
  - Adiciona `'/invite'` a `EXEMPT_PREFIXES`.
  - Continua fail-open e respeita `status.has_configured_provider` (agora `true` quando `shared_pool_available === true`).
- **`frontend/src/features/onboarding/OnboardingWizard.tsx` + `onboarding.css`**:
  - **Preserva export `sanitizeOnboardingDisplayName`** (testado em `OnboardingWizard.test.tsx:8,249-250`) e exports `ONBOARDING_DISPLAY_NAME_KEY`, `ONBOARDING_COMPLETED_KEY`, `ONBOARDING_FRIEND_NAME_KEY`, `ONBOARDING_FRIEND_TONE_KEY`.
  - `OnboardingStepId = 1 | 2 | 3` (`?step=4` legado normaliza para `3`).
  - Toggle pílula `English | Português` (`data-testid="onboarding-locale-toggle"`) no topo direito.
  - **Passo 1 — Welcome & Your Language:** `<PulseAvatar family="orb" preset="aura" size={76} />`, input `"What should I call you?"`, seletor universal `"Preferred language for conversations & voice"` (pré-preenchido via `detectBrowserPreferredLanguage()`, aceita presets + idioma customizado).
  - **Passo 2 — Instant AI Connection:**
    - Checa `getOnboardingStatus(apiClient)` + CLIs (`claude-cli`, `openai-codex`, `google-antigravity`).
    - Se `shared_pool_available` OU `configured_providers.length > 0` OU algum CLI autenticado: exibe cartão pronto *"Your AI is already ready (Orin Auto)"* com botão primário *"Continue"* e link discreto *"Change connection"*.
    - Caso contrário: cartão *"Paste one API Key"* com os **4 provedores reais de `PROVIDER_NAMES`** (`openrouter`, `openai`, `anthropic`, `nvidia`), cartão *"Use an existing AI account"* (CLIs), e acordeão recolhido *"Local & Advanced Providers"* (`ollama`, `omniroute`, `opencode`). Mantém *"Skip for now"*.
  - **Passo 3 — Meet Your Pulse:**
    - Galeria tátil com **todos os 5 Orbs** (`aura`, `prism`, `solar`, `nebula`, `monolith`) e **todos os 4 Mascotes** (`orin_glass`, `orin_soft_3d`, `spark_spirit`, `pixel_companion`) com preview ao vivo de `<PulseAvatar size={92} />`, nome do Pulse (default `"Pulse"`), botão *"Preview voice"* (Web Speech API com fallback animado 1.8s) e 5 chips de objetivo inicial (*Organize my day & goals*, *Research & learn faster*, *Run a business or project*, *Create content*, *Build software* → marca `developer` signal).
    - Conclusão tolerante a qualquer erro/schema de mock: chama `saveUserPreferences` (fail-open), tenta `listPulses` + `updatePulse` (capturando qualquer erro inclusive `invalidResponseError` e fazendo fallback para `updateFriendPersona`), tenta `createPulseObjective` se chip selecionado (fail-open), grava `orin.onboarding.completed = 'true'` e navega para `afterOnboarding(searchParams.get('next'))`.

### 3.8 Centro Único de Configurações em 6 Hubs (`WS3.6`)
- **`frontend/src/features/settings/sections.ts`**: mantido **intacto** (preservando `SETTINGS_GROUPS`, `settingsItems`, `findSettingsItem`, `visibleSettingsGroups`, `settingsSections.test.ts`, `w7SettingsEditors.test.tsx`, `OrchestrationSectionMessages.test.tsx`).
- **`frontend/src/features/settings/hubs.ts`**: nova fonte canônica dos **6 Hubs** + índice de busca instantânea (`en` + `pt-BR` + sinônimos):
  1. `general` (*General & Appearance*): tema, acento, intensidade Liquid Glass (`subtle|standard|vivid`), `ui_locale`, `preferred_language`, `experience_mode` (`Standard|Developer`), `ambient`, `reduceMotion`, `RuntimeSettingsPage`, `BackgroundSection`, `AboutSection`.
  2. `pulse-voice` (*Pulse & Voice*): identidade do Pulse Principal (`<PulseAvatar />` galeria + *Personality & Tone* em vocabulário humano + acordeão *Advanced: SOUL.md*), *Proactivity Level* (*Ask First · Suggest & Research · Prepare Drafts · Act Within Limits*), *Activity Pace* (*Light · Balanced · Intensive*) + Quiet Hours, `VoiceSettingsSection`, `MemoryPage`, `CharactersSection`.
  3. `ai-models` (*AI & Models*): cartão `Orin Auto (Smart)`, `ProvidersSection`, `QuotaAndEffortSection`, `WebSearchSection`, acordeão *Advanced Models* (`VisionModelSetting`, `MediaModelsSetting`).
  4. `channels-mobile` (*Channels & Mobile*): `DevicesAndKeysSection` (respeitando `capabilities.user_admin`, com card informativo em modo local), `DiscordConnectionPanel` (extraído de `McpSection.tsx` em `frontend/src/features/mcp/DiscordConnectionPanel.tsx`, reutilizado por `McpSection.tsx` para manter `DiscordConnection.test.tsx` 100% verde).
  5. `capabilities` (*Capabilities & Extensions*): `SkillsSection`, `McpSection` (sem duplicar Discord quando renderizado no Hub ou com prop `hideDiscord`), `SchedulesPage embedded`, `PluginsSection`, acordeão *Developer Extensions* (`OrchestrationSection`, `AgentsSection`, `HooksSection`, `McpScopesSection`, `OutputStylesSection`, `KeybindingsSection` — respeitando `capabilities.host_folders` e recolhido por padrão em `Standard Mode`).
  6. `privacy-server` (*Privacy & Server*): `PermissionsSection` (`host_folders`), `WorkspaceSection`, `TrustedFoldersSection` (`host_folders`), `BrowserSection`, e `UsersSection` (**somente** se `session.isAdmin && session.capabilities.user_admin`, garantindo mesmo guard de `AdminSettingsRoute`).
- **`UnifiedSettingsCenter.tsx` + `unifiedSettings.css` + `hubs/*.tsx`**:
  - Busca instantânea no topo (`data-testid="settings-search-input"`), navegação por teclado (`ArrowDown`/`ArrowUp`/`Enter`/`Escape`), salto para Hub + âncora (`#section-<id>`) preservando `location.search`.
  - Compartilhado entre `PreferencesModal.tsx` (`mode="modal"`, sheet Liquid Glass) e `SettingsShell.tsx` (`mode="page"`, rota `/settings/:hub`).
- **`frontend/src/app/routes.tsx` — Mapa completo de rotas e redirects preservando query/params/guards:**
  - Rotas canônicas: `/settings/general`, `/settings/pulse-voice`, `/settings/ai-models`, `/settings/channels-mobile`, `/settings/capabilities`, `/settings/privacy-server`.
  - Rotas dedicadas preservadas integralmente: `/settings/providers/:provider` (`ProviderDetail`), `/library/*`, `/integrations/*`, `SettingsPage.tsx`.
  - Helper `<LegacySettingsRedirect hub="..." anchor="..." skillParam? />`: preserva integralmente `location.search` (ex.: `?conversation=abc`) e repassa `:skillId` como `?skill=<id>` se presente, redirecionando com `replace`:
    - `/settings` → `/settings/general`
    - `/settings/background`, `/settings/about` → `/settings/general#<anchor>`
    - `/settings/characters`, `/settings/voice`, `/settings/memory` → `/settings/pulse-voice#<anchor>`
    - `/settings/providers`, `/settings/omniroute`, `/settings/vision`, `/settings/media`, `/settings/quota-effort`, `/settings/web-search` → `/settings/ai-models#<anchor>`
    - `/settings/devices-access` → (sob `ServerSessionSettingsRoute`) `/settings/channels-mobile#mobile-devices`
    - `/settings/skills`, `/settings/skills/:skillId`, `/settings/mcp`, `/settings/plugins`, `/settings/schedules`, `/settings/orchestration`, `/settings/agents`, `/settings/hooks`, `/settings/mcp-scopes`, `/settings/output-styles`, `/settings/keybindings` → `/settings/capabilities#<anchor>`
    - `/settings/permissions`, `/settings/security`, `/settings/workspace`, `/settings/trusted-folders`, `/settings/browser` → `/settings/privacy-server#<anchor>`
    - `/settings/users` → (sob `AdminSettingsRoute`) `/settings/privacy-server#people-pool`
- **Testes atualizados explicitamente em `WS3.6`:**
  - `frontend/tests/unit/SettingsNav.test.tsx`, `frontend/tests/unit/SettingsShell.test.tsx`, `frontend/tests/unit/settingsSectionsRender.test.tsx`, `frontend/src/features/settings/__tests__/PreferencesAndHubs.test.tsx`, mais novo `frontend/src/features/settings/__tests__/UnifiedSettingsCenter.test.tsx`. (Confirmando `settingsSections.test.ts`, `SettingsPage.test.tsx`, `w7SettingsEditors.test.tsx`, `OrchestrationSectionMessages.test.tsx` e `DiscordConnection.test.tsx` 100% verdes!)

---

## 4. Divisão em Workstreams e Fronteira Estrita de Arquivos (Zero Colisão)

```text
WS3.1 (Backend Bridge + i18n + i18n-guard + UserPreferencesContext + api/pulses.ts)
   ├──▶ WS3.2 (Liquid Glass CSS + ThemeContext glassIntensity + motion.ts)           [PARALELO]
   └──▶ WS3.3 (<PulseAvatar /> Orbs + Mascotes + 9 Estados + OrinActivityCenter)     [PARALELO]
          ├──▶ WS3.4 (Header 3 Zonas + WorkspaceShell + Navigation + Composer)       [PARALELO]
          ├──▶ WS3.5 (Onboarding Zero-Config 3 Passos + OnboardingGate)              [PARALELO]
          └──▶ WS3.6 (Settings Unificado 6 Hubs + Busca + DiscordPanel + routes)     [PARALELO]
                 └──▶ WS3.7 (Integração Final: testes compartilhados WorkspaceShell.test.tsx
                             & SettingsPhase7NavAndMotion.test.tsx + suite completa)
                        └──▶ Revisão Red Team em Loop até VEREDICT: APPROVED
```

| Workstream | Dono Exclusivo dos Arquivos |
| --- | --- |
| **WS3.1** | `src/agentos/api/onboarding_routes.py`, `src/agentos/api/auth_routes.py`, `src/agentos/accounts/session_security.py`, `tests/integration/api/test_profile_isolation.py`, `tests/unit/api/test_onboarding_status.py`, `tests/unit/api/test_onboarding_and_preferences.py`; `frontend/src/i18n/**/*`, `frontend/src/app/UserPreferencesContext.tsx`, `frontend/src/api/auth.ts`, `frontend/src/api/providers.ts`, `frontend/src/api/pulses.ts`, `frontend/src/app/App.tsx`, `frontend/tests/unit/i18n-guard.test.ts`, `frontend/tests/unit/i18n.test.tsx` |
| **WS3.2** | `frontend/src/styles/liquidGlass.css`, `frontend/src/styles/motion.ts`, `frontend/src/app/ThemeContext.tsx`, `frontend/src/main.tsx`, `frontend/src/app/__tests__/ThemeContext.test.tsx`, `frontend/tests/unit/liquidGlassStyles.test.ts` |
| **WS3.3** | `frontend/src/components/PulseAvatar/**/*`, `frontend/src/components/OrinActivityCenter.tsx`, `frontend/src/components/__tests__/PulseAvatar.test.tsx`, `frontend/src/components/__tests__/OrinActivityCenter.test.tsx` |
| **WS3.4** | `frontend/src/features/conversations/header/**/*`, `frontend/src/features/conversations/ChatPage.tsx`, `frontend/src/features/conversations/Composer.tsx`, `frontend/src/app/WorkspaceShell.tsx`, `frontend/src/app/WorkspaceShellContext.tsx`, `frontend/src/features/projects/WorkspaceNavigation.tsx`, `frontend/src/components/ModelPicker.tsx`, `frontend/tests/unit/design-guard.allowlist.json`, `frontend/tests/unit/ChatPage.test.tsx`, `frontend/src/app/__tests__/HomeAndChatRefactored.test.tsx`, `frontend/src/features/conversations/__tests__/ChatPageCodePhase5.test.tsx`, `frontend/src/features/conversations/__tests__/ChatPageFriendPhase4.test.tsx`, `frontend/src/features/conversations/__tests__/ChatPageRef03AndTeam.test.tsx`, `frontend/src/features/conversations/header/__tests__/ChatHeader3Zones.test.tsx` |
| **WS3.5** | `frontend/src/features/onboarding/OnboardingGate.tsx`, `frontend/src/features/onboarding/OnboardingWizard.tsx`, `frontend/src/features/onboarding/onboarding.css`, `frontend/tests/unit/OnboardingGate.test.tsx`, `frontend/src/features/onboarding/__tests__/OnboardingWizard.test.tsx` |
| **WS3.6** | `frontend/src/features/mcp/DiscordConnectionPanel.tsx`, `frontend/src/features/mcp/McpSection.tsx`, `frontend/src/features/settings/hubs.ts`, `frontend/src/features/settings/hubs/**/*`, `frontend/src/features/settings/UnifiedSettingsCenter.tsx`, `frontend/src/features/settings/unifiedSettings.css`, `frontend/src/features/settings/PreferencesModal.tsx`, `frontend/src/features/settings/SettingsShell.tsx`, `frontend/src/features/settings/SettingsNav.tsx`, `frontend/src/app/routes.tsx`, `frontend/tests/unit/SettingsNav.test.tsx`, `frontend/tests/unit/SettingsShell.test.tsx`, `frontend/tests/unit/settingsSectionsRender.test.tsx`, `frontend/src/features/settings/__tests__/PreferencesAndHubs.test.tsx`, `frontend/src/features/settings/__tests__/UnifiedSettingsCenter.test.tsx` |
| **WS3.7** | `frontend/src/app/__tests__/WorkspaceShell.test.tsx`, `frontend/tests/unit/SettingsPhase7NavAndMotion.test.tsx` + reconciliação final de quaisquer regressões na suíte integral `npx vitest run` |

---

## 5. Plano de Testes e Gates Obrigatórios

### Backend (`WS3.1`)
1. `./.venv/Scripts/python.exe -m alembic heads` → `0082_pulse_core_and_friend_migration (head)`
2. `./.venv/Scripts/python.exe scripts/check_ruff_baseline.py` → `exit=0`
3. `env -u LOCALHOST_TRUST_ENABLED -u AGENTOS_ENV -u WEB_DIST_DIR -u DATABASE_URL ./.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py tests/unit/api/test_onboarding_status.py tests/unit/api/test_onboarding_and_preferences.py tests/integration/api/test_device_qr_and_stream_tickets.py tests/unit/accounts/test_magic_invites_and_scopes.py -q -p no:cacheprovider` → `exit=0`

### Frontend (Gates obrigatórios de fechamento da Onda 3)
1. `cd frontend && npm run typecheck` (`tsc -b`, 0 erros)
2. `cd frontend && npm run lint` (`eslint . --max-warnings=0`, 0 warnings)
3. `cd frontend && npm run build` (`tsc -b && vite build`, 0 erros)
4. `cd frontend && npx vitest run` — **100% verde**, incluindo `design-guard.test.ts`, `i18n-guard.test.ts`, `liquidGlassStyles.test.ts`, `chatHeaderStyles.test.ts`, `settingsStyles.test.ts`, `PulseAvatar.test.tsx`, `ChatHeader3Zones.test.tsx`, `OnboardingWizard.test.tsx`, `UnifiedSettingsCenter.test.tsx`, `DiscordConnection.test.tsx`, `w7SettingsEditors.test.tsx`, `OrchestrationSectionMessages.test.tsx`, `settingsSections.test.ts` e `sessions.test.tsx`.

---

## 6. Critérios de Aceite para o Red Team (Onda 3)
1. **Segurança & Isolamento:** `GET/PATCH /v1/auth/preferences` e `GET /v1/onboarding/status` respeitam isolamento por perfil, Shared Pool eligibility (`SHARED_CHAT_PROVIDERS` + `is_usable()` + política de convite), escopos (`pulse:read`, `pulse:interact`, `code:full`) e `test_profile_isolation.py`.
2. **i18n & Idioma Livre:** `en` nativo canônico + `pt-BR` com 100% de paridade (`i18n-guard.test.ts` cobrindo `JsxText` e atributos visíveis), troca instantânea em toda a app (incluindo telas de auth e `UpdateBanner`), `preferred_language` desacoplado aceitando qualquer idioma humano.
3. **Design System & Guardrails:** `design-guard.test.ts` verde com allowlist enxugado, `liquidGlass.css` nos 5 temas com `-webkit-backdrop-filter` e fallback `@supports`, pausa segura de GPU sem travar iframes/DevTools.
4. **Acessibilidade & Compatibilidade:** foco/teclado em modal, busca de Settings e menu `⋯`, `<h1>` único por tela, preservação de `location.search` e `:skillId` nos redirects legados, `WorkspaceShell` como layout pai único e 100% da suíte Vitest + `build` verdes.
