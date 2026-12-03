import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export type InstalledVersion = { version: string; is_current: boolean; removable: boolean }
export type LatestRelease = { version: string; url: string; published_at?: string }
export type InstallationStatus = {
  installation_kind: 'development' | 'installed'
  current_version: string
  previous_version?: string | null
  installed_versions: InstalledVersion[]
  latest_release: LatestRelease | null
  latest_release_error: 'unavailable' | null
  update_available: boolean
  checked_at: string
}

export type InstallationDbStatus = {
  path: string
  exists: boolean
  db_bytes: number
  wal_bytes: number
  shm_bytes: number
  total_bytes: number
  free_bytes: number
  alert_threshold_bytes: number
  alert: boolean
}

export type InstallationDbCompactResult = {
  ok: boolean
  before_bytes: number
  after_bytes: number
  reclaimed_bytes: number
  pruned_rows: number
  integrity_ok: boolean
}

export type InstallationRollbackResult = {
  status: string
  target_version: string
  restore_db: boolean
  restart_required: boolean
  detached?: boolean
}

function parseStatus(value: unknown): InstallationStatus {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  const data = value as Record<string, unknown>
  if (data.installation_kind !== 'development' && data.installation_kind !== 'installed') throw invalidResponseError()
  if (typeof data.current_version !== 'string' || typeof data.checked_at !== 'string') throw invalidResponseError()
  if (!Array.isArray(data.installed_versions)) throw invalidResponseError()
  const installed_versions = data.installed_versions.map((item) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) throw invalidResponseError()
    const version = item as Record<string, unknown>
    if (typeof version.version !== 'string' || typeof version.is_current !== 'boolean' || typeof version.removable !== 'boolean') throw invalidResponseError()
    return { version: version.version, is_current: version.is_current, removable: version.removable }
  })
  let latest_release: LatestRelease | null = null
  if (data.latest_release !== null) {
    if (!data.latest_release || typeof data.latest_release !== 'object' || Array.isArray(data.latest_release)) throw invalidResponseError()
    const release = data.latest_release as Record<string, unknown>
    if (typeof release.version !== 'string' || typeof release.url !== 'string') throw invalidResponseError()
    latest_release = { version: release.version, url: release.url, ...(typeof release.published_at === 'string' ? { published_at: release.published_at } : {}) }
  }
  if (data.latest_release_error !== null && data.latest_release_error !== 'unavailable') throw invalidResponseError()
  if (typeof data.update_available !== 'boolean') throw invalidResponseError()
  const previous_version = typeof data.previous_version === 'string' ? data.previous_version : null
  return {
    installation_kind: data.installation_kind, current_version: data.current_version, previous_version,
    installed_versions, latest_release, latest_release_error: data.latest_release_error,
    update_available: data.update_available, checked_at: data.checked_at,
  }
}

function parseDbStatus(value: unknown): InstallationDbStatus {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  const data = value as Record<string, unknown>
  if (
    typeof data.path !== 'string' ||
    typeof data.exists !== 'boolean' ||
    typeof data.db_bytes !== 'number' ||
    typeof data.wal_bytes !== 'number' ||
    typeof data.shm_bytes !== 'number' ||
    typeof data.total_bytes !== 'number' ||
    typeof data.free_bytes !== 'number' ||
    typeof data.alert_threshold_bytes !== 'number' ||
    typeof data.alert !== 'boolean'
  ) {
    throw invalidResponseError()
  }
  return {
    path: data.path,
    exists: data.exists,
    db_bytes: data.db_bytes,
    wal_bytes: data.wal_bytes,
    shm_bytes: data.shm_bytes,
    total_bytes: data.total_bytes,
    free_bytes: data.free_bytes,
    alert_threshold_bytes: data.alert_threshold_bytes,
    alert: data.alert,
  }
}

function parseDbCompactResult(value: unknown): InstallationDbCompactResult {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  const data = value as Record<string, unknown>
  if (
    typeof data.ok !== 'boolean' ||
    typeof data.before_bytes !== 'number' ||
    typeof data.after_bytes !== 'number' ||
    typeof data.reclaimed_bytes !== 'number' ||
    typeof data.pruned_rows !== 'number' ||
    typeof data.integrity_ok !== 'boolean'
  ) {
    throw invalidResponseError()
  }
  return {
    ok: data.ok,
    before_bytes: data.before_bytes,
    after_bytes: data.after_bytes,
    reclaimed_bytes: data.reclaimed_bytes,
    pruned_rows: data.pruned_rows,
    integrity_ok: data.integrity_ok,
  }
}

function parseRollbackResult(value: unknown): InstallationRollbackResult {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  const data = value as Record<string, unknown>
  if (
    typeof data.status !== 'string' ||
    typeof data.target_version !== 'string' ||
    typeof data.restore_db !== 'boolean' ||
    typeof data.restart_required !== 'boolean'
  ) {
    throw invalidResponseError()
  }
  return {
    status: data.status,
    target_version: data.target_version,
    restore_db: data.restore_db,
    restart_required: data.restart_required,
    ...(typeof data.detached === 'boolean' ? { detached: data.detached } : {}),
  }
}

export function getInstallationStatus(
  client: ApiClient,
  signal?: AbortSignal,
  options?: { refresh?: boolean },
): Promise<InstallationStatus> {
  return client.request({
    path: '/v1/installation/status',
    query: options?.refresh ? { refresh: true } : undefined,
    signal,
    parse: parseStatus,
  })
}

export function removeInstalledVersion(client: ApiClient, version: string, intent = client.createMutationIntent()): Promise<{ removed_version: string }> {
  return client.request({ path: `/v1/installation/versions/${encodeURIComponent(version)}`, method: 'DELETE', intent, parse: (value) => {
    if (!value || typeof value !== 'object' || Array.isArray(value) || typeof (value as Record<string, unknown>).removed_version !== 'string') throw invalidResponseError()
    return { removed_version: (value as Record<string, unknown>).removed_version as string }
  } })
}

export function getInstallationDbStatus(client: ApiClient, signal?: AbortSignal): Promise<InstallationDbStatus> {
  return client.request({ path: '/v1/installation/db/status', signal, parse: parseDbStatus })
}

export function compactInstallationDb(
  client: ApiClient,
  payload: { prune_days?: number } = {},
  intent = client.createMutationIntent(),
): Promise<InstallationDbCompactResult> {
  return client.request({
    path: '/v1/installation/db/compact',
    method: 'POST',
    body: payload,
    intent,
    parse: parseDbCompactResult,
  })
}

export function triggerInstallationRollback(
  client: ApiClient,
  payload: { restore_db?: boolean; confirm_data_loss?: boolean },
  intent = client.createMutationIntent(),
): Promise<InstallationRollbackResult> {
  return client.request({
    path: '/v1/installation/rollback',
    method: 'POST',
    body: payload,
    intent,
    parse: parseRollbackResult,
  })
}
