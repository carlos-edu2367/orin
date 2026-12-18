import { useEffect, useMemo, useState } from 'react'
import type { PulseInstance } from '../../api/pulses'
import type { PulseSemanticState } from '../../components/PulseAvatar'
import type { ConversationActivityEvent, LiveVoicePhase } from '../conversations/activityTypes'

export const PULSE_TURN_HAPPY_DURATION_MS = 1500

const EXECUTING_TURN_STATES: ReadonlySet<string> = new Set([
  'starting',
  'running',
  'streaming',
])

const QUEUED_OR_EXECUTING_STATES: ReadonlySet<string> = new Set([
  'queued',
  'starting',
  'running',
  'streaming',
])

const WORKING_EVENT_TYPES: ReadonlySet<string> = new Set([
  'tool.requested',
  'tool.started',
  'tool.progressed',
  'delegation.created',
  'delegation.waiting',
  'agent.created',
  'agent.progress',
  'code_mode.activated',
  'code_mode.started',
  'code_mode.validation_started',
  'code_mode.file_edited',
  'code_mode.command_batch',
  'verifier.started',
  'pipeline.started',
  'pipeline.step_started',
])

const TOOL_END_EVENT_TYPES: ReadonlySet<string> = new Set([
  'tool.finished',
  'tool.completed',
  'tool.failed',
  'delegation.completed',
  'delegation.failed',
  'verifier.finished',
  'pipeline.step_finished',
])

const THINKING_EVENT_TYPES: ReadonlySet<string> = new Set([
  'turn.started',
  'thinking',
  'agent.thought_delta',
  'effort.adjusted',
])

const APPROVAL_EVENT_TYPES: ReadonlySet<string> = new Set([
  'tool.permission_required',
  'turn.waiting_user',
  'code_mode.decision_required',
  'code_mode.plan_ready',
  'workspace.trust_required',
  'permission.production_action',
  'permission.authority_action',
  'browser.handoff.requested',
])

const APPROVAL_RESOLVED_EVENT_TYPES: ReadonlySet<string> = new Set([
  'tool.permission_resolved',
  'code_mode.permission_resolved',
])

const TERMINAL_EVENT_TYPES: ReadonlySet<string> = new Set([
  'turn.completed',
  'turn.failed',
  'turn.cancelled',
  'assistant.completed',
])

export type TurnSummaryLike = {
  readonly turn_id: string
  readonly state: string
}

export type FindExecutingTurnOptions = {
  readonly cancelledTurnIds?: ReadonlySet<string>
  readonly terminalTurnIds?: ReadonlySet<string>
  readonly anyRootTerminal?: boolean
}

/**
 * Finds the turn actually executing right now (preferring `starting`/`running`/`streaming`
 * over a trailing `queued` turn so a queued user message never masks the active turn).
 */
export function findExecutingTurnId(
  turns: ReadonlyArray<TurnSummaryLike> | null | undefined,
  options?: FindExecutingTurnOptions,
): string | null {
  if (!turns || turns.length === 0 || options?.anyRootTerminal) {
    return null
  }
  const cancelled = options?.cancelledTurnIds
  const terminal = options?.terminalTurnIds

  const isEligible = (turn: TurnSummaryLike, allowed: ReadonlySet<string>): boolean => {
    if (!turn.turn_id) return false
    if (cancelled?.has(turn.turn_id)) return false
    if (terminal?.has(turn.turn_id)) return false
    return allowed.has(turn.state)
  }

  for (let i = turns.length - 1; i >= 0; i -= 1) {
    if (isEligible(turns[i], EXECUTING_TURN_STATES)) {
      return turns[i].turn_id
    }
  }
  for (let i = turns.length - 1; i >= 0; i -= 1) {
    if (isEligible(turns[i], QUEUED_OR_EXECUTING_STATES)) {
      return turns[i].turn_id
    }
  }
  return null
}

export type DerivePulseAvatarStateInput = {
  readonly events?: ReadonlyArray<Pick<
    ConversationActivityEvent,
    | 'type'
    | 'state'
    | 'turnId'
    | 'parentAgentId'
    | 'delta'
    | 'content'
    | 'phase'
    | 'questions'
    | 'questionsAnswered'
    | 'mcpApproval'
    | 'pluginApproval'
  >>
  readonly executingTurnId?: string | null
  readonly running?: boolean
  readonly awaitingTurnApproval?: boolean
  readonly voiceOpen?: boolean
  readonly voicePhase?: LiveVoicePhase | null
  readonly pulseStatus?: PulseInstance['status'] | string | null
  readonly pendingInitiativesCount?: number
  readonly justCompleted?: boolean
}

function mapVoicePhaseToAvatarState(phase: LiveVoicePhase): PulseSemanticState {
  switch (phase) {
    case 'speaking':
      return 'speaking'
    case 'listening':
    case 'hearing':
    case 'transcribing':
      return 'listening'
    case 'thinking':
      return 'thinking'
    case 'working':
      return 'working'
    case 'muted':
      return 'sleeping'
    case 'connecting':
    case 'interrupted':
    case 'error':
      return 'observing'
  }
}

function filterEventsForTurn<T extends { readonly turnId?: string }>(
  events: ReadonlyArray<T>,
  executingTurnId?: string | null,
): ReadonlyArray<T> {
  if (!executingTurnId) return events
  const matching = events.filter((ev) => ev.turnId === executingTurnId)
  if (matching.length > 0) return matching
  return events.filter((ev) => !ev.turnId)
}

/**
 * Pure mapping from live turn events + running/voice/pause/approval signals to `PulseSemanticState`.
 */
export function deriveLivePulseAvatarState(
  input: DerivePulseAvatarStateInput,
): PulseSemanticState {
  if (input.voiceOpen && input.voicePhase) {
    return mapVoicePhaseToAvatarState(input.voicePhase)
  }

  if (input.awaitingTurnApproval) {
    return 'alert'
  }

  const events = input.events ?? []

  if (input.running) {
    const turnEvents = filterEventsForTurn(events, input.executingTurnId)

    for (let i = turnEvents.length - 1; i >= 0; i -= 1) {
      const ev = turnEvents[i]
      const evType = String(ev.type || '')

      if (APPROVAL_RESOLVED_EVENT_TYPES.has(evType)) {
        continue
      }
      if (
        APPROVAL_EVENT_TYPES.has(evType) ||
        ev.state === 'waiting_user' ||
        (Array.isArray(ev.questions) && ev.questions.length > 0 && !ev.questionsAnswered) ||
        Boolean(ev.mcpApproval) ||
        Boolean(ev.pluginApproval)
      ) {
        return 'alert'
      }

      if (WORKING_EVENT_TYPES.has(evType) || ev.state === 'waiting_tool' || ev.state === 'waiting_agent') {
        return 'working'
      }

      if (evType === 'assistant.delta') {
        const text = typeof ev.delta === 'string' ? ev.delta : typeof ev.content === 'string' ? ev.content : ''
        if (text.length > 0 || ev.state === 'speaking') {
          return 'speaking'
        }
        return 'thinking'
      }

      if (
        THINKING_EVENT_TYPES.has(evType) ||
        ev.phase === 'thinking' ||
        TOOL_END_EVENT_TYPES.has(evType)
      ) {
        return 'thinking'
      }

      if (TERMINAL_EVENT_TYPES.has(evType)) {
        break
      }
    }

    return 'thinking'
  }

  if (input.justCompleted) {
    return 'happy'
  }

  if (input.pulseStatus === 'paused' || input.pulseStatus === 'sleeping') {
    return 'sleeping'
  }

  if ((input.pendingInitiativesCount ?? 0) > 0) {
    return 'alert'
  }

  return 'idle'
}

export type WorkingDetailEventLike = {
  readonly type: ConversationActivityEvent['type']
  readonly turnId?: string
  readonly toolName?: string
  readonly tool?: string
  readonly label?: string
  readonly title?: string
  readonly summary?: string
}

export function extractLiveWorkingDetail(
  events: ReadonlyArray<WorkingDetailEventLike>,
  executingTurnId?: string | null,
): string | null {
  const turnEvents = filterEventsForTurn(events, executingTurnId)
  for (let i = turnEvents.length - 1; i >= 0; i -= 1) {
    const ev = turnEvents[i]
    const evType = String(ev.type || '')
    if (TOOL_END_EVENT_TYPES.has(evType) || evType === 'assistant.delta') {
      return null
    }
    if (WORKING_EVENT_TYPES.has(evType)) {
      const candidate =
        (typeof ev.label === 'string' && ev.label.trim()) ||
        (typeof ev.title === 'string' && ev.title.trim()) ||
        (typeof ev.toolName === 'string' && ev.toolName.trim()) ||
        (typeof ev.tool === 'string' && ev.tool.trim()) ||
        (typeof ev.summary === 'string' && ev.summary.trim()) ||
        ''
      if (!candidate) return null
      return candidate.length > 48 ? `${candidate.slice(0, 47).trimEnd()}…` : candidate
    }
  }
  return null
}

export type UseLivePulseAvatarStateOptions = Omit<DerivePulseAvatarStateInput, 'justCompleted'> & {
  readonly happyDurationMs?: number
  readonly turnFailedOrCancelled?: boolean
}

/**
 * React hook wrapping `deriveLivePulseAvatarState` with the ~1.5s `happy` celebration
 * beat when a live turn finishes cleanly.
 */
export function useLivePulseAvatarState(
  options: UseLivePulseAvatarStateOptions,
): PulseSemanticState {
  const {
    events,
    executingTurnId,
    running,
    awaitingTurnApproval,
    voiceOpen,
    voicePhase,
    pulseStatus,
    pendingInitiativesCount,
    happyDurationMs = PULSE_TURN_HAPPY_DURATION_MS,
    turnFailedOrCancelled = false,
  } = options

  const isNowRunning = Boolean(running)
  const [prevRunning, setPrevRunning] = useState<boolean>(isNowRunning)
  const [celebrationToken, setCelebrationToken] = useState<number>(0)
  const [expiredToken, setExpiredToken] = useState<number>(0)

  if (prevRunning !== isNowRunning) {
    setPrevRunning(isNowRunning)
    if (prevRunning && !isNowRunning && !turnFailedOrCancelled) {
      setCelebrationToken((n) => n + 1)
    }
  }

  const justCompleted = !isNowRunning && celebrationToken > expiredToken

  useEffect(() => {
    if (!justCompleted) return
    const token = celebrationToken
    const timer = setTimeout(() => {
      setExpiredToken(token)
    }, happyDurationMs)
    return () => clearTimeout(timer)
  }, [celebrationToken, happyDurationMs, justCompleted])

  return useMemo(
    () =>
      deriveLivePulseAvatarState({
        events,
        executingTurnId,
        running,
        awaitingTurnApproval,
        voiceOpen,
        voicePhase,
        pulseStatus,
        pendingInitiativesCount,
        justCompleted,
      }),
    [
      awaitingTurnApproval,
      events,
      executingTurnId,
      justCompleted,
      pendingInitiativesCount,
      pulseStatus,
      running,
      voiceOpen,
      voicePhase,
    ],
  )
}
