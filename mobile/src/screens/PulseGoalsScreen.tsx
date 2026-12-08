import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  Platform,
  Pressable,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import * as Haptics from 'expo-haptics';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type {
  CreateObjectiveInput,
  ObjectiveCheckStatus,
  PulseInstance,
  PulseObjective,
  PulseObjectiveCategory,
  UpdateObjectiveInput,
} from '../api/types';
import { DOCK_HEIGHT } from '../components/FloatingBottomDock';
import { GOAL_CATEGORIES, GoalEditorSheet } from '../components/GoalEditorSheet';
import { InTreeSheetOverlay } from '../components/InTreeSheetOverlay';
import { PulseIcon } from '../components/PulseIcon';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { parseUtcAwareDate } from '../utils/url';

export interface PulseGoalsScreenProps {
  readonly activePulse: PulseInstance;
  readonly objectives: readonly PulseObjective[];
  readonly client: OrinMobileClient | null;
  readonly loading?: boolean;
  readonly refreshing?: boolean;
  readonly errorMessage?: string | null;
  readonly openCreateSignal?: number;
  readonly onRefresh?: () => void;
  readonly onObjectivesChanged?: () => void;
}

function formatCheckTime(iso: string | null | undefined, locale: string): string {
  const dt = parseUtcAwareDate(iso);
  if (!dt) return '';
  const hh = String(dt.getHours()).padStart(2, '0');
  const mm = String(dt.getMinutes()).padStart(2, '0');
  const dd = dt.getDate();
  const mo = dt.getMonth() + 1;
  return locale === 'pt-BR' ? `${dd}/${mo} ${hh}:${mm}` : `${mo}/${dd} ${hh}:${mm}`;
}

function resolveStatusBadge(
  status: ObjectiveCheckStatus | null | undefined,
  t: (key: string) => string,
  colors: { warning: string; danger: string; accent: string; textSecondary: string },
): { label: string; color: string } | null {
  switch (status) {
    case 'needs_execution':
      return { label: t('goals.checkStatusNeedsExecution'), color: colors.warning };
    case 'partial':
      return { label: t('goals.checkStatusPartial'), color: colors.warning };
    case 'failed':
      return { label: t('goals.checkStatusFailed'), color: colors.danger };
    case 'unsupported':
      return { label: t('goals.checkStatusUnsupported'), color: colors.textSecondary };
    default:
      return null;
  }
}

export function PulseGoalsScreen({
  activePulse,
  objectives,
  client,
  loading = false,
  refreshing = false,
  errorMessage = null,
  openCreateSignal = 0,
  onRefresh,
  onObjectivesChanged,
}: PulseGoalsScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t, locale } = useI18n();
  const insets = useSafeAreaInsets();

  const [optimisticStatus, setOptimisticStatus] = useState<Record<string, string>>({});
  const [reconciledObjectives, setReconciledObjectives] = useState<
    Record<string, { readonly objective: PulseObjective; readonly sourceObjectives: readonly PulseObjective[] }>
  >({});
  const [busyGoalIds, setBusyGoalIds] = useState<Record<string, boolean>>({});
  const [hiddenIds, setHiddenIds] = useState<Record<string, boolean>>({});
  const [checkingId, setCheckingId] = useState<string | null>(null);
  const [menuObjective, setMenuObjective] = useState<PulseObjective | null>(null);
  const [editorVisible, setEditorVisible] = useState(false);
  const [editorCategory, setEditorCategory] = useState<PulseObjectiveCategory>('custom');
  const [editingObjective, setEditingObjective] = useState<PulseObjective | null>(null);
  const [savingEditor, setSavingEditor] = useState(false);
  const [editorError, setEditorError] = useState<string | null>(null);
  const [toastMessage, setToastMessage] = useState<string | null>(null);

  const busyGoalIdsRef = useRef<Set<string>>(new Set());
  const objectivesRef = useRef<readonly PulseObjective[]>(objectives);
  objectivesRef.current = objectives;

  const beginGoalBusy = useCallback((goalId: string): boolean => {
    if (busyGoalIdsRef.current.has(goalId)) return false;
    busyGoalIdsRef.current.add(goalId);
    setBusyGoalIds((prev) => ({ ...prev, [goalId]: true }));
    return true;
  }, []);

  const endGoalBusy = useCallback((goalId: string) => {
    busyGoalIdsRef.current.delete(goalId);
    setBusyGoalIds((prev) => {
      if (!prev[goalId]) return prev;
      const next = { ...prev };
      delete next[goalId];
      return next;
    });
  }, []);

  const clearOptimisticFor = useCallback((goalId: string) => {
    setOptimisticStatus((prev) => {
      if (!(goalId in prev)) return prev;
      const next = { ...prev };
      delete next[goalId];
      return next;
    });
  }, []);

  const recordReconciledObjective = useCallback(
    (goalId: string, updated: PulseObjective) => {
      const currentSnapshot = objectivesRef.current;
      setReconciledObjectives((prev) => ({
        ...prev,
        [goalId]: { objective: updated, sourceObjectives: currentSnapshot },
      }));
    },
    [],
  );

  // Reconcile local overrides whenever authoritative `objectives` prop updates from server.
  useEffect(() => {
    setReconciledObjectives((prev) => {
      let changed = false;
      const next: typeof prev = {};
      for (const [id, entry] of Object.entries(prev)) {
        if (entry.sourceObjectives === objectives) {
          next[id] = entry;
        } else {
          changed = true;
        }
      }
      return changed ? next : prev;
    });
    setOptimisticStatus((prev) => {
      let changed = false;
      const next: Record<string, string> = {};
      for (const [id, status] of Object.entries(prev)) {
        if (busyGoalIdsRef.current.has(id)) {
          next[id] = status;
        } else {
          changed = true;
        }
      }
      return changed ? next : prev;
    });
    setHiddenIds((prev) => {
      const present = new Set(objectives.map((o) => o.objective_id));
      let changed = false;
      const next: Record<string, boolean> = {};
      for (const [id, hidden] of Object.entries(prev)) {
        if (hidden && (busyGoalIdsRef.current.has(id) || !present.has(id))) {
          if (busyGoalIdsRef.current.has(id)) {
            next[id] = true;
          } else {
            changed = true;
          }
        } else if (hidden) {
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [objectives]);

  useEffect(() => {
    if (openCreateSignal > 0) {
      setEditingObjective(null);
      setEditorCategory('custom');
      setEditorError(null);
      setEditorVisible(true);
    }
  }, [openCreateSignal]);

  const effectiveObjectives = useMemo(
    () =>
      objectives
        .filter((o) => !hiddenIds[o.objective_id] && o.status !== 'archived')
        .map((o) => {
          const reconciled = reconciledObjectives[o.objective_id];
          const base =
            reconciled && reconciled.sourceObjectives === objectives ? reconciled.objective : o;
          return optimisticStatus[o.objective_id]
            ? { ...base, status: optimisticStatus[o.objective_id] }
            : base;
        })
        .filter((o) => o.status !== 'archived'),
    [hiddenIds, objectives, optimisticStatus, reconciledObjectives],
  );

  const trackedGoals = useMemo(
    () => effectiveObjectives.filter((o) => o.status !== 'suggested'),
    [effectiveObjectives],
  );

  const suggestedGoals = useMemo(
    () => effectiveObjectives.filter((o) => o.status === 'suggested'),
    [effectiveObjectives],
  );

  const handleToggleCompleted = async (goal: PulseObjective) => {
    if (!beginGoalBusy(goal.objective_id)) return;
    const prevStatus = goal.status;
    const nextStatus = prevStatus === 'completed' ? 'active' : 'completed';
    setOptimisticStatus((prev) => ({ ...prev, [goal.objective_id]: nextStatus }));
    setToastMessage(null);
    void Haptics.selectionAsync().catch(() => undefined);

    try {
      let updated: PulseObjective | undefined;
      if (client) {
        updated = await client.updateObjective(goal.objective_id, { status: nextStatus });
      }
      const authoritative: PulseObjective =
        updated && typeof updated === 'object'
          ? { ...goal, ...updated }
          : { ...goal, status: nextStatus };
      recordReconciledObjective(goal.objective_id, authoritative);
      clearOptimisticFor(goal.objective_id);
      onObjectivesChanged?.();
    } catch {
      // Remove failed optimistic override so server state is restored cleanly
      clearOptimisticFor(goal.objective_id);
      setToastMessage(t('objectives.updateFailed'));
    } finally {
      endGoalBusy(goal.objective_id);
    }
  };

  const handleConfirmSuggested = async (goal: PulseObjective) => {
    if (!beginGoalBusy(goal.objective_id)) return;
    setOptimisticStatus((prev) => ({ ...prev, [goal.objective_id]: 'active' }));
    setToastMessage(null);
    try {
      let updated: PulseObjective | undefined;
      if (client) {
        updated = await client.updateObjective(goal.objective_id, {
          confirm: true,
          status: 'active',
        });
      }
      const authoritative: PulseObjective =
        updated && typeof updated === 'object'
          ? { ...goal, ...updated }
          : { ...goal, status: 'active' };
      recordReconciledObjective(goal.objective_id, authoritative);
      clearOptimisticFor(goal.objective_id);
      onObjectivesChanged?.();
    } catch {
      clearOptimisticFor(goal.objective_id);
      setToastMessage(t('objectives.updateFailed'));
    } finally {
      endGoalBusy(goal.objective_id);
    }
  };

  const handleDismissSuggested = async (goal: PulseObjective) => {
    if (!beginGoalBusy(goal.objective_id)) return;
    setHiddenIds((prev) => ({ ...prev, [goal.objective_id]: true }));
    setToastMessage(null);
    try {
      if (client) {
        await client.deleteObjective(goal.objective_id);
      }
      onObjectivesChanged?.();
    } catch {
      setHiddenIds((prev) => {
        const next = { ...prev };
        delete next[goal.objective_id];
        return next;
      });
      setToastMessage(t('objectives.updateFailed'));
    } finally {
      endGoalBusy(goal.objective_id);
    }
  };

  const handleCheckNow = async (goal: PulseObjective) => {
    setMenuObjective(null);
    if (!client || checkingId === goal.objective_id) return;
    if (!beginGoalBusy(goal.objective_id)) return;
    setCheckingId(goal.objective_id);
    setToastMessage(null);
    try {
      const res = await client.checkObjectiveNow(goal.objective_id);
      if (res?.objective && typeof res.objective === 'object') {
        recordReconciledObjective(goal.objective_id, { ...goal, ...res.objective });
      }
      setToastMessage(res.summary || t('goals.checkTriggered'));
      onObjectivesChanged?.();
    } catch {
      setToastMessage(t('goals.checkFailed'));
    } finally {
      setCheckingId(null);
      endGoalBusy(goal.objective_id);
    }
  };

  const handleTogglePause = async (goal: PulseObjective) => {
    setMenuObjective(null);
    if (!beginGoalBusy(goal.objective_id)) return;
    const nextStatus = goal.status === 'paused' ? 'active' : 'paused';
    setOptimisticStatus((prev) => ({ ...prev, [goal.objective_id]: nextStatus }));
    setToastMessage(null);
    try {
      let updated: PulseObjective | undefined;
      if (client) {
        updated = await client.updateObjective(goal.objective_id, { status: nextStatus });
      }
      const authoritative: PulseObjective =
        updated && typeof updated === 'object'
          ? { ...goal, ...updated }
          : { ...goal, status: nextStatus };
      recordReconciledObjective(goal.objective_id, authoritative);
      clearOptimisticFor(goal.objective_id);
      onObjectivesChanged?.();
    } catch {
      clearOptimisticFor(goal.objective_id);
      setToastMessage(t('objectives.updateFailed'));
    } finally {
      endGoalBusy(goal.objective_id);
    }
  };

  const handleDeleteGoal = async (goal: PulseObjective) => {
    setMenuObjective(null);
    if (!beginGoalBusy(goal.objective_id)) return;
    setHiddenIds((prev) => ({ ...prev, [goal.objective_id]: true }));
    setToastMessage(null);
    try {
      if (client) {
        await client.deleteObjective(goal.objective_id);
      }
      onObjectivesChanged?.();
    } catch {
      setHiddenIds((prev) => {
        const next = { ...prev };
        delete next[goal.objective_id];
        return next;
      });
      setToastMessage(t('goals.deleteFailed'));
    } finally {
      endGoalBusy(goal.objective_id);
    }
  };

  const handleCreateGoal = async (input: CreateObjectiveInput) => {
    setSavingEditor(true);
    setEditorError(null);
    try {
      if (client) {
        await client.createObjective(input);
      }
      setEditorVisible(false);
      onObjectivesChanged?.();
    } catch {
      setEditorError(t('objectives.createFailed'));
    } finally {
      setSavingEditor(false);
    }
  };

  const handleUpdateGoal = async (objectiveId: string, input: UpdateObjectiveInput) => {
    if (!beginGoalBusy(objectiveId)) return;
    setSavingEditor(true);
    setEditorError(null);
    try {
      let updated: PulseObjective | undefined;
      if (client) {
        updated = await client.updateObjective(objectiveId, input);
      }
      const existing = objectivesRef.current.find((o) => o.objective_id === objectiveId);
      if (existing && updated && typeof updated === 'object') {
        recordReconciledObjective(objectiveId, { ...existing, ...updated });
      }
      clearOptimisticFor(objectiveId);
      setEditorVisible(false);
      setEditingObjective(null);
      onObjectivesChanged?.();
    } catch {
      clearOptimisticFor(objectiveId);
      setEditorError(t('objectives.updateFailed'));
    } finally {
      setSavingEditor(false);
      endGoalBusy(objectiveId);
    }
  };

  const openNewGoalForCategory = (cat: PulseObjectiveCategory) => {
    setEditingObjective(null);
    setEditorCategory(cat);
    setEditorError(null);
    setEditorVisible(true);
  };

  const listBottomPadding = DOCK_HEIGHT + Math.max(insets.bottom, 12) + 28;

  return (
    <View style={[styles.screen, { backgroundColor: tokens.colors.background }]}>
      <FlatList
        testID="pulse-goals-list"
        data={trackedGoals}
        keyExtractor={(item) => item.objective_id}
        initialNumToRender={12}
        maxToRenderPerBatch={10}
        windowSize={7}
        removeClippedSubviews={Platform.OS === 'android'}
        refreshing={refreshing}
        onRefresh={onRefresh}
        contentContainerStyle={[
          styles.listContent,
          { paddingBottom: listBottomPadding },
        ]}
        ListHeaderComponent={
          <View style={styles.headerBlock}>
            <Text
              testID="goals-screen-title"
              maxFontSizeMultiplier={1.4}
              style={[
                styles.screenTitle,
                { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.xxl },
              ]}
            >
              {t('goals.title')}
            </Text>

            {errorMessage ? (
              <View
                testID="goals-error-banner"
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
                    testID="goals-retry-button"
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

            {toastMessage ? (
              <Text
                testID="goals-toast"
                style={[styles.toastText, { color: tokens.colors.textSecondary }]}
              >
                {toastMessage}
              </Text>
            ) : null}

            {/* Green Tracking Section Header (Muse Print 4) */}
            <View style={styles.sectionHeaderRow}>
              <View style={styles.trackingTitleWrap}>
                <View
                  testID="goals-tracking-dot"
                  style={[styles.greenDot, { backgroundColor: tokens.colors.success }]}
                />
                <Text
                  maxFontSizeMultiplier={1.4}
                  style={[styles.trackingTitle, { color: tokens.colors.success }]}
                >
                  {t('goals.trackingSection')}
                </Text>
              </View>

              <Pressable
                testID="goals-tracking-add"
                accessibilityRole="button"
                accessibilityLabel={t('goals.newGoalTitle')}
                onPress={() => openNewGoalForCategory('custom')}
                style={styles.iconHitbox}
              >
                <PulseIcon name="plus" size={18} color={tokens.colors.textSecondary} />
              </Pressable>
            </View>
          </View>
        }
        renderItem={({ item }) => {
          const isCompleted = item.status === 'completed';
          const isPaused = item.status === 'paused';
          const isChecking = checkingId === item.objective_id;
          const isBusy = Boolean(busyGoalIds[item.objective_id]);
          const badge = resolveStatusBadge(item.last_check_status, t, tokens.colors);
          const nextCheck = formatCheckTime(item.next_check_at, locale);

          return (
            <View
              testID={`goal-row-${item.objective_id}`}
              style={[styles.goalRow, { borderBottomColor: tokens.colors.divider }]}
            >
              <Pressable
                testID={`goal-checkbox-${item.objective_id}`}
                accessibilityRole="checkbox"
                accessibilityLabel={item.title}
                accessibilityState={{ checked: isCompleted, disabled: isBusy }}
                disabled={isBusy}
                onPress={() => void handleToggleCompleted(item)}
                style={styles.checkboxHitbox}
              >
                <View
                  style={[
                    styles.checkboxBox,
                    {
                      borderColor: isCompleted
                        ? tokens.colors.success
                        : tokens.colors.textMuted,
                      backgroundColor: isCompleted
                        ? tokens.colors.success
                        : 'transparent',
                    },
                  ]}
                >
                  {isCompleted ? (
                    <PulseIcon name="check" size={13} color={tokens.colors.accentContrast} />
                  ) : null}
                </View>
              </Pressable>

              <View style={styles.goalTextCol}>
                <View style={styles.goalTitleLine}>
                  <Text
                    maxFontSizeMultiplier={1.4}
                    style={[
                      styles.goalTitle,
                      {
                        color: isCompleted
                          ? tokens.colors.textMuted
                          : tokens.colors.textPrimary,
                        textDecorationLine: isCompleted ? 'line-through' : 'none',
                      },
                    ]}
                  >
                    {item.title}
                  </Text>
                  {isPaused ? (
                    <Text style={[styles.pausedTag, { color: tokens.colors.textMuted }]}>
                      {t('objectives.statusPaused')}
                    </Text>
                  ) : null}
                </View>

                {item.last_check_summary ? (
                  <Text
                    numberOfLines={2}
                    maxFontSizeMultiplier={1.4}
                    style={[styles.goalMeta, { color: tokens.colors.textSecondary }]}
                  >
                    {item.last_check_summary}
                  </Text>
                ) : item.description ? (
                  <Text
                    numberOfLines={2}
                    maxFontSizeMultiplier={1.4}
                    style={[styles.goalMeta, { color: tokens.colors.textSecondary }]}
                  >
                    {item.description}
                  </Text>
                ) : null}

                <View style={styles.metaBadgesRow}>
                  {badge ? (
                    <Pressable
                      testID={`goal-status-badge-${item.objective_id}`}
                      accessibilityRole="button"
                      disabled={isBusy}
                      onPress={() => void handleCheckNow(item)}
                      style={[
                        styles.statusChip,
                        { borderColor: badge.color, backgroundColor: tokens.colors.surface },
                      ]}
                    >
                      <Text style={[styles.statusChipText, { color: badge.color }]}>
                        {badge.label}
                      </Text>
                    </Pressable>
                  ) : null}
                  {nextCheck && !isCompleted && !isPaused ? (
                    <Text style={[styles.nextCheckText, { color: tokens.colors.textMuted }]}>
                      {t('goals.nextCheck', { time: nextCheck })}
                    </Text>
                  ) : null}
                </View>
              </View>

              <Pressable
                testID={`goal-menu-${item.objective_id}`}
                accessibilityRole="button"
                accessibilityLabel={t('goals.goalActionsFor', { title: item.title })}
                disabled={isBusy}
                onPress={() => setMenuObjective(item)}
                style={styles.iconHitbox}
              >
                {isChecking || isBusy ? (
                  <ActivityIndicator size="small" color={tokens.colors.accent} />
                ) : (
                  <PulseIcon name="more" size={18} color={tokens.colors.textSecondary} />
                )}
              </Pressable>
            </View>
          );
        }}
        ListEmptyComponent={
          loading ? (
            <View style={styles.emptyTracking}>
              <ActivityIndicator size="small" color={tokens.colors.accent} />
            </View>
          ) : (
            <View testID="goals-empty-tracking" style={styles.emptyTracking}>
              <Text style={[styles.emptyTrackingText, { color: tokens.colors.textMuted }]}>
                {t('goals.emptyTracking')}
              </Text>
            </View>
          )
        }
        ListFooterComponent={
          <View style={styles.footerBlock}>
            {/* Suggested Objectives by Pulse */}
            {suggestedGoals.length > 0 ? (
              <View style={styles.suggestedSection}>
                <Text
                  maxFontSizeMultiplier={1.4}
                  style={[styles.sectionSubTitle, { color: tokens.colors.accent }]}
                >
                  {t('objectives.inferredSection')}
                </Text>
                {suggestedGoals.map((goal) => (
                  <View
                    key={goal.objective_id}
                    testID={`goal-suggested-${goal.objective_id}`}
                    style={[
                      styles.suggestedCard,
                      {
                        backgroundColor: tokens.colors.surface,
                        borderColor: tokens.colors.glassBorder,
                      },
                    ]}
                  >
                    <Text style={[styles.goalTitle, { color: tokens.colors.textPrimary }]}>
                      {goal.title}
                    </Text>
                    {goal.description ? (
                      <Text style={[styles.goalMeta, { color: tokens.colors.textSecondary }]}>
                        {goal.description}
                      </Text>
                    ) : null}
                    <View style={styles.suggestedActions}>
                      <Pressable
                        testID={`goal-confirm-${goal.objective_id}`}
                        accessibilityRole="button"
                        disabled={Boolean(busyGoalIds[goal.objective_id])}
                        onPress={() => void handleConfirmSuggested(goal)}
                        style={[styles.suggestedBtn, { backgroundColor: tokens.colors.accent }]}
                      >
                        <Text style={[styles.suggestedBtnText, { color: tokens.colors.accentContrast }]}>
                          {t('objectives.confirmSuggestion')}
                        </Text>
                      </Pressable>
                      <Pressable
                        testID={`goal-dismiss-suggested-${goal.objective_id}`}
                        accessibilityRole="button"
                        disabled={Boolean(busyGoalIds[goal.objective_id])}
                        onPress={() => void handleDismissSuggested(goal)}
                        style={[
                          styles.suggestedBtn,
                          { borderWidth: StyleSheet.hairlineWidth, borderColor: tokens.colors.glassBorder },
                        ]}
                      >
                        <Text style={[styles.suggestedBtnText, { color: tokens.colors.textSecondary }]}>
                          {t('objectives.dismissSuggestion')}
                        </Text>
                      </Pressable>
                    </View>
                  </View>
                ))}
              </View>
            ) : null}

            {/* Divider + Create a Goal Category List (Muse Print 4) */}
            <View style={[styles.sectionDivider, { backgroundColor: tokens.colors.divider }]} />
            <Text
              maxFontSizeMultiplier={1.4}
              style={[styles.createHeader, { color: tokens.colors.textPrimary }]}
            >
              {t('goals.createSection')}
            </Text>

            {GOAL_CATEGORIES.map((cat) => (
              <Pressable
                key={cat.id}
                testID={`goal-category-${cat.id}`}
                accessibilityRole="button"
                accessibilityLabel={t(cat.labelKey)}
                onPress={() => openNewGoalForCategory(cat.id)}
                style={[styles.categoryRow, { borderBottomColor: tokens.colors.divider }]}
              >
                <View style={styles.categoryLeft}>
                  <View
                    style={[
                      styles.categoryIconBox,
                      { backgroundColor: tokens.colors.surfaceSubtle },
                    ]}
                  >
                    <PulseIcon name={cat.icon} size={17} color={tokens.colors.textPrimary} />
                  </View>
                  <Text
                    maxFontSizeMultiplier={1.4}
                    style={[styles.categoryLabel, { color: tokens.colors.textPrimary }]}
                  >
                    {t(cat.labelKey)}
                  </Text>
                </View>
                <PulseIcon name="plus" size={18} color={tokens.colors.textSecondary} />
              </Pressable>
            ))}
          </View>
        }
      />

      {/* Goal Context Menu In-Tree Sheet */}
      <InTreeSheetOverlay
        visible={Boolean(menuObjective)}
        onClose={() => setMenuObjective(null)}
        closeLabel={t('common.close')}
        testID="goal-menu-sheet"
      >
        {menuObjective ? (
          <View
            style={[
              styles.menuSheet,
              {
                backgroundColor: tokens.colors.backgroundElevated,
                borderTopColor: tokens.colors.glassBorder,
                paddingBottom: Math.max(insets.bottom, 16),
              },
            ]}
          >
            <View style={styles.menuHandleRow}>
              <View style={[styles.menuHandle, { backgroundColor: tokens.colors.divider }]} />
            </View>
            <Text
              numberOfLines={1}
              style={[styles.menuTitle, { color: tokens.colors.textPrimary }]}
            >
              {menuObjective.title}
            </Text>

            <Pressable
              testID="goal-menu-check-now"
              accessibilityRole="button"
              disabled={Boolean(busyGoalIds[menuObjective.objective_id])}
              onPress={() => void handleCheckNow(menuObjective)}
              style={[styles.menuItem, { borderBottomColor: tokens.colors.divider }]}
            >
              <PulseIcon name="refresh" size={18} color={tokens.colors.accent} />
              <Text style={[styles.menuItemText, { color: tokens.colors.textPrimary }]}>
                {t('goals.menuCheckNow')}
              </Text>
            </Pressable>

            <Pressable
              testID="goal-menu-toggle-pause"
              accessibilityRole="button"
              disabled={Boolean(busyGoalIds[menuObjective.objective_id])}
              onPress={() => void handleTogglePause(menuObjective)}
              style={[styles.menuItem, { borderBottomColor: tokens.colors.divider }]}
            >
              <PulseIcon name="bolt" size={18} color={tokens.colors.textPrimary} />
              <Text style={[styles.menuItemText, { color: tokens.colors.textPrimary }]}>
                {menuObjective.status === 'paused'
                  ? t('goals.menuResume')
                  : t('goals.menuPause')}
              </Text>
            </Pressable>

            <Pressable
              testID="goal-menu-edit"
              accessibilityRole="button"
              disabled={Boolean(busyGoalIds[menuObjective.objective_id])}
              onPress={() => {
                const target = menuObjective;
                setMenuObjective(null);
                setEditingObjective(target);
                setEditorCategory(target.category ?? 'custom');
                setEditorError(null);
                setEditorVisible(true);
              }}
              style={[styles.menuItem, { borderBottomColor: tokens.colors.divider }]}
            >
              <PulseIcon name="sliders" size={18} color={tokens.colors.textPrimary} />
              <Text style={[styles.menuItemText, { color: tokens.colors.textPrimary }]}>
                {t('goals.menuEdit')}
              </Text>
            </Pressable>

            <Pressable
              testID="goal-menu-delete"
              accessibilityRole="button"
              disabled={Boolean(busyGoalIds[menuObjective.objective_id])}
              onPress={() => void handleDeleteGoal(menuObjective)}
              style={styles.menuItem}
            >
              <PulseIcon name="close" size={18} color={tokens.colors.danger} />
              <Text style={[styles.menuItemText, { color: tokens.colors.danger }]}>
                {t('goals.menuDelete')}
              </Text>
            </Pressable>
          </View>
        ) : null}
      </InTreeSheetOverlay>

      {/* Create / Edit Goal In-Tree Sheet */}
      <GoalEditorSheet
        visible={editorVisible}
        pulseId={activePulse.pulse_id}
        initialCategory={editorCategory}
        editingObjective={editingObjective}
        saving={savingEditor}
        errorMessage={editorError}
        onClose={() => {
          setEditorVisible(false);
          setEditingObjective(null);
        }}
        onSubmitCreate={handleCreateGoal}
        onSubmitUpdate={handleUpdateGoal}
      />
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
    marginBottom: 14,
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
  sectionHeaderRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginBottom: 4,
  },
  trackingTitleWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  greenDot: {
    width: 9,
    height: 9,
    borderRadius: 5,
  },
  trackingTitle: {
    fontSize: 14,
    fontWeight: '700',
    letterSpacing: 0.2,
  },
  iconHitbox: {
    minWidth: 44,
    minHeight: 44,
    alignItems: 'center',
    justifyContent: 'center',
  },
  goalRow: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    paddingVertical: 12,
    borderBottomWidth: StyleSheet.hairlineWidth,
    gap: 6,
  },
  checkboxHitbox: {
    minWidth: 44,
    minHeight: 44,
    alignItems: 'center',
    justifyContent: 'center',
    marginLeft: -10,
  },
  checkboxBox: {
    width: 22,
    height: 22,
    borderRadius: 7,
    borderWidth: 1.8,
    alignItems: 'center',
    justifyContent: 'center',
  },
  goalTextCol: {
    flex: 1,
    flexShrink: 1,
    gap: 4,
    paddingTop: 10,
  },
  goalTitleLine: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  goalTitle: {
    flex: 1,
    flexShrink: 1,
    fontSize: 15,
    fontWeight: '600',
    lineHeight: 20,
  },
  pausedTag: {
    fontSize: 11,
    fontWeight: '600',
  },
  goalMeta: {
    fontSize: 13,
    lineHeight: 18,
  },
  metaBadgesRow: {
    flexDirection: 'row',
    alignItems: 'center',
    flexWrap: 'wrap',
    gap: 8,
    marginTop: 2,
  },
  statusChip: {
    paddingHorizontal: 9,
    paddingVertical: 3,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
  },
  statusChipText: {
    fontSize: 11,
    fontWeight: '700',
  },
  nextCheckText: {
    fontSize: 11,
    fontWeight: '500',
  },
  emptyTracking: {
    paddingVertical: 18,
  },
  emptyTrackingText: {
    fontSize: 13,
    lineHeight: 19,
  },
  footerBlock: {
    marginTop: 10,
  },
  suggestedSection: {
    gap: 8,
    marginBottom: 14,
  },
  sectionSubTitle: {
    fontSize: 13,
    fontWeight: '700',
    marginBottom: 4,
  },
  suggestedCard: {
    borderRadius: 16,
    borderWidth: StyleSheet.hairlineWidth,
    padding: 14,
    gap: 6,
  },
  suggestedActions: {
    flexDirection: 'row',
    gap: 8,
    marginTop: 6,
  },
  suggestedBtn: {
    minHeight: 36,
    paddingHorizontal: 14,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  suggestedBtnText: {
    fontSize: 12,
    fontWeight: '700',
  },
  sectionDivider: {
    height: StyleSheet.hairlineWidth,
    marginVertical: 14,
  },
  createHeader: {
    fontSize: 15,
    fontWeight: '700',
    marginBottom: 8,
  },
  categoryRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    minHeight: 54,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  categoryLeft: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    flex: 1,
    flexShrink: 1,
  },
  categoryIconBox: {
    width: 34,
    height: 34,
    borderRadius: 17,
    alignItems: 'center',
    justifyContent: 'center',
  },
  categoryLabel: {
    fontSize: 15,
    fontWeight: '500',
  },
  menuSheet: {
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    borderTopWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 20,
  },
  menuHandleRow: {
    alignItems: 'center',
    paddingTop: 10,
    paddingBottom: 6,
  },
  menuHandle: {
    width: 38,
    height: 4,
    borderRadius: 2,
  },
  menuTitle: {
    fontSize: 15,
    fontWeight: '700',
    marginBottom: 8,
  },
  menuItem: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
    minHeight: 50,
    borderBottomWidth: StyleSheet.hairlineWidth,
  },
  menuItemText: {
    fontSize: 15,
    fontWeight: '600',
  },
});
