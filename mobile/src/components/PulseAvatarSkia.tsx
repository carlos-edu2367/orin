import React, { useEffect, useMemo } from 'react';
import { StyleSheet, View } from 'react-native';
import {
  Canvas,
  Circle,
  Group,
  LinearGradient,
  Path,
  RadialGradient,
  RoundedRect,
  vec,
} from '@shopify/react-native-skia';
import Animated, {
  Easing,
  useAnimatedStyle,
  useSharedValue,
  withRepeat,
  withSequence,
  withSpring,
  withTiming,
} from 'react-native-reanimated';
import {
  normalizePulseSemanticState,
  PULSE_STATE_VISUAL_SPECS,
  resolvePulseAvatarVisual,
  type PulseAvatarFamily,
  type PulseSemanticState,
} from './pulseAvatarPaths';

export interface PulseAvatarSkiaProps {
  readonly family?: PulseAvatarFamily | string | null;
  readonly preset?: string | null;
  readonly mascotConfig?: Readonly<Record<string, unknown>> | null;
  readonly state?: PulseSemanticState | string | null;
  readonly size?: number;
  readonly audioLevel?: number;
  readonly name?: string;
  readonly accessibilityLabel?: string;
  readonly testID?: string;
}

function clampAudio(level?: number): number {
  if (typeof level !== 'number' || !Number.isFinite(level)) return 0;
  return Math.max(0, Math.min(1, level));
}

function buildArcPath(cx: number, cy: number, rx: number, ry: number, upward: boolean): string {
  const controlY = upward ? cy - ry : cy + ry;
  return `M ${cx - rx} ${cy} Q ${cx} ${controlY}, ${cx + rx} ${cy}`;
}

function buildMouthPath(
  mouthY: number,
  variant: 'smile' | 'open' | 'soft_o' | 'flat' | 'big_smile',
  audioBoost: number,
): string {
  if (variant === 'open') {
    const height = 4 + audioBoost * 5;
    return `M 54 ${mouthY} Q 60 ${mouthY + height + 2}, 66 ${mouthY} Q 60 ${mouthY - 2}, 54 ${mouthY} Z`;
  }
  if (variant === 'big_smile') {
    return `M 52 ${mouthY - 1} Q 60 ${mouthY + 8}, 68 ${mouthY - 1}`;
  }
  if (variant === 'soft_o') {
    return `M 56 ${mouthY} Q 60 ${mouthY + 4 + audioBoost * 2}, 64 ${mouthY} Q 60 ${mouthY - 2}, 56 ${mouthY} Z`;
  }
  if (variant === 'flat') {
    return `M 55 ${mouthY + 1} L 65 ${mouthY + 1}`;
  }
  return `M 54 ${mouthY} Q 60 ${mouthY + 5}, 66 ${mouthY}`;
}

export function PulseAvatarSkia({
  family = 'orb',
  preset = 'aura',
  mascotConfig,
  state = 'idle',
  size = 56,
  audioLevel = 0,
  name,
  accessibilityLabel,
  testID = 'pulse-avatar-skia',
}: PulseAvatarSkiaProps): React.ReactElement {
  const normalizedSize = Number.isFinite(size) && size > 0 ? size : 56;
  const clampedAudio = clampAudio(audioLevel);
  const semanticState = normalizePulseSemanticState(state);
  const stateSpec = PULSE_STATE_VISUAL_SPECS[semanticState];

  const visual = useMemo(
    () => resolvePulseAvatarVisual(family, preset, mascotConfig),
    [family, preset, mascotConfig],
  );

  const breath = useSharedValue(1);
  const blink = useSharedValue(1);
  const audioScale = useSharedValue(1);

  useEffect(() => {
    breath.value = withRepeat(
      withSequence(
        withTiming(1 + stateSpec.breathAmplitude, {
          duration: stateSpec.breathingDurationMs / 2,
          easing: Easing.inOut(Easing.ease),
        }),
        withTiming(1 - stateSpec.breathAmplitude * 0.5, {
          duration: stateSpec.breathingDurationMs / 2,
          easing: Easing.inOut(Easing.ease),
        }),
      ),
      -1,
      true,
    );
  }, [breath, stateSpec.breathAmplitude, stateSpec.breathingDurationMs]);

  useEffect(() => {
    if (semanticState === 'paused') {
      blink.value = 0.2;
      return;
    }
    blink.value = withRepeat(
      withSequence(
        withTiming(1, { duration: 3400 }),
        withTiming(0.12, { duration: 90 }),
        withTiming(1, { duration: 110 }),
      ),
      -1,
      false,
    );
  }, [blink, semanticState]);

  useEffect(() => {
    audioScale.value = withSpring(1 + clampedAudio * 0.14);
  }, [audioScale, clampedAudio]);

  const animatedContainerStyle = useAnimatedStyle(() => ({
    transform: [{ scale: breath.value * audioScale.value }],
  }));

  const scaleFactor = normalizedSize / 120;
  const { shapeSpec, eyeSpec, glassesSpec, accessorySpec, palette, mascotSpec } = visual;
  const leftEyeX = 60 - shapeSpec.eyeSpread;
  const rightEyeX = 60 + shapeSpec.eyeSpread;
  const eyeY = shapeSpec.eyeY;
  const haloColor = stateSpec.accentOverride ?? palette.halo;
  const accessoryPath = accessorySpec.buildPath(shapeSpec);
  const mouthPath = buildMouthPath(shapeSpec.mouthY, stateSpec.mouthVariant, clampedAudio);

  const computedLabel =
    accessibilityLabel ?? (name ? `${name} (${semanticState})` : `Pulse avatar (${visual.label})`);

  const renderSingleEye = (cx: number, eyeType: 'dot' | 'arc_up' | 'arc_down' | 'wide_dot') => {
    if (semanticState === 'paused' || eyeType === 'arc_down') {
      return (
        <Path
          path={buildArcPath(cx, eyeY, eyeSpec.radius + 0.6, 2.8, false)}
          color={palette.feature}
          style="stroke"
          strokeWidth={2.4}
          strokeCap="round"
        />
      );
    }
    if (eyeType === 'arc_up' || semanticState === 'celebrating') {
      return (
        <Path
          path={buildArcPath(cx, eyeY + 1, eyeSpec.radius + 0.8, 3.6, true)}
          color={palette.feature}
          style="stroke"
          strokeWidth={2.5}
          strokeCap="round"
        />
      );
    }
    const r = eyeType === 'wide_dot' ? eyeSpec.radius : eyeSpec.radius;
    return (
      <Group>
        <Circle cx={cx} cy={eyeY} r={r} color={palette.feature} />
        {eyeSpec.hasSparkle ? (
          <Circle cx={cx - r * 0.34} cy={eyeY - r * 0.34} r={Math.max(1.1, r * 0.32)} color="#FFFFFF" />
        ) : null}
      </Group>
    );
  };

  return (
    <View
      testID={testID}
      accessible
      accessibilityRole="image"
      accessibilityLabel={computedLabel}
      style={[styles.wrapper, { width: normalizedSize, height: normalizedSize }]}
    >
      <Animated.View style={[styles.animatedFill, animatedContainerStyle]}>
        <Canvas style={{ width: normalizedSize, height: normalizedSize }}>
          <Group transform={[{ scale: scaleFactor }]}>
            {/* Ambient halo */}
            <Circle cx={60} cy={60} r={52 + clampedAudio * 5} opacity={stateSpec.haloOpacity}>
              <RadialGradient
                c={vec(60, 60)}
                r={54}
                colors={[haloColor, 'rgba(0, 0, 0, 0)']}
              />
            </Circle>

            {/* Semantic status ring */}
            {stateSpec.ringOpacity > 0 ? (
              <Circle
                cx={60}
                cy={60}
                r={53}
                style="stroke"
                strokeWidth={2.4 + clampedAudio * 2}
                color={haloColor}
                opacity={stateSpec.ringOpacity}
              />
            ) : null}

            {/* Headphones band behind silhouette */}
            {accessorySpec.id === 'headphones' && accessoryPath ? (
              <Group>
                <Path
                  path={accessoryPath}
                  style="stroke"
                  strokeWidth={4.5}
                  strokeCap="round"
                  color={accessorySpec.accentColor}
                />
                <RoundedRect
                  x={60 - shapeSpec.earSpanX - 8}
                  y={eyeY - 7}
                  width={9}
                  height={16}
                  r={4.5}
                  color={accessorySpec.accentColor}
                />
                <RoundedRect
                  x={60 + shapeSpec.earSpanX - 1}
                  y={eyeY - 7}
                  width={9}
                  height={16}
                  r={4.5}
                  color={accessorySpec.accentColor}
                />
              </Group>
            ) : null}

            {/* Primary Dots or Mascot silhouette */}
            <Path path={shapeSpec.path}>
              <LinearGradient
                start={vec(36, 20)}
                end={vec(88, 100)}
                colors={[palette.top, palette.mid, palette.deep]}
              />
            </Path>

            {/* Glass rim stroke */}
            <Path
              path={shapeSpec.path}
              style="stroke"
              strokeWidth={1.6}
              color={palette.rim}
              opacity={0.72}
            />

            {/* Mascot internal accent sheen */}
            {mascotSpec ? (
              <Path path={mascotSpec.detailPath} color={palette.rim} opacity={0.34} />
            ) : null}

            {/* Soft specular highlight */}
            <Circle
              cx={shapeSpec.specCx}
              cy={shapeSpec.specCy}
              r={8.5}
              color="#FFFFFF"
              opacity={0.38}
            />

            {/* Rosy cheeks */}
            <Circle cx={leftEyeX - 5} cy={shapeSpec.cheekY} r={4.2} color={palette.cheek} opacity={0.42} />
            <Circle cx={rightEyeX + 5} cy={shapeSpec.cheekY} r={4.2} color={palette.cheek} opacity={0.42} />

            {/* Eyes */}
            {renderSingleEye(leftEyeX, eyeSpec.leftType)}
            {renderSingleEye(rightEyeX, eyeSpec.rightType)}

            {/* Mouth */}
            <Path
              path={mouthPath}
              color={palette.feature}
              style={
                stateSpec.mouthVariant === 'open' || stateSpec.mouthVariant === 'soft_o'
                  ? 'fill'
                  : 'stroke'
              }
              strokeWidth={2.2}
              strokeCap="round"
            />

            {/* Glasses */}
            {glassesSpec.id !== 'none' ? (
              <Group>
                {!glassesSpec.singleLens ? (
                  <>
                    <Circle
                      cx={leftEyeX}
                      cy={eyeY}
                      r={glassesSpec.lensRadius}
                      color={glassesSpec.tintColor}
                      opacity={glassesSpec.lensOpacity}
                    />
                    <Circle
                      cx={leftEyeX}
                      cy={eyeY}
                      r={glassesSpec.lensRadius}
                      style="stroke"
                      strokeWidth={glassesSpec.strokeWidth}
                      color={palette.feature}
                    />
                    <Path
                      path={`M ${leftEyeX + glassesSpec.lensRadius} ${eyeY} L ${rightEyeX - glassesSpec.lensRadius} ${eyeY}`}
                      style="stroke"
                      strokeWidth={2}
                      color={palette.feature}
                    />
                  </>
                ) : null}
                <Circle
                  cx={rightEyeX}
                  cy={eyeY}
                  r={glassesSpec.lensRadius}
                  color={glassesSpec.tintColor}
                  opacity={glassesSpec.lensOpacity}
                />
                <Circle
                  cx={rightEyeX}
                  cy={eyeY}
                  r={glassesSpec.lensRadius}
                  style="stroke"
                  strokeWidth={glassesSpec.strokeWidth}
                  color={palette.feature}
                />
              </Group>
            ) : null}

            {/* Top or bottom accessories */}
            {accessorySpec.id !== 'none' && accessorySpec.id !== 'headphones' && accessoryPath ? (
              <Path
                path={accessoryPath}
                color={accessorySpec.accentColor}
                style={accessorySpec.id === 'sprout' ? 'stroke' : 'fill'}
                strokeWidth={2.6}
                strokeCap="round"
              />
            ) : null}
          </Group>
        </Canvas>
      </Animated.View>
    </View>
  );
}

const styles = StyleSheet.create({
  wrapper: {
    alignItems: 'center',
    justifyContent: 'center',
  },
  animatedFill: {
    width: '100%',
    height: '100%',
    alignItems: 'center',
    justifyContent: 'center',
  },
});
