import { act, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import type { ActiveThemesResponse, ThemeDetail } from '../../src/api/themes'
import { CHAT_WIDTH_KEY, ThemeProvider } from '../../src/app/ThemeContext'
import { WorkspaceShell } from '../../src/app/WorkspaceShell'
import { PaneSplitter } from '../../src/features/conversations/PaneSplitter'
import type { ThemePreview } from '../../src/features/themes/editor/contract'
import * as compileThemeMod from '../../src/features/themes/engine/compileTheme'
import { LAYOUT_ATTR_NAMES, composeLayout, extractShellGeometryCss } from '../../src/features/themes/engine/layout'
import type { ThemeDocument, ThemeLayout } from '../../src/features/themes/engine/types'
import {
  BOOT_CACHE_KEY,
  COMPILED_CACHE_KEY,
  COMPILED_CACHE_VERSION,
  clearAllThemeCaches,
  readBootCache,
  readCompiledCache,
} from '../../src/features/themes/runtime/cache'
import {
  SHELL_LOCK_ATTR,
  SHELL_THEME_STYLE_ID,
  applyThemeToDom,
  disconnectThemeDomObserver,
  stripCustomThemeFromDom,
  type BuiltinThemePrefs,
} from '../../src/features/themes/runtime/dom'
import { activateSafeMode, resetSafeModeForTests } from '../../src/features/themes/runtime/safeMode'
import {
  createThemeRuntimeStore,
  resetThemeRuntimeForTests,
  themeRuntimeStore,
} from '../../src/features/themes/runtime/store'

const DEFAULT_PREFS: BuiltinThemePrefs = {
  mode: 'dark',
  accent: 'violet',
  glassIntensity: 'standard',
}

function makeThemeDoc(name: string, layout?: ThemeLayout, accent = '#ff5fa8'): ThemeDocument {
  return {
    schemaVersion: 1,
    name,
    variants: {
      dark: {
        palette: {
          background: '#161124',
          surface: '#211936',
          text: '#f5effc',
          accent,
        },
      },
      light: {
        palette: {
          background: '#faf6ff',
          surface: '#ffffff',
          text: '#1f1630',
          accent,
        },
      },
    },
    ...(layout ? { layout } : {}),
  }
}

function makeDetail(id: string, doc: ThemeDocument, etag = 'a'.repeat(64)): ThemeDetail {
  return {
    id,
    ref: `custom:${id}`,
    name: doc.name,
    author: '',
    description: '',
    variants: Object.keys(doc.variants) as ('dark' | 'light')[],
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

function createStubClient(): ApiClient {
  const fetchImpl = vi.fn<typeof fetch>(async () => {
    return new Response(JSON.stringify({ items: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })
  })
  return new ApiClient({ fetchImpl, maxAttempts: 1 })
}

beforeEach(() => {
  localStorage.clear()
  clearAllThemeCaches()
  resetSafeModeForTests()
  resetThemeRuntimeForTests()
  disconnectThemeDomObserver()
  document.documentElement.removeAttribute('style')
  for (const attr of Array.from(document.documentElement.attributes)) {
    document.documentElement.removeAttribute(attr.name)
  }
  document.getElementById('orin-custom-theme')?.remove()
  document.getElementById(SHELL_THEME_STYLE_ID)?.remove()
})

afterEach(() => {
  resetSafeModeForTests()
  resetThemeRuntimeForTests()
  disconnectThemeDomObserver()
  vi.restoreAllMocks()
})

describe('composeLayout (engine/layout.ts)', () => {
  it('emits only non-default data-layout-* attributes and tracks sidebarInitial and composerWidth', () => {
    const defaults = composeLayout({
      general: {
        sidebar: { side: 'left', style: 'docked', initial: 'open' },
        header: 'normal',
        density: 'normal',
        composer: { style: 'docked' },
        codePanel: 'right',
      },
    })
    expect(defaults.attributes).toEqual({})
    expect(defaults.sidebarInitial).toBe('open')
    expect(defaults.composerWidth).toBeNull()

    const custom = composeLayout({
      general: {
        sidebar: { side: 'right', style: 'floating', initial: 'collapsed' },
        header: 'compact',
        density: 'compact',
        composer: { style: 'floating', width: 'narrow' },
        codePanel: 'left',
      },
    })
    expect(custom.attributes).toEqual({
      'data-layout-sidebar-side': 'right',
      'data-layout-sidebar-style': 'floating',
      'data-layout-header': 'compact',
      'data-layout-density': 'compact',
      'data-layout-composer': 'floating',
      'data-layout-composer-width': 'narrow',
      'data-layout-code-panel': 'left',
    })
    expect(custom.sidebarInitial).toBe('collapsed')
    expect(custom.composerWidth).toBe('narrow')
    expect(LAYOUT_ATTR_NAMES).toHaveLength(7)
  })

  it('composes sidebar/header/density only from general, composer from currentScope->general, and codePanel from codeScope->general', () => {
    const composed = composeLayout({
      general: {
        sidebar: { side: 'right', style: 'floating', initial: 'collapsed' },
        header: 'compact',
        density: 'comfortable',
        composer: { style: 'floating', width: 'wide' },
        codePanel: 'right',
      },
      currentScope: {
        // Must be ignored because only general controls sidebar/header/density
        sidebar: { side: 'left', style: 'docked', initial: 'open' },
        header: 'normal',
        density: 'compact',
        composer: { width: 'full' },
        codePanel: 'left',
      },
      codeScope: {
        sidebar: { side: 'left' },
        codePanel: 'left',
      },
    })

    expect(composed.attributes).toEqual({
      'data-layout-sidebar-side': 'right',
      'data-layout-sidebar-style': 'floating',
      'data-layout-header': 'compact',
      'data-layout-density': 'comfortable',
      'data-layout-composer': 'floating',
      'data-layout-composer-width': 'full',
      'data-layout-code-panel': 'left',
    })
    expect(composed.sidebarInitial).toBe('collapsed')
    expect(composed.composerWidth).toBe('full')
  })

  it('returns empty layout when disabled', () => {
    const composed = composeLayout({
      enabled: false,
      general: {
        sidebar: { side: 'right', style: 'floating', initial: 'collapsed' },
        header: 'compact',
        density: 'compact',
        composer: { style: 'floating', width: 'full' },
        codePanel: 'left',
      },
    })
    expect(composed).toEqual({ attributes: {}, sidebarInitial: null, composerWidth: null })
  })
})

describe('ThemeRuntimeStore layout composition, use_theme_layout, safe mode, and cache v3', () => {
  it('keeps general layout active even when current scope uses builtin:<mode>, and respects use_theme_layout=false', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    store.setAuthenticatedUser('user-layout')

    const generalDetail = makeDetail(
      'thm_gen',
      makeThemeDoc('General', {
        sidebar: { side: 'right', style: 'floating' },
        header: 'compact',
        density: 'compact',
        composer: { style: 'floating', width: 'wide' },
      }),
      '1'.repeat(64),
    )
    const codeDetail = makeDetail(
      'thm_code',
      makeThemeDoc(
        'Code',
        {
          sidebar: { side: 'left', style: 'docked' },
          header: 'normal',
          composer: { style: 'docked', width: 'full' },
          codePanel: 'left',
        },
        '#38bdf8',
      ),
      '2'.repeat(64),
    )

    const payload: ActiveThemesResponse = {
      revision: 1,
      use_theme_layout: true,
      refs: {
        general: 'custom:thm_gen',
        chat: 'builtin:dark',
        code: 'custom:thm_code',
        pulse: null,
      },
      themes: {
        'custom:thm_gen': generalDetail,
        'custom:thm_code': codeDetail,
      },
      missing: [],
    }
    store.syncFromServer(payload)

    // Chat uses builtin:dark, so kind === 'builtin', yet general layout still applies!
    store.setScope('chat')
    const chatDisplay = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(chatDisplay.kind).toBe('builtin')
    if (chatDisplay.kind === 'builtin') {
      expect(chatDisplay.layout.attributes).toEqual({
        'data-layout-sidebar-side': 'right',
        'data-layout-sidebar-style': 'floating',
        'data-layout-header': 'compact',
        'data-layout-density': 'compact',
        'data-layout-composer': 'floating',
        'data-layout-composer-width': 'wide',
        'data-layout-code-panel': 'left',
      })
    }
    applyThemeToDom(chatDisplay, DEFAULT_PREFS)
    expect(document.documentElement.getAttribute('data-custom-theme')).toBeNull()
    expect(document.documentElement.getAttribute('data-layout-sidebar-side')).toBe('right')
    expect(document.documentElement.getAttribute('data-layout-header')).toBe('compact')

    // Code scope keeps general sidebar/header/density, uses code composer (docked + full) and codePanel (left)
    store.setScope('code')
    const codeDisplay = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(codeDisplay.kind).toBe('custom')
    if (codeDisplay.kind === 'custom') {
      expect(codeDisplay.layout.attributes).toEqual({
        'data-layout-sidebar-side': 'right',
        'data-layout-sidebar-style': 'floating',
        'data-layout-header': 'compact',
        'data-layout-density': 'compact',
        'data-layout-composer-width': 'full',
        'data-layout-code-panel': 'left',
      })
    }

    // Disabling use_theme_layout removes all data-layout-* attributes
    store.syncFromServer({ ...payload, revision: 2, use_theme_layout: false })
    const disabledDisplay = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(disabledDisplay.kind).toBe('custom')
    if (disabledDisplay.kind === 'custom') {
      expect(disabledDisplay.layout.attributes).toEqual({})
      expect(disabledDisplay.layout.composerWidth).toBeNull()
    }
    applyThemeToDom(disabledDisplay, DEFAULT_PREFS)
    for (const attr of LAYOUT_ATTR_NAMES) {
      expect(document.documentElement.getAttribute(attr)).toBeNull()
    }

    store.dispose()
  })

  it('clears all data-layout-* attributes in safe mode and on theme error', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    store.setAuthenticatedUser('user-safe')
    const detail = makeDetail(
      'thm_safe',
      makeThemeDoc('Safe', {
        sidebar: { side: 'right', style: 'floating' },
        header: 'compact',
        codePanel: 'left',
      }),
    )
    store.syncFromServer({
      revision: 1,
      use_theme_layout: true,
      refs: { general: 'custom:thm_safe', chat: null, code: null, pulse: null },
      themes: { 'custom:thm_safe': detail },
      missing: [],
    })
    applyThemeToDom(store.resolveForDisplay(DEFAULT_PREFS, true), DEFAULT_PREFS)
    expect(document.documentElement.getAttribute('data-layout-sidebar-side')).toBe('right')

    // Safe mode strips layout attributes immediately
    stripCustomThemeFromDom('dark')
    for (const attr of LAYOUT_ATTR_NAMES) {
      expect(document.documentElement.getAttribute(attr)).toBeNull()
    }

    store.setSafeModeOverride(true)
    const safeDisplay = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(safeDisplay.kind).toBe('builtin')
    if (safeDisplay.kind === 'builtin') {
      expect(safeDisplay.layout.attributes).toEqual({})
    }

    // Missing/broken theme in current scope produces no layout attributes
    store.setSafeModeOverride(false)
    store.syncFromServer({
      revision: 2,
      use_theme_layout: true,
      refs: { general: 'custom:thm_missing', chat: null, code: null, pulse: null },
      themes: {},
      missing: ['custom:thm_missing'],
    })
    const errDisplay = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(errDisplay.kind).toBe('builtin')
    if (errDisplay.kind === 'builtin') {
      expect(errDisplay.errorNotice?.code).toBe('missing')
      expect(errDisplay.layout.attributes).toEqual({})
    }

    store.dispose()
  })

  it('keeps the general layout when the theme of a mode is missing or does not compile', () => {
    const general = makeDetail('thm_general', makeThemeDoc('General', { sidebar: { side: 'right' }, header: 'compact' }))
    const broken = makeDetail('thm_broken', { ...makeThemeDoc('Broken'), variants: {} })
    const expected = { 'data-layout-sidebar-side': 'right', 'data-layout-header': 'compact' }
    for (const [chatRef, themes, missing, code] of [
      ['custom:thm_gone', {}, ['custom:thm_gone'], 'missing'],
      ['custom:thm_broken', { 'custom:thm_broken': broken }, [], 'compile_failed'],
    ] as const) {
      const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
      store.setAuthenticatedUser('user-broken')
      store.syncFromServer({
        revision: 1,
        use_theme_layout: true,
        refs: { general: 'custom:thm_general', chat: chatRef, code: null, pulse: null },
        themes: { 'custom:thm_general': general, ...themes },
        missing: [...missing],
      })
      store.setScope('chat')
      const display = store.resolveForDisplay(DEFAULT_PREFS, true)
      expect(display.kind).toBe('builtin')
      if (display.kind !== 'builtin') return
      expect(display.errorNotice?.code).toBe(code)
      expect(display.layout.attributes).toEqual(expected)
      store.commitResolvedDisplay(display, DEFAULT_PREFS, true)
      expect(readCompiledCache('user-broken')?.scopes.chat?.layout.attributes).toEqual(expected)
      store.dispose()
    }
  })

  it('stores composed layout in compiled cache v3, restores it without jump, and discards stale v2 cache', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    store.setAuthenticatedUser('user-cache')
    const generalDetail = makeDetail(
      'thm_cache',
      makeThemeDoc('Cached', {
        sidebar: { side: 'right', style: 'floating', initial: 'collapsed' },
        header: 'compact',
        density: 'comfortable',
        composer: { style: 'floating', width: 'wide' },
        codePanel: 'left',
      }),
    )
    store.syncFromServer({
      revision: 5,
      use_theme_layout: true,
      refs: { general: 'custom:thm_cache', chat: 'builtin:dark', code: null, pulse: null },
      themes: { 'custom:thm_cache': generalDetail },
      missing: [],
    })
    const display = store.resolveForDisplay(DEFAULT_PREFS, true)
    store.commitResolvedDisplay(display, DEFAULT_PREFS, true)

    const cached = readCompiledCache('user-cache')
    expect(cached?.v).toBe(COMPILED_CACHE_VERSION)
    expect(cached?.v).toBeGreaterThanOrEqual(3)
    expect(cached?.scopes.general?.layout.attributes['data-layout-sidebar-side']).toBe('right')
    expect(cached?.scopes.general?.layout.sidebarInitial).toBe('collapsed')
    expect(cached?.scopes.chat?.kind).toBe('builtin')
    expect(cached?.scopes.chat?.layout.attributes['data-layout-sidebar-side']).toBe('right')

    // Hydrate into a fresh store (before /active responds) -> layout is restored immediately
    const freshStore = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    freshStore.setAuthenticatedUser('user-cache')
    freshStore.setScope('chat')
    const hydrated = freshStore.resolveForDisplay(DEFAULT_PREFS, true)
    expect(hydrated.kind).toBe('builtin')
    if (hydrated.kind === 'builtin') {
      expect(hydrated.layout.attributes['data-layout-sidebar-side']).toBe('right')
      expect(hydrated.layout.sidebarInitial).toBe('collapsed')
    }

    // Legacy v2 cache is rejected and cleared while keeping Stage 1 boot cache intact
    const raw = JSON.parse(localStorage.getItem(COMPILED_CACHE_KEY)!) as Record<string, unknown>
    raw.v = 2
    localStorage.setItem(COMPILED_CACHE_KEY, JSON.stringify(raw))
    expect(readCompiledCache('user-cache')).toBeNull()
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()
    expect(readBootCache()).not.toBeNull()

    store.dispose()
    freshStore.dispose()
  })
})

describe('ThemeRuntimeStore setPreview & getPreviewError', () => {
  it('applies preview in matching scopes including layout, never caches it, respects safe mode, keeps last valid preview on error, and clears on user switch/logout', () => {
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    store.setAuthenticatedUser('user-a')

    const validPreview: ThemePreview = {
      themeId: 'thm_draft',
      theme: makeThemeDoc('Draft Valid', {
        sidebar: { side: 'right', style: 'floating' },
        header: 'compact',
        composer: { style: 'floating', width: 'wide' },
      }),
      assets: {},
      variant: 'light',
      scopes: ['general', 'chat'],
    }

    const listener = vi.fn()
    store.subscribe(listener)

    store.setPreview(validPreview)
    expect(store.getPreviewError()).toBeNull()
    expect(listener).toHaveBeenCalledTimes(1)

    store.setScope('chat')
    const chatRes = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(chatRes.kind).toBe('custom')
    if (chatRes.kind === 'custom') {
      expect(chatRes.themeId).toBe('thm_draft')
      expect(chatRes.colorScheme).toBe('light')
      expect(chatRes.layout.attributes['data-layout-sidebar-side']).toBe('right')
      expect(chatRes.layout.attributes['data-layout-composer']).toBe('floating')
    }
    store.commitResolvedDisplay(chatRes, DEFAULT_PREFS, true)
    // Preview must NEVER touch Stage 1 or Stage 2 caches
    expect(localStorage.getItem(BOOT_CACHE_KEY)).toBeNull()
    expect(localStorage.getItem(COMPILED_CACHE_KEY)).toBeNull()

    // Scope outside preview.scopes falls back to builtin colors while general preview still defines general layout
    store.setScope('pulse')
    const pulseRes = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(pulseRes.kind).toBe('builtin')
    if (pulseRes.kind === 'builtin') {
      expect(pulseRes.layout.attributes['data-layout-sidebar-side']).toBe('right')
    }

    // Broken preview keeps last valid preview on screen and exposes structured error with subscriber notification
    store.setScope('chat')
    const brokenPreview: ThemePreview = {
      themeId: 'thm_draft',
      theme: {
        ...validPreview.theme,
        variants: {
          light: {
            palette: {
              background: 'not-a-color',
              surface: '#ffffff',
              text: '#111111',
              accent: '#ff00aa',
            },
          },
        },
      },
      assets: {},
      variant: 'light',
      scopes: ['general', 'chat'],
    }
    const callsBeforeError = listener.mock.calls.length
    store.setPreview(brokenPreview)
    expect(listener.mock.calls.length).toBeGreaterThan(callsBeforeError)
    const err = store.getPreviewError()
    expect(err).not.toBeNull()
    expect(err?.message.length).toBeGreaterThan(0)

    const stillValid = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(stillValid.kind).toBe('custom')
    if (stillValid.kind === 'custom') {
      expect(stillValid.themeId).toBe('thm_draft')
      expect(stillValid.colorScheme).toBe('light')
    }

    // Safe mode beats preview
    store.setSafeModeOverride(true)
    const safeRes = store.resolveForDisplay(DEFAULT_PREFS, true)
    expect(safeRes.kind).toBe('builtin')
    if (safeRes.kind === 'builtin') {
      expect(safeRes.layout.attributes).toEqual({})
    }
    store.setSafeModeOverride(false)

    // Switching user clears preview and error
    store.setAuthenticatedUser('user-b')
    expect(store.getPreviewError()).toBeNull()
    expect(store.resolveForDisplay(DEFAULT_PREFS, true).kind).toBe('builtin')

    // Logout also clears preview
    store.setPreview(validPreview)
    expect(store.resolveForDisplay(DEFAULT_PREFS, true).kind).toBe('custom')
    store.resetSession()
    expect(store.getPreviewError()).toBeNull()
    expect(store.resolveForDisplay(DEFAULT_PREFS, true).kind).toBe('builtin')

    store.dispose()
  })

  it('compiles a preview document at most once per change during continuous editing', () => {
    const spy = vi.spyOn(compileThemeMod, 'compileTheme')
    const store = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })

    for (let i = 0; i < 5; i += 1) {
      const hex = `#${(0x20 + i * 0x10).toString(16)}5fa8`
      store.setPreview({
        themeId: 'thm_drag',
        theme: makeThemeDoc(`Drag ${i}`, { header: 'compact' }, hex),
        assets: {},
      })
      // Multiple reads for the same document change (e.g. render + effect)
      store.resolveForDisplay(DEFAULT_PREFS, true)
      store.resolveForDisplay(DEFAULT_PREFS, true)
    }

    expect(spy).toHaveBeenCalledTimes(5)
    store.dispose()
  })
})

describe('ThemeContext composer.width, WorkspaceShell sidebar.initial, and PaneSplitter inversion', () => {
  it('overrides data-chat-width with theme composer.width without erasing user preference', () => {
    localStorage.setItem(CHAT_WIDTH_KEY, 'full')
    const detail = makeDetail(
      'thm_width',
      makeThemeDoc('Narrow Theme', { composer: { width: 'narrow' } }),
    )
    themeRuntimeStore.setAuthenticatedUser('user-w')
    themeRuntimeStore.syncFromServer({
      revision: 1,
      use_theme_layout: true,
      refs: { general: 'custom:thm_width', chat: null, code: null, pulse: null },
      themes: { 'custom:thm_width': detail },
      missing: [],
    })

    render(
      <ThemeProvider>
        <div>child</div>
      </ThemeProvider>,
    )

    expect(document.documentElement.getAttribute('data-layout-composer-width')).toBe('narrow')
    expect(document.documentElement.getAttribute('data-chat-width')).toBe('compact')
    // User preference in localStorage is untouched
    expect(localStorage.getItem(CHAT_WIDTH_KEY)).toBe('full')

    // Turning off use_theme_layout restores user's 'full' preference
    act(() => {
      themeRuntimeStore.syncFromServer({
        revision: 2,
        use_theme_layout: false,
        refs: { general: 'custom:thm_width', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_width': detail },
        missing: [],
      })
    })
    expect(document.documentElement.getAttribute('data-layout-composer-width')).toBeNull()
    expect(document.documentElement.getAttribute('data-chat-width')).toBe('full')

    // Re-enable, then activate safe mode -> restores 'full'
    act(() => {
      themeRuntimeStore.syncFromServer({
        revision: 3,
        use_theme_layout: true,
        refs: { general: 'custom:thm_width', chat: null, code: null, pulse: null },
        themes: { 'custom:thm_width': detail },
        missing: [],
      })
    })
    expect(document.documentElement.getAttribute('data-chat-width')).toBe('compact')
    act(() => {
      activateSafeMode()
    })
    expect(document.documentElement.getAttribute('data-chat-width')).toBe('full')
  })

  it('applies sidebar.initial=collapsed only when user has no stored choice, without persisting it, and lets user toggle win afterwards', async () => {
    const user = userEvent.setup()
    const detail = makeDetail(
      'thm_collapsed',
      makeThemeDoc('Collapsed Sidebar', { sidebar: { initial: 'collapsed' } }),
    )
    themeRuntimeStore.setAuthenticatedUser('user-sb')
    themeRuntimeStore.syncFromServer({
      revision: 1,
      use_theme_layout: true,
      refs: { general: 'custom:thm_collapsed', chat: null, code: null, pulse: null },
      themes: { 'custom:thm_collapsed': detail },
      missing: [],
    })

    const { container } = render(
      <MemoryRouter>
        <ThemeProvider>
          <WorkspaceShell client={createStubClient()}>
            <div>stage</div>
          </WorkspaceShell>
        </ThemeProvider>
      </MemoryRouter>,
    )

    const shell = container.querySelector('.workspace-shell')
    expect(shell).toHaveAttribute('data-rail-collapsed', 'true')
    // Theme default MUST NOT be written as user's preference
    expect(localStorage.getItem('orin.sidebar.collapsed')).toBeNull()

    // User clicks toggle to open -> persists 'false' and wins over theme
    const toggle = screen.getByTestId('sidebar-rail-toggle')
    await user.click(toggle)
    expect(shell).toHaveAttribute('data-rail-collapsed', 'false')
    expect(localStorage.getItem('orin.sidebar.collapsed')).toBe('false')
  })

  it('inverts PaneSplitter pointer drag and ArrowLeft/ArrowRight when data-layout-code-panel="left"', () => {
    const onChange = vi.fn()
    const onCommit = vi.fn()
    const onReset = vi.fn()

    render(
      <PaneSplitter
        value={420}
        min={320}
        max={700}
        onChange={onChange}
        onCommit={onCommit}
        onReset={onReset}
      />,
    )
    const splitter = screen.getByRole('separator')

    // Default (right): ArrowRight increases width, drag right increases width
    fireEvent.keyDown(splitter, { key: 'ArrowRight' })
    expect(onChange).toHaveBeenLastCalledWith(436)
    fireEvent.keyDown(splitter, { key: 'ArrowLeft' })
    expect(onChange).toHaveBeenLastCalledWith(404)

    // Left code panel: ArrowRight decreases chat width (moves divider right), ArrowLeft increases it
    document.documentElement.setAttribute('data-layout-code-panel', 'left')
    fireEvent.keyDown(splitter, { key: 'ArrowRight' })
    expect(onChange).toHaveBeenLastCalledWith(404)
    expect(onCommit).toHaveBeenLastCalledWith(404)

    fireEvent.keyDown(splitter, { key: 'ArrowLeft' })
    expect(onChange).toHaveBeenLastCalledWith(436)
    expect(onCommit).toHaveBeenLastCalledWith(436)

    // Drag right by +80px with left code panel -> chat pane shrinks from 420 to 340
    fireEvent.pointerDown(splitter, { clientX: 500, button: 0, pointerId: 1 })
    fireEvent.pointerMove(splitter, { clientX: 580, pointerId: 1 })
    expect(onChange).toHaveBeenLastCalledWith(340)
    fireEvent.pointerUp(splitter, { clientX: 580, pointerId: 1 })
    expect(onCommit).toHaveBeenLastCalledWith(340)
  })
})

describe('Shell geometry lock across scopes (Criterion 4 / Spec Section 8)', () => {
  it('extractShellGeometryCss keeps only measure-affecting vars and @font-face, never colors or radii', () => {
    const sampleCss = [
      '@font-face { font-family: "orin-theme-abc"; src: url("/v1/themes/a/assets/f.woff2") format("woff2"); }',
      'html[data-custom-theme][data-custom-theme][data-custom-theme] {',
      '  --orin-accent: #ff0088;',
      '  --orin-border-w: 2px;',
      '  --orin-font-sans: orin-theme-abc, sans-serif;',
      '  --orin-font-mono: monospace;',
      '  --orin-part-sidebar-border-width: 2px;',
      '  --orin-part-sidebar-border-style: solid;',
      '  --orin-part-sidebar-bg: #111111;',
      '  --orin-part-button-frame: url("/a.png") 8 / 4px round;',
      '  --orin-part-button-radius: 4px;',
      '  --orin-part-card-border-width: 3px;',
      '}',
    ].join('\n')

    const shellCss = extractShellGeometryCss(sampleCss)
    expect(shellCss).not.toBeNull()
    expect(shellCss).toContain('@font-face')
    expect(shellCss).toContain('html[data-shell-lock="custom"]')
    expect(shellCss).toContain('--orin-shell-border-w: 2px;')
    expect(shellCss).toContain('--orin-border-w: 2px;')
    expect(shellCss).toContain('--orin-font-sans: orin-theme-abc, sans-serif;')
    expect(shellCss).toContain('--orin-font-mono: monospace;')
    expect(shellCss).toContain('--mono: monospace;')
    expect(shellCss).toContain('--orin-shell-part-sidebar-border-width: 2px;')
    expect(shellCss).toContain('--orin-shell-part-sidebar-border-style: solid;')
    expect(shellCss).toContain('--orin-shell-part-button-frame: url("/a.png") 8 / 4px round;')
    // Colors, radii, and non-shell parts must NOT be locked
    expect(shellCss).not.toContain('--orin-accent')
    expect(shellCss).not.toContain('sidebar-bg')
    expect(shellCss).not.toContain('button-radius')
    expect(shellCss).not.toContain('card-border-width')
  })

  it('locks shell geometry to general across general=none/custom and mode=custom/builtin, persists in Stage 2 cache, and strips in safe mode', () => {
    const genDoc: ThemeDocument = {
      ...makeThemeDoc('General Thick'),
      shape: { borderWidth: 2 },
      parts: { sidebar: { border: { color: 'token:--orin-text-primary', width: 2, style: 'solid' } } },
    }
    const chatDoc: ThemeDocument = {
      ...makeThemeDoc('Chat Thin', undefined, '#22c55e'),
      shape: { borderWidth: 1 },
      parts: { sidebar: { border: { color: 'token:--orin-accent', width: 1, style: 'solid' } } },
    }
    const genDetail = makeDetail('thm_gen_geom', genDoc, '1'.repeat(64))
    const chatDetail = makeDetail('thm_chat_geom', chatDoc, '2'.repeat(64))

    // Case 1: general=none, chat=custom -> general has no lock; chat locks to builtin
    const store1 = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    store1.setAuthenticatedUser('user-geom-1')
    store1.syncFromServer({
      revision: 1,
      use_theme_layout: true,
      refs: { general: null, chat: 'custom:thm_chat_geom', code: null, pulse: null },
      themes: { 'custom:thm_chat_geom': chatDetail },
      missing: [],
    })
    store1.setScope('general')
    const d1Gen = store1.resolveForDisplay(DEFAULT_PREFS, true)
    expect(d1Gen.kind).toBe('builtin')
    if (d1Gen.kind === 'builtin') expect(d1Gen.shellLock).toBeNull()
    applyThemeToDom(d1Gen, DEFAULT_PREFS)
    expect(document.documentElement.hasAttribute(SHELL_LOCK_ATTR)).toBe(false)

    store1.setScope('chat')
    const d1Chat = store1.resolveForDisplay(DEFAULT_PREFS, true)
    expect(d1Chat.kind).toBe('custom')
    if (d1Chat.kind === 'custom') {
      expect(d1Chat.shellLock).toBe('builtin')
      expect(d1Chat.shellCss).toBeNull()
    }
    applyThemeToDom(d1Chat, DEFAULT_PREFS)
    expect(document.documentElement.getAttribute(SHELL_LOCK_ATTR)).toBe('builtin')
    expect(document.getElementById(SHELL_THEME_STYLE_ID)).toBeNull()
    store1.dispose()

    // Case 2: general=custom (2px), chat=different custom (1px), code=builtin:dark
    const store2 = createThemeRuntimeStore({ subscribeGlobalSafeMode: false })
    store2.setAuthenticatedUser('user-geom-2')
    store2.syncFromServer({
      revision: 1,
      use_theme_layout: true,
      refs: { general: 'custom:thm_gen_geom', chat: 'custom:thm_chat_geom', code: 'builtin:dark', pulse: null },
      themes: { 'custom:thm_gen_geom': genDetail, 'custom:thm_chat_geom': chatDetail },
      missing: [],
    })

    // On general and pulse (inherits general): no shell lock needed
    store2.setScope('general')
    const d2Gen = store2.resolveForDisplay(DEFAULT_PREFS, true)
    expect(d2Gen.kind === 'custom' && d2Gen.shellLock).toBeNull()
    store2.setScope('pulse')
    const d2Pulse = store2.resolveForDisplay(DEFAULT_PREFS, true)
    expect(d2Pulse.kind === 'custom' && d2Pulse.shellLock).toBeNull()

    // On chat (different custom): locks to general's 2px geometry
    store2.setScope('chat')
    const d2Chat = store2.resolveForDisplay(DEFAULT_PREFS, true)
    expect(d2Chat.kind).toBe('custom')
    if (d2Chat.kind === 'custom') {
      expect(d2Chat.shellLock).toBe('custom')
      expect(d2Chat.shellCss).toContain('--orin-shell-border-w: 2px;')
      expect(d2Chat.shellCss).toContain('--orin-shell-part-sidebar-border-width: 2px;')
    }
    applyThemeToDom(d2Chat, DEFAULT_PREFS)
    expect(document.documentElement.getAttribute(SHELL_LOCK_ATTR)).toBe('custom')
    expect(document.getElementById(SHELL_THEME_STYLE_ID)?.textContent).toContain('--orin-shell-border-w: 2px;')
    // orin-custom-theme MUST remain the last element in <head>
    expect(document.head.lastElementChild?.id).toBe('orin-custom-theme')

    // On code (builtin:dark): still locks shell geometry to general's 2px
    store2.setScope('code')
    const d2Code = store2.resolveForDisplay(DEFAULT_PREFS, true)
    expect(d2Code.kind).toBe('builtin')
    if (d2Code.kind === 'builtin') {
      expect(d2Code.shellLock).toBe('custom')
      expect(d2Code.shellCss).toContain('--orin-shell-border-w: 2px;')
    }
    applyThemeToDom(d2Code, DEFAULT_PREFS)
    expect(document.documentElement.getAttribute(SHELL_LOCK_ATTR)).toBe('custom')
    expect(document.getElementById(SHELL_THEME_STYLE_ID)?.textContent).toContain('--orin-shell-border-w: 2px;')

    // Stage 2 cache v4 round-trip preserves shellLock and shellCss
    store2.commitResolvedDisplay(d2Code, DEFAULT_PREFS, true)
    const cached = readCompiledCache('user-geom-2')
    expect(cached?.v).toBe(COMPILED_CACHE_VERSION)
    expect(cached?.scopes.chat?.shellLock).toBe('custom')
    expect(cached?.scopes.code?.shellLock).toBe('custom')
    expect(cached?.scopes.code?.shellCss).toContain('--orin-shell-border-w: 2px;')

    // Safe mode strips both data-shell-lock and <style id="orin-theme-shell">
    stripCustomThemeFromDom('dark')
    expect(document.documentElement.hasAttribute(SHELL_LOCK_ATTR)).toBe(false)
    expect(document.getElementById(SHELL_THEME_STYLE_ID)).toBeNull()
    store2.dispose()
  })
})
