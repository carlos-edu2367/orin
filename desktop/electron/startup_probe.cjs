'use strict'

const fsSync = require('node:fs')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')

const DEFAULT_ORIN_PORT = 49200
const DEFAULT_ORIN_URL = `http://127.0.0.1:${DEFAULT_ORIN_PORT}`
const DEFAULT_PROBE_TIMEOUT_MS = 1500
const DEFAULT_STALE_STARTING_MS = 4000
const RESIDUAL_WINDOW_MS = 15_000

const SERVICE_ORDER = Object.freeze([
  'database',
  'migrations',
  'backend',
  'health',
  'ready',
  'worker',
  'scheduler',
  'frontend',
])

function isLoopbackOrinUrl(value) {
  if (typeof value !== 'string' || !value.trim()) return false
  try {
    const url = new URL(value)
    return url.protocol === 'http:' && url.hostname === '127.0.0.1'
  } catch {
    return false
  }
}

function normalizeOrigin(value) {
  if (!isLoopbackOrinUrl(value)) return null
  try {
    return new URL(value).origin
  } catch {
    return null
  }
}

function isSplashFrameUrl(candidateUrl, splashHtmlPath, platform = process.platform) {
  if (typeof candidateUrl !== 'string' || !candidateUrl) return false
  try {
    const expected = new URL(pathToFileURL(splashHtmlPath).href)
    const actual = new URL(candidateUrl)
    if (actual.protocol !== 'file:' || expected.protocol !== 'file:') return false
    const actualPath = decodeURIComponent(actual.pathname)
    const expectedPath = decodeURIComponent(expected.pathname)
    if (platform === 'win32') {
      return actualPath.toLowerCase() === expectedPath.toLowerCase()
    }
    return actualPath === expectedPath
  } catch {
    return false
  }
}

function findRepositoryRoot(startDir, fsModule = fsSync) {
  if (!startDir || typeof startDir !== 'string') return null
  let current = path.resolve(startDir)
  for (let depth = 0; depth < 8; depth += 1) {
    try {
      const hasPyproject = fsModule.existsSync(path.join(current, 'pyproject.toml'))
      const hasAgentos = fsModule.existsSync(path.join(current, 'src', 'agentos'))
      if (hasPyproject && hasAgentos) {
        return current
      }
    } catch {
      // Ignore filesystem errors while probing parent directories.
    }
    const parent = path.dirname(current)
    if (parent === current) break
    current = parent
  }
  return null
}

function resolveDefaultRunDir(options = {}) {
  const env = options.env || process.env
  const platform = options.platform || process.platform
  const homedir = typeof options.homedir === 'function' ? options.homedir() : os.homedir()
  const appDir = options.appDir || __dirname
  const fsModule = options.fsSync || fsSync
  const isPackaged = Boolean(options.isPackaged)

  const explicitRunDir = typeof env.ORIN_RUN_DIR === 'string' ? env.ORIN_RUN_DIR.trim() : ''
  if (explicitRunDir) return path.resolve(explicitRunDir)

  const orinHome = typeof env.ORIN_HOME === 'string' ? env.ORIN_HOME.trim() : ''
  if (orinHome) return path.join(path.resolve(orinHome), 'run')

  if (!isPackaged) {
    const repoRoot = findRepositoryRoot(appDir, fsModule)
    if (repoRoot) {
      return path.join(repoRoot, 'data', 'run')
    }
  }

  if (platform === 'win32') {
    const base = env.LOCALAPPDATA || env.APPDATA || path.join(homedir, 'AppData', 'Local')
    return path.join(base, 'Orin', 'run')
  }
  const base = env.XDG_DATA_HOME || path.join(homedir, '.local', 'share')
  return path.join(base, 'orin', 'run')
}

function resolveStatusFilePath(explicitStatusFile, options = {}) {
  if (typeof explicitStatusFile === 'string' && explicitStatusFile.trim().length > 0) {
    const resolved = path.resolve(explicitStatusFile.trim())
    return {
      path: resolved,
      explicit: true,
      runDir: path.dirname(resolved),
    }
  }
  const runDir = resolveDefaultRunDir(options)
  return {
    path: path.join(runDir, 'desktop-startup.json'),
    explicit: false,
    runDir,
  }
}

async function readJsonFile(filePath, fsPromises = fs) {
  if (!filePath || typeof filePath !== 'string') return null
  try {
    return JSON.parse(await fsPromises.readFile(filePath, 'utf8'))
  } catch {
    return null
  }
}

function collectCandidateUrls({ status = null, instance = null, includeDefaultPort = false } = {}) {
  const candidates = []
  const seen = new Set()
  const pushIfValid = (rawUrl) => {
    const origin = normalizeOrigin(rawUrl)
    if (!origin || seen.has(origin)) return
    seen.add(origin)
    candidates.push(origin)
  }
  if (status && typeof status.url === 'string') pushIfValid(status.url)
  if (instance && typeof instance.url === 'string') pushIfValid(instance.url)
  if (includeDefaultPort) pushIfValid(DEFAULT_ORIN_URL)
  return candidates
}

async function probeOrinServer(baseUrl, options = {}) {
  const origin = normalizeOrigin(baseUrl)
  if (!origin) return false
  const fetchImpl = options.fetchImpl || globalThis.fetch
  if (typeof fetchImpl !== 'function') return false
  const timeoutMs = typeof options.timeoutMs === 'number' && options.timeoutMs > 0
    ? options.timeoutMs
    : DEFAULT_PROBE_TIMEOUT_MS

  const fetchWithTimeout = async (url) => {
    const init = typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function'
      ? { signal: AbortSignal.timeout(timeoutMs) }
      : {}
    return fetchImpl(url, init)
  }

  try {
    const healthRes = await fetchWithTimeout(`${origin}/healthz`)
    if (!healthRes || !healthRes.ok) return false

    const readyRes = await fetchWithTimeout(`${origin}/readyz`)
    if (readyRes && readyRes.ok) {
      if (typeof readyRes.json === 'function') {
        try {
          const payload = await readyRes.json()
          if (payload && payload.status === 'ready') return true
        } catch {
          // Fall through to HTML check if /readyz body was not JSON.
        }
      } else {
        return true
      }
    }

    const rootRes = await fetchWithTimeout(`${origin}/`)
    if (rootRes && rootRes.ok && typeof rootRes.text === 'function') {
      const body = await rootRes.text()
      if (typeof body === 'string' && body.replace(/'/g, '"').includes('<div id="root"')) {
        return true
      }
    }
    return false
  } catch {
    return false
  }
}

async function discoverRunningServer(options = {}) {
  const candidates = collectCandidateUrls({
    status: options.status,
    instance: options.instance,
    includeDefaultPort: Boolean(options.includeDefaultPort),
  })
  for (const candidate of candidates) {
    if (await probeOrinServer(candidate, options)) {
      return candidate
    }
  }
  return null
}

function buildReadyServices(detail = 'Servidor local conectado') {
  const services = {}
  for (const name of SERVICE_ORDER) {
    services[name] = { state: 'ready', detail }
  }
  return services
}

function ensureStatusServices(status) {
  if (!status || typeof status !== 'object') return status
  if (status.services && typeof status.services === 'object' && Object.keys(status.services).length > 0) {
    return status
  }
  const fallbackState = status.mode === 'ready'
    ? 'ready'
    : status.mode === 'error'
      ? 'error'
      : status.mode === 'stopped'
        ? 'stopped'
        : 'starting'
  const services = {}
  for (const name of SERVICE_ORDER) {
    services[name] = { state: fallbackState, detail: '' }
  }
  return { ...status, services }
}

function buildReadySnapshot(url, options = {}) {
  const baseStatus = options.baseStatus && typeof options.baseStatus === 'object' ? options.baseStatus : null
  const runDir = options.runDir || null
  const logsDir = (baseStatus && typeof baseStatus.logs_dir === 'string' && baseStatus.logs_dir)
    || options.logsDir
    || (runDir ? path.join(path.dirname(runDir), 'logs') : '')
  const shutdownFile = (baseStatus && typeof baseStatus.shutdown_file === 'string' && baseStatus.shutdown_file)
    || (runDir ? path.join(runDir, 'stop.request') : '')
  const restartCommand = (baseStatus && Array.isArray(baseStatus.restart_command) && baseStatus.restart_command.length > 0)
    ? baseStatus.restart_command
    : (Array.isArray(options.restartCommand) ? options.restartCommand : [])

  return {
    version: 1,
    mode: 'ready',
    message: 'Orin está pronto',
    updated_at: new Date().toISOString(),
    url,
    logs_dir: logsDir,
    shutdown_file: shutdownFile,
    restart_command: restartCommand,
    services: buildReadyServices('Servidor Orin já ativo'),
    db_warning: baseStatus && typeof baseStatus.db_warning === 'string' ? baseStatus.db_warning : null,
    attached_existing: Boolean(options.attachedExisting),
  }
}

function parseTimestampMs(value) {
  if (typeof value !== 'string' || !value.trim()) return null
  const parsed = Date.parse(value)
  return Number.isFinite(parsed) ? parsed : null
}

function shouldProbeExistingServer({
  status = null,
  hasExplicitStatusFile = true,
  bootstrappedLauncher = false,
  loadFailedRecently = false,
  nowMs = Date.now(),
  processStartedAtMs = nowMs,
  staleStartingMs = DEFAULT_STALE_STARTING_MS,
} = {}) {
  if (!status || typeof status !== 'object') return true
  if (loadFailedRecently) return true

  const updatedMs = parseTimestampMs(status.updated_at)
  const isOlderThanLaunch = updatedMs !== null && updatedMs < processStartedAtMs - 2000
  const hasActiveLauncher = hasExplicitStatusFile || (bootstrappedLauncher && !isOlderThanLaunch)

  if (!hasActiveLauncher) return true

  if (status.mode === 'ready') {
    return !isLoopbackOrinUrl(status.url)
  }
  if (status.mode === 'stopped') {
    return isOlderThanLaunch || (nowMs - processStartedAtMs < RESIDUAL_WINDOW_MS)
  }
  if (status.mode === 'starting') {
    if (isOlderThanLaunch) return true
    if (updatedMs !== null && nowMs - updatedMs >= staleStartingMs) return true
    return false
  }
  if (status.mode === 'error') {
    return isOlderThanLaunch
  }
  return true
}

function shouldLifecycleActOnStatus(status, context = {}) {
  if (!status || typeof status !== 'object') return 'ignore'
  if (status.mode !== 'stopped' && status.mode !== 'error') return 'ignore'

  if (context.attachedToExistingServer) {
    const currentUpdatedAt = typeof status.updated_at === 'string' ? status.updated_at : null
    const baselineUpdatedAt = typeof context.baselineStatusUpdatedAt === 'string' ? context.baselineStatusUpdatedAt : null
    if (currentUpdatedAt !== null && baselineUpdatedAt !== null && currentUpdatedAt === baselineUpdatedAt) {
      return 'ignore'
    }
    if (currentUpdatedAt === null && baselineUpdatedAt === null) {
      return 'ignore'
    }
  }
  return status.mode
}

function findBundledLauncherCommand(options = {}) {
  const status = options.status && typeof options.status === 'object' ? options.status : null
  const env = options.env || process.env
  const platform = options.platform || process.platform
  const execPath = options.execPath || process.execPath
  const resourcesPath = options.resourcesPath || process.resourcesPath
  const fsModule = options.fsSync || fsSync
  const exeName = platform === 'win32' ? 'orin.exe' : 'orin'

  if (
    status &&
    Array.isArray(status.restart_command) &&
    status.restart_command.length > 0 &&
    status.restart_command.every((part) => typeof part === 'string' && part.length > 0)
  ) {
    try {
      if (fsModule.existsSync(status.restart_command[0])) {
        return [...status.restart_command]
      }
    } catch {
      // Fall through to bundled candidates.
    }
  }

  if (typeof env.ORIN_CLI_EXE === 'string' && env.ORIN_CLI_EXE.trim()) {
    const cliExe = env.ORIN_CLI_EXE.trim()
    try {
      if (fsModule.existsSync(cliExe)) return [cliExe]
    } catch {}
  }

  const candidates = []
  if (typeof resourcesPath === 'string' && resourcesPath) {
    candidates.push(path.join(resourcesPath, 'runtime', exeName))
  }
  if (typeof execPath === 'string' && execPath) {
    candidates.push(path.join(path.dirname(execPath), 'resources', 'runtime', exeName))
  }
  for (const candidate of candidates) {
    try {
      if (fsModule.existsSync(candidate)) {
        return [candidate]
      }
    } catch {}
  }
  return null
}

function argumentValueFrom(argv, name) {
  if (!Array.isArray(argv)) return null
  const index = argv.indexOf(name)
  return index >= 0 && index + 1 < argv.length ? argv[index + 1] : null
}

module.exports = {
  DEFAULT_ORIN_PORT,
  DEFAULT_ORIN_URL,
  DEFAULT_PROBE_TIMEOUT_MS,
  DEFAULT_STALE_STARTING_MS,
  SERVICE_ORDER,
  argumentValueFrom,
  buildReadyServices,
  buildReadySnapshot,
  collectCandidateUrls,
  discoverRunningServer,
  ensureStatusServices,
  findBundledLauncherCommand,
  findRepositoryRoot,
  isLoopbackOrinUrl,
  isSplashFrameUrl,
  normalizeOrigin,
  probeOrinServer,
  readJsonFile,
  resolveDefaultRunDir,
  resolveStatusFilePath,
  shouldLifecycleActOnStatus,
  shouldProbeExistingServer,
}
