import type { SupportedLocale } from '../i18n';

export type AuthKind = 'device' | 'pat';
export type AccountRole = 'admin' | 'member';
export type PushMode = 'relay' | 'unified_push' | 'direct_sse' | 'disabled';
export type PushUrgencyPolicy = 'all' | 'approvals_only' | 'urgent_only' | 'muted';

export interface StoredAccount {
  readonly accountKey: string;
  readonly serverId: string;
  readonly serverUrl: string;
  readonly serverIdHash: string | null;
  readonly userId: string;
  readonly username: string;
  readonly displayName: string;
  readonly role: AccountRole;
  readonly authKind: AuthKind;
  readonly deviceId: string | null;
  readonly uiLocale: SupportedLocale;
  readonly preferredLanguage: string;
  readonly pushMode: PushMode;
  readonly pushUrgencyPolicy: PushUrgencyPolicy;
  readonly online: boolean;
  readonly pendingCount: number;
  readonly addedAt: string;
}

export interface AccountTokens {
  readonly accessToken: string | null;
  readonly refreshToken: string | null;
  readonly accessExpiresAt: string | null;
  readonly refreshExpiresAt: string | null;
  readonly patToken: string | null;
  readonly pushToken: string | null;
}

export const EMPTY_ACCOUNT_TOKENS: AccountTokens = {
  accessToken: null,
  refreshToken: null,
  accessExpiresAt: null,
  refreshExpiresAt: null,
  patToken: null,
  pushToken: null,
};

/**
 * Builds the canonical multi-server / multi-profile isolation key (`<serverId>::<userId>`).
 */
export function buildAccountKey(serverId: string, userId: string): string {
  const cleanServer = serverId.trim();
  const cleanUser = userId.trim();
  if (!cleanServer || !cleanUser) {
    throw new Error('Both serverId and userId are required to build an accountKey');
  }
  return `${cleanServer}::${cleanUser}`;
}

/**
 * Sanitizes an accountKey into a deterministic string safe for Android Keystore
 * (`expo-secure-store`) and MMKV instance identifiers (`[A-Za-z0-9._-]`).
 */
export function sanitizeAccountKey(accountKey: string): string {
  const trimmed = accountKey.trim();
  if (!trimmed) {
    throw new Error('accountKey must be non-empty');
  }
  return trimmed.replace(/[^A-Za-z0-9._-]/g, '_');
}
