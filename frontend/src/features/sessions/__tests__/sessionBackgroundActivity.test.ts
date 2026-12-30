import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import type { AgentRunItem } from '../../../api/conversations'
import {
  clearRunningSubagents,
  publishRunningSubagents,
} from '../../conversations/liveSubagentsStore'
import {
  clearConversationBackgroundActivity,
  formatSessionActivityReason,
  reportConversationBackgroundActivity,
  resolveSessionActivity,
  useWatchSessionsBackgroundActivity,
} from '../sessionBackgroundActivity'
import {
  DELETE_UNDO_MS,
  confirmDelete,
  getSessionStore,
  requestDelete,
  resetSessionStore,
  updateSessionState,
  useSessionStore,
  formatSessionActivityReason as reExportedFormatReason,
  resolveSessionActivity as reExportedResolveActivity,
  reportConversationBackgroundActivity as reExportedReportActivity,
  clearConversationBackgroundActivity as reExportedClearActivity,
  useWatchSessionsBackgroundActivity as reExportedWatchHook,
} from '../sessionStore'

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function makeAgentRun(
  overrides: Partial<AgentRunItem> & Pick<AgentRunItem, 'agent_id'>,
): AgentRunItem {
  return {
    user_id: 'user-1',
    conversation_id: 'conv-live',
    turn_id: null,
    parent_agent_id: null,
    subagent_type: 'general',
    provider: null,
    model_id: null,
    effort: null,
    state: 'running',
    task_digest: '',
    history_path: null,
    worktree_path: null,
    pipeline_run_id: null,
    last_activity_at: null,
    elapsed_seconds: null,
    current_tool: null,
    tool_calls: 0,
    input_tokens: 0,
    output_tokens: 0,
    cost_usd: null,
    result_ref: null,
    created_at: null,
    finished_at: null,
    stalled: false,
    merge_state: null,
    ...overrides,
  }
}

function setDocumentHidden(hidden: boolean): void {
  Object.defineProperty(document, 'hidden', {
    configurable: true,
    get: () => hidden,
  })
}

describe('sessionBackgroundActivity — formatting and resolution', () => {
  beforeEach(() => {
    window.localStorage.clear()
    resetSessionStore()
    clearRunningSubagents()
  })

  afterEach(() => {
    clearRunningSubagents()
    resetSessionStore()
    window.localStorage.clear()
    vi.restoreAllMocks()
  })

  it('re-exports the full public contract from sessionStore', () => {
    expect(reExportedFormatReason).toBe(formatSessionActivityReason)
    expect(reExportedResolveActivity).toBe(resolveSessionActivity)
    expect(reExportedReportActivity).toBe(reportConversationBackgroundActivity)
    expect(reExportedClearActivity).toBe(clearConversationBackgroundActivity)
    expect(reExportedWatchHook).toBe(useWatchSessionsBackgroundActivity)
  })

  it('formats all pt-BR activity reason combinations cleanly', () => {
    expect(
      formatSessionActivityReason({
        mainActive: false,
        runningSubagents: 0,
        stalledSubagents: 0,
        runningProcesses: 0,
      }),
    ).toBeNull()

    expect(
      formatSessionActivityReason({
        mainActive: true,
        runningSubagents: 0,
        runningProcesses: 0,
      }),
    ).toBe('Agente principal trabalhando')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        runningSubagents: 1,
        runningProcesses: 0,
      }),
    ).toBe('1 subagente trabalhando')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        runningSubagents: 2,
        stalledSubagents: 1,
        runningProcesses: 0,
      }),
    ).toBe('3 subagentes trabalhando')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        runningSubagents: 0,
        stalledSubagents: 1,
        runningProcesses: 0,
      }),
    ).toBe('1 subagente trabalhando')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        runningSubagents: 0,
        runningProcesses: 1,
      }),
    ).toBe('1 processo em segundo plano')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        runningSubagents: 0,
        runningProcesses: 3,
      }),
    ).toBe('3 processos em segundo plano')

    expect(
      formatSessionActivityReason({
        mainActive: true,
        runningSubagents: 1,
        runningProcesses: 0,
      }),
    ).toBe('Agente principal e 1 subagente trabalhando')

    expect(
      formatSessionActivityReason({
        mainActive: true,
        runningSubagents: 3,
        runningProcesses: 0,
      }),
    ).toBe('Agente principal e 3 subagentes trabalhando')

    expect(
      formatSessionActivityReason({
        mainActive: true,
        runningSubagents: 0,
        runningProcesses: 1,
      }),
    ).toBe('Agente principal e 1 processo em segundo plano')

    expect(
      formatSessionActivityReason({
        mainActive: true,
        runningSubagents: 0,
        runningProcesses: 2,
      }),
    ).toBe('Agente principal e 2 processos em segundo plano')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        runningSubagents: 2,
        runningProcesses: 1,
      }),
    ).toBe('2 subagentes e 1 processo em segundo plano')

    expect(
      formatSessionActivityReason({
        mainActive: true,
        runningSubagents: 2,
        runningProcesses: 1,
      }),
    ).toBe('Agente principal, 2 subagentes e 1 processo em segundo plano')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        waitingUser: true,
        runningSubagents: 0,
        runningProcesses: 0,
      }),
    ).toBe('Aguardando sua resposta')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        waitingUser: true,
        runningSubagents: 2,
        runningProcesses: 0,
      }),
    ).toBe('Aguardando sua resposta · 2 subagentes trabalhando')

    expect(
      formatSessionActivityReason({
        mainActive: false,
        waitingUser: true,
        runningSubagents: 1,
        runningProcesses: 2,
      }),
    ).toBe('Aguardando sua resposta · 1 subagente e 2 processos em segundo plano')
  })

  it('resolves effective session activity from store state and background activity', () => {
    // Idle with nothing in background -> no activity
    expect(resolveSessionActivity('c1', 'completed')).toEqual({
      state: 'completed',
      reason: null,
      hasActivity: false,
      hasBackgroundWork: false,
      runningSubagents: 0,
      stalledSubagents: 0,
      runningProcesses: 0,
    })

    // Main active alone
    updateSessionState('c1', 'streaming')
    expect(resolveSessionActivity('c1', undefined)).toEqual({
      state: 'running',
      reason: 'Agente principal trabalhando',
      hasActivity: true,
      hasBackgroundWork: false,
      runningSubagents: 0,
      stalledSubagents: 0,
      runningProcesses: 0,
    })

    // Main finished, but stalled subagent keeps dot lit
    updateSessionState('c1', 'completed')
    reportConversationBackgroundActivity('c1', { stalledSubagents: 1 })
    expect(resolveSessionActivity('c1', 'completed')).toEqual({
      state: 'running',
      reason: '1 subagente trabalhando',
      hasActivity: true,
      hasBackgroundWork: true,
      runningSubagents: 0,
      stalledSubagents: 1,
      runningProcesses: 0,
    })

    // Partial merge adds runningProcesses without clobbering stalledSubagents
    reportConversationBackgroundActivity('c1', { runningSubagents: 1, runningProcesses: 2 })
    expect(resolveSessionActivity('c1', 'completed')).toEqual({
      state: 'running',
      reason: '2 subagentes e 2 processos em segundo plano',
      hasActivity: true,
      hasBackgroundWork: true,
      runningSubagents: 1,
      stalledSubagents: 1,
      runningProcesses: 2,
    })

    // waiting_user keeps waiting_user state while still reporting background work
    expect(resolveSessionActivity('c1', 'waiting_user')).toEqual({
      state: 'waiting_user',
      reason: 'Aguardando sua resposta · 2 subagentes e 2 processos em segundo plano',
      hasActivity: true,
      hasBackgroundWork: true,
      runningSubagents: 1,
      stalledSubagents: 1,
      runningProcesses: 2,
    })

    // Zeroing everything turns off the dot
    reportConversationBackgroundActivity('c1', {
      runningSubagents: 0,
      stalledSubagents: 0,
      runningProcesses: 0,
    })
    expect(resolveSessionActivity('c1', 'completed')).toEqual({
      state: 'completed',
      reason: null,
      hasActivity: false,
      hasBackgroundWork: false,
      runningSubagents: 0,
      stalledSubagents: 0,
      runningProcesses: 0,
    })
  })

  it('avoids notifying store subscribers when reported numbers do not change', () => {
    let renders = 0
    const { unmount } = renderHook(() => {
      renders += 1
      return useSessionStore()
    })
    expect(renders).toBe(1)

    act(() => {
      // Reporting all zeroes on an absent conversation is a no-op
      reportConversationBackgroundActivity('c-noop', {
        runningSubagents: 0,
        stalledSubagents: 0,
        runningProcesses: 0,
      })
    })
    expect(renders).toBe(1)

    act(() => {
      reportConversationBackgroundActivity('c-noop', { runningSubagents: 2 })
    })
    expect(renders).toBe(2)

    act(() => {
      reportConversationBackgroundActivity('c-noop', { runningSubagents: 2 })
    })
    expect(renders).toBe(2)

    act(() => {
      clearConversationBackgroundActivity('c-noop')
    })
    expect(renders).toBe(3)
    expect(getSessionStore().backgroundActivity['c-noop']).toBeUndefined()
    unmount()
  })

  it('clears cached background activity when a deleted conversation finishes removing', async () => {
    vi.useFakeTimers()
    try {
      reportConversationBackgroundActivity('c-del', { runningSubagents: 1, runningProcesses: 1 })
      expect(getSessionStore().backgroundActivity['c-del']).toBeDefined()

      requestDelete({ id: 'c-del', title: 'Apagar' })
      const remove = vi.fn().mockResolvedValue(undefined)
      confirmDelete(remove)

      // Still inside undo window -> cache not dropped yet
      expect(getSessionStore().backgroundActivity['c-del']).toBeDefined()

      await act(async () => {
        await vi.advanceTimersByTimeAsync(DELETE_UNDO_MS + 50)
      })
      expect(remove).toHaveBeenCalledWith('c-del')
      expect(getSessionStore().backgroundActivity['c-del']).toBeUndefined()
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('useWatchSessionsBackgroundActivity', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    setDocumentHidden(false)
    window.localStorage.clear()
    resetSessionStore()
    clearRunningSubagents()
  })

  afterEach(() => {
    clearRunningSubagents()
    resetSessionStore()
    setDocumentHidden(false)
    window.localStorage.clear()
    vi.useRealTimers()
    vi.restoreAllMocks()
  })

  it('deduplicates polling across simultaneous mounts and cleans up timers on final unmount', async () => {
    let subCalls = 0
    let taskCalls = 0
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        subCalls += 1
        return jsonResponse({ running_subagents: 1, stalled_subagents: 0 })
      }
      if (url.includes('/background-tasks')) {
        taskCalls += 1
        return jsonResponse({ processes: [] })
      }
      return jsonResponse({})
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const mountA = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-1'], { activeConversationId: 'conv-1' }),
    )
    const mountB = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-1', 'conv-1']),
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(subCalls).toBe(1)
    expect(taskCalls).toBe(1)
    expect(resolveSessionActivity('conv-1', 'completed').reason).toBe('1 subagente trabalhando')

    // Unmounting A keeps B polling
    mountA.unmount()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(subCalls).toBe(2)

    // Unmounting B stops all timers completely
    mountB.unmount()
    const subsAfterStop = subCalls
    const tasksAfterStop = taskCalls
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    expect(subCalls).toBe(subsAfterStop)
    expect(taskCalls).toBe(tasksAfterStop)
  })

  it('tracks active subagents and running/starting/queued processes, ignoring exited ones, and turns off when both finish', async () => {
    let runningSubagents = 1
    let stalledSubagents = 1
    let processes: Array<{ pid: number; status: string }> = [
      { pid: 101, status: 'running' },
      { pid: 102, status: 'starting' },
      { pid: 103, status: 'queued' },
      { pid: 104, status: 'exited' },
      { pid: 105, status: 'stopped' },
      { pid: 106, status: 'failed' },
      { pid: 107, status: 'completed' },
    ]
    let taskCalls = 0

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        return jsonResponse({
          running_subagents: runningSubagents,
          stalled_subagents: stalledSubagents,
        })
      }
      if (url.includes('/background-tasks')) {
        taskCalls += 1
        return jsonResponse({ processes })
      }
      return jsonResponse({})
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-bg']),
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    expect(resolveSessionActivity('conv-bg', 'completed')).toEqual({
      state: 'running',
      reason: '2 subagentes e 3 processos em segundo plano',
      hasActivity: true,
      hasBackgroundWork: true,
      runningSubagents: 1,
      stalledSubagents: 1,
      runningProcesses: 3,
    })

    // Because runningProcesses > 0, /background-tasks polls every 6s (faster turn-off)
    runningSubagents = 0
    stalledSubagents = 0
    processes = [
      { pid: 101, status: 'exited' },
      { pid: 102, status: 'stopped' },
    ]

    await act(async () => {
      await vi.advanceTimersByTimeAsync(6_000)
    })

    expect(taskCalls).toBe(2)
    expect(resolveSessionActivity('conv-bg', 'completed')).toEqual({
      state: 'completed',
      reason: null,
      hasActivity: false,
      hasBackgroundWork: false,
      runningSubagents: 0,
      stalledSubagents: 0,
      runningProcesses: 0,
    })

    // Now idle -> /background-tasks slows down to 12s (no call at +6s)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(6_000)
    })
    expect(taskCalls).toBe(2)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(6_000)
    })
    expect(taskCalls).toBe(3)

    unmount()
  })

  it('caps watched conversations to 24 (prioritizing activeConversationId) and limits concurrency to 3', async () => {
    let currentInFlight = 0
    let maxInFlight = 0
    const seenSubagentIds = new Set<string>()
    const pendingResolvers: Array<() => void> = []

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation((input) => {
      const url = typeof input === 'string' ? input : String(input)
      const match = url.match(/\/v1\/conversations\/([^/]+)\/subagents\/mode/)
      if (match) seenSubagentIds.add(decodeURIComponent(match[1]))
      currentInFlight += 1
      maxInFlight = Math.max(maxInFlight, currentInFlight)
      return new Promise<Response>((resolve) => {
        pendingResolvers.push(() => {
          currentInFlight -= 1
          resolve(
            url.includes('/subagents/mode')
              ? jsonResponse({ running_subagents: 0, stalled_subagents: 0 })
              : jsonResponse({ processes: [] }),
          )
        })
      })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const thirtyIds = Array.from({ length: 30 }, (_, idx) => `c-${idx + 1}`)
    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, thirtyIds, { activeConversationId: 'c-30' }),
    )

    // Initial wave respects concurrency cap of 3
    expect(currentInFlight).toBe(3)
    expect(maxInFlight).toBe(3)

    // Drain all 24*2 = 48 initial requests without ever exceeding 3 in-flight
    while (pendingResolvers.length > 0) {
      await act(async () => {
        const batch = pendingResolvers.splice(0, pendingResolvers.length)
        for (const done of batch) done()
        await Promise.resolve()
        await Promise.resolve()
      })
    }

    expect(maxInFlight).toBe(3)
    expect(seenSubagentIds.size).toBe(24)
    expect(seenSubagentIds.has('c-30')).toBe(true)
    expect(seenSubagentIds.has('c-1')).toBe(true)
    expect(seenSubagentIds.has('c-24')).toBe(false)

    unmount()
  })

  it('pauses polling while document.hidden is true and refreshes when visible again with 1.5s throttle', async () => {
    let subCalls = 0
    let runningSubagents = 0
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        subCalls += 1
        return jsonResponse({ running_subagents: runningSubagents, stalled_subagents: 0 })
      }
      return jsonResponse({ processes: [] })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    setDocumentHidden(true)
    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-vis']),
    )

    await act(async () => {
      await vi.advanceTimersByTimeAsync(20_000)
    })
    expect(subCalls).toBe(0)

    // Tab becomes visible -> immediate refresh
    runningSubagents = 2
    await act(async () => {
      setDocumentHidden(false)
      document.dispatchEvent(new Event('visibilitychange'))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(subCalls).toBe(1)
    expect(resolveSessionActivity('conv-vis', 'completed').reason).toBe('2 subagentes trabalhando')

    // Window focus immediately afterwards is throttled (< 1.5s)
    await act(async () => {
      window.dispatchEvent(new Event('focus'))
      await Promise.resolve()
    })
    expect(subCalls).toBe(1)

    // Hide again -> timers stop
    await act(async () => {
      setDocumentHidden(true)
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.advanceTimersByTimeAsync(25_000)
    })
    expect(subCalls).toBe(1)

    // Visible again after > 1.5s -> triggers refresh
    await act(async () => {
      setDocumentHidden(false)
      document.dispatchEvent(new Event('visibilitychange'))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(subCalls).toBe(2)

    unmount()
  })

  it('tolerates transient network failures, resets after 2 consecutive failures, clears on 404, and ignores partial mocks silently', async () => {
    let modeBehavior: 'ok' | 'fail' | '404' = 'ok'
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        if (modeBehavior === 'ok') return jsonResponse({ running_subagents: 2, stalled_subagents: 0 })
        if (modeBehavior === '404') return jsonResponse({ error: { code: 'not_found' } }, 404)
        throw new Error('network down')
      }
      if (url.includes('/background-tasks')) {
        return jsonResponse({ processes: [] })
      }
      return jsonResponse({})
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-err']),
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(resolveSessionActivity('conv-err', 'completed').runningSubagents).toBe(2)

    // 1st transient failure preserves last known state
    modeBehavior = 'fail'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(resolveSessionActivity('conv-err', 'completed').runningSubagents).toBe(2)

    // 2nd consecutive failure resets subagent counts to 0
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(resolveSessionActivity('conv-err', 'completed').runningSubagents).toBe(0)

    // Recover then hit 404 -> removes entry completely
    modeBehavior = 'ok'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(getSessionStore().backgroundActivity['conv-err']?.runningSubagents).toBe(2)

    modeBehavior = '404'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })
    expect(getSessionStore().backgroundActivity['conv-err']).toBeUndefined()
    unmount()

    // Partial mock returning undefined from fetchImpl must not throw or leave unhandled rejections
    const brokenClient = new ApiClient({ fetchImpl: vi.fn<typeof fetch>(), maxAttempts: 1 })
    const broken = renderHook(() =>
      useWatchSessionsBackgroundActivity(brokenClient, ['conv-undefined']),
    )
    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(getSessionStore().backgroundActivity['conv-undefined']).toBeUndefined()
    broken.unmount()
  })

  it('syncs immediately from liveSubagentsStore without double-counting stalled subagents', async () => {
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        return jsonResponse({ running_subagents: 0, stalled_subagents: 0 })
      }
      return jsonResponse({ processes: [] })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-live']),
    )

    await act(async () => {
      await Promise.resolve()
      await Promise.resolve()
    })

    act(() => {
      publishRunningSubagents('conv-live', [
        makeAgentRun({
          agent_id: 'sub-1',
          name: 'Explorer',
          subagent_type: 'explore',
          state: 'running',
          health: 'healthy',
        }),
        makeAgentRun({
          agent_id: 'sub-2',
          name: 'Worker',
          subagent_type: 'general',
          state: 'stalled',
          health: 'stalled',
          stalled: true,
        }),
      ])
    })

    expect(resolveSessionActivity('conv-live', 'completed')).toEqual({
      state: 'running',
      reason: '2 subagentes trabalhando',
      hasActivity: true,
      hasBackgroundWork: true,
      runningSubagents: 1,
      stalledSubagents: 1,
      runningProcesses: 0,
    })

    unmount()
  })
})
