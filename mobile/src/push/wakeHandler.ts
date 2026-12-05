import * as Notifications from 'expo-notifications';
import type { MobileNotificationDetail, PushUrgency, WakeKind, WakePayload } from '../api/types';
import { translate } from '../i18n';
import type { StoredAccount } from '../storage/types';
import {
  categoryForNotification,
  channelForNotification,
  type AndroidChannelId,
} from './channels';

const VALID_URGENCIES = new Set<string>(['immediate', 'normal', 'digest']);
const VALID_KINDS = new Set<string>(['wake', 'dismiss']);
const ALLOWED_WAKE_KEYS = new Set<string>([
  'protocol_version',
  'server_id_hash',
  'event_id',
  'urgency',
  'kind',
  'sent_at',
]);

/**
 * Strictly validates an incoming 6-field Zero-Knowledge WakePayload.
 * Rejects missing fields, invalid enums, or unexpected PII fields.
 */
export function validateWakePayload(raw: unknown): WakePayload | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  const keys = Object.keys(obj);
  if (keys.length !== ALLOWED_WAKE_KEYS.size) {
    return null;
  }
  for (const key of keys) {
    if (!ALLOWED_WAKE_KEYS.has(key)) {
      return null;
    }
  }

  const protocolVersion = obj.protocol_version;
  const serverIdHash = obj.server_id_hash;
  const eventId = obj.event_id;
  const urgency = obj.urgency;
  const kind = obj.kind;
  const sentAt = obj.sent_at;

  if (
    typeof protocolVersion !== 'number' ||
    !Number.isInteger(protocolVersion) ||
    protocolVersion < 1
  ) {
    return null;
  }
  if (typeof serverIdHash !== 'string' || !serverIdHash.trim()) {
    return null;
  }
  if (typeof eventId !== 'string' || !eventId.trim()) {
    return null;
  }
  if (typeof urgency !== 'string' || !VALID_URGENCIES.has(urgency)) {
    return null;
  }
  if (typeof kind !== 'string' || !VALID_KINDS.has(kind)) {
    return null;
  }
  if (typeof sentAt !== 'string' || !sentAt.trim()) {
    return null;
  }

  return {
    protocol_version: protocolVersion,
    server_id_hash: serverIdHash.trim(),
    event_id: eventId.trim(),
    urgency: urgency as PushUrgency,
    kind: kind as WakeKind,
    sent_at: sentAt.trim(),
  };
}

export interface LocalNotificationPresenter {
  scheduleNotificationAsync(request: {
    identifier: string;
    content: {
      title: string;
      body: string;
      categoryIdentifier: string;
      data: Record<string, unknown>;
    };
    trigger: { channelId: AndroidChannelId } | null;
  }): Promise<string>;
  dismissNotificationAsync(identifier: string): Promise<void>;
}

const defaultPresenter: LocalNotificationPresenter = {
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

export interface NotificationDetailFetcher {
  getNotificationDetail(eventId: string): Promise<MobileNotificationDetail>;
}

export interface WakeHandlerDeps {
  readonly accounts: readonly StoredAccount[];
  readonly getClientForAccount: (account: StoredAccount) => NotificationDetailFetcher;
  readonly presenter?: LocalNotificationPresenter;
}

export type WakeHandleResult =
  | { readonly status: 'dropped_invalid' }
  | { readonly status: 'dropped_unknown_server'; readonly serverIdHash: string }
  | { readonly status: 'dismissed'; readonly accountKey: string; readonly eventId: string }
  | {
      readonly status: 'displayed';
      readonly accountKey: string;
      readonly eventId: string;
      readonly channelId: AndroidChannelId;
      readonly detail: MobileNotificationDetail;
    };

/**
 * Handles an incoming Zero-Knowledge push wake payload (`B1`):
 * 1. Validates the strict 6-field schema.
 * 2. Matches account strictly by `account.serverIdHash === wake.server_id_hash`.
 * 3. On `kind === 'dismiss'`, cancels the local notification silently.
 * 4. On `kind === 'wake'`, fetches the real detail from that account's VPS
 *    (`GET /v1/mobile/notifications/{event_id}`) and renders a localized Rich Notification.
 */
export async function handleIncomingWake(
  rawPayload: unknown,
  deps: WakeHandlerDeps,
): Promise<WakeHandleResult> {
  const wake = validateWakePayload(rawPayload);
  if (!wake) {
    return { status: 'dropped_invalid' };
  }

  const matchedAccount = deps.accounts.find(
    (account) =>
      typeof account.serverIdHash === 'string' &&
      account.serverIdHash.trim().length > 0 &&
      account.serverIdHash === wake.server_id_hash,
  );

  if (!matchedAccount) {
    return { status: 'dropped_unknown_server', serverIdHash: wake.server_id_hash };
  }

  const presenter = deps.presenter ?? defaultPresenter;

  if (wake.kind === 'dismiss') {
    await presenter.dismissNotificationAsync(wake.event_id);
    return {
      status: 'dismissed',
      accountKey: matchedAccount.accountKey,
      eventId: wake.event_id,
    };
  }

  const client = deps.getClientForAccount(matchedAccount);
  const detail = await client.getNotificationDetail(wake.event_id);

  const channelId = channelForNotification(detail);
  const categoryIdentifier = categoryForNotification(detail);

  const titlePrefix = detail.pulse_name ? `${detail.pulse_name}: ` : '';
  const displayTitle =
    detail.title.trim() ||
    (detail.pulse_name
      ? translate(matchedAccount.uiLocale, 'feed.dailyDigestSubtitle', { name: detail.pulse_name })
      : translate(matchedAccount.uiLocale, 'common.appName'));

  const taintNotice = detail.tainted
    ? `${translate(matchedAccount.uiLocale, 'feed.taintWarningTitle')} — `
    : '';
  const displayBody = `${taintNotice}${detail.summary}`.trim();

  await presenter.scheduleNotificationAsync({
    identifier: detail.event_id,
    content: {
      title: detail.title.trim() ? `${titlePrefix}${displayTitle}` : displayTitle,
      body: displayBody,
      categoryIdentifier,
      data: {
        accountKey: matchedAccount.accountKey,
        serverIdHash: wake.server_id_hash,
        eventId: detail.event_id,
        pulseId: detail.pulse_id,
        initiativeId: detail.initiative_id,
        tainted: detail.tainted,
        channelId,
      },
    },
    trigger: { channelId },
  });

  return {
    status: 'displayed',
    accountKey: matchedAccount.accountKey,
    eventId: detail.event_id,
    channelId,
    detail,
  };
}
