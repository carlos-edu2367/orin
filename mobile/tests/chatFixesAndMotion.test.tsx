import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { OrinMobileClient } from '../src/api/OrinMobileClient';
import type { ConversationMessage, PulseInstance } from '../src/api/types';
import { I18nProvider } from '../src/i18n';
import { PulseChatScreen } from '../src/screens/PulseChatScreen';
import { AccountsProvider } from '../src/state/AccountsContext';
import { ProfileScopedStorage } from '../src/storage/ProfileScopedStorage';
import { SecureAccountVault } from '../src/storage/SecureAccountVault';
import { ThemeProvider } from '../src/theme/ThemeContext';
import { isInternalSystemMessage } from '../src/utils/internalMessages';
import {
  __flatListScrollToEndCalls,
  __resetFlatListScrollCalls,
} from './__mocks__/react-native';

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
    display_name: 'Nova',
    user_nickname: 'Carlos',
    response_language: 'pt-BR',
    template_id: 'companion',
    role_summary: 'Companheira Orin',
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

describe('Mobile chat fixes (wakeups, menu drawer modal safety, Idempotency-Key)', () => {
  it('filters out internal wakeup system user prompts while keeping Orin replies visible', () => {
    expect(
      isInternalSystemMessage({
        role: 'user',
        content: '[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA]\nConcluído',
      }),
    ).toBe(true);

    const messages: ConversationMessage[] = [
      {
        message_id: 'm1',
        role: 'user',
        content: 'Roda os testes aí',
        created_at: '2026-12-06T00:00:00Z',
      },
      {
        message_id: 'm2',
        role: 'user',
        content: '[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA]\nA sessão atingiu estado final.',
        created_at: '2026-12-06T00:01:00Z',
      },
      {
        message_id: 'm3',
        role: 'user',
        content: 'Internal backend tagged message',
        internal: true,
        created_at: '2026-12-06T00:01:05Z',
      },
      {
        message_id: 'm4',
        role: 'assistant',
        content: 'Os testes finalizaram e passaram 100%!',
        created_at: '2026-12-06T00:01:10Z',
      },
    ];

    const renderer = renderWithProviders(
      <PulseChatScreen
        activePulse={makePulse()}
        conversationId="conv-1"
        messages={messages}
        client={null}
        onOpenVoice={jest.fn()}
      />,
    );

    const list = renderer.root.find((n) => n.props?.testID === 'chat-message-list');
    const renderedIds = (list.props.data as ConversationMessage[]).map((m) => m.message_id);
    expect(renderedIds).toEqual(['m1', 'm4']);
    renderer.unmount();
  });

  it('positions chat at the bottom on initial load via scrollToEnd({ animated: false })', () => {
    __resetFlatListScrollCalls();
    const messages: ConversationMessage[] = [
      { message_id: 'm1', role: 'user', content: 'Primeira mensagem', created_at: '2026-12-06T00:00:00Z' },
      { message_id: 'm2', role: 'assistant', content: 'Resposta mais recente', created_at: '2026-12-06T00:01:00Z' },
    ];

    const renderer = renderWithProviders(
      <PulseChatScreen
        activePulse={makePulse()}
        conversationId="conv-1"
        messages={messages}
        client={null}
        onOpenVoice={jest.fn()}
      />,
    );

    expect(__flatListScrollToEndCalls.length).toBeGreaterThanOrEqual(1);
    expect(__flatListScrollToEndCalls[0]).toEqual({ animated: false });
    renderer.unmount();
  });

  it('opens the top menu drawer safely with modal-safe non-shader glass surface', () => {
    const renderer = renderWithProviders(
      <PulseChatScreen
        activePulse={makePulse()}
        conversationId="conv-1"
        messages={[]}
        pulses={[makePulse()]}
        client={null}
        onOpenVoice={jest.fn()}
        onOpenHub={jest.fn()}
      />,
    );

    // Drawer is unmounted until user clicks top menu button (no hidden Skia Canvas in Android Modal)
    expect(renderer.root.findAll((n) => n.props?.testID === 'chat-pulse-drawer')).toHaveLength(0);

    const menuBtn = renderer.root.find((n) => n.props?.testID === 'chat-menu-button');
    TestRenderer.act(() => {
      menuBtn.props.onPress();
    });

    const drawer = renderer.root.find((n) => n.props?.testID === 'chat-pulse-drawer');
    expect(drawer).toBeDefined();
    // LiquidGlassCard inside Modal must disable Skia shader to avoid Android Dialog surface freeze
    expect(renderer.root.findAll((n) => n.type === 'SkiaShader')).toHaveLength(2); // only name pill + composer pill
    renderer.unmount();
  });

  it('sends Idempotency-Key header on sendPulseMessage and reuses it across 401 refresh retries', async () => {
    const seenKeys: string[] = [];
    let attempt = 0;

    const fetchMock = jest.fn(async (url: string, init?: RequestInit): Promise<Response> => {
      const headers = (init?.headers ?? {}) as Record<string, string>;
      if (url.endsWith('/v1/auth/devices/refresh')) {
        return {
          ok: true,
          status: 200,
          statusText: 'OK',
          headers: new Headers({ 'Content-Type': 'application/json' }),
          json: async () => ({
            device: { device_id: 'd1', user_id: 'u1', device_name: 'Android', platform: 'android', scopes: ['pulse:interact'] },
            access_token: 'fresh_token',
            refresh_token: 'fresh_refresh',
            token_type: 'Bearer',
            access_expires_at: '2026-12-10T00:00:00Z',
            refresh_expires_at: '2027-01-01T00:00:00Z',
          }),
        } as unknown as Response;
      }

      attempt += 1;
      seenKeys.push(headers['Idempotency-Key'] ?? '');
      if (attempt === 1) {
        return {
          ok: false,
          status: 401,
          statusText: 'Unauthorized',
          headers: new Headers({ 'Content-Type': 'application/json' }),
          json: async () => ({ error: { code: 'expired', message: 'Expired' } }),
        } as unknown as Response;
      }

      return {
        ok: true,
        status: 201,
        statusText: 'Created',
        headers: new Headers({ 'Content-Type': 'application/json' }),
        json: async () => ({ conversation_id: 'conv_1', turn_id: 'turn_1' }),
      } as unknown as Response;
    });

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      getTokens: async () => ({
        accessToken: 'stale_token',
        refreshToken: 'ref_1',
        accessExpiresAt: '2026-12-10T00:00:00Z',
        refreshExpiresAt: '2027-01-01T00:00:00Z',
        patToken: null,
        pushToken: null,
      }),
      fetchImpl: fetchMock,
      nowMs: () => Date.parse('2026-12-06T00:00:00Z'),
    });

    const res = await client.sendPulseMessage('conv_1', { message: 'Oi do celular!' });
    expect(res.turn_id).toBe('turn_1');
    expect(seenKeys).toHaveLength(2);
    expect(seenKeys[0]).toMatch(/^mob_/);
    expect(seenKeys[1]).toBe(seenKeys[0]);
  });
});
