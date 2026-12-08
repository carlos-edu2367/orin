import React, { useMemo, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import * as Haptics from 'expo-haptics';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import { OrinApiError, type PulseInitiative, type PulseInstance } from '../api/types';
import { DOCK_HEIGHT } from '../components/FloatingBottomDock';
import { InTreeSheetOverlay } from '../components/InTreeSheetOverlay';
import { MarkdownText } from '../components/MarkdownText';
import { PulseIcon, type PulseIconName } from '../components/PulseIcon';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';

export interface PulseIdeasScreenProps {
  readonly activePulse: PulseInstance;
  readonly ideas: readonly PulseInitiative[];
  readonly client: OrinMobileClient | null;
  readonly loading?: boolean;
  readonly refreshing?: boolean;
  readonly reflecting?: boolean;
  readonly errorMessage?: string | null;
  readonly onRefresh?: () => void;
  readonly onReflectNow?: () => void;
  readonly onDecisionCompleted?: (
    initiativeId: string,
    decision: 'approve' | 'snooze' | 'reject',
  ) => void;
  readonly onDiscussIdea: (initiative: PulseInitiative) => void;
}

function resolveIdeaIcon(initiative: PulseInitiative): PulseIconName {
  const iconKind =
    typeof initiative.metadata?.icon_kind === 'string'
      ? initiative.metadata.icon_kind.toLowerCase()
      : '';
  switch (iconKind) {
    case 'code':
      return 'code';
    case 'video':
      return 'video';
    case 'home':
      return 'home';
    case 'calendar':
      return 'calendar';
    case 'chart':
      return 'chart';
    case 'message':
      return 'chat';
    case 'shield':
      return 'shield';
    case 'search':
      return 'search';
    case 'news':
      return 'news';
    case 'goal':
      return 'goals';
    default:
      if (initiative.kind === 'code_preparation') return 'code';
      if (initiative.kind === 'investigation') return 'search';
      if (initiative.kind === 'blocked_followup') return 'bolt';
      return 'ideas';
  }
}

function stripMarkdownPreview(raw: string): string {
  return raw
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/[*_`#>]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

export function PulseIdeasScreen({
  ideas,
  client,
  loading = false,
  refreshing = false,
  reflecting = false,
  errorMessage = null,
  onRefresh,
  onReflectNow,
  onDecisionCompleted,
  onDiscussIdea,
}: PulseIdeasScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  const [selectedIdea, setSelectedIdea] = useState<PulseInitiative | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [resolvedIds, setResolvedIds] = useState<Record<string, boolean>>({});
  const [feedbackToast, setFeedbackToast] = useState<string | null>(null);

  const visibleIdeas = useMemo(
    () =>
      ideas.filter(
        (item) =>
          !resolvedIds[item.initiative_id] &&
          item.state !== 'rejected' &&
          item.state !== 'cancelled',
      ),
    [ideas, resolvedIds],
  );

  const handleDecision = async (
    idea: PulseInitiative,
    decision: 'approve' | 'snooze' | 'reject',
  ) => {
    if (busyId === idea.initiative_id) return;
    setBusyId(idea.initiative_id);
    setFeedbackToast(null);
    try {
      if (client) {
        await client.decideInitiative(idea.initiative_id, {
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
      setResolvedIds((prev) => ({ ...prev, [idea.initiative_id]: true }));
      setSelectedIdea(null);
      onDecisionCompleted?.(idea.initiative_id, decision);
    } catch (error) {
      if (error instanceof OrinApiError && error.status === 409) {
        setFeedbackToast(t('ideas.alreadyResolved'));
        setSelectedIdea(null);
        onRefresh?.();
      } else {
        setFeedbackToast(t('ideas.actionFailed'));
      }
    } finally {
      setBusyId(null);
    }
  };

  const listBottomPadding = DOCK_HEIGHT + Math.max(insets.bottom, 12) + 28;

  return (
    <View style={[styles.screen, { backgroundColor: tokens.colors.background }]}>
      <FlatList
        testID="pulse-ideas-list"
        data={visibleIdeas}
        keyExtractor={(item) => item.initiative_id}
        initialNumToRender={12}
        maxToRenderPerBatch={10}
        windowSize={7}
        removeClippedSubviews={Platform.OS === 'android'}
        refreshing={refreshing || reflecting}
        onRefresh={onRefresh}
        contentContainerStyle={[
          styles.listContent,
          { paddingBottom: listBottomPadding },
        ]}
        ListHeaderComponent={
          <View style={styles.headerBlock}>
            <Text
              testID="ideas-screen-title"
              maxFontSizeMultiplier={1.4}
              style={[
                styles.screenTitle,
                { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.xxl },
              ]}
            >
              {t('ideas.title')}
            </Text>

            {errorMessage ? (
              <View
                testID="ideas-error-banner"
                style={[
                  styles.errorBanner,
                  {
                    backgroundColor: tokens.colors.surface,
                    borderColor: tokens.colors.danger,
                  },
                ]}
              >
                <Text style={[styles.errorText, { color: tokens.colors.danger }]}>
                  {errorMessage}
                </Text>
                {onRefresh ? (
                  <Pressable
                    testID="ideas-retry-button"
                    accessibilityRole="button"
                    onPress={onRefresh}
                    style={styles.retryBtn}
                  >
                    <Text style={[styles.retryText, { color: tokens.colors.accent }]}>
                      {t('common.retry')}
                    </Text>
                  </Pressable>
                ) : null}
              </View>
            ) : null}

            {feedbackToast ? (
              <Text
                testID="ideas-feedback-toast"
                style={[styles.toastText, { color: tokens.colors.textSecondary }]}
              >
                {feedbackToast}
              </Text>
            ) : null}
          </View>
        }
        renderItem={({ item }) => {
          const iconName = resolveIdeaIcon(item);
          const previewText = stripMarkdownPreview(item.summary_markdown);
          const isRunning = item.state === 'running' || item.state === 'approved';

          return (
            <Pressable
              testID={`idea-row-${item.initiative_id}`}
              accessibilityRole="button"
              accessibilityLabel={item.title}
              onPress={() => setSelectedIdea(item)}
              style={[
                styles.ideaRow,
                { borderBottomColor: tokens.colors.divider },
              ]}
            >
              <View
                style={[
                  styles.iconCol,
                  { backgroundColor: tokens.colors.surfaceSubtle },
                ]}
              >
                <PulseIcon name={iconName} size={18} color={tokens.colors.accent} />
              </View>

              <View style={styles.textCol}>
                <View style={styles.titleRow}>
                  <Text
                    numberOfLines={2}
                    maxFontSizeMultiplier={1.4}
                    style={[
                      styles.ideaTitle,
                      { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.md },
                    ]}
                  >
                    {item.title}
                  </Text>
                  {isRunning ? (
                    <View
                      style={[
                        styles.stateBadge,
                        { backgroundColor: tokens.colors.accentSoft },
                      ]}
                    >
                      <Text style={[styles.stateBadgeText, { color: tokens.colors.accent }]}>
                        {t('ideas.stateRunning')}
                      </Text>
                    </View>
                  ) : null}
                </View>

                {item.tainted ? (
                  <View
                    testID={`idea-taint-${item.initiative_id}`}
                    style={[
                      styles.taintBadge,
                      {
                        backgroundColor: tokens.colors.taintBg,
                        borderColor: tokens.colors.taintBorder,
                      },
                    ]}
                  >
                    <Text style={[styles.taintBadgeText, { color: tokens.colors.taintText }]}>
                      {t('ideas.taintWarning')}
                    </Text>
                  </View>
                ) : null}

                <Text
                  numberOfLines={3}
                  maxFontSizeMultiplier={1.4}
                  style={[
                    styles.ideaSummary,
                    { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm },
                  ]}
                >
                  {previewText}
                </Text>
              </View>
            </Pressable>
          );
        }}
        ListEmptyComponent={
          loading ? (
            <View testID="ideas-loading" style={styles.emptyWrap}>
              <ActivityIndicator size="small" color={tokens.colors.accent} />
              <Text style={{ color: tokens.colors.textSecondary }}>{t('common.loading')}</Text>
            </View>
          ) : (
            <View testID="ideas-empty-state" style={styles.emptyWrap}>
              <View style={[styles.emptyIconCircle, { backgroundColor: tokens.colors.surface }]}>
                <PulseIcon name="ideas" size={26} color={tokens.colors.accent} />
              </View>
              <Text
                maxFontSizeMultiplier={1.4}
                style={[
                  styles.emptyTitle,
                  { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.lg },
                ]}
              >
                {t('ideas.emptyTitle')}
              </Text>
              <Text
                maxFontSizeMultiplier={1.4}
                style={[
                  styles.emptySubtitle,
                  { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm },
                ]}
              >
                {t('ideas.emptySubtitle')}
              </Text>
              {onReflectNow ? (
                <Pressable
                  testID="ideas-reflect-now-cta"
                  accessibilityRole="button"
                  disabled={reflecting}
                  onPress={onReflectNow}
                  style={[styles.ctaBtn, { backgroundColor: tokens.colors.accent }]}
                >
                  {reflecting ? (
                    <ActivityIndicator size="small" color={tokens.colors.accentContrast} />
                  ) : (
                    <Text style={[styles.ctaText, { color: tokens.colors.accentContrast }]}>
                      {t('ideas.reflectNow')}
                    </Text>
                  )}
                </Pressable>
              ) : null}
            </View>
          )
        }
      />

      {/* In-Tree Idea Detail & 1-Tap Action Sheet */}
      <InTreeSheetOverlay
        visible={Boolean(selectedIdea)}
        onClose={() => setSelectedIdea(null)}
        closeLabel={t('common.close')}
        testID="idea-detail-sheet"
      >
        {selectedIdea ? (
          <View
            style={[
              styles.detailSheet,
              {
                backgroundColor: tokens.colors.backgroundElevated,
                borderTopColor: tokens.colors.glassBorder,
                paddingBottom: Math.max(insets.bottom, 18),
              },
            ]}
          >
            <View style={styles.handleRow}>
              <View style={[styles.handle, { backgroundColor: tokens.colors.divider }]} />
            </View>

            <ScrollView style={styles.detailScroll} contentContainerStyle={styles.detailContent}>
              <Text
                maxFontSizeMultiplier={1.4}
                style={[styles.detailTitle, { color: tokens.colors.textPrimary }]}
              >
                {selectedIdea.title}
              </Text>

              {selectedIdea.tainted ? (
                <View
                  testID="idea-detail-taint-warning"
                  style={[
                    styles.detailTaintBox,
                    {
                      backgroundColor: tokens.colors.taintBg,
                      borderColor: tokens.colors.taintBorder,
                    },
                  ]}
                >
                  <Text style={[styles.detailTaintText, { color: tokens.colors.taintText }]}>
                    {t('ideas.taintDetailWarning')}
                  </Text>
                </View>
              ) : null}

              <MarkdownText
                content={selectedIdea.summary_markdown}
                textColor={tokens.colors.textSecondary}
                fontSize={tokens.typography.size.md}
                lineHeight={22}
              />
            </ScrollView>

            <View style={[styles.actionsPanel, { borderTopColor: tokens.colors.divider }]}>
              <Pressable
                testID="idea-detail-approve"
                accessibilityRole="button"
                accessibilityState={{ busy: busyId === selectedIdea.initiative_id }}
                disabled={busyId === selectedIdea.initiative_id}
                onPress={() => void handleDecision(selectedIdea, 'approve')}
                style={[styles.primaryActionBtn, { backgroundColor: tokens.colors.accent }]}
              >
                {busyId === selectedIdea.initiative_id ? (
                  <ActivityIndicator size="small" color={tokens.colors.accentContrast} />
                ) : (
                  <Text style={[styles.primaryActionText, { color: tokens.colors.accentContrast }]}>
                    {t('ideas.approveAction')}
                  </Text>
                )}
              </Pressable>

              <View style={styles.secondaryActionsRow}>
                <Pressable
                  testID="idea-detail-discuss"
                  accessibilityRole="button"
                  onPress={() => {
                    const target = selectedIdea;
                    setSelectedIdea(null);
                    onDiscussIdea(target);
                  }}
                  style={[
                    styles.secondaryActionBtn,
                    {
                      backgroundColor: tokens.colors.surface,
                      borderColor: tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={[styles.secondaryActionText, { color: tokens.colors.textPrimary }]}>
                    {t('ideas.discussAction')}
                  </Text>
                </Pressable>

                <Pressable
                  testID="idea-detail-snooze"
                  accessibilityRole="button"
                  disabled={busyId === selectedIdea.initiative_id}
                  onPress={() => void handleDecision(selectedIdea, 'snooze')}
                  style={[
                    styles.secondaryActionBtn,
                    {
                      backgroundColor: tokens.colors.surface,
                      borderColor: tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={[styles.secondaryActionText, { color: tokens.colors.textSecondary }]}>
                    {t('ideas.snoozeAction')}
                  </Text>
                </Pressable>

                <Pressable
                  testID="idea-detail-dismiss"
                  accessibilityRole="button"
                  disabled={busyId === selectedIdea.initiative_id}
                  onPress={() => void handleDecision(selectedIdea, 'reject')}
                  style={[
                    styles.secondaryActionBtn,
                    {
                      backgroundColor: tokens.colors.surface,
                      borderColor: tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text style={[styles.secondaryActionText, { color: tokens.colors.danger }]}>
                    {t('ideas.dismissAction')}
                  </Text>
                </Pressable>
              </View>
            </View>
          </View>
        ) : null}
      </InTreeSheetOverlay>
    </View>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  listContent: {
    paddingHorizontal: 18,
    paddingTop: 12,
  },
  headerBlock: {
    marginBottom: 4,
  },
  screenTitle: {
    fontWeight: '700',
    letterSpacing: -0.4,
    marginBottom: 12,
  },
  errorBanner: {
    borderRadius: 14,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 14,
    paddingVertical: 11,
    marginBottom: 10,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
  },
  errorText: {
    flex: 1,
    flexShrink: 1,
    fontSize: 13,
    fontWeight: '600',
  },
  retryBtn: {
    minHeight: 36,
    justifyContent: 'center',
    paddingHorizontal: 6,
  },
  retryText: {
    fontSize: 13,
    fontWeight: '700',
  },
  toastText: {
    fontSize: 12,
    marginBottom: 8,
  },
  ideaRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 14,
    paddingVertical: 16,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  iconCol: {
    width: 36,
    height: 36,
    borderRadius: 18,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 2,
  },
  textCol: {
    flex: 1,
    flexShrink: 1,
    gap: 5,
  },
  titleRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    justifyContent: 'space-between',
    gap: 8,
  },
  ideaTitle: {
    flex: 1,
    flexShrink: 1,
    fontWeight: '700',
    lineHeight: 21,
  },
  stateBadge: {
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 999,
  },
  stateBadgeText: {
    fontSize: 11,
    fontWeight: '700',
  },
  taintBadge: {
    alignSelf: 'flex-start',
    paddingHorizontal: 9,
    paddingVertical: 3,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
  },
  taintBadgeText: {
    fontSize: 11,
    fontWeight: '700',
  },
  ideaSummary: {
    lineHeight: 20,
  },
  emptyWrap: {
    alignItems: 'center',
    paddingVertical: 42,
    gap: 10,
  },
  emptyIconCircle: {
    width: 56,
    height: 56,
    borderRadius: 28,
    alignItems: 'center',
    justifyContent: 'center',
  },
  emptyTitle: {
    fontWeight: '700',
    textAlign: 'center',
  },
  emptySubtitle: {
    textAlign: 'center',
    lineHeight: 20,
    maxWidth: 300,
  },
  ctaBtn: {
    minHeight: 44,
    paddingHorizontal: 22,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 6,
  },
  ctaText: {
    fontSize: 14,
    fontWeight: '700',
  },
  detailSheet: {
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    borderTopWidth: StyleSheet.hairlineWidth,
    maxHeight: '82%',
  },
  handleRow: {
    alignItems: 'center',
    paddingTop: 10,
    paddingBottom: 6,
  },
  handle: {
    width: 38,
    height: 4,
    borderRadius: 2,
  },
  detailScroll: {
    maxHeight: 340,
  },
  detailContent: {
    paddingHorizontal: 20,
    paddingVertical: 12,
    gap: 12,
  },
  detailTitle: {
    fontSize: 18,
    fontWeight: '700',
    lineHeight: 24,
  },
  detailTaintBox: {
    borderRadius: 12,
    borderWidth: StyleSheet.hairlineWidth,
    padding: 12,
  },
  detailTaintText: {
    fontSize: 12,
    lineHeight: 18,
    fontWeight: '600',
  },
  actionsPanel: {
    paddingHorizontal: 20,
    paddingTop: 14,
    gap: 10,
    borderTopWidth: StyleSheet.hairlineWidth,
  },
  primaryActionBtn: {
    minHeight: 46,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  primaryActionText: {
    fontSize: 15,
    fontWeight: '700',
  },
  secondaryActionsRow: {
    flexDirection: 'row',
    gap: 8,
  },
  secondaryActionBtn: {
    flex: 1,
    minHeight: 42,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 8,
  },
  secondaryActionText: {
    fontSize: 12,
    fontWeight: '700',
  },
});
