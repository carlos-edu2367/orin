'use strict'

const SAFE_ID_PATTERN = /^[a-zA-Z0-9_-]{1,128}$/
const CONTROL_CHAR_PATTERN = /[\x00-\x1f\x7f]/

function isSafeId(value) {
  return typeof value === 'string' && SAFE_ID_PATTERN.test(value)
}

function isValidNotificationTag(value) {
  return (
    typeof value === 'string'
    && value.length >= 1
    && value.length <= 128
    && !CONTROL_CHAR_PATTERN.test(value)
  )
}

function sanitizeDeepLinkTarget(value) {
  if (!value || typeof value !== 'object') return null
  if (!isSafeId(value.conversationId)) return null

  let projectId = null
  if (value.projectId !== undefined && value.projectId !== null && value.projectId !== '') {
    if (!isSafeId(value.projectId)) return null
    projectId = value.projectId
  }

  return {
    conversationId: value.conversationId,
    projectId,
  }
}

function decideCrashAction(attempts, maxAutoReloads = 1) {
  return attempts <= maxAutoReloads ? 'reload' : 'dialog'
}

function createRecoveryTracker(options = {}) {
  const maxAutoReloads = Number.isInteger(options.maxAutoReloads) && options.maxAutoReloads >= 0
    ? options.maxAutoReloads
    : 1
  const windowMs = typeof options.windowMs === 'number' && options.windowMs > 0
    ? options.windowMs
    : 60_000
  const now = typeof options.now === 'function' ? options.now : Date.now

  let failureTimestamps = []

  function recordFailure(reason) {
    const ts = now()
    failureTimestamps = failureTimestamps.filter((item) => ts - item < windowMs)
    failureTimestamps.push(ts)
    const attempts = failureTimestamps.length
    return {
      action: decideCrashAction(attempts, maxAutoReloads),
      attempts,
      reason: typeof reason === 'string' && reason.trim() ? reason.trim() : 'unknown',
    }
  }

  function reset() {
    failureTimestamps = []
  }

  return {
    recordFailure,
    reset,
  }
}

function isIgnorableLoadError(errorCode, validatedURL, appUrl) {
  // Chromium ERR_ABORTED (-3) happens normally on superseded navigations / redirects.
  if (errorCode === -3) return true
  if (typeof appUrl === 'string' && appUrl.length > 0 && typeof validatedURL === 'string' && validatedURL.length > 0) {
    try {
      const target = new URL(validatedURL)
      const expected = new URL(appUrl)
      if ((target.protocol === 'http:' || target.protocol === 'https:') && target.origin !== expected.origin) {
        return true
      }
    } catch {
      return false
    }
  }
  return false
}

function shouldRecoverChildProcessGone(details) {
  if (!details || typeof details !== 'object') return false
  if (details.type !== 'GPU') return false
  const reason = typeof details.reason === 'string' ? details.reason.trim() : ''
  return reason !== '' && reason !== 'clean-exit'
}

module.exports = {
  SAFE_ID_PATTERN,
  createRecoveryTracker,
  decideCrashAction,
  isIgnorableLoadError,
  isValidNotificationTag,
  sanitizeDeepLinkTarget,
  shouldRecoverChildProcessGone,
}
