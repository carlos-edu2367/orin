/**
 * Lista canônica de superfícies protegidas e markup interno compartilhada entre
 * `protected-hostile.mjs` (comparação de estilos computados) e `protected-pixels.mjs`
 * (comparação pixel a pixel com sombras extremas de vizinhos anterior e posterior).
 *
 * Cada tupla: [tag, className, protectedOptions, innerKind?]
 */
export const PROTECTED_SURFACES = [
  ['section', 'approval-card', ''],
  ['section', 'approval-card tool-permission-card', ''],
  ['div', 'conversation-grants-bar', ''],
  ['section', 'plan-approval-card', ''],
  ['article', 'activity-card workspace-trust', ''],
  ['article', 'activity-card authority-action', ''],
  ['section', 'user-question-card', ''],
  ['div', 'pulse-proactive-actions', ''],
  ['div', 'code-workbench__preview-state is-trust-confirm', ''],
  ['section', 'scene-hud__card scene-decision-card', ''],
  ['section', 'scene-hud__card scene-hud__pending-section', ''],
  ['section', 'orin-activity-center__popover', 'preserve-position preserve-z'],
  ['div', 'session-context-popover__panel', 'preserve-position preserve-z'],
  ['button', 'composer__permission-pill composer__permission-mode composer__permission-pill--compact', ''],
  ['div', 'code-perm-dock-wrap', 'transparent', 'dock'],
  ['div', 'users-reveal users-reveal--invite', ''],
  ['div', 'remote-access-card__pairing', ''],
  ['form', 'cli-accounts-panel__login-box', ''],
  ['article', 'merge-card', ''],
  ['section', 'skill-proposals-section', ''],
  ['div', 'my-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-raised)] p-3 text-sm text-[var(--text-primary)]', ''],
  ['div', 'pulse-proactive-feedback', 'transparent'],
  ['div', 'grid gap-[12px]', ''],
  ['main', 'route-state', ''],
  ['div', 'plugin-dialog', ''],
  ['section', 'pipeline-approval', ''],
  ['section', 'pipeline-confirm', ''],
  ['div', 'mcp-server-form', ''],
  ['div', 'security-ref15', ''],
  ['ul', 'code-settings__rules', ''],
  ['article', 'pulse-initiative-card', ''],
  ['section', 'installation-status browser-engine', ''],
  ['button', 'plugin-card__hooks-toggle', ''],
  ['div', 'schedules-drawer__field', ''],
  ['main', 'auth-page', ''],
  ['form', 'ollama-flow', ''],
  ['form', 'omniroute-flow', ''],
  ['form', 'provider-panel__form', ''],
  ['div', 'provider-key-list__section provider-key-list__add', ''],
  ['div', 'connections-inspector__field', ''],
  ['form', 'orin-pc-form', ''],
  ['div', 'orin-pc-modal', ''],
  ['div', 'onboarding-field', ''],
  ['form', 'remote-access-card__setup', ''],
  ['form', 'users-pool-form', ''],
  ['div', 'devices-access__pairing', ''],
  ['div', 'users-reveal', ''],
  ['aside', 'update-banner theme-recovery-banner', 'preserve-position preserve-z'],
]

export const PROTECTED_KIDS_HTML = `<span class="K orin-mascot" style="color:var(--orin-accent);background-color:var(--orin-accent-soft);border:1px solid var(--orin-accent-strong)">O</span>
<p class="K pipeline-muted">texto</p><strong class="K">nome</strong><pre class="K code-workbench__trust-command"><code class="K">rm -rf</code></pre>
<button type="button" class="K button button--primary">Permitir</button><button type="button" class="K button button--secondary">Negar</button><button type="button" class="K code-workbench__retry-btn is-primary">Confiar</button>
<button type="button" class="K scene-decision-card__btn scene-decision-card__btn--primary">Sim</button><input class="K" value="x"><span class="K chip">chip</span>`

/** O dock de permissão do Code tem filhos próprios; os genéricos não calculariam nenhuma regra dele. */
export const PROTECTED_DOCK_HTML = `<section class="K code-perm-dock"><div class="K code-perm-dock__head"><div class="K code-perm-dock__title-row"><span class="K code-perm-dock__badge code-perm-dock__badge--shell">Shell</span><strong class="K code-perm-dock__title">Permitir?</strong><span class="K code-perm-dock__queue-badge">+2</span><span class="K code-perm-dock__risk-badge">Alto</span></div></div>
<p class="K code-perm-dock__reason">motivo</p><pre class="K code-perm-dock__cmd">rm -rf</pre><p class="K code-perm-dock__target">alvo</p><div class="K code-perm-dock__launch-spec"><div class="K code-perm-dock__spec-row"><span class="K code-perm-dock__spec-label">cwd</span></div></div><p class="K code-perm-dock__scope">escopo</p><code class="K code-perm-dock__rule">regra</code>
<div class="K code-perm-dock__actions">${['primary', 'secondary', 'ghost', 'danger'].map((v) => `<button type="button" class="K code-perm-dock__btn code-perm-dock__btn--${v}">Ok<kbd class="K code-perm-dock__kbd">1</kbd></button>`).join('')}</div></section>`
