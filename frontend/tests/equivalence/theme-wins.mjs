/* global document, getComputedStyle */
/**
 * Prova no Chromium que um tema cheio compilado pelo `compileTheme` REAL vence todos os CSS do app
 * (em dark e light, inclusive com CSS de tela sob demanda inserido depois no <head>):
 *
 * - Tokens globais (cores, `--orin-border-w`, `--orin-r-*`, e `--orin-mascot-accent*` no claro).
 * - Tabela completa das 18 peças de `parts.json`: fundo, cor, borda, raio (incluindo `bubble-assistant` = 16px) e sombra.
 * - Todos os estados de `PART_STATES` (hover, active, focus, disabled) com valores distintos da base.
 * - Perigo (`orin-pc-btn--danger`, `status-label--danger`) e selecionado (`tab.is-active`, `chip.is-active`)
 *   comparados contra o valor ORIGINAL sem tema de peças (não apenas "diferente da base").
 *
 * Uso (cwd = frontend): node tests/equivalence/theme-wins.mjs
 * Sai com 1 se algum token, peça, estado ou estado preservado falhar.
 */
import console from 'node:console'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { Buffer } from 'node:buffer'
import { chromium } from 'playwright'
import postcss from 'postcss'
import { rolldown } from 'rolldown'
import tailwindcss from 'tailwindcss'
import { FOCUS_SUFFIXES, PART_STATES } from '../../scripts/theme-parts-css.mjs'

async function loadThemeEngine() {
  const bundle = await rolldown({
    input: 'src/features/themes/engine/index.ts',
    logLevel: 'silent',
  })
  const { output } = await bundle.generate({ format: 'esm' })
  await bundle.close()
  const code = output[0].code
  return import(`data:text/javascript;base64,${Buffer.from(code, 'utf8').toString('base64')}`)
}

async function loadAllAppCss() {
  const files = []
  ;(function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) walk(full)
      else if (entry.name.endsWith('.css') && entry.name !== 'protectedSurface.css') {
        files.push(full.replaceAll('\\', '/'))
      }
    }
  })('src')

  const FIRST = ['src/styles/theme.css', 'src/styles/index.css', 'src/styles/themeParts.css']
  const rank = (f) => (FIRST.includes(f) ? FIRST.indexOf(f) : FIRST.length)
  files.sort((a, b) => rank(a) - rank(b))
  files.push('src/styles/protectedSurface.css')

  const sheets = await Promise.all(
    files.map(async (file) => {
      const source = fs.readFileSync(file, 'utf8')
      return source.includes('@tailwind')
        ? (await postcss([tailwindcss({ config: './tailwind.config.ts' })]).process(source, { from: file })).css
        : source
    }),
  )
  return sheets.join('\n')
}

const asStateClass = (text) =>
  text
    .replace(/:hover\b/g, '.t-hover')
    .replace(/:active\b/g, '.t-active')
    .replace(/:focus(-within|-visible)?\b/g, '.t-focus')
    .replace(/:disabled\b/g, '.t-disabled')

const CLASSES_BY_STATE = {
  hover: 't-hover',
  active: 't-hover t-active',
  focus: 't-focus',
  disabled: 't-disabled',
}

function makeStates(partName, idx) {
  const allowed = PART_STATES[partName] ?? []
  if (allowed.length === 0) return undefined
  const hex2 = (n) => Math.max(0, Math.min(255, n)).toString(16).padStart(2, '0')
  const out = {}
  if (allowed.includes('hover')) {
    out.hover = {
      background: `#${hex2(16 + idx * 3)}${hex2(68 + idx * 2)}${hex2(42 + idx * 2)}`,
      color: `#${hex2(236 + (idx % 18))}${hex2(252)}${hex2(240 + (idx % 12))}`,
      borderColor: `#${hex2(80 + idx * 4)}${hex2(190)}${hex2(130 + idx * 3)}`,
      shadow: [{ x: 0, y: 3, blur: 7, spread: 0, color: `#${hex2(20 + idx * 4)}aa66` }],
    }
  }
  if (allowed.includes('active')) {
    out.active = {
      background: `#${hex2(58 + idx * 3)}${hex2(28 + idx * 2)}${hex2(72 + idx * 2)}`,
      color: `#${hex2(252)}${hex2(238 + (idx % 14))}${hex2(255)}`,
      borderColor: `#${hex2(170 + idx * 3)}${hex2(90 + idx * 2)}${hex2(215)}`,
      shadow: [{ x: 0, y: 1, blur: 5, spread: 0, color: `#${hex2(140 + idx * 3)}44cc` }],
    }
  }
  if (allowed.includes('focus')) {
    // field.states.focus aceita apenas background e color ($defs.focusState)
    out.focus = {
      background: '#12304a',
      color: '#ffffff',
    }
  }
  if (allowed.includes('disabled')) {
    out.disabled = {
      background: `#${hex2(36 + idx * 2)}${hex2(38 + idx * 2)}${hex2(48 + idx * 2)}`,
      color: `#${hex2(210 + (idx % 15))}${hex2(214 + (idx % 15))}${hex2(228)}`,
      borderColor: `#${hex2(90 + idx * 2)}${hex2(96 + idx * 2)}${hex2(120)}`,
      shadow: [{ x: 0, y: 1, blur: 3, spread: 0, color: `#${hex2(60 + idx * 3)}6688` }],
    }
  }
  return out
}

const PARTS_CONTRACT = JSON.parse(fs.readFileSync('src/features/themes/contract/parts.json', 'utf8')).parts

/** Tabela completa das 18 peças com seletor real do app, ID de teste e propriedades esperadas. */
const PART_SPECS = [
  { part: 'app', id: 'p-app', radius: null, bg: '#0e1b29', color: '#eef6ff', border: null, shadow: null },
  { part: 'sidebar', id: 'p-sidebar', radius: 6, bg: '#112233', color: '#e6f2ff', border: '#2b5577', shadow: '#102030' },
  { part: 'header', id: 'p-header', radius: 8, bg: '#13263a', color: '#e8f4ff', border: '#2d5c80', shadow: '#112436' },
  { part: 'composer', id: 'p-composer', radius: 18, bg: '#173049', color: '#f0f8ff', border: '#2e6b8f', shadow: '#12283d' },
  { part: 'button', id: 'p-button', radius: 14, bg: '#1d3a57', color: '#f2f9ff', border: '#3b7fa8', shadow: '#132b42' },
  { part: 'button-primary', id: 'p-button-primary', radius: 16, bg: '#006b5c', color: '#ffffff', border: '#00a892', shadow: '#004d42' },
  { part: 'icon-button', id: 'p-icon-button', radius: 12, bg: '#19354f', color: '#eaf6ff', border: '#326d92', shadow: '#142f48' },
  { part: 'tab', id: 'p-tab', radius: 10, bg: '#18324a', color: '#e8f4ff', border: '#2f6587', shadow: '#15334e' },
  { part: 'chip', id: 'p-chip', radius: 12, bg: '#1a3852', color: '#eaf6ff', border: '#34749c', shadow: '#163754' },
  { part: 'badge', id: 'p-badge', radius: 8, bg: '#224563', color: '#f2f9ff', border: '#3c80a8', shadow: '#173b5a' },
  { part: 'card', id: 'p-card', radius: 18, bg: '#162d44', color: '#eef6ff', border: '#2f6688', shadow: '#183f60' },
  // field.border.color usa tom com contraste >= 3:1 tanto em surface dark (#142436) quanto light (#ffffff)
  { part: 'field', id: 'p-field', radius: 11, bg: '#102234', color: '#f2f9ff', border: '#367ca6', shadow: '#194366' },
  { part: 'modal', id: 'p-modal', radius: 20, bg: '#152b40', color: '#eef6ff', border: '#357298', shadow: '#1a476c' },
  { part: 'popover', id: 'p-popover', radius: 14, bg: '#183148', color: '#eef6ff', border: '#36759c', shadow: '#1b4b72' },
  { part: 'bubble-user', id: 'p-bubble-user', radius: 16, bg: '#1e4260', color: '#f4faff', border: '#3d86b0', shadow: '#1c4f78' },
  { part: 'bubble-assistant', id: 'p-bubble-assistant', radius: 16, bg: '#14293d', color: '#eef6ff', border: '#2f6688', shadow: '#1d537e' },
  { part: 'code-block', id: 'p-code-block', radius: 13, bg: '#0d1d2d', color: '#e9f5ff', border: '#2a5d7d', shadow: '#1e5784' },
  { part: 'tool-card', id: 'p-tool-card', radius: 15, bg: '#152c42', color: '#edf6ff', border: '#336f94', shadow: '#1f5b8a' },
]

// Garante que nenhuma peça do contrato ficou fora da tabela
const contractPartNames = Object.keys(PARTS_CONTRACT).sort()
const tablePartNames = PART_SPECS.map((s) => s.part).sort()
if (JSON.stringify(contractPartNames) !== JSON.stringify(tablePartNames)) {
  throw new Error(`PART_SPECS divergiu de parts.json: esperado ${contractPartNames.join(', ')}, obtido ${tablePartNames.join(', ')}`)
}

const FULL_PARTS = Object.fromEntries(
  PART_SPECS.map((spec, idx) => {
    const def = { background: spec.bg, color: spec.color }
    if (spec.radius !== null) def.radius = spec.radius
    if (spec.border !== null) def.border = { color: spec.border, width: 2, style: 'solid' }
    if (spec.shadow !== null) def.shadow = [{ x: 0, y: 2, blur: 6, spread: 0, color: spec.shadow }]
    const states = makeStates(spec.part, idx)
    if (states) def.states = states
    return [spec.part, def]
  }),
)

const FULL_THEME = {
  schemaVersion: 1,
  name: 'Tema Cheio Prova 2D',
  variants: {
    dark: {
      palette: {
        background: '#0c1622',
        surface: '#142436',
        text: '#eef6ff',
        accent: '#00c2a8',
      },
    },
    light: {
      palette: {
        background: '#f3f7f2',
        surface: '#ffffff',
        text: '#132419',
        accent: '#0b7a5c',
      },
    },
  },
  shape: {
    radius: 1.5,
    borderWidth: 2,
    glass: 0,
    bubble: { shape: 'cut', tail: true },
  },
  parts: FULL_PARTS,
}

function rgbFromHex(hex) {
  const clean = hex.replace('#', '')
  const r = parseInt(clean.slice(0, 2), 16)
  const g = parseInt(clean.slice(2, 4), 16)
  const b = parseInt(clean.slice(4, 6), 16)
  return `rgb(${r}, ${g}, ${b})`
}

const [{ compileTheme }, appCss] = await Promise.all([loadThemeEngine(), loadAllAppCss()])

const SAMPLE_HTML = `
  <div class="workspace-shell" id="p-app">
    <aside class="workspace-navigation" id="p-sidebar">Sidebar</aside>
    <header class="canvas-header" id="p-header">Header</header>
    <main class="chat">
      <form class="composer"><div class="composer__surface" id="p-composer"><textarea class="composer__input">ola</textarea></div></form>
      <div class="chat__list">
        <article class="bubble bubble--user" id="p-bubble-user">Oi</article>
        <article class="bubble bubble--assistant" id="p-bubble-assistant">Resposta</article>
        <pre class="markdown-code-block" id="p-code-block"><code>const x = 1</code></pre>
        <section class="activity-card" id="p-tool-card">Ferramenta</section>
      </div>
      <div class="samples">
        <button type="button" class="button" id="p-button">Normal</button>
        <button type="button" class="button button--primary" id="p-button-primary">Primário</button>
        <button type="button" class="orin-pc-btn orin-pc-btn--danger" id="p-button-danger">Perigo</button>
        <button type="button" class="icon-button" id="p-icon-button">I</button>
        <button type="button" class="unified-hub__segmented-btn" id="p-tab">Aba</button>
        <button type="button" class="unified-hub__segmented-btn is-active" id="p-tab-active" aria-selected="true">Ativa</button>
        <button type="button" class="chip" id="p-chip">Chip</button>
        <button type="button" class="pulse-studio__chip is-active" id="p-chip-active" aria-pressed="true">Chip ativo</button>
        <span class="status-label" id="p-badge">Badge</span>
        <span class="pulse-badge pulse-badge--danger" id="p-badge-danger">Erro</span>
        <span class="status-label status-label--danger" id="p-status-danger">Erro status</span>
        <article class="provider-card" id="p-card">Card</article>
        <input type="text" class="unified-hub__input" id="p-field" value="campo" />
        <div class="palette" id="p-modal">Modal</div>
        <div class="orin-glass-popover" id="p-popover">Popover</div>
        <div class="orin-mascot" id="p-mascot">Mascote</div>
      </div>
    </main>
  </div>
`

async function renderAndRead(browser, { compiled, cssText, stateClass }) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
  const attrs = Object.entries(compiled.attributes)
    .map(([k, v]) => `${k}="${v}"`)
    .join(' ')
  const bodyHtml = stateClass
    ? SAMPLE_HTML.replace(/(id="p-[a-z0-9-]+")/g, (m) => m).replace(
        /(<(?:div|aside|header|article|pre|section|button|span|input)\b[^>]*class=")([^"]*)("[^>]*id="p-)/g,
        `$1$2 ${stateClass}$3`,
      )
    : SAMPLE_HTML

  await page.setContent(`<!doctype html>
    <html ${attrs} data-theme="${compiled.colorScheme}" data-accent="violet" data-glass="standard">
      <head>
        <style id="app-css">${cssText} *,*::before,*::after{transition:none!important;animation:none!important}</style>
        <style id="orin-custom-theme">${compiled.css}</style>
        <style id="lazy-late-css">
          :root, [data-theme="${compiled.colorScheme}"] { --orin-accent: #ff00ff; --orin-border-w: 1px; }
          [data-theme="${compiled.colorScheme}"][data-accent="violet"] { --orin-accent: #ff00ff; }
        </style>
      </head>
      <body>${bodyHtml}</body>
    </html>`)

  const result = await page.evaluate((partIds) => {
    const rootStyle = getComputedStyle(document.documentElement)
    const sides = ['top', 'right', 'bottom', 'left']
    const read = (id) => {
      const el = document.getElementById(id)
      if (!el) return null
      const s = getComputedStyle(el)
      return {
        bg: s.backgroundColor,
        bgImage: s.backgroundImage,
        color: s.color,
        radius: s.borderTopLeftRadius,
        borderWidths: sides.map((side) => s.getPropertyValue(`border-${side}-width`)),
        borderStyles: sides.map((side) => s.getPropertyValue(`border-${side}-style`)),
        borderColors: sides.map((side) => s.getPropertyValue(`border-${side}-color`)),
        shadow: s.boxShadow,
      }
    }
    const mascotEl = document.getElementById('p-mascot')
    const mascotStyle = mascotEl ? getComputedStyle(mascotEl) : null
    const els = {}
    for (const id of partIds) els[id] = read(id)
    return {
      tokens: {
        pageBg: rootStyle.getPropertyValue('--orin-page-bg').trim(),
        accent: rootStyle.getPropertyValue('--orin-accent').trim(),
        borderW: rootStyle.getPropertyValue('--orin-border-w').trim(),
        r8: rootStyle.getPropertyValue('--orin-r-8').trim(),
        mascotAccent: rootStyle.getPropertyValue('--orin-mascot-accent').trim(),
      },
      mascotResolvedAccent: mascotStyle ? mascotStyle.getPropertyValue('--orin-accent').trim() : '',
      els,
    }
  }, [
    ...PART_SPECS.map((s) => s.id),
    'p-button-danger',
    'p-badge-danger',
    'p-status-danger',
    'p-tab-active',
    'p-chip-active',
  ])

  await page.close()
  return result
}

let browser
try {
  browser = await chromium.launch({ channel: 'msedge' })
} catch {
  browser = await chromium.launch()
}

const failures = []
const stateCss = asStateClass(appCss)

try {
  for (const variant of ['dark', 'light']) {
    const compileOpts = {
      id: 'prova-2d',
      assets: {},
      assetUrl: (name) => `/v1/themes/prova-2d/assets/${name}`,
      fixContrast: true,
    }
    const compiled = compileTheme(FULL_THEME, variant, 'chat', compileOpts)
    const baselineNoParts = compileTheme({ ...FULL_THEME, parts: undefined }, variant, 'chat', compileOpts)

    const [report, baseline] = await Promise.all([
      renderAndRead(browser, { compiled, cssText: appCss, stateClass: null }),
      renderAndRead(browser, { compiled: baselineNoParts, cssText: appCss, stateClass: null }),
    ])

    // 1. Tokens vencem CSS tardio
    if (report.tokens.accent.toLowerCase() === '#ff00ff') {
      failures.push(`[${variant}] --orin-accent perdeu para CSS sob demanda tardio`)
    }
    if (report.tokens.borderW !== '2px') {
      failures.push(`[${variant}] --orin-border-w esperado 2px, recebido ${report.tokens.borderW}`)
    }
    if (report.tokens.r8 !== '12px') {
      failures.push(`[${variant}] --orin-r-8 esperado 12px (8 * 1.5), recebido ${report.tokens.r8}`)
    }
    if (variant === 'light') {
      if (!report.tokens.mascotAccent) {
        failures.push(`[${variant}] --orin-mascot-accent não foi emitido na variante light`)
      } else if (report.mascotResolvedAccent.toLowerCase() === '#b4a4ef') {
        failures.push(`[${variant}] .orin-mascot manteve lavanda fixo (#b4a4ef) em vez de seguir o acento do tema`)
      }
    }

    // 2. Tabela das 18 peças (base: bg, color, border, radius, shadow)
    for (const spec of PART_SPECS) {
      const actual = report.els[spec.id]
      if (!actual) {
        failures.push(`[${variant}] elemento ${spec.id} (${spec.part}) ausente`)
        continue
      }
      if (actual.bg !== rgbFromHex(spec.bg)) {
        failures.push(`[${variant}] peça ${spec.part} bg esperado ${rgbFromHex(spec.bg)}, recebido ${actual.bg}`)
      }
      if (actual.color !== rgbFromHex(spec.color)) {
        failures.push(`[${variant}] peça ${spec.part} color esperado ${rgbFromHex(spec.color)}, recebido ${actual.color}`)
      }
      if (spec.radius !== null && actual.radius !== `${spec.radius}px`) {
        failures.push(`[${variant}] peça ${spec.part} radius esperado ${spec.radius}px, recebido ${actual.radius}`)
      }
      if (spec.border !== null) {
        const expectedBorderRgb = rgbFromHex(spec.border)
        if (!actual.borderColors.includes(expectedBorderRgb)) {
          failures.push(`[${variant}] peça ${spec.part} border-color esperado ${expectedBorderRgb}, recebido [${actual.borderColors.join(', ')}]`)
        }
        if (!actual.borderWidths.includes('2px')) {
          failures.push(`[${variant}] peça ${spec.part} border-width esperado 2px, recebido [${actual.borderWidths.join(', ')}]`)
        }
        if (!actual.borderStyles.includes('solid')) {
          failures.push(`[${variant}] peça ${spec.part} border-style esperado solid, recebido [${actual.borderStyles.join(', ')}]`)
        }
      }
      if (spec.shadow !== null) {
        const expectedShadowRgb = rgbFromHex(spec.shadow)
        if (!actual.shadow.includes(expectedShadowRgb)) {
          failures.push(`[${variant}] peça ${spec.part} shadow esperado conter ${expectedShadowRgb}, recebido ${actual.shadow}`)
        }
      }
    }

    // 3. Perigo e selecionado comparados contra o valor ORIGINAL sem tema de peças (e distintos da peça base)
    const preservedChecks = [
      { id: 'p-button-danger', baseId: 'p-button', label: 'orin-pc-btn--danger', checkBg: true },
      { id: 'p-badge-danger', baseId: 'p-badge', label: 'pulse-badge--danger', checkBg: true },
      { id: 'p-status-danger', baseId: 'p-badge', label: 'status-label--danger', checkBg: false },
      { id: 'p-tab-active', baseId: 'p-tab', label: 'tab.is-active', checkBg: true },
      { id: 'p-chip-active', baseId: 'p-chip', label: 'pulse-studio__chip.is-active', checkBg: true },
    ]
    for (const check of preservedChecks) {
      const actual = report.els[check.id]
      const orig = baseline.els[check.id]
      const baseEl = report.els[check.baseId]
      if (!actual || !orig || !baseEl) {
        failures.push(`[${variant}] elemento ausente para ${check.label}`)
        continue
      }
      const bgChanged = check.checkBg && actual.bg !== orig.bg
      if (bgChanged || actual.color !== orig.color || actual.borderColors.join(',') !== orig.borderColors.join(',')) {
        failures.push(
          `[${variant}] ${check.label} perdeu valor original sem peças: esperado bg=${orig.bg} color=${orig.color} border=${orig.borderColors[0]}, recebido bg=${actual.bg} color=${actual.color} border=${actual.borderColors[0]}`,
        )
      }
      if (actual.bg === baseEl.bg && actual.color === baseEl.color && actual.borderColors.join(',') === baseEl.borderColors.join(',')) {
        failures.push(`[${variant}] ${check.label} ficou indistinguível da peça base (${check.baseId})`)
      }
    }

    // 4. Todos os estados de PART_STATES (hover, active, focus, disabled)
    for (const state of ['hover', 'active', 'focus', 'disabled']) {
      const stReport = await renderAndRead(browser, {
        compiled,
        cssText: stateCss,
        stateClass: CLASSES_BY_STATE[state],
      })
      for (const spec of PART_SPECS) {
        const allowedStates = PART_STATES[spec.part] ?? []
        if (!allowedStates.includes(state)) continue
        const stDef = FULL_PARTS[spec.part]?.states?.[state]
        if (!stDef) continue
        const actual = stReport.els[spec.id]
        if (!actual) {
          failures.push(`[${variant}:${state}] elemento ${spec.id} ausente`)
          continue
        }
        if (stDef.background && actual.bg !== rgbFromHex(stDef.background)) {
          failures.push(`[${variant}:${state}] ${spec.part} bg esperado ${rgbFromHex(stDef.background)}, recebido ${actual.bg}`)
        }
        if (stDef.color && actual.color !== rgbFromHex(stDef.color)) {
          failures.push(`[${variant}:${state}] ${spec.part} color esperado ${rgbFromHex(stDef.color)}, recebido ${actual.color}`)
        }
        if (state !== 'focus' || FOCUS_SUFFIXES.includes('border-color')) {
          if (stDef.borderColor && !actual.borderColors.includes(rgbFromHex(stDef.borderColor))) {
            failures.push(
              `[${variant}:${state}] ${spec.part} border-color esperado ${rgbFromHex(stDef.borderColor)}, recebido [${actual.borderColors.join(', ')}]`,
            )
          }
        }
        if (state !== 'focus' || FOCUS_SUFFIXES.includes('shadow')) {
          if (stDef.shadow && !actual.shadow.includes(rgbFromHex(stDef.shadow[0].color))) {
            failures.push(
              `[${variant}:${state}] ${spec.part} shadow esperado conter ${rgbFromHex(stDef.shadow[0].color)}, recebido ${actual.shadow}`,
            )
          }
        }
      }
    }
  }
} finally {
  await browser.close()
}

if (failures.length > 0) {
  for (const f of failures) console.error('FAIL:', f)
  process.exitCode = 1
} else {
  const totalStates = Object.values(PART_STATES).reduce((acc, list) => acc + list.length, 0)
  console.log(`theme-wins OK: 18 peças x2 variantes (bg, cor, borda, raio, sombra), ${totalStates} estados PART_STATES, mascote light e 5 preservados idênticos ao original.`)
}
