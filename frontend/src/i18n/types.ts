import type commonEn from './locales/en/common.json'
import type headerEn from './locales/en/header.json'
import type onboardingEn from './locales/en/onboarding.json'
import type orinPcEn from './locales/en/orinPc.json'
import type pulseEn from './locales/en/pulse.json'
import type settingsEn from './locales/en/settings.json'
import type themeCssEn from './locales/en/themeCss.json'
import type themeEditorEn from './locales/en/themeEditor.json'
import type themeGalleryEn from './locales/en/themeGallery.json'
import type themeImagesEn from './locales/en/themeImages.json'
import type themeProposalEn from './locales/en/themeProposal.json'

export const SUPPORTED_UI_LOCALES = ['en', 'pt-BR'] as const
export type UiLocale = (typeof SUPPORTED_UI_LOCALES)[number]

export const I18N_NAMESPACES = [
  'common',
  'header',
  'settings',
  'onboarding',
  'pulse',
  'orinPc',
  'themeCss',
  'themeEditor',
  'themeGallery',
  'themeImages',
  'themeProposal',
] as const
export type I18nNamespace = (typeof I18N_NAMESPACES)[number]

export type TranslationCatalog = {
  common: typeof commonEn
  header: typeof headerEn
  settings: typeof settingsEn
  onboarding: typeof onboardingEn
  pulse: typeof pulseEn
  orinPc: typeof orinPcEn
  themeCss: typeof themeCssEn
  themeEditor: typeof themeEditorEn
  themeGallery: typeof themeGalleryEn
  themeImages: typeof themeImagesEn
  themeProposal: typeof themeProposalEn
}

type NestedKeyOf<T, Prefix extends string = ''> = T extends string
  ? Prefix
  : T extends Record<string, unknown>
    ? {
        [K in keyof T & string]: NestedKeyOf<T[K], Prefix extends '' ? K : `${Prefix}.${K}`>
      }[keyof T & string]
    : never

export type TranslationKey = NestedKeyOf<TranslationCatalog>

export type TranslationParams = Record<string, string | number>

export type TranslateFn = (key: TranslationKey, params?: TranslationParams) => string

export type LanguagePreset = {
  code: string
  nativeLabel: string
  englishLabel: string
}
