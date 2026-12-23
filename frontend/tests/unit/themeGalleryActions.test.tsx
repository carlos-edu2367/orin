import type { ReactElement } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import type { ActiveThemesResponse, ThemeDetail, ThemeListResponse, ThemeSummary } from '../../src/api/themes'
import { ThemeProvider } from '../../src/app/ThemeContext'
import { I18nProvider } from '../../src/i18n'
import { closeThemeEditor, themeEditorOpenStore } from '../../src/features/themes/editor/contract'
import { ThemeGallery } from '../../src/features/themes/gallery'
import {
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

function makeSummary(overrides: Partial<ThemeSummary> = {}): ThemeSummary {
  const id = overrides.id ?? 'thm_alpha'
  return {
    id,
    ref: overrides.ref ?? `custom:${id}`,
    name: overrides.name ?? 'Alpha Neon',
    author: overrides.author ?? 'Orin',
    description: overrides.description ?? 'Studio theme.',
    variants: overrides.variants ?? ['dark'],
    preview: overrides.preview ?? { dark: DARK_PALETTE },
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
      variants: {
        dark: { palette: summary.preview.dark ?? DARK_PALETTE },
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

function renderWithProviders(ui: ReactElement, locale: 'en' | 'pt-BR' = 'pt-BR') {
  return render(
    <I18nProvider initialLocale={locale}>
      <ThemeProvider>{ui}</ThemeProvider>
    </I18nProvider>,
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

describe('ThemeGallery actions, import errors, conflicts, and a11y (Pacote 3B)', () => {
  it('applies theme to general and per-mode scopes, inherits back, and toggles use_theme_layout via runtime store', async () => {
    const alpha = makeSummary({ id: 'thm_alpha', name: 'Alpha Neon' })
    const alphaDetail = makeDetail(alpha)
    let active = makeActive({ revision: 1 })
    const putPayloads: unknown[] = []

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/themes') && method === 'GET') {
        return jsonResponse({ themes: [alpha], presets: [], limits: { themes: 100 } })
      }
      if (url.endsWith('/v1/themes/active') && method === 'GET') {
        return jsonResponse(active)
      }
      if (url.endsWith('/v1/themes/active') && method === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as {
          refs?: Partial<ActiveThemesResponse['refs']>
          use_theme_layout?: boolean
        }
        putPayloads.push(body)
        const nextRefs = { ...active.refs, ...(body.refs ?? {}) }
        active = {
          ...active,
          revision: active.revision + 1,
          use_theme_layout:
            typeof body.use_theme_layout === 'boolean' ? body.use_theme_layout : active.use_theme_layout,
          refs: nextRefs,
          themes: Object.values(nextRefs).includes(alpha.ref) ? { [alpha.ref]: alphaDetail } : {},
        }
        return jsonResponse(active)
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const user = userEvent.setup()

    renderWithProviders(<ThemeGallery client={client} fetchImpl={fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_alpha')).toBeInTheDocument()
    })

    // Apply to general from card
    await user.click(within(screen.getByTestId('theme-card-thm_alpha')).getByTestId('theme-card-apply'))
    await waitFor(() => {
      expect(themeRuntimeStore.getSnapshot().active?.refs.general).toBe('custom:thm_alpha')
    })
    expect(screen.getByTestId('theme-gallery-live-status').textContent).toMatch(/Alpha Neon/i)

    // Assign to Chat mode via mode selector, then revert to inherit general
    const chatSelect = screen.getByTestId('theme-mode-select-chat') as HTMLSelectElement
    await user.selectOptions(chatSelect, 'custom:thm_alpha')
    await waitFor(() => {
      expect(themeRuntimeStore.getSnapshot().active?.refs.chat).toBe('custom:thm_alpha')
    })

    await user.selectOptions(chatSelect, '')
    await waitFor(() => {
      expect(themeRuntimeStore.getSnapshot().active?.refs.chat).toBeNull()
    })

    // Toggle use_theme_layout switch
    const layoutSwitch = screen.getByTestId('theme-use-layout-toggle')
    expect(layoutSwitch).toHaveAttribute('aria-checked', 'true')
    await user.click(layoutSwitch)
    await waitFor(() => {
      expect(themeRuntimeStore.getSnapshot().active?.use_theme_layout).toBe(false)
    })
    expect(putPayloads).toContainEqual({ use_theme_layout: false })
  })

  it('creates a new minimal theme derived from current mode and opens the editor', async () => {
    const createdBodies: unknown[] = []
    let themes: ThemeSummary[] = []

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/themes') && method === 'GET') {
        return jsonResponse({ themes, presets: [], limits: { themes: 100 } })
      }
      if (url.endsWith('/v1/themes/active') && method === 'GET') {
        return jsonResponse(makeActive())
      }
      if (url.endsWith('/v1/themes') && method === 'POST') {
        const body = JSON.parse(String(init?.body ?? '{}')) as { theme: ThemeDetail['theme'] }
        createdBodies.push(body)
        const created = makeSummary({ id: 'thm_new_1', name: body.theme.name })
        themes = [created]
        return jsonResponse(makeDetail(created), 201)
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const user = userEvent.setup()

    renderWithProviders(<ThemeGallery client={client} fetchImpl={fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-gallery-create')).toBeInTheDocument()
    })

    await user.click(screen.getByTestId('theme-gallery-create'))

    await waitFor(() => {
      expect(themeEditorOpenStore.getSnapshot()?.themeId).toBe('thm_new_1')
    })

    expect(createdBodies).toHaveLength(1)
    const sent = createdBodies[0] as { theme: { schemaVersion: number; name: string; variants: Record<string, { palette: Record<string, string> }> } }
    expect(sent.theme.schemaVersion).toBe(1)
    expect(sent.theme.name.length).toBeGreaterThan(0)
    expect(sent.theme.variants.dark?.palette.background).toMatch(/^#[0-9a-f]{6}$/i)
    expect(sent.theme.variants.dark?.palette.surface).toMatch(/^#[0-9a-f]{6}$/i)
    expect(sent.theme.variants.dark?.palette.text).toMatch(/^#[0-9a-f]{6}$/i)
    expect(sent.theme.variants.dark?.palette.accent).toMatch(/^#[0-9a-f]{6}$/i)
  })

  it('duplicates a preset before opening the editor when editing an example', async () => {
    const preset = makeSummary({ id: 'manga', ref: 'preset:manga', name: 'Manga Ink' })
    let userThemes: ThemeSummary[] = []
    let dupCalled = false

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/themes') && method === 'GET') {
        return jsonResponse({ themes: userThemes, presets: [preset], limits: { themes: 100 } })
      }
      if (url.endsWith('/v1/themes/active') && method === 'GET') {
        return jsonResponse(makeActive())
      }
      if (url.endsWith('/v1/theme-presets/manga/duplicate') && method === 'POST') {
        dupCalled = true
        const copy = makeSummary({ id: 'thm_from_preset', name: 'Manga Ink' })
        userThemes = [copy]
        return jsonResponse(makeDetail(copy), 201)
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const user = userEvent.setup()

    renderWithProviders(<ThemeGallery client={client} fetchImpl={fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-manga')).toBeInTheDocument()
    })

    await user.click(within(screen.getByTestId('theme-card-manga')).getByTestId('theme-card-edit'))

    await waitFor(() => {
      expect(dupCalled).toBe(true)
      expect(themeEditorOpenStore.getSnapshot()?.themeId).toBe('thm_from_preset')
    })
  })

  it('duplicates, renames (and handles 409 conflict), exports .orintheme, and deletes with confirmation & focus restore', async () => {
    const alpha = makeSummary({ id: 'thm_alpha', name: 'Alpha Neon', etag: 'etag_1' })
    let list: ThemeListResponse = { themes: [alpha], presets: [], limits: { themes: 100 } }
    let active = makeActive({
      revision: 1,
      refs: { general: 'custom:thm_alpha', chat: null, code: null, pulse: null },
      themes: { 'custom:thm_alpha': makeDetail(alpha) },
    })
    themeRuntimeStore.syncFromServer(active)

    let conflictOnce = true
    let deleted = false

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()

      if (url.endsWith('/v1/themes') && method === 'GET') {
        return jsonResponse(list)
      }
      if (url.endsWith('/v1/themes/active') && method === 'GET') {
        return jsonResponse(active)
      }
      if (url.endsWith('/v1/themes/thm_alpha/duplicate') && method === 'POST') {
        const copy = makeSummary({ id: 'thm_copy', name: 'Alpha Neon (copy)' })
        list = { ...list, themes: [...list.themes, copy] }
        return jsonResponse(makeDetail(copy), 201)
      }
      if (url.endsWith('/v1/themes/thm_alpha') && method === 'GET') {
        return jsonResponse(makeDetail(alpha))
      }
      if (url.endsWith('/v1/themes/thm_alpha') && method === 'PUT') {
        if (conflictOnce) {
          conflictOnce = false
          return jsonResponse({ error: { code: 'theme_conflict', message: 'Conflict' } }, 409)
        }
        const body = JSON.parse(String(init?.body ?? '{}')) as { theme: ThemeDetail['theme'] }
        const updated = { ...alpha, name: body.theme.name, etag: 'etag_2' }
        list = { ...list, themes: list.themes.map((t) => (t.id === 'thm_alpha' ? updated : t)) }
        return jsonResponse(makeDetail(updated))
      }
      if (url.endsWith('/v1/themes/thm_alpha/export') && method === 'GET') {
        return new Response(new Uint8Array([80, 75, 3, 4]), {
          status: 200,
          headers: { 'Content-Type': 'application/zip' },
        })
      }
      if (url.endsWith('/v1/themes/thm_alpha') && method === 'DELETE') {
        deleted = true
        list = { ...list, themes: list.themes.filter((t) => t.id !== 'thm_alpha') }
        active = makeActive({ revision: active.revision + 1 })
        return jsonResponse({ deleted: true, id: 'thm_alpha', revision: active.revision })
      }
      return jsonResponse({})
    })

    const createObjectUrlSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:mock-export')
    const revokeObjectUrlSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    const user = userEvent.setup()

    renderWithProviders(<ThemeGallery client={client} fetchImpl={fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_alpha')).toBeInTheDocument()
    })

    const card = screen.getByTestId('theme-card-thm_alpha')
    const moreBtn = within(card).getByTestId('theme-card-more')

    // Menu Escape restores focus
    await user.click(moreBtn)
    expect(screen.getByRole('menu')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(moreBtn).toHaveFocus()

    // Duplicate
    await user.click(moreBtn)
    await user.click(screen.getByTestId('theme-menu-duplicate'))
    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_copy')).toBeInTheDocument()
    })

    // Export
    await user.click(moreBtn)
    await user.click(screen.getByTestId('theme-menu-export'))
    await waitFor(() => {
      expect(createObjectUrlSpy).toHaveBeenCalled()
      expect(clickSpy).toHaveBeenCalled()
      expect(revokeObjectUrlSpy).toHaveBeenCalledWith('blob:mock-export')
    })

    // Rename triggers 409 conflict -> reloads list & warns
    await user.click(moreBtn)
    await user.click(screen.getByTestId('theme-menu-rename'))
    const renameInput = screen.getByTestId('theme-rename-input')
    await user.clear(renameInput)
    await user.type(renameInput, 'Renamed Theme')
    await user.click(screen.getByTestId('theme-rename-submit'))
    await waitFor(() => {
      expect(screen.getByTestId('theme-gallery-conflict-notice')).toBeInTheDocument()
    })

    // Delete with confirmation showing in-use warning; cancel restores focus
    await user.click(moreBtn)
    await user.click(screen.getByTestId('theme-menu-delete'))
    const dialog = screen.getByRole('alertdialog')
    expect(within(dialog).getByTestId('theme-delete-in-use-warning')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(moreBtn).toHaveFocus()

    // Confirm delete
    await user.click(moreBtn)
    await user.click(screen.getByTestId('theme-menu-delete'))
    await user.click(screen.getByTestId('theme-delete-confirm'))

    await waitFor(() => {
      expect(deleted).toBe(true)
      expect(screen.queryByTestId('theme-card-thm_alpha')).not.toBeInTheDocument()
    })
  })

  it('imports via file input and drag-and-drop, translates error codes with problems, and warns about pending CSS without approve button', async () => {
    const errorQueue: Array<{ status: number; code: string; problems?: Array<{ path: string; message: string }> }> = [
      { status: 413, code: 'theme_payload_too_large' },
      { status: 400, code: 'theme_package_invalid', problems: [{ path: 'theme.json', message: 'Missing theme.json' }] },
      { status: 422, code: 'theme_invalid', problems: [{ path: 'parts.button.radius', message: 'Must be <= 64' }] },
      { status: 422, code: 'theme_limit_exceeded' },
      { status: 503, code: 'theme_locked' },
      { status: 500, code: 'unknown_server_error' },
    ]

    let themes: ThemeSummary[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/themes') && method === 'GET') {
        return jsonResponse({ themes, presets: [], limits: { themes: 100 } })
      }
      if (url.endsWith('/v1/themes/active') && method === 'GET') {
        return jsonResponse(makeActive())
      }
      if (url.endsWith('/v1/themes/import') && method === 'POST') {
        const nextErr = errorQueue.shift()
        if (nextErr) {
          return jsonResponse(
            {
              error: {
                code: nextErr.code,
                message: nextErr.code,
                problems: nextErr.problems ?? [],
              },
            },
            nextErr.status,
          )
        }
        const imported = makeSummary({ id: 'thm_imported', name: 'Imported CSS', css: 'pending' })
        themes = [imported]
        return jsonResponse(makeDetail(imported), 201)
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    renderWithProviders(<ThemeGallery client={client} fetchImpl={fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-import-input')).toBeInTheDocument()
    })

    const input = screen.getByTestId('theme-import-input') as HTMLInputElement

    // Exercise each translated error code
    const expectedPatterns = [
      /grande|tamanho|limite/i,
      /pacote|inv[áa]lido/i,
      /inv[áa]lido|valida/i,
      /limite|100/i,
      /em uso|tente de novo/i,
      /n[ãa]o foi poss[íi]vel importar|erro/i,
    ]

    for (let i = 0; i < expectedPatterns.length; i += 1) {
      const file = new File([new Uint8Array([1, 2, 3])], `bad-${i}.orintheme`, { type: 'application/zip' })
      fireEvent.change(input, { target: { files: [file] } })
      await waitFor(() => {
        const box = screen.getByTestId('theme-import-error')
        expect(box.textContent).toMatch(expectedPatterns[i])
      })
      if (i === 1) {
        expect(screen.getByTestId('theme-import-error').textContent).toContain('theme.json')
      }
      if (i === 2) {
        expect(screen.getByTestId('theme-import-error').textContent).toContain('parts.button.radius')
      }
    }

    // Drag and drop successful import with pending CSS
    const dropzone = screen.getByTestId('theme-gallery-dropzone')
    const validFile = new File([new Uint8Array([80, 75, 3, 4])], 'good.orintheme', { type: 'application/zip' })
    fireEvent.drop(dropzone, {
      dataTransfer: { files: [validFile] },
    })

    await waitFor(() => {
      expect(screen.getByTestId('theme-card-thm_imported')).toBeInTheDocument()
      expect(screen.getByTestId('theme-import-pending-css')).toBeInTheDocument()
    })

    // Must NOT offer an approve CSS button (Wave 4)
    expect(screen.queryByRole('button', { name: /aprovar|approve/i })).not.toBeInTheDocument()
  })

  it('warns before creating or importing when the 100-theme limit is reached', async () => {
    const hundredThemes = Array.from({ length: 100 }, (_, i) =>
      makeSummary({ id: `thm_${i}`, name: `Theme ${i}` }),
    )
    let createCalls = 0
    let importCalls = 0

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      if (url.endsWith('/v1/themes') && method === 'GET') {
        return jsonResponse({ themes: hundredThemes, presets: [], limits: { themes: 100 } })
      }
      if (url.endsWith('/v1/themes/active') && method === 'GET') {
        return jsonResponse(makeActive())
      }
      if (url.endsWith('/v1/themes') && method === 'POST') {
        createCalls += 1
        return jsonResponse({}, 422)
      }
      if (url.endsWith('/v1/themes/import') && method === 'POST') {
        importCalls += 1
        return jsonResponse({}, 422)
      }
      return jsonResponse({})
    })

    const client = new ApiClient({ fetchImpl, csrfToken: 'csrf', maxAttempts: 1 })
    renderWithProviders(<ThemeGallery client={client} fetchImpl={fetchImpl} />)

    await waitFor(() => {
      expect(screen.getByTestId('theme-gallery-limit-warning')).toBeInTheDocument()
    })

    expect(screen.getByTestId('theme-gallery-create')).toBeDisabled()
    expect(screen.getByTestId('theme-gallery-import-btn')).toBeDisabled()

    // Even dropping a file must be blocked client-side before sending POST
    const dropzone = screen.getByTestId('theme-gallery-dropzone')
    const file = new File([new Uint8Array([80, 75, 3, 4])], 'extra.orintheme', { type: 'application/zip' })
    fireEvent.drop(dropzone, { dataTransfer: { files: [file] } })

    expect(createCalls).toBe(0)
    expect(importCalls).toBe(0)
  })
})
