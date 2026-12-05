import { __resetMockMMKV } from './tests/__mocks__/react-native-mmkv';
import { __resetMockSecureStore } from './tests/__mocks__/expo-secure-store';
import { __resetMockNotifications } from './tests/__mocks__/expo-notifications';

beforeEach(() => {
  __resetMockMMKV();
  __resetMockSecureStore();
  __resetMockNotifications();
});
