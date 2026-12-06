import React, { useMemo, useState } from 'react';
import { Linking, Pressable, StyleSheet, Text, View } from 'react-native';
import * as FileSystem from 'expo-file-system';
import {
  downloadAndVerifyApk,
  evaluateUpdateAvailability,
  type ApkDownloadDeps,
  type UpdateEvaluation,
} from '../api/apkUpdater';
import type { MobileCompatibilityResponse } from '../api/types';
import { useI18n } from '../i18n';
import { useTheme } from '../theme/ThemeContext';
import { LiquidGlassCard } from './LiquidGlassCard';

export interface UpdateBannerCardProps {
  readonly currentVersion: string;
  readonly compatibility?: MobileCompatibilityResponse | null;
  readonly onPressUpdate?: (evaluation: UpdateEvaluation) => void;
  readonly downloadDeps?: ApkDownloadDeps;
  readonly testID?: string;
}

export function UpdateBannerCard({
  currentVersion,
  compatibility,
  onPressUpdate,
  downloadDeps,
  testID = 'update-banner-card',
}: UpdateBannerCardProps): React.ReactElement | null {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const [downloading, setDownloading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const evaluation = useMemo(() => {
    if (!compatibility) return null;
    try {
      return evaluateUpdateAvailability(currentVersion, compatibility);
    } catch {
      return null;
    }
  }, [compatibility, currentVersion]);

  if (!evaluation || !evaluation.updateAvailable) {
    return null;
  }

  const handlePress = async () => {
    if (downloading) return;
    if (onPressUpdate) {
      onPressUpdate(evaluation);
      return;
    }
    setErrorMessage(null);
    setDownloading(true);
    try {
      const result = await downloadAndVerifyApk(evaluation, downloadDeps);
      if (!result.ok) {
        setErrorMessage(
          result.reason === 'checksum_mismatch'
            ? t('feed.updateChecksumMismatch')
            : t('feed.updateDownloadFailed'),
        );
        return;
      }
      try {
        const contentUri = await FileSystem.getContentUriAsync(result.fileUri);
        await Linking.openURL(contentUri);
      } catch {
        // Fallback: open verified HTTPS APK URL directly so Android handles package installation.
        if (evaluation.downloadUrl) {
          await Linking.openURL(evaluation.downloadUrl);
        } else {
          setErrorMessage(t('feed.updateDownloadFailed'));
        }
      }
    } catch {
      setErrorMessage(t('feed.updateDownloadFailed'));
    } finally {
      setDownloading(false);
    }
  };

  return (
    <LiquidGlassCard
      testID={testID}
      radius={tokens.radii.lg}
      style={styles.card}
      contentStyle={styles.content}
    >
      <View style={styles.textColumn}>
        <Text
          style={[
            styles.title,
            {
              color: tokens.colors.textPrimary,
              fontSize: tokens.typography.size.sm,
            },
          ]}
        >
          {t('feed.updateBannerTitle', { version: evaluation.latestVersion })}
        </Text>
        <Text
          style={[
            styles.body,
            {
              color: evaluation.required ? tokens.colors.warning : tokens.colors.textSecondary,
              fontSize: tokens.typography.size.xs,
            },
          ]}
        >
          {evaluation.required ? t('feed.updateBannerRequired') : t('feed.updateBannerBody')}
        </Text>
        {errorMessage ? (
          <Text
            testID="update-banner-error"
            style={[
              styles.body,
              {
                color: tokens.colors.danger,
                fontSize: tokens.typography.size.xs,
                fontWeight: '600',
              },
            ]}
          >
            {errorMessage}
          </Text>
        ) : null}
      </View>

      <Pressable
        testID="update-banner-action"
        accessibilityRole="button"
        disabled={downloading}
        onPress={() => void handlePress()}
        style={[
          styles.actionButton,
          {
            backgroundColor: evaluation.required ? tokens.colors.warning : tokens.colors.accent,
            borderRadius: tokens.radii.pill,
            opacity: downloading ? 0.65 : 1,
          },
        ]}
      >
        <Text style={[styles.actionText, { color: tokens.colors.accentContrast }]}>
          {downloading ? t('feed.updateDownloading') : t('feed.updateVerifyAction')}
        </Text>
      </Pressable>
    </LiquidGlassCard>
  );
}

const styles = StyleSheet.create({
  card: {
    marginBottom: 14,
  },
  content: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    paddingHorizontal: 14,
    paddingVertical: 12,
    gap: 12,
  },
  textColumn: {
    flex: 1,
  },
  title: {
    fontWeight: '600',
  },
  body: {
    marginTop: 2,
    lineHeight: 17,
  },
  actionButton: {
    paddingHorizontal: 14,
    paddingVertical: 8,
  },
  actionText: {
    fontSize: 12,
    fontWeight: '700',
  },
});
