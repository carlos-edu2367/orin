import type { ApiClient } from './client'
import { ApiError, invalidResponseError, parseApiErrorResponse } from './errors'
import { notifyUnauthenticated } from './session'
import type {
  ThemeAssetInfo,
  ThemeAssets,
  ThemeDocument,
  ThemePalette,
  ThemeScope,
  ThemeVariantName,
} from '../features/themes/engine/types'

export const THEME_CLIENT_HEADER_NAME = 'X-Orin-Theme-Client'
export const THEME_CLIENT_HEADER_VALUE = '1'

const THEME_MUTATION_HEADERS: Readonly<Record<string, string>> = Object.freeze({
  [THEME_CLIENT_HEADER_NAME]: THEME_CLIENT_HEADER_VALUE,
})

export type ThemeCssStatus = 'none' | 'pending' | 'approved'
export type ThemeDraftOrigin = 'user' | 'agent'

export type ThemePreviewMap = Partial<Record<ThemeVariantName, ThemePalette>>

export type ThemeSummaryErrorCode = 'theme_locked' | 'theme_corrupted' | (string & {})

export type ThemeSummaryError = {
  code: ThemeSummaryErrorCode
  message: string
}

export type ThemeSummary = {
  id: string
  ref: string
  name: string
  author: string
  description: string
  variants: ThemeVariantName[]
  preview: ThemePreviewMap
  etag: string
  updated_at: string
  has_draft: boolean
  css: ThemeCssStatus
  error?: ThemeSummaryError
}

export type ThemeDraftSummary =
  | {
      etag: string
      origin: ThemeDraftOrigin
      base_etag: string
    }
  | {
      error: 'theme_corrupted'
    }

export type ThemeDetail = ThemeSummary & {
  theme: ThemeDocument
  assets: ThemeAssets
  css_sha256: string | null
  draft: ThemeDraftSummary | null
}

export type ThemeDraft = {
  theme: ThemeDocument
  css: string
  etag: string
  origin: ThemeDraftOrigin
  base_etag: string
  assets: ThemeAssets
}

export type ThemeListResponse = {
  themes: ThemeSummary[]
  presets: ThemeSummary[]
  limits: {
    themes: number
  }
}

export type ThemeRefs = Record<ThemeScope, string | null>

export type ActiveThemesResponse = {
  revision: number
  use_theme_layout: boolean
  refs: ThemeRefs
  themes: Record<string, ThemeDetail>
  missing: string[]
}

export type CreateThemeInput = {
  theme: ThemeDocument
  css?: string
}

export type UpdateThemeInput = {
  theme: ThemeDocument
  css?: string
}

export type DuplicateThemeInput = {
  name?: string
}

export type UpdateThemeDraftInput = {
  theme: ThemeDocument
  css?: string
}

export type UpdateActiveThemesInput = {
  refs?: Partial<ThemeRefs>
  use_theme_layout?: boolean
}

export type ThemeCssSourceResponse = {
  css: string
  css_sha256: string | null
}

export type ThemeCssProblem = {
  path: string
  message: string
}

export type ThemeCssRemovedItem = {
  line: number
  snippet: string
  reason: string
  code: string
}

export type ThemeCssFilterTotals = {
  rules_in: number
  rules_out: number
  declarations_in: number
  declarations_out: number
  removed: number
  keyframes_in: number
  keyframes_out: number
}

export type ThemeCssCheckInput =
  | string
  | {
      css?: string
      draft?: boolean
    }

export type ThemeCssCheckResponse = {
  ok: boolean
  css_sha256: string | null
  source?: string
  warnings: string[]
  problems: ThemeCssProblem[]
  filtered_css?: string
  affected_parts: string[]
  removed: ThemeCssRemovedItem[]
  referenced_assets: string[]
  totals: ThemeCssFilterTotals
}

export type ThemeRawRequestOptions = {
  signal?: AbortSignal
  fetchImpl?: typeof fetch
}

export type UploadThemeAssetOptions = ThemeRawRequestOptions & {
  /** Overrides `file.type` when sending raw binary asset bytes. */
  contentType?: string
}

function asRecord(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw invalidResponseError()
  }
  return value as Record<string, unknown>
}

function asString(value: unknown, fallback?: string): string {
  if (typeof value === 'string') return value
  if (fallback !== undefined) return fallback
  throw invalidResponseError()
}

function asNonEmptyString(value: unknown): string {
  if (typeof value !== 'string' || value.length === 0) {
    throw invalidResponseError()
  }
  return value
}

function formatIfMatch(etag: string): string {
  const trimmed = etag.trim()
  if (!trimmed) {
    throw new TypeError('ETag is required for If-Match')
  }
  if (trimmed.startsWith('"') && trimmed.endsWith('"') && trimmed.length >= 2) {
    return trimmed
  }
  return `"${trimmed.replaceAll('"', '')}"`
}

function mutationHeaders(ifMatch?: string): Record<string, string> {
  if (ifMatch !== undefined) {
    return {
      ...THEME_MUTATION_HEADERS,
      'If-Match': formatIfMatch(ifMatch),
    }
  }
  return { ...THEME_MUTATION_HEADERS }
}

function encodeSegment(value: string, label: string): string {
  const trimmed = value.trim()
  if (!trimmed || trimmed.includes('/') || trimmed.includes('\\') || trimmed === '.' || trimmed === '..') {
    throw new TypeError(`Invalid ${label}`)
  }
  return encodeURIComponent(trimmed)
}

function parseVariantList(value: unknown): ThemeVariantName[] {
  if (!Array.isArray(value)) throw invalidResponseError()
  const out: ThemeVariantName[] = []
  for (const item of value) {
    if (item === 'dark' || item === 'light') {
      out.push(item)
    }
  }
  return out
}

function parsePalette(value: unknown): ThemePalette | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  if (
    typeof data.background !== 'string' ||
    typeof data.surface !== 'string' ||
    typeof data.text !== 'string' ||
    typeof data.accent !== 'string'
  ) {
    return null
  }
  return {
    background: data.background,
    surface: data.surface,
    text: data.text,
    accent: data.accent,
  }
}

function parsePreview(value: unknown): ThemePreviewMap {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  const data = value as Record<string, unknown>
  const out: ThemePreviewMap = {}
  const dark = parsePalette(data.dark)
  if (dark) out.dark = dark
  const light = parsePalette(data.light)
  if (light) out.light = light
  return out
}

function parseCssStatus(value: unknown): ThemeCssStatus {
  if (value === 'none' || value === 'pending' || value === 'approved') return value
  return 'none'
}

function parseDraftOrigin(value: unknown): ThemeDraftOrigin {
  if (value === 'user' || value === 'agent') return value
  return 'user'
}

export function parseThemeAssetInfo(value: unknown): ThemeAssetInfo {
  const data = asRecord(value)
  const name = asNonEmptyString(data.name)
  const kind = data.kind === 'font' ? 'font' : data.kind === 'image' ? 'image' : null
  if (!kind) throw invalidResponseError()
  const bytes = typeof data.bytes === 'number' && Number.isFinite(data.bytes) ? data.bytes : 0
  const info: ThemeAssetInfo = { name, kind, bytes }
  if (typeof data.width === 'number' && Number.isFinite(data.width)) info.width = data.width
  if (typeof data.height === 'number' && Number.isFinite(data.height)) info.height = data.height
  if (data.luma && typeof data.luma === 'object' && !Array.isArray(data.luma)) {
    const luma = data.luma as Record<string, unknown>
    if (
      typeof luma.p5 === 'number' &&
      Number.isFinite(luma.p5) &&
      typeof luma.p95 === 'number' &&
      Number.isFinite(luma.p95)
    ) {
      info.luma = { p5: luma.p5, p95: luma.p95 }
    }
  }
  if (data.animated === true) info.animated = true
  return info
}

function parseAssetsMap(value: unknown): ThemeAssets {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  const out: ThemeAssets = {}
  for (const [key, item] of Object.entries(value as Record<string, unknown>)) {
    if (key === '__proto__' || key === 'constructor' || key === 'prototype') continue
    out[key] = parseThemeAssetInfo(item)
  }
  return out
}

function parseThemeSummaryError(value: unknown): ThemeSummaryError | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
  const rec = value as Record<string, unknown>
  if (typeof rec.code !== 'string' || rec.code.length === 0) return undefined
  return {
    code: rec.code as ThemeSummaryErrorCode,
    message: typeof rec.message === 'string' ? rec.message : '',
  }
}

export function parseThemeSummary(value: unknown): ThemeSummary {
  const data = asRecord(value)
  const error = parseThemeSummaryError(data.error)
  if (error) {
    const id = asString(data.id, '')
    const ref = typeof data.ref === 'string' && data.ref.length > 0
      ? data.ref
      : (id ? `custom:${id}` : '')
    return {
      id,
      ref,
      name: asString(data.name, ''),
      author: asString(data.author, ''),
      description: asString(data.description, ''),
      variants: Array.isArray(data.variants) ? parseVariantList(data.variants) : [],
      preview: parsePreview(data.preview),
      etag: asString(data.etag, ''),
      updated_at: asString(data.updated_at, ''),
      has_draft: data.has_draft === true,
      css: parseCssStatus(data.css),
      error,
    }
  }
  return {
    id: asNonEmptyString(data.id),
    ref: asNonEmptyString(data.ref),
    name: asString(data.name, ''),
    author: asString(data.author, ''),
    description: asString(data.description, ''),
    variants: parseVariantList(data.variants),
    preview: parsePreview(data.preview),
    etag: asString(data.etag, ''),
    updated_at: asString(data.updated_at, ''),
    has_draft: data.has_draft === true,
    css: parseCssStatus(data.css),
  }
}

function parseDraftSummary(value: unknown): ThemeDraftSummary | null {
  if (value === null || value === undefined) return null
  const data = asRecord(value)
  if (data.error === 'theme_corrupted') {
    return { error: 'theme_corrupted' }
  }
  return {
    etag: asString(data.etag, ''),
    origin: parseDraftOrigin(data.origin),
    base_etag: asString(data.base_etag, ''),
  }
}

export function parseThemeDetail(value: unknown): ThemeDetail {
  const data = asRecord(value)
  const summary = parseThemeSummary(data)
  const rawTheme = asRecord(data.theme)
  return {
    ...summary,
    theme: rawTheme as unknown as ThemeDocument,
    assets: parseAssetsMap(data.assets),
    css_sha256: typeof data.css_sha256 === 'string' ? data.css_sha256 : null,
    draft: parseDraftSummary(data.draft),
  }
}

export function parseThemeDraft(value: unknown): ThemeDraft {
  const data = asRecord(value)
  return {
    theme: asRecord(data.theme) as unknown as ThemeDocument,
    css: asString(data.css, ''),
    etag: asString(data.etag, ''),
    origin: parseDraftOrigin(data.origin),
    base_etag: asString(data.base_etag, ''),
    assets: parseAssetsMap(data.assets),
  }
}

export function parseThemeListResponse(value: unknown): ThemeListResponse {
  const data = asRecord(value)
  const themes = Array.isArray(data.themes) ? data.themes.map(parseThemeSummary) : []
  const presets = Array.isArray(data.presets) ? data.presets.map(parseThemeSummary) : []
  const limitsRaw = data.limits && typeof data.limits === 'object' && !Array.isArray(data.limits)
    ? (data.limits as Record<string, unknown>)
    : {}
  const limitThemes = typeof limitsRaw.themes === 'number' && Number.isFinite(limitsRaw.themes)
    ? limitsRaw.themes
    : 100
  return {
    themes,
    presets,
    limits: { themes: limitThemes },
  }
}

function parseRefValue(value: unknown): string | null {
  if (value === null || value === undefined || value === '') return null
  if (typeof value === 'string') return value
  throw invalidResponseError()
}

export function parseActiveThemesResponse(value: unknown): ActiveThemesResponse {
  const data = asRecord(value)
  const revision = typeof data.revision === 'number' && Number.isFinite(data.revision) ? data.revision : 0
  const useThemeLayout = data.use_theme_layout !== false
  const refsRaw = asRecord(data.refs)
  const refs: ThemeRefs = {
    general: parseRefValue(refsRaw.general),
    chat: parseRefValue(refsRaw.chat),
    code: parseRefValue(refsRaw.code),
    pulse: parseRefValue(refsRaw.pulse),
  }
  const themes: Record<string, ThemeDetail> = {}
  if (data.themes && typeof data.themes === 'object' && !Array.isArray(data.themes)) {
    for (const [key, item] of Object.entries(data.themes as Record<string, unknown>)) {
      if (key === '__proto__' || key === 'constructor' || key === 'prototype') continue
      if (item && typeof item === 'object') {
        themes[key] = parseThemeDetail(item)
      }
    }
  }
  const missing = Array.isArray(data.missing)
    ? data.missing.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : []
  return {
    revision,
    use_theme_layout: useThemeLayout,
    refs,
    themes,
    missing,
  }
}

function parseNonNegativeInt(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? Math.floor(value) : 0
}

function parseCssSourceResponse(value: unknown): ThemeCssSourceResponse {
  const data = asRecord(value)
  return {
    css: typeof data.css === 'string' ? data.css : '',
    css_sha256: typeof data.css_sha256 === 'string' && data.css_sha256.length > 0 ? data.css_sha256 : null,
  }
}

function parseCssCheckResponse(value: unknown): ThemeCssCheckResponse {
  const data = asRecord(value)
  const warnings = Array.isArray(data.warnings)
    ? data.warnings.filter((item): item is string => typeof item === 'string')
    : []
  const problems: ThemeCssProblem[] = []
  if (Array.isArray(data.problems)) {
    for (const entry of data.problems) {
      if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
        const rec = entry as Record<string, unknown>
        problems.push({
          path: typeof rec.path === 'string' ? rec.path : '',
          message: typeof rec.message === 'string' ? rec.message : '',
        })
      }
    }
  }
  const affectedParts = Array.isArray(data.affected_parts)
    ? data.affected_parts.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : []
  const removed: ThemeCssRemovedItem[] = []
  if (Array.isArray(data.removed)) {
    for (const entry of data.removed) {
      if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
        const rec = entry as Record<string, unknown>
        removed.push({
          line: typeof rec.line === 'number' && Number.isFinite(rec.line) && rec.line >= 1 ? Math.floor(rec.line) : 1,
          snippet: typeof rec.snippet === 'string' ? rec.snippet : '',
          reason: typeof rec.reason === 'string' ? rec.reason : '',
          code: typeof rec.code === 'string' ? rec.code : 'removed',
        })
      }
    }
  }
  const referencedAssets = Array.isArray(data.referenced_assets)
    ? data.referenced_assets.filter((item): item is string => typeof item === 'string' && item.length > 0)
    : []
  const rawTotals =
    data.totals && typeof data.totals === 'object' && !Array.isArray(data.totals)
      ? (data.totals as Record<string, unknown>)
      : {}
  const totals: ThemeCssFilterTotals = {
    rules_in: parseNonNegativeInt(rawTotals.rules_in),
    rules_out: parseNonNegativeInt(rawTotals.rules_out),
    declarations_in: parseNonNegativeInt(rawTotals.declarations_in),
    declarations_out: parseNonNegativeInt(rawTotals.declarations_out),
    removed: parseNonNegativeInt(rawTotals.removed ?? removed.length),
    keyframes_in: parseNonNegativeInt(rawTotals.keyframes_in),
    keyframes_out: parseNonNegativeInt(rawTotals.keyframes_out),
  }
  return {
    ok: data.ok === true,
    css_sha256: typeof data.css_sha256 === 'string' ? data.css_sha256 : null,
    source: typeof data.source === 'string' ? data.source : undefined,
    warnings,
    problems,
    filtered_css: typeof data.filtered_css === 'string' ? data.filtered_css : undefined,
    affected_parts: affectedParts,
    removed,
    referenced_assets: referencedAssets,
    totals,
  }
}

async function rawFetch(
  client: ApiClient,
  path: string,
  init: {
    method: 'GET' | 'POST'
    accept: string
    contentType?: string
    body?: Blob | File
    mutation?: boolean
    signal?: AbortSignal
    fetchImpl?: typeof fetch
  },
): Promise<Response> {
  const url = client.resolveUrl(path)
  const headers = new Headers({ Accept: init.accept })
  if (init.contentType) {
    headers.set('Content-Type', init.contentType)
  }
  if (init.mutation) {
    headers.set(THEME_CLIENT_HEADER_NAME, THEME_CLIENT_HEADER_VALUE)
    const csrf = client.socketCsrfToken()
    if (csrf) headers.set('X-CSRF-Token', csrf)
  }
  const fn = init.fetchImpl ?? fetch
  const response = await fn.call(globalThis, url, {
    method: init.method,
    headers,
    credentials: 'same-origin',
    body: init.body,
    signal: init.signal,
  })
  if (response.status === 401) {
    notifyUnauthenticated()
  }
  return response
}

export function listThemes(client: ApiClient, signal?: AbortSignal): Promise<ThemeListResponse> {
  return client.request({
    path: '/v1/themes',
    signal,
    parse: parseThemeListResponse,
  })
}

export function createTheme(client: ApiClient, input: CreateThemeInput): Promise<ThemeDetail> {
  return client.request({
    path: '/v1/themes',
    method: 'POST',
    headers: mutationHeaders(),
    body: input,
    parse: parseThemeDetail,
  })
}

export async function importTheme(
  client: ApiClient,
  file: Blob | File,
  options: ThemeRawRequestOptions = {},
): Promise<ThemeDetail> {
  const response = await rawFetch(client, '/v1/themes/import', {
    method: 'POST',
    accept: 'application/json',
    contentType: 'application/zip',
    body: file,
    mutation: true,
    signal: options.signal,
    fetchImpl: options.fetchImpl,
  })
  if (!response.ok) {
    throw await parseApiErrorResponse(response)
  }
  try {
    return parseThemeDetail(await response.json())
  } catch (error) {
    if (error instanceof ApiError) throw error
    throw invalidResponseError()
  }
}

export function getTheme(client: ApiClient, themeId: string, signal?: AbortSignal): Promise<ThemeDetail> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}`,
    signal,
    parse: parseThemeDetail,
  })
}

export function updateTheme(
  client: ApiClient,
  themeId: string,
  input: UpdateThemeInput,
  etag: string,
): Promise<ThemeDetail> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}`,
    method: 'PUT',
    headers: mutationHeaders(etag),
    body: input,
    parse: parseThemeDetail,
  })
}

export function deleteTheme(client: ApiClient, themeId: string): Promise<void> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}`,
    method: 'DELETE',
    headers: mutationHeaders(),
    parse: () => undefined,
  })
}

export function duplicateTheme(
  client: ApiClient,
  themeId: string,
  input: DuplicateThemeInput = {},
): Promise<ThemeDetail> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}/duplicate`,
    method: 'POST',
    headers: mutationHeaders(),
    body: input,
    parse: parseThemeDetail,
  })
}

export async function uploadThemeAsset(
  client: ApiClient,
  themeId: string,
  file: Blob | File,
  options: UploadThemeAssetOptions = {},
): Promise<ThemeAssetInfo> {
  const contentType = options.contentType || file.type || 'application/octet-stream'
  const response = await rawFetch(client, `/v1/themes/${encodeSegment(themeId, 'themeId')}/assets`, {
    method: 'POST',
    accept: 'application/json',
    contentType,
    body: file,
    mutation: true,
    signal: options.signal,
    fetchImpl: options.fetchImpl,
  })
  if (!response.ok) {
    throw await parseApiErrorResponse(response)
  }
  try {
    return parseThemeAssetInfo(await response.json())
  } catch (error) {
    if (error instanceof ApiError) throw error
    throw invalidResponseError()
  }
}

export function themeAssetUrl(client: ApiClient, themeId: string, assetName: string): string {
  return client.resolveUrl(
    `/v1/themes/${encodeSegment(themeId, 'themeId')}/assets/${encodeSegment(assetName, 'assetName')}`,
  )
}

export async function getThemeCssSource(
  client: ApiClient,
  themeId: string,
  options: ThemeRawRequestOptions = {},
): Promise<ThemeCssSourceResponse> {
  const path = `/v1/themes/${encodeSegment(themeId, 'themeId')}/css/source`
  if (options.fetchImpl) {
    const response = await rawFetch(client, path, {
      method: 'GET',
      accept: 'application/json',
      signal: options.signal,
      fetchImpl: options.fetchImpl,
    })
    if (!response.ok) {
      throw await parseApiErrorResponse(response)
    }
    try {
      return parseCssSourceResponse(await response.json())
    } catch (error) {
      if (error instanceof ApiError) throw error
      throw invalidResponseError()
    }
  }
  return client.request({
    path,
    signal: options.signal,
    parse: parseCssSourceResponse,
  })
}

export async function getThemeCss(
  client: ApiClient,
  themeId: string,
  options: ThemeRawRequestOptions = {},
): Promise<string | null> {
  const response = await rawFetch(client, `/v1/themes/${encodeSegment(themeId, 'themeId')}/css`, {
    method: 'GET',
    accept: 'text/css',
    signal: options.signal,
    fetchImpl: options.fetchImpl,
  })
  if (response.status === 404) return null
  if (!response.ok) {
    throw await parseApiErrorResponse(response)
  }
  return response.text()
}

export function themeCssUrl(client: ApiClient, themeId: string, cssSha256?: string | null): string {
  const basePath = `/v1/themes/${encodeSegment(themeId, 'themeId')}/css`
  const trimmed = typeof cssSha256 === 'string' ? cssSha256.trim() : ''
  return client.resolveUrl(basePath, trimmed.length > 0 ? { v: trimmed } : undefined)
}

export function checkThemeCss(
  client: ApiClient,
  themeId: string,
  input: ThemeCssCheckInput = {},
  signal?: AbortSignal,
): Promise<ThemeCssCheckResponse> {
  const body =
    typeof input === 'string'
      ? { css: input }
      : {
          ...(input.css !== undefined ? { css: input.css } : {}),
          ...(input.draft !== undefined ? { draft: input.draft } : {}),
        }
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}/css/check`,
    method: 'POST',
    headers: mutationHeaders(),
    body,
    signal,
    parse: parseCssCheckResponse,
  })
}

export function approveThemeCss(
  client: ApiClient,
  themeId: string,
  cssSha256: string,
  signal?: AbortSignal,
): Promise<ThemeDetail> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}/css/approve`,
    method: 'POST',
    headers: mutationHeaders(),
    body: { css_sha256: cssSha256 },
    signal,
    parse: parseThemeDetail,
  })
}

export async function exportTheme(
  client: ApiClient,
  themeId: string,
  options: ThemeRawRequestOptions = {},
): Promise<Blob> {
  const response = await rawFetch(client, `/v1/themes/${encodeSegment(themeId, 'themeId')}/export`, {
    method: 'GET',
    accept: 'application/zip, application/octet-stream',
    signal: options.signal,
    fetchImpl: options.fetchImpl,
  })
  if (!response.ok) {
    throw await parseApiErrorResponse(response)
  }
  return response.blob()
}

export function getThemeDraft(client: ApiClient, themeId: string, signal?: AbortSignal): Promise<ThemeDraft> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}/draft`,
    signal,
    parse: parseThemeDraft,
  })
}

export type ThemeDraftRequestOptions = {
  timeoutMs?: number
}

export function updateThemeDraft(
  client: ApiClient,
  themeId: string,
  input: UpdateThemeDraftInput,
  etag: string,
  options?: ThemeDraftRequestOptions,
): Promise<ThemeDraft> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}/draft`,
    method: 'PUT',
    headers: mutationHeaders(etag),
    body: input,
    timeoutMs: options?.timeoutMs,
    parse: parseThemeDraft,
  })
}

export function deleteThemeDraft(client: ApiClient, themeId: string): Promise<void> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}/draft`,
    method: 'DELETE',
    headers: mutationHeaders(),
    parse: () => undefined,
  })
}

export function publishThemeDraft(
  client: ApiClient,
  themeId: string,
  etag: string,
  options?: ThemeDraftRequestOptions,
): Promise<ThemeDetail> {
  return client.request({
    path: `/v1/themes/${encodeSegment(themeId, 'themeId')}/draft/publish`,
    method: 'POST',
    headers: mutationHeaders(etag),
    timeoutMs: options?.timeoutMs,
    parse: parseThemeDetail,
  })
}

export function listThemePresets(client: ApiClient, signal?: AbortSignal): Promise<ThemeSummary[]> {
  return client.request({
    path: '/v1/theme-presets',
    signal,
    parse: (value) => {
      if (Array.isArray(value)) return value.map(parseThemeSummary)
      const data = asRecord(value)
      return Array.isArray(data.presets) ? data.presets.map(parseThemeSummary) : []
    },
  })
}

export function getThemePreset(client: ApiClient, slug: string, signal?: AbortSignal): Promise<ThemeDetail> {
  return client.request({
    path: `/v1/theme-presets/${encodeSegment(slug, 'slug')}`,
    signal,
    parse: parseThemeDetail,
  })
}

export function duplicateThemePreset(
  client: ApiClient,
  slug: string,
  input: DuplicateThemeInput = {},
): Promise<ThemeDetail> {
  return client.request({
    path: `/v1/theme-presets/${encodeSegment(slug, 'slug')}/duplicate`,
    method: 'POST',
    headers: mutationHeaders(),
    body: input,
    parse: parseThemeDetail,
  })
}

export function themePresetAssetUrl(client: ApiClient, slug: string, assetName: string): string {
  return client.resolveUrl(
    `/v1/theme-presets/${encodeSegment(slug, 'slug')}/assets/${encodeSegment(assetName, 'assetName')}`,
  )
}

export function getActiveThemes(client: ApiClient, signal?: AbortSignal): Promise<ActiveThemesResponse> {
  return client.request({
    path: '/v1/themes/active',
    signal,
    parse: parseActiveThemesResponse,
  })
}

export function updateActiveThemes(
  client: ApiClient,
  input: UpdateActiveThemesInput,
): Promise<ActiveThemesResponse> {
  return client.request({
    path: '/v1/themes/active',
    method: 'PUT',
    headers: mutationHeaders(),
    body: input,
    parse: parseActiveThemesResponse,
  })
}
