import React, { createContext, useCallback, useContext, useMemo, useState } from 'react';
import enCatalog from './locales/en.json';
import ptBrCatalog from './locales/pt-BR.json';

export const SUPPORTED_LOCALES = ['en', 'pt-BR'] as const;
export type SupportedLocale = (typeof SUPPORTED_LOCALES)[number];
export const DEFAULT_LOCALE: SupportedLocale = 'en';

export type TranslationParams = Readonly<Record<string, string | number>>;

type CatalogNode = string | { readonly [key: string]: CatalogNode };

const CATALOGS: Readonly<Record<SupportedLocale, CatalogNode>> = {
  en: enCatalog as CatalogNode,
  'pt-BR': ptBrCatalog as CatalogNode,
};

export function resolveLocale(candidate?: string | null): SupportedLocale {
  if (!candidate) return DEFAULT_LOCALE;
  const normalized = candidate.trim().toLowerCase().replace(/_/g, '-');
  if (normalized === 'pt' || normalized.startsWith('pt-')) {
    return 'pt-BR';
  }
  return 'en';
}

function lookupPath(root: CatalogNode, key: string): string | null {
  const segments = key.split('.');
  let current: CatalogNode | undefined = root;
  for (const segment of segments) {
    if (!current || typeof current === 'string') {
      return null;
    }
    current = current[segment];
  }
  return typeof current === 'string' ? current : null;
}

function interpolate(template: string, params?: TranslationParams): string {
  if (!params) return template;
  return template.replace(/\{\{(\w+)\}\}/g, (match, token: string) => {
    if (Object.prototype.hasOwnProperty.call(params, token)) {
      return String(params[token]);
    }
    return match;
  });
}

export function translate(
  locale: SupportedLocale,
  key: string,
  params?: TranslationParams,
): string {
  const primary = lookupPath(CATALOGS[locale], key);
  if (primary !== null) {
    return interpolate(primary, params);
  }
  if (locale !== DEFAULT_LOCALE) {
    const fallback = lookupPath(CATALOGS[DEFAULT_LOCALE], key);
    if (fallback !== null) {
      return interpolate(fallback, params);
    }
  }
  return key;
}

export interface I18nContextValue {
  readonly locale: SupportedLocale;
  readonly setLocale: (next: SupportedLocale) => void;
  readonly t: (key: string, params?: TranslationParams) => string;
}

const I18nContext = createContext<I18nContextValue | null>(null);

export interface I18nProviderProps {
  readonly initialLocale?: string | null;
  readonly children: React.ReactNode;
}

export function I18nProvider({
  initialLocale,
  children,
}: I18nProviderProps): React.ReactElement {
  const [locale, setLocaleState] = useState<SupportedLocale>(() => resolveLocale(initialLocale));

  const setLocale = useCallback((next: SupportedLocale) => {
    setLocaleState(resolveLocale(next));
  }, []);

  const t = useCallback(
    (key: string, params?: TranslationParams) => translate(locale, key, params),
    [locale],
  );

  const value = useMemo<I18nContextValue>(
    () => ({ locale, setLocale, t }),
    [locale, setLocale, t],
  );

  return React.createElement(I18nContext.Provider, { value }, children);
}

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) {
    return {
      locale: DEFAULT_LOCALE,
      setLocale: () => undefined,
      t: (key: string, params?: TranslationParams) => translate(DEFAULT_LOCALE, key, params),
    };
  }
  return ctx;
}
