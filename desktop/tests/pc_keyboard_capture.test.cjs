'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const {
  LIVE_VOICE_ACCELERATOR,
  createPcKeyboardCaptureController,
  normalizeWindowKey,
} = require('../electron/pc_keyboard_capture.cjs')

test('normalizeWindowKey handles numeric ids, strings, and empty values safely', () => {
  assert.equal(normalizeWindowKey(7), 'win:7')
  assert.equal(normalizeWindowKey('  standalone  '), 'standalone')
  assert.equal(normalizeWindowKey(null), 'default')
  assert.equal(normalizeWindowKey(undefined), 'default')
  assert.equal(normalizeWindowKey(''), 'default')
})

test('suspends global shortcuts while any window captures PC keyboard and restores once all release', () => {
  const registered = new Map()
  const events = []
  const fakeGlobalShortcut = {
    register(accelerator, handler) {
      events.push(['register', accelerator])
      registered.set(accelerator, handler)
      return true
    },
    unregister(accelerator) {
      events.push(['unregister', accelerator])
      registered.delete(accelerator)
    },
  }

  let triggered = 0
  const controller = createPcKeyboardCaptureController({
    globalShortcut: fakeGlobalShortcut,
    shortcuts: [
      { accelerator: LIVE_VOICE_ACCELERATOR, handler: () => { triggered += 1 } },
    ],
  })

  // Before enable(), nothing is registered
  assert.equal(controller.areShortcutsRegistered(), false)
  controller.enable()
  assert.equal(controller.areShortcutsRegistered(), true)
  assert.equal(registered.has(LIVE_VOICE_ACCELERATOR), true)

  // Main window captures keyboard -> globalShortcut unregistered
  const s1 = controller.setCaptured(1, true)
  assert.equal(s1.capturedCount, 1)
  assert.equal(s1.shortcutsActive, false)
  assert.equal(registered.has(LIVE_VOICE_ACCELERATOR), false)

  // Standalone Orin PC window also captures -> still unregistered, no duplicate unregister
  const eventsAfterFirst = events.length
  const s2 = controller.setCaptured(2, true)
  assert.equal(s2.capturedCount, 2)
  assert.equal(s2.shortcutsActive, false)
  assert.equal(events.length, eventsAfterFirst)

  // Main window blurs/releases -> standalone window still holds capture, so shortcuts remain unregistered
  const s3 = controller.setCaptured(1, false)
  assert.equal(s3.capturedCount, 1)
  assert.equal(s3.shortcutsActive, false)
  assert.equal(registered.has(LIVE_VOICE_ACCELERATOR), false)

  // Standalone window closes -> releaseWindow brings count to 0 and re-registers globalShortcut
  const s4 = controller.releaseWindow(2)
  assert.equal(s4.capturedCount, 0)
  assert.equal(s4.shortcutsActive, true)
  assert.equal(registered.has(LIVE_VOICE_ACCELERATOR), true)

  // Triggering the restored shortcut handler works
  registered.get(LIVE_VOICE_ACCELERATOR)()
  assert.equal(triggered, 1)

  // Releasing again is idempotent (no duplicate register)
  const eventsBeforeIdempotent = events.length
  controller.releaseWindow(2)
  assert.equal(events.length, eventsBeforeIdempotent)

  // Disable tears down shortcuts cleanly
  controller.disable()
  assert.equal(controller.areShortcutsRegistered(), false)
  assert.equal(registered.has(LIVE_VOICE_ACCELERATOR), false)
})

test('tolerates throwing globalShortcut implementations without crashing', () => {
  const broken = {
    register() { throw new Error('blocked') },
    unregister() { throw new Error('blocked') },
  }
  const controller = createPcKeyboardCaptureController({
    globalShortcut: broken,
    shortcuts: [{ accelerator: LIVE_VOICE_ACCELERATOR, handler: () => {} }],
  })
  assert.doesNotThrow(() => controller.enable())
  assert.doesNotThrow(() => controller.setCaptured(1, true))
  assert.doesNotThrow(() => controller.setCaptured(1, false))
  assert.doesNotThrow(() => controller.disable())
})
