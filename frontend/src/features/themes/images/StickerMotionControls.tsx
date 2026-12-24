import { useState } from 'react'
import { useI18n } from '../../../i18n'
import {
  MOTION_DURATION,
  MOTION_EASINGS,
  MOTION_INTENSITY,
  MOTION_MAX_STEPS,
  MOTION_MIN_STEPS,
  MOTION_PRESETS,
  MOTION_PRESET_DEFINITIONS,
  MOTION_STEP_RANGES,
} from '../engine/motion'
import type {
  ThemeMotion,
  ThemeMotionEasing,
  ThemeMotionPreset,
  ThemeMotionStep,
  ThemeStickerSlot,
} from '../engine/types'

export interface StickerMotionControlsProps {
  readonly slot: ThemeStickerSlot
  readonly motion: ThemeMotion | undefined
  /** `group` junta os passos de um mesmo controle em um só desfazer. */
  readonly onChange: (motion: ThemeMotion | undefined, group?: string) => void
}

type StepField = keyof typeof MOTION_STEP_RANGES

const STEP_FIELDS: readonly { readonly key: StepField; readonly step: number; readonly unit: string }[] = [
  { key: 'x', step: 1, unit: '%' },
  { key: 'y', step: 1, unit: '%' },
  { key: 'rotate', step: 1, unit: '°' },
  { key: 'scale', step: 0.01, unit: '×' },
  { key: 'scaleX', step: 0.01, unit: '×' },
  { key: 'scaleY', step: 0.01, unit: '×' },
  { key: 'opacity', step: 0.05, unit: '×' },
]

const REST: Readonly<Record<StepField, number>> = { x: 0, y: 0, rotate: 0, scale: 1, scaleX: 1, scaleY: 1, opacity: 1 }

function stepsOf(motion: ThemeMotion): ThemeMotionStep[] {
  if (motion.steps) return motion.steps
  const preset = motion.preset ?? 'float'
  return MOTION_PRESET_DEFINITIONS[preset].steps(motion.intensity ?? 1)
}

/** The keyframes of the ready-made motion become the starting point, so nothing jumps when the person customizes it. */
function toCustom(motion: ThemeMotion): ThemeMotion {
  const base = MOTION_PRESET_DEFINITIONS[motion.preset ?? 'float']
  return {
    steps: stepsOf(motion),
    duration: motion.duration ?? base.duration,
    easing: motion.easing ?? base.easing,
    origin: motion.origin ?? { ...base.origin },
    ...(motion.delay !== undefined ? { delay: motion.delay } : {}),
    ...(motion.alternate !== undefined ? { alternate: motion.alternate } : {}),
  }
}

function middleStep(a: ThemeMotionStep, b: ThemeMotionStep): ThemeMotionStep {
  const middle: ThemeMotionStep = { at: Math.round((a.at + b.at) / 2) }
  for (const { key } of STEP_FIELDS) {
    const value = Number((((a[key] ?? REST[key]) + (b[key] ?? REST[key])) / 2).toFixed(2))
    if (value !== REST[key]) middle[key] = value
  }
  return middle
}

export function StickerMotionControls({ slot, motion, onChange }: StickerMotionControlsProps) {
  const { t } = useI18n()
  const [selected, setSelected] = useState(0)

  const mode = !motion ? 'none' : motion.steps ? 'custom' : motion.preset ?? 'float'
  const definition = motion?.preset ? MOTION_PRESET_DEFINITIONS[motion.preset] : undefined
  const duration = motion?.duration ?? definition?.duration ?? 4
  const easing = motion?.easing ?? definition?.easing ?? 'ease-in-out'
  const origin = motion?.origin ?? definition?.origin ?? { x: 50, y: 50 }

  const steps = motion?.steps ?? []
  const index = Math.min(selected, Math.max(0, steps.length - 1))
  const current = steps[index]
  // A new keyframe goes right after the selected one, or right before it when the last one is selected.
  const gapStart = index < steps.length - 1 ? index : index - 1
  const canAdd = steps.length >= MOTION_MIN_STEPS
    && steps.length < MOTION_MAX_STEPS
    && steps[gapStart + 1].at - steps[gapStart].at >= 2

  const patch = (change: Partial<ThemeMotion>, field: string) => {
    if (motion) onChange({ ...motion, ...change }, `images.${slot}.motion.${field}`)
  }

  const patchStep = (change: Partial<ThemeMotionStep>, field: string) => {
    patch(
      { steps: steps.map((step, i) => (i === index ? { ...step, ...change } : step)) },
      `steps.${index}.${field}`,
    )
  }

  const changeMode = (next: string) => {
    setSelected(0)
    if (next === 'none') onChange(undefined)
    else if (next === 'custom') onChange(toCustom(motion ?? { preset: 'float' }))
    else onChange({ preset: next as ThemeMotionPreset })
  }

  const range = (
    id: string,
    label: string,
    value: number,
    [min, max]: readonly [number, number],
    step: number,
    unit: string,
    onValue: (value: number) => void,
  ) => (
    <div key={id} className="theme-images__field">
      <span className="theme-images__field-head">
        <span className="theme-images__label">{label}</span>
        <span className="theme-images__exact">
          {/* Dragging is quick, typing is exact. Committed on leaving, so a half-typed "-" is not read as a value. */}
          <input
            key={value}
            type="number"
            min={min}
            max={max}
            step="any"
            className="theme-images__number"
            aria-label={label}
            data-testid={`image-motion-${id}-exact-${slot}`}
            defaultValue={Number(value.toFixed(2))}
            onBlur={(event) => {
              const typed = event.target.valueAsNumber
              const next = Number.isFinite(typed) ? Math.min(max, Math.max(min, typed)) : value
              event.target.value = String(Number(next.toFixed(2)))
              if (Math.abs(next - value) >= 0.005) onValue(next)
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter') event.currentTarget.blur()
            }}
          />
          <span className="theme-images__value">{unit}</span>
        </span>
      </span>
      <input
        type="range"
        aria-label={label}
        min={min}
        max={max}
        step={step}
        className="theme-images__range"
        data-testid={`image-motion-${id}-${slot}`}
        value={value}
        onChange={(event) => onValue(Number(event.target.value))}
      />
    </div>
  )

  return (
    <div className="theme-images__motion" data-testid={`image-motion-${slot}`}>
      <label className="theme-images__field">
        <span className="theme-images__label">{t('themeImages.motion.title')}</span>
        <select
          className="theme-images__select"
          data-testid={`image-motion-mode-${slot}`}
          value={mode}
          onChange={(event) => changeMode(event.target.value)}
        >
          <option value="none">{t('themeImages.motion.modes.none')}</option>
          {MOTION_PRESETS.map((preset) => (
            <option key={preset} value={preset}>{t(`themeImages.motion.modes.${preset}`)}</option>
          ))}
          <option value="custom">{t('themeImages.motion.modes.custom')}</option>
        </select>
      </label>

      {motion ? (
        <>
          {/* The app draws no sticker behind Settings, so the motion being edited plays here. */}
          <div className="theme-images__stage" aria-hidden="true">
            <div className={`theme-images__stage-art theme-images__stage-art--${slot}`} />
          </div>
          <div className="theme-images__grid">
            {range('duration', t('themeImages.motion.duration'), duration, [MOTION_DURATION.min, MOTION_DURATION.max], 0.1, 's',
              (value) => patch({ duration: value }, 'duration'))}
            {motion.preset && motion.preset !== 'spin'
              ? range('intensity', t('themeImages.motion.intensity'), motion.intensity ?? 1,
                [MOTION_INTENSITY.min, MOTION_INTENSITY.max], 0.05, '×',
                (value) => patch({ intensity: value }, 'intensity'))
              : null}
            {range('origin-x', t('themeImages.motion.originX'), origin.x, [0, 100], 1, '%',
              (x) => patch({ origin: { ...origin, x } }, 'origin.x'))}
            {range('origin-y', t('themeImages.motion.originY'), origin.y, [0, 100], 1, '%',
              (y) => patch({ origin: { ...origin, y } }, 'origin.y'))}
            <label className="theme-images__field">
              <span className="theme-images__label">{t('themeImages.motion.easing')}</span>
              <select
                className="theme-images__select"
                data-testid={`image-motion-easing-${slot}`}
                value={easing}
                onChange={(event) => patch({ easing: event.target.value as ThemeMotionEasing }, 'easing')}
              >
                {MOTION_EASINGS.map((option) => (
                  <option key={option} value={option}>{t(`themeImages.motion.easings.${option}`)}</option>
                ))}
              </select>
            </label>
          </div>
          <label className="theme-images__check">
            <input
              type="checkbox"
              data-testid={`image-motion-alternate-${slot}`}
              checked={motion.alternate ?? false}
              onChange={(event) => patch({ alternate: event.target.checked }, 'alternate')}
            />
            <span>{t('themeImages.motion.alternate')}</span>
          </label>
        </>
      ) : null}

      {current ? (
        <fieldset className="theme-images__steps">
          <legend className="theme-images__label">{t('themeImages.motion.steps')}</legend>
          <div className="theme-images__step-list">
            {steps.map((step, i) => (
              <button
                key={step.at}
                type="button"
                className="ghost-button theme-images__step"
                aria-pressed={i === index}
                aria-label={t('themeImages.motion.stepAt', { at: String(step.at) })}
                onClick={() => setSelected(i)}
              >
                {step.at}%
              </button>
            ))}
            <button
              type="button"
              className="ghost-button theme-images__step"
              data-testid={`image-motion-add-${slot}`}
              disabled={!canAdd}
              onClick={() => {
                const next = [...steps]
                next.splice(gapStart + 1, 0, middleStep(steps[gapStart], steps[gapStart + 1]))
                setSelected(gapStart + 1)
                patch({ steps: next }, `add.${steps.length}`)
              }}
            >
              {t('themeImages.motion.addStep')}
            </button>
            <button
              type="button"
              className="ghost-button theme-images__step"
              data-testid={`image-motion-remove-${slot}`}
              disabled={steps.length <= MOTION_MIN_STEPS}
              onClick={() => {
                setSelected(Math.max(0, index - 1))
                patch({ steps: steps.filter((_, i) => i !== index) }, `remove.${steps.length}`)
              }}
            >
              {t('themeImages.motion.removeStep')}
            </button>
          </div>
          <div className="theme-images__grid">
            {range('at', t('themeImages.motion.at'), current.at,
              [index > 0 ? steps[index - 1].at + 1 : 0, index < steps.length - 1 ? steps[index + 1].at - 1 : 100], 1, '%',
              (at) => patchStep({ at }, 'at'))}
            {STEP_FIELDS.map(({ key, step, unit }) =>
              range(key, t(`themeImages.motion.fields.${key}`), current[key] ?? REST[key], MOTION_STEP_RANGES[key], step, unit,
                (value) => patchStep({ [key]: value }, key)))}
          </div>
          <p className="theme-images__hint">{t('themeImages.motion.loopHint')}</p>
        </fieldset>
      ) : null}
    </div>
  )
}
