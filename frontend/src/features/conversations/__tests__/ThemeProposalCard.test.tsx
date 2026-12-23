import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { parseConversationActivityEvent } from '../../../api/conversations'
import type { ThemeDetail, ThemeDraft } from '../../../api/themes'
import { I18nProvider } from '../../../i18n'
import { closeThemeEditor, openThemeEditor, themeEditorOpenStore } from '../../themes/editor/contract'
import type { ThemeDocument } from '../../themes/engine/types'
import { createThemeRuntimeStore } from '../../themes/runtime/store'
import { ActivityStream } from '../ActivityStream'
import { ThemeProposalCard } from '../ThemeProposalCard'
import type { ThemeProposalInfo } from '../activityTypes'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

const SAMPLE_DOC: ThemeDocument = {
  schemaVersion: 1,
  name: 'Sakura Ink',
  author: 'AI',
  description: 'Original ink-inspired theme',
  variants: {
    dark: {
      palette: {
        background: '#11131e',
        surface: '#1c2033',
        text: '#eef2ff',
        accent: '#ff5db1',
      },
    },
    light: {
      palette: {
        background: '#f6f7fb',
        surface: '#e8ebf5',
        text: '#161926',
        accent: '#b81e72',
      },
    },
  },
}

const ETAG_V1 = 'a'.repeat(64)
const ETAG_DRAFT = 'b'.repeat(64)
const ETAG_NEWER = 'c'.repeat(64)

function makeProposal(overrides: Partial<ThemeProposalInfo> = {}): ThemeProposalInfo {
  return {
    theme_id: 'thm_1234567890abcdef',
    ref: 'custom:thm_1234567890abcdef',
    name: 'Sakura Ink',
    description: 'Original ink-inspired theme',
    action: 'created',
    etag: ETAG_V1,
    base_etag: ETAG_V1,
    has_draft: false,
    draft_origin: null,
    has_pending_css: false,
    variants: ['dark', 'light'],
    preview: {
      dark: SAMPLE_DOC.variants.dark!.palette,
      light: SAMPLE_DOC.variants.light!.palette,
    },
    ...overrides,
  }
}

function makeThemeDetail(overrides: Partial<ThemeDetail> = {}): ThemeDetail {
  return {
    id: 'thm_1234567890abcdef',
    ref: 'custom:thm_1234567890abcdef',
    name: 'Sakura Ink',
    author: 'AI',
    description: 'Original ink-inspired theme',
    variants: ['dark', 'light'],
    preview: {
      dark: SAMPLE_DOC.variants.dark!.palette,
      light: SAMPLE_DOC.variants.light!.palette,
    },
    etag: ETAG_V1,
    updated_at: '2026-12-23T12:00:00Z',
    has_draft: false,
    css: 'none',
    theme: SAMPLE_DOC,
    assets: {},
    css_sha256: null,
    draft: null,
    ...overrides,
  }
}

function makeDraftResponse(overrides: Partial<ThemeDraft> = {}): ThemeDraft {
  return {
    theme: { ...SAMPLE_DOC, name: 'Sakura Ink v2' },
    css: '',
    etag: ETAG_DRAFT,
    origin: 'agent',
    base_etag: ETAG_V1,
    assets: {},
    ...overrides,
  }
}

function makeActiveResponse() {
  return {
    revision: 2,
    use_theme_layout: true,
    refs: {
      general: 'custom:thm_1234567890abcdef',
      chat: null,
      code: null,
      pulse: null,
    },
    themes: {},
    missing: [],
  }
}

afterEach(() => {
  closeThemeEditor()
})

describe('ThemeProposalCard (Pacote 4D)', () => {
  it('renders from persisted activity event via ActivityStream and changes nothing until clicked', async () => {
    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_1234567890abcdef')) {
        return jsonResponse(makeThemeDetail())
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    const persistedEvent = parseConversationActivityEvent(
      {
        event_id: 'evt-theme-reload-1',
        turn_id: 'turn-1',
        agent_id: 'main',
        event_type: 'tool.finished',
        summary: 'Tema criado: Sakura Ink',
        payload: {
          tool_kind: 'theme',
          tool_name: 'create_theme',
          theme_action: 'created',
          theme_proposal: makeProposal({ has_pending_css: true }),
        },
      },
      'cursor-1',
    )

    expect(persistedEvent.themeProposal?.theme_id).toBe('thm_1234567890abcdef')

    render(
      <I18nProvider initialLocale="pt-BR">
        <ActivityStream events={[persistedEvent]} client={client} />
      </I18nProvider>,
    )

    expect(screen.getByTestId('theme-proposal-card')).toBeInTheDocument()
    expect(screen.getByTestId('theme-proposal-name')).toHaveTextContent('Sakura Ink')
    expect(screen.getByTestId('theme-thumb-dual')).toBeInTheDocument()
    expect(screen.getByTestId('theme-proposal-pending-css')).toHaveTextContent(/CSS livre/i)
    expect(themeEditorOpenStore.getSnapshot()).toBeNull()

    // Wait for read-only GET check and confirm zero mutating calls happened
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1)
    })
    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringContaining('/v1/themes/thm_1234567890abcdef'),
      expect.objectContaining({ method: 'GET' }),
    )
  })

  it('previews via themeRuntimeStore.setPreview, clears on close, and clears on unmount', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const setPreviewSpy = vi.spyOn(runtimeStore, 'setPreview')

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_1234567890abcdef/draft')) {
        return jsonResponse(makeDraftResponse())
      }
      if (url.endsWith('/v1/themes/thm_1234567890abcdef')) {
        return jsonResponse(
          makeThemeDetail({
            has_draft: true,
            draft: { etag: ETAG_DRAFT, origin: 'agent', base_etag: ETAG_V1 },
          }),
        )
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    const { unmount } = render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({
            action: 'updated',
            etag: ETAG_DRAFT,
            has_draft: true,
            draft_origin: 'agent',
          })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    // Nothing previewed before clicking
    expect(setPreviewSpy).not.toHaveBeenCalled()

    // Click Preview -> loads draft and sets preview on runtime store
    await user.click(screen.getByTestId('theme-proposal-preview-btn'))
    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-preview-active')).toBeInTheDocument()
    })
    expect(setPreviewSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        themeId: 'thm_1234567890abcdef',
        theme: expect.objectContaining({ name: 'Sakura Ink v2' }),
      }),
    )

    // Click Close preview -> clears preview
    await user.click(screen.getByTestId('theme-proposal-preview-btn'))
    expect(setPreviewSpy).toHaveBeenLastCalledWith(null)

    // Open preview again, then unmount -> must clear preview automatically
    await user.click(screen.getByTestId('theme-proposal-preview-btn'))
    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-preview-active')).toBeInTheDocument()
    })
    setPreviewSpy.mockClear()
    unmount()
    expect(setPreviewSpy).toHaveBeenCalledWith(null)
  })

  it('publishes draft with If-Match ETag before applying active theme and preserves pending CSS notice', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const calls: Array<{ url: string; method: string; ifMatch: string | null; body: unknown }> = []

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const headers = new Headers(init?.headers)
      const body = typeof init?.body === 'string' ? JSON.parse(init.body) : null
      calls.push({ url, method, ifMatch: headers.get('If-Match'), body })

      if (url.endsWith('/v1/themes/thm_1234567890abcdef') && method === 'GET') {
        return jsonResponse(
          makeThemeDetail({
            has_draft: true,
            css: 'pending',
            draft: { etag: ETAG_DRAFT, origin: 'agent', base_etag: ETAG_V1 },
          }),
        )
      }
      if (url.endsWith('/v1/themes/thm_1234567890abcdef/draft/publish') && method === 'POST') {
        return jsonResponse(
          makeThemeDetail({
            etag: ETAG_DRAFT,
            has_draft: false,
            css: 'pending',
            draft: null,
          }),
        )
      }
      if (url.endsWith('/v1/themes/active') && method === 'PUT') {
        return jsonResponse(makeActiveResponse())
      }
      throw new Error(`Unexpected request: ${method} ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({
            action: 'updated',
            etag: ETAG_DRAFT,
            has_draft: true,
            draft_origin: 'agent',
            has_pending_css: true,
          })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await user.click(screen.getByTestId('theme-proposal-apply-btn'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-applied')).toBeInTheDocument()
    })

    const publishCall = calls.find((c) => c.url.endsWith('/draft/publish'))
    const activeCall = calls.find((c) => c.url.endsWith('/v1/themes/active'))
    expect(publishCall).toBeDefined()
    expect(publishCall?.method).toBe('POST')
    expect(publishCall?.ifMatch).toBe(`"${ETAG_DRAFT}"`)
    expect(activeCall).toBeDefined()
    expect(activeCall?.method).toBe('PUT')
    expect(activeCall?.body).toEqual({ refs: { general: 'custom:thm_1234567890abcdef' } })
    expect(screen.getByTestId('theme-proposal-pending-css')).toBeInTheDocument()
  })

  it('opens theme editor via openThemeEditor contract on Edit click', async () => {
    const user = userEvent.setup()
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(jsonResponse(makeThemeDetail()))
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="en">
        <ThemeProposalCard proposal={makeProposal()} client={client} />
      </I18nProvider>,
    )

    await user.click(screen.getByTestId('theme-proposal-edit-btn'))
    expect(themeEditorOpenStore.getSnapshot()).toEqual({
      themeId: 'thm_1234567890abcdef',
      target: { tab: 'colors' },
    })
  })

  it('shows changed-after-proposal notice when server ETag differs', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(jsonResponse(makeThemeDetail({ etag: ETAG_NEWER })))
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard proposal={makeProposal({ etag: ETAG_V1 })} client={client} />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-changed')).toHaveTextContent(
        /alterado depois/i,
      )
    })
  })

  it('handles deleted theme (404) by showing deleted notice and disabling actions', async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(
        jsonResponse({ detail: { code: 'theme_not_found', message: 'Not found' } }, 404),
      )
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard proposal={makeProposal()} client={client} />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-deleted')).toHaveTextContent(/excluído/i)
    })
    expect(screen.getByTestId('theme-thumb-placeholder')).toBeInTheDocument()
    expect(screen.getByTestId('theme-proposal-preview-btn')).toBeDisabled()
    expect(screen.getByTestId('theme-proposal-apply-btn')).toBeDisabled()
    expect(screen.getByTestId('theme-proposal-edit-btn')).toBeDisabled()
  })

  it('Finding 1: created card with an existing user draft NEVER calls draft/publish, warns, and applies only the matching published version', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const calls: Array<{ url: string; method: string }> = []

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      calls.push({ url, method })
      if (url.endsWith('/v1/themes/thm_1234567890abcdef') && method === 'GET') {
        return jsonResponse(
          makeThemeDetail({
            etag: ETAG_V1,
            has_draft: true,
            draft: { etag: ETAG_DRAFT, origin: 'user', base_etag: ETAG_V1 },
          }),
        )
      }
      if (url.endsWith('/v1/themes/active') && method === 'PUT') {
        return jsonResponse(makeActiveResponse())
      }
      throw new Error(`Unexpected request: ${method} ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({ action: 'created', has_draft: false, etag: ETAG_V1 })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-changed')).toBeInTheDocument()
    })
    // Published version still matches the card, so Apply remains allowed without touching the user's draft
    expect(screen.getByTestId('theme-proposal-apply-btn')).toBeEnabled()

    await user.click(screen.getByTestId('theme-proposal-apply-btn'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-applied')).toBeInTheDocument()
    })
    expect(calls.some((c) => c.url.endsWith('/draft/publish'))).toBe(false)
    expect(calls.some((c) => c.url.endsWith('/v1/themes/active') && c.method === 'PUT')).toBe(true)
  })

  it('Finding 1: updated card refuses to publish when draft was replaced by a user draft or different ETag', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const calls: Array<{ url: string; method: string }> = []

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      calls.push({ url, method })
      if (url.endsWith('/v1/themes/thm_1234567890abcdef') && method === 'GET') {
        return jsonResponse(
          makeThemeDetail({
            etag: ETAG_V1,
            has_draft: true,
            draft: { etag: ETAG_NEWER, origin: 'user', base_etag: ETAG_V1 },
          }),
        )
      }
      throw new Error(`Unexpected request: ${method} ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({
            action: 'updated',
            has_draft: true,
            draft_origin: 'agent',
            etag: ETAG_DRAFT,
            base_etag: ETAG_V1,
          })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-changed')).toBeInTheDocument()
    })
    expect(screen.getByTestId('theme-proposal-apply-btn')).toBeDisabled()
    expect(screen.getByTestId('theme-proposal-edit-btn')).toBeEnabled()
    expect(calls.some((c) => c.url.endsWith('/draft/publish'))).toBe(false)
    expect(calls.some((c) => c.url.endsWith('/v1/themes/active'))).toBe(false)

    // Clicking Edit still works
    await user.click(screen.getByTestId('theme-proposal-edit-btn'))
    expect(themeEditorOpenStore.getSnapshot()?.themeId).toBe('thm_1234567890abcdef')
  })

  it('Finding 2: updated card reloaded after draft was already published applies published theme instead of saying deleted', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const calls: Array<{ url: string; method: string }> = []

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      calls.push({ url, method })
      if (url.endsWith('/v1/themes/thm_1234567890abcdef') && method === 'GET') {
        // Draft was already published, so published etag equals the draft's etag and has_draft is false
        return jsonResponse(
          makeThemeDetail({
            etag: ETAG_DRAFT,
            has_draft: false,
            draft: null,
          }),
        )
      }
      if (url.endsWith('/v1/themes/active') && method === 'PUT') {
        return jsonResponse(makeActiveResponse())
      }
      throw new Error(`Unexpected request: ${method} ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({
            action: 'updated',
            has_draft: true,
            draft_origin: 'agent',
            etag: ETAG_DRAFT,
            base_etag: ETAG_V1,
          })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalled()
    })

    await user.click(screen.getByTestId('theme-proposal-apply-btn'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-applied')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('theme-proposal-deleted')).not.toBeInTheDocument()
    expect(calls.some((c) => c.url.endsWith('/draft/publish'))).toBe(false)
    expect(calls.some((c) => c.url.endsWith('/v1/themes/active') && c.method === 'PUT')).toBe(true)
  })

  it('Finding 2 (race): 404 on draft/publish re-fetches theme and shows changed (not deleted) if draft was discarded', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    let getCount = 0

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/themes/thm_1234567890abcdef') && method === 'GET') {
        getCount += 1
        if (getCount <= 2) {
          // Initial mount + pre-apply check still see the draft before a race discards it
          return jsonResponse(
            makeThemeDetail({
              etag: ETAG_V1,
              has_draft: true,
              draft: { etag: ETAG_DRAFT, origin: 'agent', base_etag: ETAG_V1 },
            }),
          )
        }
        // Re-fetch after 404 shows the theme still exists without a draft
        return jsonResponse(
          makeThemeDetail({
            etag: ETAG_V1,
            has_draft: false,
            draft: null,
          }),
        )
      }
      if (url.endsWith('/v1/themes/thm_1234567890abcdef/draft/publish') && method === 'POST') {
        return jsonResponse({ detail: { code: 'theme_not_found', message: 'No draft' } }, 404)
      }
      throw new Error(`Unexpected request: ${method} ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({
            action: 'updated',
            has_draft: true,
            draft_origin: 'agent',
            etag: ETAG_DRAFT,
            base_etag: ETAG_V1,
          })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(getCount).toBeGreaterThanOrEqual(1)
    })

    await user.click(screen.getByTestId('theme-proposal-apply-btn'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-changed')).toBeInTheDocument()
    })
    expect(screen.queryByTestId('theme-proposal-deleted')).not.toBeInTheDocument()
    expect(screen.getByTestId('theme-proposal-edit-btn')).toBeEnabled()
  })

  it('Finding 3: unmounting while Preview request is in flight never leaves an orphaned preview active', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    let resolveDraft!: (res: Response) => void
    const draftPromise = new Promise<Response>((resolve) => {
      resolveDraft = resolve
    })

    const fetchMock = vi.fn<typeof fetch>().mockImplementation((input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_1234567890abcdef/draft')) {
        return draftPromise
      }
      if (url.endsWith('/v1/themes/thm_1234567890abcdef')) {
        return Promise.resolve(
          jsonResponse(
            makeThemeDetail({
              has_draft: true,
              draft: { etag: ETAG_DRAFT, origin: 'agent', base_etag: ETAG_V1 },
            }),
          ),
        )
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    const { unmount } = render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({ action: 'updated', has_draft: true, etag: ETAG_DRAFT })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await user.click(screen.getByTestId('theme-proposal-preview-btn'))
    unmount()

    resolveDraft(jsonResponse(makeDraftResponse()))
    await new Promise((r) => setTimeout(r, 20))

    expect(runtimeStore.getSnapshot().previewActive).toBe(false)
  })

  it('Minor (preview ownership): closing or unmounting card A never clears card B or editor preview', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const docB: ThemeDocument = { ...SAMPLE_DOC, name: 'Theme B' }

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_aaaaaaaaaaaaaaaa')) {
        return jsonResponse(makeThemeDetail({ id: 'thm_aaaaaaaaaaaaaaaa', ref: 'custom:thm_aaaaaaaaaaaaaaaa', theme: SAMPLE_DOC }))
      }
      if (url.endsWith('/v1/themes/thm_bbbbbbbbbbbbbbbb')) {
        return jsonResponse(makeThemeDetail({ id: 'thm_bbbbbbbbbbbbbbbb', ref: 'custom:thm_bbbbbbbbbbbbbbbb', theme: docB }))
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    const viewA = render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({ theme_id: 'thm_aaaaaaaaaaaaaaaa', ref: 'custom:thm_aaaaaaaaaaaaaaaa', name: 'Theme A' })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )
    const viewB = render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({ theme_id: 'thm_bbbbbbbbbbbbbbbb', ref: 'custom:thm_bbbbbbbbbbbbbbbb', name: 'Theme B' })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    const cardA = within(viewA.container)
    const cardB = within(viewB.container)

    // Card A starts preview
    await user.click(cardA.getByTestId('theme-proposal-preview-btn'))
    await waitFor(() => {
      expect(cardA.getByTestId('theme-proposal-preview-active')).toBeInTheDocument()
    })
    expect(runtimeStore.getSnapshot().previewActive).toBe(true)

    // Card B takes over preview -> Card A stops showing previewing
    await user.click(cardB.getByTestId('theme-proposal-preview-btn'))
    await waitFor(() => {
      expect(cardB.getByTestId('theme-proposal-preview-active')).toBeInTheDocument()
    })
    await waitFor(() => {
      expect(cardA.queryByTestId('theme-proposal-preview-active')).not.toBeInTheDocument()
    })

    // Unmounting Card A must NOT clear Card B's preview
    viewA.unmount()
    expect(runtimeStore.getSnapshot().previewActive).toBe(true)

    // Editor replaces preview directly -> Card B loses ownership and unmounting B must NOT clear editor's preview
    runtimeStore.setPreview({
      themeId: 'thm_editor_12345678',
      theme: { ...SAMPLE_DOC, name: 'Editor Theme' },
      assets: {},
    })
    await waitFor(() => {
      expect(cardB.queryByTestId('theme-proposal-preview-active')).not.toBeInTheDocument()
    })
    viewB.unmount()
    expect(runtimeStore.getSnapshot().previewActive).toBe(true)
  })

  it('Minor (mode override): applying when current mode has its own theme warns and offers second button to apply to this mode', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    runtimeStore.setScope('code')
    const activeCalls: Array<unknown> = []

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/themes/thm_1234567890abcdef') && method === 'GET') {
        return jsonResponse(makeThemeDetail())
      }
      if (url.endsWith('/v1/themes/active') && method === 'PUT') {
        const body = init?.body ? JSON.parse(String(init.body)) : undefined
        activeCalls.push(body)
        if (body?.refs?.code) {
          return jsonResponse({
            ...makeActiveResponse(),
            revision: 3,
            refs: {
              general: 'custom:thm_1234567890abcdef',
              chat: null,
              code: 'custom:thm_1234567890abcdef',
              pulse: null,
            },
          })
        }
        return jsonResponse({
          ...makeActiveResponse(),
          revision: 2,
          refs: {
            general: 'custom:thm_1234567890abcdef',
            chat: null,
            code: 'preset:neon',
            pulse: null,
          },
        })
      }
      throw new Error(`Unexpected request: ${method} ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal()}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await user.click(screen.getByTestId('theme-proposal-apply-btn'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-scope-override')).toBeInTheDocument()
    })
    const scopeBtn = screen.getByTestId('theme-proposal-apply-scope-btn')
    expect(scopeBtn).toHaveTextContent(/usar também neste modo/i)

    await user.click(scopeBtn)

    await waitFor(() => {
      expect(screen.queryByTestId('theme-proposal-scope-override')).not.toBeInTheDocument()
    })
    expect(activeCalls).toEqual([
      { refs: { general: 'custom:thm_1234567890abcdef' } },
      { refs: { code: 'custom:thm_1234567890abcdef' } },
    ])
  })

  it('Round 2 Minor (2a): clicking Edit cancels an in-flight Preview request so late response never replaces editor preview', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const E1 = 'a'.repeat(64)
    const E2 = 'b'.repeat(64)

    let releaseDraft!: () => void
    const draftGate = new Promise<void>((resolve) => {
      releaseDraft = resolve
    })

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_1234567890abcdef/draft')) {
        await draftGate
        return jsonResponse(
          makeDraftResponse({
            etag: E2,
            base_etag: E1,
            origin: 'agent',
            theme: { ...SAMPLE_DOC, name: 'LATE CARD DRAFT' },
          }),
        )
      }
      if (url.endsWith('/v1/themes/thm_1234567890abcdef')) {
        return jsonResponse(
          makeThemeDetail({
            etag: E1,
            has_draft: true,
            draft: { etag: E2, origin: 'agent', base_etag: E1 },
          }),
        )
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })
    const editorPreview = {
      themeId: 'thm_1234567890abcdef',
      theme: { ...SAMPLE_DOC, name: 'EDITOR PREVIEW' },
      assets: {},
    }

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({
            action: 'updated',
            etag: E2,
            base_etag: E1,
            has_draft: true,
            draft_origin: 'agent',
          })}
          client={client}
          runtimeStore={runtimeStore}
          onOpenEditor={() => {
            openThemeEditor('thm_1234567890abcdef')
            runtimeStore.setPreview(editorPreview)
          }}
        />
      </I18nProvider>,
    )

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))

    // Start preview (in flight), then immediately click Edit
    await user.click(screen.getByTestId('theme-proposal-preview-btn'))
    await user.click(screen.getByTestId('theme-proposal-edit-btn'))

    expect(runtimeStore.getPreview()).toBe(editorPreview)

    // Release delayed draft fetch; editor preview must NOT be overwritten
    releaseDraft()
    await new Promise((r) => setTimeout(r, 40))

    expect(runtimeStore.getPreview()).toBe(editorPreview)
    expect(screen.getByTestId('theme-proposal-preview-btn')).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByTestId('theme-proposal-preview-btn')).not.toBeDisabled()
  })

  it('Round 2 Minor (2b): clicking Apply cancels an in-flight Preview request so preview never turns on after apply', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const E1 = 'a'.repeat(64)

    let releasePreviewGet!: () => void
    const previewGate = new Promise<void>((resolve) => {
      releasePreviewGet = resolve
    })
    let getCount = 0

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (method === 'PUT' && url.endsWith('/v1/themes/active')) {
        return jsonResponse({
          revision: 2,
          use_theme_layout: true,
          refs: { general: 'custom:thm_1234567890abcdef', chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        })
      }
      if (method === 'GET' && url.endsWith('/v1/themes/thm_1234567890abcdef')) {
        getCount += 1
        if (getCount === 2) {
          // Preview fetch stays pending while Apply runs
          await previewGate
        }
        return jsonResponse(makeThemeDetail({ etag: E1 }))
      }
      throw new Error(`Unexpected request: ${method} ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({ etag: E1, has_draft: false })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await waitFor(() => expect(getCount).toBe(1))

    // Click Preview (pending getCount=2), then click Apply (getCount=3 + PUT /active)
    await user.click(screen.getByTestId('theme-proposal-preview-btn'))
    await user.click(screen.getByTestId('theme-proposal-apply-btn'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-applied')).toBeInTheDocument()
    })
    expect(runtimeStore.getSnapshot().previewActive).toBe(false)

    // Release delayed preview fetch; preview MUST stay off
    releasePreviewGet()
    await new Promise((r) => setTimeout(r, 40))

    expect(runtimeStore.getSnapshot().previewActive).toBe(false)
    expect(runtimeStore.getPreview()).toBeNull()
    expect(screen.getByTestId('theme-proposal-preview-btn')).toHaveAttribute('aria-pressed', 'false')
  })

  it('Round 2 Minor (3): created card previews published theme (never calls /draft) even when a later draft exists', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const E1 = 'a'.repeat(64)
    const E2 = 'b'.repeat(64)
    let draftFetchCalled = false

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_1234567890abcdef/draft')) {
        draftFetchCalled = true
        return jsonResponse(
          makeDraftResponse({
            etag: E2,
            base_etag: E1,
            origin: 'agent',
            theme: { ...SAMPLE_DOC, name: 'LATER DRAFT' },
          }),
        )
      }
      if (url.endsWith('/v1/themes/thm_1234567890abcdef')) {
        return jsonResponse(
          makeThemeDetail({
            etag: E1,
            has_draft: true,
            theme: { ...SAMPLE_DOC, name: 'PUBLISHED ORIGINAL' },
            draft: { etag: E2, origin: 'agent', base_etag: E1 },
          }),
        )
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProposalCard
          proposal={makeProposal({ action: 'created', etag: E1, has_draft: false })}
          client={client}
          runtimeStore={runtimeStore}
        />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('theme-proposal-changed')).toBeInTheDocument()
    })

    await user.click(screen.getByTestId('theme-proposal-preview-btn'))

    await waitFor(() => {
      expect(runtimeStore.getPreview()?.theme.name).toBe('PUBLISHED ORIGINAL')
    })
    expect(draftFetchCalled).toBe(false)
    expect(screen.getByTestId('theme-proposal-apply-btn')).not.toBeDisabled()
  })

  it('Round 2 Minor (6): closing card preview restores open editor preview, but never resurrects a closed editor preview', async () => {
    const user = userEvent.setup()
    const runtimeStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const editorThemeId = 'thm_fedcba0987654321'
    const editorPreview = {
      themeId: editorThemeId,
      theme: { ...SAMPLE_DOC, name: 'OPEN EDITOR' },
      assets: {},
    }

    const fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_1234567890abcdef')) {
        return jsonResponse(makeThemeDetail({ theme: { ...SAMPLE_DOC, name: 'CARD A' } }))
      }
      if (url.endsWith('/v1/themes/thm_2222222222222222')) {
        return jsonResponse(
          makeThemeDetail({
            id: 'thm_2222222222222222',
            ref: 'custom:thm_2222222222222222',
            theme: { ...SAMPLE_DOC, name: 'CARD B' },
          }),
        )
      }
      throw new Error(`Unexpected request: ${url}`)
    })
    const client = new ApiClient({ maxAttempts: 1, fetchImpl: fetchMock })

    // Open editor and set its preview
    openThemeEditor(editorThemeId)
    runtimeStore.setPreview(editorPreview)

    render(
      <I18nProvider initialLocale="pt-BR">
        <div>
          <ThemeProposalCard
            proposal={makeProposal({ theme_id: 'thm_1234567890abcdef', name: 'Card A' })}
            client={client}
            runtimeStore={runtimeStore}
          />
          <ThemeProposalCard
            proposal={makeProposal({
              theme_id: 'thm_2222222222222222',
              ref: 'custom:thm_2222222222222222',
              name: 'Card B',
            })}
            client={client}
            runtimeStore={runtimeStore}
          />
        </div>
      </I18nProvider>,
    )

    const [btnA, btnB] = screen.getAllByTestId('theme-proposal-preview-btn')

    // Card A preview ON -> replaces editor preview
    await user.click(btnA)
    await waitFor(() => expect(runtimeStore.getPreview()?.theme.name).toBe('CARD A'))

    // Card A preview OFF -> open editor preview is restored!
    await user.click(btnA)
    expect(runtimeStore.getPreview()).toBe(editorPreview)
    expect(runtimeStore.getSnapshot().previewActive).toBe(true)

    // Editor -> Card A ON -> Card B ON -> Card B OFF -> open editor preview is STILL restored!
    await user.click(btnA)
    await waitFor(() => expect(runtimeStore.getPreview()?.theme.name).toBe('CARD A'))
    await user.click(btnB)
    await waitFor(() => expect(runtimeStore.getPreview()?.theme.name).toBe('CARD B'))
    await user.click(btnB)
    expect(runtimeStore.getPreview()).toBe(editorPreview)

    // Now Card A ON, then editor closes while Card A is previewing -> Card A OFF clears preview (no resurrection)
    await user.click(btnA)
    await waitFor(() => expect(runtimeStore.getPreview()?.theme.name).toBe('CARD A'))
    closeThemeEditor()
    await user.click(btnA)
    expect(runtimeStore.getPreview()).toBeNull()
    expect(runtimeStore.getSnapshot().previewActive).toBe(false)
  })
})
