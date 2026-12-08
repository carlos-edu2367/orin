import React, { useEffect, useRef, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, View } from 'react-native';
import * as Haptics from 'expo-haptics';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import {
  OrinApiError,
  type ProactiveActionGroup,
  type ProactiveActionOption,
  type ResolveProactiveActionResponse,
} from '../api/types';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { PulseIcon } from './PulseIcon';

export interface ProactiveActionBlockProps {
  readonly pulseId: string;
  readonly messageId: string;
  readonly group: ProactiveActionGroup;
  readonly client: OrinMobileClient | null;
  readonly offline?: boolean;
  readonly onResolved?: (
    option: ProactiveActionOption,
    response: ResolveProactiveActionResponse,
  ) => void;
  readonly onConflictReload?: () => void;
}

export function ProactiveActionBlock({
  pulseId,
  messageId,
  group,
  client,
  offline = false,
  onResolved,
  onConflictReload,
}: ProactiveActionBlockProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const [pendingOptionId, setPendingOptionId] = useState<string | null>(null);
  const [localResolvedOptionId, setLocalResolvedOptionId] = useState<string | null>(
    group.resolved_option_id ?? null,
  );
  const [localExecutionStatus, setLocalExecutionStatus] = useState<string | null>(
    group.execution_status ?? null,
  );
  const [feedbackMessage, setFeedbackMessage] = useState<string | null>(null);
  const [isErrorFeedback, setIsErrorFeedback] = useState(false);
  const [lastAttemptedOption, setLastAttemptedOption] = useState<ProactiveActionOption | null>(
    null,
  );
  const inFlightRef = useRef(false);
  const conflictTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (group.resolved_option_id) {
      setLocalResolvedOptionId(group.resolved_option_id);
    }
    if (group.execution_status) {
      setLocalExecutionStatus(group.execution_status);
    }
  }, [group.execution_status, group.resolved_option_id]);

  useEffect(() => {
    return () => {
      if (conflictTimerRef.current !== null) {
        clearTimeout(conflictTimerRef.current);
      }
    };
  }, []);

  const resolvedOptionId = group.resolved_option_id ?? localResolvedOptionId;
  const isResolved = Boolean(resolvedOptionId);
  const isBusy = pendingOptionId !== null;

  const handleSelectOption = async (option: ProactiveActionOption) => {
    if (isResolved || isBusy || inFlightRef.current) return;
    if (offline || !client) {
      setFeedbackMessage(t('chat.offlineActionUnavailable'));
      setIsErrorFeedback(true);
      return;
    }

    inFlightRef.current = true;
    setPendingOptionId(option.id);
    setLastAttemptedOption(option);
    setFeedbackMessage(null);
    setIsErrorFeedback(false);
    void Haptics.selectionAsync().catch(() => undefined);

    try {
      const response = await client.resolveProactiveAction(pulseId, {
        message_id: messageId,
        group_id: group.action_group_id,
        option_id: option.id,
        resolved_via: 'android',
      });
      setLocalResolvedOptionId(option.id);
      setLocalExecutionStatus(response.execution_status ?? null);
      void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(
        () => undefined,
      );
      onResolved?.(option, response);
    } catch (error) {
      if (error instanceof OrinApiError && error.status === 409) {
        const code = (error.code || '').toLowerCase();
        if (code === 'action_in_progress') {
          setFeedbackMessage(t('chat.actionInProgress'));
          setIsErrorFeedback(false);
          conflictTimerRef.current = setTimeout(() => {
            onConflictReload?.();
          }, 800);
        } else {
          // action_already_resolved or action_option_mismatch
          setFeedbackMessage(t('chat.actionAlreadyResolved'));
          setIsErrorFeedback(false);
          onConflictReload?.();
        }
      } else {
        setFeedbackMessage(t('chat.actionResolveFailed'));
        setIsErrorFeedback(true);
      }
    } finally {
      inFlightRef.current = false;
      setPendingOptionId(null);
    }
  };

  const executionStatusLabel = (() => {
    if (!localExecutionStatus) return null;
    if (localExecutionStatus === 'queued') return t('chat.actionStatusQueued');
    if (localExecutionStatus === 'running') return t('chat.actionStatusRunning');
    if (localExecutionStatus === 'failed') return t('chat.actionStatusFailed');
    if (localExecutionStatus === 'approved') return t('chat.actionStatusApproved');
    return null;
  })();

  return (
    <View
      testID={`proactive-action-group-${group.action_group_id}`}
      style={styles.container}
    >
      {group.prompt ? (
        <Text
          maxFontSizeMultiplier={1.4}
          style={[
            styles.promptText,
            { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm },
          ]}
        >
          {group.prompt}
        </Text>
      ) : null}

      <View style={styles.optionsColumn}>
        {group.options.map((option) => {
          const isThisPending = pendingOptionId === option.id;
          const isThisSelected = resolvedOptionId === option.id;
          const isDisabled = isResolved || isBusy;
          const isDimmed = isResolved && !isThisSelected;
          const isPrimary = option.style === 'primary';

          return (
            <Pressable
              key={option.id}
              testID={`proactive-action-option-${option.id}`}
              accessibilityRole="button"
              accessibilityLabel={option.label}
              accessibilityState={{
                disabled: isDisabled,
                busy: isThisPending,
                selected: isThisSelected,
              }}
              disabled={isDisabled}
              onPress={() => void handleSelectOption(option)}
              style={[
                styles.optionButton,
                {
                  borderStyle: isThisSelected ? 'solid' : 'dashed',
                  borderColor: isThisSelected
                    ? tokens.colors.accent
                    : isPrimary && !isDimmed
                      ? tokens.colors.accent
                      : tokens.colors.glassBorder,
                  backgroundColor: isThisSelected
                    ? tokens.colors.accentSoft
                    : tokens.colors.surfaceSubtle,
                  opacity: isDimmed ? 0.45 : isBusy && !isThisPending ? 0.65 : 1,
                },
              ]}
            >
              <View style={styles.optionRow}>
                <Text
                  maxFontSizeMultiplier={1.4}
                  style={[
                    styles.optionLabel,
                    {
                      color: isThisSelected
                        ? tokens.colors.accent
                        : tokens.colors.textPrimary,
                      fontSize: tokens.typography.size.sm,
                    },
                  ]}
                >
                  {option.label}
                </Text>

                {isThisPending ? (
                  <ActivityIndicator
                    testID={`proactive-action-spinner-${option.id}`}
                    size="small"
                    color={tokens.colors.accent}
                  />
                ) : isThisSelected ? (
                  <View
                    testID={`proactive-action-check-${option.id}`}
                    style={[styles.checkCircle, { backgroundColor: tokens.colors.accent }]}
                  >
                    <PulseIcon name="check" size={12} color={tokens.colors.accentContrast} />
                  </View>
                ) : null}
              </View>

              {isThisSelected && executionStatusLabel ? (
                <Text
                  testID={`proactive-action-status-${option.id}`}
                  maxFontSizeMultiplier={1.4}
                  style={[
                    styles.statusLabel,
                    {
                      color:
                        localExecutionStatus === 'failed'
                          ? tokens.colors.danger
                          : tokens.colors.textSecondary,
                      fontSize: tokens.typography.size.xs,
                    },
                  ]}
                >
                  {executionStatusLabel}
                </Text>
              ) : null}
            </Pressable>
          );
        })}
      </View>

      {feedbackMessage ? (
        <View testID="proactive-action-feedback" style={styles.feedbackRow}>
          <Text
            maxFontSizeMultiplier={1.4}
            style={[
              styles.feedbackText,
              {
                color: isErrorFeedback ? tokens.colors.danger : tokens.colors.textSecondary,
                fontSize: tokens.typography.size.xs,
              },
            ]}
          >
            {feedbackMessage}
          </Text>
          {isErrorFeedback && lastAttemptedOption && !isResolved ? (
            <Pressable
              testID="proactive-action-retry"
              accessibilityRole="button"
              accessibilityLabel={t('common.retry')}
              onPress={() => void handleSelectOption(lastAttemptedOption)}
              style={styles.retryBtn}
            >
              <Text style={[styles.retryText, { color: tokens.colors.accent }]}>
                {t('common.retry')}
              </Text>
            </Pressable>
          ) : null}
        </View>
      ) : null}
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    marginTop: 10,
    gap: 8,
  },
  promptText: {
    lineHeight: 20,
    fontWeight: '500',
  },
  optionsColumn: {
    gap: 8,
  },
  optionButton: {
    minHeight: 44,
    borderWidth: 1,
    borderRadius: 14,
    paddingHorizontal: 14,
    paddingVertical: 11,
    justifyContent: 'center',
  },
  optionRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 10,
  },
  optionLabel: {
    flex: 1,
    flexShrink: 1,
    fontWeight: '600',
    lineHeight: 20,
  },
  checkCircle: {
    width: 20,
    height: 20,
    borderRadius: 10,
    alignItems: 'center',
    justifyContent: 'center',
  },
  statusLabel: {
    marginTop: 4,
    fontWeight: '500',
  },
  feedbackRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    gap: 8,
  },
  feedbackText: {
    flex: 1,
    flexShrink: 1,
  },
  retryBtn: {
    minHeight: 36,
    justifyContent: 'center',
    paddingHorizontal: 6,
  },
  retryText: {
    fontSize: 12,
    fontWeight: '700',
  },
});
