import type { MessageAttachment } from '../../api/conversations'
import type { ActivityGroup, ConversationActivityEvent } from './activityTypes'
import {
  applyEventToGroup,
  codeModeRunGroup,
  codeModeRunKey,
  computeSettledEventIds,
  computeSubagentDelegationStatus,
  createSubagentSpawnPlaceholderEvent,
  extractQueuedInputAttachments,
  extractSubagentSpawnTarget,
  goalChipLabel,
  groupLabel,
  groupingKey,
  isCodeModeEvent,
  isFriendQueuedInputEvent,
  isGoalChipEvent,
  isMergeEvent,
  isPipelineRunEvent,
  isRenderable,
  isSubagentCoordinationOrWaitEvent,
  isSubagentDelegationFailed,
  isUserQueuedInputEvent,
  isVerifierEvent,
  isWaitingModelEvent,
  normalizeGeneratingArgumentsEvent,
} from './activitySummary'

export interface TimelineThought {
  id: string
  turnId: string
  content: string
  status: 'streaming' | 'completed'
  startedAt?: string
  endedAt?: string
  durationMs?: number
}

export type TimelineToolCall = ConversationActivityEvent
export type TimelineTextItem = { id: string; kind: 'text'; content: string }
export type TimelineActivityItem = {
  id: string
  kind: 'activity'
  group: ActivityGroup
  toolCall?: TimelineToolCall
  event?: TimelineToolCall
}
export type TimelineThoughtItem = {
  id: string
  kind: 'thought'
  thought: TimelineThought
  group: ActivityGroup
}
export type TimelineUserMessageItem = {
  id: string
  kind: 'user_message'
  content: string
  attachments: MessageAttachment[]
  queueId?: string
  occurredAt?: string
}
export type TimelineItem =
  | TimelineTextItem
  | TimelineActivityItem
  | TimelineThoughtItem
  | TimelineUserMessageItem
export type TurnTimelineItem = TimelineItem

const TERMINAL_TURN_EVENT_TYPES = new Set([
  'turn.completed',
  'TURN_COMPLETED',
  'turn.failed',
  'TURN_FAILED',
  'turn.cancelled',
  'TURN_CANCELLED',
  'execution.canceled',
  'EXECUTION_CANCELED',
  'code_mode.completed',
  'code_mode.completed_with_caveats',
  'code_mode.blocked',
])

/**
 * Backfills missing target metadata (`path`, `filePath`, `command`, `description`,
 * `toolName`, `agentName`, `parentAgentId`) on `tool.finished` / `tool.completed` /
 * `tool.failed` events from their corresponding `tool.started` event before the
 * started event is collapsed away.
 */
function extractUnchangedPathFromSummary(summary: string | undefined): string {
  if (!summary) return ''
  const match = summary.match(/^Arquivo inalterado:\s*(.+)$/i)
  return match ? match[1].trim() : ''
}

export function enrichEventsWithStartedMetadata(
  events: ConversationActivityEvent[],
): ConversationActivityEvent[] {
  const openByScope = new Map<string, ConversationActivityEvent[]>()
  const lastReadPathByScope = new Map<string, string>()
  let mutated = false

  const next = events.map((rawEvent) => {
    const event = normalizeGeneratingArgumentsEvent(rawEvent)
    if (event !== rawEvent) {
      mutated = true
    }
    const scope = `${event.agentId}:${event.turnId ?? ''}`
    const explicitReadPath =
      event.toolName === 'read_file'
        ? event.path || event.filePath || extractUnchangedPathFromSummary(event.summary)
        : ''
    if (explicitReadPath) {
      lastReadPathByScope.set(scope, explicitReadPath)
    }

    if (event.type === 'tool.started' || event.type === 'tool.progressed') {
      const list = openByScope.get(scope) ?? []
      const priorMatch =
        list.length > 0
          ? (event.invocationId
              ? list.find((item) => item.invocationId === event.invocationId)
              : undefined) ??
            (event.type === 'tool.started'
              ? [...list]
                  .reverse()
                  .find(
                    (item) =>
                      item.type === 'tool.progressed' &&
                      (!event.toolName || !item.toolName || item.toolName === event.toolName),
                  )
              : undefined)
          : undefined
      const nextOriginEventId = event.originEventId || priorMatch?.originEventId || priorMatch?.eventId
      const enrichedEvent =
        nextOriginEventId && nextOriginEventId !== event.originEventId
          ? ((mutated = true), { ...event, originEventId: nextOriginEventId })
          : event
      list.push(enrichedEvent)
      openByScope.set(scope, list)
      return enrichedEvent
    }
    if (
      event.type === 'tool.finished' ||
      event.type === 'tool.completed' ||
      event.type === 'tool.failed'
    ) {
      const list = openByScope.get(scope)
      const match =
        list && list.length > 0
          ? (event.invocationId
              ? list.find((item) => item.invocationId === event.invocationId)
              : undefined) ??
            (event.toolName
              ? [...list].reverse().find((item) => item.toolName === event.toolName)
              : undefined) ??
            list[list.length - 1]
          : undefined

      if (list && match) {
        const matchOrigin = match.originEventId ?? match.eventId
        openByScope.set(
          scope,
          list.filter(
            (item) =>
              item !== match &&
              (event.invocationId ? item.invocationId !== event.invocationId : (item.originEventId ?? item.eventId) !== matchOrigin),
          ),
        )
      }

      const fallbackReadPath =
        event.toolName === 'read_file'
          ? explicitReadPath || lastReadPathByScope.get(scope) || ''
          : ''

      const nextPath = event.path || event.filePath || match?.path || match?.filePath || fallbackReadPath
      const nextFilePath = event.filePath || event.path || match?.filePath || match?.path || fallbackReadPath
      const nextCommand = event.command || match?.command
      const nextDescription = event.description || match?.description
      const nextToolName = event.toolName || match?.toolName
      const nextToolKind = event.toolKind || match?.toolKind
      const nextAgentName = event.agentName || match?.agentName
      const nextParentAgentId = event.parentAgentId || match?.parentAgentId
      const nextOriginEventId = event.originEventId || match?.originEventId || match?.eventId

      if (nextToolName === 'read_file' && (nextPath || nextFilePath)) {
        lastReadPathByScope.set(scope, (nextPath || nextFilePath) as string)
      }

      const needsPatch =
        Boolean(nextPath && nextPath !== event.path) ||
        Boolean(nextFilePath && nextFilePath !== event.filePath) ||
        Boolean(nextCommand && nextCommand !== event.command) ||
        Boolean(nextDescription && nextDescription !== event.description) ||
        Boolean(nextToolName && nextToolName !== event.toolName) ||
        Boolean(nextToolKind && nextToolKind !== event.toolKind) ||
        Boolean(nextAgentName && nextAgentName !== event.agentName) ||
        Boolean(nextParentAgentId && nextParentAgentId !== event.parentAgentId) ||
        Boolean(nextOriginEventId && nextOriginEventId !== event.originEventId)

      if (!needsPatch) return event
      mutated = true
      return {
        ...event,
        ...(nextPath ? { path: nextPath } : {}),
        ...(nextFilePath ? { filePath: nextFilePath } : {}),
        ...(nextCommand ? { command: nextCommand } : {}),
        ...(nextDescription ? { description: nextDescription } : {}),
        ...(nextToolName ? { toolName: nextToolName } : {}),
        ...(nextToolKind ? { toolKind: nextToolKind } : {}),
        ...(nextAgentName ? { agentName: nextAgentName } : {}),
        ...(nextParentAgentId ? { parentAgentId: nextParentAgentId } : {}),
        ...(nextOriginEventId ? { originEventId: nextOriginEventId } : {}),
      }
    }
    return event
  })

  return mutated ? next : events
}

/**
 * The turn a message belongs to, found through the message's own delta or
 * completed event — the public API has no direct message→turn field.
 */
export function resolveTurnId(events: ConversationActivityEvent[], messageId: string): string | null {
  const owner = events.find(
    (event) =>
      (event.kind === 'message' || event.type === 'agent.thought_delta' || event.type === 'AGENT_THOUGHT_DELTA') &&
      event.messageId === messageId &&
      event.turnId,
  )
  return owner?.turnId ?? null
}

function extractThoughtDelta(event: ConversationActivityEvent): string {
  const detail = event.detail && event.detail !== 'Pensando' ? event.detail : undefined
  const raw =
    event.payload?.delta ??
    event.delta ??
    event.content ??
    event.payload?.content ??
    detail ??
    ''
  return String(raw ?? '')
}

function computeDurationMs(startedAt?: string, endedAt?: string): number | undefined {
  if (!startedAt || !endedAt) return undefined
  const startMs = Date.parse(startedAt)
  const endMs = Date.parse(endedAt)
  if (!Number.isFinite(startMs) || !Number.isFinite(endMs)) return undefined
  return Math.max(0, endMs - startMs)
}

export type BuildTurnTimelineOptions = {
  turnId?: string
  messageId?: string
  completeContent?: string
  turnCompleted?: boolean
}

function settleEventForCompletedTurn(event: ConversationActivityEvent): ConversationActivityEvent {
  const isRunningState =
    event.state === 'waiting_tool' ||
    event.state === 'working' ||
    event.state === 'waiting_agent' ||
    event.state === 'retrying'
  const isRunningStatus =
    event.status === 'running' ||
    event.status === 'in_progress' ||
    event.status === 'started'
  const hasTransientPrefix = typeof event.summary === 'string' && /^Executando:\s*/i.test(event.summary)

  if (!isRunningState && !isRunningStatus && !hasTransientPrefix) {
    return event
  }

  return {
    ...event,
    ...(isRunningState ? { state: 'completed' as const } : {}),
    ...(isRunningStatus || isRunningState ? { status: 'succeeded' as const } : {}),
    ...(typeof event.summary === 'string'
      ? { summary: event.summary.replace(/^Executando:\s*/i, '') }
      : {}),
  }
}

/**
 * One assistant turn folded into the order it actually happened: narration
 * text broken wherever a tool or agent event landed, instead of prose
 * followed by a replayed report. Reuses the same grouping rules as
 * `summarizeActivities` so one continuous tool sequence still collapses into
 * one card — just interrupted by whatever text fell between it.
 */
export function buildTurnTimeline(
  events: ConversationActivityEvent[],
  turnIdOrOptions?: string | boolean | BuildTurnTimelineOptions,
  messageIdOrCompleted?: string | boolean,
  completeContentOrCompleted: string | boolean = '',
  turnCompletedArg = false,
): TurnTimelineItem[] {
  let turnId = ''
  let messageId = ''
  let completeContent = ''
  let explicitTurnCompleted = turnCompletedArg

  if (typeof turnIdOrOptions === 'boolean') {
    explicitTurnCompleted = turnIdOrOptions
    turnId = events.find((e) => e.turnId)?.turnId ?? ''
  } else if (typeof turnIdOrOptions === 'object' && turnIdOrOptions !== null) {
    turnId = turnIdOrOptions.turnId ?? events.find((e) => e.turnId)?.turnId ?? ''
    messageId = turnIdOrOptions.messageId ?? ''
    completeContent = turnIdOrOptions.completeContent ?? ''
    explicitTurnCompleted = Boolean(turnIdOrOptions.turnCompleted)
  } else {
    turnId = turnIdOrOptions ?? events.find((e) => e.turnId)?.turnId ?? ''
    if (typeof messageIdOrCompleted === 'boolean') {
      explicitTurnCompleted = messageIdOrCompleted
    } else {
      messageId = messageIdOrCompleted ?? ''
    }
    if (typeof completeContentOrCompleted === 'boolean') {
      explicitTurnCompleted = completeContentOrCompleted
    } else {
      completeContent = completeContentOrCompleted
    }
  }

  const hasAnyTurnId = events.some((event) => Boolean(event.turnId))
  const rawTurnEvents = turnId && hasAnyTurnId
    ? events.filter((event) => event.turnId === turnId)
    : events
  const turnEvents = enrichEventsWithStartedMetadata(rawTurnEvents)
  const firstCodeEvent = turnEvents.find((event) => isCodeModeEvent(event) && event.type !== 'code_mode.unverified')
  const hasTerminalTurnEvent = turnEvents.some(
    (event) => !event.parentAgentId && TERMINAL_TURN_EVENT_TYPES.has(event.type),
  )
  const isTurnCompleted = explicitTurnCompleted || hasTerminalTurnEvent
  const settled = computeSettledEventIds(turnEvents, isTurnCompleted, { keepOpenToolProgress: true })
  const subagentDelegationStatus = computeSubagentDelegationStatus(turnEvents)

  const primaryAgentId =
    turnEvents.find(
      (event) => !event.parentAgentId && event.type !== 'agent.created' && event.agentId,
    )?.agentId ??
    turnEvents.find((event) => Boolean(event.parentAgentId))?.parentAgentId ??
    undefined

  const isSubagentEvent = (event: ConversationActivityEvent): boolean => {
    if (event.parentAgentId) return true
    return Boolean(primaryAgentId && event.agentId && event.agentId !== primaryAgentId && event.type !== 'agent.created')
  }

  const items: TurnTimelineItem[] = []
  let textBuffer = ''
  let textId = ''
  let textSegmentId: string | undefined = undefined
  let hasStableSegments = false
  let group: ActivityGroup | null = null
  let thoughtBuffer: {
    id: string
    turnId: string
    content: string
    startedAt?: string
    endedAt?: string
    agentId: string
    agentName?: string
  } | null = null
  const renderedCodeRuns = new Set<string>()
  const verifierItems = new Map<string, TimelineActivityItem>()
  const pipelineItems = new Map<string, TimelineActivityItem>()
  const mergeItems = new Map<string, TimelineActivityItem>()
  const subagentWaveItems = new Map<string, TimelineActivityItem>()
  const settledWaveSubagents = new Set<string>()

  const isWaveItemSettled = (waveItem: TimelineActivityItem): boolean => {
    const group = waveItem.group
    if (
      (group.agentId && settledWaveSubagents.has(group.agentId)) ||
      (group.agentName && settledWaveSubagents.has(group.agentName))
    ) {
      return true
    }
    const realTools = group.events.filter((ev) => ev.kind === 'tool' && !isWaitingModelEvent(ev))
    if (realTools.length === 0) return false
    return group.events.every(
      (ev) =>
        (ev.state === 'completed' || ev.state === 'failed' || ev.state === 'cancelled') &&
        ev.status !== 'running' &&
        ev.status !== 'in_progress' &&
        ev.status !== 'started',
    )
  }

  const flushGroup = () => {
    if (!group) return
    const firstEvent = group.events[0]
    const latestTool = [...group.events].reverse().find((ev) => ev.kind === 'tool') ?? firstEvent
    items.push({
      id: `activity:${group.id}:${firstEvent.originEventId ?? firstEvent.eventId}`,
      kind: 'activity',
      group,
      ...(group.kind === 'tool' && latestTool ? { toolCall: latestTool, event: latestTool } : {}),
    })
    group = null
  }
  const flushText = () => {
    if (!textBuffer) return
    items.push({ id: textId, kind: 'text', content: textBuffer })
    textBuffer = ''
    textId = ''
    textSegmentId = undefined
  }
  const flushThought = (completed: boolean, nextEventOccurredAt?: string) => {
    if (!thoughtBuffer) return
    const status: 'streaming' | 'completed' = completed ? 'completed' : 'streaming'
    const rawEndedAt =
      thoughtBuffer.endedAt && thoughtBuffer.endedAt !== thoughtBuffer.startedAt
        ? thoughtBuffer.endedAt
        : nextEventOccurredAt ?? thoughtBuffer.endedAt ?? thoughtBuffer.startedAt
    const endedAt = completed ? rawEndedAt : thoughtBuffer.endedAt
    const durationMs = completed ? computeDurationMs(thoughtBuffer.startedAt, endedAt) : undefined
    const thought: TimelineThought = {
      id: thoughtBuffer.id,
      turnId: thoughtBuffer.turnId,
      content: thoughtBuffer.content,
      status,
      ...(thoughtBuffer.startedAt ? { startedAt: thoughtBuffer.startedAt } : {}),
      ...(endedAt ? { endedAt } : {}),
      ...(durationMs !== undefined ? { durationMs } : {}),
    }
    items.push({
      id: thought.id,
      kind: 'thought',
      thought,
      group: {
        id: thought.id,
        kind: 'lifecycle',
        state: status === 'completed' ? 'completed' : 'working',
        label: 'Pensando',
        count: 1,
        events: [],
        agentId: thoughtBuffer.agentId,
        agentName: thoughtBuffer.agentName,
        failed: false,
      },
    })
    thoughtBuffer = null
  }

  for (const rawEvent of turnEvents) {
    const event = isTurnCompleted ? settleEventForCompletedTurn(rawEvent) : rawEvent
    if (
      event.type === 'delegation.failed' ||
      event.type === 'DELEGATION_FAILED' ||
      event.type === 'delegation.completed' ||
      event.type === 'DELEGATION_COMPLETED' ||
      event.type === 'agent.message_received' ||
      event.type === 'AGENT_MESSAGE_RECEIVED' ||
      (TERMINAL_TURN_EVENT_TYPES.has(event.type) &&
        Boolean(event.parentAgentId || event.payload?.parent_agent_id))
    ) {
      for (const candidate of [
        event.agentId,
        event.agentName,
        event.label,
        event.payload?.from_agent_id,
        event.payload?.agent_id,
        event.payload?.agent_name,
        event.payload?.sender_name,
      ]) {
        if (typeof candidate === 'string' && candidate.trim()) {
          settledWaveSubagents.add(candidate.trim())
        }
      }
    } else if (
      (event.type === 'tool.finished' ||
        event.type === 'tool.completed' ||
        event.type === 'tool.failed') &&
      typeof event.payload?.agent_id === 'string' &&
      event.payload.agent_id.trim()
    ) {
      const isFailed =
        event.type === 'tool.failed' ||
        event.status === 'failed' ||
        event.state === 'failed' ||
        Boolean(event.errorCode) ||
        event.payload?.status === 'failed' ||
        event.payload?.state === 'failed'
      const isStillRunning =
        !isFailed &&
        (event.payload?.status === 'running' ||
          event.payload?.state === 'running' ||
          event.payload?.run_in_background === true ||
          event.payload?.background === true)
      if (!isStillRunning) {
        settledWaveSubagents.add(event.payload.agent_id.trim())
        if (typeof event.payload.agent_name === 'string' && event.payload.agent_name.trim()) {
          settledWaveSubagents.add(event.payload.agent_name.trim())
        }
      }
    }
    if (event.type === 'agent.thought_delta' || event.type === 'AGENT_THOUGHT_DELTA') {
      flushGroup()
      flushText()
      if (
        !isSubagentEvent(event) &&
        subagentWaveItems.size > 0 &&
        [...subagentWaveItems.values()].every(isWaveItemSettled)
      ) {
        subagentWaveItems.clear()
        settledWaveSubagents.clear()
      }
      if (thoughtBuffer && thoughtBuffer.agentId !== event.agentId) {
        flushThought(true, event.occurredAt)
      }
      const deltaText = extractThoughtDelta(event)
      if (!thoughtBuffer) {
        thoughtBuffer = {
          id: `thought:${event.originEventId ?? event.eventId}`,
          turnId: event.turnId ?? turnId,
          content: deltaText,
          startedAt: event.occurredAt,
          endedAt: event.endedAt ?? event.occurredAt,
          agentId: event.agentId,
          agentName: event.agentName,
        }
      } else {
        thoughtBuffer.content += deltaText
        if (!thoughtBuffer.startedAt && event.occurredAt) {
          thoughtBuffer.startedAt = event.occurredAt
        }
        const candidateEnd = event.endedAt ?? event.occurredAt
        if (candidateEnd) {
          thoughtBuffer.endedAt = candidateEnd
        }
      }
      continue
    }
    if (event.type === 'message.reset' || event.type === 'assistant.segments_finalized') {
      if (event.type === 'assistant.segments_finalized') hasStableSegments = true
      continue
    }
    if (event.kind === 'message') {
      if (messageId && event.messageId && event.messageId !== messageId) continue
      if (!event.content) continue
      flushThought(true, event.occurredAt)
      flushGroup()
      if (!isSubagentEvent(event) && event.content.trim()) {
        subagentWaveItems.clear()
        settledWaveSubagents.clear()
      }
      if (event.segmentId) {
        hasStableSegments = true
        if (textBuffer && textSegmentId !== event.segmentId) {
          flushText()
        }
        if (!textBuffer) {
          textId = `text:${event.segmentId}`
          textSegmentId = event.segmentId
        }
      } else if (!textBuffer) {
        textId = `text:${event.originEventId ?? event.eventId}`
      }
      textBuffer += event.content
      continue
    }
    if (firstCodeEvent) {
      const codeKey = codeModeRunKey(firstCodeEvent)
      if (!renderedCodeRuns.has(codeKey)) {
        renderedCodeRuns.add(codeKey)
        flushThought(true, event.occurredAt)
        flushText()
        flushGroup()
        items.push({ id: codeKey, kind: 'activity', group: codeModeRunGroup(turnEvents, firstCodeEvent) })
      }
    }
    if (isCodeModeEvent(event)) {
      const key = codeModeRunKey(event)
      if (renderedCodeRuns.has(key)) continue
      renderedCodeRuns.add(key)
      flushThought(true, event.occurredAt)
      flushText()
      flushGroup()
      items.push({ id: key, kind: 'activity', group: codeModeRunGroup(turnEvents, event) })
      continue
    }
    if (TERMINAL_TURN_EVENT_TYPES.has(event.type) && !event.parentAgentId) {
      flushThought(true, event.occurredAt)
    }
    const spawnTarget = extractSubagentSpawnTarget(event, primaryAgentId)
    if (spawnTarget) {
      settledWaveSubagents.delete(spawnTarget.agentId)
      settledWaveSubagents.delete(spawnTarget.agentName)
      flushThought(true, event.occurredAt)
      flushText()
      flushGroup()
      const key = `tool:${spawnTarget.agentId}:${event.turnId ?? ''}`
      const existingWaveItem = subagentWaveItems.get(key)
      if (existingWaveItem) {
        if (!existingWaveItem.group.agentName && spawnTarget.agentName) {
          existingWaveItem.group.agentName = spawnTarget.agentName
        }
        continue
      }
      const spawnEvent = createSubagentSpawnPlaceholderEvent(
        event,
        spawnTarget,
        primaryAgentId,
        subagentDelegationStatus,
        isTurnCompleted,
      )
      const delegationFailed = isSubagentDelegationFailed(
        subagentDelegationStatus,
        spawnTarget.agentId,
        spawnTarget.agentName,
        event.turnId,
      )
      const createdGroup: ActivityGroup = {
        id: key,
        kind: 'tool',
        state: spawnEvent.state,
        label: '',
        count: 0,
        events: [spawnEvent],
        agentId: spawnTarget.agentId,
        agentName: spawnTarget.agentName,
        failed: delegationFailed,
      }
      createdGroup.label = groupLabel(createdGroup)
      const waveItem: TimelineActivityItem = {
        id: `activity:${createdGroup.id}:${event.originEventId ?? event.eventId}`,
        kind: 'activity',
        group: createdGroup,
        toolCall: spawnEvent,
        event: spawnEvent,
      }
      items.push(waveItem)
      subagentWaveItems.set(key, waveItem)
      continue
    }
    if (isUserQueuedInputEvent(event)) {
      flushThought(true, event.occurredAt)
      flushText()
      flushGroup()
      const queueId = typeof event.payload?.queue_id === 'string' ? event.payload.queue_id : undefined
      const content = typeof event.payload?.queued_text === 'string' ? event.payload.queued_text.trim() : ''
      const attachments = extractQueuedInputAttachments(event)
      items.push({
        id: `user-msg:${queueId ?? event.eventId}`,
        kind: 'user_message',
        content,
        attachments,
        ...(queueId ? { queueId } : {}),
        ...(event.occurredAt ? { occurredAt: event.occurredAt } : {}),
      })
      continue
    }
    if (isFriendQueuedInputEvent(event)) {
      flushThought(true, event.occurredAt)
      flushText()
      flushGroup()
      const friendGroup: ActivityGroup = {
        id: groupingKey(event),
        kind: 'lifecycle',
        state: 'completed',
        label: event.summary || 'Mensagem via Friend entregue ao agente',
        count: 1,
        events: [event],
        agentId: event.agentId,
        agentName: event.agentName,
        failed: false,
      }
      items.push({
        id: `activity:${friendGroup.id}:${event.originEventId ?? event.eventId}`,
        kind: 'activity',
        group: friendGroup,
        event,
      })
      continue
    }
    if (!isRenderable(rawEvent, settled)) {
      if (event.type.startsWith('tool.')) {
        flushThought(true, event.occurredAt)
      }
      continue
    }
    if (isGoalChipEvent(event)) {
      // `/goal` continuation, idle nudge and scheduled retry: a system chip, in its place among the text and tools.
      flushThought(true, event.occurredAt)
      flushText()
      flushGroup()
      const chipGroup: ActivityGroup = {
        id: groupingKey(event),
        kind: 'lifecycle',
        state: 'completed',
        label: goalChipLabel(event),
        count: 1,
        events: [event],
        agentId: event.agentId,
        agentName: event.agentName,
        failed: false,
      }
      items.push({
        id: `activity:${chipGroup.id}:${event.originEventId ?? event.eventId}`,
        kind: 'activity',
        group: chipGroup,
        event,
      })
      continue
    }
    flushThought(true, event.occurredAt)
    flushText()
    const subagentEvent = isSubagentEvent(event)
    if (!subagentEvent && !isSubagentCoordinationOrWaitEvent(event)) {
      subagentWaveItems.clear()
    }
    if (event.kind === 'artifact') {
      if (subagentEvent) {
        const waveItem = subagentWaveItems.get(`tool:${event.agentId}:${event.turnId ?? ''}`)
        if (waveItem) {
          waveItem.group.events.push(event)
          waveItem.group.count += 1
          continue
        }
      }
      if (group && group.kind === 'tool' && group.agentId === event.agentId) {
        group.events.push(event)
        group.count += 1
        continue
      }
    }
    const key = groupingKey(event)
    if (isPipelineRunEvent(event)) {
      // 0.13 WS-C11: every `pipeline.*` event of one run is the same card, which reads its model from the projection.
      flushGroup()
      const existing = pipelineItems.get(key)
      if (existing) {
        // Not `applyEventToGroup`: it keeps only the latest lifecycle event, and the card folds the whole run.
        existing.group.events.push(event)
        existing.group.count = existing.group.events.length
        existing.group.state = event.state
        existing.event = event
        continue
      }
      const pipelineGroup: ActivityGroup = {
        id: key,
        kind: 'lifecycle',
        state: event.state,
        label: 'Pipeline',
        count: 1,
        events: [event],
        agentId: event.agentId,
        agentName: event.agentName,
        failed: false,
      }
      const nextItem: TimelineActivityItem = {
        id: `activity:${pipelineGroup.id}:${event.originEventId ?? event.eventId}`,
        kind: 'activity',
        group: pipelineGroup,
        event,
      }
      items.push(nextItem)
      pipelineItems.set(key, nextItem)
      continue
    }
    if (isVerifierEvent(event)) {
      flushGroup()
      const existing = verifierItems.get(key)
      if (existing) {
        applyEventToGroup(existing.group, event)
        existing.event = event
        continue
      }
      const verifierGroup: ActivityGroup = {
        id: key,
        kind: event.kind,
        state: event.state,
        label: 'Verificação independente',
        count: 1,
        events: [event],
        agentId: event.agentId,
        agentName: event.agentName,
        failed: event.state === 'failed',
      }
      const nextItem: TimelineActivityItem = {
        id: `activity:${verifierGroup.id}:${event.originEventId ?? event.eventId}`,
        kind: 'activity',
        group: verifierGroup,
        event,
      }
      items.push(nextItem)
      verifierItems.set(key, nextItem)
      continue
    }
    if (isMergeEvent(event)) {
      flushThought(true, event.occurredAt)
      flushText()
      flushGroup()
      const existing = mergeItems.get(key)
      if (existing) {
        applyEventToGroup(existing.group, event)
        existing.event = event
        continue
      }
      const mergeGroup: ActivityGroup = {
        id: key,
        kind: event.kind,
        state: event.state,
        label: 'Integração da worktree',
        count: 1,
        events: [event],
        agentId: event.agentId,
        agentName: event.agentName,
        failed: event.state === 'failed',
      }
      const nextItem: TimelineActivityItem = {
        id: `activity:${mergeGroup.id}:${event.originEventId ?? event.eventId}`,
        kind: 'activity',
        group: mergeGroup,
        event,
      }
      items.push(nextItem)
      mergeItems.set(key, nextItem)
      continue
    }
    if (subagentEvent && event.kind === 'tool' && key.startsWith('tool:')) {
      flushGroup()
      const delegationFailed = isSubagentDelegationFailed(
        subagentDelegationStatus,
        event.agentId,
        event.agentName,
        event.turnId,
      )
      const existingWaveItem = subagentWaveItems.get(key)
      if (existingWaveItem) {
        applyEventToGroup(existingWaveItem.group, event)
        if (event.agentName) {
          existingWaveItem.group.agentName = event.agentName
        }
        existingWaveItem.group.failed = delegationFailed
        existingWaveItem.toolCall = event
        existingWaveItem.event = event
        continue
      }
      const waitingModel = isWaitingModelEvent(event)
      const createdGroup: ActivityGroup = {
        id: key,
        kind: event.kind,
        state: event.state,
        label: '',
        count: waitingModel ? 0 : 1,
        events: [event],
        agentId: event.agentId,
        agentName: event.agentName,
        failed: delegationFailed,
      }
      createdGroup.label = groupLabel(createdGroup)
      const waveItem: TimelineActivityItem = {
        id: `activity:${createdGroup.id}:${event.originEventId ?? event.eventId}`,
        kind: 'activity',
        group: createdGroup,
        toolCall: event,
        event,
      }
      items.push(waveItem)
      subagentWaveItems.set(key, waveItem)
      continue
    }
    if (group && group.id === key && group.kind === event.kind) {
      applyEventToGroup(group, event)
      if (subagentEvent && event.kind === 'tool') {
        group.failed = isSubagentDelegationFailed(
          subagentDelegationStatus,
          group.agentId,
          group.agentName,
          event.turnId,
        )
      }
      continue
    }
    flushGroup()
    const waitingModel = isWaitingModelEvent(event)
    group = {
      id: key,
      kind: event.kind,
      state: event.state,
      label: '',
      count: waitingModel ? 0 : 1,
      events: [event],
      agentId: event.agentId,
      agentName: event.agentName,
      failed:
        subagentEvent && event.kind === 'tool'
          ? isSubagentDelegationFailed(
              subagentDelegationStatus,
              event.agentId,
              event.agentName,
              event.turnId,
            )
          : waitingModel
            ? false
            : event.state === 'failed',
    }
    group.label = groupLabel(group)
  }
  flushThought(isTurnCompleted)
  flushGroup()
  flushText()
  if (hasStableSegments) return items
  return reconcileCompleteText(items, completeContent, messageId)
}

function findMissingPrefix(completeContent: string, visibleContent: string): string {
  if (!visibleContent) return completeContent
  if (visibleContent === completeContent || visibleContent.startsWith(completeContent)) return ''
  if (completeContent.endsWith(visibleContent)) {
    return completeContent.slice(0, completeContent.length - visibleContent.length)
  }
  const minOverlap = Math.min(4, visibleContent.length)
  const firstChar = visibleContent[0]
  let pos = completeContent.indexOf(firstChar, 1)
  while (pos > 0) {
    const overlapLen = completeContent.length - pos
    if (overlapLen < minOverlap) break
    if (overlapLen <= visibleContent.length && visibleContent.startsWith(completeContent.slice(pos))) {
      return completeContent.slice(0, pos)
    }
    pos = completeContent.indexOf(firstChar, pos + 1)
  }
  return ''
}

/**
 * Activity history is intentionally bounded, while the message projection is
 * durable. When the history window rolls over during a long stream, prepend the
 * missing text to the first surviving text item instead of showing a truncated
 * answer. If no text delta survived, place the complete message before the
 * remaining activity timeline.
 */
function reconcileCompleteText(items: TurnTimelineItem[], completeContent: string, messageId: string): TurnTimelineItem[] {
  if (!completeContent) return items
  const visibleContent = items.filter((item): item is TimelineTextItem => item.kind === 'text').map((item) => item.content).join('')
  if (visibleContent === completeContent) return items
  const missingPrefix = findMissingPrefix(completeContent, visibleContent)
  if (!missingPrefix) return items
  const firstTextIndex = items.findIndex((item) => item.kind === 'text')
  if (firstTextIndex < 0) return [{ id: `text:complete:${messageId}`, kind: 'text', content: completeContent }, ...items]
  const first = items[firstTextIndex]
  if (first.kind !== 'text') return items
  const next = [...items]
  next[firstTextIndex] = { ...first, content: missingPrefix + first.content }
  return next
}

const EMPTY_TURN_EVENTS: ConversationActivityEvent[] = []
const DEFAULT_TIMELINE_CACHE = new Map<string, MessageTimelineCacheEntry>()
const MAX_DEFAULT_CACHE_ENTRIES = 512

export type MessageTimelineCacheEntry = {
  events: ConversationActivityEvent[]
  content: string
  isMsgCompleted: boolean
  timeline: TurnTimelineItem[]
}

function shallowEqualEventList(
  a: ConversationActivityEvent[],
  b: ConversationActivityEvent[],
): boolean {
  if (a === b) return true
  if (a.length !== b.length) return false
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false
  }
  return true
}

/**
 * Every assistant message paired with its own interleaved timeline, plus the
 * set of turn ids those timelines account for. A turn that no message could
 * claim (unresolvable, or still running before its first delta lands) is
 * left out of `claimedTurnIds` on purpose — the caller renders it through the
 * existing flat activity stream instead of dropping it.
 */
export function buildMessageTimelines(
  messages: { message_id: string; role: string; content?: string; turn_id?: string | null; status?: string }[],
  events: ConversationActivityEvent[],
  cache: Map<string, MessageTimelineCacheEntry> = DEFAULT_TIMELINE_CACHE,
): { timelines: Map<string, TurnTimelineItem[]>; claimedTurnIds: Set<string> } {
  const timelines = new Map<string, TurnTimelineItem[]>()
  const claimedTurnIds = new Set<string>()
  const eventsByTurn = new Map<string, ConversationActivityEvent[]>()
  const ownerTurnByMessageId = new Map<string, string>()
  let hasAnyTurnId = false

  for (const event of events) {
    if (event.turnId) {
      hasAnyTurnId = true
      let list = eventsByTurn.get(event.turnId)
      if (!list) {
        list = []
        eventsByTurn.set(event.turnId, list)
      }
      list.push(event)
      if (
        event.messageId &&
        !ownerTurnByMessageId.has(event.messageId) &&
        (event.kind === 'message' || event.type === 'agent.thought_delta' || event.type === 'AGENT_THOUGHT_DELTA')
      ) {
        ownerTurnByMessageId.set(event.messageId, event.turnId)
      }
    }
  }

  const seenMessageIds = cache ? new Set<string>() : null

  for (const message of messages) {
    if (message.role !== 'assistant') continue
    const turnId =
      (typeof message.turn_id === 'string' && message.turn_id ? message.turn_id : null) ??
      ownerTurnByMessageId.get(message.message_id) ??
      null
    if (!turnId) continue
    const content = message.content ?? ''
    const isMsgCompleted =
      message.status === 'completed' ||
      message.status === 'completed_with_caveats' ||
      message.status === 'failed' ||
      message.status === 'cancelled'
    const rawTurnEvents = hasAnyTurnId ? (eventsByTurn.get(turnId) ?? EMPTY_TURN_EVENTS) : events

    seenMessageIds?.add(message.message_id)
    const cached = cache?.get(message.message_id)
    let timeline: TurnTimelineItem[]
    if (
      cached &&
      cached.content === content &&
      cached.isMsgCompleted === isMsgCompleted &&
      shallowEqualEventList(cached.events, rawTurnEvents)
    ) {
      timeline = cached.timeline
    } else {
      timeline = buildTurnTimeline(rawTurnEvents, turnId, message.message_id, content, isMsgCompleted)
      cache?.set(message.message_id, {
        events: rawTurnEvents,
        content,
        isMsgCompleted,
        timeline,
      })
    }

    if (timeline.length === 0) continue
    timelines.set(message.message_id, timeline)
    claimedTurnIds.add(turnId)
  }

  if (cache === DEFAULT_TIMELINE_CACHE) {
    while (cache.size > MAX_DEFAULT_CACHE_ENTRIES) {
      const oldestKey = cache.keys().next().value
      if (oldestKey === undefined) break
      cache.delete(oldestKey)
    }
  } else if (cache && seenMessageIds && cache.size > seenMessageIds.size + 64) {
    for (const key of cache.keys()) {
      if (!seenMessageIds.has(key)) {
        cache.delete(key)
      }
    }
  }

  return { timelines, claimedTurnIds }
}
