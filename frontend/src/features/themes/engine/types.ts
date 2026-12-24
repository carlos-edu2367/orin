/**
 * Tipos do tema (schema v1). A fonte é `contract/theme.schema.json`, validada no servidor; aqui ficam só os tipos que o
 * editor e o compilador usam. Campos novos entram primeiro no schema.
 */

export type ThemeVariantName = 'dark' | 'light'
export type ThemeScope = 'general' | 'chat' | 'code' | 'pulse'

/** `#rgb`, `#rrggbb` ou `#rrggbbaa`. */
export type HexColor = string
/** Cor hexadecimal ou referência a um token da variante em uso: `token:--orin-accent`. */
export type ThemeColor = string
/** `asset:<sha256>`. */
export type AssetRef = string

export type ThemePartName =
  | 'app' | 'sidebar' | 'header' | 'composer' | 'button' | 'button-primary' | 'icon-button' | 'tab' | 'chip'
  | 'badge' | 'card' | 'field' | 'modal' | 'popover' | 'bubble-user' | 'bubble-assistant' | 'code-block' | 'tool-card'

export type ThemePartState = 'hover' | 'active' | 'focus' | 'disabled'

export interface ThemePalette {
  background: HexColor
  surface: HexColor
  text: HexColor
  accent: HexColor
}

export interface ThemeVariant {
  palette: ThemePalette
  tokens?: Record<string, HexColor>
}

export type ThemeFontStack = 'orin' | 'system' | 'rounded' | 'serif' | 'mono' | 'pixel' | 'handwritten'

export interface ThemeFontFace {
  asset: AssetRef
  weight?: [number, number]
  style?: 'normal' | 'italic'
}

export interface ThemeFont {
  stack: ThemeFontStack
  faces?: ThemeFontFace[]
}

export interface ThemeGradient {
  type: 'gradient'
  kind: 'linear' | 'radial'
  angle?: number
  stops: { color: ThemeColor; at: number }[]
}

export type ThemeRepeat = 'repeat' | 'repeat-x' | 'repeat-y' | 'no-repeat'

export interface ThemeTexture {
  type: 'texture'
  image: AssetRef
  color?: ThemeColor
  size?: number | 'cover' | 'contain'
  repeat?: ThemeRepeat
}

export type ThemeFill = ThemeColor | ThemeGradient | ThemeTexture

export interface ThemeBorder {
  color?: ThemeColor
  width?: number
  style?: 'none' | 'solid' | 'dashed' | 'dotted' | 'double'
}

export interface ThemeShadow {
  x: number
  y: number
  blur: number
  spread?: number
  color: ThemeColor
  inset?: boolean
}

export interface ThemeFrame {
  image: AssetRef
  slice: [number, number, number, number]
  width: number
  repeat?: 'stretch' | 'repeat' | 'round' | 'space'
}

export interface ThemePartStateStyle {
  background?: ThemeFill
  color?: ThemeColor
  borderColor?: ThemeColor
  shadow?: ThemeShadow[]
}

export interface ThemePart {
  background?: ThemeFill
  color?: ThemeColor
  radius?: number
  border?: ThemeBorder
  shadow?: ThemeShadow[]
  frame?: ThemeFrame
  states?: Partial<Record<ThemePartState, ThemePartStateStyle>>
}

export type ThemeBlur = 0 | 4 | 8 | 12 | 16 | 24 | 32 | 40

export interface ThemeBackgroundImage {
  image: AssetRef
  fit?: 'cover' | 'contain' | 'stretch' | 'original'
  position?: { x: number; y: number }
  repeat?: ThemeRepeat
  opacity?: number
  blur?: ThemeBlur
  veil?: { color: ThemeColor; strength: number }
}

export type ThemeMotionPreset = 'float' | 'sway' | 'bounce' | 'spin' | 'pulse' | 'wiggle'
export type ThemeMotionEasing = 'linear' | 'ease' | 'ease-in' | 'ease-out' | 'ease-in-out'

/** Um quadro-chave. Cada medida ausente vale o repouso (0, escala 1, opacidade 1). */
export interface ThemeMotionStep {
  /** Momento no ciclo, de 0 a 100. */
  at: number
  /** Deslocamento em % do tamanho do adesivo. */
  x?: number
  y?: number
  /** Graus. */
  rotate?: number
  scale?: number
  /** Achatar e esticar, multiplicados por `scale`. */
  scaleX?: number
  scaleY?: number
  /** Multiplica a opacidade do adesivo. */
  opacity?: number
  /** Curva deste quadro até o próximo. */
  easing?: ThemeMotionEasing
}

/** Movimento contínuo de um adesivo: um pronto (`preset`) ou quadros-chave livres (`steps`). */
export interface ThemeMotion {
  preset?: ThemeMotionPreset
  steps?: ThemeMotionStep[]
  /** Segundos por ciclo. */
  duration?: number
  delay?: number
  /** Só com `preset`: 1 é o normal. */
  intensity?: number
  easing?: ThemeMotionEasing
  /** Vai e volta, em vez de recomeçar. */
  alternate?: boolean
  /** Ponto fixo da imagem ao girar e escalar, em %. */
  origin?: { x: number; y: number }
}

export interface ThemeFigureImage {
  image: AssetRef
  opacity?: number
  /** Só nos adesivos, em px. */
  maxSize?: number
  /** Só nos adesivos. */
  motion?: ThemeMotion
}

export type ThemeBackgroundSlot = 'app-background' | 'chat-background' | 'sidebar-background' | 'home-hero'
export type ThemeFigureSlot =
  | 'mascot' | 'assistant-avatar' | 'sticker-top-right' | 'sticker-bottom-right' | 'empty-state'

export type ThemeStickerSlot = Extract<ThemeFigureSlot, 'sticker-top-right' | 'sticker-bottom-right'>

export type ThemeImages = Partial<Record<ThemeBackgroundSlot, ThemeBackgroundImage>>
  & Partial<Record<ThemeFigureSlot, ThemeFigureImage>>

export interface ThemeLayout {
  sidebar?: { side?: 'left' | 'right'; style?: 'docked' | 'floating'; initial?: 'open' | 'collapsed' }
  header?: 'normal' | 'compact'
  density?: 'compact' | 'normal' | 'comfortable'
  composer?: { style?: 'docked' | 'floating'; width?: 'narrow' | 'wide' | 'full' }
  codePanel?: 'right' | 'left'
}

export type ThemeBubbleShape = 'rounded' | 'square' | 'cut' | 'manga' | 'pixel'

export interface ThemeShape {
  radius?: number
  borderWidth?: number
  glass?: number
  bubble?: { shape: ThemeBubbleShape; tail?: boolean }
}

export interface ThemeTerminal {
  background?: ThemeColor
  foreground?: ThemeColor
  cursor?: ThemeColor
  ansi?: HexColor[]
}

export interface ThemeDocument {
  schemaVersion: 1
  name: string
  author?: string
  version?: string
  description?: string
  variants: Partial<Record<ThemeVariantName, ThemeVariant>>
  typography?: { ui?: ThemeFont; code?: ThemeFont }
  shape?: ThemeShape
  parts?: Partial<Record<ThemePartName, ThemePart>>
  images?: ThemeImages
  layout?: ThemeLayout
  terminal?: ThemeTerminal
}

/** Dados de cada asset, medidos no servidor. */
export interface ThemeAssetInfo {
  /** Nome do arquivo servido: `<sha256>.<ext>`. */
  name: string
  kind: 'image' | 'font'
  bytes: number
  width?: number
  height?: number
  /** Luminância relativa (0 a 1), percentis 5 e 95. */
  luma?: { p5: number; p95: number }
  /** WebP com mais de um quadro. `<sha256>.blur0.webp` é o quadro parado. */
  animated?: boolean
}

/** Chave: sha256, sem o prefixo `asset:`. */
export type ThemeAssets = Record<string, ThemeAssetInfo>
