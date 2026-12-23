import commonEn from './locales/en/common.json'
import headerEn from './locales/en/header.json'
import onboardingEn from './locales/en/onboarding.json'
import orinPcEn from './locales/en/orinPc.json'
import pulseEn from './locales/en/pulse.json'
import settingsEn from './locales/en/settings.json'
import themeCssEn from './locales/en/themeCss.json'
import themeEditorEn from './locales/en/themeEditor.json'
import themeGalleryEn from './locales/en/themeGallery.json'
import themeImagesEn from './locales/en/themeImages.json'
import themeProposalEn from './locales/en/themeProposal.json'

import commonPtBr from './locales/pt-BR/common.json'
import headerPtBr from './locales/pt-BR/header.json'
import onboardingPtBr from './locales/pt-BR/onboarding.json'
import orinPcPtBr from './locales/pt-BR/orinPc.json'
import pulsePtBr from './locales/pt-BR/pulse.json'
import settingsPtBr from './locales/pt-BR/settings.json'
import themeCssPtBr from './locales/pt-BR/themeCss.json'
import themeEditorPtBr from './locales/pt-BR/themeEditor.json'
import themeGalleryPtBr from './locales/pt-BR/themeGallery.json'
import themeImagesPtBr from './locales/pt-BR/themeImages.json'
import themeProposalPtBr from './locales/pt-BR/themeProposal.json'

import type {
  LanguagePreset,
  TranslationCatalog,
  TranslationKey,
  TranslationParams,
  UiLocale,
} from './types'

export const DEFAULT_UI_LOCALE: UiLocale = 'en'
export const DEFAULT_PREFERRED_LANGUAGE = 'auto'
export const MAX_PREFERRED_LANGUAGE_LENGTH = 32

export const CATALOGS: Record<UiLocale, TranslationCatalog> = {
  en: {
    common: commonEn,
    header: headerEn,
    settings: settingsEn,
    onboarding: onboardingEn,
    pulse: pulseEn,
    orinPc: orinPcEn,
    themeCss: themeCssEn,
    themeEditor: themeEditorEn,
    themeGallery: themeGalleryEn,
    themeImages: themeImagesEn,
    themeProposal: themeProposalEn,
  },
  'pt-BR': {
    common: commonPtBr,
    header: headerPtBr,
    settings: settingsPtBr,
    onboarding: onboardingPtBr,
    pulse: pulsePtBr,
    orinPc: orinPcPtBr,
    themeCss: themeCssPtBr,
    themeEditor: themeEditorPtBr,
    themeGallery: themeGalleryPtBr,
    themeImages: themeImagesPtBr,
    themeProposal: themeProposalPtBr,
  },
}

export const LANGUAGE_PRESETS: readonly LanguagePreset[] = [
  { code: 'auto', nativeLabel: 'Auto', englishLabel: 'Automatic (match message)' },
  { code: 'en', nativeLabel: 'English', englishLabel: 'English' },
  { code: 'pt-BR', nativeLabel: 'Português (Brasil)', englishLabel: 'Portuguese (Brazil)' },
  { code: 'es', nativeLabel: 'Español', englishLabel: 'Spanish' },
  { code: 'fr', nativeLabel: 'Français', englishLabel: 'French' },
  { code: 'de', nativeLabel: 'Deutsch', englishLabel: 'German' },
  { code: 'it', nativeLabel: 'Italiano', englishLabel: 'Italian' },
  { code: 'ja', nativeLabel: '日本語', englishLabel: 'Japanese' },
  { code: 'ko', nativeLabel: '한국어', englishLabel: 'Korean' },
  { code: 'zh-CN', nativeLabel: '简体中文', englishLabel: 'Chinese (Simplified)' },
  { code: 'ar', nativeLabel: 'العربية', englishLabel: 'Arabic' },
  { code: 'hi', nativeLabel: 'हिन्दी', englishLabel: 'Hindi' },
  { code: 'ru', nativeLabel: 'Русский', englishLabel: 'Russian' },
  { code: 'nl', nativeLabel: 'Nederlands', englishLabel: 'Dutch' },
  { code: 'pl', nativeLabel: 'Polski', englishLabel: 'Polish' },
  { code: 'tr', nativeLabel: 'Türkçe', englishLabel: 'Turkish' },
  { code: 'sv', nativeLabel: 'Svenska', englishLabel: 'Swedish' },
  { code: 'uk', nativeLabel: 'Українська', englishLabel: 'Ukrainian' },
  { code: 'vi', nativeLabel: 'Tiếng Việt', englishLabel: 'Vietnamese' },
  { code: 'id', nativeLabel: 'Bahasa Indonesia', englishLabel: 'Indonesian' },
] as const

const PRESET_BY_PRIMARY: Record<string, string> = {
  en: 'en',
  pt: 'pt-BR',
  es: 'es',
  fr: 'fr',
  de: 'de',
  it: 'it',
  ja: 'ja',
  ko: 'ko',
  zh: 'zh-CN',
  ar: 'ar',
  hi: 'hi',
  ru: 'ru',
  nl: 'nl',
  pl: 'pl',
  tr: 'tr',
  sv: 'sv',
  uk: 'uk',
  vi: 'vi',
  id: 'id',
}

function lookupRaw(catalog: TranslationCatalog, key: string): string | null {
  const parts = key.split('.')
  let current: unknown = catalog
  for (const part of parts) {
    if (!current || typeof current !== 'object' || !(part in current)) {
      return null
    }
    current = (current as Record<string, unknown>)[part]
  }
  return typeof current === 'string' ? current : null
}

function interpolate(template: string, params?: TranslationParams): string {
  if (!params) return template
  return template.replace(/\{\{\s*([a-zA-Z0-9_]+)\s*\}\}/g, (full, name: string) => {
    const value = params[name]
    return value === undefined || value === null ? full : String(value)
  })
}

export function normalizeUiLocale(raw: string | null | undefined): UiLocale {
  const cleaned = String(raw ?? '')
    .trim()
    .toLowerCase()
    .replace(/_/g, '-')
  if (cleaned === 'pt' || cleaned.startsWith('pt-')) {
    return 'pt-BR'
  }
  return 'en'
}

export function isExplicitUiLocale(raw: string | null | undefined): raw is UiLocale {
  return raw === 'en' || raw === 'pt-BR'
}

export function sanitizePreferredLanguage(raw: string | null | undefined): string {
  const stripped = String(raw ?? '')
    .replace(/<[^>]*>/g, '')
    .replace(/[\r\n\t]+/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, MAX_PREFERRED_LANGUAGE_LENGTH)
    .trim()
  if (!stripped || stripped.toLowerCase() === 'auto') {
    return DEFAULT_PREFERRED_LANGUAGE
  }
  return stripped
}

function getBrowserLanguageTag(): string {
  if (typeof navigator === 'undefined') return ''
  const candidate =
    (Array.isArray(navigator.languages) && navigator.languages.find((l) => typeof l === 'string' && l.trim())) ||
    navigator.language ||
    ''
  return String(candidate).trim()
}

export function detectBrowserUiLocale(): UiLocale {
  const tag = getBrowserLanguageTag()
  if (!tag) return DEFAULT_UI_LOCALE
  return normalizeUiLocale(tag)
}

export function detectBrowserPreferredLanguage(): string {
  const tag = getBrowserLanguageTag()
  if (!tag) return DEFAULT_PREFERRED_LANGUAGE
  const normalized = tag.replace(/_/g, '-')
  const exactPreset = LANGUAGE_PRESETS.find(
    (preset) => preset.code !== 'auto' && preset.code.toLowerCase() === normalized.toLowerCase(),
  )
  if (exactPreset) return exactPreset.code
  const primary = normalized.split('-')[0]?.toLowerCase() ?? ''
  if (primary && PRESET_BY_PRIMARY[primary]) {
    return PRESET_BY_PRIMARY[primary]
  }
  return sanitizePreferredLanguage(normalized)
}

export function translate(
  locale: UiLocale,
  key: TranslationKey,
  params?: TranslationParams,
): string {
  const activeCatalog = CATALOGS[locale] ?? CATALOGS[DEFAULT_UI_LOCALE]
  const raw = lookupRaw(activeCatalog, key) ?? lookupRaw(CATALOGS[DEFAULT_UI_LOCALE], key)
  if (raw === null) return key
  return interpolate(raw, params)
}
