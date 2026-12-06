import React, { useEffect, useMemo, useState } from 'react';
import {
  BackHandler,
  FlatList,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import * as Haptics from 'expo-haptics';
import { Gesture, GestureDetector } from 'react-native-gesture-handler';
import Animated, {
  useAnimatedStyle,
  useSharedValue,
  withSpring,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type {
  MobileCompatibilityResponse,
  PulseInitiative,
  PulseInstance,
} from '../api/types';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import { MarkdownText } from '../components/MarkdownText';
import { PulseAvatarSkia } from '../components/PulseAvatarSkia';
import { UpdateBannerCard } from '../components/UpdateBannerCard';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';

export interface PulseFeedScreenProps {
  readonly activePulse: PulseInstance;
  readonly initiatives: readonly PulseInitiative[];
  readonly client: OrinMobileClient | null;
  readonly userName?: string;
  readonly currentVersion?: string;
  readonly compatibility?: MobileCompatibilityResponse | null;
  readonly onDecisionCompleted?: (
    initiativeId: string,
    decision: 'approve' | 'snooze' | 'reject',
  ) => void;
  readonly onDiscussInitiative: (initiative: PulseInitiative) => void;
  readonly onStarterPrompt: (prompt: string) => void;
}

const SWIPE_THRESHOLD = 90;

function extractWorktreeBranch(initiative: PulseInitiative): string | null {
  const rec = initiative as unknown as Record<string, unknown>;
  if (typeof rec.worktree_branch === 'string' && rec.worktree_branch.trim()) {
    return rec.worktree_branch.trim();
  }
  return null;
}

interface SwipeableInitiativeCardProps {
  readonly initiative: PulseInitiative;
  readonly busy: boolean;
  readonly onApprove: () => void;
  readonly onSnooze: () => void;
  readonly onReject: () => void;
  readonly onDiscuss: () => void;
  readonly onOpenDetail: () => void;
}

function SwipeableInitiativeCard({
  initiative,
  busy,
  onApprove,
  onSnooze,
  onReject,
  onDiscuss,
  onOpenDetail,
}: SwipeableInitiativeCardProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const translateX = useSharedValue(0);

  const panGesture = Gesture.Pan()
    .runOnJS(true)
    .activeOffsetX([-16, 16])
    .failOffsetY([-12, 12])
    .onUpdate((event) => {
      translateX.value = Math.max(-140, Math.min(140, event.translationX));
    })
    .onEnd((event) => {
      if (event.translationX > SWIPE_THRESHOLD) {
        void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(
          () => undefined,
        );
        onApprove();
      } else if (event.translationX < -SWIPE_THRESHOLD) {
        void Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium).catch(() => undefined);
        onSnooze();
      }
      translateX.value = withSpring(0);
    });

  const animatedStyle = useAnimatedStyle(() => ({
    transform: [{ translateX: translateX.value }],
  }));

  const branch = extractWorktreeBranch(initiative);

  return (
    <GestureDetector gesture={panGesture}>
      <Animated.View style={[styles.cardMotionWrap, animatedStyle]}>
        <Pressable
          testID={`feed-card-${initiative.initiative_id}`}
          onPress={onOpenDetail}
          accessibilityRole="button"
          accessibilityLabel={initiative.title}
        >
          <View
            style={[
              styles.cardContent,
              {
                borderBottomWidth: StyleSheet.hairlineWidth,
                borderBottomColor: tokens.colors.divider,
              },
            ]}
          >
            <View style={styles.cardHeaderRow}>
              <Text
                style={[
                  styles.pulseLabel,
                  { color: tokens.colors.accent, fontSize: tokens.typography.size.xs },
                ]}
              >
                {initiative.pulse_name ?? initiative.kind}
              </Text>
              {branch ? (
                <View
                  testID={`feed-branch-${initiative.initiative_id}`}
                  style={[styles.branchPill, { backgroundColor: tokens.colors.surfaceSubtle }]}
                >
                  <Text style={{ color: tokens.colors.textSecondary, fontSize: 11, fontWeight: '600' }}>
                    {t('feed.worktreeBranch', { branch })}
                  </Text>
                </View>
              ) : null}
            </View>

            <Text
              style={[
                styles.cardTitle,
                { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.md },
              ]}
            >
              {initiative.title}
            </Text>

            <MarkdownText content={initiative.summary_markdown} />

            {initiative.tainted ? (
              <View
                testID={`feed-taint-warning-${initiative.initiative_id}`}
                style={[
                  styles.taintBox,
                  {
                    backgroundColor: tokens.colors.taintBg,
                    borderColor: tokens.colors.taintBorder,
                  },
                ]}
              >
                <Text style={[styles.taintTitle, { color: tokens.colors.taintText }]}>
                  {t('feed.taintWarningTitle')}
                </Text>
                <Text style={[styles.taintBody, { color: tokens.colors.taintText }]}>
                  {t('feed.taintWarningBody')}
                </Text>
              </View>
            ) : null}

            <View style={styles.cardActions}>
              <Pressable
                testID={`feed-approve-${initiative.initiative_id}`}
                accessibilityRole="button"
                disabled={busy}
                onPress={onApprove}
                style={[
                  styles.actionPill,
                  {
                    backgroundColor: tokens.colors.accent,
                    opacity: busy ? 0.6 : 1,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 13 }}>
                  {t('feed.approve')}
                </Text>
              </Pressable>

              <Pressable
                testID={`feed-snooze-${initiative.initiative_id}`}
                accessibilityRole="button"
                disabled={busy}
                onPress={onSnooze}
                style={[styles.actionPill, { backgroundColor: tokens.colors.surfaceSubtle }]}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 13 }}>
                  {t('feed.snooze')}
                </Text>
              </Pressable>

              <Pressable
                testID={`feed-reject-${initiative.initiative_id}`}
                accessibilityRole="button"
                disabled={busy}
                onPress={onReject}
                style={[styles.actionPill, { backgroundColor: tokens.colors.surfaceSubtle }]}
              >
                <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600', fontSize: 13 }}>
                  {t('feed.reject')}
                </Text>
              </Pressable>

              <Pressable
                testID={`feed-discuss-${initiative.initiative_id}`}
                accessibilityRole="button"
                onPress={onDiscuss}
                style={[styles.actionPill, { backgroundColor: tokens.colors.accentSoft }]}
              >
                <Text style={{ color: tokens.colors.accent, fontWeight: '600', fontSize: 13 }}>
                  {t('feed.discuss')}
                </Text>
              </Pressable>
            </View>
          </View>
        </Pressable>
      </Animated.View>
    </GestureDetector>
  );
}

export function PulseFeedScreen({
  activePulse,
  initiatives,
  client,
  userName,
  currentVersion = '1.0.0',
  compatibility,
  onDecisionCompleted,
  onDiscussInitiative,
  onStarterPrompt,
}: PulseFeedScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  const [resolvedIds, setResolvedIds] = useState<Record<string, boolean>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [selectedInitiative, setSelectedInitiative] = useState<PulseInitiative | null>(null);

  useEffect(() => {
    if (!selectedInitiative || typeof BackHandler?.addEventListener !== 'function') {
      return undefined;
    }
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      setSelectedInitiative(null);
      return true;
    });
    return () => {
      sub?.remove?.();
    };
  }, [selectedInitiative]);

  const visibleInitiatives = useMemo(
    () => initiatives.filter((item) => !resolvedIds[item.initiative_id]),
    [initiatives, resolvedIds],
  );

  const greetingText = useMemo(() => {
    const hour = new Date().getHours();
    const base =
      hour < 12
        ? t('feed.greetingMorning')
        : hour < 18
          ? t('feed.greetingAfternoon')
          : t('feed.greetingEvening');
    if (userName && userName.trim()) {
      return t('feed.greetingWithName', { greeting: base, name: userName.trim() });
    }
    return base;
  }, [t, userName]);

  const handleDecision = async (
    initiative: PulseInitiative,
    decision: 'approve' | 'snooze' | 'reject',
  ) => {
    if (busyId === initiative.initiative_id) return;
    setBusyId(initiative.initiative_id);
    try {
      if (client) {
        await client.decideInitiative(initiative.initiative_id, {
          decision,
          resolved_via: 'android',
          ...(decision === 'snooze' ? { snooze_minutes: 60 } : {}),
        });
      }
      void Haptics.notificationAsync(
        decision === 'approve'
          ? Haptics.NotificationFeedbackType.Success
          : Haptics.NotificationFeedbackType.Warning,
      ).catch(() => undefined);
      setResolvedIds((prev) => ({ ...prev, [initiative.initiative_id]: true }));
      if (selectedInitiative?.initiative_id === initiative.initiative_id) {
        setSelectedInitiative(null);
      }
      onDecisionCompleted?.(initiative.initiative_id, decision);
    } finally {
      setBusyId(null);
    }
  };

  const starterPrompts = [
    t('feed.starterPrompt1'),
    t('feed.starterPrompt2'),
    t('feed.starterPrompt3'),
  ];

  const selectedBranch = selectedInitiative ? extractWorktreeBranch(selectedInitiative) : null;

  return (
    <View style={[styles.screen, { backgroundColor: tokens.colors.background }]}>
      <FlatList
        testID="pulse-feed-list"
        data={visibleInitiatives}
        keyExtractor={(item) => item.initiative_id}
        contentContainerStyle={[
          styles.listContent,
          {
            paddingTop: Math.max(insets.top + 14, 24),
          },
        ]}
        ListHeaderComponent={
          <View style={styles.headerBlock}>
            <View style={styles.heroRow}>
              <PulseAvatarSkia
                family={activePulse.mascot_family}
                preset={activePulse.mascot_preset}
                mascotConfig={activePulse.mascot_config}
                state={visibleInitiatives.length > 0 ? 'needs_approval' : 'idle'}
                size={72}
                name={activePulse.display_name}
              />
              <View style={styles.heroText}>
                <Text
                  testID="feed-greeting"
                  style={[
                    styles.greetingTitle,
                    { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.xl },
                  ]}
                >
                  {greetingText}
                </Text>
                <Text
                  style={[
                    styles.greetingSub,
                    { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm },
                  ]}
                >
                  {t('feed.subtitle')}
                </Text>
              </View>
            </View>

            <UpdateBannerCard currentVersion={currentVersion} compatibility={compatibility} />
          </View>
        }
        renderItem={({ item }) => (
          <SwipeableInitiativeCard
            initiative={item}
            busy={busyId === item.initiative_id}
            onApprove={() => void handleDecision(item, 'approve')}
            onSnooze={() => void handleDecision(item, 'snooze')}
            onReject={() => void handleDecision(item, 'reject')}
            onDiscuss={() => onDiscussInitiative(item)}
            onOpenDetail={() => setSelectedInitiative(item)}
          />
        )}
        ListEmptyComponent={
          <View testID="feed-empty-state" style={styles.emptyContent}>
            <PulseAvatarSkia
              family={activePulse.mascot_family}
              preset={activePulse.mascot_preset}
              mascotConfig={activePulse.mascot_config}
              state="idle"
              size={72}
              name={activePulse.display_name}
            />
            <Text
              style={[
                styles.emptyTitle,
                { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.lg },
              ]}
            >
              {t('feed.emptyTitle')}
            </Text>
            <Text
              style={[
                styles.emptySubtitle,
                { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm },
              ]}
            >
              {t('feed.emptySubtitle')}
            </Text>
            <View style={styles.starterStack}>
              {starterPrompts.map((prompt, index) => (
                <Pressable
                  key={prompt}
                  testID={`feed-starter-prompt-${index}`}
                  accessibilityRole="button"
                  onPress={() => onStarterPrompt(prompt)}
                  style={[
                    styles.starterChip,
                    {
                      backgroundColor: tokens.colors.glassTint,
                      borderColor: tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={{ color: tokens.colors.textPrimary, fontSize: 14, fontWeight: '500' }}>
                    {prompt}
                  </Text>
                </Pressable>
              ))}
            </View>
          </View>
        }
      />

      {/* Detail Overlay — in-tree View instead of native Android Modal to avoid Fabric/Skia surface deadlock */}
      {selectedInitiative ? (
        <View style={styles.modalOverlay} testID="feed-detail-overlay">
          <Pressable
            style={StyleSheet.absoluteFillObject}
            onPress={() => setSelectedInitiative(null)}
            accessibilityRole="button"
            accessibilityLabel={t('common.close')}
          />
          <LiquidGlassCard
              testID="feed-detail-modal"
              radius={tokens.radii.sheet}
              useShader={false}
              elevated
              style={styles.detailModalCard}
              contentStyle={styles.detailModalContent}
            >
              <ScrollView>
                <View style={styles.modalHeaderRow}>
                  <Text
                    style={[
                      styles.modalTitle,
                      { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.lg },
                    ]}
                  >
                    {selectedInitiative.title}
                  </Text>
                  <Pressable onPress={() => setSelectedInitiative(null)}>
                    <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600' }}>
                      {t('common.close')}
                    </Text>
                  </Pressable>
                </View>

                {selectedBranch ? (
                  <View
                    style={[
                      styles.branchPill,
                      { backgroundColor: tokens.colors.accentSoft, alignSelf: 'flex-start', marginBottom: 10 },
                    ]}
                  >
                    <Text style={{ color: tokens.colors.accent, fontSize: 12, fontWeight: '600' }}>
                      {t('feed.worktreeBranch', { branch: selectedBranch })}
                    </Text>
                  </View>
                ) : null}

                {selectedInitiative.tainted ? (
                  <View
                    style={[
                      styles.taintBox,
                      {
                        backgroundColor: tokens.colors.taintBg,
                        borderColor: tokens.colors.taintBorder,
                        marginBottom: 12,
                      },
                    ]}
                  >
                    <Text style={[styles.taintTitle, { color: tokens.colors.taintText }]}>
                      {t('feed.taintWarningTitle')}
                    </Text>
                    <Text style={[styles.taintBody, { color: tokens.colors.taintText }]}>
                      {t('feed.taintWarningBody')}
                    </Text>
                  </View>
                ) : null}

                <Text style={{ color: tokens.colors.textMuted, fontSize: 12, fontWeight: '600', marginBottom: 6 }}>
                  {t('feed.evidenceTitle')}
                </Text>
                <Text
                  style={{
                    color: tokens.colors.textSecondary,
                    fontSize: tokens.typography.size.sm,
                    lineHeight: 22,
                  }}
                >
                  {selectedInitiative.summary_markdown}
                </Text>
              </ScrollView>

              <Pressable
                testID="feed-modal-discuss"
                accessibilityRole="button"
                onPress={() => {
                  const target = selectedInitiative;
                  setSelectedInitiative(null);
                  onDiscussInitiative(target);
                }}
                style={[
                  styles.discussModalButton,
                  { backgroundColor: tokens.colors.accent, borderRadius: tokens.radii.pill },
                ]}
              >
                <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 15 }}>
                  {t('feed.discussWithPulse')}
                </Text>
              </Pressable>
            </LiquidGlassCard>
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  listContent: {
    paddingHorizontal: 18,
    paddingBottom: 24,
  },
  headerBlock: {
    marginBottom: 12,
  },
  heroRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 14,
    marginBottom: 16,
  },
  heroText: {
    flex: 1,
    gap: 4,
  },
  greetingTitle: {
    fontWeight: '700',
  },
  greetingSub: {
    lineHeight: 19,
  },
  cardMotionWrap: {
    marginBottom: 4,
  },
  cardContent: {
    paddingVertical: 14,
    paddingHorizontal: 2,
    gap: 8,
  },
  cardHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  pulseLabel: {
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: 0.6,
  },
  branchPill: {
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 999,
  },
  cardTitle: {
    fontWeight: '700',
  },
  cardSummary: {
    lineHeight: 20,
  },
  taintBox: {
    borderWidth: 1,
    borderRadius: 14,
    padding: 12,
    gap: 4,
  },
  taintTitle: {
    fontSize: 13,
    fontWeight: '700',
  },
  taintBody: {
    fontSize: 12,
    lineHeight: 17,
  },
  cardActions: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
    marginTop: 4,
  },
  actionPill: {
    paddingHorizontal: 14,
    paddingVertical: 9,
    borderRadius: 999,
  },
  emptyContent: {
    padding: 24,
    alignItems: 'center',
    gap: 10,
  },
  emptyTitle: {
    fontWeight: '700',
    textAlign: 'center',
  },
  emptySubtitle: {
    textAlign: 'center',
    lineHeight: 20,
  },
  starterStack: {
    width: '100%',
    gap: 8,
    marginTop: 8,
  },
  starterChip: {
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderRadius: 16,
    borderWidth: 1,
  },
  modalOverlay: {
    ...StyleSheet.absoluteFillObject,
    zIndex: 80,
    elevation: 28,
    backgroundColor: 'rgba(0, 0, 0, 0.56)',
    justifyContent: 'flex-end',
    padding: 14,
  },
  detailModalCard: {
    maxHeight: '80%',
  },
  detailModalContent: {
    padding: 20,
    gap: 14,
  },
  modalHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 12,
    marginBottom: 10,
  },
  modalTitle: {
    fontWeight: '700',
    flex: 1,
  },
  discussModalButton: {
    height: 48,
    alignItems: 'center',
    justifyContent: 'center',
  },
});
