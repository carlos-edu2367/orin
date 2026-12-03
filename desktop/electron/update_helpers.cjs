const { isValidNotificationTag, sanitizeDeepLinkTarget } = require('./recovery.cjs')

const DEFAULT_RELEASE_URL = 'https://github.com/carlos-edu2367/orin/releases/latest'
const ALLOWED_RELEASE_PREFIX = 'https://github.com/carlos-edu2367/orin/releases/'
const UPDATE_CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000
const UPDATE_TICK_INTERVAL_MS = 5 * 60 * 1000

function repositoryReleaseUrl(value) {
  return typeof value === 'string' && value.startsWith(ALLOWED_RELEASE_PREFIX)
    ? value
    : DEFAULT_RELEASE_URL
}

function updateRelease(value) {
  if (!value || typeof value.version !== 'string' || !value.version.trim()) return null
  return {
    version: value.version.trim(),
    releaseUrl: repositoryReleaseUrl(value.release_url || value.url),
  }
}

function updateReleaseFromStatus(statusPayload) {
  if (!statusPayload || typeof statusPayload !== 'object') return null
  if (statusPayload.update_available !== true) return null
  const latest = statusPayload.latest_release
  if (!latest || typeof latest !== 'object' || typeof latest.version !== 'string' || !latest.version.trim()) {
    return null
  }
  return {
    version: latest.version.trim(),
    releaseUrl: repositoryReleaseUrl(latest.url || latest.release_url),
  }
}

/**
 * Wall-clock check for update discovery cadence (default 6h).
 * Handles ISO timestamps, epoch millis, missing values, and backwards clock jumps.
 */
function shouldCheckForUpdate(lastCheckedAt, now = Date.now(), intervalMs = UPDATE_CHECK_INTERVAL_MS) {
  if (lastCheckedAt === null || lastCheckedAt === undefined || lastCheckedAt === '') return true
  const parsed = typeof lastCheckedAt === 'number' ? lastCheckedAt : Date.parse(String(lastCheckedAt))
  if (!Number.isFinite(parsed)) return true
  if (now < parsed) return true
  return now - parsed >= intervalMs
}

function rollbackCommandArgs(baseArgs, options = {}) {
  const args = Array.isArray(baseArgs) ? [...baseArgs] : []
  const restoreDb = Boolean(options && options.restoreDb)
  const cmd = [...args, 'update', '--rollback']
  if (restoreDb) {
    cmd.push('--restore-db', '--yes')
  }
  cmd.push('--restart', '--detach')
  return cmd
}

function parseSemver(raw) {
  if (typeof raw !== 'string') return null
  const cleaned = raw.trim().replace(/^v/i, '').split('+', 1)[0]
  if (!cleaned) return null
  const dashIdx = cleaned.indexOf('-')
  const corePart = dashIdx >= 0 ? cleaned.slice(0, dashIdx) : cleaned
  const prePart = dashIdx >= 0 ? cleaned.slice(dashIdx + 1) : ''
  const coreSegments = corePart.split('.')
  if (coreSegments.length === 0) return null
  const nums = [0, 0, 0]
  for (let i = 0; i < 3; i += 1) {
    const seg = coreSegments[i]
    if (seg === undefined || seg === '') continue
    if (!/^\d+$/.test(seg)) return null
    nums[i] = Number.parseInt(seg, 10)
  }
  const prerelease = prePart
    ? prePart.split('.').map((part) => (/^\d+$/.test(part) ? Number.parseInt(part, 10) : part))
    : []
  return { major: nums[0], minor: nums[1], patch: nums[2], prerelease }
}

/**
 * Full SemVer 2.0.0 precedence comparison (1.0.0 > 1.0.0-rc.1 > 1.0.0-beta.1).
 * Returns true strictly when `candidate` is newer than `current`.
 */
function isNewerVersion(candidate, current) {
  const a = parseSemver(candidate)
  const b = parseSemver(current)
  if (!a || !b) return false
  if (a.major !== b.major) return a.major > b.major
  if (a.minor !== b.minor) return a.minor > b.minor
  if (a.patch !== b.patch) return a.patch > b.patch

  const aPre = a.prerelease
  const bPre = b.prerelease
  if (aPre.length === 0 && bPre.length === 0) return false
  if (aPre.length === 0) return true // final release > prerelease
  if (bPre.length === 0) return false // prerelease < final release

  const len = Math.max(aPre.length, bPre.length)
  for (let i = 0; i < len; i += 1) {
    if (i >= aPre.length) return false
    if (i >= bPre.length) return true
    const ai = aPre[i]
    const bi = bPre[i]
    if (ai === bi) continue
    const aNum = typeof ai === 'number'
    const bNum = typeof bi === 'number'
    if (aNum && bNum) return ai > bi
    if (aNum !== bNum) return !aNum // string identifiers have higher precedence than numeric
    return String(ai) > String(bi)
  }
  return false
}

function safeCodeModeNotification(value) {
  if (!value || typeof value !== 'object') return false
  if (typeof value.title !== 'string' || typeof value.body !== 'string') return false
  if (value.silent !== undefined && typeof value.silent !== 'boolean') return false
  if (value.tag !== undefined && !isValidNotificationTag(value.tag)) return false
  if (value.conversationId !== undefined) {
    if (!sanitizeDeepLinkTarget({ conversationId: value.conversationId, projectId: value.projectId })) {
      return false
    }
  } else if (value.projectId !== undefined && value.projectId !== null) {
    return false
  }
  // Notification text must remain a short status, never a path, log, token or diff.
  return value.title.length > 0 && value.title.length <= 80 && value.body.length > 0 && value.body.length <= 180
}

module.exports = {
  DEFAULT_RELEASE_URL,
  UPDATE_CHECK_INTERVAL_MS,
  UPDATE_TICK_INTERVAL_MS,
  isNewerVersion,
  parseSemver,
  repositoryReleaseUrl,
  rollbackCommandArgs,
  safeCodeModeNotification,
  shouldCheckForUpdate,
  updateRelease,
  updateReleaseFromStatus,
}
