import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AppState,
  BackHandler,
  Keyboard,
  Linking,
  StatusBar,
  StyleSheet,
  Text,
  View,
} from 'react-native';
import * as Notifications from 'expo-notifications';
import { QueryClient, QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query';
import { GestureHandlerRootView } from 'react-native-gesture-handler';
import Animated, {
  Easing,
  useAnimatedStyle,
  useSharedValue,
  withSpring,
  withTiming,
} from 'react-native-reanimated';
import { SafeAreaProvider } from 'react-native-safe-area-context';
import appConfig from '../app.json';
import { clearAccountLibraryCache } from './api/OrinMobileClient';
import { LiveVoiceSocket } from './api/liveVoiceSocket';
import type { SseFrame } from './api/mobileStreamClient';
import type {
  DiscordIntegrationState,
  PulseInitiative,
  PulseInstance,
  PulseLibraryTab,
} from './api/types';
import { FloatingBottomDock, type MobileTabId } from './components/FloatingBottomDock';
import { HubDrawerOverlay } from './components/HubDrawerOverlay';
import { UnifiedPulseHeader } from './components/UnifiedPulseHeader';
import { UpdateBannerCard } from './components/UpdateBannerCard';
import { I18nProvider, useI18n } from './i18n';
import {
  acquireDevicePushToken,
  PushNotificationService,
  requestNotificationPermission,
} from './push/PushNotificationService';
import { AccountSwitcherSheet } from './screens/AccountSwitcherSheet';
import { DiscordMobileSheet } from './screens/DiscordMobileSheet';
import { ObjectivesSheet } from './screens/ObjectivesSheet';
import { OnboardingConnectScreen } from './screens/OnboardingConnectScreen';
import { PulseChatScreen } from './screens/PulseChatScreen';
import { PulseFeedScreen } from './screens/PulseFeedScreen';
import { PulseFilesScreen } from './screens/PulseFilesScreen';
import { PulseGoalsScreen } from './screens/PulseGoalsScreen';
import { PulseIdeasScreen } from './screens/PulseIdeasScreen';
import { PulseStudioSheet } from './screens/PulseStudioSheet';
import { VoiceStageScreen, type VoiceStageState } from './screens/VoiceStageScreen';
import { AccountsProvider, useAccounts } from './state/AccountsContext';
import type { PushMode, PushUrgencyPolicy } from './storage/types';
import { ThemeProvider, useTheme } from './theme/ThemeContext';
import type { PendingAttachment } from './utils/attachments';

const CURRENT_APK_VERSION =
  typeof appConfig?.expo?.version === 'string' && appConfig.expo.version.trim()
    ? appConfig.expo.version.trim()
    : '1.1.1';

type ActiveSheet = 'none' | 'studio' | 'objectives' | 'discord' | 'accounts';

function createFallbackPulse(roleSummary: string): PulseInstance {
  return {
    pulse_id: 'pulse-default',
    user_id: 'local',
    slug: 'nova',
    is_primary: true,
    display_name: 'Nova',
    user_nickname: null,
    response_language: null,
    template_id: 'companion',
    role_summary: roleSummary,
    status: 'active',
    autonomy_level: 2,
    mascot_family: 'orb',
    mascot_preset: 'aura',
    mascot_config: {
      shape: 'cloud',
      color: 'pearl',
      eyes: 'classic',
      glasses: 'none',
      accessory: 'none',
    },
    traits: {},
    bond_stage: 'familiar',
    affinity_score: 0.7,
    current_mood: 'calm',
    style_notes: [],
    interaction_count: 0,
    scoped_project_ids: [],
    primary_conversation_id: null,
    pending_initiatives_count: 0,
    active_objectives_count: 0,
    suggested_objectives_count: 0,
    created_at: null,
    updated_at: null,
  };
}

const DEFAULT_DISCORD_STATE: DiscordIntegrationState = {
  enabled: false,
  configured: false,
};

function isSupportedDeepLink(url: string | null | undefined): boolean {
  if (!url) return false;
  const trimmed = url.trim().toLowerCase();
  return (
    trimmed.startsWith('orin://pair') ||
    trimmed.startsWith('orin://invite') ||
    /^https?:\/\/[^/]+\/invite\/[^/?#]+/.test(trimmed)
  );
}

interface PulseShellProps {
  readonly deepLinkUrl: string | null;
  readonly onClearDeepLink: () => void;
}

export function PulseShell({ deepLinkUrl, onClearDeepLink }: PulseShellProps): React.ReactElement {
  const { resolvedScheme, tokens } = useTheme();
  const { t, setLocale } = useI18n();
  const queryClient = useQueryClient();
  const {
    accounts,
    activeAccount,
    activeAccountKey,
    activeClient,
    vault,
    storage,
    updateAccount,
    getClientForAccount,
  } = useAccounts();

  const [activeTab, setActiveTab] = useState<MobileTabId>('chat');
  const [activeSheet, setActiveSheet] = useState<ActiveSheet>('none');
  const [hubDrawerOpen, setHubDrawerOpen] = useState(false);
  const [addingAccount, setAddingAccount] = useState(false);
  const [selectedPulseId, setSelectedPulseId] = useState<string | null>(null);
  const [ensuredConvByPulse, setEnsuredConvByPulse] = useState<Record<string, string>>({});
  const [chatDraftSeed, setChatDraftSeed] = useState('');
  const [chatAttachmentSeed, setChatAttachmentSeed] = useState<PendingAttachment | null>(null);
  const [voiceOpen, setVoiceOpen] = useState(false);
  const [voiceState, setVoiceState] = useState<VoiceStageState>('listening');
  const [voiceCaption, setVoiceCaption] = useState('');
  const [voiceAudioLevel, setVoiceAudioLevel] = useState(0.15);
  const [keyboardVisible, setKeyboardVisible] = useState(false);
  const [sseReconnecting, setSseReconnecting] = useState(false);

  // Header contextual action states
  const [feedInstructionsOverride, setFeedInstructionsOverride] = useState(false);
  const [feedInstructionsEditing, setFeedInstructionsEditing] = useState(false);
  const [ideasReflecting, setIdeasReflecting] = useState(false);
  const [goalCreateSignal, setGoalCreateSignal] = useState(0);
  const [filesSubTab, setFilesSubTab] = useState<PulseLibraryTab>('files');
  const [filesUploadSignal, setFilesUploadSignal] = useState(0);

  const tabOpacity = useSharedValue(1);
  const tabShiftY = useSharedValue(0);

  useEffect(() => {
    tabOpacity.value = 0.78;
    tabShiftY.value = 6;
    tabOpacity.value = withTiming(1, { duration: 200, easing: Easing.inOut(Easing.ease) });
    tabShiftY.value = withSpring(0);
  }, [activeTab, tabOpacity, tabShiftY]);

  const animatedBodyStyle = useAnimatedStyle(() => ({
    opacity: tabOpacity.value,
    transform: [{ translateY: tabShiftY.value }],
  }));

  const voiceSocketRef = useRef<LiveVoiceSocket | null>(null);
  const voiceOpenRef = useRef(false);
  const accountsRef = useRef(accounts);
  accountsRef.current = accounts;
  const prevAccountKeyRef = useRef<string | null>(activeAccountKey);
  const wasDisconnectedRef = useRef(false);

  const pushService = useMemo(
    () =>
      new PushNotificationService({
        vault,
        storage,
        getAccounts: () => accountsRef.current,
        getClientForAccount,
      }),
    [getClientForAccount, storage, vault],
  );

  const handleConsumeChatAttachment = useCallback(() => {
    setChatAttachmentSeed(null);
  }, []);

  const invalidatePulseQueries = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['pulse-feed'] });
    void queryClient.invalidateQueries({ queryKey: ['pulse-ideas'] });
    void queryClient.invalidateQueries({ queryKey: ['pulse-feed-instructions'] });
    void queryClient.invalidateQueries({ queryKey: ['pulse-objectives'] });
    void queryClient.invalidateQueries({ queryKey: ['pulses'] });
    void queryClient.invalidateQueries({ queryKey: ['pulse-library'] });
    void queryClient.invalidateQueries({ queryKey: ['pulse-conversation'] });
  }, [queryClient]);

  // Reset overlays and clean removed account's disk cache on account switch
  useEffect(() => {
    const prevKey = prevAccountKeyRef.current;
    if (prevKey && prevKey !== activeAccountKey) {
      setHubDrawerOpen(false);
      setActiveSheet('none');
      setSelectedPulseId(null);
      setEnsuredConvByPulse({});
      setChatDraftSeed('');
      setChatAttachmentSeed(null);
      setFeedInstructionsOverride(false);
      setFeedInstructionsEditing(false);
      const stillPresent = accounts.some((acc) => acc.accountKey === prevKey);
      if (!stillPresent) {
        void clearAccountLibraryCache(prevKey);
      }
    }
    prevAccountKeyRef.current = activeAccountKey;
  }, [accounts, activeAccountKey]);

  // Hide dock automatically while soft keyboard is open on Chat
  useEffect(() => {
    if (typeof Keyboard?.addListener !== 'function') return undefined;
    const showSub = Keyboard.addListener('keyboardDidShow', () => setKeyboardVisible(true));
    const hideSub = Keyboard.addListener('keyboardDidHide', () => setKeyboardVisible(false));
    return () => {
      showSub?.remove?.();
      hideSub?.remove?.();
    };
  }, []);

  const handleDirectStreamEvent = useCallback(
    (accountKey: string, frame: SseFrame) => {
      invalidatePulseQueries();

      const matchedAccount = accountsRef.current.find((item) => item.accountKey === accountKey);
      if (!matchedAccount || matchedAccount.pushMode === 'disabled') {
        return;
      }

      const parsed = frame.parsedData;
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        const rec = parsed as Record<string, unknown>;
        if (
          frame.event === 'wake' ||
          frame.event === 'dismiss' ||
          rec.kind === 'wake' ||
          rec.kind === 'dismiss'
        ) {
          void pushService.processWakePayload(parsed).catch(() => undefined);
          return;
        }
        void pushService.presentDirectStreamEvent(matchedAccount, frame).catch(() => undefined);
      }
    },
    [invalidatePulseQueries, pushService],
  );

  const handleDirectStreamStatusChange = useCallback(
    (_accountKey: string, status: 'connecting' | 'connected' | 'reconnecting' | 'stopped') => {
      if (status === 'reconnecting') {
        wasDisconnectedRef.current = true;
        setSseReconnecting(true);
      } else if (status === 'connected') {
        setSseReconnecting(false);
        if (wasDisconnectedRef.current) {
          wasDisconnectedRef.current = false;
          invalidatePulseQueries();
        }
      } else if (status === 'stopped') {
        setSseReconnecting(false);
      }
    },
    [invalidatePulseQueries],
  );

  // Sync UI locale with active account
  useEffect(() => {
    if (activeAccount?.uiLocale) {
      setLocale(activeAccount.uiLocale);
    }
  }, [activeAccount?.uiLocale, setLocale]);

  // Register Expo notification wake & action response listeners
  useEffect(() => {
    const receivedSub = Notifications.addNotificationReceivedListener((notification) => {
      const rawData = notification?.request?.content?.data;
      if (!rawData) return;
      void pushService
        .processWakePayload(rawData)
        .then((result) => {
          if (result.status === 'displayed' || result.status === 'dismissed') {
            invalidatePulseQueries();
          }
        })
        .catch(() => undefined);
    });

    const responseSub = Notifications.addNotificationResponseReceivedListener((response) => {
      const data = (response?.notification?.request?.content?.data ?? {}) as Record<
        string,
        unknown
      >;
      const actionId = response?.actionIdentifier;
      const accountKey =
        typeof data.accountKey === 'string' && data.accountKey
          ? data.accountKey
          : activeAccountKey ?? '';
      if (!actionId || !accountKey) return;
      void pushService
        .handleNotificationAction({
          actionId,
          accountKey,
          eventId: typeof data.eventId === 'string' ? data.eventId : null,
          pulseId: typeof data.pulseId === 'string' ? data.pulseId : null,
          initiativeId: typeof data.initiativeId === 'string' ? data.initiativeId : null,
          userText: typeof response?.userText === 'string' ? response.userText : null,
        })
        .then((result) => {
          if (result.status === 'decided' || result.status === 'replied') {
            invalidatePulseQueries();
          }
        })
        .catch(() => undefined);
    });

    return () => {
      receivedSub?.remove?.();
      responseSub?.remove?.();
    };
  }, [activeAccountKey, invalidatePulseQueries, pushService]);

  // Initialize channels, push registration & live SSE stream for active account
  useEffect(() => {
    if (!activeAccount || !activeClient) return undefined;
    void pushService
      .ensurePushReady(activeAccount, activeClient, {
        promptIfUndetermined: false,
      })
      .catch(() => undefined);

    // Keep live SSE synchronization active for the signed-in account even when
    // local push notifications are disabled (`pushMode === 'disabled'`).
    pushService.startDirectStream(activeAccount, activeClient, {
      onEvent: handleDirectStreamEvent,
      onStatusChange: handleDirectStreamStatusChange,
    });

    return () => {
      pushService.stopDirectStream(activeAccount.accountKey);
    };
  }, [
    activeAccount,
    activeClient,
    handleDirectStreamEvent,
    handleDirectStreamStatusChange,
    pushService,
  ]);

  const pulsesQuery = useQuery({
    queryKey: ['pulses', activeAccountKey],
    enabled: Boolean(activeClient && activeAccountKey),
    queryFn: () => activeClient!.listPulses(),
  });

  const fallbackPulse = useMemo(
    () => createFallbackPulse(t('studio.defaultFallbackRole')),
    [t],
  );
  const pulses =
    pulsesQuery.data && pulsesQuery.data.length > 0 ? pulsesQuery.data : [fallbackPulse];
  const activePulse = useMemo(() => {
    if (selectedPulseId) {
      const found = pulses.find((item) => item.pulse_id === selectedPulseId);
      if (found) return found;
    }
    return pulses.find((item) => item.is_primary) ?? pulses[0];
  }, [pulses, selectedPulseId]);

  const feedQuery = useQuery({
    queryKey: ['pulse-feed', activeAccountKey, activePulse.pulse_id],
    enabled: Boolean(activeClient && activeAccountKey),
    queryFn: () =>
      typeof activeClient!.listPulseFeed === 'function'
        ? activeClient!.listPulseFeed(activePulse.pulse_id, 'feed', { limit: 30 })
        : activeClient!.listFeed({ pulse_id: activePulse.pulse_id, tab: 'feed', limit: 30 }),
  });

  const ideasQuery = useQuery({
    queryKey: ['pulse-ideas', activeAccountKey, activePulse.pulse_id],
    enabled: Boolean(activeClient && activeAccountKey),
    queryFn: () =>
      typeof activeClient!.listPulseFeed === 'function'
        ? activeClient!.listPulseFeed(activePulse.pulse_id, 'ideas', { limit: 40 })
        : activeClient!.listFeed({ pulse_id: activePulse.pulse_id, tab: 'ideas', limit: 40 }),
  });

  const feedInstructionsQuery = useQuery({
    queryKey: ['pulse-feed-instructions', activeAccountKey, activePulse.pulse_id],
    enabled:
      Boolean(activeClient && activeAccountKey && activeTab === 'feed') &&
      typeof activeClient?.getFeedInstructions === 'function',
    queryFn: () => activeClient!.getFeedInstructions(activePulse.pulse_id),
  });

  const compatQuery = useQuery({
    queryKey: ['mobile-compat', activeAccountKey],
    enabled: Boolean(activeClient && activeAccountKey),
    queryFn: () => activeClient!.getCompatibility(),
    staleTime: 60_000,
    refetchOnReconnect: true,
  });

  // Re-check APK compatibility and invalidate active queries on foreground return (P1-9)
  useEffect(() => {
    if (!activeAccountKey || typeof AppState?.addEventListener !== 'function') return undefined;
    const sub = AppState.addEventListener('change', (nextState) => {
      if (nextState === 'active') {
        void queryClient.invalidateQueries({ queryKey: ['mobile-compat', activeAccountKey] });
        invalidatePulseQueries();
      }
    });
    return () => {
      sub?.remove?.();
    };
  }, [activeAccountKey, invalidatePulseQueries, queryClient]);

  const activeConversationId =
    activePulse.primary_conversation_id ?? ensuredConvByPulse[activePulse.pulse_id] ?? null;

  const conversationQuery = useQuery({
    queryKey: ['pulse-conversation', activeAccountKey, activeConversationId],
    enabled: Boolean(activeClient && activeAccountKey && activeConversationId),
    queryFn: () => activeClient!.getConversation(activeConversationId!),
  });

  const objectivesQuery = useQuery({
    queryKey: ['pulse-objectives', activeAccountKey, activePulse.pulse_id],
    enabled: Boolean(
      activeClient &&
        activeAccountKey &&
        (activeTab === 'goals' || activeSheet === 'objectives'),
    ),
    queryFn: () => activeClient!.listObjectives({ pulse_id: activePulse.pulse_id }),
  });

  const libraryFilesQuery = useQuery({
    queryKey: ['pulse-library', activeAccountKey, activePulse.pulse_id, 'files'],
    enabled:
      Boolean(activeClient && activeAccountKey && activeTab === 'files') &&
      typeof activeClient?.listPulseLibrary === 'function',
    queryFn: () => activeClient!.listPulseLibrary(activePulse.pulse_id, 'files'),
  });

  const libraryMediaQuery = useQuery({
    queryKey: ['pulse-library', activeAccountKey, activePulse.pulse_id, 'media'],
    enabled:
      Boolean(activeClient && activeAccountKey && activeTab === 'files' && filesSubTab === 'media') &&
      typeof activeClient?.listPulseLibrary === 'function',
    queryFn: () => activeClient!.listPulseLibrary(activePulse.pulse_id, 'media'),
  });

  const discordStateQuery = useQuery({
    queryKey: ['discord-state', activeAccountKey],
    enabled: Boolean(activeClient && activeAccountKey && activeSheet === 'discord'),
    queryFn: () => activeClient!.getDiscordState(),
  });

  const discordRoutesQuery = useQuery({
    queryKey: ['discord-routes', activeAccountKey],
    enabled: Boolean(activeClient && activeAccountKey && activeSheet === 'discord'),
    queryFn: () => activeClient!.listDiscordPulseRoutes(),
  });

  const handleOpenVoice = async () => {
    setVoiceCaption('');
    setVoiceState('listening');
    setVoiceAudioLevel(0.2);
    voiceOpenRef.current = true;
    setVoiceOpen(true);

    if (!activeClient) return;

    let conversationId = activePulse.primary_conversation_id;
    if (!conversationId) {
      try {
        const ensured = await activeClient.ensurePulseConversation(activePulse.pulse_id);
        conversationId = ensured.conversation_id;
        if (activeAccount) {
          pushService.cachePulseConversationId(
            activeAccount.accountKey,
            activePulse.pulse_id,
            conversationId,
          );
        }
        void pulsesQuery.refetch();
      } catch {
        return;
      }
    }

    if (!conversationId || !voiceOpenRef.current) return;

    const socket = new LiveVoiceSocket({
      client: activeClient,
      conversationId,
      handlers: {
        onSttProcessing: () => setVoiceState('thinking'),
        onSttTranscript: (ev) => {
          setVoiceCaption(ev.text);
          setVoiceState('thinking');
        },
        onTtsChunk: (ev) => {
          setVoiceState('speaking');
          setVoiceAudioLevel(0.65);
          if (ev.text) setVoiceCaption(ev.text);
        },
        onAudioClear: () => {
          setVoiceState('listening');
          setVoiceAudioLevel(0.18);
        },
      },
    });
    voiceSocketRef.current = socket;
    void socket.connect().catch(() => undefined);
  };

  const handleCloseVoice = () => {
    voiceOpenRef.current = false;
    voiceSocketRef.current?.disconnect();
    voiceSocketRef.current = null;
    setVoiceOpen(false);
  };

  const handleDiscussInitiative = (initiative: PulseInitiative) => {
    setChatDraftSeed(t('feed.discussSeed', { title: initiative.title }));
    setActiveTab('chat');
  };

  const handleStarterPrompt = (prompt: string) => {
    setChatDraftSeed(prompt);
    setActiveTab('chat');
  };

  const handleReflectIdeasNow = async () => {
    if (!activeClient || ideasReflecting) return;
    setIdeasReflecting(true);
    try {
      await activeClient.reflectNow(activePulse.pulse_id, false);
      invalidatePulseQueries();
    } catch {
      // Non-blocking reflection trigger
    } finally {
      setIdeasReflecting(false);
    }
  };

  const handlePushConfigChanged = async (
    nextMode: PushMode,
    nextUrgency: PushUrgencyPolicy,
    endpointUrl?: string | null,
  ) => {
    if (!activeAccount || !activeClient) return;
    let pushToken: string | null = null;
    if (nextMode !== 'disabled') {
      await pushService.initializeChannels(activeAccount).catch(() => undefined);
      const perm = await requestNotificationPermission();
      if (nextMode === 'relay' && perm.status === 'granted') {
        pushToken = await acquireDevicePushToken();
      }
    }
    await pushService.configurePushMode({
      account: activeAccount,
      client: activeClient,
      pushMode: nextMode,
      pushToken,
      pushUrgencyPolicy: nextUrgency,
      pushEndpointUrl: endpointUrl,
      onServerIdHashUpdated: (accountKey, serverIdHash) => {
        updateAccount(accountKey, { serverIdHash });
      },
      onDirectStreamEvent: handleDirectStreamEvent,
    });
    updateAccount(activeAccount.accountKey, {
      pushMode: nextMode,
      pushUrgencyPolicy: nextUrgency,
    });
  };

  // Hardware Android Back closes active overlay sheets or Voice Stage smoothly.
  useEffect(() => {
    if (
      (!voiceOpen && activeSheet === 'none' && !hubDrawerOpen) ||
      typeof BackHandler?.addEventListener !== 'function'
    ) {
      return undefined;
    }
    const sub = BackHandler.addEventListener('hardwareBackPress', () => {
      if (voiceOpen) {
        handleCloseVoice();
        return true;
      }
      if (activeSheet !== 'none') {
        setActiveSheet('none');
        return true;
      }
      if (hubDrawerOpen) {
        setHubDrawerOpen(false);
        return true;
      }
      return false;
    });
    return () => {
      sub?.remove?.();
    };
  }, [activeSheet, hubDrawerOpen, voiceOpen]);

  if (!activeAccount || addingAccount || Boolean(deepLinkUrl)) {
    return (
      <>
        <StatusBar barStyle={resolvedScheme === 'dark' ? 'light-content' : 'dark-content'} />
        <OnboardingConnectScreen
          initialQrPayload={deepLinkUrl}
          onCancel={
            activeAccount
              ? () => {
                  setAddingAccount(false);
                  onClearDeepLink();
                }
              : undefined
          }
          onConnected={() => {
            setAddingAccount(false);
            onClearDeepLink();
            setActiveTab('chat');
          }}
        />
      </>
    );
  }

  const feedItems = feedQuery.data?.items ?? [];
  const ideasItems = ideasQuery.data?.items ?? [];
  const feedPendingCount = feedItems.filter(
    (item) => item.state === 'awaiting_approval' || item.state === 'ready',
  ).length;
  const ideasPendingCount = ideasItems.filter(
    (item) => item.state === 'awaiting_approval' || item.state === 'ready',
  ).length;
  const totalPendingCount = feedPendingCount + ideasPendingCount;

  const isOffline = activeAccount.online === false || sseReconnecting;
  const dockHidden = activeTab === 'chat' && keyboardVisible;

  const handleHeaderRightAction = () => {
    switch (activeTab) {
      case 'chat':
        void handleOpenVoice();
        break;
      case 'feed':
        setFeedInstructionsOverride(true);
        setFeedInstructionsEditing(true);
        break;
      case 'ideas':
        void handleReflectIdeasNow();
        break;
      case 'goals':
        setGoalCreateSignal((n) => n + 1);
        break;
      case 'files':
        setFilesUploadSignal((n) => n + 1);
        break;
    }
  };

  return (
    <View style={[styles.shell, { backgroundColor: tokens.colors.background }]}>
      <StatusBar barStyle={resolvedScheme === 'dark' ? 'light-content' : 'dark-content'} />

      <UnifiedPulseHeader
        activePulse={activePulse}
        activeTab={activeTab}
        pendingCount={totalPendingCount}
        avatarState={totalPendingCount > 0 ? 'needs_approval' : 'idle'}
        onOpenHub={() => setHubDrawerOpen(true)}
        onPressPulsePill={() => setHubDrawerOpen(true)}
        onRightAction={handleHeaderRightAction}
        rightActionBusy={activeTab === 'ideas' && ideasReflecting}
      />

      {isOffline ? (
        <View
          testID="shell-offline-banner"
          style={[
            styles.offlineBanner,
            {
              backgroundColor: tokens.colors.surface,
              borderBottomColor: tokens.colors.divider,
            },
          ]}
        >
          <Text style={[styles.offlineBannerText, { color: tokens.colors.textSecondary }]}>
            {t('common.offlineCachedBanner')}
          </Text>
        </View>
      ) : null}

      {compatQuery.data && activeTab !== 'feed' ? (
        <View style={styles.globalUpdateWrap}>
          <UpdateBannerCard
            testID="global-update-banner"
            currentVersion={CURRENT_APK_VERSION}
            compatibility={compatQuery.data}
          />
        </View>
      ) : null}

      <Animated.View style={[styles.body, animatedBodyStyle]}>
        {activeTab === 'chat' ? (
          <PulseChatScreen
            key={activePulse.pulse_id}
            activePulse={activePulse}
            conversationId={activeConversationId}
            activityCursor={conversationQuery.data?.activity_cursor ?? null}
            messages={conversationQuery.data?.messages ?? []}
            turns={conversationQuery.data?.turns ?? []}
            client={activeClient}
            pulses={pulses}
            initialDraft={chatDraftSeed}
            initialAttachment={chatAttachmentSeed}
            onInitialAttachmentConsumed={handleConsumeChatAttachment}
            hideHeader
            dockVisible={!dockHidden}
            accountScope={activeAccount.accountKey}
            offline={isOffline}
            onMessageSent={(_text, conversationId) => {
              setChatDraftSeed('');
              setChatAttachmentSeed(null);
              if (conversationId && activePulse.primary_conversation_id !== conversationId) {
                setEnsuredConvByPulse((prev) => ({
                  ...prev,
                  [activePulse.pulse_id]: conversationId,
                }));
                void pulsesQuery.refetch();
              }
              pushService.cachePulseConversationId(
                activeAccount.accountKey,
                activePulse.pulse_id,
                conversationId,
              );
              void conversationQuery.refetch();
            }}
            onTurnCompleted={() => {
              void queryClient.invalidateQueries({
                queryKey: ['pulse-conversation', activeAccountKey],
              });
              void conversationQuery.refetch();
            }}
            onProactiveActionResolved={() => {
              invalidatePulseQueries();
            }}
            onReloadConversation={() => {
              invalidatePulseQueries();
            }}
            onOpenVoice={() => void handleOpenVoice()}
            onOpenHub={() => setHubDrawerOpen(true)}
            onSelectPulse={(pulseId) => setSelectedPulseId(pulseId)}
          />
        ) : null}

        {activeTab === 'feed' ? (
          <PulseFeedScreen
            activePulse={activePulse}
            initiatives={feedItems}
            client={activeClient}
            userName={activeAccount.displayName}
            currentVersion={CURRENT_APK_VERSION}
            compatibility={compatQuery.data ?? null}
            hideHeader
            accountScope={activeAccount.accountKey}
            instructions={feedInstructionsQuery.data ?? null}
            instructionsVisibleOverride={feedInstructionsOverride}
            instructionsEditingOverride={feedInstructionsEditing}
            loading={feedQuery.isLoading}
            refreshing={feedQuery.isRefetching}
            errorMessage={feedQuery.isError ? t('feed.loadFailed') : null}
            onRefresh={() => {
              void feedQuery.refetch();
              void feedInstructionsQuery.refetch();
            }}
            onClearInstructionsOverride={() => {
              setFeedInstructionsOverride(false);
              setFeedInstructionsEditing(false);
            }}
            onSaveInstructions={async (nextText) => {
              if (!activeClient) return false;
              await activeClient.updateFeedInstructions(activePulse.pulse_id, {
                feed_instructions: nextText || null,
                dismissed: false,
              });
              void feedInstructionsQuery.refetch();
              void pulsesQuery.refetch();
              return true;
            }}
            onDismissInstructions={async () => {
              if (!activeClient) return;
              await activeClient.updateFeedInstructions(activePulse.pulse_id, {
                dismissed: true,
              });
              void feedInstructionsQuery.refetch();
              void pulsesQuery.refetch();
            }}
            onDecisionCompleted={() => {
              invalidatePulseQueries();
            }}
            onDiscussInitiative={handleDiscussInitiative}
            onStarterPrompt={handleStarterPrompt}
          />
        ) : null}

        {activeTab === 'ideas' ? (
          <PulseIdeasScreen
            activePulse={activePulse}
            ideas={ideasItems}
            client={activeClient}
            loading={ideasQuery.isLoading}
            refreshing={ideasQuery.isRefetching}
            reflecting={ideasReflecting}
            errorMessage={ideasQuery.isError ? t('ideas.loadFailed') : null}
            onRefresh={() => void ideasQuery.refetch()}
            onReflectNow={() => void handleReflectIdeasNow()}
            onDecisionCompleted={() => {
              invalidatePulseQueries();
            }}
            onDiscussIdea={handleDiscussInitiative}
          />
        ) : null}

        {activeTab === 'goals' ? (
          <PulseGoalsScreen
            activePulse={activePulse}
            objectives={objectivesQuery.data ?? []}
            client={activeClient}
            loading={objectivesQuery.isLoading}
            refreshing={objectivesQuery.isRefetching}
            errorMessage={objectivesQuery.isError ? t('goals.loadFailed') : null}
            openCreateSignal={goalCreateSignal}
            onRefresh={() => void objectivesQuery.refetch()}
            onObjectivesChanged={() => {
              void objectivesQuery.refetch();
              void pulsesQuery.refetch();
            }}
          />
        ) : null}

        {activeTab === 'files' ? (
          <PulseFilesScreen
            activePulse={activePulse}
            conversationId={activeConversationId}
            filesItems={libraryFilesQuery.data?.items ?? []}
            mediaItems={libraryMediaQuery.data?.items ?? []}
            activeSubTab={filesSubTab}
            onChangeSubTab={setFilesSubTab}
            client={activeClient}
            accountScope={activeAccount.accountKey}
            loading={
              filesSubTab === 'files' ? libraryFilesQuery.isLoading : libraryMediaQuery.isLoading
            }
            refreshing={
              filesSubTab === 'files'
                ? libraryFilesQuery.isRefetching
                : libraryMediaQuery.isRefetching
            }
            errorMessage={
              (filesSubTab === 'files' && libraryFilesQuery.isError) ||
              (filesSubTab === 'media' && libraryMediaQuery.isError)
                ? t('files.loadFailed')
                : null
            }
            uploadSignal={filesUploadSignal}
            onRefresh={() => {
              void libraryFilesQuery.refetch();
              void libraryMediaQuery.refetch();
            }}
            onLibraryUpdated={() => {
              void queryClient.invalidateQueries({ queryKey: ['pulse-library'] });
              void queryClient.invalidateQueries({ queryKey: ['pulse-conversation'] });
            }}
            onSendToChat={(promptText, attachment) => {
              setChatDraftSeed(promptText);
              setChatAttachmentSeed(attachment ?? null);
              setActiveTab('chat');
            }}
          />
        ) : null}
      </Animated.View>

      <FloatingBottomDock
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        feedPendingCount={feedPendingCount}
        ideasPendingCount={ideasPendingCount}
        pendingCount={totalPendingCount}
        voiceActive={voiceOpen}
        hidden={dockHidden}
      />

      {/* In-Tree Hub Drawer Overlay (opened by `=` or Pulse pill in UnifiedPulseHeader) */}
      <HubDrawerOverlay
        visible={hubDrawerOpen}
        pulses={pulses}
        activePulseId={activePulse.pulse_id}
        client={activeClient}
        responseLanguage={activeAccount.preferredLanguage}
        onClose={() => setHubDrawerOpen(false)}
        onSelectPulse={(pulseId) => setSelectedPulseId(pulseId)}
        onPulseCreated={() => {
          void pulsesQuery.refetch();
        }}
        onResponseLanguageChange={(lang) => {
          updateAccount(activeAccount.accountKey, { preferredLanguage: lang });
        }}
        onOpenStudio={() => setActiveSheet('studio')}
        onOpenObjectives={() => setActiveTab('goals')}
        onOpenDiscord={() => setActiveSheet('discord')}
        onOpenAccounts={() => setActiveSheet('accounts')}
      />

      {/* In-tree Full-Screen Overlays (zero native Android Modal) */}
      {voiceOpen ? (
        <View
          testID="overlay-voice-stage"
          accessibilityViewIsModal
          style={[styles.sheetOverlay, { backgroundColor: tokens.colors.background }]}
        >
          <VoiceStageScreen
            activePulse={activePulse}
            voiceState={voiceState}
            captionText={voiceCaption}
            audioLevel={voiceAudioLevel}
            liveVoiceSocket={voiceSocketRef.current}
            onToggleMute={() => undefined}
            onClose={handleCloseVoice}
          />
        </View>
      ) : null}

      {activeSheet === 'studio' ? (
        <View
          testID="overlay-pulse-studio"
          accessibilityViewIsModal
          style={[styles.sheetOverlay, { backgroundColor: tokens.colors.background }]}
        >
          <PulseStudioSheet
            pulse={activePulse}
            client={activeClient}
            onSaved={() => {
              void pulsesQuery.refetch();
            }}
            onClose={() => setActiveSheet('none')}
          />
        </View>
      ) : null}

      {activeSheet === 'objectives' ? (
        <View
          testID="overlay-objectives"
          accessibilityViewIsModal
          style={[styles.sheetOverlay, { backgroundColor: tokens.colors.background }]}
        >
          <ObjectivesSheet
            pulseId={activePulse.pulse_id}
            objectives={objectivesQuery.data ?? []}
            client={activeClient}
            onObjectivesChanged={() => {
              void objectivesQuery.refetch();
            }}
            onClose={() => setActiveSheet('none')}
          />
        </View>
      ) : null}

      {activeSheet === 'discord' ? (
        <View
          testID="overlay-discord"
          accessibilityViewIsModal
          style={[styles.sheetOverlay, { backgroundColor: tokens.colors.background }]}
        >
          <DiscordMobileSheet
            discordState={discordStateQuery.data ?? DEFAULT_DISCORD_STATE}
            routes={discordRoutesQuery.data ?? []}
            pushMode={activeAccount.pushMode}
            pushUrgencyPolicy={activeAccount.pushUrgencyPolicy}
            client={activeClient}
            onPushConfigChanged={handlePushConfigChanged}
            onClose={() => setActiveSheet('none')}
          />
        </View>
      ) : null}

      {activeSheet === 'accounts' ? (
        <View
          testID="overlay-accounts"
          accessibilityViewIsModal
          style={[styles.sheetOverlay, { backgroundColor: tokens.colors.background }]}
        >
          <AccountSwitcherSheet
            onAddAccount={() => {
              setActiveSheet('none');
              setAddingAccount(true);
            }}
            onSwitched={() => {
              setSelectedPulseId(null);
              setActiveTab('chat');
            }}
            onClose={() => setActiveSheet('none')}
          />
        </View>
      ) : null}
    </View>
  );
}

export default function App(): React.ReactElement {
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: {
            retry: 1,
            staleTime: 15_000,
          },
        },
      }),
  );
  const [deepLinkUrl, setDeepLinkUrl] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void Linking.getInitialURL()
      .then((initial) => {
        if (active && isSupportedDeepLink(initial)) {
          setDeepLinkUrl(initial);
        }
      })
      .catch(() => undefined);

    const sub = Linking.addEventListener('url', ({ url }: { url: string }) => {
      if (isSupportedDeepLink(url)) {
        setDeepLinkUrl(url);
      }
    });

    return () => {
      active = false;
      sub?.remove?.();
    };
  }, []);

  return (
    <SafeAreaProvider>
      <GestureHandlerRootView style={styles.root}>
        <QueryClientProvider client={queryClient}>
          <I18nProvider>
            <ThemeProvider>
              <AccountsProvider queryClient={queryClient}>
                <PulseShell
                  deepLinkUrl={deepLinkUrl}
                  onClearDeepLink={() => setDeepLinkUrl(null)}
                />
              </AccountsProvider>
            </ThemeProvider>
          </I18nProvider>
        </QueryClientProvider>
      </GestureHandlerRootView>
    </SafeAreaProvider>
  );
}

const styles = StyleSheet.create({
  root: {
    flex: 1,
  },
  shell: {
    flex: 1,
  },
  offlineBanner: {
    paddingHorizontal: 16,
    paddingVertical: 6,
    borderBottomWidth: StyleSheet.hairlineWidth,
    alignItems: 'center',
  },
  offlineBannerText: {
    fontSize: 12,
    fontWeight: '600',
  },
  globalUpdateWrap: {
    paddingHorizontal: 14,
    paddingTop: 8,
  },
  body: {
    flex: 1,
  },
  sheetOverlay: {
    ...StyleSheet.absoluteFillObject,
    zIndex: 100,
    elevation: 32,
  },
});
