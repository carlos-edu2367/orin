import * as SecureStore from 'expo-secure-store';
import {
  EMPTY_ACCOUNT_TOKENS,
  sanitizeAccountKey,
  type AccountTokens,
} from './types';

export interface SecureStoreBackend {
  getItemAsync(key: string): Promise<string | null>;
  setItemAsync(key: string, value: string): Promise<void>;
  deleteItemAsync(key: string): Promise<void>;
}

const defaultBackend: SecureStoreBackend = {
  getItemAsync: (key) => SecureStore.getItemAsync(key),
  setItemAsync: (key, value) =>
    SecureStore.setItemAsync(key, value, {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    }),
  deleteItemAsync: (key) => SecureStore.deleteItemAsync(key),
};

const VAULT_PREFIX = 'orin.vault.v1.';

function vaultKeyFor(accountKey: string): string {
  return `${VAULT_PREFIX}${sanitizeAccountKey(accountKey)}`;
}

function normalizeTokens(raw: Partial<AccountTokens> | null | undefined): AccountTokens {
  return {
    accessToken: typeof raw?.accessToken === 'string' && raw.accessToken ? raw.accessToken : null,
    refreshToken: typeof raw?.refreshToken === 'string' && raw.refreshToken ? raw.refreshToken : null,
    accessExpiresAt:
      typeof raw?.accessExpiresAt === 'string' && raw.accessExpiresAt ? raw.accessExpiresAt : null,
    refreshExpiresAt:
      typeof raw?.refreshExpiresAt === 'string' && raw.refreshExpiresAt
        ? raw.refreshExpiresAt
        : null,
    patToken: typeof raw?.patToken === 'string' && raw.patToken ? raw.patToken : null,
    pushToken: typeof raw?.pushToken === 'string' && raw.pushToken ? raw.pushToken : null,
  };
}

/**
 * Hardware-backed secret vault for mobile accounts (Android Keystore AES-256-GCM via expo-secure-store).
 * Strictly stores ONLY secret credentials (`AccountTokens`) indexed by sanitized `accountKey`.
 */
export class SecureAccountVault {
  private readonly backend: SecureStoreBackend;

  constructor(backend: SecureStoreBackend = defaultBackend) {
    this.backend = backend;
  }

  async saveTokens(accountKey: string, tokens: Partial<AccountTokens>): Promise<AccountTokens> {
    const normalized = normalizeTokens(tokens);
    await this.backend.setItemAsync(vaultKeyFor(accountKey), JSON.stringify(normalized));
    return normalized;
  }

  async getTokens(accountKey: string): Promise<AccountTokens | null> {
    const raw = await this.backend.getItemAsync(vaultKeyFor(accountKey));
    if (!raw) {
      return null;
    }
    try {
      const parsed = JSON.parse(raw) as Partial<AccountTokens>;
      return normalizeTokens(parsed);
    } catch {
      return null;
    }
  }

  async updateTokens(
    accountKey: string,
    patch: Partial<AccountTokens>,
  ): Promise<AccountTokens> {
    const existing = (await this.getTokens(accountKey)) ?? EMPTY_ACCOUNT_TOKENS;
    const merged: AccountTokens = normalizeTokens({
      ...existing,
      ...patch,
    });
    await this.backend.setItemAsync(vaultKeyFor(accountKey), JSON.stringify(merged));
    return merged;
  }

  async deleteTokens(accountKey: string): Promise<void> {
    await this.backend.deleteItemAsync(vaultKeyFor(accountKey));
  }
}
