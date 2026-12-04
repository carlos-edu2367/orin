import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  DEFAULT_UI_LOCALE,
  detectBrowserUiLocale,
  isExplicitUiLocale,
  normalizeUiLocale,
  translate,
} from './translator'
import type { TranslateFn, TranslationKey, TranslationParams, UiLocale } from './types'

export const UI_LOCALE_STORAGE_KEY = 'orin.ui.locale'

export type SetLocaleOptions = {
  persist?: boolean
}

export type I18nContextValue = {
  locale: UiLocale
  setLocale: (next: UiLocale, options?: SetLocaleOptions) => void
  t: TranslateFn
}

export function readStoredUiLocale(): UiLocale | null {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null
    const raw = window.localStorage.getItem(UI_LOCALE_STORAGE_KEY)
    return isExplicitUiLocale(raw) ? raw : null
  } catch {
    return null
  }
}

export function writeStoredUiLocale(locale: UiLocale): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(UI_LOCALE_STORAGE_KEY, locale)
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}

const DEFAULT_I18N_CONTEXT: I18nContextValue = {
  locale: DEFAULT_UI_LOCALE,
  setLocale: () => undefined,
  t: (key: TranslationKey, params?: TranslationParams) => translate(DEFAULT_UI_LOCALE, key, params),
}

export const I18nContext = createContext<I18nContextValue>(DEFAULT_I18N_CONTEXT)

export type I18nProviderProps = {
  children: ReactNode
  initialLocale?: UiLocale
}

export function I18nProvider({ children, initialLocale }: I18nProviderProps) {
  const [locale, setLocaleState] = useState<UiLocale>(() => {
    if (initialLocale && isExplicitUiLocale(initialLocale)) return initialLocale
    return readStoredUiLocale() ?? detectBrowserUiLocale()
  })

  useEffect(() => {
    if (typeof document !== 'undefined' && document.documentElement) {
      document.documentElement.lang = locale
    }
  }, [locale])

  const setLocale = useCallback((next: UiLocale, options?: SetLocaleOptions) => {
    const normalized = normalizeUiLocale(next)
    setLocaleState(normalized)
    if (options?.persist !== false) {
      writeStoredUiLocale(normalized)
    }
  }, [])

  const t = useCallback<TranslateFn>(
    (key, params) => translate(locale, key, params),
    [locale],
  )

  const value = useMemo<I18nContextValue>(
    () => ({ locale, setLocale, t }),
    [locale, setLocale, t],
  )

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
}

export function useI18n(): I18nContextValue {
  return useContext(I18nContext)
}
