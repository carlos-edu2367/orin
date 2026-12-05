import { MMKV } from 'react-native-mmkv';
import { sanitizeAccountKey } from './types';

export interface MMKVLike {
  getString(key: string): string | undefined;
  set(key: string, value: string | number | boolean): void;
  delete(key: string): void;
  getAllKeys(): string[];
  clearAll(): void;
}

export type MMKVFactory = (id: string) => MMKVLike;

const SECRET_KEY_DENYLIST_PATTERNS: readonly RegExp[] = [
  /(?:^|[_.\-:])(access|refresh|pat|push|bearer|auth|csrf|session|bot)[_.\-:]?token(?:$|[_.\-:])/i,
  /(?:^|[_.\-:])tokens?(?:$|[_.\-:])/i,
  /(?:^|[_.\-:])(password|passwd|secret|private[_.\-:]?key|keystore|cookie|authorization|credential)(?:s)?(?:$|[_.\-:])/i,
];

export class SecretStorageViolationError extends Error {
  readonly forbiddenKey: string;

  constructor(key: string) {
    super(
      `Refusing to write secret-like key "${key}" into MMKV. Store credentials exclusively in SecureAccountVault.`,
    );
    this.name = 'SecretStorageViolationError';
    this.forbiddenKey = key;
  }
}

export function isForbiddenSecretKey(key: string): boolean {
  const normalized = key.trim();
  if (!normalized) return false;
  return SECRET_KEY_DENYLIST_PATTERNS.some((pattern) => pattern.test(normalized));
}

function assertSafeKey(key: string): void {
  if (!key.trim()) {
    throw new Error('Storage key must be non-empty');
  }
  if (isForbiddenSecretKey(key)) {
    throw new SecretStorageViolationError(key);
  }
}

function assertSafePayloadObject(value: unknown, depth = 0): void {
  if (depth > 6 || !value || typeof value !== 'object') {
    return;
  }
  if (Array.isArray(value)) {
    for (const item of value) {
      assertSafePayloadObject(item, depth + 1);
    }
    return;
  }
  for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
    if (isForbiddenSecretKey(k)) {
      throw new SecretStorageViolationError(k);
    }
    assertSafePayloadObject(v, depth + 1);
  }
}

const defaultFactory: MMKVFactory = (id: string) => new MMKV({ id });

export interface ScopedAccountCache {
  readonly accountKey: string;
  getString(key: string): string | null;
  setString(key: string, value: string): void;
  getJson<T>(key: string): T | null;
  setJson(key: string, value: unknown): void;
  delete(key: string): void;
  getAllKeys(): string[];
  clear(): void;
}

/**
 * Multi-profile isolated MMKV cache manager.
 * Every account gets its own MMKV instance (`orin.profile.<sanitizedAccountKey>`),
 * preventing any cross-profile or cross-server cache leakage and enforcing a strict
 * denylist so secret tokens can never be persisted outside Android Keystore.
 */
export class ProfileScopedStorage {
  private readonly factory: MMKVFactory;
  private readonly instances = new Map<string, MMKVLike>();

  constructor(factory: MMKVFactory = defaultFactory) {
    this.factory = factory;
  }

  private instanceIdFor(accountKey: string): string {
    return `orin.profile.${sanitizeAccountKey(accountKey)}`;
  }

  private getInstance(accountKey: string): MMKVLike {
    const id = this.instanceIdFor(accountKey);
    let instance = this.instances.get(id);
    if (!instance) {
      instance = this.factory(id);
      this.instances.set(id, instance);
    }
    return instance;
  }

  getString(accountKey: string, key: string): string | null {
    assertSafeKey(key);
    const value = this.getInstance(accountKey).getString(key);
    return value === undefined ? null : value;
  }

  setString(accountKey: string, key: string, value: string): void {
    assertSafeKey(key);
    this.getInstance(accountKey).set(key, value);
  }

  getJson<T>(accountKey: string, key: string): T | null {
    const raw = this.getString(accountKey, key);
    if (raw === null) return null;
    try {
      return JSON.parse(raw) as T;
    } catch {
      return null;
    }
  }

  setJson(accountKey: string, key: string, value: unknown): void {
    assertSafeKey(key);
    assertSafePayloadObject(value);
    this.getInstance(accountKey).set(key, JSON.stringify(value));
  }

  delete(accountKey: string, key: string): void {
    assertSafeKey(key);
    this.getInstance(accountKey).delete(key);
  }

  getAllKeys(accountKey: string): string[] {
    return this.getInstance(accountKey).getAllKeys();
  }

  /**
   * Completely wipes all cached data for the given account namespace (used on logout / account removal).
   */
  clearNamespace(accountKey: string): void {
    const id = this.instanceIdFor(accountKey);
    const instance = this.getInstance(accountKey);
    instance.clearAll();
    this.instances.delete(id);
  }

  /**
   * Returns a bound facade pinned to a single account namespace.
   */
  forAccount(accountKey: string): ScopedAccountCache {
    return {
      accountKey,
      getString: (key) => this.getString(accountKey, key),
      setString: (key, value) => this.setString(accountKey, key, value),
      getJson: <T,>(key: string) => this.getJson<T>(accountKey, key),
      setJson: (key, value) => this.setJson(accountKey, key, value),
      delete: (key) => this.delete(accountKey, key),
      getAllKeys: () => this.getAllKeys(accountKey),
      clear: () => this.clearNamespace(accountKey),
    };
  }
}
