import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { ApiClient } from '../../../api/client'
import type { ConversationMessage } from '../../../api/conversations'
import { ChatMessageRow, type ChatMessageRowProps } from '../ChatMessageRow'

function makeMessage(overrides: Partial<ConversationMessage> = {}): ConversationMessage {
  return {
    message_id: 'msg-1',
    turn_id: 'turn-1',
    role: 'user',
    content: 'Gere o relatório diário',
    status: 'completed',
    attachments: [],
    command: null,
    retryable: false,
    ...overrides,
  }
}

function makeProps(overrides: Partial<ChatMessageRowProps> = {}): ChatMessageRowProps {
  return {
    item: makeMessage(),
    conversationId: 'conv-1',
    client: {} as ApiClient,
    userInitial: 'C',
    animateEntrance: false,
    isEarliestPartialTurn: false,
    loadingOlderActivities: false,
    onLoadOlderActivities: vi.fn(),
    conversationMode: 'chat',
    codePermissionMode: 'accept_edits',
    isTurnFinished: true,
    turnStartedAt: null,
    turnFinishedAt: null,
    turnWorkDurationLabel: null,
    openQuestionTurnIds: new Set<string>(),
    isCopied: false,
    retryDisabled: false,
    onCopy: vi.fn(),
    onRetry: vi.fn(),
    onPreview: vi.fn(),
    onOpenRewindTurn: vi.fn(),
    onAnswer: vi.fn().mockResolvedValue(undefined),
    onMcpApprove: vi.fn().mockResolvedValue(undefined),
    onMcpDecline: vi.fn().mockResolvedValue(undefined),
    onPluginApprove: vi.fn().mockResolvedValue(undefined),
    onPluginDecline: vi.fn().mockResolvedValue(undefined),
    onToolPermission: vi.fn().mockResolvedValue(undefined),
    onCodeSessionAccept: vi.fn().mockResolvedValue(undefined),
    onCodeSessionDecline: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  }
}

describe('ChatMessageRow scheduled badge (R-08)', () => {
  it('renders scheduled-turn-badge on scheduled user messages', () => {
    render(<ChatMessageRow {...makeProps({ isScheduled: true })} />)
    const badge = screen.getByTestId('scheduled-turn-badge')
    expect(badge).toBeInTheDocument()
    expect(badge).toHaveTextContent('Execução agendada')
    expect(screen.getByText('Gere o relatório diário')).toBeInTheDocument()
  })

  it('does not duplicate scheduled-turn-badge on assistant messages of the same turn', () => {
    render(
      <ChatMessageRow
        {...makeProps({
          isScheduled: true,
          item: makeMessage({
            message_id: 'msg-2',
            role: 'assistant',
            content: 'Relatório concluído.',
          }),
        })}
      />,
    )
    expect(screen.queryByTestId('scheduled-turn-badge')).not.toBeInTheDocument()
  })

  it('does not render scheduled-turn-badge for non-scheduled user messages', () => {
    render(<ChatMessageRow {...makeProps({ isScheduled: false })} />)
    expect(screen.queryByTestId('scheduled-turn-badge')).not.toBeInTheDocument()
  })
})
