import { describe, expect, it } from 'vitest'
import { applyActivityEvent, createActivityState, activityReducer } from '../../src/features/conversations/activityReducer'
import { parseConversation, parseConversationActivityEvent } from '../../src/api/conversations'
import type { ConversationActivityEvent } from '../../src/features/conversations/activityTypes'

const event = (eventId: string, cursor: string, type: ConversationActivityEvent['type'] = 'turn.started'): ConversationActivityEvent => ({
  eventId,
  cursor,
  type,
  kind: 'lifecycle' as const,
  state: 'working' as const,
  agentId: 'agent:conversation-1:main',
  summary: 'Turn started',
  turnId: 'turn-1',
})

describe('conversation activity reducer', () => {
  it('applies each event_id once and advances the opaque cursor from heartbeats', () => {
    const first = applyActivityEvent(createActivityState(), event('event-1', '1'))
    const duplicate = applyActivityEvent(first, event('event-1', '1'))
    const next = activityReducer(duplicate, { type: 'cursor', cursor: '2' })

    expect(next.events).toHaveLength(1)
    expect(next.cursor).toBe('2')
  })

  it('ignores cursor and event regressions instead of moving state backwards', () => {
    const first = applyActivityEvent(createActivityState(), event('event-2', '2'))
    const olderEvent = applyActivityEvent(first, event('event-1', '1'))
    const olderHeartbeat = activityReducer(olderEvent, { type: 'cursor', cursor: '1' })

    expect(olderEvent.events).toHaveLength(1)
    expect(olderEvent.cursor).toBe('2')
    expect(olderHeartbeat.cursor).toBe('2')
  })

  it('enters explicit resync state preserving existing events and cursor until snapshot reconciles', () => {
    const withEvent = applyActivityEvent(createActivityState(), event('event-1', '5'))
    const state = activityReducer(withEvent, { type: 'resync' })

    expect(state.connection).toBe('resyncing')
    expect(state.events).toHaveLength(1)
    expect(state.cursor).toBe('5')
    expect(state.resyncRequired).toBe(true)
  })

  it('reconciles by segmentId idempotently across missed/repeated deltas, message.reset, finalized segments and RUNNING resync', () => {
    const d1: ConversationActivityEvent = {
      eventId: 'ev-d1',
      cursor: '1',
      type: 'assistant.delta',
      kind: 'message',
      state: 'working',
      agentId: 'agent:c1:main',
      turnId: 'turn-1',
      messageId: 'msg-1',
      segmentId: 'text:msg-1:0',
      summary: 'Resposta',
      content: 'Ola ',
    }
    const d2: ConversationActivityEvent = {
      ...d1,
      eventId: 'ev-d2',
      cursor: '2',
      content: 'mundo',
    }
    let state = applyActivityEvent(createActivityState(), d1)
    state = applyActivityEvent(state, d2)
    // Repeated delta id is ignored
    state = applyActivityEvent(state, d2)
    // Resync during RUNNING keeps events and cursor
    state = activityReducer(state, { type: 'resync' })
    expect(state.cursor).toBe('2')
    expect(state.events.length).toBeGreaterThan(0)

    // Snapshot arrives with fuller text for same segmentId + a second segment missed via SSE
    const snapSeg0: ConversationActivityEvent = {
      ...d1,
      eventId: 'ev-snap-0',
      cursor: '4',
      content: 'Ola mundo!',
    }
    const snapSeg1: ConversationActivityEvent = {
      ...d1,
      eventId: 'ev-snap-1',
      cursor: '5',
      segmentId: 'text:msg-1:1',
      content: 'Segunda parte.',
    }
    state = activityReducer(state, {
      type: 'reconcile_snapshot',
      events: [snapSeg0, snapSeg1],
      cursor: '5',
      conversationState: 'running',
    })
    const deltas = state.events.filter((e) => e.type === 'assistant.delta')
    expect(deltas).toHaveLength(2)
    expect(deltas[0]?.content).toBe('Ola mundo!')
    expect(deltas[1]?.content).toBe('Segunda parte.')

    // assistant.segments_finalized replaces segment text cleanly
    const fin: ConversationActivityEvent = {
      eventId: 'ev-fin',
      cursor: '6',
      type: 'assistant.segments_finalized',
      kind: 'lifecycle',
      state: 'completed',
      agentId: 'agent:c1:main',
      turnId: 'turn-1',
      messageId: 'msg-1',
      summary: 'Segmentos finalizados',
      finalizedSegments: [
        { segmentId: 'text:msg-1:0', kind: 'text', text: 'Ola mundo final!' },
        { segmentId: 'text:msg-1:1', kind: 'text', text: 'Segunda parte final.' },
      ],
    }
    state = applyActivityEvent(state, fin)
    const finDeltas = state.events.filter((e) => e.type === 'assistant.delta')
    expect(finDeltas.map((d) => d.content)).toEqual(['Ola mundo final!', 'Segunda parte final.'])

    // message.reset replaces previous assistant deltas for that message
    const resetEv: ConversationActivityEvent = {
      eventId: 'ev-reset',
      cursor: '7',
      type: 'message.reset',
      kind: 'lifecycle',
      state: 'working',
      agentId: 'agent:c1:main',
      turnId: 'turn-1',
      messageId: 'msg-1',
      summary: 'Resposta sanitizada',
      content: 'Texto limpo',
    }
    state = applyActivityEvent(state, resetEv)
    const afterReset = state.events.filter((e) => e.type === 'assistant.delta')
    expect(afterReset).toHaveLength(1)
    expect(afterReset[0]?.content).toBe('Texto limpo')
  })

  it('keeps an unrecognized event renderable instead of dropping the stream', () => {
    const parsed = parseConversationActivityEvent(
      { event_id: 'activity:turn-1:9', event_type: 'future.event', summary: 'Algo novo', payload: { unexpected: true }, agent_id: 'agent:c:main' },
      'a.cursor',
    )

    expect(parsed).toMatchObject({ eventId: 'activity:turn-1:9', type: 'future.event', kind: 'lifecycle', summary: 'Algo novo' })
  })

  it('normalizes a tool event into the fields the activity UI groups on', () => {
    const parsed = parseConversationActivityEvent({
      event_id: 'activity:turn-1:5',
      event_type: 'tool.finished',
      summary: 'Leu hello.txt',
      agent_id: 'agent:c:main',
      payload: { tool_name: 'read_file', tool_kind: 'filesystem', status: 'succeeded', invocation_id: 'call-1', label: 'hello.txt' },
    }, 'a.cursor')

    expect(parsed).toMatchObject({
      kind: 'tool', state: 'completed', toolName: 'read_file', toolKind: 'filesystem',
      invocationId: 'call-1', label: 'hello.txt',
    })
  })

  it('keeps a bounded private browser screenshot path and rejects traversal', () => {
    const accepted = parseConversationActivityEvent({
      event_id: 'browser-1', event_type: 'tool.finished', sequence: 1, summary: 'Abriu example.com',
      payload: { tool_name: 'browse_page', tool_kind: 'browser', status: 'succeeded', screenshot_path: 'browser-captures/one.png' },
    }, 'a.1')
    const rejected = parseConversationActivityEvent({
      event_id: 'browser-2', event_type: 'tool.finished', sequence: 2, summary: 'Abriu example.com',
      payload: { tool_name: 'browse_page', tool_kind: 'browser', status: 'succeeded', screenshot_path: '../secret.png' },
    }, 'a.2')

    expect(accepted.toolKind).toBe('browser')
    expect(accepted.screenshotPath).toBe('browser-captures/one.png')
    expect(rejected.screenshotPath).toBeUndefined()
  })

  it('marks a failed tool so the card can surface it', () => {
    const parsed = parseConversationActivityEvent({
      event_id: 'activity:turn-1:6', event_type: 'tool.finished', summary: 'run_command falhou', agent_id: 'agent:c:main',
      payload: { tool_name: 'run_command', tool_kind: 'terminal', status: 'failed', error_code: 'TOOL_FAILED' },
    }, 'a.cursor')

    expect(parsed.state).toBe('failed')
    expect(parsed.errorCode).toBe('TOOL_FAILED')
  })

  it('carries streamed assistant text on a delta event', () => {
    const parsed = parseConversationActivityEvent({
      event_id: 'activity:turn-1:8', event_type: 'assistant.delta', summary: 'Resposta em andamento', agent_id: 'agent:c:main',
      payload: { content: 'texto parcial', message_id: 'msg-1' },
    }, 'a.cursor')

    expect(parsed).toMatchObject({ kind: 'message', content: 'texto parcial', messageId: 'msg-1' })
  })

  it('recognizes a cancelled turn as its own terminal state', () => {
    const parsed = parseConversationActivityEvent({
      event_id: 'activity:turn-1:9', event_type: 'turn.failed', summary: 'Execução cancelada', agent_id: 'agent:c:main',
      payload: { state: 'cancelled', error_code: 'TURN_CANCELLED' },
    }, 'a.cursor')

    expect(parsed.state).toBe('cancelled')
  })

  it('hydrates activities and the cursor from a conversation snapshot', () => {
    const snapshot = parseConversation({
      conversation_id: 'conversation-1', title: 'Teste', state: 'running', provider: 'openrouter', model_id: 'model',
      messages: [], turns: [], activity_cursor: 'a.cursor',
      has_older_activities: true,
      oldest_activity_id: 42,
      activities: [{ event_id: 'activity:turn-1:1', event_type: 'turn.started', summary: 'Turn started', agent_id: 'agent:c:main', payload: {}, cursor: 'a.cursor' }],
    })

    expect(snapshot.activity_cursor).toBe('a.cursor')
    expect(snapshot.has_older_activities).toBe(true)
    expect(snapshot.oldest_activity_id).toBe(42)
    expect(snapshot.activities).toHaveLength(1)
    expect(snapshot.activities[0]).toMatchObject({ eventId: 'activity:turn-1:1', state: 'working' })
  })

  it('prepends older lazy-loaded activities in chronological order without duplicates', () => {
    const initial = activityReducer(createActivityState(), {
      type: 'snapshot',
      cursor: '10',
      events: [event('event-3', '3'), event('event-4', '4', 'turn.completed')],
    })
    const prepended = activityReducer(initial, {
      type: 'prepend_older',
      events: [event('event-1', '1'), event('event-2', '2'), event('event-3', '3')],
    })

    expect(prepended.events.map((item) => item.eventId)).toEqual(['event-1', 'event-2', 'event-3', 'event-4'])
    expect(prepended.events[0].state).toBe('completed')
  })

  it('ignores literal [REDACTED] stdout/stderr and falls back to output_tail while suppressing exitCode 0 on failed tools', () => {
    const redactedEvent = parseConversationActivityEvent(
      {
        event_id: 'evt-redacted-1',
        event_type: 'tool.finished',
        summary: '$ npm test',
        agent_id: 'agent:c:main',
        payload: {
          tool_name: 'run_command',
          status: 'succeeded',
          command: 'npm test',
          stdout: '[REDACTED]',
          stderr: '[REDACTED]',
          output_tail: 'PASS tests/unit/app.test.ts',
          exit_code: 0,
        },
      },
      'a.11',
    )
    expect(redactedEvent.outputTail).toBe('PASS tests/unit/app.test.ts')
    expect(redactedEvent.bashOutput?.stdout).toBe('PASS tests/unit/app.test.ts')
    expect(redactedEvent.bashOutput?.stderr).toBeUndefined()

    const cancelledCmd = parseConversationActivityEvent(
      {
        event_id: 'evt-cancel-cmd',
        event_type: 'tool.finished',
        summary: 'run_command falhou',
        agent_id: 'agent:c:main',
        payload: {
          tool_name: 'run_command',
          status: 'failed',
          error_code: 'COMMAND_CANCELLED_INTERACTIVE',
          command: 'npx create-vite@latest',
          exit_code: 0,
        },
      },
      'a.12',
    )
    expect(cancelledCmd.state).toBe('failed')
    expect(cancelledCmd.exitCode).toBeUndefined()
    expect(cancelledCmd.bashOutput?.exit_code).toBeUndefined()
  })

  it('keeps pending and in_progress todos as pending when a turn fails or is blocked even if turn.completed follows', () => {
    let state = applyActivityEvent(createActivityState(), {
      eventId: 'evt-todo-init',
      cursor: '1',
      turnId: 'turn-fail-1',
      type: 'todo.updated',
      kind: 'tool',
      state: 'working',
      agentId: 'agent:c:main',
      summary: 'Updated todos',
      todos: [
        { id: '1', content: 'Done step', status: 'completed' },
        { id: '2', content: 'Running step', status: 'in_progress' },
        { id: '3', content: 'Pending step', status: 'pending' },
      ],
    })

    state = applyActivityEvent(state, {
      eventId: 'evt-blocked',
      cursor: '2',
      turnId: 'turn-fail-1',
      type: 'code_mode.blocked',
      kind: 'lifecycle',
      state: 'failed',
      agentId: 'agent:c:main',
      summary: 'Blocked by tool failure',
    })
    expect(state.todos.map((t) => t.status)).toEqual(['completed', 'pending', 'pending'])

    state = applyActivityEvent(state, {
      eventId: 'evt-turn-complete-after-blocked',
      cursor: '3',
      turnId: 'turn-fail-1',
      type: 'turn.completed',
      kind: 'lifecycle',
      state: 'completed',
      agentId: 'agent:c:main',
      summary: 'Turn ended',
    })
    expect(state.status).toBe('failed')
    expect(state.todos.map((t) => t.status)).toEqual(['completed', 'pending', 'pending'])
  })

  it('ignores subagent turn.failed and turn.completed events (parentAgentId set) when resolving parent turn outcome', () => {
    let state = applyActivityEvent(createActivityState(), {
      eventId: 'evt-parent-start',
      cursor: '1',
      turnId: 'turn-parent-1',
      type: 'turn.started',
      kind: 'lifecycle',
      state: 'working',
      agentId: 'agent:c:main',
      summary: 'Parent turn started',
    })

    state = applyActivityEvent(state, {
      eventId: 'evt-parent-tool',
      cursor: '2',
      turnId: 'turn-parent-1',
      type: 'tool.started',
      kind: 'tool',
      state: 'waiting_tool',
      status: 'running',
      toolName: 'run_subagent',
      agentId: 'agent:c:main',
      summary: 'Delegando para subagente',
      todos: [{ id: '1', content: 'Delegar', status: 'in_progress' }],
    })

    // Subagent fails with parentAgentId populated on the same turnId
    state = applyActivityEvent(state, {
      eventId: 'evt-sub-fail',
      cursor: '3',
      turnId: 'turn-parent-1',
      type: 'turn.failed',
      kind: 'lifecycle',
      state: 'failed',
      agentId: 'agent:c:sub-luna',
      parentAgentId: 'agent:c:main',
      errorCode: 'PROVIDER_STREAM_FAILED',
      summary: 'Subagent failed',
    })

    // Parent turn must remain running and its open tool/todos must not be settled prematurely
    expect(state.status).toBe('running')
    expect(state.events.find((e) => e.eventId === 'evt-parent-tool')?.state).toBe('waiting_tool')
    expect(state.events.find((e) => e.eventId === 'evt-parent-tool')?.status).toBe('running')
    expect(state.todos[0].status).toBe('in_progress')

    // When the parent turn subsequently completes, it must settle as completed (not poisoned by subagent failure)
    state = applyActivityEvent(state, {
      eventId: 'evt-parent-complete',
      cursor: '4',
      turnId: 'turn-parent-1',
      type: 'turn.completed',
      kind: 'lifecycle',
      state: 'completed',
      agentId: 'agent:c:main',
      summary: 'Turn completed',
    })

    expect(state.status).toBe('completed')
    expect(state.todos[0].status).toBe('in_progress')
  })

  it('preserves all structural tool, artifact, code_mode and prepend_older events when 1500+ assistant.delta or agent.thought_delta events arrive', () => {
    let state = activityReducer(createActivityState(), {
      type: 'prepend_older',
      events: [
        {
          eventId: 'older-tool-1',
          cursor: '1',
          turnId: 'turn-0',
          type: 'tool.finished',
          kind: 'tool',
          state: 'completed',
          agentId: 'agent:c:main',
          toolName: 'read_file',
          summary: 'Leu README.md',
        },
      ],
    })

    const structuralIds = ['code-act-1', 'tool-start-1', 'tool-fin-1', 'artifact-1']
    state = applyActivityEvent(state, {
      eventId: 'code-act-1',
      cursor: '2',
      turnId: 'turn-1',
      type: 'code_mode.activated',
      kind: 'lifecycle',
      state: 'working',
      agentId: 'agent:c:main',
      summary: 'Modo Code ativado',
    })
    state = applyActivityEvent(state, {
      eventId: 'tool-start-1',
      cursor: '3',
      turnId: 'turn-1',
      type: 'tool.started',
      kind: 'tool',
      state: 'waiting_tool',
      agentId: 'agent:c:main',
      toolName: 'write_file',
      summary: 'Escrevendo app.tsx',
    })
    state = applyActivityEvent(state, {
      eventId: 'tool-fin-1',
      cursor: '4',
      turnId: 'turn-1',
      type: 'tool.finished',
      kind: 'tool',
      state: 'completed',
      agentId: 'agent:c:main',
      toolName: 'write_file',
      summary: 'Escreveu app.tsx',
    })
    state = applyActivityEvent(state, {
      eventId: 'artifact-1',
      cursor: '5',
      turnId: 'turn-1',
      type: 'artifact.created',
      kind: 'artifact',
      state: 'completed',
      agentId: 'agent:c:main',
      path: 'app.tsx',
      summary: 'Criou app.tsx',
    })

    let cursorCounter = 6
    for (let i = 0; i < 800; i += 1) {
      state = applyActivityEvent(state, {
        eventId: `thought-${i}`,
        cursor: String(cursorCounter++),
        turnId: 'turn-1',
        type: 'agent.thought_delta',
        kind: 'lifecycle',
        state: 'working',
        agentId: 'agent:c:main',
        summary: 'Pensando',
        detail: `raciocinio ${i} `,
      })
    }
    for (let i = 0; i < 800; i += 1) {
      state = applyActivityEvent(state, {
        eventId: `delta-${i}`,
        cursor: String(cursorCounter++),
        turnId: 'turn-1',
        type: 'assistant.delta',
        kind: 'message',
        state: 'working',
        agentId: 'agent:c:main',
        messageId: 'msg-1',
        content: `palavra ${i} `,
        summary: '',
      })
    }

    const presentIds = new Set(state.events.map((e) => e.eventId))
    expect(presentIds.has('older-tool-1')).toBe(true)
    for (const id of structuralIds) {
      expect(presentIds.has(id)).toBe(true)
    }
  })

  it('preserves to_agent_id and from_agent_id in payload on agent message events', () => {
    const sent = parseConversationActivityEvent(
      {
        event_id: 'evt-msg-sent',
        event_type: 'agent.message_sent',
        summary: 'Delegando pesquisa',
        agent_id: 'agent:c:main',
        payload: { agent_name: 'Pesquisador', to_agent_id: 'agent:c:sub-1', content: 'Investigue' },
      },
      'a.10',
    )
    const received = parseConversationActivityEvent(
      {
        event_id: 'evt-msg-recv',
        event_type: 'agent.message_received',
        summary: 'Concluído',
        agent_id: 'agent:c:sub-1',
        parent_agent_id: 'agent:c:main',
        payload: { agent_name: 'Pesquisador', from_agent_id: 'agent:c:sub-1', content: 'Pronto' },
      },
      'a.11',
    )
    expect(sent.payload?.to_agent_id).toBe('agent:c:sub-1')
    expect(received.payload?.from_agent_id).toBe('agent:c:sub-1')
  })
})
