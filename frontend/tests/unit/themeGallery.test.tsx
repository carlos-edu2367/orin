import type { ReactElement } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import type { ActiveThemesResponse, ThemeDetail, ThemeListResponse, ThemeSummary } from '../../src/api/themes'
import { ThemeProvider } from '../../src/app/ThemeContext'
import { I18nProvider } from '../../src/i18n'
import { GeneralHub } from '../../src/features/settings/hubs/GeneralHub'
import { closeThemeEditor } from '../../src/features/themes/editor/contract'
import { ThemeGallery } from '../../src/features/themes/gallery'
import {
  activateSafeMode,
  resetSafeModeForTests,
  resetThemeRuntimeForTests,
  themeRuntimeStore,
} from '../../src/features/themes/runtime'

const DARK_PALETTE = {
  background: '#111118',
  surface: '#1b1b26',
  text: '#f5f4fa',
  accent: '#a78bfa',
}

const LIGHT_PALETTE = {
  background: '#f8f7f4',
  surface: '#ffffff',
  text: '#16141f',
  accent: '#6d28d9',
}

function makeSummary(overrides: Partial<ThemeSummary> = {}): ThemeSummary {
  const id = overrides.id ?? 'thm_alpha'
  return {
    id,
    ref: overrides.ref ?? `custom:${id}`,
    name: overrides.name ?? 'Alpha Neon',
    author: overrides.author ?? 'Orin Lab',
    description: overrides.description ?? 'A crisp studio theme.',
    variants: overrides.variants ?? ['dark', 'light'],
    preview: overrides.preview ?? { dark: DARK_PALETTE, light: LIGHT_PALETTE },
    etag: overrides.etag ?? 'etag_alpha',
    updated_at: overrides.updated_at ?? '2026-12-22T12:00:00Z',
    has_draft: overrides.has_draft ?? false,
    css: overrides.css ?? 'none',
    ...(overrides.error ? { error: overrides.error } : {}),
  }
}

function makeDetail(summary: ThemeSummary): ThemeDetail {
  return {
    ...summary,
    theme: {
      schemaVersion: 1,
      name: summary.name,
      ...(summary.author ? { author: summary.author } : {}),
      ...(summary.description ? { description: summary.description } : {}),
      variants: {
        ...(summary.preview.dark ? { dark: { palette: summary.preview.dark } } : {}),
        ...(summary.preview.light ? { light: { palette: summary.preview.light } } : {}),
      },
    },
    assets: {},
    css_sha256: null,
    draft: null,
  }
}

function makeActive(overrides: Partial<ActiveThemesResponse> = {}): ActiveThemesResponse {
  return {
    revision: overrides.revision ?? 1,
    use_theme_layout: overrides.use_theme_layout ?? true,
    refs: {
      general: null,
      chat: null,
      code: null,
      pulse: null,
      ...(overrides.refs ?? {}),
    },
    themes: overrides.themes ?? {},
    missing: overrides.missing ?? [],
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function createGalleryHarness(options: {
  list?: ThemeListResponse
  active?: ActiveThemesResponse
  listError?: Response | Error
} = {}) {
  let listState: ThemeListResponse = options.list ?? {
    themes: [makeSummary()],
    presets: [],
    limits: { themes: 100 },
  }
  let activeState: ActiveThemesResponse = options.active ?? makeActive()
  let listCalls = 0
  let shouldFailList = Boolean(options.listError)

  const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
    const url = String(input)
    const method = (init?.method ?? 'GET').toUpperCase()

    if (url.endsWith('/v1/themes') && method === 'GET') {
      listCalls += 1
      if (shouldFailList) {
        if (options.listError instanceof Error) {
          throw options.listError
        }
        return options.listError ?? jsonResponse({ error: { code: 'theme_storage_error', message: 'Failed' } }, 500)
      }
      return jsonResponse(listState)
    }

    if (url.endsWith('/v1/themes/active') && method === 'GET') {
      return jsonResponse(activeState)
    }

    if (url.endsWith('/v1/themes/active') && method === 'PUT') {
      const body = JSON.parse(String(init?.body ?? '{}')) as {
        refs?: Partial<ActiveThemesResponse['refs']>
        use_theme_layout?: boolean
      }
      activeState = {
        ...activeState,
        revision: activeState.revision + 1,
        use_theme_layout:
          typeof body.use_theme_layout === 'boolean' ? body.use_theme_layout : activeState.use_theme_layout,
        refs: {
          ...activeState.refs,
          ...(body.refs ?? {}),
        },
      }
      return jsonResponse(activeState)
    }

    if (url.includes('/v1/runtime/settings')) {
      return jsonResponse({ max_iterations: 24, subagent_max_iterations: 48 })
    }
    if (url.includes('/v1/installation')) {
      return jsonResponse({
        installation_kind: 'development',
        current_version: '1.5.7',
        installed_versions: [],
        latest_release: null,
        latest_release_error: null,
        update_available: false,
        checked_at: '2026-12-22T12:00:00Z',
      })
    }
    return jsonResponse({})
  })

  const client = new ApiClient({
    fetchImpl,
    csrfToken: 'test-csrf',
    maxAttempts: 1,
  })

  return {
    client,
    fetchImpl,
    getListCalls: () => listCalls,
    setListState: (next: ThemeListResponse) => {
      listState = next
    },
    setFailList: (value: boolean) => {
      shouldFailList = value
    },
    getActiveState: () => activeState,
  }
}

function renderWithProviders(ui: ReactElement, locale: 'en' | 'pt-BR' = 'pt-BR') {
  return render(
    <MemoryRouter>
      <I18nProvider initialLocale={locale}>
        <ThemeProvider>{ui}</ThemeProvider>
      </I18nProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  window.localStorage.clear()
  resetSafeModeForTests()
  resetThemeRuntimeForTests()
  closeThemeEditor()
})

afterEach(() => {
  vi.restoreAllMocks()
  resetSafeModeForTests()
  resetThemeRuntimeForTests()
  closeThemeEditor()
})

describe('ThemeGallery rendering, groups, states, and sync (Pacote 3B)', () => {
  it('preserves all built-in modes and accents in GeneralHub and hides examples when presets are empty', async () => {
    const harness = createGalleryHarness({
      list: { themes: [makeSummary()], presets: [], limits: { themes: 100 } },
    })

    renderWithProviders(<GeneralHub client={harness.client} />)

    for (const mode of ['dark', 'carbon', 'midnight', 'forest', 'light', 'system']) {
      expect(screen.getByTestId(`theme-mode-${mode}`)).toBeInTheDocument()
    }
    for (const accent of ['violet', 'sapphire', 'emerald', 'amber', 'rose', 'mono']) {
      expect(screen.getByTestId(`theme-accent-${accent}`)).toBeInTheDocument()
    }

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_alpha')).toBeInTheDocument()
    })

    expect(screen.queryByTestId('theme-gallery-group-presets')).not.toBeInTheDocument()
    expect(screen.getByTestId('theme-gallery-group-mine')).toBeInTheDocument()
  })

  it('shows examples group when presets exist and displays badges, author, and dual/single thumbnails', async () => {
    const dualTheme = makeSummary({
      id: 'thm_dual',
      name: 'Dual Studio',
      author: 'Ana',
      variants: ['dark', 'light'],
      preview: { dark: DARK_PALETTE, light: LIGHT_PALETTE },
      has_draft: true,
      css: 'pending',
    })
    const singleNoAuthor = makeSummary({
      id: 'thm_single',
      name: 'Dark Only',
      author: '',
      variants: ['dark'],
      preview: { dark: DARK_PALETTE },
      has_draft: false,
      css: 'none',
    })
    const preset = makeSummary({
      id: 'cyberpunk',
      ref: 'preset:cyberpunk',
      name: 'Cyberpunk Neon',
      author: 'Orin',
      variants: ['dark'],
      preview: { dark: DARK_PALETTE },
    })

    const active = makeActive({
      revision: 2,
      refs: { general: 'custom:thm_dual', chat: 'custom:thm_dual', code: null, pulse: null },
      themes: { 'custom:thm_dual': makeDetail(dualTheme) },
    })
    themeRuntimeStore.syncFromServer(active)

    const harness = createGalleryHarness({
      list: { themes: [dualTheme, singleNoAuthor], presets: [preset], limits: { themes: 100 } },
      active,
    })

    renderWithProviders(<ThemeGallery client={harness.client} fetchImpl={harness.fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-gallery-group-presets')).toBeInTheDocument()
    })

    const dualCard = screen.getByTestId('theme-card-thm_dual')
    expect(within(dualCard).getByText('Dual Studio')).toBeInTheDocument()
    expect(within(dualCard).getByText(/Ana/)).toBeInTheDocument()
    expect(within(dualCard).getByTestId('theme-thumb-dual')).toBeInTheDocument()
    expect(within(dualCard).getByTestId('theme-badge-in-use')).toHaveTextContent(/Geral/i)
    expect(within(dualCard).getByTestId('theme-badge-in-use')).toHaveTextContent(/Chat/i)
    expect(within(dualCard).getByTestId('theme-badge-css-pending')).toBeInTheDocument()
    expect(within(dualCard).getByTestId('theme-badge-draft')).toBeInTheDocument()

    const singleCard = screen.getByTestId('theme-card-thm_single')
    expect(within(singleCard).getByTestId('theme-thumb-single')).toBeInTheDocument()
    expect(within(singleCard).queryByTestId('theme-card-author')).not.toBeInTheDocument()
    expect(within(singleCard).queryByTestId('theme-badge-css-pending')).not.toBeInTheDocument()
    expect(within(singleCard).queryByTestId('theme-badge-draft')).not.toBeInTheDocument()
  })

  it('renders third-party theme metadata strictly as plain text without HTML or Markdown interpretation', async () => {
    const hostileName = '<img src="x" onerror="window.__xss=1" /> **Bold** ' + 'A'.repeat(55)
    const hostileAuthor = '<script>alert(1)</script> [link](https://evil.test)'
    const hostileDesc = '<b>Injected</b> _italic_ description'

    const hostile = makeSummary({
      id: 'thm_hostile',
      name: hostileName,
      author: hostileAuthor,
      description: hostileDesc,
    })

    const harness = createGalleryHarness({
      list: { themes: [hostile], presets: [], limits: { themes: 100 } },
    })

    const { container } = renderWithProviders(
      <ThemeGallery client={harness.client} fetchImpl={harness.fetchImpl} />,
    )

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_hostile')).toBeInTheDocument()
    })

    const card = screen.getByTestId('theme-card-thm_hostile')
    expect(card.textContent).toContain('<img src="x"')
    expect(card.textContent).toContain('**Bold**')
    expect(card.textContent).toContain('<script>alert(1)</script>')
    expect(card.textContent).toContain('<b>Injected</b>')
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('script')).toBeNull()
    expect(card.querySelector('a')).toBeNull()
    expect(card.querySelector('b')).toBeNull()
  })

  it('handles theme_locked with retry and theme_corrupted with delete-only', async () => {
    const locked = makeSummary({
      id: 'thm_locked',
      name: 'Locked Theme',
      preview: {},
      error: { code: 'theme_locked', message: 'Busy' },
    })
    const corrupted = makeSummary({
      id: 'thm_corrupted',
      name: 'Broken Theme',
      preview: {},
      error: { code: 'theme_corrupted', message: 'Bad JSON' },
    })

    const harness = createGalleryHarness({
      list: { themes: [locked, corrupted], presets: [], limits: { themes: 100 } },
    })

    const user = userEvent.setup()
    renderWithProviders(<ThemeGallery client={harness.client} fetchImpl={harness.fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_locked')).toBeInTheDocument()
    })

    const lockedCard = screen.getByTestId('theme-card-thm_locked')
    expect(within(lockedCard).getByTestId('theme-card-locked-retry')).toBeInTheDocument()
    expect(within(lockedCard).queryByTestId('theme-card-apply')).not.toBeInTheDocument()

    const callsBefore = harness.getListCalls()
    await user.click(within(lockedCard).getByTestId('theme-card-locked-retry'))
    await waitFor(() => {
      expect(harness.getListCalls()).toBeGreaterThan(callsBefore)
    })

    const corruptedCard = screen.getByTestId('theme-card-thm_corrupted')
    expect(within(corruptedCard).getByTestId('theme-card-corrupted-delete')).toBeInTheDocument()
    expect(within(corruptedCard).queryByTestId('theme-card-apply')).not.toBeInTheDocument()
    expect(within(corruptedCard).queryByTestId('theme-card-edit')).not.toBeInTheDocument()
    expect(within(corruptedCard).queryByTestId('theme-card-more')).not.toBeInTheDocument()
  })

  it('shows network error state with retry button and recovers on retry', async () => {
    const harness = createGalleryHarness({
      listError: new TypeError('Failed to fetch'),
    })
    const user = userEvent.setup()
    renderWithProviders(<ThemeGallery client={harness.client} fetchImpl={harness.fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-gallery-error')).toBeInTheDocument()
    })

    harness.setFailList(false)
    await user.click(screen.getByTestId('theme-gallery-retry'))

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_alpha')).toBeInTheDocument()
    })
  })

  it('warns when safe mode is active and does not pretend a theme was applied', async () => {
    activateSafeMode(window)
    const harness = createGalleryHarness()
    renderWithProviders(<ThemeGallery client={harness.client} fetchImpl={harness.fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_alpha')).toBeInTheDocument()
    })

    expect(screen.getByTestId('theme-gallery-safe-mode-notice')).toBeInTheDocument()
    const applyBtn = within(screen.getByTestId('theme-card-thm_alpha')).getByTestId('theme-card-apply')
    expect(applyBtn).toBeDisabled()
  })

  it('reloads themes automatically when themeRuntimeStore revision changes from another window', async () => {
    const harness = createGalleryHarness({
      list: { themes: [makeSummary({ id: 'thm_1', name: 'First' })], presets: [], limits: { themes: 100 } },
      active: makeActive({ revision: 1 }),
    })
    themeRuntimeStore.syncFromServer(makeActive({ revision: 1 }))

    renderWithProviders(<ThemeGallery client={harness.client} fetchImpl={harness.fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_1')).toBeInTheDocument()
    })

    harness.setListState({
      themes: [
        makeSummary({ id: 'thm_1', name: 'First' }),
        makeSummary({ id: 'thm_from_other_window', name: 'Synced From Window 2' }),
      ],
      presets: [],
      limits: { themes: 100 },
    })

    fireEvent(window, new Event('focus'))
    themeRuntimeStore.syncFromServer(makeActive({ revision: 2 }))

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_from_other_window')).toBeInTheDocument()
    })
  })
})
