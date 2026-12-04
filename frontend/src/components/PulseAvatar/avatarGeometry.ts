import type {
  OrbPreset,
  PulseAvatarAccessory,
  PulseAvatarColorId,
  PulseAvatarConfig,
  PulseAvatarEyeStyle,
  PulseAvatarEyewear,
  PulseAvatarShape,
} from './types'

export type AvatarColorPalette = {
  swatch: string
  top: string
  mid: string
  deep: string
  rim: string
  halo: string
  cheek: string
  feature: string
  ringSoft: string
}

export const AVATAR_COLOR_PALETTES: Readonly<Record<PulseAvatarColorId, AvatarColorPalette>> = {
  pearl: {
    swatch: '#F5F6FA',
    top: '#FFFFFF',
    mid: '#ECEFF8',
    deep: '#CBD2E3',
    rim: '#FFFFFF',
    halo: '#C8D0E4',
    cheek: '#F2A6BA',
    feature: '#22212E',
    ringSoft: '#B9C4DC',
  },
  blush: {
    swatch: '#F18DB0',
    top: '#FBD2E1',
    mid: '#EC8FB1',
    deep: '#C9668C',
    rim: '#FFF1F6',
    halo: '#E892B3',
    cheek: '#E26890',
    feature: '#2A1D28',
    ringSoft: '#EFA4C0',
  },
  lilac: {
    swatch: '#DA96E6',
    top: '#F3D7F9',
    mid: '#D392E0',
    deep: '#A563B7',
    rim: '#FCF1FF',
    halo: '#CF92DC',
    cheek: '#EB88B6',
    feature: '#271E2E',
    ringSoft: '#DCACE8',
  },
  lavender: {
    swatch: '#B9A6EE',
    top: '#E5DDFA',
    mid: '#B6A3EB',
    deep: '#8872C6',
    rim: '#F5F1FF',
    halo: '#B4A4EF',
    cheek: '#E99EB8',
    feature: '#262036',
    ringSoft: '#C5B6F2',
  },
  sky: {
    swatch: '#7DA8F0',
    top: '#CBE0FD',
    mid: '#7CA8EE',
    deep: '#4E7AC7',
    rim: '#EEF5FF',
    halo: '#88B1F2',
    cheek: '#F09BB2',
    feature: '#1D2536',
    ringSoft: '#9CC0F6',
  },
  cyan: {
    swatch: '#6DC6EC',
    top: '#C7ECFA',
    mid: '#6CC2E8',
    deep: '#3F92BC',
    rim: '#ECF9FF',
    halo: '#7BCBEA',
    cheek: '#F09FB3',
    feature: '#1A2934',
    ringSoft: '#93D4F0',
  },
  mint: {
    swatch: '#6FD3B2',
    top: '#C9F2E4',
    mid: '#6ECFA9',
    deep: '#419D7D',
    rim: '#ECFCF6',
    halo: '#7AD4B4',
    cheek: '#EE9BB0',
    feature: '#1B2D28',
    ringSoft: '#92DEC3',
  },
  matcha: {
    swatch: '#B9E268',
    top: '#E4F5B8',
    mid: '#B5DF63',
    deep: '#84B03C',
    rim: '#F6FCE6',
    halo: '#B8DD74',
    cheek: '#EE9B9A',
    feature: '#242D1A',
    ringSoft: '#C7E68A',
  },
  butter: {
    swatch: '#F3D25B',
    top: '#FCEEA9',
    mid: '#F0CC56',
    deep: '#C69D2D',
    rim: '#FFF9DF',
    halo: '#EDD06F',
    cheek: '#EE948A',
    feature: '#2E2617',
    ringSoft: '#F5DA82',
  },
  peach: {
    swatch: '#EE8F6B',
    top: '#FBD2C1',
    mid: '#EB8E6B',
    deep: '#C26443',
    rim: '#FFF2EC',
    halo: '#E89B7C',
    cheek: '#DF6E62',
    feature: '#2F1F1B',
    ringSoft: '#F1AA8E',
  },
}

export type ShapeSpec = {
  path: string
  eyeY: number
  eyeSpread: number
  mouthY: number
  cheekY: number
  specCx: number
  specCy: number
  topAnchorY: number
  bottomAnchorY: number
  /** Horizontal half-width near eyeY, used to place headphones cleanly */
  earSpanX: number
  /** Extra top offset when frog/bunny ears occupy the upper contour */
  hasTopEars?: boolean
}

export const SHAPE_SPECS: Readonly<Record<PulseAvatarShape, ShapeSpec>> = {
  cloud: {
    // 6-lobe plush cloud silhouette inspired by Dots
    path:
      'M 60 22 ' +
      'C 70 22, 76 28, 77 35 ' +
      'C 86 35, 95 43, 93 53 ' +
      'C 101 60, 99 74, 88 78 ' +
      'C 87 89, 77 97, 67 94 ' +
      'C 62 100, 52 100, 48 93 ' +
      'C 37 95, 29 86, 30 76 ' +
      'C 21 71, 21 57, 29 51 ' +
      'C 28 40, 38 33, 47 35 ' +
      'C 49 26, 54 22, 60 22 Z',
    eyeY: 57,
    eyeSpread: 11.5,
    mouthY: 69,
    cheekY: 66,
    specCx: 47,
    specCy: 42,
    topAnchorY: 24,
    bottomAnchorY: 94,
    earSpanX: 34,
  },
  round: {
    // Soft plush sphere
    path:
      'M 60 24 ' +
      'C 81 24, 96 39, 96 60 ' +
      'C 96 81, 81 96, 60 96 ' +
      'C 39 96, 24 81, 24 60 ' +
      'C 24 39, 39 24, 60 24 Z',
    eyeY: 57,
    eyeSpread: 13.5,
    mouthY: 70,
    cheekY: 66,
    specCx: 46,
    specCy: 41,
    topAnchorY: 25,
    bottomAnchorY: 95,
    earSpanX: 36,
  },
  triangle: {
    // Cozy rounded onigiri triangle
    path:
      'M 60 22 ' +
      'C 69 22, 75 30, 82 44 ' +
      'L 94 69 ' +
      'C 100 81, 93 94, 79 94 ' +
      'L 41 94 ' +
      'C 27 94, 20 81, 26 69 ' +
      'L 38 44 ' +
      'C 45 30, 51 22, 60 22 Z',
    eyeY: 62,
    eyeSpread: 12.5,
    mouthY: 75,
    cheekY: 72,
    specCx: 52,
    specCy: 44,
    topAnchorY: 24,
    bottomAnchorY: 94,
    earSpanX: 32,
  },
  pill: {
    // Chubby soft capsule / mochi bean
    path:
      'M 45 32 ' +
      'L 75 32 ' +
      'C 90 32, 100 44, 100 60 ' +
      'C 100 76, 90 88, 75 88 ' +
      'L 45 88 ' +
      'C 30 88, 20 76, 20 60 ' +
      'C 20 44, 30 32, 45 32 Z',
    eyeY: 57,
    eyeSpread: 15,
    mouthY: 69,
    cheekY: 66,
    specCx: 44,
    specCy: 44,
    topAnchorY: 32,
    bottomAnchorY: 88,
    earSpanX: 40,
  },
  frog: {
    // Cute frog / bear silhouette with twin rounded top bumps
    path:
      'M 42 25 ' +
      'C 49 25, 53 31, 54 37 ' +
      'C 58 36, 62 36, 66 37 ' +
      'C 67 31, 71 25, 78 25 ' +
      'C 86 25, 92 32, 91 41 ' +
      'C 97 48, 99 58, 97 69 ' +
      'C 94 84, 80 94, 60 94 ' +
      'C 40 94, 26 84, 23 69 ' +
      'C 21 58, 23 48, 29 41 ' +
      'C 28 32, 34 25, 42 25 Z',
    eyeY: 42,
    eyeSpread: 17,
    mouthY: 66,
    cheekY: 63,
    specCx: 45,
    specCy: 52,
    topAnchorY: 34,
    bottomAnchorY: 94,
    earSpanX: 37,
    hasTopEars: true,
  },
  heart: {
    // Chubby rounded heart
    path:
      'M 60 40 ' +
      'C 54 27, 36 25, 28 37 ' +
      'C 21 48, 24 63, 35 74 ' +
      'C 44 83, 54 93, 60 96 ' +
      'C 66 93, 76 83, 85 74 ' +
      'C 96 63, 99 48, 92 37 ' +
      'C 84 25, 66 27, 60 40 Z',
    eyeY: 57,
    eyeSpread: 13.5,
    mouthY: 71,
    cheekY: 66,
    specCx: 42,
    specCy: 42,
    topAnchorY: 34,
    bottomAnchorY: 94,
    earSpanX: 35,
  },
  clover: {
    // Plush 4-corner butterfly / pillow shape
    path:
      'M 39 30 ' +
      'C 48 30, 54 35, 60 35 ' +
      'C 66 35, 72 30, 81 30 ' +
      'C 92 30, 99 39, 96 50 ' +
      'C 94 56, 94 64, 96 70 ' +
      'C 99 81, 92 90, 81 90 ' +
      'C 72 90, 66 85, 60 85 ' +
      'C 54 85, 48 90, 39 90 ' +
      'C 28 90, 21 81, 24 70 ' +
      'C 26 64, 26 56, 24 50 ' +
      'C 21 39, 28 30, 39 30 Z',
    eyeY: 57,
    eyeSpread: 14,
    mouthY: 70,
    cheekY: 66,
    specCx: 43,
    specCy: 43,
    topAnchorY: 32,
    bottomAnchorY: 88,
    earSpanX: 36,
  },
  bunny: {
    // Round plush head with twin cute tilted ears on top
    path:
      'M 52 38 ' +
      'C 49 26, 54 18, 60 22 ' +
      'C 63 24, 64 29, 64 34 ' +
      'C 67 24, 75 19, 80 24 ' +
      'C 84 28, 81 37, 76 42 ' +
      'C 88 47, 94 58, 94 70 ' +
      'C 94 86, 80 96, 60 96 ' +
      'C 40 96, 26 86, 26 70 ' +
      'C 26 55, 36 42, 52 38 Z',
    eyeY: 66,
    eyeSpread: 13.5,
    mouthY: 78,
    cheekY: 74,
    specCx: 45,
    specCy: 54,
    topAnchorY: 35,
    bottomAnchorY: 96,
    earSpanX: 34,
    hasTopEars: true,
  },
  scallop: {
    // Cozy 10-scallop cookie / flower silhouette
    path:
      'M 60 22 ' +
      'C 66 22, 70 25, 73 29 ' +
      'C 79 27, 85 31, 86 37 ' +
      'C 93 38, 97 44, 95 51 ' +
      'C 100 56, 100 64, 95 69 ' +
      'C 97 76, 93 82, 86 83 ' +
      'C 85 89, 79 93, 73 91 ' +
      'C 70 95, 66 98, 60 98 ' +
      'C 54 98, 50 95, 47 91 ' +
      'C 41 93, 35 89, 34 83 ' +
      'C 27 82, 23 76, 25 69 ' +
      'C 20 64, 20 56, 25 51 ' +
      'C 23 44, 27 38, 34 37 ' +
      'C 35 31, 41 27, 47 29 ' +
      'C 50 25, 54 22, 60 22 Z',
    eyeY: 57,
    eyeSpread: 12.5,
    mouthY: 70,
    cheekY: 66,
    specCx: 46,
    specCy: 42,
    topAnchorY: 24,
    bottomAnchorY: 96,
    earSpanX: 36,
  },
  pebble: {
    // Organic soft rounded polygon / stone
    path:
      'M 62 24 ' +
      'C 76 24, 92 33, 95 49 ' +
      'C 98 64, 92 82, 78 91 ' +
      'C 66 98, 47 97, 36 88 ' +
      'C 25 79, 21 63, 25 48 ' +
      'C 29 33, 47 24, 62 24 Z',
    eyeY: 58,
    eyeSpread: 13,
    mouthY: 71,
    cheekY: 67,
    specCx: 47,
    specCy: 41,
    topAnchorY: 25,
    bottomAnchorY: 94,
    earSpanX: 36,
  },
  diamond: {
    // Softly rounded plush diamond
    path:
      'M 60 21 ' +
      'C 67 21, 74 28, 84 39 ' +
      'C 94 50, 99 55, 99 61 ' +
      'C 99 67, 94 72, 84 83 ' +
      'C 74 93, 67 99, 60 99 ' +
      'C 53 99, 46 93, 36 83 ' +
      'C 26 72, 21 67, 21 61 ' +
      'C 21 55, 26 50, 36 39 ' +
      'C 46 28, 53 21, 60 21 Z',
    eyeY: 58,
    eyeSpread: 12,
    mouthY: 71,
    cheekY: 67,
    specCx: 51,
    specCy: 42,
    topAnchorY: 22,
    bottomAnchorY: 97,
    earSpanX: 34,
  },
  orin: {
    // Classic Orin silhouette with iconic twin hair tuft, scaled cleanly to 120x120
    path:
      'M 43 37 ' +
      'C 38 25, 45 19, 52 29 ' +
      'C 56 15, 71 17, 65 31 ' +
      'C 85 32, 100 51, 101 72 ' +
      'C 103 92, 89 101, 61 101 ' +
      'C 34 102, 19 94, 20 76 ' +
      'C 21 58, 30 43, 43 37 Z',
    eyeY: 65,
    eyeSpread: 14,
    mouthY: 78,
    cheekY: 74,
    specCx: 44,
    specCy: 50,
    topAnchorY: 29,
    bottomAnchorY: 100,
    earSpanX: 38,
    hasTopEars: true,
  },
}

export type ResolvedOrbStyle = {
  shape: PulseAvatarShape
  color: PulseAvatarColorId
  eyes: PulseAvatarEyeStyle
  eyewear: PulseAvatarEyewear
  accessory: PulseAvatarAccessory
}

export const ORB_PRESET_DEFAULTS: Readonly<Record<OrbPreset, ResolvedOrbStyle>> = {
  aura: {
    shape: 'cloud',
    color: 'pearl',
    eyes: 'classic',
    eyewear: 'none',
    accessory: 'none',
  },
  prism: {
    shape: 'triangle',
    color: 'butter',
    eyes: 'calm',
    eyewear: 'round',
    accessory: 'bowtie',
  },
  solar: {
    shape: 'frog',
    color: 'matcha',
    eyes: 'wide',
    eyewear: 'none',
    accessory: 'bowtie',
  },
  nebula: {
    shape: 'bunny',
    color: 'blush',
    eyes: 'happy',
    eyewear: 'none',
    accessory: 'headphones',
  },
  monolith: {
    shape: 'pebble',
    color: 'sky',
    eyes: 'classic',
    eyewear: 'none',
    accessory: 'beret',
  },
}

export function resolveOrbStyle(
  preset: OrbPreset,
  config?: PulseAvatarConfig | null,
): ResolvedOrbStyle {
  const base = ORB_PRESET_DEFAULTS[preset] ?? ORB_PRESET_DEFAULTS.aura
  return {
    shape: config?.shape ?? base.shape,
    color: config?.color ?? base.color,
    eyes: config?.eyes ?? base.eyes,
    eyewear: config?.eyewear ?? base.eyewear,
    accessory: config?.accessory ?? base.accessory,
  }
}
