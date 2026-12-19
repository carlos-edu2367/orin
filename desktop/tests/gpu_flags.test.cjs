'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const {
  WINDOWS_ANGLE_BACKEND,
  WINDOWS_DISABLED_FEATURES,
  configureWindowsGpuSwitches,
  mergeDisableFeatures,
} = require('../electron/gpu_flags.cjs')

function createFakeCommandLine(initialSwitches = {}) {
  const switches = new Map(Object.entries(initialSwitches))
  const calls = []
  return {
    calls,
    switches,
    hasSwitch(name) {
      return switches.has(name)
    },
    getSwitchValue(name) {
      return switches.has(name) ? String(switches.get(name)) : ''
    },
    appendSwitch(name, value = '') {
      calls.push([name, value])
      switches.set(name, value)
    },
  }
}

test('Windows default: disables SkiaGraphite and CalculateNativeWinOcclusion and selects D3D11 ANGLE', () => {
  const commandLine = createFakeCommandLine()
  const result = configureWindowsGpuSwitches(commandLine, {
    platform: 'win32',
    env: {},
  })

  assert.deepEqual(result, {
    applied: true,
    reason: 'applied',
    disableFeatures: 'SkiaGraphite,CalculateNativeWinOcclusion',
    useAngle: WINDOWS_ANGLE_BACKEND,
  })
  assert.deepEqual(commandLine.calls, [
    ['disable-features', WINDOWS_DISABLED_FEATURES.join(',')],
    ['use-angle', 'd3d11'],
  ])
  assert.equal(commandLine.getSwitchValue('disable-features'), 'SkiaGraphite,CalculateNativeWinOcclusion')
  assert.equal(commandLine.getSwitchValue('use-angle'), 'd3d11')
})

test('Windows with pre-existing disable-features: merges without duplicates and trims blanks', () => {
  const commandLine = createFakeCommandLine({
    'disable-features': ' HardwareMediaKeyHandling , SkiaGraphite, , CustomFeature ',
  })
  const result = configureWindowsGpuSwitches(commandLine, {
    platform: 'win32',
    env: {},
  })

  assert.equal(result.applied, true)
  assert.equal(
    result.disableFeatures,
    'HardwareMediaKeyHandling,SkiaGraphite,CustomFeature,CalculateNativeWinOcclusion',
  )
  assert.equal(
    commandLine.getSwitchValue('disable-features'),
    'HardwareMediaKeyHandling,SkiaGraphite,CustomFeature,CalculateNativeWinOcclusion',
  )
  assert.equal(commandLine.getSwitchValue('use-angle'), 'd3d11')
})

test('Windows with pre-existing --use-angle: preserves user backend while still disabling unstable features', () => {
  const commandLine = createFakeCommandLine({ 'use-angle': 'gl' })
  const result = configureWindowsGpuSwitches(commandLine, {
    platform: 'win32',
    env: {},
  })

  assert.deepEqual(result, {
    applied: true,
    reason: 'applied',
    disableFeatures: 'SkiaGraphite,CalculateNativeWinOcclusion',
    useAngle: null,
  })
  assert.deepEqual(commandLine.calls, [
    ['disable-features', 'SkiaGraphite,CalculateNativeWinOcclusion'],
  ])
  assert.equal(commandLine.getSwitchValue('use-angle'), 'gl')
})

test('Windows with partial commandLine stub without hasSwitch still respects getSwitchValue for use-angle', () => {
  const calls = []
  const partialCommandLine = {
    getSwitchValue(name) {
      return name === 'use-angle' ? 'vulkan' : ''
    },
    appendSwitch(name, value) {
      calls.push([name, value])
    },
  }
  const result = configureWindowsGpuSwitches(partialCommandLine, {
    platform: 'win32',
    env: {},
  })

  assert.equal(result.applied, true)
  assert.equal(result.useAngle, null)
  assert.deepEqual(calls, [['disable-features', 'SkiaGraphite,CalculateNativeWinOcclusion']])
})

test('Windows opt-in ORIN_ENABLE_SKIA_GRAPHITE=1 skips all GPU switch overrides', () => {
  const commandLine = createFakeCommandLine({ 'disable-features': 'KeepMe' })
  const result = configureWindowsGpuSwitches(commandLine, {
    platform: 'win32',
    env: { ORIN_ENABLE_SKIA_GRAPHITE: '1' },
  })

  assert.deepEqual(result, {
    applied: false,
    reason: 'opt-in',
    disableFeatures: null,
    useAngle: null,
  })
  assert.deepEqual(commandLine.calls, [])
  assert.equal(commandLine.getSwitchValue('disable-features'), 'KeepMe')
  assert.equal(commandLine.hasSwitch('use-angle'), false)
})

test('Windows with ORIN_ENABLE_SKIA_GRAPHITE set to values other than "1" still applies stable flags', () => {
  for (const value of ['', '0', 'false', 'yes']) {
    const commandLine = createFakeCommandLine()
    const result = configureWindowsGpuSwitches(commandLine, {
      platform: 'win32',
      env: { ORIN_ENABLE_SKIA_GRAPHITE: value },
    })
    assert.equal(result.applied, true)
    assert.equal(commandLine.getSwitchValue('use-angle'), 'd3d11')
  }
})

test('macOS and Linux leave commandLine untouched', () => {
  for (const platform of ['darwin', 'linux']) {
    const commandLine = createFakeCommandLine()
    const result = configureWindowsGpuSwitches(commandLine, {
      platform,
      env: {},
    })
    assert.deepEqual(result, {
      applied: false,
      reason: 'non-windows',
      disableFeatures: null,
      useAngle: null,
    })
    assert.deepEqual(commandLine.calls, [])
  }
})

test('handles missing or incomplete commandLine objects gracefully', () => {
  assert.deepEqual(
    configureWindowsGpuSwitches(null, { platform: 'win32', env: {} }),
    { applied: false, reason: 'no-command-line', disableFeatures: null, useAngle: null },
  )
  assert.equal(mergeDisableFeatures(''), 'SkiaGraphite,CalculateNativeWinOcclusion')
})
