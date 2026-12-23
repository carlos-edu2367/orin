import crypto from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import type { ThemeDetail } from '../../src/api/themes'
import { ThemeProvider } from '../../src/app/ThemeContext'
import { populateCssPreviewDocument } from '../../src/features/themes/css'
import type { ThemeDraftSnapshot, ThemeDraftStore } from '../../src/features/themes/editor/contract'
import { ThemeCssTab } from '../../src/features/themes/editor/ThemeCssTab'
import { ThemeEditorPanel } from '../../src/features/themes/editor/ThemeEditorPanel'
import { setCustomThemeState, resetCustomThemeState } from '../../src/features/themes/customThemeStore'
import { I18nProvider } from '../../src/i18n'

const EDITED_CSS = 'orin-button { border-radius: 10px; }'
const EDITED_CSS_2 = 'orin-button { border-radius: 16px; }'
const IMPORTED_PENDING_CSS =
  'orin-composer { background: #ff0000; color: #ff0000; }\n' +
  '/* filler */\n'.repeat(60) +
  'orin-app { background: #ff0000; color: #ff0000; }'
const SHA_1 = crypto.createHash('sha256').update('orin-button { border-radius: 14px; }', 'utf-8').digest('hex')

function makeDetail(overrides: Partial<ThemeDetail> = {}): ThemeDetail {
  return {
    id: 'thm_css',
    ref: 'custom:thm_css',
    name: 'Tema Teste',
    author: 'Tester',
    description: '',
    variants: ['dark'],
    preview: {},
    etag: 'etag_1',
    updated_at: '2026-12-23T12:00:00Z',
    has_draft: false,
    css: 'none',
    theme: {
      schemaVersion: 1,
      name: 'Tema Teste',
      variants: {
        dark: {
          palette: {
            background: '#101014',
            surface: '#16161d',
            text: '#f4f3f8',
            accent: '#b4a4ef',
          },
        },
      },
    },
    assets: {},
    css_sha256: null,
    draft: null,
    ...overrides,
  }
}

function makeFakeStore(initialCss = '', dirty = false): {
  store: ThemeDraftStore
  snapshot: ThemeDraftSnapshot
  updateCss: ReturnType<typeof vi.fn>
} {
  const updateCss = vi.fn()
  const snapshot: ThemeDraftSnapshot = {
    themeId: 'thm_css',
    status: 'ready',
    theme: makeDetail().theme,
    css: initialCss,
    assets: {},
    dirty,
    canUndo: false,
    canRedo: false,
    errorCode: null,
  }
  const store: ThemeDraftStore = {
    subscribe: () => () => {},
    getSnapshot: () => snapshot,
    update: vi.fn(),
    updateCss,
    undo: vi.fn(),
    redo: vi.fn(),
    uploadAsset: vi.fn(),
    flush: vi.fn(async () => {}),
    publish: vi.fn(async () => {}),
    discard: vi.fn(async () => {}),
    dispose: vi.fn(),
  }
  return { store, snapshot, updateCss }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

beforeEach(() => {
  resetCustomThemeState()
})

afterEach(() => {
  resetCustomThemeState()
})

describe('ThemeCssTab and isolated preview iframe', () => {
  it('auto-checks edited CSS after short debounce, shows affected parts, removed items, and sandboxed iframe without allow-scripts', async () => {
    const checkCalls: unknown[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_css')) {
        return jsonResponse(makeDetail())
      }
      if (url.endsWith('/v1/themes/thm_css/css/check')) {
        checkCalls.push(JSON.parse(String(init?.body)))
        return jsonResponse({
          ok: true,
          css_sha256: SHA_1,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 14px; }',
          affected_parts: ['button'],
          removed: [
            {
              line: 2,
              snippet: 'position: fixed',
              reason: "Propriedade 'position' não está na lista permitida",
              code: 'disallowed_property',
            },
          ],
          referenced_assets: [],
          totals: {
            rules_in: 1,
            rules_out: 1,
            declarations_in: 2,
            declarations_out: 1,
            removed: 1,
            keyframes_in: 0,
            keyframes_out: 0,
          },
          warnings: [],
          problems: [],
        })
      }
      throw new Error(`Unexpected fetch ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    const cssText = 'orin-button { border-radius: 14px; position: fixed; }'
    const { store, snapshot } = makeFakeStore(cssText, true)

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeCssTab store={store} snapshot={snapshot} client={client} checkDebounceMs={10} />
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(checkCalls).toHaveLength(1)
    })
    expect(checkCalls[0]).toEqual({ css: cssText })

    expect(screen.getByTestId('theme-editor-css-affected-parts')).toHaveTextContent('Botão')
    expect(screen.getByTestId('theme-editor-css-removed-item')).toHaveTextContent('Linha 2')
    expect(screen.getByTestId('theme-editor-css-removed-item')).toHaveTextContent('position: fixed')

    const iframe = screen.getByTestId('theme-editor-css-preview') as HTMLIFrameElement
    expect(iframe.tagName).toBe('IFRAME')
    expect(iframe.getAttribute('sandbox')).toBe('allow-same-origin')
    expect(iframe.getAttribute('sandbox')).not.toContain('allow-scripts')
    // srcDoc must be a static shell with zero untrusted CSS interpolated into HTML
    expect(iframe.getAttribute('srcdoc')).not.toContain('border-radius: 14px')
  })

  it('populates iframe document strictly via DOM APIs so </style><script> cannot inject HTML or scripts', () => {
    const doc = document.implementation.createHTMLDocument('preview')
    const hostileFiltered = '/* </style><script>window.__pwned=1</script> */ .button { border-radius: 8px; }'
    populateCssPreviewDocument(doc, {
      filteredCss: hostileFiltered,
      variant: 'dark',
      accent: 'violet',
      labels: {
        buttonNormal: 'Botão',
        buttonPrimary: 'Principal',
        buttonDanger: 'Perigo',
        buttonDisabled: 'Desabilitado',
        cardTitle: 'Cartão',
        cardBody: 'Corpo',
        bubbleUser: 'Usuário',
        bubbleAssistant: 'Assistente',
        composerPlaceholder: 'Mensagem',
        toolCardTitle: 'Ferramenta',
        chipLabel: 'Etiqueta',
        protectedTitle: 'Protegido',
        protectedBody: 'Intacto',
      },
    })

    expect(doc.querySelectorAll('script')).toHaveLength(0)
    const filteredStyle = doc.head.querySelector('style[data-orin-preview-filtered]')
    expect(filteredStyle?.textContent).toBe(hostileFiltered)
    expect(doc.body.querySelector('[data-orin-protected]')).not.toBeNull()
  })

  it('shows pending CSS banner and opens protected ThemeCssApprovalDialog with Orin seal', async () => {
    setCustomThemeState({ active: true, variant: 'dark', accent: 'violet', glass: 'standard' })
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_css')) {
        return jsonResponse(makeDetail({ css: 'pending', css_sha256: SHA_1 }))
      }
      if (url.endsWith('/v1/themes/thm_css/css/check')) {
        return jsonResponse({
          ok: true,
          source: 'orin-button { border-radius: 14px; }',
          css_sha256: SHA_1,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 6px; }',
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
          warnings: [],
          problems: [],
        })
      }
      throw new Error(`Unexpected fetch ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    const { store, snapshot } = makeFakeStore('', false)

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeCssTab store={store} snapshot={snapshot} client={client} checkDebounceMs={10} />
      </I18nProvider>,
    )

    const reviewBtn = await screen.findByTestId('theme-editor-css-review-btn')
    fireEvent.click(reviewBtn)

    const dialog = await screen.findByTestId('theme-css-approval-dialog')
    expect(dialog.hasAttribute('data-orin-protected')).toBe(true)
    expect(screen.getByTestId('orin-protected-seal')).toBeInTheDocument()
  })
})

describe('Spec Section 9.3: Save/Apply/Save-and-Close never auto-approve CSS', () => {
  function createStatefulMockServer(opts: {
    initialCss?: string
    initialCssStatus?: 'none' | 'pending' | 'approved'
    initialDraft?: { css: string; origin: 'user' | 'agent' } | null
  }) {
    const approveCalls: unknown[] = []
    let publishedTheme = makeDetail().theme
    let currentCss = opts.initialCss ?? ''
    let currentSha = currentCss
      ? crypto.createHash('sha256').update(currentCss, 'utf-8').digest('hex')
      : null
    let cssStatus: 'none' | 'pending' | 'approved' =
      opts.initialCssStatus ?? (currentCss ? 'pending' : 'none')
    let pubEtag = 'etag_pub_1'
    let draftSeq = 1
    let pubSeq = 1
    let draft: {
      theme: ThemeDetail['theme']
      css: string
      etag: string
      origin: 'user' | 'agent'
      base_etag: string
    } | null = opts.initialDraft
      ? {
          theme: publishedTheme,
          css: opts.initialDraft.css,
          etag: 'draft_1',
          origin: opts.initialDraft.origin,
          base_etag: pubEtag,
        }
      : null

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const headers = new Headers(init?.headers)

      if (url.endsWith('/v1/themes/thm_css') && method === 'GET') {
        return jsonResponse(
          makeDetail({
            name: publishedTheme.name,
            theme: publishedTheme,
            css: cssStatus,
            css_sha256: currentSha,
            etag: pubEtag,
            has_draft: draft !== null,
            draft: draft ? { etag: draft.etag, origin: draft.origin, base_etag: draft.base_etag } : null,
          }),
        )
      }
      if (url.endsWith('/v1/themes/thm_css/css/source') && method === 'GET') {
        return jsonResponse({ css: currentCss, css_sha256: currentSha })
      }
      if (url.endsWith('/v1/themes/thm_css/draft') && method === 'GET') {
        if (!draft) {
          return jsonResponse({ error: { code: 'theme_not_found', message: 'No draft' } }, 404)
        }
        return jsonResponse({ ...draft, assets: {} })
      }
      if (url.endsWith('/v1/themes/thm_css/draft') && method === 'PUT') {
        const ifMatch = headers.get('If-Match')?.replace(/^"|"$/g, '')
        const expected = draft ? draft.etag : pubEtag
        if (ifMatch && ifMatch !== expected) {
          return jsonResponse({ error: { code: 'theme_conflict', message: 'ETag mismatch' } }, 409)
        }
        const body = JSON.parse(String(init?.body)) as {
          theme: ThemeDetail['theme']
          css?: string
          base_etag?: string
        }
        draftSeq += 1
        draft = {
          theme: body.theme,
          css: typeof body.css === 'string' ? body.css : (draft?.css ?? currentCss),
          etag: `draft_${draftSeq}`,
          origin: 'user',
          base_etag: body.base_etag ?? draft?.base_etag ?? pubEtag,
        }
        return jsonResponse({ ...draft, assets: {} })
      }
      if (url.endsWith('/v1/themes/thm_css/draft/publish') && method === 'POST') {
        if (draft) {
          const prevCss = currentCss
          publishedTheme = draft.theme
          currentCss = draft.css
          currentSha = currentCss
            ? crypto.createHash('sha256').update(currentCss, 'utf-8').digest('hex')
            : null
          if (!currentCss) {
            cssStatus = 'none'
          } else if (currentCss === prevCss && cssStatus === 'approved') {
            cssStatus = 'approved'
          } else {
            cssStatus = 'pending'
          }
          draft = null
        }
        pubSeq += 1
        pubEtag = `etag_pub_${pubSeq}`
        return jsonResponse(
          makeDetail({
            name: publishedTheme.name,
            theme: publishedTheme,
            css: cssStatus,
            css_sha256: currentSha,
            etag: pubEtag,
            has_draft: false,
            draft: null,
          }),
        )
      }
      if (url.endsWith('/v1/themes/thm_css/css/check') && method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { css?: string }
        const target = typeof body.css === 'string' ? body.css : currentCss
        const sha = target ? crypto.createHash('sha256').update(target, 'utf-8').digest('hex') : null
        return jsonResponse({
          ok: true,
          ...(typeof body.css === 'string' ? {} : { source: target }),
          css_sha256: sha,
          filtered_css: target ? 'html[data-custom-theme] .button { border-radius: 10px; }' : '',
          affected_parts: target ? ['button'] : [],
          removed: [],
          referenced_assets: [],
          totals: {
            rules_in: target ? 1 : 0,
            rules_out: target ? 1 : 0,
            declarations_in: target ? 1 : 0,
            declarations_out: target ? 1 : 0,
            removed: 0,
            keyframes_in: 0,
            keyframes_out: 0,
          },
          warnings: [],
          problems: [],
        })
      }
      if (url.endsWith('/v1/themes/thm_css/css/approve') && method === 'POST') {
        approveCalls.push(JSON.parse(String(init?.body)))
        cssStatus = 'approved'
        return jsonResponse(
          makeDetail({
            name: publishedTheme.name,
            theme: publishedTheme,
            css: 'approved',
            css_sha256: currentSha,
            etag: pubEtag,
          }),
        )
      }
      if (url.endsWith('/v1/themes/active')) {
        return jsonResponse({
          revision: pubSeq,
          use_theme_layout: true,
          refs: { general: method === 'PUT' ? 'custom:thm_css' : null, chat: null, code: null, pulse: null },
          themes:
            method === 'PUT'
              ? {
                  'custom:thm_css': makeDetail({
                    name: publishedTheme.name,
                    theme: publishedTheme,
                    css: cssStatus,
                    css_sha256: currentSha,
                    etag: pubEtag,
                  }),
                }
              : {},
          missing: [],
        })
      }
      throw new Error(`Unexpected fetch ${method} ${url}`)
    })

    return {
      fetchImpl,
      approveCalls,
      getState: () => ({ currentCss, currentSha, cssStatus, pubEtag }),
      seedExternalAgentDraft(css: string) {
        draftSeq += 1
        draft = {
          theme: publishedTheme,
          css,
          etag: `draft_agent_${draftSeq}`,
          origin: 'agent',
          base_etag: pubEtag,
        }
      },
      seedExternalPublish(css: string) {
        currentCss = css
        currentSha = crypto.createHash('sha256').update(css, 'utf-8').digest('hex')
        cssStatus = 'pending'
        draft = null
        pubSeq += 1
        pubEtag = `etag_ext_${pubSeq}`
      },
    }
  }

  it('opens approval dialog on Save for newly written CSS without auto-approving, does not reopen for same dismissed hash, and reopens when CSS changes', async () => {
    const server = createStatefulMockServer({ initialCss: '', initialCssStatus: 'none' })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'css' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    const textarea = (await screen.findByTestId('theme-editor-css-textarea')) as HTMLTextAreaElement
    fireEvent.change(textarea, { target: { value: EDITED_CSS } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    // Even when written from scratch in this session, Save NEVER calls /css/approve and opens the dialog
    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)
    expect(server.getState().cssStatus).toBe('pending')

    // User closes dialog without approving: theme stays saved with pending notice
    fireEvent.click(screen.getByTestId('theme-css-approval-cancel'))
    await waitFor(() => {
      expect(screen.queryByTestId('theme-css-approval-dialog')).not.toBeInTheDocument()
    })
    expect(screen.getByTestId('theme-editor-status').textContent).toMatch(/pendente/i)

    // Saving a non-CSS change (rename) MUST NOT reopen the dialog for the same dismissed hash
    fireEvent.click(screen.getByTestId('theme-editor-rename-btn'))
    fireEvent.change(screen.getByTestId('theme-editor-rename-input'), { target: { value: 'Tema Renomeado' } })
    fireEvent.click(screen.getByTestId('theme-editor-rename-confirm'))
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-save')).toBeDisabled()
    })
    expect(screen.queryByTestId('theme-css-approval-dialog')).not.toBeInTheDocument()
    expect(server.approveCalls).toHaveLength(0)
    // CSS tab still offers explicit review button
    expect(screen.getByTestId('theme-editor-css-review-btn')).toBeInTheDocument()

    // Editing the CSS to a new hash and saving MUST reopen the approval dialog
    fireEvent.change(textarea, { target: { value: EDITED_CSS_2 } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))
    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)

    // Going back to the CSS dismissed first asks nothing again: every dismissed hash is remembered
    fireEvent.click(screen.getByTestId('theme-css-approval-cancel'))
    fireEvent.change(textarea, { target: { value: EDITED_CSS } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))
    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-save')).toBeDisabled()
    })
    expect(screen.queryByTestId('theme-css-approval-dialog')).not.toBeInTheDocument()
  })

  it('does not open approval dialog when CSS was already approved and only non-CSS properties changed', async () => {
    const server = createStatefulMockServer({
      initialCss: EDITED_CSS,
      initialCssStatus: 'approved',
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'colors' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    await screen.findByTestId('theme-editor-rename-btn')
    fireEvent.click(screen.getByTestId('theme-editor-rename-btn'))
    fireEvent.change(screen.getByTestId('theme-editor-rename-input'), { target: { value: 'Novo Nome' } })
    fireEvent.click(screen.getByTestId('theme-editor-rename-confirm'))
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-save')).toBeDisabled()
    })
    expect(screen.queryByTestId('theme-css-approval-dialog')).not.toBeInTheDocument()
    expect(server.approveCalls).toHaveLength(0)
    expect(server.getState().cssStatus).toBe('approved')
  })

  it('"Save and close" opens approval dialog without auto-approving and keeps panel open until reviewed', async () => {
    const server = createStatefulMockServer({ initialCss: '', initialCssStatus: 'none' })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })
    const onRequestClose = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'css' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
            onRequestClose={onRequestClose}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    const textarea = (await screen.findByTestId('theme-editor-css-textarea')) as HTMLTextAreaElement
    fireEvent.change(textarea, { target: { value: EDITED_CSS } })
    fireEvent.click(screen.getByTestId('theme-editor-close'))

    const saveAndCloseBtn = await screen.findByTestId('theme-editor-close-save')
    fireEvent.click(saveAndCloseBtn)

    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)
    expect(onRequestClose).not.toHaveBeenCalled()
    expect(server.getState().cssStatus).toBe('pending')
  })

  it('Red Team Round 2 #2: Save on imported/pending CSS after typing one space NEVER calls /css/approve and opens approval dialog', async () => {
    const server = createStatefulMockServer({
      initialCss: IMPORTED_PENDING_CSS,
      initialCssStatus: 'pending',
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'css' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    const textarea = (await screen.findByTestId('theme-editor-css-textarea')) as HTMLTextAreaElement
    await waitFor(() => expect(textarea.value).toBe(IMPORTED_PENDING_CSS))

    fireEvent.change(textarea, { target: { value: ' ' + IMPORTED_PENDING_CSS } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)
  })

  it('Red Team Round 2 #2: Apply on agent draft NEVER calls /css/approve and opens approval dialog', async () => {
    const draftCss = 'orin-app { background: #ff0000; color: #ff0000; }'
    const server = createStatefulMockServer({
      initialCss: '',
      initialCssStatus: 'none',
      initialDraft: { css: draftCss, origin: 'agent' },
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'css' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    const textarea = (await screen.findByTestId('theme-editor-css-textarea')) as HTMLTextAreaElement
    await waitFor(() => expect(textarea.value).toBe(draftCss))

    fireEvent.change(textarea, { target: { value: ' ' + draftCss } })
    fireEvent.click(screen.getByTestId('theme-editor-apply'))

    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)
  })

  it('Red Team Round 3 #1 (MAJOR): "Load latest version" after external agent draft + space + Save NEVER calls /css/approve and opens dialog', async () => {
    const agentCss = 'orin-app { background: #ff0000; color: #ff0000; }'
    const server = createStatefulMockServer({ initialCss: '', initialCssStatus: 'none' })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'css' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    const textarea = (await screen.findByTestId('theme-editor-css-textarea')) as HTMLTextAreaElement
    // Outside agent seeds a draft after the editor opened
    server.seedExternalAgentDraft(agentCss)

    // Typing triggers 409 conflict banner -> click "Load latest version"
    fireEvent.change(textarea, { target: { value: 'x' } })
    const reloadBtn = await screen.findByTestId('theme-editor-conflict-reload')
    fireEvent.click(reloadBtn)
    await waitFor(() => expect(textarea.value).toBe(agentCss))

    // Type one space and click Save -> MUST NOT auto-approve
    fireEvent.change(textarea, { target: { value: ' ' + agentCss } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)
  })

  it('Red Team Round 3 #1 (MAJOR): "Load latest version" after external pending publish + space + Apply NEVER calls /css/approve and opens dialog', async () => {
    const externalCss = 'orin-button { opacity: 0.5; }'
    const server = createStatefulMockServer({ initialCss: '', initialCssStatus: 'none' })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'css' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    const textarea = (await screen.findByTestId('theme-editor-css-textarea')) as HTMLTextAreaElement
    server.seedExternalPublish(externalCss)

    fireEvent.change(textarea, { target: { value: 'x' } })
    const reloadBtn = await screen.findByTestId('theme-editor-conflict-reload')
    fireEvent.click(reloadBtn)
    await waitFor(() => expect(textarea.value).toBe(externalCss))

    fireEvent.change(textarea, { target: { value: ' ' + externalCss } })
    fireEvent.click(screen.getByTestId('theme-editor-apply'))

    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)
  })

  it('Red Team Round 3 #2 (MINOR): clear imported CSS, Save, Ctrl+Z restore, space + Save NEVER calls /css/approve and opens dialog', async () => {
    const server = createStatefulMockServer({
      initialCss: IMPORTED_PENDING_CSS,
      initialCssStatus: 'pending',
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: server.fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeProvider>
          <ThemeEditorPanel
            client={client}
            themeId="thm_css"
            target={{ tab: 'css' }}
            debounceMs={10}
            fetchImpl={server.fetchImpl}
          />
        </ThemeProvider>
      </I18nProvider>,
    )

    const textarea = (await screen.findByTestId('theme-editor-css-textarea')) as HTMLTextAreaElement
    await waitFor(() => expect(textarea.value).toBe(IMPORTED_PENDING_CSS))

    // Empty textarea and Save -> publishes css: none
    fireEvent.change(textarea, { target: { value: '' } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))
    await waitFor(() => expect(server.getState().cssStatus).toBe('none'))

    // Press Ctrl+Z outside textarea to restore imported CSS, add a space, and Save
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
    await waitFor(() => expect(textarea.value).toBe(IMPORTED_PENDING_CSS))
    fireEvent.change(textarea, { target: { value: ' ' + IMPORTED_PENDING_CSS } })
    fireEvent.click(screen.getByTestId('theme-editor-save'))

    await screen.findByTestId('theme-css-approval-dialog')
    expect(server.approveCalls).toHaveLength(0)
  })
})
