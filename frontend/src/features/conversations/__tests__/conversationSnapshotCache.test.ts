import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiClient, createBrowserApiClient } from '../../../api/client'
import type { Conversation } from '../../../api/conversations'
import type { ConversationActivityEvent } from '../activityTypes'
import {
  clearComposerCatalogCache,
  clearConversationSnapshotCache,
  COMPOSER_CATALOG_CACHE_TTL_MS,
  getCachedConversationSnapshot,
  getCachedCustomAgents,
  getCachedPluginCommands,
  getCachedSkills,
  invalidateConversationSnapshot,
  MAX_CACHED_CONVERSATIONS,
  MAX_CACHED_EVENTS,
  setCachedConversationSnapshot,
  type CachedConversationInput,
} from '../conversationSnapshotCache'

function makeClient(request?: ApiClient['request']): ApiClient {
  return {
    request: request ?? vi.fn(),
  } as unknown as ApiClient
}

function makeConversation(id: string, title = `Conversation ${id}`): Conversation {
  return {
    conversation_id: id,
    title,
    state: 'completed',
    mode: 'chat',
    permission_mode: 'ask_permissions',
    provider: 'openai',
    model_id: 'gpt-5',
    workspace: {
      kind: 'managed',
      path: null,
      folderName: null,
      scope: 'chat',
      projectName: null,
    },
    context_usage: null,
    messages: [
      {
        message_id: `msg-${id}`,
        sequence: 1,
        role: 'user',
        content: `Hello ${id}`,
        status: 'completed',
        retryable: false,
        turn_id: `turn-${id}`,
        attachments: [],
        command: null,
      },
    ],
    turns: [
      {
        turn_id: `turn-${id}`,
        state: 'completed',
        created_at: '2026-12-01T10:00:00Z',
        started_at: '2026-12-01T10:00:00Z',
        finished_at: '2026-12-01T10:00:01Z',
        scheduled_by_schedule_id: null,
        code_mode: null,
      },
    ],
    activities: [],
    activity_cursor: '10',
  }
}

function makeEvent(index: number): ConversationActivityEvent {
  return {
    eventId: `evt-${index}`,
    cursor: String(index),
    type: 'tool.finished',
    kind: 'tool',
    state: 'completed',
    agentId: 'agent:main',
    summary: `Event ${index}`,
    occurredAt: '2026-12-01T10:00:00Z',
  }
}

function makeEntry(
  id: string,
  overrides: Partial<CachedConversationInput> = {},
): CachedConversationInput {
  return {
    conversation: makeConversation(id),
    events: [makeEvent(1)],
    cursor: '10',
    hasOlderActivities: false,
    oldestActivityId: null,
    hasOlderMessages: false,
    oldestMessageSequence: null,
    hasMoreTurns: false,
    oldestTurnCursor: null,
    ...overrides,
  }
}

describe('conversationSnapshotCache', () => {
  afterEach(() => {
    clearConversationSnapshotCache()
    clearComposerCatalogCache()
    vi.useRealTimers()
  })

  it('stores and retrieves snapshots with full pagination metadata', () => {
    const client = makeClient()
    const stored = setCachedConversationSnapshot(
      client,
      'conv-1',
      makeEntry('conv-1', {
        cursor: '88',
        hasOlderActivities: true,
        oldestActivityId: 41,
        hasOlderMessages: true,
        oldestMessageSequence: 12,
        hasMoreTurns: true,
        oldestTurnCursor: 'turn-0',
      }),
    )

    const loaded = getCachedConversationSnapshot(client, 'conv-1')
    expect(loaded).not.toBeNull()
    expect(loaded?.conversation.conversation_id).toBe('conv-1')
    expect(loaded?.cursor).toBe('88')
    expect(loaded?.hasOlderActivities).toBe(true)
    expect(loaded?.oldestActivityId).toBe(41)
    expect(loaded?.hasOlderMessages).toBe(true)
    expect(loaded?.oldestMessageSequence).toBe(12)
    expect(loaded?.hasMoreTurns).toBe(true)
    expect(loaded?.oldestTurnCursor).toBe('turn-0')
    expect(loaded?.cachedAt).toBe(stored.cachedAt)
    expect(typeof loaded?.cachedAt).toBe('number')
  })

  it('enforces LRU eviction above MAX_CACHED_CONVERSATIONS and refreshes recency on read', () => {
    const client = makeClient()
    for (let i = 1; i <= MAX_CACHED_CONVERSATIONS; i += 1) {
      setCachedConversationSnapshot(client, `conv-${i}`, makeEntry(`conv-${i}`))
    }

    // Touch conv-1 so conv-2 becomes the least recently used entry.
    expect(getCachedConversationSnapshot(client, 'conv-1')?.conversation.conversation_id).toBe('conv-1')

    setCachedConversationSnapshot(
      client,
      `conv-${MAX_CACHED_CONVERSATIONS + 1}`,
      makeEntry(`conv-${MAX_CACHED_CONVERSATIONS + 1}`),
    )

    expect(getCachedConversationSnapshot(client, 'conv-2')).toBeNull()
    expect(getCachedConversationSnapshot(client, 'conv-1')).not.toBeNull()
    expect(
      getCachedConversationSnapshot(client, `conv-${MAX_CACHED_CONVERSATIONS + 1}`),
    ).not.toBeNull()

    // Updating an existing entry refreshes its recency without evicting another entry.
    setCachedConversationSnapshot(client, 'conv-3', makeEntry('conv-3', { cursor: '999' }))
    setCachedConversationSnapshot(
      client,
      `conv-${MAX_CACHED_CONVERSATIONS + 2}`,
      makeEntry(`conv-${MAX_CACHED_CONVERSATIONS + 2}`),
    )
    expect(getCachedConversationSnapshot(client, 'conv-4')).toBeNull()
    expect(getCachedConversationSnapshot(client, 'conv-3')?.cursor).toBe('999')
  })

  it('truncates cached events to the most recent MAX_CACHED_EVENTS without mutating input', () => {
    const client = makeClient()
    const total = MAX_CACHED_EVENTS + 75
    const sourceEvents = Array.from({ length: total }, (_, idx) => makeEvent(idx + 1))

    setCachedConversationSnapshot(client, 'conv-heavy', makeEntry('conv-heavy', { events: sourceEvents }))

    const loaded = getCachedConversationSnapshot(client, 'conv-heavy')
    expect(sourceEvents).toHaveLength(total)
    expect(loaded?.events).toHaveLength(MAX_CACHED_EVENTS)
    expect(loaded?.events[0]?.eventId).toBe(`evt-${total - MAX_CACHED_EVENTS + 1}`)
    expect(loaded?.events[MAX_CACHED_EVENTS - 1]?.eventId).toBe(`evt-${total}`)
  })

  it('isolates caches per ApiClient, ignores mismatched ids, and supports invalidation/clearing', () => {
    const clientA = makeClient()
    const clientB = makeClient()

    setCachedConversationSnapshot(clientA, 'conv-1', makeEntry('conv-1'))
    setCachedConversationSnapshot(clientA, 'conv-2', makeEntry('conv-2'))
    setCachedConversationSnapshot(clientB, 'conv-1', makeEntry('conv-1', { cursor: '77' }))

    // Mismatched id must not pollute cache.
    setCachedConversationSnapshot(clientA, 'conv-other', makeEntry('conv-1'))
    expect(getCachedConversationSnapshot(clientA, 'conv-other')).toBeNull()

    expect(getCachedConversationSnapshot(clientA, 'conv-1')?.cursor).toBe('10')
    expect(getCachedConversationSnapshot(clientB, 'conv-1')?.cursor).toBe('77')

    invalidateConversationSnapshot(clientA, 'conv-1')
    expect(getCachedConversationSnapshot(clientA, 'conv-1')).toBeNull()
    expect(getCachedConversationSnapshot(clientA, 'conv-2')).not.toBeNull()
    expect(getCachedConversationSnapshot(clientB, 'conv-1')?.cursor).toBe('77')

    clearConversationSnapshotCache(clientA)
    expect(getCachedConversationSnapshot(clientA, 'conv-2')).toBeNull()
    expect(getCachedConversationSnapshot(clientB, 'conv-1')?.cursor).toBe('77')

    clearConversationSnapshotCache()
    expect(getCachedConversationSnapshot(clientB, 'conv-1')).toBeNull()
  })

  it('caches composer global catalogs per ApiClient for TTL, refreshes after expiry, and does not cache errors', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-01T12:00:00Z'))

    let agentFetchCount = 0
    let commandFetchCount = 0
    let skillFetchCount = 0
    let failFirstAgentFetch = true

    const requestA = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path === '/v1/custom-agents') {
        agentFetchCount += 1
        if (failFirstAgentFetch) {
          failFirstAgentFetch = false
          throw new Error('transient')
        }
        return parse({
          agents: [
            {
              name: `agent-v${agentFetchCount}`,
              description: 'Helper',
              prompt: 'Be helpful',
              provider: null,
              models: [],
              tools: null,
              disallowed_tools: [],
              effort: null,
              permission_mode: null,
              max_turns: null,
              enabled: true,
              updated_at: null,
            },
          ],
        })
      }
      if (path === '/v1/plugins/commands') {
        commandFetchCount += 1
        return parse([
          {
            command_id: `cmd-${commandFetchCount}`,
            slug: 'review',
            plugin_id: 'plug-1',
            description: 'Review code',
            argument_hint: '',
            qualified: false,
          },
        ])
      }
      if (path === '/v1/skills') {
        skillFetchCount += 1
        return parse({
          items: [
            {
              id: `skill-${skillFetchCount}`,
              name: 'Code Review',
              description: 'Reviews diffs',
              version: '1.0.0',
              tags: [],
              source: 'builtin',
              available: true,
            },
          ],
          next_cursor: null,
        })
      }
      return parse({})
    })

    const requestB = vi.fn(async ({ path, parse }: { path: string; parse: (v: unknown) => unknown }) => {
      if (path === '/v1/plugins/commands') {
        return parse([
          {
            command_id: 'cmd-client-b',
            slug: 'other',
            plugin_id: 'plug-b',
            description: 'Other',
            argument_hint: '',
            qualified: false,
          },
        ])
      }
      return parse([])
    })

    const clientA = makeClient(requestA as unknown as ApiClient['request'])
    const clientB = makeClient(requestB as unknown as ApiClient['request'])

    // Failed fetch is not cached.
    await expect(getCachedCustomAgents(clientA)).rejects.toThrow('transient')
    const agents1 = await getCachedCustomAgents(clientA)
    const agents2 = await getCachedCustomAgents(clientA)
    expect(agents1).toHaveLength(1)
    expect(agents1[0]?.name).toBe('agent-v2')
    expect(agents2).toBe(agents1)
    expect(agentFetchCount).toBe(2)

    // Commands and skills are cached within TTL and isolated per ApiClient.
    const cmdsA1 = await getCachedPluginCommands(clientA)
    const cmdsA2 = await getCachedPluginCommands(clientA)
    const cmdsB = await getCachedPluginCommands(clientB)
    expect(cmdsA1).toBe(cmdsA2)
    expect(cmdsA1[0]?.command_id).toBe('cmd-1')
    expect(cmdsB[0]?.command_id).toBe('cmd-client-b')
    expect(commandFetchCount).toBe(1)

    const skills1 = await getCachedSkills(clientA, 100)
    const skills2 = await getCachedSkills(clientA, 100)
    const skillsSmall = await getCachedSkills(clientA, 25)
    expect(skills1).toBe(skills2)
    expect(skillsSmall.items[0]?.id).toBe('skill-2')
    expect(skillFetchCount).toBe(2)

    // Advancing past TTL invalidates cached catalogs.
    vi.advanceTimersByTime(COMPOSER_CATALOG_CACHE_TTL_MS + 1)
    const agentsRefreshed = await getCachedCustomAgents(clientA)
    const cmdsRefreshed = await getCachedPluginCommands(clientA)
    const skillsRefreshed = await getCachedSkills(clientA, 100)
    expect(agentsRefreshed[0]?.name).toBe('agent-v3')
    expect(cmdsRefreshed[0]?.command_id).toBe('cmd-2')
    expect(skillsRefreshed.items[0]?.id).toBe('skill-3')
  })

  it('shares cache scope across createBrowserApiClient() calls while keeping new ApiClient() instances isolated', async () => {
    const fetchMock = vi.fn(async (input: Parameters<typeof fetch>[0]) => {
      const url = typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url
      if (url.includes('/v1/plugins/commands')) {
        return new Response(
          JSON.stringify([
            {
              command_id: 'cmd-shared',
              slug: 'review',
              plugin_id: 'plug-1',
              description: 'Review code',
              argument_hint: '',
              qualified: false,
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify([]), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }) as unknown as typeof fetch

    vi.stubGlobal('fetch', fetchMock)
    try {
      // Simulates ChatPage remounting on tab switch: each mount calls createBrowserApiClient().
      const browserClientMount1 = createBrowserApiClient()
      const browserClientMount2 = createBrowserApiClient()
      expect(browserClientMount1).not.toBe(browserClientMount2)
      expect(browserClientMount1.cacheScope()).toBe(browserClientMount2.cacheScope())

      setCachedConversationSnapshot(
        browserClientMount1,
        'conv-tab-switch',
        makeEntry('conv-tab-switch', { cursor: '42' }),
      )
      expect(getCachedConversationSnapshot(browserClientMount2, 'conv-tab-switch')?.cursor).toBe('42')

      // Composer catalog cache is also shared across remounted browser clients.
      const cmds1 = await getCachedPluginCommands(browserClientMount1)
      const cmds2 = await getCachedPluginCommands(browserClientMount2)
      expect(cmds1).toBe(cmds2)
      expect(fetchMock).toHaveBeenCalledTimes(1)

      // Clearing via one browser client clears the shared scope.
      clearConversationSnapshotCache(browserClientMount2)
      expect(getCachedConversationSnapshot(browserClientMount1, 'conv-tab-switch')).toBeNull()
      clearComposerCatalogCache(browserClientMount2)
      await getCachedPluginCommands(browserClientMount1)
      expect(fetchMock).toHaveBeenCalledTimes(2)

      // Direct `new ApiClient(...)` instances remain isolated from each other and from browser clients.
      const directClientA = new ApiClient({ fetchImpl: fetchMock })
      const directClientB = new ApiClient({ fetchImpl: fetchMock })
      expect(directClientA.cacheScope()).not.toBe(directClientB.cacheScope())
      expect(directClientA.cacheScope()).not.toBe(browserClientMount1.cacheScope())

      setCachedConversationSnapshot(directClientA, 'conv-isolated', makeEntry('conv-isolated', { cursor: '7' }))
      expect(getCachedConversationSnapshot(directClientA, 'conv-isolated')?.cursor).toBe('7')
      expect(getCachedConversationSnapshot(directClientB, 'conv-isolated')).toBeNull()
      expect(getCachedConversationSnapshot(browserClientMount1, 'conv-isolated')).toBeNull()
    } finally {
      vi.unstubAllGlobals()
    }
  })
})
