export const CHUNK_RELOAD_WINDOW_MS = 10 * 60 * 1000
const STORAGE_KEY_PREFIX = 'orin:chunk-recovery:'

export type ChunkRecoveryOptions = {
  buildId?: string
  storage?: Pick<Storage, 'getItem' | 'setItem'> | null
  probe?: () => Promise<boolean>
  reload?: () => void
  now?: () => number
  target?: Pick<Window, 'addEventListener' | 'removeEventListener'>
}

const memoryReloadTimestamps = new Map<string, number>()

export function resetChunkRecoveryMemoryForTests(): void {
  memoryReloadTimestamps.clear()
}

function defaultBuildId(): string {
  const env = (import.meta as { env?: Record<string, unknown> }).env
  if (env && typeof env.VITE_BUILD_ID === 'string' && env.VITE_BUILD_ID.trim()) {
    return env.VITE_BUILD_ID.trim()
  }
  if (env && typeof env.VITE_APP_VERSION === 'string' && env.VITE_APP_VERSION.trim()) {
    return env.VITE_APP_VERSION.trim()
  }
  return 'default'
}

function defaultStorage(): Pick<Storage, 'getItem' | 'setItem'> | null {
  try {
    return typeof window !== 'undefined' ? window.sessionStorage : null
  } catch {
    return null
  }
}

async function defaultProbe(): Promise<boolean> {
  try {
    const response = await fetch('/', { cache: 'no-store' })
    return response.ok
  } catch {
    return false
  }
}

function isWithinWindow(timestamp: number | undefined, currentTime: number): boolean {
  return typeof timestamp === 'number' && Number.isFinite(timestamp) && currentTime - timestamp < CHUNK_RELOAD_WINDOW_MS
}

function readStorageTimestamp(
  storage: Pick<Storage, 'getItem' | 'setItem'>,
  key: string,
): { ok: true; value: number | undefined } | { ok: false } {
  try {
    const raw = storage.getItem(key)
    if (!raw) return { ok: true, value: undefined }
    const parsed = Number(raw)
    return { ok: true, value: Number.isFinite(parsed) ? parsed : undefined }
  } catch {
    return { ok: false }
  }
}

function recentlyReloaded(
  storage: Pick<Storage, 'getItem' | 'setItem'> | null,
  key: string,
  currentTime: number,
): boolean {
  if (isWithinWindow(memoryReloadTimestamps.get(key), currentTime)) {
    return true
  }
  if (!storage) {
    return true
  }
  const stored = readStorageTimestamp(storage, key)
  if (!stored.ok) {
    return true
  }
  return isWithinWindow(stored.value, currentTime)
}

export function installChunkRecovery(options: ChunkRecoveryOptions = {}): () => void {
  const target = options.target ?? (typeof window !== 'undefined' ? window : undefined)
  if (!target) {
    return () => {}
  }

  const buildId = options.buildId ?? defaultBuildId()
  const storageKey = `${STORAGE_KEY_PREFIX}${buildId}`
  const storage = options.storage !== undefined ? options.storage : defaultStorage()
  const probe = options.probe ?? defaultProbe
  const reload = options.reload ?? (() => window.location.reload())
  const now = options.now ?? (() => Date.now())

  let inFlight = false
  let storageWritable = storage !== null

  const handler = (event: Event) => {
    if (inFlight || !storage || !storageWritable) return
    const currentTime = now()
    if (recentlyReloaded(storage, storageKey, currentTime)) {
      return
    }

    // Must run synchronously during dispatchEvent so Vite does not throw before probing finishes.
    event.preventDefault()
    inFlight = true

    void Promise.resolve()
      .then(() => probe())
      .then((ok) => {
        if (!ok) return
        const checkTime = now()
        if (recentlyReloaded(storage, storageKey, checkTime)) {
          return
        }
        try {
          storage.setItem(storageKey, String(checkTime))
        } catch {
          storageWritable = false
          memoryReloadTimestamps.set(storageKey, checkTime)
          return
        }
        memoryReloadTimestamps.set(storageKey, checkTime)
        reload()
      })
      .catch(() => {
        // Leave recovery to manual actions / AppErrorBoundary when probing fails.
      })
      .finally(() => {
        inFlight = false
      })
  }

  target.addEventListener('vite:preloadError', handler)
  return () => {
    target.removeEventListener('vite:preloadError', handler)
  }
}
