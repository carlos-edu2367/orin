import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { getSessionCsrf, notifyUnauthenticated, setSessionCsrf } from '../../src/api/session'
import {
  listThemes,
  parseThemeListResponse,
  type ActiveThemesResponse,
  type ThemeDetail,
} from '../../src/api/themes'
import { SessionGate } from '../../src/app/SessionGate'
import { ThemeProvider } from '../../src/app/ThemeContext'
import { SessionContext, type SessionContextValue } from '../../src/app/useSession'
import { BOOT_PENDING_MAX_MS, ThemeScopeBridge, ThemeSessionGuard } from '../../src/features/themes/ThemeScopeBridge'
import { ThemeSafeModeBanner } from '../../src/features/themes/ThemeSafeModeBanner'
import { closeThemeEditor, themeEditorOpenStore } from '../../src/features/themes/editor/contract'
import * as themeEngine from '../../src/features/themes/engine'
import type { ThemeDocument } from '../../src/features/themes/engine'
import {
  BOOT_CACHE_KEY,
  COMPILED_CACHE_KEY,
  clearAllThemeCaches,
  readBootCache,
  readCompiledCache,
  writeBootCache,
  writeCompiledCache,
} from '../../src/features/themes/runtime/cache'
import {
  activateSafeMode,
  initSafeMode,
  isSafeModeActive,
  resetSafeModeForTests,
} from '../../src/features/themes/runtime/safeMode'
import { clearConversationScopeCache } from '../../src/features/themes/runtime/scopeCache'
import { themeRuntimeStore } from '../../src/features/themes/runtime/store'
import { resetGlobalEventsHub } from '../../src/features/realtime/globalEventsClient'
import { I18nProvider } from '../../src/i18n'

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_ROOT = path.resolve(THIS_DIR, '../..')

const CAPS = {
  shell: false,
  mcp_stdio: false,
  plugin_hooks: false,
  omniroute: false,
  host_folders: false,
  profile_files: true,
  open_in_desktop_app: false,
  ui_updater: false,
  user_admin: false,
}

function makeDoc(name: string): ThemeDocument {
  return {
    schemaVersion: 1,
    name,
    variants: {
      light: {
        palette: {
          background: '#fff0f5',
          surface: '#ffffff',
          text: '#2b0d1f',
          accent: '#c2185b',
        },
      },
      dark: {
        palette: {
          background: '#1a0b24',
          surface: '#241133',
          text: '#faf0ff',
          accent: '#d946ef',
        },
      },
    },
  }
}

function makeDetail(id: string, doc: ThemeDocument, etag: string): ThemeDetail {
  return {
    id,
    ref: `custom:${id}`,
    name: doc.name,
    author: 'Tester',
    description: '',
    variants: ['light', 'dark'],
    preview: {},
    etag,
    updated_at: '2026-12-22T00:00:00Z',
    has_draft: false,
    css: 'none',
    css_sha256: null,
    draft: null,
    theme: doc,
    assets: {},
  }
}

function makeActiveResponse(partial: Partial<ActiveThemesResponse>): ActiveThemesResponse {
  return {
    revision: partial.revision ?? 1,
    use_theme_layout: partial.use_theme_layout ?? true,
    refs: partial.refs ?? { general: null, chat: null, code: null, pulse: null },
    themes: partial.themes ?? {},
    missing: partial.missing ?? [],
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
    capabilities: CAPS,
    isAdmin: false,
    refresh: async () => {},
    signOut: async () => {},
  }
}

function jsonResp(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function resetDomAndStores(): void {
  resetSafeModeForTests()
  resetGlobalEventsHub()
  clearConversationScopeCache()
  themeRuntimeStore.resetForTests()
  clearAllThemeCaches()
  window.localStorage.clear()
  document.documentElement.removeAttribute('data-custom-theme')
  document.documentElement.removeAttribute('data-theme-scope')
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.style.removeProperty('--orin-bg-primary')
  document.documentElement.style.removeProperty('--orin-page-bg')
  document.documentElement.style.removeProperty('background-color')
  document.getElementById('orin-custom-theme')?.remove()
  document.head.innerHTML = ''
  setSessionCsrf(undefined)
}

beforeEach(() => {
  resetDomAndStores()
})

afterEach(() => {
  vi.useRealTimers()
  resetDomAndStores()
})

describe('Red Team Round 2 fixes', () => {
  it('IMPORTANTE: safe mode banner moves to top stack, can be hidden without disabling safe mode, and reopens on Ctrl+Alt+Shift+0', () => {
    const indexCss = fs.readFileSync(path.join(FRONTEND_ROOT, 'src/styles/index.css'), 'utf-8')
    expect(indexCss).toContain('.app-banner-stack')
    expect(indexCss).not.toMatch(/\.theme-recovery-banner[\s\S]*bottom:\s*22px/)

    initSafeMode(window, document)
    act(() => {
      activateSafeMode(window, document)
    })

    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeSafeModeBanner />
      </I18nProvider>,
    )

    expect(screen.getByTestId('theme-safe-mode-banner')).toBeInTheDocument()
    const hideBtn = screen.getByTestId('theme-safe-mode-hide')
    fireEvent.click(hideBtn)

    // Banner is hidden, but safe mode stays active
    expect(screen.queryByTestId('theme-safe-mode-banner')).not.toBeInTheDocument()
    expect(isSafeModeActive()).toBe(true)

    // Pressing Ctrl+Alt+Shift+0 shows the banner again
    act(() => {
      window.dispatchEvent(
        new KeyboardEvent('keydown', {
          ctrlKey: true,
          altKey: true,
          shiftKey: true,
          code: 'Digit0',
          bubbles: true,
        }),
      )
    })

    expect(screen.getByTestId('theme-safe-mode-banner')).toBeInTheDocument()
    expect(isSafeModeActive()).toBe(true)
  })

  it.each([
    ['custom:thm_general', 'thm_general'],
    ['preset:manga', null],
  ])('safe mode offers to edit the active theme only when the person owns it (%s)', (general, themeId) => {
    initSafeMode()
    activateSafeMode()
    themeRuntimeStore.syncFromServer({
      revision: 1, use_theme_layout: true, themes: {}, missing: [],
      refs: { general, chat: null, code: null, pulse: null },
    })
    render(
      <I18nProvider initialLocale="pt-BR">
        <ThemeSafeModeBanner client={new ApiClient({ baseUrl: 'http://127.0.0.1:8000' })} />
      </I18nProvider>,
    )

    const edit = screen.queryByTestId('theme-safe-mode-edit')
    if (themeId === null) {
      expect(edit).not.toBeInTheDocument()
      return
    }
    fireEvent.click(edit!)
    expect(themeEditorOpenStore.getSnapshot()?.themeId).toBe(themeId)
    expect(isSafeModeActive()).toBe(true)
    closeThemeEditor()
  })

  it('Minor 2 (retry): keeps boot pending during transient 503 theme_locked retries until last attempt or success', async () => {
    writeBootCache({
      general: { variant: 'light', bg: '#fff0f5' },
    })

    const doc = makeDoc('Rosa')
    let calls = 0
    let resolveSecond!: (resp: Response) => void
    const secondPromise = new Promise<Response>((resolve) => {
      resolveSecond = resolve
    })

    const fetchImpl = vi.fn<typeof fetch>(async () => {
      calls += 1
      if (calls === 1) {
        return jsonResp(
          { error: { code: 'theme_locked', message: 'Theme is temporarily locked' } },
          503,
        )
      }
      return secondPromise
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <SessionContext.Provider value={makeSession('user-503')}>
              <ThemeScopeBridge client={client} retryDelaysMs={[40, 80, 120]} />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    // Wait for first attempt (503) to complete
    await waitFor(() => {
      expect(calls).toBe(1)
    })
    // Must STILL be pending while waiting for retry (no premature builtin flash!)
    expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(false)

    // Wait for retry #2 to fire
    await waitFor(() => {
      expect(calls).toBe(2)
    })
    expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(false)

    // Now resolve retry #2 with the custom theme
    resolveSecond(
      jsonResp(
        makeActiveResponse({
          revision: 2,
          refs: { general: 'custom:rosa', chat: null, code: null, pulse: null },
          themes: { 'custom:rosa': makeDetail('rosa', doc, 'etag_rosa') },
        }),
      ),
    )

    await waitFor(() => {
      expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(true)
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('rosa')
    })
    act(() => { notifyUnauthenticated() })
  })

  it('Minor 2 (401/403/404): settles boot immediately without retrying on terminal status codes', async () => {
    for (const status of [401, 403, 404]) {
      resetDomAndStores()
      writeBootCache({
        general: { variant: 'light', bg: '#fff0f5' },
      })

      let calls = 0
      const fetchImpl = vi.fn<typeof fetch>(async () => {
        calls += 1
        return jsonResp({ error: { code: 'denied', message: 'nope' } }, status)
      })
      const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

      const { unmount } = render(
        <I18nProvider>
          <ThemeProvider>
            <MemoryRouter initialEntries={['/']}>
              <SessionContext.Provider value={makeSession(`user-${status}`)}>
                <ThemeScopeBridge client={client} retryDelaysMs={[20, 40, 80]} />
              </SessionContext.Provider>
            </MemoryRouter>
          </ThemeProvider>
        </I18nProvider>,
      )

      await waitFor(() => {
        expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(true)
      })
      // Give time to confirm no retry is scheduled
      await new Promise((r) => setTimeout(r, 70))
      expect(calls).toBe(1)
      unmount()
    }
  })

  it('Minor 2 (server that never answers): ends boot pending after BOOT_PENDING_MAX_MS', async () => {
    vi.useFakeTimers()
    writeBootCache({
      general: { variant: 'light', bg: '#fff0f5' },
    })
    const fetchImpl = vi.fn<typeof fetch>(() => new Promise<Response>(() => {}))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const stubEventSource = () =>
      ({
        addEventListener: () => {},
        removeEventListener: () => {},
        close: () => {},
      }) as unknown as EventSource

    const { unmount } = render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <SessionContext.Provider value={makeSession('user-hang')}>
              <ThemeScopeBridge client={client} eventSourceFactory={stubEventSource} />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )
    await act(async () => {
      await vi.advanceTimersByTimeAsync(BOOT_PENDING_MAX_MS - 100)
    })
    expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(false)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(true)
    unmount()
  })

  it('Minor 2 (cap ~6s): caps total retry wait time and settles boot once retries are exhausted', async () => {
    vi.useFakeTimers()
    writeBootCache({
      general: { variant: 'light', bg: '#fff0f5' },
    })

    let calls = 0
    const fetchImpl = vi.fn<typeof fetch>(async () => {
      calls += 1
      return jsonResp({ error: { code: 'theme_locked', message: 'busy' } }, 503)
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const stubEventSource = () =>
      ({
        addEventListener: () => {},
        removeEventListener: () => {},
        close: () => {},
      }) as unknown as EventSource

    const { unmount } = render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <SessionContext.Provider value={makeSession('user-cap')}>
              <ThemeScopeBridge
                client={client}
                retryDelaysMs={[3_000, 4_000, 5_000]}
                eventSourceFactory={stubEventSource}
              />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    // Initial attempt
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(calls).toBe(1)
    expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(false)

    // Advance 3000ms -> retry #1 fires (total elapsed 3000ms)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000)
    })
    expect(calls).toBe(2)
    expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(false)

    // Advance remaining 3000ms (total 6000ms cap) -> retry #2 fires and exhausts cap, settling boot!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000)
    })
    expect(calls).toBe(3)
    expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(true)

    // No further retries beyond 6s cap
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(calls).toBe(3)
    unmount()
  })

  it('Minor 3 (SessionGate): settles boot pending on unreachable server, mustChangePassword, and anonymous invite screens', async () => {
    const scenarios: Array<{
      name: string
      path: string
      response: Response
      expectedText: RegExp
    }> = [
      {
        name: 'server unreachable',
        path: '/',
        response: jsonResp({ error: { code: 'internal_error', message: 'down' } }, 503),
        expectedText: /could not reach|não foi possível/i,
      },
      {
        name: 'mandatory password change',
        path: '/',
        response: jsonResp({
          user: {
            user_id: 'u-pw',
            username: 'pwuser',
            display_name: 'PW User',
            role: 'member',
            active: true,
            must_change_password: true,
            created_at: 'x',
            updated_at: 'x',
            password_changed_at: null,
          },
          csrf_token: 'tok-pw',
          capabilities: CAPS,
        }),
        expectedText: /change.*password|alterar.*senha/i,
      },
      {
        name: 'anonymous invite',
        path: '/invite/invite-tok-123',
        response: jsonResp({ error: { code: 'authentication_required', message: 'anon' } }, 401),
        expectedText: /invite|convite/i,
      },
    ]

    for (const sc of scenarios) {
      resetDomAndStores()
      document.head.innerHTML = '<meta name="agentos-auth-mode" content="session">'
      writeBootCache({
        general: { variant: 'light', bg: '#fff0f5' },
      })
      expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(false)

      const fetchImpl = vi.fn<typeof fetch>(async (input) => {
        const url = String(input)
        if (url.includes('/v1/auth/me')) return sc.response.clone()
        return jsonResp({ valid: true, username: 'guest', expires_at: '2026-12-31T00:00:00Z' })
      })
      const client = new ApiClient({ fetchImpl, maxAttempts: 1, csrfToken: getSessionCsrf })

      const { unmount } = render(
        <I18nProvider initialLocale="en">
          <ThemeProvider>
            <MemoryRouter initialEntries={[sc.path]}>
              <ThemeSessionGuard />
              <SessionGate client={client}>
                <Routes>
                  <Route path="*" element={<p>authenticated-app</p>} />
                </Routes>
              </SessionGate>
            </MemoryRouter>
          </ThemeProvider>
        </I18nProvider>,
      )

      await waitFor(() => {
        expect(themeRuntimeStore.getSnapshot().bootSettled).toBe(true)
      })
      expect(screen.queryByText('authenticated-app')).not.toBeInTheDocument()
      unmount()
    }
  })

  it('Minor 5 (api/themes): preserves error {code, message} on ThemeSummary items in listThemes even when other fields are absent', async () => {
    const payload = {
      themes: [
        {
          id: 'thm_ok',
          ref: 'custom:thm_ok',
          name: 'Ok',
          author: 'A',
          description: '',
          variants: ['dark'],
          preview: {},
          etag: 'e1',
          updated_at: '2026-12-22T00:00:00Z',
          has_draft: false,
          css: 'none',
        },
        {
          id: 'thm_locked',
          error: { code: 'theme_locked', message: 'Locked by another operation' },
        },
        {
          id: 'thm_corrupted',
          ref: 'custom:thm_corrupted',
          error: { code: 'theme_corrupted', message: 'Invalid JSON on disk' },
        },
      ],
      presets: [],
      limits: { themes: 100 },
    }

    const parsed = parseThemeListResponse(payload)
    expect(parsed.themes).toHaveLength(3)
    expect(parsed.themes[0].error).toBeUndefined()
    expect(parsed.themes[1].id).toBe('thm_locked')
    expect(parsed.themes[1].ref).toBe('custom:thm_locked')
    expect(parsed.themes[1].error).toEqual({
      code: 'theme_locked',
      message: 'Locked by another operation',
    })
    expect(parsed.themes[2].id).toBe('thm_corrupted')
    expect(parsed.themes[2].error).toEqual({
      code: 'theme_corrupted',
      message: 'Invalid JSON on disk',
    })

    const fetchImpl = vi.fn<typeof fetch>(async () => jsonResp(payload))
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })
    const listed = await listThemes(client)
    expect(listed.themes[1].error?.code).toBe('theme_locked')
    expect(listed.themes[2].error?.code).toBe('theme_corrupted')
  })

  it('Minor 6 (cache compilerVersion): stores THEME_COMPILER_VERSION and ignores compiled cache from another compiler version', () => {
    const compilerVersion = (themeEngine as { THEME_COMPILER_VERSION?: number }).THEME_COMPILER_VERSION
    expect(typeof compilerVersion).toBe('number')
    expect(Number.isInteger(compilerVersion)).toBe(true)

    writeBootCache({
      general: { variant: 'dark', bg: '#1a0b24' },
    })

    writeCompiledCache({
      v: 2,
      compilerVersion: compilerVersion!,
      userId: 'user-v',
      revision: 1,
      hasAnyCustomTheme: true,
      scopes: {
        general: { kind: 'builtin', builtinRefMode: null },
      },
    } as Parameters<typeof writeCompiledCache>[0])

    const readOk = readCompiledCache('user-v') as { compilerVersion?: number } | null
    expect(readOk).not.toBeNull()
    expect(readOk?.compilerVersion).toBe(compilerVersion)

    // Simulate a compiled cache saved by an older compiler version
    const raw = JSON.parse(window.localStorage.getItem(COMPILED_CACHE_KEY)!) as Record<string, unknown>
    raw.compilerVersion = (compilerVersion ?? 1) + 999
    window.localStorage.setItem(COMPILED_CACHE_KEY, JSON.stringify(raw))

    expect(readCompiledCache('user-v')).toBeNull()
    expect(window.localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()
    // Boot cache stays intact so Stage 1 still avoids flash until /active responds
    expect(window.localStorage.getItem(BOOT_CACHE_KEY)).not.toBeNull()
    expect(readBootCache()?.scopes.general?.bg).toBe('#1a0b24')
  })
})
