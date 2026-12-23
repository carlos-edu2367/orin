import type { CompiledChrome } from '../engine'

export type BuiltinResolvedTheme = 'dark' | 'carbon' | 'midnight' | 'forest' | 'light'

/**
 * Window background and title bar symbol colors for every built-in theme (`styles/theme.css`).
 * Sending these via `window.orinDesktop.setWindowTheme` also fixes light title bar symbols over the
 * built-in light theme (Spec Section 15).
 */
const BUILTIN_CHROME: Readonly<Record<BuiltinResolvedTheme, CompiledChrome>> = Object.freeze({
  dark: Object.freeze({ background: '#101014', symbol: '#f4f3f8' }),
  carbon: Object.freeze({ background: '#050506', symbol: '#f4f4f6' }),
  midnight: Object.freeze({ background: '#0b0f17', symbol: '#f0f4fc' }),
  forest: Object.freeze({ background: '#0c1210', symbol: '#f1f7f4' }),
  light: Object.freeze({ background: '#f2f0ec', symbol: '#14121c' }),
})

export function getBuiltinWindowChrome(theme: BuiltinResolvedTheme): CompiledChrome {
  return BUILTIN_CHROME[theme] ?? BUILTIN_CHROME.dark
}
