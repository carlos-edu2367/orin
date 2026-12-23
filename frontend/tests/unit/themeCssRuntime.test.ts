import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import {
  THEME_CLIENT_HEADER_NAME,
  THEME_CLIENT_HEADER_VALUE,
  approveThemeCss,
  checkThemeCss,
  getThemeCssSource,
  themeCssUrl,
  type ActiveThemesResponse,
  type ThemeDetail,
} from '../../src/api/themes'
import { resetCustomThemeState } from '../../src/features/themes/customThemeStore'
import type { ThemeDocument } from '../../src/features/themes/engine'
import {
  COMPILED_CACHE_KEY,
  clearAllThemeCaches,
  readCompiledCache,
} from '../../src/features/themes/runtime/cache'
import {
  CUSTOM_THEME_CSS_LINK_ATTR,
  CUSTOM_THEME_STYLE_ID,
  applyThemeToDom,
  disconnectThemeDomObserver,
  stripCustomThemeFromDom,
} from '../../src/features/themes/runtime/dom'
import {
  activateSafeMode,
  resetSafeModeForTests,
} from '../../src/features/themes/runtime/safeMode'
import { createThemeRuntimeStore } from '../../src/features/themes/runtime/store'

const SHA_A = 'a'.repeat(64)
const SHA_B = 'b'.repeat(64)

function makeThemeDoc(name = 'Tema CSS'): ThemeDocument {
  return {
    schemaVersion: 1,
    name,
    variants: {
      dark: {
        palette: {
          background: '#0d0f1a',
          surface: '#15192b',
          text: '#f2f5ff',
          accent: '#00d8ff',
        },
      },
      light: {
        palette: {
          background: '#f7f8fc',
          surface: '#ffffff',
          text: '#161925',
          accent: '#0066cc',
        },
      },
    },
  }
}

function makeDetail(
  id: string,
  overrides: Partial<ThemeDetail> = {},
): ThemeDetail {
  const doc = overrides.theme ?? makeThemeDoc(`Tema ${id}`)
  return {
    id,
    ref: `custom:${id}`,
    name: doc.name,
    author: 'Tester',
    description: '',
    variants: ['dark', 'light'],
    preview: {},
    etag: `etag_${id}`,
    updated_at: '2026-12-23T12:00:00Z',
    has_draft: false,
    css: 'none',
    theme: doc,
    assets: {},
    css_sha256: null,
    draft: null,
    ...overrides,
  }
}

function makeActive(partial: Partial<ActiveThemesResponse> = {}): ActiveThemesResponse {
  return {
    revision: 1,
    use_theme_layout: true,
    refs: { general: null, chat: null, code: null, pulse: null },
    themes: {},
    missing: [],
    ...partial,
  }
}

function getCssLinks(doc: Document = document): HTMLLinkElement[] {
  return Array.from(doc.head.querySelectorAll<HTMLLinkElement>(`link[${CUSTOM_THEME_CSS_LINK_ATTR}]`))
}

beforeEach(() => {
  localStorage.clear()
  document.head.innerHTML =
    '<meta name="theme-color" content="#0b0a14" /><style id="app-css">:root{--orin-bg-primary:#141419;}</style>'
  for (const attr of Array.from(document.documentElement.attributes)) {
    document.documentElement.removeAttribute(attr.name)
  }
  document.documentElement.style.backgroundColor = ''
  disconnectThemeDomObserver()
  resetCustomThemeState()
  resetSafeModeForTests()
})

afterEach(() => {
  disconnectThemeDomObserver()
  resetSafeModeForTests()
  clearAllThemeCaches()
})

describe('api/themes CSS check & approve extensions', () => {
  it('parses affected_parts, removed, referenced_assets, and totals from checkThemeCss and accepts string or object input', async () => {
    const calls: Array<{ url: string; body: unknown; header: string | null }> = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const headers = new Headers(init?.headers)
      calls.push({
        url: String(input),
        body: init?.body ? JSON.parse(String(init.body)) : null,
        header: headers.get(THEME_CLIENT_HEADER_NAME),
      })
      return new Response(
        JSON.stringify({
          ok: true,
          css_sha256: SHA_A,
          filtered_css: 'html[data-custom-theme] .button { border-radius: 12px; }',
          affected_parts: ['button', 'card'],
          removed: [
            {
              line: 3,
              snippet: 'position: fixed',
              reason: "Propriedade 'position' não está na lista permitida",
              code: 'disallowed_property',
            },
          ],
          referenced_assets: [SHA_B],
          totals: {
            rules_in: 2,
            rules_out: 1,
            declarations_in: 3,
            declarations_out: 2,
            removed: 1,
            keyframes_in: 0,
            keyframes_out: 0,
          },
          warnings: ['Linha 3: removida'],
          problems: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })

    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })

    const res1 = await checkThemeCss(client, 'thm_1', 'orin-button { border-radius: 12px; }')
    expect(res1.ok).toBe(true)
    expect(res1.css_sha256).toBe(SHA_A)
    expect(res1.affected_parts).toEqual(['button', 'card'])
    expect(res1.removed).toEqual([
      {
        line: 3,
        snippet: 'position: fixed',
        reason: "Propriedade 'position' não está na lista permitida",
        code: 'disallowed_property',
      },
    ])
    expect(res1.referenced_assets).toEqual([SHA_B])
    expect(res1.totals.rules_in).toBe(2)
    expect(res1.totals.removed).toBe(1)

    const res2 = await checkThemeCss(client, 'thm_1', { draft: true })
    expect(res2.ok).toBe(true)

    const res3 = await checkThemeCss(client, 'thm_1', {})
    expect(res3.ok).toBe(true)

    expect(calls).toEqual([
      {
        url: 'http://127.0.0.1:8000/v1/themes/thm_1/css/check',
        body: { css: 'orin-button { border-radius: 12px; }' },
        header: THEME_CLIENT_HEADER_VALUE,
      },
      {
        url: 'http://127.0.0.1:8000/v1/themes/thm_1/css/check',
        body: { draft: true },
        header: THEME_CLIENT_HEADER_VALUE,
      },
      {
        url: 'http://127.0.0.1:8000/v1/themes/thm_1/css/check',
        body: {},
        header: THEME_CLIENT_HEADER_VALUE,
      },
    ])

    expect(themeCssUrl(client, 'thm_1', SHA_A)).toBe(
      `http://127.0.0.1:8000/v1/themes/thm_1/css?v=${SHA_A}`,
    )
  })

  it('sends X-Orin-Theme-Client: 1 and css_sha256 on approveThemeCss', async () => {
    const detail = makeDetail('thm_1', { css: 'approved', css_sha256: SHA_A })
    const fetchImpl = vi.fn<typeof fetch>(async (_input, init) => {
      const headers = new Headers(init?.headers)
      expect(headers.get(THEME_CLIENT_HEADER_NAME)).toBe(THEME_CLIENT_HEADER_VALUE)
      expect(JSON.parse(String(init?.body))).toEqual({ css_sha256: SHA_A })
      return new Response(JSON.stringify(detail), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    const approved = await approveThemeCss(client, 'thm_1', SHA_A)
    expect(approved.css).toBe('approved')
    expect(approved.css_sha256).toBe(SHA_A)
  })

  it('fetches original published CSS via getThemeCssSource as JSON', async () => {
    const rawCss = 'orin-button { border-radius: 10px; }'
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      expect(String(input)).toBe('http://127.0.0.1:8000/v1/themes/thm_1/css/source')
      return new Response(JSON.stringify({ css: rawCss, css_sha256: SHA_A }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    const client = new ApiClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl })
    const res = await getThemeCssSource(client, 'thm_1')
    expect(res).toEqual({ css: rawCss, css_sha256: SHA_A })
  })
})

describe('ThemeRuntime approved CSS <link> lifecycle', () => {
  const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }

  it('inserts <link rel="stylesheet" data-orin-theme-css> immediately after <style id="orin-custom-theme"> only when CSS is approved', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const approvedDetail = makeDetail('thm_ok', { css: 'approved', css_sha256: SHA_A })

    store.setAuthenticatedUser('u1')
    store.syncFromServer(
      makeActive({
        revision: 2,
        refs: { general: 'custom:thm_ok', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_ok': approvedDetail },
      }),
    )

    const resolved = store.resolveForDisplay(prefs, true)
    expect(resolved.kind).toBe('custom')
    if (resolved.kind === 'custom') {
      expect(resolved.approvedCssHref).toBe(`/v1/themes/thm_ok/css?v=${SHA_A}`)
    }

    applyThemeToDom(resolved, prefs)

    const styleEl = document.getElementById(CUSTOM_THEME_STYLE_ID)
    const links = getCssLinks()
    expect(styleEl).not.toBeNull()
    expect(links).toHaveLength(1)
    expect(links[0].getAttribute('rel')).toBe('stylesheet')
    expect(links[0].getAttribute('href')).toBe(`/v1/themes/thm_ok/css?v=${SHA_A}`)
    expect(styleEl?.nextElementSibling).toBe(links[0])
    expect(document.head.lastElementChild).toBe(links[0])
  })

  it('NEVER inserts a stylesheet link when CSS is pending or none, nor during editor live preview', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const pendingDetail = makeDetail('thm_pend', { css: 'pending', css_sha256: SHA_A })
    const approvedDetail = makeDetail('thm_ok', { css: 'approved', css_sha256: SHA_B })

    store.setAuthenticatedUser('u1')
    store.syncFromServer(
      makeActive({
        revision: 1,
        refs: { general: 'custom:thm_pend', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_pend': pendingDetail },
      }),
    )

    const pendingResolved = store.resolveForDisplay(prefs, true)
    applyThemeToDom(pendingResolved, prefs)
    expect(getCssLinks()).toHaveLength(0)

    // Switch to approved theme -> link appears
    store.syncFromServer(
      makeActive({
        revision: 2,
        refs: { general: 'custom:thm_ok', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_ok': approvedDetail },
      }),
    )
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
    expect(getCssLinks()).toHaveLength(1)

    // Start editor live preview -> approved/pending CSS link MUST be removed during preview
    store.setPreview({
      themeId: 'thm_ok',
      theme: makeThemeDoc('Preview Edit'),
      assets: {},
    })
    const previewResolved = store.resolveForDisplay(prefs, true)
    expect(previewResolved.kind).toBe('custom')
    if (previewResolved.kind === 'custom') {
      expect(previewResolved.approvedCssHref).toBeNull()
    }
    applyThemeToDom(previewResolved, prefs)
    expect(getCssLinks()).toHaveLength(0)
  })

  it('swaps CSS stylesheets without flicker (keeps old link until new link loads, then removes old)', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const detailA = makeDetail('thm_a', { css: 'approved', css_sha256: SHA_A })
    const detailB = makeDetail('thm_b', { css: 'approved', css_sha256: SHA_B })

    store.setAuthenticatedUser('u1')
    store.syncFromServer(
      makeActive({
        revision: 1,
        refs: { general: 'custom:thm_a', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_a': detailA },
      }),
    )
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
    expect(getCssLinks().map((l) => l.getAttribute('href'))).toEqual([
      `/v1/themes/thm_a/css?v=${SHA_A}`,
    ])

    // Switch to theme B with a different approved CSS hash
    store.syncFromServer(
      makeActive({
        revision: 2,
        refs: { general: 'custom:thm_b', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_b': detailB },
      }),
    )
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)

    // Before B finishes loading, A stays mounted (stale) alongside B (loading) so there is zero flicker
    const duringSwap = getCssLinks()
    expect(duringSwap).toHaveLength(2)
    expect(duringSwap[0].getAttribute('href')).toBe(`/v1/themes/thm_a/css?v=${SHA_A}`)
    expect(duringSwap[1].getAttribute('href')).toBe(`/v1/themes/thm_b/css?v=${SHA_B}`)
    expect(document.head.lastElementChild).toBe(duringSwap[1])

    // Simulate stylesheet load completion on B
    duringSwap[1].dispatchEvent(new Event('load'))

    const afterSwap = getCssLinks()
    expect(afterSwap).toHaveLength(1)
    expect(afterSwap[0].getAttribute('href')).toBe(`/v1/themes/thm_b/css?v=${SHA_B}`)
    expect(document.getElementById(CUSTOM_THEME_STYLE_ID)?.nextElementSibling).toBe(afterSwap[0])
  })

  it('removes the link immediately on safe mode, logout, unapproval (pending), and switch to built-in', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: true })
    const approvedDetail = makeDetail('thm_ok', { css: 'approved', css_sha256: SHA_A })

    store.setAuthenticatedUser('u1')
    store.syncFromServer(
      makeActive({
        revision: 1,
        refs: { general: 'custom:thm_ok', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_ok': approvedDetail },
      }),
    )
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
    expect(getCssLinks()).toHaveLength(1)

    // 1. Safe mode strips link immediately
    activateSafeMode(window, document)
    expect(getCssLinks()).toHaveLength(0)
    expect(store.resolveForDisplay(prefs, true).kind).toBe('builtin')

    // Re-enable and re-apply
    resetSafeModeForTests()
    store.syncFromServer(
      makeActive({
        revision: 2,
        refs: { general: 'custom:thm_ok', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_ok': approvedDetail },
      }),
    )
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
    expect(getCssLinks()).toHaveLength(1)

    // 2. CSS becomes pending (edited) -> link removed
    store.syncFromServer(
      makeActive({
        revision: 3,
        refs: { general: 'custom:thm_ok', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_ok': makeDetail('thm_ok', { css: 'pending', css_sha256: SHA_B }) },
      }),
    )
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
    expect(getCssLinks()).toHaveLength(0)

    // Re-approve
    store.syncFromServer(
      makeActive({
        revision: 4,
        refs: { general: 'custom:thm_ok', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_ok': makeDetail('thm_ok', { css: 'approved', css_sha256: SHA_B }) },
      }),
    )
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
    expect(getCssLinks()).toHaveLength(1)

    // 3. Logout (resetSession) -> link removed
    store.resetSession()
    applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
    expect(getCssLinks()).toHaveLength(0)

    // 4. Direct stripCustomThemeFromDom removes any link synchronously
    const link = document.createElement('link')
    link.rel = 'stylesheet'
    link.setAttribute(CUSTOM_THEME_CSS_LINK_ATTR, '')
    link.href = `/v1/themes/thm_ok/css?v=${SHA_A}`
    document.head.appendChild(link)
    stripCustomThemeFromDom('dark', document)
    expect(getCssLinks()).toHaveLength(0)
  })

  it('persists validated approvedCssHref in Stage 2 cache and rejects external URLs from tampered cache', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const approvedDetail = makeDetail('thm_cached', { css: 'approved', css_sha256: SHA_A })

    store.setAuthenticatedUser('u1')
    store.syncFromServer(
      makeActive({
        revision: 5,
        refs: { general: 'custom:thm_cached', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_cached': approvedDetail },
      }),
    )
    const resolved = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(resolved, prefs, true)

    const cached = readCompiledCache('u1')
    expect(cached?.scopes.general?.kind).toBe('custom')
    if (cached?.scopes.general?.kind === 'custom') {
      expect(cached.scopes.general.approvedCssHref).toBe(`/v1/themes/thm_cached/css?v=${SHA_A}`)
    }

    // Tamper cache with an external URL -> validator must drop approvedCssHref
    const raw = JSON.parse(localStorage.getItem(COMPILED_CACHE_KEY) || '{}')
    raw.scopes.general.approvedCssHref = 'https://evil.example/steal.css'
    localStorage.setItem(COMPILED_CACHE_KEY, JSON.stringify(raw))
    const tampered = readCompiledCache('u1')
    expect(tampered?.scopes.general?.kind).toBe('custom')
    if (tampered?.scopes.general?.kind === 'custom') {
      expect(tampered.scopes.general.approvedCssHref ?? null).toBeNull()
    }
  })
})
