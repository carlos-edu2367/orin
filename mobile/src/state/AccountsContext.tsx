import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { AppState, type AppStateStatus } from 'react-native';
import type { QueryClient } from '@tanstack/react-query';
import { OrinMobileClient } from '../api/OrinMobileClient';
import {
  ProfileScopedStorage,
  type ScopedAccountCache,
} from '../storage/ProfileScopedStorage';
import { SecureAccountVault } from '../storage/SecureAccountVault';
import type { AccountTokens, StoredAccount } from '../storage/types';

const REGISTRY_NAMESPACE = 'orin.registry.meta';
const REGISTRY_ACCOUNTS_KEY = 'accounts.list.v1';
const REGISTRY_ACTIVE_KEY = 'accounts.active.v1';
const DEFAULT_HEARTBEAT_INTERVAL_MS = 45_000;

export interface RevokedAccountNotice {
  readonly accountKey: string;
  readonly serverUrl: string;
  readonly reason: string;
}

export interface AccountsContextValue {
  readonly accounts: readonly StoredAccount[];
  readonly activeAccount: StoredAccount | null;
  readonly activeAccountKey: string | null;
  readonly activeClient: OrinMobileClient | null;
  readonly activeStorage: ScopedAccountCache | null;
  readonly vault: SecureAccountVault;
  readonly storage: ProfileScopedStorage;
  readonly lastRevokedNotice: RevokedAccountNotice | null;
  readonly addAccount: (
    account: StoredAccount,
    tokens: Partial<AccountTokens>,
  ) => Promise<void>;
  readonly updateAccount: (
    accountKey: string,
    patch: Partial<Omit<StoredAccount, 'accountKey'>>,
  ) => void;
  readonly switchAccount: (accountKey: string) => void;
  readonly removeAccount: (accountKey: string) => Promise<void>;
  readonly getClientForAccount: (account: StoredAccount) => OrinMobileClient;
  readonly clearRevokedNotice: () => void;
}

const AccountsContext = createContext<AccountsContextValue | null>(null);

export interface AccountsProviderProps {
  readonly queryClient: QueryClient;
  readonly vault?: SecureAccountVault;
  readonly storage?: ProfileScopedStorage;
  readonly heartbeatIntervalMs?: number;
  readonly deviceClientId?: string;
  readonly enablePresenceHeartbeat?: boolean;
  readonly children: React.ReactNode;
}

function loadPersistedAccounts(storage: ProfileScopedStorage): StoredAccount[] {
  const saved = storage.getJson<StoredAccount[]>(REGISTRY_NAMESPACE, REGISTRY_ACCOUNTS_KEY);
  return Array.isArray(saved) ? saved : [];
}

function loadPersistedActiveKey(storage: ProfileScopedStorage): string | null {
  return storage.getString(REGISTRY_NAMESPACE, REGISTRY_ACTIVE_KEY);
}

export function AccountsProvider({
  queryClient,
  vault: providedVault,
  storage: providedStorage,
  heartbeatIntervalMs = DEFAULT_HEARTBEAT_INTERVAL_MS,
  deviceClientId = 'android-mobile',
  enablePresenceHeartbeat = true,
  children,
}: AccountsProviderProps): React.ReactElement {
  const vaultRef = useRef<SecureAccountVault>(providedVault ?? new SecureAccountVault());
  const storageRef = useRef<ProfileScopedStorage>(providedStorage ?? new ProfileScopedStorage());
  const clientCacheRef = useRef<Map<string, OrinMobileClient>>(new Map());

  const [accounts, setAccounts] = useState<StoredAccount[]>(() =>
    loadPersistedAccounts(storageRef.current),
  );
  const [activeAccountKey, setActiveAccountKey] = useState<string | null>(() => {
    const storedKey = loadPersistedActiveKey(storageRef.current);
    const list = loadPersistedAccounts(storageRef.current);
    if (storedKey && list.some((a) => a.accountKey === storedKey)) {
      return storedKey;
    }
    return list[0]?.accountKey ?? null;
  });
  const [lastRevokedNotice, setLastRevokedNotice] = useState<RevokedAccountNotice | null>(null);

  const persistRegistry = useCallback(
    (nextAccounts: readonly StoredAccount[], nextActiveKey: string | null) => {
      storageRef.current.setJson(REGISTRY_NAMESPACE, REGISTRY_ACCOUNTS_KEY, nextAccounts);
      if (nextActiveKey) {
        storageRef.current.setString(REGISTRY_NAMESPACE, REGISTRY_ACTIVE_KEY, nextActiveKey);
      } else {
        storageRef.current.delete(REGISTRY_NAMESPACE, REGISTRY_ACTIVE_KEY);
      }
    },
    [],
  );

  const getClientForAccount = useCallback((account: StoredAccount): OrinMobileClient => {
    const cacheKey = `${account.accountKey}::${account.serverUrl}::${account.authKind}`;
    const existing = clientCacheRef.current.get(cacheKey);
    if (existing) {
      return existing;
    }
    const created = new OrinMobileClient({
      serverUrl: account.serverUrl,
      authKind: account.authKind,
      getTokens: () => vaultRef.current.getTokens(account.accountKey),
      onTokensRefreshed: async (pair) => {
        await vaultRef.current.updateTokens(account.accountKey, {
          accessToken: pair.access_token,
          refreshToken: pair.refresh_token,
          accessExpiresAt: pair.access_expires_at,
          refreshExpiresAt: pair.refresh_expires_at,
        });
      },
      onRevoked: (reason) => {
        setLastRevokedNotice({
          accountKey: account.accountKey,
          serverUrl: account.serverUrl,
          reason,
        });
      },
    });
    clientCacheRef.current.set(cacheKey, created);
    return created;
  }, []);

  const addAccount = useCallback(
    async (account: StoredAccount, tokens: Partial<AccountTokens>) => {
      await vaultRef.current.saveTokens(account.accountKey, tokens);

      setAccounts((prev) => {
        const filtered = prev.filter((item) => item.accountKey !== account.accountKey);
        const next = [...filtered, account];
        persistRegistry(next, account.accountKey);
        return next;
      });

      queryClient.clear();
      setActiveAccountKey(account.accountKey);
    },
    [persistRegistry, queryClient],
  );

  const updateAccount = useCallback(
    (accountKey: string, patch: Partial<Omit<StoredAccount, 'accountKey'>>) => {
      setAccounts((prev) => {
        const next = prev.map((item) =>
          item.accountKey === accountKey ? { ...item, ...patch, accountKey: item.accountKey } : item,
        );
        persistRegistry(next, activeAccountKey);
        return next;
      });
    },
    [activeAccountKey, persistRegistry],
  );

  const switchAccount = useCallback(
    (accountKey: string) => {
      if (accountKey === activeAccountKey) return;
      const exists = accounts.some((item) => item.accountKey === accountKey);
      if (!exists) return;

      // Atomically wipe in-memory React Query cache before switching active profile namespace.
      queryClient.clear();
      setActiveAccountKey(accountKey);
      persistRegistry(accounts, accountKey);
    },
    [accounts, activeAccountKey, persistRegistry, queryClient],
  );

  const removeAccount = useCallback(
    async (accountKey: string) => {
      await vaultRef.current.deleteTokens(accountKey);
      storageRef.current.clearNamespace(accountKey);

      for (const cacheKey of Array.from(clientCacheRef.current.keys())) {
        if (cacheKey.startsWith(`${accountKey}::`)) {
          clientCacheRef.current.delete(cacheKey);
        }
      }

      const remaining = accounts.filter((item) => item.accountKey !== accountKey);
      const nextActiveKey =
        activeAccountKey === accountKey ? (remaining[0]?.accountKey ?? null) : activeAccountKey;

      if (activeAccountKey === accountKey) {
        queryClient.clear();
      }

      setAccounts(remaining);
      setActiveAccountKey(nextActiveKey);
      persistRegistry(remaining, nextActiveKey);
    },
    [accounts, activeAccountKey, persistRegistry, queryClient],
  );

  const clearRevokedNotice = useCallback(() => {
    setLastRevokedNotice(null);
  }, []);

  const activeAccount = useMemo(
    () => accounts.find((item) => item.accountKey === activeAccountKey) ?? null,
    [accounts, activeAccountKey],
  );

  const activeClient = useMemo(
    () => (activeAccount ? getClientForAccount(activeAccount) : null),
    [activeAccount, getClientForAccount],
  );

  const activeStorage = useMemo(
    () => (activeAccount ? storageRef.current.forAccount(activeAccount.accountKey) : null),
    [activeAccount],
  );

  // Foreground mobile presence heartbeat (`POST /v1/presence/heartbeat`, surface: 'mobile')
  useEffect(() => {
    if (!enablePresenceHeartbeat || !activeAccount || !activeClient) {
      return undefined;
    }

    let appState: AppStateStatus = AppState.currentState ?? 'active';
    let cancelled = false;

    const sendBeat = () => {
      if (cancelled || appState !== 'active') return;
      void activeClient
        .sendPresenceHeartbeat({
          client_id: activeAccount.deviceId ?? deviceClientId,
          surface: 'mobile',
          window_focused: true,
        })
        .catch(() => {
          // Heartbeat failures are non-fatal; next interval retries.
        });
    };

    sendBeat();
    const timer = setInterval(sendBeat, Math.max(5_000, heartbeatIntervalMs));
    const subscription = AppState.addEventListener('change', (nextState) => {
      appState = nextState;
      if (nextState === 'active') {
        sendBeat();
      }
    });

    return () => {
      cancelled = true;
      clearInterval(timer);
      subscription?.remove?.();
    };
  }, [activeAccount, activeClient, deviceClientId, enablePresenceHeartbeat, heartbeatIntervalMs]);

  const value = useMemo<AccountsContextValue>(
    () => ({
      accounts,
      activeAccount,
      activeAccountKey,
      activeClient,
      activeStorage,
      vault: vaultRef.current,
      storage: storageRef.current,
      lastRevokedNotice,
      addAccount,
      updateAccount,
      switchAccount,
      removeAccount,
      getClientForAccount,
      clearRevokedNotice,
    }),
    [
      accounts,
      activeAccount,
      activeAccountKey,
      activeClient,
      activeStorage,
      lastRevokedNotice,
      addAccount,
      updateAccount,
      switchAccount,
      removeAccount,
      getClientForAccount,
      clearRevokedNotice,
    ],
  );

  return <AccountsContext.Provider value={value}>{children}</AccountsContext.Provider>;
}

export function useAccounts(): AccountsContextValue {
  const ctx = useContext(AccountsContext);
  if (!ctx) {
    throw new Error('useAccounts must be used within an AccountsProvider');
  }
  return ctx;
}
