import type { ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import {
  deleteThemeDraft,
  getTheme,
  getThemeCssSource,
  getThemeDraft,
  publishThemeDraft,
  updateThemeDraft,
  uploadThemeAsset,
  type ThemeDetail,
  type ThemeDraft,
  type UpdateThemeDraftInput,
} from '../../../api/themes'
import type { ThemeAssetInfo, ThemeAssets, ThemeDocument } from '../engine/types'
import {
  notifyThemeListChanged,
  type ThemeDraftSnapshot,
  type ThemeDraftStatus,
  type ThemeDraftStore,
} from './contract'

export const DEFAULT_DRAFT_DEBOUNCE_MS = 500
export const DEFAULT_DRAFT_REQUEST_TIMEOUT_MS = 30_000
export const MAX_UNDO_STEPS = 50

const ASSET_SHA_RE = /^([0-9a-f]{64})\./i

// Tracks pending publish/save work left behind by disposed stores per client+themeId
// so reopening the same theme waits for those writes before loading (WeakMap prevents cross-test leaks).
const pendingDisposedWorkByClient = new WeakMap<ApiClient, Map<string, Promise<void>>>()

function registerDisposedWork(client: ApiClient, themeId: string, work: Promise<void>): Promise<void> {
  let byTheme = pendingDisposedWorkByClient.get(client)
  if (!byTheme) {
    byTheme = new Map<string, Promise<void>>()
    pendingDisposedWorkByClient.set(client, byTheme)
  }
  const prev = byTheme.get(themeId)
  const settledWork = work.then(
    () => undefined,
    () => undefined,
  )
  const combined = prev ? Promise.all([prev, settledWork]).then(() => undefined) : settledWork
  const tracked = combined.finally(() => {
    if (byTheme.get(themeId) === tracked) {
      byTheme.delete(themeId)
    }
  })
  byTheme.set(themeId, tracked)
  return tracked
}

async function waitForDisposedWork(
  client: ApiClient,
  themeId: string,
  ignorePromise: Promise<void> | null,
  signal: AbortSignal,
): Promise<void> {
  for (let guard = 0; guard < 8; guard += 1) {
    if (signal.aborted) {
      throw new DOMException('The request was aborted', 'AbortError')
    }
    const pending = pendingDisposedWorkByClient.get(client)?.get(themeId)
    if (!pending || pending === ignorePromise) return
    await new Promise<void>((resolve, reject) => {
      const onAbort = () => {
        reject(new DOMException('The request was aborted', 'AbortError'))
      }
      signal.addEventListener('abort', onAbort, { once: true })
      void pending.finally(() => {
        signal.removeEventListener('abort', onAbort)
        resolve()
      })
    })
    if (pendingDisposedWorkByClient.get(client)?.get(themeId) === pending) return
  }
}

type HistoryEntry = {
  readonly theme: ThemeDocument
  readonly css: string
}

type UpdateThemeDraftPayload = UpdateThemeDraftInput & {
  base_etag?: string
}

export interface CreateThemeDraftStoreOptions {
  readonly debounceMs?: number
  readonly requestTimeoutMs?: number
  readonly fetchImpl?: typeof fetch
  readonly onPublished?: (detail: ThemeDetail) => void
}

export interface ThemeDraftStoreController extends ThemeDraftStore {
  /** Reloads the latest state from the server (used to recover from 409 conflict or load error). */
  reloadFromServer(): Promise<void>
  /** Fetches the latest server ETag and writes local changes over a 409 conflict. */
  overwriteConflict(): Promise<void>
  /** Retries sending pending changes after a transient network error. */
  retrySave(): Promise<void>
  /** Re-activates the store after a React StrictMode simulated unmount/remount cycle. */
  reconnect(): void
}

function cloneTheme(doc: ThemeDocument): ThemeDocument {
  if (typeof structuredClone === 'function') {
    return structuredClone(doc)
  }
  return JSON.parse(JSON.stringify(doc)) as ThemeDocument
}

function deepEqualJson(a: unknown, b: unknown): boolean {
  if (a === b) return true
  if (a === null || b === null || typeof a !== 'object' || typeof b !== 'object') {
    return false
  }
  if (Array.isArray(a) || Array.isArray(b)) {
    if (!Array.isArray(a) || !Array.isArray(b) || a.length !== b.length) return false
    for (let i = 0; i < a.length; i += 1) {
      if (!deepEqualJson(a[i], b[i])) return false
    }
    return true
  }
  const objA = a as Record<string, unknown>
  const objB = b as Record<string, unknown>
  const keysA = Object.keys(objA).filter((k) => objA[k] !== undefined)
  const keysB = Object.keys(objB).filter((k) => objB[k] !== undefined)
  if (keysA.length !== keysB.length) return false
  for (const key of keysA) {
    if (!Object.prototype.hasOwnProperty.call(objB, key) || objB[key] === undefined) {
      return false
    }
    if (!deepEqualJson(objA[key], objB[key])) return false
  }
  return true
}

function draftMatchesPayload(
  serverDraft: ThemeDraft,
  payloadTheme: ThemeDocument,
  sentCss: boolean,
  payloadCss: string,
  baseEtag: string | null,
): boolean {
  if (!deepEqualJson(serverDraft.theme, payloadTheme)) return false
  if (sentCss && serverDraft.css !== payloadCss) return false
  if (baseEtag && serverDraft.base_etag !== baseEtag) return false
  return true
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

function classifyError(error: unknown): { status: ThemeDraftStatus; errorCode: string } {
  if (error instanceof ApiError) {
    if (error.status === 409 || error.code === 'theme_conflict') {
      return { status: 'conflict', errorCode: 'theme_conflict' }
    }
    if (error.status === 404 || error.code === 'theme_not_found') {
      return { status: 'error', errorCode: 'theme_deleted' }
    }
    if (error.code === 'theme_locked') {
      return { status: 'error', errorCode: 'theme_locked' }
    }
    if (error.code === 'theme_corrupted') {
      return { status: 'error', errorCode: 'draft_corrupted' }
    }
    if (error.status >= 500 || error.status === 0) {
      return { status: 'error', errorCode: 'network_error' }
    }
    return { status: 'error', errorCode: error.code || 'save_failed' }
  }
  return { status: 'error', errorCode: 'network_error' }
}

function extractAssetSha256(info: ThemeAssetInfo): string {
  const match = ASSET_SHA_RE.exec(info.name)
  if (!match) {
    throw new Error(`Invalid uploaded asset filename: ${info.name}`)
  }
  return match[1].toLowerCase()
}

export function createThemeDraftStore(
  client: ApiClient,
  themeId: string,
  options: CreateThemeDraftStoreOptions = {},
): ThemeDraftStoreController {
  const debounceMs = options.debounceMs ?? DEFAULT_DRAFT_DEBOUNCE_MS
  const requestTimeoutMs = options.requestTimeoutMs ?? DEFAULT_DRAFT_REQUEST_TIMEOUT_MS
  const fetchImpl = options.fetchImpl

  const listeners = new Set<() => void>()
  let disposed = false
  let opGeneration = 0
  let loadController: AbortController | null = null

  let status: ThemeDraftStatus = 'loading'
  let theme: ThemeDocument | null = null
  let css = ''
  let assets: ThemeAssets = {}
  let dirty = false
  let errorCode: string | null = null

  let currentEtag: string | null = null
  let hasServerDraft = false
  let pendingBaseEtag: string | null = null

  // Monotonic revision counters so edits during publish are never overwritten and untouched CSS is omitted.
  let revision = 0
  let cssRevision = 0
  let syncedCssRevision = 0

  let past: HistoryEntry[] = []
  let future: HistoryEntry[] = []
  let activeGroup: string | null = null

  let saveTimer: ReturnType<typeof setTimeout> | null = null
  let pendingSave = false
  let inFlightSave: Promise<void> | null = null
  let inFlightPublish: Promise<void> | null = null
  let activePublish: Promise<void> | null = null
  let ownHandoff: Promise<void> | null = null
  let lastSaveError: unknown = null
  let lastTimedOutPut: {
    theme: ThemeDocument
    css: string
    sentCss: boolean
    cssRevision: number
    baseEtag: string | null
  } | null = null

  let cachedSnapshot: ThemeDraftSnapshot | null = null

  function buildSnapshot(): ThemeDraftSnapshot {
    return Object.freeze({
      themeId,
      status,
      theme,
      css,
      assets,
      dirty,
      canUndo: past.length > 0,
      canRedo: future.length > 0,
      errorCode,
    })
  }

  function emit(): void {
    cachedSnapshot = buildSnapshot()
    if (disposed) return
    for (const listener of Array.from(listeners)) {
      listener()
    }
  }

  function clearSaveTimer(): void {
    if (saveTimer !== null) {
      clearTimeout(saveTimer)
      saveTimer = null
    }
  }

  function resetHistory(): void {
    past = []
    future = []
    activeGroup = null
  }

  async function loadInitial(loadOpts?: { resolveStaleConflict?: boolean }): Promise<void> {
    const myGen = ++opGeneration
    loadController?.abort()
    const controller = new AbortController()
    loadController = controller

    status = 'loading'
    errorCode = null
    emit()

    try {
      await waitForDisposedWork(client, themeId, ownHandoff, controller.signal)
      if (disposed || myGen !== opGeneration) return

      const detail = await getTheme(client, themeId, controller.signal)
      if (disposed || myGen !== opGeneration) return

      // Corrupted draft reported in metadata: surface explicitly so the user can discard it.
      if (detail.draft !== null && 'error' in detail.draft) {
        theme = null
        css = ''
        assets = { ...detail.assets }
        currentEtag = detail.etag
        hasServerDraft = true
        dirty = true
        pendingSave = false
        pendingBaseEtag = null
        lastSaveError = null
        lastTimedOutPut = null
        resetHistory()
        status = 'error'
        errorCode = 'draft_corrupted'
        emit()
        return
      }

      let loadedTheme = cloneTheme(detail.theme)
      let loadedCss = ''
      let loadedAssets: ThemeAssets = { ...detail.assets }
      let loadedEtag = detail.etag
      let loadedHasDraft = false
      let loadedDirty = false
      let loadedStatus: ThemeDraftStatus = 'ready'
      let loadedErrorCode: string | null = null

      const hasValidDraftMeta = detail.draft !== null

      if (hasValidDraftMeta || detail.has_draft) {
        try {
          const draft = await getThemeDraft(client, themeId, controller.signal)
          if (disposed || myGen !== opGeneration) return

          const isStaleBase = Boolean(draft.base_etag && draft.base_etag !== detail.etag)
          if (isStaleBase && loadOpts?.resolveStaleConflict) {
            // User chose "Load latest version" after a stale-base conflict: drop the obsolete draft.
            try {
              await deleteThemeDraft(client, themeId)
            } catch (deleteError) {
              if (!(deleteError instanceof ApiError && deleteError.status === 404)) {
                throw deleteError
              }
            }
            if (disposed || myGen !== opGeneration) return
            notifyThemeListChanged()
          } else {
            loadedTheme = cloneTheme(draft.theme)
            loadedCss = draft.css
            loadedAssets = { ...draft.assets }
            loadedEtag = draft.etag
            loadedHasDraft = true
            loadedDirty = true
            if (isStaleBase) {
              loadedStatus = 'conflict'
              loadedErrorCode = 'theme_conflict'
            }
          }
        } catch (draftError) {
          if (isAbortError(draftError) || disposed || myGen !== opGeneration) return
          if (!(draftError instanceof ApiError && draftError.status === 404)) {
            // Any non-404 draft load error (5xx, network, corrupted) must NOT silently show published as "Saved".
            throw draftError
          }
        }
      }

      if (!loadedHasDraft && detail.css !== 'none') {
        try {
          const fetchedSource = await getThemeCssSource(client, themeId, {
            signal: controller.signal,
          })
          if (disposed || myGen !== opGeneration) return
          loadedCss = fetchedSource.css
        } catch (cssError) {
          if (isAbortError(cssError) || disposed || myGen !== opGeneration) return
          if (cssError instanceof ApiError && cssError.status === 404) {
            loadedCss = ''
          } else {
            throw cssError
          }
        }
      }

      theme = loadedTheme
      css = loadedCss
      assets = loadedAssets
      currentEtag = loadedEtag
      hasServerDraft = loadedHasDraft
      dirty = loadedDirty
      pendingSave = false
      pendingBaseEtag = null
      lastSaveError = null
      lastTimedOutPut = null
      cssRevision = 0
      syncedCssRevision = 0
      resetHistory()
      status = loadedStatus
      errorCode = loadedErrorCode
      emit()
    } catch (error) {
      if (isAbortError(error) || disposed || myGen !== opGeneration) return
      const classified = classifyError(error)
      theme = null
      status = classified.status
      errorCode = classified.errorCode
      emit()
    } finally {
      if (loadController === controller) {
        loadController = null
      }
    }
  }

  function startSaveLoop(): Promise<void> | null {
    if (inFlightSave) return inFlightSave
    if (inFlightPublish) return null
    if (!pendingSave || !theme || !currentEtag || status === 'conflict' || errorCode === 'theme_deleted') {
      return null
    }

    const run = async (): Promise<void> => {
      const myGen = opGeneration
      lastSaveError = null

      while (pendingSave) {
        if (myGen !== opGeneration || inFlightPublish) return
        if (!theme || !currentEtag) {
          pendingSave = false
          return
        }
        if (status === 'conflict' || errorCode === 'theme_deleted') {
          return
        }

        const payloadTheme = cloneTheme(theme)
        const shouldSendCss = cssRevision > syncedCssRevision
        const capturedCssRevision = cssRevision
        const payloadCss = css
        const etagToSend = currentEtag
        const baseEtagToSend = pendingBaseEtag
        pendingSave = false
        pendingBaseEtag = null

        if (!disposed) {
          status = 'saving'
          errorCode = null
          emit()
        }

        const payload: UpdateThemeDraftPayload = { theme: payloadTheme }
        if (shouldSendCss) {
          payload.css = payloadCss
        }
        if (baseEtagToSend) {
          payload.base_etag = baseEtagToSend
        }

        try {
          const saved = await updateThemeDraft(
            client,
            themeId,
            payload,
            etagToSend,
            { timeoutMs: requestTimeoutMs },
          )
          if (myGen !== opGeneration) return

          currentEtag = saved.etag
          lastTimedOutPut = null
          if (shouldSendCss) {
            syncedCssRevision = Math.max(syncedCssRevision, capturedCssRevision)
          }
          const hadDraftBefore = hasServerDraft
          hasServerDraft = true
          if (!disposed) {
            assets = { ...assets, ...saved.assets }
            if (!hadDraftBefore) {
              notifyThemeListChanged()
            }
          }
        } catch (error) {
          if (myGen !== opGeneration) return

          if (error instanceof ApiError && error.code === 'request_timeout') {
            try {
              const serverDraft = await getThemeDraft(client, themeId)
              if (myGen !== opGeneration) return
              if (draftMatchesPayload(serverDraft, payloadTheme, shouldSendCss, payloadCss, baseEtagToSend)) {
                currentEtag = serverDraft.etag
                if (shouldSendCss) {
                  syncedCssRevision = Math.max(syncedCssRevision, capturedCssRevision)
                }
                const hadDraftBefore = hasServerDraft
                hasServerDraft = true
                lastSaveError = null
                lastTimedOutPut = null
                if (!disposed) {
                  assets = { ...assets, ...serverDraft.assets }
                  if (!hadDraftBefore) {
                    notifyThemeListChanged()
                  }
                }
                continue
              }
            } catch {
              // Probe failed or no draft yet; keep timed-out payload so a retry 409 can still reconcile.
            }
            lastTimedOutPut = {
              theme: payloadTheme,
              css: payloadCss,
              sentCss: shouldSendCss,
              cssRevision: capturedCssRevision,
              baseEtag: baseEtagToSend,
            }
          } else if (error instanceof ApiError && error.status === 409 && lastTimedOutPut !== null) {
            const timedOut = lastTimedOutPut
            lastTimedOutPut = null
            try {
              const serverDraft = await getThemeDraft(client, themeId)
              if (myGen !== opGeneration) return
              if (
                draftMatchesPayload(
                  serverDraft,
                  timedOut.theme,
                  timedOut.sentCss,
                  timedOut.css,
                  timedOut.baseEtag,
                )
              ) {
                currentEtag = serverDraft.etag
                if (timedOut.sentCss) {
                  syncedCssRevision = Math.max(syncedCssRevision, timedOut.cssRevision)
                }
                const hadDraftBefore = hasServerDraft
                hasServerDraft = true
                lastSaveError = null
                if (!disposed) {
                  assets = { ...assets, ...serverDraft.assets }
                  if (!hadDraftBefore) {
                    notifyThemeListChanged()
                  }
                }
                if (!draftMatchesPayload(serverDraft, payloadTheme, shouldSendCss, payloadCss, baseEtagToSend)) {
                  pendingSave = true
                  if (baseEtagToSend && !pendingBaseEtag) {
                    pendingBaseEtag = baseEtagToSend
                  }
                }
                continue
              }
            } catch {
              // Fall through to standard 409 conflict handling.
            }
          }

          lastSaveError = error
          pendingSave = true
          if (baseEtagToSend && !pendingBaseEtag) {
            pendingBaseEtag = baseEtagToSend
          }
          if (!disposed) {
            const classified = classifyError(error)
            status = classified.status
            errorCode = classified.errorCode
            emit()
          }
          return
        }
      }

      if (!disposed && myGen === opGeneration && status === 'saving' && !inFlightPublish) {
        status = 'ready'
        errorCode = null
        emit()
      }
    }

    const promise = run().finally(() => {
      if (inFlightSave === promise) {
        inFlightSave = null
      }
      // If another edit queued while finishing the loop (even during dispose), drain it
      if (
        pendingSave &&
        !inFlightPublish &&
        !lastSaveError &&
        theme !== null &&
        currentEtag !== null &&
        status !== 'conflict' &&
        errorCode !== 'theme_deleted' &&
        saveTimer === null
      ) {
        void startSaveLoop()
      }
    })
    inFlightSave = promise
    return promise
  }

  function scheduleAutosave(scheduleOpts?: { preserveStatus?: boolean }): void {
    if (disposed || !theme || status === 'conflict' || errorCode === 'theme_deleted') return
    pendingSave = true
    lastSaveError = null
    if (!scheduleOpts?.preserveStatus && status !== 'saving') {
      status = 'saving'
      errorCode = null
    }
    clearSaveTimer()
    if (inFlightPublish) {
      // Hold autosave until publish finishes so it uses the newly published ETag.
      return
    }
    if (inFlightSave) {
      // Single-flight: the active loop will pick up pendingSave as soon as it resolves.
      return
    }
    saveTimer = setTimeout(() => {
      saveTimer = null
      if (!disposed && !inFlightPublish) {
        void startSaveLoop()
      }
    }, debounceMs)
  }

  function pushHistory(prevEntry: HistoryEntry, group: string | null): void {
    if (group !== null && activeGroup === group && past.length > 0) {
      // Sequential updates in the same group collapse into a single undo step.
      future = []
      return
    }
    past.push(prevEntry)
    if (past.length > MAX_UNDO_STEPS) {
      past.splice(0, past.length - MAX_UNDO_STEPS)
    }
    future = []
    activeGroup = group
  }

  function update(
    change: (current: ThemeDocument) => ThemeDocument,
    updateOptions?: { group?: string },
  ): void {
    if (disposed || !theme) return
    if (errorCode === 'theme_deleted') return
    const prevTheme = cloneTheme(theme)
    const nextTheme = cloneTheme(change(cloneTheme(theme)))
    pushHistory({ theme: prevTheme, css }, updateOptions?.group ?? null)
    theme = nextTheme
    revision += 1
    dirty = true
    if (status !== 'conflict') {
      scheduleAutosave()
    }
    emit()
  }

  function updateCss(nextCss: string): void {
    if (disposed || !theme) return
    if (errorCode === 'theme_deleted') return
    if (nextCss === css) return
    pushHistory({ theme: cloneTheme(theme), css }, 'css-edit')
    css = nextCss
    revision += 1
    cssRevision += 1
    dirty = true
    if (status !== 'conflict') {
      scheduleAutosave()
    }
    emit()
  }

  function undo(): void {
    if (disposed || !theme || past.length === 0) return
    if (errorCode === 'theme_deleted') return
    const prev = past.pop()!
    future.push({ theme: cloneTheme(theme), css })
    activeGroup = null
    const cssChanged = prev.css !== css
    theme = prev.theme
    css = prev.css
    revision += 1
    if (cssChanged) {
      cssRevision += 1
    }
    dirty = true
    if (status !== 'conflict') {
      scheduleAutosave()
    }
    emit()
  }

  function redo(): void {
    if (disposed || !theme || future.length === 0) return
    if (errorCode === 'theme_deleted') return
    const next = future.pop()!
    past.push({ theme: cloneTheme(theme), css })
    activeGroup = null
    const cssChanged = next.css !== css
    theme = next.theme
    css = next.css
    revision += 1
    if (cssChanged) {
      cssRevision += 1
    }
    dirty = true
    if (status !== 'conflict') {
      scheduleAutosave()
    }
    emit()
  }

  async function uploadAsset(file: File): Promise<{ sha256: string; info: ThemeAssetInfo }> {
    const myGen = opGeneration
    const info = await uploadThemeAsset(client, themeId, file, { fetchImpl })
    const sha256 = extractAssetSha256(info)
    if (!disposed && myGen === opGeneration) {
      assets = { ...assets, [sha256]: info }
      emit()
    }
    return { sha256, info }
  }

  async function flushInternal(
    opts: { ignoreDisposed?: boolean; expectedGen?: number; awaitActivePublish?: boolean } = {},
  ): Promise<void> {
    const ignoreDisposed = opts.ignoreDisposed ?? false
    const expectedGen = opts.expectedGen
    const awaitActivePublish = opts.awaitActivePublish ?? true
    const getPub = () => (awaitActivePublish ? (activePublish ?? inFlightPublish) : inFlightPublish)

    if (!ignoreDisposed && disposed) return
    clearSaveTimer()
    if (!getPub() && status === 'conflict') {
      throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: 'Draft conflict' })
    }
    if (!getPub() && errorCode === 'theme_deleted') {
      throw new ApiError({ status: 404, code: 'theme_not_found', serverMessage: 'Theme deleted' })
    }
    if (!getPub() && !inFlightSave && !pendingSave && lastSaveError) {
      throw lastSaveError
    }
    while (getPub() || inFlightSave || pendingSave) {
      if (expectedGen !== undefined && expectedGen !== opGeneration) return
      const pub = getPub()
      if (pub) {
        try {
          await pub
        } catch {
          // Publish errors are surfaced to the publish() caller; inspect updated state below.
        }
        clearSaveTimer()
      }
      if (!ignoreDisposed && disposed) return
      if (expectedGen !== undefined && expectedGen !== opGeneration) return
      if (status === 'conflict') {
        throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: 'Draft conflict' })
      }
      if (errorCode === 'theme_deleted') {
        throw new ApiError({ status: 404, code: 'theme_not_found', serverMessage: 'Theme deleted' })
      }
      if (inFlightSave) {
        await inFlightSave
      } else if (pendingSave) {
        const savePromise = startSaveLoop()
        if (!savePromise) {
          break
        }
        await savePromise
      }
      if (lastSaveError) {
        throw lastSaveError
      }
    }
  }

  async function flush(): Promise<void> {
    await flushInternal({ awaitActivePublish: true })
  }

  async function retrySave(): Promise<void> {
    if (disposed || !theme) return
    lastSaveError = null
    if (status === 'error' || status === 'conflict') {
      status = 'saving'
      errorCode = null
      pendingSave = true
      emit()
    }
    await flush()
  }

  async function overwriteConflict(): Promise<void> {
    if (disposed || !theme) return
    clearSaveTimer()
    const pendingPub = activePublish ?? inFlightPublish
    if (pendingPub) {
      try {
        await pendingPub
      } catch {
        // Proceed with conflict overwrite after in-flight publish finishes.
      }
    }
    if (inFlightSave) {
      await inFlightSave
    }
    if (disposed || !theme) return
    const myGen = opGeneration
    try {
      const detail = await getTheme(client, themeId)
      if (disposed || myGen !== opGeneration) return
      let latestEtag = detail.etag
      let latestHasDraft = false
      if (detail.draft && !('error' in detail.draft)) {
        latestEtag = detail.draft.etag
        latestHasDraft = true
      }
      currentEtag = latestEtag
      hasServerDraft = latestHasDraft
      // Always send base_etag of the current published theme so stale-base drafts rebase cleanly.
      pendingBaseEtag = detail.etag
      status = 'saving'
      errorCode = null
      pendingSave = true
      lastSaveError = null
      lastTimedOutPut = null
      emit()
      await flush()
    } catch (error) {
      if (disposed || myGen !== opGeneration) return
      const classified = classifyError(error)
      status = classified.status
      errorCode = classified.errorCode
      emit()
      throw error
    }
  }

  async function publish(): Promise<void> {
    if (disposed || !theme) return
    if (activePublish) {
      await activePublish
      return
    }
    const myGen = opGeneration
    let outerSettled = false

    const runFullPublish = async (): Promise<void> => {
      // Always flush pending edits before publishing, and keep going even if dispose() runs mid-flush.
      await flushInternal({ ignoreDisposed: true, expectedGen: myGen, awaitActivePublish: false })
      if (!theme || myGen !== opGeneration) return

      if (!hasServerDraft) {
        if (!dirty) return
        // Ensure a draft exists on the server if dirty is set without a server draft
        pendingSave = true
        await flushInternal({ ignoreDisposed: true, expectedGen: myGen, awaitActivePublish: false })
        if (!theme || myGen !== opGeneration) return
      }

      if (!currentEtag) return
      const publishEtag = currentEtag
      const publishedRevision = revision
      const publishedCssRevision = cssRevision
      if (!disposed) {
        status = 'saving'
        errorCode = null
        emit()
      }

      let flushAfterPublish = false
      let rescheduleAfterPublish = false
      let preserveErrorStatus = false
      let settled = false

      const runPublish = async (): Promise<void> => {
        try {
          const published = await publishThemeDraft(client, themeId, publishEtag, {
            timeoutMs: requestTimeoutMs,
          })
          if (myGen !== opGeneration) return

          currentEtag = published.etag
          hasServerDraft = false
          syncedCssRevision = publishedCssRevision
          lastSaveError = null
          lastTimedOutPut = null

          if (disposed) {
            if ((revision !== publishedRevision || pendingSave) && theme !== null) {
              dirty = true
              pendingSave = true
              flushAfterPublish = true
            }
            notifyThemeListChanged()
            return
          }

          if (revision === publishedRevision) {
            theme = cloneTheme(published.theme)
            assets = { ...published.assets }
            dirty = false
            pendingSave = false
            status = 'ready'
            errorCode = null
            emit()
          } else {
            // An edit arrived while publish was in flight: preserve local edits, stay dirty, and save with the new ETag.
            assets = { ...published.assets, ...assets }
            dirty = true
            pendingSave = true
            status = 'saving'
            errorCode = null
            emit()
            rescheduleAfterPublish = true
          }

          notifyThemeListChanged()
          options.onPublished?.(published)
        } catch (error) {
          if (myGen !== opGeneration) return
          let effectiveError: unknown = error
          if (error instanceof ApiError && error.status === 404) {
            try {
              const detail = await getTheme(client, themeId)
              if (myGen !== opGeneration) return
              if (!detail.has_draft && detail.draft === null) {
                let publishedCss = ''
                if (detail.css !== 'none') {
                  try {
                    const source = await getThemeCssSource(client, themeId)
                    if (myGen !== opGeneration) return
                    publishedCss = source.css
                  } catch (cssError) {
                    if (!(cssError instanceof ApiError && cssError.status === 404)) {
                      throw cssError
                    }
                  }
                }

                const localMatchesPublished =
                  theme !== null && deepEqualJson(detail.theme, theme) && publishedCss === css

                currentEtag = detail.etag
                hasServerDraft = false
                lastSaveError = null
                lastTimedOutPut = null

                if (localMatchesPublished) {
                  syncedCssRevision = cssRevision
                  if (disposed) {
                    dirty = false
                    pendingSave = false
                    notifyThemeListChanged()
                    return
                  }
                  theme = cloneTheme(detail.theme)
                  assets = { ...detail.assets }
                  dirty = false
                  pendingSave = false
                  status = 'ready'
                  errorCode = null
                  emit()
                  notifyThemeListChanged()
                  options.onPublished?.(detail)
                  return
                }

                if (publishedCss !== css && cssRevision <= syncedCssRevision) {
                  cssRevision += 1
                } else if (publishedCss === css) {
                  syncedCssRevision = cssRevision
                }
                if (disposed) {
                  if (theme !== null) {
                    dirty = true
                    pendingSave = true
                    flushAfterPublish = true
                  }
                  notifyThemeListChanged()
                  return
                }
                assets = { ...detail.assets, ...assets }
                dirty = true
                pendingSave = true
                status = 'saving'
                errorCode = null
                emit()
                rescheduleAfterPublish = true
                notifyThemeListChanged()
                return
              }

              effectiveError = new ApiError({
                status: 409,
                code: 'theme_conflict',
                serverMessage: 'Theme draft state changed on server',
              })
            } catch (checkError) {
              if (myGen !== opGeneration) return
              effectiveError = checkError
            }
          }

          const classified = classifyError(effectiveError)
          const hasPendingLocalEdit = revision !== publishedRevision || pendingSave
          const canSaveDraft =
            hasPendingLocalEdit &&
            theme !== null &&
            currentEtag !== null &&
            classified.status !== 'conflict' &&
            classified.errorCode !== 'theme_deleted'

          if (disposed) {
            if (canSaveDraft) {
              pendingSave = true
              flushAfterPublish = true
            }
            return
          }

          status = classified.status
          errorCode = classified.errorCode
          emit()
          if (canSaveDraft) {
            pendingSave = true
            rescheduleAfterPublish = true
            preserveErrorStatus = true
          }
          throw effectiveError
        }
      }

      const publishPromise = runPublish().finally(() => {
        settled = true
        if (inFlightPublish === publishPromise) {
          inFlightPublish = null
        }
        if (flushAfterPublish) {
          void startSaveLoop()
        } else if (rescheduleAfterPublish) {
          scheduleAutosave({ preserveStatus: preserveErrorStatus })
        }
      })
      if (!settled) {
        inFlightPublish = publishPromise
      }
      await publishPromise
    }

    const fullPromise = runFullPublish().finally(() => {
      outerSettled = true
      if (activePublish === fullPromise) {
        activePublish = null
      }
    })
    if (!outerSettled) {
      activePublish = fullPromise
    }
    await fullPromise
  }

  async function discard(): Promise<void> {
    if (disposed) return
    clearSaveTimer()
    pendingSave = false
    pendingBaseEtag = null
    lastSaveError = null
    lastTimedOutPut = null

    // Wait for any in-flight publish or PUT so it cannot recreate draft/ after DELETE
    const pendingPub = activePublish ?? inFlightPublish
    if (pendingPub) {
      try {
        await pendingPub
      } catch {
        // Proceed with discard even if publish failed.
      }
      clearSaveTimer()
      pendingSave = false
    }
    if (inFlightSave) {
      await inFlightSave
    }
    if (disposed) return

    const myGen = ++opGeneration
    status = 'saving'
    errorCode = null
    emit()

    try {
      try {
        await deleteThemeDraft(client, themeId)
      } catch (deleteError) {
        if (!(deleteError instanceof ApiError && deleteError.status === 404)) {
          throw deleteError
        }
      }
      if (disposed || myGen !== opGeneration) return
      hasServerDraft = false
      notifyThemeListChanged()
      await loadInitial()
    } catch (error) {
      if (disposed || myGen !== opGeneration) return
      const classified = classifyError(error)
      status = classified.status
      errorCode = classified.errorCode
      emit()
      throw error
    }
  }

  async function reloadFromServer(): Promise<void> {
    if (disposed) return
    clearSaveTimer()
    pendingSave = false
    pendingBaseEtag = null
    lastSaveError = null
    await loadInitial({ resolveStaleConflict: true })
  }

  function drainDisposedWork(): Promise<void> | null {
    if (!activePublish && !inFlightPublish && !inFlightSave) return null
    return (async () => {
      for (let guard = 0; guard < 8; guard += 1) {
        const pub = activePublish ?? inFlightPublish
        if (pub) {
          try {
            await pub
          } catch {
            // Errors are surfaced to the caller; handoff only waits for writes to settle.
          }
          continue
        }
        const save = inFlightSave
        if (save) {
          try {
            await save
          } catch {
            // Ignore save error in handoff; the new store will load current server state.
          }
          continue
        }
        break
      }
    })()
  }

  function dispose(): void {
    if (disposed) return
    disposed = true
    loadController?.abort()
    loadController = null

    // Do not lose a pending unsaved change when unmounting or switching themes
    const shouldFlushPending =
      (pendingSave || saveTimer !== null) &&
      !activePublish &&
      !inFlightPublish &&
      theme !== null &&
      currentEtag !== null &&
      status !== 'conflict' &&
      errorCode !== 'theme_deleted'

    clearSaveTimer()
    if (shouldFlushPending) {
      pendingSave = true
      if (!inFlightSave) {
        void startSaveLoop()
      }
    }

    const pendingWork = drainDisposedWork()
    if (pendingWork) {
      ownHandoff = registerDisposedWork(client, themeId, pendingWork)
    }
  }

  function reconnect(): void {
    if (!disposed) return
    disposed = false
    if (theme === null && status !== 'error') {
      void loadInitial()
    } else {
      emit()
    }
  }

  cachedSnapshot = buildSnapshot()
  void loadInitial()

  return {
    subscribe(listener: () => void): () => void {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
    getSnapshot: (): ThemeDraftSnapshot => cachedSnapshot ?? buildSnapshot(),
    update,
    updateCss,
    undo,
    redo,
    uploadAsset,
    flush,
    publish,
    discard,
    dispose,
    reloadFromServer,
    overwriteConflict,
    retrySave,
    reconnect,
  }
}
