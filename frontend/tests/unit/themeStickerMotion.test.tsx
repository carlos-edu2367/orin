import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { compileTheme } from '../../src/features/themes/engine'
import {
  MOTION_EASINGS,
  MOTION_MAX_STEPS,
  MOTION_PRESETS,
  MOTION_PRESET_DEFINITIONS,
  MOTION_STEP_RANGES,
} from '../../src/features/themes/engine/motion'
import type { ThemeDocument, ThemeMotion } from '../../src/features/themes/engine/types'
import { StickerMotionControls } from '../../src/features/themes/images/StickerMotionControls'
import schema from '../../src/features/themes/contract/theme.schema.json'
import { I18nProvider } from '../../src/i18n'

const SHA = 'a'.repeat(64)

function compile(motion: unknown, size: { width: number; height: number } = { width: 200, height: 200 }): string {
  const theme = {
    schemaVersion: 1,
    name: 'Movimento',
    variants: { dark: { palette: { background: '#12131a', surface: '#1b1d27', text: '#f2f2f5', accent: '#7aa2f7' } } },
    images: { 'sticker-bottom-right': { image: `asset:${SHA}`, opacity: 0.9, motion } },
  } as ThemeDocument
  return compileTheme(theme, 'dark', 'general', {
    id: 'thm_0123456789abcdef01234567',
    assets: { [SHA]: { name: `${SHA}.webp`, kind: 'image', bytes: 10, ...size } },
    assetUrl: (name: string) => `/v1/themes/thm_0123456789abcdef01234567/assets/${name}`,
    fixContrast: true,
  }).css
}

describe('sticker motion', () => {
  it('keeps the engine and the contract with the same options and limits', () => {
    const { motion, motionStep } = schema.$defs
    expect(motion.properties.preset.enum).toEqual([...MOTION_PRESETS])
    expect(motion.properties.easing.enum).toEqual([...MOTION_EASINGS])
    expect(motion.properties.steps.maxItems).toBe(MOTION_MAX_STEPS)
    for (const [key, [minimum, maximum]] of Object.entries(MOTION_STEP_RANGES)) {
      expect(motionStep.properties[key as keyof typeof MOTION_STEP_RANGES]).toMatchObject({ minimum, maximum })
    }
  })

  it.each(MOTION_PRESETS)('compiles the %s preset into a seamless loop, even at full intensity', (preset) => {
    const css = compile({ preset, intensity: 2 })
    expect(css).toContain('@keyframes orin-motion-sticker-bottom-right {0%{')
    expect(css).toMatch(/--orin-image-sticker-bottom-right-motion: orin-motion-sticker-bottom-right [\d.]+s [a-z-]+ 0s infinite normal;/)
    const steps = MOTION_PRESET_DEFINITIONS[preset].steps(2)
    const pose = ({ at: _at, easing: _easing, ...rest }: (typeof steps)[number]) => rest
    if (preset !== 'spin') expect(pose(steps[steps.length - 1])).toEqual(pose(steps[0]))
  })

  it('compiles free keyframes and keeps the opacity chosen for the sticker', () => {
    const css = compile({
      duration: 5,
      alternate: true,
      steps: [{ at: 0, rotate: -4 }, { at: 100, y: -8, scale: 1.1, scaleY: 1.2, opacity: 0.5, easing: 'ease-out' }],
    })
    expect(css).toContain('orin-motion-sticker-bottom-right 5s ease-in-out 0s infinite alternate;')
    expect(css).toContain('0%{translate:0% 0%;rotate:-4deg;scale:1 1;')
    expect(css).toContain(
      '100%{translate:0% -8%;rotate:0deg;scale:1.1 1.32;opacity:calc(var(--orin-image-sticker-bottom-right-opacity, 1) * 0.5);animation-timing-function:ease-out}',
    )
  })

  it('places the pivot on the image, not on the square box around it', () => {
    const tall = compile({ preset: 'sway' }, { width: 100, height: 200 })
    expect(tall).toContain('--orin-image-sticker-bottom-right-origin: 75% 100%;')
  })

  it('stops with reduced motion, in Orin and in the system', () => {
    const css = compile({ preset: 'float' })
    expect(css).toMatch(/\[data-reduce-motion="true"\] \{--orin-image-sticker-bottom-right-motion:none;\}/)
    expect(css).toMatch(/@media \(prefers-reduced-motion: reduce\) \{[^}]*--orin-image-sticker-bottom-right-motion:none;/)
  })

  it.each([
    ['both kinds', { preset: 'float', steps: [{ at: 0 }, { at: 100 }] }],
    ['neither kind', { duration: 3 }],
    ['unknown preset', { preset: 'x;} body{display:none' }],
    ['unknown easing', { preset: 'float', easing: 'steps(1)' }],
    ['unknown field', { preset: 'float', filter: 'blur(9px)' }],
    ['steps out of order', { steps: [{ at: 50 }, { at: 20 }] }],
    ['a text where a number goes', { steps: [{ at: 0, x: '1px' }, { at: 100 }] }],
  ])('refuses %s', (_name, motion) => {
    expect(() => compile(motion)).toThrow()
  })
})

describe('StickerMotionControls', () => {
  function setup(initial?: ThemeMotion) {
    const onChange = vi.fn<(motion: ThemeMotion | undefined) => void>()
    function Harness() {
      const [motion, setMotion] = useState(initial)
      return (
        <I18nProvider initialLocale="pt-BR">
          <StickerMotionControls
            slot="sticker-top-right"
            motion={motion}
            onChange={(next) => { onChange(next); setMotion(next) }}
          />
        </I18nProvider>
      )
    }
    render(<Harness />)
    const change = (id: string, value: string) =>
      fireEvent.change(screen.getByTestId(`image-motion-${id}-sticker-top-right`), { target: { value } })
    return { change, last: () => onChange.mock.lastCall?.[0] }
  }

  it('picks a ready-made motion, tunes it and turns it off', () => {
    const { change, last } = setup()
    change('mode', 'float')
    expect(last()).toEqual({ preset: 'float' })
    change('intensity', '1.5')
    change('duration', '8')
    expect(last()).toEqual({ preset: 'float', intensity: 1.5, duration: 8 })
    change('mode', 'none')
    expect(last()).toBeUndefined()
  })

  it('customizes from the ready-made motion and edits, adds and removes keyframes', () => {
    const { change, last } = setup({ preset: 'sway', intensity: 2 })
    change('mode', 'custom')
    expect(last()).toMatchObject({ duration: 4, origin: { x: 50, y: 100 }, steps: [{ at: 0, rotate: -8 }, { at: 50, rotate: 8 }, { at: 100, rotate: -8 }] })
    expect(last()?.preset).toBeUndefined()

    fireEvent.click(screen.getByRole('button', { name: 'Quadro em 50%' }))
    change('y', '-20')
    expect(last()?.steps?.[1]).toEqual({ at: 50, rotate: 8, y: -20 })

    const exact = screen.getByTestId('image-motion-rotate-exact-sticker-top-right')
    fireEvent.change(exact, { target: { value: '8.5' } })
    fireEvent.blur(exact)
    expect(last()?.steps?.[1].rotate).toBe(8.5)
    const cleared = screen.getByTestId('image-motion-rotate-exact-sticker-top-right')
    fireEvent.change(cleared, { target: { value: '' } })
    fireEvent.blur(cleared)
    expect(last()?.steps?.[1].rotate).toBe(8.5)

    fireEvent.click(screen.getByTestId('image-motion-add-sticker-top-right'))
    expect(last()?.steps?.map((step) => step.at)).toEqual([0, 50, 75, 100])
    expect(last()?.steps?.[2]).toEqual({ at: 75, y: -10, rotate: 0.25 })

    fireEvent.click(screen.getByTestId('image-motion-remove-sticker-top-right'))
    expect(last()?.steps?.map((step) => step.at)).toEqual([0, 50, 100])
  })
})
