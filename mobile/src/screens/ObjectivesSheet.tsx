import React, { useEffect, useMemo, useState } from 'react';
import {
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from 'react-native';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { PulseObjective } from '../api/types';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';

export interface ObjectivesSheetProps {
  readonly pulseId: string;
  readonly objectives: readonly PulseObjective[];
  readonly client: OrinMobileClient | null;
  readonly onObjectivesChanged?: () => void;
  readonly onClose: () => void;
}

export function ObjectivesSheet({
  pulseId,
  objectives,
  client,
  onObjectivesChanged,
  onClose,
}: ObjectivesSheetProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();

  const [localList, setLocalList] = useState<readonly PulseObjective[]>(objectives);
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [priority, setPriority] = useState<'low' | 'normal' | 'high'>('normal');
  const [submitting, setSubmitting] = useState(false);
  const [mutationError, setMutationError] = useState<string | null>(null);

  useEffect(() => {
    setLocalList(objectives);
  }, [objectives]);

  const inferredObjectives = useMemo(
    () => localList.filter((obj) => obj.status === 'suggested'),
    [localList],
  );

  const activeObjectives = useMemo(
    () => localList.filter((obj) => obj.status === 'active' || obj.status === 'paused'),
    [localList],
  );

  const handleConfirm = async (objective: PulseObjective) => {
    const previousList = localList;
    setMutationError(null);
    setLocalList((prev) =>
      prev.map((item) =>
        item.objective_id === objective.objective_id ? { ...item, status: 'active' } : item,
      ),
    );
    try {
      if (client) {
        const updated = await client.updateObjective(objective.objective_id, {
          confirm: true,
          status: 'active',
        });
        setLocalList((prev) =>
          prev.map((item) => (item.objective_id === updated.objective_id ? updated : item)),
        );
      }
      onObjectivesChanged?.();
    } catch {
      setLocalList(previousList);
      setMutationError(t('objectives.updateFailed'));
    }
  };

  const handleStatusChange = async (objective: PulseObjective, status: 'paused' | 'archived') => {
    const previousList = localList;
    setMutationError(null);
    setLocalList((prev) =>
      prev.map((item) =>
        item.objective_id === objective.objective_id ? { ...item, status } : item,
      ),
    );
    try {
      if (client) {
        const updated = await client.updateObjective(objective.objective_id, { status });
        setLocalList((prev) =>
          prev.map((item) => (item.objective_id === updated.objective_id ? updated : item)),
        );
      }
      onObjectivesChanged?.();
    } catch {
      setLocalList(previousList);
      setMutationError(t('objectives.updateFailed'));
    }
  };

  const handleCreateObjective = async () => {
    const cleanTitle = title.trim();
    if (!cleanTitle || submitting) return;
    setMutationError(null);
    setSubmitting(true);
    try {
      if (client) {
        const created = await client.createObjective({
          pulse_id: pulseId,
          title: cleanTitle,
          description: description.trim() || undefined,
          priority,
          horizon: 'short_term',
        });
        setLocalList((prev) => [created, ...prev]);
      } else {
        setLocalList((prev) => [
          {
            objective_id: `obj-${Date.now()}`,
            user_id: 'local',
            pulse_id: pulseId,
            project_id: null,
            title: cleanTitle,
            description: description.trim(),
            source_kind: 'declared',
            status: 'active',
            priority,
            horizon: 'short_term',
            autonomy_override: null,
            freshness_score: 1,
            target_date: null,
            created_at: new Date().toISOString(),
            updated_at: new Date().toISOString(),
          },
          ...prev,
        ]);
      }
      setTitle('');
      setDescription('');
      onObjectivesChanged?.();
    } catch {
      setMutationError(t('objectives.createFailed'));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <View
      testID="objectives-sheet"
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
    >
      <View style={styles.header}>
        <Text style={[styles.title, { color: tokens.colors.textPrimary }]}>
          {t('objectives.title')}
        </Text>
        <Pressable testID="objectives-close-button" onPress={onClose}>
          <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600' }}>
            {t('common.close')}
          </Text>
        </Pressable>
      </View>

      <ScrollView contentContainerStyle={styles.content}>
        {mutationError ? (
          <Text
            testID="objectives-mutation-error"
            style={{ color: tokens.colors.danger, fontSize: 13, fontWeight: '600' }}
          >
            {mutationError}
          </Text>
        ) : null}

        {/* Fast 10-second New Objective form */}
        <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
          <Text style={[styles.sectionTitle, { color: tokens.colors.textPrimary }]}>
            {t('objectives.newObjectiveTitle')}
          </Text>
          <TextInput
            testID="objective-title-input"
            value={title}
            onChangeText={setTitle}
            placeholder={t('objectives.titlePlaceholder')}
            placeholderTextColor={tokens.colors.textMuted}
            style={[
              styles.input,
              {
                color: tokens.colors.textPrimary,
                backgroundColor: tokens.colors.surfaceSubtle,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          />
          <TextInput
            testID="objective-description-input"
            value={description}
            onChangeText={setDescription}
            placeholder={t('objectives.descriptionPlaceholder')}
            placeholderTextColor={tokens.colors.textMuted}
            style={[
              styles.input,
              {
                color: tokens.colors.textPrimary,
                backgroundColor: tokens.colors.surfaceSubtle,
                borderColor: tokens.colors.glassBorder,
              },
            ]}
          />

          <View style={styles.priorityRow}>
            {(['low', 'normal', 'high'] as const).map((level) => (
              <Pressable
                key={level}
                testID={`objective-priority-${level}`}
                onPress={() => setPriority(level)}
                style={[
                  styles.chip,
                  {
                    backgroundColor:
                      priority === level ? tokens.colors.accent : tokens.colors.surfaceSubtle,
                  },
                ]}
              >
                <Text
                  style={{
                    color:
                      priority === level
                        ? tokens.colors.accentContrast
                        : tokens.colors.textPrimary,
                    fontSize: 12,
                    fontWeight: '600',
                  }}
                >
                  {level === 'low'
                    ? t('objectives.priorityLow')
                    : level === 'normal'
                      ? t('objectives.priorityNormal')
                      : t('objectives.priorityHigh')}
                </Text>
              </Pressable>
            ))}
          </View>

          <Pressable
            testID="objective-create-button"
            accessibilityRole="button"
            disabled={!title.trim() || submitting}
            onPress={() => void handleCreateObjective()}
            style={[
              styles.primaryBtn,
              {
                backgroundColor: tokens.colors.accent,
                opacity: !title.trim() || submitting ? 0.55 : 1,
              },
            ]}
          >
            <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 14 }}>
              {t('objectives.addObjective')}
            </Text>
          </Pressable>
        </LiquidGlassCard>

        {/* Inferred Objectives */}
        {inferredObjectives.length > 0 ? (
          <View style={styles.sectionGroup}>
            <Text style={[styles.sectionLabel, { color: tokens.colors.accent }]}>
              {t('objectives.inferredSection')}
            </Text>
            {inferredObjectives.map((obj) => (
              <LiquidGlassCard
                key={obj.objective_id}
                testID={`objective-inferred-${obj.objective_id}`}
                radius={tokens.radii.lg}
                contentStyle={styles.cardBody}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 15 }}>
                  {obj.title}
                </Text>
                {obj.description ? (
                  <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
                    {obj.description}
                  </Text>
                ) : null}
                <View style={styles.actionRow}>
                  <Pressable
                    testID={`objective-confirm-${obj.objective_id}`}
                    accessibilityRole="button"
                    onPress={() => void handleConfirm(obj)}
                    style={[styles.chip, { backgroundColor: tokens.colors.accent }]}
                  >
                    <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700', fontSize: 12 }}>
                      {t('objectives.confirmSuggestion')}
                    </Text>
                  </Pressable>
                  <Pressable
                    testID={`objective-dismiss-${obj.objective_id}`}
                    accessibilityRole="button"
                    onPress={() => void handleStatusChange(obj, 'archived')}
                    style={[styles.chip, { backgroundColor: tokens.colors.surfaceSubtle }]}
                  >
                    <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600', fontSize: 12 }}>
                      {t('objectives.dismissSuggestion')}
                    </Text>
                  </Pressable>
                </View>
              </LiquidGlassCard>
            ))}
          </View>
        ) : null}

        {/* Active Objectives */}
        <View style={styles.sectionGroup}>
          <Text style={[styles.sectionLabel, { color: tokens.colors.textMuted }]}>
            {t('objectives.activeSection')}
          </Text>
          {activeObjectives.length === 0 ? (
            <LiquidGlassCard radius={tokens.radii.lg} contentStyle={styles.cardBody}>
              <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600' }}>
                {t('objectives.emptyTitle')}
              </Text>
              <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
                {t('objectives.emptySubtitle')}
              </Text>
            </LiquidGlassCard>
          ) : (
            activeObjectives.map((obj) => (
              <LiquidGlassCard
                key={obj.objective_id}
                testID={`objective-active-${obj.objective_id}`}
                radius={tokens.radii.lg}
                contentStyle={styles.cardBody}
              >
                <Text style={{ color: tokens.colors.textPrimary, fontWeight: '700', fontSize: 15 }}>
                  {obj.title}
                </Text>
                {obj.description ? (
                  <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
                    {obj.description}
                  </Text>
                ) : null}
                <View style={styles.actionRow}>
                  <Pressable
                    testID={`objective-pause-${obj.objective_id}`}
                    onPress={() => void handleStatusChange(obj, 'paused')}
                    style={[styles.chip, { backgroundColor: tokens.colors.surfaceSubtle }]}
                  >
                    <Text style={{ color: tokens.colors.textPrimary, fontWeight: '600', fontSize: 12 }}>
                      {t('objectives.pauseObjective')}
                    </Text>
                  </Pressable>
                  <Pressable
                    testID={`objective-archive-${obj.objective_id}`}
                    onPress={() => void handleStatusChange(obj, 'archived')}
                    style={[styles.chip, { backgroundColor: tokens.colors.surfaceSubtle }]}
                  >
                    <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600', fontSize: 12 }}>
                      {t('objectives.archiveObjective')}
                    </Text>
                  </Pressable>
                </View>
              </LiquidGlassCard>
            ))
          )}
        </View>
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
  sectionTitle: {
    fontSize: 16,
    fontWeight: '700',
  },
  sectionGroup: {
    gap: 10,
  },
  sectionLabel: {
    fontSize: 12,
    fontWeight: '700',
    textTransform: 'uppercase',
    letterSpacing: 0.5,
  },
  input: {
    height: 44,
    borderRadius: 14,
    borderWidth: 1,
    paddingHorizontal: 12,
    fontSize: 14,
  },
  priorityRow: {
    flexDirection: 'row',
    gap: 8,
  },
  actionRow: {
    flexDirection: 'row',
    gap: 8,
    marginTop: 2,
  },
  chip: {
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 999,
  },
  primaryBtn: {
    height: 44,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
});
