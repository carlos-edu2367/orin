import { ApiError } from '../../api/errors'
import {
  DEFAULT_UI_LOCALE,
  isExplicitUiLocale,
  readStoredUiLocale,
  translate,
  type TranslationKey,
  type UiLocale,
} from '../../i18n'

const ERROR_KEY_BY_CODE: Readonly<Record<string, TranslationKey>> = {
  invalid_credentials: 'common.auth.errors.invalid_credentials',
  invalid_setup_token: 'common.auth.errors.invalid_setup_token',
  setup_completed: 'common.auth.errors.setup_completed',
  weak_password: 'common.auth.errors.weak_password',
  invalid_username: 'common.auth.errors.invalid_username',
  username_taken: 'common.auth.errors.username_taken',
  last_admin: 'common.auth.errors.last_admin',
  invite_not_found: 'common.auth.errors.invite_not_found',
  invite_unavailable: 'common.auth.errors.invite_unavailable',
  invalid_scope: 'common.auth.errors.invalid_scope',
  invalid_stream_ticket: 'common.auth.errors.invalid_stream_ticket',
  shared_pool_daily_limit_reached: 'common.auth.errors.shared_pool_daily_limit_reached',
}

function resolveActiveLocale(explicit?: UiLocale): UiLocale {
  if (explicit) return explicit
  const stored = readStoredUiLocale()
  if (stored) return stored
  if (typeof document !== 'undefined' && isExplicitUiLocale(document.documentElement?.lang)) {
    return document.documentElement.lang
  }
  return DEFAULT_UI_LOCALE
}

export function authMessage(error: unknown, locale?: UiLocale): string {
  const activeLocale = resolveActiveLocale(locale)
  if (error instanceof ApiError) {
    if (error.code === 'login_locked') {
      const minutes = Math.max(1, Math.ceil((error.retryAfter ?? 60) / 60))
      return translate(activeLocale, 'common.auth.errors.login_locked', { minutes })
    }
    const key = ERROR_KEY_BY_CODE[error.code]
    if (key) return translate(activeLocale, key)
    if (error.status === 0) return translate(activeLocale, 'common.auth.errors.offline')
  }
  return translate(activeLocale, 'common.auth.errors.generic')
}
