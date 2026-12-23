import type { ReactElement } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../src/api/client'
import type { ActiveThemesResponse, ThemeDetail, ThemeDraft } from '../../src/api/themes'
import { ThemeProvider } from '../../src/app/ThemeContext'
import { I18nProvider } from '../../src/i18n'
import {
  ThemeEditorHost,
  ThemeEditorPanel,
  closeThemeEditor,
  openThemeEditor,
} from '../../src/features/themes/editor'
import type { ThemeDocument } from '../../src/features/themes/engine/types'
import {
  resetThemeRuntimeForTests,
  themeRuntimeStore,
} from '../../src/features/themes/runtime/store'

function makeThemeDoc(overrides: Partial<ThemeDocument> = {}): ThemeDocument {
  return {
    schemaVersion: 1,
    name: 'Tema de Teste',
    author: 'Carlos',
    description: '',
    variants: {
      dark: {
        palette: {
          background: '#111119',
          surface: '#1d1c29',
          text: '#f4f3fa',
          accent: '#a78bfa',
        },
      },
    },
    ...overrides,
  }
}

function makeDetail(doc: ThemeDocument = makeThemeDoc(), overrides: Partial<ThemeDetail> = {}): ThemeDetail {
  return {
    id: 'thm_edit',
    ref: 'custom:thm_edit',
    name: doc.name,
    author: doc.author ?? '',
    description: doc.description ?? '',
    variants: Object.keys(doc.variants) as Array<'dark' | 'light'>,
    preview: {
      ...(doc.variants.dark ? { dark: doc.variants.dark.palette } : {}),
      ...(doc.variants.light ? { light: doc.variants.light.palette } : {}),
    },
    etag: 'a'.repeat(64),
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

function createEditorMockClient(initialDoc: ThemeDocument = makeThemeDoc()) {
  let detail = makeDetail(initialDoc)
  let draft: ThemeDraft | null = null
  let revision = 1
  const active: ActiveThemesResponse = {
    revision: 1,
    use_theme_layout: true,
    refs: { general: null, chat: null, code: null, pulse: null },
    themes: {},
    missing: [],
  }

  const client: ApiClient = {
    baseUrl: '',
    resolveUrl: (p: string) => p,
    socketCsrfToken: () => undefined,
    request: async <T,>(opts: {
      path: string
      method?: string
      body?: unknown
      parse?: (value: unknown) => T
    }): Promise<T> => {
      const method = (opts.method ?? 'GET').toUpperCase()
      let raw: unknown
      if (method === 'GET' && opts.path === '/v1/themes/thm_edit') {
        raw = {
          ...detail,
          has_draft: draft !== null,
          draft: draft ? { etag: draft.etag, origin: draft.origin, base_etag: draft.base_etag } : null,
        }
      } else if (method === 'GET' && opts.path === '/v1/themes/thm_edit/draft') {
        if (!draft) throw new Error('No draft')
        raw = draft
      } else if (method === 'PUT' && opts.path === '/v1/themes/thm_edit/draft') {
        const body = opts.body as { theme: ThemeDocument; css?: string }
        draft = {
          theme: body.theme,
          css: body.css ?? '',
          etag: 'b'.repeat(64),
          origin: 'user',
          base_etag: detail.etag,
          assets: detail.assets,
        }
        raw = draft
      } else if (method === 'POST' && opts.path === '/v1/themes/thm_edit/draft/publish') {
        if (draft) {
          detail = makeDetail(draft.theme, { etag: 'c'.repeat(64) })
          draft = null
        }
        raw = detail
      } else if (method === 'DELETE' && opts.path === '/v1/themes/thm_edit/draft') {
        draft = null
        raw = undefined
      } else if (method === 'GET' && opts.path === '/v1/themes/active') {
        raw = active
      } else if (method === 'PUT' && opts.path === '/v1/themes/active') {
        const body = opts.body as { refs?: Partial<ActiveThemesResponse['refs']> }
        revision += 1
        active.revision = revision
        if (body.refs) {
          active.refs = { ...active.refs, ...body.refs }
          if (body.refs.general === detail.ref) {
            active.themes[detail.ref] = detail
          }
        }
        raw = { ...active, refs: { ...active.refs }, themes: { ...active.themes } }
      } else {
        throw new Error(`Unexpected request: ${method} ${opts.path}`)
      }
      return opts.parse ? opts.parse(raw) : (raw as T)
    },
  } as unknown as ApiClient

  return {
    client,
    getDetail: () => detail,
    getDraft: () => draft,
  }
}

function renderWithProviders(ui: ReactElement, initialEntries: string[] = ['/settings/general']) {
  return render(
    <I18nProvider initialLocale="pt-BR">
      <ThemeProvider>
        <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>
      </ThemeProvider>
    </I18nProvider>,
  )
}

describe('ThemeEditorPanel & ThemeEditorHost', () => {
  beforeEach(() => {
    resetThemeRuntimeForTests()
    closeThemeEditor()
  })

  afterEach(() => {
    closeThemeEditor()
    resetThemeRuntimeForTests()
    document.documentElement.removeAttribute('data-theme-editor-open')
  })

  it('clears live preview on unmount so exiting safe mode later never brings the preview back (Wave 3 follow-up)', async () => {
    const { client } = createEditorMockClient()

    const { unmount } = renderWithProviders(
      <ThemeEditorPanel client={client} themeId="thm_edit" target={{ tab: 'colors' }} debounceMs={20} />,
    )

    await waitFor(() => {
      expect(themeRuntimeStore.getSnapshot().previewActive).toBe(true)
    })

    // Enter safe mode while editor is open, then unmount editor
    themeRuntimeStore.setSafeModeOverride(true)
    unmount()

    // Exit safe mode after unmount -> preview MUST stay cleared
    themeRuntimeStore.setSafeModeOverride(false)
    expect(themeRuntimeStore.getSnapshot().previewActive).toBe(false)
    const display = themeRuntimeStore.resolveForDisplay(
      { mode: 'dark', accent: 'violet', glassIntensity: 'standard' },
      true,
      '/',
    )
    expect(display.kind).toBe('builtin')
  })

  it('supports keyboard tab switching, parts property filtering (app has no frame/radius), contrast fix, CSS pending notice, and Ctrl+Z without stealing input undo', async () => {
    const lowContrastDoc = makeThemeDoc({
      variants: {
        dark: {
          palette: {
            background: '#222222',
            surface: '#2a2a2a',
            text: '#444444', // fails 4.5:1 contrast intentionally
            accent: '#a78bfa',
          },
        },
      },
    })
    const { client } = createEditorMockClient(lowContrastDoc)

    renderWithProviders(
      <ThemeEditorPanel client={client} themeId="thm_edit" target={{ tab: 'colors' }} debounceMs={2000} />,
    )

    await screen.findByTestId('theme-editor-colors-tab')

    // Contrast panel flags failing pairs and fixes them in one click
    expect(screen.getByTestId('theme-editor-contrast-fix-all')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('theme-editor-contrast-fix-all'))
    await waitFor(() => {
      expect(screen.queryByTestId('theme-editor-contrast-fix-all')).not.toBeInTheDocument()
    })

    // Keyboard arrow navigation across tabs
    const colorsTab = screen.getByTestId('theme-editor-tab-colors')
    colorsTab.focus()
    fireEvent.keyDown(colorsTab, { key: 'ArrowRight' })
    expect(screen.getByTestId('theme-editor-parts-tab')).toBeInTheDocument()

    // Parts tab shows only schema-allowed controls: `app` has no radius/border/shadow/frame
    fireEvent.change(screen.getByTestId('theme-editor-part-select'), { target: { value: 'app' } })
    expect(screen.queryByTestId('theme-editor-part-radius-control')).not.toBeInTheDocument()
    expect(screen.queryByTestId('theme-editor-part-frame-control')).not.toBeInTheDocument()

    // `field` has radius & border, but NO frame
    fireEvent.change(screen.getByTestId('theme-editor-part-select'), { target: { value: 'field' } })
    expect(screen.getByTestId('theme-editor-part-radius-control')).toBeInTheDocument()
    expect(screen.queryByTestId('theme-editor-part-frame-control')).not.toBeInTheDocument()

    // `button` has frame and states
    fireEvent.change(screen.getByTestId('theme-editor-part-select'), { target: { value: 'button' } })
    expect(screen.getByTestId('theme-editor-part-frame-control')).toBeInTheDocument()
    expect(screen.getByTestId('theme-editor-part-states-control')).toBeInTheDocument()

    // CSS tab shows pending approval notice and updates draft CSS
    fireEvent.click(screen.getByTestId('theme-editor-tab-css'))
    const cssArea = screen.getByTestId('theme-editor-css-textarea')
    expect(screen.getByTestId('theme-editor-css-pending-notice')).toBeInTheDocument()
    fireEvent.change(cssArea, { target: { value: '.demo { opacity: 0.9; }' } })
    expect(cssArea).toHaveValue('.demo { opacity: 0.9; }')

    // Ctrl+Z inside textarea must NOT trigger store.undo()
    fireEvent.keyDown(cssArea, { key: 'z', ctrlKey: true })
    expect(cssArea).toHaveValue('.demo { opacity: 0.9; }')

    // Ctrl+Z outside inputs triggers store.undo()
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true })
    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-css-textarea')).toHaveValue('')
    })

    // Ctrl+Shift+Z triggers store.redo()
    fireEvent.keyDown(window, { key: 'z', ctrlKey: true, shiftKey: true })
    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-css-textarea')).toHaveValue('.demo { opacity: 0.9; }')
    })

    // Variants: add light variant, then remove it, never removing the last variant
    fireEvent.click(screen.getByTestId('theme-editor-tab-colors'))
    expect(screen.queryByTestId('theme-editor-remove-variant')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('theme-editor-add-light'))
    expect(screen.getByTestId('theme-editor-remove-variant')).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('theme-editor-remove-variant'))
    expect(screen.queryByTestId('theme-editor-remove-variant')).not.toBeInTheDocument()
  })

  it('prevents rendering on /login and /orin-pc/screen via ThemeEditorHost, and warns on beforeunload when dirty', async () => {
    const { client } = createEditorMockClient()
    openThemeEditor('thm_edit')

    const { unmount } = renderWithProviders(<ThemeEditorHost client={client} />, ['/orin-pc/screen'])
    expect(screen.queryByTestId('theme-editor-panel')).not.toBeInTheDocument()
    unmount()

    openThemeEditor('thm_edit')
    renderWithProviders(<ThemeEditorHost client={client} />, ['/settings/general'])
    await screen.findByTestId('theme-editor-colors-tab')

    // Edit name to mark dirty and trigger beforeunload listener
    fireEvent.click(screen.getByTestId('theme-editor-rename-btn'))
    fireEvent.change(screen.getByTestId('theme-editor-rename-input'), { target: { value: 'Novo Nome' } })
    fireEvent.click(screen.getByTestId('theme-editor-rename-confirm'))

    const unloadEvent = new Event('beforeunload', { cancelable: true })
    const preventSpy = vi.spyOn(unloadEvent, 'preventDefault')
    window.dispatchEvent(unloadEvent)
    expect(preventSpy).toHaveBeenCalled()

    // Apply button applies the theme and transitions to applied badge
    fireEvent.click(screen.getByTestId('theme-editor-apply'))
    await waitFor(() => {
      expect(screen.getByTestId('theme-editor-applied-badge')).toBeInTheDocument()
    })
  })
})
