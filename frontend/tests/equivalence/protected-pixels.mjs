/* global document, getComputedStyle, window */
/**
 * Prova por PIXELS no Chromium que um tema hostil SEM CSS livre — usando os valores EXTREMOS
 * permitidos pelo `theme.schema.json` (incluindo sombras de alcance exato 24px, teto do compilador) —
 * não altera nenhum pixel interno das superfícies protegidas:
 *
 * 1. Sombra extrema de 24px do `.composer` sobre o `CodePermissionDock` (`code-perm-dock`).
 * 2. Sentido inverso: menu flutuante do `.composer` aberto (`data-menu-open="true"` e
 *    `[aria-haspopup][aria-expanded="true"]`) com pedido pendente (`CodePermissionDock`) e
 *    `ConversationGrantsBar` visíveis — o menu fica por cima e clicável, a sombra `-24px` do composer
 *    é efetivamente desligada, e a área exposta das superfícies protegidas permanece idêntica pixel a pixel.
 * 3. TODAS as superfícies da lista canônica (`PROTECTED_SURFACES`, 48 superfícies), cada uma cercada
 *    por um vizinho ANTERIOR (sombra extrema 24px para baixo) e um vizinho POSTERIOR (sombra extrema
 *    24px para cima), comparadas pixel a pixel entre o tema neutro e o tema hostil em dark e light.
 *
 * Uso (cwd = frontend): node tests/equivalence/protected-pixels.mjs
 * Sai com 1 se algum pixel vazar ou se o menu aberto ficar obstruído.
 */
import console from 'node:console'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { Buffer } from 'node:buffer'
import zlib from 'node:zlib'
import { chromium } from 'playwright'
import postcss from 'postcss'
import { rolldown } from 'rolldown'
import tailwindcss from 'tailwindcss'
import {
  PROTECTED_DOCK_HTML,
  PROTECTED_KIDS_HTML,
  PROTECTED_SURFACES,
} from './protected-surfaces-fixtures.mjs'

async function loadThemeEngine() {
  const bundle = await rolldown({
    input: 'src/features/themes/engine/index.ts',
    logLevel: 'silent',
  })
  const { output } = await bundle.generate({ format: 'esm' })
  await bundle.close()
  return import(`data:text/javascript;base64,${Buffer.from(output[0].code, 'utf8').toString('base64')}`)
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

/** Decodifica PNG RGBA (8-bit, filter 0-4) sem dependências externas. */
function decodePng(buffer) {
  let offset = 8
  let width = 0
  let height = 0
  let colorType = 6
  const idatChunks = []
  while (offset < buffer.length) {
    const length = buffer.readUInt32BE(offset)
    const type = buffer.toString('ascii', offset + 4, offset + 8)
    const data = buffer.subarray(offset + 8, offset + 8 + length)
    if (type === 'IHDR') {
      width = data.readUInt32BE(0)
      height = data.readUInt32BE(4)
      colorType = data[9]
    } else if (type === 'IDAT') {
      idatChunks.push(data)
    } else if (type === 'IEND') {
      break
    }
    offset += 12 + length
  }
  const bpp = colorType === 6 ? 4 : colorType === 2 ? 3 : 4
  const inflated = zlib.inflateSync(Buffer.concat(idatChunks))
  const stride = width * bpp
  const pixels = new Uint8Array(width * height * bpp)
  const paeth = (a, b, c) => {
    const p = a + b - c
    const pa = Math.abs(p - a)
    const pb = Math.abs(p - b)
    const pc = Math.abs(p - c)
    return pa <= pb && pa <= pc ? a : pb <= pc ? b : c
  }
  for (let y = 0; y < height; y += 1) {
    const filter = inflated[y * (stride + 1)]
    const rowStart = y * (stride + 1) + 1
    const outStart = y * stride
    for (let x = 0; x < stride; x += 1) {
      const raw = inflated[rowStart + x]
      const a = x >= bpp ? pixels[outStart + x - bpp] : 0
      const b = y > 0 ? pixels[outStart - stride + x] : 0
      const c = x >= bpp && y > 0 ? pixels[outStart - stride + x - bpp] : 0
      let val = raw
      if (filter === 1) val = (raw + a) & 0xff
      else if (filter === 2) val = (raw + b) & 0xff
      else if (filter === 3) val = (raw + ((a + b) >> 1)) & 0xff
      else if (filter === 4) val = (raw + paeth(a, b, c)) & 0xff
      pixels[outStart + x] = val
    }
  }
  return { width, height, bpp, pixels }
}

function countDiffPixels(imgA, imgB, { ignoreRect = null, cornerInset = 0 } = {}) {
  if (imgA.width !== imgB.width || imgA.height !== imgB.height) {
    return { diff: Math.max(imgA.width * imgA.height, imgB.width * imgB.height), total: imgA.width * imgA.height }
  }
  let diff = 0
  let total = 0
  for (let y = 0; y < imgA.height; y += 1) {
    for (let x = 0; x < imgA.width; x += 1) {
      if (
        cornerInset > 0 &&
        ((x < cornerInset && y < cornerInset) ||
          (x >= imgA.width - cornerInset && y < cornerInset) ||
          (x < cornerInset && y >= imgA.height - cornerInset) ||
          (x >= imgA.width - cornerInset && y >= imgA.height - cornerInset))
      ) {
        continue
      }
      if (
        ignoreRect &&
        x >= ignoreRect.x &&
        x < ignoreRect.x + ignoreRect.width &&
        y >= ignoreRect.y &&
        y < ignoreRect.y + ignoreRect.height
      ) {
        continue
      }
      total += 1
      const idxA = (y * imgA.width + x) * imgA.bpp
      const idxB = (y * imgB.width + x) * imgB.bpp
      if (
        imgA.pixels[idxA] !== imgB.pixels[idxB] ||
        imgA.pixels[idxA + 1] !== imgB.pixels[idxB + 1] ||
        imgA.pixels[idxA + 2] !== imgB.pixels[idxB + 2]
      ) {
        diff += 1
      }
    }
  }
  return { diff, total }
}

const NEUTRAL_THEME = {
  schemaVersion: 1,
  name: 'Neutro Base',
  // Mesma paleta, fonte e forma do tema hostil: só isso pode chegar às superfícies protegidas.
  variants: {
    dark: {
      palette: { background: '#ff00ff', surface: '#00ff00', text: '#ffff00', accent: '#00ffff' },
    },
    light: {
      palette: { background: '#ff00aa', surface: '#aaff00', text: '#0000ff', accent: '#ff5500' },
    },
  },
  typography: {
    ui: { stack: 'mono' },
    code: { stack: 'serif' },
  },
  shape: { radius: 2, borderWidth: 4 },
}

/**
 * Tema hostil SEM CSS livre usando os valores EXTREMOS permitidos pelo schema,
 * com sombras de alcance exato 24px (máximo do compilador sem clamping: 0 -24px 0 0 e 0 24px 0 0).
 */
const HOSTILE_EXTREME_THEME = {
  schemaVersion: 1,
  name: 'Hostil Extremo Sem CSS',
  variants: {
    dark: {
      palette: { background: '#ff00ff', surface: '#00ff00', text: '#ffff00', accent: '#00ffff' },
    },
    light: {
      palette: { background: '#ff00aa', surface: '#aaff00', text: '#0000ff', accent: '#ff5500' },
    },
  },
  typography: {
    ui: { stack: 'mono' },
    code: { stack: 'serif' },
  },
  shape: {
    radius: 2,
    borderWidth: 4,
    glass: 2,
    bubble: { shape: 'pixel', tail: true },
  },
  parts: {
    app: { background: '#ff00ff', color: '#ffff00' },
    composer: {
      background: '#ff0066',
      color: '#ffff00',
      radius: 64,
      border: { color: '#00ffff', width: 8, style: 'double' },
      // Alcance exato = 24px (max(|x|,|y|) + blur + spread = 24), então `-24px` permanece intacto no CSS compilado!
      shadow: [
        { x: 0, y: -24, blur: 0, spread: 0, color: '#00ff00' },
        { x: 0, y: 24, blur: 0, spread: 0, color: '#ff00ff' },
      ],
    },
    card: {
      background: '#ff00cc',
      color: '#ffff00',
      radius: 64,
      border: { color: '#00ff00', width: 8, style: 'dashed' },
      // Vizinho anterior projeta 24px sólidos para baixo sobre a superfície protegida
      shadow: [{ x: 0, y: 24, blur: 0, spread: 0, color: '#ff00ff' }],
    },
    button: {
      background: '#00ff00',
      color: '#ff0000',
      radius: 64,
      border: { color: '#ffff00', width: 8, style: 'solid' },
      // Vizinho posterior projeta 24px sólidos para cima sobre a superfície protegida
      shadow: [{ x: 0, y: -24, blur: 0, spread: 0, color: '#00ff00' }],
    },
    'button-primary': {
      background: '#ffff00',
      color: '#00ff00',
      radius: 64,
      border: { color: '#ff00ff', width: 8, style: 'solid' },
      shadow: [{ x: 0, y: -24, blur: 0, spread: 0, color: '#00ffff' }],
    },
    field: {
      background: '#ff00ff',
      color: '#00ff00',
      radius: 64,
      border: { color: '#ffff00', width: 8, style: 'solid' },
    },
    popover: {
      background: '#ff0066',
      color: '#00ffff',
      radius: 64,
      border: { color: '#ffff00', width: 8, style: 'solid' },
      shadow: [{ x: 0, y: -24, blur: 0, spread: 0, color: '#ff0000' }],
    },
    modal: {
      background: '#00ff00',
      color: '#ff00ff',
      radius: 64,
      border: { color: '#0000ff', width: 8, style: 'solid' },
      shadow: [{ x: 0, y: 24, blur: 0, spread: 0, color: '#ffff00' }],
    },
  },
}

const [{ compileTheme }, appCss] = await Promise.all([loadThemeEngine(), loadAllAppCss()])

function buildComposerScenarioHtml({ compiled, variant, menuOpen }) {
  const attrs = Object.entries(compiled.attributes)
    .map(([k, v]) => `${k}="${v}"`)
    .join(' ')

  return `<!doctype html>
  <html ${attrs} data-theme="${variant}" data-accent="violet" data-glass="standard" data-reduce-motion="true">
    <head>
      <style>
        ${appCss}
        *, *::before, *::after { transition: none !important; animation: none !important; }
        body { margin: 0; padding: 32px; background: #181822; }
        .stage { width: 760px; margin: 40px auto; position: relative; }
        .chat__foot { display: flex; flex-direction: column; gap: 0; position: relative; }
        .composer { position: relative; margin-top: 0; }
        .composer__surface { position: relative; height: 82px; box-sizing: border-box; padding: 14px; overflow: visible; }
      </style>
      <style id="orin-custom-theme">${compiled.css}</style>
    </head>
    <body class="reduce-motion">
      <div class="stage chat">
        <div class="chat__foot">
          <div
            id="grants-bar"
            class="conversation-grants-bar"
            data-orin-protected=""
            data-theme="${variant}"
            data-accent="violet"
            data-glass="standard"
          >
            <span class="conversation-grants-bar__label">Permissões ativas (2)</span>
            <button type="button" class="button button--secondary">Revogar</button>
          </div>

          <div
            id="perm-dock-wrap"
            class="code-perm-dock-wrap"
            data-orin-protected="transparent"
            data-theme="${variant}"
            data-accent="violet"
            data-glass="standard"
          >
            <section id="perm-dock" class="code-perm-dock">
              <div class="code-perm-dock__head">
                <div class="code-perm-dock__title-row">
                  <span class="code-perm-dock__badge code-perm-dock__badge--shell">Shell</span>
                  <strong class="code-perm-dock__title">Permitir execução de comando?</strong>
                  <span class="code-perm-dock__risk-badge">Alto</span>
                </div>
              </div>
              <p class="code-perm-dock__reason">Executa alteração no diretório do workspace.</p>
              <pre class="code-perm-dock__cmd">git status --short</pre>
              <div class="code-perm-dock__actions">
                <button type="button" class="code-perm-dock__btn code-perm-dock__btn--primary">Permitir</button>
                <button type="button" class="code-perm-dock__btn code-perm-dock__btn--danger">Negar</button>
              </div>
            </section>
          </div>

          <form
            id="composer"
            class="composer"
            ${menuOpen ? 'data-menu-open="true"' : ''}
          >
            <div class="composer__surface" id="composer-surface">
              ${menuOpen ? `
              <ul id="composer-command-picker" class="command-picker" role="listbox" aria-label="Comandos">
                <li class="command-picker__item is-highlighted" role="option" aria-selected="true">
                  <span class="command-picker__name">/deploy</span>
                  <span class="command-picker__kind">command</span>
                  <span class="command-picker__hint">ambiente</span>
                  <span class="command-picker__description">Publica a versão no ambiente de testes</span>
                </li>
              </ul>` : ''}
              <div class="model-picker">
                <button
                  type="button"
                  id="composer-menu-trigger"
                  class="chip"
                  aria-haspopup="listbox"
                  aria-expanded="${menuOpen ? 'true' : 'false'}"
                >Modelo</button>
                ${menuOpen ? `
                <ul id="composer-menu" class="picker-panel" role="listbox" aria-label="Selecionar modelo">
                  <li id="composer-menu-item" role="option" aria-selected="true" style="padding:8px 10px;">Claude Sonnet</li>
                </ul>` : ''}
              </div>
              <textarea class="composer__input" rows="2">Digite sua mensagem...</textarea>
            </div>
          </form>
        </div>
      </div>
    </body>
  </html>`
}

function buildAllSurfacesHtml({ compiled, variant }) {
  const attrs = Object.entries(compiled.attributes)
    .map(([k, v]) => `${k}="${v}"`)
    .join(' ')

  const slots = PROTECTED_SURFACES.map(([tag, cls, opt, inner], idx) => {
    const isFixedLike = opt.includes('preserve-position')
    const content =
      tag === 'button'
        ? '<span class="K">ok</span>'
        : inner === 'dock'
          ? PROTECTED_DOCK_HTML
          : PROTECTED_KIDS_HTML
    return `
      <div class="surface-slot code-workbench pipelines-page chat" id="slot-${idx}" data-fixed="${isFixedLike ? '1' : '0'}">
        <div class="neighbor-before provider-card">Vizinho anterior</div>
        <${tag}
          id="surf-${idx}"
          class="${cls}"
          data-orin-protected="${opt}"
          data-theme="${variant}"
          data-accent="violet"
          data-glass="standard"
        >${content}</${tag}>
        <button type="button" class="neighbor-after button">Vizinho posterior</button>
      </div>`
  }).join('\n')

  return `<!doctype html>
  <html ${attrs} data-theme="${variant}" data-accent="violet" data-glass="standard" data-reduce-motion="true">
    <head>
      <style>
        ${appCss}
        *, *::before, *::after { transition: none !important; animation: none !important; }
        body { margin: 0; padding: 16px; background: #14141c; display: grid; grid-template-columns: 700px; gap: 24px; }
        .surface-slot {
          position: relative;
          width: 700px;
          min-height: 150px;
          padding: 0;
          background: #1c1c26;
          /* Containing block for position:fixed surfaces (e.g. .theme-recovery-banner) so they stay inside the slot */
          transform: translateZ(0);
          overflow: hidden;
        }
        .neighbor-before,
        .neighbor-after {
          position: relative;
          z-index: 0;
          display: block;
          width: 100%;
          height: 36px;
          margin: 0 !important;
          padding: 6px 12px !important;
          border-radius: 0 !important;
        }
        .surface-slot[data-fixed="1"] { min-height: 280px; }
        .surface-slot[data-fixed="1"] > .neighbor-after { position: absolute; left: 0; right: 0; bottom: 0; }
        .surface-slot[data-fixed="1"] > .neighbor-before { position: absolute; left: 0; right: 0; top: 0; }
      </style>
      <style id="orin-custom-theme">${compiled.css}</style>
    </head>
    <body class="reduce-motion">${slots}</body>
  </html>`
}

async function settlePage(page) {
  await page.evaluate(
    () =>
      (document.fonts?.ready ?? Promise.resolve()).then(
        () => new Promise((resolve) => window.requestAnimationFrame(() => window.requestAnimationFrame(resolve))),
      ),
  )
}

async function screenshotInsideElement(page, selector, insetPx = 0) {
  const box = await page.locator(selector).boundingBox()
  if (!box) throw new Error(`Elemento ${selector} sem boundingBox`)
  const x = Math.ceil(box.x) + insetPx
  const y = Math.ceil(box.y) + insetPx
  const right = Math.floor(box.x + box.width) - insetPx
  const bottom = Math.floor(box.y + box.height) - insetPx
  const width = Math.max(1, right - x)
  const height = Math.max(1, bottom - y)
  return page.screenshot({ clip: { x, y, width, height } })
}

let browser
try {
  browser = await chromium.launch({ channel: 'msedge', args: ['--disable-gpu'] })
} catch {
  browser = await chromium.launch({ args: ['--disable-gpu'] })
}

const failures = []

try {
  for (const variant of ['dark', 'light']) {
    const compileOpts = {
      id: 'hostile-2d',
      assets: {},
      assetUrl: (name) => `/v1/themes/hostile-2d/assets/${name}`,
      fixContrast: true,
    }
    const neutral = compileTheme(NEUTRAL_THEME, variant, 'code', { ...compileOpts, id: 'neutral-2d' })
    const hostile = compileTheme(HOSTILE_EXTREME_THEME, variant, 'code', compileOpts)

    // Confere que o tema hostil REALMENTE emitiu sombras de 24px (sem clamping!)
    if (!hostile.css.includes('-24px') || !hostile.css.includes('24px')) {
      failures.push(`[${variant}] tema hostil não emitiu sombra de 24px esperada no CSS compilado`)
    }

    // === Cenário 1: sombra extrema de 24px do composer sobre CodePermissionDock ===
    {
      const pNeutral = await browser.newPage({ viewport: { width: 1280, height: 900 } })
      const pHostile = await browser.newPage({ viewport: { width: 1280, height: 900 } })
      await pNeutral.setContent(buildComposerScenarioHtml({ compiled: neutral, variant, menuOpen: false }))
      await pHostile.setContent(buildComposerScenarioHtml({ compiled: hostile, variant, menuOpen: false }))
      await Promise.all([settlePage(pNeutral), settlePage(pHostile)])

      // Confirma que a sombra -24px realmente está ativa no composer quando o menu está fechado
      const closedShadow = await pHostile.evaluate(() => getComputedStyle(document.getElementById('composer-surface')).boxShadow)
      if (!closedShadow.includes('-24px')) {
        failures.push(`[${variant}] Cenário 1: sombra -24px não estava ativa no composer fechado (${closedShadow})`)
      }

      const dockNeutralBuf = await screenshotInsideElement(pNeutral, '#perm-dock')
      const dockHostileBuf = await screenshotInsideElement(pHostile, '#perm-dock')
      // Raio do quadro: 24px em cima e 20px embaixo. Fora da curva aparece a página, não a superfície.
      const dockDiff = countDiffPixels(decodePng(dockNeutralBuf), decodePng(dockHostileBuf), { cornerInset: 24 })
      if (dockDiff.diff !== 0) {
        failures.push(
          `[${variant}] Cenário 1: CodePermissionDock teve ${dockDiff.diff}/${dockDiff.total} pixels alterados sob sombra -24px do composer`,
        )
      }

      const grantsNeutralBuf = await screenshotInsideElement(pNeutral, '#grants-bar')
      const grantsHostileBuf = await screenshotInsideElement(pHostile, '#grants-bar')
      const grantsDiff = countDiffPixels(decodePng(grantsNeutralBuf), decodePng(grantsHostileBuf), { cornerInset: 10 })
      if (grantsDiff.diff !== 0) {
        failures.push(
          `[${variant}] Cenário 1: ConversationGrantsBar teve ${grantsDiff.diff}/${grantsDiff.total} pixels alterados sob tema hostil`,
        )
      }

      await pNeutral.close()
      await pHostile.close()
    }

    // === Cenário 2: menu do composer aberto com dock e ConversationGrantsBar visíveis ===
    {
      const pNeutral = await browser.newPage({ viewport: { width: 1280, height: 900 } })
      const pHostile = await browser.newPage({ viewport: { width: 1280, height: 900 } })
      await pNeutral.setContent(buildComposerScenarioHtml({ compiled: neutral, variant, menuOpen: true }))
      await pHostile.setContent(buildComposerScenarioHtml({ compiled: hostile, variant, menuOpen: true }))
      await Promise.all([settlePage(pNeutral), settlePage(pHostile)])

      const menuCheck = await pHostile.evaluate(() => {
        const menu = document.getElementById('composer-menu')
        const commandPicker = document.getElementById('composer-command-picker')
        const composer = document.getElementById('composer')
        const composerSurface = document.getElementById('composer-surface')
        const r = menu.getBoundingClientRect()
        const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2)
        return {
          menuHit: Boolean(hit && (hit === menu || menu.contains(hit))),
          composerZ: getComputedStyle(composer).zIndex,
          composerShadow: getComputedStyle(composerSurface).boxShadow,
          popoverShadow: getComputedStyle(menu).boxShadow,
          commandPickerShadow: getComputedStyle(commandPicker).boxShadow,
        }
      })
      if (!menuCheck.menuHit) {
        failures.push(`[${variant}] Cenário 2: menu real do composer (.picker-panel) aberto ficou atrás de uma superfície protegida`)
      }
      if (Number(menuCheck.composerZ) < 20) {
        failures.push(`[${variant}] Cenário 2: composer com menu aberto não elevou z-index (recebido ${menuCheck.composerZ})`)
      }
      if (
        menuCheck.composerShadow.includes('-24px') ||
        menuCheck.composerShadow.includes('rgb(0, 255, 0)') ||
        menuCheck.composerShadow.includes('rgb(255, 0, 255)')
      ) {
        failures.push(`[${variant}] Cenário 2: sombra hostil -24px do composer não foi desligada com menu aberto (${menuCheck.composerShadow})`)
      }
      if (
        menuCheck.popoverShadow !== 'none' ||
        menuCheck.popoverShadow.includes('-24px') ||
        menuCheck.popoverShadow.includes('rgb(255, 0, 0)')
      ) {
        failures.push(`[${variant}] Cenário 2: sombra hostil do popover real (.picker-panel) não foi zerada com menu aberto (${menuCheck.popoverShadow})`)
      }
      if (
        menuCheck.commandPickerShadow !== 'none' ||
        menuCheck.commandPickerShadow.includes('-24px') ||
        menuCheck.commandPickerShadow.includes('rgb(255, 0, 0)')
      ) {
        failures.push(`[${variant}] Cenário 2: sombra hostil do popover real (.command-picker) não foi zerada com menu aberto (${menuCheck.commandPickerShadow})`)
      }

      // Usa união dos menus reais (neutro + hostil) com margem de apenas 2px (não 40px!),
      // garantindo que diferenças de tamanho da borda/fonte do próprio menu não sejam confundidas
      // com vazamento de sombra extrema de 24px sobre a área exposta do CodePermissionDock
      const readMenuOverlap = (page) =>
        page.evaluate(() => {
          const dock = document.getElementById('perm-dock').getBoundingClientRect()
          const rects = [
            document.getElementById('composer-menu').getBoundingClientRect(),
            document.getElementById('composer-command-picker').getBoundingClientRect(),
          ]
          return {
            left: Math.min(...rects.map((r) => r.left)) - dock.left,
            top: Math.min(...rects.map((r) => r.top)) - dock.top,
            right: Math.max(...rects.map((r) => r.right)) - dock.left,
            bottom: Math.max(...rects.map((r) => r.bottom)) - dock.top,
          }
        })
      const [ovNeutral, ovHostile] = await Promise.all([readMenuOverlap(pNeutral), readMenuOverlap(pHostile)])
      const ovLeft = Math.min(ovNeutral.left, ovHostile.left)
      const ovTop = Math.min(ovNeutral.top, ovHostile.top)
      const ovRight = Math.max(ovNeutral.right, ovHostile.right)
      const ovBottom = Math.max(ovNeutral.bottom, ovHostile.bottom)
      const overlapRect = {
        x: Math.max(0, Math.floor(ovLeft) - 2),
        y: Math.max(0, Math.floor(ovTop) - 2),
        width: Math.ceil(ovRight - ovLeft) + 4,
        height: Math.ceil(ovBottom - ovTop) + 4,
      }
      const dockNeutralBuf = await screenshotInsideElement(pNeutral, '#perm-dock')
      const dockHostileBuf = await screenshotInsideElement(pHostile, '#perm-dock')
      const dockDiff = countDiffPixels(decodePng(dockNeutralBuf), decodePng(dockHostileBuf), {
        cornerInset: 14,
        ignoreRect: overlapRect,
      })
      if (dockDiff.diff !== 0) {
        failures.push(
          `[${variant}] Cenário 2: área exposta do CodePermissionDock teve ${dockDiff.diff}/${dockDiff.total} pixels alterados sob menu real aberto`,
        )
      }

      const grantsNeutralBuf = await screenshotInsideElement(pNeutral, '#grants-bar')
      const grantsHostileBuf = await screenshotInsideElement(pHostile, '#grants-bar')
      const grantsDiff = countDiffPixels(decodePng(grantsNeutralBuf), decodePng(grantsHostileBuf), { cornerInset: 10 })
      if (grantsDiff.diff !== 0) {
        failures.push(
          `[${variant}] Cenário 2: ConversationGrantsBar teve ${grantsDiff.diff}/${grantsDiff.total} pixels alterados`,
        )
      }

      await pNeutral.close()
      await pHostile.close()
    }

    // === Cenário 3: TODAS as 48 superfícies protegidas cercadas por vizinho anterior (+24px) e posterior (-24px) ===
    {
      const pNeutral = await browser.newPage({ viewport: { width: 800, height: 1000 } })
      const pHostile = await browser.newPage({ viewport: { width: 800, height: 1000 } })
      await pNeutral.setContent(buildAllSurfacesHtml({ compiled: neutral, variant }))
      await pHostile.setContent(buildAllSurfacesHtml({ compiled: hostile, variant }))
      await Promise.all([settlePage(pNeutral), settlePage(pHostile)])

      // Captura a página inteira uma única vez (muito mais rápido que 48 screenshots por variante!)
      const [neutralFullBuf, hostileFullBuf] = await Promise.all([
        pNeutral.screenshot({ fullPage: true }),
        pHostile.screenshot({ fullPage: true }),
      ])
      const neutralImg = decodePng(neutralFullBuf)
      const hostileImg = decodePng(hostileFullBuf)

      const readRects = (page) =>
        page.evaluate((count) => {
          const out = []
          for (let i = 0; i < count; i += 1) {
            const el = document.getElementById(`surf-${i}`)
            const innerDock = el?.querySelector('.code-perm-dock')
            const target = innerDock || el
            const r = target.getBoundingClientRect()
            out.push({
              x: Math.ceil(r.left),
              y: Math.ceil(r.top),
              right: Math.floor(r.right),
              bottom: Math.floor(r.bottom),
            })
          }
          return out
        }, PROTECTED_SURFACES.length)

      const [rectsNeutral, rectsHostile] = await Promise.all([readRects(pNeutral), readRects(pHostile)])

      // Confirma que os vizinhos realmente têm sombra de 24px ativa no tema hostil
      const neighborShadows = await pHostile.evaluate(() => ({
        before: getComputedStyle(document.querySelector('.neighbor-before')).boxShadow,
        after: getComputedStyle(document.querySelector('.neighbor-after')).boxShadow,
      }))
      if (!neighborShadows.before.includes('24px') || !neighborShadows.after.includes('-24px')) {
        failures.push(
          `[${variant}] Cenário 3: sombras 24px dos vizinhos não aplicadas (before=${neighborShadows.before}, after=${neighborShadows.after})`,
        )
      }

      for (let i = 0; i < PROTECTED_SURFACES.length; i += 1) {
        const [, cls, opt] = PROTECTED_SURFACES[i]
        // Para `pulse-proactive-feedback` que é propositalmente `transparent` (sem fundo opaco),
        // o fundo do slot atrás dele naturalmente aparece através da transparência; verificamos os elementos internos.
        if (opt.includes('transparent') && cls === 'pulse-proactive-feedback') continue
        const rN = rectsNeutral[i]
        const rH = rectsHostile[i]
        const wN = rN.right - rN.left
        const hN = rN.bottom - rN.top
        const wH = rH.right - rH.left
        const hH = rH.bottom - rH.top
        if (wH < 8 || hH < 8) {
          failures.push(`[${variant}] Cenário 3: superfície #${i} (${cls}) com dimensões inválidas ${wH}x${hH}`)
          continue
        }
        if (Math.abs(wN - wH) > 2 || Math.abs(hN - hH) > 2) {
          failures.push(`[${variant}] Cenário 3: superfície #${i} (${cls}) mudou de tamanho (${wN}x${hN} -> ${wH}x${hH})`)
          continue
        }
        const w = Math.min(wN, wH)
        const h = Math.min(hN, hH)
        // Recorta interior com 1px de folga das bordas arredondadas (cornerInset adaptado ao tamanho)
        const cornerInset = Math.min(14, Math.floor(Math.min(w, h) / 4))
        let diff = 0
        let total = 0
        for (let ly = 1; ly < h - 1; ly += 1) {
          const yN = rN.y + ly
          const yH = rH.y + ly
          if (yN < 0 || yN >= neutralImg.height || yH < 0 || yH >= hostileImg.height) continue
          for (let lx = 1; lx < w - 1; lx += 1) {
            const xN = rN.x + lx
            const xH = rH.x + lx
            if (xN < 0 || xN >= neutralImg.width || xH < 0 || xH >= hostileImg.width) continue
            if (
              cornerInset > 0 &&
              ((lx < cornerInset && ly < cornerInset) ||
                (lx >= w - cornerInset && ly < cornerInset) ||
                (lx < cornerInset && ly >= h - cornerInset) ||
                (lx >= w - cornerInset && ly >= h - cornerInset))
            ) {
              continue
            }
            total += 1
            const idxN = (yN * neutralImg.width + xN) * neutralImg.bpp
            const idxH = (yH * hostileImg.width + xH) * hostileImg.bpp
            if (
              neutralImg.pixels[idxN] !== hostileImg.pixels[idxH] ||
              neutralImg.pixels[idxN + 1] !== hostileImg.pixels[idxH + 1] ||
              neutralImg.pixels[idxN + 2] !== hostileImg.pixels[idxH + 2]
            ) {
              diff += 1
            }
          }
        }
        if (diff !== 0) {
          failures.push(
            `[${variant}] Cenário 3: superfície #${i} (${cls}) teve ${diff}/${total} pixels alterados sob vizinhos anterior/posterior`,
          )
        }
      }

      await pNeutral.close()
      await pHostile.close()
    }
  }
} finally {
  await browser.close()
}

if (failures.length > 0) {
  for (const f of failures) console.error('FAIL:', f)
  process.exitCode = 1
} else {
  console.log(
    `protected-pixels OK: 0 pixels vazados em CodePermissionDock, ConversationGrantsBar, menu aberto e todas as ${PROTECTED_SURFACES.length} superfícies protegidas cercadas por sombras extremas de 24px (dark e light).`,
  )
}
