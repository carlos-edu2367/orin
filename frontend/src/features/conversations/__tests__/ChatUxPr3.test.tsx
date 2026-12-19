import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { ConversationActivityEvent } from '../activityTypes'
import { CodeToolCallBlock } from '../CodeToolCallBlock'
import { TurnTimeline } from '../TurnTimeline'
import { clearRunningSubagents, setRunningSubagentIds } from '../liveSubagentsStore'

const MAIN = 'agent:conv-ux:main'
const SUB_1 = 'agent:conv-ux:sub-1'
const SUB_2 = 'agent:conv-ux:sub-2'

describe('PR3 Chat UX — Subagent live status, collapsed cards, calm tool errors, and discrete process.exited', () => {
  beforeEach(() => {
    clearRunningSubagents()
  })

  afterEach(() => {
    clearRunningSubagents()
    cleanup()
  })

  it('starts SubagentTaskContainer collapsed by default even while running and updates live status from liveSubagentsStore for resumed subagents', () => {
    const events: ConversationActivityEvent[] = [
      {
        eventId: 'ev-main-1',
        cursor: '1',
        turnId: 'turn-1',
        type: 'tool.finished',
        kind: 'tool',
        state: 'completed',
        agentId: MAIN,
        toolName: 'read_file',
        path: 'src/index.ts',
        summary: 'Leu src/index.ts',
      },
      {
        eventId: 'ev-sub1-tool',
        cursor: '2',
        turnId: 'turn-1',
        type: 'tool.finished',
        kind: 'tool',
        state: 'completed',
        agentId: SUB_1,
        parentAgentId: MAIN,
        agentName: 'executor-a',
        toolName: 'edit_file',
        path: 'src/a.ts',
        summary: 'Editou src/a.ts',
      },
      {
        eventId: 'ev-sub2-tool',
        cursor: '3',
        turnId: 'turn-1',
        type: 'tool.finished',
        kind: 'tool',
        state: 'completed',
        agentId: SUB_2,
        parentAgentId: MAIN,
        agentName: 'executor-b',
        toolName: 'edit_file',
        path: 'src/b.ts',
        summary: 'Editou src/b.ts',
      },
    ]

    render(
      <TurnTimeline
        events={events}
        conversationId="conv-ux"
        mode="code"
        turnCompleted={false}
      />,
    )

    const parallelGroup = screen.getByTestId('parallel-subagents-group')
    const subCards = within(parallelGroup).getAllByTestId('subagent-task-group')
    expect(subCards).toHaveLength(2)

    // Both start collapsed by default and completed
    for (const card of subCards) {
      expect(within(card).getByTestId('subagent-task-toggle')).toHaveAttribute('aria-expanded', 'false')
      expect(card).toHaveAttribute('data-status', 'completed')
    }
    expect(parallelGroup).toHaveTextContent('Concluídos')

    // Resume SUB_1 in background via liveSubagentsStore -> both card and parallel container turn live "Em execução"
    act(() => {
      setRunningSubagentIds('conv-ux', [SUB_1])
    })

    expect(subCards[0]).toHaveAttribute('data-status', 'running')
    expect(within(subCards[0]).getByTestId('subagent-task-status')).toHaveTextContent('Em execução')
    expect(subCards[1]).toHaveAttribute('data-status', 'completed')
    expect(parallelGroup).toHaveTextContent('Em execução')
    // Card remains collapsed without polluting the chat
    expect(within(subCards[0]).getByTestId('subagent-task-toggle')).toHaveAttribute('aria-expanded', 'false')

    // When SUB_1 finishes in background -> transitions back to Concluído
    act(() => {
      setRunningSubagentIds('conv-ux', [])
    })
    expect(subCards[0]).toHaveAttribute('data-status', 'completed')
    expect(parallelGroup).toHaveTextContent('Concluídos')
  })

  it('hides AgentMessageBox inline inside TurnTimeline subagent containers by default', () => {
    const events: ConversationActivityEvent[] = [
      {
        eventId: 'ev-sub-run',
        cursor: '1',
        turnId: 'turn-1',
        type: 'tool.started',
        kind: 'tool',
        state: 'waiting_tool',
        agentId: SUB_1,
        parentAgentId: MAIN,
        agentName: 'executor-a',
        toolName: 'run_command',
        command: 'npm test',
        summary: 'Executando testes',
      },
    ]

    render(
      <TurnTimeline
        events={events}
        conversationId="conv-ux"
        mode="code"
        turnCompleted={false}
        agentMessages={{
          [SUB_1]: [
            {
              controlId: 'ctrl-1',
              agentId: SUB_1,
              senderKind: 'parent',
              senderAgentId: MAIN,
              message: 'Paredão interno de instrução entregue ao subagente',
              preview: 'Paredão interno de instrução entregue ao subagente',
              state: 'delivered',
              visualState: 'delivered',
              createdAt: '2026-12-19T10:00:00Z',
              deliveredAt: '2026-12-19T10:00:01Z',
            },
          ],
        }}
      />,
    )

    // Expand subagent card: tools are visible, but inline AgentMessageBox wall is hidden
    fireEvent.click(screen.getByTestId('subagent-task-toggle'))
    expect(screen.queryByText(/Paredão interno de instrução/)).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Mandar mensagem/i })).not.toBeInTheDocument()
  })

  it('renders individual command failures calmly collapsed behind "Detalhes ▾" and expands on click', () => {
    const failedCmd: ConversationActivityEvent = {
      eventId: 'ev-cmd-fail',
      cursor: '10',
      turnId: 'turn-1',
      type: 'tool.finished',
      kind: 'tool',
      state: 'failed',
      status: 'failed',
      agentId: MAIN,
      toolName: 'run_command',
      command: 'npm test',
      exitCode: 1,
      bashOutput: {
        command: 'npm test',
        exit_code: 1,
        stderr: 'FAIL src/demo.test.ts: expected 1 to be 2',
      },
      summary: 'Comando retornou código 1',
    }

    render(<CodeToolCallBlock event={failedCmd} />)

    const block = screen.getByTestId('code-tool-call-block')
    expect(block).toHaveAttribute('data-status', 'failed')
    expect(screen.getByTestId('code-tool-status-badge')).toHaveTextContent('exit 1')
    // Uses calm amber token, never raw rose classes
    expect(screen.getByTestId('code-tool-status-badge').className).toContain('--orin-warn')
    expect(screen.getByTestId('code-tool-status-badge').className).not.toContain('rose')

    // Terminal output and error details are collapsed by default
    const toggle = screen.getByTestId('code-tool-details-toggle')
    expect(toggle).toHaveTextContent('Detalhes ▾')
    expect(screen.queryByTestId('code-tool-terminal-output')).not.toBeInTheDocument()
    expect(screen.queryByTestId('code-tool-error-detail')).not.toBeInTheDocument()

    // Click to expand -> reveals terminal output and toggles label to "Recolher ▴"
    fireEvent.click(toggle)
    expect(screen.getByTestId('code-tool-details-toggle')).toHaveTextContent('Recolher ▴')
    expect(screen.getByTestId('code-tool-terminal-output')).toHaveTextContent(
      'FAIL src/demo.test.ts: expected 1 to be 2',
    )

    // Click again to collapse
    fireEvent.click(screen.getByTestId('code-tool-details-toggle'))
    expect(screen.queryByTestId('code-tool-terminal-output')).not.toBeInTheDocument()
  })

  it('renders late process.exited as a discrete single neutral collapsed line and expands detail on click', () => {
    const procExited: ConversationActivityEvent = {
      eventId: 'ev-proc-255',
      cursor: '20',
      turnId: 'turn-1',
      type: 'process.exited',
      kind: 'lifecycle',
      state: 'failed',
      status: 'failed',
      agentId: MAIN,
      exitCode: 255,
      summary: 'Processo 8812 (ssh tunnel) terminou com erro (exit 255)',
      outputTail: 'Connection closed by remote host',
      payload: {
        pid: 8812,
        description: 'ssh tunnel',
        exit_code: 255,
        output_tail: 'Connection closed by remote host',
      },
    }

    render(<CodeToolCallBlock event={procExited} />)

    const block = screen.getByTestId('code-tool-call-block')
    expect(block).toHaveAttribute('data-event-type', 'process.exited')
    expect(screen.getByTestId('code-tool-status-badge')).toHaveTextContent('encerrado · exit 255')
    expect(screen.getByTestId('code-tool-status-badge').className).not.toContain('rose')
    expect(screen.getByTestId('code-tool-details-toggle')).toHaveTextContent('Detalhes ▾')
    expect(screen.queryByTestId('code-tool-error-detail')).not.toBeInTheDocument()

    fireEvent.click(screen.getByTestId('code-tool-details-toggle'))
    const detail = screen.getByTestId('code-tool-error-detail')
    expect(detail).toHaveTextContent('Connection closed by remote host')
    expect(detail.className).not.toContain('rose')
  })

  it('groups repeated process.exited events calmly with neutral process tone', () => {
    const events: ConversationActivityEvent[] = [1, 2, 3].map((idx) => ({
      eventId: `proc-${idx}`,
      cursor: String(idx),
      turnId: 'turn-1',
      type: 'process.exited',
      kind: 'tool',
      state: 'failed',
      status: 'failed',
      agentId: MAIN,
      toolName: 'Processo',
      exitCode: 255,
      summary: `Processo ${1000 + idx} encerrado (exit 255)`,
    }))

    render(<TurnTimeline events={events} mode="code" />)

    const group = screen.getByTestId('code-tool-failure-group')
    expect(group).toHaveAttribute('data-tone', 'process')
    expect(group).toHaveTextContent('3 processos em segundo plano encerrados')
    expect(group).toHaveTextContent('Detalhes ▾')
  })
})
