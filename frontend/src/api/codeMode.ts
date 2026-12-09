import type { ApiClient } from './client'
import { invalidResponseError } from './errors'

export type CodePermissionMode = 'accept_edits' | 'plan_mode' | 'ask_permissions' | 'full_autonomy' | 'auto' | 'dont_ask'
export type PermissionMode = CodePermissionMode
export type CodeAutonomy =
  | 'approval_required'
  | 'code_autonomy'
  | 'full_autonomy'
  | 'plan_mode'
  | 'ask_permissions'
  | 'accept_edits'
  | 'auto'
  | 'dont_ask'

export type CodeModeSettings = {
  autonomy: CodeAutonomy
  system_notifications: boolean
  monitoring_enabled: boolean
  notify_permissions?: boolean
  notify_completion?: boolean
  notification_sound?: boolean
}

/** The one name of the `full_autonomy` mode, on every screen. */
export const FULL_AUTONOMY_LABEL = 'Sem restrições'
/** What the mode does, honestly: with the person's authority nothing asks first. */
export const FULL_AUTONOMY_PROMISE =
  'Nada pede confirmação: deploy, banco de produção, publicação, push, PR, plugins, skills e ferramentas destrutivas rodam direto e ficam registrados na atividade.'
/** The short list of what still holds in that mode. */
export const FULL_AUTONOMY_STILL_APPLIES =
  'Continuam valendo: suas regras de negar e perguntar, a política que desativa o bypass, o bloqueio de desligar ou reiniciar a máquina e o sigilo de segredos. Agendas criadas pelo agente, Pulse e pipelines não herdam este modo.'

export const CODE_PERMISSION_MODES: ReadonlyArray<{
  mode: CodePermissionMode
  autonomy: CodeAutonomy
  label: string
  shortLabel: string
}> = [
  { mode: 'accept_edits', autonomy: 'code_autonomy', label: 'Aceitar edições automaticamente', shortLabel: 'Aceitar edições' },
  { mode: 'plan_mode', autonomy: 'plan_mode', label: 'Modo Plano', shortLabel: 'Plano' },
  { mode: 'ask_permissions', autonomy: 'approval_required', label: 'Perguntar permissões', shortLabel: 'Perguntar' },
  { mode: 'full_autonomy', autonomy: 'full_autonomy', label: FULL_AUTONOMY_LABEL, shortLabel: FULL_AUTONOMY_LABEL },
  { mode: 'auto', autonomy: 'auto', label: 'Automático (classificador decide)', shortLabel: 'Automático' },
  { mode: 'dont_ask', autonomy: 'dont_ask', label: 'Não perguntar (nega o que pediria confirmação)', shortLabel: 'Não perguntar' },
]

const VALID_AUTONOMY = new Set<string>([
  'approval_required',
  'code_autonomy',
  'full_autonomy',
  'plan_mode',
  'ask_permissions',
  'accept_edits',
  'auto',
  'dont_ask',
])

export function normalizeCodePermissionMode(value: string | undefined | null): CodePermissionMode {
  switch (value) {
    case 'approval_required':
    case 'ask_permissions':
      return 'ask_permissions'
    case 'code_autonomy':
    case 'accept_edits':
      return 'accept_edits'
    case 'plan_mode':
      return 'plan_mode'
    case 'full_autonomy':
    case 'bypassPermissions':
      return 'full_autonomy'
    case 'default':
    case 'manual':
      return 'ask_permissions'
    case 'acceptEdits':
      return 'accept_edits'
    case 'plan':
      return 'plan_mode'
    case 'auto':
      return 'auto'
    case 'dontAsk':
    case 'dont_ask':
      return 'dont_ask'
    default:
      return 'ask_permissions'
  }
}

export function permissionModeToAutonomy(mode: CodePermissionMode): CodeAutonomy {
  switch (mode) {
    case 'ask_permissions':
      return 'approval_required'
    case 'accept_edits':
      return 'code_autonomy'
    case 'plan_mode':
      return 'plan_mode'
    case 'full_autonomy':
      return 'full_autonomy'
    case 'auto':
      return 'auto'
    case 'dont_ask':
      return 'dont_ask'
  }
}

export function nextCodePermissionMode(current: CodePermissionMode): CodePermissionMode {
  if (current === 'auto' || current === 'dont_ask') return 'ask_permissions'
  const order: CodePermissionMode[] = ['accept_edits', 'plan_mode', 'ask_permissions', 'full_autonomy']
  const idx = order.indexOf(current)
  return order[(idx === -1 ? 0 : idx + 1) % order.length]
}

function parse(value: unknown): CodeModeSettings {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  const data = value as Record<string, unknown>
  const autonomy = data.autonomy
  if (typeof autonomy !== 'string' || !VALID_AUTONOMY.has(autonomy)) throw invalidResponseError()
  if (typeof data.system_notifications !== 'boolean' || typeof data.monitoring_enabled !== 'boolean') throw invalidResponseError()
  if (data.notify_permissions !== undefined && typeof data.notify_permissions !== 'boolean') throw invalidResponseError()
  if (data.notify_completion !== undefined && typeof data.notify_completion !== 'boolean') throw invalidResponseError()
  if (data.notification_sound !== undefined && typeof data.notification_sound !== 'boolean') throw invalidResponseError()
  return {
    autonomy: autonomy as CodeAutonomy,
    system_notifications: data.system_notifications,
    monitoring_enabled: data.monitoring_enabled,
    notify_permissions: data.notify_permissions !== false,
    notify_completion: data.notify_completion !== false,
    notification_sound: data.notification_sound !== false,
  }
}

export function getCodeModeSettings(client: ApiClient, signal?: AbortSignal): Promise<CodeModeSettings> {
  return client.request({ path: '/v1/code-mode/settings', signal, parse })
}

export function setCodeModeSettings(client: ApiClient, settings: CodeModeSettings, intent = client.createMutationIntent()): Promise<CodeModeSettings> {
  const body: CodeModeSettings = {
    autonomy: settings.autonomy,
    system_notifications: settings.system_notifications,
    monitoring_enabled: settings.monitoring_enabled,
    notify_permissions: settings.notify_permissions ?? true,
    notify_completion: settings.notify_completion ?? true,
    notification_sound: settings.notification_sound ?? true,
  }
  return client.request({ path: '/v1/code-mode/settings', method: 'PUT', body, intent, parse })
}

export type WorktreeInfo = {
  name: string
  path: string
  branch: string
  head_commit: string
  is_main: boolean
  copied_files: string[]
}

export type ConversationWorktreeResponse = {
  is_git_repo: boolean
  active: boolean
  worktree: WorktreeInfo | null
  worktrees: WorktreeInfo[]
}

export type ManageWorktreeInput = {
  action?: 'enter' | 'exit' | 'create' | 'remove' | 'status' | 'list'
  name?: string | null
  base_branch?: string | null
  cleanup?: 'keep' | 'remove'
  force?: boolean
  enabled?: boolean
}

function parseWorktreeInfo(value: unknown): WorktreeInfo | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null
  const data = value as Record<string, unknown>
  if (typeof data.name !== 'string' || typeof data.path !== 'string') return null
  return {
    name: data.name,
    path: data.path,
    branch: typeof data.branch === 'string' ? data.branch : '',
    head_commit: typeof data.head_commit === 'string' ? data.head_commit : '',
    is_main: data.is_main === true,
    copied_files: Array.isArray(data.copied_files)
      ? data.copied_files.filter((item): item is string => typeof item === 'string')
      : [],
  }
}

function parseWorktreeResponse(value: unknown): ConversationWorktreeResponse {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
  const data = value as Record<string, unknown>
  const worktrees = Array.isArray(data.worktrees)
    ? data.worktrees.map(parseWorktreeInfo).filter((item): item is WorktreeInfo => item !== null)
    : []
  return {
    is_git_repo: data.is_git_repo === true,
    active: data.active === true,
    worktree: parseWorktreeInfo(data.worktree),
    worktrees,
  }
}

export function listWorkspaceFiles(
  client: ApiClient,
  conversationId: string,
  query = '',
  limit = 20,
  signal?: AbortSignal,
): Promise<string[]> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/workspace-files`,
    query: {
      ...(query ? { query } : {}),
      limit,
    },
    signal,
    parse: (value) => {
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw invalidResponseError()
      const data = value as Record<string, unknown>
      const raw = Array.isArray(data.items) ? data.items : Array.isArray(data.files) ? data.files : []
      return raw.filter((item): item is string => typeof item === 'string')
    },
  })
}

export function getConversationWorktree(
  client: ApiClient,
  conversationId: string,
  signal?: AbortSignal,
): Promise<ConversationWorktreeResponse> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/worktree`,
    signal,
    parse: parseWorktreeResponse,
  })
}

export function manageConversationWorktree(
  client: ApiClient,
  conversationId: string,
  input: ManageWorktreeInput,
  intent = client.createMutationIntent(),
): Promise<ConversationWorktreeResponse> {
  return client.request({
    path: `/v1/conversations/${encodeURIComponent(conversationId)}/worktree`,
    method: 'POST',
    intent,
    body: input,
    parse: parseWorktreeResponse,
  })
}

