import type { NavigateFunction } from 'react-router-dom'
import type { ApiClient } from '../../api/client'
import { ensureFriendConversation } from '../../api/conversations'
import {
  ensurePulseConversation,
  listPulses,
  type PulseInstance,
} from '../../api/pulses'
import type { PulseSemanticState } from '../../components/PulseAvatar'

export const PULSE_UPDATED_EVENT = 'orin:pulse-updated'

export type OpenPulseConversationOptions = {
  pulseId?: string | null
  primaryPulseId?: string | null
  liveVoice?: boolean
  initialUtterance?: string
  prefill?: string
}

export function pulseAvatarLayoutId(pulseId?: string | null): string {
  const normalized = typeof pulseId === 'string' ? pulseId.trim() : ''
  return `orin-pulse-avatar:${normalized || 'primary'}`
}

/** Initiatives that wait on the person. Falls back to the broader pending count on older servers. */
export function awaitingUserCount(pulse: PulseInstance | null | undefined): number {
  if (!pulse) return 0
  return pulse.awaiting_user_initiatives_count ?? pulse.pending_initiatives_count ?? 0
}

export function derivePulseSemanticState(
  pulse: PulseInstance | null | undefined,
): PulseSemanticState {
  if (!pulse) return 'idle'
  if (pulse.status === 'paused' || pulse.status === 'sleeping') {
    return 'paused'
  }
  if (awaitingUserCount(pulse) > 0) {
    return 'needs_approval'
  }
  return 'idle'
}

export function emitPulseUpdatedEvent(detail?: unknown): void {
  if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') {
    return
  }
  window.dispatchEvent(new CustomEvent(PULSE_UPDATED_EVENT, { detail }))
}

export async function openPulseConversation(
  client: ApiClient,
  navigate: NavigateFunction,
  options?: OpenPulseConversationOptions,
): Promise<string | null> {
  let conversationId: string | null = null

  try {
    let targetId =
      (typeof options?.pulseId === 'string' && options.pulseId.trim()) ||
      (typeof options?.primaryPulseId === 'string' && options.primaryPulseId.trim()) ||
      ''

    if (!targetId) {
      const response = await listPulses(client)
      const primary =
        response.items.find((item) => item.is_primary) ?? response.items[0] ?? null
      targetId = primary?.pulse_id ?? ''
    }

    if (targetId) {
      const ensured = await ensurePulseConversation(client, targetId)
      conversationId = ensured.conversation_id
    }
  } catch {
    conversationId = null
  }

  if (!conversationId) {
    try {
      const fallback = await ensureFriendConversation(client)
      conversationId = fallback.conversation_id
    } catch {
      return null
    }
  }

  if (!conversationId) {
    return null
  }

  const state: Record<string, unknown> = {
    openLiveVoice: Boolean(options?.liveVoice),
  }
  if (typeof options?.initialUtterance === 'string' && options.initialUtterance.length > 0) {
    state.initialLiveUtterance = options.initialUtterance
  }
  if (typeof options?.prefill === 'string' && options.prefill.length > 0) {
    state.prefill = options.prefill
  }

  navigate(`/chats/${encodeURIComponent(conversationId)}`, { state })
  return conversationId
}
