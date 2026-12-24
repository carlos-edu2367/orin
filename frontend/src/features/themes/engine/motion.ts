/**
 * Movimento dos adesivos do tema: transforma o campo `motion` em um `@keyframes` com nome fixo por posição.
 *
 * O tema só escolhe números e nomes de listas fechadas; nenhum texto dele chega ao CSS. Só entram `translate`, `rotate`,
 * `scale` e `opacity`, que o navegador anima na placa de vídeo, sem refazer o layout da página.
 */
import { assertSafeObject, clampFiniteNumber, formatNumber, ThemeCompileError } from './errors'
import type {
  ThemeAssetInfo,
  ThemeMotionEasing,
  ThemeMotionPreset,
  ThemeMotionStep,
  ThemeStickerSlot,
} from './types'

export const MOTION_PRESETS = ['float', 'sway', 'bounce', 'spin', 'pulse', 'wiggle'] as const satisfies readonly ThemeMotionPreset[]
export const MOTION_EASINGS = ['linear', 'ease', 'ease-in', 'ease-out', 'ease-in-out'] as const satisfies readonly ThemeMotionEasing[]
export const MOTION_MIN_STEPS = 2
export const MOTION_MAX_STEPS = 24
export const MOTION_DURATION = { min: 1, max: 60 } as const
export const MOTION_INTENSITY = { min: 0.25, max: 2 } as const

/** Faixa de cada medida de um quadro-chave. */
export const MOTION_STEP_RANGES = {
  x: [-100, 100],
  y: [-100, 100],
  rotate: [-720, 720],
  scale: [0.1, 3],
  scaleX: [0.1, 3],
  scaleY: [0.1, 3],
  opacity: [0, 1],
} as const satisfies Record<string, readonly [number, number]>

interface PresetDefinition {
  readonly duration: number
  readonly easing: ThemeMotionEasing
  readonly origin: { readonly x: number; readonly y: number }
  readonly steps: (k: number) => ThemeMotionStep[]
}

const round = (value: number) => Number(value.toFixed(3))

export const MOTION_PRESET_DEFINITIONS: Readonly<Record<ThemeMotionPreset, PresetDefinition>> = {
  // Paira: sobe devagar, com uma inclinação leve fora de compasso para não parecer mecânico.
  float: {
    duration: 6,
    easing: 'ease-in-out',
    origin: { x: 50, y: 50 },
    steps: (k) => [
      { at: 0, y: 0, rotate: round(-1.5 * k) },
      { at: 30, y: round(-5 * k), rotate: round(0.5 * k) },
      { at: 55, y: round(-7 * k), rotate: round(2 * k) },
      { at: 80, y: round(-2 * k), rotate: round(0.5 * k) },
      { at: 100, y: 0, rotate: round(-1.5 * k) },
    ],
  },
  // Balança preso pela base, como um personagem gingando.
  sway: {
    duration: 4,
    easing: 'ease-in-out',
    origin: { x: 50, y: 100 },
    steps: (k) => [
      { at: 0, rotate: round(-4 * k) },
      { at: 50, rotate: round(4 * k) },
      { at: 100, rotate: round(-4 * k) },
    ],
  },
  // Pula: agacha, estica na subida, achata na queda e assenta.
  bounce: {
    duration: 2.4,
    easing: 'ease-in-out',
    origin: { x: 50, y: 100 },
    steps: (k) => [
      { at: 0, y: 0 },
      { at: 15, y: 0, scaleX: round(1 + 0.05 * k), scaleY: round(1 - 0.07 * k), easing: 'ease-out' },
      { at: 40, y: round(-14 * k), scaleX: round(1 - 0.03 * k), scaleY: round(1 + 0.05 * k), easing: 'ease-in' },
      { at: 65, y: 0, scaleX: round(1 + 0.06 * k), scaleY: round(1 - 0.08 * k), easing: 'ease-out' },
      { at: 80, y: round(-2 * k), scaleX: 1, scaleY: round(1 + 0.02 * k) },
      { at: 100, y: 0 },
    ],
  },
  // A volta é sempre inteira; a intensidade não muda nada aqui.
  spin: {
    duration: 12,
    easing: 'linear',
    origin: { x: 50, y: 50 },
    steps: () => [
      { at: 0, rotate: 0 },
      { at: 100, rotate: 360 },
    ],
  },
  pulse: {
    duration: 3,
    easing: 'ease-in-out',
    origin: { x: 50, y: 50 },
    steps: (k) => [
      { at: 0, scale: 1 },
      { at: 50, scale: round(1 + 0.07 * k) },
      { at: 100, scale: 1 },
    ],
  },
  // Uma sacudida curta e depois uma pausa.
  wiggle: {
    duration: 5,
    easing: 'ease-in-out',
    origin: { x: 50, y: 50 },
    steps: (k) => [
      { at: 0, rotate: 0 },
      { at: 5, rotate: round(-7 * k) },
      { at: 11, rotate: round(6 * k) },
      { at: 17, rotate: round(-4 * k) },
      { at: 23, rotate: round(2 * k) },
      { at: 30, rotate: 0 },
      { at: 100, rotate: 0 },
    ],
  },
}

export interface CompiledMotion {
  readonly animation: string
  readonly origin: string
  readonly keyframes: string
}

const MOTION_KEYS: ReadonlySet<string> = new Set([
  'preset', 'steps', 'duration', 'delay', 'intensity', 'easing', 'alternate', 'origin',
])
const STEP_KEYS: ReadonlySet<string> = new Set(['at', 'easing', ...Object.keys(MOTION_STEP_RANGES)])

function assertKeys(obj: Record<string, unknown>, allowed: ReadonlySet<string>, path: string): void {
  for (const key of Object.keys(obj)) {
    if (!allowed.has(key)) throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `${path}.${key}`)
  }
}

function readEasing(value: unknown, fallback: ThemeMotionEasing, path: string): ThemeMotionEasing {
  if (value === undefined) return fallback
  const known = MOTION_EASINGS.find((easing) => easing === value)
  if (!known) throw new ThemeCompileError('invalid_motion', 'Curva de movimento desconhecida', path)
  return known
}

function compileSteps(raw: unknown, opacityVar: string, path: string): string {
  if (!Array.isArray(raw) || raw.length < MOTION_MIN_STEPS || raw.length > MOTION_MAX_STEPS) {
    throw new ThemeCompileError(
      'invalid_motion',
      `O movimento precisa de ${MOTION_MIN_STEPS} a ${MOTION_MAX_STEPS} quadros-chave`,
      path,
    )
  }
  let previous = -1
  return raw.map((rawStep, index) => {
    const stepPath = `${path}[${index}]`
    const step = assertSafeObject(rawStep, stepPath)
    assertKeys(step, STEP_KEYS, stepPath)
    const at = clampFiniteNumber(step.at, 0, 100, `${stepPath}.at`)
    if (at <= previous) {
      throw new ThemeCompileError('invalid_motion', 'Os quadros-chave devem estar em ordem, sem repetir o momento', `${stepPath}.at`)
    }
    previous = at
    const read = (key: keyof typeof MOTION_STEP_RANGES, rest: number) =>
      step[key] === undefined
        ? rest
        : clampFiniteNumber(step[key], MOTION_STEP_RANGES[key][0], MOTION_STEP_RANGES[key][1], `${stepPath}.${key}`)
    const scale = read('scale', 1)
    const declarations = [
      `translate:${formatNumber(read('x', 0), 2)}% ${formatNumber(read('y', 0), 2)}%`,
      `rotate:${formatNumber(read('rotate', 0), 2)}deg`,
      `scale:${formatNumber(scale * read('scaleX', 1), 4)} ${formatNumber(scale * read('scaleY', 1), 4)}`,
      `opacity:calc(var(${opacityVar}, 1) * ${formatNumber(read('opacity', 1), 3)})`,
    ]
    if (step.easing !== undefined) {
      declarations.push(`animation-timing-function:${readEasing(step.easing, 'linear', `${stepPath}.easing`)}`)
    }
    return `${formatNumber(at, 2)}%{${declarations.join(';')}}`
  }).join('')
}

/**
 * The sticker box is a square and the image sits in one of its right corners, so a percentage of the image is not the
 * same percentage of the box unless the image is square.
 */
function originInBox(
  origin: { readonly x: number; readonly y: number },
  slot: ThemeStickerSlot,
  asset: ThemeAssetInfo | undefined,
): string {
  const width = asset?.width ?? 1
  const height = asset?.height ?? 1
  const wide = Math.min(1, width / height)
  const tall = Math.min(1, height / width)
  const x = 100 - (100 - origin.x) * wide
  const y = slot === 'sticker-top-right' ? origin.y * tall : 100 - (100 - origin.y) * tall
  return `${formatNumber(x, 2)}% ${formatNumber(y, 2)}%`
}

export function compileStickerMotion(
  raw: unknown,
  slot: ThemeStickerSlot,
  asset: ThemeAssetInfo | undefined,
  path: string,
): CompiledMotion {
  const cfg = assertSafeObject(raw, path)
  assertKeys(cfg, MOTION_KEYS, path)
  if ((cfg.preset === undefined) === (cfg.steps === undefined)) {
    throw new ThemeCompileError('invalid_motion', 'Informe um movimento pronto ou os quadros-chave, não os dois', path)
  }

  const presetName = MOTION_PRESETS.find((name) => name === cfg.preset)
  if (cfg.preset !== undefined && !presetName) {
    throw new ThemeCompileError('invalid_motion', 'Movimento pronto desconhecido', `${path}.preset`)
  }
  const preset = presetName ? MOTION_PRESET_DEFINITIONS[presetName] : undefined
  const intensity = cfg.intensity === undefined
    ? 1
    : clampFiniteNumber(cfg.intensity, MOTION_INTENSITY.min, MOTION_INTENSITY.max, `${path}.intensity`)
  const steps = preset ? preset.steps(intensity) : cfg.steps

  const duration = cfg.duration === undefined
    ? preset?.duration ?? 4
    : clampFiniteNumber(cfg.duration, MOTION_DURATION.min, MOTION_DURATION.max, `${path}.duration`)
  const delay = cfg.delay === undefined ? 0 : clampFiniteNumber(cfg.delay, 0, 60, `${path}.delay`)
  const easing = readEasing(cfg.easing, preset?.easing ?? 'ease-in-out', `${path}.easing`)
  if (cfg.alternate !== undefined && typeof cfg.alternate !== 'boolean') {
    throw new ThemeCompileError('invalid_motion', 'Valor deve ser verdadeiro ou falso', `${path}.alternate`)
  }

  let origin: { readonly x: number; readonly y: number } = preset?.origin ?? { x: 50, y: 50 }
  if (cfg.origin !== undefined) {
    const rawOrigin = assertSafeObject(cfg.origin, `${path}.origin`)
    assertKeys(rawOrigin, new Set(['x', 'y']), `${path}.origin`)
    origin = {
      x: clampFiniteNumber(rawOrigin.x, 0, 100, `${path}.origin.x`),
      y: clampFiniteNumber(rawOrigin.y, 0, 100, `${path}.origin.y`),
    }
  }

  const name = `orin-motion-${slot}`
  return {
    animation: `${name} ${formatNumber(duration, 2)}s ${easing} ${formatNumber(delay, 2)}s infinite ${cfg.alternate ? 'alternate' : 'normal'}`,
    origin: originInBox(origin, slot, asset),
    keyframes: `@keyframes ${name} {${compileSteps(steps, `--orin-image-${slot}-opacity`, `${path}.steps`)}}`,
  }
}
