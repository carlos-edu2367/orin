'use strict'

const WINDOWS_DISABLED_FEATURES = Object.freeze([
  'SkiaGraphite',
  'CalculateNativeWinOcclusion',
])

const WINDOWS_ANGLE_BACKEND = 'd3d11'

function parseFeatureList(raw) {
  if (typeof raw !== 'string' || !raw.trim()) return []
  return raw
    .split(',')
    .map((item) => item.trim())
    .filter(Boolean)
}

function mergeDisableFeatures(existingValue, requiredFeatures = WINDOWS_DISABLED_FEATURES) {
  const merged = []
  const seen = new Set()
  for (const item of [...parseFeatureList(existingValue), ...requiredFeatures]) {
    if (!seen.has(item)) {
      seen.add(item)
      merged.push(item)
    }
  }
  return merged.join(',')
}

function hasSwitchConfigured(commandLine, name) {
  if (typeof commandLine.hasSwitch === 'function' && commandLine.hasSwitch(name)) {
    return true
  }
  if (typeof commandLine.getSwitchValue === 'function') {
    const value = commandLine.getSwitchValue(name)
    if (typeof value === 'string' && value.trim() !== '') {
      return true
    }
  }
  return false
}

/**
 * Apply stable Chromium/Electron GPU switches on Windows before app.whenReady().
 *
 * On Windows 11 with recent GPUs and multi-monitor mixed DPI scaling, Chromium's
 * SkiaGraphite backend combined with CalculateNativeWinOcclusion can freeze the
 * BrowserWindow surface on a solid dark frame while the backend stays alive.
 * Opt out by setting ORIN_ENABLE_SKIA_GRAPHITE=1.
 */
function configureWindowsGpuSwitches(
  commandLine,
  {
    platform = process.platform,
    env = process.env,
  } = {},
) {
  if (platform !== 'win32') {
    return { applied: false, reason: 'non-windows', disableFeatures: null, useAngle: null }
  }
  if (env && env.ORIN_ENABLE_SKIA_GRAPHITE === '1') {
    return { applied: false, reason: 'opt-in', disableFeatures: null, useAngle: null }
  }
  if (!commandLine || typeof commandLine.appendSwitch !== 'function') {
    return { applied: false, reason: 'no-command-line', disableFeatures: null, useAngle: null }
  }

  const existingDisabled = typeof commandLine.getSwitchValue === 'function'
    ? commandLine.getSwitchValue('disable-features')
    : ''
  const disableFeatures = mergeDisableFeatures(existingDisabled, WINDOWS_DISABLED_FEATURES)
  commandLine.appendSwitch('disable-features', disableFeatures)

  let useAngle = null
  if (!hasSwitchConfigured(commandLine, 'use-angle')) {
    commandLine.appendSwitch('use-angle', WINDOWS_ANGLE_BACKEND)
    useAngle = WINDOWS_ANGLE_BACKEND
  }

  return {
    applied: true,
    reason: 'applied',
    disableFeatures,
    useAngle,
  }
}

module.exports = {
  WINDOWS_ANGLE_BACKEND,
  WINDOWS_DISABLED_FEATURES,
  configureWindowsGpuSwitches,
  mergeDisableFeatures,
}
