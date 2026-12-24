/**
 * Compilador puro de temas personalizados do Orin (Pacote 2C).
 *
 * Gera:
 * - `css`: blocos `@font-face` (se houver), o bloco das superfícies protegidas e o bloco
 *   `html[data-custom-theme][data-custom-theme][data-custom-theme] { ... }`, os dois só com variáveis CSS.
 * - `attributes`: `data-custom-theme`, `data-theme-scope` e (se definido) `data-bubble-shape`, `data-bubble-tail`.
 * - `warnings`: avisos estruturados (borda oculta, contraste, textura ignorada, clamp de sombra).
 * - `colorScheme`: `'dark' | 'light'`.
 * - `chrome`: `{ background, symbol }` em hex opaco para a barra da janela Desktop.
 * - `terminal`: `{ background, foreground, cursor, ansi }` resolvidos para o xterm.
 *
 * Herança de peças (`button-primary` -> `button`):
 * - `button-primary` herda `radius`, `border`, `shadow`, `frame` e `states.*.borderColor`/`shadow` de `button`
 *   quando não os define.
 * - `button-primary` NÃO herda `background` nem `color` (nem `states.*.background`/`color`) de `button`,
 *   para preservar o contraste de ação primária no acento do tema. Quando `button-primary` define apenas
 *   estados de `background`/`color` sem base, cai nos tokens `--orin-accent` / `--orin-accent-ink`.
 *
 * Variáveis de imagem (`--orin-image-*`): documentadas em `engine/images.ts` para consumo na Onda 3D.
 */
import { compileBubbles } from './bubbles'
import {
  adjustLightnessForContrast,
  blendOver,
  contrastRatio,
  formatCssColor,
  formatHex,
  oklchToRgb,
  parseCssColor,
  parseHex,
  parseOpaqueHex,
  rgbToOklch,
  type Rgb,
  type Rgba,
} from './color'
import { checkContrast, fixContrast } from './contrast'
import { ALLOWED_COLOR_TOKENS, deriveTokens } from './deriveTokens'
import {
  assertNoForbiddenKeys,
  assertSafeObject,
  clampFiniteNumber,
  formatNumber,
  ThemeCompileError,
} from './errors'
import { compileImages } from './images'
import { compileLayout } from './layout'
import type {
  HexColor,
  ThemeAssetInfo,
  ThemeAssets,
  ThemeBlur,
  ThemeBorder,
  ThemeColor,
  ThemeDocument,
  ThemeFont,
  ThemeFontStack,
  ThemePart,
  ThemePartName,
  ThemePartState,
  ThemePartStateStyle,
  ThemeScope,
  ThemeShape,
  ThemeTerminal,
  ThemeVariant,
  ThemeVariantName,
} from './types'

/**
 * Versão da saída do compilador de temas.
 * Incremente sempre que mudar o CSS/atributos gerados, tokens derivados, contraste ou peças,
 * para invalidar caches compilados antigos gravados no localStorage.
 */
export const THEME_COMPILER_VERSION = 2

export interface CompileThemeOptions {
  readonly id: string
  readonly assets: ThemeAssets
  readonly assetUrl: (name: string) => string
  readonly fixContrast: boolean
  /** Fonts shipped by Orin (presets). A font from a package could draw other words, so it never reaches protected surfaces. */
  readonly trustedFonts?: boolean
}

export interface ThemeCompileWarning {
  readonly code:
    | 'border_hidden'
    | 'contrast_low'
    | 'contrast_fixed'
    | 'contrast_texture_skipped'
    | 'shadow_clamped'
  readonly message: string
  readonly path?: string
}

export interface CompiledChrome {
  readonly background: HexColor
  readonly symbol: HexColor
}

export interface CompiledTerminal {
  readonly background: HexColor
  readonly foreground: HexColor
  readonly cursor: HexColor
  readonly ansi: readonly [
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
    HexColor,
  ]
}

export interface CompiledTheme {
  readonly css: string
  readonly attributes: Record<string, string>
  readonly warnings: ThemeCompileWarning[]
  readonly colorScheme: ThemeVariantName
  readonly chrome: CompiledChrome
  readonly terminal: CompiledTerminal
}

const MAX_CSS_BYTES = 65536
const THEME_ID_RE = /^[a-zA-Z0-9._:-]{1,128}$/
const ASSET_REF_RE = /^asset:([0-9a-f]{64})$/
const ASSET_NAME_RE = /^[0-9a-f]{64}(?:\.blur(?:0|4|8|12|16|24|32|40))?\.(?:png|webp|jpg|jpeg|woff2)$/
const SAFE_URL_RE = /^[a-zA-Z0-9._~:/?#[\]@!$&*+,;=%-]+$/
const UNSAFE_URL_CHARS_RE = /["'()\\<>{};\r\n\t\s]/

const VALID_SCOPES: ReadonlySet<ThemeScope> = new Set(['general', 'chat', 'code', 'pulse'])
const VALID_VARIANTS: ReadonlySet<ThemeVariantName> = new Set(['dark', 'light'])

const FONT_STACKS_UI: Readonly<Record<ThemeFontStack, string>> = {
  orin: "'Plus Jakarta Sans', 'Inter', 'Geist', -apple-system, BlinkMacSystemFont, sans-serif",
  system: "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif",
  rounded: "'Nunito', 'Quicksand', 'SF Pro Rounded', ui-rounded, system-ui, sans-serif",
  serif: "'Georgia', 'Iowan Old Style', 'Cambria', 'Times New Roman', serif",
  mono: "'JetBrains Mono', 'Geist Mono', ui-monospace, 'Cascadia Code', Menlo, Consolas, monospace",
  pixel: "'Silkscreen', 'Press Start 2P', 'VT323', ui-monospace, monospace",
  handwritten: "'Caveat', 'Patrick Hand', 'Segoe Print', cursive",
}

const FONT_STACKS_CODE: Readonly<Record<ThemeFontStack, string>> = {
  orin: "'JetBrains Mono', 'Geist Mono', monospace",
  system: "ui-monospace, 'Cascadia Code', 'SF Mono', Menlo, Consolas, monospace",
  rounded: "'JetBrains Mono', 'Geist Mono', ui-monospace, monospace",
  serif: "'Courier New', Courier, ui-monospace, monospace",
  mono: "'JetBrains Mono', 'Geist Mono', ui-monospace, 'Cascadia Code', Menlo, Consolas, monospace",
  pixel: "'VT323', 'Press Start 2P', ui-monospace, monospace",
  handwritten: "'JetBrains Mono', ui-monospace, monospace",
}

const FONT_STYLES: ReadonlySet<string> = new Set(['normal', 'italic'])
const BORDER_STYLES: ReadonlySet<string> = new Set(['none', 'solid', 'dashed', 'dotted', 'double'])
const REPEAT_VALUES: ReadonlySet<string> = new Set(['repeat', 'repeat-x', 'repeat-y', 'no-repeat'])
const FRAME_REPEATS: ReadonlySet<string> = new Set(['stretch', 'repeat', 'round', 'space'])
const GRADIENT_KINDS: ReadonlySet<string> = new Set(['linear', 'radial'])

/** Igual a `PART_STATES` em `frontend/scripts/theme-parts-css.mjs` e `theme.schema.json`. */
const PART_STATES: Readonly<Partial<Record<ThemePartName, readonly ThemePartState[]>>> = {
  button: ['hover', 'active', 'disabled'],
  'button-primary': ['hover', 'active', 'disabled'],
  'icon-button': ['hover', 'active', 'disabled'],
  tab: ['hover'],
  chip: ['hover'],
  card: ['hover'],
  'tool-card': ['hover'],
  'bubble-user': ['hover'],
  'bubble-assistant': ['hover'],
  field: ['hover', 'focus', 'disabled'],
}

/** Peças que recebem derivação discreta de hover (~0.04 L OKLCH) para fundo sólido sem hover explícito. */
const AUTO_HOVER_PARTS: ReadonlySet<ThemePartName> = new Set([
  'button',
  'button-primary',
  'icon-button',
  'tab',
  'chip',
  'card',
])

/** Peças aninháveis que leem `-rest` em `themeParts.css`. */
const NESTABLE_PARTS: ReadonlySet<ThemePartName> = new Set(['card', 'tool-card'])

/** Peças cujo estado selecionado/erro depende da cor da borda: borda 0/none vira 1px solid transparent. */
const PROTECTED_BORDER_PARTS: ReadonlySet<ThemePartName> = new Set(['field', 'card', 'tab', 'chip'])

type PartPropName = 'background' | 'color' | 'radius' | 'border' | 'shadow' | 'frame'

const FULL_PART_PROPS: readonly PartPropName[] = ['background', 'color', 'radius', 'border', 'shadow', 'frame']
const NO_FRAME_PART_PROPS: readonly PartPropName[] = ['background', 'color', 'radius', 'border', 'shadow']

const PART_ALLOWED_PROPS: Readonly<Record<ThemePartName, readonly PartPropName[]>> = {
  app: ['background', 'color'],
  sidebar: FULL_PART_PROPS,
  header: FULL_PART_PROPS,
  composer: FULL_PART_PROPS,
  button: FULL_PART_PROPS,
  'button-primary': FULL_PART_PROPS,
  'icon-button': FULL_PART_PROPS,
  tab: FULL_PART_PROPS,
  chip: FULL_PART_PROPS,
  badge: NO_FRAME_PART_PROPS,
  card: FULL_PART_PROPS,
  field: NO_FRAME_PART_PROPS,
  modal: FULL_PART_PROPS,
  popover: FULL_PART_PROPS,
  'bubble-user': FULL_PART_PROPS,
  'bubble-assistant': FULL_PART_PROPS,
  'code-block': FULL_PART_PROPS,
  'tool-card': FULL_PART_PROPS,
}

const ALLOWED_TOP_KEYS: ReadonlySet<string> = new Set([
  'schemaVersion',
  'name',
  'author',
  'version',
  'description',
  'variants',
  'typography',
  'shape',
  'parts',
  'images',
  'layout',
  'terminal',
])

/** Hash determinístico FNV-1a 32-bit em 8 dígitos hexadecimais. */
function fnv1aHex(input: string): string {
  let hash = 0x811c9dc5
  for (let i = 0; i < input.length; i += 1) {
    hash ^= input.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193)
  }
  return (hash >>> 0).toString(16).padStart(8, '0')
}

function validateSafeUrl(url: string, path: string): string {
  if (
    typeof url !== 'string' ||
    url.length === 0 ||
    url.length > 2048 ||
    UNSAFE_URL_CHARS_RE.test(url) ||
    !SAFE_URL_RE.test(url)
  ) {
    throw new ThemeCompileError('unsafe_url', `URL de asset insegura: "${String(url)}"`, path)
  }
  if (/^(?:javascript|data|vbscript):/i.test(url)) {
    throw new ThemeCompileError('unsafe_url_scheme', 'Esquema de URL não permitido', path)
  }
  return url
}

function createAssetUrlResolver(
  assets: ThemeAssets,
  assetUrl: (name: string) => string,
  stillUrls: Map<string, string>,
): (assetRef: string, expectedKind: 'image' | 'font', path: string, blur?: ThemeBlur) => string {
  assertSafeObject(assets, 'options.assets')
  return (assetRef, expectedKind, path, blur = 0) => {
    if (typeof assetRef !== 'string') {
      throw new ThemeCompileError('invalid_asset_ref', 'Referência de asset deve ser string', path)
    }
    const match = ASSET_REF_RE.exec(assetRef)
    if (!match) {
      throw new ThemeCompileError('invalid_asset_ref', `Referência de asset inválida: "${assetRef}"`, path)
    }
    const sha = match[1]
    if (!Object.prototype.hasOwnProperty.call(assets, sha)) {
      throw new ThemeCompileError('missing_asset', `Asset ausente no pacote: "${sha}"`, path)
    }
    const info: ThemeAssetInfo = assets[sha]
    if (!info || info.kind !== expectedKind) {
      throw new ThemeCompileError(
        'invalid_asset_kind',
        `Asset "${sha}" deveria ser "${expectedKind}"`,
        path,
      )
    }
    const fileName = blur > 0 ? `${sha}.blur${blur}.webp` : info.name
    if (typeof fileName !== 'string' || !ASSET_NAME_RE.test(fileName)) {
      throw new ThemeCompileError('invalid_asset_name', `Nome de asset inválido: "${String(fileName)}"`, path)
    }
    const url = validateSafeUrl(assetUrl(fileName), path)
    if (info.animated === true && blur === 0) {
      stillUrls.set(url, validateSafeUrl(assetUrl(`${sha}.blur0.webp`), path))
    }
    return url
  }
}

function resolveColorValue(
  color: unknown,
  tokens: Record<string, string>,
  path: string,
): { css: string; rgba: Rgba; isSolid: true } {
  if (typeof color !== 'string') {
    throw new ThemeCompileError('invalid_color', 'Cor deve ser string', path)
  }
  if (color.startsWith('token:')) {
    const tokenName = color.slice('token:'.length)
    if (!ALLOWED_COLOR_TOKENS.has(tokenName)) {
      throw new ThemeCompileError('unknown_token', `Referência a token desconhecido: "${tokenName}"`, path)
    }
    const val = tokens[tokenName]
    const parsed = val ? parseCssColor(val) : null
    if (!parsed) {
      throw new ThemeCompileError('unresolved_token', `Token sem cor válida: "${tokenName}"`, path)
    }
    return { css: val, rgba: parsed, isSolid: true }
  }
  const parsed = parseHex(color, path)
  return { css: formatCssColor(parsed), rgba: parsed, isSolid: true }
}

interface SerializedFill {
  readonly css: string
  readonly solidRgba?: Rgba
}

function serializeFill(
  fill: unknown,
  tokens: Record<string, string>,
  resolveAssetUrl: (ref: string, kind: 'image' | 'font', path: string) => string,
  path: string,
): SerializedFill {
  if (typeof fill === 'string') {
    const resolved = resolveColorValue(fill, tokens, path)
    return { css: resolved.css, solidRgba: resolved.rgba }
  }
  const obj = assertSafeObject(fill, path)
  if (obj.type === 'gradient') {
    for (const key of Object.keys(obj)) {
      if (key !== 'type' && key !== 'kind' && key !== 'angle' && key !== 'stops') {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}.${key}`)
      }
    }
    if (typeof obj.kind !== 'string' || !GRADIENT_KINDS.has(obj.kind)) {
      throw new ThemeCompileError('invalid_gradient_kind', `Tipo de gradiente inválido`, `${path}.kind`)
    }
    if (!Array.isArray(obj.stops) || obj.stops.length < 2 || obj.stops.length > 4) {
      throw new ThemeCompileError('invalid_gradient_stops', 'Gradiente exige entre 2 e 4 paradas', `${path}.stops`)
    }
    const stopsCss: string[] = []
    for (let i = 0; i < obj.stops.length; i += 1) {
      const stop = assertSafeObject(obj.stops[i], `${path}.stops[${i}]`)
      for (const key of Object.keys(stop)) {
        if (key !== 'color' && key !== 'at') {
          throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}.stops[${i}].${key}`)
        }
      }
      const c = resolveColorValue(stop.color, tokens, `${path}.stops[${i}].color`)
      const at = clampFiniteNumber(stop.at, 0, 100, `${path}.stops[${i}].at`)
      stopsCss.push(`${c.css} ${formatNumber(at, 2)}%`)
    }
    if (obj.kind === 'linear') {
      const angle = obj.angle !== undefined ? clampFiniteNumber(obj.angle, 0, 360, `${path}.angle`) : 180
      return { css: `linear-gradient(${formatNumber(angle, 2)}deg, ${stopsCss.join(', ')})` }
    }
    return { css: `radial-gradient(circle, ${stopsCss.join(', ')})` }
  }

  if (obj.type === 'texture') {
    for (const key of Object.keys(obj)) {
      if (key !== 'type' && key !== 'image' && key !== 'color' && key !== 'size' && key !== 'repeat') {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}.${key}`)
      }
    }
    if (typeof obj.image !== 'string') {
      throw new ThemeCompileError('missing_asset', 'Imagem de textura obrigatória', `${path}.image`)
    }
    const url = resolveAssetUrl(obj.image, 'image', `${path}.image`)
    const colorPart = obj.color !== undefined
      ? `${resolveColorValue(obj.color, tokens, `${path}.color`).css} `
      : ''
    let sizeCss = 'auto'
    if (obj.size !== undefined) {
      if (obj.size === 'cover' || obj.size === 'contain') {
        sizeCss = obj.size
      } else {
        const px = clampFiniteNumber(obj.size, 8, 1024, `${path}.size`, true)
        sizeCss = `${px}px`
      }
    }
    const repeat = obj.repeat ?? 'repeat'
    if (typeof repeat !== 'string' || !REPEAT_VALUES.has(repeat)) {
      throw new ThemeCompileError('invalid_repeat', `Repetição inválida: "${String(repeat)}"`, `${path}.repeat`)
    }
    return { css: `${colorPart}url("${url}") center / ${sizeCss} ${repeat}` }
  }

  throw new ThemeCompileError('invalid_fill', 'Preenchimento inválido', path)
}

function serializeShadows(
  shadows: unknown,
  tokens: Record<string, string>,
  warnings: ThemeCompileWarning[],
  path: string,
): string {
  if (!Array.isArray(shadows) || shadows.length > 3) {
    throw new ThemeCompileError('invalid_shadows', 'Sombras devem ser array de 0 a 3 itens', path)
  }
  if (shadows.length === 0) return 'none'

  const parts: string[] = []
  for (let i = 0; i < shadows.length; i += 1) {
    const sh = assertSafeObject(shadows[i], `${path}[${i}]`)
    for (const key of Object.keys(sh)) {
      if (key !== 'x' && key !== 'y' && key !== 'blur' && key !== 'spread' && key !== 'color' && key !== 'inset') {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}[${i}].${key}`)
      }
    }
    let x = clampFiniteNumber(sh.x, -24, 24, `${path}[${i}].x`)
    let y = clampFiniteNumber(sh.y, -24, 24, `${path}[${i}].y`)
    let blur = clampFiniteNumber(sh.blur, 0, 24, `${path}[${i}].blur`)
    let spread = sh.spread !== undefined ? clampFiniteNumber(sh.spread, -24, 24, `${path}[${i}].spread`) : 0
    const inset = sh.inset === undefined ? false : sh.inset
    if (typeof inset !== 'boolean') {
      throw new ThemeCompileError('invalid_boolean', 'inset deve ser booleano', `${path}[${i}].inset`)
    }

    // Limite de alcance externo (seção 9.2): max(|x|,|y|) + blur + max(0, spread) <= 24px
    if (!inset) {
      const reach = Math.max(Math.abs(x), Math.abs(y)) + blur + Math.max(0, spread)
      if (reach > 24) {
        const scale = 24 / reach
        x *= scale
        y *= scale
        blur *= scale
        if (spread > 0) spread *= scale
        warnings.push({
          code: 'shadow_clamped',
          message: 'Alcance externo de sombra limitado a 24px para proteger elementos vizinhos.',
          path: `${path}[${i}]`,
        })
      }
    }

    const c = resolveColorValue(sh.color, tokens, `${path}[${i}].color`)
    const prefix = inset ? 'inset ' : ''
    const spreadPart = sh.spread !== undefined ? ` ${formatNumber(spread, 2)}px` : ''
    parts.push(`${prefix}${formatNumber(x, 2)}px ${formatNumber(y, 2)}px ${formatNumber(blur, 2)}px${spreadPart} ${c.css}`)
  }
  return parts.join(', ')
}

function serializeFrame(
  frame: unknown,
  resolveAssetUrl: (ref: string, kind: 'image' | 'font', path: string) => string,
  path: string,
): { css: string; width: number } {
  const obj = assertSafeObject(frame, path)
  for (const key of Object.keys(obj)) {
    if (key !== 'image' && key !== 'slice' && key !== 'width' && key !== 'repeat') {
      throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}.${key}`)
    }
  }
  if (typeof obj.image !== 'string') {
    throw new ThemeCompileError('missing_asset', 'Imagem da moldura obrigatória', `${path}.image`)
  }
  const url = resolveAssetUrl(obj.image, 'image', `${path}.image`)
  if (!Array.isArray(obj.slice) || obj.slice.length !== 4) {
    throw new ThemeCompileError('invalid_frame_slice', 'slice deve ter 4 inteiros', `${path}.slice`)
  }
  const slices = obj.slice.map((v, i) => clampFiniteNumber(v, 0, 1024, `${path}.slice[${i}]`, true))
  const width = clampFiniteNumber(obj.width, 1, 32, `${path}.width`)
  const repeat = obj.repeat ?? 'stretch'
  if (typeof repeat !== 'string' || !FRAME_REPEATS.has(repeat)) {
    throw new ThemeCompileError('invalid_frame_repeat', `Repetição de moldura inválida`, `${path}.repeat`)
  }
  return {
    css: `url("${url}") ${slices.join(' ')} / ${formatNumber(width, 2)}px ${repeat}`,
    width,
  }
}

function deriveDiscreteHoverColor(solid: Rgba, pageBg: Rgb, textColor: Rgb): string {
  const bgL = rgbToOklch(pageBg).L
  const fgLch = rgbToOklch(solid)
  const resolveHoverBg = (delta: number): { shifted: Rgb; blended: Rgb; ratio: number } => {
    const shifted = oklchToRgb({
      L: Math.min(1, Math.max(0, fgLch.L + delta)),
      C: fgLch.C,
      h: fgLch.h,
    })
    const blended = solid.a < 1 ? blendOver({ ...shifted, a: solid.a }, pageBg) : shifted
    return { shifted, blended, ratio: contrastRatio(textColor, blended) }
  }

  const baseBlended = solid.a < 1 ? blendOver(solid, pageBg) : solid
  const baseRatio = contrastRatio(textColor, baseBlended)

  // Desloca ~0.04 em L para longe do fundo (no escuro clareia; no claro escurece; inverte nos extremos)
  let preferredDelta = bgL < 0.5 ? 0.04 : -0.04
  if (fgLch.L + preferredDelta > 0.98 || fgLch.L + preferredDelta < 0.04) {
    preferredDelta = -preferredDelta
  }

  const primary = resolveHoverBg(preferredDelta)
  if (primary.ratio >= 4.5) {
    return formatCssColor({ ...primary.shifted, a: solid.a })
  }

  // Se o deslocamento preferido derrubou o contraste abaixo de 4,5:1, tenta inverter a direção
  const invertedDelta = -preferredDelta
  const inverted = resolveHoverBg(invertedDelta)
  if (inverted.ratio >= 4.5 && formatHex(inverted.shifted) !== formatHex(solid)) {
    return formatCssColor({ ...inverted.shifted, a: solid.a })
  }

  // Se base já passa 4,5:1, reduz o passo até o maior deslocamento que preserva >= 4,5:1
  if (baseRatio >= 4.5) {
    for (const dir of [invertedDelta, preferredDelta]) {
      let lo = 0
      let hi = Math.abs(dir)
      const sign = dir >= 0 ? 1 : -1
      let bestShifted: Rgb | null = null
      for (let i = 0; i < 12; i += 1) {
        const mid = (lo + hi) * 0.5
        const candidate = resolveHoverBg(sign * mid)
        if (candidate.ratio >= 4.5) {
          bestShifted = candidate.shifted
          lo = mid
        } else {
          hi = mid
        }
      }
      if (bestShifted && formatHex(bestShifted) !== formatHex(solid)) {
        return formatCssColor({ ...bestShifted, a: solid.a })
      }
    }
    return formatCssColor(solid)
  }

  // Se a base já estava abaixo de 4,5:1 (fixContrast=false), escolhe a direção com maior contraste
  const chosen = inverted.ratio > primary.ratio ? inverted.shifted : primary.shifted
  return formatCssColor({ ...chosen, a: solid.a })
}

function compileFont(
  role: 'ui' | 'code',
  font: ThemeFont,
  resolveAssetUrl: (ref: string, kind: 'image' | 'font', path: string) => string,
  fontFacesOut: string[],
): string {
  const path = `typography.${role}`
  const obj = assertSafeObject(font, path)
  for (const key of Object.keys(obj)) {
    if (key !== 'stack' && key !== 'faces') {
      throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}.${key}`)
    }
  }
  const stackKey = obj.stack
  const stackTable = role === 'ui' ? FONT_STACKS_UI : FONT_STACKS_CODE
  if (typeof stackKey !== 'string' || !Object.prototype.hasOwnProperty.call(stackTable, stackKey)) {
    throw new ThemeCompileError('invalid_font_stack', `Pilha de fontes inválida: "${String(stackKey)}"`, `${path}.stack`)
  }
  const fallbackStack = stackTable[stackKey as ThemeFontStack]

  if (obj.faces === undefined) {
    return fallbackStack
  }
  if (!Array.isArray(obj.faces) || obj.faces.length < 1 || obj.faces.length > 4) {
    throw new ThemeCompileError('invalid_font_faces', 'faces deve conter entre 1 e 4 itens', `${path}.faces`)
  }

  const faceSignatureParts: string[] = [role]
  const resolvedFaces: Array<{ url: string; weight: string; style: string }> = []
  for (let i = 0; i < obj.faces.length; i += 1) {
    const face = assertSafeObject(obj.faces[i], `${path}.faces[${i}]`)
    for (const key of Object.keys(face)) {
      if (key !== 'asset' && key !== 'weight' && key !== 'style') {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}.faces[${i}].${key}`)
      }
    }
    if (typeof face.asset !== 'string') {
      throw new ThemeCompileError('missing_asset', 'Asset da fonte obrigatório', `${path}.faces[${i}].asset`)
    }
    const url = resolveAssetUrl(face.asset, 'font', `${path}.faces[${i}].asset`)
    let weightCss = '100 900'
    if (face.weight !== undefined) {
      if (!Array.isArray(face.weight) || face.weight.length !== 2) {
        throw new ThemeCompileError('invalid_font_weight', 'weight deve ter [min, max]', `${path}.faces[${i}].weight`)
      }
      const w0 = clampFiniteNumber(face.weight[0], 100, 900, `${path}.faces[${i}].weight[0]`, true)
      const w1 = clampFiniteNumber(face.weight[1], 100, 900, `${path}.faces[${i}].weight[1]`, true)
      weightCss = w0 <= w1 ? `${w0} ${w1}` : `${w1} ${w0}`
    }
    const style = face.style ?? 'normal'
    if (typeof style !== 'string' || !FONT_STYLES.has(style)) {
      throw new ThemeCompileError('invalid_font_style', `Estilo de fonte inválido: "${String(style)}"`, `${path}.faces[${i}].style`)
    }
    faceSignatureParts.push(`${face.asset}:${weightCss}:${style}`)
    resolvedFaces.push({ url, weight: weightCss, style })
  }

  const familyName = `orin-theme-${fnv1aHex(faceSignatureParts.join('|'))}`
  for (const rf of resolvedFaces) {
    fontFacesOut.push(
      `@font-face {\n  font-family: '${familyName}';\n  src: url("${rf.url}") format("woff2");\n  font-weight: ${rf.weight};\n  font-style: ${rf.style};\n  font-display: swap;\n}`,
    )
  }

  return `'${familyName}', ${fallbackStack}`
}

function compileShape(
  shape: ThemeShape | undefined,
  variant: ThemeVariantName,
  vars: Record<string, string>,
  warnings: ThemeCompileWarning[],
): void {
  if (shape === undefined) return
  const obj = assertSafeObject(shape, 'shape')
  for (const key of Object.keys(obj)) {
    if (key !== 'radius' && key !== 'borderWidth' && key !== 'glass' && key !== 'bubble') {
      throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `shape.${key}`)
    }
  }

  if (obj.radius !== undefined) {
    const mult = clampFiniteNumber(obj.radius, 0, 2, 'shape.radius')
    const scalePx = (base: number): string => `${formatNumber(base * mult, 2)}px`
    for (const r of [6, 7, 8, 9, 10, 12, 14, 16] as const) {
      vars[`--orin-r-${r}`] = scalePx(r)
    }
    vars['--radius'] = scalePx(16)
    vars['--radius-sm'] = scalePx(10)
    vars['--orin-radius-card'] = scalePx(24)
    vars['--orin-radius-sheet'] = scalePx(32)
    vars['--orin-r-pill'] = mult === 0 ? '0px' : '999px'
    vars['--orin-radius-pill'] = mult === 0 ? '0px' : '9999px'
  }

  if (obj.borderWidth !== undefined) {
    const bw = clampFiniteNumber(obj.borderWidth, 0, 4, 'shape.borderWidth')
    vars['--orin-border-w'] = `${formatNumber(bw, 2)}px`
    if (bw === 0) {
      warnings.push({
        code: 'border_hidden',
        message: 'Largura global de borda 0 pode ocultar estados indicados apenas pela borda.',
        path: 'shape.borderWidth',
      })
    }
  }

  if (obj.glass !== undefined) {
    const glass = clampFiniteNumber(obj.glass, 0, 2, 'shape.glass')
    const isDark = variant === 'dark'
    if (glass === 0) {
      vars['--orin-glass-blur-sm'] = '0px'
      vars['--orin-glass-blur-md'] = '0px'
      vars['--orin-glass-blur-lg'] = '0px'
      vars['--orin-glass-saturate'] = '100%'
      vars['--orin-glass-fill-subtle'] = 'rgb(var(--orin-surface-rgb) / 1)'
      vars['--orin-glass-fill-elevated'] = 'rgb(var(--orin-surface-rgb) / 1)'
      vars['--orin-glass-fill-sheet'] = 'rgb(var(--orin-surface-rgb) / 1)'
      vars['--orin-glass-fill-pill'] = 'rgb(var(--orin-surface-rgb) / 1)'
      vars['--orin-glass-fill-top'] = 'rgb(var(--orin-surface-rgb) / 1)'
    } else {
      vars['--orin-glass-blur-sm'] = `${formatNumber(14 * glass, 2)}px`
      vars['--orin-glass-blur-md'] = `${formatNumber(28 * glass, 2)}px`
      vars['--orin-glass-blur-lg'] = `${formatNumber(44 * glass, 2)}px`
      vars['--orin-glass-saturate'] = `${formatNumber(100 + 60 * glass, 2)}%`

      // Interpola opacidade: glass=0 -> 1 (opaco), glass=1 -> padrão do liquidGlass.css, glass=2 -> mais translúcido
      const baseAlpha = isDark
        ? { subtle: 0.44, elevated: 0.72, sheet: 0.9, pill: 0.56, top: 0.08 }
        : { subtle: 0.7, elevated: 0.88, sheet: 0.95, pill: 0.8, top: 0.94 }
      const scaleAlpha = (nominal: number, minAlpha: number): string => {
        const a = glass <= 1
          ? 1 - (1 - nominal) * glass
          : Math.max(minAlpha, nominal - (nominal - minAlpha) * (glass - 1))
        return formatNumber(a, 3)
      }
      vars['--orin-glass-fill-subtle'] = `rgb(var(--orin-surface-rgb) / ${scaleAlpha(baseAlpha.subtle, 0.28)})`
      vars['--orin-glass-fill-elevated'] = `rgb(var(--orin-surface-rgb) / ${scaleAlpha(baseAlpha.elevated, 0.52)})`
      vars['--orin-glass-fill-sheet'] = `rgb(var(--orin-surface-rgb) / ${scaleAlpha(baseAlpha.sheet, 0.76)})`
      vars['--orin-glass-fill-pill'] = `rgb(var(--orin-surface-rgb) / ${scaleAlpha(baseAlpha.pill, 0.36)})`
      vars['--orin-glass-fill-top'] = isDark
        ? `rgb(var(--orin-text-rgb) / ${formatNumber(Math.min(0.18, baseAlpha.top * glass), 3)})`
        : `rgb(var(--orin-surface-rgb) / ${scaleAlpha(baseAlpha.top, 0.8)})`
    }
  }
}

function validatePartDefinition(partName: ThemePartName, rawPart: unknown): ThemePart {
  const path = `parts.${partName}`
  const obj = assertSafeObject(rawPart, path)
  const allowedProps = new Set<string>(PART_ALLOWED_PROPS[partName])
  const allowedStates = new Set<string>(PART_STATES[partName] ?? [])

  for (const key of Object.keys(obj)) {
    if (key === 'states') {
      if (allowedStates.size === 0) {
        throw new ThemeCompileError('unsupported_states', `Peça "${partName}" não aceita states`, `${path}.states`)
      }
      continue
    }
    if (!allowedProps.has(key)) {
      throw new ThemeCompileError('unknown_part_property', `Propriedade "${key}" não permitida em "${partName}"`, `${path}.${key}`)
    }
  }

  if (obj.states !== undefined) {
    const statesObj = assertSafeObject(obj.states, `${path}.states`)
    for (const [stName, rawSt] of Object.entries(statesObj)) {
      if (!allowedStates.has(stName)) {
        throw new ThemeCompileError('unsupported_state', `Estado "${stName}" não permitido em "${partName}"`, `${path}.states.${stName}`)
      }
      if (rawSt === undefined) continue
      const stObj = assertSafeObject(rawSt, `${path}.states.${stName}`)
      const isFocus = stName === 'focus'
      for (const prop of Object.keys(stObj)) {
        if (isFocus) {
          // field.states.focus aceita apenas background e color ($defs.focusState)
          if (prop !== 'background' && prop !== 'color') {
            throw new ThemeCompileError(
              'unsupported_focus_property',
              `Estado focus aceita apenas background e color (recebido "${prop}")`,
              `${path}.states.focus.${prop}`,
            )
          }
        } else if (prop !== 'background' && prop !== 'color' && prop !== 'borderColor' && prop !== 'shadow') {
          throw new ThemeCompileError(
            'unknown_state_property',
            `Propriedade "${prop}" desconhecida em estado "${stName}"`,
            `${path}.states.${stName}.${prop}`,
          )
        }
      }
    }
  }

  return obj as unknown as ThemePart
}

function mergeButtonPrimary(
  primary: ThemePart | undefined,
  button: ThemePart | undefined,
): ThemePart | undefined {
  if (!primary && !button) return undefined
  if (!button) return primary

  // button-primary herda radius, border, shadow, frame e borderColor/shadow de states,
  // mas NUNCA herda background nem color (senão perderia o destaque do acento).
  const mergedStates: Partial<Record<ThemePartState, ThemePartStateStyle>> = {}
  for (const st of ['hover', 'active', 'disabled'] as const) {
    const pSt = primary?.states?.[st]
    const bSt = button.states?.[st]
    const next: ThemePartStateStyle = {}
    if (pSt?.background !== undefined) next.background = pSt.background
    if (pSt?.color !== undefined) next.color = pSt.color
    const borderColor = pSt?.borderColor ?? bSt?.borderColor
    if (borderColor !== undefined) next.borderColor = borderColor
    const shadow = pSt?.shadow ?? bSt?.shadow
    if (shadow !== undefined) next.shadow = shadow
    if (Object.keys(next).length > 0) mergedStates[st] = next
  }

  const merged: ThemePart = {
    background: primary?.background,
    color: primary?.color,
    radius: primary?.radius ?? button.radius,
    border: primary?.border ?? button.border,
    shadow: primary?.shadow ?? button.shadow,
    frame: primary?.frame ?? button.frame,
    states: Object.keys(mergedStates).length > 0 ? mergedStates : undefined,
  }
  return merged
}

function compileParts(
  parts: Partial<Record<ThemePartName, ThemePart>> | undefined,
  tokens: Record<string, string>,
  pageBg: Rgb,
  globalBorderWidth: number | undefined,
  resolveAssetUrl: (ref: string, kind: 'image' | 'font', path: string) => string,
  vars: Record<string, string>,
  warnings: ThemeCompileWarning[],
): void {
  if (parts === undefined) return
  const partsObj = assertSafeObject(parts, 'parts')
  const validated: Partial<Record<ThemePartName, ThemePart>> = {}

  for (const [key, rawPart] of Object.entries(partsObj)) {
    if (!Object.prototype.hasOwnProperty.call(PART_ALLOWED_PROPS, key)) {
      throw new ThemeCompileError('unknown_part', `Peça desconhecida: "${key}"`, `parts.${key}`)
    }
    if (rawPart === undefined) continue
    const partName = key as ThemePartName
    validated[partName] = validatePartDefinition(partName, rawPart)
  }

  // Aplica herança button-primary <- button
  if (validated.button || validated['button-primary']) {
    validated['button-primary'] = mergeButtonPrimary(validated['button-primary'], validated.button)
  }

  const defaultBorderColor = tokens['--orin-alpha-2'] ?? 'rgba(255, 255, 255, 0.09)'
  const defaultBorderWidth = globalBorderWidth !== undefined && globalBorderWidth > 0 ? globalBorderWidth : 1

  for (const [partName, part] of Object.entries(validated) as Array<[ThemePartName, ThemePart | undefined]>) {
    if (!part) continue
    const partPath = `parts.${partName}`
    const states = PART_STATES[partName] ?? []
    const hasStateProp = (prop: keyof ThemePartStateStyle): boolean =>
      states.some((st) => part.states?.[st]?.[prop] !== undefined)

    // 1. Background
    let baseBgFill: SerializedFill | undefined
    if (part.background !== undefined) {
      baseBgFill = serializeFill(part.background, tokens, resolveAssetUrl, `${partPath}.background`)
    } else if (partName === 'button-primary' && hasStateProp('background')) {
      // Se button-primary define só estado de fundo, cai no acento do tema como base
      baseBgFill = serializeFill('token:--orin-accent', tokens, resolveAssetUrl, `${partPath}.background`)
    }

    if (baseBgFill !== undefined || hasStateProp('background')) {
      if (baseBgFill !== undefined) {
        vars[`--orin-part-${partName}-bg`] = baseBgFill.css
        if (NESTABLE_PARTS.has(partName)) {
          vars[`--orin-part-${partName}-bg-rest`] = baseBgFill.css
        }
        if (partName === 'button') {
          vars['--orin-part-button-bg-focus'] = baseBgFill.css
        }
      }

      // Resolve a cor de texto efetiva em hover para validar contraste do hover automático
      const defaultHoverTextRgb = parseCssColor(
        tokens[partName === 'button-primary' ? '--orin-accent-ink' : '--orin-text-primary'],
      ) ?? { r: 244, g: 243, b: 248 }
      const rawHoverTextColor = part.states?.hover?.color ?? part.color
      const hoverTextRgba = rawHoverTextColor !== undefined
        ? resolveColorValue(rawHoverTextColor, tokens, `${partPath}.color`).rgba
        : { ...defaultHoverTextRgb, a: 1 }
      const hoverTextRgb = hoverTextRgba.a < 1 ? blendOver(hoverTextRgba, pageBg) : hoverTextRgba

      const explicitHover = part.states?.hover?.background !== undefined
        ? serializeFill(part.states.hover.background, tokens, resolveAssetUrl, `${partPath}.states.hover.background`).css
        : undefined
      const hoverFinal = explicitHover ?? (
        baseBgFill?.solidRgba && AUTO_HOVER_PARTS.has(partName)
          ? deriveDiscreteHoverColor(baseBgFill.solidRgba, pageBg, hoverTextRgb)
          : baseBgFill?.css
      )

      for (const st of states) {
        let value: string | undefined
        if (st === 'hover') {
          value = hoverFinal
        } else if (st === 'active') {
          value = part.states?.active?.background !== undefined
            ? serializeFill(part.states.active.background, tokens, resolveAssetUrl, `${partPath}.states.active.background`).css
            : (hoverFinal ?? baseBgFill?.css)
        } else if (st === 'focus') {
          value = part.states?.focus?.background !== undefined
            ? serializeFill(part.states.focus.background, tokens, resolveAssetUrl, `${partPath}.states.focus.background`).css
            : baseBgFill?.css
        } else if (st === 'disabled') {
          value = part.states?.disabled?.background !== undefined
            ? serializeFill(part.states.disabled.background, tokens, resolveAssetUrl, `${partPath}.states.disabled.background`).css
            : baseBgFill?.css
        }
        if (value !== undefined) {
          vars[`--orin-part-${partName}-bg-${st}`] = value
        }
      }
    }

    // 2. Color
    let baseColorCss: string | undefined
    if (part.color !== undefined) {
      baseColorCss = resolveColorValue(part.color, tokens, `${partPath}.color`).css
    } else if (partName === 'button-primary' && hasStateProp('color')) {
      baseColorCss = resolveColorValue('token:--orin-accent-ink', tokens, `${partPath}.color`).css
    }

    if (baseColorCss !== undefined || hasStateProp('color')) {
      if (baseColorCss !== undefined) {
        vars[`--orin-part-${partName}-color`] = baseColorCss
        if (NESTABLE_PARTS.has(partName)) {
          vars[`--orin-part-${partName}-color-rest`] = baseColorCss
        }
        if (partName === 'button') {
          vars['--orin-part-button-color-focus'] = baseColorCss
        }
      }

      const hoverColor = part.states?.hover?.color !== undefined
        ? resolveColorValue(part.states.hover.color, tokens, `${partPath}.states.hover.color`).css
        : baseColorCss

      for (const st of states) {
        let value: string | undefined
        if (st === 'hover') {
          value = hoverColor
        } else if (st === 'active') {
          value = part.states?.active?.color !== undefined
            ? resolveColorValue(part.states.active.color, tokens, `${partPath}.states.active.color`).css
            : (hoverColor ?? baseColorCss)
        } else if (st === 'focus') {
          value = part.states?.focus?.color !== undefined
            ? resolveColorValue(part.states.focus.color, tokens, `${partPath}.states.focus.color`).css
            : baseColorCss
        } else if (st === 'disabled') {
          value = part.states?.disabled?.color !== undefined
            ? resolveColorValue(part.states.disabled.color, tokens, `${partPath}.states.disabled.color`).css
            : baseColorCss
        }
        if (value !== undefined) {
          vars[`--orin-part-${partName}-color-${st}`] = value
        }
      }
    }

    // 3. Radius
    if (part.radius !== undefined) {
      const r = clampFiniteNumber(part.radius, 0, 64, `${partPath}.radius`)
      const rCss = `${formatNumber(r, 2)}px`
      vars[`--orin-part-${partName}-radius`] = rCss
      if (partName === 'tab') {
        vars['--orin-part-tab-radius-focus'] = rCss
      }
    }

    // 4. Frame e Border
    let compiledFrame: { css: string; width: number } | undefined
    if (part.frame !== undefined) {
      compiledFrame = serializeFrame(part.frame, resolveAssetUrl, `${partPath}.frame`)
      vars[`--orin-part-${partName}-frame`] = compiledFrame.css
    }

    let baseBorderColor: string | undefined
    let baseBorderWidth: string | undefined
    let baseBorderStyle: string | undefined

    if (part.border !== undefined) {
      const borderObj = assertSafeObject(part.border, `${partPath}.border`) as ThemeBorder
      for (const key of Object.keys(borderObj)) {
        if (key !== 'color' && key !== 'width' && key !== 'style') {
          throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${partPath}.border.${key}`)
        }
      }
      const rawWidth = borderObj.width !== undefined
        ? clampFiniteNumber(borderObj.width, 0, 8, `${partPath}.border.width`)
        : undefined
      const rawStyle = borderObj.style
      if (rawStyle !== undefined && (typeof rawStyle !== 'string' || !BORDER_STYLES.has(rawStyle))) {
        throw new ThemeCompileError('invalid_border_style', `Estilo de borda inválido: "${String(rawStyle)}"`, `${partPath}.border.style`)
      }
      const rawColor = borderObj.color !== undefined
        ? resolveColorValue(borderObj.color, tokens, `${partPath}.border.color`).css
        : undefined

      const isHidden = rawWidth === 0 || rawStyle === 'none'
      if (isHidden) {
        warnings.push({
          code: 'border_hidden',
          message: `Borda 0/none em "${partName}" pode apagar estados marcados apenas pela cor da borda (selecionado, erro).`,
          path: `${partPath}.border`,
        })
        if (PROTECTED_BORDER_PARTS.has(partName)) {
          // Mantém mínimo de 1px solid transparent para preservar estados de erro/selecionado
          baseBorderWidth = '1px'
          baseBorderStyle = 'solid'
          baseBorderColor = 'transparent'
        } else {
          baseBorderWidth = `${formatNumber(rawWidth ?? 0, 2)}px`
          baseBorderStyle = rawStyle ?? 'none'
          baseBorderColor = rawColor ?? 'transparent'
        }
      } else if (rawColor !== undefined || rawWidth !== undefined || rawStyle !== undefined) {
        // Completa definição parcial para que a borda apareça
        baseBorderWidth = `${formatNumber(rawWidth ?? defaultBorderWidth, 2)}px`
        baseBorderStyle = rawStyle ?? 'solid'
        baseBorderColor = rawColor ?? defaultBorderColor
      }
    }

    // Moldura exige largura e estilo de borda; garante ambos mesmo sem border explícito ou com border 0/none
    if (compiledFrame) {
      if (!baseBorderWidth || baseBorderWidth === '0px') {
        baseBorderWidth = `${formatNumber(compiledFrame.width, 2)}px`
      }
      if (!baseBorderStyle || baseBorderStyle === 'none') {
        baseBorderStyle = 'solid'
      }
      if (!baseBorderColor) {
        baseBorderColor = 'transparent'
      }
    }

    if (baseBorderWidth !== undefined) {
      vars[`--orin-part-${partName}-border-width`] = baseBorderWidth
    }
    if (baseBorderStyle !== undefined) {
      vars[`--orin-part-${partName}-border-style`] = baseBorderStyle
    }

    if (baseBorderColor !== undefined || hasStateProp('borderColor')) {
      if (baseBorderColor !== undefined) {
        vars[`--orin-part-${partName}-border-color`] = baseBorderColor
        if (NESTABLE_PARTS.has(partName)) {
          vars[`--orin-part-${partName}-border-color-rest`] = baseBorderColor
        }
      }
      const hoverBorder = part.states?.hover?.borderColor !== undefined
        ? resolveColorValue(part.states.hover.borderColor, tokens, `${partPath}.states.hover.borderColor`).css
        : baseBorderColor

      for (const st of states) {
        // focus em field nunca emite border-color (anel de foco vem dos tokens globais)
        if (st === 'focus') continue
        let value: string | undefined
        if (st === 'hover') {
          value = hoverBorder
        } else if (st === 'active') {
          value = part.states?.active?.borderColor !== undefined
            ? resolveColorValue(part.states.active.borderColor, tokens, `${partPath}.states.active.borderColor`).css
            : (hoverBorder ?? baseBorderColor)
        } else if (st === 'disabled') {
          value = part.states?.disabled?.borderColor !== undefined
            ? resolveColorValue(part.states.disabled.borderColor, tokens, `${partPath}.states.disabled.borderColor`).css
            : baseBorderColor
        }
        if (value !== undefined) {
          vars[`--orin-part-${partName}-border-color-${st}`] = value
        }
      }
    }

    // 5. Shadow
    let baseShadowCss: string | undefined
    if (part.shadow !== undefined) {
      baseShadowCss = serializeShadows(part.shadow, tokens, warnings, `${partPath}.shadow`)
    }

    if (baseShadowCss !== undefined || hasStateProp('shadow')) {
      if (baseShadowCss !== undefined) {
        vars[`--orin-part-${partName}-shadow`] = baseShadowCss
        if (NESTABLE_PARTS.has(partName)) {
          vars[`--orin-part-${partName}-shadow-rest`] = baseShadowCss
        }
      }
      const hoverShadow = part.states?.hover?.shadow !== undefined
        ? serializeShadows(part.states.hover.shadow, tokens, warnings, `${partPath}.states.hover.shadow`)
        : baseShadowCss

      for (const st of states) {
        // focus em field nunca emite shadow (anel de foco vem dos tokens globais)
        if (st === 'focus') continue
        let value: string | undefined
        if (st === 'hover') {
          value = hoverShadow
        } else if (st === 'active') {
          value = part.states?.active?.shadow !== undefined
            ? serializeShadows(part.states.active.shadow, tokens, warnings, `${partPath}.states.active.shadow`)
            : (hoverShadow ?? baseShadowCss)
        } else if (st === 'disabled') {
          value = part.states?.disabled?.shadow !== undefined
            ? serializeShadows(part.states.disabled.shadow, tokens, warnings, `${partPath}.states.disabled.shadow`)
            : baseShadowCss
        }
        if (value !== undefined) {
          vars[`--orin-part-${partName}-shadow-${st}`] = value
        }
      }
    }
  }
}

function compileTerminal(
  terminal: ThemeTerminal | undefined,
  variant: ThemeVariantName,
  tokens: Record<string, string>,
  pageBg: Rgb,
): CompiledTerminal {
  const isDark = variant === 'dark'
  const resolveOpaque = (color: ThemeColor | undefined, fallback: Rgb, path: string): HexColor => {
    if (color === undefined) return formatHex(fallback)
    const { rgba } = resolveColorValue(color, tokens, path)
    return formatHex(rgba.a < 1 ? blendOver(rgba, pageBg) : rgba)
  }

  let validatedTerm: ThemeTerminal | undefined
  if (terminal !== undefined) {
    const obj = assertSafeObject(terminal, 'terminal')
    for (const key of Object.keys(obj)) {
      if (key !== 'background' && key !== 'foreground' && key !== 'cursor' && key !== 'ansi') {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `terminal.${key}`)
      }
    }
    validatedTerm = obj as unknown as ThemeTerminal
  }

  const defaultBg = parseCssColor(tokens[isDark ? '--orin-surface-0' : '--orin-surface-1']) ?? pageBg
  const defaultFg = parseCssColor(tokens['--orin-text-primary']) ?? (isDark ? { r: 244, g: 243, b: 248 } : { r: 20, g: 18, b: 28 })
  const defaultCursor = parseCssColor(tokens['--orin-accent']) ?? { r: 180, g: 164, b: 239 }

  const background = resolveOpaque(validatedTerm?.background, defaultBg, 'terminal.background')
  const foreground = resolveOpaque(validatedTerm?.foreground, defaultFg, 'terminal.foreground')
  const cursor = resolveOpaque(validatedTerm?.cursor, defaultCursor, 'terminal.cursor')

  let ansiList: HexColor[]
  if (validatedTerm?.ansi !== undefined) {
    if (!Array.isArray(validatedTerm.ansi) || validatedTerm.ansi.length !== 16) {
      throw new ThemeCompileError('invalid_terminal_ansi', 'terminal.ansi deve ter exatamente 16 cores', 'terminal.ansi')
    }
    ansiList = validatedTerm.ansi.map((c, i) =>
      formatHex(parseOpaqueHex(String(c), `terminal.ansi[${i}]`)),
    )
  } else {
    const termBgRgb = parseOpaqueHex(background)
    const danger = parseCssColor(tokens['--orin-danger']) ?? { r: 248, g: 113, b: 113 }
    const success = parseCssColor(tokens['--orin-success']) ?? { r: 74, g: 222, b: 128 }
    const warn = parseCssColor(tokens['--orin-warn']) ?? { r: 245, g: 201, b: 123 }
    const info = parseCssColor(tokens['--orin-info']) ?? { r: 96, g: 165, b: 250 }
    const accent = parseCssColor(tokens['--orin-accent']) ?? { r: 180, g: 164, b: 239 }
    const cyan = adjustLightnessForContrast(
      oklchToRgb({ L: isDark ? 0.78 : 0.48, C: 0.12, h: 198 }),
      termBgRgb,
      4.5,
      isDark ? 'lighter' : 'darker',
    )
    const bright = (rgb: Rgb): HexColor => {
      const lch = rgbToOklch(rgb)
      return formatHex(
        oklchToRgb({
          L: Math.min(0.96, Math.max(0.14, lch.L + (isDark ? 0.08 : -0.06))),
          C: lch.C * 1.08,
          h: lch.h,
        }),
      )
    }
    const black = isDark ? formatHex(oklchToRgb({ L: 0.24, C: 0.01, h: 270 })) : foreground
    const brightBlack = isDark
      ? formatHex(oklchToRgb({ L: 0.52, C: 0.015, h: 270 }))
      : formatHex(oklchToRgb({ L: 0.44, C: 0.015, h: 270 }))
    const white = isDark ? foreground : formatHex(oklchToRgb({ L: 0.88, C: 0.01, h: 270 }))
    const brightWhite = isDark ? '#ffffff' : formatHex(oklchToRgb({ L: 0.96, C: 0.005, h: 270 }))

    ansiList = [
      black,
      formatHex(danger),
      formatHex(success),
      formatHex(warn),
      formatHex(info),
      formatHex(accent),
      formatHex(cyan),
      white,
      brightBlack,
      bright(danger),
      bright(success),
      bright(warn),
      bright(info),
      bright(accent),
      bright(cyan),
      brightWhite,
    ]
  }

  return {
    background,
    foreground,
    cursor,
    ansi: ansiList as unknown as CompiledTerminal['ansi'],
  }
}

function compileChrome(tokens: Record<string, string>, pageBg: Rgb): CompiledChrome {
  const bgHex = formatHex(pageBg)
  const textRgb: Rgba = parseCssColor(tokens['--orin-text-primary']) ?? { r: 244, g: 243, b: 248, a: 1 }
  const opaqueText = textRgb.a < 1 ? blendOver(textRgb, pageBg) : textRgb
  const symbolRgb = contrastRatio(opaqueText, pageBg) >= 4.5
    ? opaqueText
    : adjustLightnessForContrast(opaqueText, pageBg, 4.5)
  return {
    background: bgHex,
    symbol: formatHex(symbolRgb),
  }
}

const PROTECTED_SHAPE_VAR_RE = /^--(?:orin-r-|orin-radius-|radius|orin-border-w)/

/**
 * Tokens for protected surfaces (permissions, approvals, secrets). They follow the theme, but come only from its four
 * palette seeds with the contrast always corrected: token overrides, parts and images never reach them. When the
 * palette cannot reach the minimum contrast, nothing is emitted and the surface keeps Orin's own colors.
 */
function compileProtectedBlock(
  variant: ThemeVariantName,
  rawVariant: ThemeVariant,
  vars: Record<string, string>,
  fontNames: readonly string[],
): string {
  const seeds: ThemeVariant = { palette: rawVariant.palette }
  const fixed = fixContrast(deriveTokens(variant, seeds), undefined, undefined, { variantName: variant, variant: seeds })
  if (!fixed.report.ok) return ''
  const out: Record<string, string> = { ...fixed.tokens }
  for (const [name, value] of Object.entries(vars)) {
    if (PROTECTED_SHAPE_VAR_RE.test(name) || fontNames.includes(name)) out[name] = value
  }
  const declarations = Object.keys(out).sort().map((name) => `${name}:${out[name]};`).join('')
  return `[data-custom-theme] [data-orin-protected][data-orin-protected][data-theme] {${declarations}}`
}

/**
 * A sticker stops moving. CSS cannot stop an animated image, so the same variables point at its still first frame when the person reduces
 * motion, in Orin's settings or in the system. A theme never overrides that choice.
 */
function compileStillImagesBlock(vars: Record<string, string>, stillUrls: ReadonlyMap<string, string>): string {
  const declarations: string[] = []
  for (const name of Object.keys(vars).sort()) {
    if (name.endsWith('-motion')) {
      declarations.push(`${name}:none;`)
      continue
    }
    let value = vars[name]
    for (const [animated, still] of stillUrls) value = value.split(`url("${animated}")`).join(`url("${still}")`)
    if (value !== vars[name]) declarations.push(`${name}:${value};`)
  }
  if (declarations.length === 0) return ''
  const selector = 'html[data-custom-theme][data-custom-theme][data-custom-theme]'
  const body = declarations.join('')
  return `${selector}[data-reduce-motion="true"] {${body}}\n@media (prefers-reduced-motion: reduce) { ${selector} {${body}} }`
}

export function compileTheme(
  theme: ThemeDocument,
  variant: ThemeVariantName,
  scope: ThemeScope,
  options: CompileThemeOptions,
): CompiledTheme {
  if (!VALID_VARIANTS.has(variant)) {
    throw new ThemeCompileError('invalid_variant', `Variante inválida: "${String(variant)}"`, 'variant')
  }
  if (!VALID_SCOPES.has(scope)) {
    throw new ThemeCompileError('invalid_scope', `Escopo inválido: "${String(scope)}"`, 'scope')
  }

  const optsObj = assertSafeObject(options, 'options')
  if (typeof optsObj.id !== 'string' || !THEME_ID_RE.test(optsObj.id)) {
    throw new ThemeCompileError('invalid_theme_id', `ID de tema inválido: "${String(optsObj.id)}"`, 'options.id')
  }
  if (typeof optsObj.assetUrl !== 'function') {
    throw new ThemeCompileError('invalid_options', 'options.assetUrl deve ser função', 'options.assetUrl')
  }
  if (typeof optsObj.fixContrast !== 'boolean') {
    throw new ThemeCompileError('invalid_options', 'options.fixContrast deve ser booleano', 'options.fixContrast')
  }

  const themeObj = assertSafeObject(theme, 'theme')
  if (themeObj.schemaVersion !== 1) {
    throw new ThemeCompileError('invalid_schema_version', 'schemaVersion deve ser 1', 'theme.schemaVersion')
  }
  for (const key of Object.keys(themeObj)) {
    if (!ALLOWED_TOP_KEYS.has(key)) {
      throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `theme.${key}`)
    }
  }

  const variantsObj = assertSafeObject(themeObj.variants, 'theme.variants')
  const rawVariant = Object.prototype.hasOwnProperty.call(variantsObj, variant)
    ? (variantsObj[variant] as ThemeVariant | undefined)
    : undefined
  if (!rawVariant) {
    throw new ThemeCompileError('missing_variant', `Variante "${variant}" não existe no tema`, `theme.variants.${variant}`)
  }

  const stillUrls = new Map<string, string>()
  const resolveAssetUrl = createAssetUrlResolver(options.assets, options.assetUrl, stillUrls)
  const warnings: ThemeCompileWarning[] = []

  // 1. Deriva tokens da variante
  let tokens = deriveTokens(variant, rawVariant)

  // Valida parts antes do contraste para que entradas hostis lancem ThemeCompileError
  let partsToCompile = theme.parts
  if (partsToCompile !== undefined) {
    assertNoForbiddenKeys(partsToCompile, 'parts')
    const checkedParts = assertSafeObject(partsToCompile, 'parts')
    for (const [k, rawPart] of Object.entries(checkedParts)) {
      if (!Object.prototype.hasOwnProperty.call(PART_ALLOWED_PROPS, k)) {
        throw new ThemeCompileError('unknown_part', `Peça desconhecida: "${k}"`, `parts.${k}`)
      }
      if (rawPart !== undefined) {
        validatePartDefinition(k as ThemePartName, rawPart)
      }
    }
  }

  // 2. Contraste e correção opcional
  if (options.fixContrast) {
    const fixed = fixContrast(tokens, partsToCompile, options.assets, {
      variantName: variant,
      variant: rawVariant,
    })
    tokens = fixed.tokens
    partsToCompile = fixed.parts
    for (const fix of fixed.fixes) {
      warnings.push({
        code: 'contrast_fixed',
        message: `Contraste ajustado em ${fix.target} (${fix.ratioBefore}:1 -> ${fix.ratioAfter}:1).`,
        path: fix.target,
      })
    }
    for (const issue of fixed.report.issues) {
      if (issue.status === 'skipped') {
        warnings.push({
          code: 'contrast_texture_skipped',
          message: issue.reason ?? 'Textura ignorada na verificação de contraste.',
          path: issue.id,
        })
      } else if (issue.status === 'fail') {
        warnings.push({
          code: 'contrast_low',
          message: `Contraste insuficiente em ${issue.id} (${issue.ratio}:1 < ${issue.minimum}:1).`,
          path: issue.id,
        })
      }
    }
  } else {
    const report = checkContrast(tokens, partsToCompile, options.assets)
    for (const issue of report.issues) {
      if (issue.status === 'skipped') {
        warnings.push({
          code: 'contrast_texture_skipped',
          message: issue.reason ?? 'Textura ignorada na verificação de contraste.',
          path: issue.id,
        })
      } else if (issue.status === 'fail') {
        warnings.push({
          code: 'contrast_low',
          message: `Contraste insuficiente em ${issue.id} (${issue.ratio}:1 < ${issue.minimum}:1).`,
          path: issue.id,
        })
      }
    }
  }

  const pageBg = parseCssColor(tokens['--orin-page-bg']) ?? { r: 16, g: 16, b: 20 }

  // 3. Monta o mapa único de variáveis CSS
  const vars: Record<string, string> = { ...tokens }
  const fontFaces: string[] = []
  const protectedFontVars: string[] = []

  // Mascote na variante clara: substitui os tons pastéis fixos por acento mantendo luminosidade pastel
  if (variant === 'light') {
    const finalAccentRgba = parseCssColor(tokens['--orin-accent']) ?? { r: 109, g: 40, b: 217, a: 1 }
    const accentLch = rgbToOklch(finalAccentRgba.a < 1 ? blendOver(finalAccentRgba, pageBg) : finalAccentRgba)
    const isAchromatic = accentLch.C < 0.015
    const mascotSoft = oklchToRgb({
      L: isAchromatic ? 0.96 : 0.92,
      C: isAchromatic ? 0 : Math.min(0.055, accentLch.C * 0.35),
      h: accentLch.h,
    })
    const mascotMid = oklchToRgb({
      L: isAchromatic ? 0.87 : 0.75,
      C: isAchromatic ? 0 : Math.min(0.115, accentLch.C * 0.72),
      h: accentLch.h,
    })
    const mascotStrong = oklchToRgb({
      L: isAchromatic ? 0.71 : 0.61,
      C: isAchromatic ? 0 : Math.min(0.155, accentLch.C * 0.92),
      h: accentLch.h,
    })
    vars['--orin-mascot-accent-soft'] = formatHex(mascotSoft)
    vars['--orin-mascot-accent'] = formatHex(mascotMid)
    vars['--orin-mascot-accent-strong'] = formatHex(mascotStrong)
  }

  // Tipografia
  if (theme.typography !== undefined) {
    const typo = assertSafeObject(theme.typography, 'typography')
    for (const key of Object.keys(typo)) {
      if (key !== 'ui' && key !== 'code') {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `typography.${key}`)
      }
    }
    if (typo.ui !== undefined) {
      const uiFont = typo.ui as ThemeFont
      vars['--orin-font-sans'] = compileFont('ui', uiFont, resolveAssetUrl, fontFaces)
      if (options.trustedFonts || uiFont.faces === undefined) protectedFontVars.push('--orin-font-sans')
    }
    if (typo.code !== undefined) {
      const codeFont = typo.code as ThemeFont
      const codeStack = compileFont('code', codeFont, resolveAssetUrl, fontFaces)
      if (options.trustedFonts || codeFont.faces === undefined) protectedFontVars.push('--orin-font-mono', '--mono')
      vars['--orin-font-mono'] = codeStack
      vars['--mono'] = codeStack
    }
  }

  // Forma (raios, borda global, vidro) + balões
  compileShape(theme.shape, variant, vars, warnings)
  const compiledBubbles = compileBubbles(theme.shape?.bubble)

  // Layout (ponto de extensão 3A — valida nesta onda)
  const compiledLayout = compileLayout(theme.layout)
  Object.assign(vars, compiledLayout.vars)

  // Peças
  const globalBorderWidth = theme.shape?.borderWidth !== undefined
    ? clampFiniteNumber(theme.shape.borderWidth, 0, 4, 'shape.borderWidth')
    : undefined
  compileParts(partsToCompile, tokens, pageBg, globalBorderWidth, resolveAssetUrl, vars, warnings)

  // Imagens (ponto de extensão 3D)
  const keyframes: string[] = []
  const imageVars = compileImages(theme.images, {
    keyframes,
    assets: options.assets,
    resolveAssetUrl,
    resolveColor: (color, path) => resolveColorValue(color, tokens, path).css,
    backdrop: pageBg,
  })
  Object.assign(vars, imageVars)

  // 4. Serializa CSS determinístico (chaves ordenadas)
  const sortedNames = Object.keys(vars).sort()
  const declarations = sortedNames.map((name) => `  ${name}: ${vars[name]};`).join('\n')
  const htmlBlock = `html[data-custom-theme][data-custom-theme][data-custom-theme] {\n${declarations}\n}`
  const protectedBlock = compileProtectedBlock(variant, rawVariant, vars, protectedFontVars)
  const stillBlock = compileStillImagesBlock(vars, stillUrls)
  const css = `${[...fontFaces, protectedBlock, htmlBlock, ...keyframes, stillBlock].filter(Boolean).join('\n\n')}\n`

  const byteLength = new TextEncoder().encode(css).byteLength
  if (byteLength > MAX_CSS_BYTES) {
    throw new ThemeCompileError(
      'css_too_large',
      `CSS compilado excede 64 KB (${byteLength} bytes)`,
      'css',
    )
  }

  // 5. Atributos no <html> (sem data-theme-states)
  const attributes: Record<string, string> = {
    'data-custom-theme': options.id,
    'data-theme-scope': scope,
    ...compiledBubbles.attributes,
    ...compiledLayout.attributes,
  }

  // 6. Chrome da janela e terminal
  const chrome = compileChrome(tokens, pageBg)
  const terminal = compileTerminal(theme.terminal, variant, tokens, pageBg)

  return {
    css,
    attributes,
    warnings,
    colorScheme: variant,
    chrome,
    terminal,
  }
}
