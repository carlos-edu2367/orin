import { MobileStreamClient, type SseFrame } from '../api/mobileStreamClient';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { RegisterPushResponse } from '../api/types';
import type { ProfileScopedStorage } from '../storage/ProfileScopedStorage';
import type { SecureAccountVault } from '../storage/SecureAccountVault';
import type { PushMode, PushUrgencyPolicy, StoredAccount } from '../storage/types';
import {
  NOTIFICATION_ACTION_IDS,
  registerAndroidChannelsAndCategories,
  type NotificationActionId,
  type NotificationChannelRegistrar,
} from './channels';
import {
  handleIncomingWake,
  type LocalNotificationPresenter,
  type WakeHandleResult,
} from './wakeHandler';

const PULSE_CONVERSATION_CACHE_PREFIX = 'pulse.primary_conversation.';

export interface ConfigurePushModeInput {
  readonly account: StoredAccount;
  readonly client: OrinMobileClient;
  readonly pushMode: PushMode;
  readonly pushToken?: string | null;
  readonly pushEndpointUrl?: string | null;
  readonly pushUrgencyPolicy?: PushUrgencyPolicy;
  readonly onServerIdHashUpdated?: (accountKey: string, serverIdHash: string) => void;
  readonly onDirectStreamEvent?: (accountKey: string, frame: SseFrame) => void;
}

export interface NotificationActionPayload {
  readonly actionId: NotificationActionId | string;
  readonly accountKey: string;
  readonly eventId?: string | null;
  readonly pulseId?: string | null;
  readonly initiativeId?: string | null;
  readonly userText?: string | null;
  readonly snoozeMinutes?: number;
}

export type NotificationActionResult =
  | { readonly status: 'decided'; readonly decision: 'approve' | 'snooze' | 'reject'; readonly initiativeId: string }
  | { readonly status: 'replied'; readonly pulseId: string; readonly conversationId: string }
  | { readonly status: 'ignored'; readonly reason: string };

export interface PushServiceDeps {
  readonly vault: SecureAccountVault;
  readonly storage: ProfileScopedStorage;
  readonly getAccounts: () => readonly StoredAccount[];
  readonly getClientForAccount: (account: StoredAccount) => OrinMobileClient;
  readonly presenter?: LocalNotificationPresenter;
  readonly channelRegistrar?: NotificationChannelRegistrar;
}

/**
 * Orchestrates Zero-Knowledge Dual-Mode Push (`relay`, `unified_push`, `direct_sse`, `disabled`)
 * and executes background Android notification actions (`approve`, `snooze`, `reject`, `reply`).
 */
export class PushNotificationService {
  private readonly deps: PushServiceDeps;
  private readonly directStreams = new Map<string, MobileStreamClient>();

  constructor(deps: PushServiceDeps) {
    this.deps = deps;
  }

  async initializeChannels(account: StoredAccount): Promise<void> {
    await registerAndroidChannelsAndCategories(account.uiLocale, this.deps.channelRegistrar);
  }

  async configurePushMode(input: ConfigurePushModeInput): Promise<RegisterPushResponse> {
    const { account, client, pushMode } = input;

    if (pushMode === 'relay' && input.pushToken) {
      await this.deps.vault.updateTokens(account.accountKey, {
        pushToken: input.pushToken,
      });
    }

    const response = await client.registerPush({
      device_id: account.deviceId ?? undefined,
      push_mode: pushMode,
      push_token: pushMode === 'relay' ? input.pushToken ?? null : null,
      push_endpoint_url: pushMode === 'unified_push' ? input.pushEndpointUrl ?? null : null,
      push_urgency_policy: input.pushUrgencyPolicy ?? account.pushUrgencyPolicy,
      push_locale: account.uiLocale,
    });

    if (response.server_id_hash) {
      input.onServerIdHashUpdated?.(account.accountKey, response.server_id_hash);
    }

    if (pushMode === 'direct_sse') {
      this.startDirectStream(account, client, { onEvent: input.onDirectStreamEvent });
    } else {
      this.stopDirectStream(account.accountKey);
    }

    return response;
  }

  startDirectStream(
    account: StoredAccount,
    client: OrinMobileClient,
    onEventOrOptions?:
      | ((accountKey: string, frame: SseFrame) => void)
      | { readonly onEvent?: (accountKey: string, frame: SseFrame) => void },
  ): void {
    const onEvent =
      typeof onEventOrOptions === 'function' ? onEventOrOptions : onEventOrOptions?.onEvent;
    this.stopDirectStream(account.accountKey);
    const stream = new MobileStreamClient({
      client,
      onEvent: (frame) => {
        onEvent?.(account.accountKey, frame);
      },
    });
    this.directStreams.set(account.accountKey, stream);
    stream.start();
  }

  stopDirectStream(accountKey: string): void {
    const existing = this.directStreams.get(accountKey);
    if (existing) {
      existing.stop();
      this.directStreams.delete(accountKey);
    }
  }

  stopAllDirectStreams(): void {
    for (const stream of this.directStreams.values()) {
      stream.stop();
    }
    this.directStreams.clear();
  }

  cachePulseConversationId(accountKey: string, pulseId: string, conversationId: string): void {
    if (!pulseId.trim() || !conversationId.trim()) return;
    this.deps.storage.setString(
      accountKey,
      `${PULSE_CONVERSATION_CACHE_PREFIX}${pulseId.trim()}`,
      conversationId.trim(),
    );
  }

  getCachedPulseConversationId(accountKey: string, pulseId: string): string | null {
    if (!pulseId.trim()) return null;
    return this.deps.storage.getString(
      accountKey,
      `${PULSE_CONVERSATION_CACHE_PREFIX}${pulseId.trim()}`,
    );
  }

  async processWakePayload(rawPayload: unknown): Promise<WakeHandleResult> {
    return handleIncomingWake(rawPayload, {
      accounts: this.deps.getAccounts(),
      getClientForAccount: (account) => this.deps.getClientForAccount(account),
      presenter: this.deps.presenter,
    });
  }

  /**
   * Executes Android notification quick actions (`approve`, `snooze`, `reject`, `reply`).
   * For `reply` (`m3`), resolves `conversation_id` from per-account MMKV cache or calls
   * `POST /v1/pulses/{pulse_id}/conversation/ensure` before calling `sendPulseMessage`.
   */
  async handleNotificationAction(
    payload: NotificationActionPayload,
  ): Promise<NotificationActionResult> {
    const account = this.deps.getAccounts().find((item) => item.accountKey === payload.accountKey);
    if (!account) {
      return { status: 'ignored', reason: 'account_not_found' };
    }

    const client = this.deps.getClientForAccount(account);

    if (
      payload.actionId === NOTIFICATION_ACTION_IDS.APPROVE ||
      payload.actionId === NOTIFICATION_ACTION_IDS.SNOOZE ||
      payload.actionId === NOTIFICATION_ACTION_IDS.REJECT
    ) {
      const initiativeId = (payload.initiativeId ?? '').trim();
      if (!initiativeId) {
        return { status: 'ignored', reason: 'missing_initiative_id' };
      }

      if (payload.actionId === NOTIFICATION_ACTION_IDS.APPROVE) {
        await client.decideInitiative(initiativeId, {
          decision: 'approve',
          resolved_via: 'android',
        });
        return { status: 'decided', decision: 'approve', initiativeId };
      }

      if (payload.actionId === NOTIFICATION_ACTION_IDS.SNOOZE) {
        await client.decideInitiative(initiativeId, {
          decision: 'snooze',
          resolved_via: 'android',
          snooze_minutes: payload.snoozeMinutes ?? 60,
        });
        return { status: 'decided', decision: 'snooze', initiativeId };
      }

      await client.decideInitiative(initiativeId, {
        decision: 'reject',
        resolved_via: 'android',
      });
      return { status: 'decided', decision: 'reject', initiativeId };
    }

    if (payload.actionId === NOTIFICATION_ACTION_IDS.REPLY) {
      const pulseId = (payload.pulseId ?? '').trim();
      const messageText = (payload.userText ?? '').trim();
      if (!pulseId || !messageText) {
        return { status: 'ignored', reason: 'missing_pulse_or_text' };
      }

      let conversationId = this.getCachedPulseConversationId(account.accountKey, pulseId);
      if (!conversationId) {
        const ensured = await client.ensurePulseConversation(pulseId);
        conversationId = ensured.conversation_id;
        this.cachePulseConversationId(account.accountKey, pulseId, conversationId);
      }

      await client.sendPulseMessage(conversationId, { message: messageText });
      return { status: 'replied', pulseId, conversationId };
    }

    return { status: 'ignored', reason: `unsupported_action_${payload.actionId}` };
  }
}
