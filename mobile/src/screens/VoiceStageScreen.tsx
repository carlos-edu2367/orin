import React, { useMemo, useState } from 'react';
import { Pressable, StyleSheet, Text, View } from 'react-native';
import * as Haptics from 'expo-haptics';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { LiveVoiceSocket } from '../api/liveVoiceSocket';
import type { PulseInstance } from '../api/types';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import {
  resolvePulseAvatarVisual,
  type PulseSemanticState,
} from '../components/pulseAvatarPaths';
import { PulseAvatarSkia } from '../components/PulseAvatarSkia';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';

export type VoiceStageState =
  | 'idle'
  | 'listening'
  | 'thinking'
  | 'speaking'
  | 'orchestrating';

export interface VoiceStageScreenProps {
  readonly activePulse: PulseInstance;
  readonly voiceState?: VoiceStageState;
  readonly audioLevel?: number;
  readonly captionText?: string;
  readonly liveVoiceSocket?: Pick<LiveVoiceSocket, 'sendBargeIn' | 'disconnect'> | null;
  readonly onBargeIn?: () => void;
  readonly onToggleMute?: (muted: boolean) => void;
  readonly onClose: () => void;
}

function mapVoiceToAvatarState(state: VoiceStageState): PulseSemanticState {
  switch (state) {
    case 'listening':
      return 'listening';
    case 'thinking':
      return 'reflecting';
    case 'speaking':
      return 'speaking';
    case 'orchestrating':
      return 'orchestrating';
    default:
      return 'idle';
  }
}

export function VoiceStageScreen({
  activePulse,
  voiceState = 'listening',
  audioLevel = 0.25,
  captionText = '',
  liveVoiceSocket,
  onBargeIn,
  onToggleMute,
  onClose,
}: VoiceStageScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  const [muted, setMuted] = useState(false);
  const [speakerRoute, setSpeakerRoute] = useState<'speaker' | 'bluetooth'>('speaker');
  const [interruptedNotice, setInterruptedNotice] = useState(false);

  const visual = useMemo(
    () =>
      resolvePulseAvatarVisual(
        activePulse.mascot_family,
        activePulse.mascot_preset,
        activePulse.mascot_config,
      ),
    [activePulse.mascot_config, activePulse.mascot_family, activePulse.mascot_preset],
  );

  const statusLabel = useMemo(() => {
    if (interruptedNotice) return t('voice.bargeInInterrupted');
    switch (voiceState) {
      case 'listening':
        return t('voice.stateListening');
      case 'thinking':
        return t('voice.stateThinking');
      case 'speaking':
        return t('voice.stateSpeaking', { name: activePulse.display_name });
      case 'orchestrating':
        return t('voice.stateOrchestrating');
      default:
        return t('voice.stateIdle');
    }
  }, [activePulse.display_name, interruptedNotice, t, voiceState]);

  const handleMicPress = () => {
    void Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium).catch(() => undefined);
    if (voiceState === 'speaking') {
      liveVoiceSocket?.sendBargeIn();
      setInterruptedNotice(true);
      onBargeIn?.();
      return;
    }
    const nextMuted = !muted;
    setMuted(nextMuted);
    setInterruptedNotice(false);
    onToggleMute?.(nextMuted);
  };

  const handleClose = () => {
    liveVoiceSocket?.disconnect?.();
    onClose();
  };

  return (
    <View
      testID="voice-stage-screen"
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
    >
      {/* Subtle atmospheric aura backdrop */}
      <View
        pointerEvents="none"
        style={[
          styles.atmosphereGlow,
          {
            backgroundColor: visual.palette.halo,
            opacity: voiceState === 'speaking' ? 0.24 : 0.14,
          },
        ]}
      />

      {/* Top Bar */}
      <View style={[styles.topBar, { paddingTop: Math.max(insets.top + 12, 24) }]}>
        <Text style={[styles.pulseName, { color: tokens.colors.textPrimary }]}>
          {activePulse.display_name}
        </Text>
        <Pressable
          testID="voice-close-button"
          accessibilityRole="button"
          accessibilityLabel={t('voice.endCall')}
          onPress={handleClose}
          style={[
            styles.topPill,
            {
              backgroundColor: tokens.colors.glassTint,
              borderColor: tokens.colors.glassBorder,
            },
          ]}
        >
          <Text style={{ color: tokens.colors.textPrimary, fontSize: 13, fontWeight: '600' }}>
            {t('voice.backToChat')}
          </Text>
        </Pressable>
      </View>

      {/* Center Stage Avatar */}
      <View style={styles.centerStage}>
        <PulseAvatarSkia
          family={activePulse.mascot_family}
          preset={activePulse.mascot_preset}
          mascotConfig={activePulse.mascot_config}
          state={muted ? 'paused' : mapVoiceToAvatarState(voiceState)}
          size={210}
          audioLevel={muted ? 0 : audioLevel}
          name={activePulse.display_name}
        />

        {/* Editorial Live Captions */}
        <View style={styles.captionsWrap}>
          <Text
            testID="voice-stage-captions"
            numberOfLines={4}
            style={[
              styles.captionsText,
              {
                color: captionText ? tokens.colors.textPrimary : tokens.colors.textMuted,
                fontSize: tokens.typography.size.lg,
                lineHeight: tokens.typography.lineHeight.lg,
              },
            ]}
          >
            {captionText || t('voice.captionsPlaceholder')}
          </Text>
        </View>
      </View>

      {/* Minimalist Footer */}
      <View
        style={[
          styles.footer,
          { paddingBottom: Math.max(insets.bottom + 18, 28) },
        ]}
      >
        <LiquidGlassCard
          testID="voice-status-badge"
          radius={tokens.radii.pill}
          style={styles.statusPill}
          contentStyle={styles.statusPillContent}
        >
          <View
            style={[
              styles.statusDot,
              {
                backgroundColor:
                  voiceState === 'speaking' ? tokens.colors.accent : tokens.colors.success,
              },
            ]}
          />
          <Text style={{ color: tokens.colors.textPrimary, fontSize: 13, fontWeight: '600' }}>
            {statusLabel}
          </Text>
        </LiquidGlassCard>

        <View style={styles.controlsRow}>
          <Pressable
            testID="voice-speaker-toggle"
            accessibilityRole="button"
            onPress={() =>
              setSpeakerRoute((prev) => (prev === 'speaker' ? 'bluetooth' : 'speaker'))
            }
            style={[
              styles.sideControl,
              {
                backgroundColor: tokens.colors.glassTint,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <Text style={{ color: tokens.colors.textPrimary, fontSize: 12, fontWeight: '600' }}>
              {speakerRoute === 'speaker'
                ? t('voice.speakerOn')
                : t('voice.speakerBluetooth')}
            </Text>
          </Pressable>

          <Pressable
            testID="voice-mic-toggle"
            accessibilityRole="button"
            accessibilityLabel={
              voiceState === 'speaking'
                ? t('voice.bargeInButton')
                : muted
                  ? t('voice.unmute')
                  : t('voice.mute')
            }
            onPress={handleMicPress}
            style={[
              styles.micHeroButton,
              {
                backgroundColor: muted ? tokens.colors.danger : tokens.colors.accent,
                shadowColor: visual.palette.halo,
              },
            ]}
          >
            <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 14 }}>
              {voiceState === 'speaking'
                ? t('voice.bargeInButton')
                : muted
                  ? t('voice.unmute')
                  : t('voice.mute')}
            </Text>
          </Pressable>

          <Pressable
            testID="voice-end-button"
            accessibilityRole="button"
            accessibilityLabel={t('voice.endCall')}
            onPress={handleClose}
            style={[
              styles.sideControl,
              {
                backgroundColor: tokens.colors.surfaceSubtle,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          >
            <Text style={{ color: tokens.colors.danger, fontSize: 12, fontWeight: '700' }}>
              {t('common.close')}
            </Text>
          </Pressable>
        </View>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
    justifyContent: 'space-between',
    position: 'relative',
    overflow: 'hidden',
  },
  atmosphereGlow: {
    position: 'absolute',
    width: 360,
    height: 360,
    borderRadius: 180,
    top: '22%',
    alignSelf: 'center',
  },
  topBar: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 22,
  },
  pulseName: {
    fontSize: 18,
    fontWeight: '700',
  },
  topPill: {
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 999,
    borderWidth: 1,
  },
  centerStage: {
    flex: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 28,
    gap: 28,
  },
  captionsWrap: {
    minHeight: 84,
    justifyContent: 'center',
    paddingHorizontal: 10,
  },
  captionsText: {
    textAlign: 'center',
    fontWeight: '400',
  },
  footer: {
    alignItems: 'center',
    paddingHorizontal: 20,
    gap: 18,
  },
  statusPill: {
    alignSelf: 'center',
  },
  statusPillContent: {
    flexDirection: 'row',
    alignItems: 'center',
    paddingHorizontal: 16,
    paddingVertical: 8,
    gap: 8,
  },
  statusDot: {
    width: 8,
    height: 8,
    borderRadius: 4,
  },
  controlsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    width: '100%',
    gap: 12,
  },
  sideControl: {
    height: 48,
    minWidth: 88,
    borderRadius: 24,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 12,
  },
  micHeroButton: {
    flex: 1,
    height: 62,
    borderRadius: 31,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 16,
    shadowOffset: { width: 0, height: 8 },
    shadowOpacity: 0.35,
    shadowRadius: 18,
    elevation: 8,
  },
});
