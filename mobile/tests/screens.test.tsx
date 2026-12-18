import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

interface TestInstanceNode {
  readonly type: unknown;
  readonly props: Record<string, any>;
  readonly children: readonly (TestInstanceNode | string)[];
  find(predicate: (node: TestInstanceNode) => boolean): TestInstanceNode;
  findAll(predicate: (node: TestInstanceNode) => boolean): TestInstanceNode[];
}

interface TestRendererInstance {
  readonly root: TestInstanceNode;
  update(element: React.ReactElement): void;
  unmount(): void;
}

interface TestRendererModule {
  create(element: React.ReactElement): TestRendererInstance;
  act(callback: () => void | Promise<void>): Promise<void> | void;
}

// eslint-disable-next-line @typescript-eslint/no-require-imports
const TestRenderer = require('react-test-renderer') as TestRendererModule;
const { act } = TestRenderer;
import { Linking } from 'react-native';
import * as FileSystem from 'expo-file-system';
import * as IntentLauncher from 'expo-intent-launcher';
import { PulseShell } from '../src/App';
import { OrinMobileClient } from '../src/api/OrinMobileClient';
import type {
  ConversationMessage,
  ConversationTurn,
  DiscordIntegrationState,
  DiscordPulseRoute,
  MobileCompatibilityResponse,
  PulseInitiative,
  PulseInstance,
  PulseObjective,
} from '../src/api/types';
import { UpdateBannerCard } from '../src/components/UpdateBannerCard';
import { I18nProvider } from '../src/i18n';
import {
  __emitNotificationReceived,
  __emitNotificationResponse,
  __resetMockNotifications,
  addNotificationReceivedListener,
  addNotificationResponseReceivedListener,
  receivedListeners,
  responseListeners,
} from './__mocks__/expo-notifications';
import { AccountSwitcherSheet } from '../src/screens/AccountSwitcherSheet';
import { DiscordMobileSheet } from '../src/screens/DiscordMobileSheet';
import { ObjectivesSheet } from '../src/screens/ObjectivesSheet';
import { OnboardingConnectScreen } from '../src/screens/OnboardingConnectScreen';
import { PulseChatScreen } from '../src/screens/PulseChatScreen';
import { PulseFeedScreen } from '../src/screens/PulseFeedScreen';
import { PulseHubScreen } from '../src/screens/PulseHubScreen';
import { PulseStudioSheet } from '../src/screens/PulseStudioSheet';
import { VoiceStageScreen } from '../src/screens/VoiceStageScreen';
import { AccountsProvider } from '../src/state/AccountsContext';
import { ProfileScopedStorage } from '../src/storage/ProfileScopedStorage';
import { SecureAccountVault } from '../src/storage/SecureAccountVault';
import type { StoredAccount } from '../src/storage/types';
import { ThemeProvider } from '../src/theme/ThemeContext';

function makePulse(overrides: Partial<PulseInstance> = {}): PulseInstance {
  return {
    pulse_id: 'pulse-1',
    user_id: 'user-1',
    slug: 'nova',
    is_primary: true,
    display_name: 'Nova',
    user_nickname: 'Carlos',
    response_language: 'en',
    template_id: 'companion',
    role_summary: 'Warm companion',
    status: 'active',
    autonomy_level: 2,
    mascot_family: 'orb',
    mascot_preset: 'aura',
    mascot_config: { shape: 'cloud', color: 'pearl', eyes: 'classic', glasses: 'none', accessory: 'none' },
    traits: {},
    bond_stage: 'close',
    affinity_score: 0.85,
    current_mood: 'calm',
    style_notes: [],
    interaction_count: 14,
    scoped_project_ids: [],
    primary_conversation_id: 'conv-1',
    pending_initiatives_count: 1,
    active_objectives_count: 1,
    suggested_objectives_count: 1,
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-04T10:00:00Z',
    ...overrides,
  };
}

function makeAccount(overrides: Partial<StoredAccount> = {}): StoredAccount {
  return {
    accountKey: 'srv-hash-1::user-1',
    serverId: 'srv-hash-1',
    serverUrl: 'https://orin.example.com',
    serverIdHash: 'srv-hash-1',
    userId: 'user-1',
    username: 'carlos',
    displayName: 'Carlos',
    role: 'admin',
    authKind: 'device',
    deviceId: 'dev-1',
    uiLocale: 'en',
    preferredLanguage: 'en',
    pushMode: 'relay',
    pushUrgencyPolicy: 'all',
    online: true,
    pendingCount: 2,
    addedAt: '2026-12-04T00:00:00Z',
    ...overrides,
  };
}

function textContent(node: TestInstanceNode): string {
  const parts: string[] = [];
  const walk = (child: TestInstanceNode | string) => {
    if (typeof child === 'string') {
      parts.push(child);
      return;
    }
    for (const c of child.children) {
      walk(c);
    }
  };
  walk(node);
  return parts.join('');
}

function findByTestID(root: TestInstanceNode, testID: string): TestInstanceNode {
  return root.find((el) => el.props?.testID === testID);
}

function queryByTestID(root: TestInstanceNode, testID: string): TestInstanceNode | null {
  const found = root.findAll((el) => el.props?.testID === testID);
  return found.length > 0 ? found[0] : null;
}

function renderWithProviders(
  ui: React.ReactElement,
  options: {
    queryClient?: QueryClient;
    storage?: ProfileScopedStorage;
    vault?: SecureAccountVault;
    locale?: string;
  } = {},
) {
  const queryClient = options.queryClient ?? new QueryClient();
  const storage = options.storage ?? new ProfileScopedStorage();
  const vault = options.vault ?? new SecureAccountVault();
  let renderer!: TestRendererInstance;
  act(() => {
    renderer = TestRenderer.create(
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLocale={options.locale ?? 'en'}>
          <ThemeProvider initialMode="dark">
            <AccountsProvider
              queryClient={queryClient}
              storage={storage}
              vault={vault}
              enablePresenceHeartbeat={false}
            >
              {ui}
            </AccountsProvider>
          </ThemeProvider>
        </I18nProvider>
      </QueryClientProvider>,
    );
  });
  return { renderer, queryClient, storage, vault };
}

describe('WS6.4 Mobile Screens', () => {
  describe('OnboardingConnectScreen', () => {
    it('supports QR pairing, Magic Invite native flow, and manual URL/Login + Advanced API Key', async () => {
      const mockClient = {
        checkHealth: jest.fn(async () => ({ status: 'ok', version: '1.0.0' })),
        getCompatibility: jest.fn(async () => ({
          min_apk_version: '1.0.0',
          latest_apk_version: '1.0.0',
          apk_download_url: null,
          sha256: null,
          supported_push_modes: ['relay', 'direct_sse'] as const,
          server_version: '1.0.0',
          server_id_hash: 'hash-server-abc',
        })),
        pairWithCode: jest.fn(async () => ({
          device: {
            device_id: 'dev-qr-1',
            user_id: 'u-1',
            device_name: 'Orin Android',
            platform: 'android' as const,
            scopes: ['pulse'],
          },
          access_token: 'acc-1',
          refresh_token: 'ref-1',
          token_type: 'Bearer',
          access_expires_at: '2026-12-05T00:00:00Z',
          refresh_expires_at: '2027-01-05T00:00:00Z',
        })),
        getMe: jest.fn(async (accessToken?: string) => {
          if (accessToken === 'pw-acc') {
            return {
              user: {
                user_id: 'u-pw',
                username: 'maria',
                display_name: 'Maria',
                role: 'member' as const,
                active: true,
                must_change_password: false,
                ui_locale: 'en',
                preferred_language: 'en',
              },
            };
          }
          if (!accessToken) {
            return {
              user: {
                user_id: 'u-pat-real',
                username: 'pat_owner',
                display_name: 'Pat Owner',
                role: 'admin' as const,
                active: true,
                must_change_password: false,
                ui_locale: 'en',
                preferred_language: 'en',
              },
            };
          }
          return {
            user: {
              user_id: 'u-1',
              username: 'carlos',
              display_name: 'Carlos',
              role: 'admin' as const,
              active: true,
              must_change_password: false,
              ui_locale: 'en',
              preferred_language: 'en',
            },
          };
        }),
        inspectInvite: jest.fn(async () => ({
          suggested_display_name: 'Ana',
          role: 'member' as const,
          default_ui_locale: 'en',
          default_preferred_language: 'en',
          use_shared_ai_pool: true,
          expires_at: '2026-12-31T00:00:00Z',
        })),
        acceptInviteNative: jest.fn(async () => ({
          device: {
            device_id: 'dev-inv-1',
            user_id: 'u-ana',
            device_name: 'Orin Android',
            platform: 'android' as const,
            scopes: ['pulse'],
          },
          access_token: 'inv-acc',
          refresh_token: 'inv-ref',
          token_type: 'Bearer',
          access_expires_at: '2026-12-05T00:00:00Z',
          refresh_expires_at: '2027-01-05T00:00:00Z',
          capabilities: { shared_ai_pool: true },
          user: {
            user_id: 'u-ana',
            username: 'ana',
            display_name: 'Ana',
            role: 'member' as const,
            active: true,
            must_change_password: false,
            ui_locale: 'en',
            preferred_language: 'en',
          },
        })),
        pairWithPassword: jest.fn(async () => ({
          device: {
            device_id: 'dev-pw-1',
            user_id: 'u-pw',
            device_name: 'Orin Android',
            platform: 'android' as const,
            scopes: ['pulse'],
          },
          access_token: 'pw-acc',
          refresh_token: 'pw-ref',
          token_type: 'Bearer',
          access_expires_at: '2026-12-05T00:00:00Z',
          refresh_expires_at: '2027-01-05T00:00:00Z',
        })),
        getPreferences: jest.fn(async () => ({
          ui_locale: 'en',
          preferred_language: 'en',
          experience_mode: 'standard' as const,
        })),
      } as unknown as OrinMobileClient;

      const onConnected = jest.fn();
      const { renderer } = renderWithProviders(
        <OnboardingConnectScreen
          onConnected={onConnected}
          createClient={() => mockClient}
        />,
      );

      // 1. Primary Scan QR button is visible
      expect(findByTestID(renderer.root, 'onboarding-scan-qr-button')).toBeDefined();

      // 2. Paste QR pair URI -> validates health + compat and pairs with code
      await act(async () => {
        findByTestID(renderer.root, 'onboarding-paste-qr-input').props.onChangeText(
          'orin://pair?server=https://orin.example.com&code=ABC123',
        );
      });
      await act(async () => {
        await findByTestID(renderer.root, 'onboarding-paste-qr-submit').props.onPress();
      });

      expect(mockClient.checkHealth).toHaveBeenCalled();
      expect(mockClient.getCompatibility).toHaveBeenCalled();
      expect(mockClient.pairWithCode).toHaveBeenCalledWith(
        expect.objectContaining({ pairing_code: 'ABC123', platform: 'android' }),
      );
      expect(mockClient.getMe).toHaveBeenCalledWith('acc-1');
      expect(onConnected).toHaveBeenCalledWith(
        expect.objectContaining({
          serverIdHash: 'hash-server-abc',
          userId: 'u-1',
          deviceId: 'dev-qr-1',
          username: 'carlos',
          role: 'admin',
        }),
      );

      // 3. Magic Invite QR -> renders 1-screen accept form -> acceptInviteNative
      await act(async () => {
        findByTestID(renderer.root, 'onboarding-paste-qr-input').props.onChangeText(
          'orin://invite?server=https://orin.example.com&token=magic-tok-1',
        );
      });
      await act(async () => {
        await findByTestID(renderer.root, 'onboarding-paste-qr-submit').props.onPress();
      });
      expect(findByTestID(renderer.root, 'onboarding-invite-form')).toBeDefined();
      await act(async () => {
        findByTestID(renderer.root, 'invite-username-input').props.onChangeText('ana');
        findByTestID(renderer.root, 'invite-password-input').props.onChangeText('secret123');
      });
      await act(async () => {
        await findByTestID(renderer.root, 'invite-accept-button').props.onPress();
      });
      expect(mockClient.acceptInviteNative).toHaveBeenCalledWith(
        'magic-tok-1',
        expect.objectContaining({ username: 'ana', password: 'secret123', platform: 'android' }),
      );
      expect(onConnected).toHaveBeenCalledWith(
        expect.objectContaining({
          userId: 'u-ana',
          deviceId: 'dev-inv-1',
          username: 'ana',
        }),
      );

      // 4. Manual password pairing -> nested pair.device.device_id + getMe(pw-acc)
      const { renderer: pwRenderer } = renderWithProviders(
        <OnboardingConnectScreen
          onConnected={onConnected}
          createClient={() => mockClient}
        />,
      );
      await act(async () => {
        findByTestID(pwRenderer.root, 'onboarding-manual-button').props.onPress();
      });
      await act(async () => {
        findByTestID(pwRenderer.root, 'manual-server-url-input').props.onChangeText(
          'orin.example.com',
        );
        findByTestID(pwRenderer.root, 'manual-username-input').props.onChangeText('maria');
        findByTestID(pwRenderer.root, 'manual-password-input').props.onChangeText('secret123');
      });
      await act(async () => {
        await findByTestID(pwRenderer.root, 'manual-connect-submit').props.onPress();
      });
      expect(mockClient.pairWithPassword).toHaveBeenCalled();
      expect(mockClient.getMe).toHaveBeenCalledWith('pw-acc');
      expect(onConnected).toHaveBeenCalledWith(
        expect.objectContaining({
          userId: 'u-pw',
          deviceId: 'dev-pw-1',
          username: 'maria',
          displayName: 'Maria',
        }),
      );

      // 5. Manual connect + collapsible Advanced API Key (PAT) -> binds real user from getMe()
      const { renderer: manualRenderer } = renderWithProviders(
        <OnboardingConnectScreen
          onConnected={onConnected}
          createClient={() => mockClient}
        />,
      );
      await act(async () => {
        findByTestID(manualRenderer.root, 'onboarding-manual-button').props.onPress();
      });
      await act(async () => {
        findByTestID(manualRenderer.root, 'manual-server-url-input').props.onChangeText(
          'orin.example.com',
        );
        findByTestID(manualRenderer.root, 'manual-username-input').props.onChangeText('maria');
        findByTestID(manualRenderer.root, 'onboarding-advanced-toggle').props.onPress();
      });
      await act(async () => {
        findByTestID(manualRenderer.root, 'onboarding-pat-input').props.onChangeText(
          'orin_pat_secret',
        );
      });
      await act(async () => {
        await findByTestID(manualRenderer.root, 'manual-connect-submit').props.onPress();
      });
      expect(mockClient.getPreferences).toHaveBeenCalled();
      expect(onConnected).toHaveBeenCalledWith(
        expect.objectContaining({
          authKind: 'pat',
          userId: 'u-pat-real',
          username: 'pat_owner',
          displayName: 'Pat Owner',
          role: 'admin',
        }),
      );
    });
  });

  describe('PulseChatScreen (Dot reference)', () => {
    it('renders Dot header, timestamp divider, Show more toggle, LinkedContextCard, and sends with code_mode pulse', async () => {
      const fetchCalls: { url: string; body: Record<string, unknown> }[] = [];
      const client = new OrinMobileClient({
        serverUrl: 'https://orin.example.com',
        fetchImpl: async (url, init) => {
          fetchCalls.push({
            url,
            body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {},
          });
          if (url.includes('/events')) {
            return {
              ok: true,
              status: 200,
              statusText: 'OK',
              text: async () => '',
            } as Response;
          }
          return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({ conversation_id: 'conv-1', turn_id: 'turn-9', status: 'queued' }),
          } as Response;
        },
        getTokens: async () => ({
          accessToken: 'tok-1',
          refreshToken: 'ref-1',
          accessExpiresAt: '2027-01-01T00:00:00Z',
          refreshExpiresAt: '2027-02-01T00:00:00Z',
          patToken: null,
          pushToken: null,
        }),
      });

      const longAssistantText = 'A'.repeat(460) + ' END_MARKER';
      const messages: ConversationMessage[] = [
        {
          message_id: 'm1',
          role: 'assistant',
          content: longAssistantText,
          created_at: new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString(),
          metadata: {
            linked_context: {
              id: 'ctx-1',
              title: 'Fix Session Leak',
              branch: 'pulse/fix-leak',
              relative_time: '12m ago',
            },
          },
        },
      ];

      const onOpenVoice = jest.fn();
      const { renderer } = renderWithProviders(
        <PulseChatScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          messages={messages}
          client={client}
          onOpenVoice={onOpenVoice}
        />,
      );

      // Dot header elements
      expect(findByTestID(renderer.root, 'chat-menu-button')).toBeDefined();
      expect(findByTestID(renderer.root, 'pulse-avatar-skia')).toBeDefined();
      expect(textContent(findByTestID(renderer.root, 'chat-pulse-name-pill'))).toBe('Nova');
      expect(findByTestID(renderer.root, 'chat-voice-call-button')).toBeDefined();

      // Timestamp divider + LinkedContextCard
      expect(findByTestID(renderer.root, 'chat-timestamp-divider')).toBeDefined();
      expect(textContent(findByTestID(renderer.root, 'linked-context-card'))).toContain(
        'Fix Session Leak',
      );

      // Long message folded -> expands on Show more
      const bubbleBefore = textContent(findByTestID(renderer.root, 'chat-bubble-pulse'));
      expect(bubbleBefore).not.toContain('END_MARKER');
      await act(async () => {
        findByTestID(renderer.root, 'chat-show-more-button').props.onPress();
      });
      const bubbleAfter = textContent(findByTestID(renderer.root, 'chat-bubble-pulse'));
      expect(bubbleAfter).toContain('END_MARKER');

      // Pill composer placeholder + mic -> send switch
      const input = findByTestID(renderer.root, 'chat-message-input');
      expect(input.props.placeholder).toBe('Message Nova');
      expect(findByTestID(renderer.root, 'chat-mic-button')).toBeDefined();

      await act(async () => {
        input.props.onChangeText('Hey Nova, how is the build?');
      });
      expect(findByTestID(renderer.root, 'chat-send-button')).toBeDefined();

      await act(async () => {
        await findByTestID(renderer.root, 'chat-send-button').props.onPress();
      });

      const messageCall = fetchCalls.find((c) => c.url.includes('/v1/conversations/conv-1/messages'));
      expect(messageCall).toBeDefined();
      expect(messageCall?.body).toEqual({
        message: 'Hey Nova, how is the build?',
        code_mode: 'pulse',
      });
    });

    it('deduplicates optimistic sent messages, streams SSE assistant deltas, and falls back user timestamps to next turn (M3, m3)', async () => {
      const ssePayload = [
        'event: message.delta',
        'data: {"delta":"All checks "}',
        '',
        'event: message.delta',
        'data: {"delta":"are green!"}',
        '',
        'event: turn.completed',
        'data: {"state":"completed"}',
        '',
      ].join('\n');

      const openConversationEvents = jest.fn(async () => ({
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () => ssePayload,
      }) as Response);
      const sendPulseMessage = jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-2',
        status: 'queued',
      }));
      const mockClient = {
        sendPulseMessage,
        openConversationEvents,
      } as unknown as OrinMobileClient;

      const onTurnCompleted = jest.fn();
      const initialMessages: ConversationMessage[] = [
        {
          message_id: 'u-no-ts',
          role: 'user',
          content: 'Status check?',
        },
        {
          message_id: 'a-1',
          role: 'assistant',
          turn_id: 'turn-1',
          content: 'Looking now.',
        },
      ];
      const turns: ConversationTurn[] = [
        {
          turn_id: 'turn-1',
          status: 'completed',
          created_at: '2026-12-04T14:30:00Z',
        },
      ];

      const queryClient = new QueryClient();
      const storage = new ProfileScopedStorage();
      const vault = new SecureAccountVault();
      const wrap = (msgs: readonly ConversationMessage[]) => (
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="en">
            <ThemeProvider initialMode="dark">
              <AccountsProvider
                queryClient={queryClient}
                storage={storage}
                vault={vault}
                enablePresenceHeartbeat={false}
              >
                <PulseChatScreen
                  activePulse={makePulse()}
                  conversationId="conv-1"
                  messages={msgs}
                  turns={turns}
                  client={mockClient}
                  onTurnCompleted={onTurnCompleted}
                  onOpenVoice={jest.fn()}
                />
              </AccountsProvider>
            </ThemeProvider>
          </I18nProvider>
        </QueryClientProvider>
      );

      let renderer!: TestRendererInstance;
      act(() => {
        renderer = TestRenderer.create(wrap(initialMessages));
      });

      // m3: user message without created_at or turn_id falls back to visibleMessages[index + 1]'s turn created_at
      const dividers = renderer.root.findAll((el) => el.props?.testID === 'chat-timestamp-divider');
      expect(dividers.length).toBeGreaterThanOrEqual(1);

      // Send a message and stream assistant reply over SSE
      await act(async () => {
        findByTestID(renderer.root, 'chat-message-input').props.onChangeText('Ship release');
      });
      await act(async () => {
        await findByTestID(renderer.root, 'chat-send-button').props.onPress();
      });

      expect(openConversationEvents).toHaveBeenCalledWith(
        'conv-1',
        expect.objectContaining({ signal: expect.any(Object) }),
      );
      expect(onTurnCompleted).toHaveBeenCalledWith('conv-1');

      // Live SSE reply should appear in pulse bubbles
      const pulseBubbles = renderer.root.findAll((el) => el.props?.testID === 'chat-bubble-pulse');
      expect(pulseBubbles.some((b) => textContent(b).includes('All checks are green!'))).toBe(true);

      // Re-render with server-persisted user message -> must render ONCE (never duplicated!)
      await act(async () => {
        renderer.update(
          wrap([
            ...initialMessages,
            {
              message_id: 'srv-u-2',
              role: 'user',
              content: 'Ship release',
              created_at: '2026-12-04T15:00:00Z',
            },
            {
              message_id: 'srv-a-2',
              role: 'assistant',
              content: 'All checks are green!',
              created_at: '2026-12-04T15:00:05Z',
            },
          ]),
        );
      });

      const listData = findByTestID(renderer.root, 'chat-message-list').props
        .data as readonly ConversationMessage[];
      expect(listData.filter((m) => m.role === 'user' && m.content === 'Ship release')).toHaveLength(
        1,
      );
      expect(
        listData.filter((m) => m.role === 'assistant' && m.content === 'All checks are green!'),
      ).toHaveLength(1);

      const userBubbles = renderer.root.findAll(
        (el) => typeof el.type === 'string' && el.props?.testID === 'chat-bubble-user',
      );
      const shipCount = userBubbles.filter((b) => textContent(b) === 'Ship release').length;
      expect(shipCount).toBe(1);

      const finalPulseBubbles = renderer.root.findAll(
        (el) => typeof el.type === 'string' && el.props?.testID === 'chat-bubble-pulse',
      );
      const greenCount = finalPulseBubbles.filter((b) =>
        textContent(b).includes('All checks are green!'),
      ).length;
      expect(greenCount).toBe(1);
    });

    it('passes activityCursor as SSE after param and ignores historical turn-1 frames while streaming turn-2 (R2-M1)', async () => {
      const ssePayload = [
        'event: assistant.delta',
        'data: {"turn_id":"turn-1","delta":"OLD HISTORICAL REPLY"}',
        '',
        'event: turn.completed',
        'data: {"turn_id":"turn-1","state":"completed"}',
        '',
        'event: assistant.delta',
        'data: {"turn_id":"turn-2","delta":"Fresh live "}',
        '',
        'event: assistant.delta',
        'data: {"data":{"turn_id":"turn-2"},"delta":"turn-2 answer!"}',
        '',
        'event: turn.completed',
        'data: {"turn_id":"turn-2","state":"completed"}',
        '',
      ].join('\n');

      const openConversationEvents = jest.fn(async () => ({
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () => ssePayload,
      }) as Response);
      const sendPulseMessage = jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-2',
        status: 'queued',
      }));
      const mockClient = {
        sendPulseMessage,
        openConversationEvents,
      } as unknown as OrinMobileClient;

      const onTurnCompleted = jest.fn();
      const { renderer } = renderWithProviders(
        <PulseChatScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          activityCursor="cursor-42"
          messages={[]}
          turns={[]}
          client={mockClient}
          onTurnCompleted={onTurnCompleted}
          onOpenVoice={jest.fn()}
        />,
      );

      await act(async () => {
        findByTestID(renderer.root, 'chat-message-input').props.onChangeText('Run diagnostics');
      });
      await act(async () => {
        await findByTestID(renderer.root, 'chat-send-button').props.onPress();
      });

      expect(openConversationEvents).toHaveBeenCalledWith(
        'conv-1',
        expect.objectContaining({
          after: 'cursor-42',
          signal: expect.any(Object),
        }),
      );
      expect(onTurnCompleted).toHaveBeenCalledWith('conv-1');

      const pulseBubbles = renderer.root.findAll(
        (el) => typeof el.type === 'string' && el.props?.testID === 'chat-bubble-pulse',
      );
      const combinedText = pulseBubbles.map((b) => textContent(b)).join(' ');
      expect(combinedText).toContain('Fresh live turn-2 answer!');
      expect(combinedText).not.toContain('OLD HISTORICAL REPLY');
    });

    it('automatically attaches to live SSE stream on mount when backend turn uses state="running" without status (R2-M1)', async () => {
      const ssePayload = [
        'event: assistant.delta',
        'data: {"turn_id":"turn-old","delta":"Ignored old turn"}',
        '',
        'event: assistant.delta',
        'data: {"turn_id":"turn-live","delta":"Streaming resumed reply"}',
        '',
        'event: turn.completed',
        'data: {"turn_id":"turn-live","state":"completed"}',
        '',
      ].join('\n');

      const openConversationEvents = jest.fn(async () => ({
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () => ssePayload,
      }) as Response);
      const mockClient = {
        openConversationEvents,
      } as unknown as OrinMobileClient;

      const turns: ConversationTurn[] = [
        {
          turn_id: 'turn-live',
          state: 'running',
          created_at: '2026-12-04T15:10:00Z',
        },
      ];

      const { renderer } = renderWithProviders(
        <PulseChatScreen
          activePulse={makePulse()}
          conversationId="conv-running"
          activityCursor="cursor-live-7"
          messages={[]}
          turns={turns}
          client={mockClient}
          onOpenVoice={jest.fn()}
        />,
      );

      await act(async () => {
        await new Promise<void>((r) => setTimeout(r, 10));
      });

      expect(openConversationEvents).toHaveBeenCalledWith(
        'conv-running',
        expect.objectContaining({
          after: 'cursor-live-7',
          signal: expect.any(Object),
        }),
      );

      const pulseBubbles = renderer.root.findAll(
        (el) => typeof el.type === 'string' && el.props?.testID === 'chat-bubble-pulse',
      );
      const combinedText = pulseBubbles.map((b) => textContent(b)).join(' ');
      expect(combinedText).toContain('Streaming resumed reply');
      expect(combinedText).not.toContain('Ignored old turn');
    });

    it('sends a seeded draft and clears parent seed without remounting or aborting the active SSE stream (R2-M2)', async () => {
      let capturedSignal: AbortSignal | undefined;
      let resolveStream!: (value: Response) => void;
      const streamPromise = new Promise<Response>((resolve) => {
        resolveStream = resolve;
      });

      const openConversationEvents = jest.fn(
        async (_convId: string, opts?: { after?: number | string; signal?: AbortSignal }) => {
          capturedSignal = opts?.signal;
          return streamPromise;
        },
      );
      const sendPulseMessage = jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-seed-1',
        status: 'queued',
      }));
      const mockClient = {
        sendPulseMessage,
        openConversationEvents,
      } as unknown as OrinMobileClient;

      const pulse = makePulse();

      function SeededChatHost(): React.ReactElement {
        const [seed, setSeed] = React.useState('Let\'s discuss "Deploy checklist".');
        return (
          <PulseChatScreen
            key={pulse.pulse_id}
            activePulse={pulse}
            conversationId="conv-1"
            activityCursor="cursor-seed"
            messages={[]}
            turns={[]}
            client={mockClient}
            initialDraft={seed}
            onMessageSent={() => {
              setSeed('');
            }}
            onOpenVoice={jest.fn()}
          />
        );
      }

      const { renderer } = renderWithProviders(<SeededChatHost />);

      expect(findByTestID(renderer.root, 'chat-message-input').props.value).toBe(
        'Let\'s discuss "Deploy checklist".',
      );

      await act(async () => {
        await findByTestID(renderer.root, 'chat-send-button').props.onPress();
      });

      // Clearing parent seed must NOT have aborted the newly started SSE stream
      expect(openConversationEvents).toHaveBeenCalledTimes(1);
      expect(capturedSignal).toBeDefined();
      expect(capturedSignal?.aborted).toBe(false);

      // Deliver SSE response after seed was cleared -> renders cleanly
      await act(async () => {
        resolveStream({
          ok: true,
          status: 200,
          statusText: 'OK',
          text: async () =>
            [
              'event: assistant.delta',
              'data: {"turn_id":"turn-seed-1","delta":"Checklist looks great!"}',
              '',
              'event: turn.completed',
              'data: {"turn_id":"turn-seed-1","state":"completed"}',
              '',
            ].join('\n'),
        } as Response);
        await new Promise<void>((r) => setTimeout(r, 10));
      });

      expect(capturedSignal?.aborted).toBe(false);
      const pulseBubbles = renderer.root.findAll(
        (el) => typeof el.type === 'string' && el.props?.testID === 'chat-bubble-pulse',
      );
      expect(pulseBubbles.some((b) => textContent(b).includes('Checklist looks great!'))).toBe(
        true,
      );
    });

    it('prunes two identical back-to-back optimistic user messages 1-for-1 as server echoes arrive', async () => {
      const sendPulseMessage = jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-dup',
        status: 'queued',
      }));
      const openConversationEvents = jest.fn(async () => ({
        ok: true,
        status: 200,
        statusText: 'OK',
        text: async () => '',
      }) as Response);
      const mockClient = {
        sendPulseMessage,
        openConversationEvents,
      } as unknown as OrinMobileClient;

      const queryClient = new QueryClient();
      const storage = new ProfileScopedStorage();
      const vault = new SecureAccountVault();
      const wrap = (msgs: readonly ConversationMessage[]) => (
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="en">
            <ThemeProvider initialMode="dark">
              <AccountsProvider
                queryClient={queryClient}
                storage={storage}
                vault={vault}
                enablePresenceHeartbeat={false}
              >
                <PulseChatScreen
                  activePulse={makePulse()}
                  conversationId="conv-1"
                  messages={msgs}
                  turns={[]}
                  client={mockClient}
                  onOpenVoice={jest.fn()}
                />
              </AccountsProvider>
            </ThemeProvider>
          </I18nProvider>
        </QueryClientProvider>
      );

      let renderer!: TestRendererInstance;
      act(() => {
        renderer = TestRenderer.create(wrap([]));
      });

      // Send "ping" twice before server echoes either message
      await act(async () => {
        findByTestID(renderer.root, 'chat-message-input').props.onChangeText('ping');
      });
      await act(async () => {
        await findByTestID(renderer.root, 'chat-send-button').props.onPress();
      });

      await act(async () => {
        findByTestID(renderer.root, 'chat-message-input').props.onChangeText('ping');
      });
      await act(async () => {
        await findByTestID(renderer.root, 'chat-send-button').props.onPress();
      });

      let listData = findByTestID(renderer.root, 'chat-message-list').props
        .data as readonly ConversationMessage[];
      expect(listData.filter((m) => m.role === 'user' && m.content === 'ping')).toHaveLength(2);

      // First server echo arrives -> prunes only the first optimistic entry (2 total remain!)
      await act(async () => {
        renderer.update(
          wrap([{ message_id: 'srv-ping-1', role: 'user', content: 'ping' }]),
        );
      });
      listData = findByTestID(renderer.root, 'chat-message-list').props
        .data as readonly ConversationMessage[];
      expect(listData.filter((m) => m.role === 'user' && m.content === 'ping')).toHaveLength(2);

      // Second server echo arrives -> prunes the second optimistic entry (2 total remain!)
      await act(async () => {
        renderer.update(
          wrap([
            { message_id: 'srv-ping-1', role: 'user', content: 'ping' },
            { message_id: 'srv-ping-2', role: 'user', content: 'ping' },
          ]),
        );
      });
      listData = findByTestID(renderer.root, 'chat-message-list').props
        .data as readonly ConversationMessage[];
      expect(listData.filter((m) => m.role === 'user' && m.content === 'ping')).toHaveLength(2);
    });
  });

  describe('PulseFeedScreen', () => {
    it('renders initiatives, taint warning, Approve calling decideInitiative with resolved_via android, and warm empty state', async () => {
      const decideSpy = jest.fn(async () => ({
        initiative: {} as PulseInitiative,
      }));
      const mockClient = {
        decideInitiative: decideSpy,
      } as unknown as OrinMobileClient;

      const initiatives: PulseInitiative[] = [
        {
          initiative_id: 'init-1',
          pulse_id: 'pulse-1',
          pulse_name: 'Nova',
          kind: 'proposal',
          title: 'Clean up stale cache entries',
          summary_markdown: 'Found 42 unused entries safe to prune.',
          urgency: 'immediate',
          state: 'awaiting_approval',
          tainted: true,
          created_at: '2026-12-04T12:00:00Z',
          updated_at: '2026-12-04T12:00:00Z',
        },
      ];

      const { renderer } = renderWithProviders(
        <PulseFeedScreen
          activePulse={makePulse()}
          initiatives={initiatives}
          client={mockClient}
          userName="Carlos"
          onDiscussInitiative={jest.fn()}
          onStarterPrompt={jest.fn()}
        />,
      );

      expect(findByTestID(renderer.root, 'feed-taint-warning-init-1')).toBeDefined();

      await act(async () => {
        await findByTestID(renderer.root, 'feed-approve-init-1').props.onPress();
      });

      expect(decideSpy).toHaveBeenCalledWith('init-1', {
        decision: 'approve',
        resolved_via: 'android',
      });

      // Empty state renders warm starter prompts
      expect(findByTestID(renderer.root, 'feed-empty-state')).toBeDefined();
      expect(findByTestID(renderer.root, 'feed-starter-prompt-0')).toBeDefined();
    });

    it('renders Muse editorial Feed with FeedInstructionsCard, zero native Modal, and zero Skia Canvas per item', () => {
      const initiatives: PulseInitiative[] = [
        {
          initiative_id: 'init-editorial',
          pulse_id: 'pulse-1',
          pulse_name: 'Nova',
          kind: 'feed_item',
          title: 'Daily project pulse',
          summary_markdown: 'Concise direct update without clickbait.',
          urgency: 'normal',
          state: 'ready',
          tainted: false,
          created_at: '2026-12-04T12:00:00Z',
          updated_at: '2026-12-04T12:00:00Z',
        },
      ];

      const { renderer } = renderWithProviders(
        <PulseFeedScreen
          activePulse={makePulse()}
          initiatives={initiatives}
          client={null}
          onDiscussInitiative={jest.fn()}
          onStarterPrompt={jest.fn()}
        />,
      );

      expect(findByTestID(renderer.root, 'feed-instructions-card')).toBeDefined();
      expect(findByTestID(renderer.root, 'feed-card-init-editorial')).toBeDefined();
      expect(renderer.root.findAll((el) => el.type === 'Modal')).toHaveLength(0);
      expect(renderer.root.findAll((el) => el.type === 'Canvas')).toHaveLength(0);
      renderer.unmount();
    });
  });

  describe('VoiceStageScreen', () => {
    it('renders PulseAvatarSkia, status badge, invokes barge-in on mic tap while speaking, and closes cleanly', () => {
      const sendBargeIn = jest.fn();
      const disconnect = jest.fn();
      const onClose = jest.fn();

      const { renderer } = renderWithProviders(
        <VoiceStageScreen
          activePulse={makePulse()}
          voiceState="speaking"
          audioLevel={0.7}
          captionText="I found two ways to speed up the sync."
          liveVoiceSocket={{ sendBargeIn, disconnect }}
          onClose={onClose}
        />,
      );

      expect(findByTestID(renderer.root, 'pulse-avatar-skia')).toBeDefined();
      expect(textContent(findByTestID(renderer.root, 'voice-status-badge'))).toContain(
        'Nova is speaking',
      );
      expect(textContent(findByTestID(renderer.root, 'voice-stage-captions'))).toContain(
        'I found two ways to speed up the sync.',
      );

      act(() => {
        findByTestID(renderer.root, 'voice-mic-toggle').props.onPress();
      });
      expect(sendBargeIn).toHaveBeenCalledTimes(1);

      act(() => {
        findByTestID(renderer.root, 'voice-close-button').props.onPress();
      });
      expect(disconnect).toHaveBeenCalledTimes(1);
      expect(onClose).toHaveBeenCalledTimes(1);
    });
  });

  describe('Hub & Sheets (PulseHub, PulseStudio, Objectives, DiscordMobile, AccountSwitcher)', () => {
    it('renders PulseHubScreen and opens studio/objectives/discord/accounts', () => {
      const onOpenStudio = jest.fn();
      const onOpenObjectives = jest.fn();
      const onOpenDiscord = jest.fn();
      const onOpenAccounts = jest.fn();

      const { renderer } = renderWithProviders(
        <PulseHubScreen
          pulses={[makePulse()]}
          activePulseId="pulse-1"
          client={null}
          onSelectPulse={jest.fn()}
          onOpenStudio={onOpenStudio}
          onOpenObjectives={onOpenObjectives}
          onOpenDiscord={onOpenDiscord}
          onOpenAccounts={onOpenAccounts}
        />,
      );

      act(() => {
        findByTestID(renderer.root, 'hub-open-studio').props.onPress();
        findByTestID(renderer.root, 'hub-open-objectives').props.onPress();
        findByTestID(renderer.root, 'hub-open-discord').props.onPress();
        findByTestID(renderer.root, 'hub-open-accounts').props.onPress();
      });

      expect(onOpenStudio).toHaveBeenCalledTimes(1);
      expect(onOpenObjectives).toHaveBeenCalledTimes(1);
      expect(onOpenDiscord).toHaveBeenCalledTimes(1);
      expect(onOpenAccounts).toHaveBeenCalledTimes(1);
    });

    it('PulseStudioSheet selects Dots shape, glasses, accessory, autonomy level and calls updatePulse', async () => {
      const updatePulse = jest.fn(async (_id: string, input: Record<string, unknown>) =>
        makePulse(input as Partial<PulseInstance>),
      );
      const mockClient = { updatePulse } as unknown as OrinMobileClient;
      const onClose = jest.fn();

      const { renderer } = renderWithProviders(
        <PulseStudioSheet pulse={makePulse()} client={mockClient} onClose={onClose} />,
      );

      await act(async () => {
        findByTestID(renderer.root, 'studio-shape-frog').props.onPress();
        findByTestID(renderer.root, 'studio-tab-glasses').props.onPress();
      });
      await act(async () => {
        findByTestID(renderer.root, 'studio-glasses-monocle').props.onPress();
        findByTestID(renderer.root, 'studio-tab-accessories').props.onPress();
      });
      await act(async () => {
        findByTestID(renderer.root, 'studio-accessory-beret').props.onPress();
        findByTestID(renderer.root, 'studio-autonomy-3').props.onPress();
      });
      await act(async () => {
        await findByTestID(renderer.root, 'studio-save-button').props.onPress();
      });

      expect(updatePulse).toHaveBeenCalledWith(
        'pulse-1',
        expect.objectContaining({
          autonomy_level: 3,
          mascot_config: expect.objectContaining({
            shape: 'frog',
            glasses: 'monocle',
            accessory: 'beret',
          }),
        }),
      );
      expect(onClose).toHaveBeenCalledTimes(1);
    });

    it('PulseStudioSheet keeps a desktop plush avatar when only autonomy changes', async () => {
      const updatePulse = jest.fn(async (_id: string, input: Record<string, unknown>) =>
        makePulse(input as Partial<PulseInstance>),
      );
      const mockClient = { updatePulse } as unknown as OrinMobileClient;
      const plushPulse = makePulse({
        mascot_family: 'plush',
        mascot_preset: 'plum',
      } as Partial<PulseInstance>);

      const { renderer } = renderWithProviders(
        <PulseStudioSheet pulse={plushPulse} client={mockClient} onClose={jest.fn()} />,
      );

      await act(async () => {
        findByTestID(renderer.root, 'studio-tab-accessories').props.onPress();
      });
      await act(async () => {
        findByTestID(renderer.root, 'studio-autonomy-3').props.onPress();
      });
      await act(async () => {
        await findByTestID(renderer.root, 'studio-save-button').props.onPress();
      });

      expect(updatePulse).toHaveBeenCalledTimes(1);
      const payload = updatePulse.mock.calls[0][1];
      expect(payload).toEqual(expect.objectContaining({ autonomy_level: 3 }));
      expect(payload).not.toHaveProperty('mascot_family');
      expect(payload).not.toHaveProperty('mascot_preset');
      expect(payload).not.toHaveProperty('mascot_config');
    });

    it('ObjectivesSheet confirms inferred objectives and creates new ones', async () => {
      const updateObjective = jest.fn(async (id: string, input: Record<string, unknown>) => ({
        objective_id: id,
        user_id: 'u1',
        pulse_id: 'pulse-1',
        project_id: null,
        title: 'Ship 1.0',
        description: 'Release mobile APK',
        source_kind: 'inferred',
        status: String(input.status ?? 'active'),
        priority: 'high',
        horizon: 'short_term',
        autonomy_override: null,
        freshness_score: 1,
        target_date: null,
        created_at: null,
        updated_at: null,
      }));
      const createObjective = jest.fn(async (input: { title: string }) => ({
        objective_id: 'obj-new',
        user_id: 'u1',
        pulse_id: 'pulse-1',
        project_id: null,
        title: input.title,
        description: '',
        source_kind: 'declared',
        status: 'active',
        priority: 'normal',
        horizon: 'short_term',
        autonomy_override: null,
        freshness_score: 1,
        target_date: null,
        created_at: null,
        updated_at: null,
      }));
      const mockClient = { updateObjective, createObjective } as unknown as OrinMobileClient;

      const objectives: PulseObjective[] = [
        {
          objective_id: 'obj-inf-1',
          user_id: 'u1',
          pulse_id: 'pulse-1',
          project_id: null,
          title: 'Ship 1.0',
          description: 'Release mobile APK',
          source_kind: 'inferred',
          status: 'suggested',
          priority: 'high',
          horizon: 'short_term',
          autonomy_override: null,
          freshness_score: 0.9,
          target_date: null,
          created_at: null,
          updated_at: null,
        },
      ];

      const { renderer } = renderWithProviders(
        <ObjectivesSheet
          pulseId="pulse-1"
          objectives={objectives}
          client={mockClient}
          onClose={jest.fn()}
        />,
      );

      await act(async () => {
        await findByTestID(renderer.root, 'objective-confirm-obj-inf-1').props.onPress();
      });
      expect(updateObjective).toHaveBeenCalledWith('obj-inf-1', {
        confirm: true,
        status: 'active',
      });

      await act(async () => {
        findByTestID(renderer.root, 'objective-title-input').props.onChangeText('Zero bugs');
      });
      await act(async () => {
        await findByTestID(renderer.root, 'objective-create-button').props.onPress();
      });
      expect(createObjective).toHaveBeenCalledWith(
        expect.objectContaining({ pulse_id: 'pulse-1', title: 'Zero bugs' }),
      );
    });

    it('DiscordMobileSheet toggles bot, tests connection, updates routes, and sends test push', async () => {
      const updateDiscordConfig = jest.fn(async () => ({ enabled: true, configured: true }));
      const testDiscord = jest.fn(async () => ({ ok: true }));
      const upsertDiscordPulseRoute = jest.fn(async () => ({}) as DiscordPulseRoute);
      const testPush = jest.fn(async () => ({
        result: {
          device_id: 'dev-1',
          mode: 'relay' as const,
          status: 'sent',
          event_id: 'ev-1',
          http_status: 200,
          error: null,
        },
      }));
      const mockClient = {
        updateDiscordConfig,
        testDiscord,
        upsertDiscordPulseRoute,
        testPush,
      } as unknown as OrinMobileClient;

      const discordState: DiscordIntegrationState = { enabled: false, configured: true };
      const routes: DiscordPulseRoute[] = [
        {
          pulse_id: 'pulse-1',
          delivery_mode: 'dm',
          guild_id: null,
          channel_id: null,
          thread_id: null,
          voice_reply_enabled: false,
          enabled: false,
        },
      ];

      const onPushConfigChanged = jest.fn();
      const { renderer } = renderWithProviders(
        <DiscordMobileSheet
          discordState={discordState}
          routes={routes}
          pushMode="relay"
          pushUrgencyPolicy="all"
          client={mockClient}
          onPushConfigChanged={onPushConfigChanged}
          onClose={jest.fn()}
        />,
      );

      await act(async () => {
        await findByTestID(renderer.root, 'discord-enabled-switch').props.onValueChange(true);
        await findByTestID(renderer.root, 'discord-test-button').props.onPress();
        await findByTestID(renderer.root, 'discord-route-switch-pulse-1').props.onValueChange(true);
        await findByTestID(renderer.root, 'push-mode-direct_sse').props.onPress();
        await findByTestID(renderer.root, 'push-test-button').props.onPress();
      });

      expect(updateDiscordConfig).toHaveBeenCalledWith({ enabled: true });
      expect(testDiscord).toHaveBeenCalledTimes(1);
      expect(upsertDiscordPulseRoute).toHaveBeenCalledWith(
        'pulse-1',
        expect.objectContaining({ enabled: true }),
      );
      expect(onPushConfigChanged).toHaveBeenCalledWith('direct_sse', 'all', null);
      expect(testPush).toHaveBeenCalledWith({ urgency: 'immediate' });
    });

    it('AccountSwitcherSheet switches accounts clearing React Query cache and removes account wiping local storage', async () => {
      const storage = new ProfileScopedStorage();
      const vault = new SecureAccountVault();
      const acc1 = makeAccount({ accountKey: 'srv1::u1', userId: 'u1', displayName: 'Alice' });
      const acc2 = makeAccount({ accountKey: 'srv2::u2', userId: 'u2', displayName: 'Bob' });

      storage.setJson('orin.registry.meta', 'accounts.list.v1', [acc1, acc2]);
      storage.setString('orin.registry.meta', 'accounts.active.v1', acc1.accountKey);
      storage.setString(acc2.accountKey, 'cached_key', 'bob-secret');
      await vault.saveTokens(acc2.accountKey, { accessToken: 'bob-token' });

      const queryClient = new QueryClient();
      const clearSpy = jest.spyOn(queryClient, 'clear');
      const onSwitched = jest.fn();

      const { renderer } = renderWithProviders(
        <AccountSwitcherSheet
          onAddAccount={jest.fn()}
          onSwitched={onSwitched}
          onClose={jest.fn()}
        />,
        { queryClient, storage, vault },
      );

      // Switch to Bob -> clears React Query cache
      await act(async () => {
        findByTestID(renderer.root, `account-switch-${acc2.accountKey}`).props.onPress();
      });
      expect(clearSpy).toHaveBeenCalled();
      expect(onSwitched).toHaveBeenCalledWith(acc2.accountKey);

      // Remove Bob -> wipes Keystore + MMKV namespace
      await act(async () => {
        findByTestID(renderer.root, `account-remove-trigger-${acc2.accountKey}`).props.onPress();
      });
      await act(async () => {
        await findByTestID(renderer.root, 'account-remove-confirm').props.onPress();
      });

      expect(storage.getString(acc2.accountKey, 'cached_key')).toBeNull();
      expect(await vault.getTokens(acc2.accountKey)).toBeNull();
      expect(queryByTestID(renderer.root, `account-row-${acc2.accountKey}`)).toBeNull();
    });

    it('syncs async React Query prop updates in ObjectivesSheet and DiscordMobileSheet (M2)', async () => {
      const queryClient = new QueryClient();
      const storage = new ProfileScopedStorage();
      const vault = new SecureAccountVault();

      const wrapObjectives = (items: readonly PulseObjective[]) => (
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="en">
            <ThemeProvider initialMode="dark">
              <AccountsProvider
                queryClient={queryClient}
                storage={storage}
                vault={vault}
                enablePresenceHeartbeat={false}
              >
                <ObjectivesSheet
                  pulseId="pulse-1"
                  objectives={items}
                  client={null}
                  onClose={jest.fn()}
                />
              </AccountsProvider>
            </ThemeProvider>
          </I18nProvider>
        </QueryClientProvider>
      );

      let objRenderer!: TestRendererInstance;
      act(() => {
        objRenderer = TestRenderer.create(wrapObjectives([]));
      });
      expect(queryByTestID(objRenderer.root, 'objective-active-obj-async-1')).toBeNull();

      await act(async () => {
        objRenderer.update(
          wrapObjectives([
            {
              objective_id: 'obj-async-1',
              user_id: 'u1',
              pulse_id: 'pulse-1',
              project_id: null,
              title: 'Async loaded objective',
              description: 'Arrived from React Query',
              source_kind: 'declared',
              status: 'active',
              priority: 'high',
              horizon: 'short_term',
              autonomy_override: null,
              freshness_score: 1,
              target_date: null,
              created_at: null,
              updated_at: null,
            },
          ]),
        );
      });
      expect(findByTestID(objRenderer.root, 'objective-active-obj-async-1')).toBeDefined();

      const wrapDiscord = (
        state: DiscordIntegrationState,
        routes: readonly DiscordPulseRoute[],
        pushMode: 'relay' | 'direct_sse',
        urgency: 'all' | 'urgent_only',
      ) => (
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="en">
            <ThemeProvider initialMode="dark">
              <AccountsProvider
                queryClient={queryClient}
                storage={storage}
                vault={vault}
                enablePresenceHeartbeat={false}
              >
                <DiscordMobileSheet
                  discordState={state}
                  routes={routes}
                  pushMode={pushMode}
                  pushUrgencyPolicy={urgency}
                  client={null}
                  onClose={jest.fn()}
                />
              </AccountsProvider>
            </ThemeProvider>
          </I18nProvider>
        </QueryClientProvider>
      );

      let discordRenderer!: TestRendererInstance;
      act(() => {
        discordRenderer = TestRenderer.create(
          wrapDiscord({ enabled: false, configured: false }, [], 'relay', 'all'),
        );
      });
      expect(findByTestID(discordRenderer.root, 'discord-enabled-switch').props.value).toBe(false);
      expect(queryByTestID(discordRenderer.root, 'discord-route-pulse-async')).toBeNull();

      await act(async () => {
        discordRenderer.update(
          wrapDiscord(
            { enabled: true, configured: true },
            [
              {
                pulse_id: 'pulse-async',
                delivery_mode: 'channel',
                guild_id: 'g1',
                channel_id: 'c1',
                thread_id: null,
                voice_reply_enabled: false,
                enabled: true,
              },
            ],
            'direct_sse',
            'urgent_only',
          ),
        );
      });
      expect(findByTestID(discordRenderer.root, 'discord-enabled-switch').props.value).toBe(true);
      expect(findByTestID(discordRenderer.root, 'discord-route-pulse-async')).toBeDefined();
    });

    it('reverts optimistic state and shows localized errors when mutations reject in sheets & hub (M4, m4)', async () => {
      const failingClient = {
        updateDiscordConfig: jest.fn(async () => {
          throw new Error('network error');
        }),
        upsertDiscordPulseRoute: jest.fn(async () => {
          throw new Error('route failed');
        }),
        updateObjective: jest.fn(async () => {
          throw new Error('obj update failed');
        }),
        createObjective: jest.fn(async () => {
          throw new Error('obj create failed');
        }),
        updatePulse: jest.fn(async () => {
          throw new Error('studio save failed');
        }),
        createPulse: jest.fn(async () => {
          throw new Error('hub create failed');
        }),
        updatePreferences: jest.fn(async () => {
          throw new Error('prefs failed');
        }),
      } as unknown as OrinMobileClient;

      // 1. DiscordMobileSheet reverts toggle & displays localized error
      const { renderer: discordRenderer } = renderWithProviders(
        <DiscordMobileSheet
          discordState={{ enabled: false, configured: true }}
          routes={[
            {
              pulse_id: 'pulse-1',
              delivery_mode: 'dm',
              guild_id: null,
              channel_id: null,
              thread_id: null,
              voice_reply_enabled: false,
              enabled: false,
            },
          ]}
          pushMode="relay"
          pushUrgencyPolicy="all"
          client={failingClient}
          onPushConfigChanged={async () => {
            throw new Error('push failed');
          }}
          onClose={jest.fn()}
        />,
      );
      await act(async () => {
        await findByTestID(discordRenderer.root, 'discord-enabled-switch').props.onValueChange(true);
      });
      expect(findByTestID(discordRenderer.root, 'discord-enabled-switch').props.value).toBe(false);
      expect(textContent(findByTestID(discordRenderer.root, 'discord-mutation-error'))).toContain(
        'Could not update Discord settings',
      );

      // 2. ObjectivesSheet reverts confirmation & displays localized error
      const { renderer: objRenderer } = renderWithProviders(
        <ObjectivesSheet
          pulseId="pulse-1"
          objectives={[
            {
              objective_id: 'obj-fail-1',
              user_id: 'u1',
              pulse_id: 'pulse-1',
              project_id: null,
              title: 'Suggested goal',
              description: '',
              source_kind: 'inferred',
              status: 'suggested',
              priority: 'normal',
              horizon: 'short_term',
              autonomy_override: null,
              freshness_score: 0.8,
              target_date: null,
              created_at: null,
              updated_at: null,
            },
          ]}
          client={failingClient}
          onClose={jest.fn()}
        />,
      );
      await act(async () => {
        await findByTestID(objRenderer.root, 'objective-confirm-obj-fail-1').props.onPress();
      });
      expect(findByTestID(objRenderer.root, 'objective-confirm-obj-fail-1')).toBeDefined();
      expect(textContent(findByTestID(objRenderer.root, 'objectives-mutation-error'))).toContain(
        'Could not update objective',
      );

      // 3. PulseStudioSheet keeps sheet open & displays localized error on failed save
      const onCloseStudio = jest.fn();
      const { renderer: studioRenderer } = renderWithProviders(
        <PulseStudioSheet
          pulse={makePulse()}
          client={failingClient}
          onClose={onCloseStudio}
        />,
      );
      await act(async () => {
        await findByTestID(studioRenderer.root, 'studio-save-button').props.onPress();
      });
      expect(onCloseStudio).not.toHaveBeenCalled();
      expect(textContent(findByTestID(studioRenderer.root, 'studio-save-error'))).toContain(
        'Could not save Pulse changes',
      );

      // 4. PulseHubScreen passes localized PT-BR roleSummary (m4) & shows PT-BR error on rejection (M4)
      const { renderer: hubRenderer } = renderWithProviders(
        <PulseHubScreen
          pulses={[makePulse()]}
          activePulseId="pulse-1"
          client={failingClient}
          onSelectPulse={jest.fn()}
          onOpenStudio={jest.fn()}
          onOpenObjectives={jest.fn()}
          onOpenDiscord={jest.fn()}
          onOpenAccounts={jest.fn()}
        />,
        { locale: 'pt-BR' },
      );
      await act(async () => {
        findByTestID(hubRenderer.root, 'hub-new-pulse-button').props.onPress();
      });
      await act(async () => {
        await findByTestID(hubRenderer.root, 'hub-template-companion').props.onPress();
      });
      expect(failingClient.createPulse).toHaveBeenCalledWith(
        expect.objectContaining({
          role_summary: 'Companheiro acolhedor para o dia a dia',
        }),
      );
      expect(textContent(findByTestID(hubRenderer.root, 'hub-mutation-error'))).toContain(
        'Não foi possível criar o Pulse',
      );
    });

    it('UpdateBannerCard fails closed on SHA-256 mismatch without calling Linking.openURL (M5)', async () => {
      (Linking.openURL as jest.Mock).mockClear();
      const compat: MobileCompatibilityResponse = {
        min_apk_version: '1.0.0',
        latest_apk_version: '1.2.0',
        apk_download_url: 'https://releases.orin.dev/orin-1.2.0.apk',
        sha256: 'a'.repeat(64),
        supported_push_modes: ['relay'],
        server_version: '1.2.0',
        server_id_hash: 'srv-hash',
      };

      const { renderer } = renderWithProviders(
        <UpdateBannerCard
          currentVersion="1.0.0"
          compatibility={compat}
          downloadDeps={{
            cacheDirectory: 'file:///cache/',
            downloadAsync: async (_url, fileUri) => ({ uri: fileUri, status: 200 }),
            computeFileSha256: async () => 'f'.repeat(64),
            deleteAsync: async () => undefined,
          }}
        />,
      );

      await act(async () => {
        await findByTestID(renderer.root, 'update-banner-action').props.onPress();
      });

      expect(Linking.openURL).not.toHaveBeenCalled();
      expect(textContent(findByTestID(renderer.root, 'update-banner-error'))).toContain('SHA-256');
    });

    it('UpdateBannerCard converts verified APK file:// URI via FileSystem.getContentUriAsync to content:// and launches native PackageInstaller with FLAG_GRANT_READ_URI_PERMISSION (R2-M3)', async () => {
      (Linking.openURL as jest.Mock).mockClear();
      (FileSystem.getContentUriAsync as jest.Mock).mockClear();
      (IntentLauncher.startActivityAsync as jest.Mock).mockClear();

      const validSha = 'c'.repeat(64);
      const compat: MobileCompatibilityResponse = {
        min_apk_version: '1.0.0',
        latest_apk_version: '1.2.0',
        apk_download_url: 'https://releases.orin.dev/orin-1.2.0.apk',
        sha256: validSha,
        supported_push_modes: ['relay'],
        server_version: '1.2.0',
        server_id_hash: 'srv-hash',
      };

      const { renderer } = renderWithProviders(
        <UpdateBannerCard
          currentVersion="1.0.0"
          compatibility={compat}
          downloadDeps={{
            cacheDirectory: 'file:///cache/',
            downloadAsync: async (_url, fileUri) => ({ uri: fileUri, status: 200 }),
            computeFileSha256: async () => validSha,
            deleteAsync: async () => undefined,
          }}
        />,
      );

      await act(async () => {
        await findByTestID(renderer.root, 'update-banner-action').props.onPress();
      });

      expect(FileSystem.getContentUriAsync).toHaveBeenCalledWith(
        'file:///cache/orin-pulse-1.2.0.apk',
      );
      expect(Linking.openURL).not.toHaveBeenCalled();
      expect(IntentLauncher.startActivityAsync).toHaveBeenCalledTimes(1);
      const [intentAction, intentParams] = (IntentLauncher.startActivityAsync as jest.Mock).mock
        .calls[0] as [string, { data?: string; type?: string; flags?: number }];
      expect(intentAction).toBe('android.intent.action.VIEW');
      expect(intentParams.data?.startsWith('content://')).toBe(true);
      expect(intentParams.data?.startsWith('file://')).toBe(false);
      expect(intentParams.type).toBe('application/vnd.android.package-archive');
      expect(intentParams.flags).toBe(1);
    });

    it('PulseShell registers & cleans up notification listeners and ensures conversation before voice connect (M5)', async () => {
      __resetMockNotifications();
      const storage = new ProfileScopedStorage();
      const vault = new SecureAccountVault();
      const acc = makeAccount({
        accountKey: 'srv-m5::u-m5',
        serverId: 'srv-m5',
        serverIdHash: 'hash-m5-123',
        userId: 'u-m5',
        pushMode: 'relay',
      });
      storage.setJson('orin.registry.meta', 'accounts.list.v1', [acc]);
      storage.setString('orin.registry.meta', 'accounts.active.v1', acc.accountKey);
      await vault.saveTokens(acc.accountKey, {
        accessToken: 'tok-m5',
        refreshToken: 'ref-m5',
        accessExpiresAt: '2027-01-01T00:00:00Z',
        refreshExpiresAt: '2027-02-01T00:00:00Z',
      });

      const originalFetch = globalThis.fetch;
      const fetchedUrls: string[] = [];
      globalThis.fetch = jest.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        fetchedUrls.push(url);
        if (url.endsWith('/v1/pulses')) {
          return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({
              items: [makePulse({ pulse_id: 'pulse-no-conv', primary_conversation_id: null })],
            }),
          } as Response;
        }
        if (url.endsWith('/v1/pulses/pulse-no-conv/conversation/ensure')) {
          return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({ conversation_id: 'conv-ensured-voice', pulse_id: 'pulse-no-conv' }),
          } as Response;
        }
        if (url.includes('/v1/mobile/notifications/ev-wake-1')) {
          return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({
              event_id: 'ev-wake-1',
              delivery_id: 'del-1',
              pulse_id: 'pulse-no-conv',
              pulse_name: 'Nova',
              initiative_id: 'init-w1',
              title: 'Wake check',
              summary: 'Ready',
              urgency: 'immediate',
              tainted: false,
              actions: ['approve'],
              status: 'sent',
              resolved_via: null,
              created_at: '2026-12-04T12:00:00Z',
            }),
          } as Response;
        }
        if (url.includes('/v1/pulses/initiatives/init-w1/decision')) {
          return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({ initiative: { initiative_id: 'init-w1' } }),
          } as Response;
        }
        return {
          ok: true,
          status: 200,
          statusText: 'OK',
          json: async () => ({ items: [] }),
        } as Response;
      }) as typeof fetch;

      try {
        const { renderer } = renderWithProviders(
          <PulseShell deepLinkUrl={null} onClearDeepLink={jest.fn()} />,
          { storage, vault },
        );

        expect(addNotificationReceivedListener).toHaveBeenCalledTimes(1);
        expect(addNotificationResponseReceivedListener).toHaveBeenCalledTimes(1);
        expect(receivedListeners.size).toBe(1);
        expect(responseListeners.size).toBe(1);

        // Emit incoming Zero-Knowledge wake notification -> fetches real notification detail
        await act(async () => {
          __emitNotificationReceived({
            request: {
              content: {
                data: {
                  protocol_version: 1,
                  server_id_hash: 'hash-m5-123',
                  event_id: 'ev-wake-1',
                  urgency: 'immediate',
                  kind: 'wake',
                  sent_at: '2026-12-04T12:00:00Z',
                },
              },
            },
          });
          await new Promise<void>((r) => setTimeout(r, 10));
        });
        expect(fetchedUrls.some((u) => u.includes('/v1/mobile/notifications/ev-wake-1'))).toBe(true);

        // Emit notification action response -> routes through handleNotificationAction
        await act(async () => {
          __emitNotificationResponse({
            actionIdentifier: 'approve',
            notification: {
              request: {
                content: {
                  data: {
                    accountKey: acc.accountKey,
                    initiativeId: 'init-w1',
                  },
                },
              },
            },
          });
          await new Promise<void>((r) => setTimeout(r, 10));
        });
        expect(fetchedUrls.some((u) => u.includes('/v1/pulses/initiatives/init-w1/decision'))).toBe(
          true,
        );

        // Tap voice button in UnifiedPulseHeader when activePulse.primary_conversation_id is null -> calls ensurePulseConversation
        await act(async () => {
          await findByTestID(renderer.root, 'header-action-voice').props.onPress();
          await new Promise<void>((r) => setTimeout(r, 10));
        });
        expect(
          fetchedUrls.some((u) => u.endsWith('/v1/pulses/pulse-no-conv/conversation/ensure')),
        ).toBe(true);

        // Unmount cleans up both notification subscriptions
        act(() => {
          renderer.unmount();
        });
        expect(receivedListeners.size).toBe(0);
        expect(responseListeners.size).toBe(0);
      } finally {
        globalThis.fetch = originalFetch;
      }
    });
  });
});
