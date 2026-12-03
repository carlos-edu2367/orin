import { useEffect, useMemo, useRef, useState } from 'react'
import type { Location, NavigateFunction } from 'react-router-dom'
import type { ApiClient } from '../../../api/client'
import {
  getFriendPersona,
  listFriendMemories,
  type Conversation,
  type ConversationMessage,
  type ConversationMode,
  type FriendMemoryEntry,
  type FriendPersonaState,
} from '../../../api/conversations'
import type { ConversationActivityEvent } from '../activityTypes'
import type { LiveVoiceTranscriptItem } from '../LiveVoiceStage'
import { setVoiceKeepAwake } from '../../../lib/voiceKeepAwake'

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
}: UseChatVoiceAndSceneOptions) {
  const [friendSoulOpen, setFriendSoulOpen] = useState(false)
  const [friendPersona, setFriendPersona] = useState<FriendPersonaState | null>(null)
  const [friendMemories, setFriendMemories] = useState<FriendMemoryEntry[]>([])
  const [liveVoiceOpen, setLiveVoiceOpen] = useState(false)
  const [liveVoiceSettingsOpen, setLiveVoiceSettingsOpen] = useState(false)
  const pendingWakeUtteranceRef = useRef<string | null>(null)

  const friendDisplayName =
    friendPersona?.display_name || (conversationMode === 'friend' ? conversation?.title : undefined) || 'Orin'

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

  // The persona is the friend conversation's identity: load it with the conversation or when live voice opens.
  useEffect(() => {
    if (conversationMode !== 'friend' && !liveVoiceOpen) return
    const controller = new AbortController()
    getFriendPersona(client, controller.signal).then(setFriendPersona).catch(() => {})
    return () => controller.abort()
  }, [client, conversationMode, conversationId, liveVoiceOpen])

  useEffect(() => {
    if (!friendSoulOpen) return
    const controller = new AbortController()
    getFriendPersona(client, controller.signal).then(setFriendPersona).catch(() => {})
    listFriendMemories(client, controller.signal).then(setFriendMemories).catch(() => {})
    return () => controller.abort()
  }, [client, friendSoulOpen])

  const liveVoiceTranscriptItems = useMemo<LiveVoiceTranscriptItem[]>(() => {
    const turnMap = new Map((conversation?.turns ?? []).map((t) => [t.turn_id, t]))
    return messages
      .filter(
        (m): m is ConversationMessage & { role: 'user' | 'assistant' } =>
          (m.role === 'user' || m.role === 'assistant') && m.content.trim().length > 0,
      )
      .slice(-6)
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

  const latestDelegatedCodeSession = useMemo(
    () => [...events].reverse().find((ev) => Boolean(ev.delegatedCodeSession))?.delegatedCodeSession ?? null,
    [events],
  )

  const liveWorkingStatus = useMemo(() => {
    if (!running) return null
    const latestTool = [...events].reverse().find((event) => event.kind === 'tool' && !event.parentAgentId)
    return latestTool && latestTool.state === 'working' ? latestTool.summary || null : null
  }, [events, running])

  return {
    friendSoulOpen,
    setFriendSoulOpen,
    friendPersona,
    setFriendPersona,
    friendMemories,
    setFriendMemories,
    liveVoiceOpen,
    setLiveVoiceOpen,
    liveVoiceSettingsOpen,
    setLiveVoiceSettingsOpen,
    pendingWakeUtteranceRef,
    friendDisplayName,
    voiceActive,
    liveVoiceTranscriptItems,
    latestDelegatedCodeSession,
    liveWorkingStatus,
  }
}
