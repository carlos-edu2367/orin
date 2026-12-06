import { useMemo } from 'react'
import type { Conversation, ConversationMessage, ConversationTurn } from '../../../api/conversations'
import type { ConversationActivityEvent } from '../activityTypes'
import { buildMessageTimelines } from '../turnTimelineFold'
import { collectDurableSettledPermissions } from '../permissionState'
import { isInternalSystemMessage } from '../internalMessages'

export const QUESTION_ANSWERS_HEADER = 'Respostas às perguntas do agente:'
export const QUEUED_ANSWER_MESSAGE_PREFIX = 'queued-answer-'

export function queuedInputId(event: ConversationActivityEvent): string | null {
  const raw =
    (event as { queueId?: unknown }).queueId ??
    (event as { queue_id?: unknown }).queue_id ??
    event.payload?.queue_id
  return typeof raw === 'string' && raw ? raw : null
}

export function isQueuedInputEvent(event: ConversationActivityEvent): boolean {
  if (event.type === 'turn.queued_input') return true
  if (event.type === 'turn.started' || event.type === 'TURN_STARTED') {
    if (queuedInputId(event) !== null) return true
    const state = typeof event.payload?.state === 'string' ? event.payload.state.trim().toLowerCase() : ''
    return state === 'queued_input'
  }
  return false
}

export function isQueuedAnswerMessage(message: ConversationMessage): boolean {
  return message.message_id.startsWith(QUEUED_ANSWER_MESSAGE_PREFIX)
}

export function isSubagentPlanEvent(event: ConversationActivityEvent): boolean {
  return Boolean(event.parentAgentId) && (
    Boolean(event.planApproval) ||
    event.type === 'code_mode.plan_ready' ||
    event.tool === 'exit_plan_mode' ||
    event.toolName === 'exit_plan_mode'
  )
}

export function isQuestionAnswerMessage(message: ConversationMessage): boolean {
  return message.role === 'user' && message.content.trimStart().startsWith(QUESTION_ANSWERS_HEADER)
}

export type UseTurnProjectionOptions = {
  conversation: Conversation | null
  events: ConversationActivityEvent[]
  answerQueueIds: ReadonlySet<string>
  answeredQuestionEventIds: ReadonlySet<string>
  cancelledTurnIds: ReadonlySet<string>
  resolvedPermissionDecisions: ReadonlyMap<string, 'allowed' | 'denied'>
  decidedPlanKeys: ReadonlySet<string>
  pendingUserMessage: ConversationMessage | null
  visibleMessageCount: number
  terminalConversationState: (event: ConversationActivityEvent) => Conversation['state'] | null
}

export function useTurnProjection({
  conversation,
  events,
  answerQueueIds,
  answeredQuestionEventIds,
  cancelledTurnIds,
  resolvedPermissionDecisions,
  decidedPlanKeys,
  pendingUserMessage,
  visibleMessageCount,
  terminalConversationState,
}: UseTurnProjectionOptions) {
  const { closedQuestionEventIds, answerDeliveries, waitingTurnIds } = useMemo(() => {
    const closed = new Set(answeredQuestionEventIds)
    const deliveries: ConversationActivityEvent[] = []
    const askedByTurn = new Map<string, string[]>()
    const waiting = new Set<string>()
    for (const event of events) {
      if (!event.turnId || event.parentAgentId) continue
      if (event.questions) {
        askedByTurn.set(event.turnId, [...(askedByTurn.get(event.turnId) ?? []), event.eventId])
        waiting.delete(event.turnId)
      } else if (event.type === 'turn.waiting_user' && event.payload?.in_turn === true) {
        waiting.add(event.turnId)
      } else if (isQueuedInputEvent(event)) {
        const text = typeof event.payload?.queued_text === 'string' ? event.payload.queued_text : ''
        const queueId = queuedInputId(event)
        const isAnswer =
          text.trimStart().startsWith(QUESTION_ANSWERS_HEADER) ||
          (queueId !== null && answerQueueIds.has(queueId)) ||
          waiting.has(event.turnId)
        if (!isAnswer) continue
        for (const eventId of askedByTurn.get(event.turnId) ?? []) closed.add(eventId)
        askedByTurn.delete(event.turnId)
        waiting.delete(event.turnId)
        deliveries.push(event)
      }
    }
    return {
      closedQuestionEventIds: closed,
      answerDeliveries: deliveries,
      waitingTurnIds: waiting as ReadonlySet<string>,
    }
  }, [answerQueueIds, answeredQuestionEventIds, events])

  const answerDeliveryEventIds = useMemo(
    () => new Set(answerDeliveries.map((event) => event.eventId)),
    [answerDeliveries],
  )

  const messages = useMemo(() => {
    const base = (conversation?.messages ?? []).filter(
      (item) => !isQuestionAnswerMessage(item) && !isInternalSystemMessage(item),
    )
    const lastAssistantIndexByTurn = new Map<string, number>()
    base.forEach((item, index) => {
      if (item.role === 'assistant' && item.turn_id) lastAssistantIndexByTurn.set(item.turn_id, index)
    })
    const answersByTurn = new Map<string, ConversationMessage[]>()
    for (const event of answerDeliveries) {
      const content = typeof event.payload?.queued_text === 'string' ? event.payload.queued_text.trim() : ''
      if (!content || !event.turnId || content.startsWith(QUESTION_ANSWERS_HEADER)) continue
      const turnId = event.turnId
      const anchor = lastAssistantIndexByTurn.get(turnId)
      // When the turn has an assistant message, TurnTimeline renders the delivered queued_input inline
      // as a normal user bubble at the exact moment the agent read it — no duplicate synthetic row needed.
      if (anchor !== undefined) continue
      const answer: ConversationMessage = {
        message_id: `${QUEUED_ANSWER_MESSAGE_PREFIX}${event.eventId}`,
        role: 'user',
        content,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      }
      answersByTurn.set(turnId, [...(answersByTurn.get(turnId) ?? []), answer])
    }
    const withAnswers: ConversationMessage[] = []
    base.forEach((item, index) => {
      withAnswers.push(item)
      if (item.turn_id && lastAssistantIndexByTurn.get(item.turn_id) === index) {
        withAnswers.push(...(answersByTurn.get(item.turn_id) ?? []))
        answersByTurn.delete(item.turn_id)
      }
    })
    for (const answers of answersByTurn.values()) withAnswers.push(...answers)
    const alreadyDurable =
      pendingUserMessage !== null &&
      (conversation?.messages ?? []).some(
        (item) => item.role === 'user' && item.content.trim() === pendingUserMessage.content.trim(),
      )
    return pendingUserMessage && !alreadyDurable && !isQuestionAnswerMessage(pendingUserMessage)
      ? [...withAnswers, pendingUserMessage]
      : withAnswers
  }, [answerDeliveries, conversation?.messages, pendingUserMessage])

  const durableSettledPermissions = useMemo(
    () => collectDurableSettledPermissions(events),
    [events],
  )
  const effectiveResolvedPermissions = useMemo(() => {
    if (durableSettledPermissions.size === 0) return resolvedPermissionDecisions
    if (resolvedPermissionDecisions.size === 0) return durableSettledPermissions
    const merged = new Map<string, 'allowed' | 'denied'>(resolvedPermissionDecisions)
    for (const [reqId, state] of durableSettledPermissions) {
      merged.set(reqId, state)
    }
    return merged
  }, [durableSettledPermissions, resolvedPermissionDecisions])

  const consolidatedEvents = useMemo(() => {
    const lastTerminalLifecycleByTurn = new Map<string, string>()
    const cancelledTurns = new Set<string>(cancelledTurnIds)
    for (const event of events) {
      if (event.parentAgentId) continue
      const term = terminalConversationState(event)
      if (term === 'cancelled' && event.turnId) {
        cancelledTurns.add(event.turnId)
      }
      if (event.kind === 'lifecycle' && event.turnId && (term === 'completed' || term === 'failed' || term === 'cancelled')) {
        lastTerminalLifecycleByTurn.set(event.turnId, event.eventId)
      }
    }
    const persistedAnswerTexts = (conversation?.messages ?? [])
      .filter(isQuestionAnswerMessage)
      .map((message) => message.content)
    const usedAnswers = new Set<number>()
    const answerByAsk = new Map<string, number>()
    return events
      .filter((event) => {
        if (event.type.startsWith('speak.')) return false
        if (event.kind === 'lifecycle' && Boolean(event.parentAgentId)) return false
        if (
          (event.type === 'delegation.failed' || event.type === 'DELEGATION_FAILED') &&
          event.turnId &&
          cancelledTurns.has(event.turnId)
        ) {
          return false
        }
        const term = terminalConversationState(event)
        if (event.kind === 'lifecycle' && event.turnId && (term === 'completed' || term === 'failed' || term === 'cancelled')) {
          const lastId = lastTerminalLifecycleByTurn.get(event.turnId)
          if (lastId && lastId !== event.eventId) return false
        }
        return true
      })
      .map((event): ConversationActivityEvent => {
        if (event.questions) {
          const firstQuestion = event.questions[0]?.question
          const askKey = event.invocationId ?? event.eventId
          let answerIndex = answerByAsk.get(askKey) ?? -1
          if (!answerByAsk.has(askKey) && firstQuestion) {
            answerIndex = persistedAnswerTexts.findIndex(
              (text, index) => !usedAnswers.has(index) && text.includes(firstQuestion),
            )
            answerByAsk.set(askKey, answerIndex)
            if (answerIndex >= 0) usedAnswers.add(answerIndex)
          }
          const answerText = answerIndex >= 0 ? persistedAnswerTexts[answerIndex] : undefined
          const answered = closedQuestionEventIds.has(event.eventId)
          if (answered || answerText) {
            return {
              ...event,
              ...(answered ? { questionsAnswered: true } : {}),
              ...(answerText ? { questionsAnswerText: answerText } : {}),
            }
          }
        }
        const reqId = event.toolPermission?.requestId
        const resolvedState = reqId ? effectiveResolvedPermissions.get(reqId) : undefined
        if (!resolvedState || !event.toolPermission) return event
        return {
          ...event,
          state: resolvedState === 'allowed' ? 'completed' : 'failed',
          toolPermission: {
            ...event.toolPermission,
            state: resolvedState,
          },
        }
      })
  }, [cancelledTurnIds, closedQuestionEventIds, conversation?.messages, effectiveResolvedPermissions, events, terminalConversationState])

  const sceneEvents = useMemo(() => {
    if (closedQuestionEventIds.size === 0 && effectiveResolvedPermissions.size === 0) {
      return events
    }
    return events.map((event): ConversationActivityEvent => {
      if (event.questions && closedQuestionEventIds.has(event.eventId)) {
        return { ...event, questionsAnswered: true }
      }
      const reqId = event.toolPermission?.requestId
      const resolvedState = reqId ? effectiveResolvedPermissions.get(reqId) : undefined
      if (resolvedState && event.toolPermission) {
        return {
          ...event,
          state: resolvedState === 'allowed' ? 'completed' : 'failed',
          toolPermission: {
            ...event.toolPermission,
            state: resolvedState,
          },
        }
      }
      return event
    })
  }, [closedQuestionEventIds, effectiveResolvedPermissions, events])

  const hiddenMessageCount = Math.max(0, messages.length - visibleMessageCount)
  const visibleMessages = useMemo(
    () => (hiddenMessageCount > 0 ? messages.slice(hiddenMessageCount) : messages),
    [hiddenMessageCount, messages],
  )
  const conversationTurns = conversation?.turns
  const turnById = useMemo(
    () => new Map<string, ConversationTurn>((conversationTurns ?? []).map((t) => [t.turn_id, t])),
    [conversationTurns],
  )
  const scheduledTurnIds = useMemo(
    () => new Set((conversationTurns ?? []).filter((t) => Boolean(t.scheduled_by_schedule_id)).map((t) => t.turn_id)),
    [conversationTurns],
  )
  const visibleStickyItems = useMemo(
    () =>
      visibleMessages
        .filter((item) => item.role === 'user' && (item.content.trim().length > 0 || item.attachments.length > 0))
        .map((item) => ({ id: item.message_id, content: item.content, attachments: item.attachments })),
    [visibleMessages],
  )

  const { timelines: timelinesByMessage, claimedTurnIds } = useMemo(
    () => buildMessageTimelines(visibleMessages, consolidatedEvents),
    [visibleMessages, consolidatedEvents],
  )

  const olderHiddenTurnIds = useMemo(() => {
    const visibleTurnIds = new Set<string>()
    let firstVisibleTurnId: string | null = null
    for (const m of visibleMessages) {
      if (m.turn_id) {
        visibleTurnIds.add(m.turn_id)
        if (!firstVisibleTurnId) firstVisibleTurnId = m.turn_id
      }
    }
    const hidden = new Set<string>()
    if (hiddenMessageCount > 0) {
      for (let i = 0; i < hiddenMessageCount; i += 1) {
        const tid = messages[i]?.turn_id
        if (tid && !visibleTurnIds.has(tid)) hidden.add(tid)
      }
    }
    if (firstVisibleTurnId && conversationTurns) {
      for (const t of conversationTurns) {
        if (t.turn_id === firstVisibleTurnId) break
        if (!visibleTurnIds.has(t.turn_id)) hidden.add(t.turn_id)
      }
    }
    return hidden
  }, [conversationTurns, hiddenMessageCount, messages, visibleMessages])

  const hasTerminalPlaceholderMessage = useMemo(
    () =>
      visibleMessages.some(
        (m) => m.role === 'assistant' && !m.content.trim() && (m.status === 'cancelled' || m.status === 'failed' || m.status === 'completed'),
      ),
    [visibleMessages],
  )

  const unclaimedEvents = useMemo(
    () =>
      consolidatedEvents.filter((event) => {
        if (claimedTurnIds.has(event.turnId ?? '') || event.type.startsWith('context.')) return false
        if (event.turnId && olderHiddenTurnIds.has(event.turnId)) return false
        const term = terminalConversationState(event)
        if (hasTerminalPlaceholderMessage && event.kind === 'lifecycle' && (term === 'cancelled' || term === 'failed' || term === 'completed')) {
          return false
        }
        return true
      }),
    [claimedTurnIds, consolidatedEvents, hasTerminalPlaceholderMessage, olderHiddenTurnIds, terminalConversationState],
  )

  const contextUsage = useMemo(
    () => [...events].reverse().find((event) => event.contextUsage)?.contextUsage ?? conversation?.context_usage ?? null,
    [conversation?.context_usage, events],
  )

  const openQuestionTurnIds = useMemo(() => {
    const terminalTurnIds = new Set(
      (conversation?.turns ?? [])
        .filter((turn) => turn.state === 'completed' || turn.state === 'failed' || turn.state === 'cancelled' || cancelledTurnIds.has(turn.turn_id))
        .map((turn) => turn.turn_id),
    )
    const ids = new Set(
      (conversation?.turns ?? [])
        .filter((turn) => turn.state === 'waiting_user' && !terminalTurnIds.has(turn.turn_id))
        .map((turn) => turn.turn_id),
    )
    for (const event of events) {
      if (!event.turnId || terminalTurnIds.has(event.turnId) || decidedPlanKeys.has(event.turnId) || decidedPlanKeys.has(event.eventId)) {
        continue
      }
      if (isSubagentPlanEvent(event)) continue
      const permReq = event.toolPermission
      const permReqId =
        permReq?.requestId ??
        (typeof event.payload?.permission_request_id === 'string' ? event.payload.permission_request_id.trim() : '')
      const isResolvedPerm = Boolean(
        (permReqId && effectiveResolvedPermissions.has(permReqId)) ||
          permReq?.state === 'allowed' ||
          permReq?.state === 'denied',
      )
      if (
        !isResolvedPerm &&
        (event.type === 'turn.waiting_user' ||
          event.type === 'code_mode.blocked' ||
          event.type === 'code_mode.plan_ready' ||
          event.type === 'code_mode.decision_required' ||
          event.type === 'tool.permission_required' ||
          Boolean(event.toolPermission) ||
          Boolean(event.planApproval) ||
          Boolean(event.mcpApproval) ||
          Boolean(event.pluginApproval) ||
          Boolean(event.questions) ||
          Boolean((event as { codeSessionProposal?: unknown }).codeSessionProposal) ||
          event.tool === 'exit_plan_mode' ||
          event.toolName === 'exit_plan_mode')
      ) {
        ids.add(event.turnId)
      }
      if (answerDeliveryEventIds.has(event.eventId)) {
        ids.delete(event.turnId)
      }
      if (
        event.type === 'turn.completed' ||
        event.type === 'TURN_COMPLETED' ||
        event.type === 'code_mode.completed' ||
        event.type === 'code_mode.completed_with_caveats' ||
        event.type === 'turn.failed' ||
        event.type === 'TURN_FAILED' ||
        event.type === 'turn.cancelled' ||
        event.type === 'TURN_CANCELLED' ||
        event.type === 'execution.canceled' ||
        event.type === 'EXECUTION_CANCELED'
      ) {
        ids.delete(event.turnId)
      }
    }
    for (const key of decidedPlanKeys) {
      ids.delete(key)
    }
    return ids
  }, [answerDeliveryEventIds, cancelledTurnIds, conversation?.turns, decidedPlanKeys, effectiveResolvedPermissions, events])

  return {
    closedQuestionEventIds,
    answerDeliveries,
    waitingTurnIds,
    answerDeliveryEventIds,
    messages,
    consolidatedEvents,
    sceneEvents,
    hiddenMessageCount,
    visibleMessages,
    turnById,
    scheduledTurnIds,
    visibleStickyItems,
    timelinesByMessage,
    claimedTurnIds,
    olderHiddenTurnIds,
    unclaimedEvents,
    contextUsage,
    openQuestionTurnIds,
  }
}
