'use strict'

const { DEFAULT_WINDOW_THEME, isValidHexColor } = require('./window_theme.cjs')

function buildOrinPcScreenUrl(appUrl) {
  if (typeof appUrl !== 'string' || !appUrl.trim()) return null
  try {
    const parsed = new URL(appUrl)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null
    return new URL('/orin-pc/screen', parsed.origin).toString()
  } catch {
    return null
  }
}

function buildOrinPcWindowOptions({ preloadPath, iconPath, backgroundColor }) {
  const safeBackground = isValidHexColor(backgroundColor)
    ? backgroundColor.toLowerCase()
    : DEFAULT_WINDOW_THEME.background
  return {
    width: 1280,
    height: 800,
    minWidth: 720,
    minHeight: 480,
    show: false,
    backgroundColor: safeBackground,
    title: 'Orin PC',
    icon: iconPath,
    autoHideMenuBar: true,
    webPreferences: {
      preload: preloadPath,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: true,
    },
  }
}

function createOrinPcWindowController({ createWindow, protectNavigation, getAppUrl }) {
  let activeWindow = null

  async function open() {
    if (activeWindow && !activeWindow.isDestroyed()) {
      if (typeof activeWindow.isMinimized === 'function' && activeWindow.isMinimized()) {
        activeWindow.restore()
      }
      if (typeof activeWindow.show === 'function') activeWindow.show()
      if (typeof activeWindow.focus === 'function') activeWindow.focus()
      return true
    }

    const screenUrl = buildOrinPcScreenUrl(getAppUrl())
    if (!screenUrl) return false

    const win = createWindow()
    activeWindow = win
    if (typeof protectNavigation === 'function') {
      protectNavigation(win)
    }
    if (typeof win.on === 'function') {
      win.on('closed', () => {
        if (activeWindow === win) {
          activeWindow = null
        }
      })
    }

    await win.loadURL(screenUrl)
    if (typeof win.show === 'function') win.show()
    if (typeof win.focus === 'function') win.focus()
    return true
  }

  function destroyIfOpen() {
    if (activeWindow && !activeWindow.isDestroyed()) {
      activeWindow.destroy()
    }
    activeWindow = null
  }

  function getWindow() {
    return activeWindow && !activeWindow.isDestroyed() ? activeWindow : null
  }

  return { open, destroyIfOpen, getWindow }
}

module.exports = {
  buildOrinPcScreenUrl,
  buildOrinPcWindowOptions,
  createOrinPcWindowController,
}
