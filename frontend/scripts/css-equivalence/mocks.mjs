import { URL } from 'node:url'

export const FIXED_ISO_NOW = '2026-10-20T12:00:00.000Z'
export const FIXED_EPOCH_MS = Date.parse(FIXED_ISO_NOW)

export const CHAT_CONV_ID = 'conv-equiv-chat'
export const APPROVALS_CONV_ID = 'conv-equiv-approvals'
export const CODE_CONV_ID = 'conv-equiv-code'
export const PULSE_CONV_ID = 'conv-equiv-pulse'
export const PULSE_ID = 'pulse-equiv-primary'
export const PROJECT_ID = 'proj-equiv-1'

const USAGE_ZERO = { input_tokens: 0, output_tokens: 0, total_tokens: 0, usage_reported: true }

export const MODELS_CATALOG = {
  items: [
    {
      provider: 'openrouter',
      model_id: 'openrouter/modelo-visual',
      display_name: 'Modelo visual',
      context_window: 128000,
      capabilities: ['tools', 'reasoning'],
      input_modalities: ['text'],
      output_modalities: ['text'],
      pricing: null,
      is_favorite: true,
      refreshed_at: FIXED_ISO_NOW,
    },
    {
      provider: 'openrouter',
      model_id: 'anthropic/claude-sonnet-5.5',
      display_name: 'Claude Sonnet 5.5',
      context_window: 200000,
      capabilities: ['tools', 'reasoning'],
      input_modalities: ['text', 'image'],
      output_modalities: ['text'],
      pricing: null,
      is_favorite: false,
      refreshed_at: FIXED_ISO_NOW,
    },
  ],
}

export const SIDEBAR_CONVERSATIONS = [
  {
    conversation_id: CHAT_CONV_ID,
    title: 'Arquitetura Auth JWT',
    state: 'completed',
    mode: 'chat',
    provider: 'openrouter',
    model_id: 'anthropic/claude-sonnet-5.5',
    project_id: null,
    updated_at: '2026-10-20T11:55:00.000Z',
    created_at: '2026-10-20T11:30:00.000Z',
  },
  {
    conversation_id: CODE_CONV_ID,
    title: 'Refatorar módulo de pagamentos',
    state: 'running',
    mode: 'code',
    provider: 'openrouter',
    model_id: 'anthropic/claude-sonnet-5.5',
    project_id: PROJECT_ID,
    updated_at: '2026-10-20T11:58:00.000Z',
    created_at: '2026-10-20T11:40:00.000Z',
  },
]

export const PROJECTS_LIST = [
  {
    project_id: PROJECT_ID,
    name: 'Pagamentos Core',
    description: 'Serviço de cobrança, webhooks e conciliação bancária.',
    workspace_id: 'ws-equiv-pagamentos',
    workspace: {
      kind: 'local',
      path: 'C:/Projetos/pagamentos',
      folder_name: 'pagamentos',
      scope: 'project',
      project_name: 'Pagamentos Core',
    },
    created_at: '2026-10-01T10:00:00.000Z',
    updated_at: '2026-10-20T11:50:00.000Z',
    archived_at: null,
    chats: [
      {
        conversation_id: CODE_CONV_ID,
        title: 'Refatorar o módulo de pagamentos',
        state: 'running',
        updated_at: '2026-10-20T11:50:00.000Z',
        mode: 'code',
      },
    ],
  },
  {
    project_id: 'proj-equiv-2',
    name: 'Portal do Aluno',
    description: 'Frontend React e fluxo de acesso simplificado.',
    workspace_id: 'ws-equiv-portal',
    workspace: {
      kind: 'local',
      path: 'C:/Projetos/portal-aluno',
      folder_name: 'portal-aluno',
      scope: 'project',
      project_name: 'Portal do Aluno',
    },
    created_at: '2026-10-05T09:00:00.000Z',
    updated_at: '2026-10-19T18:00:00.000Z',
    archived_at: null,
    chats: [],
  },
]

export const QUOTA_REPORT = {
  subscriptions: [
    {
      provider: 'anthropic-cli',
      windows: [
        { kind: 'seven_day', used_percent: 38, resets_at: '2026-10-27T17:59:59Z', status: 'allowed', scope_model: null, scope_models: [] },
        { kind: 'weekly_scoped', used_percent: 3, resets_at: '2026-10-27T17:59:59Z', status: 'allowed', scope_model: 'Fable', scope_models: [] },
      ],
      confidence: 'measured',
      observed_at: '2026-10-20T11:58:00.000Z',
      age_seconds: 120,
      source: 'claude_usage_command',
      orin_usage: { five_hour: { tokens: 42500, calls: 7 }, seven_day: { tokens: 310000, calls: 48 } },
    },
    {
      provider: 'openai-codex',
      windows: [
        { kind: 'five_hour', used_percent: 12, resets_at: '2026-10-20T17:00:00Z', status: 'allowed', scope_model: null, scope_models: [] },
        { kind: 'seven_day', used_percent: 4, resets_at: '2026-10-26T16:59:08Z', status: 'allowed', scope_model: null, scope_models: [] },
      ],
      confidence: 'measured',
      observed_at: '2026-10-20T11:59:00.000Z',
      age_seconds: 60,
      source: 'codex_app_server',
      orin_usage: { five_hour: { tokens: 8000, calls: 2 }, seven_day: { tokens: 18000, calls: 3 } },
    },
  ],
}

export const CHAT_ACTIVITY_CONVERSATION = {
  conversation_id: CHAT_CONV_ID,
  title: 'Arquitetura Auth JWT',
  state: 'waiting_user',
  provider: 'anthropic-cli',
  model_id: 'claude-sonnet-5-5',
  mode: 'chat',
  permission_mode: 'ask_permissions',
  project_id: null,
  workspace: { mode: 'local_folder', path: 'C:/Projetos/orin-auth', folder_name: 'orin-auth', status: 'available' },
  messages: [
    {
      message_id: 'm-chat-u1',
      turn_id: 't-chat-1',
      role: 'user',
      content: 'Explique o fluxo de cobrança e prepare a migração do módulo JWT.',
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
    {
      message_id: 'm-chat-a1',
      turn_id: 't-chat-1',
      role: 'assistant',
      content: [
        'O fluxo principal passa por `billing/charge.py` antes de chamar o gateway.',
        '',
        '```ts',
        'export function calculateFee(amountCents: number): number {',
        '  return Math.round(amountCents * 0.025)',
        '}',
        '```',
        '',
        '- Validação de assinatura',
        '- Idempotência por chave',
        '- Registro de auditoria',
      ].join('\n'),
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
    {
      message_id: 'm-chat-u2',
      turn_id: 't-chat-2',
      role: 'user',
      content: 'Pode propor a sessão Code, conectar o MCP do GitHub e o plugin de auditoria?',
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
    {
      message_id: 'm-chat-a2',
      turn_id: 't-chat-2',
      role: 'assistant',
      content: 'Preparei as propostas e verificações abaixo aguardando sua aprovação.',
      status: 'streaming',
      retryable: false,
      attachments: [],
      command: null,
    },
  ],
  turns: [
    {
      turn_id: 't-chat-1',
      state: 'completed',
      created_at: '2026-10-20T11:50:00.000Z',
      started_at: '2026-10-20T11:50:01.000Z',
      finished_at: '2026-10-20T11:50:09.000Z',
      scheduled_by_schedule_id: null,
      code_mode: null,
    },
    {
      turn_id: 't-chat-2',
      state: 'waiting_user',
      created_at: '2026-10-20T11:55:00.000Z',
      started_at: '2026-10-20T11:55:01.000Z',
      finished_at: null,
      scheduled_by_schedule_id: null,
      code_mode: null,
    },
  ],
  activities: [
    {
      event_id: 'a-thought-1',
      cursor: '1',
      turn_id: 't-chat-1',
      agent_id: 'agent:main',
      event_type: 'agent.thought_delta',
      summary: 'Pensando',
      occurred_at: '2026-10-20T11:50:02.000Z',
      payload: { delta: 'Preciso ler billing/charge.py antes de explicar o fluxo.' },
    },
    {
      event_id: 'a-tool-1',
      cursor: '2',
      turn_id: 't-chat-1',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Leu billing/charge.py',
      occurred_at: '2026-10-20T11:50:04.000Z',
      payload: { tool_name: 'read_file', path: 'billing/charge.py', invocation_id: 'inv-1', status: 'succeeded' },
    },
    {
      event_id: 'a-hook-1',
      cursor: '3',
      turn_id: 't-chat-1',
      agent_id: 'agent:main',
      event_type: 'plugin.hook_executed',
      summary: 'Hook PostToolUse (project): blocked',
      occurred_at: '2026-10-20T11:50:05.000Z',
      payload: {
        hook_event: 'PostToolUse',
        source: 'project',
        type: 'command',
        status: 'blocked',
        exit_code: 2,
        blocked: true,
        reason: 'O lint encontrou 2 erros',
        duration_ms: 812,
      },
    },
    {
      event_id: 'a-prop-code',
      cursor: '4',
      turn_id: 't-chat-2',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Sugestão para iniciar no Orin Code: Implementar Refresh Token JWT',
      occurred_at: '2026-10-20T11:55:02.000Z',
      payload: {
        tool_name: 'propose_code_session',
        tool_kind: 'code_handoff',
        status: 'succeeded',
        wait_for_user: true,
        code_session_proposal: {
          proposal_id: 'codeprop_equiv_01',
          title: 'Implementar Refresh Token JWT',
          prompt: 'Implemente rotação de refresh token em src/auth/jwt.py com testes.',
          workspace_path: 'C:/Projetos/orin-auth',
          provider: 'anthropic',
          model_id: 'claude-sonnet-5-5',
          permission_mode: 'accept_edits',
          project_id: null,
        },
      },
    },
    {
      event_id: 'a-mcp-prop',
      cursor: '5',
      turn_id: 't-chat-2',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Aguardando aprovação da conexão GitHub MCP',
      occurred_at: '2026-10-20T11:55:03.000Z',
      payload: {
        tool_name: 'configure_mcp',
        tool_kind: 'mcp',
        status: 'succeeded',
        mcp_approval: true,
        wait_for_user: true,
        server: {
          server_id: 'mcp_github_1',
          display_name: 'GitHub MCP',
          transport: 'stdio',
          secret_names: ['GITHUB_TOKEN'],
          catalog_id: 'github',
        },
      },
    },
    {
      event_id: 'a-plugin-prop',
      cursor: '6',
      turn_id: 't-chat-2',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Aguardando aprovação do plugin Security Audit Pack',
      occurred_at: '2026-10-20T11:55:04.000Z',
      payload: {
        tool_name: 'install_plugin',
        tool_kind: 'plugin',
        status: 'succeeded',
        plugin_approval: true,
        wait_for_user: true,
        plugin: {
          plugin_id: 'plugin_sec_1',
          version: '1.2.0',
          display_name: 'Security Audit Pack',
          description: 'Auditoria de JWT e OAuth2',
          author: 'Orin Security',
          warnings: [],
          skills: [{ skill_id: 'jwt-audit', name: 'JWT Audit' }],
          mcp_servers: [],
          agents: [],
        },
      },
    },
    {
      event_id: 'a-skill-prop',
      cursor: '7',
      turn_id: 't-chat-2',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Proposta de skill: Rotação Segura de Chaves',
      occurred_at: '2026-10-20T11:55:05.000Z',
      payload: {
        tool_name: 'propose_skill',
        status: 'succeeded',
        wait_for_user: true,
        skill_proposal: {
          proposal_id: 'skillprop_equiv_01',
          name: 'Rotação Segura de Chaves',
          slug: 'rotacao-chaves-jwt',
          description: 'Checklist passo a passo para rotação sem downtime.',
          body: '## Passos\n1. Emitir novo par de chaves\n2. Validar tokens antigos durante janela de transição',
        },
      },
    },
  ],
  activity_cursor: '7',
}

export const CHAT_APPROVALS_EXTRA_CONVERSATION = {
  conversation_id: APPROVALS_CONV_ID,
  title: 'Plano e Pergunta do Agente',
  state: 'waiting_user',
  provider: 'openrouter',
  model_id: 'anthropic/claude-sonnet-5.5',
  mode: 'chat',
  permission_mode: 'ask_permissions',
  project_id: null,
  workspace: { mode: 'local_folder', path: 'C:/Projetos/pagamentos', folder_name: 'pagamentos', status: 'available' },
  messages: [
    {
      message_id: 'm-appr-u1',
      turn_id: 't-appr-1',
      role: 'user',
      content: 'Planeje a migração do banco e confirme os critérios comigo.',
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
    {
      message_id: 'm-appr-a1',
      turn_id: 't-appr-1',
      role: 'assistant',
      content: 'Antes de executar, preciso da sua resposta e aprovação do plano.',
      status: 'streaming',
      retryable: false,
      attachments: [],
      command: null,
    },
  ],
  turns: [
    {
      turn_id: 't-appr-1',
      state: 'waiting_user',
      created_at: '2026-10-20T11:56:00.000Z',
      started_at: '2026-10-20T11:56:01.000Z',
      finished_at: null,
      scheduled_by_schedule_id: null,
      code_mode: null,
    },
  ],
  activities: [
    {
      event_id: 'ev-plan-1',
      cursor: '1',
      turn_id: 't-appr-1',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Plano pronto para aprovação',
      occurred_at: '2026-10-20T11:56:02.000Z',
      payload: {
        tool_name: 'exit_plan_mode',
        tool_kind: 'planning',
        status: 'succeeded',
        plan_ready: true,
        plan_approval: true,
        wait_for_user: true,
        plan_summary: 'Migrar tabela de cobranças com fallback reversível.',
        plan_markdown: '### Plano\n1. Criar migração batch SQLite\n2. Atualizar serviços\n3. Rodar testes de integração',
        steps: ['Criar migração batch SQLite', 'Atualizar serviços', 'Rodar testes de integração'],
      },
    },
    {
      event_id: 'ev-question-1',
      cursor: '2',
      turn_id: 't-appr-1',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Pergunta ao usuário',
      occurred_at: '2026-10-20T11:56:03.000Z',
      payload: {
        tool_name: 'ask_user_question',
        tool_kind: 'user_input',
        status: 'waiting_user',
        wait_for_user: true,
        questions: [
          {
            id: 'q-rollout',
            header: 'Estratégia de rollout',
            question: 'Qual janela de ativação você prefere para o novo fluxo?',
            multiSelect: false,
            options: [
              { label: 'Gradual (10%)', description: 'Ativa primeiro para 10% do tráfego com monitoramento.' },
              { label: 'Total imediato', description: 'Ativa para todos os clientes após os testes.' },
            ],
          },
        ],
      },
    },
    {
      event_id: 'ev-mcp-reauth-1',
      cursor: '3',
      turn_id: 't-appr-1',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Reautenticação necessária no MCP Linear',
      occurred_at: '2026-10-20T11:56:04.000Z',
      payload: {
        tool_name: 'mcp_linear_list',
        status: 'failed',
        mcp_reauth: {
          server_id: 'mcp_linear_1',
          display_name: 'Linear MCP',
          reason: 'Token OAuth expirado',
        },
      },
    },
  ],
  activity_cursor: '3',
}

export const CODE_WORKBENCH_CONVERSATION = {
  conversation_id: CODE_CONV_ID,
  title: 'Refatorar módulo de pagamentos',
  state: 'running',
  provider: 'openrouter',
  model_id: 'anthropic/claude-sonnet-5.5',
  mode: 'code',
  permission_mode: 'ask_permissions',
  project_id: PROJECT_ID,
  project_name: 'Pagamentos Core',
  workspace: {
    mode: 'local_folder',
    path: 'C:/Projetos/pagamentos',
    folder_name: 'pagamentos',
    status: 'available',
    scope: 'project',
    project_name: 'Pagamentos Core',
  },
  messages: [
    {
      message_id: 'm-code-u1',
      turn_id: 't-code-1',
      role: 'user',
      content: 'Ajuste a taxa de cobrança para 2,5% em billing/charge.py e rode os testes.',
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
    {
      message_id: 'm-code-a1',
      turn_id: 't-code-1',
      role: 'assistant',
      content: 'Inspecionei `billing/charge.py` e preparei o ajuste da taxa. Aguardando permissão para aplicar o edit.',
      status: 'streaming',
      retryable: false,
      attachments: [],
      command: null,
    },
  ],
  turns: [
    {
      turn_id: 't-code-1',
      state: 'running',
      created_at: '2026-10-20T11:58:00.000Z',
      started_at: '2026-10-20T11:58:01.000Z',
      finished_at: null,
      scheduled_by_schedule_id: null,
      code_mode: 'code',
    },
  ],
  activities: [
    {
      event_id: 'ev-code-1',
      cursor: '1',
      turn_id: 't-code-1',
      agent_id: 'agent:main',
      event_type: 'code_mode.started',
      summary: 'Modo Code iniciado',
      occurred_at: '2026-10-20T11:58:01.000Z',
      payload: { stage: 'implementing' },
    },
    {
      event_id: 'ev-code-edit',
      cursor: '2',
      turn_id: 't-code-1',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Editou billing/charge.py',
      occurred_at: '2026-10-20T11:58:02.000Z',
      payload: {
        tool_name: 'edit_file',
        tool_kind: 'filesystem',
        status: 'succeeded',
        path: 'billing/charge.py',
        added_lines: 2,
        removed_lines: 1,
        structured_patch: [
          {
            oldStart: 10,
            oldLines: 3,
            newStart: 10,
            newLines: 4,
            lines: [' def calc_fee(amount):', '-    return round(amount * 0.02)', '+    rate = 0.025', '+    return round(amount * rate)'],
          },
        ],
      },
    },
    {
      event_id: 'ev-code-shell',
      cursor: '3',
      turn_id: 't-code-1',
      agent_id: 'agent:main',
      event_type: 'tool.finished',
      summary: 'Executou pytest -q tests/billing',
      occurred_at: '2026-10-20T11:58:03.000Z',
      payload: {
        tool_name: 'run_shell',
        tool_kind: 'shell',
        status: 'succeeded',
        command: 'pytest -q tests/billing',
        output: '14 passed in 0.84s',
      },
    },
    {
      event_id: 'ev-code-perm',
      cursor: '4',
      turn_id: 't-code-1',
      agent_id: 'agent:main',
      event_type: 'code_mode.decision_required',
      summary: 'Permissão necessária',
      occurred_at: '2026-10-20T11:58:04.000Z',
      payload: {
        stage: 'waiting_decision',
        state: 'waiting_user',
        tool_name: 'edit_file',
        permission_request_id: 'perm-equiv-01',
        suggested_rule: 'Edit(billing/*.py)',
        rule_suggestion: 'Edit(billing/*.py)',
        permission_mode: 'ask_permissions',
        path: 'billing/charge.py',
        permission_request: {
          request_id: 'perm-equiv-01',
          status: 'pending',
          tool_name: 'edit_file',
          permission_mode: 'ask_permissions',
          turn_id: 't-code-1',
          path: 'billing/charge.py',
          suggested_rule: 'Edit(billing/*.py)',
          rule_suggestion: 'Edit(billing/*.py)',
          structured_patch: [{ oldStart: 1, oldLines: 1, newStart: 1, newLines: 1, lines: ['-TAXA = 0.02', '+TAXA = 0.025'] }],
          added_lines: 1,
          removed_lines: 1,
        },
      },
    },
  ],
  activity_cursor: '4',
}

export const SAMPLE_PULSE = {
  pulse_id: PULSE_ID,
  user_id: 'local-user',
  slug: 'primary',
  is_primary: true,
  display_name: 'Orin',
  user_nickname: 'Carlos',
  response_language: 'pt-BR',
  template_id: null,
  role_summary: 'Companheiro principal de engenharia',
  status: 'active',
  autonomy_level: 2,
  mascot_family: 'orb',
  mascot_preset: 'aura',
  mascot_config: {},
  traits: { warmth: 0.72, humor: 0.58, sarcasm: 0.25, formality: 0.3, verbosity: 0.4, candor: 0.75, energy: 0.6 },
  bond_stage: 'close_friend',
  affinity_score: 68.5,
  current_mood: 'focado',
  style_notes: ['Gosta de respostas diretas'],
  interaction_count: 14,
  scoped_project_ids: [],
  reflection_provider: null,
  reflection_model_id: null,
  daily_token_budget: 250000,
  tokens_used_today: 8500,
  check_interval_minutes: 30,
  deep_reflect_hours: 6,
  quiet_hours: null,
  primary_conversation_id: PULSE_CONV_ID,
  pending_initiatives_count: 1,
  active_objectives_count: 1,
  suggested_objectives_count: 0,
  created_at: '2026-10-10T12:00:00.000Z',
  updated_at: FIXED_ISO_NOW,
}

export const PULSE_CONVERSATION = {
  conversation_id: PULSE_CONV_ID,
  title: 'Orin Pulse',
  state: 'completed',
  provider: 'openrouter',
  model_id: 'anthropic/claude-sonnet-5.5',
  mode: 'pulse',
  pulse_id: PULSE_ID,
  permission_mode: 'ask_permissions',
  project_id: null,
  workspace: null,
  messages: [
    {
      message_id: 'm-pulse-1',
      turn_id: 't-pulse-1',
      role: 'assistant',
      content: 'Bom dia! Revisei os alertas da manhã e deixei um resumo curto pronto para você.',
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
    {
      message_id: 'm-pulse-2',
      turn_id: 't-pulse-2',
      role: 'user',
      content: 'Mostra o que ficou pendente nas entregas de hoje.',
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
    {
      message_id: 'm-pulse-3',
      turn_id: 't-pulse-2',
      role: 'assistant',
      content: 'Temos 2 entregas em revisão e nenhuma falha crítica nos testes.',
      status: 'completed',
      retryable: false,
      attachments: [],
      command: null,
    },
  ],
  turns: [
    {
      turn_id: 't-pulse-1',
      state: 'completed',
      created_at: '2026-10-20T09:00:00.000Z',
      started_at: '2026-10-20T09:00:01.000Z',
      finished_at: '2026-10-20T09:00:05.000Z',
      scheduled_by_schedule_id: null,
      code_mode: null,
    },
    {
      turn_id: 't-pulse-2',
      state: 'completed',
      created_at: '2026-10-20T11:50:00.000Z',
      started_at: '2026-10-20T11:50:01.000Z',
      finished_at: '2026-10-20T11:50:05.000Z',
      scheduled_by_schedule_id: null,
      code_mode: null,
    },
  ],
  activities: [],
  activity_cursor: '1',
}

export const SETTINGS_EFFECTIVE = {
  project_root: 'C:/Projetos/pagamentos',
  trusted: true,
  values: {},
  provenance: {},
  layers: [],
  files: {},
  errors: [],
  untrusted_ignored: [],
  writable: {
    user: 'C:/Users/p/.orin/settings.json',
    project: 'C:/Projetos/pagamentos/.orin/settings.json',
    local: 'C:/Projetos/pagamentos/.orin/settings.local.json',
  },
  permissions: {
    allow: [
      { rule: 'Bash(npm test:*)', layer: 'project', file: 'C:/Projetos/pagamentos/.orin/settings.json', duplicate: false },
      { rule: 'Read(./src/**)', layer: 'user', file: 'C:/Users/p/.orin/settings.json', duplicate: false },
    ],
    ask: [{ rule: 'Bash(git push:*)', layer: 'local', file: 'C:/Projetos/pagamentos/.orin/settings.local.json', duplicate: false }],
    deny: [{ rule: 'Read(./.env)', layer: 'managed', file: 'C:/ProgramData/Orin/managed-settings.json', duplicate: false }],
    additionalDirectories: [],
  },
}

export const SETTINGS_HOOKS = {
  disabled: false,
  errors: [],
  effective: [
    { event: 'PostToolUse', matcher: 'Edit|Write', type: 'command', source: 'project', label: 'npm run lint', timeout: 60 },
    { event: 'Stop', matcher: '', type: 'command', source: 'user', label: 'notify-send "Orin terminou"', timeout: 10 },
  ],
  editable: {
    user: { file: 'C:/Users/p/.orin/settings.json', hooks: {} },
    project: { file: 'C:/Projetos/pagamentos/.orin/settings.json', hooks: {} },
  },
}

export const SETTINGS_AGENTS = {
  errors: [],
  shadowed: [],
  agents: [
    {
      name: 'revisor-de-testes',
      description: 'Revisa testes novos e aponta casos que faltam.',
      origin: 'project',
      path: 'C:/Projetos/pagamentos/.orin/agents/revisor-de-testes.md',
      editable: true,
      prompt: 'Revise os testes.',
      tools: ['Read', 'Grep', 'Glob'],
      disallowed_tools: [],
      model: 'anthropic/claude-haiku-5.5',
      permission_mode: 'plan',
      max_turns: 20,
      effort: 'medium',
    },
    {
      name: 'explorador',
      description: 'Procura código no repositório.',
      origin: 'plugin',
      path: null,
      editable: false,
      prompt: '',
      tools: null,
      disallowed_tools: [],
    },
  ],
}

export const SETTINGS_STYLES = {
  active: 'explanatory',
  active_layer: 'local',
  styles: [
    { key: 'default', name: 'Padrão', description: 'Respostas diretas para trabalho de engenharia.', source: 'builtin' },
    { key: 'explanatory', name: 'Explicativo', description: 'Explica as escolhas enquanto trabalha.', source: 'builtin' },
    { key: 'learning', name: 'Aprendizado', description: 'Pede que você escreva partes do código.', source: 'builtin' },
  ],
}

export const SETTINGS_KEYBINDINGS = {
  orin: {
    path: 'C:/Users/p/.orin/keybindings.json',
    text: '{\n  "bindings": [\n    { "context": "Chat", "bindings": { "ctrl+enter": "chat:submit" } }\n  ]\n}\n',
    error: null,
  },
  claude: { path: 'C:/Users/p/.claude/keybindings.json', text: null, error: null },
}

export const SKILLS_LIST = [
  {
    skill_id: 'code-review',
    name: 'Code Review',
    slug: 'code-review',
    description: 'Revisa mudanças buscando regressões, segurança e testes.',
    origin: 'user',
    enabled: true,
    tags: ['quality', 'review'],
    updated_at: FIXED_ISO_NOW,
  },
  {
    skill_id: 'orin-release',
    name: 'Orin Release',
    slug: 'orin-release',
    description: 'Valida CI e publica versão por tag anotada.',
    origin: 'project',
    enabled: true,
    tags: ['release'],
    updated_at: FIXED_ISO_NOW,
  },
]

export const PLUGINS_LIST = [
  {
    plugin_id: 'plugin-sec-audit',
    display_name: 'Security Audit Pack',
    version: '1.2.0',
    description: 'Ferramentas e skills de auditoria estática.',
    author: 'Orin Security',
    enabled: true,
    installed_at: FIXED_ISO_NOW,
    skills: [{ skill_id: 'jwt-audit', name: 'JWT Audit' }],
    mcp_servers: [],
    agents: [],
  },
]

export const PROVIDERS_LIST = {
  items: [
    { provider: 'openrouter', configured: true, enabled: true, status: 'ready', default_model: 'openrouter/modelo-visual' },
    { provider: 'anthropic', configured: true, enabled: true, status: 'ready', default_model: 'claude-sonnet-5-5' },
    { provider: 'openai', configured: false, enabled: false, status: 'not_configured', default_model: null },
  ],
}

export const INSTANCE_INFO = {
  version: '1.5.6',
  mode: 'local',
  capabilities: {
    shell: true,
    mcp_stdio: true,
    plugin_hooks: true,
    omniroute: false,
    host_folders: true,
    profile_files: true,
    open_in_desktop_app: false,
    ui_updater: false,
    user_admin: true,
  },
  credential: 'session',
}

async function fulfillJson(route, body, status = 200) {
  await route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
}

/**
 * Installs identical, deterministic API and HTML CSRF mocks on a Playwright Page.
 * Used identically against both the base tree and the current tree.
 *
 * @param {import('@playwright/test').Page} page
 */
export async function installEquivalenceMocks(page) {
  await page.route('**/*', async (route) => {
    const req = route.request()
    const rawUrl = req.url()

    // Inject CSRF meta tag on HTML document navigations
    if (req.resourceType() === 'document' && /^http:\/\/127\.0\.0\.1:\d+\//.test(rawUrl)) {
      const response = await route.fetch()
      const html = (await response.text()).replace(
        '<head>',
        '<head><meta name="csrf-token" content="csrf-equiv-deterministic">',
      )
      await route.fulfill({ response, body: html })
      return
    }

    let parsed
    try {
      parsed = new URL(rawUrl)
    } catch {
      await route.fallback()
      return
    }

    const { pathname } = parsed
    if (!pathname.startsWith('/v1/')) {
      // Allow local Vite assets; abort any accidental external network calls for determinism
      if (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost') {
        await route.fallback()
      } else {
        await route.abort()
      }
      return
    }

    const method = req.method()

    // SSE streams: return a single deterministic heartbeat and close
    if (pathname.endsWith('/events') || pathname === '/v1/events/global') {
      await route.fulfill({
        status: 200,
        contentType: 'text/event-stream',
        body: 'event: heartbeat\ndata: {"cursor":"1"}\n\n',
      })
      return
    }

    // No custom theme. A default `{}` is an invalid payload: the app would retry for ~6s and then re-apply the saved
    // preferences over the attributes of the combination being captured.
    if (method === 'GET' && pathname === '/v1/themes/active') {
      await fulfillJson(route, {
        revision: 0,
        use_theme_layout: true,
        refs: { general: null, chat: null, code: null, pulse: null },
        themes: {},
        missing: [],
      })
      return
    }
    if (method === 'GET' && pathname === '/v1/themes') {
      await fulfillJson(route, { themes: [], presets: [], limits: { themes: 100 } })
      return
    }

    // Instance & auth
    if (method === 'GET' && pathname === '/v1/instance') {
      await fulfillJson(route, INSTANCE_INFO)
      return
    }
    if (method === 'GET' && pathname === '/v1/auth/me') {
      await fulfillJson(route, {
        user: {
          user_id: 'local-user',
          username: 'carlos',
          display_name: 'Carlos',
          role: 'admin',
          active: true,
          must_change_password: false,
          created_at: FIXED_ISO_NOW,
          updated_at: FIXED_ISO_NOW,
          password_changed_at: FIXED_ISO_NOW,
        },
        csrf_token: 'csrf-equiv-deterministic',
        capabilities: INSTANCE_INFO.capabilities,
      })
      return
    }
    if (method === 'GET' && pathname === '/v1/onboarding/status') {
      await fulfillJson(route, { completed: true, step: 'done', has_configured_provider: true })
      return
    }

    // Conversations
    if (method === 'GET' && pathname === `/v1/conversations/${CHAT_CONV_ID}`) {
      await fulfillJson(route, CHAT_ACTIVITY_CONVERSATION)
      return
    }
    if (method === 'GET' && pathname === `/v1/conversations/${APPROVALS_CONV_ID}`) {
      await fulfillJson(route, CHAT_APPROVALS_EXTRA_CONVERSATION)
      return
    }
    if (method === 'GET' && pathname === `/v1/conversations/${CODE_CONV_ID}`) {
      await fulfillJson(route, CODE_WORKBENCH_CONVERSATION)
      return
    }
    if (method === 'GET' && pathname === `/v1/conversations/${PULSE_CONV_ID}`) {
      await fulfillJson(route, PULSE_CONVERSATION)
      return
    }
    if (method === 'GET' && pathname === '/v1/conversations') {
      await fulfillJson(route, { items: SIDEBAR_CONVERSATIONS })
      return
    }
    if (method === 'GET' && /^\/v1\/conversations\/[^/]+\/commands$/.test(pathname)) {
      await fulfillJson(route, {
        trusted: true,
        commands: [
          { name: 'deploy', description: 'Publica a versão no ambiente de testes', kind: 'command', origin: 'project', argument_hint: '<ambiente>', context: null },
        ],
      })
      return
    }
    if (method === 'GET' && /^\/v1\/conversations\/[^/]+\/permission-grants$/.test(pathname)) {
      await fulfillJson(route, {
        grants: [
          { grant_id: 'grant-1', tool_name: 'read_file', scope: 'conversation', pattern: 'billing/**', created_at: FIXED_ISO_NOW },
        ],
      })
      return
    }
    if (method === 'GET' && /^\/v1\/conversations\/[^/]+\/context$/.test(pathname)) {
      await fulfillJson(route, {
        conversation_id: CHAT_CONV_ID,
        available: true,
        limit_tokens: 200000,
        used_tokens: 61400,
        percentage: 30.7,
        compaction_count: 1,
        measured_at: FIXED_ISO_NOW,
        categories: [
          { key: 'system_prompt', tokens: 9800 },
          { key: 'memory', tokens: 2100 },
          { key: 'tools', tokens: 14500 },
          { key: 'messages', tokens: 35000 },
          { key: 'free', tokens: 138600 },
        ],
      })
      return
    }
    if (method === 'GET' && /^\/v1\/conversations\/[^/]+\/tasks$/.test(pathname)) {
      await fulfillJson(route, { tasks: [] })
      return
    }
    if (method === 'GET' && /^\/v1\/conversations\/[^/]+\/overview$/.test(pathname)) {
      await fulfillJson(route, {
        conversation_id: CHAT_CONV_ID,
        title: 'Arquitetura Auth JWT',
        state: 'completed',
        provider: 'openrouter',
        model_id: 'anthropic/claude-sonnet-5.5',
        token_usage: USAGE_ZERO,
        tools: [],
        messages: [],
        errors: [],
        turns: [],
        activity_count: 3,
        duration_seconds: 8,
        agents: [],
      })
      return
    }
    if (method === 'POST' && /^\/v1\/conversations\/[^/]+\/statusline$/.test(pathname)) {
      await fulfillJson(route, { enabled: false, lines: [], error: null })
      return
    }

    // Projects
    if (method === 'GET' && (pathname === '/v1/projects' || pathname === '/v1/projects/sidebar')) {
      await fulfillJson(route, { items: PROJECTS_LIST })
      return
    }
    if (method === 'GET' && pathname === `/v1/projects/${PROJECT_ID}`) {
      await fulfillJson(route, PROJECTS_LIST[0])
      return
    }
    if (method === 'GET' && pathname === `/v1/projects/${PROJECT_ID}/conversations`) {
      await fulfillJson(route, { items: [SIDEBAR_CONVERSATIONS[1]] })
      return
    }
    if (method === 'GET' && /^\/v1\/projects\/[^/]+\/memories$/.test(pathname)) {
      await fulfillJson(route, {
        items: [
          {
            memory_id: 'mem-proj-1',
            fact: 'Taxa de cobrança padrão é 2,5% sobre o valor líquido.',
            tags: ['billing', 'business-rule'],
            updated_at: '2026-10-20T11:30:00.000Z',
          },
        ],
      })
      return
    }

    // Pulses
    if (method === 'GET' && pathname === '/v1/pulses') {
      await fulfillJson(route, { items: [SAMPLE_PULSE] })
      return
    }
    if (method === 'GET' && pathname === `/v1/pulses/${PULSE_ID}`) {
      await fulfillJson(route, SAMPLE_PULSE)
      return
    }
    if (method === 'POST' && pathname === `/v1/pulses/${PULSE_ID}/conversation`) {
      await fulfillJson(route, { conversation_id: PULSE_CONV_ID })
      return
    }
    if (method === 'GET' && pathname.startsWith('/v1/pulses/')) {
      await fulfillJson(route, { items: [] })
      return
    }

    // Quota & Providers & Models
    if (method === 'GET' && pathname === '/v1/quota/stream') {
      await route.fulfill({ status: 404, contentType: 'application/json', body: '{}' })
      return
    }
    if (method === 'GET' && pathname === '/v1/quota') {
      await fulfillJson(route, QUOTA_REPORT)
      return
    }
    if (method === 'GET' && pathname === '/v1/providers') {
      await fulfillJson(route, PROVIDERS_LIST)
      return
    }
    if (method === 'GET' && /^\/v1\/providers\/[^/]+\/models$/.test(pathname)) {
      await fulfillJson(route, MODELS_CATALOG)
      return
    }
    if (method === 'GET' && pathname === '/v1/models/favorites') {
      await fulfillJson(route, { items: [MODELS_CATALOG.items[0]] })
      return
    }

    // Settings
    if (pathname === '/v1/settings/effective') {
      await fulfillJson(route, SETTINGS_EFFECTIVE)
      return
    }
    if (pathname === '/v1/settings/permissions') {
      await fulfillJson(route, { permissions: SETTINGS_EFFECTIVE.permissions })
      return
    }
    if (pathname === '/v1/settings/hooks') {
      await fulfillJson(route, SETTINGS_HOOKS)
      return
    }
    if (pathname.startsWith('/v1/settings/agents')) {
      await fulfillJson(route, SETTINGS_AGENTS)
      return
    }
    if (pathname === '/v1/settings/output-styles') {
      await fulfillJson(route, SETTINGS_STYLES)
      return
    }
    if (pathname === '/v1/settings/keybindings') {
      await fulfillJson(route, SETTINGS_KEYBINDINGS)
      return
    }
    if (pathname.startsWith('/v1/settings/trusted-folders')) {
      await fulfillJson(route, { folders: ['C:/Projetos/pagamentos'] })
      return
    }
    if (pathname === '/v1/settings/preferences' || pathname === '/v1/preferences') {
      await fulfillJson(route, {
        language: 'pt-BR',
        default_provider: 'openrouter',
        default_model_id: 'openrouter/modelo-visual',
      })
      return
    }

    // Skills, Plugins, MCP, Memory, Schedules, Pipelines
    if (method === 'GET' && pathname === '/v1/skills') {
      await fulfillJson(route, { items: SKILLS_LIST })
      return
    }
    if (method === 'GET' && pathname === '/v1/plugins') {
      await fulfillJson(route, { items: PLUGINS_LIST })
      return
    }
    if (method === 'GET' && pathname === '/v1/plugins/commands') {
      await fulfillJson(route, { items: [] })
      return
    }
    if (method === 'GET' && (pathname === '/v1/mcp/servers' || pathname === '/v1/mcp' || pathname === '/v1/mcp/catalog')) {
      await fulfillJson(route, { items: [] })
      return
    }
    if (method === 'GET' && (pathname === '/v1/memory' || pathname === '/v1/memories' || pathname === '/v1/schedules' || pathname === '/v1/pipelines' || pathname === '/v1/admin/users')) {
      await fulfillJson(route, { items: [] })
      return
    }

    // Default safe JSON response for any other mocked endpoint
    await fulfillJson(route, {})
  })
}
