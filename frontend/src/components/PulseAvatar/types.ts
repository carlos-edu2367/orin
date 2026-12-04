export type PulseAvatarFamily = 'orb' | 'mascot'

export const PULSE_ORB_PRESETS = ['aura', 'prism', 'solar', 'nebula', 'monolith'] as const
export type OrbPreset = (typeof PULSE_ORB_PRESETS)[number]

export const PULSE_MASCOT_PRESETS = [
  'orin_glass',
  'orin_soft_3d',
  'spark_spirit',
  'pixel_companion',
] as const
export type MascotPreset = (typeof PULSE_MASCOT_PRESETS)[number]

export type PulseAvatarPreset = OrbPreset | MascotPreset

export const PULSE_AVATAR_SHAPES = [
  'cloud',
  'round',
  'triangle',
  'pill',
  'frog',
  'heart',
  'clover',
  'bunny',
  'scallop',
  'pebble',
  'diamond',
  'orin',
] as const
export type PulseAvatarShape = (typeof PULSE_AVATAR_SHAPES)[number]

export const PULSE_AVATAR_EYE_STYLES = [
  'classic',
  'wide',
  'happy',
  'calm',
  'sparkle',
] as const
export type PulseAvatarEyeStyle = (typeof PULSE_AVATAR_EYE_STYLES)[number]

export const PULSE_AVATAR_EYEWEAR = [
  'none',
  'round',
  'shades',
  'monocle',
  'tinted',
] as const
export type PulseAvatarEyewear = (typeof PULSE_AVATAR_EYEWEAR)[number]

export const PULSE_AVATAR_ACCESSORIES = [
  'none',
  'bowtie',
  'headphones',
  'beret',
  'sprout',
  'halo',
] as const
export type PulseAvatarAccessory = (typeof PULSE_AVATAR_ACCESSORIES)[number]

export const PULSE_AVATAR_COLORS = [
  'pearl',
  'blush',
  'lilac',
  'lavender',
  'sky',
  'cyan',
  'mint',
  'matcha',
  'butter',
  'peach',
] as const
export type PulseAvatarColorId = (typeof PULSE_AVATAR_COLORS)[number]

export type PulseAvatarConfig = {
  shape?: PulseAvatarShape
  eyes?: PulseAvatarEyeStyle
  eyewear?: PulseAvatarEyewear
  accessory?: PulseAvatarAccessory
  color?: PulseAvatarColorId
  accent?: string
}

export const PULSE_SEMANTIC_STATES = [
  'idle',
  'observing',
  'reflecting',
  'orchestrating',
  'listening',
  'speaking',
  'needs_approval',
  'celebrating',
  'paused',
] as const
export type PulseSemanticState = (typeof PULSE_SEMANTIC_STATES)[number]

export type PulseAvatarProps = {
  family?: PulseAvatarFamily
  preset?: PulseAvatarPreset
  config?: Record<string, unknown> | PulseAvatarConfig | null
  state?: PulseSemanticState
  size?: number
  audioLevel?: number
  accentColor?: string
  layoutId?: string
  interactive?: boolean
  className?: string
  ariaLabel?: string
  reducedMotion?: boolean
  decorative?: boolean
  name?: string
  testId?: string
}

const ORB_PRESET_SET: ReadonlySet<string> = new Set<string>(PULSE_ORB_PRESETS)
const MASCOT_PRESET_SET: ReadonlySet<string> = new Set<string>(PULSE_MASCOT_PRESETS)
const SEMANTIC_STATE_SET: ReadonlySet<string> = new Set<string>(PULSE_SEMANTIC_STATES)
const SHAPE_SET: ReadonlySet<string> = new Set<string>(PULSE_AVATAR_SHAPES)
const EYE_STYLE_SET: ReadonlySet<string> = new Set<string>(PULSE_AVATAR_EYE_STYLES)
const EYEWEAR_SET: ReadonlySet<string> = new Set<string>(PULSE_AVATAR_EYEWEAR)
const ACCESSORY_SET: ReadonlySet<string> = new Set<string>(PULSE_AVATAR_ACCESSORIES)
const COLOR_SET: ReadonlySet<string> = new Set<string>(PULSE_AVATAR_COLORS)

const LEGACY_ORB_THEME_MAP: Readonly<Record<string, OrbPreset>> = {
  aurora: 'aura',
  ocean: 'prism',
  sunset: 'solar',
  mint: 'nebula',
  mono: 'monolith',
}

export const DEFAULT_PULSE_AVATAR_SIZE = 40
export const DEFAULT_ORB_PRESET: OrbPreset = 'aura'
export const DEFAULT_MASCOT_PRESET: MascotPreset = 'orin_glass'

export function isOrbPreset(preset: unknown): preset is OrbPreset {
  return typeof preset === 'string' && ORB_PRESET_SET.has(preset)
}

export function isMascotPreset(preset: unknown): preset is MascotPreset {
  return typeof preset === 'string' && MASCOT_PRESET_SET.has(preset)
}

export function isPulseSemanticState(state: unknown): state is PulseSemanticState {
  return typeof state === 'string' && SEMANTIC_STATE_SET.has(state)
}

export function isPulseAvatarShape(value: unknown): value is PulseAvatarShape {
  return typeof value === 'string' && SHAPE_SET.has(value)
}

export function isPulseAvatarEyeStyle(value: unknown): value is PulseAvatarEyeStyle {
  return typeof value === 'string' && EYE_STYLE_SET.has(value)
}

export function isPulseAvatarEyewear(value: unknown): value is PulseAvatarEyewear {
  return typeof value === 'string' && EYEWEAR_SET.has(value)
}

export function isPulseAvatarAccessory(value: unknown): value is PulseAvatarAccessory {
  return typeof value === 'string' && ACCESSORY_SET.has(value)
}

export function isPulseAvatarColorId(value: unknown): value is PulseAvatarColorId {
  return typeof value === 'string' && COLOR_SET.has(value)
}

export function parsePulseAvatarConfig(
  raw?: Record<string, unknown> | PulseAvatarConfig | null,
): PulseAvatarConfig {
  if (!raw || typeof raw !== 'object') return {}
  const record = raw as Record<string, unknown>
  const parsed: PulseAvatarConfig = {}
  if (isPulseAvatarShape(record.shape)) parsed.shape = record.shape
  if (isPulseAvatarEyeStyle(record.eyes)) parsed.eyes = record.eyes
  if (isPulseAvatarEyewear(record.eyewear)) parsed.eyewear = record.eyewear
  if (isPulseAvatarAccessory(record.accessory)) parsed.accessory = record.accessory
  if (isPulseAvatarColorId(record.color)) parsed.color = record.color
  if (typeof record.accent === 'string' && record.accent.trim()) {
    parsed.accent = record.accent.trim()
  }
  return parsed
}

export function clampAudioLevel(audioLevel?: number): number {
  if (typeof audioLevel !== 'number' || !Number.isFinite(audioLevel)) {
    return 0
  }
  if (audioLevel <= 0) return 0
  if (audioLevel >= 1) return 1
  return audioLevel
}

export function normalizeAvatarSize(size?: number): number {
  if (typeof size !== 'number' || !Number.isFinite(size) || size <= 0) {
    return DEFAULT_PULSE_AVATAR_SIZE
  }
  return size
}

export function normalizePulseSemanticState(state?: unknown): PulseSemanticState {
  if (isPulseSemanticState(state)) {
    return state
  }
  if (typeof state === 'string' && state.trim().toLowerCase() === 'sleeping') {
    return 'paused'
  }
  return 'idle'
}

export function resolvePulseAvatarIdentity(
  family?: unknown,
  preset?: unknown,
): { family: 'orb'; preset: OrbPreset } | { family: 'mascot'; preset: MascotPreset } {
  if (family === 'mascot') {
    return {
      family: 'mascot',
      preset: isMascotPreset(preset) ? preset : DEFAULT_MASCOT_PRESET,
    }
  }
  if (family === 'orb') {
    return {
      family: 'orb',
      preset: isOrbPreset(preset) ? preset : DEFAULT_ORB_PRESET,
    }
  }
  if (isMascotPreset(preset)) {
    return { family: 'mascot', preset }
  }
  if (isOrbPreset(preset)) {
    return { family: 'orb', preset }
  }
  return { family: 'orb', preset: DEFAULT_ORB_PRESET }
}

export function resolveMascotFromLegacyOrbTheme(
  orbTheme?: string | null,
): { family: 'orb'; preset: OrbPreset } {
  if (typeof orbTheme !== 'string') {
    return { family: 'orb', preset: DEFAULT_ORB_PRESET }
  }
  const normalized = orbTheme.trim().toLowerCase()
  const mapped = LEGACY_ORB_THEME_MAP[normalized]
  if (mapped) {
    return { family: 'orb', preset: mapped }
  }
  if (isOrbPreset(normalized)) {
    return { family: 'orb', preset: normalized }
  }
  return { family: 'orb', preset: DEFAULT_ORB_PRESET }
}
