import React, { useMemo, useState } from 'react';
import { Linking, Pressable, StyleSheet, Text, View } from 'react-native';
import {
  downloadAndVerifyApk,
  evaluateUpdateAvailability,
  installVerifiedApk,
  openInstallUnknownAppsSettings,
  ORIN_ANDROID_PACKAGE_NAME,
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

type UpdateStage = 'idle' | 'downloading' | 'verifying' | 'installing';

export function UpdateBannerCard({
  currentVersion,
  compatibility,
  onPressUpdate,
  downloadDeps,
  testID = 'update-banner-card',
}: UpdateBannerCardProps): React.ReactElement | null {
  const { tokens } = useTheme();
  const { t } = useI18n();
  const [stage, setStage] = useState<UpdateStage>('idle');
  const [downloadPercent, setDownloadPercent] = useState<number | null>(null);
  const [verifiedFileUri, setVerifiedFileUri] = useState<string | null>(null);
  const [showPermissionHelp, setShowPermissionHelp] = useState(false);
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

  const busy = stage !== 'idle';

  const launchInstaller = async (fileUri: string) => {
    setStage('installing');
    const installResult = await installVerifiedApk(fileUri, downloadDeps);
    if (!installResult.ok) {
      setShowPermissionHelp(true);
      setErrorMessage(t('feed.updateInstallFailed'));
      return;
    }
    // If the system installer returned back to the app (e.g. user went to grant "Install unknown apps"
    // or tapped cancel), keep the verified APK ready so tapping "Install now" retries immediately.
    setShowPermissionHelp(true);
  };

  const handlePress = async () => {
    if (busy) return;
    if (onPressUpdate) {
      onPressUpdate(evaluation);
      return;
    }
    setErrorMessage(null);

    if (verifiedFileUri) {
      try {
        await launchInstaller(verifiedFileUri);
      } catch {
        setShowPermissionHelp(true);
        setErrorMessage(t('feed.updateInstallFailed'));
      } finally {
        setStage('idle');
      }
      return;
    }

    setStage('downloading');
    setDownloadPercent(null);
    setShowPermissionHelp(false);
    try {
      const result = await downloadAndVerifyApk(evaluation, {
        ...downloadDeps,
        onProgress: (progress) => {
          downloadDeps?.onProgress?.(progress);
          if (progress.phase === 'downloading') {
            setStage('downloading');
            setDownloadPercent(
              progress.ratio !== null ? Math.round(progress.ratio * 100) : null,
            );
          } else {
            setStage('verifying');
            setDownloadPercent(null);
          }
        },
      });
      if (!result.ok) {
        setErrorMessage(
          result.reason === 'checksum_mismatch'
            ? t('feed.updateChecksumMismatch')
            : t('feed.updateDownloadFailed'),
        );
        return;
      }
      setVerifiedFileUri(result.fileUri);
      await launchInstaller(result.fileUri);
    } catch {
      setErrorMessage(t('feed.updateDownloadFailed'));
    } finally {
      setStage('idle');
      setDownloadPercent(null);
    }
  };

  const handleOpenSettings = async () => {
    await openInstallUnknownAppsSettings(ORIN_ANDROID_PACKAGE_NAME, downloadDeps);
  };

  const handleOpenBrowser = async () => {
    if (!evaluation.downloadUrl) return;
    try {
      await Linking.openURL(evaluation.downloadUrl);
    } catch {
      setErrorMessage(t('feed.updateDownloadFailed'));
    }
  };

  let buttonLabel: string;
  if (stage === 'downloading') {
    buttonLabel =
      downloadPercent !== null
        ? t('feed.updateDownloadingProgress', { percent: downloadPercent })
        : t('feed.updateDownloading');
  } else if (stage === 'verifying') {
    buttonLabel = t('feed.updateVerifying');
  } else if (stage === 'installing') {
    buttonLabel = t('feed.updateInstalling');
  } else if (verifiedFileUri) {
    buttonLabel = t('feed.updateInstallNow');
  } else {
    buttonLabel = t('feed.updateVerifyAction');
  }

  return (
    <LiquidGlassCard
      testID={testID}
      radius={tokens.radii.lg}
      style={styles.card}
      contentStyle={styles.content}
    >
      <View style={styles.topRow}>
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
          {showPermissionHelp && !errorMessage ? (
            <Text
              testID="update-banner-permission-hint"
              style={[
                styles.body,
                {
                  color: tokens.colors.textSecondary,
                  fontSize: tokens.typography.size.xs,
                },
              ]}
            >
              {t('feed.updatePermissionHint')}
            </Text>
          ) : null}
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
          disabled={busy}
          onPress={() => void handlePress()}
          style={[
            styles.actionButton,
            {
              backgroundColor: evaluation.required ? tokens.colors.warning : tokens.colors.accent,
              borderRadius: tokens.radii.pill,
              opacity: busy ? 0.65 : 1,
            },
          ]}
        >
          <Text style={[styles.actionText, { color: tokens.colors.accentContrast }]}>
            {buttonLabel}
          </Text>
        </Pressable>
      </View>

      {showPermissionHelp ? (
        <View style={styles.secondaryRow}>
          <Pressable
            testID="update-banner-open-settings"
            accessibilityRole="button"
            onPress={() => void handleOpenSettings()}
            style={[
              styles.secondaryButton,
              {
                borderColor: tokens.colors.glassBorder,
                backgroundColor: tokens.colors.accentSoft,
                borderRadius: tokens.radii.pill,
              },
            ]}
          >
            <Text style={[styles.secondaryText, { color: tokens.colors.accent }]}>
              {t('feed.updateOpenSettings')}
            </Text>
          </Pressable>
          {evaluation.downloadUrl ? (
            <Pressable
              testID="update-banner-open-browser"
              accessibilityRole="button"
              onPress={() => void handleOpenBrowser()}
              style={[
                styles.secondaryButton,
                {
                  borderColor: tokens.colors.glassBorder,
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderRadius: tokens.radii.pill,
                },
              ]}
            >
              <Text style={[styles.secondaryText, { color: tokens.colors.textSecondary }]}>
                {t('feed.updateOpenBrowser')}
              </Text>
            </Pressable>
          ) : null}
        </View>
      ) : null}
    </LiquidGlassCard>
  );
}

const styles = StyleSheet.create({
  card: {
    marginBottom: 14,
  },
  content: {
    flexDirection: 'column',
    paddingHorizontal: 14,
    paddingVertical: 12,
    gap: 10,
  },
  topRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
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
  secondaryRow: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
  },
  secondaryButton: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderWidth: 1,
  },
  secondaryText: {
    fontSize: 11,
    fontWeight: '600',
  },
});
