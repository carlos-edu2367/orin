import React from 'react';
import { render, act } from '@testing-library/react-native';
import { QueryClient } from '@tanstack/react-query';
import {
  ProfileScopedStorage,
  SecretStorageViolationError,
} from '../src/storage/ProfileScopedStorage';
import { SecureAccountVault } from '../src/storage/SecureAccountVault';
import { buildAccountKey, type StoredAccount } from '../src/storage/types';
import { AccountsProvider, useAccounts } from '../src/state/AccountsContext';
import { __getMockSecureStoreSnapshot } from './__mocks__/expo-secure-store';

function makeAccount(serverId: string, userId: string, displayName: string): StoredAccount {
  return {
    accountKey: buildAccountKey(serverId, userId),
    serverId,
    serverUrl: `https://${serverId}.orin.dev`,
    serverIdHash: `hash_${serverId}`,
    userId,
    username: userId,
    displayName,
    role: 'member',
    authKind: 'device',
    deviceId: `dev_${userId}`,
    uiLocale: 'en',
    preferredLanguage: 'auto',
    pushMode: 'relay',
    pushUrgencyPolicy: 'all',
    online: true,
    pendingCount: 0,
    addedAt: '2026-12-04T00:00:00.000Z',
  };
}

describe('SecureAccountVault & ProfileScopedStorage isolation', () => {
  it('strictly isolates MMKV namespaces across accounts and servers', () => {
    const storage = new ProfileScopedStorage();
    const keyA = buildAccountKey('srv-home', 'alice');
    const keyB = buildAccountKey('srv-home', 'bob');
    const keyC = buildAccountKey('srv-work', 'alice');

    storage.setString(keyA, 'pulse.active_id', 'pulse_alice_home');
    storage.setString(keyB, 'pulse.active_id', 'pulse_bob_home');
    storage.setString(keyC, 'pulse.active_id', 'pulse_alice_work');

    expect(storage.getString(keyA, 'pulse.active_id')).toBe('pulse_alice_home');
    expect(storage.getString(keyB, 'pulse.active_id')).toBe('pulse_bob_home');
    expect(storage.getString(keyC, 'pulse.active_id')).toBe('pulse_alice_work');

    // Wiping account A must NOT affect B or C
    storage.clearNamespace(keyA);
    expect(storage.getString(keyA, 'pulse.active_id')).toBeNull();
    expect(storage.getString(keyB, 'pulse.active_id')).toBe('pulse_bob_home');
    expect(storage.getString(keyC, 'pulse.active_id')).toBe('pulse_alice_work');
  });

  it('blocks storing any secret-like keys or secret fields in MMKV', () => {
    const storage = new ProfileScopedStorage();
    const keyA = buildAccountKey('srv-home', 'alice');

    for (const forbidden of [
      'access_token',
      'refresh_token',
      'pat_token',
      'push_token',
      'password',
      'user.secret',
      'auth_token',
    ]) {
      expect(() => storage.setString(keyA, forbidden, 'super-secret')).toThrow(
        SecretStorageViolationError,
      );
    }

    expect(() =>
      storage.setJson(keyA, 'profile.cache', {
        displayName: 'Alice',
        nested: { refresh_token: 'leaked_token' },
      }),
    ).toThrow(SecretStorageViolationError);
  });

  it('stores and wipes secrets exclusively in SecureAccountVault', async () => {
    const vault = new SecureAccountVault();
    const keyA = buildAccountKey('srv-home', 'alice');
    const keyB = buildAccountKey('srv-work', 'alice');

    await vault.saveTokens(keyA, {
      accessToken: 'acc_A',
      refreshToken: 'ref_A',
      accessExpiresAt: '2026-12-05T00:00:00Z',
    });
    await vault.saveTokens(keyB, {
      patToken: 'pat_B',
    });

    expect((await vault.getTokens(keyA))?.accessToken).toBe('acc_A');
    expect((await vault.getTokens(keyB))?.patToken).toBe('pat_B');

    const snapshot = __getMockSecureStoreSnapshot();
    expect(Object.keys(snapshot)).toHaveLength(2);

    await vault.deleteTokens(keyA);
    expect(await vault.getTokens(keyA)).toBeNull();
    expect((await vault.getTokens(keyB))?.patToken).toBe('pat_B');
  });

  it('AccountsProvider clears QueryClient on switch and wipes vault + MMKV on remove', async () => {
    const queryClient = new QueryClient();
    const clearSpy = jest.spyOn(queryClient, 'clear');
    const vault = new SecureAccountVault();
    const storage = new ProfileScopedStorage();

    const accountA = makeAccount('srv-a', 'alice', 'Alice');
    const accountB = makeAccount('srv-b', 'bob', 'Bob');

    let latestCtx: ReturnType<typeof useAccounts> | null = null;
    function Harness() {
      latestCtx = useAccounts();
      return null;
    }

    render(
      React.createElement(AccountsProvider, {
        queryClient,
        vault,
        storage,
        enablePresenceHeartbeat: false,
        children: React.createElement(Harness),
      }),
    );

    await act(async () => {
      await latestCtx!.addAccount(accountA, { accessToken: 'tok_A', refreshToken: 'ref_A' });
      await latestCtx!.addAccount(accountB, { accessToken: 'tok_B', refreshToken: 'ref_B' });
    });

    storage.setString(accountA.accountKey, 'draft.message', 'hello from A');
    storage.setString(accountB.accountKey, 'draft.message', 'hello from B');

    clearSpy.mockClear();

    act(() => {
      latestCtx!.switchAccount(accountA.accountKey);
    });

    expect(clearSpy).toHaveBeenCalledTimes(1);
    expect(latestCtx!.activeAccountKey).toBe(accountA.accountKey);
    expect(latestCtx!.activeStorage?.getString('draft.message')).toBe('hello from A');

    await act(async () => {
      await latestCtx!.removeAccount(accountA.accountKey);
    });

    expect(await vault.getTokens(accountA.accountKey)).toBeNull();
    expect(storage.getString(accountA.accountKey, 'draft.message')).toBeNull();
    expect((await vault.getTokens(accountB.accountKey))?.accessToken).toBe('tok_B');
    expect(storage.getString(accountB.accountKey, 'draft.message')).toBe('hello from B');
    expect(latestCtx!.activeAccountKey).toBe(accountB.accountKey);
  });
});
