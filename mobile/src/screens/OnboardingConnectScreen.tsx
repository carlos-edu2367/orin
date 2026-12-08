import React, { useCallback, useEffect, useState } from 'react';
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Switch,
  Text,
  TextInput,
  View,
} from 'react-native';
import { CameraView, useCameraPermissions } from 'expo-camera';
import * as Haptics from 'expo-haptics';
import Animated, {
  Easing,
  useAnimatedStyle,
  useSharedValue,
  withRepeat,
  withSequence,
  withSpring,
  withTiming,
} from 'react-native-reanimated';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { OrinMobileClient } from '../api/OrinMobileClient';
import {
  normalizeServerUrl,
  parseOnboardingLink,
  QrParseError,
} from '../api/qrParser';
import { OrinApiError, type InvitePreview, type MobileCompatibilityResponse } from '../api/types';
import { LiquidGlassCard } from '../components/LiquidGlassCard';
import { PulseAvatarSkia } from '../components/PulseAvatarSkia';
import { resolveLocale, useI18n } from '../i18n';
import { useAccounts } from '../state/AccountsContext';
import { buildAccountKey, type AccountTokens, type StoredAccount } from '../storage/types';
import { useTheme } from '../theme/ThemeContext';
import { parseUrlParts } from '../utils/url';

export interface OnboardingConnectScreenProps {
  readonly initialQrPayload?: string | null;
  readonly onConnected?: (account: StoredAccount) => void;
  readonly onCancel?: () => void;
  readonly createClient?: (serverUrl: string, patToken?: string | null) => OrinMobileClient;
  readonly deviceName?: string;
  readonly probeRetryDelaysMs?: readonly number[];
}

type OnboardingMode = 'welcome' | 'scanner' | 'invite' | 'manual';
type ErrorContext = 'qr' | 'pair' | 'invite' | 'manual';

const DEFAULT_PROBE_RETRY_DELAYS_MS: readonly number[] = [0, 800, 1500];

function isTransientProbeError(err: unknown): boolean {
  if (err instanceof QrParseError) {
    return false;
  }
  if (err instanceof OrinApiError) {
    return (
      err.retryable ||
      err.status === 502 ||
      err.status === 503 ||
      err.status === 504 ||
      (err.status >= 520 && err.status <= 530)
    );
  }
  return true;
}

function sleepMs(ms: number): Promise<void> {
  if (ms <= 0) return Promise.resolve();
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function buildDefaultClient(serverUrl: string, patToken?: string | null): OrinMobileClient {
  if (patToken) {
    return new OrinMobileClient({
      serverUrl,
      authKind: 'pat',
      getTokens: async () => ({
        accessToken: null,
        refreshToken: null,
        accessExpiresAt: null,
        refreshExpiresAt: null,
        patToken,
        pushToken: null,
      }),
    });
  }
  return new OrinMobileClient({ serverUrl });
}

function deriveServerId(serverUrl: string, compat: MobileCompatibilityResponse): string {
  if (compat.server_id_hash && compat.server_id_hash.trim()) {
    return compat.server_id_hash.trim();
  }
  const parsed = parseUrlParts(serverUrl);
  if (parsed?.host) {
    return parsed.host;
  }
  return serverUrl.replace(/[^A-Za-z0-9._-]/g, '_');
}

export function OnboardingConnectScreen({
  initialQrPayload,
  onConnected,
  onCancel,
  createClient = buildDefaultClient,
  deviceName = 'Orin Android',
  probeRetryDelaysMs = DEFAULT_PROBE_RETRY_DELAYS_MS,
}: OnboardingConnectScreenProps): React.ReactElement {
  const { tokens } = useTheme();
  const { t, locale, setLocale } = useI18n();
  const insets = useSafeAreaInsets();
  const { addAccount } = useAccounts();
  const [cameraPermission, requestCameraPermission] = useCameraPermissions();

  const [mode, setMode] = useState<OnboardingMode>('welcome');
  const [allowLocalHttp, setAllowLocalHttp] = useState(false);
  const [qrInput, setQrInput] = useState('');
  const [scanHandled, setScanHandled] = useState(false);

  // Magic invite form state
  const [inviteServerUrl, setInviteServerUrl] = useState('');
  const [inviteToken, setInviteToken] = useState('');
  const [invitePreview, setInvitePreview] = useState<InvitePreview | null>(null);
  const [inviteDisplayName, setInviteDisplayName] = useState('');
  const [inviteUsername, setInviteUsername] = useState('');
  const [invitePassword, setInvitePassword] = useState('');

  // Manual connect state
  const [serverAddress, setServerAddress] = useState('');
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [apiKey, setApiKey] = useState('');

  const [loading, setLoading] = useState(false);
  const [statusMessage, setStatusMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [lastRetryAction, setLastRetryAction] = useState<(() => Promise<void>) | null>(null);

  const ambientPulse = useSharedValue(1);
  const stageOpacity = useSharedValue(0);
  const stageTranslateY = useSharedValue(14);

  useEffect(() => {
    ambientPulse.value = withRepeat(
      withSequence(
        withTiming(1.08, { duration: 3200, easing: Easing.inOut(Easing.ease) }),
        withTiming(0.95, { duration: 3200, easing: Easing.inOut(Easing.ease) }),
      ),
      -1,
      true,
    );
  }, [ambientPulse]);

  useEffect(() => {
    stageOpacity.value = 0;
    stageTranslateY.value = 12;
    stageOpacity.value = withTiming(1, { duration: 280, easing: Easing.inOut(Easing.ease) });
    stageTranslateY.value = withSpring(0);
  }, [mode, stageOpacity, stageTranslateY]);

  const ambientHaloStyle = useAnimatedStyle(() => ({
    transform: [{ scale: ambientPulse.value }],
    opacity: 0.14 + (ambientPulse.value - 0.95) * 0.4,
  }));

  const stageAnimStyle = useAnimatedStyle(() => ({
    opacity: stageOpacity.value,
    transform: [{ translateY: stageTranslateY.value }],
  }));

  const friendlyErrorFor = useCallback(
    (err: unknown, context: ErrorContext = 'qr'): string => {
      if (err instanceof QrParseError) {
        if (err.code === 'CLEARTEXT_HTTP_DISALLOWED') {
          return t('onboarding.allowLocalHttpWarning');
        }
        if (err.code === 'PUBLIC_HTTP_FORBIDDEN') {
          return t('onboarding.httpsRequired');
        }
        return t('onboarding.invalidQr');
      }
      if (err instanceof OrinApiError) {
        if (err.status === 429) {
          return t('onboarding.rateLimited');
        }
        if (err.status === 404 || err.status === 410) {
          return context === 'invite'
            ? t('onboarding.inviteExpired')
            : t('onboarding.connectionFailed');
        }
        if (err.status === 401 || err.status === 403) {
          if (context === 'pair' || /pair/i.test(err.message)) {
            return t('onboarding.pairingCodeExpired');
          }
          if (context === 'invite') {
            return t('onboarding.inviteExpired');
          }
          return t('onboarding.invalidCredentials');
        }
        if ((err.status === 400 || err.status === 422) && context === 'manual') {
          return t('onboarding.credentialsRequired');
        }
        return t('onboarding.connectionFailed');
      }
      return t('onboarding.connectionFailed');
    },
    [t],
  );

  const validateServerAndCompat = useCallback(
    async (
      serverUrl: string,
    ): Promise<{ compat: MobileCompatibilityResponse; resolvedServerUrl: string }> => {
      const probeOnce = async (candidateUrl: string): Promise<MobileCompatibilityResponse> => {
        const probeClient = createClient(candidateUrl);
        await probeClient.checkHealth();
        return probeClient.getCompatibility();
      };

      const attemptWithRetries = async (
        candidateUrl: string,
      ): Promise<MobileCompatibilityResponse> => {
        const delays = probeRetryDelaysMs.length > 0 ? probeRetryDelaysMs : [0];
        let lastErr: unknown;
        for (let i = 0; i < delays.length; i += 1) {
          if (i > 0) {
            setStatusMessage(t('onboarding.retryingConnection'));
            await sleepMs(delays[i]);
          } else {
            setStatusMessage(t('onboarding.validatingServer'));
          }
          try {
            return await probeOnce(candidateUrl);
          } catch (err) {
            lastErr = err;
            if (!isTransientProbeError(err) || i === delays.length - 1) {
              throw err;
            }
          }
        }
        throw lastErr;
      };

      try {
        const compat = await attemptWithRetries(serverUrl);
        return { compat, resolvedServerUrl: serverUrl };
      } catch (err) {
        // If user pasted a browser subpath like https://xxx.trycloudflare.com/settings and /settings/healthz returned 404,
        // automatically retry against the bare origin.
        const parts = parseUrlParts(serverUrl);
        if (
          err instanceof OrinApiError &&
          err.status === 404 &&
          parts?.origin &&
          parts.pathname &&
          parts.pathname !== '/'
        ) {
          const compat = await attemptWithRetries(parts.origin);
          return { compat, resolvedServerUrl: parts.origin };
        }
        throw err;
      }
    },
    [createClient, probeRetryDelaysMs, t],
  );

  const finalizeAccount = useCallback(
    async (account: StoredAccount, tokenPayload: Partial<AccountTokens>) => {
      await addAccount(account, tokenPayload);
      setLocale(account.uiLocale);
      void Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(() => undefined);
      onConnected?.(account);
    },
    [addAccount, onConnected, setLocale],
  );

  const handleQrPayload = useCallback(
    async (rawPayload: string) => {
      setErrorMessage(null);
      setLoading(true);
      let activeContext: ErrorContext = 'qr';
      const execute = async () => {
        const parsed = parseOnboardingLink(rawPayload, { allowLocalHttp });
        activeContext =
          parsed.kind === 'pair' ? 'pair' : parsed.kind === 'invite' ? 'invite' : 'qr';
        const { compat, resolvedServerUrl } = await validateServerAndCompat(parsed.serverUrl);

        if (parsed.kind === 'server') {
          setServerAddress(resolvedServerUrl);
          if (!username.trim()) {
            setUsername('local');
          }
          setStatusMessage(t('onboarding.serverLinkDetected'));
          setMode('manual');
          return;
        }

        const client = createClient(resolvedServerUrl);

        if (parsed.kind === 'pair') {
          const pair = await client.pairWithCode({
            pairing_code: parsed.pairingCode,
            device_name: deviceName,
            platform: 'android',
          });
          const me = await client.getMe(pair.access_token);
          const serverId = deriveServerId(resolvedServerUrl, compat);
          const deviceId = pair.device.device_id;
          const user = me.user;
          const resolvedUiLocale = resolveLocale(user.ui_locale ?? locale);
          const account: StoredAccount = {
            accountKey: buildAccountKey(serverId, user.user_id),
            serverId,
            serverUrl: resolvedServerUrl,
            serverIdHash: compat.server_id_hash ?? null,
            userId: user.user_id,
            username: user.username,
            displayName: user.display_name || user.username,
            role: user.role,
            authKind: 'device',
            deviceId,
            uiLocale: resolvedUiLocale,
            preferredLanguage: user.preferred_language ?? resolvedUiLocale,
            pushMode: 'direct_sse',
            pushUrgencyPolicy: 'all',
            online: true,
            pendingCount: 0,
            addedAt: new Date().toISOString(),
          };
          await finalizeAccount(account, {
            accessToken: pair.access_token,
            refreshToken: pair.refresh_token,
            accessExpiresAt: pair.access_expires_at,
            refreshExpiresAt: pair.refresh_expires_at,
          });
          return;
        }

        // Magic Invite QR -> inspect and present 1-screen accept form
        const preview = await client.inspectInvite(parsed.inviteToken);
        setInviteServerUrl(resolvedServerUrl);
        setInviteToken(parsed.inviteToken);
        setInvitePreview(preview);
        setInviteDisplayName(preview.suggested_display_name ?? '');
        if (preview.default_ui_locale) {
          setLocale(resolveLocale(preview.default_ui_locale));
        }
        setMode('invite');
      };

      setLastRetryAction(() => execute);
      try {
        await execute();
      } catch (err) {
        setErrorMessage(friendlyErrorFor(err, activeContext));
        setScanHandled(false);
      } finally {
        setLoading(false);
        setStatusMessage(null);
      }
    },
    [
      allowLocalHttp,
      createClient,
      deviceName,
      finalizeAccount,
      friendlyErrorFor,
      locale,
      setLocale,
      t,
      username,
      validateServerAndCompat,
    ],
  );

  useEffect(() => {
    if (initialQrPayload && initialQrPayload.trim()) {
      void handleQrPayload(initialQrPayload);
    }
  }, [initialQrPayload, handleQrPayload]);

  const handleAcceptInvite = async () => {
    if (!inviteUsername.trim() || !invitePassword.trim()) {
      setErrorMessage(t('onboarding.credentialsRequired'));
      return;
    }
    setErrorMessage(null);
    setLoading(true);
    const execute = async () => {
      const { compat, resolvedServerUrl } = await validateServerAndCompat(inviteServerUrl);
      const client = createClient(resolvedServerUrl);
      const accepted = await client.acceptInviteNative(inviteToken, {
        username: inviteUsername.trim(),
        password: invitePassword,
        display_name: inviteDisplayName.trim() || null,
        ui_locale: invitePreview?.default_ui_locale ?? locale,
        preferred_language: invitePreview?.default_preferred_language ?? locale,
        device_name: deviceName,
        platform: 'android',
      });
      const serverId = deriveServerId(resolvedServerUrl, compat);
      const resolvedUiLocale = resolveLocale(accepted.user.ui_locale ?? locale);
      const account: StoredAccount = {
        accountKey: buildAccountKey(serverId, accepted.user.user_id),
        serverId,
        serverUrl: resolvedServerUrl,
        serverIdHash: compat.server_id_hash ?? null,
        userId: accepted.user.user_id,
        username: accepted.user.username,
        displayName: accepted.user.display_name,
        role: accepted.user.role,
        authKind: 'device',
        deviceId: accepted.device.device_id,
        uiLocale: resolvedUiLocale,
        preferredLanguage: accepted.user.preferred_language ?? resolvedUiLocale,
        pushMode: 'direct_sse',
        pushUrgencyPolicy: 'all',
        online: true,
        pendingCount: 0,
        addedAt: new Date().toISOString(),
      };
      await finalizeAccount(account, {
        accessToken: accepted.access_token,
        refreshToken: accepted.refresh_token,
        accessExpiresAt: accepted.access_expires_at,
        refreshExpiresAt: accepted.refresh_expires_at,
      });
    };
    setLastRetryAction(() => execute);
    try {
      await execute();
    } catch (err) {
      setErrorMessage(friendlyErrorFor(err, 'invite'));
    } finally {
      setLoading(false);
      setStatusMessage(null);
    }
  };

  const handleManualConnect = async () => {
    // If user pasted a pairing/invite link into the manual address input, handle it automatically.
    try {
      const detected = parseOnboardingLink(serverAddress, { allowLocalHttp });
      if (detected.kind === 'pair' || detected.kind === 'invite') {
        await handleQrPayload(serverAddress);
        return;
      }
    } catch {
      // Fall through so normalizeServerUrl reports the exact validation error below.
    }

    const usingPat = showAdvanced && Boolean(apiKey.trim());
    if (!usingPat && (!username.trim() || !password)) {
      setErrorMessage(t('onboarding.credentialsRequired'));
      return;
    }

    setErrorMessage(null);
    setLoading(true);
    const execute = async () => {
      const normalized = normalizeServerUrl(serverAddress, { allowLocalHttp });
      const { compat, resolvedServerUrl } = await validateServerAndCompat(normalized.serverUrl);
      const serverId = deriveServerId(resolvedServerUrl, compat);

      if (showAdvanced && apiKey.trim()) {
        const cleanPat = apiKey.trim();
        const patClient = createClient(resolvedServerUrl, cleanPat);
        const [me, prefs] = await Promise.all([
          patClient.getMe(),
          patClient.getPreferences(),
        ]);
        const user = me.user;
        const resolvedUiLocale = resolveLocale(prefs.ui_locale ?? user.ui_locale ?? locale);
        const account: StoredAccount = {
          accountKey: buildAccountKey(serverId, user.user_id),
          serverId,
          serverUrl: resolvedServerUrl,
          serverIdHash: compat.server_id_hash ?? null,
          userId: user.user_id,
          username: user.username,
          displayName: user.display_name || user.username,
          role: user.role,
          authKind: 'pat',
          deviceId: null,
          uiLocale: resolvedUiLocale,
          preferredLanguage: prefs.preferred_language ?? user.preferred_language ?? resolvedUiLocale,
          pushMode: 'direct_sse',
          pushUrgencyPolicy: 'all',
          online: true,
          pendingCount: 0,
          addedAt: new Date().toISOString(),
        };
        await finalizeAccount(account, { patToken: cleanPat });
        return;
      }

      const client = createClient(resolvedServerUrl);
      const pair = await client.pairWithPassword({
        username: username.trim(),
        password,
        device_name: deviceName,
        platform: 'android',
      });
      const me = await client.getMe(pair.access_token);
      const user = me.user;
      const deviceId = pair.device.device_id;
      const resolvedUiLocale = resolveLocale(user.ui_locale ?? locale);
      const account: StoredAccount = {
        accountKey: buildAccountKey(serverId, user.user_id),
        serverId,
        serverUrl: resolvedServerUrl,
        serverIdHash: compat.server_id_hash ?? null,
        userId: user.user_id,
        username: user.username,
        displayName: user.display_name || user.username,
        role: user.role,
        authKind: 'device',
        deviceId,
        uiLocale: resolvedUiLocale,
        preferredLanguage: user.preferred_language ?? resolvedUiLocale,
        pushMode: 'direct_sse',
        pushUrgencyPolicy: 'all',
        online: true,
        pendingCount: 0,
        addedAt: new Date().toISOString(),
      };
      await finalizeAccount(account, {
        accessToken: pair.access_token,
        refreshToken: pair.refresh_token,
        accessExpiresAt: pair.access_expires_at,
        refreshExpiresAt: pair.refresh_expires_at,
      });
    };

    setLastRetryAction(() => execute);
    try {
      await execute();
    } catch (err) {
      setErrorMessage(friendlyErrorFor(err, 'manual'));
    } finally {
      setLoading(false);
      setStatusMessage(null);
    }
  };

  const handleRetry = async () => {
    if (!lastRetryAction) return;
    setErrorMessage(null);
    setLoading(true);
    try {
      await lastRetryAction();
    } catch (err) {
      setErrorMessage(
        friendlyErrorFor(err, mode === 'manual' ? 'manual' : mode === 'invite' ? 'invite' : 'qr'),
      );
    } finally {
      setLoading(false);
      setStatusMessage(null);
    }
  };

  const handleOpenScanner = async () => {
    setErrorMessage(null);
    setScanHandled(false);
    if (!cameraPermission?.granted) {
      await requestCameraPermission();
    }
    setMode('scanner');
  };

  return (
    <KeyboardAvoidingView
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      style={[styles.screen, { backgroundColor: tokens.colors.background }]}
    >
      {/* Ambient Liquid Glass glow backdrop (open canvas, zero stacked cards) */}
      <View style={styles.ambientLayer} pointerEvents="none">
        <Animated.View
          style={[
            styles.ambientOrbPrimary,
            { backgroundColor: tokens.colors.accent },
            ambientHaloStyle,
          ]}
        />
        <View
          style={[
            styles.ambientRing,
            { borderColor: tokens.colors.glassBorder },
          ]}
        />
      </View>

      <ScrollView
        keyboardShouldPersistTaps="handled"
        contentContainerStyle={[
          styles.scrollContent,
          {
            paddingTop: Math.max(insets.top + 28, 48),
            paddingBottom: Math.max(insets.bottom + 28, 36),
          },
        ]}
      >
        {onCancel ? (
          <Pressable
            testID="onboarding-cancel-button"
            onPress={onCancel}
            style={[
              styles.backPill,
              {
                borderColor: tokens.colors.glassBorder,
                backgroundColor: tokens.colors.glassTint,
              },
            ]}
          >
            <Text style={{ color: tokens.colors.textSecondary, fontSize: tokens.typography.size.xs, fontWeight: '600' }}>
              {t('common.back')}
            </Text>
          </Pressable>
        ) : null}

        <View style={styles.hero}>
          <View
            style={[
              styles.brandEyebrowPill,
              {
                borderColor: tokens.colors.glassBorder,
                backgroundColor: tokens.colors.glassTint,
              },
            ]}
          >
            <View style={[styles.brandEyebrowDot, { backgroundColor: tokens.colors.accent }]} />
            <Text style={[styles.brandEyebrowText, { color: tokens.colors.textSecondary }]}>
              {t('common.appName').toUpperCase()}
            </Text>
          </View>

          <View style={styles.avatarStage}>
            <PulseAvatarSkia
              family="orb"
              preset="aura"
              size={98}
              state={loading ? 'reflecting' : 'idle'}
            />
          </View>

          <Text
            style={[
              styles.title,
              {
                color: tokens.colors.textPrimary,
                fontSize: tokens.typography.size.xxl,
              },
            ]}
          >
            {mode === 'invite' ? t('onboarding.inviteTitle') : t('onboarding.title')}
          </Text>
          <Text
            style={[
              styles.subtitle,
              {
                color: tokens.colors.textSecondary,
                fontSize: tokens.typography.size.sm,
              },
            ]}
          >
            {mode === 'invite'
              ? t('onboarding.inviteSubtitle', { server: inviteServerUrl })
              : t('onboarding.subtitle')}
          </Text>
        </View>

        {errorMessage ? (
          <View
            testID="onboarding-error-banner"
            style={[
              styles.errorStrip,
              {
                borderColor: tokens.colors.danger,
                backgroundColor: tokens.colors.glassTint,
              },
            ]}
          >
            <Text style={[styles.errorText, { color: tokens.colors.danger }]}>{errorMessage}</Text>
            {lastRetryAction ? (
              <Pressable
                testID="onboarding-retry-button"
                accessibilityRole="button"
                onPress={() => void handleRetry()}
                style={[styles.retryChip, { backgroundColor: tokens.colors.accentSoft }]}
              >
                <Text style={{ color: tokens.colors.accent, fontWeight: '600', fontSize: 13 }}>
                  {t('common.retry')}
                </Text>
              </Pressable>
            ) : null}
          </View>
        ) : null}

        {loading ? (
          <View style={styles.loadingRow}>
            <ActivityIndicator color={tokens.colors.accent} />
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {statusMessage ?? t('common.loading')}
            </Text>
          </View>
        ) : null}

        <Animated.View style={stageAnimStyle}>
        {mode === 'welcome' ? (
          <View style={styles.sectionStack}>
            <Pressable
              testID="onboarding-scan-qr-button"
              accessibilityRole="button"
              onPress={() => void handleOpenScanner()}
              style={[
                styles.primaryButton,
                {
                  backgroundColor: tokens.colors.accent,
                  borderRadius: tokens.radii.pill,
                  shadowColor: tokens.colors.accent,
                },
              ]}
            >
              <View style={styles.qrGlyph}>
                <View style={[styles.qrCornerTL, { borderColor: tokens.colors.accentContrast }]} />
                <View style={[styles.qrCornerTR, { borderColor: tokens.colors.accentContrast }]} />
                <View style={[styles.qrCornerBL, { borderColor: tokens.colors.accentContrast }]} />
                <View style={[styles.qrCornerBR, { borderColor: tokens.colors.accentContrast }]} />
              </View>
              <Text style={[styles.primaryButtonText, { color: tokens.colors.accentContrast }]}>
                {t('onboarding.scanQr')}
              </Text>
            </Pressable>

            <Pressable
              testID="onboarding-manual-button"
              accessibilityRole="button"
              onPress={() => {
                setErrorMessage(null);
                setMode('manual');
              }}
              style={[
                styles.secondaryButton,
                {
                  borderColor: tokens.colors.glassBorder,
                  backgroundColor: tokens.colors.glassTint,
                  borderRadius: tokens.radii.pill,
                },
              ]}
            >
              <Text style={[styles.secondaryButtonText, { color: tokens.colors.textPrimary }]}>
                {t('onboarding.connectWithAddress')}
              </Text>
            </Pressable>

            <View style={styles.hairlineDividerRow}>
              <View style={[styles.hairlineLine, { backgroundColor: tokens.colors.divider }]} />
              <Text style={[styles.hairlineLabel, { color: tokens.colors.textMuted }]}>
                {t('onboarding.pasteQrLabel')}
              </Text>
              <View style={[styles.hairlineLine, { backgroundColor: tokens.colors.divider }]} />
            </View>

            <LiquidGlassCard
              radius={tokens.radii.card}
              style={styles.inlineLinkBar}
              contentStyle={styles.inlineLinkBarContent}
            >
              <TextInput
                testID="onboarding-paste-qr-input"
                value={qrInput}
                onChangeText={setQrInput}
                placeholder={t('onboarding.pasteQrPlaceholder')}
                placeholderTextColor={tokens.colors.textMuted}
                autoCapitalize="none"
                autoCorrect={false}
                keyboardType="url"
                style={[styles.inlineLinkInput, { color: tokens.colors.textPrimary }]}
              />
              <Pressable
                testID="onboarding-paste-qr-submit"
                accessibilityRole="button"
                disabled={!qrInput.trim() || loading}
                onPress={() => void handleQrPayload(qrInput)}
                style={[
                  styles.inlineLinkSubmit,
                  {
                    backgroundColor: qrInput.trim()
                      ? tokens.colors.accent
                      : tokens.colors.surfaceSubtle,
                    opacity: !qrInput.trim() || loading ? 0.5 : 1,
                  },
                ]}
              >
                <Text
                  style={{
                    color: qrInput.trim()
                      ? tokens.colors.accentContrast
                      : tokens.colors.textSecondary,
                    fontWeight: '600',
                    fontSize: 13,
                  }}
                >
                  {t('onboarding.useQrLinkButton')}
                </Text>
              </Pressable>
            </LiquidGlassCard>
          </View>
        ) : null}

        {mode === 'scanner' ? (
          <View testID="onboarding-scanner" style={styles.openFormSection}>
            {cameraPermission?.granted ? (
              <View style={[styles.cameraContainer, { borderColor: tokens.colors.glassBorder }]}>
                <CameraView
                  testID="onboarding-camera-view"
                  style={styles.camera}
                  barcodeScannerSettings={{ barcodeTypes: ['qr'] }}
                  onBarcodeScanned={({ data }: { data: string }) => {
                    if (scanHandled || !data) return;
                    setScanHandled(true);
                    void handleQrPayload(data);
                  }}
                />
                <View style={styles.viewfinderOverlay} pointerEvents="none">
                  <View style={[styles.vfBracketTL, { borderColor: tokens.colors.accent }]} />
                  <View style={[styles.vfBracketTR, { borderColor: tokens.colors.accent }]} />
                  <View style={[styles.vfBracketBL, { borderColor: tokens.colors.accent }]} />
                  <View style={[styles.vfBracketBR, { borderColor: tokens.colors.accent }]} />
                </View>
              </View>
            ) : (
              <View
                style={[
                  styles.permissionBox,
                  {
                    borderColor: tokens.colors.glassBorder,
                    backgroundColor: tokens.colors.glassTint,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.textSecondary, textAlign: 'center', lineHeight: 20 }}>
                  {t('onboarding.cameraPermissionRequired')}
                </Text>
                <Pressable
                  testID="onboarding-grant-camera"
                  onPress={() => void requestCameraPermission()}
                  style={[styles.inlineAction, { backgroundColor: tokens.colors.accentSoft }]}
                >
                  <Text style={{ color: tokens.colors.accent, fontWeight: '600' }}>
                    {t('onboarding.grantCameraPermission')}
                  </Text>
                </Pressable>
              </View>
            )}

            <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary, marginTop: 8 }]}>
              {t('onboarding.pasteQrLabel')}
            </Text>
            <TextInput
              testID="onboarding-scanner-paste-input"
              value={qrInput}
              onChangeText={setQrInput}
              placeholder={t('onboarding.pasteQrPlaceholder')}
              placeholderTextColor={tokens.colors.textMuted}
              autoCapitalize="none"
              autoCorrect={false}
              style={[
                styles.input,
                {
                  color: tokens.colors.textPrimary,
                  backgroundColor: tokens.colors.glassTint,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            />
            <View style={styles.rowActions}>
              <Pressable
                onPress={() => setMode('welcome')}
                style={[
                  styles.inlineAction,
                  {
                    backgroundColor: tokens.colors.glassTint,
                    borderColor: tokens.colors.glassBorder,
                    borderWidth: 1,
                    flex: 1,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600' }}>
                  {t('common.back')}
                </Text>
              </Pressable>
              <Pressable
                testID="onboarding-scanner-paste-submit"
                disabled={!qrInput.trim() || loading}
                onPress={() => void handleQrPayload(qrInput)}
                style={[styles.inlineAction, { backgroundColor: tokens.colors.accent, flex: 1 }]}
              >
                <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700' }}>
                  {t('common.continue')}
                </Text>
              </Pressable>
            </View>
          </View>
        ) : null}

        {mode === 'invite' ? (
          <View testID="onboarding-invite-form" style={styles.openFormSection}>
            {invitePreview?.use_shared_ai_pool ? (
              <View style={[styles.poolBadge, { backgroundColor: tokens.colors.accentSoft }]}>
                <Text style={{ color: tokens.colors.accent, fontSize: 12, fontWeight: '600' }}>
                  {t('onboarding.inviteSharedAiPool')}
                </Text>
              </View>
            ) : null}

            <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
              {t('onboarding.displayNameLabel')}
            </Text>
            <TextInput
              testID="invite-display-name-input"
              value={inviteDisplayName}
              onChangeText={setInviteDisplayName}
              placeholder={t('onboarding.displayNamePlaceholder')}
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

            <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
              {t('onboarding.usernameLabel')}
            </Text>
            <TextInput
              testID="invite-username-input"
              value={inviteUsername}
              onChangeText={setInviteUsername}
              placeholder={t('onboarding.usernamePlaceholder')}
              placeholderTextColor={tokens.colors.textMuted}
              autoCapitalize="none"
              autoCorrect={false}
              style={[
                styles.input,
                {
                  color: tokens.colors.textPrimary,
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            />

            <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
              {t('onboarding.passwordLabel')}
            </Text>
            <TextInput
              testID="invite-password-input"
              value={invitePassword}
              onChangeText={setInvitePassword}
              placeholder={t('onboarding.passwordPlaceholder')}
              placeholderTextColor={tokens.colors.textMuted}
              secureTextEntry
              style={[
                styles.input,
                {
                  color: tokens.colors.textPrimary,
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            />

            <Pressable
              testID="invite-accept-button"
              accessibilityRole="button"
              disabled={loading}
              onPress={() => void handleAcceptInvite()}
              style={[
                styles.primaryButton,
                { backgroundColor: tokens.colors.accent, borderRadius: tokens.radii.pill, marginTop: 8 },
              ]}
            >
              <Text style={[styles.primaryButtonText, { color: tokens.colors.accentContrast }]}>
                {t('onboarding.acceptInviteButton')}
              </Text>
            </Pressable>
          </View>
        ) : null}

        {mode === 'manual' ? (
          <View testID="onboarding-manual-form" style={styles.openFormSection}>
            <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
              {t('onboarding.serverUrlLabel')}
            </Text>
            <TextInput
              testID="manual-server-url-input"
              value={serverAddress}
              onChangeText={setServerAddress}
              placeholder={t('onboarding.serverUrlPlaceholder')}
              placeholderTextColor={tokens.colors.textMuted}
              autoCapitalize="none"
              autoCorrect={false}
              style={[
                styles.input,
                {
                  color: tokens.colors.textPrimary,
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            />

            <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
              {t('onboarding.usernameLabel')}
            </Text>
            <TextInput
              testID="manual-username-input"
              value={username}
              onChangeText={setUsername}
              placeholder={t('onboarding.usernamePlaceholder')}
              placeholderTextColor={tokens.colors.textMuted}
              autoCapitalize="none"
              autoCorrect={false}
              style={[
                styles.input,
                {
                  color: tokens.colors.textPrimary,
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            />

            {!showAdvanced ? (
              <>
                <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
                  {t('onboarding.passwordLabel')}
                </Text>
                <TextInput
                  testID="manual-password-input"
                  value={password}
                  onChangeText={setPassword}
                  placeholder={t('onboarding.passwordPlaceholder')}
                  placeholderTextColor={tokens.colors.textMuted}
                  secureTextEntry
                  style={[
                    styles.input,
                    {
                      color: tokens.colors.textPrimary,
                      backgroundColor: tokens.colors.surfaceSubtle,
                      borderColor: tokens.colors.glassBorder,
                    },
                  ]}
                />
              </>
            ) : null}

            <View style={styles.switchRow}>
              <Text style={{ color: tokens.colors.textSecondary, fontSize: 13, flex: 1 }}>
                {t('onboarding.allowLocalHttpToggle')}
              </Text>
              <Switch
                testID="manual-local-http-switch"
                value={allowLocalHttp}
                onValueChange={setAllowLocalHttp}
              />
            </View>

            <Pressable
              testID="onboarding-advanced-toggle"
              accessibilityRole="button"
              onPress={() => setShowAdvanced((prev) => !prev)}
              style={styles.advancedToggle}
            >
              <Text style={{ color: tokens.colors.accent, fontSize: 13, fontWeight: '600' }}>
                {t('onboarding.advancedToggle')}
              </Text>
            </Pressable>

            {showAdvanced ? (
              <View style={styles.advancedSection}>
                <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
                  {t('onboarding.apiKeyLabel')}
                </Text>
                <TextInput
                  testID="onboarding-pat-input"
                  value={apiKey}
                  onChangeText={setApiKey}
                  placeholder={t('onboarding.apiKeyPlaceholder')}
                  placeholderTextColor={tokens.colors.textMuted}
                  autoCapitalize="none"
                  autoCorrect={false}
                  secureTextEntry
                  style={[
                    styles.input,
                    {
                      color: tokens.colors.textPrimary,
                      backgroundColor: tokens.colors.surfaceSubtle,
                      borderColor: tokens.colors.glassBorder,
                    },
                  ]}
                />
              </View>
            ) : null}

            <View style={styles.rowActions}>
              <Pressable
                onPress={() => setMode('welcome')}
                style={[styles.inlineAction, { backgroundColor: tokens.colors.surfaceSubtle, flex: 1 }]}
              >
                <Text style={{ color: tokens.colors.textSecondary, fontWeight: '600' }}>
                  {t('common.back')}
                </Text>
              </Pressable>
              <Pressable
                testID="manual-connect-submit"
                accessibilityRole="button"
                disabled={loading || !serverAddress.trim()}
                onPress={() => void handleManualConnect()}
                style={[
                  styles.inlineAction,
                  {
                    backgroundColor: tokens.colors.accent,
                    flex: 1,
                    opacity: loading || !serverAddress.trim() ? 0.55 : 1,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.accentContrast, fontWeight: '700' }}>
                  {t('onboarding.connectButton')}
                </Text>
              </Pressable>
            </View>
          </View>
        ) : null}
        </Animated.View>
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
    overflow: 'hidden',
  },
  ambientLayer: {
    ...StyleSheet.absoluteFillObject,
    alignItems: 'center',
  },
  ambientOrbPrimary: {
    position: 'absolute',
    top: -110,
    width: 340,
    height: 340,
    borderRadius: 170,
  },
  ambientRing: {
    position: 'absolute',
    top: 32,
    width: 260,
    height: 260,
    borderRadius: 130,
    borderWidth: 1,
    opacity: 0.35,
  },
  scrollContent: {
    flexGrow: 1,
    justifyContent: 'center',
    paddingHorizontal: 24,
    gap: 22,
  },
  backPill: {
    alignSelf: 'flex-start',
    paddingHorizontal: 14,
    paddingVertical: 7,
    borderRadius: 999,
    borderWidth: 1,
  },
  hero: {
    alignItems: 'center',
    gap: 12,
    marginBottom: 8,
  },
  brandEyebrowPill: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 7,
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 999,
    borderWidth: 1,
  },
  brandEyebrowDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
  },
  brandEyebrowText: {
    fontSize: 10,
    fontWeight: '700',
    letterSpacing: 1.8,
  },
  avatarStage: {
    width: 120,
    height: 120,
    alignItems: 'center',
    justifyContent: 'center',
    marginVertical: 4,
  },
  avatarGlassHalo: {
    position: 'absolute',
    width: 112,
    height: 112,
    borderRadius: 56,
    borderWidth: 1,
    opacity: 0.55,
  },
  title: {
    fontWeight: '700',
    textAlign: 'center',
    letterSpacing: -0.6,
  },
  subtitle: {
    textAlign: 'center',
    lineHeight: 21,
    paddingHorizontal: 12,
    maxWidth: 320,
  },
  sectionStack: {
    gap: 14,
  },
  openFormSection: {
    gap: 11,
  },
  primaryButton: {
    height: 56,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 24,
    gap: 10,
    shadowOffset: { width: 0, height: 10 },
    shadowOpacity: 0.28,
    shadowRadius: 20,
    elevation: 5,
  },
  qrGlyph: {
    width: 16,
    height: 16,
    position: 'relative',
  },
  qrCornerTL: {
    position: 'absolute',
    top: 0,
    left: 0,
    width: 6,
    height: 6,
    borderTopWidth: 2,
    borderLeftWidth: 2,
    borderTopLeftRadius: 2,
  },
  qrCornerTR: {
    position: 'absolute',
    top: 0,
    right: 0,
    width: 6,
    height: 6,
    borderTopWidth: 2,
    borderRightWidth: 2,
    borderTopRightRadius: 2,
  },
  qrCornerBL: {
    position: 'absolute',
    bottom: 0,
    left: 0,
    width: 6,
    height: 6,
    borderBottomWidth: 2,
    borderLeftWidth: 2,
    borderBottomLeftRadius: 2,
  },
  qrCornerBR: {
    position: 'absolute',
    bottom: 0,
    right: 0,
    width: 6,
    height: 6,
    borderBottomWidth: 2,
    borderRightWidth: 2,
    borderBottomRightRadius: 2,
  },
  primaryButtonText: {
    fontSize: 16,
    fontWeight: '700',
    letterSpacing: -0.2,
  },
  secondaryButton: {
    height: 52,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 22,
  },
  secondaryButtonText: {
    fontSize: 15,
    fontWeight: '600',
  },
  hairlineDividerRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
    marginTop: 8,
  },
  hairlineLine: {
    flex: 1,
    height: 1,
  },
  hairlineLabel: {
    fontSize: 11,
    fontWeight: '600',
    letterSpacing: 0.2,
  },
  inlineLinkBar: {
    width: '100%',
  },
  inlineLinkBarContent: {
    flexDirection: 'column',
    alignItems: 'stretch',
    paddingHorizontal: 14,
    paddingVertical: 10,
    gap: 10,
  },
  inlineLinkInput: {
    width: '100%',
    height: 42,
    fontSize: 14,
  },
  inlineLinkSubmit: {
    height: 40,
    paddingHorizontal: 16,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: '600',
    letterSpacing: 0.2,
  },
  input: {
    height: 48,
    borderRadius: 16,
    borderWidth: 1,
    paddingHorizontal: 16,
    fontSize: 15,
  },
  inlineAction: {
    height: 46,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 18,
  },
  rowActions: {
    flexDirection: 'row',
    gap: 10,
    marginTop: 10,
  },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginTop: 4,
    paddingVertical: 4,
  },
  advancedToggle: {
    alignSelf: 'flex-start',
    paddingVertical: 4,
  },
  advancedSection: {
    gap: 8,
  },
  cameraContainer: {
    height: 240,
    borderRadius: 24,
    borderWidth: 1,
    overflow: 'hidden',
    position: 'relative',
  },
  camera: {
    flex: 1,
  },
  viewfinderOverlay: {
    ...StyleSheet.absoluteFillObject,
    margin: 28,
  },
  vfBracketTL: {
    position: 'absolute',
    top: 0,
    left: 0,
    width: 24,
    height: 24,
    borderTopWidth: 3,
    borderLeftWidth: 3,
    borderTopLeftRadius: 8,
  },
  vfBracketTR: {
    position: 'absolute',
    top: 0,
    right: 0,
    width: 24,
    height: 24,
    borderTopWidth: 3,
    borderRightWidth: 3,
    borderTopRightRadius: 8,
  },
  vfBracketBL: {
    position: 'absolute',
    bottom: 0,
    left: 0,
    width: 24,
    height: 24,
    borderBottomWidth: 3,
    borderLeftWidth: 3,
    borderBottomLeftRadius: 8,
  },
  vfBracketBR: {
    position: 'absolute',
    bottom: 0,
    right: 0,
    width: 24,
    height: 24,
    borderBottomWidth: 3,
    borderRightWidth: 3,
    borderBottomRightRadius: 8,
  },
  permissionBox: {
    paddingVertical: 28,
    paddingHorizontal: 20,
    borderRadius: 24,
    borderWidth: 1,
    gap: 14,
    alignItems: 'center',
  },
  poolBadge: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 999,
    alignSelf: 'flex-start',
  },
  errorStrip: {
    borderWidth: 1,
    borderRadius: 18,
    padding: 14,
    gap: 10,
  },
  errorText: {
    fontSize: 13,
    lineHeight: 19,
  },
  retryChip: {
    alignSelf: 'flex-start',
    paddingHorizontal: 14,
    paddingVertical: 7,
    borderRadius: 999,
  },
  loadingRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    gap: 10,
  },
});
