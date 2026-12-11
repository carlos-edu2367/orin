'use strict'

const LIVE_VOICE_ACCELERATOR = 'CommandOrControl+Shift+L'

function normalizeWindowKey(windowId) {
  if (typeof windowId === 'number' && Number.isFinite(windowId)) {
    return `win:${Math.trunc(windowId)}`
  }
  if (typeof windowId === 'string' && windowId.trim()) {
    return windowId.trim()
  }
  return 'default'
}

/**
 * Pure controller that tracks which Electron windows currently hold keyboard
 * capture inside an Orin PC surface. While at least one window holds capture,
 * system-wide globalShortcut entries are unregistered so keys like Ctrl+Shift+L
 * reach the Linux desktop instead of triggering Orin's global shortcuts.
 */
function createPcKeyboardCaptureController({ globalShortcut, shortcuts = [] } = {}) {
  const capturedWindows = new Set()
  let enabled = false
  let registered = false

  function registerAll() {
    if (!enabled || registered || capturedWindows.size > 0) return false
    if (!globalShortcut || typeof globalShortcut.register !== 'function') return false
    let anyRegistered = false
    for (const entry of shortcuts) {
      if (!entry || typeof entry.accelerator !== 'string' || typeof entry.handler !== 'function') {
        continue
      }
      try {
        const result = globalShortcut.register(entry.accelerator, entry.handler)
        if (result !== false) {
          anyRegistered = true
        }
      } catch {
        // Shortcut registration is optional on restricted window managers.
      }
    }
    registered = anyRegistered
    return registered
  }

  function unregisterAll() {
    if (!registered) return false
    if (globalShortcut && typeof globalShortcut.unregister === 'function') {
      for (const entry of shortcuts) {
        if (!entry || typeof entry.accelerator !== 'string') continue
        try {
          globalShortcut.unregister(entry.accelerator)
        } catch {
          // Ignore unregister failures during teardown or restricted environments.
        }
      }
    }
    registered = false
    return true
  }

  function enable() {
    enabled = true
    if (capturedWindows.size === 0) {
      registerAll()
    }
  }

  function disable() {
    enabled = false
    capturedWindows.clear()
    unregisterAll()
  }

  function setCaptured(windowId, active) {
    const key = normalizeWindowKey(windowId)
    const shouldCapture = Boolean(active)
    if (shouldCapture) {
      const wasEmpty = capturedWindows.size === 0
      capturedWindows.add(key)
      if (wasEmpty) {
        unregisterAll()
      }
    } else {
      capturedWindows.delete(key)
      if (capturedWindows.size === 0 && enabled) {
        registerAll()
      }
    }
    return {
      capturedCount: capturedWindows.size,
      shortcutsActive: registered,
    }
  }

  function releaseWindow(windowId) {
    return setCaptured(windowId, false)
  }

  return {
    enable,
    disable,
    setCaptured,
    releaseWindow,
    isCaptured: () => capturedWindows.size > 0,
    capturedCount: () => capturedWindows.size,
    areShortcutsRegistered: () => registered,
  }
}

module.exports = {
  LIVE_VOICE_ACCELERATOR,
  createPcKeyboardCaptureController,
  normalizeWindowKey,
}
