# Plano Tático (v3) — Onda 6: App Mobile Android (`mobile/` APK), Estética Pulse Chat (Mobile & Desktop) e Release Engineering `1.0.0`

- **Versão alvo:** Orin `1.0.0` (Fase 6 / Onda 6 — Fechamento da `1.0.0`)
- **Revisão do plano:** `v3` (incorporando 100% dos achados da Rodada 1 `B1–B5, M1–M6, m1–m4` e da Rodada 2 `R2-B1, R2-M1–M4, R2-m1–m2`)
- **Branch ativa:** `orin-1.0.0`
- **Base Alembic:** `0083_discord_multi_pulse_and_mobile_push` (**zero nova migração Alembic** na Onda 6 — head linear permanece `0083`)
- **Documentos normativos:**
  - `docs/orin-1.0/04-APP-ANDROID-APK-PULSE.md`
  - `docs/orin-1.0/06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md`
  - `docs/orin-1.0/07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md`
  - `docs/orin-1.0/03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md`
  - Referência visual direta do usuário para o **Pulse Chat (Mobile e Desktop)**: `Screenshot_20261204_205355_ChatGPT.jpg` (estética Dot — clean, acolhedora, minimalista, estilo conversa com amigo).

---

## 1. Diagnóstico do Estado Atual & Lacunas Fechadas pela Onda 6

A inspeção direta do repositório + auditoria Red Team Rodada 1 consolidaram 8 fatos concretos que guiam a Onda 6:

1. **Gap de Convite Mágico no APK (`src/agentos/api/invite_routes.py:102-129` & `src/agentos/accounts/invites.py:255-313`):**
   - `POST /v1/auth/invites/{token}/accept` chama `require_public_origin(request)` e retorna apenas cookie `HttpOnly` de sessão.
   - Para o fluxo 1-Scan QR Code (`orin://invite?server=...&token=...`), `accept_invite` deve suportar emissão **atômica** (na mesma transação DB) de `DeviceSession` para clientes nativos sem emitir `Set-Cookie`, rejeitando `Origin`/`Cookie`/`Sec-Fetch-Site` por **presença do header** (`M1`), validando `AcceptInviteRequest` antes de tocar o DB (`B5`), e devolvendo o contrato idêntico a `DeviceTokenPair.public()` + `user` + `capabilities`.
2. **Exposição de `server_id_hash` para Roteamento Zero-Knowledge Push (`B1`):**
   - `src/agentos/mobile_push/dispatcher.py:98-101, 171-181` calcula `server_id_hash` como `sha256(f"orin-push-server:{instance_id}").hexdigest()[:32]` a partir de `ORIN_INSTANCE_ID` / `socket.gethostname()`, **nunca** da `server_url`.
   - Atualmente nenhum endpoint devolve `server_id_hash` ao cliente. `WS6.1` expõe `server_id_hash` em `GET /v1/mobile/compatibility` e `POST /v1/mobile/push/register` via helper único `resolve_instance_server_id_hash(...)` em `dispatcher.py`; `WS6.3` persiste `account.server_id_hash` e faz o match exato de wakes contra ele.
3. **Pulse Chat Desktop ainda carrega elementos visuais técnicos (`WS6.2`, `B3`, `M3`, `M4`, `m1`):**
   - `ChatMessageRow.tsx:254-258` usa `<OrinMascot size={28} />` genérico em vez do `<PulseAvatar />` customizado do Pulse ativo, possui strings PT-BR hardcoded (`Pensando…`, `Na fila…`, `Copiar resposta`, `Copiado`), e `design-guard.allowlist.json:8-10` trava `"src/features/conversations/ChatMessageRow.tsx": { "arbitrary-text-px": 3 }` de forma bidirecional (`M4`).
   - `ConversationMessage` (`frontend/src/api/conversations.ts:98`) não tem `created_at` — timestamps vivem em `ConversationTurn.created_at` (`:99`), exigindo resolução via `turnById` para mensagens de `user` e `assistant` (`M3`).
   - `ChatPage.tsx:253` ainda não desestrutura `resolvedExperienceMode` de `useUserPreferences()` (`m1`).
   - Três testes unitários existentes (`ChatPage.test.tsx:964, 1009` e `ChatPageAskUserBehindQueuedTurn.test.tsx:260`) afirmam strings PT-BR exatas sem `<I18nProvider>` (`B3`) e serão explicitamente atualizados no `WS6.2`.
4. **Ausência do workspace `mobile/` e do Expo Config Plugin Android (`B4`, `M6`):**
   - `expo prebuild --clean` sem config plugin gera apenas `app-release.apk` assinado com `debug.keystore` e sem splits ABI. `WS6.3` inclui o Expo config plugin `mobile/plugins/withOrinAndroidRelease.js` (testado via Jest) injetando `splits { abi { enable true; reset(); include "arm64-v8a"; universalApk true } }` e `signingConfigs.release` fail-closed.
   - Matriz Expo SDK 52 (`expo@52.x`, `react-native@0.76.x`, JDK 17 compatível com `JAVA_HOME_17_X64`, Node 22/24) com dependências 100% pinadas e camada de mocks Jest (`mobile/jest.setup.ts` + `mobile/tests/__mocks__/`).
5. **Contratos exatos de API Mobile (`M2`, `m2`, `m3`):**
   - `GET /v1/conversations/{id}/events?after=...`: `Authorization: Bearer <access_token>` (não usa `?ticket=`).
   - `POST /v1/conversations/{id}/messages`: payload `{ message, code_mode: "pulse", live_mode? }` (`extra="forbid"`, nunca `content`).
   - `GET /v1/events/mobile-stream`: stream-ticket `purpose="sse.mobile"` (`?ticket=`) + `Last-Event-ID`.
   - `WS /v1/conversations/{id}/live`: stream-ticket `purpose="ws.live_voice"` (`?ticket=`); `barge_in` envia campo `"epoch"` (servidor responde `"audio.clear"` e eventos emitem `"audio_epoch"`).
   - Ação `reply` de notificação resolve `conversation_id` via cache `primary_conversation_id` ou `POST /v1/pulses/{pulse_id}/conversation/ensure` (`m3`).
6. **Versão `0.14.2` + `uv.lock` congelado + `docs/releases/1.0.0.md` ausente (`B2`, `m4`):**
   - `uv.lock:11` fixa `version = "0.14.2"` para `agentos`. `WS6.6` regenera `uv.lock` (`uv lock` + validação `uv sync --frozen --all-groups`) e inclui `uv.lock`, `mobile/package.json`, `mobile/package-lock.json` e `mobile/app.json` (`expo.version`) em `ci.yml`, `release.yml` e `tests/unit/installation/test_versions.py`.
7. **Hardening completo do `build-android` & dual-APK em `release.yml` (`M5`):**
   - `build-android` usa `environment: release` (escopo consistente com `publish`), decodifica keystore apenas em `$RUNNER_TEMP`, apaga o keystore em step `if: always()`, executa `apksigner verify --verbose` (V2/V3/V4), nunca contém o literal `SKIP_TESTS=1`, e emite `android-release.json` estruturado para ambos os APKs (`arm64-v8a` e `universal`) assinados com Ed25519 (`.apk.sig`) no `publish`.
8. **`README.md` raiz ainda em PT-BR (`v0.14.0`):**
   - Reescrita nativa em **Inglês (`en`)** + tradução espelhada completa **`README.pt-BR.md`** + atualização de `docs/SERVER.md`, `docs/LAUNCHER.md` e criação de `docs/releases/1.0.0.md`.

---

## 2. Diretrizes de Design & Segurança Obrigatórias

### 2.1 Estética Pulse Chat — Referência Dot (Mobile & Desktop)
Baseada diretamente em `Screenshot_20261204_205355_ChatGPT.jpg`:
1. **Header flutuante acolhedor:**
   - **Mobile (`PulseChatScreen.tsx`):** fundo transparente/gradiente suave sobre o scroll; botão circular translúcido (`≡`) à esquerda (abre menu/drawer), **Avatar `<PulseAvatarSkia />` + pílula translúcida com o nome do Pulse** centralizados no topo, e botão circular translúcido de **ligação/voz** (ícone telefone/voz) à direita que abre o `VoiceStageScreen`.
   - **Desktop (`ChatPage.tsx` + `ChatHeader*` em `isPulseConversation`):** mantém a arquitetura de 3 zonas e **100% dos `data-testid`s existentes** (`chat-header-pulse-indicator`, `chat-header-pulse-avatar`, `chat-voice-chat-switch`, `chat-voice-button`, `chat-mode-chat-button`, `chat-header-more-button`, `model-picker-model-trigger`, único `<h1>`), mas aplica apresentação visual serena e centrada: pílula central destacada com o `<PulseAvatar />` customizado do Pulse + nome em foco, `ModelPicker` discreto em `Auto`, e botão de voz com ícone acolhedor à direita.
2. **Thread & Balões estilo mensageiro pessoal:**
   - Separadores de data/hora centralizados e sutis entre blocos de mensagens (`Yesterday 9:18 PM` / `Ontem 9:18 PM`, via `Intl.DateTimeFormat` respeitando `ui_locale`).
   - No Desktop (`M3`), o timestamp de cada mensagem é resolvido por `turnById.get(item.turn_id)?.created_at` para **ambos** `user` e `assistant` (com fallback para o turno assistente pareado se uma mensagem `user` não tiver `turn_id`, omitindo o separador limpo se ausente).
   - Balões amplos arredondados (`border-radius: 22px`), alto respiro vertical, tipografia humana confortável, sem ruído técnico (`turn-work-duration`, logs crus) em modo `Standard`.
   - Mensagens longas no Mobile suportam botão limpo `"Show more"` / `"Mostrar mais"` para expansão suave.
   - Cards linkados de contexto/sessões em vidro (`[ Fix Session Leak · 12m ago > ]` no Mobile; `CodeSessionLiveCard` no Desktop).
   - No Desktop em modo Pulse, o avatar das respostas do Pulse exibe `<PulseAvatar />` com a configuração modular Dots do Pulse ativo (mantendo `data-testid="assistant-turn-mascot"`).
3. **Barra de entrada em pílula (Composer):**
   - Cápsula horizontal flutuante arredondada (`+` à esquerda para anexos, placeholder amigável `Message {{name}}` / `Envie uma mensagem para {{name}}`, microfone à direita que alterna para enviar quando há texto).
   - No Desktop, `ChatPage.tsx:253` desestrutura `resolvedExperienceMode` de `useUserPreferences()` (`m1`); em `isPulseConversation && resolvedExperienceMode !== 'developer'`, oculta `effortControl`, `quotaControl` e `sessionContext` do `Composer` (mantendo `composer-live-voice-toggle`, `composer-voice-dictation-button`, `composer-send-icon`), preservando integralmente `Orin Code` e `Developer Mode`.
4. **Higiene `design-guard.test.ts` (`M4`):**
   - `pulseChat.css` utiliza exclusivamente tokens CSS existentes (zero hex cru, zero Tailwind colors, zero `@media (prefers-color-scheme: ...)`).
   - Se alguma das 3 classes `arbitrary-text-px` de `ChatMessageRow.tsx` for alterada/removida, `frontend/tests/unit/design-guard.allowlist.json` será atualizado em sincronia exata.

### 2.2 Contratos & Invariantes de Segurança Backend (`WS6.1`)
1. **Convite Mágico Nativo Atômico & Fail-Closed (`B5`, `M1`):**
   - `AcceptInviteRequest` (`src/agentos/api/invite_routes.py`):
     - Adiciona `device_name: str | None = Field(default=None, max_length=128)`, `platform: Literal["android", "ios", "desktop", "cli"] | None = None`, `push_token: str | None = Field(default=None, max_length=4096)`.
     - `@model_validator(mode="after")` rejeita com HTTP `422` **antes de tocar o DB**:
       - `device_name` presente apenas com espaços em branco;
       - apenas um de `(device_name, platform)` informado;
       - `push_token` informado sem `(device_name, platform)`, ou `push_token` whitespace-only.
   - Detecção fail-closed de modo nativo (`M1`):
     - `is_native_device_request = (payload.device_name is not None and payload.platform is not None)`
     - Exige **ausência de header** (não truthiness!): `"origin" not in request.headers and "cookie" not in request.headers and "sec-fetch-site" not in request.headers and "sec-fetch-mode" not in request.headers`.
     - Se `is_native_device_request` **e** qualquer desses headers browser estiver presente -> `403 AuthorizationError("origin is not allowed")` (impede abuso via fetch/form cross-site).
     - Se `not is_native_device_request` -> fluxo web inalterado (`require_public_origin(request)` + `Set-Cookie`).
     - Guarda `bundle.devices is None` -> levanta `RuntimeError("server mode was composed without device session services")` (espelhando `invite_routes.py:54`).
   - **Atomicidade de transação única (`B5`, `R2-m1`):**
     - `InviteStore.accept(..., on_user_created: Callable[[Connection, UserRecord, InviteRecord], Any] | None = None) -> tuple[UserRecord, InviteRecord]` executa o callback **dentro do mesmo `with self._engine.begin() as connection:`**, **após** reler `updated_row` (garantindo que `InviteRecord` já contenha `uses_count` e `accepted_user_id` atualizados) e preservando o retorno `tuple[UserRecord, InviteRecord]`.
     - `DeviceSessionStore.issue_for_user_in_connection(connection, user, *, device_name, platform, scopes=DEFAULT_DEVICE_SCOPES, public_key_pem=None, push_token=None, ip=None, allow_admin=False) -> DeviceTokenPair` valida `if not user.active: raise InvalidCredentials("account is disabled")`, executa `validate_scopes(scopes, allow_admin=allow_admin)` e chama `self._issue_device(connection, user_id=user.user_id, device_name=device_name, platform=platform, scopes=resolved_scopes, public_key_pem=public_key_pem, push_token=push_token, ip=ip, now=self._clock())` (além de `issue_for_user(...)` como wrapper público transacional). Qualquer falha faz rollback total — zero convite queimado, zero usuário órfão.
     - Escopos **sempre** travados em `DEFAULT_DEVICE_SCOPES` (`("api", "pulse:read", "pulse:interact", "pulse:approve")`) com `allow_admin=False` na aceitação de convite nativo (nunca concedendo `admin` ou `code:full` mesmo se o convite tiver `role="admin"`).
   - **Schema de resposta nativo (`B5`):**
     - Retorna `JSONResponse({**issued.public(), "user": user.public(), "capabilities": services.capabilities.as_dict()}, status_code=201, headers=_NO_STORE)` — **sem `Set-Cookie`**, contendo `device`, `access_token`, `refresh_token`, `token_type: "Bearer"`, `access_expires_at`, `refresh_expires_at`, `user`, `capabilities`.
2. **Exposição de `server_id_hash` (`B1`, `R2-M1`):**
   - Novo helper compartilhado `resolve_instance_server_id_hash(instance_id: str | None = None) -> str` em `src/agentos/mobile_push/dispatcher.py` (usado por `MobilePushDispatcher` e como fallback em `mobile_push_routes.py`).
   - Em `src/agentos/api/mobile_push_routes.py`, o helper `_server_id_hash()` retorna `existing.server_id_hash` quando `getattr(services, "mobile_push_dispatcher", None)` não é `None` (respeitando `instance_id` customizado injetado em testes/produção), recorrendo a `resolve_instance_server_id_hash()` caso contrário.
   - `GET /v1/mobile/compatibility` inclui `"server_id_hash": _server_id_hash()` (opaco, 32-hex SHA-256 salted, zero dado sensível).
   - `POST /v1/mobile/push/register` inclui `"server_id_hash": _server_id_hash()` no JSON de resposta ao lado de `"device"`.
3. **Contrato Dual-APK em `scripts/merge_release_manifest.py` (`M5`):**
   - `merge_manifest(windows: dict, linux: dict, *, release_url: str, android: dict | None = None) -> dict` (100% retrocompatível quando `android=None`).
   - CLI aceita tanto a forma legada `merge_release_manifest.py <windows.json> <linux.json> <release_url>` quanto `--android <android.json>` opcional.
   - Schema exato de `android-release.json` e `platforms["android-apk"]`:
     ```json
     {
       "arm64-v8a": {
         "apk_url": "https://github.com/.../orin-pulse-v1.0.0-arm64-v8a.apk",
         "apk_sha256": "<64-hex>",
         "apk_sig_url": "https://github.com/.../orin-pulse-v1.0.0-arm64-v8a.apk.sig"
       },
       "universal": {
         "apk_url": "https://github.com/.../orin-pulse-v1.0.0-universal.apk",
         "apk_sha256": "<64-hex>",
         "apk_sig_url": "https://github.com/.../orin-pulse-v1.0.0-universal.apk.sig"
       }
     }
     ```
     (`apk_sig_url` opcional no merge quando não assinado; obrigatório na etapa de verificação em `release.yml` após `sign_release.py`.)

### 2.3 Contratos de Segurança, API & Build Mobile (`WS6.3` + `WS6.4`)
1. **Isolamento Multi-Servidor & Multi-Perfil (`mobile/src/storage/`):**
   - `SecureAccountVault.ts` (`expo-secure-store`, Android Keystore AES-256-GCM) guarda exclusivamente tokens secretos (`access_token`, `refresh_token`, `pat_token`, `push_token`) indexados por `accountKey = "<server_id>::<user_id>"`. Zero segredo em `MMKV` ou logs.
   - `ProfileScopedStorage.ts` (`react-native-mmkv`) isola cache offline por `accountKey`. Trocar conta limpa `@tanstack/react-query` (`queryClient.clear()`) e alterna namespace; remover conta executa wipe completo de Keystore + MMKV namespace.
2. **Contratos HTTP / SSE / WebSocket Exatos (`M2`, `m2`, `m3`):**
   - `GET /healthz` + `GET /v1/mobile/compatibility` -> valida servidor e persiste `server_id_hash` (`B1`).
   - `POST /v1/auth/devices/pair`, `POST /v1/auth/invites/{token}/accept` (modo nativo), `POST /v1/auth/devices/refresh` -> single-flight refresh usando `access_expires_at` / `refresh_expires_at`.
   - `GET /v1/conversations/{id}/events?after=...` -> **`Authorization: Bearer <access_token>`** (com retry único após refresh em 401; **nunca** `?ticket=`).
   - `POST /v1/conversations/{id}/messages` -> `{ message, code_mode: "pulse", live_mode? }`.
   - `GET /v1/events/mobile-stream` -> `POST /v1/auth/stream-ticket` (`{"purpose": "sse.mobile"}`) -> `?ticket=...` + `Last-Event-ID`.
   - `WS /v1/conversations/{id}/live` -> `POST /v1/auth/stream-ticket` (`{"purpose": "ws.live_voice"}`) -> `?ticket=...`; cliente envia `{"type": "barge_in", "epoch": currentAudioEpoch, ...}`, processa `"audio.clear"`, `"session.ready"`, `"tts.chunk"`, `"stt.processing"`, `"stt.transcript"`, `"stt.empty"`, `"stt.error"`, `"vad.echo_discarded"`, `"vad.eou_wait"`.
   - `POST /v1/pulses/initiatives/{id}/decision` -> `{ decision, resolved_via: "android", ... }`.
   - `POST /v1/mobile/push/register` (`push_mode`, `push_token`, `push_endpoint_url`, `push_urgency_policy`, `push_locale`) -> persiste `server_id_hash` retornado.
   - Ação `reply` de notificação (`m3`): resolve `conversation_id` do Pulse via cache `primary_conversation_id` ou `POST /v1/pulses/{pulse_id}/conversation/ensure` antes de chamar `POST /v1/conversations/{id}/messages`.
3. **Expo Config Plugin & Matriz de Dependências (`B4`, `M6`):**
   - **Expo SDK 52** (`expo: "52.0.37"`, `react: "18.3.1"`, `react-native: "0.76.7"`, `@shopify/react-native-skia: "1.5.0"`, `react-native-reanimated: "3.16.7"`, `react-native-gesture-handler: "2.20.2"`, `react-native-mmkv: "3.1.0"`, `expo-secure-store: "14.0.1"`, `expo-haptics: "14.0.1"`, `expo-camera: "16.0.16"`, `expo-notifications: "0.29.13"`, `expo-crypto: "14.0.2"`, `expo-file-system: "18.0.11"`, `@tanstack/react-query: "5.62.7"`, etc.) — **zero** `""`, `"*"`, `"latest"`, `"next"`, compatível com JDK 17 (`JAVA_HOME_17_X64`) e Node 22/24 sem `--legacy-peer-deps`.
   - **`mobile/plugins/withOrinAndroidRelease.js`** (registrado em `mobile/app.json` `expo.plugins`):
     - Injeta `splits { abi { enable true; reset(); include "arm64-v8a"; universalApk true } }` no bloco `android { ... }` de `android/app/build.gradle`.
     - Injeta `signingConfigs.release` lendo `ORIN_ANDROID_KEYSTORE_PATH`, `ORIN_ANDROID_KEYSTORE_PASSWORD`, `ORIN_ANDROID_KEY_ALIAS`, `ORIN_ANDROID_KEY_PASSWORD` (Gradle properties / env vars) e falha fechado (`throw new GradleException(...)`) em build `release` se o keystore não for fornecido, salvo quando `ORIN_ANDROID_ALLOW_UNSIGNED_DRYRUN=1` estiver explicitamente definido (nunca caindo silenciosamente em `signingConfigs.debug` em release!).
     - Garante `usesCleartextTraffic="false"` no `AndroidManifest.xml` e `intentFilters` para `orin://pair` e `orin://invite`.
     - Coberto por teste unitário dedicado `mobile/tests/withOrinAndroidRelease.test.ts` validando a transformação de `build.gradle` e idempotência!
   - **Camada Jest (`M6`):** `mobile/jest.config.cjs`, `mobile/jest.setup.ts` e `mobile/tests/__mocks__/` mockando módulos nativos (`@shopify/react-native-skia`, `react-native-reanimated`, `react-native-gesture-handler`, `react-native-mmkv`, `expo-secure-store`, `expo-haptics`, `expo-notifications`, `expo-camera`, `expo-crypto`, `expo-file-system`) para testes rápidos e determinísticos tanto em Node 22 (CI) quanto Node 24 (local).

---

## 3. Arquitetura do Workspace `mobile/`

```text
mobile/
├── app.json                            # Expo SDK 52 CNG ("version": "1.0.0", package "dev.orin.pulse", versionCode 10000, plugins: ["./plugins/withOrinAndroidRelease"])
├── package.json                        # Versão "1.0.0", deps pinadas, scripts typecheck/lint/test/prebuild:android
├── package-lock.json                   # Lockfile versionado ("1.0.0")
├── tsconfig.json                       # TypeScript strict
├── babel.config.js                     # babel-preset-expo + react-native-reanimated/plugin
├── metro.config.js                     # Expo Metro config
├── eslint.config.cjs                   # ESLint v9 flat config (--max-warnings=0)
├── jest.config.cjs                     # Jest + ts-jest
├── jest.setup.ts                       # Mocks determinísticos de módulos nativos RN/Expo/Skia
├── index.js                            # Entrypoint Expo
├── plugins/
│   └── withOrinAndroidRelease.js       # Expo config plugin: ABI splits (arm64-v8a + universal) + signingConfigs.release fail-closed
├── src/
│   ├── App.tsx                         # Providers (I18n, Theme, QueryClient, Accounts, Push) + Navigation Shell
│   ├── theme/
│   │   ├── tokens.ts                   # Orin Liquid Glass tokens (dark Obsidian, light Warm Frosted, pastel accents, spacing, radii)
│   │   ├── ThemeContext.tsx            # ThemeProvider (system/dark/light + glassIntensity)
│   │   └── liquidGlassShader.ts        # SkSL RuntimeEffect shader (refração 1px + specular top + frosted depth)
│   ├── i18n/
│   │   ├── index.ts                    # useI18n(), I18nProvider, translate(), DEFAULT_LOCALE='en'
│   │   ├── locales/en.json             # Catálogo canônico EN (zero emojis, 100% paridade)
│   │   └── locales/pt-BR.json          # Catálogo espelhado PT-BR
│   ├── storage/
│   │   ├── types.ts                    # StoredAccount (inclui server_id_hash), AccountTokens, AccountKey helpers
│   │   ├── SecureAccountVault.ts       # Adapter expo-secure-store (Android Keystore AES-256-GCM)
│   │   └── ProfileScopedStorage.ts     # Adapter react-native-mmkv isolado por server_id::user_id com wipe seguro
│   ├── api/
│   │   ├── types.ts                    # Contratos tipados 100% alinhados ao backend 1.0.0
│   │   ├── qrParser.ts                 # Parser/validador estrito (orin://pair, orin://invite, https://.../invite/...) + bloqueio de schemes maliciosos
│   │   ├── OrinMobileClient.ts         # Cliente HTTP (single-flight refresh, Bearer SSE de conversa, `message` em /messages, todos os endpoints 1.0.0)
│   │   ├── mobileStreamClient.ts       # SSE /v1/events/mobile-stream com stream-ticket sse.mobile, Last-Event-ID e reconexão backoff+jitter
│   │   ├── liveVoiceSocket.ts          # WS /v1/conversations/{id}/live (ws.live_voice ticket, PCM, barge_in `epoch`, `audio.clear`, stt/tts)
│   │   └── apkUpdater.ts               # SemVer compare + verificação de compatibilidade + verificação SHA-256 obrigatória antes de instalar
│   ├── push/
│   │   ├── channels.ts                 # 3 canais Android (pulse_approvals, pulse_discoveries, pulse_digest) + categorias acionáveis
│   │   ├── wakeHandler.ts              # Zero-Knowledge Wake: match por account.server_id_hash -> GET /v1/mobile/notifications/{event_id} -> rich notification ou dismiss
│   │   └── PushNotificationService.ts  # Dual-Mode (relay / unified_push / direct_sse) + ações background (approve, snooze, reject, reply via conversation/ensure)
│   ├── state/
│   │   └── AccountsContext.tsx         # Multi-servidor & multi-perfil, queryClient.clear() + troca atômica MMKV, presença heartbeat
│   ├── components/
│   │   ├── LiquidGlassCard.tsx         # Superfície Liquid Glass (Skia SkSL quando disponível + fallback translúcido limpo)
│   │   ├── pulseAvatarPaths.ts         # Geometria modular Dots (12 formas, 5 olhos, 5 óculos, 6 acessórios, 10 cores pastel, 4 mascotes) espelhando Web
│   │   ├── PulseAvatarSkia.tsx         # Renderização Skia 60/120fps com animação de respiração, piscada, 9 estados e deformação reativa ao áudio
│   │   ├── LinkedContextCard.tsx       # Card linkado em vidro dentro do chat (`[ Fix Session Leak · 12m ago > ]`)
│   │   ├── FloatingBottomDock.tsx      # Dock minimalista 3 ícones (Feed | Pulse ativo | Hub)
│   │   └── UpdateBannerCard.tsx        # Banner discreto quando nova versão de APK está disponível
│   └── screens/
│       ├── OnboardingConnectScreen.tsx # 1-Scan QR (Pareamento/Convite) + Formulário Convite Mágico + Manual (URL+Login / API Key em Advanced)
│       ├── PulseChatScreen.tsx         # Estética Dot: header flutuante (≡ | Avatar+Nome | Ligação), data/hora centralizada, balões limpos, pílula `+ | Message <Name> | Mic/Send`
│       ├── PulseFeedScreen.tsx         # Hero vivo + pilha de Iniciativas com swipes hápticos (Approve/Snooze/Dismiss) + Taint Warning + Detail Sheet
│       ├── VoiceStageScreen.tsx        # Palco full-duplex atmosférico + <PulseAvatarSkia size={210} /> + legenda viva editorial + barge-in
│       ├── PulseHubScreen.tsx          # Seletor Primary + Extras + Create Pulse (templates) + atalhos para Studio, Objectives, Discord Mobile, Push & Contas
│       ├── PulseStudioSheet.tsx        # Customizador Dots (Forma/Olhos/Óculos/Acessórios/Cor) + Mascotes + slider Autonomia 0–4 + idioma livre
│       ├── ObjectivesSheet.tsx         # Aprovar objetivos inferidos, criar novo objetivo em 10s, pausar/arquivar
│       ├── DiscordMobileSheet.tsx      # Ligar/pausar bot Discord, teste, rotas Multi-Pulse, Quiet Hours & modo de Push (Relay / Direct Stream / UnifiedPush)
│       └── AccountSwitcherSheet.tsx    # Multi-servidor / multi-perfil com status online/offline, contagem de pendências, adicionar conta e remover com wipe
└── tests/
    ├── __mocks__/                      # Mocks Jest determinísticos
    ├── withOrinAndroidRelease.test.ts  # Testa transformação Gradle (ABI splits + signingConfigs.release fail-closed)
    ├── qrParser.test.ts                # QR pair/invite, URL normalization, bloqueio de schemes maliciosos
    ├── secureStorageAndIsolation.test.ts # Isolamento MMKV por server_id::user_id, zero secrets em MMKV, wipe on remove
    ├── orinMobileClient.test.ts        # Single-flight refresh, Bearer SSE, `message` em /messages, compatibility (`server_id_hash`) & SHA-256 updater
    ├── wakeAndPushHandler.test.ts      # Zero-Knowledge Wake por `account.server_id_hash`, dismiss silencioso, ações approve/snooze/reject/reply (`conversation/ensure`)
    ├── liveVoiceSocket.test.ts         # Handshake ws.live_voice, `barge_in` com `epoch`, `audio.clear`, `tts.chunk`, `stt.transcript`
    ├── pulseAvatarPaths.test.ts        # Paridade dos 12 formatos Dots + 4 mascotes + 9 estados
    ├── screens.test.tsx                # Onboarding, PulseChat (Dot), PulseFeed (swipes/decisões), VoiceStage, PulseHub/Studio/Switcher
    └── i18n-guard.test.ts              # 100% paridade EN <-> PT-BR, zero placeholders divergentes, zero emojis
```

---

## 4. Divisão de Workstreams com Fronteiras Disjuntas (`WS6.1` → `WS6.6`)

### `WS6.1` — Backend Bridge (`server_id_hash`, Convite Mágico Nativo Atômico) & `merge_release_manifest.py`
- **Arquivos exclusivos:**
  - `src/agentos/mobile_push/dispatcher.py` — extrair helper compartilhado `resolve_instance_server_id_hash(instance_id: str | None = None) -> str` (usado por `MobilePushDispatcher` e por `mobile_push_routes.py`).
  - `src/agentos/api/mobile_push_routes.py` — expor `server_id_hash` em `GET /v1/mobile/compatibility` e `POST /v1/mobile/push/register` (`B1`).
  - `src/agentos/accounts/devices.py` — adicionar `issue_for_user_in_connection(connection, user, ...)` e wrapper `issue_for_user(user, ...)` (`B5`, `M1`).
  - `src/agentos/accounts/invites.py` — adicionar hook opcional `on_user_created` em `InviteStore.accept(...)` dentro da mesma transação `with self._engine.begin() as connection:` (`B5`).
  - `src/agentos/api/invite_routes.py` — estender `AcceptInviteRequest` com `@model_validator` (`B5`), checagem de ausência de headers browser (`origin`, `cookie`, `sec-fetch-site`, `sec-fetch-mode`) (`M1`), guarda `bundle.devices is not None`, escopos travados em `DEFAULT_DEVICE_SCOPES`, e retorno `{**issued.public(), "user": user.public(), "capabilities": services.capabilities.as_dict()}` sem `Set-Cookie`.
  - `scripts/merge_release_manifest.py` — suporte opcional `--android <android.json>` (`platforms["android-apk"]` com `arm64-v8a` e `universal`) 100% retrocompatível (`M5`).
  - Testes: `tests/unit/accounts/test_magic_invites_and_scopes.py` (nativo atômico em store + rollback em erro + `allow_admin=False` + `user.active` guard), **`tests/integration/api/test_native_invite_accept.py` *(novo, `R2-M2`)*** (HTTP completo: `AcceptInviteRequest` 422 antes de tocar o DB, `Origin: ""`/`Cookie`/`Sec-Fetch-Site`/`Sec-Fetch-Mode` 403, ausência de `Set-Cookie`, resposta `{device, access_token, refresh_token, token_type, access_expires_at, refresh_expires_at, user, capabilities}`, trava `DEFAULT_DEVICE_SCOPES` em convite `role="admin"`, guarda `bundle.devices is None`, e acesso autenticado imediato a `GET /v1/pulses`), `tests/integration/api/test_mobile_push_and_stream.py` (`server_id_hash` em `/compatibility` e `/push/register`, inclusive com `dispatcher` customizado), `tests/unit/scripts/test_merge_release_manifest.py` (com e sem `--android`).
- **Gate:** `alembic heads` (`0083`), `scripts/check_ruff_baseline.py`, pytest dos arquivos acima + `test_profile_isolation.py`.

### `WS6.2` — Desktop Pulse Chat Estética Dot (`frontend/`)
- **Arquivos exclusivos:**
  - `frontend/src/features/conversations/pulseChatDate.ts` *(novo)* — helper puro para agrupar mensagens por intervalo de tempo e formatar separadores (`Yesterday 9:18 PM` / `Ontem 9:18 PM`) usando `ui_locale`.
  - `frontend/src/features/conversations/pulseChat.css` *(novo)* — estilos Liquid Glass acolhedores sob `.chat--pulse-friendly` (100% tokens CSS, zero hex cru, zero Tailwind colors, zero `@media (prefers-color-scheme: ...)`).
  - `frontend/src/features/conversations/ChatMessageRow.tsx` — aceitar `isPulseMode?: boolean` e `pulseAvatar?: ...`, renderizar `<PulseAvatar size={28} />` dentro de `data-testid="assistant-turn-mascot"` quando `isPulseMode`, ocultar ruído técnico em Standard Mode, e localizar exclusivamente as 4 strings de status/cópia (`:243-244` `Na fila…` / `Na fila: o agente ainda espera a resposta da pergunta acima` / `Pensando…`, `:291,296` `Copiar resposta` / `Copiado`) via `useI18n()` — mantendo `:269` (`Execução agendada`) e `:313` (`Usar solicitação novamente`) intactas para não quebrar `ChatMessageRow.scheduled.test.tsx:62` nem `ChatPage.test.tsx:314` (`R2-M3`).
  - `frontend/src/features/conversations/ChatPage.tsx` — desestruturar `resolvedExperienceMode` de `useUserPreferences()` (`m1`), resolver timestamps de `turnById.get(item.turn_id)?.created_at` para `user` e `assistant` (`M3`), aplicar `.chat--pulse-friendly` e separadores `.pulse-chat__timestamp` em `isPulseConversation`, passar `pulseAvatar` + placeholder `t('pulse.chat.inputPlaceholder', { name: pulseDisplayName })`, e em `isPulseConversation && resolvedExperienceMode !== 'developer'` ocultar `effortControl`, `quotaControl` e `sessionContext` do `Composer`.
  - `frontend/src/features/conversations/Composer.tsx` — aceitar `pulseFriendly?: boolean` para cápsula limpa estilo Dot preservando todos os `data-testid`s.
  - `frontend/src/features/conversations/header/ChatHeaderCenterPill.tsx` & `ChatHeaderRight.tsx` — polimento acolhedor em modo Pulse preservando 100% dos `data-testid`s.
  - `frontend/src/i18n/locales/{en,pt-BR}/pulse.json` e `common.json` — chaves novas com paridade 100%.
  - `frontend/tests/unit/design-guard.allowlist.json` — atualizar exatamente se alguma das 3 classes `arbitrary-text-px` em `ChatMessageRow.tsx` for alterada (`M4`).
  - Testes atualizados/criados (`B3`): `frontend/tests/unit/ChatPage.test.tsx` (linhas 964 e 1009 atualizadas para o catálogo padrão `'en'`), `frontend/src/features/conversations/__tests__/ChatPageAskUserBehindQueuedTurn.test.tsx` (linha 260 atualizada para `'en'`), e novo `frontend/src/features/conversations/__tests__/PulseChatDotPolish.test.tsx` (cobrindo `en` + `pt-BR`, separadores `user` e `assistant`, `<PulseAvatar />`, placeholder `Message <Name>`, ocultação de controles técnicos em Standard vs Developer/Code).
- **Gate:** `cd frontend && npm run typecheck && npm run lint && npm run build && npx vitest run` (incluindo `design-guard.test.ts` e `i18n-guard.test.ts`).

### `WS6.3` — Fundação do App Mobile Android (`mobile/` Config, Plugin Gradle, Core, Storage, API, Push & Voice)
- **Arquivos exclusivos (`mobile/` + `.gitignore`):**
  - `.gitignore`: adicionar `mobile/node_modules/`, `mobile/android/`, `mobile/.expo/`, `mobile/dist/`.
  - Manifestos & config Expo SDK 52: `mobile/package.json`, `mobile/package-lock.json`, `mobile/app.json`, `mobile/tsconfig.json`, `mobile/babel.config.js`, `mobile/metro.config.js`, `mobile/eslint.config.cjs`, `mobile/jest.config.cjs`, `mobile/jest.setup.ts`, `mobile/index.js`, `mobile/plugins/withOrinAndroidRelease.js` (`B4`, `M6`).
  - `mobile/src/theme/*`, `mobile/src/i18n/*`, `mobile/src/storage/*`, `mobile/src/api/*`, `mobile/src/push/*`, `mobile/src/state/AccountsContext.tsx`.
  - Testes: `mobile/tests/__mocks__/*`, `withOrinAndroidRelease.test.ts`, `qrParser.test.ts`, `secureStorageAndIsolation.test.ts`, `orinMobileClient.test.ts`, `wakeAndPushHandler.test.ts`, `liveVoiceSocket.test.ts`, `i18n-guard.test.ts`.
- **Gate:** `cd mobile && npm ci && npm run typecheck && npm run lint && npm test`.

### `WS6.4` — Telas & Componentes Nativos Liquid Glass + Skia (`mobile/src/components/` & `mobile/src/screens/`)
- **Arquivos exclusivos (`mobile/`):**
  - `mobile/src/components/{LiquidGlassCard,pulseAvatarPaths,PulseAvatarSkia,LinkedContextCard,FloatingBottomDock,UpdateBannerCard}.tsx/.ts`.
  - `mobile/src/screens/{OnboardingConnectScreen,PulseChatScreen,PulseFeedScreen,VoiceStageScreen,PulseHubScreen,PulseStudioSheet,ObjectivesSheet,DiscordMobileSheet,AccountSwitcherSheet}.tsx`.
  - `mobile/src/App.tsx`.
  - Testes: `mobile/tests/pulseAvatarPaths.test.ts`, `mobile/tests/screens.test.tsx`.
- **Gate:** `cd mobile && npm run typecheck && npm run lint && npm test` (com `i18n-guard.test.ts` 100% verde).

### `WS6.5` — Documentação Bilíngue (`README.md` EN + `README.pt-BR.md` + Guias & Notas `1.0.0`)
- **Arquivos exclusivos:**
  - `README.md` — reescrito nativamente em **Inglês (`en`)** para Orin `1.0.0` (hero limpo com switcher `English | Português (BR)`, foco Zero-Config para não-técnicos, Pulse + Orin Chat + Orin Code, Liquid Glass UI, instalação Windows / Linux VPS 1-comando / Android `.apk`, Shared AI Pool + Convites Mágicos, Discord 2.0, arquitetura de segurança e desenvolvimento).
  - `README.pt-BR.md` *(novo)* — tradução espelhada completa em Português (`pt-BR`) com link de volta para `README.md`.
  - `docs/SERVER.md` & `docs/LAUNCHER.md` — atualizados para `1.0.0` em inglês nativo refletindo `orin serve` unificado, `orin server init|status|doctor|backup`, `orin invite`, `orin token`, `ProfileSandboxManager`, *Shared AI Pool* e links para `docs/orin-1.0/`.
  - `docs/releases/1.0.0.md` *(novo)* — notas oficiais da release `v1.0.0` (exigidas por `release.yml`).

### `WS6.6` — Alinhamento de Versão `1.0.0` (incluindo `uv.lock`), CI/CD Android APK & Validação Final
- **Arquivos exclusivos:**
  - Alinhamento de versão para `1.0.0` em todos os manifestos & lockfiles (`B2`, `m4`):
    - `pyproject.toml` (`version = "1.0.0"`)
    - `uv.lock` (atualizado com `uv lock` e verificado com `uv sync --frozen --all-groups`)
    - `src/agentos/version.py` (`__version__ = "1.0.0"`)
    - `frontend/package.json` & `frontend/package-lock.json` (`"version": "1.0.0"`)
    - `desktop/package.json` & `desktop/package-lock.json` (`"version": "1.0.0"`)
    - Verificação de alinhamento com `mobile/package.json`, `mobile/package-lock.json` e `mobile/app.json` (`expo.version == "1.0.0"`).
  - `.github/workflows/ci.yml`:
    - Atualizar `"Verify version alignment across manifests"` para validar `desktop/package.json`, `pyproject.toml`, `uv.lock` (parseado via `tomllib` encontrando `p["name"] == "agentos"`, nunca regex — `R2-m2`), `src/agentos/version.py`, `frontend/package.json`, `mobile/package.json` e `mobile/app.json` (`expo.version`) (`m4`).
    - Adicionar job `mobile` (`ubuntu-latest`, Node 22): `npm --prefix mobile ci && npm --prefix mobile run typecheck && npm --prefix mobile run lint && npm --prefix mobile test`.
  - `.github/workflows/release.yml` (`M5`, `B4`, `R2-B1`, `R2-M4`, `m4`, `R2-m2`):
    - 100% das `uses:` pinadas por SHA de 40 caracteres (reaproveitando os SHAs verificados de `checkout`, `setup-uv`, `setup-python`, `setup-node`, `upload-artifact`, `download-artifact`); zero ocorrência do literal `SKIP_TESTS=1`.
    - `resolve-version` valida igualdade SemVer em `desktop/package.json`, `pyproject.toml`, `uv.lock` (via `tomllib`), `src/agentos/version.py`, `frontend/package.json`, `mobile/package.json`, `mobile/app.json` (`expo.version`) e existência de `docs/releases/${version}.md`.
    - Novo job `build-android` (`ubuntu-latest`, `needs: [resolve-version, ci-gate]`, `environment: release`, `permissions: { contents: read }`):
      - Usa `$JAVA_HOME_17_X64` e `$ANDROID_HOME` pré-instalados no runner;
      - Executa `npm --prefix mobile ci`, `typecheck`, `lint`, `test`;
      - Valida fail-closed todos os 4 secrets obrigatórios (`ORIN_ANDROID_KEYSTORE_BASE64`, `ORIN_ANDROID_KEYSTORE_PASSWORD`, `ORIN_ANDROID_KEY_ALIAS`, `ORIN_ANDROID_KEY_PASSWORD`), decodifica o keystore para `ORIN_ANDROID_KEYSTORE_PATH="$RUNNER_TEMP/orin-release.keystore"` e exporta todas as 4 env vars para o Gradle (`R2-M4`);
      - Roda `npm --prefix mobile run prebuild:android` e `./gradlew assembleRelease` em `mobile/android`;
      - Copia `app-arm64-v8a-release.apk` -> `dist/orin-pulse-v${version}-arm64-v8a.apk` e `app-universal-release.apk` -> `dist/orin-pulse-v${version}-universal.apk`;
      - Resolve `APKSIGNER="$(ls -1d "$ANDROID_HOME"/build-tools/*/apksigner | sort -V | tail -n1)"` (fail-closed se vazio) e executa `"$APKSIGNER" verify --verbose` (validando assinaturas V2/V3/V4) em ambos os APKs (`R2-M4`);
      - Gera `dist/android-release.json` com URLs e SHA-256 de ambos os APKs (`arm64-v8a` e `universal`);
      - Step `if: always()` remove `$RUNNER_TEMP/orin-release.keystore`;
      - Faz upload do artifact `android-release`.
    - Job `publish` (`needs: [resolve-version, ci-gate, build-windows, build-linux, build-android]`) preservando estritamente a ordem de `release.yml:259-335` (`R2-B1`):
      1. Baixa `android-release` para `dist/android` (contendo `dist/android/android-release.json` e os 2 `.apk`);
      2. No step `"Merge the release manifest"`, enriquece `dist/android/android-release.json` com `apk_sig_url = apk_url + ".sig"` para `arm64-v8a` e `universal` gravando `dist/android-release-final.json`, e executa `scripts/merge_release_manifest.py dist/windows-release-final.json dist/linux-release-final.json "$RELEASE_URL" --android dist/android-release-final.json > dist/release.json`;
      3. No step único `"Sign and verify release artifacts with Ed25519"`, executa `uv run --with cryptography python scripts/sign_release.py` com `--manifest dist/release.json` e todos os `--archive` (Windows `.zip`, Linux `.tar.gz`, `dist/android/orin-pulse-v${version}-arm64-v8a.apk` e `dist/android/orin-pulse-v${version}-universal.apk`, gerando ambos os `.apk.sig`), seguido de `--verify` com todos os 4 `--archive`;
      4. No step `"Verify the merged manifest"`, verifica SHA-256 de Windows `.zip`, Linux `.tar.gz` **e** ambos os `.apk` (conferindo também a existência dos respectivos `.apk.sig`);
      5. Publica ambos os `.apk` e `.apk.sig` no `gh release create`.
  - `tests/unit/installation/test_versions.py`: estender `test_release_version_is_aligned_across_runtime_and_desktop_metadata` para validar `uv.lock` (via `tomllib`), `mobile/package.json`, `mobile/package-lock.json` (`version` e `packages[""]["version"]` — `R2-m2`) e `mobile/app.json` (`expo.version`), e adicionar `test_mobile_dependencies_are_pinned`.
  - `tests/unit/scripts/test_release_workflow_hardening.py`: estender para validar `build-android` (`needs` inclui `ci-gate`, `environment: release`, validação dos 4 secrets, `apksigner`, cleanup `if: always()`, SHA-40 em todas as `uses:`, publicação de `.apk` e `.apk.sig` no `publish` após `merge_release_manifest.py`) e job `mobile` + check `uv.lock`/`mobile/app.json` no `ci.yml`.
  - `docs/orin-1.0/06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md`: registrar conclusão da Onda 6 após aprovação formal do Red Team.

---

## 5. Estratégia de Execução Paralela & Gates Obrigatórios

```text
Fase A (paralelo, fronteiras 100% disjuntas):
  ├── WS6.1 (Backend: server_id_hash + Invite Mobile Atômico + merge_release_manifest)
  ├── WS6.2 (Frontend Desktop Pulse Chat estética Dot + atualização dos 3 testes B3)
  ├── WS6.3 (Mobile Core: SDK 52, plugin Gradle B4, storage, API, push, voice, i18n, mocks Jest)
  └── WS6.5 (README.md EN + README.pt-BR.md + docs/SERVER.md + docs/LAUNCHER.md + docs/releases/1.0.0.md)

Fase B (após WS6.3):
  └── WS6.4 (Mobile UI: PulseAvatarSkia + LiquidGlassCard + 9 telas nativas + testes de tela)

Fase C (após Fase A + Fase B):
  └── WS6.6 (Bump 1.0.0 + uv.lock + ci.yml + release.yml + testes de versão/hardening)

Fase D (Gates integrais + Loop Red Team até VEREDICT: APPROVED):
  1. alembic heads -> 0083_discord_multi_pulse_and_mobile_push (head)
  2. scripts/check_ruff_baseline.py -> OK
  3. Backend pytest (`test_magic_invites_and_scopes`, `test_native_invite_accept`, `test_mobile_push_and_stream`, `test_profile_isolation`, `test_packaging_hidden_imports`, `test_versions`, `test_release_workflow_hardening`, `test_merge_release_manifest`)
  4. Frontend: npm run typecheck && npm run lint && npm run build && npx vitest run
  5. Desktop Electron: node --check desktop/electron/main.cjs && cd desktop && npm test
  6. Mobile: cd mobile && npm run typecheck && npm run lint && npm test
  7. Auditoria Red Team crítica (gemini-4-neon-high) em loop até VEREDICT: APPROVED
```

---

## 6. Critérios de Pronto (Definition of Done)

- Nenhum erro de tipo, lint ou teste nas 4 superfícies (**Backend Python**, **Frontend Web**, **Desktop Electron**, **Mobile Android `mobile/`**).
- `PulseChatScreen` (Mobile) e `ChatPage` em modo Pulse (Desktop) entregam visual clean, minimalista e acolhedor fiel à referência do Dot, preservando integralmente `Orin Code` e `Orin Chat`.
- Pareamento QR (`orin://pair`) e Convite Mágico Nativo Atômico (`orin://invite`) funcionais ponta a ponta com isolamento multi-servidor/multi-perfil em Keystore + MMKV namespaced e Push Zero-Knowledge Dual-Mode roteado por `server_id_hash` fornecido pelo servidor.
- Expo Config Plugin `withOrinAndroidRelease.js` gera `arm64-v8a` + `universal` com assinatura fail-closed verificada por `apksigner`.
- Versão `1.0.0` alinhada em todos os manifestos/lockfiles (`pyproject.toml`, `uv.lock`, `version.py`, `frontend`, `desktop`, `mobile`), `README.md` raiz em inglês nativo + `README.pt-BR.md`, `docs/releases/1.0.0.md` pronto, e `.github/workflows/release.yml` 100% pinado por SHA-40 gerando Windows + Linux + Android `.apk`.
