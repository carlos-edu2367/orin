const test = require('node:test')
const assert = require('node:assert/strict')

const {
  DEFAULT_RELEASE_URL,
  UPDATE_CHECK_INTERVAL_MS,
  isNewerVersion,
  repositoryReleaseUrl,
  rollbackCommandArgs,
  safeCodeModeNotification,
  shouldCheckForUpdate,
  updateRelease,
  updateReleaseFromStatus,
} = require('../electron/update_helpers.cjs')

test('isNewerVersion handles SemVer core and prerelease precedence (1.0.0 > 1.0.0-rc.1 > 1.0.0-beta.1)', () => {
  assert.equal(isNewerVersion('1.0.0', '1.0.0-rc.1'), true)
  assert.equal(isNewerVersion('1.0.0-rc.1', '1.0.0'), false)
  assert.equal(isNewerVersion('1.0.0-rc.1', '1.0.0-beta.1'), true)
  assert.equal(isNewerVersion('1.0.0-beta.2', '1.0.0-beta.10'), false)
  assert.equal(isNewerVersion('1.0.0-beta.10', '1.0.0-beta.2'), true)
  assert.equal(isNewerVersion('v0.14.0', '0.13.8'), true)
  assert.equal(isNewerVersion('0.13.8', '0.13.8'), false)
  assert.equal(isNewerVersion('0.13.8+build.1', '0.13.8+build.2'), false)
})

test('repositoryReleaseUrl and updateRelease reject untrusted hosts and normalize valid releases', () => {
  assert.equal(
    repositoryReleaseUrl('https://github.com/carlos-edu2367/orin/releases/tag/v1.0.0'),
    'https://github.com/carlos-edu2367/orin/releases/tag/v1.0.0',
  )
  assert.equal(repositoryReleaseUrl('https://evil.example/release'), DEFAULT_RELEASE_URL)
  assert.deepEqual(
    updateRelease({ version: '0.14.0', release_url: 'https://evil.example/x' }),
    { version: '0.14.0', releaseUrl: DEFAULT_RELEASE_URL },
  )
  assert.equal(updateRelease({}), null)
})

test('safeCodeModeNotification enforces length bounds and deep-link sanitization', () => {
  assert.equal(
    safeCodeModeNotification({
      title: 'Sessao concluida',
      body: 'Pronto para revisar.',
      tag: 'orin:conv:abc_123',
      conversationId: 'conv-123',
      projectId: 'proj-1',
    }),
    true,
  )
  assert.equal(
    safeCodeModeNotification({
      title: 'X'.repeat(81),
      body: 'ok',
    }),
    false,
  )
  assert.equal(
    safeCodeModeNotification({
      title: 'ok',
      body: 'ok',
      conversationId: '../etc/passwd',
    }),
    false,
  )
})

test('shouldCheckForUpdate enforces 6h wall-clock interval and handles clock jumps', () => {
  const now = Date.parse('2026-12-02T12:00:00Z')
  assert.equal(UPDATE_CHECK_INTERVAL_MS, 6 * 60 * 60 * 1000)
  assert.equal(shouldCheckForUpdate(null, now), true)
  assert.equal(shouldCheckForUpdate('invalid', now), true)
  assert.equal(shouldCheckForUpdate('2026-12-02T07:00:00Z', now), false) // 5h ago
  assert.equal(shouldCheckForUpdate('2026-12-02T06:00:00Z', now), true) // 6h ago
  assert.equal(shouldCheckForUpdate('2026-12-02T13:00:00Z', now), true) // backwards clock jump
})

test('updateReleaseFromStatus and rollbackCommandArgs map backend status and rollback flags', () => {
  assert.equal(updateReleaseFromStatus({ update_available: false, latest_release: { version: '1.2.0', url: DEFAULT_RELEASE_URL } }), null)
  assert.deepEqual(
    updateReleaseFromStatus({
      update_available: true,
      latest_release: { version: '1.2.0', url: 'https://github.com/carlos-edu2367/orin/releases/tag/v1.2.0' },
    }),
    { version: '1.2.0', releaseUrl: 'https://github.com/carlos-edu2367/orin/releases/tag/v1.2.0' },
  )
  assert.deepEqual(rollbackCommandArgs(['-m', 'agentos.launcher']), [
    '-m', 'agentos.launcher', 'update', '--rollback', '--restart', '--detach',
  ])
  assert.deepEqual(rollbackCommandArgs([], { restoreDb: true }), [
    'update', '--rollback', '--restore-db', '--yes', '--restart', '--detach',
  ])
})
