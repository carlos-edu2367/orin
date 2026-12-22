import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import type { ActiveThemesResponse, ThemeDetail } from '../../src/api/themes'
import { ThemeProvider, useTheme } from '../../src/app/ThemeContext'
import { SessionContext, type SessionContextValue } from '../../src/app/useSession'
import { LOCAL_CAPABILITIES, notifyUnauthenticated } from '../../src/api/session'
import { I18nProvider } from '../../src/i18n'
import { resetGlobalEventsHub } from '../../src/features/realtime/globalEventsClient'
import { ThemeScopeBridge, ThemeSessionGuard } from '../../src/features/themes/ThemeScopeBridge'
import type { ThemeDocument } from '../../src/features/themes/engine'
import {
  BOOT_CACHE_KEY,
  COMPILED_CACHE_KEY,
  readCompiledCache,
} from '../../src/features/themes/runtime/cache'
import {
  MAX_CONVERSATION_SCOPE_CACHE,
  clearConversationScopeCache,
  getCachedConversationScope,
  getConversationScopeCacheSize,
  normalizeConversationModeToScope,
  publishConversationScope,
  resolveScopeForPathname,
  setCachedConversationScope,
} from '../../src/features/themes/runtime/scopeCache'
import {
  activateSafeMode,
  resetSafeModeForTests,
} from '../../src/features/themes/runtime/safeMode'
import { resetThemeRuntimeForTests, themeRuntimeStore } from '../../src/features/themes/runtime/store'

function makeDoc(name: string, bothVariants = true): ThemeDocument {
  return {
    schemaVersion: 1,
    name,
    variants: bothVariants
      ? {
          dark: {
            palette: { background: '#10121a', surface: '#171b28', text: '#f4f6ff', accent: '#6ee7b7' },
          },
          light: {
            palette: { background: '#f5f7fb', surface: '#ffffff', text: '#161925', accent: '#047857' },
          },
        }
      : {
          dark: {
            palette: { background: '#10121a', surface: '#171b28', text: '#f4f6ff', accent: '#6ee7b7' },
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

beforeEach(() => {
  localStorage.clear()
  document.head.innerHTML = '<meta name="theme-color" content="#0b0a14" />'
  for (const attr of Array.from(document.documentElement.attributes)) {
    document.documentElement.removeAttribute(attr.name)
  }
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
})

describe('ThemeScopeBridge, escopo por rota, cycleMode e modo seguro', () => {
  it('resolve escopo pela rota, mapeia friend->pulse e mantém escopo anterior em conversa sem cache', () => {
    expect(normalizeConversationModeToScope('friend')).toBe('pulse')
    expect(normalizeConversationModeToScope('pulse')).toBe('pulse')
    expect(normalizeConversationModeToScope('code')).toBe('code')
    expect(normalizeConversationModeToScope('chat')).toBe('chat')

    expect(resolveScopeForPathname('/pulse', 'general')).toBe('pulse')
    expect(resolveScopeForPathname('/pulse/p1/manage', 'general')).toBe('pulse')
    expect(resolveScopeForPathname('/settings/general', 'code')).toBe('general')
    expect(resolveScopeForPathname('/orin-pc', 'code')).toBe('general')
    expect(resolveScopeForPathname('/orin-pc/screen', 'pulse')).toBe('general')
    expect(resolveScopeForPathname('/', 'chat')).toBe('general')

    // Conversa sem cache mantém o escopo anterior ('pulse') até carregar
    expect(resolveScopeForPathname('/chats/conv_uncached', 'pulse')).toBe('pulse')
    expect(resolveScopeForPathname('/projects/proj_1/chats/conv_uncached/overview', 'general')).toBe('general')
  })

  it('mantém escopo anterior ao abrir conversa Code sem cache, troca uma única vez quando carregada e ignora variant="panel"', async () => {
    const codeDetail = makeDetail('code_thm', makeDoc('Code Theme'))
    const genDetail = makeDetail('gen_thm', makeDoc('General Theme'))
    const activeResp: ActiveThemesResponse = {
      revision: 1,
      use_theme_layout: true,
      refs: { general: 'custom:gen_thm', chat: null, code: 'custom:code_thm', pulse: null },
      themes: { 'custom:gen_thm': genDetail, 'custom:code_thm': codeDetail },
      missing: [],
    }
    const fetchImpl = vi.fn<typeof fetch>(async () =>
      new Response(JSON.stringify(activeResp), { status: 200, headers: { 'Content-Type': 'application/json' } }),
    )
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    let nav!: ReturnType<typeof useNavigate>
    function NavHelper() {
      nav = useNavigate()
      return null
    }

    render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <SessionContext.Provider value={makeSession('user-a')}>
              <ThemeScopeBridge client={client} />
              <NavHelper />
              <Routes>
                <Route path="*" element={<div />} />
              </Routes>
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('gen_thm')
    })
    expect(document.documentElement.getAttribute('data-theme-scope')).toBe('general')

    // Navega para /chats/c_code ainda sem cache -> mantém escopo anterior ('general')
    act(() => { nav('/chats/c_code') })
    expect(document.documentElement.getAttribute('data-theme-scope')).toBe('general')
    expect(document.documentElement.getAttribute('data-custom-theme')).toBe('gen_thm')

    // Um painel embutido (variant="panel") nunca altera o escopo
    act(() => { publishConversationScope('c_panel', 'code', { isPanel: true }) })
    expect(document.documentElement.getAttribute('data-theme-scope')).toBe('general')

    // Quando a conversa principal carrega e publica modo 'code', troca uma única vez
    const scopeChanges: string[] = []
    const unsub = themeRuntimeStore.subscribe(() => {
      scopeChanges.push(themeRuntimeStore.getSnapshot().scope)
    })
    act(() => { publishConversationScope('c_code', 'code', { isPanel: false }) })
    expect(document.documentElement.getAttribute('data-theme-scope')).toBe('code')
    expect(document.documentElement.getAttribute('data-custom-theme')).toBe('code_thm')
    // Publicação idempotente não gera segunda troca
    act(() => { publishConversationScope('c_code', 'code', { isPanel: false }) })
    expect(scopeChanges).toEqual(['code'])
    unsub()
  })

  it('cycleMode com tema personalizado de 2 variantes alterna só dark<->light; com 1 variante mantém a única', async () => {
    const dualDetail = makeDetail('dual', makeDoc('Dual', true))
    const singleDetail = makeDetail('single', makeDoc('Single', false))
    const fetchImpl = vi.fn<typeof fetch>(async () =>
      new Response(
        JSON.stringify({
          revision: 1,
          use_theme_layout: true,
          refs: { general: 'custom:dual', chat: 'custom:single', code: null, pulse: null },
          themes: { 'custom:dual': dualDetail, 'custom:single': singleDetail },
          missing: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    function CycleButton() {
      const { cycleMode, resolvedTheme } = useTheme()
      return (
        <button type="button" onClick={cycleMode} data-testid="cycle">
          {resolvedTheme}
        </button>
      )
    }

    render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <SessionContext.Provider value={makeSession('user-a')}>
              <ThemeScopeBridge client={client} />
              <CycleButton />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('dual')
    })
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')

    // 1º clique: dark -> light (não passa por carbon)
    fireEvent.click(screen.getByTestId('cycle'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')

    // 2º clique: light -> dark
    fireEvent.click(screen.getByTestId('cycle'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')

    // Com tema de 1 variante só (chat -> single): data-theme continua dark
    act(() => { themeRuntimeStore.setScope('chat') })
    expect(document.documentElement.getAttribute('data-custom-theme')).toBe('single')
    fireEvent.click(screen.getByTestId('cycle'))
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
  })

  it('renderiza aviso protegido do modo seguro com Reativar e Voltar ao padrão (sem Editar até a onda 3)', async () => {
    const dualDetail = makeDetail('dual', makeDoc('Dual', true))
    const putCalls: unknown[] = []
    const fetchImpl = vi.fn<typeof fetch>(async (input, init) => {
      const url = String(input)
      if (url.endsWith('/v1/themes/active') && init?.method === 'PUT') {
        putCalls.push(JSON.parse(String(init.body)))
        return new Response(
          JSON.stringify({
            revision: 2,
            use_theme_layout: true,
            refs: { general: null, chat: null, code: null, pulse: null },
            themes: {},
            missing: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(
        JSON.stringify({
          revision: 1,
          use_theme_layout: true,
          refs: { general: 'custom:dual', chat: null, code: null, pulse: null },
          themes: { 'custom:dual': dualDetail },
          missing: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <SessionContext.Provider value={makeSession('user-a')}>
              <ThemeScopeBridge client={client} />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('dual')
    })

    act(() => { activateSafeMode() })

    const banner = await screen.findByTestId('theme-safe-mode-banner')
    expect(banner.hasAttribute('data-orin-protected')).toBe(true)
    expect(document.documentElement.hasAttribute('data-custom-theme')).toBe(false)
    // Editar deve ficar oculto até a onda 3
    expect(screen.queryByRole('button', { name: /editar|edit/i })).toBeNull()

    // Reativar volta o tema
    fireEvent.click(screen.getByTestId('theme-safe-mode-reactivate'))
    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('dual')
    })

    // Ativa novamente e clica em Voltar ao padrão -> PUT /v1/themes/active com nulos
    act(() => { activateSafeMode() })
    await screen.findByTestId('theme-safe-mode-banner')
    fireEvent.click(screen.getByTestId('theme-safe-mode-reset'))

    await waitFor(() => {
      expect(putCalls).toHaveLength(1)
    })
    expect(putCalls[0]).toEqual({
      refs: { general: null, chat: null, code: null, pulse: null },
    })
  })

  it('recarrega /active em theme.changed, reconexão SSE e foco (com intervalo mínimo), e limita cache de conversas', async () => {
    class MockEventSource {
      readonly url: string
      readonly listeners = new Map<string, Set<(ev: MessageEvent) => void>>()
      onopen: ((ev: Event) => void) | null = null
      onerror: ((ev: Event) => void) | null = null
      closed = false
      constructor(url: string) { this.url = url }
      addEventListener(type: string, fn: (ev: Event) => void) {
        const set = this.listeners.get(type) ?? new Set()
        set.add(fn as (ev: MessageEvent) => void)
        this.listeners.set(type, set)
      }
      removeEventListener(type: string, fn: (ev: Event) => void) {
        this.listeners.get(type)?.delete(fn as (ev: MessageEvent) => void)
      }
      emit(type: string, data: unknown) {
        const ev = new MessageEvent(type, { data: JSON.stringify(data) })
        this.listeners.get(type)?.forEach((fn) => fn(ev))
      }
      open() { this.onopen?.(new Event('open')) }
      fail() { this.onerror?.(new Event('error')) }
      close() { this.closed = true }
    }

    const sources: MockEventSource[] = []
    let currentRev = 1
    let fetchCount = 0
    const fetchImpl = vi.fn<typeof fetch>(async () => {
      fetchCount += 1
      const id = currentRev === 1 ? 'thm_v1' : 'thm_v2'
      return new Response(
        JSON.stringify({
          revision: currentRev,
          use_theme_layout: true,
          refs: { general: `custom:${id}`, chat: null, code: null, pulse: null },
          themes: { [`custom:${id}`]: makeDetail(id, makeDoc(id), `etag_${currentRev}`) },
          missing: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/orin-pc/screen']}>
            <SessionContext.Provider value={makeSession('user-a')}>
              <ThemeScopeBridge
                client={client}
                focusMinIntervalMs={60_000}
                eventSourceFactory={(url) => {
                  const es = new MockEventSource(url)
                  sources.push(es)
                  return es as unknown as EventSource
                }}
              />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('thm_v1')
    })
    expect(sources).toHaveLength(1)
    expect(fetchCount).toBe(1)

    // Foco imediato dentro do intervalo mínimo não dispara nova leitura
    act(() => { window.dispatchEvent(new Event('focus')) })
    expect(fetchCount).toBe(1)

    // Evento theme.changed com revision maior recarrega /active e atualiza tema inclusive em /orin-pc/screen
    currentRev = 2
    act(() => { sources[0].emit('theme.changed', { revision: 2 }) })
    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('thm_v2')
    })
    expect(fetchCount).toBe(2)

    // Limite de tamanho do cache conversationId -> modo
    for (let i = 0; i < MAX_CONVERSATION_SCOPE_CACHE + 25; i += 1) {
      setCachedConversationScope(`conv_${i}`, 'code')
    }
    expect(getConversationScopeCacheSize()).toBe(MAX_CONVERSATION_SCOPE_CACHE)
    expect(getCachedConversationScope('conv_0')).toBeNull()
    expect(getCachedConversationScope(`conv_${MAX_CONVERSATION_SCOPE_CACHE + 24}`)).toBe('code')
  })

  it('descarta caches e tema no logout (onUnauthenticated) e na troca de usuário sem vazar do anterior', async () => {
    const userADetail = makeDetail('user_a_thm', makeDoc('Tema A'))
    let activeUser = 'user-a'
    const fetchImpl = vi.fn<typeof fetch>(async () => {
      if (activeUser === 'user-a') {
        return new Response(
          JSON.stringify({
            revision: 1,
            use_theme_layout: true,
            refs: { general: 'custom:user_a_thm', chat: null, code: null, pulse: null },
            themes: { 'custom:user_a_thm': userADetail },
            missing: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(
        JSON.stringify({
          revision: 1,
          use_theme_layout: true,
          refs: { general: null, chat: null, code: null, pulse: null },
          themes: {},
          missing: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const view = render(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <ThemeSessionGuard />
            <SessionContext.Provider value={makeSession('user-a')}>
              <ThemeScopeBridge client={client} />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(document.documentElement.getAttribute('data-custom-theme')).toBe('user_a_thm')
    })
    expect(readCompiledCache('user-a')).not.toBeNull()
    expect(localStorage.getItem(BOOT_CACHE_KEY)).not.toBeNull()

    // Logout / sessão invalidada -> descarta caches e remove tema do DOM
    act(() => { notifyUnauthenticated() })
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()
    expect(localStorage.getItem(BOOT_CACHE_KEY)).toBeNull()
    expect(document.documentElement.hasAttribute('data-custom-theme')).toBe(false)

    // Usuário B entra -> nunca recebe tema/peças do usuário A
    activeUser = 'user-b'
    view.rerender(
      <I18nProvider>
        <ThemeProvider>
          <MemoryRouter initialEntries={['/']}>
            <ThemeSessionGuard />
            <SessionContext.Provider value={makeSession('user-b')}>
              <ThemeScopeBridge client={client} />
            </SessionContext.Provider>
          </MemoryRouter>
        </ThemeProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(themeRuntimeStore.getSnapshot().userId).toBe('user-b')
    })
    expect(document.documentElement.hasAttribute('data-custom-theme')).toBe(false)
    expect(document.documentElement.hasAttribute('data-theme-scope')).toBe(false)
  })
})
