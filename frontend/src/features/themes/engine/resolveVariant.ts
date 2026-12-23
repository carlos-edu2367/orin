/**
 * Resolução da variante ativa conforme seção 4.5 da especificação:
 * - Se o tema define apenas uma variante (`dark` ou `light`), ela vale sempre.
 * - Se define ambas, segue a preferência da pessoa (`dark`, `light` ou `system` + `systemDark`).
 */
import { assertSafeObject, ThemeCompileError } from './errors'
import type { ThemeDocument, ThemeVariantName } from './types'

export type ThemeVariantPreference = 'dark' | 'light' | 'system'

const VALID_PREFERENCES: ReadonlySet<string> = new Set(['dark', 'light', 'system'])

export function resolveVariant(
  theme: ThemeDocument,
  preference: ThemeVariantPreference,
  systemDark: boolean,
): ThemeVariantName {
  if (!VALID_PREFERENCES.has(preference)) {
    throw new ThemeCompileError(
      'invalid_preference',
      `Preferência de variante inválida: "${String(preference)}"`,
      'preference',
    )
  }
  const themeObj = assertSafeObject(theme, 'theme')
  const variants = assertSafeObject(themeObj.variants, 'theme.variants')
  const hasDark = Object.prototype.hasOwnProperty.call(variants, 'dark') && variants.dark !== undefined
  const hasLight = Object.prototype.hasOwnProperty.call(variants, 'light') && variants.light !== undefined

  if (!hasDark && !hasLight) {
    throw new ThemeCompileError(
      'missing_variants',
      'Tema precisa definir ao menos uma variante (dark ou light)',
      'theme.variants',
    )
  }
  if (hasDark && !hasLight) return 'dark'
  if (hasLight && !hasDark) return 'light'

  if (preference === 'dark') return 'dark'
  if (preference === 'light') return 'light'
  return systemDark ? 'dark' : 'light'
}
