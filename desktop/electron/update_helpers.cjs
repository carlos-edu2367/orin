const { isValidNotificationTag, sanitizeDeepLinkTarget } = require('./recovery.cjs')

const DEFAULT_RELEASE_URL = 'https://github.com/carlos-edu2367/orin/releases/latest'
const ALLOWED_RELEASE_PREFIX = 'https://github.com/carlos-edu2367/orin/releases/'

function repositoryReleaseUrl(value) {
  return typeof value === 'string' && value.startsWith(ALLOWED_RELEASE_PREFIX)
    ? value
    : DEFAULT_RELEASE_URL
}

function updateRelease(value) {
  if (!value || typeof value.version !== 'string' || !value.version.trim()) return null
  return {
    version: value.version.trim(),
    releaseUrl: repositoryReleaseUrl(value.release_url),
  }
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
  isNewerVersion,
  parseSemver,
  repositoryReleaseUrl,
  safeCodeModeNotification,
  updateRelease,
}
