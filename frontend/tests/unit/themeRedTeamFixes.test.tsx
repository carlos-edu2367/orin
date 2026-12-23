import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import indexHtml from '../../index.html?raw'
import { ApiClient } from '../../src/api/client'
import type { ActiveThemesResponse, ThemeDetail } from '../../src/api/themes'
import { LOCAL_CAPABILITIES, notifyUnauthenticated } from '../../src/api/session'
import { ThemeProvider, initThemeDom } from '../../src/app/ThemeContext'
import { SessionContext, type SessionContextValue } from '../../src/app/useSession'
import { ACTIONS, RESERVED_KEYS } from '../../src/features/keybindings/catalog'
import { validateKeybindings } from '../../src/features/keybindings/bindings'
import { resetGlobalEventsHub } from '../../src/features/realtime/globalEventsClient'
import { ThemeScopeBridge, ThemeSessionGuard } from '../../src/features/themes/ThemeScopeBridge'
import type { ThemeDocument } from '../../src/features/themes/engine'
import {
  BOOT_CACHE_KEY,
  COMPILED_CACHE_KEY,
  readCompiledCache,
  writeBootCache,
} from '../../src/features/themes/runtime/cache'
import { clearConversationScopeCache } from '../../src/features/themes/runtime/scopeCache'
import { activateSafeMode, resetSafeModeForTests } from '../../src/features/themes/runtime/safeMode'
import { createThemeRuntimeStore, resetThemeRuntimeForTests, themeRuntimeStore } from '../../src/features/themes/runtime/store'
import { I18nProvider } from '../../src/i18n'

function makeDoc(name: string, bg = '#2b0d1f', lightBg = '#fff0f5'): ThemeDocument {
  return {
    schemaVersion: 1,
    name,
    variants: {
      dark: {
        palette: { background: bg, surface: '#3a142a', text: '#fff5f8', accent: '#ff66b2' },
      },
      light: {
        palette: { background: lightBg, surface: '#ffffff', text: '#2b0d1f', accent: '#c2185b' },
      },
    },
  }
}

function makeDetail(id: string, doc: ThemeDocument, etag = 'etag_1'): ThemeDetail {
  return {
    id,
    ref: `custom:${id}`,
    name: doc.name,
    author: 'Tester',
    description: '',
    variants: Object.keys(doc.variants) as Array<'dark' | 'light'>,
    preview: {},
    etag,
    updated_at: '2026-12-22T12:00:00Z',
    has_draft: false,
    css: 'none',
    theme: doc,
    assets: {},
    css_sha256: null,
    draft: null,
  }
}

function makeActiveResponse(partial: Partial<ActiveThemesResponse> = {}): ActiveThemesResponse {
  return {
    revision: 1,
    use_theme_layout: true,
    refs: { general: null, chat: null, code: null, pulse: null },
    themes: {},
    missing: [],
    ...partial,
  }
}

function makeSession(userId: string): SessionContextValue {
  return {
    mode: 'session',
    user: {
      userId,
      username: userId,
      displayName: userId,
      role: 'member',
      active: true,
      mustChangePassword: false,
    },
    capabilities: LOCAL_CAPABILITIES,
    isAdmin: false,
    refresh: async () => undefined,
    signOut: async () => undefined,
  }
}

function runIndexBootScript(pathname = '/', search = ''): void {
  const match = indexHtml.match(/<script>([\s\S]*?)<\/script>/)
  expect(match).not.toBeNull()
  const fn = new Function('location', 'localStorage', 'document', match![1])
  fn({ pathname, search }, window.localStorage, document)
}

beforeEach(() => {
  localStorage.clear()
  document.head.innerHTML = '<meta name="theme-color" content="#0b0a14" />'
  for (const attr of Array.from(document.documentElement.attributes)) {
    document.documentElement.removeAttribute(attr.name)
  }
  document.documentElement.removeAttribute('style')
  clearConversationScopeCache()
  resetSafeModeForTests()
  resetThemeRuntimeForTests()
  resetGlobalEventsHub()
})

afterEach(() => {
  clearConversationScopeCache()
  resetSafeModeForTests()
  resetThemeRuntimeForTests()
  resetGlobalEventsHub()
  delete window.orinDesktop
})

describe('Red Team fixes — C1, I4, I5, banner, keybindings, retry', () => {
  it('C1: boot script sets --orin-bg-primary, --orin-page-bg and background-color per scope, and ThemeProvider pending state does not flash built-in theme', () => {
    const setWindowTheme = vi.fn(async () => true)
    window.orinDesktop = { onUpdateAvailable: () => () => {}, setWindowTheme }
    localStorage.setItem('orin.theme.mode', 'dark')

    // Write scope-aware boot cache (general is light rose #fff0f5, pulse is dark #140822)
    writeBootCache({
      general: { variant: 'light', bg: '#fff0f5' },
      pulse: { variant: 'dark', bg: '#140822' },
    })

    // 1. Run inline script on '/' -> uses general entry and sets inline tokens + background
    runIndexBootScript('/', '')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(document.documentElement.style.getPropertyValue('--orin-bg-primary')).toBe('#fff0f5')
    expect(document.documentElement.style.getPropertyValue('--orin-page-bg')).toBe('#fff0f5')
    expect(document.documentElement.style.backgroundColor).toBe('rgb(255, 240, 245)')
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#fff0f5')

    // 2. initThemeDom + mount ThemeProvider BEFORE user/active arrives -> MUST stay pending (no flash!)
    initThemeDom()
    render(
      <ThemeProvider>
        <div>booting</div>
      </ThemeProvider>,
    )

    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(document.documentElement.style.getPropertyValue('--orin-bg-primary')).toBe('#fff0f5')
    expect(document.documentElement.style.getPropertyValue('--orin-page-bg')).toBe('#fff0f5')
    expect(document.documentElement.style.backgroundColor).toBe('rgb(255, 240, 245)')
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#fff0f5')
    // Must NOT overwrite Desktop window chrome with built-in dark theme while pending
    expect(setWindowTheme).not.toHaveBeenCalled()

    // 3. When sync arrives (or logout/fetch fails), pending ends and inline boot styles are cleared
    act(() => {
      themeRuntimeStore.resetSession()
    })
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(document.documentElement.style.getPropertyValue('--orin-bg-primary')).toBe('')
    expect(document.documentElement.style.getPropertyValue('--orin-page-bg')).toBe('')
    expect(document.documentElement.style.backgroundColor).toBe('')
    expect(setWindowTheme).toHaveBeenCalledTimes(1)
  })

  it('I4: boot cache chooses /pulse* vs general and omits chat-only themes; Stage 2 persists explicit builtin entries and updates on builtin screen', () => {
    const chatDoc = makeDoc('Chat Rosa', '#2b0d1f')
    const codeDoc = makeDoc('Code Azul', '#0c1c30')
    const generalDoc = makeDoc('General Verde', '#0d261a')
    const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }

    // 1. Theme only on chat -> boot cache must NOT apply anything on '/' (general)
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')
    store.setScope('chat')
    store.syncFromServer(
      makeActiveResponse({
        revision: 1,
        refs: { general: null, chat: 'custom:chat', code: 'custom:code', pulse: null },
        themes: {
          'custom:chat': makeDetail('chat', chatDoc, 'e1'),
          'custom:code': makeDetail('code', codeDoc, 'e2'),
        },
      }),
    )
    const d1 = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(d1, prefs, true)
    // Boot cache has neither general nor pulse -> must be cleared/absent
    expect(localStorage.getItem(BOOT_CACHE_KEY)).toBeNull()
    runIndexBootScript('/', '')
    expect(document.documentElement.style.backgroundColor).toBe('')

    // 2. Now user is on Home (general = builtin), and chat theme is REMOVED while code still has custom theme:
    //    Stage 2 cache MUST still be rewritten so removed chat does not reappear on next open!
    store.setScope('general')
    store.syncFromServer(
      makeActiveResponse({
        revision: 2,
        refs: { general: null, chat: null, code: 'custom:code', pulse: null },
        themes: {
          'custom:code': makeDetail('code', codeDoc, 'e2'),
        },
      }),
    )
    const d2 = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(d2, prefs, true)

    const cached = readCompiledCache('user-1')
    expect(cached).not.toBeNull()
    expect(cached?.scopes.chat?.kind).toBe('builtin')
    expect(cached?.scopes.code?.kind).toBe('custom')
    expect(cached?.scopes.general?.kind).toBe('builtin')

    // 3. Scope with explicit `builtin:forest` must NEVER fall back to general custom theme in Stage 2 cache
    store.syncFromServer(
      makeActiveResponse({
        revision: 3,
        refs: { general: 'custom:gen', chat: 'builtin:forest', code: null, pulse: null },
        themes: {
          'custom:gen': makeDetail('gen', generalDoc, 'e3'),
        },
      }),
    )
    const d3 = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(d3, prefs, true)

    // New store hydrates Stage 2 cache BEFORE /active arrives
    const freshStore = createThemeRuntimeStore()
    freshStore.setAuthenticatedUser('user-1')
    freshStore.setScope('chat')
    const hydratedChat = freshStore.resolveForDisplay(prefs, true)
    expect(hydratedChat.kind).toBe('builtin')
    if (hydratedChat.kind === 'builtin') {
      expect(hydratedChat.builtinMode).toBe('forest')
    }
  })

  it('I5: resolveForDisplay is side-effect free; error notice clears when ref or etag changes and emits on variant switch; error reset clears only broken scopes', async () => {
    const goodDoc = makeDoc('Bom')
    const brokenDarkOnly = {
      schemaVersion: 1,
      name: 'Quebrado',
      variants: {
        dark: {
          palette: { background: '#101014', surface: '#141419', text: '#f4f3f8', accent: '#b4a4ef' },
        },
        light: {
          palette: { background: 'NOT_A_HEX', surface: '#ffffff', text: '#14121c', accent: '#6d28d9' },
        },
      },
    } as unknown as ThemeDocument

    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')
    store.syncFromServer(
      makeActiveResponse({
        revision: 1,
        refs: { general: 'custom:broken', chat: null, code: 'custom:good', pulse: null },
        themes: {
          'custom:broken': makeDetail('broken', brokenDarkOnly, 'etag_bad'),
          'custom:good': makeDetail('good', goodDoc, 'etag_good'),
        },
      }),
    )

    // 1. resolveForDisplay must NOT mutate errorNotice or localStorage during render
    const lightPrefs = { mode: 'light' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }
    const listener = vi.fn()
    store.subscribe(listener)
    const resolved = store.resolveForDisplay(lightPrefs, false)
    expect(store.getSnapshot().errorNotice).toBeNull()
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()
    expect(listener).not.toHaveBeenCalled()

    // 2. commitResolvedDisplay records AND emits the error notice outside render
    store.commitResolvedDisplay(resolved, lightPrefs, false)
    expect(store.getSnapshot().errorNotice?.code).toBe('compile_failed')
    expect(listener).toHaveBeenCalledTimes(1)

    // 3. When server sync updates etag for the fixed theme, error notice is cleared immediately
    store.syncFromServer(
      makeActiveResponse({
        revision: 2,
        refs: { general: 'custom:broken', chat: null, code: 'custom:good', pulse: null },
        themes: {
          'custom:broken': makeDetail('broken', goodDoc, 'etag_fixed'),
          'custom:good': makeDetail('good', goodDoc, 'etag_good'),
        },
      }),
    )
    expect(store.getSnapshot().errorNotice).toBeNull()

    // 4. Error banner "Voltar ao padrão" resets ONLY the broken scopes, preserving good scopes;
    //    Safe-mode banner resets ALL 4 scopes.
    const putBodies: Array<Record<string, unknown>> = []
    const activeBroken: ActiveThemesResponse = makeActiveResponse({
      revision: 3,
      refs: { general: 'custom:missing_one', chat: 'custom:missing_one', code: 'custom:good', pulse: null },
      themes: { 'custom:good': makeDetail('good', goodDoc, 'etag_good') },
      missing: ['custom:missing_one'],
    })

    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
      if (url.includes('/v1/themes/active') && (init?.method ?? 'GET') === 'PUT') {
        const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>
        putBodies.push(body)
        return new Response(
          JSON.stringify(makeActiveResponse({ revision: 4, refs: (body.refs as ActiveThemesResponse['refs']) })),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify(activeBroken), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <SessionContext.Provider value={makeSession('user-1')}>
              <ThemeScopeBridge client={client} />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('theme-error-banner')).toBeInTheDocument()
    })
    // Banner must have dedicated class to avoid overlapping UpdateBanner
    expect(screen.getByTestId('theme-error-banner').className).toContain('theme-recovery-banner')

    fireEvent.click(screen.getByTestId('theme-error-reset'))
    await waitFor(() => {
      expect(putBodies).toHaveLength(1)
    })
    expect(putBodies[0]).toEqual({
      refs: { general: null, chat: null, code: 'custom:good', pulse: null },
    })

    // Now safe mode reset clears ALL 4 scopes
    act(() => { activateSafeMode() })
    await waitFor(() => {
      expect(screen.getByTestId('theme-safe-mode-banner')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('theme-safe-mode-reset'))
    await waitFor(() => {
      expect(putBodies).toHaveLength(2)
    })
    expect(putBodies[1]).toEqual({
      refs: { general: null, chat: null, code: null, pulse: null },
    })
  })

  it('Minor (keybindings): theme:safeMode is NOT configurable in ACTIONS and ctrl+alt+shift+0 is reserved', () => {
    expect('theme:safeMode' in ACTIONS).toBe(false)
    expect(RESERVED_KEYS.has('ctrl+alt+shift+0')).toBe(true)
    const validation = validateKeybindings(
      JSON.stringify([{ context: 'Global', bindings: { 'ctrl+alt+shift+0': 'app:toggleTranscript' } }]),
      'browser',
    )
    expect(validation.errors.some((e) => e.includes('ctrl+alt+shift+0'))).toBe(true)
  })

  it('Minor (retry): retries /v1/themes/active with increasing backoff (3 attempts) when fetch fails after abort', async () => {
    const doc = makeDoc('Recuperado')
    let calls = 0
    const fetchImpl = vi.fn<typeof fetch>(async () => {
      calls += 1
      if (calls <= 2) {
        return new Response('server error', { status: 500 })
      }
      return new Response(
        JSON.stringify(
          makeActiveResponse({
            revision: 1,
            refs: { general: 'custom:ok', chat: null, code: null, pulse: null },
            themes: { 'custom:ok': makeDetail('ok', doc, 'etag_ok') },
          }),
        ),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <ThemeSessionGuard />
            <SessionContext.Provider value={makeSession('user-retry')}>
              <ThemeScopeBridge client={client} retryDelaysMs={[10, 20, 40]} />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('ok')
    })
    expect(calls).toBe(3)
    act(() => { notifyUnauthenticated() })
  })
})
