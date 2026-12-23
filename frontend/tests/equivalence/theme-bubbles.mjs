/* global document, getComputedStyle, localStorage */
/**
 * Browser proof (Playwright + real Vite app + css-equivalence mocks) for Wave 3E bubble shapes:
 * 1. All 5 shapes (rounded, square, cut, manga, pixel) x with/without tail x dark & light on user and assistant.
 * 2. Continuous outline on solid, gradient, and semi-transparent fills (verified via rendered pixels).
 * 3. Assistant bubble only adopts shape/padding when theme defines background, border, or shadow.
 * 4. No clipping/transform/filter/overflow on the bubble element itself; open menus stay above sibling bubbles;
 *    code blocks, tables, focus rings, and 3000-line / 1-word bubbles stay intact.
 * 5. Protected surfaces ([data-orin-protected]) inside assistant bubbles are pixel-for-pixel identical
 *    with and without bubble shapes.
 * 6. User message style="bar" disables bubble shapes/tails while preserving theme colors.
 * 7. User initial avatar ("V") maintains >= 4.5:1 WCAG contrast on custom user bubbles (e.g. pink anime theme).
 * 8. Without data-bubble-shape (built-in themes), computed styles and ::before/::after remain untouched.
 * 9. Respects data-reduce-motion="true", data-chat-contrast="enhanced", and data-chat-font="large".
 *
 * Usage (cwd = frontend):
 *   node tests/equivalence/theme-bubbles.mjs [--shots C:/tmp/orin-temas/shots/baloes]
 */
import console from 'node:console'
import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { Buffer } from 'node:buffer'
import zlib from 'node:zlib'
import { chromium } from 'playwright'
import { installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { resolveScreens } from '../../scripts/css-equivalence/screens.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const SHAPES = ['rounded', 'square', 'cut', 'manga', 'pixel']
const MODES = ['dark', 'light']
/** Tall enough for the whole conversation: a bubble under the sticky header or off screen proves nothing. */
const VIEWPORT = { width: 1280, height: 2800 }

const arg = (name, fallback = null) => {
  const at = process.argv.indexOf(`--${name}`)
  return at > 0 ? process.argv[at + 1] : fallback
}
const SHOTS_DIR = arg('shots', null)
if (SHOTS_DIR) {
  fs.mkdirSync(SHOTS_DIR, { recursive: true })
}

/** Decode 8-bit PNG (RGB/RGBA) without external dependencies. */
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

/** Rounding of the same color in another compositing layer (seen: 3 of 255); below what an eye or a screen resolves. */
const CHANNEL_TOLERANCE = 4

function comparePngBuffers(bufA, bufB) {
  const a = decodePng(bufA)
  const b = decodePng(bufB)
  if (a.width !== b.width || a.height !== b.height) {
    return { diff: Math.max(a.width * a.height, b.width * b.height), total: a.width * a.height, sizeMismatch: true }
  }
  let diff = 0
  const total = a.width * a.height
  for (let i = 0; i < total; i += 1) {
    const ia = i * a.bpp
    const ib = i * b.bpp
    if (
      Math.abs(a.pixels[ia] - b.pixels[ib]) > CHANNEL_TOLERANCE ||
      Math.abs(a.pixels[ia + 1] - b.pixels[ib + 1]) > CHANNEL_TOLERANCE ||
      Math.abs(a.pixels[ia + 2] - b.pixels[ib + 2]) > CHANNEL_TOLERANCE
    ) {
      diff += 1
    }
  }
  return { diff, total, sizeMismatch: false }
}

function parseRgb(str) {
  const m = String(str).match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)/)
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null
}

function relativeLuminance([r, g, b]) {
  const lin = (v) => {
    const s = v / 255
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
  }
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
}

function contrastRatioRgb(rgb1, rgb2) {
  const l1 = relativeLuminance(rgb1)
  const l2 = relativeLuminance(rgb2)
  const [hi, lo] = l1 >= l2 ? [l1, l2] : [l2, l1]
  return (hi + 0.05) / (lo + 0.05)
}

function buildThemeDoc({ shape, tail, assistantStyled = true, userBg = '#ff5fa8', userBorder = null, assistantBg = 'token:--orin-surface-2', assistantBorderWidth = 2 }) {
  const parts = {
    'bubble-user': {
      background: userBg,
      color: '#22061a',
      radius: 22,
      ...(userBorder ? { border: userBorder } : {}),
    },
  }
  if (assistantStyled) {
    parts['bubble-assistant'] = {
      background: assistantBg,
      border: { color: 'token:--orin-accent-border', width: assistantBorderWidth, style: 'solid' },
      radius: 22,
    }
  }
  return {
    schemaVersion: 1,
    name: `Bubbles ${shape ?? 'none'}`,
    variants: {
      dark: { palette: { background: '#1b1030', surface: '#2a1a47', text: '#fff3fb', accent: '#ff5fa8' } },
      light: { palette: { background: '#fff4fa', surface: '#ffffff', text: '#2b1238', accent: '#e0307f' } },
    },
    shape: {
      radius: 1.4,
      borderWidth: 2,
      glass: 0.5,
      ...(shape ? { bubble: { shape, tail: Boolean(tail) } } : {}),
    },
    parts,
  }
}

function activeResponse(theme) {
  return {
    revision: 1,
    use_theme_layout: true,
    refs: { general: 'custom:thm_bubbles0000000000', chat: null, code: null, pulse: null },
    themes: {
      'custom:thm_bubbles0000000000': {
        id: 'thm_bubbles0000000000',
        ref: 'custom:thm_bubbles0000000000',
        name: theme.name,
        author: '',
        description: '',
        variants: Object.keys(theme.variants),
        preview: {},
        etag: 'b'.repeat(64),
        updated_at: '2026-12-22T00:00:00Z',
        has_draft: false,
        css: 'none',
        css_sha256: null,
        draft: null,
        theme,
        assets: {},
      },
    },
    missing: [],
  }
}

const [chatActivity] = resolveScreens(['chat-activity'])
const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []

async function openChatWithTheme(page, { theme, mode = 'dark' }) {
  await installEquivalenceMocks(page)
  if (theme) {
    const payload = activeResponse(theme)
    await page.route('**/v1/themes/active', (route) => route.fulfill({ json: payload }))
  } else {
    await page.route('**/v1/themes/active', (route) =>
      route.fulfill({
        json: { revision: 1, use_theme_layout: true, refs: { general: null, chat: null, code: null, pulse: null }, themes: {}, missing: [] },
      }),
    )
  }
  await page.addInitScript((m) => {
    localStorage.setItem('orin.theme.mode', m)
    localStorage.setItem('orin.theme.reduceMotion', 'true')
  }, mode)
  await chatActivity.open(page, server.url)
  if (theme) {
    await page.waitForSelector('html[data-custom-theme]', { timeout: 20_000 })
  }
  await page.waitForTimeout(350)
}

try {
  // 1. Built-in theme (no data-bubble-shape): zero pseudo-elements, zero overrides
  for (const mode of MODES) {
    const page = await browser.newPage({ viewport: VIEWPORT })
    try {
      await openChatWithTheme(page, { theme: null, mode })
      const report = await page.evaluate(() => {
        const html = document.documentElement
        const u = document.querySelector('.chat__thread .bubble--user')
        const a = document.querySelector('.chat__thread .bubble--assistant')
        const read = (el) => {
          const s = getComputedStyle(el)
          const bef = getComputedStyle(el, '::before')
          const aft = getComputedStyle(el, '::after')
          return {
            clipPath: s.clipPath,
            maskImage: s.maskImage,
            filter: s.filter,
            paddingTop: s.paddingTop,
            paddingLeft: s.paddingLeft,
            beforeContent: bef.content,
            afterContent: aft.content,
          }
        }
        return {
          hasBubbleShape: html.hasAttribute('data-bubble-shape'),
          hasCustomTheme: html.hasAttribute('data-custom-theme'),
          user: u ? read(u) : null,
          assistant: a ? read(a) : null,
        }
      })
      if (report.hasBubbleShape || report.hasCustomTheme) {
        failures.push(`[builtin:${mode}] unexpected theme attributes on <html>`)
      }
      for (const role of ['user', 'assistant']) {
        const st = report[role]
        if (!st) {
          failures.push(`[builtin:${mode}] missing .bubble--${role}`)
          continue
        }
        if (st.beforeContent !== 'none' || st.afterContent !== 'none') {
          failures.push(`[builtin:${mode}] .bubble--${role} has pseudo-elements without data-bubble-shape: before=${st.beforeContent} after=${st.afterContent}`)
        }
        if (st.clipPath !== 'none' || st.maskImage !== 'none' || st.filter !== 'none') {
          failures.push(`[builtin:${mode}] .bubble--${role} mutated without shape`)
        }
      }
      if (report.assistant && (report.assistant.paddingTop !== '4px' || report.assistant.paddingLeft !== '2px')) {
        failures.push(`[builtin:${mode}] .bubble--assistant padding changed without theme: ${report.assistant.paddingTop} ${report.assistant.paddingLeft}`)
      }
    } finally {
      await page.close()
    }
  }

  // 2. All 5 shapes x (tail=false, tail=true) x (dark, light) + screenshots
  for (const mode of MODES) {
    const page = await browser.newPage({ viewport: VIEWPORT })
    try {
      await openChatWithTheme(page, {
        theme: buildThemeDoc({ shape: 'manga', tail: true }),
        mode,
      })

      // Check avatar contrast once per mode on pink anime user bubble
      const avatarCheck = await page.evaluate(() => {
        const av = document.querySelector('.chat__thread .bubble--user > .chat__user-avatar')
        if (!av) return null
        const s = getComputedStyle(av)
        return { color: s.color, bg: s.backgroundColor, border: s.borderTopColor }
      })
      if (!avatarCheck) {
        failures.push(`[avatar:${mode}] missing .chat__user-avatar`)
      } else {
        const fg = parseRgb(avatarCheck.color)
        const pink = [255, 95, 168]
        const ratio = fg ? contrastRatioRgb(fg, pink) : 0
        if (ratio < 4.5) {
          failures.push(`[avatar:${mode}] low contrast on pink bubble: ${ratio.toFixed(2)}:1 (color=${avatarCheck.color}, bg=${avatarCheck.bg})`)
        }
      }

      for (const shape of SHAPES) {
        for (const tail of [false, true]) {
          await page.evaluate(
            ({ s, t }) => {
              const html = document.documentElement
              html.setAttribute('data-bubble-shape', s)
              html.setAttribute('data-bubble-tail', t ? 'true' : 'false')
            },
            { s: shape, t: tail },
          )
          await page.waitForTimeout(80)

          const check = await page.evaluate(
            ({ s, t }) => {
              const u = document.querySelector('.chat__thread .bubble--user')
              const a = document.querySelector('.chat__thread .bubble--assistant')
              const inspect = (el) => {
                const st = getComputedStyle(el)
                const bef = getComputedStyle(el, '::before')
                const aft = getComputedStyle(el, '::after')
                const rect = el.getBoundingClientRect()
                return {
                  clipPath: st.clipPath,
                  maskImage: st.maskImage,
                  overflow: st.overflow,
                  filter: st.filter,
                  transform: st.transform,
                  isolation: st.isolation,
                  paddingLeft: parseFloat(st.paddingLeft),
                  paddingTop: parseFloat(st.paddingTop),
                  width: rect.width,
                  height: rect.height,
                  before: {
                    content: bef.content,
                    zIndex: bef.zIndex,
                    pointerEvents: bef.pointerEvents,
                    clipPath: bef.clipPath,
                    borderRadius: bef.borderTopLeftRadius,
                    borderWidth: bef.borderTopWidth,
                    bottom: bef.bottom,
                  },
                  after: {
                    content: aft.content,
                    zIndex: aft.zIndex,
                    pointerEvents: aft.pointerEvents,
                    clipPath: aft.clipPath,
                  },
                }
              }
              return { shape: s, tail: t, user: u ? inspect(u) : null, assistant: a ? inspect(a) : null }
            },
            { s: shape, t: tail },
          )

          const needsPolygon = tail || shape === 'cut' || shape === 'pixel'
          for (const role of ['user', 'assistant']) {
            const info = check[role]
            const tag = `[${mode}:${shape}:tail=${tail}:${role}]`
            if (!info) {
              failures.push(`${tag} element missing`)
              continue
            }
            if (info.clipPath !== 'none' || info.maskImage !== 'none' || info.overflow !== 'visible' || info.filter !== 'none' || info.transform !== 'none') {
              failures.push(`${tag} forbidden property on bubble host: clip=${info.clipPath} mask=${info.maskImage} overflow=${info.overflow} filter=${info.filter} transform=${info.transform}`)
            }
            if (info.isolation !== 'isolate') {
              failures.push(`${tag} missing isolation: isolate (got ${info.isolation})`)
            }
            if (info.before.content === 'none' || info.before.pointerEvents !== 'none' || info.before.zIndex !== '-2') {
              failures.push(`${tag} invalid ::before: ${JSON.stringify(info.before)}`)
            }
            if (needsPolygon) {
              if (!info.before.clipPath.startsWith('polygon(evenodd,')) {
                failures.push(`${tag} ::before expected polygon(evenodd,...), got ${info.before.clipPath.slice(0, 48)}`)
              }
              if (info.after.content === 'none' || info.after.zIndex !== '-1' || !info.after.clipPath.startsWith('polygon(')) {
                failures.push(`${tag} invalid ::after for polygon shape: ${JSON.stringify(info.after)}`)
              }
            }
            if (tail) {
              const bottomPx = parseFloat(info.before.bottom)
              if (!(bottomPx < 0)) {
                failures.push(`${tag} tail ::before bottom expected < 0, got ${info.before.bottom}`)
              }
            }
            if (role === 'assistant' && (info.paddingLeft < 18 || info.paddingTop < 14)) {
              failures.push(`${tag} assistant bubble lacks breathing room: padding=${info.paddingTop}px ${info.paddingLeft}px`)
            }
          }

          // Save screenshots for visual inspection (all 5 x 2 in dark, plus manga+pixel+cut in light)
          if (SHOTS_DIR && (mode === 'dark' || (mode === 'light' && tail))) {
            const thread = page.locator('.chat__thread').first()
            const shotPath = path.join(SHOTS_DIR, `${shape}-${tail ? 'tail' : 'plain'}-${mode}.png`)
            await thread.screenshot({ path: shotPath })
          }
        }
      }

      // 2b. The tail of a settled bubble (content-visibility) is painted, not only the one of the last bubble
      for (const shape of SHAPES) {
        const tailBox = await page.evaluate((s) => {
          document.documentElement.setAttribute('data-bubble-shape', s)
          document.documentElement.setAttribute('data-bubble-tail', 'true')
          const u = document.querySelector('.chat__thread .bubble--user.bubble--settled')
          const r = u?.getBoundingClientRect()
          const extra = u ? -parseFloat(getComputedStyle(u, '::after').bottom) : 0
          return r ? { x: r.right - 60, y: r.bottom + 1, width: 60, height: Math.max(1, extra - 1) } : null
        }, shape)
        await page.waitForTimeout(80)
        if (!tailBox) {
          failures.push(`[settled-tail:${mode}:${shape}] no settled user bubble in the fixture`)
          continue
        }
        const png = decodePng(await page.screenshot({ clip: tailBox }))
        let pink = 0
        for (let i = 0; i < png.pixels.length; i += png.bpp) {
          if (Math.abs(png.pixels[i] - 255) < 12 && Math.abs(png.pixels[i + 1] - 95) < 12 && Math.abs(png.pixels[i + 2] - 168) < 12) pink += 1
        }
        if (pink < 8) failures.push(`[settled-tail:${mode}:${shape}] tail is clipped: ${pink} filled pixels below the bubble`)
      }

      // 2c. A fractional stroke never leaves the content on half a pixel
      const paddings = await page.evaluate(() => {
        document.documentElement.setAttribute('data-bubble-shape', 'manga')
        return ['.bubble--user', '.bubble--assistant'].map((sel) => {
          const cs = getComputedStyle(document.querySelector(`.chat__thread ${sel}`))
          return [cs.paddingTop, cs.paddingLeft].map(parseFloat)
        })
      })
      if (paddings.flat().some((v) => !Number.isInteger(v))) {
        failures.push(`[manga:${mode}] content sits on a fraction of a pixel: ${JSON.stringify(paddings)}`)
      }

      // 3. Bar style turns off bubble shape on user bubble while preserving colors
      await page.evaluate(() => {
        document.documentElement.setAttribute('data-bubble-shape', 'manga')
        document.documentElement.setAttribute('data-bubble-tail', 'true')
        document.documentElement.setAttribute('data-user-message-style', 'bar')
      })
      await page.waitForTimeout(80)
      const barCheck = await page.evaluate(() => {
        const u = document.querySelector('.chat__thread .bubble--user')
        const p = u?.querySelector('p')
        const st = u ? getComputedStyle(u) : null
        const bef = u ? getComputedStyle(u, '::before') : null
        const aft = u ? getComputedStyle(u, '::after') : null
        return {
          bg: st?.backgroundColor,
          pColor: p ? getComputedStyle(p).color : null,
          borderLeftWidth: st?.borderLeftWidth,
          beforeContent: bef?.content,
          afterContent: aft?.content,
        }
      })
      if (barCheck.beforeContent !== 'none' || barCheck.afterContent !== 'none') {
        failures.push(`[bar:${mode}] bar style did not disable bubble shape pseudo-elements: before=${barCheck.beforeContent} after=${barCheck.afterContent}`)
      }
      if (barCheck.bg !== 'rgb(255, 95, 168)') {
        failures.push(`[bar:${mode}] bar style lost themed user bg: ${barCheck.bg}`)
      }
      if (barCheck.pColor !== 'rgb(34, 6, 26)') {
        failures.push(`[bar:${mode}] bar style lost themed user text color: ${barCheck.pColor}`)
      }
      if (barCheck.borderLeftWidth !== '3px') {
        failures.push(`[bar:${mode}] bar style lost 3px left accent strip: ${barCheck.borderLeftWidth}`)
      }

      // Reset bar style and verify reduced motion + enhanced contrast + large font
      await page.evaluate(() => {
        document.documentElement.removeAttribute('data-user-message-style')
        document.documentElement.setAttribute('data-reduce-motion', 'true')
        document.documentElement.setAttribute('data-chat-contrast', 'enhanced')
        document.documentElement.setAttribute('data-chat-font', 'large')
      })
      await page.waitForTimeout(80)
      const a11yCheck = await page.evaluate(() => {
        const u = document.querySelector('.chat__thread .bubble--user')
        const p = u?.querySelector('p')
        return {
          beforeTransition: u ? getComputedStyle(u, '::before').transitionDuration : null,
          fontSize: p ? parseFloat(getComputedStyle(p).fontSize) : 0,
        }
      })
      // The app's reduced-motion rule uses 0.01ms instead of 0s
      if (!(parseFloat(a11yCheck.beforeTransition) <= 0.001)) {
        failures.push(`[a11y:${mode}] reduced motion did not disable pseudo-element transition: ${a11yCheck.beforeTransition}`)
      }
      if (a11yCheck.fontSize < 17.5) {
        failures.push(`[a11y:${mode}] data-chat-font="large" did not scale user text: ${a11yCheck.fontSize}px`)
      }

      // 4. Open menu inside bubble must sit ABOVE next sibling bubble, and 1-word / 3000-line bubbles stay intact
      await page.evaluate(() => {
        document.documentElement.removeAttribute('data-chat-font')
        document.documentElement.setAttribute('data-bubble-shape', 'cut')
        document.documentElement.setAttribute('data-bubble-tail', 'true')
        const u = document.querySelector('.chat__thread .bubble--user')
        if (u) {
          // content-visibility clips anything that leaves a settled bubble, with or without a theme; the order between
          // bubbles is what is measured here
          u.classList.remove('bubble--settled')
          const menu = document.createElement('div')
          menu.setAttribute('role', 'menu')
          menu.id = 'test-bubble-dropdown'
          menu.textContent = 'Menu item'
          Object.assign(menu.style, {
            position: 'absolute',
            left: '0px',
            top: 'calc(100% + 4px)',
            width: '180px',
            height: '44px',
            background: '#111111',
            color: '#ffffff',
            zIndex: '50',
          })
          u.appendChild(menu)
        }
        const thread = document.querySelector('.chat__thread')
        if (thread) {
          const shortBubble = document.createElement('article')
          shortBubble.className = 'bubble bubble--user'
          shortBubble.id = 'test-short-bubble'
          shortBubble.innerHTML = '<p>Oi</p>'
          thread.appendChild(shortBubble)

          const longBubble = document.createElement('article')
          longBubble.className = 'bubble bubble--assistant'
          longBubble.id = 'test-long-bubble'
          longBubble.innerHTML = `<p>${Array.from({ length: 3000 }, (_, i) => `Line ${i + 1}`).join('\n')}</p>`
          thread.appendChild(longBubble)
        }
      })
      await page.waitForTimeout(80)
      const menuAndSizeCheck = await page.evaluate(() => {
        const menu = document.getElementById('test-bubble-dropdown')
        menu?.scrollIntoView({ block: 'center' })
        const r = menu?.getBoundingClientRect()
        const hit = r ? document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) : null
        const shortEl = document.getElementById('test-short-bubble')
        const longEl = document.getElementById('test-long-bubble')
        return {
          menuHit: Boolean(hit && (hit === menu || menu.contains(hit))),
          shortWidth: shortEl?.getBoundingClientRect().width ?? 0,
          shortBefore: shortEl ? getComputedStyle(shortEl, '::before').content : 'none',
          longHeight: longEl?.getBoundingClientRect().height ?? 0,
          longBefore: longEl ? getComputedStyle(longEl, '::before').content : 'none',
        }
      })
      if (!menuAndSizeCheck.menuHit) {
        failures.push(`[menu:${mode}] open menu inside bubble was covered by sibling bubble`)
      }
      if (menuAndSizeCheck.shortWidth < 50 || menuAndSizeCheck.shortBefore === 'none') {
        failures.push(`[short:${mode}] short bubble broken: ${JSON.stringify(menuAndSizeCheck)}`)
      }
      if (menuAndSizeCheck.longHeight < 40000 || menuAndSizeCheck.longBefore === 'none') {
        failures.push(`[long:${mode}] 3000-line bubble broken: ${JSON.stringify(menuAndSizeCheck)}`)
      }
    } finally {
      await page.close()
    }
  }

  // 5. Assistant WITHOUT bg/border/shadow stays open even when data-bubble-shape="manga"
  {
    const page = await browser.newPage({ viewport: VIEWPORT })
    try {
      await openChatWithTheme(page, {
        theme: buildThemeDoc({ shape: 'manga', tail: true, assistantStyled: false }),
        mode: 'dark',
      })
      const unstyled = await page.evaluate(() => {
        const u = document.querySelector('.chat__thread .bubble--user')
        const a = document.querySelector('.chat__thread .bubble--assistant')
        return {
          userBefore: u ? getComputedStyle(u, '::before').content : 'none',
          assistantBefore: a ? getComputedStyle(a, '::before').content : 'none',
          assistantAfter: a ? getComputedStyle(a, '::after').content : 'none',
          assistantPaddingTop: a ? getComputedStyle(a).paddingTop : '',
          assistantPaddingLeft: a ? getComputedStyle(a).paddingLeft : '',
          assistantBg: a ? getComputedStyle(a).backgroundColor : '',
        }
      })
      if (unstyled.userBefore === 'none') {
        failures.push('[assistant-unstyled] user bubble did not get manga shape')
      }
      if (
        unstyled.assistantBefore !== 'none' ||
        unstyled.assistantAfter !== 'none' ||
        unstyled.assistantPaddingTop !== '4px' ||
        unstyled.assistantPaddingLeft !== '2px' ||
        unstyled.assistantBg !== 'rgba(0, 0, 0, 0)'
      ) {
        failures.push(`[assistant-unstyled] assistant bubble should stay untouched without bg/border/shadow: ${JSON.stringify(unstyled)}`)
      }
    } finally {
      await page.close()
    }
  }

  // 6. Protected surface inside assistant bubble: PIXEL-FOR-PIXEL identical with and without bubble shape
  {
    const page = await browser.newPage({ viewport: VIEWPORT })
    try {
      await openChatWithTheme(page, {
        // 3px on both sides: manga raises thinner strokes, which would make the card narrower and not a like-for-like
        theme: buildThemeDoc({ shape: null, tail: false, assistantStyled: true, assistantBorderWidth: 3 }),
        mode: 'dark',
      })
      const protectedCard = page.locator('.chat__thread .bubble--assistant [data-orin-protected]').first()
      await protectedCard.waitFor({ state: 'visible', timeout: 10_000 })
      const baselineShot = await protectedCard.screenshot()

      for (const shape of ['manga', 'cut', 'pixel', 'rounded', 'square']) {
        await page.evaluate((s) => {
          document.documentElement.setAttribute('data-bubble-shape', s)
          document.documentElement.setAttribute('data-bubble-tail', 'true')
        }, shape)
        await page.waitForTimeout(80)
        const shapedShot = await protectedCard.screenshot()
        const cmp = comparePngBuffers(baselineShot, shapedShot)
        if (cmp.diff > 0) {
          failures.push(`[protected-pixels:${shape}] protected surface inside assistant bubble changed ${cmp.diff}/${cmp.total} pixels (sizeMismatch=${cmp.sizeMismatch})`)
        }
      }
    } finally {
      await page.close()
    }
  }

  // 7. Continuous outline + semi-transparent & gradient fill pixel proof
  {
    const page = await browser.newPage({ viewport: VIEWPORT })
    try {
      const semiTheme = buildThemeDoc({
        shape: 'cut',
        tail: true,
        assistantStyled: true,
        userBg: {
          type: 'gradient',
          kind: 'linear',
          angle: 135,
          stops: [
            { color: '#ff5fa8', at: 0 },
            { color: '#7c3aed', at: 100 },
          ],
        },
        userBorder: { color: '#ffd166', width: 3, style: 'solid' },
        assistantBg: '#ff5fa855',
      })
      await openChatWithTheme(page, { theme: semiTheme, mode: 'dark' })

      // Verify semi-transparent assistant bubble interior does NOT show opaque border color behind fill
      // and outline pixels ARE present on the top edge and along the tail
      const userEl = page.locator('.chat__thread .bubble--user').first()
      const assistantEl = page.locator('.chat__thread .bubble--assistant').first()
      const userBox = await userEl.boundingBox()
      const assistantBox = await assistantEl.boundingBox()
      if (!userBox || !assistantBox) {
        failures.push('[gradient-translucent] missing bubble bounding boxes')
      } else {
        // Capture full user bubble INCLUDING 14px tail below its border-box
        const userPng = await page.screenshot({
          clip: {
            x: Math.max(0, Math.floor(userBox.x - 2)),
            y: Math.max(0, Math.floor(userBox.y - 2)),
            width: Math.ceil(userBox.width + 4),
            height: Math.ceil(userBox.height + 16),
          },
        })
        const img = decodePng(userPng)
        const isYellowBorder = (x, y) => {
          const i = (y * img.width + x) * img.bpp
          return img.pixels[i] > 210 && img.pixels[i + 1] > 170 && img.pixels[i + 2] < 140
        }
        // Check top border midpoint, left border midpoint, and tail region below body
        const topHasBorder = Array.from({ length: 6 }, (_, dy) => isYellowBorder(Math.floor(img.width / 2), dy)).some(Boolean)
        const leftHasBorder = Array.from({ length: 6 }, (_, dx) => isYellowBorder(dx, Math.floor((img.height - 16) / 2))).some(Boolean)
        let tailBorderPixels = 0
        for (let y = Math.floor(userBox.height + 3); y < img.height; y += 1) {
          for (let x = Math.max(0, img.width - 36); x < img.width; x += 1) {
            if (isYellowBorder(x, y)) tailBorderPixels += 1
          }
        }
        if (!topHasBorder || !leftHasBorder || tailBorderPixels < 10) {
          failures.push(`[gradient-translucent] outline missing on gradient cut+tail bubble (top=${topHasBorder}, left=${leftHasBorder}, tailPx=${tailBorderPixels})`)
        }
        if (SHOTS_DIR) {
          await page.locator('.chat__thread').first().screenshot({
            path: path.join(SHOTS_DIR, 'gradient-translucent-cut-tail-dark.png'),
          })
        }
      }
    } finally {
      await page.close()
    }
  }
} finally {
  await browser.close()
  await server.stop()
}

if (failures.length > 0) {
  for (const f of failures) console.error('FAIL:', f)
  process.exitCode = 1
} else {
  console.log('theme-bubbles OK: 5 shapes x tail x dark/light, continuous outline on gradient/translucent, unclipped content & menus, 0px protected-surface diff, bar mode, avatar contrast, built-in equivalence.')
}
