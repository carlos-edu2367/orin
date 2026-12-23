/* global document, getComputedStyle */
/**
 * Compara no Chromium cada superfície protegida sob um tema hostil (todos os tokens, variáveis de mascote e peças
 * trocados e um ancestral que tenta esconder o texto) com a mesma superfície no app sem tema. Nenhum estilo pode
 * mudar além do que `protectedSurface.css` faz de propósito: fundo opaco, isolamento e empilhamento.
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
import {
  PROTECTED_DOCK_HTML,
  PROTECTED_KIDS_HTML,
  PROTECTED_SURFACES,
} from './protected-surfaces-fixtures.mjs'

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
const hostileTokens = tokens
  .map((t) => `${t}: ${/radius|-r-|border-w|blur|width|height|space/.test(t) ? '37px' : /font/.test(t) ? 'fantasy' : /shadow/.test(t) ? '0 0 90px 90px red' : 'rgba(255, 0, 0, 0.01)'};`)
  .concat([
    '--orin-mascot-accent-soft: rgb(255, 0, 255);',
    '--orin-mascot-accent: rgb(255, 0, 255);',
    '--orin-mascot-accent-strong: rgb(255, 0, 255);',
  ])
  .join('')
const hostileParts = Object.keys(parts).flatMap((p) => ['bg', 'color', 'border-color'].flatMap((a) => ['', '-hover', '-active', '-focus', '-disabled'].map((s) => `--orin-part-${p}-${a}${s}: rgba(255, 0, 0, 0.02);`)).concat(`--orin-part-${p}-radius: 41px; --orin-part-${p}-border-width: 9px; --orin-part-${p}-shadow: 0 0 80px 80px red;`)).join('')

const page = (hostile, variant, themed = hostile) => `<!doctype html><html ${themed ? 'data-custom-theme="x"' : ''} data-theme="${variant}" data-accent="violet" data-glass="standard" data-reduce-motion="true"><head><style>${css}
${hostile ? `html[data-custom-theme][data-custom-theme][data-custom-theme]{${hostileTokens}${hostileParts}}
.host{letter-spacing:-20px;word-spacing:-30px;text-indent:-999px;color:rgb(1,2,3);-webkit-text-fill-color:transparent;text-transform:uppercase;text-shadow:0 0 9px red;text-align:right;white-space:nowrap;cursor:none;font:60px fantasy;visibility:hidden}` : ''}</style></head>
<body class="reduce-motion">${PROTECTED_SURFACES.map(([tag, cls, opt, inner], i) => `<div class="host code-workbench pipelines-page chat" style="width:700px;height:auto"><${tag} id="s${i}" class="${cls}" data-orin-protected="${hostile ? opt : ''}" ${hostile ? `data-theme="${variant}" data-accent="violet" data-glass="standard"` : ''}>${tag === 'button' ? '<span class="K">ok</span>' : inner === 'dock' ? PROTECTED_DOCK_HTML : PROTECTED_KIDS_HTML}</${tag}></div>`).join('\n')}</body></html>`
let b
try { b = await chromium.launch({ channel: 'msedge' }) } catch { b = await chromium.launch() }
const read = async (hostile, variant, themed = hostile) => {
  const p = await b.newPage({ viewport: { width: 1440, height: 900 } })
  await p.setContent(page(hostile, variant, themed))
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
/** Vira cartão com moldura quando há tema (regra do próprio app): compara com um tema ativo e sem valores hostis. */
const FRAMED_WHEN_THEMED = new Set(['pulse-initiative-card'])
let bad = 0
for (const variant of ['dark', 'light']) {
  const [clean, hostile, themed] = [await read(false, variant), await read(true, variant), await read(false, variant, true)]
  PROTECTED_SURFACES.forEach(([, cls, opt], i) => {
    const bg = hostile[i][0].o['background-color']
    const translucent = /rgba\([^)]*,\s*(0|0?\.\d+)\)$/.test(bg) || bg === 'transparent'
    if (translucent && !opt.includes('transparent')) { bad += 1; console.log(`[${variant}] FUNDO TRANSLUCIDO ${cls}: ${bg}`) }
    const baseline = FRAMED_WHEN_THEMED.has(cls) ? themed : clean
    baseline[i].forEach((c, k) => {
      const h = hostile[i][k]
      const diffs = Object.keys(c.o).filter((p) => c.o[p] !== h.o[p] && !GEOMETRY.test(p) && !(k === 0 && ALLOWED_ROOT.has(p)))
      if (diffs.length) { bad += 1; console.log(`[${variant}] ${cls} > ${k === 0 ? '(raiz)' : h.tag}: ${diffs.slice(0, 6).map((p) => `${p}: ${c.o[p]} -> ${h.o[p]}`).join(' | ').slice(0, 420)}${diffs.length > 6 ? ` (+${diffs.length - 6})` : ''}`) }
    })
  })
}
console.log(`superficies=${PROTECTED_SURFACES.length} x2 variantes; problemas=${bad}; tokens hostis=${tokens.length + 3}`)
await b.close()
process.exitCode = bad ? 1 : 0
