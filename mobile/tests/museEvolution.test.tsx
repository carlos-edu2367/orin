import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { BackHandler, Keyboard, Linking } from 'react-native';
import * as DocumentPicker from 'expo-document-picker';
import * as FileSystem from 'expo-file-system';
import * as Notifications from 'expo-notifications';
import { PulseShell } from '../src/App';
import { OrinMobileClient } from '../src/api/OrinMobileClient';
import type { SseFrame } from '../src/api/mobileStreamClient';
import {
  OrinApiError,
  type ConversationMessage,
  type FeedInstructionsRecord,
  type LinkPreviewItem,
  type ProactiveActionGroup,
  type PulseInitiative,
  type PulseInstance,
  type PulseLibraryItem,
  type PulseObjective,
} from '../src/api/types';
import { FeedInstructionsCard } from '../src/components/FeedInstructionsCard';
import { LinkPreviewCard } from '../src/components/LinkPreviewCard';
import { ProactiveActionBlock } from '../src/components/ProactiveActionBlock';
import { I18nProvider } from '../src/i18n';
import { PushNotificationService } from '../src/push/PushNotificationService';
import { PulseChatScreen } from '../src/screens/PulseChatScreen';
import { PulseFeedScreen } from '../src/screens/PulseFeedScreen';
import { PulseFilesScreen } from '../src/screens/PulseFilesScreen';
import { PulseGoalsScreen } from '../src/screens/PulseGoalsScreen';
import { PulseIdeasScreen } from '../src/screens/PulseIdeasScreen';
import { AccountsProvider } from '../src/state/AccountsContext';
import { ProfileScopedStorage } from '../src/storage/ProfileScopedStorage';
import { SecureAccountVault } from '../src/storage/SecureAccountVault';
import type { StoredAccount } from '../src/storage/types';
import { ThemeProvider } from '../src/theme/ThemeContext';
import type { PendingAttachment } from '../src/utils/attachments';

interface TestNode {
  readonly type: unknown;
  readonly props: Record<string, any>;
  readonly children: readonly (TestNode | string)[];
  find(pred: (n: TestNode) => boolean): TestNode;
  findAll(pred: (n: TestNode) => boolean): TestNode[];
}

// eslint-disable-next-line @typescript-eslint/no-require-imports
const TestRenderer = require('react-test-renderer') as {
  create(el: React.ReactElement): {
    root: TestNode;
    update(el: React.ReactElement): void;
    unmount(): void;
  };
  act(cb: () => void | Promise<void>): Promise<void> | void;
};

function countSkiaCanvasNodes(node: TestNode): number {
  return node.findAll((n) => n.type === 'SkiaCanvas' || n.type === 'Canvas').length;
}

function findByTestID(root: TestNode, testID: string): TestNode {
  return root.find((n) => typeof n.type === 'string' && n.props?.testID === testID);
}

function queryByTestID(root: TestNode, testID: string): TestNode | null {
  const hits = root.findAll((n) => typeof n.type === 'string' && n.props?.testID === testID);
  return hits.length > 0 ? hits[0] : null;
}

function makePulse(overrides: Partial<PulseInstance> = {}): PulseInstance {
  return {
    pulse_id: 'pulse-1',
    user_id: 'user-1',
    slug: 'nova',
    is_primary: true,
    display_name: 'Nova',
    user_nickname: 'Carlos',
    response_language: 'pt-BR',
    template_id: 'companion',
    role_summary: 'Assistente proativo',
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
    bond_stage: 'close',
    affinity_score: 0.9,
    current_mood: 'calm',
    style_notes: [],
    interaction_count: 10,
    scoped_project_ids: [],
    primary_conversation_id: 'conv-1',
    pending_initiatives_count: 1,
    active_objectives_count: 1,
    suggested_objectives_count: 0,
    feed_instructions: null,
    effective_feed_instructions: 'Crie um feed direto e sem caça-cliques.',
    feed_instructions_dismissed: false,
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-07T10:00:00Z',
    ...overrides,
  };
}

function makeAccount(overrides: Partial<StoredAccount> = {}): StoredAccount {
  return {
    accountKey: 'srv-muse::user-1',
    serverId: 'srv-muse',
    serverUrl: 'https://orin.example.com',
    serverIdHash: 'srv-muse',
    userId: 'user-1',
    username: 'carlos',
    displayName: 'Carlos',
    role: 'admin',
    authKind: 'device',
    deviceId: 'dev-1',
    uiLocale: 'pt-BR',
    preferredLanguage: 'pt-BR',
    pushMode: 'disabled',
    pushUrgencyPolicy: 'all',
    online: true,
    pendingCount: 0,
    addedAt: '2026-12-01T10:00:00Z',
    ...overrides,
  };
}

function renderWithProviders(
  ui: React.ReactElement,
  options?: { storage?: ProfileScopedStorage; vault?: SecureAccountVault; locale?: 'pt-BR' | 'en' },
) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const storage = options?.storage ?? new ProfileScopedStorage();
  const vault = options?.vault ?? new SecureAccountVault();
  let renderer!: ReturnType<typeof TestRenderer.create>;
  TestRenderer.act(() => {
    renderer = TestRenderer.create(
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLocale={options?.locale ?? 'pt-BR'}>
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

function makeJsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'Error',
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

describe('Orin Pulse Muse Evolution (Waves 4 & 5)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  describe('OrinMobileClient Muse API methods', () => {
    it('calls all new Muse endpoints with Bearer auth (never query token) and handles 413/401', async () => {
      const fetchCalls: { url: string; init?: RequestInit }[] = [];
      const fetchImpl = jest.fn(async (input: string, init?: RequestInit) => {
        fetchCalls.push({ url: input, init });
        if (input.includes('/v1/pulses/feed')) {
          return makeJsonResponse({ items: [] });
        }
        if (input.includes('/feed/instructions')) {
          return makeJsonResponse({
            pulse_id: 'pulse-1',
            feed_instructions: 'Foco em IA',
            effective_feed_instructions: 'Foco em IA',
            dismissed: false,
            updated_at: '2026-12-07T12:00:00Z',
          });
        }
        if (input.includes('/actions/resolve')) {
          return makeJsonResponse({
            resolution_id: 'res_123',
            execution_status: 'approved',
            dispatched: false,
            idempotent_replay: false,
          });
        }
        if (input.includes('/check-now')) {
          return makeJsonResponse({
            objective: { objective_id: 'obj-1', title: 'Meta' },
            status: 'needs_execution',
            summary: 'Requer checagem externa',
          });
        }
        if (input.includes('/v1/pulses/objectives/obj-1') && init?.method === 'DELETE') {
          return { ok: true, status: 204, statusText: 'No Content' } as unknown as Response;
        }
        if (input.includes('/library/content') && input.includes('preview=true')) {
          return makeJsonResponse({
            item_id: 'att_1',
            filename: 'notes.md',
            name: 'notes.md',
            media_type: 'text/markdown',
            content: '# Olá',
            truncated: false,
            bytes: 6,
          });
        }
        if (input.includes('/library')) {
          return makeJsonResponse({ items: [] });
        }
        return makeJsonResponse({});
      });

      const client = new OrinMobileClient({
        serverUrl: 'https://orin.example.com',
        authKind: 'device',
        getTokens: async () => ({
          accessToken: 'secret-bearer-tok',
          refreshToken: 'ref-tok',
          accessExpiresAt: '2099-01-01T00:00:00Z',
          refreshExpiresAt: '2099-02-01T00:00:00Z',
          patToken: null,
          pushToken: null,
        }),
        fetchImpl,
      });

      await client.listPulseFeed('pulse-1', 'ideas', { limit: 20 });
      expect(fetchCalls[0].url).toContain('/v1/pulses/feed?pulse_id=pulse-1&tab=ideas&limit=20');

      const instr = await client.getFeedInstructions('pulse-1');
      expect(instr.effective_feed_instructions).toBe('Foco em IA');

      await client.updateFeedInstructions('pulse-1', { dismissed: true });
      expect(fetchCalls[2].init?.method).toBe('PATCH');

      const resolved = await client.resolveProactiveAction('pulse-1', {
        message_id: 'msg-1',
        group_id: 'grp-1',
        option_id: 'opt-1',
      });
      expect(resolved.resolution_id).toBe('res_123');
      expect(JSON.parse(String(fetchCalls[3].init?.body))).toEqual({
        message_id: 'msg-1',
        group_id: 'grp-1',
        option_id: 'opt-1',
        resolved_via: 'android',
      });

      const checkRes = await client.checkObjectiveNow('obj-1');
      expect(checkRes.status).toBe('needs_execution');

      await client.deleteObjective('obj-1');
      expect(fetchCalls[5].init?.method).toBe('DELETE');

      await client.listPulseLibrary('pulse-1', 'media');
      expect(fetchCalls[6].url).toContain('/v1/pulses/pulse-1/library?tab=media');

      const preview = await client.fetchLibraryTextPreview('pulse-1', 'att_1');
      expect(preview.content).toBe('# Olá');

      // downloadLibraryFileToCache MUST use Authorization header and NEVER token in query string
      const dl = await client.downloadLibraryFileToCache('pulse-1', 'att_99', 'photo.jpg', {
        accountScope: 'acct-a',
      });
      expect(dl.status).toBe(200);
      const downloadCalls = (FileSystem.downloadAsync as jest.Mock).mock.calls;
      expect(downloadCalls).toHaveLength(1);
      const [downloadUrl, targetUri, downloadOpts] = downloadCalls[0] as [
        string,
        string,
        { headers: Record<string, string> },
      ];
      expect(downloadUrl).toContain('/v1/pulses/pulse-1/library/content?item_id=att_99');
      expect(downloadUrl).not.toContain('secret-bearer-tok');
      expect(targetUri).toContain('orin-library/acct-a/');
      expect(downloadOpts.headers.Authorization).toBe('Bearer secret-bearer-tok');

      // 413 Payload Too Large cleans up partial file and throws OrinApiError(413)
      (FileSystem.downloadAsync as jest.Mock).mockResolvedValueOnce({
        uri: 'file:///mock/cache/big.mp4',
        status: 413,
        headers: {},
      });
      await expect(
        client.downloadLibraryFileToCache('pulse-1', 'att_big', 'big.mp4'),
      ).rejects.toMatchObject({ status: 413, code: 'payload_too_large' });
      expect(FileSystem.deleteAsync).toHaveBeenCalled();
    });
  });

  describe('ProactiveActionBlock (Print 6 inline decisions)', () => {
    const sampleGroup: ProactiveActionGroup = {
      action_group_id: 'grp_marketplace',
      initiative_id: 'init_1',
      prompt: 'Quer que eu inclua o Marketplace em toda checagem?',
      options: [
        {
          id: 'opt_yes',
          label: 'Sim, inclui na checagem',
          decision: 'approve',
          style: 'primary',
        },
        {
          id: 'opt_no',
          label: 'Não, deixa como está',
          decision: 'reject',
          style: 'secondary',
        },
      ],
    };

    it('resolves in 1 tap, prevents duplicate clicks while pending, and renders resolved check + status', async () => {
      let releasePromise!: () => void;
      const resolveSpy = jest.fn(
        () =>
          new Promise<{ resolution_id: string; execution_status: 'queued' }>((resolve) => {
            releasePromise = () =>
              resolve({ resolution_id: 'res_1', execution_status: 'queued' });
          }),
      );
      const fakeClient = { resolveProactiveAction: resolveSpy } as unknown as OrinMobileClient;
      const onResolved = jest.fn();

      const { renderer } = renderWithProviders(
        <ProactiveActionBlock
          pulseId="pulse-1"
          messageId="msg-1"
          group={sampleGroup}
          client={fakeClient}
          onResolved={onResolved}
        />,
      );

      const yesBtn = findByTestID(renderer.root, 'proactive-action-option-opt_yes');
      // Double tap while in flight -> only 1 API call
      TestRenderer.act(() => {
        yesBtn.props.onPress();
        yesBtn.props.onPress();
      });
      expect(resolveSpy).toHaveBeenCalledTimes(1);
      expect(queryByTestID(renderer.root, 'proactive-action-spinner-opt_yes')).not.toBeNull();

      await TestRenderer.act(async () => {
        releasePromise();
        await Promise.resolve();
      });

      expect(onResolved).toHaveBeenCalledTimes(1);
      expect(queryByTestID(renderer.root, 'proactive-action-check-opt_yes')).not.toBeNull();
      expect(queryByTestID(renderer.root, 'proactive-action-status-opt_yes')).not.toBeNull();
      expect(
        findByTestID(renderer.root, 'proactive-action-option-opt_no').props.accessibilityState
          .disabled,
      ).toBe(true);
      renderer.unmount();
    });

    it('handles 409 Conflict gracefully without crashing and triggers conversation reload', async () => {
      const resolveSpy = jest.fn(async () => {
        throw new OrinApiError('Already resolved', {
          status: 409,
          code: 'action_option_mismatch',
        });
      });
      const fakeClient = { resolveProactiveAction: resolveSpy } as unknown as OrinMobileClient;
      const onConflictReload = jest.fn();

      const { renderer } = renderWithProviders(
        <ProactiveActionBlock
          pulseId="pulse-1"
          messageId="msg-1"
          group={sampleGroup}
          client={fakeClient}
          onConflictReload={onConflictReload}
        />,
      );

      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'proactive-action-option-opt_yes').props.onPress();
      });

      expect(onConflictReload).toHaveBeenCalledTimes(1);
      expect(queryByTestID(renderer.root, 'proactive-action-feedback')).not.toBeNull();
      renderer.unmount();
    });
  });

  describe('LinkPreviewCard (Zero-SSRF & safe scheme validation)', () => {
    it('blocks javascript: and loopback URLs, opens public https:// on press, and loads only authenticated local att_* thumbs', async () => {
      const downloadSpy = jest.fn(async () => ({
        uri: 'file:///mock/cache/orin-library/acct/att_img1.jpg',
        status: 200,
      }));
      const fakeClient = { downloadLibraryFileToCache: downloadSpy } as unknown as OrinMobileClient;

      // 1. Dangerous schemes / private hosts MUST NOT call Linking.openURL
      const unsafeItems: LinkPreviewItem[] = [
        { url: 'javascript:alert(1)', domain: 'evil', title: 'XSS' },
        { url: 'http://127.0.0.1:8080/admin', domain: '127.0.0.1', title: 'Localhost' },
      ];
      for (const unsafe of unsafeItems) {
        const { renderer } = renderWithProviders(<LinkPreviewCard item={unsafe} />);
        const card = findByTestID(renderer.root, 'link-preview-card');
        expect(card.props.disabled).toBe(true);
        card.props.onPress();
        expect(Linking.openURL).not.toHaveBeenCalled();
        renderer.unmount();
      }

      // 2. Public https:// with authenticated att_* thumbnail
      const safeItem: LinkPreviewItem = {
        url: 'https://www.instagram.com/p/abc123/',
        domain: 'instagram.com',
        title: 'Apartamento 3 quartos - Gran Jardim',
        description: 'Resumo seguro sem fetch remoto.',
        thumbnail_library_item_id: 'att_img1',
      };
      const { renderer } = renderWithProviders(
        <LinkPreviewCard
          item={safeItem}
          client={fakeClient}
          pulseId="pulse-1"
          accountScope="acct-1"
        />,
      );

      await TestRenderer.act(async () => {
        await Promise.resolve();
      });

      expect(downloadSpy).toHaveBeenCalledWith('pulse-1', 'att_img1', 'att_img1.jpg', {
        accountScope: 'acct-1',
      });
      const thumb = findByTestID(renderer.root, 'link-preview-local-thumb');
      expect(thumb.props.source).toEqual({
        uri: 'file:///mock/cache/orin-library/acct/att_img1.jpg',
      });

      findByTestID(renderer.root, 'link-preview-card').props.onPress();
      expect(Linking.openURL).toHaveBeenCalledWith('https://www.instagram.com/p/abc123/');
      renderer.unmount();
    });
  });

  describe('FeedInstructionsCard & PulseFeedScreen (Print 2)', () => {
    it('supports editing/saving instructions, dismissing with Got it, and reopening via header sliders', async () => {
      const onSave = jest.fn(async () => true);
      const onDismiss = jest.fn(async () => undefined);
      const { renderer } = renderWithProviders(
        <FeedInstructionsCard
          instructionsText="Texto inicial do feed"
          onSave={onSave}
          onDismiss={onDismiss}
        />,
      );

      TestRenderer.act(() => {
        findByTestID(renderer.root, 'feed-instructions-edit').props.onPress();
      });
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'feed-instructions-input').props.onChangeText(
          'Foque em entregas e arquitetura.',
        );
      });
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'feed-instructions-save').props.onPress();
      });
      expect(onSave).toHaveBeenCalledWith('Foque em entregas e arquitetura.');

      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'feed-instructions-dismiss').props.onPress();
      });
      expect(onDismiss).toHaveBeenCalledTimes(1);
      renderer.unmount();

      // Reopening when dismissed via instructionsVisibleOverride
      const dismissedInstr: FeedInstructionsRecord = {
        pulse_id: 'pulse-1',
        feed_instructions: 'Custom',
        effective_feed_instructions: 'Custom',
        dismissed: true,
        updated_at: null,
      };
      const { renderer: feedHidden } = renderWithProviders(
        <PulseFeedScreen
          activePulse={makePulse({ feed_instructions_dismissed: true })}
          initiatives={[]}
          client={null}
          instructions={dismissedInstr}
          instructionsVisibleOverride={false}
          onDiscussInitiative={jest.fn()}
          onStarterPrompt={jest.fn()}
        />,
      );
      expect(queryByTestID(feedHidden.root, 'feed-instructions-card')).toBeNull();
      feedHidden.unmount();

      const { renderer: feedReopened } = renderWithProviders(
        <PulseFeedScreen
          activePulse={makePulse({ feed_instructions_dismissed: true })}
          initiatives={[]}
          client={null}
          instructions={dismissedInstr}
          instructionsVisibleOverride
          onDiscussInitiative={jest.fn()}
          onStarterPrompt={jest.fn()}
        />,
      );
      expect(queryByTestID(feedReopened.root, 'feed-instructions-card')).not.toBeNull();
      feedReopened.unmount();
    });
  });

  describe('PulseIdeasScreen (Print 3)', () => {
    it('renders 50+ first-person ideas with ZERO Skia Canvas per row and supports detail approve/discuss/snooze/dismiss', async () => {
      const decideSpy = jest.fn(async () => ({ initiative: {} }));
      const fakeClient = { decideInitiative: decideSpy } as unknown as OrinMobileClient;
      const onDiscuss = jest.fn();

      const ideas: PulseInitiative[] = Array.from({ length: 52 }, (_, idx) => ({
        initiative_id: `idea-${idx}`,
        pulse_id: 'pulse-1',
        kind: 'proposal',
        title: `Posso organizar a tarefa ${idx}`,
        summary_markdown: `Resumo direto da proposta ${idx}.`,
        urgency: 'normal',
        state: 'awaiting_approval',
        tainted: idx === 0,
        created_at: '2026-12-07T10:00:00Z',
        updated_at: '2026-12-07T10:00:00Z',
      }));

      const { renderer } = renderWithProviders(
        <PulseIdeasScreen
          activePulse={makePulse()}
          ideas={ideas}
          client={fakeClient}
          onDiscussIdea={onDiscuss}
        />,
      );

      // Zero Skia Canvas and zero native Modal across 52 rows!
      expect(renderer.root.findAll((n) => n.type === 'Canvas')).toHaveLength(0);
      expect(renderer.root.findAll((n) => n.type === 'Modal')).toHaveLength(0);
      expect(queryByTestID(renderer.root, 'idea-taint-idea-0')).not.toBeNull();

      // Open detail sheet for idea-0
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'idea-row-idea-0').props.onPress();
      });
      expect(findByTestID(renderer.root, 'idea-detail-sheet')).toBeDefined();
      expect(findByTestID(renderer.root, 'idea-detail-taint-warning')).toBeDefined();

      // Approve in 1 tap
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'idea-detail-approve').props.onPress();
      });
      expect(decideSpy).toHaveBeenCalledWith('idea-0', {
        decision: 'approve',
        resolved_via: 'android',
      });

      // Open idea-1 and discuss in chat
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'idea-row-idea-1').props.onPress();
      });
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'idea-detail-discuss').props.onPress();
      });
      expect(onDiscuss).toHaveBeenCalledWith(ideas[1]);
      renderer.unmount();
    });
  });

  describe('PulseGoalsScreen (Print 4)', () => {
    it('renders Tracking section, toggles checkbox optimistically with rollback on error, handles Check Now / Delete, and creates goal by category', async () => {
      const updateSpy = jest
        .fn()
        .mockRejectedValueOnce(new Error('network'))
        .mockResolvedValue({ objective_id: 'obj-1', status: 'completed' });
      const checkNowSpy = jest.fn(async () => ({
        objective: { objective_id: 'obj-1' },
        status: 'needs_execution',
        summary: 'Fonte externa requer aprovação',
      }));
      const deleteSpy = jest.fn(async () => undefined);
      const createSpy = jest.fn(async () => ({ objective_id: 'obj-new' }));

      const fakeClient = {
        updateObjective: updateSpy,
        checkObjectiveNow: checkNowSpy,
        deleteObjective: deleteSpy,
        createObjective: createSpy,
      } as unknown as OrinMobileClient;

      const objectives: PulseObjective[] = [
        {
          objective_id: 'obj-1',
          user_id: 'user-1',
          pulse_id: 'pulse-1',
          project_id: null,
          title: 'Monitorar apartamento Gran Jardim',
          description: '3 quartos com varanda',
          source_kind: 'user',
          status: 'active',
          priority: 'high',
          horizon: 'short_term',
          autonomy_override: null,
          freshness_score: 0.8,
          target_date: null,
          category: 'finance',
          cadence_minutes: 360,
          last_check_status: 'needs_execution',
          last_check_summary: 'Marketplace aguarda checagem externa',
          next_check_at: '2026-12-08T12:00:00Z',
          created_at: '2026-12-07T10:00:00Z',
          updated_at: '2026-12-07T10:00:00Z',
        },
      ];

      const { renderer } = renderWithProviders(
        <PulseGoalsScreen
          activePulse={makePulse()}
          objectives={objectives}
          client={fakeClient}
        />,
      );

      expect(findByTestID(renderer.root, 'goals-tracking-dot')).toBeDefined();
      expect(findByTestID(renderer.root, 'goal-status-badge-obj-1')).toBeDefined();

      // Checkbox optimistic toggle fails -> rolls back to unchecked
      const checkbox = findByTestID(renderer.root, 'goal-checkbox-obj-1');
      expect(checkbox.props.accessibilityRole).toBe('checkbox');
      await TestRenderer.act(async () => {
        await checkbox.props.onPress();
      });
      expect(
        findByTestID(renderer.root, 'goal-checkbox-obj-1').props.accessibilityState.checked,
      ).toBe(false);

      // Second toggle succeeds
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'goal-checkbox-obj-1').props.onPress();
      });
      expect(
        findByTestID(renderer.root, 'goal-checkbox-obj-1').props.accessibilityState.checked,
      ).toBe(true);

      // Menu -> Check now
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'goal-menu-obj-1').props.onPress();
      });
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'goal-menu-check-now').props.onPress();
      });
      expect(checkNowSpy).toHaveBeenCalledWith('obj-1');

      // Menu -> Delete
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'goal-menu-obj-1').props.onPress();
      });
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'goal-menu-delete').props.onPress();
      });
      expect(deleteSpy).toHaveBeenCalledWith('obj-1');

      // Create goal by category (Saúde)
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'goal-category-health').props.onPress();
      });
      expect(findByTestID(renderer.root, 'goal-editor-sheet')).toBeDefined();
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'goal-editor-title-input').props.onChangeText(
          'Correr 5km 3x por semana',
        );
      });
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'goal-editor-save').props.onPress();
      });
      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          pulse_id: 'pulse-1',
          category: 'health',
          title: 'Correr 5km 3x por semana',
        }),
      );
      renderer.unmount();
    });
  });

  describe('PulseFilesScreen (Print 5 Files | Media)', () => {
    it('switches Files | Media, previews text (and 413), blocks Space preview, and promotes + uploads into Pulse conversation', async () => {
      const fetchPreviewSpy = jest
        .fn()
        .mockResolvedValueOnce({
          item_id: 'att_md1',
          filename: 'plano.md',
          media_type: 'text/markdown',
          content: '# Plano Técnico',
          truncated: false,
          bytes: 16,
        })
        .mockRejectedValueOnce(new OrinApiError('Too large', { status: 413 }));
      const uploadSpy = jest.fn(async () => ({
        upload_id: 'upl_new',
        filename: 'report.pdf',
        media_type: 'application/pdf',
        kind: 'document',
        bytes: 2048,
      }));
      const sendMsgSpy = jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-1',
      }));
      const downloadSpy = jest.fn(async () => ({
        uri: 'file:///mock/cache/orin-library/acct/att_pic1.jpg',
        status: 200,
      }));

      const fakeClient = {
        fetchLibraryTextPreview: fetchPreviewSpy,
        uploadFile: uploadSpy,
        sendPulseMessage: sendMsgSpy,
        downloadLibraryFileToCache: downloadSpy,
      } as unknown as OrinMobileClient;

      const filesItems: PulseLibraryItem[] = [
        {
          item_id: 'att_md1',
          kind: 'document',
          name: 'plano.md',
          extension: 'md',
          bytes: 512,
          previewable: true,
        },
        {
          item_id: 'proj_orin',
          kind: 'space',
          name: 'Orin Core',
          subtitle: 'Espaço do projeto',
          previewable: false,
        },
      ];
      const mediaItems: PulseLibraryItem[] = [
        {
          item_id: 'att_pic1',
          kind: 'image',
          name: 'apt.jpg',
          media_type: 'image/jpeg',
        },
      ];

      const onChangeSubTab = jest.fn();
      const onSendToChat = jest.fn();
      const { renderer } = renderWithProviders(
        <PulseFilesScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          filesItems={filesItems}
          mediaItems={mediaItems}
          activeSubTab="files"
          onChangeSubTab={onChangeSubTab}
          client={fakeClient}
          accountScope="acct-1"
          onSendToChat={onSendToChat}
        />,
      );

      // Preview markdown document
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'file-row-att_md1').props.onPress();
      });
      expect(fetchPreviewSpy).toHaveBeenCalledWith('pulse-1', 'att_md1');
      expect(findByTestID(renderer.root, 'file-text-preview-overlay')).toBeDefined();
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'file-text-preview-close').props.onPress();
      });

      // Space item menu only allows Send to Chat (no preview or download)
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'file-menu-proj_orin').props.onPress();
      });
      expect(queryByTestID(renderer.root, 'file-menu-preview')).toBeNull();
      expect(queryByTestID(renderer.root, 'file-menu-download')).toBeNull();
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'file-menu-send-chat').props.onPress();
      });
      expect(onSendToChat).toHaveBeenCalledTimes(1);

      // 413 error shows honest limit message
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'file-row-att_md1').props.onPress();
      });
      expect(findByTestID(renderer.root, 'file-text-preview-error')).toBeDefined();
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'file-text-preview-close').props.onPress();
      });

      // Switch to Media tab
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'files-segment-media').props.onPress();
      });
      expect(onChangeSubTab).toHaveBeenCalledWith('media');
      renderer.unmount();

      // Render Media sub-tab and test authenticated thumbnail + upload promotion
      const { renderer: mediaRenderer } = renderWithProviders(
        <PulseFilesScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          filesItems={filesItems}
          mediaItems={mediaItems}
          activeSubTab="media"
          onChangeSubTab={onChangeSubTab}
          client={fakeClient}
          accountScope="acct-1"
          uploadSignal={1}
          onSendToChat={onSendToChat}
        />,
      );
      await TestRenderer.act(async () => {
        await Promise.resolve();
      });
      expect(downloadSpy).toHaveBeenCalledWith('pulse-1', 'att_pic1', 'apt.jpg', {
        accountScope: 'acct-1',
      });

      // Upload sheet opened by uploadSignal=1 -> pick document -> upload + immediately sendPulseMessage
      await TestRenderer.act(async () => {
        await findByTestID(mediaRenderer.root, 'files-upload-document').props.onPress();
      });
      expect(DocumentPicker.getDocumentAsync).toHaveBeenCalledTimes(1);
      expect(uploadSpy).toHaveBeenCalledTimes(1);
      expect(sendMsgSpy).toHaveBeenCalledWith('conv-1', {
        message: '',
        attachments: ['upl_new'],
      });
      mediaRenderer.unmount();
    });
  });

  describe('PulseShell 5-tab navigation, keyboard dock hiding, HubDrawerOverlay & BackHandler', () => {
    it('navigates all 5 tabs with accessibility roles, opens HubDrawerOverlay, hides dock on keyboard in Chat', async () => {
      const keyboardHandlers: Record<string, () => void> = {};
      (Keyboard.addListener as jest.Mock).mockImplementation((event: string, cb: () => void) => {
        keyboardHandlers[event] = cb;
        return { remove: jest.fn() };
      });
      const backHandlers: (() => boolean)[] = [];
      (BackHandler.addEventListener as jest.Mock).mockImplementation(
        (_event: string, cb: () => boolean) => {
          backHandlers.push(cb);
          return { remove: jest.fn() };
        },
      );

      const originalFetch = globalThis.fetch;
      globalThis.fetch = jest.fn(async (input: string) => {
        if (input.includes('/v1/pulses/feed')) return makeJsonResponse({ items: [] });
        if (input.includes('/feed/instructions')) {
          return makeJsonResponse({
            pulse_id: 'pulse-1',
            feed_instructions: null,
            effective_feed_instructions: 'Instruções padrão',
            dismissed: false,
            updated_at: null,
          });
        }
        if (input.includes('/v1/pulses/objectives')) return makeJsonResponse({ items: [] });
        if (input.includes('/library')) return makeJsonResponse({ items: [] });
        if (input.includes('/v1/pulses')) return makeJsonResponse({ items: [makePulse()] });
        if (input.includes('/v1/conversations/')) {
          return makeJsonResponse({
            conversation_id: 'conv-1',
            messages: [],
            turns: [],
          });
        }
        if (input.includes('/v1/mobile/compatibility')) {
          return makeJsonResponse({
            min_apk_version: '1.0.0',
            latest_apk_version: '1.0.6',
            apk_download_url: null,
            sha256: null,
            supported_push_modes: ['direct_sse'],
            server_version: '1.0.6',
            server_id_hash: 'srv-muse',
          });
        }
        return makeJsonResponse({});
      }) as unknown as typeof fetch;

      try {
        const storage = new ProfileScopedStorage();
        const vault = new SecureAccountVault();
        const acc = makeAccount();
        storage.setJson('orin.registry.meta', 'accounts.list.v1', [acc]);
        storage.setString('orin.registry.meta', 'accounts.active.v1', acc.accountKey);
        await vault.saveTokens(acc.accountKey, {
          accessToken: 'tok-shell',
          refreshToken: 'ref-shell',
          accessExpiresAt: '2099-01-01T00:00:00Z',
          refreshExpiresAt: '2099-02-01T00:00:00Z',
          patToken: null,
          pushToken: null,
        });

        const { renderer, queryClient } = renderWithProviders(
          <PulseShell deepLinkUrl={null} onClearDeepLink={jest.fn()} />,
          { storage, vault },
        );

        await TestRenderer.act(async () => {
          await new Promise<void>((r) => setTimeout(r, 20));
        });

        // Unified header & 5 dock tabs with accessibilityRole="tab"
        expect(findByTestID(renderer.root, 'unified-pulse-header')).toBeDefined();
        for (const tabId of ['chat', 'feed', 'ideas', 'goals', 'files']) {
          const tab = findByTestID(renderer.root, `tab-${tabId}`);
          expect(tab.props.accessibilityRole).toBe('tab');
          expect(typeof tab.props.accessibilityLabel).toBe('string');
        }
        expect(findByTestID(renderer.root, 'tab-chat').props.accessibilityState.selected).toBe(true);

        // Keyboard opens on Chat -> FloatingBottomDock hides automatically
        TestRenderer.act(() => {
          keyboardHandlers.keyboardDidShow?.();
        });
        expect(queryByTestID(renderer.root, 'floating-bottom-dock')).toBeNull();
        TestRenderer.act(() => {
          keyboardHandlers.keyboardDidHide?.();
        });
        expect(queryByTestID(renderer.root, 'floating-bottom-dock')).not.toBeNull();

        // Navigate across all 5 tabs
        TestRenderer.act(() => {
          findByTestID(renderer.root, 'tab-feed').props.onPress();
        });
        expect(findByTestID(renderer.root, 'feed-screen-title')).toBeDefined();

        TestRenderer.act(() => {
          findByTestID(renderer.root, 'tab-ideas').props.onPress();
        });
        expect(findByTestID(renderer.root, 'ideas-screen-title')).toBeDefined();

        TestRenderer.act(() => {
          findByTestID(renderer.root, 'tab-goals').props.onPress();
        });
        expect(findByTestID(renderer.root, 'goals-screen-title')).toBeDefined();

        TestRenderer.act(() => {
          findByTestID(renderer.root, 'tab-files').props.onPress();
        });
        expect(findByTestID(renderer.root, 'files-segmented-control')).toBeDefined();

        // Open HubDrawerOverlay from `=` header button and close via Android BackHandler
        TestRenderer.act(() => {
          findByTestID(renderer.root, 'header-menu-button').props.onPress();
        });
        expect(findByTestID(renderer.root, 'hub-drawer-overlay')).toBeDefined();
        expect(renderer.root.findAll((n) => n.type === 'Modal')).toHaveLength(0);

        TestRenderer.act(() => {
          const latestBack = backHandlers[backHandlers.length - 1];
          latestBack?.();
        });
        expect(queryByTestID(renderer.root, 'hub-drawer-overlay')).toBeNull();

        await TestRenderer.act(async () => {
          await new Promise<void>((r) => setTimeout(r, 20));
          renderer.unmount();
          queryClient.clear();
        });
      } finally {
        globalThis.fetch = originalFetch;
      }
    });
  });

  describe('Red Team Loop 2 Fixes (P1-M1, P1-M2, P1-M3, P2-M1)', () => {
    it('P1-M1: Send to Chat on att_* downloads real file to cache, delivers real PendingAttachment to Chat, and handles download failure without opening Chat', async () => {
      const downloadSpy = jest
        .fn()
        .mockResolvedValueOnce({
          uri: 'file:///mock/cache/orin-library/acct-1/att_md1_plano.md',
          status: 200,
        })
        .mockRejectedValueOnce(new Error('network_down'))
        .mockResolvedValueOnce({
          uri: 'file:///mock/cache/orin-library/acct-1/att_pic1_apt.jpg',
          status: 200,
        })
        .mockResolvedValueOnce({
          uri: 'file:///mock/cache/orin-library/acct-1/att_pic1_apt.jpg',
          status: 200,
        });
      const uploadSpy = jest.fn(async () => ({
        upload_id: 'upl_real_1',
        filename: 'plano.md',
        media_type: 'text/markdown',
        kind: 'document',
        bytes: 512,
      }));
      const sendMsgSpy = jest.fn(async () => ({
        conversation_id: 'conv-1',
        turn_id: 'turn-real-1',
      }));

      const fakeClient = {
        downloadLibraryFileToCache: downloadSpy,
        uploadFile: uploadSpy,
        sendPulseMessage: sendMsgSpy,
      } as unknown as OrinMobileClient;

      const filesItems: PulseLibraryItem[] = [
        {
          item_id: 'att_md1',
          kind: 'document',
          name: 'plano.md',
          media_type: 'text/markdown',
          extension: 'md',
          bytes: 512,
          previewable: true,
        },
        {
          item_id: 'proj_orin',
          kind: 'space',
          name: 'Orin Core',
          subtitle: 'Espaço do projeto',
          previewable: false,
        },
      ];
      const mediaItems: PulseLibraryItem[] = [
        {
          item_id: 'att_pic1',
          kind: 'image',
          name: 'apt.jpg',
          media_type: 'image/jpeg',
          bytes: 4096,
        },
      ];

      const onSendToChat = jest.fn();
      const { renderer } = renderWithProviders(
        <PulseFilesScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          filesItems={filesItems}
          mediaItems={mediaItems}
          activeSubTab="files"
          onChangeSubTab={jest.fn()}
          client={fakeClient}
          accountScope="acct-1"
          onSendToChat={onSendToChat}
        />,
      );

      // 1. Success path for att_* document: downloads file & passes real PendingAttachment
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'file-menu-att_md1').props.onPress();
      });
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'file-menu-send-chat').props.onPress();
      });

      expect(downloadSpy).toHaveBeenCalledWith('pulse-1', 'att_md1', 'plano.md', {
        accountScope: 'acct-1',
      });
      expect(onSendToChat).toHaveBeenCalledTimes(1);
      const [promptArg, attachmentArg] = onSendToChat.mock.calls[0] as [
        string,
        PendingAttachment | undefined,
      ];
      expect(promptArg).toBe('');
      expect(attachmentArg).toEqual(
        expect.objectContaining({
          uri: 'file:///mock/cache/orin-library/acct-1/att_md1_plano.md',
          name: 'plano.md',
          mimeType: 'text/markdown',
          sizeBytes: 512,
        }),
      );

      // 2. Failure path for att_*: does NOT call onSendToChat and shows explicit error toast
      onSendToChat.mockClear();
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'file-menu-att_md1').props.onPress();
      });
      await TestRenderer.act(async () => {
        await findByTestID(renderer.root, 'file-menu-send-chat').props.onPress();
      });
      expect(onSendToChat).not.toHaveBeenCalled();
      expect(findByTestID(renderer.root, 'files-toast')).toBeDefined();

      // 3. Space item (proj_*): clearly labeled and opens chat with space context (no binary download)
      const callsBeforeSpace = downloadSpy.mock.calls.length;
      TestRenderer.act(() => {
        findByTestID(renderer.root, 'file-menu-proj_orin').props.onPress();
      });
      const spaceActionBtn = findByTestID(renderer.root, 'file-menu-send-chat');
      const spaceLabelNodes = spaceActionBtn.findAll(
        (n) => typeof n.children?.[0] === 'string' && n.children[0].includes('espaço'),
      );
      expect(spaceLabelNodes.length).toBeGreaterThan(0);
      await TestRenderer.act(async () => {
        await spaceActionBtn.props.onPress();
      });
      expect(downloadSpy.mock.calls.length).toBe(callsBeforeSpace);
      expect(onSendToChat).toHaveBeenCalledWith(
        expect.stringContaining('Orin Core'),
      );
      renderer.unmount();

      // 4. Media preview "Send to Chat" also downloads real file and delivers PendingAttachment
      onSendToChat.mockClear();
      const { renderer: mediaRenderer } = renderWithProviders(
        <PulseFilesScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          filesItems={filesItems}
          mediaItems={mediaItems}
          activeSubTab="media"
          onChangeSubTab={jest.fn()}
          client={fakeClient}
          accountScope="acct-1"
          onSendToChat={onSendToChat}
        />,
      );
      await TestRenderer.act(async () => {
        await Promise.resolve();
      });
      TestRenderer.act(() => {
        findByTestID(mediaRenderer.root, 'media-tile-att_pic1').props.onPress();
      });
      await TestRenderer.act(async () => {
        await findByTestID(mediaRenderer.root, 'media-preview-send-chat').props.onPress();
      });
      expect(onSendToChat).toHaveBeenCalledWith(
        '',
        expect.objectContaining({
          uri: 'file:///mock/cache/orin-library/acct-1/att_pic1_apt.jpg',
          name: 'apt.jpg',
          mimeType: 'image/jpeg',
        }),
      );
      mediaRenderer.unmount();

      // 5. Delivering the real PendingAttachment to PulseChatScreen renders chip & uploads real file on send
      const consumedSpy = jest.fn();
      const { renderer: chatRenderer } = renderWithProviders(
        <PulseChatScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          messages={[]}
          client={fakeClient}
          initialAttachment={attachmentArg ?? null}
          onInitialAttachmentConsumed={consumedSpy}
          onOpenVoice={jest.fn()}
        />,
      );
      expect(consumedSpy).toHaveBeenCalledTimes(1);
      expect(
        findByTestID(chatRenderer.root, `chat-attachment-chip-${attachmentArg!.id}`),
      ).toBeDefined();
      await TestRenderer.act(async () => {
        await findByTestID(chatRenderer.root, 'chat-send-button').props.onPress();
      });
      expect(uploadSpy).toHaveBeenCalledWith({
        uri: 'file:///mock/cache/orin-library/acct-1/att_md1_plano.md',
        name: 'plano.md',
        mimeType: 'text/markdown',
      });
      expect(sendMsgSpy).toHaveBeenCalledWith('conv-1', {
        message: '',
        attachments: ['upl_real_1'],
      });
      chatRenderer.unmount();
    });

    it('P1-M2: blocks concurrent clicks on the same goal while in flight and reconciles subsequent server updates via objectives prop', async () => {
      let resolveUpdate!: (val: PulseObjective) => void;
      const updateSpy = jest.fn(
        () =>
          new Promise<PulseObjective>((resolve) => {
            resolveUpdate = resolve;
          }),
      );
      const fakeClient = {
        updateObjective: updateSpy,
      } as unknown as OrinMobileClient;

      const baseGoal: PulseObjective = {
        objective_id: 'obj-race-1',
        user_id: 'user-1',
        pulse_id: 'pulse-1',
        project_id: null,
        title: 'Revisar pipeline de deploy',
        description: 'Checar CI diariamente',
        source_kind: 'user',
        status: 'active',
        priority: 'high',
        horizon: 'short_term',
        autonomy_override: null,
        freshness_score: 0.9,
        target_date: null,
        category: 'career',
        cadence_minutes: 360,
        last_check_status: null,
        last_check_summary: null,
        next_check_at: null,
        created_at: '2026-12-07T10:00:00Z',
        updated_at: '2026-12-07T10:00:00Z',
      };

      const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
      const storage = new ProfileScopedStorage();
      const vault = new SecureAccountVault();
      const wrap = (objs: readonly PulseObjective[]) => (
        <QueryClientProvider client={queryClient}>
          <I18nProvider initialLocale="pt-BR">
            <ThemeProvider initialMode="dark">
              <AccountsProvider
                queryClient={queryClient}
                storage={storage}
                vault={vault}
                enablePresenceHeartbeat={false}
              >
                <PulseGoalsScreen
                  activePulse={makePulse()}
                  objectives={objs}
                  client={fakeClient}
                />
              </AccountsProvider>
            </ThemeProvider>
          </I18nProvider>
        </QueryClientProvider>
      );

      let renderer!: ReturnType<typeof TestRenderer.create>;
      TestRenderer.act(() => {
        renderer = TestRenderer.create(wrap([baseGoal]));
      });

      // Trigger first click (in flight) and immediately attempt a concurrent second click
      TestRenderer.act(() => {
        void findByTestID(renderer.root, 'goal-checkbox-obj-race-1').props.onPress();
      });
      const inFlightCheckbox = findByTestID(renderer.root, 'goal-checkbox-obj-race-1');
      expect(inFlightCheckbox.props.disabled).toBe(true);
      expect(inFlightCheckbox.props.accessibilityState.checked).toBe(true);

      TestRenderer.act(() => {
        void findByTestID(renderer.root, 'goal-checkbox-obj-race-1').props.onPress();
      });
      expect(updateSpy).toHaveBeenCalledTimes(1);

      // Server resolves with completed status
      await TestRenderer.act(async () => {
        resolveUpdate({ ...baseGoal, status: 'completed' });
        await Promise.resolve();
      });
      const completedCheckbox = findByTestID(renderer.root, 'goal-checkbox-obj-race-1');
      expect(completedCheckbox.props.disabled).toBe(false);
      expect(completedCheckbox.props.accessibilityState.checked).toBe(true);

      // Subsequent server update via `objectives` prop changes status back to `active` -> must NOT be masked by stale optimisticStatus
      TestRenderer.act(() => {
        renderer.update(wrap([{ ...baseGoal, status: 'active' }]));
      });
      expect(
        findByTestID(renderer.root, 'goal-checkbox-obj-race-1').props.accessibilityState.checked,
      ).toBe(false);

      renderer.unmount();
      queryClient.clear();
    });

    it('P1-M3: renders ZERO Skia Canvas nodes inside list items across Chat (with LinkedContextCard + ProactiveActionBlock + LinkPreviewCard), Feed, Ideas, Goals, and Files', () => {
      const chatMessages: ConversationMessage[] = [
        {
          message_id: 'msg-rich-1',
          role: 'assistant',
          content: 'Encontrei uma atualização relevante para você.',
          created_at: '2026-12-07T10:00:00Z',
          metadata: {
            linked_context: {
              id: 'ctx-1',
              title: 'Sessão de arquitetura',
              branch: 'feat/mobile-v2',
              relative_time: '2m',
            },
            link_previews: [
              {
                url: 'https://example.com/artigo',
                domain: 'example.com',
                title: 'Guia de arquitetura',
                description: 'Resumo seguro',
              },
            ],
            proactive_actions: {
              action_group_id: 'grp-1',
              initiative_id: 'init-1',
              prompt: 'Aplicar recomendação?',
              options: [
                { id: 'approve', label: 'Aprovar', decision: 'approve', style: 'primary' },
              ],
            },
          },
        },
      ];

      const { renderer: chatR } = renderWithProviders(
        <PulseChatScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          messages={chatMessages}
          client={null}
          hideHeader
          onOpenVoice={jest.fn()}
        />,
      );
      const chatList = findByTestID(chatR.root, 'chat-message-list');
      expect(findByTestID(chatList, 'linked-context-card')).toBeDefined();
      expect(findByTestID(chatList, 'proactive-action-group-grp-1')).toBeDefined();
      expect(findByTestID(chatList, 'chat-link-preview-0')).toBeDefined();
      expect(countSkiaCanvasNodes(chatList)).toBe(0);
      chatR.unmount();

      const feedInit: PulseInitiative = {
        initiative_id: 'init-feed-1',
        pulse_id: 'pulse-1',
        kind: 'discovery',
        title: 'Resumo da semana',
        summary_markdown: 'Destaques técnicos.',
        urgency: 'normal',
        state: 'ready',
        tainted: false,
        metadata: {
          link_previews: [
            {
              url: 'https://example.com/news',
              domain: 'example.com',
              title: 'Notícia verificada',
            },
          ],
        },
        created_at: '2026-12-07T10:00:00Z',
        updated_at: '2026-12-07T10:00:00Z',
      };
      const { renderer: feedR } = renderWithProviders(
        <PulseFeedScreen
          activePulse={makePulse()}
          initiatives={[feedInit]}
          client={null}
          hideHeader
          onDiscussInitiative={jest.fn()}
          onStarterPrompt={jest.fn()}
        />,
      );
      expect(countSkiaCanvasNodes(findByTestID(feedR.root, 'pulse-feed-list'))).toBe(0);
      feedR.unmount();

      const { renderer: ideasR } = renderWithProviders(
        <PulseIdeasScreen
          activePulse={makePulse()}
          ideas={[feedInit]}
          client={null}
          onDiscussIdea={jest.fn()}
        />,
      );
      expect(countSkiaCanvasNodes(findByTestID(ideasR.root, 'pulse-ideas-list'))).toBe(0);
      ideasR.unmount();

      const sampleGoal: PulseObjective = {
        objective_id: 'obj-skia-1',
        user_id: 'user-1',
        pulse_id: 'pulse-1',
        project_id: null,
        title: 'Meta sem Skia',
        description: '',
        source_kind: 'user',
        status: 'active',
        priority: 'medium',
        horizon: 'short_term',
        autonomy_override: null,
        freshness_score: 0.5,
        target_date: null,
        category: 'custom',
        cadence_minutes: 360,
        created_at: '2026-12-07T10:00:00Z',
        updated_at: '2026-12-07T10:00:00Z',
      };
      const { renderer: goalsR } = renderWithProviders(
        <PulseGoalsScreen
          activePulse={makePulse()}
          objectives={[sampleGoal]}
          client={null}
        />,
      );
      expect(countSkiaCanvasNodes(findByTestID(goalsR.root, 'pulse-goals-list'))).toBe(0);
      goalsR.unmount();

      const fileItem: PulseLibraryItem = {
        item_id: 'att_skia_1',
        kind: 'document',
        name: 'spec.md',
        extension: 'md',
      };
      const mediaItem: PulseLibraryItem = {
        item_id: 'att_skia_img',
        kind: 'image',
        name: 'foto.png',
        media_type: 'image/png',
      };
      const { renderer: filesR } = renderWithProviders(
        <PulseFilesScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          filesItems={[fileItem]}
          mediaItems={[mediaItem]}
          activeSubTab="files"
          onChangeSubTab={jest.fn()}
          client={null}
          onSendToChat={jest.fn()}
        />,
      );
      expect(countSkiaCanvasNodes(findByTestID(filesR.root, 'pulse-files-list'))).toBe(0);
      filesR.unmount();

      const { renderer: mediaR } = renderWithProviders(
        <PulseFilesScreen
          activePulse={makePulse()}
          conversationId="conv-1"
          filesItems={[fileItem]}
          mediaItems={[mediaItem]}
          activeSubTab="media"
          onChangeSubTab={jest.fn()}
          client={null}
          onSendToChat={jest.fn()}
        />,
      );
      expect(countSkiaCanvasNodes(findByTestID(mediaR.root, 'pulse-media-grid'))).toBe(0);
      mediaR.unmount();
    });

    it('P2-M1: keeps live SSE stream connected for real-time sync even when pushMode is disabled, without firing local notifications', async () => {
      let capturedOnEvent: ((accountKey: string, frame: SseFrame) => void) | undefined;
      const startStreamSpy = jest
        .spyOn(PushNotificationService.prototype, 'startDirectStream')
        .mockImplementation((_account, _client, opts) => {
          if (typeof opts === 'function') {
            capturedOnEvent = opts;
          } else {
            capturedOnEvent = opts?.onEvent;
          }
        });
      const stopStreamSpy = jest
        .spyOn(PushNotificationService.prototype, 'stopDirectStream')
        .mockImplementation(() => undefined);

      let feedFetchCount = 0;
      const originalFetch = globalThis.fetch;
      globalThis.fetch = jest.fn(async (input: string) => {
        if (input.includes('/v1/pulses/feed')) {
          feedFetchCount += 1;
          return makeJsonResponse({ items: [] });
        }
        if (input.includes('/v1/pulses')) return makeJsonResponse({ items: [makePulse()] });
        if (input.includes('/v1/conversations/')) {
          return makeJsonResponse({ conversation_id: 'conv-1', messages: [], turns: [] });
        }
        if (input.includes('/v1/mobile/compatibility')) {
          return makeJsonResponse({
            min_apk_version: '1.0.0',
            latest_apk_version: '1.0.6',
            apk_download_url: null,
            sha256: null,
            supported_push_modes: ['direct_sse'],
            server_version: '1.0.6',
            server_id_hash: 'srv-muse',
          });
        }
        return makeJsonResponse({});
      }) as unknown as typeof fetch;

      try {
        const storage = new ProfileScopedStorage();
        const vault = new SecureAccountVault();
        const acc = makeAccount({ pushMode: 'disabled' });
        storage.setJson('orin.registry.meta', 'accounts.list.v1', [acc]);
        storage.setString('orin.registry.meta', 'accounts.active.v1', acc.accountKey);
        await vault.saveTokens(acc.accountKey, {
          accessToken: 'tok-sse-disabled',
          refreshToken: 'ref-sse-disabled',
          accessExpiresAt: '2099-01-01T00:00:00Z',
          refreshExpiresAt: '2099-02-01T00:00:00Z',
          patToken: null,
          pushToken: null,
        });

        const { renderer, queryClient } = renderWithProviders(
          <PulseShell deepLinkUrl={null} onClearDeepLink={jest.fn()} />,
          { storage, vault },
        );

        await TestRenderer.act(async () => {
          await new Promise<void>((r) => setTimeout(r, 25));
        });

        expect(startStreamSpy).toHaveBeenCalledTimes(1);
        expect(capturedOnEvent).toBeDefined();

        const feedCountBeforeEvent = feedFetchCount;
        (Notifications.scheduleNotificationAsync as jest.Mock).mockClear();

        // Simulate incoming SSE event while pushMode === 'disabled'
        await TestRenderer.act(async () => {
          capturedOnEvent?.(acc.accountKey, {
            id: 'sse-ev-1',
            event: 'pulse.initiative.created',
            data: '{}',
            parsedData: {
              kind: 'pulse.initiative.created',
              pulse_id: 'pulse-1',
              payload: {
                initiative_id: 'init-sse-1',
                title: 'Nova descoberta',
                summary: 'Sincronizada em tempo real.',
                urgency: 'immediate',
                state: 'ready',
              },
            },
          });
          await new Promise<void>((r) => setTimeout(r, 25));
        });

        // Queries were invalidated/refetched for real-time sync...
        expect(feedFetchCount).toBeGreaterThan(feedCountBeforeEvent);
        // ...and ZERO local push notifications were scheduled!
        expect(Notifications.scheduleNotificationAsync).not.toHaveBeenCalled();

        await TestRenderer.act(async () => {
          renderer.unmount();
          queryClient.clear();
        });
      } finally {
        startStreamSpy.mockRestore();
        stopStreamSpy.mockRestore();
        globalThis.fetch = originalFetch;
      }
    });
  });
});
