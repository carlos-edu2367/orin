import React, { useEffect, useMemo } from 'react';
import { StyleSheet, View } from 'react-native';
import {
  Canvas,
  Circle,
  Group,
  Path,
  RadialGradient,
  RoundedRect,
  vec,
} from '@shopify/react-native-skia';
import Animated, {
  Easing,
  useAnimatedStyle,
  useDerivedValue,
  useSharedValue,
  withDelay,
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
  readonly animated?: boolean;
}

const BLINK_HOLD_MS = 4600;
const BLINK_CLOSE_MS = 75;
const BLINK_OPEN_MS = 85;

function clampAudio(level?: number): number {
  if (typeof level !== 'number' || !Number.isFinite(level)) return 0;
  return Math.max(0, Math.min(1, level));
}

function buildArcPath(cx: number, cy: number, rx: number, ry: number, upward: boolean): string {
  const controlY = upward ? cy - ry : cy + ry;
  return `M ${cx - rx} ${cy} Q ${cx} ${controlY}, ${cx + rx} ${cy}`;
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
  animated = true,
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
  const driftY = useSharedValue(0);
  const tiltDeg = useSharedValue(0);
  const orbitDeg = useSharedValue(0);
  const audioScale = useSharedValue(1);
  const blinkScaleY = useSharedValue(1);

  const isPaused = semanticState === 'paused';
  const isListening = semanticState === 'listening';
  const isSpeaking = semanticState === 'speaking';
  const isActiveVoice = isListening || isSpeaking;
  const isOrchestrating = semanticState === 'orchestrating';
  const isCelebrating = semanticState === 'celebrating';

  // GPU UI-thread natural blinking loop mirroring Desktop `pulse-avatar-blink` (~5s cadence)
  useEffect(() => {
    if (!animated || isPaused || isCelebrating) {
      blinkScaleY.value = 1;
      return;
    }

    blinkScaleY.value = withRepeat(
      withSequence(
        withDelay(
          BLINK_HOLD_MS,
          withTiming(0.12, {
            duration: BLINK_CLOSE_MS,
            easing: Easing.inOut(Easing.ease),
          }),
        ),
        withTiming(1, {
          duration: BLINK_OPEN_MS,
          easing: Easing.inOut(Easing.ease),
        }),
      ),
      -1,
      false,
    );
  }, [animated, blinkScaleY, isCelebrating, isPaused]);

  const blinkTransform = useDerivedValue(() => [{ scaleY: blinkScaleY.value }]);

  useEffect(() => {
    if (!animated || isPaused) {
      breath.value = 1;
      driftY.value = 0;
      tiltDeg.value = 0;
      orbitDeg.value = 0;
      return;
    }

    const halfBreathMs = Math.max(450, Math.round(stateSpec.breathingDurationMs / 2));
    breath.value = withRepeat(
      withSequence(
        withTiming(1 + stateSpec.breathAmplitude, {
          duration: halfBreathMs,
          easing: Easing.inOut(Easing.ease),
        }),
        withTiming(1 - stateSpec.breathAmplitude * 0.45, {
          duration: halfBreathMs,
          easing: Easing.inOut(Easing.ease),
        }),
      ),
      -1,
      true,
    );

    const floatAmp = isCelebrating ? 4.2 : isActiveVoice ? 3.0 : 2.5;
    const floatHalfMs = isCelebrating ? 550 : isActiveVoice ? 1100 : 2300;
    driftY.value = withRepeat(
      withSequence(
        withTiming(-floatAmp, {
          duration: floatHalfMs,
          easing: Easing.inOut(Easing.ease),
        }),
        withTiming(floatAmp * 0.2, {
          duration: floatHalfMs,
          easing: Easing.inOut(Easing.ease),
        }),
      ),
      -1,
      true,
    );

    if (isOrchestrating || isCelebrating) {
      const angleAmp = isCelebrating ? 3.5 : 2.0;
      tiltDeg.value = withRepeat(
        withSequence(
          withTiming(angleAmp, { duration: 1400, easing: Easing.inOut(Easing.ease) }),
          withTiming(-angleAmp, { duration: 1400, easing: Easing.inOut(Easing.ease) }),
        ),
        -1,
        true,
      );
    } else {
      tiltDeg.value = withTiming(0, { duration: 320 });
    }

    if (isOrchestrating) {
      orbitDeg.value = 0;
      orbitDeg.value = withRepeat(
        withTiming(360, {
          duration: 4200,
          easing: Easing.linear,
        }),
        -1,
        false,
      );
    } else {
      orbitDeg.value = 0;
    }
  }, [
    animated,
    breath,
    driftY,
    isActiveVoice,
    isCelebrating,
    isOrchestrating,
    isPaused,
    orbitDeg,
    stateSpec.breathAmplitude,
    stateSpec.breathingDurationMs,
    tiltDeg,
  ]);

  useEffect(() => {
    audioScale.value = withSpring(1 + clampedAudio * 0.14);
  }, [audioScale, clampedAudio]);

  const animatedContainerStyle = useAnimatedStyle(() => ({
    transform: [
      { translateY: driftY.value },
      { rotate: `${tiltDeg.value}deg` },
      { scale: breath.value * audioScale.value },
    ],
  }));

  const animatedOrbitStyle = useAnimatedStyle(() => ({
    transform: [{ rotate: `${orbitDeg.value}deg` }],
  }));

  const scaleFactor = normalizedSize / 120;
  const { shapeSpec, eyeSpec, glassesSpec, accessorySpec, palette, mascotSpec } = visual;
  const leftEyeX = 60 - shapeSpec.eyeSpread;
  const rightEyeX = 60 + shapeSpec.eyeSpread;
  const eyeY = shapeSpec.eyeY;
  const mouthY = shapeSpec.mouthY;
  const cheekOffset = shapeSpec.eyeSpread + 7.5;
  const haloColor = stateSpec.accentOverride ?? palette.halo;
  const accessoryPath = accessorySpec.buildPath(shapeSpec);

  // Subtle gaze shift matching Desktop `OrbAvatar.tsx`
  const gazeShiftX =
    semanticState === 'observing'
      ? 2.2
      : semanticState === 'reflecting'
        ? -1.6
        : semanticState === 'orchestrating'
          ? 1.2
          : 0;
  const gazeShiftY =
    semanticState === 'reflecting'
      ? -1.8
      : semanticState === 'needs_approval'
        ? -1.0
        : isListening
          ? -0.6
          : 0;

  const computedLabel =
    accessibilityLabel ?? (name ? `${name} (${semanticState})` : `Pulse avatar (${visual.label})`);

  const renderSingleEye = (cx: number, eyeType: 'dot' | 'arc_up' | 'arc_down' | 'wide_dot') => {
    const lx = cx + gazeShiftX;
    const cy = eyeY + gazeShiftY;

    if (isPaused || eyeType === 'arc_down') {
      return (
        <Path
          path={buildArcPath(lx, cy, 4.8, 4.0, false)}
          color={palette.feature}
          style="stroke"
          strokeWidth={2.3}
          strokeCap="round"
        />
      );
    }

    if (eyeType === 'arc_up' || isCelebrating) {
      return (
        <Path
          path={buildArcPath(lx, cy + 1.5, 5.0, 5.0, true)}
          color={palette.feature}
          style="stroke"
          strokeWidth={2.5}
          strokeCap="round"
        />
      );
    }

    if (eyeType === 'wide_dot') {
      const outerR = isListening ? 7.6 : 7.0;
      const pupilR = isListening ? 4.3 : 3.9;
      return (
        <Group>
          <Circle cx={cx} cy={eyeY} r={outerR} color="#FFFFFF" />
          <Circle cx={cx} cy={eyeY} r={outerR} style="stroke" strokeWidth={1} color={palette.feature} opacity={0.14} />
          <Circle cx={lx} cy={cy} r={pupilR} color={palette.feature} />
          <Circle cx={lx - 1.3} cy={cy - 1.4} r={1.4} color="#FFFFFF" opacity={0.92} />
        </Group>
      );
    }

    // Classic Desktop Orin/Dots tilted vertical oval eye + specular catchlight
    const eyeRx = 3.7;
    const eyeRy = isListening ? 6.6 : isSpeaking ? 6.0 : 5.8;
    return (
      <Group
        origin={vec(lx, cy)}
        transform={[{ rotate: -0.087 }]} // -5 degrees, exact match to Desktop OrbAvatar
      >
        <RoundedRect
          x={lx - eyeRx}
          y={cy - eyeRy}
          width={eyeRx * 2}
          height={eyeRy * 2}
          r={eyeRx}
          color={palette.feature}
        />
        <Circle cx={lx - 1.0} cy={cy - 2.0} r={1.15} color="#FFFFFF" opacity={0.72} />
      </Group>
    );
  };

  const mouthOpenRy = 2.6 + clampedAudio * 3.4;

  return (
    <View
      testID={testID}
      accessible
      accessibilityRole="image"
      accessibilityLabel={computedLabel}
      style={[styles.wrapper, { width: normalizedSize, height: normalizedSize }]}
    >
      {/* Orchestrating orbital satellites only (no persistent outer circle in idle!) */}
      {animated && isOrchestrating ? (
        <Animated.View
          pointerEvents="none"
          style={[
            styles.orbitLayer,
            {
              width: normalizedSize * 1.12,
              height: normalizedSize * 1.12,
              borderRadius: (normalizedSize * 1.12) / 2,
            },
            animatedOrbitStyle,
          ]}
        >
          <View
            style={[
              styles.orbitSatellite,
              {
                width: Math.max(4, normalizedSize * 0.08),
                height: Math.max(4, normalizedSize * 0.08),
                borderRadius: Math.max(2, normalizedSize * 0.04),
                backgroundColor: haloColor,
                top: -Math.max(2, normalizedSize * 0.04),
              },
            ]}
          />
          <View
            style={[
              styles.orbitSatellite,
              {
                width: Math.max(3, normalizedSize * 0.06),
                height: Math.max(3, normalizedSize * 0.06),
                borderRadius: Math.max(2, normalizedSize * 0.03),
                backgroundColor: palette.rim,
                bottom: -Math.max(2, normalizedSize * 0.03),
              },
            ]}
          />
        </Animated.View>
      ) : null}

      <Animated.View style={[styles.animatedFill, animatedContainerStyle]}>
        <Canvas style={{ width: normalizedSize, height: normalizedSize }}>
          <Group transform={[{ scale: scaleFactor }]} opacity={isPaused ? 0.62 : 1}>
            {/* Subtle grounded shadow matching Desktop OrbAvatar */}
            <RoundedRect
              x={36}
              y={100.5}
              width={48}
              height={7}
              r={3.5}
              color="rgba(0, 0, 0, 0.22)"
              opacity={isPaused ? 0.2 : 0.4}
            />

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

            {/* Primary Dots or Mascot plush silhouette with Desktop-faithful 3D RadialGradient */}
            <Path path={shapeSpec.path}>
              <RadialGradient
                c={vec(44, 34)}
                r={68}
                colors={[palette.top, palette.mid, palette.deep]}
                positions={[0, 0.54, 1]}
              />
            </Path>

            {/* Soft rim outline matching Desktop glass-rim */}
            <Path
              path={shapeSpec.path}
              style="stroke"
              strokeWidth={1.25}
              color={palette.rim}
              opacity={0.7}
            />

            {/* Mascot internal accent sheen */}
            {mascotSpec ? (
              <Path path={mascotSpec.detailPath} color={palette.rim} opacity={0.34} />
            ) : null}

            {/* Pillowy rotated specular highlight matching Desktop OrbAvatar */}
            <Group
              origin={vec(shapeSpec.specCx, shapeSpec.specCy)}
              transform={[{ rotate: -0.453 }]} // -26 degrees
            >
              <RoundedRect
                x={shapeSpec.specCx - 16}
                y={shapeSpec.specCy - 9}
                width={32}
                height={18}
                r={9}
                opacity={0.44}
              >
                <RadialGradient
                  c={vec(shapeSpec.specCx, shapeSpec.specCy)}
                  r={16}
                  colors={['rgba(255, 255, 255, 0.85)', 'rgba(255, 255, 255, 0)']}
                />
              </RoundedRect>
            </Group>

            {/* Subtle oval rosy cheeks matching Desktop OrbAvatar */}
            <Group opacity={isPaused ? 0.14 : 0.32}>
              <RoundedRect
                x={60 - cheekOffset - 5.2}
                y={shapeSpec.cheekY - 3}
                width={10.4}
                height={6}
                r={3}
                color={palette.cheek}
              />
              <RoundedRect
                x={60 + cheekOffset - 5.2}
                y={shapeSpec.cheekY - 3}
                width={10.4}
                height={6}
                r={3}
                color={palette.cheek}
              />
            </Group>

            {/* Eyes (with GPU-driven Desktop-faithful scaleY blink) */}
            <Group origin={vec(60, eyeY + gazeShiftY)} transform={blinkTransform}>
              {renderSingleEye(leftEyeX, eyeSpec.leftType)}
              {renderSingleEye(rightEyeX, eyeSpec.rightType)}
            </Group>

            {/* Mouth matching Desktop OrbAvatar delicate expressions */}
            {isSpeaking ? (
              <RoundedRect
                x={60 - 3.8}
                y={mouthY + 0.5 - mouthOpenRy}
                width={7.6}
                height={mouthOpenRy * 2}
                r={3.8}
                color={palette.feature}
                opacity={0.88}
              />
            ) : semanticState === 'needs_approval' ? (
              <Circle
                cx={60}
                cy={mouthY + 0.5}
                r={2.4}
                style="stroke"
                strokeWidth={1.9}
                color={palette.feature}
              />
            ) : isCelebrating ? (
              <Path
                path={`M 54.5 ${mouthY - 1} Q 60 ${mouthY + 6}, 65.5 ${mouthY - 1}`}
                color={palette.feature}
                style="stroke"
                strokeWidth={2.2}
                strokeCap="round"
              />
            ) : isPaused ? (
              <Path
                path={`M 57.5 ${mouthY} Q 60 ${mouthY + 1.5}, 62.5 ${mouthY}`}
                color={palette.feature}
                style="stroke"
                strokeWidth={1.7}
                strokeCap="round"
                opacity={0.65}
              />
            ) : (
              <Path
                path={`M 56.5 ${mouthY - 0.5} Q 60 ${mouthY + 3.4}, 63.5 ${mouthY - 0.5}`}
                color={palette.feature}
                style="stroke"
                strokeWidth={2.0}
                strokeCap="round"
              />
            )}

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
    overflow: 'visible',
  },
  orbitLayer: {
    position: 'absolute',
    alignItems: 'center',
    justifyContent: 'center',
  },
  orbitSatellite: {
    position: 'absolute',
  },
  animatedFill: {
    width: '100%',
    height: '100%',
    alignItems: 'center',
    justifyContent: 'center',
  },
});
