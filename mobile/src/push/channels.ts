import * as Notifications from 'expo-notifications';
import { translate, type SupportedLocale } from '../i18n';
import type { MobileNotificationDetail } from '../api/types';

export const ANDROID_CHANNELS = {
  APPROVALS: 'pulse_approvals',
  DISCOVERIES: 'pulse_discoveries',
  DIGEST: 'pulse_digest',
} as const;

export type AndroidChannelId = (typeof ANDROID_CHANNELS)[keyof typeof ANDROID_CHANNELS];

export const NOTIFICATION_CATEGORY_IDS = {
  APPROVAL: 'orin_pulse_approval',
  DISCOVERY: 'orin_pulse_discovery',
} as const;

export const NOTIFICATION_ACTION_IDS = {
  APPROVE: 'approve',
  SNOOZE: 'snooze',
  REJECT: 'reject',
  REPLY: 'reply',
} as const;

export type NotificationActionId =
  (typeof NOTIFICATION_ACTION_IDS)[keyof typeof NOTIFICATION_ACTION_IDS];

export interface AndroidChannelDefinition {
  readonly id: AndroidChannelId;
  readonly name: string;
  readonly description: string;
  readonly importance: number;
  readonly vibrationPattern?: number[];
  readonly enableVibrate: boolean;
}

export function buildAndroidChannelDefinitions(
  locale: SupportedLocale,
): readonly AndroidChannelDefinition[] {
  return [
    {
      id: ANDROID_CHANNELS.APPROVALS,
      name: translate(locale, 'push.channels.approvalsName'),
      description: translate(locale, 'push.channels.approvalsDesc'),
      importance: Notifications.AndroidImportance.HIGH,
      vibrationPattern: [0, 220, 120, 220],
      enableVibrate: true,
    },
    {
      id: ANDROID_CHANNELS.DISCOVERIES,
      name: translate(locale, 'push.channels.discoveriesName'),
      description: translate(locale, 'push.channels.discoveriesDesc'),
      importance: Notifications.AndroidImportance.DEFAULT,
      enableVibrate: true,
    },
    {
      id: ANDROID_CHANNELS.DIGEST,
      name: translate(locale, 'push.channels.digestName'),
      description: translate(locale, 'push.channels.digestDesc'),
      importance: Notifications.AndroidImportance.LOW,
      enableVibrate: false,
    },
  ];
}

export function channelForNotification(detail: MobileNotificationDetail): AndroidChannelId {
  if (
    detail.urgency === 'immediate' ||
    detail.actions.includes('approve') ||
    detail.tainted
  ) {
    return ANDROID_CHANNELS.APPROVALS;
  }
  if (detail.urgency === 'digest') {
    return ANDROID_CHANNELS.DIGEST;
  }
  return ANDROID_CHANNELS.DISCOVERIES;
}

export function categoryForNotification(detail: MobileNotificationDetail): string {
  if (detail.actions.includes('approve') || detail.initiative_id) {
    return NOTIFICATION_CATEGORY_IDS.APPROVAL;
  }
  return NOTIFICATION_CATEGORY_IDS.DISCOVERY;
}

export interface NotificationChannelRegistrar {
  setNotificationChannelAsync(
    channelId: string,
    channel: Notifications.NotificationChannelInput,
  ): Promise<unknown>;
  setNotificationCategoryAsync(
    identifier: string,
    actions: Notifications.NotificationAction[],
  ): Promise<unknown>;
}

const defaultRegistrar: NotificationChannelRegistrar = {
  setNotificationChannelAsync: (id, channel) =>
    Notifications.setNotificationChannelAsync(id, channel),
  setNotificationCategoryAsync: (id, actions) =>
    Notifications.setNotificationCategoryAsync(id, actions),
};

/**
 * Registers the 3 Orin Android notification channels and actionable categories
 * (`approve`, `snooze`, `reject`, and `reply` with Android RemoteInput).
 */
export async function registerAndroidChannelsAndCategories(
  locale: SupportedLocale,
  registrar: NotificationChannelRegistrar = defaultRegistrar,
): Promise<void> {
  const channels = buildAndroidChannelDefinitions(locale);
  for (const ch of channels) {
    await registrar.setNotificationChannelAsync(ch.id, {
      name: ch.name,
      description: ch.description,
      importance: ch.importance,
      vibrationPattern: ch.vibrationPattern,
      enableVibrate: ch.enableVibrate,
    });
  }

  await registrar.setNotificationCategoryAsync(NOTIFICATION_CATEGORY_IDS.APPROVAL, [
    {
      identifier: NOTIFICATION_ACTION_IDS.APPROVE,
      buttonTitle: translate(locale, 'push.actions.approve'),
      options: { opensAppToForeground: false },
    },
    {
      identifier: NOTIFICATION_ACTION_IDS.SNOOZE,
      buttonTitle: translate(locale, 'push.actions.snooze'),
      options: { opensAppToForeground: false },
    },
    {
      identifier: NOTIFICATION_ACTION_IDS.REJECT,
      buttonTitle: translate(locale, 'push.actions.reject'),
      options: { opensAppToForeground: false, isDestructive: true },
    },
    {
      identifier: NOTIFICATION_ACTION_IDS.REPLY,
      buttonTitle: translate(locale, 'push.actions.reply'),
      options: { opensAppToForeground: false },
      textInput: {
        submitButtonTitle: translate(locale, 'chat.send'),
        placeholder: translate(locale, 'push.actions.replyPlaceholder'),
      },
    },
  ]);

  await registrar.setNotificationCategoryAsync(NOTIFICATION_CATEGORY_IDS.DISCOVERY, [
    {
      identifier: NOTIFICATION_ACTION_IDS.REPLY,
      buttonTitle: translate(locale, 'push.actions.reply'),
      options: { opensAppToForeground: false },
      textInput: {
        submitButtonTitle: translate(locale, 'chat.send'),
        placeholder: translate(locale, 'push.actions.replyPlaceholder'),
      },
    },
    {
      identifier: NOTIFICATION_ACTION_IDS.SNOOZE,
      buttonTitle: translate(locale, 'push.actions.snooze'),
      options: { opensAppToForeground: false },
    },
  ]);
}
