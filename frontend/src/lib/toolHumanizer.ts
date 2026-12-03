/** Human-readable pt-BR labels and approval phrases for native and MCP tools (R-60). */

const NATIVE_TOOL_LABELS: Record<string, string> = {
  read_file: 'Ler arquivo',
  view_file: 'Ver arquivo',
  write_file: 'Criar/gravar arquivo',
  edit_file: 'Editar arquivo',
  notebook_edit: 'Editar notebook',
  list_files: 'Listar arquivos',
  list_directory: 'Listar pasta',
  glob_files: 'Buscar arquivos',
  search_files: 'Pesquisar texto nos arquivos',
  search_code: 'Pesquisar código',
  project_map: 'Mapear projeto',
  run_command: 'Executar comando no terminal',
  bash: 'Executar comando no terminal',
  powershell: 'Executar comando no PowerShell',
  read_process_output: 'Ler saída do processo',
  stop_process: 'Encerrar processo',
  verify_project: 'Validar projeto',
  preview_start: 'Iniciar servidor de preview',
  preview_open: 'Abrir preview',
  preview_stop: 'Parar servidor de preview',
  preview_logs: 'Ver logs do preview',
  fetch_url: 'Consultar página web',
  web_fetch: 'Consultar página web',
  web_search: 'Pesquisar na web',
  remember: 'Salvar na memória',
  recall: 'Consultar memória',
  forget_memory: 'Esquecer memória',
  recall_earlier_results: 'Recuperar resultados anteriores',
  use_skill: 'Ativar habilidade',
  search_skills: 'Pesquisar habilidades',
  propose_skill: 'Propor habilidade',
  run_subagent: 'Acionar subagente',
  check_subagent: 'Verificar subagente',
  ask_user: 'Perguntar ao usuário',
  call_mcp_tool: 'Executar ferramenta MCP',
  search_mcp_tools: 'Pesquisar ferramentas MCP',
  inspect_mcp_server: 'Inspecionar servidor MCP',
  enter_plan_mode: 'Entrar no Modo Plano',
  exit_plan_mode: 'Sair do Modo Plano',
  todo_write: 'Atualizar lista de tarefas',
  cron_create: 'Criar agendamento',
  cron_delete: 'Remover agendamento',
  cron_list: 'Listar agendamentos',
  send_file: 'Enviar arquivo',
  git_commit: 'Criar commit Git',
}

function titleCaseSegment(segment: string): string {
  const cleaned = segment.replace(/[_-]+/g, ' ').trim()
  if (!cleaned) return ''
  return cleaned
    .split(/\s+/)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ')
}

function camelToSnake(value: string): string {
  return value
    .replace(/([a-z0-9])([A-Z])/g, '$1_$2')
    .replace(/[\s-]+/g, '_')
    .toLowerCase()
}

export function humanizeToolName(rawName: string): string {
  const trimmed = String(rawName || '').trim()
  if (!trimmed) return 'Ferramenta'

  if (trimmed.toLowerCase().startsWith('mcp__')) {
    const rest = trimmed.slice(5)
    const splitIdx = rest.indexOf('__')
    if (splitIdx > 0) {
      const server = titleCaseSegment(rest.slice(0, splitIdx))
      const tool = titleCaseSegment(rest.slice(splitIdx + 2))
      if (server && tool) return `${server} · ${tool}`
      if (server) return server
    }
    return `MCP · ${titleCaseSegment(rest) || trimmed}`
  }

  const normalized = camelToSnake(trimmed)
  if (NATIVE_TOOL_LABELS[normalized]) {
    return NATIVE_TOOL_LABELS[normalized]
  }
  if (NATIVE_TOOL_LABELS[trimmed.toLowerCase()]) {
    return NATIVE_TOOL_LABELS[trimmed.toLowerCase()]
  }
  return titleCaseSegment(normalized) || trimmed
}

export function approvalActionPhrase(
  toolName: string,
  args?: { path?: string; command?: string; url?: string; server?: string } | Record<string, unknown>,
): string {
  const normalized = camelToSnake(String(toolName || '').trim())
  const path = typeof args?.path === 'string' && args.path.trim() ? args.path.trim() : undefined
  const command = typeof args?.command === 'string' && args.command.trim() ? args.command.trim() : undefined
  const url = typeof args?.url === 'string' && args.url.trim() ? args.url.trim() : undefined

  if (normalized === 'edit_file' || normalized === 'notebook_edit') {
    return path ? `Editar o arquivo ${path}` : 'Editar arquivo no projeto'
  }
  if (normalized === 'write_file') {
    return path ? `Gravar o arquivo ${path}` : 'Gravar arquivo no projeto'
  }
  if (normalized === 'run_command' || normalized === 'bash' || normalized === 'powershell') {
    return command ? `Executar comando no terminal: ${command.slice(0, 80)}` : 'Executar comando no terminal'
  }
  if (normalized === 'preview_start') {
    return 'Iniciar o servidor de preview local'
  }
  if (normalized === 'fetch_url' || normalized === 'web_fetch') {
    return url ? `Acessar a URL ${url}` : 'Consultar conteúdo na web'
  }
  if (normalized === 'forget_memory') {
    return 'Remover ou pausar memória salva'
  }
  if (toolName.toLowerCase().startsWith('mcp__')) {
    return `Executar ${humanizeToolName(toolName)}`
  }
  if (path) {
    return `${humanizeToolName(toolName)} (${path})`
  }
  return `Executar ${humanizeToolName(toolName)}`
}
