'use strict'

const CLOSE_BEHAVIORS = Object.freeze(['ask', 'background', 'quit'])

const DEFAULT_WINDOW_THEME = Object.freeze({
  background: '#101014',
  symbol: '#f4f3f8',
})

const TITLE_BAR_OVERLAY_COLOR = '#00000000'
const TITLE_BAR_OVERLAY_HEIGHT = 40

// Strict 6-digit hex color with absolute start/end anchors (no multiline flag).
const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/

function isPlainObject(value) {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const proto = Object.getPrototypeOf(value)
  return proto === Object.prototype || proto === null
}

function isValidHexColor(value) {
  return typeof value === 'string' && HEX_COLOR_RE.test(value)
}

function readOwnDataProperty(obj, key) {
  const desc = Object.getOwnPropertyDescriptor(obj, key)
  if (!desc || !desc.enumerable || 'get' in desc || 'set' in desc) {
    return { ok: false, value: undefined }
  }
  return { ok: true, value: desc.value }
}

function parseWindowThemePayload(payload) {
  if (payload === null) {
    return { valid: true, theme: null }
  }
  if (!isPlainObject(payload)) {
    return { valid: false, theme: null }
  }
  if (Object.getOwnPropertySymbols(payload).length > 0) {
    return { valid: false, theme: null }
  }
  const keys = Object.keys(payload)
  if (keys.length !== 2) {
    return { valid: false, theme: null }
  }
  const bgProp = readOwnDataProperty(payload, 'background')
  const symbolProp = readOwnDataProperty(payload, 'symbol')
  if (!bgProp.ok || !symbolProp.ok) {
    return { valid: false, theme: null }
  }
  if (!isValidHexColor(bgProp.value) || !isValidHexColor(symbolProp.value)) {
    return { valid: false, theme: null }
  }
  return {
    valid: true,
    theme: {
      background: bgProp.value.toLowerCase(),
      symbol: symbolProp.value.toLowerCase(),
    },
  }
}

function windowThemesEqual(a, b) {
  const left = a || null
  const right = b || null
  if (left === null && right === null) return true
  if (left === null || right === null) return false
  return left.background === right.background && left.symbol === right.symbol
}

function resolveWindowTheme(theme) {
  if (theme && isValidHexColor(theme.background) && isValidHexColor(theme.symbol)) {
    return {
      background: theme.background.toLowerCase(),
      symbol: theme.symbol.toLowerCase(),
    }
  }
  return { ...DEFAULT_WINDOW_THEME }
}

function buildTitleBarOverlay(theme) {
  const effective = resolveWindowTheme(theme)
  return {
    color: TITLE_BAR_OVERLAY_COLOR,
    symbolColor: effective.symbol,
    height: TITLE_BAR_OVERLAY_HEIGHT,
  }
}

function clonePreferences(prefs) {
  const closeBehavior = prefs && CLOSE_BEHAVIORS.includes(prefs.closeBehavior)
    ? prefs.closeBehavior
    : 'ask'
  const out = { closeBehavior }
  if (prefs && prefs.windowTheme) {
    out.windowTheme = {
      background: prefs.windowTheme.background,
      symbol: prefs.windowTheme.symbol,
    }
  }
  return out
}

function sanitizeStoredPreferences(raw) {
  if (!isPlainObject(raw)) {
    return { closeBehavior: 'ask' }
  }
  const closeBehavior = CLOSE_BEHAVIORS.includes(raw.closeBehavior) ? raw.closeBehavior : 'ask'
  const out = { closeBehavior }
  if (Object.prototype.hasOwnProperty.call(raw, 'windowTheme') && raw.windowTheme !== null && raw.windowTheme !== undefined) {
    const parsed = parseWindowThemePayload(raw.windowTheme)
    if (parsed.valid && parsed.theme !== null) {
      out.windowTheme = parsed.theme
    }
  }
  return out
}

function mergeCloseBehaviorPreference(current, value) {
  const safeCurrent = sanitizeStoredPreferences(current)
  const behavior = isPlainObject(value) ? value.closeBehavior : undefined
  if (!CLOSE_BEHAVIORS.includes(behavior) || behavior === safeCurrent.closeBehavior) {
    return { changed: false, next: clonePreferences(safeCurrent) }
  }
  const next = clonePreferences(safeCurrent)
  next.closeBehavior = behavior
  return { changed: true, next }
}

function withWindowThemePreference(current, nextTheme) {
  const safeCurrent = sanitizeStoredPreferences(current)
  const currentTheme = safeCurrent.windowTheme || null
  if (windowThemesEqual(currentTheme, nextTheme)) {
    return { changed: false, next: clonePreferences(safeCurrent) }
  }
  const next = { closeBehavior: safeCurrent.closeBehavior }
  if (nextTheme !== null) {
    next.windowTheme = {
      background: nextTheme.background,
      symbol: nextTheme.symbol,
    }
  }
  return { changed: true, next }
}

function applyWindowTheme(win, theme, options = {}) {
  const { includeTitleBarOverlay = true } = options
  if (!win || (typeof win.isDestroyed === 'function' && win.isDestroyed())) {
    return false
  }
  const effective = resolveWindowTheme(theme)
  if (typeof win.setBackgroundColor === 'function') {
    try {
      win.setBackgroundColor(effective.background)
    } catch {
      // Tolerate platforms or window states where setBackgroundColor is unsupported.
    }
  }
  if (includeTitleBarOverlay && typeof win.setTitleBarOverlay === 'function') {
    try {
      win.setTitleBarOverlay(buildTitleBarOverlay(effective))
    } catch {
      // Tolerate platforms without titleBarOverlay support (e.g. macOS/Linux).
    }
  }
  return true
}

function isMainWindowMainFrame(event, mainWindow, fromAppFn) {
  if (typeof fromAppFn !== 'function' || !fromAppFn(event)) return false
  if (!mainWindow || (typeof mainWindow.isDestroyed === 'function' && mainWindow.isDestroyed())) {
    return false
  }
  const mainWebContents = mainWindow.webContents
  if (!mainWebContents) return false
  const sender = event && event.sender
  if (!sender) return false
  const matchesMainWebContents =
    sender === mainWebContents ||
    (typeof sender.id === 'number' && typeof mainWebContents.id === 'number' && sender.id === mainWebContents.id)
  if (!matchesMainWebContents) return false
  const frame = event.senderFrame
  if (!frame) return false
  if (frame.parent != null) return false
  if ('top' in frame && frame.top !== frame) return false
  if (frame.isMainFrame === false) return false
  if (mainWebContents.mainFrame && frame !== mainWebContents.mainFrame) return false
  return true
}

module.exports = {
  CLOSE_BEHAVIORS,
  DEFAULT_WINDOW_THEME,
  TITLE_BAR_OVERLAY_COLOR,
  TITLE_BAR_OVERLAY_HEIGHT,
  HEX_COLOR_RE,
  isPlainObject,
  isValidHexColor,
  parseWindowThemePayload,
  windowThemesEqual,
  resolveWindowTheme,
  buildTitleBarOverlay,
  clonePreferences,
  sanitizeStoredPreferences,
  mergeCloseBehaviorPreference,
  withWindowThemePreference,
  applyWindowTheme,
  isMainWindowMainFrame,
}
