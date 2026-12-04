# Plano Tático — Onda 4 (Fase 4): Workspace Web/Desktop do Pulse (`/pulse`), Presença Viva na Navegação, Transição Fluida `[ Voice | Chat ]` e Remoção do `FriendSoulDrawer`

**Versão alvo:** Orin `1.0.0` (sobre base `v0.14.2` + Ondas 1, 2 e 3 concluídas e aprovadas)
**Status:** Aprovado pelo Red Team (`VEREDICT: APPROVED` — revisão v2)
**Fontes canônicas:**
- [`docs/orin-1.0/01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md`](../01-PULSE-PRODUTO-E-MOTOR-PROATIVO.md)
- [`docs/orin-1.0/03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md`](../03-DESIGN-SYSTEM-LIQUID-GLASS-E-REDESIGN-WEB.md)
- [`docs/orin-1.0/06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md`](../06-PLANO-DE-EXECUCAO-E-MIGRACAO-1.0.md)
- [`docs/orin-1.0/07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md`](../07-I18N-ZERO-CONFIG-E-UX-NAO-TECNICO.md)

---

## 1. Diagnóstico Real do Código Atual (Pós-Onda 3)

A auditoria direta do código-fonte identificou os pontos exatos onde a Onda 4 se ancora e as lacunas reais que precisam ser fechadas sem regressões:

### 1.1 Backend (`/v1/pulses/*`, SSE `/v1/events/global` e `live_voice`)
1. **14 rotas REST já ativas** em `src/agentos/api/pulse_routes.py:218-988` (Alembic head único linear: `0082_pulse_core_and_friend_migration`).
   - **Paths e contratos reais confirmados:**
     - `POST /v1/pulses/{pulse_id}/conversation/ensure` (`:917-958`) — retorna `{ ...conv_dict, "conversation": conv, "pulse": <PulseSerialized> }` com `mode="pulse"`.
     - `POST /v1/pulses/{pulse_id}/reflect-now` (`:964-988`) — body opcional `{"deep": bool}`.
     - `POST /v1/pulses/initiatives/{initiative_id}/decision` (`:555-702`) — retorna `initiative` com campo **`orchestrated_conversation_id`** (não `linked_conversation_id`), `worktree_branch`, `agents_involved`, `why_now`, `summary_markdown`, `scores`, `composite_score`, `tokens_spent`, `tainted`, `actions_schema`.
     - **`VALID_FEEDBACK_SIGNALS` (`src/agentos/pulse/models.py:36-44`):** estritamente `("approve", "helpful", "not_relevant", "too_frequent", "snooze", "reject", "cancel", "conversational")`. Qualquer outro valor (ex.: `'not_helpful'`) falha com HTTP `422`.
     - **7 traços canônicos (`src/agentos/pulse/persona.py:16-34`):** estritamente **`warmth` (`0.30..0.95`), `humor` (`0.10..0.90`), `sarcasm` (`0.00..0.75`), `formality` (`0.05..0.85`), `verbosity` (`0.15..0.80`), `candor` (`0.50..0.95`), `energy` (`0.20..0.90`)**.
     - `GET /v1/pulses/{pulse_id}` (`:708-774`) — retorna `pulse`, `mascot`, `soul_sync`, `budget`, `objectives` (apenas `status="active"`) e `audit_events` (quando `include_audit=true`, filtrado em `pulse.cycle.skipped`).
     - `GET /v1/pulses/objectives` (`:401-428`) — retorna objetivos de todos os status (`suggested`, `active`, `paused`, `completed`, `archived`).
     - `PATCH /v1/pulses/objectives/{objective_id}` (`:489-549`) — suporta `confirm: true` (promove `suggested -> active`), `status`, `priority`, `autonomy_override`, `target_date`.
2. **Lacunas backend reais para paridade total do `PulseStudioDrawer` (sem nova migração Alembic):**
   - **Edição/leitura de `SOUL.md` via HTTP**: hoje não existem `GET /v1/pulses/{pulse_id}/soul` nem `PUT /v1/pulses/{pulse_id}/soul` (`POST /v1/pulses/{pulse_id}/soul/sync` lê apenas edições feitas diretamente no disco local, inutilizável em modo VPS/Web).
   - **Bugs de borda em `src/agentos/pulse/soul_sync.py`** a corrigir junto:
     - `write_soul(updated)` (`:275-281`) regenera o Markdown completo via `render_soul_markdown`, destruindo parágrafos/seções customizadas escritas pelo usuário no `SOUL.md`. Ao aplicar clamp de `candor >= 0.50` em `PUT /soul`, devemos fazer **patch cirúrgico apenas na linha `candor:` do frontmatter**, preservando integralmente o restante do Markdown livre do usuário!
     - `sync_from_disk_if_modified` (`:300-301`) tem short-circuit por `disk_sha == instance.soul_sha256` (no `PUT /soul`, inspecionamos `parse_soul_markdown(content)` antes de depender do short-circuit) e na linha `:322` trata `style_notes == []` como falsy (`list(parsed.get("style_notes") or instance.style_notes)`), impedindo o usuário de remover todas as `style_notes` pelo editor `SOUL.md`. Corrigir para respeitar explicitamente `style_notes: []` quando o Markdown foi editado sem bullets na seção de notas.
     - **Invariante de segurança preservado:** `autonomy_level` no frontmatter do `SOUL.md` continua ignorado em `sync_from_disk_if_modified` (`:362-378`), impedindo bypass do escopo `pulse.autonomy.elevate` via `PUT /soul`.
   - **Memórias afetivas no namespace `/v1/pulses`**: `GET /v1/friend/memories` e `DELETE /v1/friend/memories/{memory_id}` (`src/agentos/api/friend_routes.py:311-330,416-439`) ainda estão apenas sob `/v1/friend/*` (deprecated). Exporemos `GET /v1/pulses/{pulse_id}/memories` e `DELETE /v1/pulses/{pulse_id}/memories/{memory_id}` (`OWNED`, isolados por `principal.user_id` e validando posse de `pulse_id`).
3. **SSE `/v1/events/global`** (`src/agentos/api/global_events.py:263-307`, `gateway.py:3967-4114`):
   - Já emite os 6 eventos `pulse.*`: `pulse.status.changed`, `pulse.initiative.created`, `pulse.initiative.updated`, `pulse.initiative.resolved`, `pulse.objective.suggested`, `pulse.objective.updated`.
   - Exclui `pulse.cycle.skipped` (apenas auditoria via `GET /v1/pulses/{pulse_id}?include_audit=true`).

### 1.2 Frontend Atual (Pontos Críticos de Integração)
1. **`frontend/src/api/conversations.ts:31,51,113` & `ChatPage.tsx:290-295`**:
   - `ConversationMode` é `'friend' | 'chat' | 'code'` e o parser em `conversations.ts:113` só aceita `'friend' | 'code' | 'chat'`, derrubando `'pulse'` para `fallbackMode` (`'chat'`).
   - `ChatPage.tsx:290-295`, `sessionStore.ts:52,256-258`, `PinnedSessionTabs.tsx:20,40`, `SessionContextMenu.tsx:86,130` e `useChatVoiceAndScene.ts:52,96` também checam apenas `mode === 'friend'`.
2. **`frontend/src/api/pulses.ts:86-95,300-330`**:
   - Já envia `?include_audit=true` em `getPulse()`, mas descarta `data.audit_events` e `data.soul_sync`, além de ainda não expor os endpoints de criação, exclusão, feed, decisão, listagem/edição de objetivos, ensure conversation, reflect-now, soul e memories.
3. **`frontend/src/features/realtime/globalEventsClient.ts:34-40` & `OrinActivityCenter.tsx:950-986`**:
   - `GLOBAL_EVENT_TYPES` ainda não escuta os 6 eventos `pulse.*`. Reaproveitar a conexão `EventSource` única de `OrinActivityCenter` emitindo `CustomEvent('orin:pulse-updated')` evita abrir conexões duplicadas.
   - `WorkspaceShell.tsx:149-188` **já renderiza `<OrinActivityCenter />` permanentemente** à direita de `effectiveHeaderRight` (e renderiza `topbar-voice-button` se `slots.hideVoiceButton` não for `true`). Portanto `PulseWorkspacePage` NÃO deve montar um segundo `<OrinActivityCenter />` e deve registrar `hideVoiceButton: true`.
4. **Consumidores legados de `ensureFriendConversation` / `sidebar-orin-friend-button`**:
   - `WorkspaceNavigation.tsx:628-650`, `WorkspaceShell.tsx:161-164`, `Home.tsx:388-393`, `ProjectPage.tsx:4,231-236`, `ProjectsGalleryPage.tsx:4,128-133`, `GlobalWakeWordListener.tsx:89-133,307`.
5. **Idioma de Voz Hardcoded em PT-BR (Violação do Eixo 2)**:
   - `LiveVoiceStage.tsx:377` envia `voiceInstructions: "Você é ${companionName}. Fale SEMPRE estritamente em português do Brasil (pt-BR) nativo..."`.
   - `GlobalWakeWordListener.tsx:307` passa `'pt-BR'` fixo para `new BrowserRecognition(..., 'pt-BR')`.
6. **Rascunho (`location.state.prefill`) já existente em `ChatPage.tsx:561-571`**:
   - `ChatPage.tsx:561-571` já lê `location.state?.prefill` e passa `skipRestore: typeof prefill === 'string' && prefill.length > 0` para `useComposerDraft`. "Talk about this" deve reutilizar `location.state.prefill` (zero conflito com `localStorage` e zero mudança no `Composer.tsx`).
7. **Shadowing de `--pulse-audio-level` em `PulseAvatar.tsx:52`**:
   - `PulseAvatar.tsx:21,38,52` aplica `['--pulse-audio-level']: String(clampedAudio)` inline (`"0"`), o que faria shadowing se um wrapper tentasse animar `--pulse-audio-level`. Em `WS4.4`, o anel/halo reativo em `.live-stage__orb` usará a variável dedicada `--live-audio-level` em `live.css`, sem shadowing e sem 60fps React re-renders.
8. **Clearance Electron Frameless em `ThemeContext.test.tsx:147-150`**:
   - `ThemeContext.test.tsx:147-150` verifica `html[data-desktop="true"] .friend-drawer__header` em `live.css`. Ao remover `.friend-drawer*` de `live.css` em `WS4.5`, o novo `pulseStudio.css` (`WS4.3`) definirá `html[data-desktop="true"] .pulse-studio__header` com `--orin-titlebar-right-inset` e `ThemeContext.test.tsx` será atualizado para validar `pulseStudio.css`.
9. **Escopo `authErrors.ts` (`INFO` da Onda 3) & `SessionGate.test.tsx:79`**:
   - `frontend/src/features/auth/authErrors.ts:3-28` mantém mensagens em PT-BR; ao internacionalizá-lo em `WS4.1` com default `'en'`, `frontend/tests/unit/SessionGate.test.tsx:79` (que afirma `'Tente de novo em 10 min.'`) precisa ser atualizado junto em `WS4.1` (cobrindo `'en'` e `'pt-BR'`).
10. **Fronteira de código intocado:** `FriendDeliveryCard.tsx`, `FriendDeliverySettingsBlock.tsx`, `OrchestrationSection.tsx` (`group: 'friend'`) e `LiveOrb.tsx` (importado por `CanvasPause.test.tsx`) permanecem intactos.

---

## 2. Decisões Arquiteturais Travadas (`W4-D1` → `W4-D10`)

- **`W4-D1` (Zero Nova Migração Alembic):** Head linear permanece `0082_pulse_core_and_friend_migration`. Preferências leves extras de personalização visual/timbre de voz por Pulse ficam no JSON `mascot_config` já existente em `pulse_instances`.
- **`W4-D2` (4 Rotas Cirúrgicas de Paridade no Backend + Fix Seguro de `PulseSoulSync`):**
  1. `GET /v1/pulses/{pulse_id}/soul` (`OWNED`, `pulse.read`) — garante `SOUL.md` via `PulseSoulSync.read_or_initialize_soul(instance)` e retorna `{ pulse_id, path, sha256, content }`.
  2. `PUT /v1/pulses/{pulse_id}/soul` (`OWNED`, `pulse.interact`, `mutable=True`) — valida `content` (`str`, `1..32000` chars, sem `\x00`), faz parse prévio via `parse_soul_markdown(content)` para detectar `candor < 0.50`, aplica **patch cirúrgico apenas na linha `candor:` do frontmatter** se violar o piso (preservando integralmente parágrafos/seções livres do usuário!), grava atomicamente via `PulseSoulSync.write_raw_soul(instance, safe_content)`, sincroniza os campos estruturados (forçando atualização mesmo se `soul_sha256` anterior coincidisse e aceitando `style_notes = []` explícito; mantendo `autonomy_level` no frontmatter estritamente ignorado), e retorna `{ pulse, soul: { pulse_id, path, sha256, content, clamped } }`. Se `updated.is_primary`, propaga em best-effort para `FriendPersonaStore`.
  3. `GET /v1/pulses/{pulse_id}/memories` (`OWNED`, `pulse.read`) — valida posse do `pulse_id` via `PulseStore.get_pulse(principal.user_id, pulse_id)` (`404` cross-profile) e lista memórias afetivas do perfil (`_memory_store_for(services, principal.user_id).list_friend_memories(limit=limit)`), retornando `{ pulse_id, items, memories }`.
  4. `DELETE /v1/pulses/{pulse_id}/memories/{memory_id}` (`OWNED`, `pulse.interact`, `mutable=True`) — valida posse do `pulse_id` e esquece `memory_id` no `memory_store` do `principal.user_id` (`forget()` com `scope_types=("user", "friend")` e `user_id=principal.user_id`, mantendo paridade com `friend_routes.py:430`; `404` se inexistente ou de outro perfil), retornando `{ pulse_id, memory_id, deleted: true }`.
- **`W4-D3` (Conversas `mode === 'pulse'` equivalentes a `'friend'`):**
  - Atualizar `ConversationMode` em `frontend/src/api/conversations.ts:31,51` **e o parser em `conversations.ts:113`** para aceitar `'pulse' | 'friend' | 'chat' | 'code'`, exportando `isPulseOrFriendMode(mode)`.
  - Aplicar `isPulseOrFriendMode` em `ChatPage.tsx`, `useChatVoiceAndScene.ts`, `sessionStore.ts`, `PinnedSessionTabs.tsx`, `SessionContextMenu.tsx` e `WorkspaceNavigation.tsx`.
- **`W4-D4` (Conexão SSE Única + `PulseLiveProvider` no `App.tsx` + `<LayoutGroup>` Único no `WorkspaceShell`):**
  - Expandir `GLOBAL_EVENT_TYPES` em `frontend/src/features/realtime/globalEventsClient.ts` com os 6 eventos `pulse.*`.
  - Em `OrinActivityCenter.tsx`, ao receber qualquer evento `pulse.*`, disparar `window.dispatchEvent(new CustomEvent('orin:pulse-updated', { detail: event }))` (além de atualizar o activity center).
  - Montar `<PulseLiveProvider client={client}>` em **`frontend/src/app/App.tsx`** (dentro de `<UserPreferencesProvider>`, acima de `AppRoutes` e `GlobalWakeWordListener`), cobrindo `WorkspaceShell`, `/pulse`, `ChatPage`, `GlobalWakeWordListener` e `/settings/pulse-voice` (`PulseVoiceHub.tsx` passa a chamar `upsertPulseLocal(updated)` e oferecer atalho direto para `/pulse`).
  - Montar um **único** `<LayoutGroup id="orin-pulse-avatar">` em **`frontend/src/app/WorkspaceShell.tsx`** (sem criar segundo `LayoutGroup` com `id` diferente em `ChatPage`), permitindo animação compartilhada fluida entre `/pulse` (`PulseHeroBanner`), `ChatHeaderCenterPill` (no portal do header) e `LiveVoiceStage`.
- **`W4-D5` (Presença Viva `Pulse` na `WorkspaceNavigation` + Rotas + Helper `openPulseConversation`):**
  - Substituir o botão `Orin Friend` na `.project-navigation__primary-nav` por `<NavLink to="/pulse" data-testid="sidebar-pulse-link" className="project-navigation__hub-link project-navigation__hub-link--pulse">`, exibindo:
    - Mini `<PulseAvatar family={primary.mascot_family} preset={primary.mascot_preset} state={sidebarPulseState} size={22} decorative />` (com fallback seguro `family="orb" preset="aura" state="idle"` antes do carregamento).
    - Rótulo localizado `t('common.nav.pulse')` (`"Pulse"`).
    - Pílula numérica discreta `data-testid="sidebar-pulse-badge"` renderizada **somente quando `totalPendingCount > 0`**.
  - Em `routes.tsx` (dentro do layout pai único `WorkspaceShell`):
    - `/pulse` → `<PulseWorkspacePage />`
    - `/pulse/:pulseId` → `<PulseWorkspacePage />`
    - `/friend` → `<Navigate to="/pulse" replace />`
  - Helper compartilhado `frontend/src/features/pulse/pulseNavigation.ts` (`openPulseConversation(client, navigate, { pulseId?, liveVoice?, initialUtterance?, prefill? })`) usado por `WorkspaceShell.tsx`, `Home.tsx`, `ProjectPage.tsx`, `ProjectsGalleryPage.tsx`, `GlobalWakeWordListener.tsx` e `PulseWorkspacePage.tsx`: chama `ensurePulseConversation` (com fallback gracioso para `ensureFriendConversation` se `/v1/pulses` não estiver stubado em testes legados) e passa `state: { openLiveVoice, initialLiveUtterance, prefill }`.
- **`W4-D6` (Workspace `/pulse` — Arquitetura Limpa, Não-Técnica por Padrão, Poderosa no `Developer Mode`):**
  - Renderizado dentro do `WorkspaceShell` usando `useWorkspaceShellSlots`:
    - `hideVoiceButton: true` (obrigatório para evitar duplicação com `topbar-voice-button`).
    - `headerLeft`: título `Pulse` / nome do Pulse ativo.
    - `headerCenter`: pílula de status/autonomia (`Level N · <label>`).
    - `headerRight`: **apenas** `Talk / Voice` + `Customize` (**NÃO** monta outro `<OrinActivityCenter />` — reutiliza o único `<OrinActivityCenter />` já montado pelo `WorkspaceShell.tsx:184`).
  - Componentes em `frontend/src/features/pulse/`:
    1. **`PulseSelectorBar.tsx`:** pílulas Liquid Glass `[ ● Primary ] [ ● Extra... ] [ + New Pulse ]`, cada uma com mini `<PulseAvatar size={18} decorative />` e badge discreto quando `pending_initiatives_count > 0`.
    2. **`PulseHeroBanner.tsx`:** `<PulseAvatar size={88} layoutId={pulseAvatarLayoutId(activePulse.pulse_id)} ... />` sobre halo atmosférico `.orin-ambient-halo`, nome + `role_summary`, resumo contextual humano de 1 linha, quick actions (**Talk by Voice**, **Open Chat**, **Check in now** via `reflect-now`, **Pause / Resume** via `PATCH status`, **Customize**). Em `Developer Mode`, mostra linha discreta de orçamento diário (`tokens_used_today / daily_token_budget`) e escopo de projetos; em `Standard Mode`, mostra apenas ritmo humano.
    3. **`PulseInitiativeFeed.tsx` + `PulseInitiativeCard.tsx`:** filtros pílula (`Needs Attention`, `In Progress`, `Discoveries`, `Completed`, `All`), paginação `Load more` (`next_cursor`), estados vazios acolhedores, banner de atenção explícito quando `initiative.tainted === true`, exibição de `why_now`, `summary_markdown`, chips de `agents_involved`, badge de `worktree_branch` e ações diretas:
       - `Approve` / `Approve & Run` (`decision: 'approve', resolved_via: 'web'`, tratando `409 Conflict` e `403 pulse_taint_blocked`).
       - `Open in Orin Code` (quando `orchestrated_conversation_id` existe → chama `markDeveloperSignal()` e navega para `/projects/:projectId/chats/:id` ou `/chats/:id`).
       - `Talk about this` (abre a conversa do Pulse via `openPulseConversation` passando **`prefill`** em `location.state.prefill`, reaproveitando integralmente `ChatPage.tsx:561-571` com `skipRestore`!).
       - `Snooze` (`1h` / `4h` / `Tomorrow` → `decision: 'snooze', snooze_minutes`).
       - `Helpful` (`decision: 'feedback', signal_kind: 'helpful'`) e `Not helpful` (`decision: 'reject', signal_kind: 'not_relevant'`, estritamente dentro de `VALID_FEEDBACK_SIGNALS`).
    4. **`PulseObjectivesPanel.tsx`:** bloco destacado **Suggested goals** (`status === 'suggested'`) com botões 1-clique `Confirm` (`PATCH { confirm: true }`) e `Dismiss` (`PATCH { status: 'archived' }`); bloco **Active goals** (`status === 'active'`) com edição inline de prioridade (`critical | high | normal | low`), seletor de `autonomy_override` (`Inherit` ou `0..4`), botões `Complete` / `Pause` / `Resume` / `Archive`, e formulário inline `Add a goal` (`POST /v1/pulses/objectives`).
    5. **`CreatePulseModal.tsx`:** sheet `.orin-glass-sheet` com 2 modos (`From template` via `GET /v1/pulses/templates` + `Describe what you need` via `from_prompt`), seleção opcional de projetos escopados e idioma de resposta.
- **`W4-D7` (`PulseStudioDrawer.tsx` — Substituto Definitivo do `FriendSoulDrawer.tsx`):**
  - Drawer `.orin-glass-sheet` (`data-testid="pulse-studio-drawer"`) com regra **`html[data-desktop="true"] .pulse-studio__header`** usando `--orin-titlebar-right-inset` em `pulseStudio.css` (clearance dos botões de janela do Electron frameless).
  - **Paridade 100% com o antigo `FriendSoulDrawer` + poderes Multi-Pulse:**
    - Header com `<PulseAvatar size={40} />`, nome + badge `Primary` / `Specialist` + `bond_stage`, botão primário `Talk by Voice` (`data-testid="pulse-studio-voice-button"`) e botão fechar (`data-testid="close-pulse-studio-drawer"`, fecha em `Escape` restaurando foco).
    - **Aba 1 (`Identity`):** galeria visual de **5 Orbs** (`aura`, `prism`, `solar`, `nebula`, `monolith`) + **4 Mascotes** (`orin_glass`, `orin_soft_3d`, `spark_spirit`, `pixel_companion`) com preview ao vivo `<PulseAvatar size={84} />`, paleta de acento (`mascot_config.accent`), `display_name`, `user_nickname`, `role_summary`, `response_language` (`inherit` / `auto` / idioma livre), projetos escopados (em Extra Pulses), e botão `Delete Pulse` com confirmação inline apenas para Pulses Extras (`is_primary === false`).
    - **Aba 2 (`Personality & Rhythm`):** 5 presets de personalidade (`Balanced`, `Warm`, `Analytical`, `Direct`, `Playful`), **os 7 sliders canônicos do backend** (`warmth [0.30..0.95]`, `humor [0.10..0.90]`, `sarcasm [0.00..0.75]`, `formality [0.05..0.85]`, `verbosity [0.15..0.80]`, `candor [0.50..0.95]` com piso travado em `0.50`, `energy [0.20..0.90]`), lista editável de `style_notes`, seletor de autonomia (`0..4`), ritmo diário (`light` / `balanced` / `intensive` — ou orçamento customizado em `Developer Mode`), Quiet Hours (`enabled`, `start`, `end`) e atalho `Connect to Discord` (`/settings/channels-mobile#discord`).
    - **Aba 3 (`SOUL & Memories`):** visualizador/editor do `SOUL.md` via `GET/PUT /v1/pulses/{pulse_id}/soul` + botão `Sync from disk` (`POST /v1/pulses/{pulse_id}/soul/sync`) + aviso claro quando o servidor retornou `clamped: true` (piso `candor >= 0.50`); lista de memórias afetivas (`GET/DELETE /v1/pulses/{pulse_id}/memories`); e acordeão *Cycle Audit Log* (`getPulse(..., { includeAudit: true })` → `audit_events`) visível em `Developer Mode`.
- **`W4-D8` (Transição Fluida `[ Voice | Chat ]` com `<PulseAvatar />` Compartilhado, Halo `--live-audio-level` e Voz Multilíngue Livre):**
  - No `ChatHeaderCenterPill.tsx`, quando `isPulseConversation`, renderizar `<PulseAvatar family={pulseMascotFamily} preset={pulseMascotPreset} state={pulseAvatarState} size={22} layoutId={pulseAvatarLayoutId} decorative />` ao lado de `Pulse · <name>`.
  - No `LiveVoiceStage.tsx`:
    - Aceitar props opcionais retrocompatíveis: `mascotFamily?: PulseAvatarFamily`, `mascotPreset?: string`, `avatarLayoutId?: string`, `breadcrumbRoot?: string`, **`responseLanguage?: string | null`**.
    - Substituir o centro `<OrinMascot variant="soft3d" /> + <LiveOrb />` por `.live-stage__orb` (`data-testid="live-voice-orb"`) com `<PulseAvatar family={resolvedFamily} preset={resolvedPreset} state={mapVoicePhaseToPulseState(phase)} size={164} layoutId={avatarLayoutId} reducedMotion={isReducedMotion} testId="live-voice-pulse-avatar" />` + anel/halo dedicado `.live-stage__audio-halo` animado via CSS var **`--live-audio-level`** (atualizada no ref do wrapper dentro do `requestAnimationFrame` existente, zero shadowing com `--pulse-audio-level` de `PulseAvatar.tsx` e zero 60fps React re-renders).
    - **Voz Multilíngue Livre (Eixo 2):** remover o prompt hardcoded `"Fale SEMPRE estritamente em português do Brasil"` em `LiveVoiceStage.tsx:377`, gerando `voiceInstructions` em inglês neutro adaptado ao `responseLanguage` efetivo do Pulse (ou auto-match ao idioma falado pelo usuário quando `'auto'` / ausente). E em `GlobalWakeWordListener.tsx:307`, parametrizar o locale passado a `BrowserRecognition` a partir do idioma efetivo do usuário/Pulse (com fallback para `navigator.language || 'en-US'`, nunca `'pt-BR'` hardcoded).
    - Internacionalizar **100%** de `LiveVoiceStage.tsx` (JSX **e** strings utilitárias não-JSX nas linhas `:117, 120, 142, 422, 432, 446, 503, 507, 765`: `'Now'`, locale de formatação de hora, `'Speakers (Default)'`, `'Task in progress'`, `'You'`, `'No transcript yet'`), mantendo `stateLabel(phase, companionName, workingStatusText, userNickname, locale?)` com sanitização Red Team de `userNickname` (`<>{}` removidos, pontuação final deduplicada, limite `40` chars) e default `'en'` (com suporte total a `'pt-BR'`).
    - Breadcrumb migrado de `Friend` para `Pulse` (`breadcrumbRoot ?? t('common.nav.pulse')`).
    - Abertura/fechamento em `AnimatePresence` + `motion.div` Liquid Glass (respeitando `reduceMotion`).
- **`W4-D9` (Remoção Definitiva de `FriendSoulDrawer.tsx` & Fallback Seguro):**
  - Deletar `frontend/src/features/conversations/FriendSoulDrawer.tsx` e `frontend/src/features/conversations/__tests__/FriendSoulDrawerRef06.test.tsx`.
  - Em `ChatPage.tsx` + `useChatVoiceAndScene.ts`: carregar o Pulse ativo via `PulseLiveContext` / `listPulses(client)` (localizando pelo `primary_conversation_id === conversationId`, fallback `is_primary`, e fallback silencioso para `getFriendPersona` quando `/v1/pulses` não estiver stubado em testes legados como `ChatPageLongHistoryPerformance.test.tsx`).
  - Em `ChatHeaderOverflowMenu.tsx`: renomear botão para `data-testid="open-pulse-studio-button"` (eliminando nomenclatura `Friend` da UI do usuário).
  - Limpar apenas as regras exclusivas `.friend-drawer*` em `frontend/src/styles/live.css` durante `WS4.5` (após remover `FriendSoulDrawer.tsx`), atualizando `ThemeContext.test.tsx` para validar `html[data-desktop="true"] .pulse-studio__header` em `pulseStudio.css`.
- **`W4-D10` (Conformidade `i18n-guard` + `design-guard` + `authErrors.ts`):**
  - Adicionar `src/features/pulse` e `src/features/conversations/LiveVoiceStage.tsx` em `frontend/tests/unit/i18n-guard.test.ts` (0 literais JSX hardcoded, 100% paridade `en` ↔ `pt-BR`).
  - Internacionalizar `frontend/src/features/auth/authErrors.ts` com `translate(readStoredUiLocale() ?? DEFAULT_UI_LOCALE, ...)` e atualizar `frontend/tests/unit/SessionGate.test.tsx` em `WS4.1`.
  - Zero regressões em `frontend/tests/unit/design-guard.test.ts` (sem adicionar entradas novas no allowlist).

---

## 3. Contratos Detalhados de API & Eventos

### 3.1 Novas Rotas Backend (`src/agentos/api/pulse_routes.py`)

| Rota | Classificação (`test_profile_isolation.py`) | Escopo PAT (`session_security.py:153-170`) | Request | Response (`200`) |
|---|---|---|---|---|
| `GET /v1/pulses/{pulse_id}/soul` | `OWNED` | `pulse:read` (`action="pulse.read"`) | — | `{ "pulse_id": str, "path": str, "sha256": str, "content": str }` |
| `PUT /v1/pulses/{pulse_id}/soul` | `OWNED` | `pulse:interact` (`action="pulse.interact"`) | `{ "content": str (1..32000) }` | `{ "pulse": <PulseSerialized>, "soul": { "pulse_id": str, "path": str, "sha256": str, "content": str, "clamped": bool } }` |
| `GET /v1/pulses/{pulse_id}/memories` | `OWNED` | `pulse:read` (`action="pulse.read"`) | `?limit=50 (1..100)` | `{ "pulse_id": str, "items": [<MemoryEntry>], "memories": [<MemoryEntry>] }` |
| `DELETE /v1/pulses/{pulse_id}/memories/{memory_id}` | `OWNED` | `pulse:interact` (`action="pulse.interact"`) | — | `{ "pulse_id": str, "memory_id": str, "deleted": true }` |

*(Sessões cookie `{"api"}` expandem para ambos via `effective_scopes_for`; PATs granulares exigem estritamente `pulse:read` ou `pulse:interact`, idêntico às demais 14 rotas em `pulse_routes.py`.)*

**Regras de segurança e preservação de conteúdo de `PUT /v1/pulses/{pulse_id}/soul`:**
1. Valida `principal = principal_for(request, mutable=True)` (aciona CSRF + `Origin` em modo cookie).
2. Rejeita `content` vazio/só espaços, `> 32_000` caracteres ou contendo `\x00` (`422`).
3. Verifica posse de `pulse_id` via `store.get_pulse(principal.user_id, pulse_id)` (`404` se inexistente/alheio).
4. Faz parse prévio via `parse_soul_markdown(content)` para checar se `traits["candor"] < 0.50`:
   - Se `candor < 0.50`, aplica `patch_frontmatter_candor(content, MIN_CANDOR)` — alterando **exclusivamente** o valor de `candor:` no bloco YAML frontmatter e preservando 100% do Markdown livre customizado do usuário! Marca `clamped = True`.
5. Grava atomicamente `safe_content` via `PulseSoulSync.write_raw_soul(instance, safe_content)` (usando `resolve_inside`).
6. Executa `updated = soul_sync.sync_from_disk_if_modified(store, instance, force=True)`:
   - Atualiza `traits` (clampeados via `clamp_traits`), `display_name`, `user_nickname`, `response_language`, `style_notes` (aceitando `[]` quando o usuário removeu os bullets do documento), `compiled_rubric` e `soul_sha256` (hash exato de `safe_content`).
   - **Nunca** aplica `autonomy_level` vindo do frontmatter (evita escalação sem `pulse.autonomy.elevate`).
7. Se `updated.is_primary`, sincroniza em best-effort com `FriendPersonaStore`.

### 3.2 Expansão do Cliente Frontend (`frontend/src/api/pulses.ts`)

- Estender `PulseDetailResponse` e `getPulse()` para parsear `soul_sync` (`{ path, exists, sha256 }`) e `audit_events` (`PulseAuditEvent[]`).
- Exportar `PulseFeedbackSignalKind = 'approve' | 'helpful' | 'not_relevant' | 'too_frequent' | 'snooze' | 'reject' | 'cancel' | 'conversational'` (100% idêntico a `VALID_FEEDBACK_SIGNALS`).
- Exportar `PULSE_TRAIT_BOUNDS` com os 7 traços canônicos (`warmth`, `humor`, `sarcasm`, `formality`, `verbosity`, `candor`, `energy`) e seus `min`/`max` exatos do backend.
- Exportar `PulseInitiative`, `PulseAuditEvent`, `PulseSoulDocument`, `PulseMemoryEntry`, `PulseCycleResult`, `PulseConversationResult`, `CreatePulseInput`, `UpdatePulseObjectiveInput`, `InitiativeDecisionInput`, `InitiativeDecisionResponse` e as funções `createPulse`, `deletePulse`, `listPulseFeed`, `decidePulseInitiative`, `listPulseObjectives`, `updatePulseObjective`, `ensurePulseConversation`, `reflectPulseNow`, `syncPulseSoul`, `getPulseSoul`, `updatePulseSoul`, `listPulseMemories`, `deletePulseMemory`.

---

## 4. Divisão em 6 Workstreams Sem Colisão e Sem Dependência Cruzada (`WS4.1` → `WS4.6`)

| Workstream | Escopo | Execução | Fronteira Estrita de Arquivos |
|---|---|---|---|
| **`WS4.1`** | **Fundação: Backend Bridge (4 rotas `soul`/`memories` + fix `soul_sync.py` + testes isolamento/clamp) + Contratos Frontend (`api/pulses.ts`, `api/conversations.ts` incl. parser `:113`, `globalEventsClient.ts`, `authErrors.ts` + `SessionGate.test.tsx`, `i18n` `en`/`pt-BR`)** | Sequencial (Fase A) | `src/agentos/pulse/soul_sync.py`, `src/agentos/api/pulse_routes.py`, `tests/integration/api/test_profile_isolation.py`, `tests/integration/api/test_pulse_routes_and_sse.py`, `frontend/src/api/pulses.ts`, `frontend/src/api/conversations.ts`, `frontend/src/features/realtime/globalEventsClient.ts`, `frontend/src/features/auth/authErrors.ts`, `frontend/tests/unit/SessionGate.test.tsx`, `frontend/src/i18n/locales/{en,pt-BR}/{common,header,pulse,settings}.json`, `frontend/src/api/__tests__/pulses.test.ts` (novo) |
| **`WS4.2`** | **Componentes Core do `/pulse` (sem importar `PulseStudioDrawer`): `PulseLiveContext`, `pulseNavigation`, `PulseSelectorBar`, `PulseHeroBanner`, `PulseInitiativeCard`, `PulseInitiativeFeed`, `PulseObjectivesPanel`, `CreatePulseModal`, `pulseWorkspace.css`** | Paralelo (Fase B) | `frontend/src/features/pulse/PulseLiveContext.tsx`, `pulseNavigation.ts`, `PulseSelectorBar.tsx`, `PulseHeroBanner.tsx`, `PulseInitiativeCard.tsx`, `PulseInitiativeFeed.tsx`, `PulseObjectivesPanel.tsx`, `CreatePulseModal.tsx`, `pulseWorkspace.css`, `frontend/src/features/pulse/__tests__/PulseComponents.test.tsx` (novo) |
| **`WS4.3`** | **`PulseStudioDrawer` Completo (5 Orbs + 4 Mascotes, 7 sliders canônicos com piso `candor >= 0.50`, presets, Quiet Hours, `SOUL.md` editor/sync, Memories, Audit Log, regra Electron `html[data-desktop="true"] .pulse-studio__header`)** | Paralelo (Fase B) | `frontend/src/features/pulse/PulseStudioDrawer.tsx`, `frontend/src/features/pulse/pulseStudio.css`, `frontend/src/features/pulse/__tests__/PulseStudioDrawer.test.tsx` (novo) |
| **`WS4.4`** | **Transição `[ Voice | Chat ]` com `<PulseAvatar />` Compartilhado, Halo `--live-audio-level`, Voz Multilíngue Livre (`responseLanguage`), `LiveVoiceStage.tsx` 100% i18n (JSX + utilitários) e Header (`ChatHeaderCenterPill` + `ChatHeaderOverflowMenu`)** | Paralelo (Fase B) | `frontend/src/features/conversations/LiveVoiceStage.tsx`, `frontend/src/features/conversations/header/ChatHeaderCenterPill.tsx`, `frontend/src/features/conversations/header/ChatHeaderOverflowMenu.tsx`, `frontend/src/styles/live.css` *(adições de `.live-stage__audio-halo` e glass sem tocar ainda em `.friend-drawer*`)*, `frontend/src/features/conversations/__tests__/LiveVoiceStageRef04.test.tsx`, `frontend/src/features/conversations/header/__tests__/ChatHeader3Zones.test.tsx` |
| **`WS4.5`** | **Composição de `PulseWorkspacePage.tsx` + Integração App/Shell/Sidebar/Chat/Home/Projects/WakeWord/PulseVoiceHub + Remoção Definitiva de `FriendSoulDrawer.tsx` + Limpeza `.friend-drawer*` em `live.css` & `ThemeContext.test.tsx`** | Sequencial (Fase C) | `frontend/src/features/pulse/PulseWorkspacePage.tsx`, `frontend/src/features/pulse/index.ts`, `frontend/src/features/pulse/__tests__/PulseWorkspacePage.test.tsx` (novo), `frontend/src/app/App.tsx`, `frontend/src/app/routes.tsx`, `frontend/src/app/WorkspaceShell.tsx`, `frontend/src/app/Home.tsx`, `frontend/src/components/OrinActivityCenter.tsx`, `frontend/src/features/projects/WorkspaceNavigation.tsx`, `frontend/src/features/projects/ProjectPage.tsx`, `frontend/src/features/projects/ProjectsGalleryPage.tsx`, `frontend/src/features/settings/hubs/PulseVoiceHub.tsx`, `frontend/src/features/conversations/ChatPage.tsx`, `frontend/src/features/conversations/hooks/useChatVoiceAndScene.ts`, `frontend/src/features/conversations/live/GlobalWakeWordListener.tsx`, `frontend/src/features/sessions/sessionStore.ts`, `frontend/src/features/sessions/PinnedSessionTabs.tsx`, `frontend/src/features/sessions/SessionContextMenu.tsx`, `frontend/src/styles/live.css` *(remoção de `.friend-drawer*`)*, `frontend/src/app/__tests__/ThemeContext.test.tsx`, **DELETE** `frontend/src/features/conversations/FriendSoulDrawer.tsx`, **DELETE** `frontend/src/features/conversations/__tests__/FriendSoulDrawerRef06.test.tsx` |
| **`WS4.6`** | **Integração Final: `i18n-guard.test.ts` ampliado, atualização das suítes de integração/E2E afetadas (`ChatPageFriendPhase4`, `OrinFriendAndLiveMode`, `WorkspaceShell`, `sessions`, `ChatPageLongHistoryPerformance`, `LiveVoiceStageRef04` wake-word, `orin-friend-live.spec.ts`), `npm run build` e bateria integral** | Sequencial (Fase D) | `frontend/tests/unit/i18n-guard.test.ts`, `frontend/src/features/conversations/__tests__/ChatPageFriendPhase4.test.tsx`, `frontend/tests/unit/OrinFriendAndLiveMode.test.tsx`, `frontend/src/app/__tests__/WorkspaceShell.test.tsx`, `frontend/src/features/sessions/__tests__/sessions.test.tsx`, `frontend/src/features/conversations/__tests__/ChatPageLongHistoryPerformance.test.tsx`, `frontend/tests/e2e/orin-friend-live.spec.ts` |

*(Verificação de paralelismo da Fase B: **`WS4.2`, `WS4.3` e `WS4.4` têm interseção ZERO de arquivos e dependência ZERO entre si** — cada um compila `tsc -b` e executa seus próprios testes Vitest de forma 100% independente!)*

---

## 5. Contratos de Interface Entre Workstreams

### 5.1 `PulseStudioDrawerProps` (definido em `WS4.3`, consumido em `WS4.5`)
```ts
export type PulseStudioTab = 'identity' | 'personality' | 'soul'

export type PulseStudioDrawerProps = {
  isOpen: boolean
  client: ApiClient
  pulse: PulseInstance | null
  initialTab?: PulseStudioTab
  onClose: () => void
  onPulseUpdated?: (updated: PulseInstance) => void
  onPulseDeleted?: (pulseId: string) => void
  onStartVoice?: (pulse: PulseInstance) => void
}
```

### 5.2 `LiveVoiceStageProps` (extensões opcionais retrocompatíveis em `WS4.4`, consumidas em `WS4.5`)
```ts
mascotFamily?: PulseAvatarFamily
mascotPreset?: string
avatarLayoutId?: string
breadcrumbRoot?: string
responseLanguage?: string | null
```

### 5.3 `ChatHeaderCenterPillProps` (extensões opcionais retrocompatíveis em `WS4.4`, consumidas em `WS4.5`)
```ts
pulseMascotFamily?: PulseAvatarFamily
pulseMascotPreset?: string
pulseAvatarState?: PulseSemanticState
pulseAvatarLayoutId?: string
```

### 5.4 `PulseLiveContext` (definido em `WS4.2`, montado em `App.tsx` e consumido em `WS4.5`)
- Provider em `App.tsx` dentro de `<UserPreferencesProvider>`:
  - `pulses: PulseInstance[]`
  - `primaryPulse: PulseInstance | null`
  - `totalPendingCount: number`
  - `loading: boolean`
  - `refreshPulses: () => Promise<void>`
  - `upsertPulseLocal: (pulse: PulseInstance) => void`
  - `removePulseLocal: (pulseId: string) => void`
- Default seguro em `createContext(...)` para testes unitários que montam `WorkspaceNavigation` ou `ChatPage` isoladamente.

---

## 6. Detalhamento dos Testes & Gates Obrigatórios

### 6.1 Gates Backend
1. `./.venv/Scripts/python.exe -m alembic heads` → `0082_pulse_core_and_friend_migration (head)` (head linear único).
2. `./.venv/Scripts/python.exe scripts/check_ruff_baseline.py` → `exit=0`.
3. `env -u LOCALHOST_TRUST_ENABLED -u AGENTOS_ENV -u WEB_DIST_DIR -u DATABASE_URL ./.venv/Scripts/python.exe -m pytest tests/integration/api/test_profile_isolation.py tests/integration/api/test_pulse_routes_and_sse.py tests/integration/api/test_global_events_isolation.py tests/unit/pulse -q -p no:cacheprovider` → 100% verde, incluindo:
   - Classificação `OWNED` e isolamento `404` nas 4 novas rotas (`GET/PUT /v1/pulses/{pulse_id}/soul`, `GET/DELETE /v1/pulses/{pulse_id}/memories`).
   - Teste cruzado explícito: usuário `B` com seu próprio `b_pulse_id` chamando `DELETE /v1/pulses/{b_pulse_id}/memories/{a_memory_id}` → `404` com memória de `A` intacta.
   - Teste de `PUT /v1/pulses/{pulse_id}/soul`:
     - Preserva integralmente seções/parágrafos Markdown livres escritos pelo usuário (mesmo quando `candor < 0.50` aciona o patch cirúrgico do frontmatter retornando `clamped: true` e `candor == 0.50`).
     - Permite limpar todas as `style_notes` para `[]`.
     - Ignora tentativa de elevar `autonomy_level: 4` no frontmatter (mantendo `autonomy_level` original no banco).
     - Rejeita `422` para `content` vazio, `> 32000` chars ou contendo `\x00`.

### 6.2 Gates Frontend
1. `cd frontend && npm run typecheck` (`tsc -b`, incluindo `__tests__`) → `exit=0`.
2. `cd frontend && npm run lint` (`eslint . --max-warnings=0`) → `exit=0`.
3. `cd frontend && npm run build` (`tsc -b && vite build`) → `exit=0`.
4. `cd frontend && npx vitest run` → 100% dos testes verdes, incluindo:
   - `tests/unit/design-guard.test.ts` (zero novas entradas em `design-guard.allowlist.json`).
   - `tests/unit/i18n-guard.test.ts` (ampliado com `src/features/pulse` e `src/features/conversations/LiveVoiceStage.tsx`, 100% paridade `en` ↔ `pt-BR`, 0 literais JSX hardcoded).
   - `tests/unit/SessionGate.test.tsx` (alinhado ao `authErrors.ts` internacionalizado em `en` + `pt-BR`).
   - `src/api/__tests__/pulses.test.ts` (todos os endpoints/parsers, incl. `audit_events`, `soul_sync`, `VALID_FEEDBACK_SIGNALS`).
   - `src/features/pulse/__tests__/PulseComponents.test.tsx` + `PulseWorkspacePage.test.tsx` (selector Primary+Extras, criação por template e `from_prompt`, feed com filtros/paginação, aprovação + taint warning + snooze + `not_relevant`/`helpful`, abrir worktree no Orin Code com `markDeveloperSignal()`, "Talk about this" via `location.state.prefill`, objetivos sugeridos -> confirmar em 1 clique + adicionar + override autonomia, SSE `orin:pulse-updated`, `Standard` vs `Developer Mode`, `en` ↔ `pt-BR`, e garantia de 1 único `<OrinActivityCenter />` no header).
   - `src/features/pulse/__tests__/PulseStudioDrawer.test.tsx` (5 Orbs + 4 Mascotes, 7 sliders canônicos `warmth/humor/sarcasm/formality/verbosity/candor/energy` com piso `candor >= 0.50`, presets, edição/sync de `SOUL.md` + aviso `clamped`, memórias com exclusão, audit log em Developer Mode, exclusão de Extra Pulse bloqueada no Principal, botão Voz, `Escape` restaurando foco).
   - `src/features/conversations/__tests__/LiveVoiceStageRef04.test.tsx` (breadcrumb `Pulse`, `<PulseAvatar />` com `layoutId`, halo `--live-audio-level`, `voiceInstructions` multilíngue via `responseLanguage`, strings não-JSX localizadas, sanitização Red Team de `userNickname`, `en` ↔ `pt-BR`, waveform, legendas, mudo, barge-in, PTT, abrir no Code, wake word).
   - `src/app/__tests__/ThemeContext.test.tsx` (atualizado para `html[data-desktop="true"] .pulse-studio__header` em `pulseStudio.css`).
   - `src/features/conversations/__tests__/ChatPageFriendPhase4.test.tsx`, `ChatPageLongHistoryPerformance.test.tsx`, `tests/unit/OrinFriendAndLiveMode.test.tsx`, `src/app/__tests__/WorkspaceShell.test.tsx`, `src/features/sessions/__tests__/sessions.test.tsx` e `tests/e2e/orin-friend-live.spec.ts`.
   - Conferência de que `FriendSoulDrawer.tsx` não existe mais e zero imports órfãos permanecem no repositório.

---

## 7. Riscos Mapeados e Mitigações

| Risco | Mitigação |
|---|---|
| `LiveVoiceStage` animando `audioLevel` a 60fps via `useState` ou sofrendo shadowing de `--pulse-audio-level` em `PulseAvatar.tsx:52` | Atualizar exclusivamente `--live-audio-level` no ref do wrapper `.live-stage__orb` dentro do `requestAnimationFrame` existente, animando `.live-stage__audio-halo` em `live.css` sem re-renders React. |
| Abrir segundo `EventSource('/v1/events/global')` no `/pulse` ou montar segundo `<OrinActivityCenter />` | `PulseWorkspacePage` registra `hideVoiceButton: true`, NÃO monta `<OrinActivityCenter />` (usa o único do `WorkspaceShell`), e `OrinActivityCenter` emite `CustomEvent('orin:pulse-updated')` para o `PulseLiveProvider` montado em `App.tsx`. |
| `PUT /v1/pulses/{pulse_id}/soul` destruir Markdown customizado do usuário ou permitir bypass de `candor >= 0.50` / `autonomy_level` | Patch cirúrgico apenas da linha `candor:` no frontmatter preservando o corpo livre; `autonomy_level` do frontmatter sempre ignorado; `style_notes: []` explicitamente respeitado; cobertura unitária/integrada dedicada. |
| Rascunho `localStorage` sobrescrever "Talk about this" | Reutilizar `location.state.prefill` já acoplado ao `skipRestore` de `useComposerDraft` em `ChatPage.tsx:561-571`. |
| Quebra de clearance Electron frameless ao remover `.friend-drawer__header` de `live.css` | Definir `html[data-desktop="true"] .pulse-studio__header` com `--orin-titlebar-right-inset` em `pulseStudio.css` (`WS4.3`) e migrar a asserção em `ThemeContext.test.tsx` (`WS4.5`). |
| Testes legados sem `/v1/pulses` stubado (ex.: `ChatPageLongHistoryPerformance.test.tsx`) ou sem `PulseLiveProvider` | `PulseLiveContext` com default seguro; `useChatVoiceAndScene` e `openPulseConversation` com fallback silencioso para `/v1/friend/*`. |
