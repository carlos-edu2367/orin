import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../src/api/client'
import { ApiError } from '../../src/api/errors'
import type { ThemeDetail, ThemeDraft } from '../../src/api/themes'
import { createThemeDraftStore } from '../../src/features/themes/editor/draftStore'
import type { ThemeAssetInfo, ThemeDocument } from '../../src/features/themes/engine/types'

function makeThemeDoc(name = 'Meu Tema', accent = '#8b5cf6'): ThemeDocument {
  return {
    schemaVersion: 1,
    name,
    author: 'Carlos',
    description: '',
    variants: {
      dark: {
        palette: {
          background: '#111119',
          surface: '#1d1c29',
          text: '#f4f3fa',
          accent,
        },
      },
    },
  }
}

function makeDetail(overrides: Partial<ThemeDetail> = {}): ThemeDetail {
  const theme = overrides.theme ?? makeThemeDoc()
  return {
    id: 'thm_1',
    ref: 'custom:thm_1',
    name: theme.name,
    author: theme.author ?? '',
    description: theme.description ?? '',
    variants: ['dark'],
    preview: {
      dark: theme.variants.dark!.palette,
    },
    etag: 'e'.repeat(64),
    updated_at: '2026-12-23T10:00:00Z',
    has_draft: false,
    css: 'none',
    theme,
    assets: {},
    css_sha256: null,
    draft: null,
    ...overrides,
  }
}

function makeDraft(overrides: Partial<ThemeDraft> = {}): ThemeDraft {
  return {
    theme: makeThemeDoc('Rascunho', '#22c55e'),
    css: '/* draft css */',
    etag: 'd'.repeat(64),
    origin: 'user',
    base_etag: 'e'.repeat(64),
    assets: {},
    ...overrides,
  }
}

type RequestRecord = {
  method: string
  path: string
  headers?: Record<string, string>
  body?: unknown
}

function createMockApiClient(
  handler: (req: RequestRecord) => Promise<unknown>,
): { client: ApiClient; requests: RequestRecord[] } {
  const requests: RequestRecord[] = []
  const client: ApiClient = {
    baseUrl: '',
    resolveUrl: (path: string) => path,
    socketCsrfToken: () => undefined,
    request: async <T>(opts: {
      path: string
      method?: string
      headers?: Record<string, string>
      body?: unknown
      parse?: (value: unknown) => T
    }): Promise<T> => {
      const rec: RequestRecord = {
        method: (opts.method ?? 'GET').toUpperCase(),
        path: opts.path,
        headers: opts.headers,
        body: opts.body,
      }
      requests.push(rec)
      const raw = await handler(rec)
      return opts.parse ? opts.parse(raw) : (raw as T)
    },
  } as unknown as ApiClient
  return { client, requests }
}

function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

async function flushMicrotasks(turns = 6): Promise<void> {
  for (let i = 0; i < turns; i += 1) {
    await Promise.resolve()
  }
}

describe('createThemeDraftStore', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('loads an existing draft with dirty=true and css/assets intact', async () => {
    const draft = makeDraft()
    const detail = makeDetail({
      has_draft: true,
      draft: { etag: draft.etag, origin: 'user', base_etag: 'e'.repeat(64) },
    })
    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1') return detail
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1/draft') return draft
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_1', { debounceMs: 100 })
    expect(store.getSnapshot().status).toBe('loading')
    await flushMicrotasks()

    const snap = store.getSnapshot()
    expect(snap.status).toBe('ready')
    expect(snap.dirty).toBe(true)
    expect(snap.theme?.name).toBe('Rascunho')
    expect(snap.css).toBe('/* draft css */')
    store.dispose()
  })

  it('starts from published theme when no draft exists, applies optimistic updates, and autosaves single-flight with chained If-Match ETags', async () => {
    const pubEtag = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const draftEtag2 = '3'.repeat(64)
    const detail = makeDetail({ etag: pubEtag })
    const put1 = deferred<ThemeDraft>()
    const put2 = deferred<ThemeDraft>()
    let putCount = 0

    const { client, requests } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1') return detail
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_1/draft') {
        putCount += 1
        if (putCount === 1) return put1.promise
        if (putCount === 2) return put2.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_1', { debounceMs: 200 })
    await flushMicrotasks()

    expect(store.getSnapshot().status).toBe('ready')
    expect(store.getSnapshot().dirty).toBe(false)

    // Optimistic update before timer fires
    store.update((doc) => ({
      ...doc,
      variants: {
        ...doc.variants,
        dark: { ...doc.variants.dark!, palette: { ...doc.variants.dark!.palette, accent: '#ff0055' } },
      },
    }))
    expect(store.getSnapshot().theme?.variants.dark?.palette.accent).toBe('#ff0055')
    expect(store.getSnapshot().dirty).toBe(true)
    expect(store.getSnapshot().status).toBe('saving')
    expect(putCount).toBe(0)

    // Debounce fires first PUT with published ETag
    vi.advanceTimersByTime(200)
    await flushMicrotasks()
    expect(putCount).toBe(1)
    const firstPut = requests.find((r) => r.method === 'PUT')
    expect(firstPut?.headers?.['If-Match']).toBe(`"${pubEtag}"`)

    // Second edit while first PUT is still in flight must NOT start a second concurrent PUT
    store.update((doc) => ({ ...doc, name: 'Tema Editado' }))
    vi.advanceTimersByTime(500)
    await flushMicrotasks()
    expect(putCount).toBe(1)

    // First PUT resolves -> second PUT immediately starts with draftEtag1
    put1.resolve(
      makeDraft({
        theme: makeThemeDoc('Meu Tema', '#ff0055'),
        etag: draftEtag1,
        base_etag: pubEtag,
      }),
    )
    await flushMicrotasks()
    expect(putCount).toBe(2)
    const puts = requests.filter((r) => r.method === 'PUT')
    expect(puts[1]?.headers?.['If-Match']).toBe(`"${draftEtag1}"`)

    put2.resolve(
      makeDraft({
        theme: makeThemeDoc('Tema Editado', '#ff0055'),
        etag: draftEtag2,
        base_etag: pubEtag,
      }),
    )
    await flushMicrotasks()
    expect(store.getSnapshot().status).toBe('ready')
    expect(store.getSnapshot().theme?.name).toBe('Tema Editado')
    store.dispose()
  })

  it('supports 50-step undo/redo, merges sequential grouped drags into one step, and includes updateCss in undo history', async () => {
    const detail = makeDetail()
    let seq = 0
    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1') return detail
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_1/draft') {
        seq += 1
        const body = req.body as { theme: ThemeDocument; css?: string }
        return makeDraft({
          theme: body.theme,
          css: body.css ?? '',
          etag: String(seq).padStart(64, 'a'),
        })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_1', { debounceMs: 5000 })
    await flushMicrotasks()

    // Grouped drag updates become a single undo step
    store.update((d) => ({ ...d, shape: { ...d.shape, radius: 0.5 } }), { group: 'radius' })
    store.update((d) => ({ ...d, shape: { ...d.shape, radius: 1.0 } }), { group: 'radius' })
    store.update((d) => ({ ...d, shape: { ...d.shape, radius: 1.5 } }), { group: 'radius' })
    expect(store.getSnapshot().theme?.shape?.radius).toBe(1.5)
    store.undo()
    expect(store.getSnapshot().theme?.shape?.radius).toBeUndefined()
    expect(store.getSnapshot().canUndo).toBe(false)
    expect(store.getSnapshot().canRedo).toBe(true)
    store.redo()
    expect(store.getSnapshot().theme?.shape?.radius).toBe(1.5)

    // updateCss participates in undo/redo
    store.updateCss('body { opacity: 1; }')
    expect(store.getSnapshot().css).toBe('body { opacity: 1; }')
    store.undo()
    expect(store.getSnapshot().css).toBe('')
    store.redo()
    expect(store.getSnapshot().css).toBe('body { opacity: 1; }')

    // 50-step cap: perform 55 distinct updates -> only 50 undos possible
    for (let i = 1; i <= 55; i += 1) {
      store.update((d) => ({ ...d, name: `Passo ${i}` }))
    }
    let undoSteps = 0
    while (store.getSnapshot().canUndo) {
      store.undo()
      undoSteps += 1
    }
    expect(undoSteps).toBe(50)
    expect(store.getSnapshot().theme?.name).toBe('Passo 5')
    store.dispose()
  })

  it('publish always flushes pending edits before calling POST /draft/publish and updates state', async () => {
    const pubEtag = '1'.repeat(64)
    const draftEtag = '2'.repeat(64)
    const newPubEtag = '3'.repeat(64)
    const detail = makeDetail({ etag: pubEtag })
    const callOrder: string[] = []

    const { client, requests } = createMockApiClient(async (req) => {
      callOrder.push(`${req.method} ${req.path}`)
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1') return detail
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_1/draft') {
        const body = req.body as { theme: ThemeDocument; css?: string }
        return makeDraft({ theme: body.theme, css: body.css ?? '', etag: draftEtag, base_etag: pubEtag })
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_1/draft/publish') {
        return makeDetail({ etag: newPubEtag, theme: makeThemeDoc('Publicado', '#00cc88') })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_1', { debounceMs: 5000 })
    await flushMicrotasks()

    store.update((d) => ({ ...d, name: 'Publicado' }))
    await store.publish()

    expect(callOrder).toEqual([
      'GET /v1/themes/thm_1',
      'PUT /v1/themes/thm_1/draft',
      'POST /v1/themes/thm_1/draft/publish',
    ])
    const publishReq = requests.find((r) => r.path.endsWith('/draft/publish'))
    expect(publishReq?.headers?.['If-Match']).toBe(`"${draftEtag}"`)
    expect(store.getSnapshot().dirty).toBe(false)
    expect(store.getSnapshot().status).toBe('ready')
    store.dispose()
  })

  it('discard deletes draft on server and restores published document', async () => {
    const pubDetail = makeDetail({ theme: makeThemeDoc('Original', '#8b5cf6') })
    const draft = makeDraft({ theme: makeThemeDoc('Alterado', '#ff0000') })
    let deleted = false

    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1') {
        return deleted
          ? pubDetail
          : makeDetail({
              ...pubDetail,
              has_draft: true,
              draft: { etag: draft.etag, origin: 'user', base_etag: pubDetail.etag },
            })
      }
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1/draft') return draft
      if (req.method === 'DELETE' && req.path === '/v1/themes/thm_1/draft') {
        deleted = true
        return undefined
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_1', { debounceMs: 500 })
    await flushMicrotasks()
    expect(store.getSnapshot().theme?.name).toBe('Alterado')
    expect(store.getSnapshot().dirty).toBe(true)

    await store.discard()
    expect(deleted).toBe(true)
    expect(store.getSnapshot().theme?.name).toBe('Original')
    expect(store.getSnapshot().dirty).toBe(false)
    expect(store.getSnapshot().canUndo).toBe(false)
    store.dispose()
  })

  it('handles 409 conflict, deleted theme (404), network error with retry, uploadAsset, and dispose without losing pending changes', async () => {
    const pubEtag = '1'.repeat(64)
    const detail = makeDetail({ etag: pubEtag })
    let mode: 'conflict' | 'network' | 'deleted' | 'ok' = 'conflict'
    let putCalls = 0
    const latePut = deferred<ThemeDraft>()

    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_1') return detail
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_1/draft') {
        putCalls += 1
        if (mode === 'conflict') {
          throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: 'Conflict' })
        }
        if (mode === 'network') {
          throw new TypeError('Failed to fetch')
        }
        if (mode === 'deleted') {
          throw new ApiError({ status: 404, code: 'theme_not_found', serverMessage: 'Not found' })
        }
        return latePut.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const sha = 'f'.repeat(64)
    const assetInfo: ThemeAssetInfo = {
      name: `${sha}.woff2`,
      kind: 'font',
      bytes: 1234,
    }
    const fetchImpl: typeof fetch = vi.fn(async () => {
      return new Response(JSON.stringify(assetInfo), {
        status: 201,
        headers: { 'Content-Type': 'application/json' },
      })
    }) as unknown as typeof fetch

    const store = createThemeDraftStore(client, 'thm_1', { debounceMs: 50, fetchImpl })
    await flushMicrotasks()

    // uploadAsset adds to snapshot.assets
    const uploaded = await store.uploadAsset(new File([new Uint8Array([1, 2, 3])], 'font.woff2', { type: 'font/woff2' }))
    expect(uploaded.sha256).toBe(sha)
    expect(store.getSnapshot().assets[sha]).toEqual(assetInfo)

    // 409 conflict
    store.update((d) => ({ ...d, name: 'Conflito' }))
    vi.advanceTimersByTime(50)
    await flushMicrotasks()
    expect(store.getSnapshot().status).toBe('conflict')
    expect(store.getSnapshot().errorCode).toBe('theme_conflict')

    // Network error + retry
    mode = 'network'
    await expect(store.retrySave()).rejects.toThrow()
    expect(store.getSnapshot().status).toBe('error')
    expect(store.getSnapshot().errorCode).toBe('network_error')

    // Deleted theme
    mode = 'deleted'
    await expect(store.retrySave()).rejects.toThrow()
    expect(store.getSnapshot().status).toBe('error')
    expect(store.getSnapshot().errorCode).toBe('theme_deleted')

    // Dispose must flush pending unsaved edit and ignore late responses after dispose
    const store2 = createThemeDraftStore(client, 'thm_1', { debounceMs: 5000 })
    await flushMicrotasks()
    mode = 'ok'
    const callsBeforeDispose = putCalls
    const listener = vi.fn()
    store2.subscribe(listener)
    store2.update((d) => ({ ...d, name: 'Antes de fechar' }))
    listener.mockClear()

    store2.dispose()
    await flushMicrotasks()
    expect(putCalls).toBe(callsBeforeDispose + 1)

    // Resolving after dispose must not notify listeners
    latePut.resolve(makeDraft({ theme: makeThemeDoc('Antes de fechar') }))
    await flushMicrotasks()
    expect(listener).not.toHaveBeenCalled()
  })
})
