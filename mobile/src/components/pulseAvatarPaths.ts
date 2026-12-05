import {
  DOT_COLOR_PALETTES,
  PULSE_DOT_COLORS,
  type DotColorPalette,
  type PulseDotColorId,
} from '../theme/tokens';

export type PulseAvatarFamily = 'orb' | 'mascot';

export const PULSE_ORB_PRESETS = ['aura', 'prism', 'solar', 'nebula', 'monolith'] as const;
export type OrbPreset = (typeof PULSE_ORB_PRESETS)[number];

export const PULSE_MASCOT_PRESETS = [
  'orin_glass',
  'orin_soft_3d',
  'spark_spirit',
  'pixel_companion',
] as const;
export type MascotPreset = (typeof PULSE_MASCOT_PRESETS)[number];

export type PulseAvatarPreset = OrbPreset | MascotPreset;

export const DOT_SHAPES = [
  'cloud',
  'round',
  'triangle',
  'mochi',
  'frog',
  'heart',
  'clover',
  'bunny',
  'cookie',
  'pebble',
  'diamond',
  'orin',
] as const;
export type DotShapeId = (typeof DOT_SHAPES)[number];

export const DOT_EYE_STYLES = ['classic', 'happy', 'curious', 'wink', 'sleepy'] as const;
export type DotEyeStyleId = (typeof DOT_EYE_STYLES)[number];

export const DOT_GLASSES = ['none', 'round', 'shades', 'monocle', 'sun'] as const;
export type DotGlassesId = (typeof DOT_GLASSES)[number];

export const DOT_ACCESSORIES = [
  'none',
  'bowtie',
  'headphones',
  'beret',
  'sprout',
  'pompom',
] as const;
export type DotAccessoryId = (typeof DOT_ACCESSORIES)[number];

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
] as const;
export type PulseSemanticState = (typeof PULSE_SEMANTIC_STATES)[number];

export { DOT_COLOR_PALETTES, PULSE_DOT_COLORS, type DotColorPalette, type PulseDotColorId };

export interface ShapeSpec {
  readonly id: DotShapeId;
  readonly path: string;
  readonly eyeY: number;
  readonly eyeSpread: number;
  readonly mouthY: number;
  readonly cheekY: number;
  readonly specCx: number;
  readonly specCy: number;
  readonly topAnchorY: number;
  readonly bottomAnchorY: number;
  readonly earSpanX: number;
  readonly hasTopEars?: boolean;
}

/**
 * 12 modular Dots silhouettes in a normalized 120x120 coordinate space,
 * mirroring `frontend/src/components/PulseAvatar/avatarGeometry.ts`.
 */
export const DOT_SHAPE_SPECS: Readonly<Record<DotShapeId, ShapeSpec>> = {
  cloud: {
    id: 'cloud',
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
    id: 'round',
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
    id: 'triangle',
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
  mochi: {
    id: 'mochi',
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
    id: 'frog',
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
    id: 'heart',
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
    id: 'clover',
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
    id: 'bunny',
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
  cookie: {
    id: 'cookie',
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
    id: 'pebble',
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
    id: 'diamond',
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
    id: 'orin',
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
};

export interface EyeStyleSpec {
  readonly id: DotEyeStyleId;
  readonly leftType: 'dot' | 'arc_up' | 'arc_down' | 'wide_dot';
  readonly rightType: 'dot' | 'arc_up' | 'arc_down' | 'wide_dot';
  readonly radius: number;
  readonly hasSparkle: boolean;
}

export const DOT_EYE_SPECS: Readonly<Record<DotEyeStyleId, EyeStyleSpec>> = {
  classic: {
    id: 'classic',
    leftType: 'dot',
    rightType: 'dot',
    radius: 3.6,
    hasSparkle: true,
  },
  happy: {
    id: 'happy',
    leftType: 'arc_up',
    rightType: 'arc_up',
    radius: 4.0,
    hasSparkle: false,
  },
  curious: {
    id: 'curious',
    leftType: 'wide_dot',
    rightType: 'wide_dot',
    radius: 4.7,
    hasSparkle: true,
  },
  wink: {
    id: 'wink',
    leftType: 'dot',
    rightType: 'arc_up',
    radius: 3.8,
    hasSparkle: true,
  },
  sleepy: {
    id: 'sleepy',
    leftType: 'arc_down',
    rightType: 'arc_down',
    radius: 3.8,
    hasSparkle: false,
  },
};

export interface GlassesSpec {
  readonly id: DotGlassesId;
  readonly lensRadius: number;
  readonly lensOpacity: number;
  readonly strokeWidth: number;
  readonly filled: boolean;
  readonly singleLens: boolean;
  readonly tintColor: string;
}

export const DOT_GLASSES_SPECS: Readonly<Record<DotGlassesId, GlassesSpec>> = {
  none: {
    id: 'none',
    lensRadius: 0,
    lensOpacity: 0,
    strokeWidth: 0,
    filled: false,
    singleLens: false,
    tintColor: 'transparent',
  },
  round: {
    id: 'round',
    lensRadius: 9.2,
    lensOpacity: 0.14,
    strokeWidth: 2.1,
    filled: false,
    singleLens: false,
    tintColor: '#FFFFFF',
  },
  shades: {
    id: 'shades',
    lensRadius: 9.5,
    lensOpacity: 0.9,
    strokeWidth: 2.2,
    filled: true,
    singleLens: false,
    tintColor: '#191C24',
  },
  monocle: {
    id: 'monocle',
    lensRadius: 9.8,
    lensOpacity: 0.18,
    strokeWidth: 2.2,
    filled: false,
    singleLens: true,
    tintColor: '#F3D25B',
  },
  sun: {
    id: 'sun',
    lensRadius: 9.6,
    lensOpacity: 0.62,
    strokeWidth: 2.1,
    filled: true,
    singleLens: false,
    tintColor: '#EE8F6B',
  },
};

export interface AccessorySpec {
  readonly id: DotAccessoryId;
  readonly placement: 'none' | 'bottom' | 'sides' | 'top';
  readonly buildPath: (spec: ShapeSpec) => string;
  readonly accentColor: string;
}

export const DOT_ACCESSORY_SPECS: Readonly<Record<DotAccessoryId, AccessorySpec>> = {
  none: {
    id: 'none',
    placement: 'none',
    buildPath: () => '',
    accentColor: 'transparent',
  },
  bowtie: {
    id: 'bowtie',
    placement: 'bottom',
    buildPath: (spec) => {
      const y = spec.bottomAnchorY - 2;
      return `M 60 ${y} L 47 ${y - 6} L 47 ${y + 6} Z M 60 ${y} L 73 ${y - 6} L 73 ${y + 6} Z`;
    },
    accentColor: '#E26890',
  },
  headphones: {
    id: 'headphones',
    placement: 'sides',
    buildPath: (spec) => {
      const span = spec.earSpanX + 2;
      const topY = Math.max(12, spec.topAnchorY - 8);
      return `M ${60 - span} ${spec.eyeY} C ${60 - span} ${topY}, ${60 + span} ${topY}, ${60 + span} ${spec.eyeY}`;
    },
    accentColor: '#2A2F42',
  },
  beret: {
    id: 'beret',
    placement: 'top',
    buildPath: (spec) => {
      const y = spec.topAnchorY + 2;
      return `M 38 ${y} C 42 ${y - 14}, 76 ${y - 16}, 84 ${y - 2} C 74 ${y + 3}, 48 ${y + 4}, 38 ${y} Z`;
    },
    accentColor: '#C9668C',
  },
  sprout: {
    id: 'sprout',
    placement: 'top',
    buildPath: (spec) => {
      const y = spec.topAnchorY;
      return (
        `M 60 ${y + 2} C 60 ${y - 8}, 60 ${y - 12}, 60 ${y - 14} ` +
        `M 60 ${y - 10} C 50 ${y - 18}, 45 ${y - 8}, 58 ${y - 6} ` +
        `M 60 ${y - 10} C 70 ${y - 18}, 75 ${y - 8}, 62 ${y - 6}`
      );
    },
    accentColor: '#6FD3B2',
  },
  pompom: {
    id: 'pompom',
    placement: 'top',
    buildPath: (spec) => {
      const y = Math.max(12, spec.topAnchorY - 9);
      return (
        `M 60 ${y - 6} C 65 ${y - 6}, 68 ${y - 2}, 66 ${y + 2} ` +
        `C 64 ${y + 6}, 56 ${y + 6}, 54 ${y + 2} ` +
        `C 52 ${y - 2}, 55 ${y - 6}, 60 ${y - 6} Z`
      );
    },
    accentColor: '#F3D25B',
  },
};

export interface MascotVisualSpec {
  readonly id: MascotPreset;
  readonly bodyPath: string;
  readonly detailPath: string;
  readonly defaultColor: PulseDotColorId;
  readonly eyeY: number;
  readonly eyeSpread: number;
  readonly mouthY: number;
  readonly label: string;
}

export const MASCOT_VISUAL_SPECS: Readonly<Record<MascotPreset, MascotVisualSpec>> = {
  orin_glass: {
    id: 'orin_glass',
    bodyPath: DOT_SHAPE_SPECS.orin.path,
    detailPath: 'M 42 48 C 52 38, 72 38, 82 50 C 74 44, 52 44, 42 48 Z',
    defaultColor: 'sky',
    eyeY: 64,
    eyeSpread: 14,
    mouthY: 77,
    label: 'Orin Glass',
  },
  orin_soft_3d: {
    id: 'orin_soft_3d',
    bodyPath: DOT_SHAPE_SPECS.orin.path,
    detailPath: 'M 36 82 C 48 92, 74 92, 86 80 C 74 87, 48 87, 36 82 Z',
    defaultColor: 'lavender',
    eyeY: 65,
    eyeSpread: 13.5,
    mouthY: 78,
    label: 'Orin Soft 3D',
  },
  spark_spirit: {
    id: 'spark_spirit',
    bodyPath:
      'M 60 16 C 67 34, 82 40, 96 58 C 82 72, 74 92, 60 99 ' +
      'C 46 92, 38 72, 24 58 C 38 40, 53 34, 60 16 Z',
    detailPath: 'M 60 28 C 64 40, 74 46, 82 56 C 72 64, 66 78, 60 84 C 54 78, 48 64, 38 56 C 46 46, 56 40, 60 28 Z',
    defaultColor: 'butter',
    eyeY: 59,
    eyeSpread: 11.5,
    mouthY: 72,
    label: 'Spark Spirit',
  },
  pixel_companion: {
    id: 'pixel_companion',
    bodyPath:
      'M 34 28 L 86 28 L 86 38 L 94 38 L 94 82 L 86 82 L 86 92 L 34 92 L 34 82 L 26 82 L 26 38 L 34 38 Z',
    detailPath: 'M 42 36 L 78 36 L 78 44 L 42 44 Z',
    defaultColor: 'mint',
    eyeY: 58,
    eyeSpread: 14,
    mouthY: 73,
    label: 'Pixel Companion',
  },
};

export interface StateVisualSpec {
  readonly state: PulseSemanticState;
  readonly haloOpacity: number;
  readonly ringOpacity: number;
  readonly breathAmplitude: number;
  readonly breathingDurationMs: number;
  readonly mouthVariant: 'smile' | 'open' | 'soft_o' | 'flat' | 'big_smile';
  readonly accentOverride: string | null;
}

export const PULSE_STATE_VISUAL_SPECS: Readonly<Record<PulseSemanticState, StateVisualSpec>> = {
  idle: {
    state: 'idle',
    haloOpacity: 0.22,
    ringOpacity: 0.0,
    breathAmplitude: 0.03,
    breathingDurationMs: 3200,
    mouthVariant: 'smile',
    accentOverride: null,
  },
  observing: {
    state: 'observing',
    haloOpacity: 0.3,
    ringOpacity: 0.32,
    breathAmplitude: 0.035,
    breathingDurationMs: 2800,
    mouthVariant: 'soft_o',
    accentOverride: null,
  },
  reflecting: {
    state: 'reflecting',
    haloOpacity: 0.36,
    ringOpacity: 0.48,
    breathAmplitude: 0.04,
    breathingDurationMs: 2200,
    mouthVariant: 'flat',
    accentOverride: '#B9A6EE',
  },
  orchestrating: {
    state: 'orchestrating',
    haloOpacity: 0.44,
    ringOpacity: 0.65,
    breathAmplitude: 0.05,
    breathingDurationMs: 1600,
    mouthVariant: 'soft_o',
    accentOverride: '#7DA8F0',
  },
  listening: {
    state: 'listening',
    haloOpacity: 0.5,
    ringOpacity: 0.72,
    breathAmplitude: 0.055,
    breathingDurationMs: 1400,
    mouthVariant: 'soft_o',
    accentOverride: '#6FD3B2',
  },
  speaking: {
    state: 'speaking',
    haloOpacity: 0.54,
    ringOpacity: 0.8,
    breathAmplitude: 0.06,
    breathingDurationMs: 1200,
    mouthVariant: 'open',
    accentOverride: '#6DC6EC',
  },
  needs_approval: {
    state: 'needs_approval',
    haloOpacity: 0.48,
    ringOpacity: 0.78,
    breathAmplitude: 0.045,
    breathingDurationMs: 1800,
    mouthVariant: 'soft_o',
    accentOverride: '#F3D25B',
  },
  celebrating: {
    state: 'celebrating',
    haloOpacity: 0.56,
    ringOpacity: 0.75,
    breathAmplitude: 0.065,
    breathingDurationMs: 1100,
    mouthVariant: 'big_smile',
    accentOverride: '#F18DB0',
  },
  paused: {
    state: 'paused',
    haloOpacity: 0.1,
    ringOpacity: 0.0,
    breathAmplitude: 0.012,
    breathingDurationMs: 4600,
    mouthVariant: 'flat',
    accentOverride: null,
  },
};

export interface PresetDefaultVisual {
  readonly shape: DotShapeId;
  readonly color: PulseDotColorId;
  readonly eyes: DotEyeStyleId;
  readonly glasses: DotGlassesId;
  readonly accessory: DotAccessoryId;
}

export const ORB_PRESET_DEFAULTS: Readonly<Record<OrbPreset, PresetDefaultVisual>> = {
  aura: {
    shape: 'cloud',
    color: 'pearl',
    eyes: 'classic',
    glasses: 'none',
    accessory: 'none',
  },
  prism: {
    shape: 'triangle',
    color: 'butter',
    eyes: 'sleepy',
    glasses: 'round',
    accessory: 'bowtie',
  },
  solar: {
    shape: 'frog',
    color: 'matcha',
    eyes: 'curious',
    glasses: 'none',
    accessory: 'bowtie',
  },
  nebula: {
    shape: 'bunny',
    color: 'blush',
    eyes: 'happy',
    glasses: 'none',
    accessory: 'headphones',
  },
  monolith: {
    shape: 'pebble',
    color: 'sky',
    eyes: 'classic',
    glasses: 'none',
    accessory: 'beret',
  },
};

const SHAPE_ALIASES: Readonly<Record<string, DotShapeId>> = {
  pill: 'mochi',
  scallop: 'cookie',
};

const EYE_ALIASES: Readonly<Record<string, DotEyeStyleId>> = {
  wide: 'curious',
  calm: 'sleepy',
  sparkle: 'happy',
};

const GLASSES_ALIASES: Readonly<Record<string, DotGlassesId>> = {
  tinted: 'sun',
};

const ACCESSORY_ALIASES: Readonly<Record<string, DotAccessoryId>> = {
  halo: 'pompom',
};

const LEGACY_PRESET_ALIASES: Readonly<Record<string, OrbPreset>> = {
  aurora: 'aura',
  ocean: 'prism',
  sunset: 'solar',
  mint: 'nebula',
  mono: 'monolith',
};

export function normalizeDotShape(value: unknown, fallback: DotShapeId = 'cloud'): DotShapeId {
  if (typeof value !== 'string') return fallback;
  const key = value.trim().toLowerCase();
  if ((DOT_SHAPES as readonly string[]).includes(key)) {
    return key as DotShapeId;
  }
  return SHAPE_ALIASES[key] ?? fallback;
}

export function normalizeDotEyes(value: unknown, fallback: DotEyeStyleId = 'classic'): DotEyeStyleId {
  if (typeof value !== 'string') return fallback;
  const key = value.trim().toLowerCase();
  if ((DOT_EYE_STYLES as readonly string[]).includes(key)) {
    return key as DotEyeStyleId;
  }
  return EYE_ALIASES[key] ?? fallback;
}

export function normalizeDotGlasses(value: unknown, fallback: DotGlassesId = 'none'): DotGlassesId {
  if (typeof value !== 'string') return fallback;
  const key = value.trim().toLowerCase();
  if ((DOT_GLASSES as readonly string[]).includes(key)) {
    return key as DotGlassesId;
  }
  return GLASSES_ALIASES[key] ?? fallback;
}

export function normalizeDotAccessory(
  value: unknown,
  fallback: DotAccessoryId = 'none',
): DotAccessoryId {
  if (typeof value !== 'string') return fallback;
  const key = value.trim().toLowerCase();
  if ((DOT_ACCESSORIES as readonly string[]).includes(key)) {
    return key as DotAccessoryId;
  }
  return ACCESSORY_ALIASES[key] ?? fallback;
}

export function normalizeDotColor(
  value: unknown,
  fallback: PulseDotColorId = 'pearl',
): PulseDotColorId {
  if (typeof value !== 'string') return fallback;
  const key = value.trim().toLowerCase();
  if ((PULSE_DOT_COLORS as readonly string[]).includes(key)) {
    return key as PulseDotColorId;
  }
  return fallback;
}

export function normalizePulseSemanticState(value: unknown): PulseSemanticState {
  if (typeof value !== 'string') return 'idle';
  const key = value.trim().toLowerCase();
  if (key === 'sleeping') return 'paused';
  if ((PULSE_SEMANTIC_STATES as readonly string[]).includes(key)) {
    return key as PulseSemanticState;
  }
  return 'idle';
}

export interface ResolvedPulseAvatarVisual {
  readonly family: PulseAvatarFamily;
  readonly preset: PulseAvatarPreset;
  readonly shape: DotShapeId;
  readonly shapeSpec: ShapeSpec;
  readonly eyes: DotEyeStyleId;
  readonly eyeSpec: EyeStyleSpec;
  readonly glasses: DotGlassesId;
  readonly glassesSpec: GlassesSpec;
  readonly accessory: DotAccessoryId;
  readonly accessorySpec: AccessorySpec;
  readonly color: PulseDotColorId;
  readonly palette: DotColorPalette;
  readonly mascotSpec: MascotVisualSpec | null;
  readonly label: string;
}

/**
 * Pure visual resolver mapping Pulse `mascot_family`, `mascot_preset`, and `mascot_config`
 * into normalized geometry, facial features, eyewear, accessories, and color palette.
 */
export function resolvePulseAvatarVisual(
  family?: string | null,
  preset?: string | null,
  mascotConfig?: Readonly<Record<string, unknown>> | null,
): ResolvedPulseAvatarVisual {
  const normalizedPresetRaw = typeof preset === 'string' ? preset.trim().toLowerCase() : '';
  const isMascot =
    family === 'mascot' ||
    (family !== 'orb' && (PULSE_MASCOT_PRESETS as readonly string[]).includes(normalizedPresetRaw));

  if (isMascot) {
    const resolvedMascotPreset: MascotPreset = (
      PULSE_MASCOT_PRESETS as readonly string[]
    ).includes(normalizedPresetRaw)
      ? (normalizedPresetRaw as MascotPreset)
      : 'orin_glass';
    const mascotSpec = MASCOT_VISUAL_SPECS[resolvedMascotPreset];
    const color = normalizeDotColor(mascotConfig?.color, mascotSpec.defaultColor);
    const eyes = normalizeDotEyes(mascotConfig?.eyes, 'classic');
    const glasses = normalizeDotGlasses(mascotConfig?.glasses ?? mascotConfig?.eyewear, 'none');
    const accessory = normalizeDotAccessory(mascotConfig?.accessory, 'none');

    return {
      family: 'mascot',
      preset: resolvedMascotPreset,
      shape: 'orin',
      shapeSpec: {
        ...DOT_SHAPE_SPECS.orin,
        path: mascotSpec.bodyPath,
        eyeY: mascotSpec.eyeY,
        eyeSpread: mascotSpec.eyeSpread,
        mouthY: mascotSpec.mouthY,
      },
      eyes,
      eyeSpec: DOT_EYE_SPECS[eyes],
      glasses,
      glassesSpec: DOT_GLASSES_SPECS[glasses],
      accessory,
      accessorySpec: DOT_ACCESSORY_SPECS[accessory],
      color,
      palette: DOT_COLOR_PALETTES[color],
      mascotSpec,
      label: mascotSpec.label,
    };
  }

  const orbPresetCandidate = LEGACY_PRESET_ALIASES[normalizedPresetRaw] ?? normalizedPresetRaw;
  const resolvedOrbPreset: OrbPreset = (PULSE_ORB_PRESETS as readonly string[]).includes(
    orbPresetCandidate,
  )
    ? (orbPresetCandidate as OrbPreset)
    : 'aura';

  const defaults = ORB_PRESET_DEFAULTS[resolvedOrbPreset];
  const shape = normalizeDotShape(mascotConfig?.shape, defaults.shape);
  const color = normalizeDotColor(mascotConfig?.color, defaults.color);
  const eyes = normalizeDotEyes(mascotConfig?.eyes, defaults.eyes);
  const glasses = normalizeDotGlasses(
    mascotConfig?.glasses ?? mascotConfig?.eyewear,
    defaults.glasses,
  );
  const accessory = normalizeDotAccessory(mascotConfig?.accessory, defaults.accessory);

  return {
    family: 'orb',
    preset: resolvedOrbPreset,
    shape,
    shapeSpec: DOT_SHAPE_SPECS[shape],
    eyes,
    eyeSpec: DOT_EYE_SPECS[eyes],
    glasses,
    glassesSpec: DOT_GLASSES_SPECS[glasses],
    accessory,
    accessorySpec: DOT_ACCESSORY_SPECS[accessory],
    color,
    palette: DOT_COLOR_PALETTES[color],
    mascotSpec: null,
    label: `${resolvedOrbPreset} (${shape})`,
  };
}
