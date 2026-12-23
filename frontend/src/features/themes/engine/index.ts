/**
 * API pública do motor de compilação de temas personalizados do Orin.
 *
 * Pontos de extensão reservados para a Onda 3:
 * - `layout` (`engine/layout.ts`, dono 3A)
 * - `images` (`engine/images.ts`, dono 3D)
 * - `bubbles` (`engine/bubbles.ts`, dono 3E)
 */
export * from './types'
export { ThemeCompileError } from './errors'
export {
  HEX_COLOR_RE,
  OPAQUE_HEX_RE,
  adjustLightnessForContrast,
  adjustLightnessForContrastMulti,
  blendOver,
  contrastRatio,
  formatCssColor,
  formatHex,
  formatRgba,
  formatRgbSlash,
  formatRgbTriplet,
  isValidHex,
  isValidOpaqueHex,
  linearToSrgb,
  mixOklab,
  oklabDistance,
  oklabToOklch,
  oklabToRgb,
  oklchToOklab,
  oklchToRgb,
  parseCssColor,
  parseHex,
  parseOpaqueHex,
  relativeLuminance,
  rgbToOklab,
  rgbToOklch,
  shiftOklchLightness,
  srgbToLinear,
  type Oklab,
  type Oklch,
  type Rgb,
  type Rgba,
} from './color'
export {
  ALLOWED_COLOR_TOKENS,
  RGB_TOKEN_MAP,
  deriveTokens,
  recomputeRgbTriplets,
} from './deriveTokens'
export {
  checkContrast,
  fixContrast,
  type ContrastCheckStatus,
  type ContrastFix,
  type ContrastIssue,
  type ContrastPair,
  type ContrastReport,
  type FixContrastContext,
  type FixContrastResult,
} from './contrast'
export { resolveVariant, type ThemeVariantPreference } from './resolveVariant'
export { compileLayout, type CompiledLayout } from './layout'
export {
  BACKGROUND_SLOTS,
  FIGURE_SLOTS,
  STICKER_SLOTS,
  compileImages,
  type ImageCompileContext,
} from './images'
export { BUBBLE_SHAPES, compileBubbles, type CompiledBubbles } from './bubbles'
export {
  THEME_COMPILER_VERSION,
  compileTheme,
  type CompiledChrome,
  type CompiledTerminal,
  type CompiledTheme,
  type CompileThemeOptions,
  type ThemeCompileWarning,
} from './compileTheme'
