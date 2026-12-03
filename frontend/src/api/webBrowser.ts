import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export type WebSearchSettingsStatus = {
  provider: string
  enabled: boolean
  has_stored_key: boolean
  has_env_fallback: boolean
  effective_active: boolean
  available_providers: string[]
}

export type WebSearchSettingsUpdate = {
  provider: string
  enabled: boolean
  api_key?: string
}

export type BrowserProfileItem = {
  profile_id: string
  size_bytes: number
  updated_at: string | null
  locked: boolean
}

export type BrowserProfilesPayload = {
  profiles: BrowserProfileItem[]
  playwright_package: string
  default_mode: 'isolated' | 'persistent'
  persistent_workspaces: string[]
}

function asRecord(value: unknown): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalidResponseError()
  }
  return value as Record<string, unknown>
}

function parseWebSearchStatus(value: unknown): WebSearchSettingsStatus {
  const data = asRecord(value)
  const providers = Array.isArray(data.available_providers)
    ? data.available_providers.filter((item): item is string => typeof item === 'string')
    : ['brave']
  return {
    provider: typeof data.provider === 'string' ? data.provider : 'brave',
    enabled: data.enabled === true,
    has_stored_key: data.has_stored_key === true,
    has_env_fallback: data.has_env_fallback === true,
    effective_active: data.effective_active === true,
    available_providers: providers,
  }
}

function parseBrowserProfiles(value: unknown): BrowserProfilesPayload {
  const data = asRecord(value)
  if (!Array.isArray(data.profiles)) throw invalidResponseError()
  const profiles: BrowserProfileItem[] = data.profiles.map((entry) => {
    const item = asRecord(entry)
    return {
      profile_id: typeof item.profile_id === 'string' ? item.profile_id : '',
      size_bytes: typeof item.size_bytes === 'number' ? item.size_bytes : 0,
      updated_at: typeof item.updated_at === 'string' ? item.updated_at : null,
      locked: item.locked === true,
    }
  })
  const persistentWorkspaces = Array.isArray(data.persistent_workspaces)
    ? data.persistent_workspaces.filter((item): item is string => typeof item === 'string')
    : []
  return {
    profiles,
    playwright_package: typeof data.playwright_package === 'string' ? data.playwright_package : '',
    default_mode: data.default_mode === 'persistent' ? 'persistent' : 'isolated',
    persistent_workspaces: persistentWorkspaces,
  }
}

export function getWebSearchSettings(client: ApiClient): Promise<WebSearchSettingsStatus> {
  return client.request({ path: '/v1/settings/web-search', parse: parseWebSearchStatus })
}

export function updateWebSearchSettings(
  client: ApiClient,
  payload: WebSearchSettingsUpdate,
): Promise<WebSearchSettingsStatus> {
  return client.request({
    path: '/v1/settings/web-search',
    method: 'PUT',
    body: payload,
    intent: client.createMutationIntent(),
    parse: parseWebSearchStatus,
  })
}

export function deleteWebSearchKey(client: ApiClient): Promise<WebSearchSettingsStatus> {
  return client.request({
    path: '/v1/settings/web-search/key',
    method: 'DELETE',
    intent: client.createMutationIntent(),
    parse: parseWebSearchStatus,
  })
}

export function getBrowserProfiles(client: ApiClient): Promise<BrowserProfilesPayload> {
  return client.request({ path: '/v1/settings/browser/profiles', parse: parseBrowserProfiles })
}

export function setBrowserProfileMode(
  client: ApiClient,
  mode: 'isolated' | 'persistent',
  workspaceId?: string | null,
): Promise<BrowserProfilesPayload> {
  const body: { mode: 'isolated' | 'persistent'; workspace_id?: string } = { mode }
  if (workspaceId) {
    body.workspace_id = workspaceId
  }
  return client.request({
    path: '/v1/settings/browser/profiles/mode',
    method: 'PUT',
    body,
    intent: client.createMutationIntent(),
    parse: parseBrowserProfiles,
  })
}

export function deleteBrowserProfile(
  client: ApiClient,
  profileId: string,
): Promise<{ deleted: string }> {
  return client.request({
    path: `/v1/settings/browser/profiles/${encodeURIComponent(profileId)}`,
    method: 'DELETE',
    intent: client.createMutationIntent(),
    parse: (value) => {
      const data = asRecord(value)
      return { deleted: typeof data.deleted === 'string' ? data.deleted : profileId }
    },
  })
}
