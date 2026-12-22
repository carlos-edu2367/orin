'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const Module = require('node:module')
const path = require('node:path')
const {
  DEFAULT_WINDOW_THEME,
  TITLE_BAR_OVERLAY_COLOR,
  TITLE_BAR_OVERLAY_HEIGHT,
  applyWindowTheme,
  buildTitleBarOverlay,
  isMainWindowMainFrame,
  isValidHexColor,
  mergeCloseBehaviorPreference,
  parseWindowThemePayload,
  resolveWindowTheme,
  sanitizeStoredPreferences,
  windowThemesEqual,
  withWindowThemePreference,
} = require('../electron/window_theme.cjs')

test('isValidHexColor accepts strict 6-digit hex and rejects malformed values', () => {
  assert.equal(isValidHexColor('#000000'), true)
  assert.equal(isValidHexColor('#f4f3f8'), true)
  assert.equal(isValidHexColor('#AaBbCc'), true)

  assert.equal(isValidHexColor('#fff'), false)
  assert.equal(isValidHexColor('#11223344'), false)
  assert.equal(isValidHexColor('112233'), false)
  assert.equal(isValidHexColor('#112233\n'), false)
  assert.equal(isValidHexColor('\n#112233'), false)
  assert.equal(isValidHexColor(' #112233'), false)
  assert.equal(isValidHexColor('#112233 '), false)
  assert.equal(isValidHexColor('#gggggg'), false)
  assert.equal(isValidHexColor('rgb(0,0,0)'), false)
  assert.equal(isValidHexColor(null), false)
  assert.equal(isValidHexColor(undefined), false)
  assert.equal(isValidHexColor(123456), false)
})

test('parseWindowThemePayload validates plain objects and null strictly', () => {
  assert.deepEqual(parseWindowThemePayload(null), { valid: true, theme: null })
  assert.deepEqual(
    parseWindowThemePayload({ background: '#1A2B3C', symbol: '#F0E1D2' }),
    { valid: true, theme: { background: '#1a2b3c', symbol: '#f0e1d2' } },
  )

  const nullProto = Object.assign(Object.create(null), {
    background: '#112233',
    symbol: '#ddeeff',
  })
  assert.deepEqual(parseWindowThemePayload(nullProto), {
    valid: true,
    theme: { background: '#112233', symbol: '#ddeeff' },
  })

  class ThemeLike {
    constructor() {
      this.background = '#112233'
      this.symbol = '#ddeeff'
    }
  }

  const getterObj = {}
  Object.defineProperty(getterObj, 'background', {
    enumerable: true,
    get() { return '#112233' },
  })
  Object.defineProperty(getterObj, 'symbol', {
    enumerable: true,
    value: '#ddeeff',
  })

  const symbolKeyObj = {
    background: '#112233',
    symbol: '#ddeeff',
    [Symbol('extra')]: true,
  }

  const invalidPayloads = [
    undefined,
    false,
    true,
    0,
    '#112233',
    [],
    ['#112233', '#ddeeff'],
    () => {},
    new Date(),
    new Map(),
    new ThemeLike(),
    {},
    { background: '#112233' },
    { symbol: '#ddeeff' },
    { background: '#112233', symbol: '#ddeeff', extra: 1 },
    { background: '#112233\n', symbol: '#ddeeff' },
    { background: '#112233', symbol: '#fff' },
    { background: '#11223344', symbol: '#ddeeff' },
    getterObj,
    symbolKeyObj,
  ]

  for (const payload of invalidPayloads) {
    assert.deepEqual(parseWindowThemePayload(payload), { valid: false, theme: null })
  }
})

test('resolveWindowTheme and buildTitleBarOverlay preserve transparent overlay and default colors', () => {
  assert.deepEqual(DEFAULT_WINDOW_THEME, { background: '#101014', symbol: '#f4f3f8' })
  assert.equal(TITLE_BAR_OVERLAY_COLOR, '#00000000')
  assert.equal(TITLE_BAR_OVERLAY_HEIGHT, 40)

  assert.deepEqual(resolveWindowTheme(null), { background: '#101014', symbol: '#f4f3f8' })
  assert.deepEqual(resolveWindowTheme({ background: '#fafafa', symbol: '#18181b' }), {
    background: '#fafafa',
    symbol: '#18181b',
  })

  assert.deepEqual(buildTitleBarOverlay(null), {
    color: '#00000000',
    symbolColor: '#f4f3f8',
    height: 40,
  })
  assert.deepEqual(buildTitleBarOverlay({ background: '#fafafa', symbol: '#18181b' }), {
    color: '#00000000',
    symbolColor: '#18181b',
    height: 40,
  })
})

test('isMainWindowMainFrame accepts only the main frame of the main window on the app origin', () => {
  const mainFrame = { url: 'http://127.0.0.1:49200/', parent: null }
  mainFrame.top = mainFrame
  const mainWebContents = { id: 1, mainFrame }
  const mainWindow = { isDestroyed: () => false, webContents: mainWebContents }

  const fromApp = (ev) => Boolean(ev && ev.senderFrame && String(ev.senderFrame.url).startsWith('http://127.0.0.1:49200/'))

  // Valid main window, main frame, app origin
  assert.equal(
    isMainWindowMainFrame({ sender: mainWebContents, senderFrame: mainFrame }, mainWindow, fromApp),
    true,
  )

  // Subframe / iframe inside main window (even same origin) -> rejected
  const iframeFrame = { url: 'http://127.0.0.1:49200/embed', parent: mainFrame, top: mainFrame }
  assert.equal(
    isMainWindowMainFrame({ sender: mainWebContents, senderFrame: iframeFrame }, mainWindow, fromApp),
    false,
  )

  // Secondary window (e.g. Orin PC) -> rejected
  const pcFrame = { url: 'http://127.0.0.1:49200/orin-pc/screen', parent: null }
  pcFrame.top = pcFrame
  const pcWebContents = { id: 2, mainFrame: pcFrame }
  assert.equal(
    isMainWindowMainFrame({ sender: pcWebContents, senderFrame: pcFrame }, mainWindow, fromApp),
    false,
  )

  // External origin -> rejected
  const evilFrame = { url: 'https://evil.example/', parent: null }
  evilFrame.top = evilFrame
  assert.equal(
    isMainWindowMainFrame({ sender: mainWebContents, senderFrame: evilFrame }, mainWindow, fromApp),
    false,
  )

  // Missing sender -> rejected
  assert.equal(
    isMainWindowMainFrame({ senderFrame: mainFrame }, mainWindow, fromApp),
    false,
  )

  // Destroyed main window -> rejected
  const destroyedWindow = { isDestroyed: () => true, webContents: mainWebContents }
  assert.equal(
    isMainWindowMainFrame({ sender: mainWebContents, senderFrame: mainFrame }, destroyedWindow, fromApp),
    false,
  )
})

test('applyWindowTheme handles missing platform methods, thrown errors, and destroyed windows', () => {
  const bgCalls = []
  const overlayCalls = []
  const fullWin = {
    isDestroyed: () => false,
    setBackgroundColor: (c) => bgCalls.push(c),
    setTitleBarOverlay: (o) => overlayCalls.push(o),
  }

  assert.equal(applyWindowTheme(fullWin, { background: '#ffffff', symbol: '#111111' }), true)
  assert.deepEqual(bgCalls, ['#ffffff'])
  assert.deepEqual(overlayCalls, [{ color: '#00000000', symbolColor: '#111111', height: 40 }])

  // Background-only window (e.g. Orin PC)
  const pcBgCalls = []
  const pcOverlayCalls = []
  const pcWin = {
    isDestroyed: () => false,
    setBackgroundColor: (c) => pcBgCalls.push(c),
    setTitleBarOverlay: (o) => pcOverlayCalls.push(o),
  }
  assert.equal(applyWindowTheme(pcWin, { background: '#223344', symbol: '#eeeeee' }, { includeTitleBarOverlay: false }), true)
  assert.deepEqual(pcBgCalls, ['#223344'])
  assert.deepEqual(pcOverlayCalls, [])

  // Platform without setTitleBarOverlay or setBackgroundColor
  const minimalWin = { isDestroyed: () => false }
  assert.equal(applyWindowTheme(minimalWin, { background: '#223344', symbol: '#eeeeee' }), true)

  // Methods that throw are tolerated
  const throwingWin = {
    isDestroyed: () => false,
    setBackgroundColor: () => { throw new Error('unsupported') },
    setTitleBarOverlay: () => { throw new Error('unsupported') },
  }
  assert.equal(applyWindowTheme(throwingWin, null), true)

  // Destroyed or null window
  assert.equal(applyWindowTheme({ isDestroyed: () => true, setBackgroundColor: () => { throw new Error('should not call') } }, null), false)
  assert.equal(applyWindowTheme(null, null), false)
})

test('preference helpers sanitize corrupt values, guard set-preferences, and skip unchanged writes', () => {
  assert.deepEqual(sanitizeStoredPreferences(null), { closeBehavior: 'ask' })
  assert.deepEqual(sanitizeStoredPreferences('bad'), { closeBehavior: 'ask' })
  assert.deepEqual(sanitizeStoredPreferences({ closeBehavior: 'quit', windowTheme: 'corrupt' }), {
    closeBehavior: 'quit',
  })
  assert.deepEqual(
    sanitizeStoredPreferences({ closeBehavior: 'invalid', windowTheme: { background: '#112233', symbol: '#DDEEFF' } }),
    { closeBehavior: 'ask', windowTheme: { background: '#112233', symbol: '#ddeeff' } },
  )
  assert.deepEqual(
    sanitizeStoredPreferences({ closeBehavior: 'background', windowTheme: { background: '#112233', symbol: '#ddeeff', extra: true } }),
    { closeBehavior: 'background' },
  )

  // mergeCloseBehaviorPreference preserves windowTheme and rejects injection/erasure
  const current = { closeBehavior: 'ask', windowTheme: { background: '#fafafa', symbol: '#18181b' } }
  const updated = mergeCloseBehaviorPreference(current, {
    closeBehavior: 'background',
    windowTheme: null,
  })
  assert.equal(updated.changed, true)
  assert.deepEqual(updated.next, {
    closeBehavior: 'background',
    windowTheme: { background: '#fafafa', symbol: '#18181b' },
  })

  const injected = mergeCloseBehaviorPreference(
    { closeBehavior: 'ask' },
    { closeBehavior: 'ask', windowTheme: { background: '#112233', symbol: '#ddeeff' } },
  )
  assert.equal(injected.changed, false)
  assert.deepEqual(injected.next, { closeBehavior: 'ask' })

  // withWindowThemePreference skips no-op updates
  assert.equal(windowThemesEqual(null, null), true)
  assert.equal(withWindowThemePreference({ closeBehavior: 'ask' }, null).changed, false)
  const firstSet = withWindowThemePreference({ closeBehavior: 'ask' }, { background: '#112233', symbol: '#ddeeff' })
  assert.equal(firstSet.changed, true)
  assert.deepEqual(firstSet.next, {
    closeBehavior: 'ask',
    windowTheme: { background: '#112233', symbol: '#ddeeff' },
  })
  assert.equal(
    withWindowThemePreference(firstSet.next, { background: '#112233', symbol: '#ddeeff' }).changed,
    false,
  )
  const reset = withWindowThemePreference(firstSet.next, null)
  assert.equal(reset.changed, true)
  assert.deepEqual(reset.next, { closeBehavior: 'ask' })
})

test('preload exposes setWindowTheme and forwards argument verbatim to desktop:set-window-theme', async () => {
  const PRELOAD_CJS = path.resolve(__dirname, '..', 'electron', 'preload.cjs')
  const origLoad = Module._load
  let exposedName = null
  let exposedApi = null
  const invoked = []

  Module._load = function (request) {
    if (request === 'electron') {
      return {
        contextBridge: {
          exposeInMainWorld: (name, api) => {
            exposedName = name
            exposedApi = api
          },
        },
        ipcRenderer: {
          invoke: async (channel, ...args) => {
            invoked.push({ channel, args })
            return true
          },
          on: () => {},
          removeListener: () => {},
        },
      }
    }
    return origLoad.apply(this, arguments)
  }

  try {
    delete require.cache[PRELOAD_CJS]
    require(PRELOAD_CJS)
  } finally {
    Module._load = origLoad
    delete require.cache[PRELOAD_CJS]
  }

  assert.equal(exposedName, 'orinDesktop')
  assert.equal(typeof exposedApi.setWindowTheme, 'function')

  const payload = { background: '#ffffff', symbol: '#111111' }
  await exposedApi.setWindowTheme(payload)
  await exposedApi.setWindowTheme(null)
  await exposedApi.setWindowTheme(undefined)

  assert.deepEqual(invoked, [
    { channel: 'desktop:set-window-theme', args: [payload] },
    { channel: 'desktop:set-window-theme', args: [null] },
    { channel: 'desktop:set-window-theme', args: [undefined] },
  ])
})
