/* global document, getComputedStyle */
/**
 * Compara no Chromium cada superfície protegida sob um tema hostil (todos os tokens e peças trocados e um ancestral que
 * tenta esconder o texto) com a mesma superfície no app sem tema. Nenhum estilo pode mudar além do que
 * `protectedSurface.css` faz de propósito: fundo opaco, isolamento e empilhamento.
 *
 * Uso (cwd = frontend): node tests/equivalence/protected-hostile.mjs
 * Sai com 1 se algum estilo vazar.
 */
import console from 'node:console'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { chromium } from 'playwright'
import postcss from 'postcss'
import tailwindcss from 'tailwindcss'

const files = []
;(function walk(d) {
  for (const e of fs.readdirSync(d, { withFileTypes: true })) {
    if (e.isDirectory()) walk(path.join(d, e.name))
    else if (e.name.endsWith('.css') && e.name !== 'protectedSurface.css') files.push(path.join(d, e.name).replaceAll('\\', '/'))
  }
})('src')
const FIRST = ['src/styles/theme.css', 'src/styles/index.css', 'src/styles/themeParts.css']
const rank = (f) => (FIRST.includes(f) ? FIRST.indexOf(f) : FIRST.length)
files.sort((a, b) => rank(a) - rank(b))
files.push('src/styles/protectedSurface.css')
/** O Tailwind de verdade, como no app: há superfície protegida feita só com utilitários. */
const sheet = async (file) => {
  const source = fs.readFileSync(file, 'utf8')
  return source.includes('@tailwind')
    ? (await postcss([tailwindcss({ config: './tailwind.config.ts' })]).process(source, { from: file })).css
    : source
}
const css = (await Promise.all(files.map(sheet))).join('\n')
const parts = JSON.parse(fs.readFileSync('src/features/themes/contract/parts.json', 'utf8')).parts
/** Tokens globais de qualquer arquivo: `--mono` e `--radius` ficam no agentos.css, o vidro no liquidGlass.css. */
const themeCss = []
postcss.parse(css).walkRules((rule) => {
  if (!rule.selectors.some((s) => /^(?::root|html|\[data-(?:theme|accent|glass|orin-protected))[^\s>+~]*$/.test(s))) return
  rule.each((node) => { if (node.type === 'decl' && node.prop.startsWith('--')) themeCss.push(node.prop) })
})
const tokens = [...new Set(themeCss)].filter((t) => !/font-size|duration|ease|spring|z-|weight/.test(t))
const hostileTokens = tokens.map((t) => `${t}: ${/radius|-r-|border-w|blur|width|height|space/.test(t) ? '37px' : /font/.test(t) ? 'fantasy' : /shadow/.test(t) ? '0 0 90px 90px red' : 'rgba(255, 0, 0, 0.01)'};`).join('')
const hostileParts = Object.keys(parts).flatMap((p) => ['bg', 'color', 'border-color'].flatMap((a) => ['', '-hover', '-active', '-focus', '-disabled'].map((s) => `--orin-part-${p}-${a}${s}: rgba(255, 0, 0, 0.02);`)).concat(`--orin-part-${p}-radius: 41px; --orin-part-${p}-border-width: 9px; --orin-part-${p}-shadow: 0 0 80px 80px red;`)).join('')
const surfaces = [
  ['section', 'approval-card', ''], ['section', 'approval-card tool-permission-card', ''], ['div', 'conversation-grants-bar', ''],
  ['section', 'plan-approval-card', ''], ['article', 'activity-card workspace-trust', ''], ['article', 'activity-card authority-action', ''],
  ['section', 'user-question-card', ''], ['div', 'pulse-proactive-actions', ''], ['div', 'code-workbench__preview-state is-trust-confirm', ''],
  ['section', 'scene-hud__card scene-decision-card', ''], ['section', 'scene-hud__card scene-hud__pending-section', ''],
  ['section', 'orin-activity-center__popover', 'preserve-position preserve-z'], ['div', 'session-context-popover__panel', 'preserve-position preserve-z'],
  ['button', 'composer__permission-pill composer__permission-mode composer__permission-pill--compact', ''],
  ['div', 'code-perm-dock-wrap', 'transparent', 'dock'], ['div', 'users-reveal users-reveal--invite', ''], ['div', 'remote-access-card__pairing', ''],
  ['form', 'cli-accounts-panel__login-box', ''], ['article', 'merge-card', ''], ['section', 'skill-proposals-section', ''],
  ['div', 'my-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-raised)] p-3 text-sm text-[var(--text-primary)]', ''],
  ['div', 'pulse-proactive-feedback', 'transparent'], ['div', 'grid gap-[12px]', ''], ['main', 'route-state', ''],
  ['div', 'plugin-dialog', ''], ['section', 'pipeline-approval', ''], ['section', 'pipeline-confirm', ''], ['div', 'mcp-server-form', ''],
  ['div', 'security-ref15', ''], ['ul', 'code-settings__rules', ''], ['article', 'pulse-initiative-card', ''], ['section', 'installation-status browser-engine', ''],
  ['button', 'plugin-card__hooks-toggle', ''], ['div', 'schedules-drawer__field', ''], ['main', 'auth-page', ''], ['form', 'ollama-flow', ''],
  ['form', 'omniroute-flow', ''], ['form', 'provider-panel__form', ''], ['div', 'provider-key-list__section provider-key-list__add', ''],
  ['div', 'connections-inspector__field', ''], ['form', 'orin-pc-form', ''], ['div', 'orin-pc-modal', ''], ['div', 'onboarding-field', ''],
  ['form', 'remote-access-card__setup', ''], ['form', 'users-pool-form', ''], ['div', 'devices-access__pairing', ''], ['div', 'users-reveal', ''],
]
const kids = `<p class="K pipeline-muted">texto</p><strong class="K">nome</strong><pre class="K code-workbench__trust-command"><code class="K">rm -rf</code></pre>
<button type="button" class="K button button--primary">Permitir</button><button type="button" class="K button button--secondary">Negar</button><button type="button" class="K code-workbench__retry-btn is-primary">Confiar</button>
<button type="button" class="K scene-decision-card__btn scene-decision-card__btn--primary">Sim</button><input class="K" value="x"><span class="K chip">chip</span>`
/** O dock de permissão do Code tem filhos próprios; os genéricos não calculariam nenhuma regra dele. */
const dock = `<section class="K code-perm-dock"><div class="K code-perm-dock__head"><div class="K code-perm-dock__title-row"><span class="K code-perm-dock__badge code-perm-dock__badge--shell">Shell</span><strong class="K code-perm-dock__title">Permitir?</strong><span class="K code-perm-dock__queue-badge">+2</span><span class="K code-perm-dock__risk-badge">Alto</span></div></div>
<p class="K code-perm-dock__reason">motivo</p><pre class="K code-perm-dock__cmd">rm -rf</pre><p class="K code-perm-dock__target">alvo</p><div class="K code-perm-dock__launch-spec"><div class="K code-perm-dock__spec-row"><span class="K code-perm-dock__spec-label">cwd</span></div></div><p class="K code-perm-dock__scope">escopo</p><code class="K code-perm-dock__rule">regra</code>
<div class="K code-perm-dock__actions">${['primary', 'secondary', 'ghost', 'danger'].map((v) => `<button type="button" class="K code-perm-dock__btn code-perm-dock__btn--${v}">Ok<kbd class="K code-perm-dock__kbd">1</kbd></button>`).join('')}</div></section>`
const page = (hostile, variant) => `<!doctype html><html ${hostile ? 'data-custom-theme="x"' : ''} data-theme="${variant}" data-accent="violet" data-glass="standard" data-reduce-motion="true"><head><style>${css}
${hostile ? `html[data-custom-theme][data-custom-theme][data-custom-theme]{${hostileTokens}${hostileParts}}
.host{letter-spacing:-20px;word-spacing:-30px;text-indent:-999px;color:rgb(1,2,3);-webkit-text-fill-color:transparent;text-transform:uppercase;text-shadow:0 0 9px red;text-align:right;white-space:nowrap;cursor:none;font:60px fantasy;visibility:hidden}` : ''}</style></head>
<body class="reduce-motion">${surfaces.map(([tag, cls, opt, inner], i) => `<div class="host code-workbench pipelines-page chat" style="width:700px;height:auto"><${tag} id="s${i}" class="${cls}" data-orin-protected="${hostile ? opt : ''}" ${hostile ? `data-theme="${variant}" data-accent="violet" data-glass="standard"` : ''}>${tag === 'button' ? '<span class="K">ok</span>' : inner === 'dock' ? dock : kids}</${tag}></div>`).join('\n')}</body></html>`
let b
try { b = await chromium.launch({ channel: 'msedge' }) } catch { b = await chromium.launch() }
const read = async (hostile, variant) => {
  const p = await b.newPage({ viewport: { width: 1440, height: 900 } })
  await p.setContent(page(hostile, variant))
  const out = await p.evaluate(() => [...document.querySelectorAll('[id^="s"]')].map((root) => [root, ...root.querySelectorAll('.K')].map((e) => {
    const s = getComputedStyle(e)
    const o = {}
    for (const k of s) if (!k.startsWith('--')) o[k] = s.getPropertyValue(k)
    return { tag: e.tagName + '.' + e.className, o }
  })))
  await p.close()
  return out
}
const ALLOWED_ROOT = new Set(['background-color', 'isolation', 'position', 'z-index'])
const GEOMETRY = /^(width|height|inline-size|block-size|min-|max-|perspective-origin|transform-origin|top|left|right|bottom|inset)/
let bad = 0
for (const variant of ['dark', 'light']) {
  const [clean, hostile] = [await read(false, variant), await read(true, variant)]
  surfaces.forEach(([, cls, opt], i) => {
    const bg = hostile[i][0].o['background-color']
    const translucent = /rgba\([^)]*,\s*(0|0?\.\d+)\)$/.test(bg) || bg === 'transparent'
    if (translucent && !opt.includes('transparent')) { bad += 1; console.log(`[${variant}] FUNDO TRANSLUCIDO ${cls}: ${bg}`) }
    clean[i].forEach((c, k) => {
      const h = hostile[i][k]
      const diffs = Object.keys(c.o).filter((p) => c.o[p] !== h.o[p] && !GEOMETRY.test(p) && !(k === 0 && ALLOWED_ROOT.has(p)))
      if (diffs.length) { bad += 1; console.log(`[${variant}] ${cls} > ${k === 0 ? '(raiz)' : h.tag}: ${diffs.slice(0, 6).map((p) => `${p}: ${c.o[p]} -> ${h.o[p]}`).join(' | ').slice(0, 420)}${diffs.length > 6 ? ` (+${diffs.length - 6})` : ''}`) }
    })
  })
}
console.log(`superficies=${surfaces.length} x2 variantes; problemas=${bad}; tokens hostis=${tokens.length}`)
await b.close()
process.exitCode = bad ? 1 : 0
