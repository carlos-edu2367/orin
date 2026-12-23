'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const {
  buildOrinPcScreenUrl,
  buildOrinPcWindowOptions,
  createOrinPcWindowController,
} = require('../electron/orin_pc_window.cjs')

test('buildOrinPcScreenUrl builds canonical /orin-pc/screen URL and rejects invalid inputs', () => {
  assert.equal(buildOrinPcScreenUrl('http://127.0.0.1:49200'), 'http://127.0.0.1:49200/orin-pc/screen')
  assert.equal(buildOrinPcScreenUrl('http://127.0.0.1:49200/chats/123'), 'http://127.0.0.1:49200/orin-pc/screen')
  assert.equal(buildOrinPcScreenUrl(''), null)
  assert.equal(buildOrinPcScreenUrl(null), null)
  assert.equal(buildOrinPcScreenUrl('file:///etc/passwd'), null)
})

test('buildOrinPcWindowOptions enforces secure webPreferences matching main window', () => {
  const opts = buildOrinPcWindowOptions({ preloadPath: '/app/preload.cjs', iconPath: '/app/icon.png' })
  assert.equal(opts.webPreferences.preload, '/app/preload.cjs')
  assert.equal(opts.webPreferences.contextIsolation, true)
  assert.equal(opts.webPreferences.nodeIntegration, false)
  assert.equal(opts.webPreferences.sandbox, true)
  assert.equal(opts.icon, '/app/icon.png')
  assert.equal(opts.backgroundColor, '#101014')
})

test('buildOrinPcWindowOptions accepts valid backgroundColor and falls back on invalid values', () => {
  const themed = buildOrinPcWindowOptions({
    preloadPath: '/app/preload.cjs',
    iconPath: '/app/icon.png',
    backgroundColor: '#FAF9F6',
  })
  assert.equal(themed.backgroundColor, '#faf9f6')

  const fallback = buildOrinPcWindowOptions({
    preloadPath: '/app/preload.cjs',
    iconPath: '/app/icon.png',
    backgroundColor: 'not-a-color',
  })
  assert.equal(fallback.backgroundColor, '#101014')
})

test('createOrinPcWindowController reuses single window, focuses if minimized, and recreates after close', async () => {
  const created = []
  const protectedWins = []

  class StubWindow extends EventEmitter {
    constructor() {
      super()
      this._destroyed = false
      this._minimized = false
      this.loadedUrls = []
      this.showCalls = 0
      this.focusCalls = 0
      this.restoreCalls = 0
    }
    isDestroyed() { return this._destroyed }
    isMinimized() { return this._minimized }
    show() { this.showCalls += 1 }
    focus() { this.focusCalls += 1 }
    restore() { this.restoreCalls += 1; this._minimized = false }
    async loadURL(url) { this.loadedUrls.push(url) }
    destroy() {
      this._destroyed = true
      this.emit('closed')
    }
  }

  let currentAppUrl = null
  const controller = createOrinPcWindowController({
    createWindow: () => {
      const win = new StubWindow()
      created.push(win)
      return win
    },
    protectNavigation: (win) => protectedWins.push(win),
    getAppUrl: () => currentAppUrl,
  })

  // Before appUrl is known, open returns false without creating a window
  assert.equal(await controller.open(), false)
  assert.equal(created.length, 0)

  currentAppUrl = 'http://127.0.0.1:49200/'
  assert.equal(await controller.open(), true)
  assert.equal(created.length, 1)
  assert.equal(protectedWins.length, 1)
  assert.deepEqual(created[0].loadedUrls, ['http://127.0.0.1:49200/orin-pc/screen'])
  assert.equal(created[0].showCalls, 1)
  assert.equal(created[0].focusCalls, 1)

  // Second call reuses existing window and restores it when minimized
  created[0]._minimized = true
  assert.equal(await controller.open(), true)
  assert.equal(created.length, 1)
  assert.equal(created[0].restoreCalls, 1)
  assert.equal(created[0].focusCalls, 2)

  // Closing the window clears the reference so a later call creates a new window
  created[0].destroy()
  assert.equal(controller.getWindow(), null)
  assert.equal(await controller.open(), true)
  assert.equal(created.length, 2)
})
