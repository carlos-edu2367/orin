import crypto from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import type { ThemeDetail, ThemeSummary } from '../../src/api/themes'
import { ThemeCssApprovalDialog } from '../../src/features/themes/css'
import { resetCustomThemeState, setCustomThemeState } from '../../src/features/themes/customThemeStore'
import { ThemeGallery } from '../../src/features/themes/gallery/ThemeGallery'
import { resetThemeRuntimeForTests, themeRuntimeStore } from '../../src/features/themes/runtime/store'
import { I18nProvider } from '../../src/i18n'

const CSS_A = '@import url("https://evil.example/x.css");\norin-button { border-radius: 12px; }'
const CSS_B = 'orin-app { background: #ff0000; color: #ff0000; }'
const SHA_A = crypto.createHash('sha256').update(CSS_A, 'utf-8').digest('hex')
const SHA_B = crypto.createHash('sha256').update(CSS_B, 'utf-8').digest('hex')

function makeSummary(overrides: Partial<ThemeSummary> = {}): ThemeSummary {
  return {
    id: 'thm_hostile',
    ref: 'custom:thm_hostile',
    name: 'Pacote Importado',
    author: 'Terceiro',
    description: 'Tema com CSS pendente',
    variants: ['dark'],
    preview: {
      dark: {
        background: '#101014',
        surface: '#16161d',
        text: '#f4f3f8',
        accent: '#b4a4ef',
      },
    },
    etag: 'etag_1',
    updated_at: '2026-12-23T12:00:00Z',
    has_draft: false,
    css: 'pending',
    ...overrides,
  }
}

function makeDetail(overrides: Partial<ThemeDetail> = {}): ThemeDetail {
  const summary = makeSummary(overrides)
  return {
    ...summary,
    theme: {
      schemaVersion: 1,
      name: summary.name,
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
    css_sha256: SHA_A,
    draft: null,
    ...overrides,
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

beforeEach(() => {
  resetCustomThemeState()
  resetThemeRuntimeForTests()
})

afterEach(() => {
  resetCustomThemeState()
  resetThemeRuntimeForTests()
})

describe('ThemeCssApprovalDialog (ProtectedSurface + Orin seal)', () => {
  it('renders inside ProtectedSurface with Orin seal, approves displayed hash, and syncs active themes', async () => {
    setCustomThemeState({ active: true, variant: 'dark', accent: 'violet', glass: 'standard' })
    const approvedDetail = makeDetail({ css: 'approved', css_sha256: SHA_A })
    const approveBodies: unknown[] = []
    const onApproved = vi.fn()
    const onClose = vi.fn()

    const sourceCalls: string[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_hostile/css/source')) {
        sourceCalls.push(url)
        throw new Error('Dialog must NOT call GET /css/source separately')
      }
      if (url.endsWith('/v1/themes/thm_hostile/css/check')) {
        return jsonResponse({
          ok: true,
          source: CSS_A,
          css_sha256: SHA_A,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 12px; }',
          affected_parts: ['button', 'card'],
          removed: [
            {
              line: 1,
              snippet: '@import url("https://evil.example/x.css")',
              reason: "Regra '@import' não é permitida",
              code: 'disallowed_at_rule',
            },
          ],
          referenced_assets: [],
          totals: {
            rules_in: 2,
            rules_out: 1,
            declarations_in: 1,
            declarations_out: 1,
            removed: 1,
            keyframes_in: 0,
            keyframes_out: 0,
          },
          warnings: [],
          problems: [],
        })
      }
      if (url.endsWith('/v1/themes/thm_hostile/css/approve')) {
        approveBodies.push(JSON.parse(String(init?.body)))
        return jsonResponse(approvedDetail)
      }
      if (url.endsWith('/v1/themes/active')) {
        return jsonResponse({
          revision: 3,
          use_theme_layout: true,
          refs: { general: 'custom:thm_hostile', chat: null, code: null, pulse: null },
          themes: { 'custom:thm_hostile': approvedDetail },
          missing: [],
        })
      }
      throw new Error(`Unexpected URL ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeCssApprovalDialog
          client={client}
          themeId="thm_hostile"
          themeName="Pacote Importado"
          onClose={onClose}
          onApproved={onApproved}
        />
      </I18nProvider>,
    )

    const dialog = screen.getByTestId('theme-css-approval-dialog')
    expect(dialog.hasAttribute('data-orin-protected')).toBe(true)
    expect(screen.getByTestId('orin-protected-seal')).toBeInTheDocument()

    await waitFor(() => {
      expect(screen.getByTestId('theme-css-approval-affected-parts')).toHaveTextContent('Botão')
    })
    expect(screen.getByTestId('theme-css-approval-removed-item')).toHaveTextContent('Linha 1')
    expect(screen.getByTestId('theme-css-approval-source')).toHaveTextContent('orin-button { border-radius: 12px; }')

    const preview = screen.getByTestId('theme-css-approval-preview') as HTMLIFrameElement
    expect(preview.getAttribute('sandbox')).toBe('allow-same-origin')
    expect(preview.getAttribute('sandbox')).not.toContain('allow-scripts')

    fireEvent.click(screen.getByTestId('theme-css-approval-confirm'))

    await waitFor(() => {
      expect(onApproved).toHaveBeenCalledWith(approvedDetail)
    })
    expect(sourceCalls).toHaveLength(0)
    expect(approveBodies).toEqual([{ css_sha256: SHA_A }])
    expect(onClose).toHaveBeenCalledTimes(1)
    expect(themeRuntimeStore.getSnapshot().active?.themes['custom:thm_hostile']?.css).toBe('approved')
  })

  it('handles 409 conflict by showing warning and letting user reload latest hash', async () => {
    let checkCount = 0
    const approvedHashes: string[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_hostile/css/check')) {
        checkCount += 1
        return jsonResponse({
          ok: true,
          source: checkCount === 1 ? CSS_A : CSS_B,
          css_sha256: checkCount === 1 ? SHA_A : SHA_B,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 8px; }',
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
      if (url.endsWith('/v1/themes/thm_hostile/css/approve')) {
        const body = JSON.parse(String(init?.body)) as { css_sha256: string }
        approvedHashes.push(body.css_sha256)
        if (body.css_sha256 === SHA_A) {
          return jsonResponse(
            { error: { code: 'theme_conflict', message: 'CSS hash changed', current_css_sha256: SHA_B } },
            409,
          )
        }
        return jsonResponse(makeDetail({ css: 'approved', css_sha256: SHA_B }))
      }
      if (url.endsWith('/v1/themes/active')) {
        return jsonResponse({
          revision: 4,
          use_theme_layout: true,
          refs: { general: null, chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        })
      }
      throw new Error(`Unexpected URL ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    const onClose = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeCssApprovalDialog
          client={client}
          themeId="thm_hostile"
          themeName="Pacote Importado"
          onClose={onClose}
        />
      </I18nProvider>,
    )

    const confirmBtn = await screen.findByTestId('theme-css-approval-confirm')
    await waitFor(() => expect(confirmBtn).not.toBeDisabled())

    fireEvent.click(confirmBtn)
    await screen.findByTestId('theme-css-approval-conflict')
    expect(confirmBtn).toBeDisabled()

    fireEvent.click(screen.getByTestId('theme-css-approval-reload'))
    await waitFor(() => expect(screen.getByTestId('theme-css-approval-confirm')).not.toBeDisabled())

    fireEvent.click(screen.getByTestId('theme-css-approval-confirm'))
    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
    expect(approvedHashes).toEqual([SHA_A, SHA_B])
  })

  it('opens from the pending CSS badge in ThemeGallery and updates theme list on approval', async () => {
    let cssStatus: 'pending' | 'approved' = 'pending'
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = String(input)
      if (url.endsWith('/v1/themes')) {
        return jsonResponse({
          themes: [makeSummary({ css: cssStatus })],
          presets: [],
          limits: { themes: 100 },
        })
      }
      if (url.endsWith('/v1/themes/thm_hostile/css/check')) {
        return jsonResponse({
          ok: true,
          source: CSS_A,
          css_sha256: SHA_A,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 10px; }',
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
      if (url.endsWith('/v1/themes/thm_hostile/css/approve')) {
        cssStatus = 'approved'
        return jsonResponse(makeDetail({ css: 'approved', css_sha256: SHA_A }))
      }
      if (url.endsWith('/v1/themes/active')) {
        return jsonResponse({
          revision: 5,
          use_theme_layout: true,
          refs: { general: null, chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        })
      }
      throw new Error(`Unexpected URL ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeGallery client={client} fetchImpl={fetchImpl} />
      </I18nProvider>,
    )

    const pendingBadge = await screen.findByTestId('theme-badge-css-pending')
    fireEvent.click(pendingBadge)

    await screen.findByTestId('theme-css-approval-dialog')
    const confirmBtn = screen.getByTestId('theme-css-approval-confirm')
    await waitFor(() => expect(confirmBtn).not.toBeDisabled())
    fireEvent.click(confirmBtn)

    await waitFor(() => {
      expect(screen.queryByTestId('theme-css-approval-dialog')).not.toBeInTheDocument()
      expect(screen.queryByTestId('theme-badge-css-pending')).not.toBeInTheDocument()
    })
  })

  it('Red Team #1 (BLOCKER): disables approve and shows conflict when displayed source SHA-256 differs from response css_sha256', async () => {
    const approveCalls: unknown[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_hostile/css/check')) {
        // Source is CSS_A, but css_sha256 claims to be SHA_B (TOCTOU / mismatch)
        return jsonResponse({
          ok: true,
          source: CSS_A,
          css_sha256: SHA_B,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 12px; }',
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
      if (url.endsWith('/v1/themes/thm_hostile/css/approve')) {
        approveCalls.push(JSON.parse(String(init?.body)))
        return jsonResponse(makeDetail({ css: 'approved', css_sha256: SHA_B }))
      }
      throw new Error(`Unexpected URL ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeCssApprovalDialog
          client={client}
          themeId="thm_hostile"
          themeName="Pacote Importado"
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    await screen.findByTestId('theme-css-approval-conflict')
    const confirmBtn = screen.getByTestId('theme-css-approval-confirm')
    expect(confirmBtn).toBeDisabled()
    fireEvent.click(confirmBtn)
    expect(approveCalls).toHaveLength(0)
  })

  it('Red Team #3 (MAJOR): shows load error and disables approve when css/check fails with 500', async () => {
    const approveCalls: unknown[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_hostile/css/check')) {
        return jsonResponse({ error: { code: 'internal_error', message: 'Boom' } }, 500)
      }
      if (url.endsWith('/v1/themes/thm_hostile/css/approve')) {
        approveCalls.push(JSON.parse(String(init?.body)))
        return jsonResponse(makeDetail({ css: 'approved', css_sha256: SHA_A }))
      }
      throw new Error(`Unexpected URL ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeCssApprovalDialog
          client={client}
          themeId="thm_hostile"
          themeName="Pacote Importado"
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    await screen.findByTestId('theme-css-approval-load-error')
    const confirmBtn = screen.getByTestId('theme-css-approval-confirm')
    expect(confirmBtn).toBeDisabled()
    fireEvent.click(confirmBtn)
    expect(approveCalls).toHaveLength(0)
  })

  it('Red Team #3 (MAJOR): shows load error and disables approve when css_sha256 is present but source text is missing', async () => {
    const approveCalls: unknown[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/thm_hostile/css/check')) {
        return jsonResponse({
          ok: true,
          css_sha256: SHA_A,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 12px; }',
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
      if (url.endsWith('/v1/themes/thm_hostile/css/approve')) {
        approveCalls.push(JSON.parse(String(init?.body)))
        return jsonResponse(makeDetail({ css: 'approved', css_sha256: SHA_A }))
      }
      throw new Error(`Unexpected URL ${url}`)
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeCssApprovalDialog
          client={client}
          themeId="thm_hostile"
          themeName="Pacote Importado"
          onClose={vi.fn()}
        />
      </I18nProvider>,
    )

    await screen.findByTestId('theme-css-approval-load-error')
    const confirmBtn = screen.getByTestId('theme-css-approval-confirm')
    expect(confirmBtn).toBeDisabled()
    fireEvent.click(confirmBtn)
    expect(approveCalls).toHaveLength(0)
  })
})
