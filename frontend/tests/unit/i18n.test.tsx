import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../src/api/client'
import { LOCAL_CAPABILITIES } from '../../src/api/session'
import { SessionContext, type SessionContextValue } from '../../src/app/useSession'
import {
  DEVELOPER_SIGNAL_STORAGE_KEY,
  DISPLAY_NAME_STORAGE_KEY,
  EXPERIENCE_MODE_STORAGE_KEY,
  PREFERRED_LANGUAGE_STORAGE_KEY,
  UserPreferencesProvider,
  useUserPreferences,
} from '../../src/app/UserPreferencesContext'
import {
  I18nProvider,
  LANGUAGE_PRESETS,
  UI_LOCALE_STORAGE_KEY,
  detectBrowserPreferredLanguage,
  detectBrowserUiLocale,
  normalizeUiLocale,
  sanitizePreferredLanguage,
  translate,
  useI18n,
} from '../../src/i18n'

const ORIGINAL_LANGUAGE = Object.getOwnPropertyDescriptor(window.navigator, 'language')
const ORIGINAL_LANGUAGES = Object.getOwnPropertyDescriptor(window.navigator, 'languages')

function mockNavigatorLanguages(language: string, languages: string[] = [language]) {
  Object.defineProperty(window.navigator, 'language', {
    configurable: true,
    value: language,
  })
  Object.defineProperty(window.navigator, 'languages', {
    configurable: true,
    value: languages,
  })
}

function restoreNavigatorLanguages() {
  if (ORIGINAL_LANGUAGE) {
    Object.defineProperty(window.navigator, 'language', ORIGINAL_LANGUAGE)
  }
  if (ORIGINAL_LANGUAGES) {
    Object.defineProperty(window.navigator, 'languages', ORIGINAL_LANGUAGES)
  }
}

function createFakeClient(handlers: {
  get?: () => Promise<unknown>
  patch?: (body: unknown) => Promise<unknown>
}): ApiClient {
  return {
    request: vi.fn(async (opts: { path: string; method?: string; body?: unknown; parse: (v: unknown) => unknown }) => {
      if (opts.path === '/v1/auth/preferences' && (!opts.method || opts.method === 'GET')) {
        const raw = handlers.get ? await handlers.get() : { preferences: {}, user: null }
        return opts.parse(raw)
      }
      if (opts.path === '/v1/auth/preferences' && opts.method === 'PATCH') {
        const raw = handlers.patch ? await handlers.patch(opts.body) : { preferences: {}, user: null }
        return opts.parse(raw)
      }
      throw new Error(`Unexpected request: ${opts.method ?? 'GET'} ${opts.path}`)
    }),
    createMutationIntent: vi.fn(() => ({ idempotencyKey: 'test-key' })),
  } as unknown as ApiClient
}

beforeEach(() => {
  window.localStorage.clear()
  document.documentElement.lang = ''
})

afterEach(() => {
  restoreNavigatorLanguages()
  vi.restoreAllMocks()
})

describe('i18n translator & browser detection', () => {
  it('translates keys synchronously in en and pt-BR with interpolation', () => {
    expect(translate('en', 'common.actions.save')).toBe('Save')
    expect(translate('pt-BR', 'common.actions.save')).toBe('Salvar')
    expect(translate('en', 'onboarding.stepCounter', { current: 2, total: 3 })).toBe('Step 2 of 3')
    expect(translate('pt-BR', 'onboarding.stepCounter', { current: 2, total: 3 })).toBe('Passo 2 de 3')
    expect(translate('en', 'header.modelPill.pulseWithName', { name: 'Aura' })).toBe('Pulse · Aura')
  })

  it('normalizes UI locales and sanitizes preferred languages', () => {
    expect(normalizeUiLocale('pt')).toBe('pt-BR')
    expect(normalizeUiLocale('pt_BR')).toBe('pt-BR')
    expect(normalizeUiLocale('pt-PT')).toBe('pt-BR')
    expect(normalizeUiLocale('en-US')).toBe('en')
    expect(normalizeUiLocale('ja-JP')).toBe('en')
    expect(normalizeUiLocale(null)).toBe('en')

    expect(sanitizePreferredLanguage('  <b>Japanese</b>  ')).toBe('Japanese')
    expect(sanitizePreferredLanguage('AUTO')).toBe('auto')
    expect(sanitizePreferredLanguage('')).toBe('auto')
    expect(sanitizePreferredLanguage('a'.repeat(50)).length).toBe(32)
    expect(LANGUAGE_PRESETS.length).toBeGreaterThanOrEqual(16)
  })

  it('detects browser UI locale and preferred language', () => {
    mockNavigatorLanguages('pt-BR', ['pt-BR', 'en-US'])
    expect(detectBrowserUiLocale()).toBe('pt-BR')
    expect(detectBrowserPreferredLanguage()).toBe('pt-BR')

    mockNavigatorLanguages('es-MX', ['es-MX'])
    expect(detectBrowserUiLocale()).toBe('en')
    expect(detectBrowserPreferredLanguage()).toBe('es')

    mockNavigatorLanguages('ja-JP', ['ja-JP'])
    expect(detectBrowserUiLocale()).toBe('en')
    expect(detectBrowserPreferredLanguage()).toBe('ja')
  })
})

describe('I18nProvider', () => {
  function Consumer() {
    const { locale, setLocale, t } = useI18n()
    return (
      <div>
        <span data-testid="locale">{locale}</span>
        <span data-testid="label">{t('common.actions.save')}</span>
        <button type="button" onClick={() => setLocale('pt-BR')}>
          switch-pt
        </button>
      </div>
    )
  }

  it('provides a safe English default outside I18nProvider', () => {
    render(<Consumer />)
    expect(screen.getByTestId('locale').textContent).toBe('en')
    expect(screen.getByTestId('label').textContent).toBe('Save')
  })

  it('syncs document.documentElement.lang and persists locale switches', () => {
    mockNavigatorLanguages('en-US')
    render(
      <I18nProvider>
        <Consumer />
      </I18nProvider>,
    )
    expect(screen.getByTestId('locale').textContent).toBe('en')
    expect(document.documentElement.lang).toBe('en')

    fireEvent.click(screen.getByText('switch-pt'))
    expect(screen.getByTestId('locale').textContent).toBe('pt-BR')
    expect(screen.getByTestId('label').textContent).toBe('Salvar')
    expect(document.documentElement.lang).toBe('pt-BR')
    expect(window.localStorage.getItem(UI_LOCALE_STORAGE_KEY)).toBe('pt-BR')
  })
})

describe('UserPreferencesContext', () => {
  function PrefsConsumer() {
    const prefs = useUserPreferences()
    return (
      <div>
        <span data-testid="ui-locale">{prefs.uiLocale}</span>
        <span data-testid="preferred-lang">{prefs.preferredLanguage}</span>
        <span data-testid="exp-mode">{prefs.experienceMode}</span>
        <span data-testid="resolved-mode">{prefs.resolvedExperienceMode}</span>
        <span data-testid="display-name">{prefs.displayName}</span>
        <button type="button" onClick={() => prefs.markDeveloperSignal()}>
          mark-dev
        </button>
        <button
          type="button"
          onClick={() =>
            void prefs.updateUserPreferences({
              uiLocale: 'pt-BR',
              preferredLanguage: 'es',
              experienceMode: 'standard',
              displayName: 'Carlos',
            })
          }
        >
          update-all
        </button>
      </div>
    )
  }

  it('provides a safe default outside UserPreferencesProvider', () => {
    render(<PrefsConsumer />)
    expect(screen.getByTestId('ui-locale').textContent).toBe('en')
    expect(screen.getByTestId('preferred-lang').textContent).toBe('auto')
    expect(screen.getByTestId('resolved-mode').textContent).toBe('standard')
  })

  it('merges local backend response without overwriting localStorage with null', async () => {
    mockNavigatorLanguages('en-US')
    window.localStorage.setItem(UI_LOCALE_STORAGE_KEY, 'pt-BR')
    window.localStorage.setItem(EXPERIENCE_MODE_STORAGE_KEY, 'developer')
    window.localStorage.setItem(DISPLAY_NAME_STORAGE_KEY, 'Local Carlos')
    window.localStorage.setItem(PREFERRED_LANGUAGE_STORAGE_KEY, 'ja')

    const client = createFakeClient({
      get: async () => ({
        preferences: {
          display_name: null,
          ui_locale: 'en',
          preferred_language: 'auto',
          experience_mode: null,
        },
        user: null,
      }),
    })

    render(
      <I18nProvider>
        <UserPreferencesProvider client={client}>
          <PrefsConsumer />
        </UserPreferencesProvider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(client.request).toHaveBeenCalledTimes(1)
    })

    // LocalStorage values MUST remain intact and never be clobbered by null or local defaults.
    expect(screen.getByTestId('ui-locale').textContent).toBe('pt-BR')
    expect(screen.getByTestId('exp-mode').textContent).toBe('developer')
    expect(screen.getByTestId('resolved-mode').textContent).toBe('developer')
    expect(screen.getByTestId('display-name').textContent).toBe('Local Carlos')
    expect(screen.getByTestId('preferred-lang').textContent).toBe('ja')
  })

  it('respects precedence localStorage > session.user.uiLocale > detectBrowserUiLocale', async () => {
    mockNavigatorLanguages('en-US')
    const serverSession: SessionContextValue = {
      mode: 'session',
      user: {
        userId: 'u-1',
        username: 'maria',
        displayName: 'Maria',
        role: 'member',
        active: true,
        mustChangePassword: false,
        uiLocale: 'pt-BR',
        preferredLanguage: 'pt-BR',
        experienceMode: 'auto',
      },
      capabilities: LOCAL_CAPABILITIES,
      isAdmin: false,
      refresh: async () => undefined,
      signOut: async () => undefined,
    }

    render(
      <I18nProvider>
        <SessionContext.Provider value={serverSession}>
          <UserPreferencesProvider>
            <PrefsConsumer />
          </UserPreferencesProvider>
        </SessionContext.Provider>
      </I18nProvider>,
    )

    await waitFor(() => {
      expect(screen.getByTestId('ui-locale').textContent).toBe('pt-BR')
    })
    expect(screen.getByTestId('display-name').textContent).toBe('Maria')
    // Did not clobber localStorage when applying session fallback
    expect(window.localStorage.getItem(UI_LOCALE_STORAGE_KEY)).toBeNull()
  })

  it('activates developer mode via markDeveloperSignal() and persists updateUserPreferences()', async () => {
    mockNavigatorLanguages('en-US')
    const patchSpy = vi.fn(async (body: unknown) => ({
      preferences: {
        display_name: (body as Record<string, unknown>).display_name ?? null,
        ui_locale: (body as Record<string, unknown>).ui_locale ?? 'en',
        preferred_language: (body as Record<string, unknown>).preferred_language ?? 'auto',
        experience_mode: (body as Record<string, unknown>).experience_mode ?? null,
      },
      user: null,
    }))
    const client = createFakeClient({
      get: async () => ({
        preferences: {
          display_name: null,
          ui_locale: 'en',
          preferred_language: 'auto',
          experience_mode: null,
        },
        user: null,
      }),
      patch: patchSpy,
    })

    render(
      <I18nProvider>
        <UserPreferencesProvider client={client}>
          <PrefsConsumer />
        </UserPreferencesProvider>
      </I18nProvider>,
    )

    expect(screen.getByTestId('exp-mode').textContent).toBe('auto')
    expect(screen.getByTestId('resolved-mode').textContent).toBe('standard')

    fireEvent.click(screen.getByText('mark-dev'))
    expect(screen.getByTestId('resolved-mode').textContent).toBe('developer')
    expect(window.localStorage.getItem(DEVELOPER_SIGNAL_STORAGE_KEY)).toBe('true')

    await act(async () => {
      fireEvent.click(screen.getByText('update-all'))
    })

    await waitFor(() => {
      expect(patchSpy).toHaveBeenCalledWith({
        display_name: 'Carlos',
        ui_locale: 'pt-BR',
        preferred_language: 'es',
        experience_mode: 'standard',
      })
    })
    expect(screen.getByTestId('ui-locale').textContent).toBe('pt-BR')
    expect(screen.getByTestId('preferred-lang').textContent).toBe('es')
    expect(screen.getByTestId('exp-mode').textContent).toBe('standard')
    expect(screen.getByTestId('resolved-mode').textContent).toBe('standard')
    expect(screen.getByTestId('display-name').textContent).toBe('Carlos')
  })
})
