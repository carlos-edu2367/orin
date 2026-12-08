import * as Notifications from 'expo-notifications';
import { MobileStreamClient, type SseFrame } from '../api/mobileStreamClient';
import type { OrinMobileClient } from '../api/OrinMobileClient';
import type { MobileNotificationDetail, PushUrgency, RegisterPushResponse } from '../api/types';
import { translate } from '../i18n';
import type { ProfileScopedStorage } from '../storage/ProfileScopedStorage';
import type { SecureAccountVault } from '../storage/SecureAccountVault';
import type { PushMode, PushUrgencyPolicy, StoredAccount } from '../storage/types';
import {
  categoryForNotification,
  channelForNotification,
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

export interface NotificationPermissionSnapshot {
  readonly status: 'granted' | 'denied' | 'undetermined';
  readonly canAskAgain: boolean;
}

export interface EnsurePushReadyResult {
  readonly permission: NotificationPermissionSnapshot;
  readonly registered: boolean;
  readonly pushToken: string | null;
}

let foregroundHandlerConfigured = false;

export function configureForegroundNotificationHandler(): void {
  if (foregroundHandlerConfigured) return;
  if (typeof Notifications.setNotificationHandler !== 'function') return;
  foregroundHandlerConfigured = true;
  Notifications.setNotificationHandler({
    handleNotification: async () => ({
      shouldShowAlert: true,
      shouldPlaySound: true,
      shouldSetBadge: false,
    }),
  });
}

function normalizePermissionResult(raw: unknown): NotificationPermissionSnapshot {
  if (!raw || typeof raw !== 'object') {
    return { status: 'undetermined', canAskAgain: true };
  }
  const rec = raw as { status?: string; granted?: boolean; canAskAgain?: boolean };
  const granted = rec.granted === true || rec.status === 'granted';
  if (granted) {
    return { status: 'granted', canAskAgain: true };
  }
  if (rec.status === 'denied') {
    return { status: 'denied', canAskAgain: rec.canAskAgain !== false };
  }
  return { status: 'undetermined', canAskAgain: rec.canAskAgain !== false };
}

export async function getNotificationPermissionStatus(): Promise<NotificationPermissionSnapshot> {
  if (typeof Notifications.getPermissionsAsync !== 'function') {
    return { status: 'undetermined', canAskAgain: true };
  }
  try {
    const raw = await Notifications.getPermissionsAsync();
    return normalizePermissionResult(raw);
  } catch {
    return { status: 'undetermined', canAskAgain: true };
  }
}

export async function requestNotificationPermission(): Promise<NotificationPermissionSnapshot> {
  if (typeof Notifications.requestPermissionsAsync !== 'function') {
    return getNotificationPermissionStatus();
  }
  try {
    const raw = await Notifications.requestPermissionsAsync();
    return normalizePermissionResult(raw);
  } catch {
    return getNotificationPermissionStatus();
  }
}

export async function acquireDevicePushToken(): Promise<string | null> {
  if (typeof Notifications.getDevicePushTokenAsync !== 'function') {
    return null;
  }
  try {
    const tokenObj = await Notifications.getDevicePushTokenAsync();
    if (tokenObj && typeof tokenObj.data === 'string' && tokenObj.data.trim()) {
      return tokenObj.data.trim();
    }
    return null;
  } catch {
    return null;
  }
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
    configureForegroundNotificationHandler();
    await registerAndroidChannelsAndCategories(account.uiLocale, this.deps.channelRegistrar);
  }

  /**
   * Frictionless startup push onboarding:
   * 1. Configures foreground presentation and registers Android notification channels FIRST
   *    (required on Android 13+ so the OS prompt is reliably displayed).
   * 2. Automatically requests notification permission when not yet granted and askable.
   * 3. Acquires the device push token when in `relay` mode and registers push with the server.
   */
  async ensurePushReady(
    account: StoredAccount,
    client: OrinMobileClient,
    options: { readonly promptIfUndetermined?: boolean } = {},
  ): Promise<EnsurePushReadyResult> {
    await this.initializeChannels(account);

    let permission = await getNotificationPermissionStatus();
    const shouldPrompt = options.promptIfUndetermined !== false;
    if (permission.status !== 'granted' && permission.canAskAgain && shouldPrompt) {
      permission = await requestNotificationPermission();
    }

    let pushToken: string | null = null;
    if (account.pushMode === 'relay' && permission.status === 'granted') {
      pushToken = await acquireDevicePushToken();
      if (pushToken) {
        await this.deps.vault.updateTokens(account.accountKey, { pushToken });
      }
    }

    let registered = false;
    if (account.deviceId && account.pushMode !== 'disabled') {
      try {
        await client.registerPush({
          device_id: account.deviceId,
          push_mode: account.pushMode,
          push_token: account.pushMode === 'relay' ? pushToken : null,
          push_urgency_policy: account.pushUrgencyPolicy,
          push_locale: account.uiLocale,
        });
        registered = true;
      } catch {
        registered = false;
      }
    }

    return { permission, registered, pushToken };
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
      | {
          readonly onEvent?: (accountKey: string, frame: SseFrame) => void;
          readonly onStatusChange?: (
            accountKey: string,
            status: 'connecting' | 'connected' | 'reconnecting' | 'stopped',
          ) => void;
        },
  ): void {
    const onEvent =
      typeof onEventOrOptions === 'function' ? onEventOrOptions : onEventOrOptions?.onEvent;
    const onStatusChange =
      typeof onEventOrOptions === 'function' ? undefined : onEventOrOptions?.onStatusChange;
    this.stopDirectStream(account.accountKey);
    const stream = new MobileStreamClient({
      client,
      onEvent: (frame) => {
        onEvent?.(account.accountKey, frame);
      },
      onStatusChange: (status) => {
        onStatusChange?.(account.accountKey, status);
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
   * Renders or dismisses a local Android/iOS notification when a real-time Pulse SSE frame
   * (`pulse.initiative.created`, `pulse.digest.ready`, `notification.dismiss`) arrives over Direct SSE.
   */
  async presentDirectStreamEvent(account: StoredAccount, frame: SseFrame): Promise<boolean> {
    if (account.pushMode === 'disabled') {
      return false;
    }
    const parsed = frame.parsedData;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return false;
    }
    const envelope = parsed as Record<string, unknown>;
    const payload =
      envelope.payload && typeof envelope.payload === 'object' && !Array.isArray(envelope.payload)
        ? (envelope.payload as Record<string, unknown>)
        : envelope;

    const presenter: LocalNotificationPresenter = this.deps.presenter ?? {
      scheduleNotificationAsync: (request) =>
        Notifications.scheduleNotificationAsync({
          identifier: request.identifier,
          content: {
            title: request.content.title,
            body: request.content.body,
            categoryIdentifier: request.content.categoryIdentifier,
            data: request.content.data,
          },
          trigger: request.trigger
            ? ({ channelId: request.trigger.channelId } as Notifications.NotificationTriggerInput)
            : null,
        }),
      dismissNotificationAsync: (identifier) =>
        Notifications.dismissNotificationAsync(identifier),
    };

    if (frame.event === 'notification.dismiss') {
      const dismissId =
        (typeof payload.initiative_id === 'string' && payload.initiative_id.trim()) ||
        (typeof payload.event_id === 'string' && payload.event_id.trim()) ||
        (frame.id ?? '').trim();
      if (!dismissId) return false;
      await presenter.dismissNotificationAsync(dismissId);
      return true;
    }

    if (frame.event !== 'pulse.initiative.created' && frame.event !== 'pulse.digest.ready') {
      return false;
    }

    const initiativeId =
      typeof payload.initiative_id === 'string' && payload.initiative_id.trim()
        ? payload.initiative_id.trim()
        : null;
    const pulseId =
      (typeof envelope.pulse_id === 'string' && envelope.pulse_id.trim()) ||
      (typeof payload.pulse_id === 'string' && payload.pulse_id.trim()) ||
      null;
    const rawKind = typeof payload.kind === 'string' ? payload.kind.trim().toLowerCase() : '';
    const rawUrgency = typeof payload.urgency === 'string' ? payload.urgency : 'normal';
    const urgency: PushUrgency =
      rawUrgency === 'immediate' || rawUrgency === 'digest' ? rawUrgency : 'normal';
    if (frame.event === 'pulse.initiative.created' && urgency === 'digest' && rawKind !== 'daily_digest') {
      return false;
    }
    const state = typeof payload.state === 'string' ? payload.state : 'ready';
    const requiresApproval = state === 'awaiting_approval';
    const tainted = payload.tainted === true;
    const pulseName =
      typeof payload.pulse_name === 'string' && payload.pulse_name.trim()
        ? payload.pulse_name.trim()
        : translate(account.uiLocale, 'common.appName');
    const rawTitle = typeof payload.title === 'string' ? payload.title.trim() : '';
    const rawProactiveMessage =
      typeof payload.proactive_message === 'string' ? payload.proactive_message.trim() : '';
    const rawSummary = typeof payload.summary === 'string' ? payload.summary.trim() : '';

    const detail: MobileNotificationDetail = {
      event_id: initiativeId ?? frame.id ?? `pulse-${Date.now()}`,
      delivery_id: frame.id ?? initiativeId ?? `sse-${Date.now()}`,
      pulse_id: pulseId ?? '',
      pulse_name: pulseName,
      initiative_id: initiativeId,
      title: rawTitle || pulseName,
      summary:
        rawProactiveMessage ||
        rawSummary ||
        rawTitle ||
        translate(account.uiLocale, 'feed.dailyDigestSubtitle', { name: pulseName }),
      urgency,
      tainted,
      actions: requiresApproval ? ['approve', 'snooze', 'reject'] : ['reply'],
      status: state,
      resolved_via: null,
      created_at:
        typeof envelope.created_at === 'string' && envelope.created_at.trim()
          ? envelope.created_at.trim()
          : new Date().toISOString(),
    };

    const channelId = channelForNotification(detail);
    const categoryIdentifier = categoryForNotification(detail);
    const identifier = initiativeId ?? detail.event_id;
    const titlePrefix = rawTitle && pulseName ? `${pulseName}: ` : '';
    const taintNotice = tainted ? `${translate(account.uiLocale, 'feed.taintWarningTitle')} — ` : '';

    await presenter.scheduleNotificationAsync({
      identifier,
      content: {
        title: `${titlePrefix}${detail.title}`,
        body: `${taintNotice}${detail.summary}`.trim(),
        categoryIdentifier,
        data: {
          accountKey: account.accountKey,
          eventId: detail.event_id,
          pulseId: detail.pulse_id,
          initiativeId: detail.initiative_id,
          tainted,
          channelId,
        },
      },
      trigger: { channelId },
    });
    return true;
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
