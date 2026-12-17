import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { Location, NavigateFunction } from 'react-router-dom'
import type { ApiClient } from '../../../api/client'
import {
  getFriendPersona,
  isPulseOrFriendMode,
  type Conversation,
  type ConversationMessage,
  type ConversationMode,
  type FriendPersonaState,
} from '../../../api/conversations'
import { listPulses, type PulseInstance } from '../../../api/pulses'
import {
  resolveMascotFromLegacyOrbTheme,
  resolvePulseAvatarIdentity,
} from '../../../components/PulseAvatar'
import { setVoiceKeepAwake } from '../../../lib/voiceKeepAwake'
import { usePulseLive } from '../../pulse/PulseLiveContext'
import type { ConversationActivityEvent } from '../activityTypes'
import { isInternalSystemMessage } from '../internalMessages'
import type { LiveVoiceTranscriptItem } from '../LiveVoiceStage'

const ACTIVE_DELEGATED_SESSION_STATUSES = new Set([
  'running',
  'queued',
  'waiting',
  'in_progress',
])

export type UseChatVoiceAndSceneOptions = {
  client: ApiClient
  conversationId: string
  conversationPath: string
  conversationMode: ConversationMode
  conversation: Conversation | null
  messages: ConversationMessage[]
  events: ConversationActivityEvent[]
  running: boolean
  location: Location
  navigate: NavigateFunction
  wakeWordEnabled?: boolean
  pulseIdOverride?: string | null
}

export function useChatVoiceAndScene({
  client,
  conversationId,
  conversationPath,
  conversationMode,
  conversation,
  messages,
  events,
  running,
  location,
  navigate,
  wakeWordEnabled = false,
  pulseIdOverride = null,
}: UseChatVoiceAndSceneOptions) {
  const { pulses, primaryPulse, upsertPulseLocal } = usePulseLive()
  const [pulseStudioOpen, setPulseStudioOpen] = useState(false)
  const [fetchedPulse, setFetchedPulse] = useState<PulseInstance | null>(null)
  const [localPulseOverride, setLocalPulseOverride] = useState<PulseInstance | null>(null)
  const [friendPersona, setFriendPersona] = useState<FriendPersonaState | null>(null)
  const [liveVoiceOpen, setLiveVoiceOpen] = useState(false)
  const [liveVoiceSettingsOpen, setLiveVoiceSettingsOpen] = useState(false)
  const pendingWakeUtteranceRef = useRef<string | null>(null)

  const isPulseConversation = isPulseOrFriendMode(conversationMode)

  const activePulse: PulseInstance | null = useMemo(() => {
    if (pulseIdOverride) {
      const matchedFromContext =
        pulses.find((p) => p.pulse_id === pulseIdOverride) ?? null
      if (
        localPulseOverride &&
        localPulseOverride.pulse_id === pulseIdOverride
      ) {
        return localPulseOverride
      }
      if (matchedFromContext) return matchedFromContext
      if (fetchedPulse && fetchedPulse.pulse_id === pulseIdOverride) {
        return fetchedPulse
      }
      return null
    }

    const fromContext =
      pulses.find((p) => p.primary_conversation_id === conversationId) ??
      primaryPulse ??
      null
    if (
      localPulseOverride &&
      (!fromContext || localPulseOverride.pulse_id === fromContext.pulse_id)
    ) {
      return localPulseOverride
    }
    return fromContext ?? fetchedPulse
  }, [conversationId, fetchedPulse, localPulseOverride, primaryPulse, pulseIdOverride, pulses])

  const setActivePulse = useCallback(
    (pulse: PulseInstance | null) => {
      setLocalPulseOverride(pulse)
      if (pulse) {
        setFetchedPulse(pulse)
        upsertPulseLocal(pulse)
      }
    },
    [upsertPulseLocal],
  )

  const pulseDisplayName =
    activePulse?.display_name ||
    friendPersona?.display_name ||
    (isPulseConversation ? conversation?.title : undefined) ||
    'Orin'

  const pulseUserNickname =
    activePulse?.user_nickname || friendPersona?.user_nickname || ''

  const legacyOrbTheme = friendPersona?.orb_theme ?? null
  const resolvedAvatar = useMemo(() => {
    if (activePulse) {
      return resolvePulseAvatarIdentity(
        activePulse.mascot_family,
        activePulse.mascot_preset,
      )
    }
    if (legacyOrbTheme) {
      return resolveMascotFromLegacyOrbTheme(legacyOrbTheme)
    }
    return resolvePulseAvatarIdentity('orb', 'aura')
  }, [activePulse, legacyOrbTheme])

  const pulseMascotFamily = resolvedAvatar.family
  const pulseMascotPreset = resolvedAvatar.preset
  const pulseResponseLanguage = activePulse?.response_language ?? null

  const voiceActive = Boolean(liveVoiceOpen || wakeWordEnabled)

  // Notify Electron desktop bridge through owner-tracked coordinator so opening/closing
  // a chat never cancels wake-word or live voice held by another owner (B-12 / DT-03).
  useEffect(() => {
    const ownerId = `chat-voice:${conversationId || 'active'}`
    setVoiceKeepAwake(ownerId, voiceActive)
    return () => {
      setVoiceKeepAwake(ownerId, false)
    }
  }, [conversationId, voiceActive])

  // Auto-open LiveVoiceStage when navigated from background wake word (`?live=1` or `orin:open-friend-live`).
  useEffect(() => {
    const params = new URLSearchParams(location.search)
    const locState = (location.state as { openLiveVoice?: boolean; initialLiveUtterance?: string } | null) ?? null
    const wantsLive = params.get('live') === '1' || Boolean(locState?.openLiveVoice)
    if (!wantsLive) return
    const utterance = (params.get('utterance') ?? locState?.initialLiveUtterance ?? '').trim()
    if (utterance) {
      pendingWakeUtteranceRef.current = utterance
    }
    queueMicrotask(() => setLiveVoiceOpen(true))
    navigate(conversationPath, { replace: true, state: null })
  }, [conversationPath, location.search, location.state, navigate])

  useEffect(() => {
    const onOpenFriendLive = (event: Event) => {
      const detail = (event as CustomEvent<{ conversationId?: string; commandRemainder?: string }>).detail
      if (detail?.conversationId && detail.conversationId !== conversationId) return
      const remainder = detail?.commandRemainder?.trim() ?? ''
      if (remainder) {
        pendingWakeUtteranceRef.current = remainder
      }
      queueMicrotask(() => setLiveVoiceOpen(true))
    }
    window.addEventListener('orin:open-friend-live', onOpenFriendLive)
    return () => window.removeEventListener('orin:open-friend-live', onOpenFriendLive)
  }, [conversationId])

  // Load the active Pulse when not already populated by PulseLiveProvider, with silent
  // fallback to legacy `/v1/friend/persona` so isolated tests without `/v1/pulses` still pass.
  useEffect(() => {
    if (!isPulseConversation && !liveVoiceOpen && !pulseStudioOpen) return
    if (pulses.length > 0) return
    const controller = new AbortController()
    let active = true

    const fallbackToFriendPersona = () => {
      getFriendPersona(client, controller.signal)
        .then((persona) => {
          if (active && !controller.signal.aborted) {
            setFriendPersona(persona)
          }
        })
        .catch(() => {})
    }

    listPulses(client, { signal: controller.signal })
      .then((res) => {
        if (!active || controller.signal.aborted) return
        const matched = pulseIdOverride
          ? (res.items.find((p) => p.pulse_id === pulseIdOverride) ?? null)
          : (res.items.find((p) => p.primary_conversation_id === conversationId) ??
              res.items.find((p) => p.is_primary) ??
              res.items[0] ??
              null)
        if (matched) {
          setFetchedPulse(matched)
          return
        }
        if (!pulseIdOverride) {
          fallbackToFriendPersona()
        }
      })
      .catch(() => {
        if (!active || controller.signal.aborted) return
        if (!pulseIdOverride) {
          fallbackToFriendPersona()
        }
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [client, conversationId, isPulseConversation, liveVoiceOpen, pulseIdOverride, pulseStudioOpen, pulses.length])

  const liveVoiceTranscriptItems = useMemo<LiveVoiceTranscriptItem[]>(() => {
    const turnMap = new Map((conversation?.turns ?? []).map((t) => [t.turn_id, t]))
    return messages
      .filter(
        (m): m is ConversationMessage & { role: 'user' | 'assistant' } =>
          (m.role === 'user' || m.role === 'assistant') &&
          !isInternalSystemMessage(m) &&
          m.content.trim().length > 0,
      )
      .slice(-12)
      .map((m) => {
        const rawCreatedAt =
          (m as { created_at?: string }).created_at ??
          (m.turn_id ? turnMap.get(m.turn_id)?.created_at : undefined)
        return {
          id: m.message_id,
          role: m.role === 'user' ? 'user' : 'assistant',
          content: m.content,
          timestamp: rawCreatedAt,
        }
      })
  }, [conversation?.turns, messages])

  const latestDelegatedCodeSession = useMemo(() => {
    const latest =
      [...events].reverse().find((ev) => Boolean(ev.delegatedCodeSession))?.delegatedCodeSession ?? null
    if (!latest) return null
    const status = String(latest.status ?? '').trim().toLowerCase()
    return ACTIVE_DELEGATED_SESSION_STATUSES.has(status) ? latest : null
  }, [events])

  const liveWorkingStatus = useMemo(() => {
    if (!running) return null
    const latestTool = [...events].reverse().find((event) => event.kind === 'tool' && !event.parentAgentId)
    return latestTool && latestTool.state === 'working' ? latestTool.summary || null : null
  }, [events, running])

  return {
    activePulse,
    setActivePulse,
    pulseStudioOpen,
    setPulseStudioOpen,
    pulseDisplayName,
    pulseUserNickname,
    pulseMascotFamily,
    pulseMascotPreset,
    pulseResponseLanguage,
    friendSoulOpen: pulseStudioOpen,
    setFriendSoulOpen: setPulseStudioOpen,
    friendPersona,
    setFriendPersona,
    liveVoiceOpen,
    setLiveVoiceOpen,
    liveVoiceSettingsOpen,
    setLiveVoiceSettingsOpen,
    pendingWakeUtteranceRef,
    friendDisplayName: pulseDisplayName,
    voiceActive,
    liveVoiceTranscriptItems,
    latestDelegatedCodeSession,
    liveWorkingStatus,
  }
}
