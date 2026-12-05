const vault = new Map<string, string>();

export const WHEN_UNLOCKED_THIS_DEVICE_ONLY = 5;

export const getItemAsync = jest.fn(async (key: string): Promise<string | null> => {
  return vault.has(key) ? (vault.get(key) ?? null) : null;
});

export const setItemAsync = jest.fn(
  async (key: string, value: string, _options?: Record<string, unknown>): Promise<void> => {
    vault.set(key, value);
  },
);

export const deleteItemAsync = jest.fn(async (key: string): Promise<void> => {
  vault.delete(key);
});

export function __resetMockSecureStore(): void {
  vault.clear();
  getItemAsync.mockClear();
  setItemAsync.mockClear();
  deleteItemAsync.mockClear();
}

export function __getMockSecureStoreSnapshot(): Record<string, string> {
  return Object.fromEntries(vault.entries());
}
