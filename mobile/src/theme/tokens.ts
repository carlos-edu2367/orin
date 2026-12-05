export type ColorSchemeName = 'dark' | 'light';
export type ThemePreference = 'system' | ColorSchemeName;
export type GlassIntensity = 'subtle' | 'standard' | 'vivid';

export const PULSE_DOT_COLORS = [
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
] as const;

export type PulseDotColorId = (typeof PULSE_DOT_COLORS)[number];

export interface DotColorPalette {
  readonly swatch: string;
  readonly top: string;
  readonly mid: string;
  readonly deep: string;
  readonly rim: string;
  readonly halo: string;
  readonly cheek: string;
  readonly feature: string;
  readonly ringSoft: string;
}

export const DOT_COLOR_PALETTES: Readonly<Record<PulseDotColorId, DotColorPalette>> = {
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
};

export interface SurfacePalette {
  readonly background: string;
  readonly backgroundElevated: string;
  readonly surface: string;
  readonly surfaceSubtle: string;
  readonly glassTint: string;
  readonly glassBorder: string;
  readonly glassSpecular: string;
  readonly glassShadow: string;
  readonly userBubble: string;
  readonly userBubbleText: string;
  readonly pulseBubble: string;
  readonly pulseBubbleText: string;
  readonly textPrimary: string;
  readonly textSecondary: string;
  readonly textMuted: string;
  readonly accent: string;
  readonly accentSoft: string;
  readonly accentContrast: string;
  readonly success: string;
  readonly warning: string;
  readonly danger: string;
  readonly taintBg: string;
  readonly taintBorder: string;
  readonly taintText: string;
  readonly divider: string;
}

export const DARK_PALETTE: SurfacePalette = {
  background: '#0B0D12',
  backgroundElevated: '#121620',
  surface: '#171C28',
  surfaceSubtle: '#1E2434',
  glassTint: 'rgba(26, 32, 48, 0.72)',
  glassBorder: 'rgba(255, 255, 255, 0.14)',
  glassSpecular: 'rgba(255, 255, 255, 0.22)',
  glassShadow: 'rgba(0, 0, 0, 0.45)',
  userBubble: '#273046',
  userBubbleText: '#F5F7FC',
  pulseBubble: 'rgba(255, 255, 255, 0.05)',
  pulseBubbleText: '#EEF1F8',
  textPrimary: '#F5F7FC',
  textSecondary: '#B9C1D4',
  textMuted: '#7E88A2',
  accent: '#8AB4F8',
  accentSoft: 'rgba(138, 180, 248, 0.18)',
  accentContrast: '#0B0D12',
  success: '#6FD3B2',
  warning: '#F3D25B',
  danger: '#F27D89',
  taintBg: 'rgba(243, 210, 91, 0.14)',
  taintBorder: 'rgba(243, 210, 91, 0.42)',
  taintText: '#FBE69E',
  divider: 'rgba(255, 255, 255, 0.08)',
};

export const LIGHT_PALETTE: SurfacePalette = {
  background: '#FBF8F3',
  backgroundElevated: '#F4EFE7',
  surface: '#FFFFFF',
  surfaceSubtle: '#F2EDE4',
  glassTint: 'rgba(255, 252, 247, 0.78)',
  glassBorder: 'rgba(34, 30, 26, 0.10)',
  glassSpecular: 'rgba(255, 255, 255, 0.85)',
  glassShadow: 'rgba(42, 34, 24, 0.10)',
  userBubble: '#EAE3D8',
  userBubbleText: '#1F1D1A',
  pulseBubble: 'rgba(255, 255, 255, 0.72)',
  pulseBubbleText: '#23201C',
  textPrimary: '#1F1D1A',
  textSecondary: '#58524A',
  textMuted: '#8B8378',
  accent: '#4F6FE8',
  accentSoft: 'rgba(79, 111, 232, 0.12)',
  accentContrast: '#FFFFFF',
  success: '#2B8E6C',
  warning: '#B58319',
  danger: '#C94455',
  taintBg: 'rgba(181, 131, 25, 0.12)',
  taintBorder: 'rgba(181, 131, 25, 0.36)',
  taintText: '#7D580B',
  divider: 'rgba(34, 30, 26, 0.08)',
};

export const SPACING = {
  xxs: 4,
  xs: 8,
  sm: 12,
  md: 16,
  lg: 20,
  xl: 24,
  xxl: 32,
  xxxl: 40,
} as const;

export const RADII = {
  sm: 10,
  md: 16,
  lg: 20,
  bubble: 22,
  card: 24,
  sheet: 28,
  pill: 999,
} as const;

export const TYPOGRAPHY = {
  fontFamilyRegular: 'System',
  fontFamilyMedium: 'System',
  fontFamilyBold: 'System',
  fontFamilyMono: 'monospace',
  size: {
    xs: 12,
    sm: 14,
    md: 16,
    lg: 18,
    xl: 22,
    xxl: 28,
    hero: 34,
  },
  lineHeight: {
    xs: 16,
    sm: 20,
    md: 24,
    lg: 26,
    xl: 30,
    xxl: 36,
    hero: 42,
  },
  weight: {
    regular: '400' as const,
    medium: '500' as const,
    semibold: '600' as const,
    bold: '700' as const,
  },
} as const;

export const GLASS_INTENSITY_FACTOR: Readonly<Record<GlassIntensity, number>> = {
  subtle: 0.55,
  standard: 1.0,
  vivid: 1.35,
};

export interface OrinThemeTokens {
  readonly scheme: ColorSchemeName;
  readonly colors: SurfacePalette;
  readonly dots: Readonly<Record<PulseDotColorId, DotColorPalette>>;
  readonly spacing: typeof SPACING;
  readonly radii: typeof RADII;
  readonly typography: typeof TYPOGRAPHY;
  readonly glassIntensity: GlassIntensity;
  readonly glassFactor: number;
}

export function buildThemeTokens(
  scheme: ColorSchemeName,
  glassIntensity: GlassIntensity = 'standard',
): OrinThemeTokens {
  return {
    scheme,
    colors: scheme === 'dark' ? DARK_PALETTE : LIGHT_PALETTE,
    dots: DOT_COLOR_PALETTES,
    spacing: SPACING,
    radii: RADII,
    typography: TYPOGRAPHY,
    glassIntensity,
    glassFactor: GLASS_INTENSITY_FACTOR[glassIntensity],
  };
}
