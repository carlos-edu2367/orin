import { beforeEach, describe, expect, it } from 'vitest'
import { compileTheme } from '../../src/features/themes/engine'
import { EMPTY_COMPOSED_LAYOUT } from '../../src/features/themes/engine/layout'
import type { ThemeDocument } from '../../src/features/themes/engine/types'
import {
  applyThemeToDom,
  getActiveThemeTerminal,
  stripCustomThemeFromDom,
  type BuiltinThemePrefs,
  type ResolvedDisplayTheme,
} from '../../src/features/themes/runtime'

const PREFS: BuiltinThemePrefs = { mode: 'dark', accent: 'violet', glassIntensity: 'standard' }
const THEME: ThemeDocument = {
  schemaVersion: 1,
  name: 'Terminal',
  variants: { dark: { palette: { background: '#1b1030', surface: '#2a1a47', text: '#fff3fb', accent: '#ff5fa8' } } },
}

function customDisplay(): ResolvedDisplayTheme {
  const compiled = compileTheme(THEME, 'dark', 'code', {
    id: 'thm_term',
    assets: {},
    assetUrl: (name) => name,
    fixContrast: true,
  })
  return {
    kind: 'custom',
    scope: 'code',
    hasAnyCustomTheme: true,
    ref: 'custom:thm_term',
    themeId: 'thm_term',
    etag: 'e'.repeat(64),
    colorScheme: 'dark',
    css: compiled.css,
    attributes: compiled.attributes,
    chrome: compiled.chrome,
    layout: EMPTY_COMPOSED_LAYOUT,
    hasDualVariants: false,
    compiled,
  }
}

describe('terminal colors of the active theme', () => {
  beforeEach(() => stripCustomThemeFromDom('dark'))

  it('follows the theme on screen and goes back to the built-in colors without one', () => {
    expect(getActiveThemeTerminal()).toBeNull()
    applyThemeToDom(customDisplay(), PREFS)
    expect(getActiveThemeTerminal()?.ansi).toHaveLength(16)
    applyThemeToDom(
      {
        kind: 'builtin',
        scope: 'general',
        hasAnyCustomTheme: true,
        builtinMode: 'dark',
        layout: EMPTY_COMPOSED_LAYOUT,
        chrome: { background: '#0b0a14', symbol: '#ffffff' },
      },
      PREFS,
    )
    expect(getActiveThemeTerminal()).toBeNull()
    applyThemeToDom(customDisplay(), PREFS)
    stripCustomThemeFromDom('dark')
    expect(getActiveThemeTerminal()).toBeNull()
  })
})
