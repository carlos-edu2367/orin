'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const fs = require('node:fs')
const Module = require('node:module')
const os = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')

const MAIN_CJS = path.resolve(__dirname, '..', 'electron', 'main.cjs')
const SPLASH_URL = pathToFileURL(path.resolve(__dirname, '..', 'electron', 'splash.html')).href

function runMainScenario(fn) {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'orin-desktop-test-'))
  const statusFile = path.join(tmpDir, 'status.json')
  const logsDir = path.join(tmpDir, 'logs')
  fs.mkdirSync(logsDir, { recursive: true })
  fs.writeFileSync(
    statusFile,
    JSON.stringify({ mode: 'ready', url: 'http://127.0.0.1:49200', logs_dir: logsDir }),
    'utf8',
  )

  const origArgv = process.argv
  const origEnvRunDir = process.env.ORIN_RUN_DIR
  const origEnvSkiaGraphite = process.env.ORIN_ENABLE_SKIA_GRAPHITE
  const origLoad = Module._load
  const origFetch = globalThis.fetch
  const ipcHandlers = new Map()
  const notifications = []
  const dialogs = []
  const openPathCalls = []
  const openExternalCalls = []
  let fetchCalls = 0
  const fetchUrls = []
  let trayMenuTemplate = null
  const powerMonitorEmitter = new EventEmitter()
  let createdWindow = null
  const createdWindows = []
  let appQuitCount = 0
  let loadURLHook = async () => {}
  let showMessageBoxHook = async () => ({ response: 0, checkboxChecked: false })
  let startHiddenArg = false
  let omitStatusFileArg = false
  let customFetchImpl = null

  globalThis.fetch = async (url, init) => {
    fetchCalls += 1
    fetchUrls.push(String(url))
    if (typeof customFetchImpl === 'function') {
      return customFetchImpl(url, init)
    }
    return { ok: false, json: async () => ({}) }
  }

  let nextWebContentsId = 1
  class FakeWebContents extends EventEmitter {
    constructor() {
      super()
      this.id = nextWebContentsId++
      this.sent = []
      this.currentUrl = SPLASH_URL
      this.mainFrame = { url: SPLASH_URL, parent: null }
      this.mainFrame.top = this.mainFrame
      this.windowOpenHandler = null
      this.backgroundThrottlingCalls = []
    }
    getURL() { return this.currentUrl }
    send(channel, ...args) { this.sent.push({ channel, args }) }
    setWindowOpenHandler(h) { this.windowOpenHandler = h }
    setBackgroundThrottling(enabled) { this.backgroundThrottlingCalls.push(Boolean(enabled)) }
    openDevTools() {}
  }

  class FakeBrowserWindow extends EventEmitter {
    constructor(opts) {
      super()
      this.opts = opts
      this.webContents = new FakeWebContents()
      this._destroyed = false
      this._visible = Boolean(opts.show)
      this._minimized = false
      this._focused = false
      this.loadURLCalls = []
      this.loadFileCalls = []
      this.reloadCalls = 0
      this.showCalls = 0
      this.restoreCalls = 0
      this.focusCalls = 0
      this.backgroundColorCalls = []
      this.titleBarOverlayCalls = []
      if (!createdWindow) createdWindow = this
      createdWindows.push(this)
    }
    isDestroyed() { return this._destroyed }
    isVisible() { return this._visible }
    isMinimized() { return this._minimized }
    isFocused() { return this._focused }
    show() { this.showCalls += 1; this._visible = true }
    hide() { this._visible = false; this._focused = false }
    minimize() { this._minimized = true; this._focused = false }
    restore() { this.restoreCalls += 1; this._minimized = false }
    focus() { this.focusCalls += 1; this._focused = true; this.emit('focus') }
    setAlwaysOnTop() {}
    setTitle() {}
    setOverlayIcon() {}
    setBackgroundColor(color) { this.backgroundColorCalls.push(color) }
    setTitleBarOverlay(overlay) { this.titleBarOverlayCalls.push(overlay) }
    flashFrame() {}
    destroy() {
      if (this._destroyed) return
      this._destroyed = true
      this.emit('closed')
    }
    async loadFile(filePath) {
      this.loadFileCalls.push(filePath)
      const url = pathToFileURL(filePath).href
      this.webContents.currentUrl = url
      this.webContents.mainFrame.url = url
    }
    async loadURL(url) {
      this.loadURLCalls.push(url)
      await loadURLHook(url, this)
      this.webContents.currentUrl = url
      this.webContents.mainFrame.url = url
    }
    reload() {
      this.reloadCalls += 1
    }
  }

  class FakeNotification extends EventEmitter {
    static isSupported() { return true }
    constructor(opts) {
      super()
      this.opts = opts
      this.shown = false
      this.closed = false
      notifications.push(this)
    }
    show() { this.shown = true }
    close() {
      if (!this.closed) {
        this.closed = true
        this.emit('close')
      }
    }
  }

  class FakeTray extends EventEmitter {
    constructor() {
      super()
      this.destroyed = false
    }
    setToolTip() {}
    setContextMenu() {}
    destroy() { this.destroyed = true }
  }

  let permissionCheckHandler = null
  let permissionRequestHandler = null
  const clipboardWrites = []
  const registeredShortcuts = new Map()
  const shortcutEvents = []
  let unregisterAllCalls = 0
  let whenReadyCalled = false
  const commandLineSwitches = new Map()
  const commandLineCalls = []
  const appEmitter = new EventEmitter()
  const fakeElectron = {
    app: Object.assign(appEmitter, {
      setAppUserModelId() {},
      requestSingleInstanceLock: () => true,
      commandLine: {
        hasSwitch: (name) => commandLineSwitches.has(name),
        getSwitchValue: (name) => (commandLineSwitches.has(name) ? String(commandLineSwitches.get(name)) : ''),
        appendSwitch: (name, value = '') => {
          commandLineCalls.push({ name, value, beforeWhenReady: !whenReadyCalled })
          commandLineSwitches.set(name, value)
        },
      },
      whenReady: () => {
        whenReadyCalled = true
        return Promise.resolve()
      },
      quit: () => { appQuitCount += 1 },
      getPath: () => tmpDir,
      getVersion: () => '0.13.8',
    }),
    BrowserWindow: FakeBrowserWindow,
    clipboard: {
      writeText: (text) => { clipboardWrites.push(text) },
    },
    dialog: {
      showMessageBox: async (win, opts) => {
        const record = { winVisibleAtCall: win ? win.isVisible() : null, opts }
        dialogs.push(record)
        return showMessageBoxHook(win, opts, record)
      },
    },
    globalShortcut: {
      register: (acc, handler) => {
        shortcutEvents.push(['register', acc])
        registeredShortcuts.set(acc, handler)
        return true
      },
      unregister: (acc) => {
        shortcutEvents.push(['unregister', acc])
        registeredShortcuts.delete(acc)
      },
      unregisterAll: () => {
        unregisterAllCalls += 1
        shortcutEvents.push(['unregisterAll'])
        registeredShortcuts.clear()
      },
    },
    ipcMain: {
      handle: (channel, handler) => ipcHandlers.set(channel, handler),
    },
    Menu: {
      setApplicationMenu() {},
      buildFromTemplate: (t) => { trayMenuTemplate = t; return t },
    },
    nativeImage: {
      createFromPath: () => ({ resize: () => ({}) }),
      createFromDataURL: () => ({}),
    },
    Notification: FakeNotification,
    powerMonitor: powerMonitorEmitter,
    session: {
      defaultSession: {
        setPermissionCheckHandler(fn) { permissionCheckHandler = fn },
        setPermissionRequestHandler(fn) { permissionRequestHandler = fn },
      },
    },
    shell: {
      openPath: async (p) => { openPathCalls.push(p); return '' },
      openExternal: async (u) => { openExternalCalls.push(u) },
    },
    Tray: FakeTray,
  }

  const ctx = {
    tmpDir,
    statusFile,
    logsDir,
    ipcHandlers,
    notifications,
    dialogs,
    openPathCalls,
    openExternalCalls,
    clipboardWrites,
    commandLineCalls,
    commandLineSwitches,
    registeredShortcuts,
    shortcutEvents,
    app: appEmitter,
    getUnregisterAllCalls: () => unregisterAllCalls,
    getPermissionCheckHandler: () => permissionCheckHandler,
    getPermissionRequestHandler: () => permissionRequestHandler,
    getWindow: () => createdWindow,
    getWindows: () => [...createdWindows],
    getQuitCount: () => appQuitCount,
    getFetchCalls: () => fetchCalls,
    getFetchUrls: () => [...fetchUrls],
    getTrayMenuTemplate: () => trayMenuTemplate,
    powerMonitor: powerMonitorEmitter,
    setLoadURLHook: (h) => { loadURLHook = h },
    setShowMessageBoxHook: (h) => { showMessageBoxHook = h },
    setStartHidden: (v) => { startHiddenArg = v },
    setOmitStatusFileArg: (v) => { omitStatusFileArg = Boolean(v) },
    setFetchImpl: (fnImpl) => { customFetchImpl = fnImpl },
    boot: async () => {
      if (omitStatusFileArg) {
        process.env.ORIN_RUN_DIR = tmpDir
        process.argv = ['electron', 'main.cjs', ...(startHiddenArg ? ['--background'] : [])]
      } else {
        process.argv = ['electron', 'main.cjs', '--status-file', statusFile, ...(startHiddenArg ? ['--background'] : [])]
      }
      delete require.cache[MAIN_CJS]
      Module._load = function (request) {
        if (request === 'electron') return fakeElectron
        return origLoad.apply(this, arguments)
      }
      require(MAIN_CJS)
      const deadline = Date.now() + 5000
      while (
        Date.now() < deadline &&
        (!ipcHandlers.has('desktop:set-voice-active') || !createdWindow || createdWindow.loadFileCalls.length === 0)
      ) {
        await new Promise((r) => setTimeout(r, 10))
      }
      await new Promise((r) => setTimeout(r, 10))
    },
    cleanup: () => {
      Module._load = origLoad
      process.argv = origArgv
      if (origEnvRunDir === undefined) delete process.env.ORIN_RUN_DIR
      else process.env.ORIN_RUN_DIR = origEnvRunDir
      if (origEnvSkiaGraphite === undefined) delete process.env.ORIN_ENABLE_SKIA_GRAPHITE
      else process.env.ORIN_ENABLE_SKIA_GRAPHITE = origEnvSkiaGraphite
      globalThis.fetch = origFetch
      delete require.cache[MAIN_CJS]
      for (const win of createdWindows) {
        try { win.destroy() } catch {}
      }
      fs.rmSync(tmpDir, { recursive: true, force: true })
    },
  }

  return Promise.resolve()
    .then(() => fn(ctx))
    .finally(() => ctx.cleanup())
}

test('B-06: falha transitoria em desktop:load-app inicia watchLauncherLifecycle e checkForUpdate uma unica vez apos recuperacao automatica', async () => {
  await runMainScenario(async (ctx) => {
    let attempts = 0
    ctx.setLoadURLHook(async (url, win) => {
      attempts += 1
      if (attempts === 1) {
        win.webContents.emit('did-fail-load', {}, -102, 'ERR_CONNECTION_REFUSED', url, true)
        throw new Error('ERR_CONNECTION_REFUSED (-102)')
      }
    })

    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    const ok = await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')
    assert.equal(ok, false, '1a carga falhou transitoriamente sem rejeitar IPC')

    // Aguarda auto-reload (800 ms) concluir
    await new Promise((r) => setTimeout(r, 950))
    const win = ctx.getWindow()
    assert.equal(win.loadURLCalls.length, 2, 'auto-reload recarregou a URL do app')
    assert.equal(ctx.getFetchCalls(), 1, 'checkForUpdate rodou exatamente 1 vez')

    // Um segundo did-finish-load nao deve disparar checkForUpdate novamente
    win.webContents.emit('did-finish-load')
    await new Promise((r) => setTimeout(r, 30))
    assert.equal(ctx.getFetchCalls(), 1, 'sequencia pos-carga continua idempotente')

    // Launcher reporta mode=stopped -> watchLauncherLifecycle encerra janela e chama app.quit()
    fs.writeFileSync(ctx.statusFile, JSON.stringify({ mode: 'stopped', logs_dir: ctx.logsDir }), 'utf8')
    await new Promise((r) => setTimeout(r, 900))
    assert.equal(ctx.getQuitCount(), 1, 'watchLauncherLifecycle encerrou o app quando launcher parou')
  })
})

test('B-07: showRecoveryDialog cancela reloadTimer pendente antes de abrir dialogo', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    assert.equal(await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/'), true)
    const win = ctx.getWindow()
    assert.equal(win.loadURLCalls.length, 1)

    let resolveDialog
    ctx.setShowMessageBoxHook(() => new Promise((r) => { resolveDialog = r }))

    // 1a falha agenda reloadTimer (800 ms)
    win.webContents.emit('did-fail-load', {}, -102, 'ERR_CONNECTION_REFUSED', 'http://127.0.0.1:49200/', true)
    // 2a falha 100 ms depois escala para dialogo e cancela reloadTimer
    await new Promise((r) => setTimeout(r, 100))
    win.webContents.emit('render-process-gone', {}, { reason: 'crashed' })
    await new Promise((r) => setTimeout(r, 50))
    assert.equal(ctx.dialogs.length, 1, 'dialogo de recuperacao aberto')

    // Aguarda mais que 800 ms com dialogo aberto -> nenhum loadURL em segundo plano
    await new Promise((r) => setTimeout(r, 900))
    assert.equal(win.loadURLCalls.length, 1, 'reloadTimer foi cancelado e nao disparou atras do dialogo')

    resolveDialog({ response: 0 })
    await new Promise((r) => setTimeout(r, 30))
    assert.equal(win.loadURLCalls.length, 2, 'clicar Reiniciar interface recarregou o app')
  })
})

test('B-07: janela oculta (--background) e exibida antes do dialogo e Abrir logs mantem dialogo ativo para reiniciar', async () => {
  await runMainScenario(async (ctx) => {
    ctx.setStartHidden(true)
    const responses = [{ response: 1 }, { response: 0 }] // 1o: Abrir logs, 2o: Reiniciar interface
    ctx.setShowMessageBoxHook(async () => responses.shift() ?? { response: 2 })

    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')
    const win = ctx.getWindow()
    assert.equal(win.isVisible(), false, 'janela iniciou oculta (--background)')

    // 2 crashes dentro de 60 s abrem dialogo
    win.webContents.emit('render-process-gone', {}, { reason: 'crashed' })
    win.webContents.emit('render-process-gone', {}, { reason: 'crashed' })
    await new Promise((r) => setTimeout(r, 60))

    assert.equal(ctx.dialogs.length, 2, 'apos Abrir logs o dialogo reabriu oferecendo Reiniciar/Fechar')
    assert.equal(ctx.dialogs[0].winVisibleAtCall, true, 'janela foi exibida antes de abrir o dialogo')
    assert.equal(ctx.openPathCalls.length, 1, 'pasta de logs foi aberta')
    assert.equal(ctx.openPathCalls[0], ctx.logsDir)
    assert.equal(win.loadURLCalls.length, 3, 'apos reexibir e clicar Reiniciar, interface recarregou')
  })
})

test('B-07: erro assincrono em showMessageBox e capturado com log sem vazar unhandledRejection', async () => {
  const unhandled = []
  const onUnhandled = (reason) => unhandled.push(reason)
  process.on('unhandledRejection', onUnhandled)
  const origConsoleError = console.error
  const errorLogs = []
  console.error = (...args) => errorLogs.push(args.map(String).join(' '))

  try {
    await runMainScenario(async (ctx) => {
      ctx.setShowMessageBoxHook(async () => {
        throw new Error('window destroyed during modal')
      })
      await ctx.boot()
      const loadApp = ctx.ipcHandlers.get('desktop:load-app')
      await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')
      const win = ctx.getWindow()

      win.webContents.emit('render-process-gone', {}, { reason: 'crashed' })
      win.webContents.emit('render-process-gone', {}, { reason: 'crashed' })
      await new Promise((r) => setTimeout(r, 60))
    })
  } finally {
    console.error = origConsoleError
    process.off('unhandledRejection', onUnhandled)
  }

  assert.equal(unhandled.length, 0, 'nenhuma unhandledRejection deve vazar')
  assert.ok(
    errorLogs.some((line) => line.includes('recovery dialog failed')),
    'erro deve ser registrado via console.error',
  )
})

test('R-77: checkForUpdate usa /v1/installation/status, bandeja oferece Verificar atualizacoes (?refresh=true) e IPC apply-rollback existe', async () => {
  await runMainScenario(async (ctx) => {
    ctx.setStartHidden(true)
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    assert.equal(await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/'), true)
    await new Promise((r) => setTimeout(r, 40))

    const urls = ctx.getFetchUrls()
    assert.ok(urls.some((u) => u === 'http://127.0.0.1:49200/v1/installation/status'), `expected local backend status URL, got ${JSON.stringify(urls)}`)
    assert.ok(!urls.some((u) => u.includes('github.com')), 'must never hit hardcoded github.com directly')

    const template = ctx.getTrayMenuTemplate()
    const checkItem = Array.isArray(template) && template.find((item) => item && item.label === 'Verificar atualizações')
    assert.ok(checkItem, 'tray menu must include Verificar atualizações')
    checkItem.click()
    await new Promise((r) => setTimeout(r, 40))
    assert.ok(
      ctx.getFetchUrls().some((u) => u === 'http://127.0.0.1:49200/v1/installation/status?refresh=true'),
      'manual tray check must pass ?refresh=true',
    )

    const rollbackHandler = ctx.ipcHandlers.get('desktop:apply-rollback')
    assert.equal(typeof rollbackHandler, 'function', 'desktop:apply-rollback IPC must be registered')
    assert.equal(await rollbackHandler({ senderFrame: { url: 'https://evil.example/' } }, { restoreDb: true }), false)
  })
})

test('B-12: desktop:set-voice-active tracks owners and only re-enables backgroundThrottling when zero owners remain', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')
    const win = ctx.getWindow()
    const setVoice = ctx.ipcHandlers.get('desktop:set-voice-active')
    const appSender = { senderFrame: { url: 'http://127.0.0.1:49200/' } }

    // Owner 1 (wake-word) acquires -> throttling OFF (false)
    assert.equal(await setVoice(appSender, true, 'global-wake-word'), true)
    assert.equal(win.webContents.backgroundThrottlingCalls.at(-1), false)

    // Owner 2 (chat) releases while wake-word is still active -> throttling MUST stay OFF (false)
    assert.equal(await setVoice(appSender, false, 'chat-voice:c1'), true)
    assert.equal(win.webContents.backgroundThrottlingCalls.at(-1), false)

    // Owner 2 acquires then releases -> throttling still OFF while Owner 1 holds
    assert.equal(await setVoice(appSender, true, 'chat-voice:c1'), true)
    assert.equal(await setVoice(appSender, false, 'chat-voice:c1'), true)
    assert.equal(win.webContents.backgroundThrottlingCalls.at(-1), false)

    // Owner 3 (live-voice) acquires, then Owner 1 (wake-word) releases -> throttling MUST stay OFF while live-voice holds
    assert.equal(await setVoice(appSender, true, 'live-voice'), true)
    assert.equal(await setVoice(appSender, false, 'global-wake-word'), true)
    assert.equal(win.webContents.backgroundThrottlingCalls.at(-1), false)

    // External origin cannot clear active voice owners
    assert.equal(await setVoice({ senderFrame: { url: 'https://evil.example/' } }, false, 'live-voice'), false)
    assert.equal(win.webContents.backgroundThrottlingCalls.at(-1), false)

    // Last owner (live-voice) releases -> zero owners left -> throttling re-enabled (true)
    assert.equal(await setVoice(appSender, false, 'live-voice'), true)
    assert.equal(win.webContents.backgroundThrottlingCalls.at(-1), true)
  })
})

test('Clipboard: allows clipboard permissions for local Orin origin and exposes native desktop:clipboard-write IPC', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')

    const checkPerm = ctx.getPermissionCheckHandler()
    const requestPerm = ctx.getPermissionRequestHandler()
    assert.equal(typeof checkPerm, 'function')
    assert.equal(typeof requestPerm, 'function')

    // Allowed for local Orin origin
    assert.equal(checkPerm(null, 'clipboard-sanitized-write', 'http://127.0.0.1:49200/settings'), true)
    assert.equal(checkPerm(null, 'clipboard-read', 'http://127.0.0.1:49200/settings'), true)
    let granted = null
    requestPerm(null, 'clipboard-sanitized-write', (val) => { granted = val }, { requestingUrl: 'http://127.0.0.1:49200/chat' })
    assert.equal(granted, true)

    // Denied for external origins
    assert.equal(checkPerm(null, 'clipboard-sanitized-write', 'https://evil.example/'), false)
    granted = null
    requestPerm(null, 'clipboard-sanitized-write', (val) => { granted = val }, { requestingUrl: 'https://evil.example/' })
    assert.equal(granted, false)

    // Native IPC clipboard write works for local app and rejects external origins
    const writeClipboard = ctx.ipcHandlers.get('desktop:clipboard-write')
    assert.equal(typeof writeClipboard, 'function')
    assert.equal(
      await writeClipboard({ senderFrame: { url: 'http://127.0.0.1:49200/settings' } }, 'https://demo.trycloudflare.com'),
      true,
    )
    assert.deepEqual(ctx.clipboardWrites, ['https://demo.trycloudflare.com'])

    assert.equal(
      await writeClipboard({ senderFrame: { url: 'https://evil.example/' } }, 'stolen'),
      false,
    )
    assert.deepEqual(ctx.clipboardWrites, ['https://demo.trycloudflare.com'])
  })
})

test('Orin PC window: opens single isolated BrowserWindow on /orin-pc/screen and closing it does not quit app', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')

    const openOrinPc = ctx.ipcHandlers.get('desktop:open-orin-pc-window')
    assert.equal(typeof openOrinPc, 'function')

    // Rejects untrusted origin
    assert.equal(await openOrinPc({ senderFrame: { url: 'https://evil.example/' } }), false)
    assert.equal(ctx.getWindows().length, 1)

    // Opens secondary window from trusted app origin
    const appSender = { senderFrame: { url: 'http://127.0.0.1:49200/orin-pc' } }
    assert.equal(await openOrinPc(appSender), true)
    assert.equal(ctx.getWindows().length, 2)

    const pcWin = ctx.getWindows()[1]
    assert.equal(pcWin.opts.webPreferences.contextIsolation, true)
    assert.equal(pcWin.opts.webPreferences.nodeIntegration, false)
    assert.equal(pcWin.opts.webPreferences.sandbox, true)
    assert.equal(pcWin.opts.webPreferences.preload, path.resolve(__dirname, '..', 'electron', 'preload.cjs'))
    assert.equal(typeof pcWin.webContents.windowOpenHandler, 'function', 'protectNavigation attached')
    assert.deepEqual(pcWin.loadURLCalls, ['http://127.0.0.1:49200/orin-pc/screen'])

    // External navigation attempt on the secondary window is blocked and delegated to shell.openExternal
    let prevented = false
    pcWin.webContents.emit('will-navigate', { preventDefault: () => { prevented = true } }, 'https://external.example/')
    assert.equal(prevented, true)
    assert.deepEqual(ctx.openExternalCalls, ['https://external.example/'])

    // Single-instance behavior: second IPC call focuses existing window without creating a third
    const focusBefore = pcWin.focusCalls
    assert.equal(await openOrinPc(appSender), true)
    assert.equal(ctx.getWindows().length, 2)
    assert.equal(pcWin.focusCalls, focusBefore + 1)

    // Closing the Orin PC window does NOT show the quit confirmation dialog or quit the app
    let closePrevented = false
    pcWin.emit('close', { preventDefault: () => { closePrevented = true } })
    pcWin.destroy()
    await new Promise((r) => setTimeout(r, 30))
    assert.equal(closePrevented, false)
    assert.equal(ctx.dialogs.length, 0)
    assert.equal(ctx.getQuitCount(), 0)
  })
})

test('Orin PC keyboard capture: suspends globalShortcut while main or standalone window holds focus and restores on release/blur/close', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')

    const setCapture = ctx.ipcHandlers.get('desktop:set-pc-keyboard-capture')
    const openOrinPc = ctx.ipcHandlers.get('desktop:open-orin-pc-window')
    assert.equal(typeof setCapture, 'function')
    assert.equal(ctx.registeredShortcuts.has('CommandOrControl+Shift+L'), true)

    // Untrusted origin is rejected
    assert.equal(
      await setCapture({ senderFrame: { url: 'https://evil.example/' }, sender: { id: 999 } }, true),
      false,
    )
    assert.equal(ctx.registeredShortcuts.has('CommandOrControl+Shift+L'), true)

    const mainWin = ctx.getWindow()
    const mainEvent = {
      senderFrame: { url: 'http://127.0.0.1:49200/orin-pc' },
      sender: { id: mainWin.webContents.id },
    }

    // Main window captures PC keyboard -> CommandOrControl+Shift+L unregistered
    assert.equal(await setCapture(mainEvent, true), true)
    assert.equal(ctx.registeredShortcuts.has('CommandOrControl+Shift+L'), false)

    // Open standalone Orin PC window and capture there too
    assert.equal(await openOrinPc(mainEvent), true)
    const pcWin = ctx.getWindows()[1]
    const pcEvent = {
      senderFrame: { url: 'http://127.0.0.1:49200/orin-pc/screen' },
      sender: { id: pcWin.webContents.id },
    }
    assert.equal(await setCapture(pcEvent, true), true)
    assert.equal(ctx.registeredShortcuts.has('CommandOrControl+Shift+L'), false)

    // Main window blurs -> standalone still holds capture
    mainWin.emit('blur')
    assert.equal(ctx.registeredShortcuts.has('CommandOrControl+Shift+L'), false)

    // Standalone window closes -> capture released and shortcut restored
    pcWin.destroy()
    assert.equal(ctx.registeredShortcuts.has('CommandOrControl+Shift+L'), true)
  })
})

test('B4: will-quit disables keyboard capture controller and calls globalShortcut.unregisterAll()', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')

    const setCapture = ctx.ipcHandlers.get('desktop:set-pc-keyboard-capture')
    assert.equal(ctx.registeredShortcuts.has('CommandOrControl+Shift+L'), true)
    assert.equal(ctx.getUnregisterAllCalls(), 0)

    const mainWin = ctx.getWindow()
    const mainEvent = {
      senderFrame: { url: 'http://127.0.0.1:49200/orin-pc' },
      sender: { id: mainWin.webContents.id },
    }

    // Trigger will-quit while shortcut is active -> disables controller and unregisters all
    ctx.app.emit('will-quit')
    assert.equal(ctx.getUnregisterAllCalls(), 1)
    assert.equal(ctx.registeredShortcuts.size, 0)

    // Subsequent capture release or blur must NOT re-register globalShortcut because controller is disabled
    await setCapture(mainEvent, false)
    mainWin.emit('blur')
    assert.equal(ctx.registeredShortcuts.size, 0)
  })
})

test('Reopen without --status-file discovers already-running Orin server and ignores residual stopped snapshot', async () => {
  await runMainScenario(async (ctx) => {
    const residualTimestamp = new Date(Date.now() - 60_000).toISOString()
    fs.writeFileSync(
      path.join(ctx.tmpDir, 'desktop-startup.json'),
      JSON.stringify({
        mode: 'stopped',
        updated_at: residualTimestamp,
        url: 'http://127.0.0.1:49200',
        logs_dir: ctx.logsDir,
      }),
      'utf8',
    )
    fs.writeFileSync(
      path.join(ctx.tmpDir, 'instance.json'),
      JSON.stringify({
        pid: process.pid,
        port: 49203,
        url: 'http://127.0.0.1:49203',
        version: '1.3.2',
        profile: 'installed',
        started_at: new Date().toISOString(),
      }),
      'utf8',
    )
    ctx.setOmitStatusFileArg(true)
    ctx.setFetchImpl(async (url) => {
      const target = String(url)
      if (target === 'http://127.0.0.1:49203/healthz') {
        return { ok: true, json: async () => ({ status: 'ok' }) }
      }
      if (target === 'http://127.0.0.1:49203/readyz') {
        return { ok: true, json: async () => ({ status: 'ready' }) }
      }
      return { ok: false, json: async () => ({}) }
    })

    await ctx.boot()
    const startupStatus = ctx.ipcHandlers.get('desktop:startup-status')
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')

    const status = await startupStatus({ senderFrame: { url: SPLASH_URL } })
    assert.equal(status.mode, 'ready')
    assert.equal(status.url, 'http://127.0.0.1:49203')
    assert.equal(status.attached_existing, true)

    assert.equal(await loadApp({ senderFrame: { url: SPLASH_URL } }, status.url), true)
    assert.deepEqual(ctx.getWindow().loadURLCalls, ['http://127.0.0.1:49203'])

    // Wait longer than lifecycleTimer (700 ms) — residual stopped snapshot must NOT close the window
    await new Promise((r) => setTimeout(r, 900))
    assert.equal(ctx.getQuitCount(), 0)
    assert.equal(ctx.getWindow().isDestroyed(), false)
  })
})

test('Reopen with stale port in desktop-startup.json recovers when loadApp fails and switches to live port from instance.json', async () => {
  await runMainScenario(async (ctx) => {
    fs.writeFileSync(
      ctx.statusFile,
      JSON.stringify({
        mode: 'ready',
        updated_at: new Date().toISOString(),
        url: 'http://127.0.0.1:49200',
        logs_dir: ctx.logsDir,
      }),
      'utf8',
    )
    fs.writeFileSync(
      path.join(ctx.tmpDir, 'instance.json'),
      JSON.stringify({
        pid: process.pid,
        port: 49204,
        url: 'http://127.0.0.1:49204',
        version: '1.3.2',
        profile: 'installed',
        started_at: new Date().toISOString(),
      }),
      'utf8',
    )
    ctx.setLoadURLHook(async (url) => {
      if (url.includes(':49200')) {
        throw new Error('ERR_CONNECTION_REFUSED (-102)')
      }
    })
    ctx.setFetchImpl(async (url) => {
      const target = String(url)
      if (target === 'http://127.0.0.1:49204/healthz') {
        return { ok: true, json: async () => ({ status: 'ok' }) }
      }
      if (target === 'http://127.0.0.1:49204/readyz') {
        return { ok: true, json: async () => ({ status: 'ready' }) }
      }
      return { ok: false, json: async () => ({}) }
    })

    await ctx.boot()
    const startupStatus = ctx.ipcHandlers.get('desktop:startup-status')
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')

    // First attempt fails against stale port 49200
    assert.equal(await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200'), false)

    // Next splash poll probes candidates and discovers live port 49204
    const recoveredStatus = await startupStatus({ senderFrame: { url: SPLASH_URL } })
    assert.equal(recoveredStatus.mode, 'ready')
    assert.equal(recoveredStatus.url, 'http://127.0.0.1:49204')

    // Loading the newly discovered port succeeds even though appUrl previously pointed at 49200
    assert.equal(await loadApp({ senderFrame: { url: SPLASH_URL } }, recoveredStatus.url), true)
    assert.equal(ctx.getWindow().webContents.getURL(), 'http://127.0.0.1:49204')
  })
})

test('second-instance wakes window and exits splash immediately when server is already healthy', async () => {
  await runMainScenario(async (ctx) => {
    fs.writeFileSync(
      ctx.statusFile,
      JSON.stringify({
        mode: 'starting',
        updated_at: new Date(Date.now() - 30_000).toISOString(),
        url: 'http://127.0.0.1:49205',
        logs_dir: ctx.logsDir,
      }),
      'utf8',
    )
    ctx.setFetchImpl(async (url) => {
      const target = String(url)
      if (target === 'http://127.0.0.1:49205/healthz') {
        return { ok: true, json: async () => ({ status: 'ok' }) }
      }
      if (target === 'http://127.0.0.1:49205/readyz') {
        return { ok: true, json: async () => ({ status: 'ready' }) }
      }
      return { ok: false, json: async () => ({}) }
    })

    await ctx.boot()
    const win = ctx.getWindow()
    assert.equal(win.webContents.getURL(), SPLASH_URL)

    ctx.app.emit('second-instance', {}, ['Orin Desktop.exe'])
    await new Promise((r) => setTimeout(r, 80))

    assert.deepEqual(win.loadURLCalls, ['http://127.0.0.1:49205'])
    assert.equal(win.webContents.getURL(), 'http://127.0.0.1:49205')
  })
})

test('splash.js retries loadApp after a transient failure instead of freezing on Aguarde forever', async () => {
  const vm = require('node:vm')
  const splashCode = fs.readFileSync(path.resolve(__dirname, '..', 'electron', 'splash.js'), 'utf8')
  const makeEl = () => ({
    dataset: {},
    hidden: false,
    disabled: false,
    textContent: '',
    addEventListener: () => {},
    setAttribute: () => {},
  })
  const elements = {
    '.splash': makeEl(),
    '#title': makeEl(),
    '#wait-label': makeEl(),
    '#failure': makeEl(),
    '#details': makeEl(),
    '#toggle-details': makeEl(),
    '#export-diagnostics': makeEl(),
    '#export-status': makeEl(),
    '#db-warning': makeEl(),
    '#retry': makeEl(),
    '#open-logs': makeEl(),
    '#close': makeEl(),
  }

  let statusCall = 0
  const loadAttempts = []
  const timers = []

  const sandbox = {
    document: {
      querySelector: (selector) => elements[selector] || makeEl(),
    },
    window: {
      orinDesktop: {
        startupStatus: async () => {
          statusCall += 1
          if (statusCall === 1) {
            return { mode: 'ready', url: 'http://127.0.0.1:49200', attached_existing: true }
          }
          return { mode: 'ready', url: 'http://127.0.0.1:49201', attached_existing: true }
        },
        loadApp: async (url) => {
          loadAttempts.push(url)
          return loadAttempts.length >= 2
        },
        retry: async () => true,
        openLogs: () => {},
        exportDiagnostics: async () => ({ ok: true }),
        close: () => {},
      },
    },
    setTimeout: (fn, ms) => {
      const id = setTimeout(fn, Math.min(ms, 25))
      timers.push(id)
      return id
    },
    clearTimeout,
  }

  try {
    vm.runInNewContext(splashCode, sandbox)
    const deadline = Date.now() + 1500
    while (Date.now() < deadline && loadAttempts.length < 2) {
      await new Promise((r) => setTimeout(r, 15))
    }
    assert.deepEqual(loadAttempts, ['http://127.0.0.1:49200', 'http://127.0.0.1:49201'])
  } finally {
    for (const id of timers) clearTimeout(id)
  }
})

test('child-process-gone GPU crash reloads the app view automatically and opens recovery dialog after repeated crashes', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200')
    const win = ctx.getWindow()
    assert.deepEqual(win.loadURLCalls, ['http://127.0.0.1:49200'])

    // Clean exit and non-GPU child processes must be ignored
    ctx.app.emit('child-process-gone', {}, { type: 'GPU', reason: 'clean-exit', exitCode: 0 })
    ctx.app.emit('child-process-gone', {}, { type: 'Utility', reason: 'crashed', exitCode: 1 })
    await new Promise((r) => setTimeout(r, 450))
    assert.deepEqual(win.loadURLCalls, ['http://127.0.0.1:49200'])
    assert.equal(ctx.dialogs.length, 0)

    // 1st GPU crash -> auto reload
    ctx.app.emit('child-process-gone', {}, { type: 'GPU', reason: 'crashed', exitCode: -1073741819 })
    await new Promise((r) => setTimeout(r, 500))
    assert.equal(win.loadURLCalls.length, 2)
    assert.equal(ctx.dialogs.length, 0)

    // 2nd GPU crash within window -> auto reload
    ctx.app.emit('child-process-gone', {}, { type: 'GPU', reason: 'oom', exitCode: 1 })
    await new Promise((r) => setTimeout(r, 500))
    assert.equal(win.loadURLCalls.length, 3)
    assert.equal(ctx.dialogs.length, 0)

    // 3rd GPU crash within window -> opens recovery dialog instead of looping forever
    ctx.setShowMessageBoxHook(async () => ({ response: 0 }))
    ctx.app.emit('child-process-gone', {}, { type: 'GPU', reason: 'crashed', exitCode: 1 })
    await new Promise((r) => setTimeout(r, 80))
    assert.equal(ctx.dialogs.length, 1)
    assert.match(ctx.dialogs[0].opts.title, /processo gráfico/i)
  })
})

test('main.cjs configures Windows GPU switches before app.whenReady and respects ORIN_ENABLE_SKIA_GRAPHITE=1', async () => {
  await runMainScenario(async (ctx) => {
    delete process.env.ORIN_ENABLE_SKIA_GRAPHITE
    await ctx.boot()

    const disableCall = ctx.commandLineCalls.find((c) => c.name === 'disable-features')
    const angleCall = ctx.commandLineCalls.find((c) => c.name === 'use-angle')

    if (process.platform === 'win32') {
      assert.ok(disableCall, 'disable-features switch appended on Windows')
      assert.equal(disableCall.beforeWhenReady, true)
      assert.equal(disableCall.value, 'SkiaGraphite,CalculateNativeWinOcclusion')
      assert.ok(angleCall, 'use-angle switch appended on Windows')
      assert.equal(angleCall.beforeWhenReady, true)
      assert.equal(angleCall.value, 'd3d11')
    } else {
      assert.equal(disableCall, undefined)
      assert.equal(angleCall, undefined)
    }
  })

  await runMainScenario(async (ctx) => {
    process.env.ORIN_ENABLE_SKIA_GRAPHITE = '1'
    await ctx.boot()

    assert.equal(ctx.commandLineSwitches.has('disable-features'), false)
    assert.equal(ctx.commandLineSwitches.has('use-angle'), false)
  })
})

test('main.cjs isolates configureWindowsGpuSwitches errors from autoplay-policy switch', async () => {
  const GPU_FLAGS_CJS = path.resolve(__dirname, '..', 'electron', 'gpu_flags.cjs')
  const origCached = require.cache[GPU_FLAGS_CJS]
  const origExports = require(GPU_FLAGS_CJS)
  try {
    require.cache[GPU_FLAGS_CJS] = {
      id: GPU_FLAGS_CJS,
      filename: GPU_FLAGS_CJS,
      loaded: true,
      exports: {
        ...origExports,
        configureWindowsGpuSwitches() {
          throw new Error('simulated GPU switch error')
        },
      },
    }
    await runMainScenario(async (ctx) => {
      delete process.env.ORIN_ENABLE_SKIA_GRAPHITE
      await ctx.boot()

      const autoplayCall = ctx.commandLineCalls.find((c) => c.name === 'autoplay-policy')
      assert.ok(autoplayCall, 'autoplay-policy switch must still be appended when GPU switch configuration throws')
      assert.equal(autoplayCall.beforeWhenReady, true)
      assert.equal(autoplayCall.value, 'no-user-gesture-required')
    })
  } finally {
    if (origCached) {
      require.cache[GPU_FLAGS_CJS] = origCached
    } else {
      delete require.cache[GPU_FLAGS_CJS]
    }
  }
})

test('Ctrl+R and F5 reload only the visual view via before-input-event without stopping the app', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const win = ctx.getWindow()

    // While still on splash (no appUrl), F5 reloads splash.html via reloadAppView
    const initialSplashLoads = win.loadFileCalls.length
    let prevented = 0
    const makeEvent = () => ({ preventDefault: () => { prevented += 1 } })

    win.webContents.emit('before-input-event', makeEvent(), {
      type: 'keyDown',
      key: 'F5',
      control: false,
      shift: false,
      alt: false,
      meta: false,
      isAutoRepeat: false,
    })
    assert.equal(prevented, 1)
    assert.equal(win.loadFileCalls.length, initialSplashLoads + 1)

    // After app URL is loaded, Ctrl+R and F5 reload appUrl via reloadAppView
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200')
    assert.deepEqual(win.loadURLCalls, ['http://127.0.0.1:49200'])

    win.webContents.emit('before-input-event', makeEvent(), {
      type: 'keyDown',
      key: 'r',
      control: true,
      shift: false,
      alt: false,
      meta: false,
      isAutoRepeat: false,
    })
    assert.equal(prevented, 2)
    assert.equal(win.loadURLCalls.length, 2)
    assert.equal(new URL(win.loadURLCalls[1]).href, 'http://127.0.0.1:49200/')

    win.webContents.currentUrl = 'http://127.0.0.1:49200/chats/chat_1?x=1'
    win.webContents.emit('before-input-event', makeEvent(), {
      type: 'keyDown',
      key: 'F5',
      control: false,
      shift: false,
      alt: false,
      meta: false,
      isAutoRepeat: false,
    })
    assert.equal(prevented, 3)
    assert.equal(win.loadURLCalls.length, 3)
    // A conversation is open: the reload stays in it instead of going back to the start page.
    assert.equal(win.loadURLCalls[2], 'http://127.0.0.1:49200/chats/chat_1?x=1')

    // Ignored inputs: keyUp, auto-repeat, plain r, Alt+R, Alt+F5, Ctrl+T
    const ignoredInputs = [
      { type: 'keyUp', key: 'r', control: true, shift: false, alt: false, meta: false, isAutoRepeat: false },
      { type: 'keyDown', key: 'r', control: true, shift: false, alt: false, meta: false, isAutoRepeat: true },
      { type: 'keyDown', key: 'F5', control: false, shift: false, alt: false, meta: false, isAutoRepeat: true },
      { type: 'keyDown', key: 'r', control: false, shift: false, alt: false, meta: false, isAutoRepeat: false },
      { type: 'keyDown', key: 'r', control: true, shift: false, alt: true, meta: false, isAutoRepeat: false },
      { type: 'keyDown', key: 'F5', control: false, shift: false, alt: true, meta: false, isAutoRepeat: false },
      { type: 'keyDown', key: 't', control: true, shift: false, alt: false, meta: false, isAutoRepeat: false },
    ]
    for (const input of ignoredInputs) {
      win.webContents.emit('before-input-event', makeEvent(), input)
    }
    assert.equal(prevented, 3)
    assert.equal(win.loadURLCalls.length, 3)

    // A page that is not the app (an error page, for example) falls back to the start page.
    win.webContents.currentUrl = 'chrome-error://chromewebdata/'
    win.webContents.emit('before-input-event', makeEvent(), {
      type: 'keyDown', key: 'F5', control: false, shift: false, alt: false, meta: false, isAutoRepeat: false,
    })
    assert.equal(win.loadURLCalls[3], 'http://127.0.0.1:49200')
    assert.equal(ctx.getQuitCount(), 0)
  })
})

test('desktop:set-window-theme enforces main window main frame on app origin and strict payload validation', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')

    const setWindowTheme = ctx.ipcHandlers.get('desktop:set-window-theme')
    const openOrinPc = ctx.ipcHandlers.get('desktop:open-orin-pc-window')
    assert.equal(typeof setWindowTheme, 'function')

    const mainWin = ctx.getWindow()
    assert.equal(mainWin.opts.backgroundColor, '#101014')
    assert.deepEqual(mainWin.opts.titleBarOverlay, {
      color: '#00000000',
      symbolColor: '#f4f3f8',
      height: 40,
    })

    const mainEvent = {
      sender: mainWin.webContents,
      senderFrame: mainWin.webContents.mainFrame,
    }
    assert.equal(await openOrinPc(mainEvent), true)
    const pcWin = ctx.getWindows()[1]
    const pcEvent = {
      sender: pcWin.webContents,
      senderFrame: pcWin.webContents.mainFrame,
    }

    const prefsPath = path.join(ctx.tmpDir, 'orin-preferences.json')
    const validTheme = { background: '#faf9f6', symbol: '#18181b' }

    // Rejects splash, external origin, subframe/iframe, and Orin PC window
    assert.equal(await setWindowTheme({ sender: mainWin.webContents, senderFrame: { url: SPLASH_URL, parent: null } }, validTheme), false)
    assert.equal(await setWindowTheme({ sender: mainWin.webContents, senderFrame: { url: 'https://evil.example/', parent: null } }, validTheme), false)
    const iframeFrame = {
      url: 'http://127.0.0.1:49200/embed',
      parent: mainWin.webContents.mainFrame,
      top: mainWin.webContents.mainFrame,
    }
    assert.equal(await setWindowTheme({ sender: mainWin.webContents, senderFrame: iframeFrame }, validTheme), false)
    assert.equal(await setWindowTheme(pcEvent, validTheme), false)

    // Rejects malformed payloads without changing window or writing preferences
    const badPayloads = [
      undefined,
      '#112233',
      { background: '#fff', symbol: '#000' },
      { background: '#112233\n', symbol: '#445566' },
      { background: '#112233', symbol: '#445566', extra: true },
      ['#112233', '#445566'],
    ]
    for (const bad of badPayloads) {
      assert.equal(await setWindowTheme(mainEvent, bad), false)
    }

    assert.deepEqual(mainWin.backgroundColorCalls, [])
    assert.deepEqual(mainWin.titleBarOverlayCalls, [])
    assert.deepEqual(pcWin.backgroundColorCalls, [])
    assert.equal(fs.existsSync(prefsPath), false)
  })
})

test('desktop:set-window-theme updates main and Orin PC windows, persists across reopen, skips no-op writes, and guards set-preferences', async () => {
  let savedPrefsContent = null

  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')

    const setWindowTheme = ctx.ipcHandlers.get('desktop:set-window-theme')
    const setPreferences = ctx.ipcHandlers.get('desktop:set-preferences')
    const openOrinPc = ctx.ipcHandlers.get('desktop:open-orin-pc-window')

    const mainWin = ctx.getWindow()
    const mainEvent = {
      sender: mainWin.webContents,
      senderFrame: mainWin.webContents.mainFrame,
    }

    assert.equal(await openOrinPc(mainEvent), true)
    const pcWin = ctx.getWindows()[1]
    assert.equal(pcWin.opts.backgroundColor, '#101014')

    const fsp = require('node:fs/promises')
    const origRename = fsp.rename
    const prefsPath = path.join(ctx.tmpDir, 'orin-preferences.json')
    let prefWrites = 0
    fsp.rename = async function (src, dest, ...rest) {
      if (path.resolve(String(dest)) === path.resolve(prefsPath)) {
        assert.notEqual(path.resolve(String(src)), path.resolve(prefsPath))
        prefWrites += 1
      }
      return origRename.call(this, src, dest, ...rest)
    }

    try {
      // Null when already default does not rewrite file
      assert.equal(await setWindowTheme(mainEvent, null), true)
      assert.equal(prefWrites, 0)

      // Applying custom theme updates main window, overlay, Orin PC window and persists once
      assert.equal(await setWindowTheme(mainEvent, { background: '#FAF9F6', symbol: '#18181B' }), true)
      assert.equal(prefWrites, 1)
      assert.equal(mainWin.backgroundColorCalls.at(-1), '#faf9f6')
      assert.deepEqual(mainWin.titleBarOverlayCalls.at(-1), {
        color: '#00000000',
        symbolColor: '#18181b',
        height: 40,
      })
      assert.equal(pcWin.backgroundColorCalls.at(-1), '#faf9f6')

      // Repeating same theme (different casing) does NOT rewrite preferences file
      assert.equal(await setWindowTheme(mainEvent, { background: '#faf9f6', symbol: '#18181b' }), true)
      assert.equal(prefWrites, 1)

      // Closing and reopening Orin PC window creates it with the active background color
      pcWin.destroy()
      assert.equal(await openOrinPc(mainEvent), true)
      const pcWin2 = ctx.getWindows()[2]
      assert.equal(pcWin2.opts.backgroundColor, '#faf9f6')

      // desktop:set-preferences must preserve windowTheme and ignore any injected/erased windowTheme
      await setPreferences(mainEvent, { closeBehavior: 'background', windowTheme: null })
      assert.equal(prefWrites, 2)
      const storedAfterPref = JSON.parse(fs.readFileSync(prefsPath, 'utf8'))
      assert.deepEqual(storedAfterPref, {
        closeBehavior: 'background',
        windowTheme: { background: '#faf9f6', symbol: '#18181b' },
      })

      await setPreferences(mainEvent, {
        closeBehavior: 'background',
        windowTheme: { background: '#000000', symbol: '#ffffff' },
      })
      assert.equal(prefWrites, 2)
      assert.deepEqual(JSON.parse(fs.readFileSync(prefsPath, 'utf8')), storedAfterPref)

      savedPrefsContent = fs.readFileSync(prefsPath, 'utf8')

      // Resetting with null restores defaults on both windows and persists once
      assert.equal(await setWindowTheme(mainEvent, null), true)
      assert.equal(prefWrites, 3)
      assert.equal(mainWin.backgroundColorCalls.at(-1), '#101014')
      assert.deepEqual(mainWin.titleBarOverlayCalls.at(-1), {
        color: '#00000000',
        symbolColor: '#f4f3f8',
        height: 40,
      })
      assert.equal(pcWin2.backgroundColorCalls.at(-1), '#101014')

      // Repeating null does not rewrite
      assert.equal(await setWindowTheme(mainEvent, null), true)
      assert.equal(prefWrites, 3)
    } finally {
      fsp.rename = origRename
    }
  })

  // Next launch restores saved backgroundColor and symbolColor before first paint
  await runMainScenario(async (ctx) => {
    fs.writeFileSync(path.join(ctx.tmpDir, 'orin-preferences.json'), savedPrefsContent, 'utf8')
    await ctx.boot()
    const mainWin = ctx.getWindow()
    assert.equal(mainWin.opts.backgroundColor, '#faf9f6')
    assert.deepEqual(mainWin.opts.titleBarOverlay, {
      color: '#00000000',
      symbolColor: '#18181b',
      height: 40,
    })
  })
})

test('corrupt or invalid stored windowTheme falls back to default colors on startup', async () => {
  await runMainScenario(async (ctx) => {
    fs.writeFileSync(path.join(ctx.tmpDir, 'orin-preferences.json'), '{not-valid-json', 'utf8')
    await ctx.boot()
    const mainWin = ctx.getWindow()
    assert.equal(mainWin.opts.backgroundColor, '#101014')
    assert.deepEqual(mainWin.opts.titleBarOverlay, {
      color: '#00000000',
      symbolColor: '#f4f3f8',
      height: 40,
    })
  })

  await runMainScenario(async (ctx) => {
    fs.writeFileSync(
      path.join(ctx.tmpDir, 'orin-preferences.json'),
      JSON.stringify({ closeBehavior: 'quit', windowTheme: { background: '#fff', symbol: 'bad' } }),
      'utf8',
    )
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')
    const getPreferences = ctx.ipcHandlers.get('desktop:get-preferences')
    const mainWin = ctx.getWindow()
    assert.equal(mainWin.opts.backgroundColor, '#101014')
    assert.deepEqual(mainWin.opts.titleBarOverlay, {
      color: '#00000000',
      symbolColor: '#f4f3f8',
      height: 40,
    })
    assert.deepEqual(
      await getPreferences({ senderFrame: mainWin.webContents.mainFrame }),
      { closeBehavior: 'quit' },
    )
  })
})

test('desktop:set-window-theme tolerates platforms without overlay/background methods and destroyed windows', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')
    const setWindowTheme = ctx.ipcHandlers.get('desktop:set-window-theme')
    const mainWin = ctx.getWindow()
    const mainEvent = {
      sender: mainWin.webContents,
      senderFrame: mainWin.webContents.mainFrame,
    }

    mainWin.setTitleBarOverlay = undefined
    mainWin.setBackgroundColor = () => { throw new Error('unsupported') }
    assert.equal(await setWindowTheme(mainEvent, { background: '#112233', symbol: '#ddeeff' }), true)

    mainWin.destroy()
    assert.equal(await setWindowTheme(mainEvent, { background: '#223344', symbol: '#ccddee' }), false)
  })
})

test('preferences writes are atomic (temp + rename) and serialized under concurrent calls', async () => {
  await runMainScenario(async (ctx) => {
    await ctx.boot()
    const loadApp = ctx.ipcHandlers.get('desktop:load-app')
    await loadApp({ senderFrame: { url: SPLASH_URL } }, 'http://127.0.0.1:49200/')
    const setWindowTheme = ctx.ipcHandlers.get('desktop:set-window-theme')
    const setPreferences = ctx.ipcHandlers.get('desktop:set-preferences')
    const mainWin = ctx.getWindow()
    const mainEvent = {
      sender: mainWin.webContents,
      senderFrame: mainWin.webContents.mainFrame,
    }

    const fsp = require('node:fs/promises')
    const origWriteFile = fsp.writeFile
    const origRename = fsp.rename
    const prefsPath = path.join(ctx.tmpDir, 'orin-preferences.json')
    let inFlight = 0
    let maxConcurrent = 0
    let writeIndex = 0
    const renameTargets = []

    fsp.writeFile = async function (target, data, ...rest) {
      const targetStr = String(target)
      if (path.dirname(path.resolve(targetStr)) === path.resolve(ctx.tmpDir) && targetStr.includes('orin-preferences.json')) {
        assert.notEqual(path.resolve(targetStr), path.resolve(prefsPath), 'preferences must be written to temp file before rename')
        inFlight += 1
        maxConcurrent = Math.max(maxConcurrent, inFlight)
        const myIdx = writeIndex++
        // Delay earlier write longer than later writes to expose any missing serialization
        await new Promise((r) => setTimeout(r, myIdx === 0 ? 40 : 5))
        try {
          return await origWriteFile.call(this, target, data, ...rest)
        } finally {
          inFlight -= 1
        }
      }
      return origWriteFile.call(this, target, data, ...rest)
    }

    fsp.rename = async function (src, dest, ...rest) {
      if (path.resolve(String(dest)) === path.resolve(prefsPath)) {
        renameTargets.push({ src: String(src), dest: String(dest) })
      }
      return origRename.call(this, src, dest, ...rest)
    }

    try {
      await Promise.all([
        setWindowTheme(mainEvent, { background: '#111111', symbol: '#eeeeee' }),
        setPreferences(mainEvent, { closeBehavior: 'quit' }),
        setWindowTheme(mainEvent, { background: '#223344', symbol: '#ddeeff' }),
      ])

      assert.equal(maxConcurrent, 1, 'preference writes must be serialized')
      assert.ok(renameTargets.length >= 1, 'preferences must be persisted via atomic rename')
      const stored = JSON.parse(fs.readFileSync(prefsPath, 'utf8'))
      assert.deepEqual(stored, {
        closeBehavior: 'quit',
        windowTheme: { background: '#223344', symbol: '#ddeeff' },
      })
      // No leftover .tmp files
      const leftovers = fs.readdirSync(ctx.tmpDir).filter((name) => name.startsWith('orin-preferences.json.'))
      assert.deepEqual(leftovers, [])
    } finally {
      fsp.writeFile = origWriteFile
      fsp.rename = origRename
    }
  })
})
