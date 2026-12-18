import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  PULSE_TURN_HAPPY_DURATION_MS,
  deriveLivePulseAvatarState,
  extractLiveWorkingDetail,
  findExecutingTurnId,
  useLivePulseAvatarState,
} from '../pulseAvatarState'

describe('pulseAvatarState', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('prefers the executing turn over a trailing queued turn in findExecutingTurnId', () => {
    const turns = [
      { turn_id: 't-done', state: 'completed' },
      { turn_id: 't-live', state: 'running' },
      { turn_id: 't-queued', state: 'queued' },
    ]
    expect(findExecutingTurnId(turns)).toBe('t-live')

    expect(
      findExecutingTurnId(turns, {
        cancelledTurnIds: new Set(['t-live']),
      }),
    ).toBe('t-queued')

    expect(
      findExecutingTurnId(
        [{ turn_id: 't-done', state: 'completed' }],
      ),
    ).toBeNull()
  })

  it('maps running turn without deltas or with thinking events to thinking', () => {
    expect(
      deriveLivePulseAvatarState({
        running: true,
        events: [],
      }),
    ).toBe('thinking')

    expect(
      deriveLivePulseAvatarState({
        running: true,
        executingTurnId: 't1',
        events: [
          { type: 'turn.started', state: 'working', turnId: 't1' },
          { type: 'agent.thought_delta', state: 'working', turnId: 't1', delta: 'analyzing...' },
        ],
      }),
    ).toBe('thinking')
  })

  it('maps tool.started and tool.progressed to working, returning to thinking after tool.completed', () => {
    expect(
      deriveLivePulseAvatarState({
        running: true,
        executingTurnId: 't1',
        events: [
          { type: 'turn.started', state: 'working', turnId: 't1' },
          { type: 'tool.started', state: 'waiting_tool', turnId: 't1' },
        ],
      }),
    ).toBe('working')

    expect(
      deriveLivePulseAvatarState({
        running: true,
        executingTurnId: 't1',
        events: [
          { type: 'tool.started', state: 'waiting_tool', turnId: 't1' },
          { type: 'tool.progressed', state: 'waiting_tool', turnId: 't1' },
        ],
      }),
    ).toBe('working')

    expect(
      deriveLivePulseAvatarState({
        running: true,
        executingTurnId: 't1',
        events: [
          { type: 'tool.started', state: 'waiting_tool', turnId: 't1' },
          { type: 'tool.completed', state: 'working', turnId: 't1' },
        ],
      }),
    ).toBe('thinking')
  })

  it('maps assistant.delta with streamed text to speaking', () => {
    expect(
      deriveLivePulseAvatarState({
        running: true,
        executingTurnId: 't1',
        events: [
          { type: 'tool.started', state: 'waiting_tool', turnId: 't1' },
          { type: 'tool.completed', state: 'working', turnId: 't1' },
          { type: 'assistant.delta', state: 'speaking', turnId: 't1', delta: 'Olá!' },
        ],
      }),
    ).toBe('speaking')
  })

  it('maps paused/sleeping status to sleeping, pending approvals to alert, and completion beat to happy', () => {
    expect(
      deriveLivePulseAvatarState({
        running: false,
        pulseStatus: 'paused',
      }),
    ).toBe('sleeping')

    expect(
      deriveLivePulseAvatarState({
        running: false,
        pulseStatus: 'active',
        pendingInitiativesCount: 2,
      }),
    ).toBe('alert')

    expect(
      deriveLivePulseAvatarState({
        running: true,
        awaitingTurnApproval: true,
        events: [{ type: 'assistant.delta', state: 'speaking', delta: 'hi' }],
      }),
    ).toBe('alert')

    expect(
      deriveLivePulseAvatarState({
        running: false,
        justCompleted: true,
        pulseStatus: 'paused',
      }),
    ).toBe('happy')

    expect(
      deriveLivePulseAvatarState({
        running: false,
        pulseStatus: 'active',
        pendingInitiativesCount: 0,
      }),
    ).toBe('idle')
  })

  it('extracts concise working detail for active tools and clears it once tool completes', () => {
    expect(
      extractLiveWorkingDetail(
        [
          {
            type: 'tool.started',
            turnId: 't1',
            label: 'Pesquisando metas Q4',
            summary: 'fallback',
          },
        ],
        't1',
      ),
    ).toBe('Pesquisando metas Q4')

    expect(
      extractLiveWorkingDetail(
        [
          { type: 'tool.started', turnId: 't1', label: 'Pesquisando metas Q4' },
          { type: 'tool.completed', turnId: 't1', summary: 'done' },
        ],
        't1',
      ),
    ).toBeNull()
  })

  it('transitions to happy for ~1.5s after turn completion and returns to idle', () => {
    vi.useFakeTimers()

    const { result, rerender } = renderHook(
      ({ running }) =>
        useLivePulseAvatarState({
          running,
          events: [],
          pulseStatus: 'active',
        }),
      { initialProps: { running: true } },
    )

    expect(result.current).toBe('thinking')

    rerender({ running: false })
    expect(result.current).toBe('happy')

    act(() => {
      vi.advanceTimersByTime(PULSE_TURN_HAPPY_DURATION_MS - 100)
    })
    expect(result.current).toBe('happy')

    act(() => {
      vi.advanceTimersByTime(200)
    })
    expect(result.current).toBe('idle')
  })
})
