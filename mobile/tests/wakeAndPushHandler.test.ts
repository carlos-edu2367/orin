import { OrinMobileClient } from '../src/api/OrinMobileClient';
import type { MobileNotificationDetail } from '../src/api/types';
import { ANDROID_CHANNELS } from '../src/push/channels';
import { PushNotificationService } from '../src/push/PushNotificationService';
import { handleIncomingWake, validateWakePayload } from '../src/push/wakeHandler';
import { ProfileScopedStorage } from '../src/storage/ProfileScopedStorage';
import { SecureAccountVault } from '../src/storage/SecureAccountVault';
import { buildAccountKey, type StoredAccount } from '../src/storage/types';
import {
  dismissedNotificationIds,
  scheduledNotifications,
} from './__mocks__/expo-notifications';

function makeAccount(
  serverId: string,
  userId: string,
  serverIdHash: string,
  uiLocale: 'en' | 'pt-BR' = 'en',
): StoredAccount {
  return {
    accountKey: buildAccountKey(serverId, userId),
    serverId,
    serverUrl: `https://${serverId}.orin.dev`,
    serverIdHash,
    userId,
    username: userId,
    displayName: userId,
    role: 'member',
    authKind: 'device',
    deviceId: `dev_${serverId}_${userId}`,
    uiLocale,
    preferredLanguage: 'auto',
    pushMode: 'relay',
    pushUrgencyPolicy: 'all',
    online: true,
    pendingCount: 0,
    addedAt: '2026-12-04T00:00:00Z',
  };
}

describe('Zero-Knowledge WakePayload & PushNotificationService', () => {
  const hashHome = '11111111111111111111111111111111';
  const hashWork = '22222222222222222222222222222222';

  const accHome = makeAccount('home', 'carlos', hashHome, 'pt-BR');
  const accWork = makeAccount('work', 'carlos', hashWork, 'en');

  it('rejects wake payloads with missing or extra PII fields', () => {
    expect(
      validateWakePayload({
        protocol_version: 1,
        server_id_hash: hashHome,
        event_id: 'ev_1',
        urgency: 'immediate',
        kind: 'wake',
        sent_at: '2026-12-04T21:00:00Z',
        title: 'LEAKED PII',
      }),
    ).toBeNull();

    expect(
      validateWakePayload({
        protocol_version: 1,
        server_id_hash: hashHome,
        event_id: 'ev_1',
        urgency: 'immediate',
        kind: 'wake',
        sent_at: '2026-12-04T21:00:00Z',
      }),
    ).not.toBeNull();
  });

  it('routes wakes strictly by server_id_hash, fetches real detail from VPS, and drops unknown hashes', async () => {
    const fetchedByAccount: string[] = [];
    const detail: MobileNotificationDetail = {
      event_id: 'ev_approval_42',
      delivery_id: 'del_42',
      pulse_id: 'pulse_1',
      pulse_name: 'Luna',
      initiative_id: 'init_42',
      title: 'Send weekly summary?',
      summary: 'Ready to share notes with your team.',
      urgency: 'immediate',
      tainted: true,
      actions: ['approve', 'reject', 'snooze', 'open'],
      status: 'sent',
      resolved_via: null,
      created_at: '2026-12-04T21:00:00Z',
    };

    const getClientForAccount = (account: StoredAccount) => ({
      getNotificationDetail: async (eventId: string) => {
        fetchedByAccount.push(`${account.accountKey}:${eventId}`);
        return detail;
      },
    });

    // Unknown server_id_hash must be dropped without any VPS call
    const dropped = await handleIncomingWake(
      {
        protocol_version: 1,
        server_id_hash: 'ffffffffffffffffffffffffffffffff',
        event_id: 'ev_unknown',
        urgency: 'normal',
        kind: 'wake',
        sent_at: '2026-12-04T21:00:00Z',
      },
      { accounts: [accHome, accWork], getClientForAccount },
    );
    expect(dropped.status).toBe('dropped_unknown_server');
    expect(fetchedByAccount).toHaveLength(0);

    // Matching server_id_hash routes strictly to accHome (pt-BR)
    const displayed = await handleIncomingWake(
      {
        protocol_version: 1,
        server_id_hash: hashHome,
        event_id: 'ev_approval_42',
        urgency: 'immediate',
        kind: 'wake',
        sent_at: '2026-12-04T21:00:00Z',
      },
      { accounts: [accHome, accWork], getClientForAccount },
    );

    expect(displayed.status).toBe('displayed');
    if (displayed.status === 'displayed') {
      expect(displayed.accountKey).toBe(accHome.accountKey);
      expect(displayed.channelId).toBe(ANDROID_CHANNELS.APPROVALS);
    }
    expect(fetchedByAccount).toEqual([`${accHome.accountKey}:ev_approval_42`]);
    expect(scheduledNotifications).toHaveLength(1);
    const notif = scheduledNotifications[0] as {
      identifier: string;
      content: { title: string; body: string };
      trigger: { channelId: string };
    };
    expect(notif.identifier).toBe('ev_approval_42');
    expect(notif.trigger.channelId).toBe(ANDROID_CHANNELS.APPROVALS);
    // Localized PT-BR taint notice included
    expect(notif.content.body).toContain('Revisão de conteúdo externo necessária');
  });

  it('cancels local notification silently on kind === "dismiss" without fetching from VPS', async () => {
    const fetchSpy = jest.fn();
    const res = await handleIncomingWake(
      {
        protocol_version: 1,
        server_id_hash: hashWork,
        event_id: 'ev_resolved_elsewhere',
        urgency: 'normal',
        kind: 'dismiss',
        sent_at: '2026-12-04T21:05:00Z',
      },
      {
        accounts: [accHome, accWork],
        getClientForAccount: () => ({ getNotificationDetail: fetchSpy }),
      },
    );

    expect(res).toEqual({
      status: 'dismissed',
      accountKey: accWork.accountKey,
      eventId: 'ev_resolved_elsewhere',
    });
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(dismissedNotificationIds).toEqual(['ev_resolved_elsewhere']);
  });

  it('executes background approve/snooze/reject and reply (via conversation/ensure + cache)', async () => {
    const vault = new SecureAccountVault();
    const storage = new ProfileScopedStorage();

    const apiCalls: { url: string; body: unknown }[] = [];
    const fakeClient = new OrinMobileClient({
      serverUrl: accWork.serverUrl,
      getTokens: async () => ({
        accessToken: 'acc_work',
        refreshToken: 'ref_work',
        accessExpiresAt: '2026-12-10T00:00:00Z',
        refreshExpiresAt: '2027-01-01T00:00:00Z',
        patToken: null,
        pushToken: null,
      }),
      fetchImpl: async (url: string, init?: RequestInit) => {
        const parsedBody = init?.body ? JSON.parse(String(init.body)) : null;
        apiCalls.push({ url, body: parsedBody });
        if (url.endsWith('/conversation/ensure')) {
          return {
            ok: true,
            status: 200,
            statusText: 'OK',
            json: async () => ({ conversation_id: 'conv_pulse_7', pulse_id: 'pulse_7' }),
          } as Response;
        }
        return {
          ok: true,
          status: 200,
          statusText: 'OK',
          json: async () => ({ ok: true }),
        } as Response;
      },
      nowMs: () => Date.parse('2026-12-04T12:00:00Z'),
    });

    const service = new PushNotificationService({
      vault,
      storage,
      getAccounts: () => [accHome, accWork],
      getClientForAccount: () => fakeClient,
    });

    const approveRes = await service.handleNotificationAction({
      actionId: 'approve',
      accountKey: accWork.accountKey,
      initiativeId: 'init_10',
    });
    expect(approveRes).toEqual({
      status: 'decided',
      decision: 'approve',
      initiativeId: 'init_10',
    });

    await service.handleNotificationAction({
      actionId: 'snooze',
      accountKey: accWork.accountKey,
      initiativeId: 'init_11',
      snoozeMinutes: 120,
    });

    await service.handleNotificationAction({
      actionId: 'reject',
      accountKey: accWork.accountKey,
      initiativeId: 'init_12',
    });

    // First reply calls /v1/pulses/pulse_7/conversation/ensure then /v1/conversations/conv_pulse_7/messages
    const reply1 = await service.handleNotificationAction({
      actionId: 'reply',
      accountKey: accWork.accountKey,
      pulseId: 'pulse_7',
      userText: 'Sounds great, go ahead!',
    });
    expect(reply1).toEqual({
      status: 'replied',
      pulseId: 'pulse_7',
      conversationId: 'conv_pulse_7',
    });

    // Second reply reuses cached conversation_id without calling /conversation/ensure again
    await service.handleNotificationAction({
      actionId: 'reply',
      accountKey: accWork.accountKey,
      pulseId: 'pulse_7',
      userText: 'Also notify me when done.',
    });

    const ensureCalls = apiCalls.filter((c) => c.url.endsWith('/v1/pulses/pulse_7/conversation/ensure'));
    expect(ensureCalls).toHaveLength(1);

    const msgCalls = apiCalls.filter((c) => c.url.endsWith('/v1/conversations/conv_pulse_7/messages'));
    expect(msgCalls).toHaveLength(2);
    expect(msgCalls[0].body).toEqual({
      message: 'Sounds great, go ahead!',
      code_mode: 'pulse',
    });

    const decCalls = apiCalls.filter((c) => c.url.includes('/decision'));
    expect(decCalls.map((c) => c.body)).toEqual([
      { decision: 'approve', resolved_via: 'android' },
      { decision: 'snooze', resolved_via: 'android', snooze_minutes: 120 },
      { decision: 'reject', resolved_via: 'android' },
    ]);
  });

  it('presents and dismisses local notifications from Direct SSE pulse.initiative.created & notification.dismiss frames', async () => {
    const vault = new SecureAccountVault();
    const storage = new ProfileScopedStorage();
    const scheduled: Array<Record<string, unknown>> = [];
    const dismissed: string[] = [];

    const service = new PushNotificationService({
      vault,
      storage,
      getAccounts: () => [accHome],
      getClientForAccount: () => ({} as OrinMobileClient),
      presenter: {
        scheduleNotificationAsync: async (req) => {
          scheduled.push(req as unknown as Record<string, unknown>);
          return req.identifier;
        },
        dismissNotificationAsync: async (id) => {
          dismissed.push(id);
        },
      },
    });

    const displayed = await service.presentDirectStreamEvent(accHome, {
      id: 'pulse:77',
      event: 'pulse.initiative.created',
      data: '{}',
      parsedData: {
        kind: 'pulse.initiative.created',
        pulse_id: 'pls_1',
        payload: {
          initiative_id: 'init_upd_1',
          kind: 'discovery',
          state: 'ready',
          urgency: 'immediate',
          tainted: false,
          pulse_name: 'Nova',
          title: 'Atualização do Orin v1.0.2 pronta',
          summary: 'Reinicie o Orin Desktop para aplicar a nova versão.',
        },
      },
    });

    expect(displayed).toBe(true);
    expect(scheduled).toHaveLength(1);
    expect(scheduled[0]).toMatchObject({
      identifier: 'init_upd_1',
      content: {
        title: 'Nova: Atualização do Orin v1.0.2 pronta',
        body: 'Reinicie o Orin Desktop para aplicar a nova versão.',
        data: {
          accountKey: accHome.accountKey,
          initiativeId: 'init_upd_1',
          pulseId: 'pls_1',
        },
      },
    });

    const cleared = await service.presentDirectStreamEvent(accHome, {
      id: 'pulse:78',
      event: 'notification.dismiss',
      data: '{}',
      parsedData: {
        kind: 'notification.dismiss',
        payload: {
          initiative_id: 'init_upd_1',
        },
      },
    });

    expect(cleared).toBe(true);
    expect(dismissed).toEqual(['init_upd_1']);
  });

  it('prefers proactive_message body and suppresses quiet-hours digest items on Direct SSE', async () => {
    const vault = new SecureAccountVault();
    const storage = new ProfileScopedStorage();
    const scheduled: Array<Record<string, unknown>> = [];

    const service = new PushNotificationService({
      vault,
      storage,
      getAccounts: () => [accHome],
      getClientForAccount: () => ({} as OrinMobileClient),
      presenter: {
        scheduleNotificationAsync: async (req) => {
          scheduled.push(req as unknown as Record<string, unknown>);
          return req.identifier;
        },
        dismissNotificationAsync: async () => undefined,
      },
    });

    // Quiet-hours queued digest (not daily_digest) must NOT trigger an immediate local notification
    const quietShown = await service.presentDirectStreamEvent(accHome, {
      id: 'pulse:79',
      event: 'pulse.initiative.created',
      data: '{}',
      parsedData: {
        kind: 'pulse.initiative.created',
        pulse_id: 'pls_1',
        payload: {
          initiative_id: 'init_quiet_1',
          kind: 'proposal',
          state: 'ready',
          urgency: 'digest',
          tainted: false,
          pulse_name: 'Nova',
          title: 'Revisar orçamento',
          proactive_message: 'Vi sua nota sobre orçamento.',
        },
      },
    });
    expect(quietShown).toBe(false);
    expect(scheduled).toHaveLength(0);

    // Normal proactive opportunity prefers natural proactive_message over summary
    const shown = await service.presentDirectStreamEvent(accHome, {
      id: 'pulse:80',
      event: 'pulse.initiative.created',
      data: '{}',
      parsedData: {
        kind: 'pulse.initiative.created',
        pulse_id: 'pls_1',
        payload: {
          initiative_id: 'init_dots_1',
          kind: 'proposal',
          state: 'ready',
          urgency: 'normal',
          tainted: false,
          pulse_name: 'Nova',
          title: 'Validar OAuth',
          summary: 'Resumo curto.',
          proactive_message: 'Vi que você mexeu no OAuth — quer que eu rode os testes agora?',
        },
      },
    });
    expect(shown).toBe(true);
    expect(scheduled).toHaveLength(1);
    expect(scheduled[0]).toMatchObject({
      identifier: 'init_dots_1',
      content: {
        body: 'Vi que você mexeu no OAuth — quer que eu rode os testes agora?',
      },
    });
  });
});
