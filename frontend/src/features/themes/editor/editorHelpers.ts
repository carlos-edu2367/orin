import tokensContract from '../contract/tokens.json'
import {
  THEME_PART_NAMES,
  THEME_PARTS_CONTRACT,
  type ThemePartProperty,
} from '../contract/parts'
import {
  formatHex,
  parseCssColor,
} from '../engine/color'
import type {
  ThemeAssets,
  ThemeBubbleShape,
  ThemeColor,
  ThemeDocument,
  ThemeFontStack,
  ThemeGradient,
  ThemePalette,
  ThemePart,
  ThemePartName,
  ThemePartState,
  ThemeShadow,
  ThemeVariantName,
} from '../engine/types'

export const ALL_COLOR_TOKENS: readonly string[] = tokensContract.color
export const VALID_COLOR_TOKEN_SET: ReadonlySet<string> = new Set(ALL_COLOR_TOKENS)
export const ALL_PART_NAMES: readonly ThemePartName[] = THEME_PART_NAMES
export const MAX_SHADOW_OUTWARD_REACH = 24

export const THEME_FONT_STACKS: readonly ThemeFontStack[] = [
  'orin',
  'system',
  'rounded',
  'serif',
  'mono',
  'pixel',
  'handwritten',
] as const

export const THEME_BUBBLE_SHAPES: readonly ThemeBubbleShape[] = [
  'rounded',
  'square',
  'cut',
  'manga',
  'pixel',
] as const

export const PART_ALLOWED_STATES: Readonly<Record<ThemePartName, readonly ThemePartState[]>> = {
  app: [],
  sidebar: [],
  header: [],
  composer: [],
  button: ['hover', 'active', 'disabled'],
  'button-primary': ['hover', 'active', 'disabled'],
  'icon-button': ['hover', 'active', 'disabled'],
  tab: ['hover'],
  chip: ['hover'],
  badge: [],
  card: ['hover'],
  field: ['hover', 'focus', 'disabled'],
  modal: [],
  popover: [],
  'bubble-user': ['hover'],
  'bubble-assistant': ['hover'],
  'code-block': [],
  'tool-card': ['hover'],
}

export function getPartAllowedProps(partName: ThemePartName): readonly ThemePartProperty[] {
  return THEME_PARTS_CONTRACT.parts[partName]?.properties ?? ['background', 'color']
}

export type TokenGroupId =
  | 'surfaces'
  | 'text'
  | 'accent'
  | 'borders'
  | 'status'
  | 'diff'
  | 'projects'
  | 'overlays'

export interface TokenGroupDef {
  readonly id: TokenGroupId
  readonly tokens: readonly string[]
}

const CURATED_GROUP_MATCHERS: ReadonlyArray<{ id: TokenGroupId; match: (token: string) => boolean }> = [
  {
    id: 'surfaces',
    match: (t) =>
      t === '--orin-page-bg' ||
      t.startsWith('--orin-bg-') ||
      t.startsWith('--orin-surface') ||
      t === '--orin-ui-card-bg' ||
      t === '--orin-ui-control-bg' ||
      t === '--orin-ui-field-bg' ||
      t.startsWith('--orin-light-surface'),
  },
  {
    id: 'text',
    match: (t) =>
      t.startsWith('--orin-text-') ||
      t === '--orin-ink' ||
      t === '--orin-ui-ink' ||
      t === '--orin-ui-muted' ||
      t === '--orin-mono-readable' ||
      t === '--orin-pure-white' ||
      t.startsWith('--orin-light-ink') ||
      t === '--orin-light-muted',
  },
  {
    id: 'accent',
    match: (t) =>
      t.startsWith('--orin-accent') ||
      t.startsWith('--orin-tint-') ||
      t.startsWith('--orin-light-accent') ||
      t === '--orin-ui-accent-ink' ||
      t === '--orin-ui-friend-accent' ||
      t === '--orin-violet-bright' ||
      t === '--orin-orb-core',
  },
  {
    id: 'borders',
    match: (t) =>
      t.startsWith('--orin-border-') ||
      t.startsWith('--orin-light-border-') ||
      t === '--orin-ui-slider-border',
  },
  {
    id: 'status',
    match: (t) =>
      t.startsWith('--orin-danger') ||
      t.startsWith('--orin-warn') ||
      t.startsWith('--orin-success') ||
      t.startsWith('--orin-info') ||
      t.startsWith('--orin-status-') ||
      t.startsWith('--orin-light-danger') ||
      t.startsWith('--orin-light-ok') ||
      t.startsWith('--orin-light-warn') ||
      t === '--orin-ui-danger-ink',
  },
  {
    id: 'diff',
    match: (t) => t.startsWith('--orin-diff-'),
  },
  {
    id: 'projects',
    match: (t) => t.startsWith('--orin-project-'),
  },
]

export const TOKEN_GROUPS: readonly TokenGroupDef[] = (() => {
  const buckets: Record<TokenGroupId, string[]> = {
    surfaces: [],
    text: [],
    accent: [],
    borders: [],
    status: [],
    diff: [],
    projects: [],
    overlays: [],
  }
  for (const token of ALL_COLOR_TOKENS) {
    const matched = CURATED_GROUP_MATCHERS.find((entry) => entry.match(token))
    buckets[matched ? matched.id : 'overlays'].push(token)
  }
  return (
    ['surfaces', 'text', 'accent', 'borders', 'status', 'diff', 'projects', 'overlays'] as const
  ).map((id) => ({ id, tokens: buckets[id] }))
})()

export const COMMON_TOKEN_REFS: readonly string[] = [
  '--orin-page-bg',
  '--orin-surface-1',
  '--orin-surface-2',
  '--orin-surface-3',
  '--orin-text-primary',
  '--orin-text-secondary',
  '--orin-text-muted',
  '--orin-accent',
  '--orin-accent-ink',
  '--orin-accent-bg',
  '--orin-accent-border',
  '--orin-border-subtle',
  '--orin-border-focus',
  '--orin-danger',
  '--orin-success',
  '--orin-warn',
] as const

export const DEFAULT_ANSI_DARK: readonly string[] = [
  '#181825',
  '#f38ba8',
  '#a6e3a1',
  '#f9e2af',
  '#89b4fa',
  '#cba6f7',
  '#94e2d5',
  '#cdd6f4',
  '#45475a',
  '#f38ba8',
  '#a6e3a1',
  '#f9e2af',
  '#89b4fa',
  '#cba6f7',
  '#94e2d5',
  '#ffffff',
] as const

export const DEFAULT_ANSI_LIGHT: readonly string[] = [
  '#24273a',
  '#d20f39',
  '#40a02b',
  '#df8e1d',
  '#1e66f5',
  '#8839ef',
  '#179299',
  '#4c4f69',
  '#6c6f85',
  '#d20f39',
  '#40a02b',
  '#df8e1d',
  '#1e66f5',
  '#8839ef',
  '#179299',
  '#11111b',
] as const

export function createDefaultVariantPalette(
  target: ThemeVariantName,
  source?: ThemePalette,
): ThemePalette {
  if (target === 'light') {
    return {
      background: '#f5f4f0',
      surface: '#ffffff',
      text: '#1b1a24',
      accent: source?.accent ?? '#6d28d9',
    }
  }
  return {
    background: '#111119',
    surface: '#1d1c29',
    text: '#f4f3fa',
    accent: source?.accent ?? '#a78bfa',
  }
}

export function resolveColorToPickerHex(
  raw: ThemeColor | undefined,
  derivedTokens: Record<string, string>,
  fallback = '#8b5cf6',
): string {
  if (!raw) return fallback
  const value = raw.startsWith('token:') ? derivedTokens[raw.slice('token:'.length)] : raw
  if (!value) return fallback
  const parsed = parseCssColor(value)
  if (!parsed) return fallback
  return formatHex({ r: parsed.r, g: parsed.g, b: parsed.b })
}

export function normalizeHexInput(raw: string): string | null {
  const trimmed = raw.trim()
  if (/^#[0-9a-fA-F]{3}$/.test(trimmed)) {
    const [, r, g, b] = trimmed
    return `#${r}${r}${g}${g}${b}${b}`.toLowerCase()
  }
  if (/^#[0-9a-fA-F]{6}$/.test(trimmed) || /^#[0-9a-fA-F]{8}$/.test(trimmed)) {
    return trimmed.toLowerCase()
  }
  return null
}

export function normalizeOpaqueHexInput(raw: string): string | null {
  const trimmed = raw.trim()
  if (/^#[0-9a-fA-F]{3}$/.test(trimmed)) {
    const [, r, g, b] = trimmed
    return `#${r}${r}${g}${g}${b}${b}`.toLowerCase()
  }
  if (/^#[0-9a-fA-F]{6}$/.test(trimmed)) {
    return trimmed.toLowerCase()
  }
  return null
}

export function listImageAssets(assets: ThemeAssets): Array<{ sha256: string; name: string }> {
  return Object.entries(assets)
    .filter(([, info]) => info.kind === 'image')
    .map(([sha256, info]) => ({ sha256, name: info.name }))
}

export function countFontFaces(doc: ThemeDocument): number {
  const uiCount = doc.typography?.ui?.faces?.length ?? 0
  const codeCount = doc.typography?.code?.faces?.length ?? 0
  return uiCount + codeCount
}

export function pruneEmptyPart(part: ThemePart): ThemePart | undefined {
  const next: ThemePart = {}
  if (part.background !== undefined) next.background = part.background
  if (part.color !== undefined) next.color = part.color
  if (part.radius !== undefined) next.radius = part.radius
  if (part.border && (part.border.style !== undefined || part.border.width !== undefined || part.border.color !== undefined)) {
    next.border = part.border
  }
  if (part.shadow && part.shadow.length > 0) next.shadow = part.shadow
  if (part.frame) next.frame = part.frame
  if (part.states) {
    const cleanedStates: NonNullable<ThemePart['states']> = {}
    for (const [k, st] of Object.entries(part.states)) {
      if (!st) continue
      if (
        st.background !== undefined ||
        st.color !== undefined ||
        st.borderColor !== undefined ||
        (st.shadow && st.shadow.length > 0)
      ) {
        cleanedStates[k as ThemePartState] = st
      }
    }
    if (Object.keys(cleanedStates).length > 0) {
      next.states = cleanedStates
    }
  }
  return Object.keys(next).length > 0 ? next : undefined
}

type GradientStop = ThemeGradient['stops'][number]

export function sortGradientStops(stops: readonly GradientStop[]): GradientStop[] {
  return stops
    .map((s) => ({
      ...s,
      at: Math.max(0, Math.min(100, Number.isFinite(s.at) ? s.at : 0)),
    }))
    .sort((a, b) => a.at - b.at)
}

export function nextGradientStopPosition(stops: readonly GradientStop[]): number {
  const ordered = sortGradientStops(stops)
  if (ordered.length === 0) return 50
  if (ordered.length === 1) return Math.min(100, Math.max(ordered[0].at, 100))

  // Pick the midpoint of the largest gap between consecutive stops so the new stop is always well-placed.
  let bestGap = -1
  let bestPos = ordered[ordered.length - 1].at
  for (let i = 1; i < ordered.length; i += 1) {
    const gap = ordered[i].at - ordered[i - 1].at
    if (gap > bestGap) {
      bestGap = gap
      bestPos = Math.round((ordered[i - 1].at + ordered[i].at) / 2)
    }
  }
  return Math.max(0, Math.min(100, bestPos))
}

export function clampShadow(
  shadow: ThemeShadow,
  changedField?: 'x' | 'y' | 'blur' | 'spread' | 'inset',
): ThemeShadow {
  let x = Math.max(-24, Math.min(24, Number.isFinite(shadow.x) ? shadow.x : 0))
  let y = Math.max(-24, Math.min(24, Number.isFinite(shadow.y) ? shadow.y : 0))
  let blur = Math.max(0, Math.min(24, Number.isFinite(shadow.blur) ? shadow.blur : 0))
  let spread = Math.max(-24, Math.min(24, Number.isFinite(shadow.spread ?? 0) ? (shadow.spread ?? 0) : 0))
  const inset = Boolean(shadow.inset)

  if (!inset) {
    const offset = Math.max(Math.abs(x), Math.abs(y))
    if (offset + blur + spread > MAX_SHADOW_OUTWARD_REACH) {
      if (changedField === 'blur') {
        blur = Math.max(0, Math.min(24, MAX_SHADOW_OUTWARD_REACH - offset - spread))
      } else if (changedField === 'spread') {
        spread = Math.max(-24, Math.min(24, MAX_SHADOW_OUTWARD_REACH - offset - blur))
      } else if (changedField === 'x') {
        const maxAbsX = Math.max(0, MAX_SHADOW_OUTWARD_REACH - blur - spread)
        x = Math.max(-maxAbsX, Math.min(maxAbsX, x))
      } else if (changedField === 'y') {
        const maxAbsY = Math.max(0, MAX_SHADOW_OUTWARD_REACH - blur - spread)
        y = Math.max(-maxAbsY, Math.min(maxAbsY, y))
      }
    }

    // Final invariant guarantee: max(|x|, |y|) + blur + spread <= 24
    let excess = Math.max(Math.abs(x), Math.abs(y)) + blur + spread - MAX_SHADOW_OUTWARD_REACH
    if (excess > 0 && spread > 0) {
      const cut = Math.min(spread, excess)
      spread -= cut
      excess -= cut
    }
    if (excess > 0 && blur > 0) {
      const cut = Math.min(blur, excess)
      blur -= cut
      excess -= cut
    }
    if (excess > 0) {
      const maxOffset = Math.max(0, MAX_SHADOW_OUTWARD_REACH - blur - spread)
      x = Math.max(-maxOffset, Math.min(maxOffset, x))
      y = Math.max(-maxOffset, Math.min(maxOffset, y))
    }
  }

  return {
    ...shadow,
    x,
    y,
    blur,
    spread,
    ...(inset ? { inset: true } : { inset: false }),
  }
}
