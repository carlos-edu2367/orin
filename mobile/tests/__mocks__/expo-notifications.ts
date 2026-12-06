export const AndroidImportance = {
  UNKNOWN: 0,
  UNSPECIFIED: 1,
  NONE: 2,
  MIN: 3,
  LOW: 4,
  DEFAULT: 5,
  HIGH: 6,
  MAX: 7,
} as const;

export const scheduledNotifications: unknown[] = [];
export const dismissedNotificationIds: string[] = [];
export const registeredChannels = new Map<string, unknown>();
export const registeredCategories = new Map<string, unknown>();

export const setNotificationChannelAsync = jest.fn(async (id: string, input: unknown) => {
  registeredChannels.set(id, input);
  return { id, ...(input as Record<string, unknown>) };
});

export const setNotificationCategoryAsync = jest.fn(async (id: string, actions: unknown) => {
  registeredCategories.set(id, actions);
  return { identifier: id, actions };
});

export const scheduleNotificationAsync = jest.fn(async (request: { identifier?: string }) => {
  scheduledNotifications.push(request);
  return request.identifier ?? `notif_${scheduledNotifications.length}`;
});

export const dismissNotificationAsync = jest.fn(async (identifier: string) => {
  dismissedNotificationIds.push(identifier);
});

export const setNotificationHandler = jest.fn();
export const getPermissionsAsync = jest.fn(async () => ({
  status: 'granted',
  granted: true,
  canAskAgain: true,
}));
export const requestPermissionsAsync = jest.fn(async () => ({
  status: 'granted',
  granted: true,
  canAskAgain: true,
}));
export const getDevicePushTokenAsync = jest.fn(async () => ({
  type: 'android',
  data: 'mock_fcm_token_123',
}));

type NotificationListener = (notification: unknown) => void;
type NotificationResponseListener = (response: unknown) => void;

export const receivedListeners = new Set<NotificationListener>();
export const responseListeners = new Set<NotificationResponseListener>();

export const addNotificationReceivedListener = jest.fn((listener: NotificationListener) => {
  receivedListeners.add(listener);
  return {
    remove: jest.fn(() => {
      receivedListeners.delete(listener);
    }),
  };
});

export const addNotificationResponseReceivedListener = jest.fn(
  (listener: NotificationResponseListener) => {
    responseListeners.add(listener);
    return {
      remove: jest.fn(() => {
        responseListeners.delete(listener);
      }),
    };
  },
);

export function __emitNotificationReceived(notification: unknown): void {
  for (const listener of receivedListeners) {
    listener(notification);
  }
}

export function __emitNotificationResponse(response: unknown): void {
  for (const listener of responseListeners) {
    listener(response);
  }
}

export function __resetMockNotifications(): void {
  scheduledNotifications.length = 0;
  dismissedNotificationIds.length = 0;
  registeredChannels.clear();
  registeredCategories.clear();
  receivedListeners.clear();
  responseListeners.clear();
  setNotificationChannelAsync.mockClear();
  setNotificationCategoryAsync.mockClear();
  scheduleNotificationAsync.mockClear();
  dismissNotificationAsync.mockClear();
  addNotificationReceivedListener.mockClear();
  addNotificationResponseReceivedListener.mockClear();
}
