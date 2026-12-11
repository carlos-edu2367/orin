import type { ApiClient } from './client'
import { invalidResponseError } from './errors'
import { bool, list, num, optStr, rec, str } from './parse'

export const ORIN_PC_STATES = [
  'not_installed',
  'installing',
  'stopped',
  'starting',
  'running',
  'stopping',
  'uninstalling',
  'error',
] as const

export type OrinPcState = (typeof ORIN_PC_STATES)[number]

export const ORIN_PC_UNAVAILABLE_REASONS = [
  'server_mode',
  'not_windows',
  'wsl_missing',
  'wsl_outdated',
  'wsl_timeout',
  'wsl_unavailable',
] as const

export type OrinPcUnavailableReason = (typeof ORIN_PC_UNAVAILABLE_REASONS)[number]

export const ORIN_PC_RESOLUTIONS = ['fit', '1280x720', '1600x900', '1920x1080'] as const
export type OrinPcResolution = (typeof ORIN_PC_RESOLUTIONS)[number]

export const ORIN_PC_MIN_PASSWORD_LENGTH = 8
export const ORIN_PC_MAX_PASSWORD_LENGTH = 128
export const ORIN_PC_MAX_VIEWERS = 4

export const ORIN_PC_MUTATION_HEADERS = {
  'X-Orin-Request': '1',
} as const

export type OrinPcSettings = {
  resolution: OrinPcResolution
  context_sharing: boolean
  keep_running_on_exit: boolean
  allow_mirrored_networking: boolean
}

export type OrinPcInstallProgress = {
  progress: number
  phase: string
  message: string
}

export type OrinPcErrorInfo = {
  code: string
  message: string
}

export type OrinPcSessionInfo = {
  geometry: string | null
  started_at: string | null
}

export type OrinPcWslInfo = {
  version: string | null
  networking_mode: string | null
}

export type OrinPcStatus = {
  available: boolean
  unavailable_reason: OrinPcUnavailableReason | null
  state: OrinPcState
  install: OrinPcInstallProgress | null
  error: OrinPcErrorInfo | null
  provision_version: number | null
  expected_provision_version: number
  needs_reprovision: boolean
  needs_restart: boolean
  settings: OrinPcSettings
  session: OrinPcSessionInfo | null
  wsl: OrinPcWslInfo | null
  viewers: number
}

export type OrinPcSnapshotWindow = {
  id: string
  title: string
  app: string
  pid: number | null
  active: boolean
}

export type OrinPcSnapshotDiagnostic = {
  severity: string
  line: number
  message: string
  source: string | null
}

export type OrinPcSnapshotEditor = {
  file: string
  language: string | null
  dirty: boolean
  cursor: { line: number; column: number } | null
  selection: string
  visible_text: string
  diagnostics: OrinPcSnapshotDiagnostic[]
}

export type OrinPcSnapshotTerminal = {
  log: string | null
  tail: string
}

export type OrinPcSnapshotBrowser = {
  url: string
  title: string
  selection: string
  text: string
}

export type OrinPcContextSnapshot = {
  captured_at: string | null
  screen: { width: number; height: number } | null
  active_window: OrinPcSnapshotWindow | null
  windows: OrinPcSnapshotWindow[]
  cursor: { x: number; y: number } | null
  selection: string
  editor: OrinPcSnapshotEditor | null
  terminal: OrinPcSnapshotTerminal | null
  browser: OrinPcSnapshotBrowser | null
}

export type OrinPcConversationItem = {
  id: string
  title: string
  updated_at: string | null
}

const STATE_SET = new Set<string>(ORIN_PC_STATES)
const UNAVAILABLE_SET = new Set<string>(ORIN_PC_UNAVAILABLE_REASONS)
const RESOLUTION_SET = new Set<string>(ORIN_PC_RESOLUTIONS)

function requireRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw invalidResponseError()
  }
  return value as Record<string, unknown>
}

function parseSettings(value: unknown): OrinPcSettings {
  const data = rec(value)
  const rawResolution = str(data.resolution)
  const resolution: OrinPcResolution = RESOLUTION_SET.has(rawResolution)
    ? (rawResolution as OrinPcResolution)
    : 'fit'
  return {
    resolution,
    context_sharing: typeof data.context_sharing === 'boolean' ? data.context_sharing : true,
    keep_running_on_exit: typeof data.keep_running_on_exit === 'boolean' ? data.keep_running_on_exit : true,
    allow_mirrored_networking: typeof data.allow_mirrored_networking === 'boolean' ? data.allow_mirrored_networking : false,
  }
}

function parseInstallProgress(value: unknown): OrinPcInstallProgress | null {
  if (value === null || value === undefined) return null
  const data = requireRecord(value)
  const rawProgress = num(data.progress, 0)
  return {
    progress: Math.max(0, Math.min(1, rawProgress)),
    phase: str(data.phase),
    message: str(data.message),
  }
}

function parseErrorInfo(value: unknown): OrinPcErrorInfo | null {
  if (value === null || value === undefined) return null
  const data = requireRecord(value)
  const code = str(data.code)
  const message = str(data.message)
  if (!code && !message) return null
  return { code: code || 'unknown_error', message }
}

function parseSessionInfo(value: unknown): OrinPcSessionInfo | null {
  if (value === null || value === undefined) return null
  const data = requireRecord(value)
  return {
    geometry: optStr(data.geometry),
    started_at: optStr(data.started_at),
  }
}

function parseWslInfo(value: unknown): OrinPcWslInfo | null {
  if (value === null || value === undefined) return null
  const data = requireRecord(value)
  return {
    version: optStr(data.version),
    networking_mode: optStr(data.networking_mode),
  }
}

export function parseOrinPcStatus(value: unknown): OrinPcStatus {
  const data = requireRecord(value)
  if (typeof data.available !== 'boolean') throw invalidResponseError()

  let unavailableReason: OrinPcUnavailableReason | null = null
  if (data.unavailable_reason !== null && data.unavailable_reason !== undefined) {
    if (typeof data.unavailable_reason === 'string' && UNAVAILABLE_SET.has(data.unavailable_reason)) {
      unavailableReason = data.unavailable_reason as OrinPcUnavailableReason
    } else {
      unavailableReason = 'wsl_unavailable'
    }
  }

  if (typeof data.state !== 'string' || !STATE_SET.has(data.state)) {
    throw invalidResponseError()
  }

  const provisionVersion =
    typeof data.provision_version === 'number' && Number.isFinite(data.provision_version)
      ? Math.trunc(data.provision_version)
      : null

  const expectedProvisionVersion =
    typeof data.expected_provision_version === 'number' && Number.isFinite(data.expected_provision_version)
      ? Math.trunc(data.expected_provision_version)
      : 1

  return {
    available: data.available,
    unavailable_reason: unavailableReason,
    state: data.state as OrinPcState,
    install: parseInstallProgress(data.install),
    error: parseErrorInfo(data.error),
    provision_version: provisionVersion,
    expected_provision_version: expectedProvisionVersion,
    needs_reprovision: bool(data.needs_reprovision),
    needs_restart: bool(data.needs_restart),
    settings: parseSettings(data.settings),
    session: parseSessionInfo(data.session),
    wsl: parseWslInfo(data.wsl),
    viewers: Math.max(0, Math.trunc(num(data.viewers, 0))),
  }
}

function parseWindow(value: unknown): OrinPcSnapshotWindow | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  const title = str(data.title)
  const app = str(data.app)
  const id = str(data.id)
  if (!title && !app && !id) return null
  return {
    id,
    title,
    app,
    pid: typeof data.pid === 'number' && Number.isFinite(data.pid) ? Math.trunc(data.pid) : null,
    active: bool(data.active),
  }
}

function parseDiagnostic(value: unknown): OrinPcSnapshotDiagnostic | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  const message = str(data.message)
  if (!message) return null
  return {
    severity: str(data.severity, 'info'),
    line: Math.trunc(num(data.line, 0)),
    message,
    source: optStr(data.source),
  }
}

function parseEditor(value: unknown): OrinPcSnapshotEditor | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  const file = str(data.file)
  if (!file) return null
  const cursorRaw = rec(data.cursor)
  const hasCursor =
    typeof cursorRaw.line === 'number' &&
    Number.isFinite(cursorRaw.line) &&
    typeof cursorRaw.column === 'number' &&
    Number.isFinite(cursorRaw.column)
  return {
    file,
    language: optStr(data.language),
    dirty: bool(data.dirty),
    cursor: hasCursor
      ? { line: Math.trunc(cursorRaw.line as number), column: Math.trunc(cursorRaw.column as number) }
      : null,
    selection: str(data.selection),
    visible_text: str(data.visible_text),
    diagnostics: list(data.diagnostics, parseDiagnostic, 200),
  }
}

function parseTerminal(value: unknown): OrinPcSnapshotTerminal | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  const log = optStr(data.log)
  const tail = str(data.tail)
  if (!log && !tail) return null
  return { log, tail }
}

function parseBrowser(value: unknown): OrinPcSnapshotBrowser | null {
  if (value === null || value === undefined) return null
  if (typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  const url = str(data.url)
  const title = str(data.title)
  if (!url && !title) return null
  return {
    url,
    title,
    selection: str(data.selection),
    text: str(data.text),
  }
}

export function parseOrinPcContext(value: unknown): OrinPcContextSnapshot {
  const data = requireRecord(value)
  const screenRaw = rec(data.screen)
  const screen =
    typeof screenRaw.width === 'number' &&
    Number.isFinite(screenRaw.width) &&
    typeof screenRaw.height === 'number' &&
    Number.isFinite(screenRaw.height)
      ? { width: Math.trunc(screenRaw.width), height: Math.trunc(screenRaw.height) }
      : null
  const cursorRaw = rec(data.cursor)
  const cursor =
    typeof cursorRaw.x === 'number' &&
    Number.isFinite(cursorRaw.x) &&
    typeof cursorRaw.y === 'number' &&
    Number.isFinite(cursorRaw.y)
      ? { x: Math.trunc(cursorRaw.x), y: Math.trunc(cursorRaw.y) }
      : null

  return {
    captured_at: optStr(data.captured_at),
    screen,
    active_window: parseWindow(data.active_window),
    windows: list(data.windows, parseWindow, 100),
    cursor,
    selection: str(data.selection),
    editor: parseEditor(data.editor),
    terminal: parseTerminal(data.terminal),
    browser: parseBrowser(data.browser),
  }
}

function parseConversationItem(value: unknown): OrinPcConversationItem | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  const id = optStr(data.id) ?? optStr(data.conversation_id)
  if (!id) return null
  return {
    id,
    title: str(data.title),
    updated_at: optStr(data.updated_at),
  }
}

export function parseOrinPcConversationList(value: unknown): OrinPcConversationItem[] {
  const data = requireRecord(value)
  const rawList = Array.isArray(data.conversations)
    ? data.conversations
    : Array.isArray(data.items)
      ? data.items
      : null
  if (!rawList) throw invalidResponseError()
  return list(rawList, parseConversationItem, 500)
}

export function parseOrinPcCreateConversation(value: unknown): { conversation_id: string } {
  const data = requireRecord(value)
  const id = optStr(data.conversation_id) ?? optStr(data.id)
  if (!id) throw invalidResponseError()
  return { conversation_id: id }
}

export function getOrinPcStatus(client: ApiClient, signal?: AbortSignal): Promise<OrinPcStatus> {
  return client.request({
    path: '/v1/orin-pc',
    ...(signal ? { signal } : {}),
    parse: parseOrinPcStatus,
  })
}

export function installOrinPc(client: ApiClient, password: string): Promise<OrinPcStatus> {
  return client.request({
    path: '/v1/orin-pc/install',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    body: { password },
    expectedStatus: 202,
    parse: parseOrinPcStatus,
  })
}

export function cancelOrinPcInstall(client: ApiClient): Promise<OrinPcStatus> {
  return client.request({
    path: '/v1/orin-pc/install/cancel',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    parse: parseOrinPcStatus,
  })
}

export function startOrinPc(client: ApiClient): Promise<OrinPcStatus> {
  return client.request({
    path: '/v1/orin-pc/start',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    parse: parseOrinPcStatus,
  })
}

export function stopOrinPc(client: ApiClient): Promise<OrinPcStatus> {
  return client.request({
    path: '/v1/orin-pc/stop',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    parse: parseOrinPcStatus,
  })
}

export function restartOrinPc(client: ApiClient): Promise<OrinPcStatus> {
  return client.request({
    path: '/v1/orin-pc/restart',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    parse: parseOrinPcStatus,
  })
}

export function updateOrinPcSettings(
  client: ApiClient,
  patch: Partial<OrinPcSettings>,
): Promise<OrinPcStatus> {
  const body: Record<string, unknown> = {}
  if (patch.resolution !== undefined) body.resolution = patch.resolution
  if (patch.context_sharing !== undefined) body.context_sharing = patch.context_sharing
  if (patch.keep_running_on_exit !== undefined) body.keep_running_on_exit = patch.keep_running_on_exit
  if (patch.allow_mirrored_networking !== undefined) {
    body.allow_mirrored_networking = patch.allow_mirrored_networking
  }
  return client.request({
    path: '/v1/orin-pc/settings',
    method: 'PATCH',
    headers: ORIN_PC_MUTATION_HEADERS,
    body,
    parse: parseOrinPcStatus,
  })
}

export function setOrinPcPassword(client: ApiClient, password: string): Promise<void> {
  return client.request({
    path: '/v1/orin-pc/password',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    body: { password },
    expectedStatus: 204,
    parse: () => undefined,
  })
}

export function uninstallOrinPc(
  client: ApiClient,
  confirm: string,
  options?: { removeUnrecognized?: boolean },
): Promise<OrinPcStatus> {
  const body: Record<string, unknown> = { confirm }
  if (options?.removeUnrecognized) {
    body.remove_unrecognized = true
  }
  return client.request({
    path: '/v1/orin-pc/uninstall',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    body,
    parse: parseOrinPcStatus,
  })
}

export function getOrinPcContext(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<OrinPcContextSnapshot> {
  return client.request({
    path: '/v1/orin-pc/context',
    ...(signal ? { signal } : {}),
    parse: parseOrinPcContext,
  })
}

export function createOrinPcConversation(
  client: ApiClient,
  input?: { title?: string },
): Promise<{ conversation_id: string }> {
  const body = input?.title ? { title: input.title } : {}
  return client.request({
    path: '/v1/orin-pc/conversations',
    method: 'POST',
    headers: ORIN_PC_MUTATION_HEADERS,
    body,
    expectedStatus: 201,
    parse: parseOrinPcCreateConversation,
  })
}

export function listOrinPcConversations(
  client: ApiClient,
  signal?: AbortSignal,
): Promise<OrinPcConversationItem[]> {
  return client.request({
    path: '/v1/orin-pc/conversations',
    ...(signal ? { signal } : {}),
    parse: parseOrinPcConversationList,
  })
}

export function orinPcScreenUrl(
  ticket: string,
  locationLike?: Pick<Location, 'protocol' | 'host'>,
): string {
  const loc = locationLike ?? (typeof window !== 'undefined' ? window.location : { protocol: 'http:', host: '127.0.0.1' })
  const scheme = loc.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${scheme}//${loc.host}/v1/orin-pc/screen?ticket=${encodeURIComponent(ticket)}`
}
