import React, { useCallback, useMemo, useState } from 'react';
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
import {
  OrinApiError,
  type FeedInstructionsRecord,
  type LinkPreviewItem,
  type MobileCompatibilityResponse,
  type PulseInitiative,
  type PulseInstance,
} from '../api/types';
import { FeedInstructionsCard } from '../components/FeedInstructionsCard';
import { DOCK_HEIGHT } from '../components/FloatingBottomDock';
import { InTreeSheetOverlay } from '../components/InTreeSheetOverlay';
import { LinkPreviewCard } from '../components/LinkPreviewCard';
import { MarkdownText } from '../components/MarkdownText';
import { PulseIcon, type PulseIconName } from '../components/PulseIcon';
import { UpdateBannerCard } from '../components/UpdateBannerCard';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { parseUtcAwareDate } from '../utils/url';

export interface PulseFeedScreenProps {
  readonly activePulse: PulseInstance;
  readonly initiatives: readonly PulseInitiative[];
  readonly client: OrinMobileClient | null;
  readonly userName?: string;
  readonly currentVersion?: string;
  readonly compatibility?: MobileCompatibilityResponse | null;
  readonly hideHeader?: boolean;
  readonly accountScope?: string;
  readonly instructions?: FeedInstructionsRecord | null;
  readonly instructionsVisibleOverride?: boolean;
  readonly instructionsEditingOverride?: boolean;
  readonly loading?: boolean;
  readonly refreshing?: boolean;
  readonly errorMessage?: string | null;
  readonly onRefresh?: () => void;
  readonly onClearInstructionsOverride?: () => void;
  readonly onSaveInstructions?: (nextText: string) => Promise<boolean>;
  readonly onDismissInstructions?: () => Promise<void>;
  readonly onDecisionCompleted?: (
    initiativeId: string,
    decision: 'approve' | 'snooze' | 'reject',
  ) => void;
  readonly onDiscussInitiative: (initiative: PulseInitiative) => void;
  readonly onStarterPrompt: (prompt: string) => void;
}

function resolveSemanticIcon(initiative: PulseInitiative): PulseIconName {
  const iconKind =
    typeof initiative.metadata?.icon_kind === 'string'
      ? initiative.metadata.icon_kind.toLowerCase()
      : '';
  switch (iconKind) {
    case 'news':
      return 'news';
    case 'spark':
      return 'spark';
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
    case 'shield':
      return 'shield';
    case 'search':
      return 'search';
    case 'goal':
      return 'goals';
    default:
      if (initiative.kind === 'daily_digest') return 'calendar';
      if (initiative.kind === 'code_preparation') return 'code';
      if (initiative.kind === 'investigation') return 'search';
      return 'news';
  }
}

function extractInitiativePreviews(initiative: PulseInitiative): readonly LinkPreviewItem[] {
  const raw = initiative.metadata?.link_previews;
  if (!Array.isArray(raw)) return [];
  const out: LinkPreviewItem[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const url = typeof rec.url === 'string' ? rec.url.trim() : '';
    const title = typeof rec.title === 'string' ? rec.title.trim() : '';
    const domain = typeof rec.domain === 'string' ? rec.domain.trim() : '';
    if (!url || !title) continue;
    out.push({
      url,
      domain,
      title,
      description: typeof rec.description === 'string' ? rec.description : null,
      thumbnail_library_item_id:
        typeof rec.thumbnail_library_item_id === 'string' ? rec.thumbnail_library_item_id : null,
    });
    if (out.length >= 2) break;
  }
  return out;
}

function formatShortTime(iso: string | null | undefined, locale: string): string {
  const dt = parseUtcAwareDate(iso);
  if (!dt) return '';
  const hh = String(dt.getHours()).padStart(2, '0');
  const mm = String(dt.getMinutes()).padStart(2, '0');
  const dd = dt.getDate();
  const mo = dt.getMonth() + 1;
  return locale === 'pt-BR' ? `${dd}/${mo} ${hh}:${mm}` : `${mo}/${dd} ${hh}:${mm}`;
}

export function PulseFeedScreen({
  activePulse,
  initiatives,
  client,
  currentVersion = '1.0.6',
  compatibility = null,
  hideHeader = false,
  accountScope,
  instructions = null,
  instructionsVisibleOverride = false,
  instructionsEditingOverride = false,
  loading = false,
  refreshing = false,
  errorMessage = null,
  onRefresh,
  onClearInstructionsOverride,
  onSaveInstructions,
  onDismissInstructions,
  onDecisionCompleted,
  onDiscussInitiative,
  onStarterPrompt,
}: PulseFeedScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t, locale } = useI18n();
  const insets = useSafeAreaInsets();

  const [busyId, setBusyId] = useState<string | null>(null);
  const [resolvedIds, setResolvedIds] = useState<Record<string, boolean>>({});
  const [selectedInitiative, setSelectedInitiative] = useState<PulseInitiative | null>(null);
  const [localDismissed, setLocalDismissed] = useState<boolean | null>(null);
  const [localInstructionsText, setLocalInstructionsText] = useState<string | null>(null);
  const [instructionsSaving, setInstructionsSaving] = useState(false);
  const [instructionsError, setInstructionsError] = useState<string | null>(null);
  const [actionToast, setActionToast] = useState<string | null>(null);

  const visibleInitiatives = useMemo(
    () =>
      initiatives.filter(
        (item) =>
          !resolvedIds[item.initiative_id] &&
          item.state !== 'rejected' &&
          item.state !== 'cancelled',
      ),
    [initiatives, resolvedIds],
  );

  const effectiveInstructions =
    localInstructionsText ??
    instructions?.effective_feed_instructions ??
    activePulse.effective_feed_instructions ??
    t('feed.defaultInstructions');

  const isDismissed =
    localDismissed !== null
      ? localDismissed
      : Boolean(instructions?.dismissed ?? activePulse.feed_instructions_dismissed);

  const showInstructionsCard = !isDismissed || instructionsVisibleOverride;

  const handleSaveInstructions = useCallback(
    async (nextText: string): Promise<boolean> => {
      setInstructionsSaving(true);
      setInstructionsError(null);
      try {
        if (onSaveInstructions) {
          const ok = await onSaveInstructions(nextText);
          if (ok) {
            setLocalInstructionsText(nextText || t('feed.defaultInstructions'));
            setLocalDismissed(false);
            onClearInstructionsOverride?.();
          }
          return ok;
        }
        if (client) {
          const updated = await client.updateFeedInstructions(activePulse.pulse_id, {
            feed_instructions: nextText || null,
            dismissed: false,
          });
          setLocalInstructionsText(updated.effective_feed_instructions);
          setLocalDismissed(updated.dismissed);
          onClearInstructionsOverride?.();
          return true;
        }
        setLocalInstructionsText(nextText || t('feed.defaultInstructions'));
        return true;
      } catch {
        setInstructionsError(t('feed.instructionsSaveFailed'));
        return false;
      } finally {
        setInstructionsSaving(false);
      }
    },
    [activePulse.pulse_id, client, onClearInstructionsOverride, onSaveInstructions, t],
  );

  const handleDismissInstructions = useCallback(async () => {
    const prevDismissed = isDismissed;
    setLocalDismissed(true);
    setInstructionsError(null);
    onClearInstructionsOverride?.();
    try {
      if (onDismissInstructions) {
        await onDismissInstructions();
      } else if (client) {
        await client.updateFeedInstructions(activePulse.pulse_id, { dismissed: true });
      }
    } catch {
      // Optimistic rollback on failure
      setLocalDismissed(prevDismissed);
      setInstructionsError(t('feed.instructionsSaveFailed'));
    }
  }, [activePulse.pulse_id, client, isDismissed, onClearInstructionsOverride, onDismissInstructions, t]);

  const handleDecision = async (
    initiative: PulseInitiative,
    decision: 'approve' | 'snooze' | 'reject',
  ) => {
    if (busyId === initiative.initiative_id) return;
    setBusyId(initiative.initiative_id);
    setActionToast(null);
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
    } catch (error) {
      if (error instanceof OrinApiError && error.status === 409) {
        setActionToast(t('feed.alreadyUpdated'));
        onRefresh?.();
      } else {
        setActionToast(t('feed.actionFailed'));
      }
    } finally {
      setBusyId(null);
    }
  };

  const starterPrompts = [
    t('feed.starterPrompt1'),
    t('feed.starterPrompt2'),
    t('feed.starterPrompt3'),
  ];

  const listBottomPadding = DOCK_HEIGHT + Math.max(insets.bottom, 12) + 28;

  return (
    <View style={[styles.screen, { backgroundColor: tokens.colors.background }]}>
      <FlatList
        testID="pulse-feed-list"
        data={visibleInitiatives}
        keyExtractor={(item) => item.initiative_id}
        initialNumToRender={12}
        maxToRenderPerBatch={10}
        windowSize={7}
        removeClippedSubviews={Platform.OS === 'android'}
        refreshing={refreshing}
        onRefresh={onRefresh}
        contentContainerStyle={[
          styles.listContent,
          {
            paddingTop: hideHeader ? 12 : Math.max(insets.top + 14, 24),
            paddingBottom: listBottomPadding,
          },
        ]}
        ListHeaderComponent={
          <View style={styles.headerBlock}>
            <Text
              testID="feed-screen-title"
              maxFontSizeMultiplier={1.4}
              style={[
                styles.screenTitle,
                { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.xxl },
              ]}
            >
              {t('feed.museTitle')}
            </Text>

            <UpdateBannerCard currentVersion={currentVersion} compatibility={compatibility} />

            {showInstructionsCard ? (
              <FeedInstructionsCard
                instructionsText={effectiveInstructions}
                saving={instructionsSaving}
                errorMessage={instructionsError}
                initialEditing={instructionsEditingOverride}
                onSave={handleSaveInstructions}
                onDismiss={handleDismissInstructions}
              />
            ) : null}

            {errorMessage ? (
              <View
                testID="feed-error-banner"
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
                    testID="feed-retry-button"
                    accessibilityRole="button"
                    accessibilityLabel={t('common.retry')}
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

            {actionToast ? (
              <Text
                testID="feed-action-toast"
                style={[styles.toastText, { color: tokens.colors.textSecondary }]}
              >
                {actionToast}
              </Text>
            ) : null}
          </View>
        }
        renderItem={({ item }) => {
          const iconName = resolveSemanticIcon(item);
          const previews = extractInitiativePreviews(item);
          const timestampLabel = formatShortTime(item.updated_at ?? item.created_at, locale);
          const isBusy = busyId === item.initiative_id;
          const needsDecision =
            item.state === 'awaiting_approval' || item.state === 'ready';

          return (
            <Pressable
              testID={`feed-card-${item.initiative_id}`}
              accessibilityRole="button"
              accessibilityLabel={item.title}
              onPress={() => setSelectedInitiative(item)}
              style={[
                styles.editorialRow,
                {
                  borderBottomColor: tokens.colors.divider,
                },
              ]}
            >
              <View style={styles.rowHeader}>
                <View
                  style={[
                    styles.iconBadge,
                    { backgroundColor: tokens.colors.surfaceSubtle },
                  ]}
                >
                  <PulseIcon name={iconName} size={17} color={tokens.colors.accent} />
                </View>

                <View style={styles.rowTextCol}>
                  <View style={styles.titleLine}>
                    <Text
                      maxFontSizeMultiplier={1.4}
                      style={[
                        styles.itemTitle,
                        { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.md },
                      ]}
                    >
                      {item.title}
                    </Text>
                    {timestampLabel ? (
                      <Text
                        style={[
                          styles.timeText,
                          { color: tokens.colors.textMuted, fontSize: tokens.typography.size.xs },
                        ]}
                      >
                        {timestampLabel}
                      </Text>
                    ) : null}
                  </View>

                  {item.tainted ? (
                    <View
                      testID={`feed-taint-warning-${item.initiative_id}`}
                      style={[
                        styles.taintPill,
                        {
                          backgroundColor: tokens.colors.taintBg,
                          borderColor: tokens.colors.taintBorder,
                        },
                      ]}
                    >
                      <Text style={[styles.taintText, { color: tokens.colors.taintText }]}>
                        {t('feed.taintWarning')}
                      </Text>
                    </View>
                  ) : null}

                  <View style={styles.summaryWrap}>
                    <MarkdownText
                      content={item.summary_markdown}
                      textColor={tokens.colors.textSecondary}
                      fontSize={tokens.typography.size.sm}
                      lineHeight={21}
                    />
                  </View>

                  {previews.map((preview, idx) => (
                    <LinkPreviewCard
                      key={`${item.initiative_id}-lp-${idx}`}
                      item={preview}
                      client={client}
                      pulseId={activePulse.pulse_id}
                      accountScope={accountScope}
                    />
                  ))}

                  <View style={styles.quickActionsRow}>
                    {needsDecision ? (
                      <Pressable
                        testID={`feed-approve-${item.initiative_id}`}
                        accessibilityRole="button"
                        accessibilityLabel={t('feed.approve')}
                        disabled={isBusy}
                        onPress={() => void handleDecision(item, 'approve')}
                        style={[
                          styles.quickActionPill,
                          { backgroundColor: tokens.colors.accentSoft },
                        ]}
                      >
                        <Text style={[styles.quickActionText, { color: tokens.colors.accent }]}>
                          {t('feed.approve')}
                        </Text>
                      </Pressable>
                    ) : null}

                    <Pressable
                      testID={`feed-discuss-${item.initiative_id}`}
                      accessibilityRole="button"
                      accessibilityLabel={t('feed.discuss')}
                      disabled={isBusy}
                      onPress={() => onDiscussInitiative(item)}
                      style={[
                        styles.quickActionPill,
                        { backgroundColor: tokens.colors.surfaceSubtle },
                      ]}
                    >
                      <Text style={[styles.quickActionText, { color: tokens.colors.textPrimary }]}>
                        {t('feed.discuss')}
                      </Text>
                    </Pressable>

                    <Pressable
                      testID={`feed-reject-${item.initiative_id}`}
                      accessibilityRole="button"
                      accessibilityLabel={t('feed.dismiss')}
                      disabled={isBusy}
                      onPress={() => void handleDecision(item, 'reject')}
                      style={styles.dismissTextBtn}
                    >
                      <Text style={[styles.quickActionText, { color: tokens.colors.textMuted }]}>
                        {t('feed.dismiss')}
                      </Text>
                    </Pressable>
                  </View>
                </View>
              </View>
            </Pressable>
          );
        }}
        ListEmptyComponent={
          loading ? (
            <View testID="feed-loading" style={styles.emptyContent}>
              <ActivityIndicator size="small" color={tokens.colors.accent} />
              <Text style={{ color: tokens.colors.textSecondary, fontSize: 14 }}>
                {t('common.loading')}
              </Text>
            </View>
          ) : (
            <View testID="feed-empty-state" style={styles.emptyContent}>
              <View style={[styles.emptyIconCircle, { backgroundColor: tokens.colors.surface }]}>
                <PulseIcon name="feed" size={26} color={tokens.colors.accent} />
              </View>
              <Text
                maxFontSizeMultiplier={1.4}
                style={[
                  styles.emptyTitle,
                  { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.lg },
                ]}
              >
                {t('feed.emptyTitle')}
              </Text>
              <Text
                maxFontSizeMultiplier={1.4}
                style={[
                  styles.emptySubtitle,
                  { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm },
                ]}
              >
                {t('feed.emptySubtitle')}
              </Text>
              {onRefresh ? (
                <Pressable
                  testID="feed-empty-refresh"
                  accessibilityRole="button"
                  onPress={onRefresh}
                  style={[styles.emptyCta, { backgroundColor: tokens.colors.accentSoft }]}
                >
                  <Text style={[styles.emptyCtaText, { color: tokens.colors.accent }]}>
                    {t('feed.refreshNow')}
                  </Text>
                </Pressable>
              ) : null}

              <View style={styles.starterList}>
                {starterPrompts.map((prompt, idx) => (
                  <Pressable
                    key={idx}
                    testID={`feed-starter-prompt-${idx}`}
                    accessibilityRole="button"
                    onPress={() => onStarterPrompt(prompt)}
                    style={[
                      styles.starterChip,
                      {
                        backgroundColor: tokens.colors.surface,
                        borderColor: tokens.colors.glassBorder,
                      },
                    ]}
                  >
                    <Text
                      style={{
                        color: tokens.colors.textPrimary,
                        fontSize: tokens.typography.size.sm,
                      }}
                    >
                      {prompt}
                    </Text>
                  </Pressable>
                ))}
              </View>
            </View>
          )
        }
      />

      {/* Detail In-Tree Sheet */}
      <InTreeSheetOverlay
        visible={Boolean(selectedInitiative)}
        onClose={() => setSelectedInitiative(null)}
        closeLabel={t('common.close')}
        testID="feed-detail-sheet"
      >
        {selectedInitiative ? (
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
            <View style={styles.detailHandleRow}>
              <View style={[styles.detailHandle, { backgroundColor: tokens.colors.divider }]} />
            </View>
            <ScrollView style={styles.detailScroll} contentContainerStyle={styles.detailBody}>
              <Text
                maxFontSizeMultiplier={1.4}
                style={[styles.detailTitle, { color: tokens.colors.textPrimary }]}
              >
                {selectedInitiative.title}
              </Text>
              <MarkdownText
                content={selectedInitiative.summary_markdown}
                textColor={tokens.colors.textSecondary}
                fontSize={tokens.typography.size.md}
                lineHeight={22}
              />
            </ScrollView>
            <View style={[styles.detailFooter, { borderTopColor: tokens.colors.divider }]}>
              <Pressable
                testID="feed-detail-discuss"
                accessibilityRole="button"
                onPress={() => {
                  const target = selectedInitiative;
                  setSelectedInitiative(null);
                  onDiscussInitiative(target);
                }}
                style={[styles.detailPrimaryBtn, { backgroundColor: tokens.colors.accent }]}
              >
                <Text style={[styles.detailBtnText, { color: tokens.colors.accentContrast }]}>
                  {t('feed.discuss')}
                </Text>
              </Pressable>
              <Pressable
                testID="feed-detail-dismiss"
                accessibilityRole="button"
                onPress={() => void handleDecision(selectedInitiative, 'reject')}
                style={[styles.detailSecondaryBtn, { borderColor: tokens.colors.glassBorder }]}
              >
                <Text style={[styles.detailBtnText, { color: tokens.colors.textSecondary }]}>
                  {t('feed.dismiss')}
                </Text>
              </Pressable>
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
  },
  headerBlock: {
    marginBottom: 6,
  },
  screenTitle: {
    fontWeight: '700',
    letterSpacing: -0.4,
    marginBottom: 14,
  },
  errorBanner: {
    borderRadius: 14,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 14,
    paddingVertical: 11,
    marginBottom: 12,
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
    marginBottom: 10,
  },
  editorialRow: {
    paddingVertical: 16,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  rowHeader: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 12,
  },
  iconBadge: {
    width: 34,
    height: 34,
    borderRadius: 17,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 2,
  },
  rowTextCol: {
    flex: 1,
    flexShrink: 1,
    gap: 6,
  },
  titleLine: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    justifyContent: 'space-between',
    gap: 8,
  },
  itemTitle: {
    flex: 1,
    flexShrink: 1,
    fontWeight: '700',
    lineHeight: 21,
  },
  timeText: {
    fontWeight: '500',
    marginTop: 2,
  },
  taintPill: {
    alignSelf: 'flex-start',
    paddingHorizontal: 9,
    paddingVertical: 4,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
  },
  taintText: {
    fontSize: 11,
    fontWeight: '700',
  },
  summaryWrap: {
    marginTop: 2,
  },
  quickActionsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    flexWrap: 'wrap',
    gap: 8,
    marginTop: 6,
  },
  quickActionPill: {
    minHeight: 34,
    paddingHorizontal: 12,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  dismissTextBtn: {
    minHeight: 34,
    paddingHorizontal: 10,
    justifyContent: 'center',
  },
  quickActionText: {
    fontSize: 12,
    fontWeight: '700',
  },
  emptyContent: {
    alignItems: 'center',
    paddingVertical: 32,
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
  emptyCta: {
    minHeight: 40,
    paddingHorizontal: 18,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
    marginTop: 4,
  },
  emptyCtaText: {
    fontSize: 13,
    fontWeight: '700',
  },
  starterList: {
    width: '100%',
    gap: 8,
    marginTop: 12,
  },
  starterChip: {
    paddingHorizontal: 14,
    paddingVertical: 12,
    borderRadius: 14,
    borderWidth: StyleSheet.hairlineWidth,
  },
  detailSheet: {
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    borderTopWidth: StyleSheet.hairlineWidth,
    maxHeight: '78%',
  },
  detailHandleRow: {
    alignItems: 'center',
    paddingTop: 10,
    paddingBottom: 6,
  },
  detailHandle: {
    width: 38,
    height: 4,
    borderRadius: 2,
  },
  detailScroll: {
    maxHeight: 380,
  },
  detailBody: {
    paddingHorizontal: 20,
    paddingVertical: 12,
    gap: 10,
  },
  detailTitle: {
    fontSize: 18,
    fontWeight: '700',
    lineHeight: 24,
  },
  detailFooter: {
    flexDirection: 'row',
    gap: 10,
    paddingHorizontal: 20,
    paddingTop: 12,
    borderTopWidth: StyleSheet.hairlineWidth,
  },
  detailPrimaryBtn: {
    flex: 1,
    minHeight: 44,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  detailSecondaryBtn: {
    minHeight: 44,
    paddingHorizontal: 18,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
    justifyContent: 'center',
  },
  detailBtnText: {
    fontSize: 14,
    fontWeight: '700',
  },
});
