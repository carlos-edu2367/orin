import React, { useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import type {
  CreateObjectiveInput,
  PulseObjective,
  PulseObjectiveCategory,
  UpdateObjectiveInput,
} from '../api/types';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { InTreeSheetOverlay } from './InTreeSheetOverlay';
import { PulseIcon, type PulseIconName } from './PulseIcon';

export interface GoalCategoryMeta {
  readonly id: PulseObjectiveCategory;
  readonly icon: PulseIconName;
  readonly labelKey: string;
}

export const GOAL_CATEGORIES: readonly GoalCategoryMeta[] = [
  { id: 'health', icon: 'heart', labelKey: 'goals.categoryHealth' },
  { id: 'relationships', icon: 'users', labelKey: 'goals.categoryRelationships' },
  { id: 'finance', icon: 'finance', labelKey: 'goals.categoryFinance' },
  { id: 'career', icon: 'briefcase', labelKey: 'goals.categoryCareer' },
  { id: 'interests', icon: 'palette', labelKey: 'goals.categoryInterests' },
  { id: 'productivity', icon: 'bolt', labelKey: 'goals.categoryProductivity' },
  { id: 'custom', icon: 'spark', labelKey: 'goals.categoryCustom' },
];

const CADENCE_OPTIONS: readonly { readonly minutes: number | null; readonly labelKey: string }[] = [
  { minutes: 360, labelKey: 'goals.cadence6h' },
  { minutes: 720, labelKey: 'goals.cadence12h' },
  { minutes: 1440, labelKey: 'goals.cadenceDaily' },
  { minutes: 10080, labelKey: 'goals.cadenceWeekly' },
  { minutes: null, labelKey: 'goals.cadenceManual' },
];

const PRIORITY_OPTIONS: readonly { readonly value: 'low' | 'normal' | 'high'; readonly labelKey: string }[] = [
  { value: 'low', labelKey: 'objectives.priorityLow' },
  { value: 'normal', labelKey: 'objectives.priorityNormal' },
  { value: 'high', labelKey: 'objectives.priorityHigh' },
];

export interface GoalEditorSheetProps {
  readonly visible: boolean;
  readonly pulseId: string;
  readonly initialCategory?: PulseObjectiveCategory;
  readonly editingObjective?: PulseObjective | null;
  readonly saving?: boolean;
  readonly errorMessage?: string | null;
  readonly onClose: () => void;
  readonly onSubmitCreate: (input: CreateObjectiveInput) => Promise<void> | void;
  readonly onSubmitUpdate: (objectiveId: string, input: UpdateObjectiveInput) => Promise<void> | void;
}

export function GoalEditorSheet({
  visible,
  pulseId,
  initialCategory = 'custom',
  editingObjective = null,
  saving = false,
  errorMessage = null,
  onClose,
  onSubmitCreate,
  onSubmitUpdate,
}: GoalEditorSheetProps): React.ReactElement | null {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const insets = useSafeAreaInsets();

  const [category, setCategory] = useState<PulseObjectiveCategory>(initialCategory);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [cadenceMinutes, setCadenceMinutes] = useState<number | null>(1440);
  const [priority, setPriority] = useState<'low' | 'normal' | 'high'>('normal');
  const [sourcesText, setSourcesText] = useState('');

  useEffect(() => {
    if (!visible) return;
    if (editingObjective) {
      setCategory(editingObjective.category ?? 'custom');
      setTitle(editingObjective.title);
      setDescription(editingObjective.description ?? '');
      setCadenceMinutes(
        typeof editingObjective.cadence_minutes === 'number'
          ? editingObjective.cadence_minutes
          : null,
      );
      setPriority(
        editingObjective.priority === 'low' || editingObjective.priority === 'high'
          ? editingObjective.priority
          : 'normal',
      );
      const rawSources = editingObjective.tracking_config?.sources;
      setSourcesText(Array.isArray(rawSources) ? rawSources.join(', ') : '');
    } else {
      setCategory(initialCategory);
      setTitle('');
      setDescription('');
      setCadenceMinutes(1440);
      setPriority('normal');
      setSourcesText('');
    }
  }, [editingObjective, initialCategory, visible]);

  const handleSave = async () => {
    const cleanTitle = title.trim();
    if (!cleanTitle || saving) return;

    const parsedSources = sourcesText
      .split(/[\n,]/)
      .map((s) => s.trim())
      .filter(Boolean);

    const trackingConfig =
      parsedSources.length > 0
        ? {
            ...(editingObjective?.tracking_config ?? {}),
            sources: parsedSources,
          }
        : editingObjective?.tracking_config ?? null;

    if (editingObjective) {
      await onSubmitUpdate(editingObjective.objective_id, {
        title: cleanTitle,
        description: description.trim(),
        category,
        cadence_minutes: cadenceMinutes,
        priority,
        ...(trackingConfig ? { tracking_config: trackingConfig } : {}),
      });
    } else {
      await onSubmitCreate({
        pulse_id: pulseId,
        title: cleanTitle,
        description: description.trim(),
        category,
        cadence_minutes: cadenceMinutes,
        priority,
        ...(trackingConfig ? { tracking_config: trackingConfig } : {}),
      });
    }
  };

  return (
    <InTreeSheetOverlay
      visible={visible}
      onClose={onClose}
      closeLabel={t('common.close')}
      testID="goal-editor-sheet"
      backdropTestID="goal-editor-backdrop"
      keyboardAvoiding
    >
      <View
        style={[
          styles.sheet,
          {
            backgroundColor: tokens.colors.backgroundElevated,
            borderTopColor: tokens.colors.glassBorder,
            paddingBottom: Math.max(insets.bottom, 16),
          },
        ]}
      >
        <View style={styles.handleRow}>
          <View style={[styles.handle, { backgroundColor: tokens.colors.divider }]} />
        </View>

        <View style={styles.headerRow}>
          <Text
            maxFontSizeMultiplier={1.4}
            style={[styles.headerTitle, { color: tokens.colors.textPrimary }]}
          >
            {editingObjective ? t('goals.editGoalTitle') : t('goals.newGoalTitle')}
          </Text>
          <Pressable
            testID="goal-editor-close"
            accessibilityRole="button"
            accessibilityLabel={t('common.close')}
            onPress={onClose}
            style={styles.closeBtn}
          >
            <PulseIcon name="close" size={18} color={tokens.colors.textSecondary} />
          </Pressable>
        </View>

        <ScrollView
          style={styles.scroll}
          contentContainerStyle={styles.scrollContent}
          keyboardShouldPersistTaps="handled"
        >
          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('goals.categoryLabel')}
          </Text>
          <View style={styles.chipsWrap}>
            {GOAL_CATEGORIES.map((cat) => {
              const selected = category === cat.id;
              return (
                <Pressable
                  key={cat.id}
                  testID={`goal-editor-category-${cat.id}`}
                  accessibilityRole="button"
                  accessibilityState={{ selected }}
                  onPress={() => setCategory(cat.id)}
                  style={[
                    styles.chip,
                    {
                      backgroundColor: selected
                        ? tokens.colors.accentSoft
                        : tokens.colors.surface,
                      borderColor: selected
                        ? tokens.colors.accent
                        : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <PulseIcon
                    name={cat.icon}
                    size={14}
                    color={selected ? tokens.colors.accent : tokens.colors.textSecondary}
                  />
                  <Text
                    style={[
                      styles.chipText,
                      {
                        color: selected
                          ? tokens.colors.accent
                          : tokens.colors.textPrimary,
                      },
                    ]}
                  >
                    {t(cat.labelKey)}
                  </Text>
                </Pressable>
              );
            })}
          </View>

          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('goals.titleLabel')}
          </Text>
          <TextInput
            testID="goal-editor-title-input"
            value={title}
            onChangeText={setTitle}
            placeholder={t('goals.titlePlaceholder')}
            placeholderTextColor={tokens.colors.textMuted}
            style={[
              styles.input,
              {
                color: tokens.colors.textPrimary,
                backgroundColor: tokens.colors.surface,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          />

          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('goals.descriptionLabel')}
          </Text>
          <TextInput
            testID="goal-editor-desc-input"
            value={description}
            onChangeText={setDescription}
            multiline
            placeholder={t('goals.descriptionPlaceholder')}
            placeholderTextColor={tokens.colors.textMuted}
            style={[
              styles.input,
              styles.multilineInput,
              {
                color: tokens.colors.textPrimary,
                backgroundColor: tokens.colors.surface,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          />

          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('goals.cadenceLabel')}
          </Text>
          <View style={styles.chipsWrap}>
            {CADENCE_OPTIONS.map((opt) => {
              const selected = cadenceMinutes === opt.minutes;
              return (
                <Pressable
                  key={String(opt.minutes)}
                  testID={`goal-editor-cadence-${opt.minutes ?? 'manual'}`}
                  accessibilityRole="button"
                  accessibilityState={{ selected }}
                  onPress={() => setCadenceMinutes(opt.minutes)}
                  style={[
                    styles.chip,
                    {
                      backgroundColor: selected
                        ? tokens.colors.accentSoft
                        : tokens.colors.surface,
                      borderColor: selected
                        ? tokens.colors.accent
                        : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text
                    style={[
                      styles.chipText,
                      {
                        color: selected
                          ? tokens.colors.accent
                          : tokens.colors.textPrimary,
                      },
                    ]}
                  >
                    {t(opt.labelKey)}
                  </Text>
                </Pressable>
              );
            })}
          </View>

          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('objectives.priorityLabel')}
          </Text>
          <View style={styles.chipsWrap}>
            {PRIORITY_OPTIONS.map((opt) => {
              const selected = priority === opt.value;
              return (
                <Pressable
                  key={opt.value}
                  testID={`goal-editor-priority-${opt.value}`}
                  accessibilityRole="button"
                  accessibilityState={{ selected }}
                  onPress={() => setPriority(opt.value)}
                  style={[
                    styles.chip,
                    {
                      backgroundColor: selected
                        ? tokens.colors.accentSoft
                        : tokens.colors.surface,
                      borderColor: selected
                        ? tokens.colors.accent
                        : tokens.colors.glassBorder,
                    },
                  ]}
                >
                  <Text
                    style={[
                      styles.chipText,
                      {
                        color: selected
                          ? tokens.colors.accent
                          : tokens.colors.textPrimary,
                      },
                    ]}
                  >
                    {t(opt.labelKey)}
                  </Text>
                </Pressable>
              );
            })}
          </View>

          <Text style={[styles.label, { color: tokens.colors.textSecondary }]}>
            {t('goals.sourcesLabel')}
          </Text>
          <TextInput
            testID="goal-editor-sources-input"
            value={sourcesText}
            onChangeText={setSourcesText}
            placeholder={t('goals.sourcesPlaceholder')}
            placeholderTextColor={tokens.colors.textMuted}
            style={[
              styles.input,
              {
                color: tokens.colors.textPrimary,
                backgroundColor: tokens.colors.surface,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          />

          {errorMessage ? (
            <Text
              testID="goal-editor-error"
              style={[styles.errorText, { color: tokens.colors.danger }]}
            >
              {errorMessage}
            </Text>
          ) : null}
        </ScrollView>

        <View style={[styles.footerRow, { borderTopColor: tokens.colors.divider }]}>
          <Pressable
            testID="goal-editor-cancel"
            accessibilityRole="button"
            onPress={onClose}
            style={[styles.cancelBtn, { borderColor: tokens.colors.glassBorder }]}
          >
            <Text style={[styles.btnText, { color: tokens.colors.textSecondary }]}>
              {t('common.cancel')}
            </Text>
          </Pressable>
          <Pressable
            testID="goal-editor-save"
            accessibilityRole="button"
            accessibilityState={{ busy: saving, disabled: !title.trim() || saving }}
            disabled={!title.trim() || saving}
            onPress={() => void handleSave()}
            style={[
              styles.saveBtn,
              {
                backgroundColor: tokens.colors.accent,
                opacity: !title.trim() || saving ? 0.5 : 1,
              },
            ]}
          >
            {saving ? (
              <ActivityIndicator size="small" color={tokens.colors.accentContrast} />
            ) : (
              <Text style={[styles.btnText, { color: tokens.colors.accentContrast }]}>
                {t('common.save')}
              </Text>
            )}
          </Pressable>
        </View>
      </View>
    </InTreeSheetOverlay>
  );
}

const styles = StyleSheet.create({
  sheet: {
    borderTopLeftRadius: 24,
    borderTopRightRadius: 24,
    borderTopWidth: StyleSheet.hairlineWidth,
    maxHeight: '86%',
  },
  handleRow: {
    alignItems: 'center',
    paddingTop: 10,
    paddingBottom: 4,
  },
  handle: {
    width: 38,
    height: 4,
    borderRadius: 2,
  },
  headerRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 18,
    paddingVertical: 10,
  },
  headerTitle: {
    fontSize: 17,
    fontWeight: '700',
  },
  closeBtn: {
    minWidth: 44,
    minHeight: 44,
    alignItems: 'center',
    justifyContent: 'center',
  },
  scroll: {
    maxHeight: 460,
  },
  scrollContent: {
    paddingHorizontal: 18,
    paddingBottom: 16,
    gap: 10,
  },
  label: {
    fontSize: 12,
    fontWeight: '700',
    marginTop: 4,
  },
  chipsWrap: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  chip: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    minHeight: 36,
    paddingHorizontal: 12,
    paddingVertical: 7,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
  },
  chipText: {
    fontSize: 13,
    fontWeight: '600',
  },
  input: {
    borderRadius: 14,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 13,
    paddingVertical: 11,
    fontSize: 15,
  },
  multilineInput: {
    minHeight: 74,
    textAlignVertical: 'top',
  },
  errorText: {
    fontSize: 12,
    fontWeight: '600',
    marginTop: 4,
  },
  footerRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'flex-end',
    gap: 10,
    paddingHorizontal: 18,
    paddingTop: 12,
    borderTopWidth: StyleSheet.hairlineWidth,
  },
  cancelBtn: {
    minHeight: 44,
    paddingHorizontal: 18,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
    justifyContent: 'center',
  },
  saveBtn: {
    minHeight: 44,
    paddingHorizontal: 22,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  btnText: {
    fontSize: 14,
    fontWeight: '700',
  },
});
