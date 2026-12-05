import {
  DOT_ACCESSORIES,
  DOT_ACCESSORY_SPECS,
  DOT_COLOR_PALETTES,
  DOT_EYE_SPECS,
  DOT_EYE_STYLES,
  DOT_GLASSES,
  DOT_GLASSES_SPECS,
  DOT_SHAPE_SPECS,
  DOT_SHAPES,
  MASCOT_VISUAL_SPECS,
  normalizeDotAccessory,
  normalizeDotEyes,
  normalizeDotGlasses,
  normalizeDotShape,
  normalizePulseSemanticState,
  ORB_PRESET_DEFAULTS,
  PULSE_DOT_COLORS,
  PULSE_MASCOT_PRESETS,
  PULSE_ORB_PRESETS,
  PULSE_SEMANTIC_STATES,
  PULSE_STATE_VISUAL_SPECS,
  resolvePulseAvatarVisual,
} from '../src/components/pulseAvatarPaths';

describe('pulseAvatarPaths modular Dots & Mascots geometry', () => {
  it('defines all 12 Dots shapes with valid SVG paths and facial anchors', () => {
    expect(DOT_SHAPES).toEqual([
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
    ]);
    expect(DOT_SHAPES).toHaveLength(12);

    for (const shape of DOT_SHAPES) {
      const spec = DOT_SHAPE_SPECS[shape];
      expect(spec.id).toBe(shape);
      expect(spec.path.startsWith('M ')).toBe(true);
      expect(spec.path.endsWith('Z')).toBe(true);
      expect(spec.eyeY).toBeGreaterThan(20);
      expect(spec.eyeSpread).toBeGreaterThan(8);
      expect(spec.mouthY).toBeGreaterThan(spec.eyeY);
    }

    // Aliases from frontend/backend geometry map cleanly
    expect(normalizeDotShape('pill')).toBe('mochi');
    expect(normalizeDotShape('scallop')).toBe('cookie');
  });

  it('defines all 5 eye styles, 5 glasses, 6 accessories, and 10 pastel colors', () => {
    expect(DOT_EYE_STYLES).toEqual(['classic', 'happy', 'curious', 'wink', 'sleepy']);
    expect(DOT_EYE_STYLES).toHaveLength(5);
    for (const eye of DOT_EYE_STYLES) {
      expect(DOT_EYE_SPECS[eye].id).toBe(eye);
      expect(DOT_EYE_SPECS[eye].radius).toBeGreaterThan(0);
    }
    expect(normalizeDotEyes('wide')).toBe('curious');
    expect(normalizeDotEyes('calm')).toBe('sleepy');

    expect(DOT_GLASSES).toEqual(['none', 'round', 'shades', 'monocle', 'sun']);
    expect(DOT_GLASSES).toHaveLength(5);
    for (const glasses of DOT_GLASSES) {
      expect(DOT_GLASSES_SPECS[glasses].id).toBe(glasses);
    }
    expect(normalizeDotGlasses('tinted')).toBe('sun');

    expect(DOT_ACCESSORIES).toEqual(['none', 'bowtie', 'headphones', 'beret', 'sprout', 'pompom']);
    expect(DOT_ACCESSORIES).toHaveLength(6);
    for (const acc of DOT_ACCESSORIES) {
      const spec = DOT_ACCESSORY_SPECS[acc];
      expect(spec.id).toBe(acc);
      const path = spec.buildPath(DOT_SHAPE_SPECS.cloud);
      if (acc === 'none') {
        expect(path).toBe('');
      } else {
        expect(path.startsWith('M ')).toBe(true);
      }
    }
    expect(normalizeDotAccessory('halo')).toBe('pompom');

    expect(PULSE_DOT_COLORS).toHaveLength(10);
    for (const color of PULSE_DOT_COLORS) {
      expect(DOT_COLOR_PALETTES[color].swatch).toMatch(/^#[0-9A-F]{6}$/i);
    }
  });

  it('defines all 5 orb preset defaults, 4 figurative mascots, and 9 semantic states', () => {
    expect(PULSE_ORB_PRESETS).toEqual(['aura', 'prism', 'solar', 'nebula', 'monolith']);
    expect(ORB_PRESET_DEFAULTS.aura.shape).toBe('cloud');
    expect(ORB_PRESET_DEFAULTS.prism.shape).toBe('triangle');
    expect(ORB_PRESET_DEFAULTS.solar.shape).toBe('frog');
    expect(ORB_PRESET_DEFAULTS.nebula.shape).toBe('bunny');
    expect(ORB_PRESET_DEFAULTS.monolith.shape).toBe('pebble');

    expect(PULSE_MASCOT_PRESETS).toEqual([
      'orin_glass',
      'orin_soft_3d',
      'spark_spirit',
      'pixel_companion',
    ]);
    for (const mascot of PULSE_MASCOT_PRESETS) {
      const spec = MASCOT_VISUAL_SPECS[mascot];
      expect(spec.bodyPath.startsWith('M ')).toBe(true);
      expect(spec.detailPath.startsWith('M ')).toBe(true);
    }

    expect(PULSE_SEMANTIC_STATES).toEqual([
      'idle',
      'observing',
      'reflecting',
      'orchestrating',
      'listening',
      'speaking',
      'needs_approval',
      'celebrating',
      'paused',
    ]);
    expect(PULSE_SEMANTIC_STATES).toHaveLength(9);
    for (const st of PULSE_SEMANTIC_STATES) {
      expect(PULSE_STATE_VISUAL_SPECS[st].state).toBe(st);
    }
    expect(normalizePulseSemanticState('sleeping')).toBe('paused');
    expect(normalizePulseSemanticState('unknown-state')).toBe('idle');
  });

  it('resolves orb defaults, mascot_config overrides, and figurative mascots', () => {
    const auraDefault = resolvePulseAvatarVisual('orb', 'aura');
    expect(auraDefault.family).toBe('orb');
    expect(auraDefault.shape).toBe('cloud');
    expect(auraDefault.color).toBe('pearl');
    expect(auraDefault.eyes).toBe('classic');
    expect(auraDefault.glasses).toBe('none');
    expect(auraDefault.accessory).toBe('none');
    expect(auraDefault.mascotSpec).toBeNull();

    const overridden = resolvePulseAvatarVisual('orb', 'nebula', {
      shape: 'cookie',
      eyes: 'wink',
      eyewear: 'tinted',
      accessory: 'sprout',
      color: 'mint',
    });
    expect(overridden.shape).toBe('cookie');
    expect(overridden.eyes).toBe('wink');
    expect(overridden.glasses).toBe('sun');
    expect(overridden.accessory).toBe('sprout');
    expect(overridden.color).toBe('mint');
    expect(overridden.palette).toEqual(DOT_COLOR_PALETTES.mint);

    const mascot = resolvePulseAvatarVisual('mascot', 'spark_spirit', {
      color: 'peach',
      glasses: 'monocle',
    });
    expect(mascot.family).toBe('mascot');
    expect(mascot.preset).toBe('spark_spirit');
    expect(mascot.mascotSpec?.id).toBe('spark_spirit');
    expect(mascot.color).toBe('peach');
    expect(mascot.glasses).toBe('monocle');
  });
});
