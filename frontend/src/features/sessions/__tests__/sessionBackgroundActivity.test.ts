import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import type { AgentRunItem } from '../../../api/conversations'
import {
  clearRunningSubagents,
  publishRunningSubagents,
} from '../../conversations/liveSubagentsStore'
import {
  beginConversationLoadPriority,
  clearConversationBackgroundActivity,
  formatSessionActivityReason,
  isLongLivedIdleServiceTask,
  reportConversationBackgroundActivity,
  resolveSessionActivity,
  useWatchSessionsBackgroundActivity,
} from '../sessionBackgroundActivity'
import {
  DELETE_UNDO_MS,
  beginConversationLoadPriority as reExportedBeginLoadPriority,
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
    expect(reExportedBeginLoadPriority).toBe(beginConversationLoadPriority)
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

  it('deduplicates polling across simultaneous mounts, sends include_tails=false, and cleans up timers on final unmount', async () => {
    let subCalls = 0
    let taskCalls = 0
    const taskUrls: string[] = []
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        subCalls += 1
        return jsonResponse({ running_subagents: 1, stalled_subagents: 0 })
      }
      if (url.includes('/background-tasks')) {
        taskCalls += 1
        taskUrls.push(url)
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

    // Subagent poll runs immediately; /background-tasks is deferred by initial 1.5s delay
    expect(subCalls).toBe(1)
    expect(taskCalls).toBe(0)
    expect(resolveSessionActivity('conv-1', 'completed').reason).toBe('1 subagente trabalhando')

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500)
    })
    expect(taskCalls).toBe(1)
    expect(taskUrls[0]).toContain('/v1/conversations/conv-1/background-tasks?include_tails=false')

    // Unmounting A keeps B polling at the 10s subagent interval
    mountA.unmount()
    await act(async () => {
      await vi.advanceTimersByTimeAsync(8_500)
    })
    expect(subCalls).toBe(2)

    // Unmounting B stops all timers completely
    mountB.unmount()
    const subsAfterStop = subCalls
    const tasksAfterStop = taskCalls
    await act(async () => {
      await vi.advanceTimersByTimeAsync(90_000)
    })
    expect(subCalls).toBe(subsAfterStop)
    expect(taskCalls).toBe(tasksAfterStop)
  })

  it('tracks active subagents and running/starting/queued processes with 25s active / 60s idle task polling and include_tails=false', async () => {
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
    const taskUrls: string[] = []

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
        taskUrls.push(url)
        return jsonResponse({ processes })
      }
      return jsonResponse({})
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-bg']),
    )

    // Wait for initial subagents poll (0ms) and initial tasks poll (1.5s)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500)
    })

    expect(taskCalls).toBe(1)
    expect(taskUrls[0]).toContain('include_tails=false')
    expect(resolveSessionActivity('conv-bg', 'completed')).toEqual({
      state: 'running',
      reason: '2 subagentes e 3 processos em segundo plano',
      hasActivity: true,
      hasBackgroundWork: true,
      runningSubagents: 1,
      stalledSubagents: 1,
      runningProcesses: 3,
    })

    // Because runningProcesses > 0, /background-tasks polls every 25s (not before)
    runningSubagents = 0
    stalledSubagents = 0
    processes = [
      { pid: 101, status: 'exited' },
      { pid: 102, status: 'stopped' },
    ]

    await act(async () => {
      await vi.advanceTimersByTimeAsync(24_900)
    })
    expect(taskCalls).toBe(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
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

    // Now idle -> /background-tasks slows down to 60s (no call at +25s or +59.9s)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(59_900)
    })
    expect(taskCalls).toBe(2)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(taskCalls).toBe(3)

    unmount()
  })

  it('caps watched conversations to 24, limits concurrency to 1, and restricts background-tasks polling to top 8 plus active-process tabs', async () => {
    let currentInFlight = 0
    let maxInFlight = 0
    const seenSubagentIds = new Set<string>()
    const seenTaskIds = new Set<string>()
    const pendingResolvers: Array<() => void> = []

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation((input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      const subMatch = url.match(/\/v1\/conversations\/([^/]+)\/subagents\/mode/)
      if (subMatch) seenSubagentIds.add(decodeURIComponent(subMatch[1]))
      const taskMatch = url.match(/\/v1\/conversations\/([^/]+)\/background-tasks/)
      if (taskMatch) {
        expect(url).toContain('include_tails=false')
        seenTaskIds.add(decodeURIComponent(taskMatch[1]))
      }
      currentInFlight += 1
      maxInFlight = Math.max(maxInFlight, currentInFlight)
      return new Promise<Response>((resolve, reject) => {
        let settled = false
        const finish = () => {
          if (settled) return
          settled = true
          currentInFlight -= 1
          resolve(
            url.includes('/subagents/mode')
              ? jsonResponse({ running_subagents: 0, stalled_subagents: 0 })
              : jsonResponse({ processes: [] }),
          )
        }
        init?.signal?.addEventListener(
          'abort',
          () => {
            if (settled) return
            settled = true
            currentInFlight -= 1
            reject(new DOMException('Aborted', 'AbortError'))
          },
          { once: true },
        )
        pendingResolvers.push(finish)
      })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    // Mark conversation c-15 (outside top 8) as already having a running process
    reportConversationBackgroundActivity('c-15', { runningProcesses: 1 })

    const thirtyIds = Array.from({ length: 30 }, (_, idx) => `c-${idx + 1}`)
    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, thirtyIds, { activeConversationId: 'c-30' }),
    )

    // Strict concurrency cap of 1
    expect(currentInFlight).toBe(1)
    expect(maxInFlight).toBe(1)

    // Step through staggered initial schedule (150ms*23 = 3.45s for subagents, 1.5s + 500ms*15 = 9s for c-15 tasks)
    for (let step = 0; step < 48; step += 1) {
      await act(async () => {
        while (pendingResolvers.length > 0) {
          const done = pendingResolvers.shift()!
          done()
          await Promise.resolve()
          await Promise.resolve()
        }
        await vi.advanceTimersByTimeAsync(200)
      })
    }
    await act(async () => {
      for (let settle = 0; settle < 10 && pendingResolvers.length > 0; settle += 1) {
        const done = pendingResolvers.shift()!
        done()
        await vi.advanceTimersByTimeAsync(0)
      }
    })

    expect(maxInFlight).toBe(1)
    expect(seenSubagentIds.size).toBe(24)
    expect(seenSubagentIds.has('c-30')).toBe(true)
    expect(seenSubagentIds.has('c-1')).toBe(true)
    expect(seenSubagentIds.has('c-24')).toBe(false)

    // Only top 8 priority tabs (c-30, c-1..c-7) + c-15 (which had runningProcesses > 0) polled /background-tasks
    expect(seenTaskIds).toEqual(
      new Set(['c-30', 'c-1', 'c-2', 'c-3', 'c-4', 'c-5', 'c-6', 'c-7', 'c-15']),
    )

    unmount()
  })

  it('pauses polling and aborts in-flight background-tasks during beginConversationLoadPriority without counting errors, resuming 350ms after release', async () => {
    let subCalls = 0
    let taskCalls = 0
    let abortedTaskCalls = 0
    let holdSecondTask = false
    let resolveHeldTask: ((res: Response) => void) | null = null

    const fetchImpl = vi.fn<typeof fetch>().mockImplementation((input, init) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        subCalls += 1
        return Promise.resolve(jsonResponse({ running_subagents: 0, stalled_subagents: 0 }))
      }
      if (url.includes('/background-tasks')) {
        taskCalls += 1
        if (holdSecondTask) {
          holdSecondTask = false
          return new Promise<Response>((resolve, reject) => {
            resolveHeldTask = resolve
            init?.signal?.addEventListener(
              'abort',
              () => {
                abortedTaskCalls += 1
                reject(new DOMException('Aborted', 'AbortError'))
              },
              { once: true },
            )
          })
        }
        return Promise.resolve(jsonResponse({ processes: [{ pid: 42, status: 'running' }] }))
      }
      return Promise.resolve(jsonResponse({}))
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-prio']),
    )

    // Initial subagent poll (0ms) + first tasks poll (1.5s) establishes 1 running process
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500)
    })
    expect(taskCalls).toBe(1)
    expect(resolveSessionActivity('conv-prio', 'completed').runningProcesses).toBe(1)

    // Next active tasks poll at +25s starts and stays in-flight
    holdSecondTask = true
    await act(async () => {
      await vi.advanceTimersByTimeAsync(25_000)
    })
    expect(taskCalls).toBe(2)
    expect(resolveHeldTask).not.toBeNull()

    // Two overlapping conversation loads begin (0 -> 1 -> 2)
    let releaseA!: () => void
    let releaseB!: () => void
    await act(async () => {
      releaseA = beginConversationLoadPriority()
      releaseB = beginConversationLoadPriority()
      await Promise.resolve()
      await Promise.resolve()
    })

    // In-flight /background-tasks request was aborted immediately, preserving runningProcesses without error
    expect(abortedTaskCalls).toBe(1)
    expect(resolveSessionActivity('conv-prio', 'completed').runningProcesses).toBe(1)

    const subsPaused = subCalls
    const tasksPaused = taskCalls

    // While paused, advancing time fires ZERO polls
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000)
    })
    expect(subCalls).toBe(subsPaused)
    expect(taskCalls).toBe(tasksPaused)

    // Releasing A twice (idempotent) still leaves B holding priority (count=1)
    await act(async () => {
      releaseA()
      releaseA()
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(subCalls).toBe(subsPaused)
    expect(taskCalls).toBe(tasksPaused)

    // Releasing B (1 -> 0) waits 350ms before resuming
    await act(async () => {
      releaseB()
      await vi.advanceTimersByTimeAsync(349)
    })
    expect(subCalls).toBe(subsPaused)
    expect(taskCalls).toBe(tasksPaused)

    // At 350ms, polling resumes and re-runs both due subagents and the aborted tasks poll
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1)
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(subCalls).toBe(subsPaused + 1)
    expect(taskCalls).toBe(tasksPaused + 1)
    expect(resolveSessionActivity('conv-prio', 'completed').runningProcesses).toBe(1)

    unmount()
  })

  it('staggers subagents on window focus/visibility with 8s throttle and never bursts background-tasks', async () => {
    const subOrder: Array<{ id: string; at: number }> = []
    let taskCalls = 0
    const startTime = Date.now()
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      const subMatch = url.match(/\/v1\/conversations\/([^/]+)\/subagents\/mode/)
      if (subMatch) {
        subOrder.push({ id: decodeURIComponent(subMatch[1]), at: Date.now() - startTime })
        return jsonResponse({ running_subagents: 1, stalled_subagents: 0 })
      }
      if (url.includes('/background-tasks')) {
        taskCalls += 1
        return jsonResponse({ processes: [] })
      }
      return jsonResponse({})
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    setDocumentHidden(true)
    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-b', 'conv-c'], {
        activeConversationId: 'conv-a',
      }),
    )

    // Hidden -> zero calls
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(subOrder).toHaveLength(0)
    expect(taskCalls).toBe(0)

    // Become visible -> conv-a fires at +0ms, conv-b at +250ms, conv-c at +500ms; tasks do NOT burst
    await act(async () => {
      setDocumentHidden(false)
      document.dispatchEvent(new Event('visibilitychange'))
      await Promise.resolve()
      await Promise.resolve()
    })
    // Wait until initial tasksNextAt (which was scheduled at mount+1.5s..2.5s and now past due) vs focus:
    // Let's verify a clean focus refresh AFTER initial polls settle below!
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_000)
    })
    expect(subOrder.map((item) => item.id)).toEqual(['conv-a', 'conv-b', 'conv-c'])
    const tasksAfterInitial = taskCalls

    // Window focus within 8s throttle does nothing
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
      window.dispatchEvent(new Event('focus'))
      await Promise.resolve()
      await Promise.resolve()
    })
    expect(subOrder).toHaveLength(3)

    // Advance past 8s throttle (still well below 60s idle task interval) and trigger focus
    subOrder.length = 0
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_100)
      window.dispatchEvent(new Event('focus'))
      await Promise.resolve()
      await Promise.resolve()
    })
    // Immediately at focus: only conv-a fired (stagger 0ms); conv-b (+250ms) and conv-c (+500ms) wait
    expect(subOrder.map((item) => item.id)).toEqual(['conv-a'])
    expect(taskCalls).toBe(tasksAfterInitial)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })
    expect(subOrder.map((item) => item.id)).toEqual(['conv-a', 'conv-b'])
    expect(taskCalls).toBe(tasksAfterInitial)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(250)
    })
    expect(subOrder.map((item) => item.id)).toEqual(['conv-a', 'conv-b', 'conv-c'])
    // Tasks were NOT reset by window focus
    expect(taskCalls).toBe(tasksAfterInitial)

    // Hide again -> timers stop completely
    const subsBeforeHide = subOrder.length
    await act(async () => {
      setDocumentHidden(true)
      document.dispatchEvent(new Event('visibilitychange'))
      await vi.advanceTimersByTimeAsync(25_000)
    })
    expect(subOrder.length).toBe(subsBeforeHide)

    unmount()
  })

  it('tolerates transient network failures, resets after 2 consecutive failures, applies 120s backoff on 404/410, and ignores partial mocks silently', async () => {
    let modeBehavior: 'ok' | 'fail' | '404' | '410' = 'ok'
    let subCalls = 0
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        subCalls += 1
        if (modeBehavior === 'ok') return jsonResponse({ running_subagents: 2, stalled_subagents: 0 })
        if (modeBehavior === '404') return jsonResponse({ error: { code: 'not_found' } }, 404)
        if (modeBehavior === '410') return jsonResponse({ error: { code: 'gone' } }, 410)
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
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(resolveSessionActivity('conv-err', 'completed').runningSubagents).toBe(2)

    // 2nd consecutive failure resets subagent counts to 0
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(resolveSessionActivity('conv-err', 'completed').runningSubagents).toBe(0)

    // Recover then hit 404 -> removes entry completely and backs off for 120s
    modeBehavior = 'ok'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(getSessionStore().backgroundActivity['conv-err']?.runningSubagents).toBe(2)

    modeBehavior = '404'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(getSessionStore().backgroundActivity['conv-err']).toBeUndefined()
    const callsAfter404 = subCalls

    // Must stay silent for 119.9s (even if window focus fires during backoff)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000)
      window.dispatchEvent(new Event('focus'))
      await vi.advanceTimersByTimeAsync(59_900)
    })
    expect(subCalls).toBe(callsAfter404)

    // At 120s backoff expiry, retries once (now returning 410 -> another 120s backoff)
    modeBehavior = '410'
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(subCalls).toBe(callsAfter404 + 1)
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

  it('ignores long-lived idle service tasks during polling while still counting real active jobs', async () => {
    let processes: Array<Record<string, unknown>> = [
      { pid: 201, status: 'running', command: 'ssh -fNL 5900:127.0.0.1:5900 user@example.org' },
      { pid: 202, status: 'running', command: 'websockify --web /usr/share/novnc 6080 localhost:5900' },
      { pid: 203, status: 'running', command: 'npx vite --port 5173' },
      { pid: 204, status: 'running', kind: 'preview', command: 'node server.mjs' },
      { pid: 205, status: 'running', url: 'http://127.0.0.1:3000', command: 'node app.mjs' },
    ]
    let taskCalls = 0
    const fetchImpl = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : String(input)
      if (url.includes('/subagents/mode')) {
        return jsonResponse({ running_subagents: 0, stalled_subagents: 0 })
      }
      if (url.includes('/background-tasks')) {
        taskCalls += 1
        return jsonResponse({ processes })
      }
      return jsonResponse({})
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    const { unmount } = renderHook(() =>
      useWatchSessionsBackgroundActivity(client, ['conv-svc']),
    )

    // Initial tasks poll fires at 1.5s -> all 5 running processes are idle services -> dot stays off
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1_500)
    })
    expect(taskCalls).toBe(1)
    expect(resolveSessionActivity('conv-svc', 'completed')).toEqual({
      state: 'completed',
      reason: null,
      hasActivity: false,
      hasBackgroundWork: false,
      runningSubagents: 0,
      stalledSubagents: 0,
      runningProcesses: 0,
    })

    // Since no real process is active, tasks stay on the 60s idle interval (no poll at +25s)
    processes = [
      { pid: 201, status: 'running', command: 'ssh -N -L 8080:127.0.0.1:80 user@example.org' },
      { pid: 202, status: 'running', command: 'uvicorn app.main:app --port 8000' },
      { pid: 203, status: 'running', command: 'npm run dev' },
      { pid: 301, status: 'running', command: 'pytest tests/unit/' },
      { pid: 302, status: 'running', command: 'ffmpeg -i input.mp4 output.mp4' },
      { pid: 303, status: 'running', command: 'ssh host "ls -la"' },
      { pid: 304, status: 'running', command: 'node script.mjs' },
      { pid: 305, status: 'exited', command: 'vitest run' },
    ]
    await act(async () => {
      await vi.advanceTimersByTimeAsync(25_000)
    })
    expect(taskCalls).toBe(1)

    // At +60s total, poller sees 4 real active jobs and ignores the 3 idle services + 1 exited job
    await act(async () => {
      await vi.advanceTimersByTimeAsync(35_000)
    })
    expect(taskCalls).toBe(2)
    expect(resolveSessionActivity('conv-svc', 'completed')).toEqual({
      state: 'running',
      reason: '4 processos em segundo plano',
      hasActivity: true,
      hasBackgroundWork: true,
      runningSubagents: 0,
      stalledSubagents: 0,
      runningProcesses: 4,
    })

    unmount()
  })
})

describe('isLongLivedIdleServiceTask', () => {
  it('identifies preview tasks and tasks exposing a non-empty URL', () => {
    expect(isLongLivedIdleServiceTask({ kind: 'preview', command: 'node custom.mjs' })).toBe(true)
    expect(isLongLivedIdleServiceTask({ kind: ' PREVIEW ', command: '' })).toBe(true)
    expect(isLongLivedIdleServiceTask({ url: 'http://127.0.0.1:5173', command: 'node custom.mjs' })).toBe(true)
    expect(isLongLivedIdleServiceTask({ url: '   ', command: 'node script.mjs' })).toBe(false)
    expect(isLongLivedIdleServiceTask(null)).toBe(false)
    expect(isLongLivedIdleServiceTask(undefined)).toBe(false)
    expect(isLongLivedIdleServiceTask({})).toBe(false)
  })

  it('identifies SSH / autossh tunnels without flagging plain remote commands', () => {
    const tunnelCommands = [
      'ssh -N -L 8080:127.0.0.1:80 user@example.org',
      'ssh.exe -R 9000:localhost:3000 user@example.org',
      'C:\\OpenSSH\\ssh.exe -D 1080 user@example.org',
      'ssh -NL 5900:127.0.0.1:5900 user@example.org',
      'ssh -fN -L 5900:localhost:5900 host',
      'ssh -NfL 8080:localhost:80 host',
      'ssh -CNL 5900:127.0.0.1:5900 host',
      'ssh -i /keys/id_ed25519 -p 2222 -o ServerAliveInterval=30 -N user@example.org',
      'ssh -L8080:127.0.0.1:80 user@example.org',
      'autossh -M 0 -N -L 5432:127.0.0.1:5432 user@example.org',
      'cmd /c "ssh.exe -fNL 6080:127.0.0.1:6080 host"',
    ]
    for (const command of tunnelCommands) {
      expect(isLongLivedIdleServiceTask({ command }), command).toBe(true)
    }

    const nonTunnelSshCommands = [
      'ssh host "ls"',
      'ssh user@example.org "ls -la -N -L"',
      'ssh host ls -R /tmp',
      'ssh -i /keys/id_NL.pem user@example.org "uptime"',
      'ssh -iNL.pem user@example.org "echo ok"',
      'ssh -o BatchMode=yes -p 2222 user@example.org "pytest --watch"',
      'autossh -M 0 user@example.org "echo hello"',
    ]
    for (const command of nonTunnelSshCommands) {
      expect(isLongLivedIdleServiceTask({ command }), command).toBe(false)
    }
  })

  it('identifies remote display, VNC, and external tunnel processes', () => {
    const positiveCommands = [
      'websockify --web /usr/share/novnc 6080 localhost:5900',
      'python -m websockify 6080 localhost:5900',
      'novnc --listen 6080',
      '/usr/share/novnc/utils/novnc_proxy --vnc localhost:5900',
      'x11vnc -display :0 -forever',
      'vncserver :1',
      'tigervnc :1',
      'Xtigervnc :1 -geometry 1280x720',
      'Xvfb :99 -screen 0 1280x720x24',
      'sshuttle -r user@example.org 10.0.0.0/8',
      'cloudflared tunnel --url http://localhost:3000',
      'cloudflared --no-autoupdate --loglevel info tunnel run demo',
      'ngrok http 8000',
      'localtunnel --port 3000',
      'npx -y localtunnel --port 3000',
      'lt --port 3000',
      'npx lt --port=3000',
      'chisel client https://tunnel.example.org R:8000:localhost:8000',
      'frpc -c frpc.toml',
    ]
    for (const command of positiveCommands) {
      expect(isLongLivedIdleServiceTask({ command }), command).toBe(true)
    }

    const negativeCommands = [
      'cloudflared --version',
      'cloudflared update',
      'ngrok --version',
      'lt --help',
      'xvfb-run pytest tests/e2e/',
    ]
    for (const command of negativeCommands) {
      expect(isLongLivedIdleServiceTask({ command }), command).toBe(false)
    }
  })

  it('identifies local servers and continuous watchers while rejecting one-shot jobs', () => {
    const positiveCommands = [
      'uvicorn app.main:app --host 127.0.0.1 --port 8000',
      'py -m uvicorn app.main:app --reload',
      'nohup env PORT=8000 gunicorn -w 4 app:app',
      'nodemon server.js',
      'npx nodemon src/index.ts',
      'python -m http.server 8000',
      'py -3 -m http.server --bind 127.0.0.1 8080',
      'live-server --port=8080',
      'npx live-server',
      'storybook dev -p 6006',
      'npx storybook dev -p 6006',
      'flask run --port 5000',
      'python -m flask --app app.py run',
      'python manage.py runserver 0.0.0.0:8000',
      'py backend/manage.py runserver',
      'php -S 127.0.0.1:8000 -t public',
      'next dev -p 3000',
      'npx next dev',
      'vite',
      'vite --port 5173',
      'vite --host 0.0.0.0 --port 5173',
      'vite preview --port 4173',
      'npx vite --port 5173',
      'node node_modules/vite/bin/vite.js --port 5173',
      'npm run dev',
      'npm start',
      'npm --prefix frontend run preview',
      'pnpm dev',
      'pnpm run serve',
      'yarn dev',
      'yarn run start',
      'bun dev',
      'bun run preview',
      'bash -lc "cd frontend && npm run dev"',
      'vitest --watch',
      'tsc --watch',
      'esbuild src/index.ts --bundle --watch',
      'tail -f /var/log/app.log',
      'tail -n 100 -f server.log',
      'tail -F server.log',
      'Get-Content app.log -Wait',
      'powershell -NoProfile -Command "Get-Content ./server.log -Tail 20 -Wait"',
    ]
    for (const command of positiveCommands) {
      expect(isLongLivedIdleServiceTask({ command }), command).toBe(true)
    }

    const antiFalsePositiveCommands = [
      'ssh host "ls"',
      'vite build',
      'npx vite build',
      'vite --host 0.0.0.0 build',
      'vite optimize',
      'vite --version',
      'npm run build',
      'npm --prefix frontend run build',
      'pnpm build',
      'yarn build',
      'bun run build',
      'pytest',
      'pytest tests/unit/test_uvicorn.py',
      'vitest',
      'vitest run',
      'vitest --watch=false',
      'ffmpeg -i input.mp4 -c:v libx264 output.mp4',
      'py -c "import time; time.sleep(60)"',
      'py -c "print(\'--watch\')"',
      'node script.mjs',
      'tail -n 50 app.log',
      'Get-Content app.log -Tail 20',
      'storybook build',
      'next build',
      'flask db upgrade',
      'python manage.py migrate',
      'php artisan test',
    ]
    for (const command of antiFalsePositiveCommands) {
      expect(isLongLivedIdleServiceTask({ command }), command).toBe(false)
    }
  })
})
