import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import * as DocumentPicker from 'expo-document-picker';
import * as ImagePicker from 'expo-image-picker';
import * as Notifications from 'expo-notifications';
import { OrinMobileClient } from '../src/api/OrinMobileClient';
import type { SseFrame } from '../src/api/mobileStreamClient';
import type { ConversationMessage, PulseInstance } from '../src/api/types';
import { I18nProvider } from '../src/i18n';
import { PushNotificationService } from '../src/push/PushNotificationService';
import { DiscordMobileSheet } from '../src/screens/DiscordMobileSheet';
import { PulseChatScreen } from '../src/screens/PulseChatScreen';
import { AccountsProvider } from '../src/state/AccountsContext';
import { ProfileScopedStorage } from '../src/storage/ProfileScopedStorage';
import { SecureAccountVault } from '../src/storage/SecureAccountVault';
import type { StoredAccount } from '../src/storage/types';
import { ThemeProvider } from '../src/theme/ThemeContext';
import { __resetMockNotifications } from './__mocks__/expo-notifications';
import { __flatListScrollToEndCalls, __resetFlatListScrollCalls } from './__mocks__/react-native';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const TestRenderer = require('react-test-renderer') as {
  create(el: React.ReactElement): {
    root: {
      find(pred: (n: any) => boolean): any;
      findAll(pred: (n: any) => boolean): any[];
    };
    unmount(): void;
  };
  act(cb: () => void | Promise<void>): Promise<void> | void;
};

function makePulse(): PulseInstance {
  return {
    pulse_id: 'pulse-1',
    user_id: 'user-1',
    slug: 'nova',
    is_primary: true,
    display_name: 'Orin',
    user_nickname: 'Carlos',
    response_language: 'pt-BR',
    template_id: 'companion',
    role_summary: 'Assistente',
    status: 'active',
    autonomy_level: 2,
    mascot_family: 'orb',
    mascot_preset: 'aura',
    mascot_config: { shape: 'cloud', color: 'pearl', eyes: 'classic', glasses: 'none', accessory: 'none' },
    traits: {},
    bond_stage: 'close',
    affinity_score: 0.9,
    current_mood: 'calm',
    style_notes: [],
    interaction_count: 5,
    scoped_project_ids: [],
    primary_conversation_id: 'conv-1',
    pending_initiatives_count: 0,
    active_objectives_count: 0,
    suggested_objectives_count: 0,
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-06T00:00:00Z',
  };
}

function renderWithProviders(ui: React.ReactElement) {
  const queryClient = new QueryClient();
  const storage = new ProfileScopedStorage();
  const vault = new SecureAccountVault();
  let renderer!: ReturnType<typeof TestRenderer.create>;
  TestRenderer.act(() => {
    renderer = TestRenderer.create(
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLocale="pt-BR">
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
  return renderer;
}

describe('Mobile v1.0.5 fixes (in-tree overlays, attachments +, scroll momentum, live SSE, push permissions)', () => {
  beforeEach(() => {
    __resetMockNotifications();
    __resetFlatListScrollCalls();
  });

  it('opens attachment sheet as in-tree overlay (zero native Modal), picks document, uploads, and sends attachment IDs', async () => {
    const uploadFileMock = jest.fn(async () => ({
      upload_id: 'up_123',
      filename: 'report.pdf',
      media_type: 'application/pdf',
      kind: 'document',
      bytes: 16384,
    }));
    const sendPulseMessageMock = jest.fn(async () => ({
      conversation_id: 'conv-1',
      turn_id: 'turn-att-1',
      status: 'queued',
    }));
    const fakeClient = {
      uploadFile: uploadFileMock,
      sendPulseMessage: sendPulseMessageMock,
      streamConversationEvents: jest.fn(async () => undefined),
    } as unknown as OrinMobileClient;

    const renderer = renderWithProviders(
      <PulseChatScreen
        activePulse={makePulse()}
        conversationId="conv-1"
        messages={[]}
        client={fakeClient}
        onOpenVoice={jest.fn()}
      />,
    );

    const plusBtn = renderer.root.find((n) => n.props?.testID === 'chat-attach-button');
    TestRenderer.act(() => {
      plusBtn.props.onPress();
    });

    // Must render in-tree overlay, NEVER a native React Native <Modal> (prevents Android Fabric/Skia freeze)
    expect(renderer.root.findAll((n) => n.type === 'Modal')).toHaveLength(0);
    expect(renderer.root.find((n) => n.props?.testID === 'chat-attach-sheet-overlay')).toBeDefined();

    const docBtn = renderer.root.find((n) => n.props?.testID === 'chat-attach-document');
    await TestRenderer.act(async () => {
      await docBtn.props.onPress();
    });

    expect(DocumentPicker.getDocumentAsync).toHaveBeenCalledTimes(1);
    const chipContainer = renderer.root.find((n) => n.props?.testID === 'chat-pending-attachments');
    expect(chipContainer).toBeDefined();

    // Send button must appear even without text when an attachment is queued
    const sendBtn = renderer.root.find((n) => n.props?.testID === 'chat-send-button');
    await TestRenderer.act(async () => {
      await sendBtn.props.onPress();
    });

    expect(uploadFileMock).toHaveBeenCalledWith({
      uri: 'file:///cache/report.pdf',
      name: 'report.pdf',
      mimeType: 'application/pdf',
    });
    expect(sendPulseMessageMock).toHaveBeenCalledWith('conv-1', {
      message: '',
      attachments: ['up_123'],
    });
    await TestRenderer.act(async () => {
      await new Promise<void>((r) => {
        setTimeout(() => r(), 10);
      });
      renderer.unmount();
    });
  });

  it('picks gallery image via expo-image-picker when user selects gallery option', async () => {
    const renderer = renderWithProviders(
      <PulseChatScreen
        activePulse={makePulse()}
        conversationId="conv-1"
        messages={[]}
        client={null}
        onOpenVoice={jest.fn()}
      />,
    );

    TestRenderer.act(() => {
      renderer.root.find((n) => n.props?.testID === 'chat-attach-button').props.onPress();
    });

    await TestRenderer.act(async () => {
      await renderer.root.find((n) => n.props?.testID === 'chat-attach-gallery').props.onPress();
    });

    expect(ImagePicker.requestMediaLibraryPermissionsAsync).toHaveBeenCalledTimes(1);
    expect(ImagePicker.launchImageLibraryAsync).toHaveBeenCalledTimes(1);
    expect(renderer.root.find((n) => n.props?.testID === 'chat-pending-attachments')).toBeDefined();
    renderer.unmount();
  });

  it('renders live tool steps and thinking progress via SSE even after partial assistant text arrives', async () => {
    let emitFrame: ((frame: SseFrame) => boolean | void) | null = null;
    let resolveStream!: () => void;

    const fakeClient = {
      sendPulseMessage: jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-live-1',
        status: 'queued',
      })),
      streamConversationEvents: jest.fn(
        async (
          _convId: string,
          opts: { onFrame: (frame: SseFrame) => boolean | void },
        ) => {
          emitFrame = opts.onFrame;
          await new Promise<void>((resolve) => {
            resolveStream = resolve;
          });
        },
      ),
    } as unknown as OrinMobileClient;

    const renderer = renderWithProviders(
      <PulseChatScreen
        activePulse={makePulse()}
        conversationId="conv-1"
        messages={[]}
        client={fakeClient}
        onOpenVoice={jest.fn()}
      />,
    );

    const input = renderer.root.find((n) => n.props?.testID === 'chat-message-input');
    TestRenderer.act(() => {
      input.props.onChangeText('Testa streaming ao vivo');
    });

    await TestRenderer.act(async () => {
      await renderer.root.find((n) => n.props?.testID === 'chat-send-button').props.onPress();
    });

    expect(emitFrame).not.toBeNull();

    // 1. Assistant emits initial delta
    await TestRenderer.act(async () => {
      emitFrame!({
        id: 'ev-1',
        event: 'assistant.delta',
        data: '{}',
        parsedData: {
          event_type: 'assistant.delta',
          turn_id: 'turn-live-1',
          payload: { content: 'Vou verificar agora...' },
        },
      });
      await new Promise<void>((r) => {
        setTimeout(() => r(), 60);
      });
    });

    // 2. Assistant starts running a tool while partial text is already visible
    TestRenderer.act(() => {
      emitFrame!({
        id: 'ev-2',
        event: 'tool.started',
        data: '{}',
        parsedData: {
          event_type: 'tool.started',
          turn_id: 'turn-live-1',
          summary: 'Lendo arquivos do projeto',
          payload: { tool_name: 'Read' },
        },
      });
    });

    const stepChips = renderer.root.findAll(
      (n) => n.type === 'View' && n.props?.testID === 'chat-live-step-chip',
    );
    expect(stepChips.length).toBe(1);
    const footer = renderer.root.find(
      (n) => n.type === 'View' && n.props?.testID === 'chat-live-activity-footer',
    );
    expect(footer).toBeDefined();

    // 3. Complete turn
    await TestRenderer.act(async () => {
      emitFrame!({
        id: 'ev-3',
        event: 'turn.completed',
        data: '{}',
        parsedData: {
          event_type: 'turn.completed',
          turn_id: 'turn-live-1',
          payload: { content: 'Vou verificar agora... Tudo certo!' },
        },
      });
      resolveStream();
      await new Promise<void>((r) => {
        setTimeout(() => r(), 10);
      });
    });

    TestRenderer.act(() => {
      renderer.unmount();
    });
  });

  it('scrolls strictly once on chat entry, never auto-scrolls on new messages/streaming, and scrolls only when jump-to-bottom is pressed', async () => {
    const initialMessages: ConversationMessage[] = [
      { message_id: 'm1', role: 'user', content: 'Oi', created_at: '2026-12-06T00:00:00Z' },
      { message_id: 'm2', role: 'assistant', content: 'Olá!', created_at: '2026-12-06T00:01:00Z' },
    ];
    let emitFrame: ((frame: SseFrame) => boolean | void) | null = null;
    let resolveStream!: () => void;
    const fakeClient = {
      sendPulseMessage: jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-scroll-1',
        status: 'queued',
      })),
      streamConversationEvents: jest.fn(
        async (_convId: string, opts: { onFrame: (frame: SseFrame) => boolean | void }) => {
          emitFrame = opts.onFrame;
          await new Promise<void>((resolve) => {
            resolveStream = resolve;
          });
        },
      ),
    } as unknown as OrinMobileClient;

    const queryClient = new QueryClient();
    const storage = new ProfileScopedStorage();
    const vault = new SecureAccountVault();
    const renderTree = (msgs: ConversationMessage[]) => (
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLocale="pt-BR">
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
                client={fakeClient}
                onOpenVoice={jest.fn()}
              />
            </AccountsProvider>
          </ThemeProvider>
        </I18nProvider>
      </QueryClientProvider>
    );

    let renderer!: {
      root: {
        find(pred: (n: any) => boolean): any;
        findAll(pred: (n: any) => boolean): any[];
      };
      update(el: React.ReactElement): void;
      unmount(): void;
    };
    TestRenderer.act(() => {
      renderer = (
        TestRenderer as unknown as {
          create(el: React.ReactElement): typeof renderer;
        }
      ).create(renderTree(initialMessages));
    });

    const list = renderer.root.find((n) => n.props?.testID === 'chat-message-list');
    expect(list.props.removeClippedSubviews).toBeUndefined();
    expect(list.props.onContentSizeChange).toBeUndefined();
    expect(list.props.onLayout).toBeUndefined();

    // Strictly 1 scrollToEnd on initial chat entry
    expect(__flatListScrollToEndCalls).toHaveLength(1);
    expect(__flatListScrollToEndCalls[0]).toEqual({ animated: false });

    // Arriving new messages must NOT trigger any auto-scroll
    TestRenderer.act(() => {
      renderer.update(
        renderTree([
          ...initialMessages,
          { message_id: 'm3', role: 'assistant', content: 'Nova mensagem!', created_at: '2026-12-06T00:02:00Z' },
        ]),
      );
    });
    expect(__flatListScrollToEndCalls).toHaveLength(1);

    // Sending a message and receiving streaming deltas must NOT trigger any auto-scroll
    TestRenderer.act(() => {
      renderer.root.find((n) => n.props?.testID === 'chat-message-input').props.onChangeText('Fala mais');
    });
    await TestRenderer.act(async () => {
      await renderer.root.find((n) => n.props?.testID === 'chat-send-button').props.onPress();
    });
    await TestRenderer.act(async () => {
      emitFrame?.({
        id: 'ev-s1',
        event: 'assistant.delta',
        data: '{}',
        parsedData: {
          event_type: 'assistant.delta',
          turn_id: 'turn-scroll-1',
          payload: { content: 'Parte 1 do streaming...' },
        },
      });
      await new Promise<void>((r) => {
        setTimeout(() => r(), 60);
      });
    });
    expect(__flatListScrollToEndCalls).toHaveLength(1);

    // Scrolling up shows the jump-to-bottom button; pressing it triggers 1 animated scrollToEnd
    TestRenderer.act(() => {
      list.props.onScroll({
        nativeEvent: {
          contentOffset: { y: 100 },
          contentSize: { height: 2000 },
          layoutMeasurement: { height: 600 },
        },
      });
    });
    const jumpBtn = renderer.root.find((n) => n.props?.testID === 'chat-scroll-to-bottom');
    TestRenderer.act(() => {
      jumpBtn.props.onPress();
    });
    expect(__flatListScrollToEndCalls).toHaveLength(2);
    expect(__flatListScrollToEndCalls[1]).toEqual({ animated: true });

    await TestRenderer.act(async () => {
      resolveStream();
      await new Promise<void>((r) => {
        setTimeout(() => r(), 10);
      });
      renderer.unmount();
    });
  });

  it('requests notification permission cleanly on startup after creating channels and renders enable button in sheet when undetermined', async () => {
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      status: 'undetermined',
      granted: false,
      canAskAgain: true,
    });
    (Notifications.requestPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      status: 'granted',
      granted: true,
      canAskAgain: true,
    });

    const storage = new ProfileScopedStorage();
    const vault = new SecureAccountVault();
    const registerPushMock = jest.fn(async () => ({
      device: {
        device_id: 'dev-1',
        user_id: 'u-1',
        device_name: 'Android',
        platform: 'android',
        scopes: ['pulse:interact'],
      },
    }));
    const fakeClient = {
      registerPush: registerPushMock,
    } as unknown as OrinMobileClient;

    const account: StoredAccount = {
      accountKey: 'acc-1',
      serverUrl: 'https://orin.example.com',
      serverId: 'srv-1',
      serverIdHash: null,
      authKind: 'device',
      deviceId: 'dev-1',
      userId: 'u-1',
      username: 'carlos',
      displayName: 'Carlos',
      role: 'admin',
      uiLocale: 'pt-BR',
      preferredLanguage: 'pt-BR',
      pushMode: 'relay',
      pushUrgencyPolicy: 'all',
      online: true,
      pendingCount: 0,
      addedAt: '2026-12-06T00:00:00Z',
    };

    const service = new PushNotificationService({
      vault,
      storage,
      getAccounts: () => [account],
      getClientForAccount: () => fakeClient,
    });

    const result = await service.ensurePushReady(account, fakeClient);
    expect(Notifications.setNotificationChannelAsync).toHaveBeenCalled();
    expect(Notifications.requestPermissionsAsync).toHaveBeenCalledTimes(1);
    expect(result.permission.status).toBe('granted');
    expect(result.registered).toBe(true);
    expect(registerPushMock).toHaveBeenCalledWith(
      expect.objectContaining({
        device_id: 'dev-1',
        push_mode: 'relay',
        push_token: 'mock_fcm_token_123',
      }),
    );

    // Also verify DiscordMobileSheet shows 1-tap enable button when undetermined
    (Notifications.getPermissionsAsync as jest.Mock).mockResolvedValueOnce({
      status: 'undetermined',
      granted: false,
      canAskAgain: true,
    });
    const sheetRenderer = renderWithProviders(
      <DiscordMobileSheet
        discordState={{ enabled: false, configured: false, bot_username: null }}
        routes={[]}
        pushMode="direct_sse"
        pushUrgencyPolicy="all"
        client={null}
        onClose={jest.fn()}
      />,
    );
    expect(
      sheetRenderer.root.find((n) => n.props?.testID === 'push-enable-notifications-button'),
    ).toBeDefined();
    await TestRenderer.act(async () => {
      await new Promise<void>((r) => {
        setTimeout(() => r(), 10);
      });
      sheetRenderer.unmount();
    });
  });

  it('sends Accept-Encoding: identity on conversation SSE streams to prevent proxy gzip buffering', async () => {
    const capturedHeaders: Record<string, string>[] = [];
    const fetchMock = jest.fn(async (_url: string, init?: RequestInit) => {
      capturedHeaders.push((init?.headers ?? {}) as Record<string, string>);
      return {
        ok: true,
        status: 200,
        statusText: 'OK',
        headers: new Headers({ 'Content-Type': 'text/event-stream' }),
        text: async () => '',
      } as unknown as Response;
    });
    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      fetchImpl: fetchMock,
      getTokens: async () => ({
        accessToken: 'tok_1',
        refreshToken: 'ref_1',
        accessExpiresAt: '2027-01-01T00:00:00Z',
        refreshExpiresAt: '2027-01-01T00:00:00Z',
        patToken: null,
        pushToken: null,
      }),
    });

    await client.openConversationEvents('conv-1', { after: '42' });
    expect(capturedHeaders[0]['Accept-Encoding']).toBe('identity');
    expect(capturedHeaders[0]['Cache-Control']).toBe('no-cache');
  });
});
