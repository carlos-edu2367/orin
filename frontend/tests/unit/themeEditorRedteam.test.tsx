import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import process from 'node:process'
import type { ReactElement } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { ApiError } from '../../src/api/errors'
import type { ActiveThemesResponse, ThemeDetail, ThemeDraft } from '../../src/api/themes'
import { ThemeProvider } from '../../src/app/ThemeContext'
import { I18nProvider } from '../../src/i18n'
import { ThemeEditorPanel } from '../../src/features/themes/editor'
import { ThemeColorInput } from '../../src/features/themes/editor/ThemeColorInput'
import { createThemeDraftStore } from '../../src/features/themes/editor/draftStore'
import type { ThemeDocument } from '../../src/features/themes/engine/types'
import { ThemeInspector } from '../../src/features/themes/inspector/ThemeInspector'
import { resetThemeRuntimeForTests } from '../../src/features/themes/runtime/store'

type RequestRecord = {
  method: string
  path: string
  headers?: Record<string, string>
  body?: unknown
}

function makeThemeDoc(overrides: Partial<ThemeDocument> = {}): ThemeDocument {
  return {
    schemaVersion: 1,
    name: 'RedTeam Tema',
    author: 'Carlos',
    description: '',
    variants: {
      dark: {
        palette: {
          background: '#111119',
          surface: '#1d1c29',
          text: '#f4f3fa',
          accent: '#8b5cf6',
        },
      },
    },
    ...overrides,
  }
}

function makeDetail(doc: ThemeDocument = makeThemeDoc(), overrides: Partial<ThemeDetail> = {}): ThemeDetail {
  return {
    id: 'thm_rt',
    ref: 'custom:thm_rt',
    name: doc.name,
    author: doc.author ?? '',
    description: doc.description ?? '',
    variants: Object.keys(doc.variants) as Array<'dark' | 'light'>,
    preview: {
      ...(doc.variants.dark ? { dark: doc.variants.dark.palette } : {}),
      ...(doc.variants.light ? { light: doc.variants.light.palette } : {}),
    },
    etag: '1'.repeat(64),
    updated_at: '2026-12-23T10:00:00Z',
    has_draft: false,
    css: 'none',
    theme: doc,
    assets: {},
    css_sha256: null,
    draft: null,
    ...overrides,
  }
}

function createMockApiClient(
  handler: (req: RequestRecord) => Promise<unknown>,
): { client: ApiClient; requests: RequestRecord[] } {
  const requests: RequestRecord[] = []
  const client: ApiClient = {
    baseUrl: '',
    resolveUrl: (path: string) => path,
    socketCsrfToken: () => undefined,
    request: async <T,>(opts: {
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

async function flushMicrotasks(turns = 8): Promise<void> {
  for (let i = 0; i < turns; i += 1) {
    await Promise.resolve()
  }
}

function renderWithProviders(ui: ReactElement) {
  return render(
    <I18nProvider initialLocale="en">
      <ThemeProvider>
        <MemoryRouter initialEntries={['/settings/general']}>{ui}</MemoryRouter>
      </ThemeProvider>
    </I18nProvider>,
  )
}

function createPanelMockClient(initialDoc: ThemeDocument = makeThemeDoc(), opts?: { failDraftPut?: boolean }) {
  let detail = makeDetail(initialDoc)
  let draft: ThemeDraft | null = null
  const active: ActiveThemesResponse = {
    revision: 1,
    use_theme_layout: true,
    refs: { general: null, chat: null, code: null, pulse: null },
    themes: {},
    missing: [],
  }
  const putBodies: Array<Record<string, unknown>> = []

  const { client, requests } = createMockApiClient(async (req) => {
    if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
      return {
        ...detail,
        has_draft: draft !== null,
        draft: draft ? { etag: draft.etag, origin: draft.origin, base_etag: draft.base_etag } : null,
      }
    }
    if (req.method === 'GET' && req.path === '/v1/themes/thm_rt/draft') {
      if (!draft) {
        throw new ApiError({ status: 404, code: 'theme_not_found', serverMessage: 'No draft' })
      }
      return draft
    }
    if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
      if (opts?.failDraftPut) {
        throw new ApiError({ status: 0, code: 'network_error', serverMessage: 'offline' })
      }
      const body = req.body as Record<string, unknown>
      putBodies.push(body)
      draft = {
        theme: body.theme as ThemeDocument,
        css: typeof body.css === 'string' ? body.css : (draft?.css ?? ''),
        etag: '2'.repeat(64),
        origin: 'user',
        base_etag: typeof body.base_etag === 'string' ? body.base_etag : detail.etag,
        assets: detail.assets,
      }
      return draft
    }
    if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
      if (draft) {
        detail = makeDetail(draft.theme, { etag: '3'.repeat(64) })
        draft = null
      }
      return detail
    }
    if (req.method === 'DELETE' && req.path === '/v1/themes/thm_rt/draft') {
      draft = null
      return undefined
    }
    if (req.method === 'GET' && req.path === '/v1/themes/active') {
      return active
    }
    throw new Error(`Unexpected ${req.method} ${req.path}`)
  })

  return { client, requests, putBodies, getDraft: () => draft, getDetail: () => detail }
}

describe('Red Team fixes — draftStore (B1, B2, M1, Minor 1)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('B1: loads raw CSS via /css/source (never /css) and omits css in PUT /draft until updateCss is called', async () => {
    const rawSource = 'orin-button:hover { border-radius: 4px; }\n'
    const sha = 'a'.repeat(64)
    const detail = makeDetail(makeThemeDoc(), {
      css: 'approved',
      css_sha256: sha,
    })

    const fetchSpy = vi.fn(async () => new Response('SHOULD NOT CALL GET /css', { status: 200 }))
    const { client, requests } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') return detail
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt/css/source') {
        return { css: rawSource, css_sha256: sha }
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as Record<string, unknown>
        return {
          theme: body.theme,
          css: typeof body.css === 'string' ? body.css : rawSource,
          etag: '2'.repeat(64),
          origin: 'user',
          base_etag: detail.etag,
          assets: {},
        }
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', {
      debounceMs: 50,
      fetchImpl: fetchSpy as unknown as typeof fetch,
    })
    await flushMicrotasks()

    expect(fetchSpy).not.toHaveBeenCalled()
    expect(store.getSnapshot().css).toBe(rawSource)

    // Edit name only (do not touch CSS)
    store.update((d) => ({ ...d, name: 'Renamed' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()

    const firstPut = requests.find((r) => r.method === 'PUT' && r.path.endsWith('/draft'))
    expect(firstPut).toBeDefined()
    expect('css' in (firstPut!.body as Record<string, unknown>)).toBe(false)

    // Now touch CSS -> PUT must include css
    store.updateCss('orin-button { opacity: 0.9; }\n')
    vi.advanceTimersByTime(60)
    await flushMicrotasks()

    const allPuts = requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/draft'))
    expect(allPuts).toHaveLength(2)
    expect((allPuts[1].body as Record<string, unknown>).css).toBe('orin-button { opacity: 0.9; }\n')
    store.dispose()
  })

  it('B2: edit made while publish is in flight is preserved locally, stays dirty, holds autosave until publish resolves, and saves with the new ETag', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const pubEtag2 = '3'.repeat(64)
    const draftEtag2 = '4'.repeat(64)
    const publishGate = deferred<ThemeDetail>()

    const { client, requests } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'orig' }), { etag: pubEtag1 })
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument }
        const etag = req.headers?.['If-Match'] === `"${pubEtag1}"` ? draftEtag1 : draftEtag2
        return {
          theme: body.theme,
          css: '',
          etag,
          origin: 'user',
          base_etag: req.headers?.['If-Match'] === `"${pubEtag1}"` ? pubEtag1 : pubEtag2,
          assets: {},
        }
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        return publishGate.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()

    store.update((d) => ({ ...d, name: 'first' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()

    const publishPromise = store.publish()
    await flushMicrotasks()

    // Edit while publish is still in flight
    store.update((d) => ({ ...d, name: 'typed-during-save' }))
    expect(store.getSnapshot().theme?.name).toBe('typed-during-save')

    // Autosave must be held while publish is in flight
    vi.advanceTimersByTime(200)
    await flushMicrotasks()
    const putsDuringPublish = requests.filter((r) => r.method === 'PUT')
    expect(putsDuringPublish).toHaveLength(1)

    // Publish finishes with 'first' and new ETag pubEtag2
    publishGate.resolve(makeDetail(makeThemeDoc({ name: 'first' }), { etag: pubEtag2 }))
    await publishPromise
    await flushMicrotasks()

    // Local theme MUST NOT revert to 'first', MUST stay dirty, and MUST save using new pubEtag2
    expect(store.getSnapshot().theme?.name).toBe('typed-during-save')
    expect(store.getSnapshot().dirty).toBe(true)

    vi.advanceTimersByTime(100)
    await flushMicrotasks()

    const putsAfter = requests.filter((r) => r.method === 'PUT')
    expect(putsAfter).toHaveLength(2)
    expect(putsAfter[1].headers?.['If-Match']).toBe(`"${pubEtag2}"`)
    expect((putsAfter[1].body as { theme: ThemeDocument }).theme.name).toBe('typed-during-save')
    store.dispose()
  })

  it('M1: overwriteConflict sends base_etag of current published theme and reloadFromServer clears stale-base draft', async () => {
    const pubEtag1 = '1'.repeat(64)
    const pubEtag2 = '2'.repeat(64)
    const draftEtag1 = '3'.repeat(64)
    const draftEtag2 = '4'.repeat(64)

    let serverPublished = makeDetail(makeThemeDoc({ name: 'orig' }), { etag: pubEtag1 })
    let serverDraft: ThemeDraft | null = null

    const { client, requests } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return {
          ...serverPublished,
          has_draft: serverDraft !== null,
          draft: serverDraft
            ? { etag: serverDraft.etag, origin: serverDraft.origin, base_etag: serverDraft.base_etag }
            : null,
        }
      }
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt/draft') {
        if (!serverDraft) throw new ApiError({ status: 404, code: 'theme_not_found', serverMessage: 'No draft' })
        return serverDraft
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument; base_etag?: string }
        const resolvedBase = body.base_etag ?? serverDraft?.base_etag ?? serverPublished.etag
        serverDraft = {
          theme: body.theme,
          css: '',
          etag: serverDraft ? draftEtag2 : draftEtag1,
          origin: 'user',
          base_etag: resolvedBase,
          assets: {},
        }
        return serverDraft
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        if (!serverDraft || serverDraft.base_etag !== serverPublished.etag) {
          throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: 'Draft base_etag is stale' })
        }
        serverPublished = makeDetail(serverDraft.theme, { etag: '5'.repeat(64) })
        serverDraft = null
        return serverPublished
      }
      if (req.method === 'DELETE' && req.path === '/v1/themes/thm_rt/draft') {
        serverDraft = null
        return undefined
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()

    store.update((d) => ({ ...d, name: 'mine' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()

    // Another window publishes a new version, making draft.base_etag stale
    serverPublished = makeDetail(makeThemeDoc({ name: 'changed-elsewhere' }), { etag: pubEtag2 })

    await expect(store.publish()).rejects.toBeInstanceOf(ApiError)
    expect(store.getSnapshot().status).toBe('conflict')

    // Overwrite mine must send base_etag: pubEtag2
    await store.overwriteConflict()
    const overwritePut = requests.filter((r) => r.method === 'PUT').at(-1)
    expect((overwritePut?.body as { base_etag?: string }).base_etag).toBe(pubEtag2)

    // Subsequent publish must succeed!
    await store.publish()
    expect(store.getSnapshot().status).toBe('ready')
    expect(store.getSnapshot().theme?.name).toBe('mine')
    expect(serverPublished.theme.name).toBe('mine')

    // Now test reloadFromServer on stale-base draft:
    store.update((d) => ({ ...d, name: 'stale-mine' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()
    serverPublished = makeDetail(makeThemeDoc({ name: 'newer-pub' }), { etag: '6'.repeat(64) })
    await expect(store.publish()).rejects.toBeInstanceOf(ApiError)
    expect(store.getSnapshot().status).toBe('conflict')

    await store.reloadFromServer()
    expect(store.getSnapshot().status).toBe('ready')
    expect(store.getSnapshot().dirty).toBe(false)
    expect(store.getSnapshot().theme?.name).toBe('newer-pub')
    store.dispose()
  })

  it('Minor 1: non-404 draft GET failure enters error state instead of showing published theme as Saved', async () => {
    const detail = makeDetail(makeThemeDoc({ name: 'published-orig' }), {
      has_draft: true,
      draft: { etag: 'd'.repeat(64), origin: 'user', base_etag: '1'.repeat(64) },
    })

    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') return detail
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt/draft') {
        throw new ApiError({ status: 500, code: 'internal_error', serverMessage: 'boom' })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()

    expect(store.getSnapshot().status).toBe('error')
    expect(store.getSnapshot().theme).toBeNull()
    store.dispose()
  })

  it('N1: flush() during an in-flight publish awaits the publish promise without spinning and PUTs the edit with the published ETag', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const pubEtag2 = '3'.repeat(64)
    const draftEtag2 = '4'.repeat(64)
    const publishGate = deferred<ThemeDetail>()

    const { client, requests } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'f0' }), { etag: pubEtag1 })
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument }
        const etag = req.headers?.['If-Match'] === `"${pubEtag1}"` ? draftEtag1 : draftEtag2
        return {
          theme: body.theme,
          css: '',
          etag,
          origin: 'user',
          base_etag: req.headers?.['If-Match'] === `"${pubEtag1}"` ? pubEtag1 : pubEtag2,
          assets: {},
        }
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        return publishGate.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()

    store.update((d) => ({ ...d, name: 'f1' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()

    const publishPromise = store.publish()
    await flushMicrotasks()

    // Edit while publish is in flight, then immediately call flush() (as "Close and keep draft" does)
    store.update((d) => ({ ...d, name: 'f2-typed-while-publishing' }))
    let flushResolved = false
    const flushPromise = store.flush().then(() => {
      flushResolved = true
    })

    // Microtasks must stay responsive and flush must wait for publishGate (not spin or resolve early)
    await flushMicrotasks(20)
    expect(flushResolved).toBe(false)

    // Now resolve the slow publish; flush must finish and PUT f2 with pubEtag2
    publishGate.resolve(makeDetail(makeThemeDoc({ name: 'f1' }), { etag: pubEtag2 }))
    await Promise.all([publishPromise, flushPromise])

    expect(flushResolved).toBe(true)
    const puts = requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/draft'))
    expect(puts).toHaveLength(2)
    expect(puts[1].headers?.['If-Match']).toBe(`"${pubEtag2}"`)
    expect((puts[1].body as { theme: ThemeDocument }).theme.name).toBe('f2-typed-while-publishing')
    store.dispose()
  })

  it('N2: dispose() during an in-flight publish still PUTs the local edit with the published ETag when publish resolves', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const pubEtag2 = '3'.repeat(64)
    const draftEtag2 = '4'.repeat(64)
    const publishGate = deferred<ThemeDetail>()

    const { client, requests } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'u0' }), { etag: pubEtag1 })
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument }
        const etag = req.headers?.['If-Match'] === `"${pubEtag1}"` ? draftEtag1 : draftEtag2
        return {
          theme: body.theme,
          css: '',
          etag,
          origin: 'user',
          base_etag: req.headers?.['If-Match'] === `"${pubEtag1}"` ? pubEtag1 : pubEtag2,
          assets: {},
        }
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        return publishGate.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()

    store.update((d) => ({ ...d, name: 'u1' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()

    const publishPromise = store.publish()
    await flushMicrotasks()

    // Edit while publish is in flight, then unmount / switch themes (dispose)
    store.update((d) => ({ ...d, name: 'u2-typed-while-publishing' }))
    store.dispose()

    // Publish finishes after dispose
    publishGate.resolve(makeDetail(makeThemeDoc({ name: 'u1' }), { etag: pubEtag2 }))
    await publishPromise
    await flushMicrotasks(20)

    const puts = requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/draft'))
    expect(puts).toHaveLength(2)
    expect(puts[1].headers?.['If-Match']).toBe(`"${pubEtag2}"`)
    expect((puts[1].body as { theme: ThemeDocument }).theme.name).toBe('u2-typed-while-publishing')
  })

  it('Round-2 Minor (failed publish): failed publish reschedules autosave for edits typed while publishing', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const draftEtag2 = '3'.repeat(64)
    const publishGate = deferred<ThemeDetail>()

    const { client, requests } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'p0' }), { etag: pubEtag1 })
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument }
        const etag = req.headers?.['If-Match'] === `"${pubEtag1}"` ? draftEtag1 : draftEtag2
        return {
          theme: body.theme,
          css: '',
          etag,
          origin: 'user',
          base_etag: pubEtag1,
          assets: {},
        }
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        return publishGate.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()

    store.update((d) => ({ ...d, name: 'p1' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()

    const publishPromise = store.publish()
    await flushMicrotasks()

    // Edit while publish is in flight
    store.update((d) => ({ ...d, name: 'p2-typed-while-publishing' }))

    // Publish fails with 500
    publishGate.reject(new ApiError({ status: 500, code: 'boom', serverMessage: 'publish failed' }))
    await expect(publishPromise).rejects.toThrow()

    // Autosave must be rescheduled automatically and PUT p2 with draftEtag1
    vi.advanceTimersByTime(100)
    await flushMicrotasks(20)

    const puts = requests.filter((r) => r.method === 'PUT' && r.path.endsWith('/draft'))
    expect(puts).toHaveLength(2)
    expect(puts[1].headers?.['If-Match']).toBe(`"${draftEtag1}"`)
    expect((puts[1].body as { theme: ThemeDocument }).theme.name).toBe('p2-typed-while-publishing')
    expect(store.getSnapshot().dirty).toBe(true)
    store.dispose()
  })

  it('Round-3 Minor 1: publish and draft PUT time out after 30s into retryable error and save pending edits', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const draftEtag2 = '3'.repeat(64)
    const draftEtag3 = '4'.repeat(64)
    let hangPublish = false
    let hangNextPut = false
    let putCount = 0
    const recordedPuts: Array<{ name: string; ifMatch: string | null }> = []

    const fetchImpl: typeof fetch = async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const headers = new Headers(init?.headers)

      const waitForeverUntilAbort = () =>
        new Promise<Response>((_resolve, reject) => {
          init?.signal?.addEventListener(
            'abort',
            () => reject(new DOMException('The operation was aborted', 'AbortError')),
            { once: true },
          )
        })

      if (method === 'GET' && url.endsWith('/v1/themes/thm_rt')) {
        return new Response(JSON.stringify(makeDetail(makeThemeDoc({ name: 'n0' }), { etag: pubEtag1 })), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      if (method === 'POST' && url.endsWith('/v1/themes/thm_rt/draft/publish')) {
        if (hangPublish) return waitForeverUntilAbort()
      }
      if (method === 'PUT' && url.endsWith('/v1/themes/thm_rt/draft')) {
        if (hangNextPut) {
          hangNextPut = false
          return waitForeverUntilAbort()
        }
        putCount += 1
        const body = JSON.parse(String(init?.body ?? '{}')) as { theme: ThemeDocument }
        recordedPuts.push({ name: body.theme.name, ifMatch: headers.get('if-match') })
        const etag = putCount === 1 ? draftEtag1 : putCount === 2 ? draftEtag2 : draftEtag3
        const draft: ThemeDraft = {
          theme: body.theme,
          css: '',
          etag,
          origin: 'user',
          base_etag: pubEtag1,
          assets: {},
        }
        return new Response(JSON.stringify(draft), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      throw new Error(`Unexpected ${method} ${url}`)
    }

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1', fetchImpl, maxAttempts: 1 })
    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50, fetchImpl })
    await flushMicrotasks(12)

    // Save n1 first
    store.update((d) => ({ ...d, name: 'n1' }))
    await vi.advanceTimersByTimeAsync(60)
    await flushMicrotasks(12)
    expect(recordedPuts).toHaveLength(1)

    // Part A: publish hangs forever, user edits n2-typed in flight -> must time out at 30s and autosave n2-typed
    hangPublish = true
    const publishPromise = store.publish()
    const publishResult = publishPromise.then(
      () => 'resolved',
      (err: unknown) => err,
    )
    await flushMicrotasks(8)
    store.update((d) => ({ ...d, name: 'n2-typed' }))

    await vi.advanceTimersByTimeAsync(30_000)
    const err = await publishResult
    expect(err).toBeInstanceOf(ApiError)
    expect((err as ApiError).code).toBe('request_timeout')
    expect(store.getSnapshot().status).toBe('error')
    expect(store.getSnapshot().errorCode).toBe('network_error')

    // Pending edit n2-typed must be saved automatically after publish times out
    await vi.advanceTimersByTimeAsync(100)
    await flushMicrotasks(12)
    expect(recordedPuts).toHaveLength(2)
    expect(recordedPuts[1].name).toBe('n2-typed')

    // Part B: draft PUT hangs forever -> must time out at 30s into retryable error, then retrySave() succeeds
    hangNextPut = true
    store.update((d) => ({ ...d, name: 'n3-put-timeout' }))
    await vi.advanceTimersByTimeAsync(60)
    await vi.advanceTimersByTimeAsync(30_000)
    await flushMicrotasks(12)
    expect(store.getSnapshot().status).toBe('error')
    expect(store.getSnapshot().errorCode).toBe('network_error')

    await store.retrySave()
    await flushMicrotasks(12)
    expect(store.getSnapshot().status).toBe('ready')
    expect(recordedPuts).toHaveLength(3)
    expect(recordedPuts[2].name).toBe('n3-put-timeout')
    store.dispose()
  })

  it('Round-3 Minor 2: a new store for the same theme waits for pending publish/save of a disposed store before loading', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const pubEtag2 = '3'.repeat(64)
    const draftEtag2 = '4'.repeat(64)
    const draftEtag3 = '5'.repeat(64)
    const publishGate = deferred<ThemeDetail>()

    let publishedDetail = makeDetail(makeThemeDoc({ name: 'r0' }), { etag: pubEtag1 })
    let serverDraft: ThemeDraft | null = null
    let getThemeCalls = 0

    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        getThemeCalls += 1
        return {
          ...publishedDetail,
          has_draft: serverDraft !== null,
          draft: serverDraft
            ? { etag: serverDraft.etag, origin: serverDraft.origin, base_etag: serverDraft.base_etag }
            : null,
        }
      }
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt/draft') {
        if (!serverDraft) throw new ApiError({ status: 404, code: 'draft_not_found' })
        return serverDraft
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument }
        const ifMatch = req.headers?.['If-Match']
        if (ifMatch === `"${pubEtag1}"`) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag1, origin: 'user', base_etag: pubEtag1, assets: {} }
          return serverDraft
        }
        if (ifMatch === `"${pubEtag2}"`) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag2, origin: 'user', base_etag: pubEtag2, assets: {} }
          return serverDraft
        }
        if (ifMatch === `"${draftEtag2}"`) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag3, origin: 'user', base_etag: pubEtag2, assets: {} }
          return serverDraft
        }
        throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: `Unexpected If-Match ${ifMatch}` })
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        return publishGate.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const first = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()
    expect(getThemeCalls).toBe(1)

    first.update((d) => ({ ...d, name: 'r1' }))
    await first.flush()

    const publishPromise = first.publish()
    await flushMicrotasks()

    first.update((d) => ({ ...d, name: 'r2-typed-before-close' }))
    first.dispose()

    // Reopen the same theme before the slow publish resolves
    const second = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks(12)

    // The new store must stay loading and must NOT fetch stale state until the old store's publish + PUT finish
    expect(second.getSnapshot().status).toBe('loading')
    expect(getThemeCalls).toBe(1)

    // Now the slow publish resolves -> old store PUTs r2-typed-before-close onto pubEtag2 -> new store loads r2
    publishedDetail = makeDetail(makeThemeDoc({ name: 'r1' }), { etag: pubEtag2 })
    serverDraft = null
    publishGate.resolve(publishedDetail)
    await publishPromise
    await flushMicrotasks(25)

    expect(getThemeCalls).toBe(2)
    expect(second.getSnapshot().status).toBe('ready')
    expect(second.getSnapshot().dirty).toBe(true)
    expect(second.getSnapshot().theme?.name).toBe('r2-typed-before-close')

    // Editing in the reopened store must save cleanly without a 409 conflict
    second.update((d) => ({ ...d, description: 'edited-after-reopen' }))
    await second.flush()
    expect(second.getSnapshot().status).toBe('ready')
    const savedDraft = serverDraft as ThemeDraft | null
    expect(savedDraft?.theme.name).toBe('r2-typed-before-close')
    expect(savedDraft?.theme.description).toBe('edited-after-reopen')
    second.dispose()

    // Isolation check: a store on a separate ApiClient must never block on another client's disposed work
    const stuckGate = deferred<ThemeDetail>()
    const { client: clientA } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'stuck0' }), { etag: pubEtag1 })
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        return { theme: (req.body as { theme: ThemeDocument }).theme, css: '', etag: draftEtag1, origin: 'user', base_etag: pubEtag1, assets: {} }
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        return stuckGate.promise
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })
    const { client: clientB } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'isolated' }), { etag: pubEtag1 })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })
    const stuckStore = createThemeDraftStore(clientA, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()
    stuckStore.update((d) => ({ ...d, name: 'stuck1' }))
    await stuckStore.flush()
    void stuckStore.publish()
    await flushMicrotasks()
    stuckStore.dispose()

    const isolatedStore = createThemeDraftStore(clientB, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks(12)
    expect(isolatedStore.getSnapshot().status).toBe('ready')
    expect(isolatedStore.getSnapshot().theme?.name).toBe('isolated')
    isolatedStore.dispose()
    stuckGate.resolve(makeDetail(makeThemeDoc({ name: 'stuck1' }), { etag: pubEtag2 }))
    await flushMicrotasks(8)
  })

  it('Round-3 Minor 3: dispose() during the flush phase of publish() still completes the requested publish', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const draftEtag2 = '3'.repeat(64)
    const pubEtag2 = '4'.repeat(64)
    const firstPutGate = deferred<ThemeDraft>()

    let publishedName = 'i0'
    let serverDraft: ThemeDraft | null = null
    let putCalls = 0
    let publishCalls = 0

    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: publishedName }), { etag: pubEtag1 })
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        putCalls += 1
        const body = req.body as { theme: ThemeDocument }
        if (putCalls === 1) {
          return firstPutGate.promise
        }
        serverDraft = {
          theme: body.theme,
          css: '',
          etag: draftEtag2,
          origin: 'user',
          base_etag: pubEtag1,
          assets: {},
        }
        return serverDraft
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        publishCalls += 1
        expect(req.headers?.['If-Match']).toBe(`"${draftEtag2}"`)
        publishedName = serverDraft?.theme.name ?? publishedName
        serverDraft = null
        return makeDetail(makeThemeDoc({ name: publishedName }), { etag: pubEtag2 })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const store = createThemeDraftStore(client, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()

    // Start first autosave PUT (held in flight by firstPutGate)
    store.update((d) => ({ ...d, name: 'i1' }))
    vi.advanceTimersByTime(60)
    await flushMicrotasks()
    expect(putCalls).toBe(1)

    // Queue i2, request publish (waits in flush phase), edit i3, and dispose before PUT 1 finishes
    store.update((d) => ({ ...d, name: 'i2' }))
    const publishPromise = store.publish()
    await flushMicrotasks()
    store.update((d) => ({ ...d, name: 'i3' }))
    store.dispose()

    // Finish PUT 1 -> store must send PUT 2 (i3) AND then POST /draft/publish
    serverDraft = {
      theme: makeThemeDoc({ name: 'i1' }),
      css: '',
      etag: draftEtag1,
      origin: 'user',
      base_etag: pubEtag1,
      assets: {},
    }
    firstPutGate.resolve(serverDraft)
    await publishPromise
    await flushMicrotasks(20)

    expect(putCalls).toBe(2)
    expect(publishCalls).toBe(1)
    expect(publishedName).toBe('i3')
    expect(serverDraft).toBeNull()
  })

  it('Round-4 Minor 1: 404 on publish checks getTheme — reconciles already-published theme and only marks theme_deleted when getTheme is also 404', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const pubEtag2 = '3'.repeat(64)
    const draftEtag2 = '4'.repeat(64)
    const pubEtag3 = '5'.repeat(64)
    const draftEtag3 = '6'.repeat(64)

    // Part A: publish applied on server but timed out on client; second publish() gets 404 and reconciles as published
    let publishedDetail = makeDetail(makeThemeDoc({ name: 'C0' }), { etag: pubEtag1 })
    let serverDraft: ThemeDraft | null = null
    let publishAttempts = 0
    const recordedPutMatches: Array<string | undefined> = []
    const onPublished = vi.fn()

    const { client: clientA } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return {
          ...publishedDetail,
          has_draft: serverDraft !== null,
          draft: serverDraft
            ? { etag: serverDraft.etag, origin: serverDraft.origin, base_etag: serverDraft.base_etag }
            : null,
        }
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        recordedPutMatches.push(req.headers?.['If-Match'])
        const body = req.body as { theme: ThemeDocument }
        if (req.headers?.['If-Match'] === `"${pubEtag1}"`) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag1, origin: 'user', base_etag: pubEtag1, assets: {} }
          return serverDraft
        }
        if (req.headers?.['If-Match'] === `"${pubEtag2}"`) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag2, origin: 'user', base_etag: pubEtag2, assets: {} }
          return serverDraft
        }
        throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: 'Unexpected ETag' })
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        publishAttempts += 1
        if (publishAttempts === 1) {
          // Server applied the publish, but the response timed out before reaching the client.
          publishedDetail = makeDetail(serverDraft!.theme, { etag: pubEtag2 })
          serverDraft = null
          throw new ApiError({ status: 0, code: 'request_timeout', serverMessage: 'Request timed out' })
        }
        // Second publish sees no draft on server -> 404
        throw new ApiError({ status: 404, code: 'theme_draft_not_found', serverMessage: 'No draft' })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const storeA = createThemeDraftStore(clientA, 'thm_rt', { debounceMs: 50, onPublished })
    await flushMicrotasks()
    storeA.update((d) => ({ ...d, name: 'C1' }))
    await storeA.flush()

    await expect(storeA.publish()).rejects.toThrow()
    expect(storeA.getSnapshot().status).toBe('error')
    expect(storeA.getSnapshot().errorCode).toBe('network_error')

    // Second publish gets 404 -> checks getTheme -> adopts pubEtag2 as already published
    await expect(storeA.publish()).resolves.toBeUndefined()
    expect(storeA.getSnapshot().status).toBe('ready')
    expect(storeA.getSnapshot().errorCode).toBeNull()
    expect(storeA.getSnapshot().dirty).toBe(false)
    expect(storeA.getSnapshot().theme?.name).toBe('C1')
    expect(onPublished).toHaveBeenCalledTimes(1)
    expect(onPublished.mock.calls[0][0].etag).toBe(pubEtag2)

    // Subsequent edit must save cleanly onto pubEtag2
    storeA.update((d) => ({ ...d, name: 'C2' }))
    await storeA.flush()
    expect(storeA.getSnapshot().status).toBe('ready')
    expect(recordedPutMatches).toEqual([`"${pubEtag1}"`, `"${pubEtag2}"`])
    storeA.dispose()

    // Part B: 404 on publish where published content differs from local -> keep local edit dirty on top of new ETag
    let divergedPublished = makeDetail(makeThemeDoc({ name: 'D0' }), { etag: pubEtag1 })
    let divergedDraft: ThemeDraft | null = null
    const divergedPutMatches: Array<string | undefined> = []

    const { client: clientB } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return {
          ...divergedPublished,
          has_draft: divergedDraft !== null,
          draft: divergedDraft
            ? { etag: divergedDraft.etag, origin: divergedDraft.origin, base_etag: divergedDraft.base_etag }
            : null,
        }
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        divergedPutMatches.push(req.headers?.['If-Match'])
        const body = req.body as { theme: ThemeDocument }
        if (req.headers?.['If-Match'] === `"${pubEtag1}"`) {
          divergedDraft = { theme: body.theme, css: '', etag: draftEtag1, origin: 'user', base_etag: pubEtag1, assets: {} }
          return divergedDraft
        }
        if (req.headers?.['If-Match'] === `"${pubEtag3}"`) {
          divergedDraft = { theme: body.theme, css: '', etag: draftEtag3, origin: 'user', base_etag: pubEtag3, assets: {} }
          return divergedDraft
        }
        throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: 'Unexpected ETag' })
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        divergedPublished = makeDetail(makeThemeDoc({ name: 'D-server-other' }), { etag: pubEtag3 })
        divergedDraft = null
        throw new ApiError({ status: 404, code: 'theme_draft_not_found', serverMessage: 'No draft' })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const storeB = createThemeDraftStore(clientB, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()
    storeB.update((d) => ({ ...d, name: 'D1-local' }))
    await storeB.flush()

    await expect(storeB.publish()).resolves.toBeUndefined()
    expect(storeB.getSnapshot().errorCode).toBeNull()
    expect(storeB.getSnapshot().dirty).toBe(true)
    expect(storeB.getSnapshot().theme?.name).toBe('D1-local')

    await vi.advanceTimersByTimeAsync(100)
    await flushMicrotasks(12)
    expect(storeB.getSnapshot().status).toBe('ready')
    expect(divergedPutMatches).toEqual([`"${pubEtag1}"`, `"${pubEtag3}"`])
    expect((divergedDraft as ThemeDraft | null)?.theme.name).toBe('D1-local')
    storeB.dispose()

    // Part C: theme actually deleted -> both publish and getTheme return 404 -> errorCode === 'theme_deleted'
    let deletedOnServer = false
    const { client: clientC } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        if (deletedOnServer) {
          throw new ApiError({ status: 404, code: 'theme_not_found', serverMessage: 'Theme not found' })
        }
        return makeDetail(makeThemeDoc({ name: 'E0' }), { etag: pubEtag1 })
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        return {
          theme: (req.body as { theme: ThemeDocument }).theme,
          css: '',
          etag: draftEtag1,
          origin: 'user',
          base_etag: pubEtag1,
          assets: {},
        }
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        deletedOnServer = true
        throw new ApiError({ status: 404, code: 'theme_not_found', serverMessage: 'Theme not found' })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const storeC = createThemeDraftStore(clientC, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()
    storeC.update((d) => ({ ...d, name: 'E1' }))
    await storeC.flush()
    await expect(storeC.publish()).rejects.toThrow()
    expect(storeC.getSnapshot().status).toBe('error')
    expect(storeC.getSnapshot().errorCode).toBe('theme_deleted')
    storeC.dispose()
  })

  it('Round-4 Minor 2: request_timeout on draft PUT probes server draft and adopts its ETag when equal instead of raising a false 409 conflict', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const draftEtag2 = '3'.repeat(64)
    const draftEtag3 = '4'.repeat(64)
    const pubEtag2 = '5'.repeat(64)

    // Part A: PUT succeeds on server (draftEtag2) but client times out; immediate GET /draft matches -> adopts draftEtag2
    let serverDraft: ThemeDraft | null = null
    let failSecondPutTimeout = true
    const putMatchesA: Array<string | undefined> = []

    const { client: clientA } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'G0' }), { etag: pubEtag1 })
      }
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt/draft') {
        if (!serverDraft) {
          throw new ApiError({ status: 404, code: 'theme_draft_not_found', serverMessage: 'No draft' })
        }
        return serverDraft
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const ifMatch = req.headers?.['If-Match']
        putMatchesA.push(ifMatch)
        const body = req.body as { theme: ThemeDocument }
        if (ifMatch === `"${pubEtag1}"` && !serverDraft) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag1, origin: 'user', base_etag: pubEtag1, assets: {} }
          return serverDraft
        }
        if (ifMatch === `"${draftEtag1}"` && serverDraft?.etag === draftEtag1) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag2, origin: 'user', base_etag: pubEtag1, assets: {} }
          if (failSecondPutTimeout) {
            failSecondPutTimeout = false
            throw new ApiError({ status: 0, code: 'request_timeout', serverMessage: 'Request timed out' })
          }
          return serverDraft
        }
        if (ifMatch === `"${draftEtag2}"` && serverDraft?.etag === draftEtag2) {
          serverDraft = { theme: body.theme, css: '', etag: draftEtag3, origin: 'user', base_etag: pubEtag1, assets: {} }
          return serverDraft
        }
        throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: `Conflict for ${ifMatch}` })
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        expect(req.headers?.['If-Match']).toBe(`"${draftEtag3}"`)
        const finalDoc = serverDraft!.theme
        serverDraft = null
        return makeDetail(finalDoc, { etag: pubEtag2 })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const storeA = createThemeDraftStore(clientA, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()
    storeA.update((d) => ({ ...d, name: 'G1' }))
    await storeA.flush()

    // G2 PUT is applied on server (draftEtag2) but times out on client -> must reconcile without conflict
    storeA.update((d) => ({ ...d, name: 'G2' }))
    await vi.advanceTimersByTimeAsync(60)
    await flushMicrotasks(12)
    expect(storeA.getSnapshot().status).toBe('ready')
    expect(storeA.getSnapshot().errorCode).toBeNull()

    // Calling retrySave() or making another edit + publish must succeed with draftEtag2 -> draftEtag3
    await expect(storeA.retrySave()).resolves.toBeUndefined()
    storeA.update((d) => ({ ...d, name: 'G3' }))
    await storeA.flush()
    expect(storeA.getSnapshot().status).toBe('ready')
    expect(putMatchesA).toEqual([`"${pubEtag1}"`, `"${draftEtag1}"`, `"${draftEtag2}"`])
    await storeA.publish()
    expect(storeA.getSnapshot().dirty).toBe(false)
    expect(storeA.getSnapshot().theme?.name).toBe('G3')
    storeA.dispose()

    // Part B: immediate probe after timeout fails (network blip), then retrySave() gets 409 and reconciles via GET /draft
    let draftB: ThemeDraft | null = null
    let failTimeoutB = true
    let failFirstDraftGet = true

    const { client: clientB } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return makeDetail(makeThemeDoc({ name: 'H0' }), { etag: pubEtag1 })
      }
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt/draft') {
        if (failFirstDraftGet) {
          failFirstDraftGet = false
          throw new ApiError({ status: 0, code: 'network_error', serverMessage: 'Still offline' })
        }
        return draftB!
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const ifMatch = req.headers?.['If-Match']
        const body = req.body as { theme: ThemeDocument }
        if (ifMatch === `"${pubEtag1}"` && !draftB) {
          draftB = { theme: body.theme, css: '', etag: draftEtag1, origin: 'user', base_etag: pubEtag1, assets: {} }
          return draftB
        }
        if (ifMatch === `"${draftEtag1}"` && draftB?.etag === draftEtag1) {
          draftB = { theme: body.theme, css: '', etag: draftEtag2, origin: 'user', base_etag: pubEtag1, assets: {} }
          if (failTimeoutB) {
            failTimeoutB = false
            throw new ApiError({ status: 0, code: 'request_timeout', serverMessage: 'Request timed out' })
          }
          return draftB
        }
        if (ifMatch === `"${draftEtag2}"` && draftB?.etag === draftEtag2) {
          draftB = { theme: body.theme, css: '', etag: draftEtag3, origin: 'user', base_etag: pubEtag1, assets: {} }
          return draftB
        }
        throw new ApiError({ status: 409, code: 'theme_conflict', serverMessage: `Conflict for ${ifMatch}` })
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const storeB = createThemeDraftStore(clientB, 'thm_rt', { debounceMs: 50 })
    await flushMicrotasks()
    storeB.update((d) => ({ ...d, name: 'H1' }))
    await storeB.flush()

    storeB.update((d) => ({ ...d, name: 'H2' }))
    await vi.advanceTimersByTimeAsync(60)
    await flushMicrotasks(12)
    expect(storeB.getSnapshot().status).toBe('error')
    expect(storeB.getSnapshot().errorCode).toBe('network_error')

    // retrySave() hits 409 on stale draftEtag1 -> reads server draft -> matches H2 -> adopts draftEtag2 cleanly
    await expect(storeB.retrySave()).resolves.toBeUndefined()
    expect(storeB.getSnapshot().status).toBe('ready')
    expect(storeB.getSnapshot().errorCode).toBeNull()

    // Subsequent edit saves onto adopted draftEtag2 without conflict
    storeB.update((d) => ({ ...d, name: 'H3' }))
    await storeB.flush()
    expect(storeB.getSnapshot().status).toBe('ready')
    expect((draftB as ThemeDraft | null)?.theme.name).toBe('H3')
    storeB.dispose()
  })
})

describe('Red Team fixes — UI controls, dialogs, desktop inset, inspector & keyboard (M2-M6, Minors 2-5)', () => {
  afterEach(() => {
    resetThemeRuntimeForTests()
    document.documentElement.removeAttribute('data-theme-editor-open')
    document.documentElement.removeAttribute('data-theme-editor-suppressed')
    document.documentElement.removeAttribute('data-theme-inspector-active')
  })

  it('M2: "Close without publishing" keeps panel open and reports failure when flush fails', async () => {
    const { client } = createPanelMockClient(makeThemeDoc(), { failDraftPut: true })
    const onRequestClose = vi.fn()

    renderWithProviders(
      <ThemeEditorPanel
        client={client}
        themeId="thm_rt"
        target={{ tab: 'colors' }}
        debounceMs={20}
        onRequestClose={onRequestClose}
      />,
    )

    await screen.findByTestId('theme-editor-rename-btn')
    fireEvent.click(screen.getByTestId('theme-editor-rename-btn'))
    fireEvent.change(screen.getByTestId('theme-editor-rename-input'), { target: { value: 'offline-edit' } })
    fireEvent.click(screen.getByTestId('theme-editor-rename-confirm'))

    fireEvent.click(screen.getByTestId('theme-editor-close'))
    await screen.findByTestId('theme-editor-close-dialog')
    fireEvent.click(screen.getByTestId('theme-editor-close-keep-draft'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-status').textContent).toMatch(/could not save|não foi possível/i)
    })
    expect(onRequestClose).not.toHaveBeenCalled()
    expect(screen.getByTestId('theme-editor-panel')).toBeInTheDocument()
  })

  it('M3 & M4 & Minor 2: gradient stops stay monotonic, shadow reach stays <= 24, numeric inputs accept -12 and commit on blur/Enter', async () => {
    const { client, getDraft } = createPanelMockClient(makeThemeDoc())

    renderWithProviders(
      <ThemeEditorPanel
        client={client}
        themeId="thm_rt"
        target={{ tab: 'parts', part: 'button' }}
        debounceMs={20}
      />,
    )

    await screen.findByTestId('theme-editor-part-bg-gradient')

    // M3: Add gradient stop must keep stops monotonically ordered
    fireEvent.click(screen.getByTestId('theme-editor-part-bg-gradient'))
    fireEvent.click(screen.getByRole('button', { name: /add (color )?stop/i }))

    await waitFor(() => {
      const bg = getDraft()?.theme.parts?.button?.background
      expect(bg && typeof bg !== 'string' && bg.type === 'gradient').toBe(true)
      if (bg && typeof bg !== 'string' && bg.type === 'gradient') {
        expect(bg.stops).toHaveLength(3)
        for (let i = 1; i < bg.stops.length; i += 1) {
          expect(bg.stops[i].at).toBeGreaterThanOrEqual(bg.stops[i - 1].at)
        }
      }
    })

    // M3: Typing out-of-order stop position and committing on Enter sorts stops
    const stopInputs = screen.getAllByLabelText(/stops.*%/i) as HTMLInputElement[]
    fireEvent.focus(stopInputs[0])
    fireEvent.change(stopInputs[0], { target: { value: '95' } })
    fireEvent.keyDown(stopInputs[0], { key: 'Enter' })

    await waitFor(() => {
      const bg = getDraft()?.theme.parts?.button?.background
      if (bg && typeof bg !== 'string' && bg.type === 'gradient') {
        for (let i = 1; i < bg.stops.length; i += 1) {
          expect(bg.stops[i].at).toBeGreaterThanOrEqual(bg.stops[i - 1].at)
        }
      }
    })

    // M4 & Minor 2: Add shadow, type blur=24 and blur -> outward reach <= 24
    const shadowBox = screen.getByTestId('theme-editor-part-shadow-control')
    fireEvent.click(shadowBox.querySelector('.theme-editor__compact-btn')!)

    const shadowNums = shadowBox.querySelectorAll('input[type="number"]')
    const yInput = shadowNums[1] as HTMLInputElement
    const blurInput = shadowNums[2] as HTMLInputElement

    // Blur = 24 with default y=4 -> clamped so max(|x|,|y|) + blur + spread <= 24
    fireEvent.focus(blurInput)
    fireEvent.change(blurInput, { target: { value: '24' } })
    fireEvent.blur(blurInput)

    await waitFor(() => {
      const sh = getDraft()?.theme.parts?.button?.shadow?.[0]
      expect(sh).toBeDefined()
      if (sh) {
        const reach = Math.max(Math.abs(sh.x), Math.abs(sh.y)) + sh.blur + (sh.spread ?? 0)
        expect(reach).toBeLessThanOrEqual(24)
      }
    })

    // Minor 2 + M4: Typing negative number "-12" with blur=20 clamps to -4 (preserving reach <= 24)
    fireEvent.focus(yInput)
    fireEvent.change(yInput, { target: { value: '-12' } })
    expect(yInput.value).toBe('-12')
    fireEvent.blur(yInput)

    await waitFor(() => {
      const sh = getDraft()?.theme.parts?.button?.shadow?.[0]
      expect(sh?.y).toBe(-4)
      expect(yInput.value).toBe('-4')
    })

    // With blur=8, typing "-12" commits -12 cleanly
    fireEvent.focus(blurInput)
    fireEvent.change(blurInput, { target: { value: '8' } })
    fireEvent.blur(blurInput)
    fireEvent.focus(yInput)
    fireEvent.change(yInput, { target: { value: '-12' } })
    expect(yInput.value).toBe('-12')
    fireEvent.blur(yInput)

    await waitFor(() => {
      const sh = getDraft()?.theme.parts?.button?.shadow?.[0]
      expect(sh?.y).toBe(-12)
      if (sh) {
        const reach = Math.max(Math.abs(sh.x), Math.abs(sh.y)) + sh.blur + (sh.spread ?? 0)
        expect(reach).toBeLessThanOrEqual(24)
      }
    })
  })

  it('M5 & M6: editor panel stays below dialog z-index, collapses when an app modal/protected dialog opens, and reserves desktop titlebar inset', async () => {
    const css = readFileSync(resolve(process.cwd(), 'src/features/themes/editor/editor.css'), 'utf8')

    // M5 CSS check: panel z-index < 50 (below plugin dialogs at 50 and command palette at 80)
    const panelRule = /\.theme-editor-panel\s*\{[^}]*z-index:\s*(\d+)/m.exec(css)
    expect(panelRule).not.toBeNull()
    expect(Number(panelRule![1])).toBeLessThan(50)

    // M6 CSS check: desktop titlebar reservation under html[data-desktop="true"]
    expect(css).toContain('html[data-desktop="true"]')
    expect(css).toMatch(/titlebar-area-height|--orin-titlebar-height/)

    // M5 runtime check: opening a protected modal dialog outside the editor collapses the panel
    const { client } = createPanelMockClient(makeThemeDoc())
    renderWithProviders(
      <ThemeEditorPanel client={client} themeId="thm_rt" target={{ tab: 'colors' }} debounceMs={20} />,
    )

    const panel = await screen.findByTestId('theme-editor-panel')
    expect(panel.classList.contains('is-suppressed')).toBe(false)

    const externalDialog = document.createElement('div')
    externalDialog.setAttribute('role', 'dialog')
    externalDialog.setAttribute('aria-modal', 'true')
    externalDialog.setAttribute('data-orin-protected', '')
    document.body.appendChild(externalDialog)

    try {
      await waitFor(() => {
        expect(panel.classList.contains('is-suppressed')).toBe(true)
        expect(document.documentElement.getAttribute('data-theme-editor-suppressed')).toBe('true')
      })
    } finally {
      externalDialog.remove()
    }

    await waitFor(() => {
      expect(panel.classList.contains('is-suppressed')).toBe(false)
      expect(document.documentElement.hasAttribute('data-theme-editor-suppressed')).toBe(false)
    })
  })

  it('Minor 3: typing partial token:--orin- does not commit invalid token or swap input to select', () => {
    const onChange = vi.fn()
    render(
      <I18nProvider initialLocale="en">
        <ThemeColorInput
          label="Foreground"
          value="#f4f3fa"
          derivedTokens={{ '--orin-accent': '#8b5cf6' }}
          allowToken
          onChange={onChange}
        />
      </I18nProvider>,
    )

    const input = screen.getByLabelText('Foreground', { selector: 'input[type="text"]' }) as HTMLInputElement
    fireEvent.focus(input)
    fireEvent.change(input, { target: { value: 'token:--orin-' } })
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.queryByRole('combobox')).toBeNull()

    fireEvent.change(input, { target: { value: 'token:--orin-accent' } })
    expect(onChange).toHaveBeenCalledWith('token:--orin-accent', false)
  })

  it('Minor 4: ThemeInspector blocks Enter and Space on focused app controls even when nothing is highlighted', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()
    const textareaEnterSpy = vi.fn()
    const buttonKeySpy = vi.fn()

    render(
      <I18nProvider initialLocale="en">
        <textarea
          data-testid="app-ta"
          onKeyDown={(e) => {
            if (e.key === 'Enter') textareaEnterSpy()
          }}
        />
        <button
          type="button"
          data-testid="app-btn"
          onKeyDown={(e) => {
            if (e.key === ' ') buttonKeySpy()
          }}
        >
          Click
        </button>
        <ThemeInspector active={true} onPick={onPick} onCancel={onCancel} />
      </I18nProvider>,
    )

    const ta = screen.getByTestId('app-ta')
    ta.focus()
    fireEvent.keyDown(ta, { key: 'Enter' })
    expect(textareaEnterSpy).not.toHaveBeenCalled()

    const btn = screen.getByTestId('app-btn')
    btn.focus()
    fireEvent.keyDown(btn, { key: ' ' })
    expect(buttonKeySpy).not.toHaveBeenCalled()
    expect(onPick).not.toHaveBeenCalled()
  })

  it('Minor 5: confirm dialog traps Tab focus & Escape closes it; Ctrl+Z works while a slider is focused', async () => {
    const { client } = createPanelMockClient(makeThemeDoc())

    renderWithProviders(
      <ThemeEditorPanel
        client={client}
        themeId="thm_rt"
        target={{ tab: 'parts', part: 'button' }}
        debounceMs={20}
      />,
    )

    const slider = (await screen.findByTestId('theme-editor-shape-radius')) as HTMLInputElement
    const initialVal = slider.value
    slider.focus()
    fireEvent.change(slider, { target: { value: '1.5' } })
    expect(slider.value).toBe('1.5')

    // Minor 5b: Ctrl+Z while slider is focused must undo!
    fireEvent.keyDown(slider, { key: 'z', ctrlKey: true })
    await waitFor(() => {
      expect(slider.value).toBe(initialVal)
    })

    // Make dirty again to test confirm close dialog focus trap & Escape
    fireEvent.change(slider, { target: { value: '1.8' } })
    fireEvent.click(screen.getByTestId('theme-editor-close'))
    const dialog = await screen.findByTestId('theme-editor-close-dialog')
    const buttons = Array.from(dialog.querySelectorAll('button'))
    expect(buttons.length).toBeGreaterThanOrEqual(3)

    // Focus last button and press Tab -> must wrap to first button inside dialog
    const lastBtn = buttons[buttons.length - 1]
    lastBtn.focus()
    fireEvent.keyDown(lastBtn, { key: 'Tab' })
    expect(document.activeElement).toBe(buttons[0])

    // Shift+Tab from first button -> wraps to last button
    fireEvent.keyDown(buttons[0], { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(lastBtn)

    // Escape closes dialog even if dispatched on document.body
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await waitFor(() => {
      expect(screen.queryByTestId('theme-editor-close-dialog')).toBeNull()
    })
  })

  it('4B integration: Save with pending CSS opens approval dialog without auto-approving, and explicit dialog click approves', async () => {
    const editedCss = 'orin-button { opacity: 0.92; }\n'
    const sha256 = (text: string) => createHash('sha256').update(text, 'utf-8').digest('hex')
    let approveCalls = 0
    let currentCss = ''
    let detail = makeDetail(makeThemeDoc(), { css: 'none', css_sha256: null })
    let draft: ThemeDraft | null = null

    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return {
          ...detail,
          has_draft: draft !== null,
          draft: draft ? { etag: draft.etag, origin: draft.origin, base_etag: draft.base_etag } : null,
        }
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument; css?: string }
        draft = {
          theme: body.theme,
          css: body.css ?? draft?.css ?? '',
          etag: '2'.repeat(64),
          origin: 'user',
          base_etag: detail.etag,
          assets: {},
        }
        return draft
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        currentCss = draft!.css
        detail = makeDetail(draft!.theme, {
          etag: '3'.repeat(64),
          css: 'pending',
          css_sha256: sha256(currentCss),
        })
        draft = null
        return detail
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/css/check') {
        const body = (req.body ?? {}) as { css?: string }
        const target = typeof body.css === 'string' ? body.css : currentCss
        return {
          ok: true,
          ...(typeof body.css === 'string' ? {} : { source: target }),
          css_sha256: sha256(target),
          filtered_css: 'html[data-custom-theme] .button { opacity: 0.92; }',
          warnings: [],
          problems: [],
          affected_parts: ['button'],
          removed: [],
          referenced_assets: [],
          totals: {
            rules_in: 1,
            rules_out: 1,
            declarations_in: 1,
            declarations_out: 1,
            removed: 0,
            keyframes_in: 0,
            keyframes_out: 0,
          },
        }
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/css/approve') {
        approveCalls += 1
        detail = { ...detail, css: 'approved' }
        return detail
      }
      if (req.method === 'GET' && req.path === '/v1/themes/active') {
        return {
          revision: 1,
          use_theme_layout: true,
          refs: { general: null, chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        }
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const view = renderWithProviders(
      <ThemeEditorPanel client={client} themeId="thm_rt" target={{ tab: 'css' }} debounceMs={20} />,
    )

    const textarea = await screen.findByTestId('theme-editor-css-textarea')
    fireEvent.change(textarea, { target: { value: editedCss } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    // Save NEVER calls /css/approve; opens the protected approval dialog instead
    await screen.findByTestId('theme-css-approval-dialog')
    expect(approveCalls).toBe(0)
    expect(detail.css).toBe('pending')

    // Closing without approving keeps theme saved and status says pending
    fireEvent.click(screen.getByTestId('theme-css-approval-cancel'))
    await waitFor(() => {
      expect(screen.queryByTestId('theme-css-approval-dialog')).toBeNull()
    })
    expect(screen.getByTestId('theme-editor-status').textContent).toMatch(/pending/i)
    expect(approveCalls).toBe(0)

    // Editing CSS to a new hash and saving reopens the dialog; explicit Approve button calls /css/approve once
    const editedCss2 = 'orin-button { opacity: 0.95; }\n'
    fireEvent.change(textarea, { target: { value: editedCss2 } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    await screen.findByTestId('theme-css-approval-dialog')
    expect(approveCalls).toBe(0)
    const confirmBtn = screen.getByTestId('theme-css-approval-confirm')
    await waitFor(() => expect(confirmBtn).not.toBeDisabled())
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(approveCalls).toBe(1)
      expect(detail.css).toBe('approved')
    })

    view.unmount()
  })

  it('Round-2 Minor (Publish and close): keeps panel open when an edit arrives while publish is in flight', async () => {
    const pubEtag1 = '1'.repeat(64)
    const draftEtag1 = '2'.repeat(64)
    const pubEtag2 = '3'.repeat(64)
    const draftEtag2 = '4'.repeat(64)
    const publishGate = deferred<ThemeDetail>()
    const onRequestClose = vi.fn()
    let publishedDetail = makeDetail(makeThemeDoc({ name: 's0' }), { etag: pubEtag1 })
    let serverDraft: ThemeDraft | null = null

    const { client } = createMockApiClient(async (req) => {
      if (req.method === 'GET' && req.path === '/v1/themes/thm_rt') {
        return {
          ...publishedDetail,
          has_draft: serverDraft !== null,
          draft: serverDraft
            ? { etag: serverDraft.etag, origin: serverDraft.origin, base_etag: serverDraft.base_etag }
            : null,
        }
      }
      if (req.method === 'PUT' && req.path === '/v1/themes/thm_rt/draft') {
        const body = req.body as { theme: ThemeDocument }
        const etag = req.headers?.['If-Match'] === `"${pubEtag1}"` ? draftEtag1 : draftEtag2
        serverDraft = {
          theme: body.theme,
          css: '',
          etag,
          origin: 'user',
          base_etag: req.headers?.['If-Match'] === `"${pubEtag1}"` ? pubEtag1 : pubEtag2,
          assets: {},
        }
        return serverDraft
      }
      if (req.method === 'POST' && req.path === '/v1/themes/thm_rt/draft/publish') {
        return publishGate.promise
      }
      if (req.method === 'GET' && req.path === '/v1/themes/active') {
        return {
          revision: 1,
          use_theme_layout: true,
          refs: { general: null, chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        }
      }
      throw new Error(`Unexpected ${req.method} ${req.path}`)
    })

    const view = renderWithProviders(
      <ThemeEditorPanel
        client={client}
        themeId="thm_rt"
        target={{ tab: 'colors' }}
        debounceMs={20}
        onRequestClose={onRequestClose}
      />,
    )

    // First rename to s1 and wait for draft PUT
    fireEvent.click(await screen.findByTestId('theme-editor-rename-btn'))
    fireEvent.change(screen.getByTestId('theme-editor-rename-input'), { target: { value: 's1' } })
    fireEvent.click(screen.getByTestId('theme-editor-rename-confirm'))
    await waitFor(() => {
      expect(serverDraft?.theme.name).toBe('s1')
    })

    // Click close -> "Publish and close"
    fireEvent.click(screen.getByTestId('theme-editor-close'))
    fireEvent.click(await screen.findByTestId('theme-editor-close-save'))

    // Wait briefly for publish request to be in flight, then rename to s2
    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-save')).toBeDisabled()
    })
    fireEvent.click(screen.getByTestId('theme-editor-rename-btn'))
    fireEvent.change(screen.getByTestId('theme-editor-rename-input'), {
      target: { value: 's2-typed-while-publishing' },
    })
    fireEvent.click(screen.getByTestId('theme-editor-rename-confirm'))

    // Resolve publish with s1
    publishedDetail = makeDetail(makeThemeDoc({ name: 's1' }), { etag: pubEtag2 })
    serverDraft = null
    publishGate.resolve(publishedDetail)

    // Wait for s2 to be autosaved onto pubEtag2
    await waitFor(() => {
      expect(serverDraft?.theme.name).toBe('s2-typed-while-publishing')
      expect(serverDraft?.base_etag).toBe(pubEtag2)
    })

    // Panel MUST NOT have closed because s2 is still unpublished (dirty === true)
    expect(onRequestClose).not.toHaveBeenCalled()
    expect(screen.getByTestId('theme-editor-title').textContent).toBe('s2-typed-while-publishing')

    view.unmount()
  })
})
