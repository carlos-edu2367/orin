import React, { useEffect, useState } from 'react';
import { ActivityIndicator, Pressable, StyleSheet, Text, TextInput, View } from 'react-native';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';

export interface FeedInstructionsCardProps {
  readonly instructionsText: string;
  readonly saving?: boolean;
  readonly errorMessage?: string | null;
  readonly initialEditing?: boolean;
  readonly onSave: (nextInstructions: string) => Promise<boolean> | boolean;
  readonly onDismiss: () => Promise<void> | void;
}

export function FeedInstructionsCard({
  instructionsText,
  saving = false,
  errorMessage = null,
  initialEditing = false,
  onSave,
  onDismiss,
}: FeedInstructionsCardProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const [editing, setEditing] = useState(initialEditing);
  const [draft, setDraft] = useState(instructionsText);
  const [localError, setLocalError] = useState<string | null>(null);

  useEffect(() => {
    if (!editing) {
      setDraft(instructionsText);
    }
  }, [editing, instructionsText]);

  useEffect(() => {
    if (initialEditing) {
      setEditing(true);
    }
  }, [initialEditing]);

  const handleSave = async () => {
    setLocalError(null);
    const trimmed = draft.trim();
    const ok = await onSave(trimmed);
    if (ok) {
      setEditing(false);
    } else {
      setLocalError(t('feed.instructionsSaveFailed'));
    }
  };

  const activeError = errorMessage || localError;

  return (
    <View
      testID="feed-instructions-card"
      style={[
        styles.card,
        {
          backgroundColor: tokens.colors.surface,
          borderColor: tokens.colors.glassBorder,
        },
      ]}
    >
      <Text
        maxFontSizeMultiplier={1.4}
        style={[
          styles.title,
          { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.md },
        ]}
      >
        {t('feed.instructionsTitle')}
      </Text>
      <Text
        maxFontSizeMultiplier={1.4}
        style={[
          styles.subtitle,
          { color: tokens.colors.textSecondary, fontSize: tokens.typography.size.xs },
        ]}
      >
        {t('feed.instructionsSubtitle')}
      </Text>

      <View style={[styles.divider, { backgroundColor: tokens.colors.divider }]} />

      {editing ? (
        <View style={styles.editBlock}>
          <TextInput
            testID="feed-instructions-input"
            value={draft}
            onChangeText={setDraft}
            multiline
            maxLength={2000}
            placeholder={t('feed.instructionsPlaceholder')}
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
          {activeError ? (
            <Text
              testID="feed-instructions-error"
              style={[styles.errorText, { color: tokens.colors.danger }]}
            >
              {activeError}
            </Text>
          ) : null}
          <View style={styles.actionsRow}>
            <Pressable
              testID="feed-instructions-cancel"
              accessibilityRole="button"
              accessibilityLabel={t('common.cancel')}
              disabled={saving}
              onPress={() => {
                setDraft(instructionsText);
                setLocalError(null);
                setEditing(false);
              }}
              style={[
                styles.secondaryBtn,
                { borderColor: tokens.colors.glassBorder },
              ]}
            >
              <Text style={[styles.btnText, { color: tokens.colors.textSecondary }]}>
                {t('common.cancel')}
              </Text>
            </Pressable>
            <Pressable
              testID="feed-instructions-save"
              accessibilityRole="button"
              accessibilityLabel={t('common.save')}
              accessibilityState={{ busy: saving, disabled: saving }}
              disabled={saving}
              onPress={() => void handleSave()}
              style={[
                styles.primaryBtn,
                { backgroundColor: tokens.colors.accent },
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
      ) : (
        <View style={styles.previewBlock}>
          <Text
            testID="feed-instructions-preview"
            maxFontSizeMultiplier={1.4}
            style={[
              styles.previewText,
              { color: tokens.colors.textPrimary, fontSize: tokens.typography.size.sm },
            ]}
          >
            {instructionsText}
          </Text>
          {activeError ? (
            <Text
              testID="feed-instructions-error"
              style={[styles.errorText, { color: tokens.colors.danger }]}
            >
              {activeError}
            </Text>
          ) : null}
          <View style={styles.actionsRow}>
            <Pressable
              testID="feed-instructions-edit"
              accessibilityRole="button"
              accessibilityLabel={t('feed.instructionsEdit')}
              onPress={() => {
                setLocalError(null);
                setEditing(true);
              }}
              style={[
                styles.secondaryBtn,
                { borderColor: tokens.colors.glassBorder },
              ]}
            >
              <Text style={[styles.btnText, { color: tokens.colors.textPrimary }]}>
                {t('feed.instructionsEdit')}
              </Text>
            </Pressable>
            <Pressable
              testID="feed-instructions-dismiss"
              accessibilityRole="button"
              accessibilityLabel={t('feed.instructionsGotIt')}
              disabled={saving}
              onPress={() => void onDismiss()}
              style={[
                styles.primaryBtn,
                { backgroundColor: tokens.colors.accentSoft },
              ]}
            >
              <Text style={[styles.btnText, { color: tokens.colors.accent }]}>
                {t('feed.instructionsGotIt')}
              </Text>
            </Pressable>
          </View>
        </View>
      )}
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    borderRadius: 18,
    borderWidth: StyleSheet.hairlineWidth,
    padding: 16,
    marginBottom: 14,
  },
  title: {
    fontWeight: '700',
    marginBottom: 4,
  },
  subtitle: {
    lineHeight: 18,
  },
  divider: {
    height: StyleSheet.hairlineWidth,
    marginVertical: 12,
  },
  previewBlock: {
    gap: 12,
  },
  previewText: {
    lineHeight: 21,
  },
  editBlock: {
    gap: 10,
  },
  input: {
    minHeight: 88,
    borderRadius: 14,
    borderWidth: StyleSheet.hairlineWidth,
    paddingHorizontal: 12,
    paddingVertical: 10,
    fontSize: 14,
    lineHeight: 20,
    textAlignVertical: 'top',
  },
  errorText: {
    fontSize: 12,
    fontWeight: '600',
  },
  actionsRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'flex-end',
    gap: 10,
  },
  secondaryBtn: {
    minHeight: 40,
    paddingHorizontal: 16,
    borderRadius: 999,
    borderWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
    justifyContent: 'center',
  },
  primaryBtn: {
    minHeight: 40,
    paddingHorizontal: 18,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  btnText: {
    fontSize: 13,
    fontWeight: '700',
  },
});
