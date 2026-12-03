import { describe, expect, it } from 'vitest'
import { hasPendingAttentionInUi } from '../pendingAttention'

describe('hasPendingAttentionInUi (seletor puro de R-13)', () => {
  it('retorna false quando não há permissões no dock nem turnos com pergunta/aprovação aberta', () => {
    expect(
      hasPendingAttentionInUi({
        pendingToolPermissions: [],
        openQuestionTurnIds: new Set(),
      }),
    ).toBe(false)
  })

  it('retorna true quando o CodePermissionDock tem permissão pendente (líder ou subagente)', () => {
    expect(
      hasPendingAttentionInUi({
        pendingToolPermissions: [
          {
            requestId: 'req-sub-1',
            toolName: 'run_command',
            state: 'pending',
            turnId: 'turn-1',
          },
        ],
        openQuestionTurnIds: new Set(),
      }),
    ).toBe(true)
  })

  it('retorna true quando há turno aberto aguardando pergunta, plano, MCP ou plugin', () => {
    expect(
      hasPendingAttentionInUi({
        pendingToolPermissions: [],
        openQuestionTurnIds: new Set(['turn-1']),
      }),
    ).toBe(true)
  })

  it('retorna true quando dock de permissão e cartão de pergunta/aprovação estão ambos ativos', () => {
    expect(
      hasPendingAttentionInUi({
        pendingToolPermissions: [{ requestId: 'req-1' }],
        openQuestionTurnIds: new Set(['turn-1']),
      }),
    ).toBe(true)
  })
})
