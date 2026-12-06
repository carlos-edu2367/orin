import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { isInternalSystemMessage } from '../internalMessages'
import { classifyToolAnimationGroup } from '../toolAnimationGroup'
import { CodeToolCallBlock } from '../CodeToolCallBlock'
import type { ConversationActivityEvent } from '../activityTypes'

function makeEvent(overrides: Partial<ConversationActivityEvent>): ConversationActivityEvent {
  return {
    eventId: 'ev-1',
    cursor: '1',
    type: 'tool.started',
    kind: 'tool',
    state: 'working',
    summary: 'Running tool',
    occurredAt: '2026-12-06T00:00:00Z',
    agentId: 'agent:main',
    ...overrides,
  }
}

describe('internal system message filtering', () => {
  it('flags supervised wakeup and internal system user prompts while keeping human & assistant messages', () => {
    expect(
      isInternalSystemMessage({
        role: 'user',
        content: '[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA]\nResumo da sessão',
      }),
    ).toBe(true)

    expect(
      isInternalSystemMessage({
        role: 'user',
        content: '[Background process 4412 exited (exit 0)]',
      }),
    ).toBe(true)

    expect(
      isInternalSystemMessage({
        role: 'user',
        content: 'Qualquer prompt marcado pelo backend',
        internal: true,
      }),
    ).toBe(true)

    expect(
      isInternalSystemMessage({
        role: 'user',
        content: 'Pode corrigir o bug do mobile?',
      }),
    ).toBe(false)

    expect(
      isInternalSystemMessage({
        role: 'assistant',
        content: '[SISTEMA · WAKEUP DE SESSÃO SUPERVISIONADA] explicado',
        internal: true,
      }),
    ).toBe(false)
  })
})

describe('tool animation group classification & CodeToolCallBlock binding', () => {
  it('maps read/search, edit/write, exec/commands, and subagent tools to distinct animation groups', () => {
    expect(classifyToolAnimationGroup('read_file')).toBe('read')
    expect(classifyToolAnimationGroup('glob_files')).toBe('read')
    expect(classifyToolAnimationGroup('search_files')).toBe('read')

    expect(classifyToolAnimationGroup('edit_file')).toBe('edit')
    expect(classifyToolAnimationGroup('write_file')).toBe('edit')

    expect(classifyToolAnimationGroup('run_command')).toBe('exec')
    expect(classifyToolAnimationGroup('bash')).toBe('exec')
    expect(classifyToolAnimationGroup('verify_project')).toBe('exec')

    expect(classifyToolAnimationGroup('run_subagent')).toBe('subagent')
    expect(classifyToolAnimationGroup('todo_write')).toBe('subagent')
    expect(classifyToolAnimationGroup(undefined, 'agent', 'delegation.started')).toBe('subagent')
  })

  it('exposes data-tool-group attribute on rendered CodeToolCallBlock for CSS choreography', () => {
    const { rerender } = render(
      <CodeToolCallBlock event={makeEvent({ toolName: 'read_file', path: 'src/app.ts' })} />,
    )
    expect(screen.getByTestId('code-tool-call-block')).toHaveAttribute('data-tool-group', 'read')

    rerender(<CodeToolCallBlock event={makeEvent({ toolName: 'edit_file', path: 'src/app.ts' })} />)
    expect(screen.getByTestId('code-tool-call-block')).toHaveAttribute('data-tool-group', 'edit')

    rerender(<CodeToolCallBlock event={makeEvent({ toolName: 'run_command', command: 'npm test' })} />)
    expect(screen.getByTestId('code-tool-call-block')).toHaveAttribute('data-tool-group', 'exec')

    rerender(<CodeToolCallBlock event={makeEvent({ toolName: 'run_subagent' })} />)
    expect(screen.getByTestId('code-tool-call-block')).toHaveAttribute('data-tool-group', 'subagent')
  })
})
