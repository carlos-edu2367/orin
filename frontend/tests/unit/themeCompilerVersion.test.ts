import { createHash } from 'node:crypto'
import { describe, expect, it } from 'vitest'
import { compileTheme, THEME_COMPILER_VERSION } from '../../src/features/themes/engine'
import type { CompileThemeOptions } from '../../src/features/themes/engine'
import type { ThemeDocument } from '../../src/features/themes/engine/types'

const FIXED_THEME: ThemeDocument = {
  schemaVersion: 1,
  name: 'Tema fixo',
  variants: {
    dark: { palette: { background: '#1b1030', surface: '#2a1a47', text: '#fff3fb', accent: '#ff5fa8' } },
    light: { palette: { background: '#fff4fa', surface: '#ffffff', text: '#2b1238', accent: '#e0307f' } },
  },
  shape: { radius: 1.4, borderWidth: 2, glass: 0.5 },
  parts: {
    button: {
      radius: 14,
      border: { color: 'token:--orin-accent', width: 2, style: 'solid' },
      shadow: [{ x: 3, y: 3, blur: 0, color: 'token:--orin-accent' }],
      states: { hover: { background: '#3a2560' }, active: { background: '#4a2f7a' }, disabled: { color: '#8a7f99' } },
    },
    'button-primary': {
      background: {
        type: 'gradient',
        kind: 'linear',
        angle: 90,
        stops: [
          { color: '#ff5fa8', at: 0 },
          { color: '#9b5cff', at: 100 },
        ],
      },
      color: '#1b0716',
    },
    card: { radius: 20, states: { hover: { background: '#33205a' } } },
    field: { states: { focus: { background: '#33205a' } } },
    'bubble-user': { background: '#ff5fa8', color: '#22061a', radius: 22 },
  },
}

/**
 * The compiled CSS is cached on the device. When this fails because the compiler output changed on purpose, raise
 * `THEME_COMPILER_VERSION` and update both values below, so old caches are thrown away after an update.
 */
const PINNED = { version: 2, sha256: '9cb7b5f13d12096fa52dccda5bd28d9678b1218e948640197a0012f2007fdf27' }

describe('theme compiler version', () => {
  it('changes together with the CSS the compiler produces', () => {
    const options: CompileThemeOptions = {
      id: 'thm_fixo',
      assets: {},
      assetUrl: (name) => `/v1/themes/thm_fixo/assets/${name}`,
      fixContrast: true,
    }
    const compiled = (['dark', 'light'] as const).map((variant) => compileTheme(FIXED_THEME, variant, 'chat', options))
    const sha256 = createHash('sha256').update(JSON.stringify(compiled)).digest('hex')
    expect({ version: THEME_COMPILER_VERSION, sha256 }).toEqual(PINNED)
  })
})
