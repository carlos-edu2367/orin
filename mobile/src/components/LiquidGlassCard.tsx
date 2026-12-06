import React, { useMemo, useState } from 'react';
import {
  StyleSheet,
  View,
  type LayoutChangeEvent,
  type StyleProp,
  type ViewStyle,
} from 'react-native';
import { Canvas, Fill, Shader } from '@shopify/react-native-skia';
import { compileLiquidGlassEffect } from '../theme/liquidGlassShader';
import { useTheme } from '../theme/ThemeContext';
import { GLASS_INTENSITY_FACTOR, type GlassIntensity } from '../theme/tokens';

export interface LiquidGlassCardProps {
  readonly children: React.ReactNode;
  readonly style?: StyleProp<ViewStyle>;
  readonly contentStyle?: StyleProp<ViewStyle>;
  readonly radius?: number;
  readonly intensityOverride?: GlassIntensity;
  readonly elevated?: boolean;
  /** Disable Skia Shader canvas (recommended inside Android Modals to prevent surface deadlocks). */
  readonly useShader?: boolean;
  readonly testID?: string;
  readonly accessibilityLabel?: string;
}

type RgbaTuple = readonly [number, number, number, number];

function parseColorToRgba(input: string, fallback: RgbaTuple): RgbaTuple {
  const trimmed = input.trim();
  const rgbaMatch =
    /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9.]+))?\s*\)$/i.exec(
      trimmed,
    );
  if (rgbaMatch) {
    const r = Math.min(255, Number.parseInt(rgbaMatch[1], 10)) / 255;
    const g = Math.min(255, Number.parseInt(rgbaMatch[2], 10)) / 255;
    const b = Math.min(255, Number.parseInt(rgbaMatch[3], 10)) / 255;
    const a = rgbaMatch[4] !== undefined ? Math.min(1, Math.max(0, Number.parseFloat(rgbaMatch[4]))) : 1;
    return [r, g, b, a];
  }
  const hexMatch = /^#([0-9a-f]{6})$/i.exec(trimmed);
  if (hexMatch) {
    const hex = hexMatch[1];
    return [
      Number.parseInt(hex.slice(0, 2), 16) / 255,
      Number.parseInt(hex.slice(2, 4), 16) / 255,
      Number.parseInt(hex.slice(4, 6), 16) / 255,
      1,
    ];
  }
  return fallback;
}

export function LiquidGlassCard({
  children,
  style,
  contentStyle,
  radius,
  intensityOverride,
  elevated = false,
  useShader = true,
  testID,
  accessibilityLabel,
}: LiquidGlassCardProps): React.ReactElement {
  const { resolvedScheme, glassIntensity, tokens } = useTheme();
  const [size, setSize] = useState<{ width: number; height: number }>({ width: 320, height: 120 });

  const effectiveRadius = radius ?? tokens.radii.card;
  const effectiveIntensity = intensityOverride ?? glassIntensity;
  const intensityFactor = GLASS_INTENSITY_FACTOR[effectiveIntensity];

  const shaderEffect = useMemo(
    () => (useShader ? compileLiquidGlassEffect() : null),
    [useShader],
  );

  const uniforms = useMemo(() => {
    const fallbackTint: RgbaTuple =
      resolvedScheme === 'dark' ? [0.1, 0.125, 0.19, 0.72] : [1.0, 0.99, 0.97, 0.78];
    const fallbackBorder: RgbaTuple =
      resolvedScheme === 'dark' ? [1, 1, 1, 0.14] : [0.13, 0.12, 0.1, 0.1];
    const fallbackSpecular: RgbaTuple =
      resolvedScheme === 'dark' ? [1, 1, 1, 0.22] : [1, 1, 1, 0.85];

    return {
      iResolution: [Math.max(1, size.width), Math.max(1, size.height)],
      iRadius: effectiveRadius,
      iIntensity: intensityFactor,
      iTint: parseColorToRgba(tokens.colors.glassTint, fallbackTint),
      iBorderTint: parseColorToRgba(tokens.colors.glassBorder, fallbackBorder),
      iSpecularTint: parseColorToRgba(tokens.colors.glassSpecular, fallbackSpecular),
    };
  }, [
    effectiveRadius,
    intensityFactor,
    resolvedScheme,
    size.height,
    size.width,
    tokens.colors.glassBorder,
    tokens.colors.glassSpecular,
    tokens.colors.glassTint,
  ]);

  const handleLayout = (event: LayoutChangeEvent) => {
    const width = Math.round(event.nativeEvent.layout.width);
    const height = Math.round(event.nativeEvent.layout.height);
    if (width > 0 && height > 0 && (width !== size.width || height !== size.height)) {
      setSize({ width, height });
    }
  };

  return (
    <View
      testID={testID}
      accessibilityLabel={accessibilityLabel}
      onLayout={handleLayout}
      style={[
        styles.container,
        {
          borderRadius: effectiveRadius,
          backgroundColor: tokens.colors.glassTint,
          borderColor: tokens.colors.glassBorder,
          shadowColor: tokens.colors.glassShadow,
        },
        elevated ? styles.elevated : null,
        style,
      ]}
    >
      {shaderEffect ? (
        <View style={styles.shaderLayer} pointerEvents="none">
          <Canvas style={StyleSheet.absoluteFillObject}>
            <Fill>
              <Shader source={shaderEffect} uniforms={uniforms} />
            </Fill>
          </Canvas>
        </View>
      ) : (
        <>
          <View
            pointerEvents="none"
            style={[
              styles.fallbackSheen,
              {
                borderTopLeftRadius: effectiveRadius,
                borderTopRightRadius: effectiveRadius,
                backgroundColor: tokens.colors.glassSpecular,
                opacity: resolvedScheme === 'dark' ? 0.09 * intensityFactor : 0.36 * intensityFactor,
              },
            ]}
          />
          <View
            pointerEvents="none"
            style={[
              styles.specularHairline,
              {
                left: Math.min(effectiveRadius, 18),
                right: Math.min(effectiveRadius, 18),
                backgroundColor: tokens.colors.glassSpecular,
                opacity: resolvedScheme === 'dark' ? 0.28 : 0.72,
              },
            ]}
          />
        </>
      )}
      <View style={[styles.content, contentStyle]}>{children}</View>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    position: 'relative',
    overflow: 'hidden',
    borderWidth: 1,
  },
  elevated: {
    shadowOffset: { width: 0, height: 10 },
    shadowOpacity: 0.24,
    shadowRadius: 24,
    elevation: 6,
  },
  shaderLayer: {
    ...StyleSheet.absoluteFillObject,
  },
  fallbackSheen: {
    position: 'absolute',
    top: 0,
    left: 0,
    right: 0,
    height: 18,
  },
  specularHairline: {
    position: 'absolute',
    top: 0,
    height: 1,
  },
  content: {
    position: 'relative',
  },
});
