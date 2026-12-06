import * as Crypto from 'expo-crypto';
import * as FileSystem from 'expo-file-system';
import { Sha256Hasher, sha256Hex } from '../src/api/sha256';

// eslint-disable-next-line @typescript-eslint/no-require-imports
const nodeCrypto = require('crypto') as {
  createHash(alg: string): {
    update(data: Uint8Array): { digest(encoding: 'hex'): string };
  };
};

function encodeBytesToBase64(bytes: Uint8Array): string {
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  let out = '';
  for (let i = 0; i < bytes.length; i += 3) {
    const b0 = bytes[i];
    const hasB1 = i + 1 < bytes.length;
    const hasB2 = i + 2 < bytes.length;
    const b1 = hasB1 ? bytes[i + 1] : 0;
    const b2 = hasB2 ? bytes[i + 2] : 0;
    out += alphabet[b0 >> 2];
    out += alphabet[((b0 & 0x03) << 4) | (b1 >> 4)];
    out += hasB1 ? alphabet[((b1 & 0x0f) << 2) | (b2 >> 6)] : '=';
    out += hasB2 ? alphabet[b2 & 0x3f] : '=';
  }
  return out;
}
import { OrinMobileClient } from '../src/api/OrinMobileClient';
import { OrinApiError, type MobileCompatibilityResponse } from '../src/api/types';
import {
  compareSemver,
  decodeBase64ToBytes,
  defaultComputeFileSha256,
  downloadAndVerifyApk,
  evaluateUpdateAvailability,
  isValidSha256Hex,
  verifyApkSha256,
} from '../src/api/apkUpdater';
import type { AccountTokens } from '../src/storage/types';

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'Error',
    headers: new Headers({ 'Content-Type': 'application/json' }),
    json: async () => body,
    text: async () => JSON.stringify(body),
  } as unknown as Response;
}

describe('OrinMobileClient contracts & single-flight refresh', () => {
  it('deduplicates concurrent 401 token refreshes into a single POST /v1/auth/devices/refresh', async () => {
    let tokens: AccountTokens = {
      accessToken: 'expired_access',
      refreshToken: 'refresh_1',
      accessExpiresAt: '2026-12-05T00:00:00Z',
      refreshExpiresAt: '2027-01-01T00:00:00Z',
      patToken: null,
      pushToken: null,
    };

    let refreshCalls = 0;
    const fetchMock = jest.fn(async (url: string, init?: RequestInit): Promise<Response> => {
      const authHeader = (init?.headers as Record<string, string>)?.Authorization;

      if (url.endsWith('/v1/auth/devices/refresh')) {
        refreshCalls += 1;
        await new Promise<void>((resolve) => setTimeout(() => resolve(), 15));
        return jsonResponse({
          device: {
            device_id: 'dev_1',
            user_id: 'u_1',
            device_name: 'Pixel',
            platform: 'android',
            scopes: ['pulse'],
          },
          access_token: 'fresh_access_2',
          refresh_token: 'refresh_2',
          token_type: 'Bearer',
          access_expires_at: '2026-12-06T00:00:00Z',
          refresh_expires_at: '2027-01-02T00:00:00Z',
        });
      }

      if (authHeader === 'Bearer expired_access') {
        return jsonResponse({ error: { code: 'token_expired', message: 'Expired' } }, 401);
      }

      expect(authHeader).toBe('Bearer fresh_access_2');
      return jsonResponse({ items: [] });
    });

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com/',
      getTokens: async () => tokens,
      onTokensRefreshed: (pair) => {
        tokens = {
          ...tokens,
          accessToken: pair.access_token,
          refreshToken: pair.refresh_token,
          accessExpiresAt: pair.access_expires_at,
          refreshExpiresAt: pair.refresh_expires_at,
        };
      },
      fetchImpl: fetchMock,
      nowMs: () => Date.parse('2026-12-04T12:00:00Z'),
    });

    const [r1, r2, r3] = await Promise.all([
      client.listPulses(),
      client.listPulses(),
      client.listPulses(),
    ]);

    expect(r1).toEqual([]);
    expect(r2).toEqual([]);
    expect(r3).toEqual([]);
    expect(refreshCalls).toBe(1);
    expect(tokens.accessToken).toBe('fresh_access_2');
    expect(tokens.refreshToken).toBe('refresh_2');
  });

  it('calls onRevoked when refresh endpoint returns 401 (replay or revoked device)', async () => {
    const onRevoked = jest.fn();
    const fetchMock = jest.fn(async (url: string): Promise<Response> => {
      if (url.endsWith('/v1/auth/devices/refresh')) {
        return jsonResponse(
          { error: { code: 'refresh_replay_detected', message: 'Device revoked' } },
          401,
        );
      }
      return jsonResponse({ error: { code: 'expired', message: 'Expired' } }, 401);
    });

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      getTokens: async () => ({
        accessToken: 'old_tok',
        refreshToken: 'replayed_ref',
        accessExpiresAt: '2026-12-05T00:00:00Z',
        refreshExpiresAt: '2027-01-01T00:00:00Z',
        patToken: null,
        pushToken: null,
      }),
      onRevoked,
      fetchImpl: fetchMock,
      nowMs: () => Date.parse('2026-12-04T12:00:00Z'),
    });

    await expect(client.listPulses()).rejects.toThrow(OrinApiError);
    expect(onRevoked).toHaveBeenCalledWith('refresh_replay_detected');
  });

  it('sends exact message contract (not content), Bearer SSE (never ?ticket=), and reads server_id_hash', async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    const fetchMock = jest.fn(async (url: string, init?: RequestInit): Promise<Response> => {
      calls.push({ url, init });
      if (url.endsWith('/v1/mobile/compatibility')) {
        return jsonResponse({
          min_apk_version: '1.0.0',
          latest_apk_version: '1.0.0',
          apk_download_url: null,
          sha256: null,
          supported_push_modes: ['relay', 'direct_sse'],
          server_version: '1.0.0',
          server_id_hash: 'a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4',
        });
      }
      if (url.includes('/messages')) {
        return jsonResponse({ conversation_id: 'conv_1', turn_id: 'turn_9' });
      }
      if (url.includes('/events')) {
        return jsonResponse({ ok: true });
      }
      if (url.includes('/decision')) {
        return jsonResponse({ initiative: { initiative_id: 'init_1', state: 'approved' } });
      }
      return jsonResponse({});
    });

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      getTokens: async () => ({
        accessToken: 'acc_live_123',
        refreshToken: 'ref_live_123',
        accessExpiresAt: '2026-12-10T00:00:00Z',
        refreshExpiresAt: '2027-01-01T00:00:00Z',
        patToken: null,
        pushToken: null,
      }),
      fetchImpl: fetchMock,
      nowMs: () => Date.parse('2026-12-04T12:00:00Z'),
    });

    const compat = await client.getCompatibility();
    expect(compat.server_id_hash).toBe('a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4');

    await client.sendPulseMessage('conv_1', { message: 'Good morning', live_mode: true });
    const msgCall = calls.find((c) => c.url.includes('/conversations/conv_1/messages'));
    expect(msgCall).toBeDefined();
    const sentBody = JSON.parse(String(msgCall?.init?.body));
    expect(sentBody).toEqual({
      message: 'Good morning',
      code_mode: 'pulse',
      live_mode: true,
    });
    expect(sentBody).not.toHaveProperty('content');

    await client.openConversationEvents('conv_1', { after: 42 });
    const sseCall = calls.find((c) => c.url.includes('/conversations/conv_1/events'));
    expect(sseCall?.url).toBe('https://orin.example.com/v1/conversations/conv_1/events?after=42');
    expect(sseCall?.url).not.toContain('ticket=');
    expect((sseCall?.init?.headers as Record<string, string>)?.Authorization).toBe(
      'Bearer acc_live_123',
    );

    await client.decideInitiative('init_1', { decision: 'approve' });
    const decCall = calls.find((c) => c.url.includes('/initiatives/init_1/decision'));
    expect(JSON.parse(String(decCall?.init?.body))).toMatchObject({
      decision: 'approve',
      resolved_via: 'android',
    });
  });

  it('sends atomic native acceptInvite request without browser Origin/Cookie headers', async () => {
    const fetchMock = jest.fn(async (_url: string, _init?: RequestInit): Promise<Response> =>
      jsonResponse(
        {
          device: {
            device_id: 'dev_new',
            user_id: 'u_9',
            device_name: 'Pixel 9',
            platform: 'android',
            scopes: ['pulse'],
          },
          access_token: 'acc_inv',
          refresh_token: 'ref_inv',
          token_type: 'Bearer',
          access_expires_at: '2026-12-10T00:00:00Z',
          refresh_expires_at: '2027-01-01T00:00:00Z',
          user: {
            user_id: 'u_9',
            username: 'clara',
            display_name: 'Clara',
            role: 'member',
            active: true,
            must_change_password: false,
          },
          capabilities: { user_admin: true },
        },
        201,
      ),
    );

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      fetchImpl: fetchMock,
    });

    const accepted = await client.acceptInviteNative('tok_xyz', {
      username: 'clara',
      password: 'strong-password-123',
      display_name: 'Clara',
      device_name: 'Pixel 9',
    });

    expect(accepted.device.device_id).toBe('dev_new');
    expect(accepted.user.username).toBe('clara');
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('https://orin.example.com/v1/auth/invites/tok_xyz/accept');
    const headers = (init?.headers ?? {}) as Record<string, string>;
    expect(headers.Origin).toBeUndefined();
    expect(headers.Cookie).toBeUndefined();
    expect(headers['Sec-Fetch-Site']).toBeUndefined();
    expect(JSON.parse(String(init?.body))).toMatchObject({
      username: 'clara',
      device_name: 'Pixel 9',
      platform: 'android',
    });
  });

  it('calls GET /v1/auth/me with explicit or stored Bearer token (B2)', async () => {
    const fetchMock = jest.fn(async (url: string, init?: RequestInit): Promise<Response> => {
      expect(url).toBe('https://orin.example.com/v1/auth/me');
      const headers = (init?.headers ?? {}) as Record<string, string>;
      expect(headers.Authorization).toBe('Bearer fresh_pair_token');
      return jsonResponse({
        user: {
          user_id: 'user_real_1',
          username: 'carlos',
          display_name: 'Carlos',
          role: 'admin',
          active: true,
          must_change_password: false,
          ui_locale: 'pt-BR',
          preferred_language: 'pt-BR',
        },
        capabilities: { user_admin: true },
      });
    });

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      fetchImpl: fetchMock,
    });

    const me = await client.getMe('fresh_pair_token');
    expect(me.user.user_id).toBe('user_real_1');
    expect(me.user.ui_locale).toBe('pt-BR');
  });

  it('parses real backend Discord guilds & guild channels envelopes (B3)', async () => {
    const fetchMock = jest.fn(async (url: string): Promise<Response> => {
      if (url.endsWith('/v1/discord/guilds')) {
        return jsonResponse({
          guilds: [
            { id: '111111111111111111', name: 'Orin HQ', icon: null },
          ],
          invite_url: 'https://discord.com/oauth2/authorize',
          message_content_intent: 'enabled',
          bot_application_id: '999999999999999999',
          bot_username: 'OrinBot',
        });
      }
      if (url.endsWith('/v1/discord/guilds/111111111111111111/channels')) {
        return jsonResponse({
          guild_id: '111111111111111111',
          channels: [
            { id: '222222222222222222', name: 'general', type: 0 },
            { id: '333333333333333333', name: 'pulse-alerts', type: 0 },
          ],
          members: [{ id: '444444444444444444', display_name: 'Carlos' }],
          members_intent_missing: false,
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      fetchImpl: fetchMock,
    });

    const guilds = await client.listDiscordGuilds();
    expect(guilds).toEqual([{ id: '111111111111111111', name: 'Orin HQ', icon: null }]);

    const channels = await client.listDiscordGuildChannels('111111111111111111');
    expect(channels).toHaveLength(2);
    expect(channels[1].name).toBe('pulse-alerts');
  });

  it('unwraps nested { preferences, user } envelope on GET and PATCH /v1/auth/preferences (M1)', async () => {
    const fetchMock = jest.fn(async (_url: string, init?: RequestInit): Promise<Response> => {
      if (init?.method === 'PATCH') {
        return jsonResponse({
          user: {
            user_id: 'u_1',
            username: 'carlos',
            display_name: 'Carlos',
            role: 'admin',
            active: true,
            must_change_password: false,
          },
          preferences: {
            display_name: 'Carlos',
            ui_locale: 'pt-BR',
            preferred_language: 'pt-BR',
            experience_mode: 'developer',
          },
        });
      }
      return jsonResponse({
        preferences: {
          display_name: 'Carlos',
          ui_locale: 'en',
          preferred_language: 'auto',
          experience_mode: 'standard',
        },
        user: {
          user_id: 'u_1',
          username: 'carlos',
          display_name: 'Carlos',
          role: 'admin',
          active: true,
          must_change_password: false,
        },
      });
    });

    const client = new OrinMobileClient({
      serverUrl: 'https://orin.example.com',
      fetchImpl: fetchMock,
    });

    const got = await client.getPreferences();
    expect(got).toEqual({
      display_name: 'Carlos',
      ui_locale: 'en',
      preferred_language: 'auto',
      experience_mode: 'standard',
    });

    const updated = await client.updatePreferences({ ui_locale: 'pt-BR', preferred_language: 'pt-BR' });
    expect(updated.ui_locale).toBe('pt-BR');
    expect(updated.preferred_language).toBe('pt-BR');
  });
});

describe('apkUpdater SemVer, downgrade block, HTTPS enforcement & constant-time SHA-256', () => {
  const validSha = 'a'.repeat(64);
  const baseCompat: MobileCompatibilityResponse = {
    min_apk_version: '1.0.0',
    latest_apk_version: '1.1.0',
    apk_download_url: 'https://github.com/orin/releases/download/v1.1.0/orin-pulse-v1.1.0-arm64-v8a.apk',
    sha256: validSha,
    supported_push_modes: ['relay', 'direct_sse'],
    server_version: '1.1.0',
    server_id_hash: 'deadbeef'.repeat(4),
  };

  it('compares SemVer accurately', () => {
    expect(compareSemver('1.0.0', '1.0.0')).toBe(0);
    expect(compareSemver('1.0.0', '1.0.1')).toBe(-1);
    expect(compareSemver('1.2.0', '1.1.9')).toBe(1);
    expect(compareSemver('1.0.0-rc.1', '1.0.0')).toBe(-1);
  });

  it('allows valid HTTPS upgrade and flags required updates below min_apk_version', () => {
    const optional = evaluateUpdateAvailability('1.0.0', baseCompat);
    expect(optional.updateAvailable).toBe(true);
    expect(optional.required).toBe(false);
    expect(optional.downloadUrl).toBe(baseCompat.apk_download_url);

    const mandatory = evaluateUpdateAvailability('0.9.5', baseCompat);
    expect(mandatory.updateAvailable).toBe(true);
    expect(mandatory.required).toBe(true);
  });

  it('strictly blocks downgrades and non-HTTPS download URLs', () => {
    const downgrade = evaluateUpdateAvailability('2.0.0', baseCompat);
    expect(downgrade.updateAvailable).toBe(false);
    expect(downgrade.blockedReason).toBe('downgrade_blocked');

    const insecure = evaluateUpdateAvailability('1.0.0', {
      ...baseCompat,
      apk_download_url: 'http://insecure.example.com/orin.apk',
    });
    expect(insecure.updateAvailable).toBe(false);
    expect(insecure.blockedReason).toBe('insecure_download_url');
  });

  it('verifies SHA-256 in constant time and rejects malformed/mismatched digests', () => {
    expect(verifyApkSha256(validSha, validSha.toUpperCase())).toBe(true);
    expect(verifyApkSha256('b'.repeat(64), validSha)).toBe(false);
    expect(verifyApkSha256('short', validSha)).toBe(false);
  });

  it('downloadAndVerifyApk succeeds on matching SHA-256 and fails closed deleting APK on mismatch (M5)', async () => {
    const evaluation = evaluateUpdateAvailability('1.0.0', baseCompat);
    const downloadAsync = jest.fn(async (_url: string, fileUri: string) => ({
      uri: fileUri,
      status: 200,
    }));
    const deleteAsync = jest.fn(async () => undefined);

    const okResult = await downloadAndVerifyApk(evaluation, {
      cacheDirectory: 'file:///cache/',
      downloadAsync,
      deleteAsync,
      computeFileSha256: async () => validSha,
    });
    expect(okResult).toEqual({
      ok: true,
      fileUri: 'file:///cache/orin-pulse-1.1.0.apk',
      sha256: validSha,
    });
    expect(deleteAsync).not.toHaveBeenCalled();

    const mismatchResult = await downloadAndVerifyApk(evaluation, {
      cacheDirectory: 'file:///cache/',
      downloadAsync,
      deleteAsync,
      computeFileSha256: async () => 'b'.repeat(64),
    });
    expect(mismatchResult).toEqual({
      ok: false,
      reason: 'checksum_mismatch',
      expectedSha256: validSha,
      actualSha256: 'b'.repeat(64),
    });
    expect(deleteAsync).toHaveBeenCalledWith('file:///cache/orin-pulse-1.1.0.apk', {
      idempotent: true,
    });
  });

  it('rejects null, empty, and malformed sha256 fail-closed in evaluateUpdateAvailability and downloadAndVerifyApk (R2-S1)', async () => {
    const nullShaEval = evaluateUpdateAvailability('1.0.0', {
      ...baseCompat,
      sha256: null,
    });
    expect(nullShaEval.updateAvailable).toBe(false);
    expect(nullShaEval.expectedSha256).toBeNull();
    expect(nullShaEval.blockedReason).toBe('missing_checksum');

    const emptyShaEval = evaluateUpdateAvailability('1.0.0', {
      ...baseCompat,
      sha256: '   ',
    });
    expect(emptyShaEval.updateAvailable).toBe(false);
    expect(emptyShaEval.expectedSha256).toBeNull();
    expect(emptyShaEval.blockedReason).toBe('missing_checksum');

    const malformedShaEval = evaluateUpdateAvailability('1.0.0', {
      ...baseCompat,
      sha256: 'not-a-valid-sha256',
    });
    expect(malformedShaEval.updateAvailable).toBe(false);
    expect(malformedShaEval.expectedSha256).toBeNull();
    expect(malformedShaEval.blockedReason).toBe('invalid_checksum');
    expect(isValidSha256Hex(validSha)).toBe(true);
    expect(isValidSha256Hex('')).toBe(false);
    expect(isValidSha256Hex(null)).toBe(false);

    // Even if a caller crafts an UpdateEvaluation with updateAvailable: true and null/empty/malformed expectedSha256,
    // downloadAndVerifyApk MUST reject fail-closed BEFORE downloading anything.
    const downloadAsync = jest.fn(async (_url: string, fileUri: string) => ({
      uri: fileUri,
      status: 200,
    }));

    const forcedNull = await downloadAndVerifyApk(
      {
        currentVersion: '1.0.0',
        latestVersion: '1.1.0',
        minVersion: '1.0.0',
        updateAvailable: true,
        required: false,
        downloadUrl: baseCompat.apk_download_url,
        expectedSha256: null,
        blockedReason: null,
      },
      { downloadAsync },
    );
    expect(forcedNull).toEqual({
      ok: false,
      reason: 'missing_checksum',
      expectedSha256: null,
    });

    const forcedEmpty = await downloadAndVerifyApk(
      {
        currentVersion: '1.0.0',
        latestVersion: '1.1.0',
        minVersion: '1.0.0',
        updateAvailable: true,
        required: false,
        downloadUrl: baseCompat.apk_download_url,
        expectedSha256: '',
        blockedReason: null,
      },
      { downloadAsync },
    );
    expect(forcedEmpty).toEqual({
      ok: false,
      reason: 'missing_checksum',
      expectedSha256: null,
    });

    const forcedInvalid = await downloadAndVerifyApk(
      {
        currentVersion: '1.0.0',
        latestVersion: '1.1.0',
        minVersion: '1.0.0',
        updateAvailable: true,
        required: false,
        downloadUrl: baseCompat.apk_download_url,
        expectedSha256: 'xyz123',
        blockedReason: null,
      },
      { downloadAsync },
    );
    expect(forcedInvalid).toEqual({
      ok: false,
      reason: 'invalid_checksum',
      expectedSha256: 'xyz123',
    });

    expect(downloadAsync).not.toHaveBeenCalled();
  });

  it('streams binary SHA-256 in chunks matching Node crypto bit-for-bit without loading full APK into RAM and fails closed on missing file (R2-S1)', async () => {
    const decoded = decodeBase64ToBytes('bW9jay1hcGstYnl0ZXM=');
    expect(decoded).toBeInstanceOf(Uint8Array);
    expect(decoded.byteLength).toBe(14);
    expect(String.fromCharCode(...Array.from(decoded))).toBe('mock-apk-bytes');
    expect(decodeBase64ToBytes('').byteLength).toBe(0);

    // 1. Validate FIPS 180-4 SHA-256 test vectors and boundary block sizes against Node's native crypto
    expect(sha256Hex(new Uint8Array(0))).toBe(
      'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855',
    );
    expect(sha256Hex(new Uint8Array([97, 98, 99]))).toBe(
      'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
    );
    for (const size of [1, 55, 56, 63, 64, 65, 119, 120, 128, 1025]) {
      const sample = new Uint8Array(size);
      for (let i = 0; i < size; i += 1) {
        sample[i] = (i * 31 + 17) & 0xff;
      }
      const expected = nodeCrypto.createHash('sha256').update(sample).digest('hex');
      expect(sha256Hex(sample)).toBe(expected);
    }

    // Irregular multi-chunk streaming produces identical digest to single-pass hash
    const multiBuf = new Uint8Array(200_000);
    for (let i = 0; i < multiBuf.length; i += 1) {
      multiBuf[i] = (i * 131 + 7) & 0xff;
    }
    const expectedMulti = nodeCrypto.createHash('sha256').update(multiBuf).digest('hex');
    const incremental = new Sha256Hasher();
    incremental.update(multiBuf.subarray(0, 13));
    incremental.update(multiBuf.subarray(13, 64));
    incremental.update(multiBuf.subarray(64, 65_540));
    incremental.update(multiBuf.subarray(65_540));
    expect(incremental.digestHex()).toBe(expectedMulti);

    // 2. Verify defaultComputeFileSha256 reads via chunked position/length without calling Crypto.digestStringAsync
    const readSpy = FileSystem.readAsStringAsync as jest.Mock;
    const infoSpy = FileSystem.getInfoAsync as jest.Mock;
    const cryptoModule = Crypto as unknown as { digestStringAsync: jest.Mock };
    cryptoModule.digestStringAsync.mockClear();
    readSpy.mockClear();
    infoSpy.mockClear();

    infoSpy.mockResolvedValueOnce({
      exists: true,
      uri: 'file:///cache/large.apk',
      size: multiBuf.length,
      isDirectory: false,
    });
    const chunkCalls: Array<{ position?: number; length?: number }> = [];
    readSpy.mockImplementation(
      async (_uri: string, opts?: { encoding?: string; position?: number; length?: number }) => {
        chunkCalls.push({ position: opts?.position, length: opts?.length });
        const start = opts?.position ?? 0;
        const end = opts?.length != null ? start + opts.length : multiBuf.length;
        return encodeBytesToBase64(multiBuf.subarray(start, end));
      },
    );

    const streamedHex = await defaultComputeFileSha256('file:///cache/large.apk', 64 * 1024);
    expect(streamedHex).toBe(expectedMulti);
    // 200,000 bytes / 65,536 bytes = 4 chunks (never reads the full file in one call)
    expect(chunkCalls).toEqual([
      { position: 0, length: 65536 },
      { position: 65536, length: 65536 },
      { position: 131072, length: 65536 },
      { position: 196608, length: 3392 },
    ]);
    expect(cryptoModule.digestStringAsync).not.toHaveBeenCalled();

    // 3. Fails closed and deletes APK if file is missing or unreadable during verification
    infoSpy.mockResolvedValueOnce({
      exists: false,
      uri: 'file:///cache/orin-pulse-1.1.0.apk',
      isDirectory: false,
    });
    await expect(defaultComputeFileSha256('file:///cache/orin-pulse-1.1.0.apk')).rejects.toThrow(
      'Downloaded APK file does not exist',
    );

    infoSpy.mockResolvedValueOnce({
      exists: false,
      uri: 'file:///cache/orin-pulse-1.1.0.apk',
      isDirectory: false,
    });
    const deleteAsync = jest.fn(async () => undefined);
    const evaluation = evaluateUpdateAvailability('1.0.0', baseCompat);
    const result = await downloadAndVerifyApk(evaluation, {
      cacheDirectory: 'file:///cache/',
      downloadAsync: async (_url, fileUri) => ({ uri: fileUri, status: 200 }),
      deleteAsync,
    });
    expect(result).toEqual({
      ok: false,
      reason: 'checksum_mismatch',
      expectedSha256: validSha,
      actualSha256: null,
    });
    expect(deleteAsync).toHaveBeenCalledWith('file:///cache/orin-pulse-1.1.0.apk', {
      idempotent: true,
    });
    expect(cryptoModule.digestStringAsync).not.toHaveBeenCalled();

    // Restore default mock implementation for subsequent tests
    readSpy.mockImplementation(async () => 'bW9jay1hcGstYnl0ZXM=');
  });
});
