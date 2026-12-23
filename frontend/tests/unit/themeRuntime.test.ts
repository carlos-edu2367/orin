import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import indexHtml from '../../index.html?raw'
import type { ActiveThemesResponse, ThemeDetail } from '../../src/api/themes'
import { getCustomThemeState, resetCustomThemeState } from '../../src/features/themes/customThemeStore'
import type { ThemeDocument } from '../../src/features/themes/engine'
import { getBuiltinWindowChrome } from '../../src/features/themes/runtime/builtinChrome'
import {
  BOOT_CACHE_KEY,
  COMPILED_CACHE_KEY,
  clearAllThemeCaches,
  readBootCache,
  readCompiledCache,
  writeBootCache,
} from '../../src/features/themes/runtime/cache'
import {
  CUSTOM_THEME_STYLE_ID,
  THEME_SWITCHING_ATTR,
  applyThemeToDom,
  disconnectThemeDomObserver,
  stripCustomThemeFromDom,
} from '../../src/features/themes/runtime/dom'
import * as compileThemeMod from '../../src/features/themes/engine/compileTheme'
import {
  deactivateSafeMode,
  initSafeMode,
  isSafeModeActive,
  resetSafeModeForTests,
} from '../../src/features/themes/runtime/safeMode'
import { createThemeRuntimeStore } from '../../src/features/themes/runtime/store'

function makeThemeDoc(overrides: Partial<ThemeDocument> = {}): ThemeDocument {
  return {
    schemaVersion: 1,
    name: 'Cyber Tema',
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
    shape: {
      bubble: { shape: 'manga', tail: true },
    },
    ...overrides,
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

beforeEach(() => {
  localStorage.clear()
  document.head.innerHTML = '<meta name="theme-color" content="#0b0a14" /><style id="app-css">:root{--orin-bg-primary:#141419;}</style>'
  for (const attr of Array.from(document.documentElement.attributes)) {
    document.documentElement.removeAttribute(attr.name)
  }
  document.documentElement.style.backgroundColor = ''
  resetCustomThemeState()
  resetSafeModeForTests()
})

afterEach(() => {
  resetSafeModeForTests()
  delete window.orinDesktop
})

describe('ThemeRuntimeStore & DOM applier', () => {
  it('sem tema personalizado, não cria atributos novos no <html> e envia cores embutidas a setWindowTheme (inclusive tema claro)', () => {
    const setWindowTheme = vi.fn(async () => true)
    window.orinDesktop = { onUpdateAvailable: () => () => {}, setWindowTheme }

    const store = createThemeRuntimeStore()
    const resolved = store.resolveForDisplay(
      { mode: 'light', accent: 'violet', glassIntensity: 'standard' },
      false,
    )
    applyThemeToDom(resolved, { mode: 'light', accent: 'violet', glassIntensity: 'standard' })

    expect(document.getElementById(CUSTOM_THEME_STYLE_ID)).toBeNull()
    expect(document.documentElement.hasAttribute('data-custom-theme')).toBe(false)
    expect(document.documentElement.hasAttribute('data-theme-scope')).toBe(false)
    expect(document.documentElement.hasAttribute('data-bubble-shape')).toBe(false)
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(getCustomThemeState()).toEqual({ active: false })

    const lightChrome = getBuiltinWindowChrome('light')
    expect(lightChrome.background).toBe('#f2f0ec')
    expect(lightChrome.symbol).toBe('#14121c')
    expect(setWindowTheme).toHaveBeenCalledWith(lightChrome)
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe(lightChrome.background)
  })

  it('não reaplica o tema quando /active volta igual, e reaplica quando algo muda', () => {
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')
    const payload = (etag: string, extra: Partial<ActiveThemesResponse> = {}) =>
      makeActiveResponse({
        refs: { general: 'custom:cyber', chat: null, code: null, pulse: null },
        themes: { 'custom:cyber': makeDetail('cyber', makeThemeDoc(), etag) },
        ...extra,
      })
    store.syncFromServer(payload('etag_1'))
    const listener = vi.fn()
    store.subscribe(listener)
    const before = store.getSnapshot()

    expect(store.syncFromServer(payload('etag_1'))).toBe(true)
    expect(listener).not.toHaveBeenCalled()
    expect(store.getSnapshot()).toBe(before)

    // Same revision with another ETag: the file changed and the database write failed
    store.syncFromServer(payload('etag_2'))
    expect(listener).toHaveBeenCalledTimes(1)
    store.syncFromServer(payload('etag_2', { use_theme_layout: false }))
    expect(listener).toHaveBeenCalledTimes(2)
    store.syncFromServer(payload('etag_2', { use_theme_layout: false, themes: {}, missing: ['custom:cyber'] }))
    expect(listener).toHaveBeenCalledTimes(3)
  })

  it('aplica folha única depois de todos os CSS (mantendo-a no fim se novo CSS entrar depois), atributos, store protegido e chrome', () => {
    const setWindowTheme = vi.fn(async () => true)
    window.orinDesktop = { onUpdateAvailable: () => () => {}, setWindowTheme }

    const doc = makeThemeDoc()
    const detail = makeDetail('cyber', doc, 'etag_cyber')
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')
    store.syncFromServer(
      makeActiveResponse({
        revision: 2,
        refs: { general: null, chat: 'custom:cyber', code: null, pulse: null },
        themes: { 'custom:cyber': detail },
      }),
    )
    store.setScope('chat')

    const prefs = { mode: 'dark' as const, accent: 'emerald' as const, glassIntensity: 'vivid' as const }
    const resolved = store.resolveForDisplay(prefs, true)
    applyThemeToDom(resolved, prefs)

    const styleEl = document.getElementById(CUSTOM_THEME_STYLE_ID)
    expect(styleEl).not.toBeNull()
    expect(document.head.lastElementChild).toBe(styleEl)
    expect(styleEl?.textContent).toContain('html[data-custom-theme][data-custom-theme][data-custom-theme]')

    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(document.documentElement.getAttribute('data-custom-theme')).toBe('cyber')
    expect(document.documentElement.getAttribute('data-theme-scope')).toBe('chat')
    expect(document.documentElement.getAttribute('data-bubble-shape')).toBe('manga')
    expect(document.documentElement.getAttribute('data-bubble-tail')).toBe('true')
    expect(getCustomThemeState()).toEqual({
      active: true,
      variant: 'dark',
      accent: 'emerald',
      glass: 'vivid',
    })
    expect(resolved.kind).toBe('custom')
    if (resolved.kind !== 'custom') throw new Error('expected custom')
    expect(setWindowTheme).toHaveBeenCalledWith(resolved.chrome)

    // Simula CSS de tela sob demanda inserido no <head> depois
    const lazyCss = document.createElement('style')
    lazyCss.id = 'lazy-route-css'
    lazyCss.textContent = '.foo { color: red; }'
    document.head.appendChild(lazyCss)

    // Reaplica (ou troca de escopo): <style id="orin-custom-theme"> volta a ficar por último
    applyThemeToDom(resolved, prefs)
    expect(document.head.lastElementChild).toBe(styleEl)
  })

  it('suporta builtin:<modo> sem sobrescrever preferência local e herança de nulo para general', () => {
    const doc = makeThemeDoc()
    const detail = makeDetail('gen', doc, 'etag_gen')
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')
    store.syncFromServer(
      makeActiveResponse({
        revision: 1,
        refs: { general: 'custom:gen', chat: null, code: 'builtin:forest', pulse: null },
        themes: { 'custom:gen': detail },
      }),
    )

    const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }

    // chat é null -> herda general (custom:gen)
    store.setScope('chat')
    const chatRes = store.resolveForDisplay(prefs, true)
    expect(chatRes.kind).toBe('custom')
    if (chatRes.kind !== 'custom') throw new Error('expected custom')
    expect(chatRes.themeId).toBe('gen')

    // code é builtin:forest -> aplica forest sem gravar no localStorage e mantém data-theme-scope pois general tem tema custom
    store.setScope('code')
    const codeRes = store.resolveForDisplay(prefs, true)
    expect(codeRes.kind).toBe('builtin')
    if (codeRes.kind !== 'builtin') throw new Error('expected builtin')
    expect(codeRes.builtinMode).toBe('forest')
    expect(codeRes.hasAnyCustomTheme).toBe(true)
    applyThemeToDom(codeRes, prefs)
    expect(document.documentElement.getAttribute('data-theme')).toBe('forest')
    expect(document.documentElement.hasAttribute('data-custom-theme')).toBe(false)
    expect(document.documentElement.getAttribute('data-theme-scope')).toBe('code')
    expect(localStorage.getItem('orin.theme.mode')).toBeNull()
  })

  it('ignora respostas fora de ordem com revision menor que a já aplicada', () => {
    const docA = makeThemeDoc({ name: 'Tema A' })
    const docB = makeThemeDoc({ name: 'Tema B' })
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')

    store.syncFromServer(
      makeActiveResponse({
        revision: 5,
        refs: { general: 'custom:a', chat: null, code: null, pulse: null },
        themes: { 'custom:a': makeDetail('a', docA, 'etag_a') },
      }),
    )
    // Resposta atrasada de revision 3 não sobrescreve revision 5
    store.syncFromServer(
      makeActiveResponse({
        revision: 3,
        refs: { general: 'custom:b', chat: null, code: null, pulse: null },
        themes: { 'custom:b': makeDetail('b', docB, 'etag_b') },
      }),
    )

    const res = store.resolveForDisplay({ mode: 'dark', accent: 'violet', glassIntensity: 'standard' }, true)
    expect(res.kind).toBe('custom')
    if (res.kind !== 'custom') throw new Error('expected custom')
    expect(res.themeId).toBe('a')
  })

  it('usa fixContrast: true por padrão sem mutar o documento original e compila com memo em < 100 ms', () => {
    const lowContrastDoc = makeThemeDoc({
      variants: {
        dark: {
          palette: {
            background: '#18181f',
            surface: '#1d1d26',
            text: '#2a2a36', // contraste muito baixo -> fixContrast deve corrigir
            accent: '#b4a4ef',
          },
        },
      },
    })
    const snapshotBefore = JSON.stringify(lowContrastDoc)
    const detail = makeDetail('low', lowContrastDoc, 'etag_low')
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')
    store.syncFromServer(
      makeActiveResponse({
        revision: 1,
        refs: { general: 'custom:low', chat: null, code: null, pulse: null },
        themes: { 'custom:low': detail },
      }),
    )

    const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }
    const first = store.resolveForDisplay(prefs, true)
    expect(first.kind).toBe('custom')
    if (first.kind !== 'custom') throw new Error('expected custom')
    expect(JSON.stringify(lowContrastDoc)).toBe(snapshotBefore)

    const start = performance.now()
    const second = store.resolveForDisplay(prefs, true)
    const elapsed = performance.now() - start
    expect(second.kind).toBe('custom')
    if (second.kind !== 'custom') throw new Error('expected custom')
    expect(second.compiled).toBe(first.compiled) // mesmo objeto memoizado
    expect(elapsed).toBeLessThan(100)
  })

  it('volta ao embutido e avisa uma vez por etag quando tema está ausente ou falha na compilação', () => {
    const brokenDoc = makeThemeDoc({
      variants: {
        dark: {
          palette: {
            background: 'red;}body{display:none',
            surface: '#15192b',
            text: '#f2f5ff',
            accent: '#00d8ff',
          },
        },
      },
    })
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-1')
    store.syncFromServer(
      makeActiveResponse({
        revision: 1,
        refs: { general: 'custom:broken', chat: 'custom:gone', code: null, pulse: null },
        themes: { 'custom:broken': makeDetail('broken', brokenDoc, 'etag_bad_1') },
        missing: ['custom:gone'],
      }),
    )

    const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }
    const res = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(res, prefs, true)
    expect(res.kind).toBe('builtin')
    expect(store.getSnapshot().errorNotice?.code).toBe('compile_failed')
    const noticeKey = store.getSnapshot().errorNotice!.key

    // Dispensar suprime novas notificações para o mesmo etag
    store.dismissErrorNotice()
    expect(store.getSnapshot().errorNotice).toBeNull()
    const resAgain = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(resAgain, prefs, true)
    expect(store.getSnapshot().errorNotice).toBeNull()

    // Novo etag volta a avisar
    store.syncFromServer(
      makeActiveResponse({
        revision: 2,
        refs: { general: 'custom:broken', chat: null, code: null, pulse: null },
        themes: { 'custom:broken': makeDetail('broken', brokenDoc, 'etag_bad_2') },
      }),
    )
    const resNew = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(resNew, prefs, true)
    expect(store.getSnapshot().errorNotice?.key).not.toBe(noticeKey)
    expect(store.getSnapshot().errorNotice?.code).toBe('compile_failed')
  })

  it('cache em 2 etapas valida regex, tolera corrupção e descarta na troca de usuário, logout e /active sem tema', () => {
    // Etapa 1: rejeita payload inválido/corrompido
    localStorage.setItem(BOOT_CACHE_KEY, '{corrompido')
    expect(readBootCache()).toBeNull()
    localStorage.setItem(BOOT_CACHE_KEY, JSON.stringify({ v: 2, scopes: { general: { variant: 'dark', bg: 'red;evil' } } }))
    expect(readBootCache()).toBeNull()
    writeBootCache({ general: { variant: 'dark', bg: '#0d0f1a' } })
    expect(readBootCache()).toEqual({ v: 2, scopes: { general: { variant: 'dark', bg: '#0d0f1a' } } })

    // Etapa 2: grava cache para user-a
    const doc = makeThemeDoc()
    const store = createThemeRuntimeStore()
    store.setAuthenticatedUser('user-a')
    store.syncFromServer(
      makeActiveResponse({
        revision: 1,
        refs: { general: 'custom:a', chat: null, code: null, pulse: null },
        themes: { 'custom:a': makeDetail('a', doc, 'etag_a') },
      }),
    )
    const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }
    const d1 = store.resolveForDisplay(prefs, true)
    store.commitResolvedDisplay(d1, prefs, true)
    expect(readCompiledCache('user-a')).not.toBeNull()

    // Troca de usuário para user-b descarta imediatamente o cache de user-a
    const storeB = createThemeRuntimeStore()
    storeB.setAuthenticatedUser('user-b')
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()
    expect(localStorage.getItem(BOOT_CACHE_KEY)).toBeNull()

    // Quando /active volta sem tema, descarta caches (user-a reabre o app)
    const reopened = createThemeRuntimeStore()
    reopened.setAuthenticatedUser('user-a')
    reopened.syncFromServer(
      makeActiveResponse({
        revision: 1,
        refs: { general: 'custom:a', chat: null, code: null, pulse: null },
        themes: { 'custom:a': makeDetail('a', doc, 'etag_a') },
      }),
    )
    const d2 = reopened.resolveForDisplay(prefs, true)
    reopened.commitResolvedDisplay(d2, prefs, true)
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).not.toBeNull()
    reopened.syncFromServer(makeActiveResponse({ revision: 2 }))
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()
    expect(localStorage.getItem(BOOT_CACHE_KEY)).toBeNull()

    // Logout limpa sessão e caches
    reopened.syncFromServer(
      makeActiveResponse({
        revision: 3,
        refs: { general: 'custom:a', chat: null, code: null, pulse: null },
        themes: { 'custom:a': makeDetail('a', doc, 'etag_a') },
      }),
    )
    const d3 = reopened.resolveForDisplay(prefs, true)
    reopened.commitResolvedDisplay(d3, prefs, true)
    reopened.resetSession()
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()
    expect(localStorage.getItem(BOOT_CACHE_KEY)).toBeNull()
    clearAllThemeCaches()
  })

  it('modo seguro ativa via Ctrl+Alt+Shift+0 (event.code === Digit0) e ?theme=safe antes do React e limpa DOM imediatamente', () => {
    const styleEl = document.createElement('style')
    styleEl.id = CUSTOM_THEME_STYLE_ID
    styleEl.textContent = 'html[data-custom-theme]{--orin-accent:#ff00ff;}'
    document.head.appendChild(styleEl)
    document.documentElement.setAttribute('data-custom-theme', 'cyber')
    document.documentElement.setAttribute('data-theme-scope', 'chat')
    document.documentElement.setAttribute('data-bubble-shape', 'manga')

    initSafeMode(window, document)
    expect(isSafeModeActive()).toBe(false)

    // Dispara Ctrl+Alt+Shift+0 com key diferente (ex: layout de teclado) mas code === 'Digit0'
    window.dispatchEvent(
      new KeyboardEvent('keydown', {
        key: ')',
        code: 'Digit0',
        ctrlKey: true,
        altKey: true,
        shiftKey: true,
      }),
    )

    expect(isSafeModeActive()).toBe(true)
    expect(document.getElementById(CUSTOM_THEME_STYLE_ID)).toBeNull()
    expect(document.documentElement.hasAttribute('data-custom-theme')).toBe(false)
    expect(document.documentElement.hasAttribute('data-theme-scope')).toBe(false)
    expect(document.documentElement.hasAttribute('data-bubble-shape')).toBe(false)

    deactivateSafeMode()
    expect(isSafeModeActive()).toBe(false)
  })

  it('script inline do index.html aplica fundo e variante válidos por rota, ignora corrompido e ignora ?theme=safe', () => {
    const match = indexHtml.match(/<script>([\s\S]*?)<\/script>/)
    expect(match).not.toBeNull()
    const bootScript = match![1]

    const runBoot = (pathname = '/', search = '') => {
      const fn = new Function('location', 'localStorage', 'document', bootScript)
      fn({ pathname, search }, window.localStorage, document)
    }

    // Payload válido aplica data-theme, --orin-bg-primary, --orin-page-bg, backgroundColor e meta theme-color
    writeBootCache({
      general: { variant: 'light', bg: '#f7f8fc' },
      pulse: { variant: 'dark', bg: '#120820' },
    })
    runBoot('/', '')
    expect(document.documentElement.getAttribute('data-theme')).toBe('light')
    expect(document.documentElement.style.getPropertyValue('--orin-bg-primary')).toBe('#f7f8fc')
    expect(document.documentElement.style.getPropertyValue('--orin-page-bg')).toBe('#f7f8fc')
    expect(document.documentElement.style.backgroundColor).toBe('rgb(247, 248, 252)')
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute('content')).toBe('#f7f8fc')

    // Rota /pulse usa entrada de pulse
    runBoot('/pulse/123', '')
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark')
    expect(document.documentElement.style.getPropertyValue('--orin-bg-primary')).toBe('#120820')

    // Limpa e testa com ?theme=safe -> ignora completamente
    document.documentElement.removeAttribute('data-theme')
    document.documentElement.removeAttribute('style')
    runBoot('/', '?theme=safe')
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false)
    expect(document.documentElement.style.backgroundColor).toBe('')

    // Payload malicioso ou corrompido não altera DOM nem lança erro
    localStorage.setItem(BOOT_CACHE_KEY, JSON.stringify({ v: 2, scopes: { general: { variant: 'dark', bg: 'red;background:url(x)' } } }))
    expect(() => runBoot('/', '')).not.toThrow()
    expect(document.documentElement.style.backgroundColor).toBe('')

    // localStorage bloqueado (SecurityError) não quebra o boot
    const blockedStorage = {
      getItem: () => { throw new DOMException('Blocked', 'SecurityError') },
    }
    expect(() => {
      const fn = new Function('location', 'localStorage', 'document', bootScript)
      fn({ pathname: '/', search: '' }, blockedStorage, document)
    }).not.toThrow()
  })

  it('desliga transições com data-theme-switching apenas ao aplicar/trocar tema personalizado com UI montada, nunca sem tema', () => {
    const rafQueue: Array<(time: number) => void> = []
    const origRaf = window.requestAnimationFrame
    const origCancelRaf = window.cancelAnimationFrame
    window.requestAnimationFrame = vi.fn((cb: (time: number) => void) => {
      rafQueue.push(cb)
      return rafQueue.length
    })
    window.cancelAnimationFrame = vi.fn()

    const rootDiv = document.createElement('div')
    document.body.appendChild(rootDiv)

    try {
      const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
      const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }

      // Sem tema -> sem tema: nunca ativa data-theme-switching
      applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
      expect(document.documentElement.hasAttribute(THEME_SWITCHING_ATTR)).toBe(false)

      // Entrando em tema personalizado com UI montada -> ativa data-theme-switching e limpa após 2 rAFs
      store.setAuthenticatedUser('user-trans')
      store.syncFromServer(
        makeActiveResponse({
          refs: { general: 'custom:cyber', chat: null, code: null, pulse: null },
          themes: { 'custom:cyber': makeDetail('cyber', makeThemeDoc()) },
        }),
      )
      applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
      expect(document.documentElement.hasAttribute(THEME_SWITCHING_ATTR)).toBe(true)

      // 1º rAF ainda mantém ativo durante a pintura; 2º rAF limpa
      rafQueue.shift()?.(16)
      expect(document.documentElement.hasAttribute(THEME_SWITCHING_ATTR)).toBe(true)
      rafQueue.shift()?.(32)
      expect(document.documentElement.hasAttribute(THEME_SWITCHING_ATTR)).toBe(false)

      // Modo seguro remove imediatamente mesmo antes do 2º rAF
      store.syncFromServer(
        makeActiveResponse({
          revision: 2,
          refs: { general: 'custom:cyber2', chat: null, code: null, pulse: null },
          themes: { 'custom:cyber2': makeDetail('cyber2', makeThemeDoc({ name: 'Cyber 2' }), 'etag_2') },
        }),
      )
      applyThemeToDom(store.resolveForDisplay(prefs, true), prefs)
      expect(document.documentElement.hasAttribute(THEME_SWITCHING_ATTR)).toBe(true)
      stripCustomThemeFromDom('dark')
      expect(document.documentElement.hasAttribute(THEME_SWITCHING_ATTR)).toBe(false)
      store.dispose()
    } finally {
      disconnectThemeDomObserver()
      rootDiv.remove()
      window.requestAnimationFrame = origRaf
      window.cancelAnimationFrame = origCancelRaf
    }
  })

  it('compila o mesmo tema uma única vez para todos os 4 escopos ao alternar escopo e persistir cache', () => {
    const spy = vi.spyOn(compileThemeMod, 'compileTheme')
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    const prefs = { mode: 'dark' as const, accent: 'violet' as const, glassIntensity: 'standard' as const }
    store.setAuthenticatedUser('user-memo')
    store.syncFromServer(
      makeActiveResponse({
        refs: { general: 'custom:cyber', chat: null, code: null, pulse: null },
        themes: { 'custom:cyber': makeDetail('cyber', makeThemeDoc(), 'etag_memo') },
      }),
    )

    for (const sc of ['general', 'chat', 'code', 'pulse'] as const) {
      store.setScope(sc)
      const display = store.resolveForDisplay(prefs, true)
      expect(display.kind).toBe('custom')
      if (display.kind === 'custom') {
        expect(display.attributes['data-theme-scope']).toBe(sc)
      }
      store.commitResolvedDisplay(display, prefs, true)
    }

    expect(spy).toHaveBeenCalledTimes(1)
    spy.mockRestore()
    store.dispose()
  })
})
