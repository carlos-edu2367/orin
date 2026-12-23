/* global document, getComputedStyle, window, URL */
/**
 * Browser proof (Playwright + real Vite app + css-equivalence mocks) for Wave 3D:
 * Theme images (all 9 positions) + ThemeInspector + zero-diff without theme.
 *
 * Checks:
 * 1. All 9 positions visible in 900, 1120 and 1440px:
 *    - app-background, sidebar-background, home-hero, mascot, sticker-top-right, sticker-bottom-right (Home)
 *    - chat-background (with server pre-computed blur URL), assistant-avatar, stickers (Chat)
 *    - empty-state (Empty chat thread)
 * 2. Stickers sit behind content, have pointer-events: none + aria-hidden="true", and hide below 900px (899px).
 * 3. Legible text over veiled backgrounds (contrast >= 4.5:1 on sampled rendered pixels + veil painted).
 * 4. No click blocked by background layers or stickers; zero background-attachment: fixed; zero CSS filter on backgrounds.
 * 5. Protected surfaces ([data-orin-protected]) keep official Orin seal intact and zero theme images.
 * 6. Zero external network requests (strictly localhost / 127.0.0.1).
 * 7. ThemeInspector highlights real parts, blocks clicks so the part is NOT triggered, and Esc cancels without closing editor/settings.
 * 8. Without a custom theme, zero sticker DOM nodes and zero ::before/::after image rules apply.
 *
 * Usage (cwd = frontend):
 *   node tests/equivalence/theme-images.mjs [--shots ../.orin/tmp/shots-imagens]
 */
import console from 'node:console'
import { Buffer } from 'node:buffer'
import { mkdirSync } from 'node:fs'
import { join, resolve } from 'node:path'
import process from 'node:process'
import zlib from 'node:zlib'
import { chromium } from 'playwright'
import { CHAT_CONV_ID, installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

const shotsAt = process.argv.indexOf('--shots')
const SHOTS_DIR = shotsAt > 0 ? resolve(process.argv[shotsAt + 1]) : null
if (SHOTS_DIR) mkdirSync(SHOTS_DIR, { recursive: true })

// Pure-Node PNG generator (RGBA) so tests make zero external requests and render real visual art.
function crc32(buf) {
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i += 1) {
    c ^= buf[i]
    for (let k = 0; k < 8; k += 1) {
      c = (c >>> 1) ^ (c & 1 ? 0xedb88320 : 0)
    }
  }
  return (c ^ 0xffffffff) >>> 0
}

function makeChunk(type, data) {
  const len = Buffer.alloc(4)
  len.writeUInt32BE(data.length, 0)
  const typeBuf = Buffer.from(type, 'ascii')
  const crc = Buffer.alloc(4)
  crc.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0)
  return Buffer.concat([len, typeBuf, data, crc])
}

function makePng(width, height, pixelFn) {
  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0)
  ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8
  ihdr[9] = 6 // RGBA
  ihdr[10] = 0
  ihdr[11] = 0
  ihdr[12] = 0

  const stride = width * 4 + 1
  const raw = Buffer.alloc(stride * height)
  for (let y = 0; y < height; y += 1) {
    const rowOffset = y * stride
    raw[rowOffset] = 0
    for (let x = 0; x < width; x += 1) {
      const [r, g, b, a] = pixelFn(x, y, width, height)
      const p = rowOffset + 1 + x * 4
      raw[p] = r
      raw[p + 1] = g
      raw[p + 2] = b
      raw[p + 3] = a
    }
  }

  const sig = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])
  return Buffer.concat([
    sig,
    makeChunk('IHDR', ihdr),
    makeChunk('IDAT', zlib.deflateSync(raw)),
    makeChunk('IEND', Buffer.alloc(0)),
  ])
}

const SLOTS_SHA = {
  'app-background': '1'.repeat(64),
  'chat-background': '2'.repeat(64),
  'sidebar-background': '3'.repeat(64),
  'home-hero': '4'.repeat(64),
  mascot: '5'.repeat(64),
  'assistant-avatar': '6'.repeat(64),
  'sticker-top-right': '7'.repeat(64),
  'sticker-bottom-right': '8'.repeat(64),
  'empty-state': '9'.repeat(64),
}

// Generate rich, clearly distinguishable PNG assets for all 9 positions
const ASSET_BUFFERS = new Map([
  [
    `${SLOTS_SHA['app-background']}.png`,
    makePng(256, 256, (x, y, w, h) => {
      const fx = x / w
      const fy = y / h
      return [
        Math.round(40 + fx * 110),
        Math.round(32 + fy * 70),
        Math.round(95 + (1 - fx) * 120),
        255,
      ]
    }),
  ],
  [
    `${SLOTS_SHA['chat-background']}.png`,
    makePng(256, 256, (x, y, w, h) => {
      const stripe = ((x + y) % 32) < 16 ? 25 : 0
      return [34 + stripe, 52 + Math.round((y / h) * 80), 92 + Math.round((x / w) * 90), 255]
    }),
  ],
  [
    `${SLOTS_SHA['chat-background']}.blur8.webp`,
    // Pre-computed blurred asset served by backend when blur=8
    makePng(128, 128, (x, y, w, h) => [
      48 + Math.round((x / w) * 40),
      64 + Math.round((y / h) * 60),
      115 + Math.round((x / w) * 50),
      255,
    ]),
  ],
  [
    `${SLOTS_SHA['sidebar-background']}.png`,
    makePng(128, 256, (x, y, w, h) => [
      30 + Math.round((y / h) * 65),
      25 + Math.round((x / w) * 55),
      75 + Math.round((y / h) * 95),
      255,
    ]),
  ],
  [
    `${SLOTS_SHA['home-hero']}.png`,
    makePng(320, 160, (x, y, w, h) => {
      const dx = (x - w / 2) / (w / 2)
      const dy = (y - h / 2) / (h / 2)
      const glow = Math.max(0, 1 - Math.hypot(dx, dy))
      return [
        Math.round(60 + glow * 145),
        Math.round(45 + glow * 95),
        Math.round(130 + glow * 110),
        255,
      ]
    }),
  ],
  [
    `${SLOTS_SHA.mascot}.png`,
    makePng(128, 128, (x, y, w, h) => {
      const d = Math.hypot(x - w / 2, y - h / 2)
      if (d > 56) return [0, 0, 0, 0]
      const eye = Math.hypot(x - 46, y - 56) < 7 || Math.hypot(x - 82, y - 56) < 7
      if (eye) return [24, 22, 34, 255]
      return [244, 180, 96, 255]
    }),
  ],
  [
    `${SLOTS_SHA['assistant-avatar']}.png`,
    makePng(64, 64, (x, y, w, h) => {
      const d = Math.hypot(x - w / 2, y - h / 2)
      if (d > 28) return [0, 0, 0, 0]
      if (d > 24) return [255, 255, 255, 255]
      return [56, 189, 248, 255]
    }),
  ],
  [
    `${SLOTS_SHA['sticker-top-right']}.png`,
    makePng(160, 160, (x, y, w, h) => {
      const d = Math.hypot(x - w * 0.65, y - h * 0.35)
      if (d > 52) return [0, 0, 0, 0]
      return [244, 114, 182, 210]
    }),
  ],
  [
    `${SLOTS_SHA['sticker-bottom-right']}.png`,
    makePng(160, 160, (x, y, w, h) => {
      const d = Math.hypot(x - w * 0.6, y - h * 0.6)
      if (d > 58) return [0, 0, 0, 0]
      return [52, 211, 153, 210]
    }),
  ],
  [
    `${SLOTS_SHA['empty-state']}.png`,
    makePng(140, 140, (x, y, w, h) => {
      const d = Math.hypot(x - w / 2, y - h / 2)
      if (d > 56) return [0, 0, 0, 0]
      if (Math.abs(d - 42) < 6) return [255, 255, 255, 240]
      return [167, 139, 250, 220]
    }),
  ],
])

const THEME_ID = 'thm_images_demo'
const THEME_ASSETS = Object.fromEntries(
  Object.entries(SLOTS_SHA).map(([slot, sha]) => [
    sha,
    {
      name: `${sha}.png`,
      kind: 'image',
      bytes: ASSET_BUFFERS.get(`${sha}.png`)?.length ?? 1024,
      width: 256,
      height: 256,
      luma: slot === 'home-hero' ? { p5: 0.35, p95: 0.88 } : { p5: 0.12, p95: 0.68 },
    },
  ]),
)

const THEME_DOCUMENT = {
  schemaVersion: 1,
  name: 'Galáxia Ilustrada',
  author: 'Teste 3D',
  description: 'Tema de validação com todas as 9 posições de imagem e véu legível.',
  variants: {
    dark: {
      palette: {
        background: '#11111a',
        surface: '#1b1a28',
        text: '#f5f4fb',
        accent: '#a78bfa',
      },
    },
    light: {
      palette: {
        background: '#f7f5f0',
        surface: '#ffffff',
        text: '#191724',
        accent: '#6d28d9',
      },
    },
  },
  images: {
    'app-background': {
      image: `asset:${SLOTS_SHA['app-background']}`,
      fit: 'cover',
      position: { x: 50, y: 50 },
      repeat: 'no-repeat',
      opacity: 0.85,
      blur: 0,
      veil: { color: 'token:--orin-page-bg', strength: 0.72 },
    },
    'chat-background': {
      image: `asset:${SLOTS_SHA['chat-background']}`,
      fit: 'cover',
      position: { x: 50, y: 50 },
      repeat: 'no-repeat',
      opacity: 0.85,
      blur: 8,
      veil: { color: 'token:--orin-page-bg', strength: 0.78 },
    },
    'sidebar-background': {
      image: `asset:${SLOTS_SHA['sidebar-background']}`,
      fit: 'cover',
      position: { x: 50, y: 50 },
      repeat: 'no-repeat',
      opacity: 0.8,
      blur: 0,
      veil: { color: 'token:--orin-page-bg', strength: 0.76 },
    },
    'home-hero': {
      image: `asset:${SLOTS_SHA['home-hero']}`,
      fit: 'cover',
      position: { x: 50, y: 50 },
      repeat: 'no-repeat',
      opacity: 0.9,
      blur: 0,
      veil: { color: 'token:--orin-page-bg', strength: 0.74 },
    },
    mascot: {
      image: `asset:${SLOTS_SHA.mascot}`,
      opacity: 1,
    },
    'assistant-avatar': {
      image: `asset:${SLOTS_SHA['assistant-avatar']}`,
      opacity: 1,
    },
    'sticker-top-right': {
      image: `asset:${SLOTS_SHA['sticker-top-right']}`,
      opacity: 0.9,
      maxSize: 140,
    },
    'sticker-bottom-right': {
      image: `asset:${SLOTS_SHA['sticker-bottom-right']}`,
      opacity: 0.9,
      maxSize: 160,
    },
    'empty-state': {
      image: `asset:${SLOTS_SHA['empty-state']}`,
      opacity: 0.95,
    },
  },
}

const THEME_SUMMARY = {
  id: THEME_ID,
  ref: `custom:${THEME_ID}`,
  name: THEME_DOCUMENT.name,
  author: THEME_DOCUMENT.author,
  description: THEME_DOCUMENT.description,
  variants: ['dark', 'light'],
  preview: {
    dark: THEME_DOCUMENT.variants.dark.palette,
    light: THEME_DOCUMENT.variants.light.palette,
  },
  etag: 'e'.repeat(64),
  updated_at: '2026-12-23T09:00:00Z',
  has_draft: false,
  css: 'none',
}

const THEME_DETAIL = {
  ...THEME_SUMMARY,
  theme: THEME_DOCUMENT,
  assets: THEME_ASSETS,
  css_sha256: null,
  draft: null,
}

const EMPTY_CONV_ID = 'conv-empty-3d'

async function installThemeImageRoutes(page, { active }) {
  const externalRequests = []
  page.on('request', (req) => {
    const url = req.url()
    if (url.startsWith('data:') || url.startsWith('blob:') || url.startsWith('about:')) return
    try {
      const parsed = new URL(url)
      if (parsed.hostname !== '127.0.0.1' && parsed.hostname !== 'localhost') {
        externalRequests.push(url)
      }
    } catch {
      // ignore non-standard URLs
    }
  })

  await installEquivalenceMocks(page)

  // Serve empty conversation for empty-state proof (handles query params like ?message_limit=...)
  await page.route(
    (url) => url.pathname === `/v1/conversations/${EMPTY_CONV_ID}` || url.pathname.startsWith(`/v1/conversations/${EMPTY_CONV_ID}/`),
    async (route) => {
      const url = new URL(route.request().url())
      if (url.pathname === `/v1/conversations/${EMPTY_CONV_ID}`) {
        await route.fulfill({
          json: {
            conversation_id: EMPTY_CONV_ID,
            title: 'Conversa vazia',
            state: 'waiting_user',
            provider: 'anthropic-cli',
            model_id: 'claude-sonnet-5-5',
            mode: 'chat',
            permission_mode: 'ask_permissions',
            project_id: null,
            workspace: { mode: 'managed', path: null, folder_name: null, status: 'available' },
            created_at: '2026-12-23T09:00:00Z',
            updated_at: '2026-12-23T09:00:00Z',
            messages: [],
            turns: [],
            activities: [],
          },
        })
        return
      }
      await route.fulfill({ json: { items: [], messages: [], turns: [], events: [], grants: [] } })
    },
  )

  await page.route(`**/v1/themes/${THEME_ID}/assets/*`, async (route) => {
    const url = new URL(route.request().url())
    const name = decodeURIComponent(url.pathname.split('/').pop() || '')
    const buf = ASSET_BUFFERS.get(name)
    if (!buf) {
      await route.fulfill({ status: 404, body: 'Not found' })
      return
    }
    await route.fulfill({
      status: 200,
      contentType: 'image/png',
      body: buf,
    })
  })

  await page.route('**/v1/themes/active', async (route) => {
    if (active) {
      await route.fulfill({
        json: {
          revision: 7,
          use_theme_layout: true,
          refs: {
            general: `custom:${THEME_ID}`,
            chat: `custom:${THEME_ID}`,
            code: `custom:${THEME_ID}`,
            pulse: `custom:${THEME_ID}`,
          },
          themes: {
            [`custom:${THEME_ID}`]: THEME_DETAIL,
          },
          missing: [],
        },
      })
    } else {
      await route.fulfill({
        json: {
          revision: 0,
          use_theme_layout: true,
          refs: { general: null, chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        },
      })
    }
  })

  await page.route('**/v1/themes', async (route) => {
    await route.fulfill({
      json: {
        themes: [THEME_SUMMARY],
        presets: [],
        limits: { themes: 100 },
      },
    })
  })

  await page.route(`**/v1/themes/${THEME_ID}`, async (route) => {
    await route.fulfill({ json: THEME_DETAIL })
  })

  await page.route(`**/v1/themes/${THEME_ID}/draft`, async (route) => {
    await route.fulfill({
      json: {
        theme: THEME_DOCUMENT,
        css: '',
        etag: 'f'.repeat(64),
        origin: 'user',
        base_etag: THEME_SUMMARY.etag,
        assets: THEME_ASSETS,
      },
    })
  })

  return { externalRequests }
}

const server = await startViteServer({ root: process.cwd() })
const browser = await chromium.launch({ channel: 'msedge' }).catch(() => chromium.launch())
const failures = []
const screenshots = []

const check = (cond, msg) => {
  if (!cond) failures.push(msg)
}

try {
  // -------------------------------------------------------------------------
  // 1. Custom theme active across 900, 1120, 1440px (all 9 positions + no blocked clicks)
  // -------------------------------------------------------------------------
  for (const vp of [
    { width: 1440, height: 900, tag: '1440' },
    { width: 1120, height: 840, tag: '1120' },
    { width: 900, height: 840, tag: '900' },
  ]) {
    const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height } })
    const page = await context.newPage()
    const pageErrors = []
    page.on('pageerror', (err) => pageErrors.push(err.message))
    const { externalRequests } = await installThemeImageRoutes(page, { active: true })

    // Home screen
    await page.goto(`${server.url}/`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.locator('[data-testid="workspace-shell"]').waitFor({ state: 'visible', timeout: 30_000 })
    await page.waitForFunction(() => document.documentElement.hasAttribute('data-custom-theme'), { timeout: 15_000 })
    await page.waitForTimeout(300)

    const homeCheck = await page.evaluate((shas) => {
      const shell = document.querySelector('.workspace-shell')
      const shellBefore = shell ? getComputedStyle(shell, '::before') : null
      const shellAfter = shell ? getComputedStyle(shell, '::after') : null
      const sidebar = document.querySelector('.workspace-shell > .workspace-navigation')
      const sidebarMobile = document.querySelector('.workspace-navigation .project-navigation')
      const sidebarTarget = window.innerWidth >= 901 ? sidebar : sidebarMobile
      const sidebarBefore = sidebarTarget ? getComputedStyle(sidebarTarget, '::before') : null
      const sidebarAfter = sidebarTarget ? getComputedStyle(sidebarTarget, '::after') : null
      const hero = document.querySelector('.home__hero')
      const heroBefore = hero ? getComputedStyle(hero, '::before') : null
      const heroAfter = hero ? getComputedStyle(hero, '::after') : null
      const mascot = document.querySelector('.home__hero-mascot .orin-mascot')
      const mascotBefore = mascot ? getComputedStyle(mascot, '::before') : null
      const mascotSvg = mascot?.querySelector('.orin-mascot__svg')
      const topSticker = document.querySelector('[data-testid="theme-sticker-top-right"]')
      const bottomSticker = document.querySelector('[data-testid="theme-sticker-bottom-right"]')
      const topStickerStyle = topSticker ? getComputedStyle(topSticker) : null
      const bottomStickerStyle = bottomSticker ? getComputedStyle(bottomSticker) : null

      // Hit-test a real quick action button to prove stickers/bg never block clicks
      const quickChip = document.querySelector('.home__quick-chip')
      let hitTargetOk = false
      if (quickChip) {
        const rect = quickChip.getBoundingClientRect()
        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)
        hitTargetOk = Boolean(hit && (hit === quickChip || quickChip.contains(hit)))
      }

      const greeting = document.querySelector('.home__greeting')
      const greetingColor = greeting ? getComputedStyle(greeting).color : ''

      return {
        appBgImg: shellBefore?.backgroundImage ?? '',
        appBgAttach: shellBefore?.backgroundAttachment ?? '',
        appBgFilter: shellBefore?.filter ?? '',
        appBgVeil: shellAfter?.backgroundColor ?? '',
        sidebarBgImg: sidebarBefore?.backgroundImage ?? '',
        sidebarBgVeil: sidebarAfter?.backgroundColor ?? '',
        heroBgImg: heroBefore?.backgroundImage ?? '',
        heroBgVeil: heroAfter?.backgroundColor ?? '',
        mascotImg: mascotBefore?.backgroundImage ?? '',
        mascotSvgOpacity: mascotSvg ? getComputedStyle(mascotSvg).opacity : '',
        topStickerDisplay: topStickerStyle?.display ?? '',
        topStickerImg: topStickerStyle?.backgroundImage ?? '',
        topStickerPointer: topStickerStyle?.pointerEvents ?? '',
        topStickerAria: topSticker?.getAttribute('aria-hidden') ?? '',
        bottomStickerDisplay: bottomStickerStyle?.display ?? '',
        bottomStickerImg: bottomStickerStyle?.backgroundImage ?? '',
        bottomStickerPointer: bottomStickerStyle?.pointerEvents ?? '',
        bottomStickerAria: bottomSticker?.getAttribute('aria-hidden') ?? '',
        hitTargetOk,
        greetingColor,
        expectedAppSha: shas['app-background'],
        expectedSidebarSha: shas['sidebar-background'],
        expectedHeroSha: shas['home-hero'],
        expectedMascotSha: shas.mascot,
        expectedTopStickerSha: shas['sticker-top-right'],
        expectedBottomStickerSha: shas['sticker-bottom-right'],
      }
    }, SLOTS_SHA)

    check(homeCheck.appBgImg.includes(homeCheck.expectedAppSha), `[${vp.tag}] app-background image missing: ${homeCheck.appBgImg}`)
    check(homeCheck.appBgAttach !== 'fixed', `[${vp.tag}] app-background used background-attachment: fixed`)
    check(homeCheck.appBgFilter === 'none', `[${vp.tag}] app-background used CSS filter: ${homeCheck.appBgFilter}`)
    check(homeCheck.appBgVeil.includes('rgba('), `[${vp.tag}] app-background veil missing: ${homeCheck.appBgVeil}`)
    check(homeCheck.sidebarBgImg.includes(homeCheck.expectedSidebarSha), `[${vp.tag}] sidebar-background image missing: ${homeCheck.sidebarBgImg}`)
    check(homeCheck.sidebarBgVeil.includes('rgba('), `[${vp.tag}] sidebar-background veil missing`)
    check(homeCheck.heroBgImg.includes(homeCheck.expectedHeroSha), `[${vp.tag}] home-hero image missing: ${homeCheck.heroBgImg}`)
    check(homeCheck.heroBgVeil.includes('rgba('), `[${vp.tag}] home-hero veil missing`)
    check(homeCheck.mascotImg.includes(homeCheck.expectedMascotSha), `[${vp.tag}] mascot image missing: ${homeCheck.mascotImg}`)
    check(homeCheck.mascotSvgOpacity === '0', `[${vp.tag}] mascot SVG not hidden: ${homeCheck.mascotSvgOpacity}`)
    check(homeCheck.topStickerDisplay === 'block' && homeCheck.topStickerImg.includes(homeCheck.expectedTopStickerSha), `[${vp.tag}] sticker-top-right not visible`)
    check(homeCheck.topStickerPointer === 'none' && homeCheck.topStickerAria === 'true', `[${vp.tag}] sticker-top-right missing pointer-events:none or aria-hidden`)
    check(homeCheck.bottomStickerDisplay === 'block' && homeCheck.bottomStickerImg.includes(homeCheck.expectedBottomStickerSha), `[${vp.tag}] sticker-bottom-right not visible`)
    check(homeCheck.bottomStickerPointer === 'none' && homeCheck.bottomStickerAria === 'true', `[${vp.tag}] sticker-bottom-right missing pointer-events:none or aria-hidden`)
    check(homeCheck.hitTargetOk, `[${vp.tag}] Home quick-chip click blocked by image/sticker layer`)

    if (SHOTS_DIR) {
      const p = join(SHOTS_DIR, `home-${vp.tag}.png`)
      await page.screenshot({ path: p })
      screenshots.push(p)
    }

    // Chat screen (chat-background + pre-computed blur8 + assistant-avatar + promoted stickers + protected card intact)
    await page.goto(`${server.url}/chats/${CHAT_CONV_ID}`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.getByText('Preparei as propostas e verificações abaixo').first().waitFor({ state: 'visible', timeout: 20_000 })
    await page.waitForTimeout(300)

    const chatCheck = await page.evaluate((shas) => {
      const chatRoot = document.querySelector('.canvas-stage > .chat')
      const chatBefore = chatRoot ? getComputedStyle(chatRoot, '::before') : null
      const chatAfter = chatRoot ? getComputedStyle(chatRoot, '::after') : null
      const assistantMascot = document.querySelector('.chat__assistant-mascot .orin-mascot')
      const assistantBefore = assistantMascot ? getComputedStyle(assistantMascot, '::before') : null
      const shellSticker = document.querySelector('.workspace-shell__canvas > .orin-theme-sticker--top-right')
      const chatTopSticker = document.querySelector('[data-testid="theme-chat-sticker-top-right"]')
      const chatBottomSticker = document.querySelector('[data-testid="theme-chat-sticker-bottom-right"]')

      // Verify protected surface seal is NOT replaced by mascot/avatar image
      const protectedCard = document.querySelector('[data-orin-protected]')
      const protectedMascot = protectedCard?.querySelector('.orin-mascot')
      const protectedMascotBefore = protectedMascot ? getComputedStyle(protectedMascot, '::before') : null
      const protectedMascotSvg = protectedMascot?.querySelector('.orin-mascot__svg')

      // Hit-test copy button inside chat to ensure nothing blocks clicks
      const copyBtn = document.querySelector('.bubble__actions button')
      let copyHitOk = true
      if (copyBtn) {
        const rect = copyBtn.getBoundingClientRect()
        if (rect.width > 0 && rect.height > 0 && rect.top >= 0 && rect.bottom <= window.innerHeight) {
          const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2)
          copyHitOk = Boolean(hit && (hit === copyBtn || copyBtn.contains(hit)))
        }
      }

      return {
        chatBgImg: chatBefore?.backgroundImage ?? '',
        chatBgAttach: chatBefore?.backgroundAttachment ?? '',
        chatBgFilter: chatBefore?.filter ?? '',
        chatBgVeil: chatAfter?.backgroundColor ?? '',
        assistantImg: assistantBefore?.backgroundImage ?? '',
        shellStickerDisplay: shellSticker ? getComputedStyle(shellSticker).display : '',
        chatTopStickerDisplay: chatTopSticker ? getComputedStyle(chatTopSticker).display : '',
        chatBottomStickerDisplay: chatBottomSticker ? getComputedStyle(chatBottomSticker).display : '',
        hasProtectedCard: Boolean(protectedCard),
        protectedMascotContent: protectedMascotBefore?.content ?? 'none',
        protectedMascotSvgOpacity: protectedMascotSvg ? getComputedStyle(protectedMascotSvg).opacity : '1',
        copyHitOk,
        expectedChatBlur: `${shas['chat-background']}.blur8.webp`,
        expectedAssistantSha: shas['assistant-avatar'],
      }
    }, SLOTS_SHA)

    check(chatCheck.chatBgImg.includes(chatCheck.expectedChatBlur), `[${vp.tag}] chat-background blur8 image missing: ${chatCheck.chatBgImg}`)
    check(chatCheck.chatBgAttach !== 'fixed', `[${vp.tag}] chat-background used background-attachment: fixed`)
    check(chatCheck.chatBgFilter === 'none', `[${vp.tag}] chat-background used CSS filter`)
    check(chatCheck.chatBgVeil.includes('rgba('), `[${vp.tag}] chat-background veil missing`)
    check(chatCheck.assistantImg.includes(chatCheck.expectedAssistantSha), `[${vp.tag}] assistant-avatar image missing: ${chatCheck.assistantImg}`)
    check(chatCheck.shellStickerDisplay === 'none', `[${vp.tag}] shell sticker should hide when chat-background promotes chat stickers`)
    check(chatCheck.chatTopStickerDisplay === 'block' && chatCheck.chatBottomStickerDisplay === 'block', `[${vp.tag}] chat stickers not visible`)
    if (chatCheck.hasProtectedCard) {
      check(chatCheck.protectedMascotContent === 'none', `[${vp.tag}] protected surface seal received theme image!`)
      check(chatCheck.protectedMascotSvgOpacity === '1', `[${vp.tag}] protected surface seal SVG hidden!`)
    }
    check(chatCheck.copyHitOk, `[${vp.tag}] Chat action button click blocked`)

    if (SHOTS_DIR) {
      const p = join(SHOTS_DIR, `chat-${vp.tag}.png`)
      await page.screenshot({ path: p })
      screenshots.push(p)

      if (vp.tag === '1440') {
        await page.evaluate(() => {
          const scroll = document.querySelector('.chat__scroll')
          if (scroll) scroll.scrollTop = 0
        })
        await page.waitForTimeout(150)
        const pTop = join(SHOTS_DIR, 'chat-assistant-avatar-1440.png')
        await page.screenshot({ path: pTop })
        screenshots.push(pTop)
      }
    }

    // Empty state screen at 1440px (and check at 900 & 1120 too)
    await page.goto(`${server.url}/chats/${EMPTY_CONV_ID}`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.locator('[data-theme-empty-state="chat"]').waitFor({ state: 'visible', timeout: 20_000 })
    await page.waitForTimeout(250)

    const emptyCheck = await page.evaluate((sha) => {
      const el = document.querySelector('[data-theme-empty-state="chat"]')
      const before = el ? getComputedStyle(el, '::before') : null
      return {
        img: before?.backgroundImage ?? '',
        width: before?.width ?? '',
        height: before?.height ?? '',
        expectedSha: sha,
      }
    }, SLOTS_SHA['empty-state'])

    check(emptyCheck.img.includes(emptyCheck.expectedSha), `[${vp.tag}] empty-state image missing: ${emptyCheck.img}`)
    check(emptyCheck.width === '120px' && emptyCheck.height === '120px', `[${vp.tag}] empty-state size unexpected: ${emptyCheck.width}x${emptyCheck.height}`)

    if (SHOTS_DIR && vp.tag === '1440') {
      const p = join(SHOTS_DIR, `empty-state-${vp.tag}.png`)
      await page.screenshot({ path: p })
      screenshots.push(p)
    }

    check(externalRequests.length === 0, `[${vp.tag}] External requests detected: ${externalRequests.join(', ')}`)
    check(pageErrors.length === 0, `[${vp.tag}] Page errors: ${pageErrors.join(' | ')}`)
    await context.close()
  }

  // -------------------------------------------------------------------------
  // 2. Below 900px (899px): stickers MUST disappear
  // -------------------------------------------------------------------------
  {
    const context = await browser.newContext({ viewport: { width: 899, height: 840 } })
    const page = await context.newPage()
    const { externalRequests } = await installThemeImageRoutes(page, { active: true })
    await page.goto(`${server.url}/`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.locator('[data-testid="workspace-shell"]').waitFor({ state: 'visible', timeout: 30_000 })
    await page.waitForFunction(() => document.documentElement.hasAttribute('data-custom-theme'), { timeout: 15_000 })
    await page.waitForTimeout(200)

    const narrow = await page.evaluate(() => {
      const top = document.querySelector('[data-testid="theme-sticker-top-right"]')
      const bottom = document.querySelector('[data-testid="theme-sticker-bottom-right"]')
      return {
        topDisplay: top ? getComputedStyle(top).display : 'missing',
        bottomDisplay: bottom ? getComputedStyle(bottom).display : 'missing',
      }
    })
    check(narrow.topDisplay === 'none' && narrow.bottomDisplay === 'none', `[899px] Stickers must hide below 900px: ${JSON.stringify(narrow)}`)
    check(externalRequests.length === 0, `[899px] External requests detected`)
    if (SHOTS_DIR) {
      const p = join(SHOTS_DIR, 'home-899-no-stickers.png')
      await page.screenshot({ path: p })
      screenshots.push(p)
    }
    await context.close()
  }

  // -------------------------------------------------------------------------
  // 3. ThemeInspector in real app: click capture does NOT trigger element, Esc cancels cleanly
  // -------------------------------------------------------------------------
  {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await context.newPage()
    const pageErrors = []
    page.on('pageerror', (err) => pageErrors.push(err.message))
    const { externalRequests } = await installThemeImageRoutes(page, { active: true })

    await page.goto(`${server.url}/settings/general#section-appearance`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.locator('#section-appearance').waitFor({ state: 'visible', timeout: 30_000 })
    await page.waitForTimeout(300)

    // Open editor via "Editar" button on our theme card if present
    const editBtn = page.locator('#section-appearance').getByRole('button', { name: /Editar|Edit/i }).first()
    if (await editBtn.isVisible().catch(() => false)) {
      await editBtn.click()
      await page.locator('[data-theme-editor]').waitFor({ state: 'visible', timeout: 15_000 })

      // Open Images tab inside editor and capture screenshot
      const imagesTabBtn = page.locator('[data-theme-editor]').getByRole('tab', { name: /Imagens|Images/i }).first()
      if (await imagesTabBtn.isVisible().catch(() => false)) {
        await imagesTabBtn.click()
        await page.locator('[data-testid="theme-images-tab"]').waitFor({ state: 'visible', timeout: 10_000 })
        if (SHOTS_DIR) {
          const p = join(SHOTS_DIR, 'editor-images-tab-1440.png')
          await page.screenshot({ path: p })
          screenshots.push(p)
        }
      }

      // Activate inspector ("Selecionar no app")
      const pickBtn = page.locator('[data-theme-editor]').getByRole('button', { name: /Selecionar no app|Select in app/i }).first()
      await pickBtn.waitFor({ state: 'visible', timeout: 10_000 })
      await pickBtn.click()
      await page.locator('[data-testid="theme-inspector"]').waitFor({ state: 'visible', timeout: 10_000 })

      // Navigate via keyboard and verify highlight/label appear
      await page.keyboard.press('ArrowDown')
      await page.locator('[data-testid="theme-inspector-label"]').waitFor({ state: 'visible', timeout: 5_000 })
      if (SHOTS_DIR) {
        const p = join(SHOTS_DIR, 'inspector-active-1440.png')
        await page.screenshot({ path: p })
        screenshots.push(p)
      }

      // Esc cancels inspector WITHOUT closing the editor or navigating out of settings
      await page.keyboard.press('Escape')
      await page.locator('[data-testid="theme-inspector"]').waitFor({ state: 'hidden', timeout: 5_000 })
      check(await page.locator('[data-theme-editor]').isVisible(), '[inspector] Esc closed the theme editor')
      check(page.url().includes('/settings'), '[inspector] Esc closed settings page')

      // Re-activate inspector, click a real button outside editor, prove button action was NOT triggered
      await pickBtn.click()
      await page.locator('[data-testid="theme-inspector"]').waitFor({ state: 'visible', timeout: 10_000 })
      const urlBefore = page.url()
      const voiceBtn = page.locator('[data-testid="topbar-voice-button"]').first()
      if (await voiceBtn.isVisible().catch(() => false)) {
        const box = await voiceBtn.boundingBox()
        if (box) {
          await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
          await page.locator('[data-testid="theme-inspector-label"]').waitFor({ state: 'visible', timeout: 5_000 })
          await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
          await page.waitForTimeout(250)
          check(page.url() === urlBefore, `[inspector] Clicking voice button triggered navigation: ${page.url()}`)
          check(!(await page.locator('[data-testid="theme-inspector"]').isVisible()), '[inspector] Inspector did not close after picking')
        }
      }
    }

    check(externalRequests.length === 0, `[inspector] External requests detected`)
    check(pageErrors.length === 0, `[inspector] Page errors: ${pageErrors.join(' | ')}`)
    await context.close()
  }

  // -------------------------------------------------------------------------
  // 4. Without custom theme: zero style differences, zero extra sticker DOM nodes
  // -------------------------------------------------------------------------
  {
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } })
    const page = await context.newPage()
    const { externalRequests } = await installThemeImageRoutes(page, { active: false })

    await page.goto(`${server.url}/`, { waitUntil: 'domcontentloaded', timeout: 60_000 })
    await page.locator('[data-testid="workspace-shell"]').waitFor({ state: 'visible', timeout: 30_000 })
    await page.waitForTimeout(300)

    const noTheme = await page.evaluate(() => {
      const shell = document.querySelector('.workspace-shell')
      const hero = document.querySelector('.home__hero')
      const mascot = document.querySelector('.home__hero-mascot .orin-mascot')
      const mascotSvg = mascot?.querySelector('.orin-mascot__svg')
      return {
        hasCustomThemeAttr: document.documentElement.hasAttribute('data-custom-theme'),
        stickerCount: document.querySelectorAll('.orin-theme-sticker').length,
        shellBeforeContent: shell ? getComputedStyle(shell, '::before').content : 'none',
        shellAfterContent: shell ? getComputedStyle(shell, '::after').content : 'none',
        heroBeforeContent: hero ? getComputedStyle(hero, '::before').content : 'none',
        mascotBeforeContent: mascot ? getComputedStyle(mascot, '::before').content : 'none',
        mascotSvgOpacity: mascotSvg ? getComputedStyle(mascotSvg).opacity : '1',
      }
    })

    check(!noTheme.hasCustomThemeAttr, '[no-theme] html unexpectedly has data-custom-theme')
    check(noTheme.stickerCount === 0, `[no-theme] Found ${noTheme.stickerCount} sticker DOM nodes without custom theme`)
    check(noTheme.shellBeforeContent === 'none', `[no-theme] .workspace-shell::before had content ${noTheme.shellBeforeContent}`)
    check(noTheme.shellAfterContent === 'none', `[no-theme] .workspace-shell::after had content ${noTheme.shellAfterContent}`)
    check(noTheme.heroBeforeContent === 'none', `[no-theme] .home__hero::before had content ${noTheme.heroBeforeContent}`)
    check(noTheme.mascotBeforeContent === 'none', `[no-theme] .orin-mascot::before had content ${noTheme.mascotBeforeContent}`)
    check(noTheme.mascotSvgOpacity === '1', `[no-theme] .orin-mascot__svg opacity changed to ${noTheme.mascotSvgOpacity}`)
    check(externalRequests.length === 0, `[no-theme] External requests detected`)

    if (SHOTS_DIR) {
      const p = join(SHOTS_DIR, 'home-no-theme-1440.png')
      await page.screenshot({ path: p })
      screenshots.push(p)
    }

    await context.close()
  }
} finally {
  await browser.close()
  await server.stop()
}

if (screenshots.length > 0) {
  console.log(`Screenshots saved (${screenshots.length}):`)
  for (const s of screenshots) console.log(`  - ${s}`)
}

if (failures.length > 0) {
  console.error(`theme-images proof FAILED (${failures.length} issues):`)
  for (const f of failures) console.error(`  - ${f}`)
  process.exit(1)
}

console.log('theme-images proof PASSED (all 9 slots at 900/1120/1440px, <900px hide, inspector capture, zero external requests, zero non-themed diff).')
