import React, { createContext, useContext, useMemo, useState } from 'react';
import { useColorScheme } from 'react-native';
import {
  buildThemeTokens,
  type ColorSchemeName,
  type GlassIntensity,
  type OrinThemeTokens,
  type ThemePreference,
} from './tokens';

export interface ThemeContextValue {
  readonly mode: ThemePreference;
  readonly resolvedScheme: ColorSchemeName;
  readonly glassIntensity: GlassIntensity;
  readonly tokens: OrinThemeTokens;
  readonly setMode: (next: ThemePreference) => void;
  readonly setGlassIntensity: (next: GlassIntensity) => void;
}

const ThemeContext = createContext<ThemeContextValue | null>(null);

export interface ThemeProviderProps {
  readonly initialMode?: ThemePreference;
  readonly initialGlassIntensity?: GlassIntensity;
  readonly children: React.ReactNode;
}

export function ThemeProvider({
  initialMode = 'system',
  initialGlassIntensity = 'standard',
  children,
}: ThemeProviderProps): React.ReactElement {
  const systemScheme = useColorScheme();
  const [mode, setMode] = useState<ThemePreference>(initialMode);
  const [glassIntensity, setGlassIntensity] = useState<GlassIntensity>(initialGlassIntensity);

  const resolvedScheme: ColorSchemeName =
    mode === 'system' ? (systemScheme === 'light' ? 'light' : 'dark') : mode;

  const value = useMemo<ThemeContextValue>(
    () => ({
      mode,
      resolvedScheme,
      glassIntensity,
      tokens: buildThemeTokens(resolvedScheme, glassIntensity),
      setMode,
      setGlassIntensity,
    }),
    [mode, resolvedScheme, glassIntensity],
  );

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme(): ThemeContextValue {
  const ctx = useContext(ThemeContext);
  if (!ctx) {
    return {
      mode: 'dark',
      resolvedScheme: 'dark',
      glassIntensity: 'standard',
      tokens: buildThemeTokens('dark', 'standard'),
      setMode: () => undefined,
      setGlassIntensity: () => undefined,
    };
  }
  return ctx;
}
