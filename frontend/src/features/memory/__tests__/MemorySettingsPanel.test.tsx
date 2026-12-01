import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { ApiClient } from '../../../api/client'
import { MemorySettingsPanel } from '../MemorySettingsPanel'

type RawMemorySetting = {
  path: string
  type: 'boolean' | 'number'
  group: string
  label: string
  description: string
  scope: string
  default: boolean | number
  value: boolean | number
  layer: string
  user_value: boolean | number | null
  has_user_override: boolean
  minimum: number | null
  maximum: number | null
  choices: string[] | null
  locked: boolean
}

function initialMemorySettings(): RawMemorySetting[] {
  return [
    {
      path: 'autoDreamEnabled',
      type: 'boolean',
      group: 'memory',
      label: 'Análise automática de conversas (autoDream)',
      description: 'Consolida memórias e propõe skills automaticamente em segundo plano. Consome tokens extras.',
      scope: 'user_only',
      default: false,
      value: false,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: null,
      maximum: null,
      choices: null,
      locked: false,
    },
    {
      path: 'memory.quarantine.enabled',
      type: 'boolean',
      group: 'memory',
      label: 'Quarentena de memórias vindas de ferramentas e web',
      description: 'Mantém em quarentena memórias originadas de ferramentas externas.',
      scope: 'user_only',
      default: true,
      value: true,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: null,
      maximum: null,
      choices: null,
      locked: false,
    },
    {
      path: 'memory.conflicts.llmAdjudication',
      type: 'boolean',
      group: 'memory',
      label: 'Usar modelo para decidir conflitos ambíguos',
      description: 'Consulta um modelo auxiliar para conflitos ambíguos.',
      scope: 'user_only',
      default: false,
      value: false,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: null,
      maximum: null,
      choices: null,
      locked: false,
    },
    {
      path: 'memory.agent.enabled',
      type: 'boolean',
      group: 'memory',
      label: 'Memória própria de cada agente',
      description: 'Ativa o escopo de memória dedicado para subagentes.',
      scope: 'user_only',
      default: false,
      value: false,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: null,
      maximum: null,
      choices: null,
      locked: false,
    },
    {
      path: 'memory.agent.maxPromptChars',
      type: 'number',
      group: 'memory',
      label: 'Tamanho do resumo por agente',
      description: 'Limite máximo de caracteres para o resumo congelado.',
      scope: 'user_only',
      default: 4000,
      value: 4000,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: 200,
      maximum: 20000,
      choices: null,
      locked: false,
    },
    {
      path: 'memory.agent.learnFromVerifiedOnly',
      type: 'boolean',
      group: 'memory',
      label: 'Só aprender de trabalho verificado',
      description: 'Promove automaticamente propostas apenas após verificação aprovada.',
      scope: 'user_only',
      default: true,
      value: true,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: null,
      maximum: null,
      choices: null,
      locked: false,
    },
    {
      path: 'memory.instructionLint.enabled',
      type: 'boolean',
      group: 'memory',
      label: 'Conferir memórias contra CLAUDE.md/ORIN.md/AGENTS.md',
      description: 'Habilita verificação automática contra arquivos de instrução.',
      scope: 'user_only',
      default: false,
      value: false,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: null,
      maximum: null,
      choices: null,
      locked: false,
    },
    {
      path: 'memory.tombstoneRetentionDays',
      type: 'number',
      group: 'memory',
      label: 'Retenção de memórias esquecidas (dias)',
      description: 'Dias de retenção do marcador de memória esquecida.',
      scope: 'user_only',
      default: 90,
      value: 90,
      layer: 'default',
      user_value: null,
      has_user_override: false,
      minimum: 1,
      maximum: 3650,
      choices: null,
      locked: false,
    },
  ]
}

describe('MemorySettingsPanel', () => {
  it('renders all 8 memory keys including autoDreamEnabled with origin layer, manual approval warning, toggles, manual consolidation run and resets to default', async () => {
    const user = userEvent.setup()
    let items = initialMemorySettings()
    let consolidationStatus = {
      enabled: false,
      auto_memory_enabled: true,
      status: 'idle',
      last_run_at: null as string | null,
      last_status: 'idle',
      last_error: null as string | null,
      last_memories_proposed: 0,
      last_skills_proposed: 0,
      last_trigger_source: null as string | null,
      turns_since_last_run: 0,
    }

    const request = vi.fn(
      async (opts: {
        path: string
        method?: string
        query?: Record<string, unknown>
        body?: { changes?: Record<string, unknown> }
        parse: (value: unknown) => unknown
      }) => {
        if (opts.path === '/v1/memory/consolidate/status') {
          return opts.parse(consolidationStatus)
        }
        if (opts.path === '/v1/memory/consolidate' && opts.method === 'POST') {
          consolidationStatus = {
            ...consolidationStatus,
            status: 'succeeded',
            last_status: 'succeeded',
            last_run_at: '2026-12-01T12:00:00Z',
            last_memories_proposed: 2,
            last_skills_proposed: 1,
            last_trigger_source: 'manual',
          }
          return opts.parse({
            accepted: true,
            already_running: false,
            conversation_id: 'conv-1',
            provider: 'openai',
            model_id: 'gpt-test',
            ...consolidationStatus,
          })
        }
        expect(opts.path).toBe('/v1/settings/orchestration')
        if (opts.method === 'PUT' && opts.body?.changes) {
          for (const [key, value] of Object.entries(opts.body.changes)) {
            items = items.map((entry) => {
              if (entry.path !== key) return entry
              if (value === null) {
                return {
                  ...entry,
                  value: entry.default,
                  layer: 'default',
                  user_value: null,
                  has_user_override: false,
                }
              }
              const typed = value as boolean | number
              return {
                ...entry,
                value: typed,
                layer: 'user',
                user_value: typed,
                has_user_override: true,
              }
            })
          }
        }
        return opts.parse({ project_root: null, trusted: false, items })
      },
    )

    const client = {
      request,
      createMutationIntent: () => ({ idempotencyKey: 'k1', correlationId: 'c1' }),
    } as unknown as ApiClient
    const { container } = render(<MemorySettingsPanel client={client} />)

    await waitFor(() => {
      expect(screen.getByTestId('memory-setting-row-memory.agent.enabled')).toBeInTheDocument()
    })

    for (const path of [
      'autoDreamEnabled',
      'memory.agent.enabled',
      'memory.agent.maxPromptChars',
      'memory.agent.learnFromVerifiedOnly',
      'memory.quarantine.enabled',
      'memory.conflicts.llmAdjudication',
      'memory.instructionLint.enabled',
      'memory.tombstoneRetentionDays',
    ]) {
      expect(screen.getByTestId(`memory-setting-row-${path}`)).toBeInTheDocument()
      expect(screen.getByTestId(`memory-setting-layer-${path}`)).toHaveTextContent('Padrão')
    }

    // autoDream card renders cost notice and manual run button
    expect(screen.getByTestId('memory-autodream-card')).toHaveTextContent(/tokens/i)
    await user.click(screen.getByTestId('memory-autodream-run'))
    await waitFor(() => {
      expect(screen.getByTestId('memory-autodream-status')).toHaveTextContent(/2 memórias, 1 skills/i)
    })

    // Warning about manual approval when selfVerify and verifier are off
    expect(screen.getByTestId('memory-verified-only-warning')).toHaveTextContent(/aprovação manual/i)

    // Enable memory.agent.enabled -> layer becomes Usuário and reset button appears
    const agentRow = screen.getByTestId('memory-setting-row-memory.agent.enabled')
    await user.click(within(agentRow).getByRole('checkbox'))

    await waitFor(() => {
      expect(screen.getByTestId('memory-setting-layer-memory.agent.enabled')).toHaveTextContent('Usuário')
      expect(screen.getByTestId('memory-setting-reset-memory.agent.enabled')).toBeInTheDocument()
    })

    // Click "Restaurar padrão" -> sends null and restores Padrão
    await user.click(screen.getByTestId('memory-setting-reset-memory.agent.enabled'))
    await waitFor(() => {
      expect(screen.getByTestId('memory-setting-layer-memory.agent.enabled')).toHaveTextContent('Padrão')
    })

    // Update numeric setting memory.tombstoneRetentionDays
    const retentionRow = screen.getByTestId('memory-setting-row-memory.tombstoneRetentionDays')
    const input = within(retentionRow).getByRole('spinbutton')
    await user.clear(input)
    await user.type(input, '120')
    await user.click(within(retentionRow).getByRole('button', { name: 'Aplicar' }))

    await waitFor(() => {
      expect(screen.getByTestId('memory-setting-layer-memory.tombstoneRetentionDays')).toHaveTextContent('Usuário')
    })

    expect(container.textContent).not.toMatch(/\p{Extended_Pictographic}/u)
  })
})
