import React, { useEffect, useState } from 'react';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { DiscordIntegrationState, DiscordPulseRoute } from '../api/types';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import { useI18n } from '../i18n';
import type { PushMode, PushUrgencyPolicy } from '../storage/types';
import { useTheme } from '../theme/ThemeContext';

export interface DiscordMobileSheetProps {
  readonly discordState: DiscordIntegrationState;
  readonly routes: readonly DiscordPulseRoute[];
  readonly pushMode: PushMode;
  readonly pushUrgencyPolicy: PushUrgencyPolicy;
  readonly client: OrinMobileClient | null;
  readonly onPushConfigChanged?: (
    mode: PushMode,
    urgency: PushUrgencyPolicy,
    endpointUrl?: string | null,
  ) => Promise<void> | void;
  readonly onClose: () => void;
}

const PUSH_MODES: readonly {
  readonly id: PushMode;
  readonly labelKey: string;
  readonly descKey: string;
}[] = [
  { id: 'relay', labelKey: 'push.modeRelay', descKey: 'push.modeRelayDesc' },
  { id: 'direct_sse', labelKey: 'push.modeDirect', descKey: 'push.modeDirectDesc' },
  { id: 'unified_push', labelKey: 'push.modeUnified', descKey: 'push.modeUnifiedDesc' },
  { id: 'disabled', labelKey: 'push.modeDisabled', descKey: 'push.modeDisabledDesc' },
];

const URGENCY_POLICIES: readonly {
  readonly id: PushUrgencyPolicy;
  readonly labelKey: string;
}[] = [
  { id: 'all', labelKey: 'push.urgencyAll' },
  { id: 'approvals_only', labelKey: 'push.urgencyApprovals' },
  { id: 'urgent_only', labelKey: 'push.urgencyUrgent' },
  { id: 'muted', labelKey: 'push.urgencyMuted' },
];

export function DiscordMobileSheet({
  discordState,
  routes,
  pushMode,
  pushUrgencyPolicy,
  client,
  onPushConfigChanged,
  onClose,
}: DiscordMobileSheetProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();

  const [enabled, setEnabled] = useState(discordState.enabled);
  const [localRoutes, setLocalRoutes] = useState<readonly DiscordPulseRoute[]>(routes);
  const [discordTestStatus, setDiscordTestStatus] = useState<string | null>(null);
  const [selectedPushMode, setSelectedPushMode] = useState<PushMode>(pushMode);
  const [selectedUrgency, setSelectedUrgency] = useState<PushUrgencyPolicy>(pushUrgencyPolicy);
  const [unifiedEndpoint, setUnifiedEndpoint] = useState('');
  const [pushTestStatus, setPushTestStatus] = useState<string | null>(null);
  const [mutationError, setMutationError] = useState<string | null>(null);

  useEffect(() => {
    setEnabled(discordState.enabled);
  }, [discordState.enabled]);

  useEffect(() => {
    setLocalRoutes(routes);
  }, [routes]);

  useEffect(() => {
    setSelectedPushMode(pushMode);
  }, [pushMode]);

  useEffect(() => {
    setSelectedUrgency(pushUrgencyPolicy);
  }, [pushUrgencyPolicy]);

  const handleToggleDiscord = async (next: boolean) => {
    const previous = enabled;
    setMutationError(null);
    setEnabled(next);
    if (client) {
      try {
        await client.updateDiscordConfig({ enabled: next });
      } catch {
        setEnabled(previous);
        setMutationError(t('discord.updateFailed'));
      }
    }
  };

  const handleTestDiscord = async () => {
    setDiscordTestStatus(null);
    if (!client) {
      setDiscordTestStatus(t('discord.testSucceeded'));
      return;
    }
    try {
      await client.testDiscord();
      setDiscordTestStatus(t('discord.testSucceeded'));
    } catch {
      setDiscordTestStatus(t('discord.testFailed'));
    }
  };

  const handleToggleRoute = async (route: DiscordPulseRoute, nextEnabled: boolean) => {
    const previousRoutes = localRoutes;
    setMutationError(null);
    setLocalRoutes((prev) =>
      prev.map((item) =>
        item.pulse_id === route.pulse_id ? { ...item, enabled: nextEnabled } : item,
      ),
    );
    if (client) {
      try {
        await client.upsertDiscordPulseRoute(route.pulse_id, {
          delivery_mode: route.delivery_mode,
          guild_id: route.guild_id,
          channel_id: route.channel_id,
          thread_id: route.thread_id,
          voice_reply_enabled: route.voice_reply_enabled,
          enabled: nextEnabled,
        });
      } catch {
        setLocalRoutes(previousRoutes);
        setMutationError(t('discord.routeUpdateFailed'));
      }
    }
  };

  const handleSelectPushMode = async (nextMode: PushMode) => {
    const previousMode = selectedPushMode;
    setMutationError(null);
    setSelectedPushMode(nextMode);
    try {
      await onPushConfigChanged?.(nextMode, selectedUrgency, unifiedEndpoint.trim() || null);
    } catch {
      setSelectedPushMode(previousMode);
      setMutationError(t('push.updateFailed'));
    }
  };

  const handleSelectUrgency = async (nextUrgency: PushUrgencyPolicy) => {
    const previousUrgency = selectedUrgency;
    setMutationError(null);
    setSelectedUrgency(nextUrgency);
    try {
      await onPushConfigChanged?.(selectedPushMode, nextUrgency, unifiedEndpoint.trim() || null);
    } catch {
      setSelectedUrgency(previousUrgency);
      setMutationError(t('push.updateFailed'));
    }
  };

  const handleTestPush = async () => {
    setPushTestStatus(null);
    if (!client) {
      setPushTestStatus(t('push.testSent'));
      return;
    }
    try {
      await client.testPush({ urgency: 'immediate' });
      setPushTestStatus(t('push.testSent'));
    } catch {
      setPushTestStatus(t('push.testFailed'));
    }
  };

  return (
    <View
      testID="discord-mobile-sheet"
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
    >
      <View style={styles.header}>
        <Text style={[styles.title, { color: tokens.colors.textPrimary }]}>
          {t('discord.title')} & {t('push.title')}
        </Text>
        <Pressable testID="discord-close-button" onPress={onClose}>
          <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600' }}>
            {t('common.close')}
          </Text>
        </Pressable>
      </View>

      <ScrollView contentContainerStyle={styles.content}>
        {mutationError ? (
          <Text
            testID="discord-mutation-error"
            style={{ color: tokens.colors.danger, fontSize: 13, fontWeight: '600' }}
          >
            {mutationError}
          </Text>
        ) : null}

        {/* Discord Bot Card */}
        <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
          <View style={styles.switchRow}>
            <View style={styles.flexOne}>
              <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 16 }}>
                {t('discord.botEnabledToggle')}
              </Text>
              <Text style={{ color: tokens.colors.textSecondary, fontSize: 12 }}>
                {enabled ? t('discord.statusConnected') : t('discord.statusDisconnected')}
              </Text>
            </View>
            <Switch
              testID="discord-enabled-switch"
              value={enabled}
              onValueChange={(next) => void handleToggleDiscord(next)}
            />
          </View>

          <Pressable
            testID="discord-test-button"
            accessibilityRole="button"
            onPress={() => void handleTestDiscord()}
            style={[styles.secondaryBtn, { backgroundColor: tokens.colors.accentSoft }]}
          >
            <Text style={{ color: tokens.colors.accent, fontWeight: '700', fontSize: 14 }}>
              {t('discord.testConnection')}
            </Text>
          </Pressable>

          {discordTestStatus ? (
            <Text
              testID="discord-test-status"
              style={{ color: tokens.colors.success, fontSize: 12, fontWeight: '600' }}
            >
              {discordTestStatus}
            </Text>
          ) : null}

          {/* Multi-Pulse Routes */}
          <Text style={[styles.sectionTitle, { color: tokens.colors.textPrimary, marginTop: 6 }]}>
            {t('discord.routesTitle')}
          </Text>
          {localRoutes.length === 0 ? (
            <Text style={{ color: tokens.colors.textMuted, fontSize: 13 }}>
              {t('discord.noRoutes')}
            </Text>
          ) : (
            localRoutes.map((route) => (
              <View
                key={route.pulse_id}
                testID={`discord-route-${route.pulse_id}`}
                style={[styles.routeRow, { backgroundColor: tokens.colors.surfaceSubtle }]}
              >
                <View style={styles.flexOne}>
                  <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 14 }}>
                    {route.pulse_id}
                  </Text>
                  <Text style={{ color: tokens.colors.textSecondary, fontSize: 12 }}>
                    {route.delivery_mode === 'dm'
                      ? t('discord.routeModeDm')
                      : route.delivery_mode === 'channel'
                        ? t('discord.routeModeChannel')
                        : t('discord.routeModeThread')}
                  </Text>
                </View>
                <Switch
                  testID={`discord-route-switch-${route.pulse_id}`}
                  value={route.enabled}
                  onValueChange={(next) => void handleToggleRoute(route, next)}
                />
              </View>
            ))
          )}

          {/* Quiet Hours summary */}
          <View style={[styles.quietBox, { backgroundColor: tokens.colors.surfaceSubtle }]}>
            <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
              {t('discord.quietHoursTitle')}
            </Text>
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 12 }}>
              {t('discord.quietHoursSummary')}
            </Text>
          </View>
        </LiquidGlassCard>

        {/* Push Notification Mode & Urgency */}
        <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
          <Text style={[styles.sectionTitle, { color: tokens.colors.textPrimary }]}>
            {t('push.title')}
          </Text>
          <Text style={{ color: tokens.colors.textSecondary, fontSize: 12 }}>
            {t('push.subtitle')}
          </Text>

          {PUSH_MODES.map((item) => {
            const selected = selectedPushMode === item.id;
            return (
              <Pressable
                key={item.id}
                testID={`push-mode-${item.id}`}
                accessibilityRole="button"
                onPress={() => void handleSelectPushMode(item.id)}
                style={[
                  styles.modeOption,
                  {
                    backgroundColor: selected
                      ? tokens.colors.accentSoft
                      : tokens.colors.surfaceSubtle,
                    borderColor: selected ? tokens.colors.accent : tokens.colors.glassBorder,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 14 }}>
                  {t(item.labelKey)}
                </Text>
                <Text style={{ color: tokens.colors.textSecondary, fontSize: 12, marginTop: 2 }}>
                  {t(item.descKey)}
                </Text>
              </Pressable>
            );
          })}

          {selectedPushMode === 'unified_push' ? (
            <TextInput
              testID="push-unified-endpoint-input"
              value={unifiedEndpoint}
              onChangeText={setUnifiedEndpoint}
              placeholder={t('push.endpointLabel')}
              placeholderTextColor={tokens.colors.textMuted}
              autoCapitalize="none"
              style={[
                styles.input,
                {
                  color: tokens.colors.textPrimary,
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            />
          ) : null}

          <Text style={[styles.sectionTitle, { color: tokens.colors.textPrimary, marginTop: 6 }]}>
            {t('push.urgencyLabel')}
          </Text>
          <View style={styles.chipRow}>
            {URGENCY_POLICIES.map((pol) => (
              <Pressable
                key={pol.id}
                testID={`push-urgency-${pol.id}`}
                accessibilityRole="button"
                onPress={() => void handleSelectUrgency(pol.id)}
                style={[
                  styles.chip,
                  {
                    backgroundColor:
                      selectedUrgency === pol.id
                        ? tokens.colors.accent
                        : tokens.colors.surfaceSubtle,
                  },
                ]}
              >
                <Text
                  style={{
                    color:
                      selectedUrgency === pol.id
                        ? tokens.colors.accentContrast
                        : tokens.colors.textPrimary,
                    fontSize: 12,
                    fontWeight: '600',
                  }}
                >
                  {t(pol.labelKey)}
                </Text>
              </Pressable>
            ))}
          </View>

          <Pressable
            testID="push-test-button"
            accessibilityRole="button"
            onPress={() => void handleTestPush()}
            style={[styles.secondaryBtn, { backgroundColor: tokens.colors.accent, marginTop: 4 }]}
          >
            <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 14 }}>
              {t('push.testNotification')}
            </Text>
          </Pressable>

          {pushTestStatus ? (
            <Text
              testID="push-test-status"
              style={{ color: tokens.colors.success, fontSize: 12, fontWeight: '600' }}
            >
              {pushTestStatus}
            </Text>
          ) : null}
        </LiquidGlassCard>
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  header: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 20,
    paddingTop: 18,
    paddingBottom: 12,
  },
  title: {
    fontSize: 20,
    fontWeight: '700',
  },
  content: {
    paddingHorizontal: 18,
    paddingBottom: 32,
    gap: 14,
  },
  cardBody: {
    padding: 16,
    gap: 10,
  },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
  },
  flexOne: {
    flex: 1,
  },
  sectionTitle: {
    fontSize: 15,
    fontWeight: '700',
  },
  secondaryBtn: {
    height: 44,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  routeRow: {
    flexDirection: 'row',
    alignItems: 'center',
    padding: 12,
    borderRadius: 14,
    gap: 10,
  },
  quietBox: {
    padding: 12,
    borderRadius: 14,
    gap: 4,
  },
  modeOption: {
    padding: 12,
    borderRadius: 16,
    borderWidth: 1,
  },
  input: {
    height: 44,
    borderRadius: 14,
    borderWidth: 1,
    paddingHorizontal: 12,
    fontSize: 14,
  },
  chipRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  chip: {
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 999,
  },
});
