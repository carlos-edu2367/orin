import type { ApiClient, MutationIntent } from './client'
import { ApiError, invalidResponseError } from './errors'

export type DiscordGatewayStatus =
  | 'disconnected'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'error'

export type DiscordRuntimeSnapshot = {
  status: DiscordGatewayStatus
  last_connected_at: string | null
  last_error: string | null
  bot_user_id: string | null
  bot_username: string | null
  latency_ms: number | null
}

export type DiscordMessageContentIntent = 'enabled' | 'limited' | 'disabled' | 'unknown'

export type DiscordIntegrationState = {
  enabled: boolean
  has_bot_token: boolean
  masked_token_hint: string | null
  allowed_discord_user_ids: string[]
  allowed_channel_ids: string[]
  default_notify_channel_id: string | null
  bot_application_id: string | null
  bot_user_id: string | null
  bot_username: string | null
  invite_url: string | null
  message_content_intent: DiscordMessageContentIntent
  runtime: DiscordRuntimeSnapshot
}

export type DiscordGuildSummary = {
  id: string
  name: string
  icon: string | null
  owner: boolean
  permissions: string | null
}

export type DiscordGuildChannel = {
  id: string
  name: string
  type: number
  parent_id: string | null
}

export type DiscordGuildMember = {
  id: string
  username: string
  display_name: string
  bot: boolean
}

export type DiscordGuildsResponse = {
  guilds: DiscordGuildSummary[]
  invite_url: string | null
  message_content_intent: DiscordMessageContentIntent
  bot_application_id: string | null
  bot_username: string | null
}

export type DiscordGuildChannelsResponse = {
  guild_id: string
  channels: DiscordGuildChannel[]
  members: DiscordGuildMember[]
  members_intent_missing: boolean
}

export type DiscordPulseRouteDeliveryMode = 'dm' | 'channel' | 'thread'

export type DiscordPulseRoute = {
  route_id: string
  pulse_id: string
  delivery_mode: DiscordPulseRouteDeliveryMode
  guild_id: string | null
  channel_id: string | null
  thread_id: string | null
  has_dedicated_bot_token: boolean
  dedicated_bot_token_hint: string | null
  dedicated_bot_application_id: string | null
  dedicated_bot_user_id: string | null
  dedicated_bot_username: string | null
  voice_reply_enabled: boolean
  enabled: boolean
}

export type UpsertDiscordPulseRouteInput = {
  delivery_mode: DiscordPulseRouteDeliveryMode
  guild_id?: string | null
  channel_id?: string | null
  thread_id?: string | null
  dedicated_bot_token?: string | null
  clear_dedicated_bot_token?: boolean
  voice_reply_enabled?: boolean
  enabled?: boolean
}

export type DeleteDiscordPulseRouteResult = {
  deleted: boolean
  pulse_id: string
}

export type UpdateDiscordIntegrationInput = {
  enabled: boolean
  bot_token?: string | null
  allowed_discord_user_ids: string[]
  allowed_channel_ids?: string[]
  default_notify_channel_id?: string | null
}

export type TestDiscordIntegrationInput = {
  bot_token?: string | null
  discord_user_id?: string | null
  send_dm?: boolean
}

export type TestDiscordIntegrationResult = DiscordIntegrationState & {
  ok: boolean
  connected: boolean
  dm_sent: boolean
  dm_channel_id: string | null
  recipient_discord_user_id: string | null
  message: string
  warning: string | null
}

export type DeleteDiscordIntegrationResult = DiscordIntegrationState & {
  deleted: boolean
}

const SNOWFLAKE_REGEX = /^[0-9]{17,20}$/

export const DEFAULT_DISCORD_INTEGRATION_STATE: DiscordIntegrationState = {
  enabled: false,
  has_bot_token: false,
  masked_token_hint: null,
  allowed_discord_user_ids: [],
  allowed_channel_ids: [],
  default_notify_channel_id: null,
  bot_application_id: null,
  bot_user_id: null,
  bot_username: null,
  invite_url: null,
  message_content_intent: 'unknown',
  runtime: {
    status: 'disconnected',
    last_connected_at: null,
    last_error: null,
    bot_user_id: null,
    bot_username: null,
    latency_ms: null,
  },
}

export function parseSnowflakeInputList(raw: string): string[] {
  const trimmed = raw.trim()
  if (!trimmed) return []
  const parts = trimmed.split(/[\s,;]+/).map((item) => item.trim()).filter(Boolean)
  const seen = new Set<string>()
  const result: string[] = []
  for (const part of parts) {
    if (!seen.has(part)) {
      seen.add(part)
      result.push(part)
    }
  }
  return result
}

export function isValidSnowflakeId(candidate: string): boolean {
  const cleaned = candidate.trim()
  if (!SNOWFLAKE_REGEX.test(cleaned)) return false
  try {
    return BigInt(cleaned) > 0n
  } catch {
    return false
  }
}

export function findInvalidSnowflakes(ids: readonly string[]): string[] {
  return ids.filter((id) => !isValidSnowflakeId(id))
}

export function extractDiscordErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.problems.length > 0 && error.problems[0]) {
      return error.problems[0]
    }
    if (error.messageKey && error.messageKey !== 'request_failed' && error.messageKey !== 'invalid_request') {
      return error.messageKey
    }
  }
  if (error instanceof Error && error.message && !error.message.startsWith('Orin request failed:')) {
    return error.message
  }
  return fallback
}

export function getDiscordIntegration(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<DiscordIntegrationState> {
  return client.request({
    path: '/v1/integrations/discord',
    signal,
    parse: parseDiscordIntegrationState,
  })
}

export function updateDiscordIntegration(
  client: ApiClient,
  input: UpdateDiscordIntegrationInput,
  intent = client.createMutationIntent(),
): Promise<DiscordIntegrationState> {
  return client.request({
    path: '/v1/integrations/discord',
    method: 'PUT',
    body: input,
    intent,
    parse: parseDiscordIntegrationState,
  })
}

export function testDiscordIntegration(
  client: ApiClient,
  input: TestDiscordIntegrationInput = {},
  intent = client.createMutationIntent(),
): Promise<TestDiscordIntegrationResult> {
  return client.request({
    path: '/v1/integrations/discord/test',
    method: 'POST',
    body: input,
    intent,
    parse: parseTestDiscordResult,
  })
}

export function deleteDiscordIntegration(
  client: ApiClient,
  intent = client.createMutationIntent(),
): Promise<DeleteDiscordIntegrationResult> {
  return client.request({
    path: '/v1/integrations/discord',
    method: 'DELETE',
    intent,
    parse: parseDeleteDiscordResult,
  })
}

export function listDiscordGuilds(
  client: ApiClient,
  options?: { pulseId?: string; signal?: AbortSignal },
): Promise<DiscordGuildsResponse> {
  return client.request({
    path: '/v1/discord/guilds',
    query: options?.pulseId ? { pulse_id: options.pulseId } : undefined,
    signal: options?.signal,
    parse: parseDiscordGuildsResponse,
  })
}

export function listDiscordGuildChannels(
  client: ApiClient,
  guildId: string,
  options?: { pulseId?: string; signal?: AbortSignal },
): Promise<DiscordGuildChannelsResponse> {
  return client.request({
    path: `/v1/discord/guilds/${encodeURIComponent(guildId)}/channels`,
    query: options?.pulseId ? { pulse_id: options.pulseId } : undefined,
    signal: options?.signal,
    parse: parseDiscordGuildChannelsResponse,
  })
}

export function listDiscordPulseRoutes(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<DiscordPulseRoute[]> {
  return client.request({
    path: '/v1/discord/pulse-routes',
    signal,
    parse: (value) => {
      const data = record(value)
      const rawItems = Array.isArray(data.items) ? data.items : Array.isArray(value) ? value : null
      if (!rawItems) throw invalidResponseError()
      return rawItems.map(parseDiscordPulseRoute)
    },
  })
}

export function upsertDiscordPulseRoute(
  client: ApiClient,
  pulseId: string,
  input: UpsertDiscordPulseRouteInput,
  intent = client.createMutationIntent(),
): Promise<DiscordPulseRoute> {
  return client.request({
    path: `/v1/discord/pulse-routes/${encodeURIComponent(pulseId)}`,
    method: 'PUT',
    body: input,
    intent,
    parse: parseDiscordPulseRoute,
  })
}

export function deleteDiscordPulseRoute(
  client: ApiClient,
  pulseId: string,
  intent = client.createMutationIntent(),
): Promise<DeleteDiscordPulseRouteResult> {
  return client.request({
    path: `/v1/discord/pulse-routes/${encodeURIComponent(pulseId)}`,
    method: 'DELETE',
    intent,
    parse: (value) => {
      const data = record(value)
      return {
        deleted: data.deleted === true,
        pulse_id: typeof data.pulse_id === 'string' ? data.pulse_id : pulseId,
      }
    },
  })
}

function parseDiscordIntegrationState(value: unknown): DiscordIntegrationState {
  const data = record(value)
  const runtimeRaw = isRecord(data.runtime) ? data.runtime : {}
  return {
    enabled: data.enabled === true,
    has_bot_token: data.has_bot_token === true,
    masked_token_hint: nullableText(data.masked_token_hint),
    allowed_discord_user_ids: textArray(data.allowed_discord_user_ids ?? []),
    allowed_channel_ids: textArray(data.allowed_channel_ids ?? []),
    default_notify_channel_id: nullableText(data.default_notify_channel_id),
    bot_application_id: nullableText(data.bot_application_id),
    bot_user_id: nullableText(data.bot_user_id),
    bot_username: nullableText(data.bot_username),
    invite_url: nullableText(data.invite_url),
    message_content_intent: parseMessageContentIntent(data.message_content_intent),
    runtime: {
      status: parseGatewayStatus(runtimeRaw.status),
      last_connected_at: nullableText(runtimeRaw.last_connected_at),
      last_error: nullableText(runtimeRaw.last_error),
      bot_user_id: nullableText(runtimeRaw.bot_user_id),
      bot_username: nullableText(runtimeRaw.bot_username),
      latency_ms: nullableNumber(runtimeRaw.latency_ms),
    },
  }
}

function parseDiscordGuildSummary(value: unknown): DiscordGuildSummary {
  const data = record(value)
  if (typeof data.id !== 'string' || !data.id.trim()) throw invalidResponseError()
  return {
    id: data.id,
    name: typeof data.name === 'string' ? data.name : data.id,
    icon: nullableText(data.icon),
    owner: data.owner === true,
    permissions: nullableText(data.permissions),
  }
}

function parseDiscordGuildsResponse(value: unknown): DiscordGuildsResponse {
  const data = record(value)
  const rawGuilds = Array.isArray(data.guilds) ? data.guilds : []
  return {
    guilds: rawGuilds.map(parseDiscordGuildSummary),
    invite_url: nullableText(data.invite_url),
    message_content_intent: parseMessageContentIntent(data.message_content_intent),
    bot_application_id: nullableText(data.bot_application_id),
    bot_username: nullableText(data.bot_username),
  }
}

function parseDiscordGuildChannel(value: unknown): DiscordGuildChannel {
  const data = record(value)
  if (typeof data.id !== 'string' || !data.id.trim()) throw invalidResponseError()
  return {
    id: data.id,
    name: typeof data.name === 'string' ? data.name : data.id,
    type: typeof data.type === 'number' && !Number.isNaN(data.type) ? data.type : 0,
    parent_id: nullableText(data.parent_id),
  }
}

function parseDiscordGuildMember(value: unknown): DiscordGuildMember {
  const data = record(value)
  if (typeof data.id !== 'string' || !data.id.trim()) throw invalidResponseError()
  const username = typeof data.username === 'string' ? data.username : data.id
  const displayName =
    typeof data.display_name === 'string' && data.display_name.trim()
      ? data.display_name
      : username
  return {
    id: data.id,
    username,
    display_name: displayName,
    bot: data.bot === true,
  }
}

function parseDiscordGuildChannelsResponse(value: unknown): DiscordGuildChannelsResponse {
  const data = record(value)
  const rawChannels = Array.isArray(data.channels) ? data.channels : []
  const rawMembers = Array.isArray(data.members) ? data.members : []
  return {
    guild_id: typeof data.guild_id === 'string' ? data.guild_id : '',
    channels: rawChannels.map(parseDiscordGuildChannel),
    members: rawMembers.map(parseDiscordGuildMember),
    members_intent_missing: data.members_intent_missing === true,
  }
}

function parsePulseRouteDeliveryMode(value: unknown): DiscordPulseRouteDeliveryMode {
  if (value === 'dm' || value === 'channel' || value === 'thread') return value
  return 'dm'
}

export function parseDiscordPulseRoute(value: unknown): DiscordPulseRoute {
  const data = record(value)
  if (typeof data.pulse_id !== 'string' || !data.pulse_id.trim()) throw invalidResponseError()
  return {
    route_id: typeof data.route_id === 'string' ? data.route_id : '',
    pulse_id: data.pulse_id,
    delivery_mode: parsePulseRouteDeliveryMode(data.delivery_mode),
    guild_id: nullableText(data.guild_id),
    channel_id: nullableText(data.channel_id),
    thread_id: nullableText(data.thread_id),
    has_dedicated_bot_token: data.has_dedicated_bot_token === true,
    dedicated_bot_token_hint: nullableText(data.dedicated_bot_token_hint),
    dedicated_bot_application_id: nullableText(data.dedicated_bot_application_id),
    dedicated_bot_user_id: nullableText(data.dedicated_bot_user_id),
    dedicated_bot_username: nullableText(data.dedicated_bot_username),
    voice_reply_enabled: data.voice_reply_enabled === true,
    enabled: data.enabled !== false,
  }
}

function parseMessageContentIntent(value: unknown): DiscordMessageContentIntent {
  if (value === 'enabled' || value === 'limited' || value === 'disabled' || value === 'unknown') {
    return value
  }
  return 'unknown'
}

function parseTestDiscordResult(value: unknown): TestDiscordIntegrationResult {
  const data = record(value)
  const state = parseDiscordIntegrationState(data)
  return {
    ...state,
    ok: data.ok === true,
    connected: data.connected === true,
    dm_sent: data.dm_sent === true,
    dm_channel_id: nullableText(data.dm_channel_id),
    recipient_discord_user_id: nullableText(data.recipient_discord_user_id),
    message: typeof data.message === 'string' ? data.message : '',
    warning: nullableText(data.warning),
  }
}

function parseDeleteDiscordResult(value: unknown): DeleteDiscordIntegrationResult {
  const data = record(value)
  const state = parseDiscordIntegrationState(data)
  return {
    ...state,
    deleted: data.deleted === true,
  }
}

function parseGatewayStatus(value: unknown): DiscordGatewayStatus {
  if (
    value === 'disconnected' ||
    value === 'connecting' ||
    value === 'connected' ||
    value === 'reconnecting' ||
    value === 'error'
  ) {
    return value
  }
  return 'disconnected'
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function record(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) throw invalidResponseError()
  return value
}

function nullableText(value: unknown): string | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'string') throw invalidResponseError()
  return value
}

function nullableNumber(value: unknown): number | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'number' || Number.isNaN(value)) throw invalidResponseError()
  return value
}

function textArray(value: unknown): string[] {
  if (!Array.isArray(value) || value.some((item) => typeof item !== 'string')) {
    throw invalidResponseError()
  }
  return value
}

export type { MutationIntent }
