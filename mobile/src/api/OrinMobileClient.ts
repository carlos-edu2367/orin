import * as Crypto from 'expo-crypto';
import * as FileSystem from 'expo-file-system';
import type { AccountTokens, AuthKind } from '../storage/types';
import { buildQueryString } from '../utils/url';
import {
  SseFrameParser,
  streamSseOverXhr,
  XhrHttpError,
  type SseFrame,
} from './mobileStreamClient';
import {
  OrinApiError,
  type AcceptInviteNativeInput,
  type AcceptInviteNativeResponse,
  type AuthMeResponse,
  type ConversationRecord,
  type CreateObjectiveInput,
  type CreatePulseInput,
  type DeviceRecordPublic,
  type DeviceTokenPair,
  type DiscordChannel,
  type DiscordGuild,
  type DiscordIntegrationState,
  type DiscordPulseRoute,
  type EnsurePulseConversationResponse,
  type FeedInstructionsRecord,
  type HealthResponse,
  type InitiativeDecisionInput,
  type InitiativeDecisionResponse,
  type InvitePreview,
  type MobileCompatibilityResponse,
  type MobileNotificationDetail,
  type ObjectiveCheckNowResponse,
  type PairWithCodeInput,
  type PairWithPasswordInput,
  type PreferencesEnvelopeResponse,
  type PresenceHeartbeatInput,
  type PresenceHeartbeatResponse,
  type PulseFeedResponse,
  type PulseFeedTab,
  type PulseInstance,
  type PulseLibraryResponse,
  type PulseLibraryTab,
  type PulseLibraryTextPreview,
  type PulseObjective,
  type ReflectNowResponse,
  type RegisterPushInput,
  type RegisterPushResponse,
  type ResolveProactiveActionInput,
  type ResolveProactiveActionResponse,
  type SendPulseMessageInput,
  type SendPulseMessageResponse,
  type StreamTicketPurpose,
  type StreamTicketResponse,
  type TestDiscordInput,
  type TestPushResponse,
  type UpdateDiscordConfigInput,
  type UpdateFeedInstructionsInput,
  type UpdateObjectiveInput,
  type UpdatePreferencesInput,
  type UpdatePulseInput,
  type UploadedFileRecord,
  type UpsertDiscordPulseRouteInput,
  type UserPreferences,
} from './types';

function sanitizeCacheSegment(raw: string, fallback: string): string {
  const cleaned = raw.replace(/[^a-zA-Z0-9._-]/g, '_').replace(/\.+/g, '.').slice(0, 80);
  if (!cleaned || cleaned === '.' || cleaned === '..') {
    return fallback;
  }
  return cleaned;
}

export async function clearAccountLibraryCache(accountScope: string): Promise<void> {
  const baseDir = FileSystem.cacheDirectory ?? FileSystem.documentDirectory;
  if (!baseDir) return;
  const safeScope = sanitizeCacheSegment(accountScope, 'default');
  const scopeDir = `${baseDir}orin-library/${safeScope}`;
  try {
    await FileSystem.deleteAsync(scopeDir, { idempotent: true });
  } catch {
    // Best-effort cache cleanup.
  }
}

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export interface OrinMobileClientConfig {
  readonly serverUrl: string;
  readonly authKind?: AuthKind;
  readonly getTokens?: () => Promise<AccountTokens | null>;
  readonly onTokensRefreshed?: (pair: DeviceTokenPair) => Promise<void> | void;
  readonly onRevoked?: (reason: string) => Promise<void> | void;
  readonly fetchImpl?: FetchLike;
  readonly nowMs?: () => number;
  readonly refreshSkewSeconds?: number;
}

const DEFAULT_REFRESH_SKEW_SECONDS = 60;

function generateIdempotencyKey(): string {
  try {
    if (typeof Crypto?.randomUUID === 'function') {
      return `mob_${Crypto.randomUUID()}`;
    }
  } catch {
    // Fallback below.
  }
  const randomPart = Math.random().toString(36).slice(2, 12);
  return `mob_${Date.now().toString(36)}_${randomPart}`;
}

async function parseErrorBody(response: Response): Promise<{
  message: string;
  code: string;
  category: string;
  retryable: boolean;
}> {
  try {
    const data = (await response.json()) as {
      error?: { message?: string; code?: string; category?: string; retryable?: boolean };
      detail?: string;
    };
    if (data?.error) {
      return {
        message: data.error.message ?? `HTTP ${response.status}`,
        code: data.error.code ?? `http_${response.status}`,
        category: data.error.category ?? 'HTTP',
        retryable: Boolean(data.error.retryable),
      };
    }
    if (typeof data?.detail === 'string') {
      return {
        message: data.detail,
        code: `http_${response.status}`,
        category: 'HTTP',
        retryable: response.status >= 500,
      };
    }
  } catch {
    // Fallback to status text below.
  }
  return {
    message: response.statusText || `HTTP ${response.status}`,
    code: `http_${response.status}`,
    category: 'HTTP',
    retryable: response.status >= 500,
  };
}

export class OrinMobileClient {
  readonly serverUrl: string;
  private readonly authKind: AuthKind;
  private readonly getTokens?: () => Promise<AccountTokens | null>;
  private readonly onTokensRefreshed?: (pair: DeviceTokenPair) => Promise<void> | void;
  private readonly onRevoked?: (reason: string) => Promise<void> | void;
  private readonly fetchImpl: FetchLike;
  private readonly hasCustomFetch: boolean;
  private readonly nowMs: () => number;
  private readonly refreshSkewMs: number;
  private refreshInFlight: Promise<DeviceTokenPair> | null = null;

  constructor(config: OrinMobileClientConfig) {
    this.serverUrl = config.serverUrl.trim().replace(/\/+$/, '');
    this.authKind = config.authKind ?? 'device';
    this.getTokens = config.getTokens;
    this.onTokensRefreshed = config.onTokensRefreshed;
    this.onRevoked = config.onRevoked;
    this.hasCustomFetch = typeof config.fetchImpl === 'function';
    this.fetchImpl = config.fetchImpl ?? ((input, init) => fetch(input, init));
    this.nowMs = config.nowMs ?? (() => Date.now());
    this.refreshSkewMs = (config.refreshSkewSeconds ?? DEFAULT_REFRESH_SKEW_SECONDS) * 1000;
  }

  private url(path: string): string {
    const normalizedPath = path.startsWith('/') ? path : `/${path}`;
    return `${this.serverUrl}${normalizedPath}`;
  }

  private isNearExpiry(expiresAt: string | null): boolean {
    if (!expiresAt) return false;
    const expiryMs = Date.parse(expiresAt);
    if (Number.isNaN(expiryMs)) return false;
    return expiryMs - this.nowMs() <= this.refreshSkewMs;
  }

  /**
   * Single-flight token refresh against `POST /v1/auth/devices/refresh`.
   * Triggers `onRevoked` on 401/403 (e.g. token replay or revoked device).
   */
  async refreshDeviceTokens(): Promise<DeviceTokenPair> {
    if (this.refreshInFlight) {
      return this.refreshInFlight;
    }

    const executeRefresh = async (): Promise<DeviceTokenPair> => {
      const current = this.getTokens ? await this.getTokens() : null;
      const refreshToken = current?.refreshToken;
      if (!refreshToken) {
        if (this.onRevoked) {
          await this.onRevoked('missing_refresh_token');
        }
        throw new OrinApiError('No refresh token available', {
          status: 401,
          code: 'missing_refresh_token',
          category: 'AUTH',
        });
      }

      const response = await this.fetchImpl(this.url('/v1/auth/devices/refresh'), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          Accept: 'application/json',
        },
        body: JSON.stringify({ refresh_token: refreshToken }),
      });

      if (response.status === 401 || response.status === 403) {
        const err = await parseErrorBody(response);
        if (this.onRevoked) {
          await this.onRevoked(err.code || 'refresh_revoked');
        }
        throw new OrinApiError(err.message, {
          status: response.status,
          code: err.code,
          category: 'AUTH',
          retryable: false,
        });
      }

      if (!response.ok) {
        const err = await parseErrorBody(response);
        throw new OrinApiError(err.message, {
          status: response.status,
          code: err.code,
          category: err.category,
          retryable: err.retryable,
        });
      }

      const pair = (await response.json()) as DeviceTokenPair;
      if (this.onTokensRefreshed) {
        await this.onTokensRefreshed(pair);
      }
      return pair;
    };

    this.refreshInFlight = executeRefresh().finally(() => {
      this.refreshInFlight = null;
    });

    return this.refreshInFlight;
  }

  private async resolveBearerToken(): Promise<string | null> {
    if (!this.getTokens) return null;
    const tokens = await this.getTokens();
    if (!tokens) return null;

    if (this.authKind === 'pat') {
      return tokens.patToken;
    }

    if (tokens.accessToken && !this.isNearExpiry(tokens.accessExpiresAt)) {
      return tokens.accessToken;
    }

    if (tokens.refreshToken) {
      const refreshed = await this.refreshDeviceTokens();
      return refreshed.access_token;
    }

    return tokens.accessToken;
  }

  private async requestJson<T>(
    path: string,
    options: {
      method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
      body?: unknown;
      auth?: boolean;
      bearerOverride?: string | null;
      signal?: AbortSignal;
      timeoutMs?: number;
      expectEmpty?: boolean;
      idempotencyKey?: string;
    } = {},
  ): Promise<T> {
    const method = options.method ?? 'GET';
    const useAuth = options.auth !== false;

    const execute = async (bearerOverride?: string | null): Promise<Response> => {
      const headers: Record<string, string> = {
        Accept: 'application/json',
      };
      if (options.body !== undefined) {
        headers['Content-Type'] = 'application/json';
      }
      if (options.idempotencyKey) {
        headers['Idempotency-Key'] = options.idempotencyKey;
      }
      if (useAuth) {
        const token = bearerOverride !== undefined ? bearerOverride : await this.resolveBearerToken();
        if (token) {
          headers.Authorization = `Bearer ${token}`;
        }
      }
      let timeoutHandle: ReturnType<typeof setTimeout> | null = null;
      let effectiveSignal = options.signal;
      if (
        !effectiveSignal &&
        typeof options.timeoutMs === 'number' &&
        options.timeoutMs > 0 &&
        typeof AbortController !== 'undefined'
      ) {
        const controller = new AbortController();
        effectiveSignal = controller.signal;
        timeoutHandle = setTimeout(() => controller.abort(), options.timeoutMs);
      }
      try {
        return await this.fetchImpl(this.url(path), {
          method,
          headers,
          body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
          signal: effectiveSignal,
        });
      } finally {
        if (timeoutHandle !== null) {
          clearTimeout(timeoutHandle);
        }
      }
    };

    let response = await execute(options.bearerOverride);

    if (
      response.status === 401 &&
      useAuth &&
      options.bearerOverride === undefined &&
      this.authKind === 'device'
    ) {
      const refreshed = await this.refreshDeviceTokens();
      response = await execute(refreshed.access_token);
    }

    if (!response.ok) {
      const err = await parseErrorBody(response);
      throw new OrinApiError(err.message, {
        status: response.status,
        code: err.code,
        category: err.category,
        retryable: err.retryable,
      });
    }

    if (options.expectEmpty || response.status === 204) {
      return undefined as T;
    }

    return (await response.json()) as T;
  }

  // ---- Health & Compatibility ----

  checkHealth(signal?: AbortSignal, timeoutMs = 10000): Promise<HealthResponse> {
    return this.requestJson<HealthResponse>('/healthz', { auth: false, signal, timeoutMs });
  }

  getCompatibility(
    signal?: AbortSignal,
    timeoutMs = 10000,
  ): Promise<MobileCompatibilityResponse> {
    return this.requestJson<MobileCompatibilityResponse>('/v1/mobile/compatibility', {
      auth: false,
      signal,
      timeoutMs,
    });
  }

  // ---- Pairing & Magic Invites ----

  pairWithCode(input: PairWithCodeInput): Promise<DeviceTokenPair> {
    return this.requestJson<DeviceTokenPair>('/v1/auth/devices/pair', {
      method: 'POST',
      auth: false,
      body: {
        pairing_code: input.pairing_code,
        device_name: input.device_name,
        platform: input.platform ?? 'android',
        ...(input.scopes ? { scopes: input.scopes } : {}),
        ...(input.push_token ? { push_token: input.push_token } : {}),
      },
    });
  }

  pairWithPassword(input: PairWithPasswordInput): Promise<DeviceTokenPair> {
    return this.requestJson<DeviceTokenPair>('/v1/auth/devices/pair', {
      method: 'POST',
      auth: false,
      body: {
        username: input.username,
        password: input.password,
        device_name: input.device_name,
        platform: input.platform ?? 'android',
        ...(input.scopes ? { scopes: input.scopes } : {}),
        ...(input.push_token ? { push_token: input.push_token } : {}),
      },
    });
  }

  inspectInvite(token: string): Promise<InvitePreview> {
    return this.requestJson<InvitePreview>(
      `/v1/auth/invites/${encodeURIComponent(token)}`,
      { auth: false },
    );
  }

  acceptInviteNative(
    token: string,
    input: AcceptInviteNativeInput,
  ): Promise<AcceptInviteNativeResponse> {
    return this.requestJson<AcceptInviteNativeResponse>(
      `/v1/auth/invites/${encodeURIComponent(token)}/accept`,
      {
        method: 'POST',
        auth: false,
        body: {
          username: input.username,
          password: input.password,
          display_name: input.display_name ?? null,
          ui_locale: input.ui_locale ?? null,
          preferred_language: input.preferred_language ?? null,
          experience_mode: input.experience_mode ?? 'auto',
          device_name: input.device_name,
          platform: input.platform ?? 'android',
          ...(input.push_token ? { push_token: input.push_token } : {}),
        },
      },
    );
  }

  // ---- Auth Identity & Preferences ----

  getMe(accessToken?: string): Promise<AuthMeResponse> {
    return this.requestJson<AuthMeResponse>('/v1/auth/me', {
      ...(accessToken !== undefined ? { bearerOverride: accessToken } : {}),
    });
  }

  private unwrapPreferences(
    res: PreferencesEnvelopeResponse | UserPreferences,
  ): UserPreferences {
    if (
      res &&
      typeof res === 'object' &&
      'preferences' in res &&
      res.preferences &&
      typeof res.preferences === 'object'
    ) {
      return res.preferences;
    }
    return res as UserPreferences;
  }

  async getPreferences(): Promise<UserPreferences> {
    const res = await this.requestJson<PreferencesEnvelopeResponse | UserPreferences>(
      '/v1/auth/preferences',
    );
    return this.unwrapPreferences(res);
  }

  async updatePreferences(input: UpdatePreferencesInput): Promise<UserPreferences> {
    const res = await this.requestJson<PreferencesEnvelopeResponse | UserPreferences>(
      '/v1/auth/preferences',
      {
        method: 'PATCH',
        body: input,
      },
    );
    return this.unwrapPreferences(res);
  }

  // ---- Pulses ----

  async listPulses(): Promise<readonly PulseInstance[]> {
    const res = await this.requestJson<{ items: readonly PulseInstance[] }>('/v1/pulses');
    return res.items;
  }

  createPulse(input: CreatePulseInput): Promise<PulseInstance> {
    return this.requestJson<PulseInstance>('/v1/pulses', {
      method: 'POST',
      body: input,
    });
  }

  updatePulse(pulseId: string, input: UpdatePulseInput): Promise<PulseInstance> {
    return this.requestJson<PulseInstance>(`/v1/pulses/${encodeURIComponent(pulseId)}`, {
      method: 'PATCH',
      body: input,
    });
  }

  deletePulse(pulseId: string): Promise<void> {
    return this.requestJson<void>(`/v1/pulses/${encodeURIComponent(pulseId)}`, {
      method: 'DELETE',
      expectEmpty: true,
    });
  }

  ensurePulseConversation(pulseId: string): Promise<EnsurePulseConversationResponse> {
    return this.requestJson<EnsurePulseConversationResponse>(
      `/v1/pulses/${encodeURIComponent(pulseId)}/conversation/ensure`,
      { method: 'POST', body: {} },
    );
  }

  reflectNow(pulseId: string, deep = false): Promise<ReflectNowResponse> {
    return this.requestJson<ReflectNowResponse>(
      `/v1/pulses/${encodeURIComponent(pulseId)}/reflect-now`,
      { method: 'POST', body: { deep } },
    );
  }

  // ---- Pulse Feed, Instructions, Initiatives & Proactive Actions ----

  listFeed(params?: {
    pulse_id?: string;
    state?: string;
    tab?: PulseFeedTab;
    kinds?: string | readonly string[];
    limit?: number;
    cursor?: string;
  }): Promise<PulseFeedResponse> {
    const kindsParam = Array.isArray(params?.kinds)
      ? params.kinds.join(',')
      : typeof params?.kinds === 'string'
        ? params.kinds
        : undefined;
    const qs = buildQueryString({
      pulse_id: params?.pulse_id,
      state: params?.state,
      tab: params?.tab,
      kinds: kindsParam,
      limit: typeof params?.limit === 'number' ? params.limit : undefined,
      cursor: params?.cursor,
    });
    return this.requestJson<PulseFeedResponse>(`/v1/pulses/feed${qs ? `?${qs}` : ''}`);
  }

  listPulseFeed(
    pulseId?: string,
    tab?: PulseFeedTab,
    options?: { state?: string; limit?: number; cursor?: string },
  ): Promise<PulseFeedResponse> {
    return this.listFeed({
      pulse_id: pulseId,
      tab,
      state: options?.state,
      limit: options?.limit,
      cursor: options?.cursor,
    });
  }

  getFeedInstructions(pulseId: string): Promise<FeedInstructionsRecord> {
    return this.requestJson<FeedInstructionsRecord>(
      `/v1/pulses/${encodeURIComponent(pulseId)}/feed/instructions`,
    );
  }

  updateFeedInstructions(
    pulseId: string,
    input: UpdateFeedInstructionsInput,
  ): Promise<FeedInstructionsRecord> {
    return this.requestJson<FeedInstructionsRecord>(
      `/v1/pulses/${encodeURIComponent(pulseId)}/feed/instructions`,
      {
        method: 'PATCH',
        body: input,
      },
    );
  }

  resolveProactiveAction(
    pulseId: string,
    input: ResolveProactiveActionInput,
  ): Promise<ResolveProactiveActionResponse> {
    return this.requestJson<ResolveProactiveActionResponse>(
      `/v1/pulses/${encodeURIComponent(pulseId)}/actions/resolve`,
      {
        method: 'POST',
        body: {
          message_id: input.message_id,
          group_id: input.group_id,
          option_id: input.option_id,
          resolved_via: input.resolved_via ?? 'android',
        },
      },
    );
  }

  decideInitiative(
    initiativeId: string,
    input: InitiativeDecisionInput,
  ): Promise<InitiativeDecisionResponse> {
    return this.requestJson<InitiativeDecisionResponse>(
      `/v1/pulses/initiatives/${encodeURIComponent(initiativeId)}/decision`,
      {
        method: 'POST',
        body: {
          ...input,
          resolved_via: input.resolved_via ?? 'android',
        },
      },
    );
  }

  // ---- Objectives ----

  async listObjectives(params?: { pulse_id?: string; status?: string }): Promise<readonly PulseObjective[]> {
    const qs = buildQueryString({
      pulse_id: params?.pulse_id,
      status: params?.status,
    });
    const res = await this.requestJson<{ items: readonly PulseObjective[] }>(
      `/v1/pulses/objectives${qs ? `?${qs}` : ''}`,
    );
    return res.items;
  }

  createObjective(input: CreateObjectiveInput): Promise<PulseObjective> {
    return this.requestJson<PulseObjective>('/v1/pulses/objectives', {
      method: 'POST',
      body: input,
    });
  }

  updateObjective(objectiveId: string, input: UpdateObjectiveInput): Promise<PulseObjective> {
    return this.requestJson<PulseObjective>(
      `/v1/pulses/objectives/${encodeURIComponent(objectiveId)}`,
      { method: 'PATCH', body: input },
    );
  }

  deleteObjective(objectiveId: string): Promise<void> {
    return this.requestJson<void>(
      `/v1/pulses/objectives/${encodeURIComponent(objectiveId)}`,
      { method: 'DELETE', expectEmpty: true },
    );
  }

  checkObjectiveNow(objectiveId: string): Promise<ObjectiveCheckNowResponse> {
    return this.requestJson<ObjectiveCheckNowResponse>(
      `/v1/pulses/objectives/${encodeURIComponent(objectiveId)}/check-now`,
      { method: 'POST', body: {} },
    );
  }

  // ---- Pulse Library (Files & Media) ----

  listLibrary(
    pulseId: string,
    params?: { tab?: PulseLibraryTab; q?: string; limit?: number; cursor?: string },
  ): Promise<PulseLibraryResponse> {
    const qs = buildQueryString({
      tab: params?.tab,
      q: params?.q,
      limit: typeof params?.limit === 'number' ? params.limit : undefined,
      cursor: params?.cursor,
    });
    return this.requestJson<PulseLibraryResponse>(
      `/v1/pulses/${encodeURIComponent(pulseId)}/library${qs ? `?${qs}` : ''}`,
    );
  }

  listPulseLibrary(
    pulseId: string,
    kind?: PulseLibraryTab,
    params?: { q?: string; limit?: number; cursor?: string },
  ): Promise<PulseLibraryResponse> {
    return this.listLibrary(pulseId, {
      tab: kind ?? 'files',
      q: params?.q,
      limit: params?.limit,
      cursor: params?.cursor,
    });
  }

  getLibraryTextPreview(pulseId: string, itemId: string): Promise<PulseLibraryTextPreview> {
    const qs = buildQueryString({
      item_id: itemId,
      preview: 'true',
    });
    return this.requestJson<PulseLibraryTextPreview>(
      `/v1/pulses/${encodeURIComponent(pulseId)}/library/content?${qs}`,
    );
  }

  fetchLibraryTextPreview(pulseId: string, itemId: string): Promise<PulseLibraryTextPreview> {
    return this.getLibraryTextPreview(pulseId, itemId);
  }

  /**
   * Downloads a promoted Pulse library attachment into isolated local cache using
   * `Authorization: Bearer` headers (NEVER tokens in query string).
   */
  async downloadLibraryFileToCache(
    pulseId: string,
    itemId: string,
    filenameOrTargetUri: string,
    options?: { readonly accountScope?: string; readonly download?: boolean },
  ): Promise<{ readonly uri: string; readonly status: number }> {
    const qs = buildQueryString({
      item_id: itemId,
      ...(options?.download ? { download: 'true' } : {}),
    });
    const downloadUrl = this.url(
      `/v1/pulses/${encodeURIComponent(pulseId)}/library/content?${qs}`,
    );

    let targetUri = filenameOrTargetUri;
    if (!targetUri.startsWith('file://')) {
      const baseDir = FileSystem.cacheDirectory ?? FileSystem.documentDirectory ?? 'file:///cache/';
      const safeScope = sanitizeCacheSegment(options?.accountScope ?? 'default', 'default');
      const safeItem = sanitizeCacheSegment(itemId, 'item');
      const safeName = sanitizeCacheSegment(filenameOrTargetUri, 'file.bin');
      const dirUri = `${baseDir}orin-library/${safeScope}`;
      if (typeof FileSystem.makeDirectoryAsync === 'function') {
        await FileSystem.makeDirectoryAsync(dirUri, { intermediates: true }).catch(() => undefined);
      }
      targetUri = `${dirUri}/${safeItem}_${safeName}`;
    }

    const executeDownload = async (bearerOverride?: string | null) => {
      const token =
        bearerOverride !== undefined ? bearerOverride : await this.resolveBearerToken();
      const headers: Record<string, string> = {};
      if (token) {
        headers.Authorization = `Bearer ${token}`;
      }
      return FileSystem.downloadAsync(downloadUrl, targetUri, { headers });
    };

    let result = await executeDownload();
    if (result.status === 401 && this.authKind === 'device') {
      const refreshed = await this.refreshDeviceTokens();
      result = await executeDownload(refreshed.access_token);
    }

    if (result.status >= 400) {
      await FileSystem.deleteAsync(targetUri, { idempotent: true }).catch(() => undefined);
      throw new OrinApiError(`HTTP ${result.status}`, {
        status: result.status,
        code:
          result.status === 413
            ? 'payload_too_large'
            : result.status === 404
              ? 'not_found'
              : `http_${result.status}`,
        category: 'HTTP',
        retryable: result.status >= 500,
      });
    }

    return { uri: result.uri, status: result.status };
  }

  // ---- Conversations (Pulse Chat) ----

  getConversation(conversationId: string): Promise<ConversationRecord> {
    return this.requestJson<ConversationRecord>(
      `/v1/conversations/${encodeURIComponent(conversationId)}`,
    );
  }

  /**
   * Uploads an attachment file (`POST /v1/uploads` multipart/form-data) and returns its `upload_id`.
   */
  async uploadFile(input: {
    readonly uri: string;
    readonly name: string;
    readonly mimeType?: string | null;
  }): Promise<UploadedFileRecord> {
    const execute = async (bearerOverride?: string | null): Promise<Response> => {
      const formData = new FormData();
      formData.append('file', {
        uri: input.uri,
        name: input.name || 'arquivo',
        type: input.mimeType || 'application/octet-stream',
      } as unknown as Blob);

      const headers: Record<string, string> = {
        Accept: 'application/json',
      };
      const token = bearerOverride !== undefined ? bearerOverride : await this.resolveBearerToken();
      if (token) {
        headers.Authorization = `Bearer ${token}`;
      }
      return this.fetchImpl(this.url('/v1/uploads'), {
        method: 'POST',
        headers,
        body: formData,
      });
    };

    let response = await execute();
    if (response.status === 401 && this.authKind === 'device') {
      const refreshed = await this.refreshDeviceTokens();
      response = await execute(refreshed.access_token);
    }

    if (!response.ok) {
      const err = await parseErrorBody(response);
      throw new OrinApiError(err.message, {
        status: response.status,
        code: err.code,
        category: err.category,
        retryable: err.retryable,
      });
    }

    return (await response.json()) as UploadedFileRecord;
  }

  deleteUpload(uploadId: string): Promise<void> {
    return this.requestJson<void>(`/v1/uploads/${encodeURIComponent(uploadId)}`, {
      method: 'DELETE',
      expectEmpty: true,
    });
  }

  /**
   * Sends a Pulse chat message. Strictly uses `{ message, code_mode: 'pulse', live_mode?, attachments? }`
   * (NEVER `content`).
   */
  sendPulseMessage(
    conversationId: string,
    input: SendPulseMessageInput,
  ): Promise<SendPulseMessageResponse> {
    const payload: Record<string, unknown> = {
      message: input.message,
      code_mode: 'pulse',
    };
    if (typeof input.live_mode === 'boolean') {
      payload.live_mode = input.live_mode;
    }
    if (input.attachments && input.attachments.length > 0) {
      payload.attachments = [...input.attachments];
    }
    const idempotencyKey = input.idempotency_key?.trim() || generateIdempotencyKey();
    return this.requestJson<SendPulseMessageResponse>(
      `/v1/conversations/${encodeURIComponent(conversationId)}/messages`,
      { method: 'POST', body: payload, idempotencyKey },
    );
  }

  /**
   * Opens the conversation event stream using `Authorization: Bearer <access_token>`
   * (NEVER `?ticket=`), retrying once after token refresh on HTTP 401.
   */
  async openConversationEvents(
    conversationId: string,
    options: { after?: number | string; signal?: AbortSignal } = {},
  ): Promise<Response> {
    const qs = buildQueryString({
      after:
        options.after !== undefined && options.after !== null && String(options.after) !== ''
          ? String(options.after)
          : undefined,
    });
    const path = `/v1/conversations/${encodeURIComponent(conversationId)}/events${qs ? `?${qs}` : ''}`;

    const openWithBearer = async (bearerOverride?: string | null): Promise<Response> => {
      const token = bearerOverride !== undefined ? bearerOverride : await this.resolveBearerToken();
      const headers: Record<string, string> = {
        Accept: 'text/event-stream',
        'Cache-Control': 'no-cache',
        'Accept-Encoding': 'identity',
      };
      if (token) {
        headers.Authorization = `Bearer ${token}`;
      }
      return this.fetchImpl(this.url(path), {
        method: 'GET',
        headers,
        signal: options.signal,
      });
    };

    let response = await openWithBearer();
    if (response.status === 401 && this.authKind === 'device') {
      const refreshed = await this.refreshDeviceTokens();
      response = await openWithBearer(refreshed.access_token);
    }

    if (!response.ok) {
      const err = await parseErrorBody(response);
      throw new OrinApiError(err.message, {
        status: response.status,
        code: err.code,
        category: err.category,
        retryable: err.retryable,
      });
    }

    return response;
  }

  /**
   * Streams conversation SSE frames progressively.
   * On React Native (Android/iOS/Hermes) uses `XMLHttpRequest` incremental progress so
   * SSE frames arrive immediately and the connection closes as soon as `onFrame` returns `true`.
   * Falls back to `openConversationEvents()` when a custom `fetchImpl` is injected (tests/web).
   */
  async streamConversationEvents(
    conversationId: string,
    options: {
      after?: number | string | null;
      signal?: AbortSignal;
      onFrame: (frame: SseFrame) => boolean | void;
    },
  ): Promise<void> {
    const qs = buildQueryString({
      after:
        options.after !== undefined && options.after !== null && String(options.after) !== ''
          ? String(options.after)
          : undefined,
    });
    const path = `/v1/conversations/${encodeURIComponent(conversationId)}/events${qs ? `?${qs}` : ''}`;

    const hasXhr =
      !this.hasCustomFetch &&
      typeof (globalThis as unknown as { XMLHttpRequest?: unknown }).XMLHttpRequest === 'function';

    if (hasXhr) {
      const runWithBearer = async (bearerOverride?: string | null): Promise<void> => {
        const token = bearerOverride !== undefined ? bearerOverride : await this.resolveBearerToken();
        const headers: Record<string, string> = {
          Accept: 'text/event-stream',
        };
        if (token) {
          headers.Authorization = `Bearer ${token}`;
        }
        await streamSseOverXhr({
          url: this.url(path),
          headers,
          signal: options.signal,
          onFrame: options.onFrame,
        });
      };

      try {
        await runWithBearer();
      } catch (err) {
        if (err instanceof XhrHttpError && err.status === 401 && this.authKind === 'device') {
          const refreshed = await this.refreshDeviceTokens();
          await runWithBearer(refreshed.access_token);
          return;
        }
        throw err;
      }
      return;
    }

    const response = await this.openConversationEvents(conversationId, {
      after: options.after ?? undefined,
      signal: options.signal,
    });
    if (options.signal?.aborted) return;

    const parser = new SseFrameParser();
    const streamable = response as Response & {
      body?: {
        getReader?: () => {
          read(): Promise<{ value?: Uint8Array; done: boolean }>;
          cancel?: () => Promise<void>;
        };
      } | null;
    };

    if (streamable.body && typeof streamable.body.getReader === 'function') {
      const reader = streamable.body.getReader();
      const DecoderCtor = (
        globalThis as unknown as {
          TextDecoder?: new () => { decode(input: Uint8Array, opts?: { stream?: boolean }): string };
        }
      ).TextDecoder;
      const decoder = DecoderCtor ? new DecoderCtor() : null;

      try {
        while (!options.signal?.aborted) {
          const { value, done } = await reader.read();
          if (done) break;
          if (value) {
            const text = decoder
              ? decoder.decode(value, { stream: true })
              : String.fromCharCode(...Array.from(value));
            for (const frame of parser.feed(text)) {
              if (options.onFrame(frame) === true) {
                await reader.cancel?.().catch(() => undefined);
                return;
              }
            }
          }
        }
      } finally {
        await reader.cancel?.().catch(() => undefined);
      }
    } else if (typeof response.text === 'function') {
      const text = await response.text();
      for (const frame of parser.feed(text)) {
        if (options.onFrame(frame) === true) {
          break;
        }
      }
    }
  }

  // ---- Stream Tickets, Push & Presence ----

  issueStreamTicket(purpose: StreamTicketPurpose): Promise<StreamTicketResponse> {
    return this.requestJson<StreamTicketResponse>('/v1/auth/stream-ticket', {
      method: 'POST',
      body: { purpose },
    });
  }

  registerPush(input: RegisterPushInput): Promise<RegisterPushResponse> {
    return this.requestJson<RegisterPushResponse>('/v1/mobile/push/register', {
      method: 'POST',
      body: input,
    });
  }

  unregisterPush(deviceId: string): Promise<{ device: DeviceRecordPublic }> {
    return this.requestJson<{ device: DeviceRecordPublic }>(
      `/v1/mobile/push/register/${encodeURIComponent(deviceId)}`,
      { method: 'DELETE' },
    );
  }

  testPush(input?: { device_id?: string; urgency?: 'immediate' | 'normal' | 'digest' }): Promise<TestPushResponse> {
    return this.requestJson<TestPushResponse>('/v1/mobile/push/test', {
      method: 'POST',
      body: {
        ...(input?.device_id ? { device_id: input.device_id } : {}),
        urgency: input?.urgency ?? 'immediate',
      },
    });
  }

  getNotificationDetail(eventId: string): Promise<MobileNotificationDetail> {
    return this.requestJson<MobileNotificationDetail>(
      `/v1/mobile/notifications/${encodeURIComponent(eventId)}`,
    );
  }

  sendPresenceHeartbeat(input: PresenceHeartbeatInput): Promise<PresenceHeartbeatResponse> {
    return this.requestJson<PresenceHeartbeatResponse>('/v1/presence/heartbeat', {
      method: 'POST',
      body: {
        surface: input.surface ?? 'mobile',
        client_id: input.client_id,
        window_focused: input.window_focused ?? true,
        active_conversation_id: input.active_conversation_id ?? null,
      },
    });
  }

  // ---- Discord Mobile ----

  getDiscordState(): Promise<DiscordIntegrationState> {
    return this.requestJson<DiscordIntegrationState>('/v1/integrations/discord');
  }

  updateDiscordConfig(input: UpdateDiscordConfigInput): Promise<DiscordIntegrationState> {
    return this.requestJson<DiscordIntegrationState>('/v1/integrations/discord', {
      method: 'PUT',
      body: input,
    });
  }

  testDiscord(input?: TestDiscordInput): Promise<Readonly<Record<string, unknown>>> {
    return this.requestJson<Readonly<Record<string, unknown>>>('/v1/integrations/discord/test', {
      method: 'POST',
      body: input ?? {},
    });
  }

  async listDiscordGuilds(): Promise<readonly DiscordGuild[]> {
    const res = await this.requestJson<{ guilds?: readonly DiscordGuild[] }>('/v1/discord/guilds');
    return res.guilds ?? [];
  }

  async listDiscordGuildChannels(guildId: string): Promise<readonly DiscordChannel[]> {
    const res = await this.requestJson<{ channels?: readonly DiscordChannel[] }>(
      `/v1/discord/guilds/${encodeURIComponent(guildId)}/channels`,
    );
    return res.channels ?? [];
  }

  async listDiscordPulseRoutes(): Promise<readonly DiscordPulseRoute[]> {
    const res = await this.requestJson<{ items: readonly DiscordPulseRoute[] }>(
      '/v1/discord/pulse-routes',
    );
    return res.items;
  }

  upsertDiscordPulseRoute(
    pulseId: string,
    input: UpsertDiscordPulseRouteInput,
  ): Promise<DiscordPulseRoute> {
    return this.requestJson<DiscordPulseRoute>(
      `/v1/discord/pulse-routes/${encodeURIComponent(pulseId)}`,
      { method: 'PUT', body: input },
    );
  }

  deleteDiscordPulseRoute(pulseId: string): Promise<void> {
    return this.requestJson<void>(
      `/v1/discord/pulse-routes/${encodeURIComponent(pulseId)}`,
      { method: 'DELETE', expectEmpty: true },
    );
  }
}
