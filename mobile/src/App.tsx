import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { AppState, BackHandler, Linking, StatusBar, StyleSheet, View } from 'react-native';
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
import { SafeAreaProvider, useSafeAreaInsets } from 'react-native-safe-area-context';
import appConfig from '../app.json';
import { LiveVoiceSocket } from './api/liveVoiceSocket';
import type { SseFrame } from './api/mobileStreamClient';
import type {
  DiscordIntegrationState,
  PulseInitiative,
  PulseInstance,
} from './api/types';
import { FloatingBottomDock, type MobileTabId } from './components/FloatingBottomDock';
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
import { PulseHubScreen } from './screens/PulseHubScreen';
import { PulseStudioSheet } from './screens/PulseStudioSheet';
import { VoiceStageScreen, type VoiceStageState } from './screens/VoiceStageScreen';
import { AccountsProvider, useAccounts } from './state/AccountsContext';
import type { PushMode, PushUrgencyPolicy } from './storage/types';
import { ThemeProvider, useTheme } from './theme/ThemeContext';

const CURRENT_APK_VERSION =
  typeof appConfig?.expo?.version === 'string' && appConfig.expo.version.trim()
    ? appConfig.expo.version.trim()
    : '1.0.4';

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
    mascot_config: { shape: 'cloud', color: 'pearl', eyes: 'classic', glasses: 'none', accessory: 'none' },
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
  const insets = useSafeAreaInsets();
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
  const [addingAccount, setAddingAccount] = useState(false);
  const [selectedPulseId, setSelectedPulseId] = useState<string | null>(null);
  const [ensuredConvByPulse, setEnsuredConvByPulse] = useState<Record<string, string>>({});
  const [chatDraftSeed, setChatDraftSeed] = useState('');
  const [voiceOpen, setVoiceOpen] = useState(false);
  const [voiceState, setVoiceState] = useState<VoiceStageState>('listening');
  const [voiceCaption, setVoiceCaption] = useState('');
  const [voiceAudioLevel, setVoiceAudioLevel] = useState(0.15);

  const tabOpacity = useSharedValue(1);
  const tabShiftY = useSharedValue(0);

  useEffect(() => {
    tabOpacity.value = 0.72;
    tabShiftY.value = 8;
    tabOpacity.value = withTiming(1, { duration: 220, easing: Easing.inOut(Easing.ease) });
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

  const handleDirectStreamEvent = useCallback(
    (accountKey: string, frame: SseFrame) => {
      void queryClient.invalidateQueries({ queryKey: ['pulse-feed'] });
      void queryClient.invalidateQueries({ queryKey: ['pulse-objectives'] });
      void queryClient.invalidateQueries({ queryKey: ['pulses'] });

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
        const matchedAccount = accountsRef.current.find((item) => item.accountKey === accountKey);
        if (matchedAccount) {
          void pushService.presentDirectStreamEvent(matchedAccount, frame).catch(() => undefined);
        }
      }
    },
    [pushService, queryClient],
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
            void queryClient.invalidateQueries({ queryKey: ['pulse-feed'] });
            void queryClient.invalidateQueries({ queryKey: ['pulse-objectives'] });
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
          userText: typeof response.userText === 'string' ? response.userText : null,
        })
        .then((res) => {
          if (res.status === 'decided') {
            void queryClient.invalidateQueries({ queryKey: ['pulse-feed'] });
          } else if (res.status === 'replied') {
            void queryClient.invalidateQueries({ queryKey: ['pulse-conversation'] });
          }
        })
        .catch(() => undefined);
    });

    return () => {
      receivedSub?.remove?.();
      responseSub?.remove?.();
    };
  }, [activeAccountKey, pushService, queryClient]);

  // Initialize push notification channels, presence heartbeat, and real-time direct SSE stream
  useEffect(() => {
    if (!activeAccount || !activeClient) {
      pushService.stopAllDirectStreams();
      return undefined;
    }

    void pushService
      .ensurePushReady(activeAccount, activeClient, {
        promptIfUndetermined: activeAccount.pushMode !== 'disabled',
      })
      .catch(() => undefined);
    void activeClient
      .sendPresenceHeartbeat({
        surface: 'mobile',
        client_id: activeAccount.deviceId ?? activeAccount.accountKey,
        window_focused: true,
      })
      .catch(() => undefined);

    if (activeAccount.pushMode !== 'disabled') {
      pushService.startDirectStream(activeAccount, activeClient, {
        onEvent: handleDirectStreamEvent,
      });
    } else {
      pushService.stopDirectStream(activeAccount.accountKey);
    }

    return () => {
      pushService.stopDirectStream(activeAccount.accountKey);
    };
  }, [activeAccount, activeClient, handleDirectStreamEvent, pushService]);

  const pulsesQuery = useQuery({
    queryKey: ['pulses', activeAccountKey],
    enabled: Boolean(activeClient && activeAccountKey),
    queryFn: () => activeClient!.listPulses(),
  });

  const fallbackPulse = useMemo(
    () => createFallbackPulse(t('studio.defaultFallbackRole')),
    [t],
  );
  const pulses = pulsesQuery.data && pulsesQuery.data.length > 0 ? pulsesQuery.data : [fallbackPulse];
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
    queryFn: () => activeClient!.listFeed({ limit: 30 }),
  });

  const compatQuery = useQuery({
    queryKey: ['mobile-compat', activeAccountKey],
    enabled: Boolean(activeClient && activeAccountKey),
    queryFn: () => activeClient!.getCompatibility(),
    staleTime: 60_000,
    refetchOnReconnect: true,
  });

  // Re-check APK update compatibility and active conversation whenever app returns to foreground.
  useEffect(() => {
    if (!activeAccountKey || typeof AppState?.addEventListener !== 'function') return undefined;
    const sub = AppState.addEventListener('change', (nextState) => {
      if (nextState === 'active') {
        void queryClient.invalidateQueries({ queryKey: ['mobile-compat', activeAccountKey] });
        void queryClient.invalidateQueries({ queryKey: ['pulse-conversation', activeAccountKey] });
      }
    });
    return () => {
      sub?.remove?.();
    };
  }, [activeAccountKey, queryClient]);

  const activeConversationId =
    activePulse.primary_conversation_id ?? ensuredConvByPulse[activePulse.pulse_id] ?? null;

  const conversationQuery = useQuery({
    queryKey: ['pulse-conversation', activeAccountKey, activeConversationId],
    enabled: Boolean(activeClient && activeAccountKey && activeConversationId),
    queryFn: () => activeClient!.getConversation(activeConversationId!),
  });

  const objectivesQuery = useQuery({
    queryKey: ['pulse-objectives', activeAccountKey, activePulse.pulse_id],
    enabled: Boolean(activeClient && activeAccountKey && activeSheet === 'objectives'),
    queryFn: () => activeClient!.listObjectives({ pulse_id: activePulse.pulse_id }),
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
    if ((!voiceOpen && activeSheet === 'none') || typeof BackHandler?.addEventListener !== 'function') {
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
      return false;
    });
    return () => {
      sub?.remove?.();
    };
  }, [activeSheet, voiceOpen]);

  if (!activeAccount || addingAccount || Boolean(deepLinkUrl)) {
    return (
      <>
        <StatusBar barStyle={resolvedScheme === 'dark' ? 'light-content' : 'dark-content'} />
        <OnboardingConnectScreen
          initialQrPayload={deepLinkUrl}
          onCancel={activeAccount ? () => {
            setAddingAccount(false);
            onClearDeepLink();
          } : undefined}
          onConnected={() => {
            setAddingAccount(false);
            onClearDeepLink();
            setActiveTab('chat');
          }}
        />
      </>
    );
  }

  const initiatives = feedQuery.data?.items ?? [];
  const pendingCount = initiatives.filter(
    (item) => item.state === 'awaiting_approval' || item.state === 'ready',
  ).length;

  return (
    <View style={[styles.shell, { backgroundColor: tokens.colors.background }]}>
      <StatusBar barStyle={resolvedScheme === 'dark' ? 'light-content' : 'dark-content'} />

      {compatQuery.data ? (
        <View
          style={[
            styles.globalUpdateWrap,
            { paddingTop: Math.max(insets.top + 6, 12) },
          ]}
        >
          <UpdateBannerCard
            testID="global-update-banner"
            currentVersion={CURRENT_APK_VERSION}
            compatibility={compatQuery.data}
          />
        </View>
      ) : null}

      <Animated.View style={[styles.body, animatedBodyStyle]}>
        {activeTab === 'feed' ? (
          <PulseFeedScreen
            activePulse={activePulse}
            initiatives={initiatives}
            client={activeClient}
            userName={activeAccount.displayName}
            currentVersion={CURRENT_APK_VERSION}
            compatibility={null}
            onDecisionCompleted={() => {
              void feedQuery.refetch();
            }}
            onDiscussInitiative={handleDiscussInitiative}
            onStarterPrompt={handleStarterPrompt}
          />
        ) : null}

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
            onMessageSent={(_text, conversationId) => {
              setChatDraftSeed('');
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
            onOpenVoice={() => void handleOpenVoice()}
            onOpenHub={() => setActiveTab('hub')}
            onSelectPulse={(pulseId) => setSelectedPulseId(pulseId)}
          />
        ) : null}

        {activeTab === 'hub' ? (
          <PulseHubScreen
            pulses={pulses}
            activePulseId={activePulse.pulse_id}
            client={activeClient}
            responseLanguage={activeAccount.preferredLanguage}
            onSelectPulse={(pulseId) => setSelectedPulseId(pulseId)}
            onPulseCreated={() => {
              void pulsesQuery.refetch();
            }}
            onResponseLanguageChange={(lang) => {
              updateAccount(activeAccount.accountKey, { preferredLanguage: lang });
            }}
            onOpenStudio={() => setActiveSheet('studio')}
            onOpenObjectives={() => setActiveSheet('objectives')}
            onOpenDiscord={() => setActiveSheet('discord')}
            onOpenAccounts={() => setActiveSheet('accounts')}
          />
        ) : null}
      </Animated.View>

      <FloatingBottomDock
        activeTab={activeTab}
        onSelectTab={setActiveTab}
        pendingCount={pendingCount}
        voiceActive={voiceOpen}
      />

      {/* In-tree Full-Screen Overlays (avoids React Native 0.76 Fabric + Skia Android Modal window deadlocks) */}
      {voiceOpen ? (
        <View
          testID="overlay-voice-stage"
          style={[styles.sheetOverlay, { backgroundColor: tokens.colors.background }]}
        >
          <VoiceStageScreen
            activePulse={activePulse}
            voiceState={voiceState}
            audioLevel={voiceAudioLevel}
            captionText={voiceCaption}
            liveVoiceSocket={voiceSocketRef.current}
            onClose={handleCloseVoice}
          />
        </View>
      ) : null}

      {activeSheet === 'studio' ? (
        <View
          testID="overlay-pulse-studio"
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
  globalUpdateWrap: {
    paddingHorizontal: 14,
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
