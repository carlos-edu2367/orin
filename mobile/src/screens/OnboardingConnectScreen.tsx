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

export interface OnboardingConnectScreenProps {
  readonly initialQrPayload?: string | null;
  readonly onConnected?: (account: StoredAccount) => void;
  readonly onCancel?: () => void;
  readonly createClient?: (serverUrl: string, patToken?: string | null) => OrinMobileClient;
  readonly deviceName?: string;
}

type OnboardingMode = 'welcome' | 'scanner' | 'invite' | 'manual';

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
  try {
    return new URL(serverUrl).host;
  } catch {
    return serverUrl.replace(/[^A-Za-z0-9._-]/g, '_');
  }
}

export function OnboardingConnectScreen({
  initialQrPayload,
  onConnected,
  onCancel,
  createClient = buildDefaultClient,
  deviceName = 'Orin Android',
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

  const friendlyErrorFor = useCallback(
    (err: unknown): string => {
      if (err instanceof QrParseError) {
        if (err.code === 'CLEARTEXT_HTTP_DISALLOWED') {
          return t('onboarding.allowLocalHttpWarning');
        }
        return t('onboarding.invalidQr');
      }
      if (err instanceof OrinApiError) {
        if (err.status === 404 || err.status === 410) {
          return t('onboarding.inviteExpired');
        }
        return t('onboarding.connectionFailed');
      }
      return t('onboarding.connectionFailed');
    },
    [t],
  );

  const validateServerAndCompat = useCallback(
    async (serverUrl: string): Promise<MobileCompatibilityResponse> => {
      setStatusMessage(t('onboarding.validatingServer'));
      const probeClient = createClient(serverUrl);
      await probeClient.checkHealth();
      return probeClient.getCompatibility();
    },
    [createClient, t],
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
      const execute = async () => {
        const parsed = parseOnboardingLink(rawPayload, { allowLocalHttp });
        const compat = await validateServerAndCompat(parsed.serverUrl);

        if (parsed.kind === 'server') {
          setServerAddress(parsed.serverUrl);
          if (!username.trim()) {
            setUsername('local');
          }
          setStatusMessage(t('onboarding.serverLinkDetected'));
          setMode('manual');
          return;
        }

        const client = createClient(parsed.serverUrl);

        if (parsed.kind === 'pair') {
          const pair = await client.pairWithCode({
            pairing_code: parsed.pairingCode,
            device_name: deviceName,
            platform: 'android',
          });
          const me = await client.getMe(pair.access_token);
          const serverId = deriveServerId(parsed.serverUrl, compat);
          const deviceId = pair.device.device_id;
          const user = me.user;
          const resolvedUiLocale = resolveLocale(user.ui_locale ?? locale);
          const account: StoredAccount = {
            accountKey: buildAccountKey(serverId, user.user_id),
            serverId,
            serverUrl: parsed.serverUrl,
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
        setInviteServerUrl(parsed.serverUrl);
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
        setErrorMessage(friendlyErrorFor(err));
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
      setErrorMessage(t('onboarding.connectionFailed'));
      return;
    }
    setErrorMessage(null);
    setLoading(true);
    const execute = async () => {
      const compat = await validateServerAndCompat(inviteServerUrl);
      const client = createClient(inviteServerUrl);
      const accepted = await client.acceptInviteNative(inviteToken, {
        username: inviteUsername.trim(),
        password: invitePassword,
        display_name: inviteDisplayName.trim() || null,
        ui_locale: invitePreview?.default_ui_locale ?? locale,
        preferred_language: invitePreview?.default_preferred_language ?? locale,
        device_name: deviceName,
        platform: 'android',
      });
      const serverId = deriveServerId(inviteServerUrl, compat);
      const resolvedUiLocale = resolveLocale(accepted.user.ui_locale ?? locale);
      const account: StoredAccount = {
        accountKey: buildAccountKey(serverId, accepted.user.user_id),
        serverId,
        serverUrl: inviteServerUrl,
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
      setErrorMessage(friendlyErrorFor(err));
    } finally {
      setLoading(false);
      setStatusMessage(null);
    }
  };

  const handleManualConnect = async () => {
    setErrorMessage(null);
    setLoading(true);
    const execute = async () => {
      const normalized = normalizeServerUrl(serverAddress, { allowLocalHttp });
      const compat = await validateServerAndCompat(normalized.serverUrl);
      const serverId = deriveServerId(normalized.serverUrl, compat);

      if (showAdvanced && apiKey.trim()) {
        const cleanPat = apiKey.trim();
        const patClient = createClient(normalized.serverUrl, cleanPat);
        const [me, prefs] = await Promise.all([
          patClient.getMe(),
          patClient.getPreferences(),
        ]);
        const user = me.user;
        const resolvedUiLocale = resolveLocale(prefs.ui_locale ?? user.ui_locale ?? locale);
        const account: StoredAccount = {
          accountKey: buildAccountKey(serverId, user.user_id),
          serverId,
          serverUrl: normalized.serverUrl,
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

      const client = createClient(normalized.serverUrl);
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
        serverUrl: normalized.serverUrl,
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
      setErrorMessage(friendlyErrorFor(err));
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
      setErrorMessage(friendlyErrorFor(err));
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
      <ScrollView
        contentContainerStyle={[
          styles.scrollContent,
          {
            paddingTop: Math.max(insets.top + 24, 40),
            paddingBottom: Math.max(insets.bottom + 24, 32),
          },
        ]}
      >
        {onCancel ? (
          <Pressable
            testID="onboarding-cancel-button"
            onPress={onCancel}
            style={styles.backButton}
          >
            <Text style={{ color: tokens.colors.textSecondary, fontSize: tokens.typography.size.sm }}>
              {t('common.back')}
            </Text>
          </Pressable>
        ) : null}

        <View style={styles.hero}>
          <PulseAvatarSkia family="orb" preset="aura" size={92} state={loading ? 'reflecting' : 'idle'} />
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
          <LiquidGlassCard
            testID="onboarding-error-banner"
            radius={tokens.radii.lg}
            style={[styles.errorCard, { borderColor: tokens.colors.danger }]}
            contentStyle={styles.errorContent}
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
          </LiquidGlassCard>
        ) : null}

        {loading ? (
          <View style={styles.loadingRow}>
            <ActivityIndicator color={tokens.colors.accent} />
            <Text style={{ color: tokens.colors.textSecondary, fontSize: 13 }}>
              {statusMessage ?? t('common.loading')}
            </Text>
          </View>
        ) : null}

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
                },
              ]}
            >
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

            <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
              <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary }]}>
                {t('onboarding.pasteQrLabel')}
              </Text>
              <TextInput
                testID="onboarding-paste-qr-input"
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
                    backgroundColor: tokens.colors.surfaceSubtle,
                    borderColor: tokens.colors.glassBorder,
                  },
                ]}
              />
              <Pressable
                testID="onboarding-paste-qr-submit"
                accessibilityRole="button"
                disabled={!qrInput.trim() || loading}
                onPress={() => void handleQrPayload(qrInput)}
                style={[
                  styles.inlineAction,
                  {
                    backgroundColor: tokens.colors.accentSoft,
                    opacity: !qrInput.trim() || loading ? 0.5 : 1,
                  },
                ]}
              >
                <Text style={{ color: tokens.colors.accent, fontWeight: '600', fontSize: 14 }}>
                  {t('onboarding.useQrLinkButton')}
                </Text>
              </Pressable>
            </LiquidGlassCard>
          </View>
        ) : null}

        {mode === 'scanner' ? (
          <LiquidGlassCard radius={tokens.radii.card} contentStyle={styles.cardBody}>
            {cameraPermission?.granted ? (
              <View style={styles.cameraContainer}>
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
              </View>
            ) : (
              <View style={styles.permissionBox}>
                <Text style={{ color: tokens.colors.textSecondary, textAlign: 'center' }}>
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

            <Text style={[styles.fieldLabel, { color: tokens.colors.textSecondary, marginTop: 12 }]}>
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
                  backgroundColor: tokens.colors.surfaceSubtle,
                  borderColor: tokens.colors.glassBorder,
                },
              ]}
            />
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
          </LiquidGlassCard>
        ) : null}

        {mode === 'invite' ? (
          <LiquidGlassCard testID="onboarding-invite-form" radius={tokens.radii.card} contentStyle={styles.cardBody}>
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
          </LiquidGlassCard>
        ) : null}

        {mode === 'manual' ? (
          <LiquidGlassCard testID="onboarding-manual-form" radius={tokens.radii.card} contentStyle={styles.cardBody}>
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
          </LiquidGlassCard>
        ) : null}
      </ScrollView>
    </KeyboardAvoidingView>
  );
}

const styles = StyleSheet.create({
  screen: {
    flex: 1,
  },
  scrollContent: {
    paddingHorizontal: 22,
    gap: 18,
  },
  backButton: {
    alignSelf: 'flex-start',
    paddingVertical: 6,
  },
  hero: {
    alignItems: 'center',
    gap: 10,
    marginBottom: 4,
  },
  title: {
    fontWeight: '700',
    textAlign: 'center',
  },
  subtitle: {
    textAlign: 'center',
    lineHeight: 20,
    paddingHorizontal: 10,
  },
  sectionStack: {
    gap: 14,
  },
  primaryButton: {
    height: 54,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 22,
  },
  primaryButtonText: {
    fontSize: 16,
    fontWeight: '700',
  },
  secondaryButton: {
    height: 50,
    borderWidth: 1,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 20,
  },
  secondaryButtonText: {
    fontSize: 15,
    fontWeight: '600',
  },
  cardBody: {
    padding: 18,
    gap: 10,
  },
  fieldLabel: {
    fontSize: 12,
    fontWeight: '600',
  },
  input: {
    height: 46,
    borderRadius: 14,
    borderWidth: 1,
    paddingHorizontal: 14,
    fontSize: 15,
  },
  inlineAction: {
    height: 44,
    borderRadius: 999,
    alignItems: 'center',
    justifyContent: 'center',
    paddingHorizontal: 16,
  },
  rowActions: {
    flexDirection: 'row',
    gap: 10,
    marginTop: 8,
  },
  switchRow: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    marginTop: 4,
  },
  advancedToggle: {
    alignSelf: 'flex-start',
    paddingVertical: 4,
  },
  advancedSection: {
    gap: 8,
  },
  cameraContainer: {
    height: 220,
    borderRadius: 18,
    overflow: 'hidden',
  },
  camera: {
    flex: 1,
  },
  permissionBox: {
    paddingVertical: 24,
    gap: 12,
    alignItems: 'center',
  },
  poolBadge: {
    paddingHorizontal: 12,
    paddingVertical: 6,
    borderRadius: 999,
    alignSelf: 'flex-start',
  },
  errorCard: {
    borderWidth: 1,
  },
  errorContent: {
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
