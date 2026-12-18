import { render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ThemeProvider } from '../../app/ThemeContext'
import { I18nProvider } from '../../i18n'
import { CLAY_CHARACTER_IDS, getClayCharacter } from '../PulseAvatar/clay/characters'
import { moodForSemanticState, type ClayMood } from '../PulseAvatar/clay/rig'
import { buildClayShell } from '../PulseAvatar/clay/shell'
import {
  LEGACY_PLUSH_PRESET_MAP,
  PULSE_AVATAR_ACCESSORIES,
  PULSE_AVATAR_COLORS,
  PULSE_AVATAR_EYEWEAR,
  PULSE_AVATAR_EYE_STYLES,
  PULSE_AVATAR_SHAPES,
  PULSE_CLASSIC_SEMANTIC_STATES,
  PULSE_MASCOT_PRESETS,
  PULSE_ORB_PRESETS,
  PULSE_PLUSH_PRESETS,
  PULSE_SEMANTIC_STATES,
  PulseAvatar,
  clampAudioLevel,
  isMascotPreset,
  isOrbPreset,
  isPlushPreset,
  toPlushPreset,
  resolveMascotFromLegacyOrbTheme,
  resolvePulseAvatarIdentity,
  type MascotPreset,
  type OrbPreset,
  type PulseSemanticState,
} from '../PulseAvatar'
import pulseAvatarCss from '../PulseAvatar/pulseAvatar.css?raw'

describe('PulseAvatar unified system (WS3.3)', () => {
  it('renders all 5 Dots-inspired orb presets with distinct cute shapes, face, and customizer parts', () => {
    const expectedShapes: Record<OrbPreset, string> = {
      aura: 'cloud',
      prism: 'triangle',
      solar: 'frog',
      nebula: 'bunny',
      monolith: 'pebble',
    }
    for (const preset of PULSE_ORB_PRESETS) {
      const { container, unmount } = render(
        <I18nProvider initialLocale="en">
          <PulseAvatar family="orb" preset={preset} size={48} />
        </I18nProvider>,
      )

      const avatar = screen.getByTestId('pulse-avatar')
      expect(avatar).toHaveAttribute('data-pulse-family', 'orb')
      expect(avatar).toHaveAttribute('data-pulse-preset', preset)
      expect(avatar).toHaveAttribute('data-pulse-state', 'idle')
      expect(avatar).toHaveStyle({ width: '48px', height: '48px' })
      const svg = container.querySelector('[data-pulse-renderer="orb"]')
      expect(svg).not.toBeNull()
      expect(svg).toHaveAttribute('data-pulse-shape', expectedShapes[preset])
      expect(container.querySelector('[data-pulse-layer="glass-rim"]')).not.toBeNull()
      expect(container.querySelector('[data-pulse-layer="specular-highlight"]')).not.toBeNull()
      expect(container.querySelector('[data-pulse-layer="eyes"]')).not.toBeNull()
      expect(container.querySelector('[data-pulse-layer="mouth"]')).not.toBeNull()
      expect(container.querySelector('[data-pulse-layer="cheeks"]')).not.toBeNull()

      if (preset === 'prism') {
        expect(container.querySelector('[data-pulse-layer="eyewear"]')).not.toBeNull()
        expect(container.querySelector('[data-pulse-layer="accessory"]')).not.toBeNull()
      } else if (preset === 'solar' || preset === 'nebula' || preset === 'monolith') {
        expect(container.querySelector('[data-pulse-layer="accessory"]')).not.toBeNull()
      }

      unmount()
    }
  })

  it('supports Dots-style modular config overrides (shape, eyes, eyewear, accessory, color)', () => {
    expect(PULSE_AVATAR_SHAPES).toHaveLength(12)
    expect(PULSE_AVATAR_EYE_STYLES).toHaveLength(5)
    expect(PULSE_AVATAR_EYEWEAR).toHaveLength(5)
    expect(PULSE_AVATAR_ACCESSORIES).toHaveLength(6)
    expect(PULSE_AVATAR_COLORS).toHaveLength(10)

    const { container } = render(
      <I18nProvider initialLocale="en">
        <PulseAvatar
          family="orb"
          preset="aura"
          config={{
            shape: 'heart',
            eyes: 'sparkle',
            eyewear: 'tinted',
            accessory: 'sprout',
            color: 'lilac',
          }}
          size={72}
        />
      </I18nProvider>,
    )

    const svg = container.querySelector('[data-pulse-renderer="orb"]')
    expect(svg).toHaveAttribute('data-pulse-shape', 'heart')
    expect(svg).toHaveAttribute('data-pulse-color', 'lilac')
    expect(container.querySelector('[data-pulse-layer="eyewear"]')).not.toBeNull()
    expect(container.querySelector('[data-pulse-layer="accessory"]')).not.toBeNull()
  })

  it('renders all 4 figurative mascot presets distinctly', () => {
    for (const preset of PULSE_MASCOT_PRESETS) {
      const { container, unmount } = render(
        <I18nProvider initialLocale="en">
          <PulseAvatar family="mascot" preset={preset} size={56} />
        </I18nProvider>,
      )

      const avatar = screen.getByTestId('pulse-avatar')
      expect(avatar).toHaveAttribute('data-pulse-family', 'mascot')
      expect(avatar).toHaveAttribute('data-pulse-preset', preset)
      expect(avatar).toHaveStyle({ width: '56px', height: '56px' })
      expect(container.querySelector('[data-pulse-renderer="mascot"]')).not.toBeNull()
      expect(container.querySelector('[data-pulse-layer="body"]')).not.toBeNull()
      expect(container.querySelector('[data-pulse-layer="eyes"]')).not.toBeNull()

      unmount()
    }
  })

  it('renders all 9 semantic states across both Orb and Mascot families', () => {
    const orbExpectedLayer: Partial<Record<PulseSemanticState, string>> = {
      observing: 'scan-arc',
      reflecting: 'reflecting-rings',
      orchestrating: 'orbit-satellites',
      listening: 'listening-waves',
      speaking: 'speaking-waves',
      needs_approval: 'approval-pulse',
      celebrating: 'celebration-sparks',
      paused: 'paused-eyes',
    }

    const mascotExpectedLayer: Partial<Record<PulseSemanticState, string>> = {
      observing: 'observing-gaze',
      reflecting: 'reflecting-rings',
      orchestrating: 'orbit-satellites',
      listening: 'listening-waves',
      speaking: 'speaking-waves',
      needs_approval: 'approval-pulse',
      celebrating: 'celebration-sparks',
      paused: 'paused-eyes',
    }

    for (const state of PULSE_CLASSIC_SEMANTIC_STATES) {
      const orbRender = render(
        <I18nProvider initialLocale="en">
          <PulseAvatar family="orb" preset="aura" state={state} audioLevel={0.7} />
        </I18nProvider>,
      )
      expect(screen.getByTestId('pulse-avatar')).toHaveAttribute('data-pulse-state', state)
      const orbLayer = orbExpectedLayer[state]
      if (orbLayer) {
        expect(orbRender.container.querySelector(`[data-pulse-layer="${orbLayer}"]`)).not.toBeNull()
      }
      orbRender.unmount()

      const mascotRender = render(
        <I18nProvider initialLocale="en">
          <PulseAvatar family="mascot" preset="orin_glass" state={state} audioLevel={0.7} />
        </I18nProvider>,
      )
      expect(screen.getByTestId('pulse-avatar')).toHaveAttribute('data-pulse-state', state)
      const mascotLayer = mascotExpectedLayer[state]
      if (mascotLayer) {
        expect(mascotRender.container.querySelector(`[data-pulse-layer="${mascotLayer}"]`)).not.toBeNull()
      }
      mascotRender.unmount()
    }
  })

  it('clamps audioLevel strictly to [0, 1] and handles NaN/non-finite inputs defensively', () => {
    expect(clampAudioLevel(-0.8)).toBe(0)
    expect(clampAudioLevel(0)).toBe(0)
    expect(clampAudioLevel(0.45)).toBe(0.45)
    expect(clampAudioLevel(3.5)).toBe(1)
    expect(clampAudioLevel(Number.NaN)).toBe(0)
    expect(clampAudioLevel(Number.POSITIVE_INFINITY)).toBe(0)

    const { rerender } = render(
      <I18nProvider initialLocale="en">
        <PulseAvatar state="listening" audioLevel={2.75} />
      </I18nProvider>,
    )
    expect(screen.getByTestId('pulse-avatar')).toHaveAttribute('data-pulse-audio-level', '1.00')

    rerender(
      <I18nProvider initialLocale="en">
        <PulseAvatar state="speaking" audioLevel={-4} />
      </I18nProvider>,
    )
    expect(screen.getByTestId('pulse-avatar')).toHaveAttribute('data-pulse-audio-level', '0.00')
  })

  it('respects reducedMotion prop and pauses animations in CSS guards', () => {
    const { rerender } = render(
      <I18nProvider initialLocale="en">
        <PulseAvatar state="orchestrating" reducedMotion={false} />
      </I18nProvider>,
    )
    const activeEl = screen.getByTestId('pulse-avatar')
    expect(activeEl).toHaveAttribute('data-pulse-reduced-motion', 'false')
    expect(activeEl).toHaveClass('pulse-avatar--animated')

    rerender(
      <I18nProvider initialLocale="en">
        <PulseAvatar state="orchestrating" reducedMotion />
      </I18nProvider>,
    )
    const staticEl = screen.getByTestId('pulse-avatar')
    expect(staticEl).toHaveAttribute('data-pulse-reduced-motion', 'true')
    expect(staticEl).toHaveClass('pulse-avatar--static')

    expect(pulseAvatarCss).toContain('html[data-reduce-motion="true"]')
    expect(pulseAvatarCss).toContain('body.reduce-motion')
    expect(pulseAvatarCss).toContain('html[data-window-active="false"]')
    expect(pulseAvatarCss).not.toMatch(/prefers-color-scheme/)
  })

  it('maps legacy orb themes cleanly via resolveMascotFromLegacyOrbTheme and normalizes unknown presets', () => {
    expect(resolveMascotFromLegacyOrbTheme('aurora')).toEqual({ family: 'orb', preset: 'aura' })
    expect(resolveMascotFromLegacyOrbTheme('ocean')).toEqual({ family: 'orb', preset: 'prism' })
    expect(resolveMascotFromLegacyOrbTheme('sunset')).toEqual({ family: 'orb', preset: 'solar' })
    expect(resolveMascotFromLegacyOrbTheme('mint')).toEqual({ family: 'orb', preset: 'nebula' })
    expect(resolveMascotFromLegacyOrbTheme('mono')).toEqual({ family: 'orb', preset: 'monolith' })
    expect(resolveMascotFromLegacyOrbTheme('  OCEAN  ')).toEqual({ family: 'orb', preset: 'prism' })
    expect(resolveMascotFromLegacyOrbTheme('unknown')).toEqual({ family: 'orb', preset: 'aura' })
    expect(resolveMascotFromLegacyOrbTheme(null)).toEqual({ family: 'orb', preset: 'aura' })
    expect(resolveMascotFromLegacyOrbTheme(undefined)).toEqual({ family: 'orb', preset: 'aura' })

    expect(isOrbPreset('aura')).toBe(true)
    expect(isOrbPreset('orin_glass')).toBe(false)
    expect(isMascotPreset('orin_glass')).toBe(true)
    expect(isMascotPreset('solar')).toBe(false)

    expect(resolvePulseAvatarIdentity(undefined, 'spark_spirit')).toEqual({
      family: 'mascot',
      preset: 'spark_spirit',
    })
    expect(resolvePulseAvatarIdentity('mascot', 'unknown-preset')).toEqual({
      family: 'mascot',
      preset: 'orin_glass',
    })
    expect(resolvePulseAvatarIdentity('orb', 'unknown-preset')).toEqual({
      family: 'orb',
      preset: 'aura',
    })

    render(
      <I18nProvider initialLocale="en">
        <PulseAvatar
          family="orb"
          preset={'nonexistent' as OrbPreset}
          state={'unknown_state' as PulseSemanticState}
        />
      </I18nProvider>,
    )
    const fallback = screen.getByTestId('pulse-avatar')
    expect(fallback).toHaveAttribute('data-pulse-family', 'orb')
    expect(fallback).toHaveAttribute('data-pulse-preset', 'aura')
    expect(fallback).toHaveAttribute('data-pulse-state', 'idle')
  })

  it('produces zero SVG defs ID collisions when rendering multiple orb and mascot instances side by side', () => {
    const { container } = render(
      <I18nProvider initialLocale="en">
        <div>
          <PulseAvatar family="orb" preset="aura" testId="orb-1" />
          <PulseAvatar family="orb" preset="aura" testId="orb-2" />
          <PulseAvatar family="mascot" preset="orin_glass" testId="mascot-1" />
          <PulseAvatar family="mascot" preset={'orin_glass' as MascotPreset} testId="mascot-2" />
        </div>
      </I18nProvider>,
    )

    const idElements = Array.from(container.querySelectorAll('defs [id]'))
    expect(idElements.length).toBeGreaterThanOrEqual(20)
    const ids = idElements.map((el) => el.getAttribute('id'))
    expect(new Set(ids).size).toBe(ids.length)
  })

  it('renders localized aria-label in en and pt-BR and supports decorative mode', () => {
    const enRender = render(
      <I18nProvider initialLocale="en">
        <PulseAvatar family="orb" preset="aura" state="needs_approval" />
      </I18nProvider>,
    )
    expect(screen.getByRole('img', { name: 'Pulse — Waiting for your approval' })).toBeInTheDocument()
    enRender.unmount()

    const ptRender = render(
      <I18nProvider initialLocale="pt-BR">
        <PulseAvatar family="orb" preset="aura" state="needs_approval" />
      </I18nProvider>,
    )
    expect(screen.getByRole('img', { name: 'Pulse — Aguardando sua aprovação' })).toBeInTheDocument()
    ptRender.unmount()

    render(
      <I18nProvider initialLocale="en">
        <PulseAvatar family="orb" preset="aura" state="idle" decorative />
      </I18nProvider>,
    )
    const decorativeEl = screen.getByTestId('pulse-avatar')
    expect(decorativeEl).toHaveAttribute('aria-hidden', 'true')
    expect(decorativeEl).not.toHaveAttribute('role')
    expect(decorativeEl).not.toHaveAttribute('aria-label')
  })

  it('keeps the plush presets in sync with the 3D clay characters and renders the live renderer host', async () => {
    expect([...PULSE_PLUSH_PRESETS]).toEqual(CLAY_CHARACTER_IDS)

    for (const preset of PULSE_PLUSH_PRESETS) {
      expect(isPlushPreset(preset)).toBe(true)
      const { container, unmount } = render(
        <I18nProvider initialLocale="pt-BR">
          <PulseAvatar family="plush" preset={preset} size={72} reducedMotion />
        </I18nProvider>,
      )
      const root = screen.getByTestId('pulse-avatar')
      expect(root).toHaveAttribute('data-pulse-family', 'plush')
      expect(root).toHaveAttribute('data-pulse-preset', preset)
      const renderer = container.querySelector('[data-pulse-renderer="clay3d"]')
      expect(renderer).not.toBeNull()
      expect(renderer?.querySelector('canvas')).not.toBeNull()
      // jsdom has no WebGL: the soft fallback shape stays visible instead of a blank canvas.
      await waitFor(() => expect(renderer).toHaveAttribute('data-pulse-clay-status', 'unsupported'))
      expect(renderer?.querySelector('.pulse-clay__fallback')).not.toBeNull()
      unmount()
    }
  })

  it('maps every semantic state to a clay mood', () => {
    const expected: Record<PulseSemanticState, ClayMood> = {
      idle: 'idle',
      observing: 'observing',
      listening: 'listening',
      reflecting: 'thinking',
      thinking: 'thinking',
      orchestrating: 'working',
      working: 'working',
      speaking: 'speaking',
      needs_approval: 'alert',
      alert: 'alert',
      celebrating: 'happy',
      happy: 'happy',
      paused: 'sleeping',
      sleeping: 'sleeping',
    }
    for (const state of PULSE_SEMANTIC_STATES) {
      expect(moodForSemanticState(state)).toBe(expected[state])
      const { container, unmount } = render(
        <I18nProvider initialLocale="pt-BR">
          <PulseAvatar family="plush" preset="cloud" state={state} size={64} reducedMotion />
        </I18nProvider>,
      )
      expect(container.querySelector('[data-pulse-renderer="clay3d"]')).toHaveAttribute(
        'data-pulse-clay-mood',
        expected[state],
      )
      unmount()
    }
  })

  it('maps legacy sprite ids and unknown presets to a 3D character', () => {
    expect(resolvePulseAvatarIdentity('plush', 'unknown')).toEqual({ family: 'plush', preset: 'cloud' })
    expect(resolvePulseAvatarIdentity('plush', 'plum')).toEqual({ family: 'plush', preset: 'cloud' })
    expect(resolvePulseAvatarIdentity('plush', 'mint_frog')).toEqual({ family: 'plush', preset: 'frog' })
    expect(resolvePulseAvatarIdentity('mascot', 'orin_glass', { plush_preset: 'sunny' })).toEqual({
      family: 'plush',
      preset: 'star',
    })
    for (const [legacy, current] of Object.entries(LEGACY_PLUSH_PRESET_MAP)) {
      expect(toPlushPreset(legacy)).toBe(current)
      expect(isPlushPreset(current)).toBe(true)
    }
    expect(toPlushPreset('aura')).toBeNull()
  })

  it('inflates every character into a closed, finite shell with the face on its front surface', () => {
    for (const id of CLAY_CHARACTER_IDS) {
      const spec = getClayCharacter(id)
      // Contours are clockwise (negative signed area), which the analytic normals rely on.
      let area = 0
      spec.contour.forEach(([x1, y1], i) => {
        const [x2, y2] = spec.contour[(i + 1) % spec.contour.length]
        area += x1 * y2 - x2 * y1
      })
      expect(area).toBeLessThan(0)

      const shell = buildClayShell(spec, { rows: 16, samplesPerPoint: 2 })
      expect(shell.positions.every(Number.isFinite)).toBe(true)
      expect(shell.normals.every(Number.isFinite)).toBe(true)
      const vertexCount = shell.positions.length / 3
      expect(Math.max(...shell.indices)).toBeLessThan(vertexCount)
      expect(shell.bounds.maxX - shell.bounds.minX).toBeGreaterThan(1)
      expect(shell.bounds.maxY - shell.bounds.minY).toBeGreaterThan(0.9)
      for (const [x, y] of [...spec.face.eyes, ...spec.face.cheeks]) {
        expect(shell.front(x, y)).toBeGreaterThan(0)
        const [, , nz] = shell.frontNormal(x, y)
        expect(nz).toBeGreaterThan(0)
      }
    }
  })

  it('never lets reducedMotion={false} override the user preference', () => {
    window.localStorage.setItem('orin.theme.reduceMotion', 'true')
    try {
      const prefGuard = render(
        <ThemeProvider>
          <I18nProvider initialLocale="pt-BR">
            <PulseAvatar family="plush" preset="cloud" state="speaking" size={72} reducedMotion={false} />
          </I18nProvider>
        </ThemeProvider>,
      )
      expect(screen.getByTestId('pulse-avatar')).toHaveAttribute('data-pulse-reduced-motion', 'true')
      prefGuard.unmount()
    } finally {
      window.localStorage.removeItem('orin.theme.reduceMotion')
    }
  })
})
