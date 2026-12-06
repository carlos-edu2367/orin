/**
 * Semantic grouping of tools/activities for distinct motion choreography in
 * Orin Chat & Code sessions:
 * - `read`: reading, searching, globbing, web/memory lookup (radar sweep)
 * - `edit`: editing, writing, patching, creating files (ink-stroke cursor glide)
 * - `exec`: shell commands, verification, previews, browser runs (terminal wave)
 * - `subagent`: delegating, subagent orchestration, planning, wakeups (orbital ripple)
 * - `generic`: neutral fallback
 */
export type ToolAnimationGroup = 'read' | 'edit' | 'exec' | 'subagent' | 'generic'

const READ_TOOL_NAMES = new Set([
  'read_file',
  'read',
  'view_file',
  'search_files',
  'glob_files',
  'glob',
  'grep',
  'list_files',
  'list_directory',
  'search_code',
  'project_map',
  'web_search',
  'web_fetch',
  'fetch',
  'recall',
  'search_skills',
  'tool_search',
  'inspect_mcp_server',
  'list_resources',
  'read_resource',
  'task_get',
  'task_list',
])

const EDIT_TOOL_NAMES = new Set([
  'edit_file',
  'edit',
  'write_file',
  'write',
  'notebook_edit',
  'apply_patch',
  'multi_edit',
  'create_file',
  'delete_file',
  'remember',
])

const EXEC_TOOL_NAMES = new Set([
  'run_command',
  'bash',
  'powershell',
  'shell',
  'terminal',
  'verify_project',
  'verify_frontend',
  'preview_start',
  'preview_stop',
  'preview_open',
  'browser',
  'processo',
])

const SUBAGENT_TOOL_NAMES = new Set([
  'run_subagent',
  'check_subagent',
  'agent',
  'delegate',
  'send_message',
  'team',
  'schedule_wakeup',
  'enter_plan_mode',
  'exit_plan_mode',
  'todo_write',
  'task_create',
  'task_update',
  'skill',
])

export function classifyToolAnimationGroup(
  toolName?: string | null,
  toolKind?: string | null,
  eventType?: string | null,
): ToolAnimationGroup {
  const name = String(toolName ?? '').trim().toLowerCase()
  const kind = String(toolKind ?? '').trim().toLowerCase()
  const type = String(eventType ?? '').trim().toLowerCase()

  if (
    SUBAGENT_TOOL_NAMES.has(name) ||
    kind === 'agent' ||
    kind === 'planning' ||
    type.startsWith('delegation.') ||
    type.startsWith('agent.') ||
    type.startsWith('subagent.') ||
    /^(?:run_)?(?:subagent|agent|delegate|team|plan|schedule|todo|task)_/.test(name)
  ) {
    return 'subagent'
  }

  if (
    EDIT_TOOL_NAMES.has(name) ||
    type === 'filesystem.write' ||
    type === 'code_mode.file_edited' ||
    /^(?:edit|write|create|patch|update|save|delete|remove|format)_/.test(name)
  ) {
    return 'edit'
  }

  if (
    EXEC_TOOL_NAMES.has(name) ||
    kind === 'terminal' ||
    kind === 'browser' ||
    type.startsWith('terminal.') ||
    type.startsWith('browser.') ||
    type === 'process.exited' ||
    type === 'code_mode.command_batch' ||
    type === 'code_mode.validation_started' ||
    /^(?:run|exec|bash|shell|verify|test|build|preview|browser|terminal)_/.test(name)
  ) {
    return 'exec'
  }

  if (
    READ_TOOL_NAMES.has(name) ||
    kind === 'web' ||
    kind === 'memory' ||
    kind === 'filesystem' ||
    type === 'filesystem.read' ||
    /^(?:read|view|search|glob|list|grep|find|inspect|recall|fetch|lookup|get)_/.test(name)
  ) {
    return 'read'
  }

  return 'generic'
}
