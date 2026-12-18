import { useCallback, useEffect, useRef, useState, type JSX } from 'react'
import { AnimatePresence, useReducedMotion } from 'motion/react'
import { useNavigate } from 'react-router-dom'
import type { ApiClient } from '../../api/client'
import { useTheme } from '../../app/ThemeContext'
import { useWorkspaceShellContext } from '../../app/WorkspaceShellContext'
import {
  DEFAULT_PLUSH_PRESET,
  resolvePulseAvatarIdentity,
} from '../../components/PulseAvatar'
import { useI18n } from '../../i18n'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import { usePulseLive } from './PulseLiveContext'
import { openPulseConversation } from './pulseNavigation'
import {
  PULSE_MESSAGE_EVENT,
  upsertPulseToastStack,
  type ParsedPulseMessageNotice,
  type PulseToastItem,
} from './pulseMessageNotice'
import { PulseProactiveToast } from './PulseProactiveToast'

export type PulseToastHostProps = {
  client?: ApiClient | null
  autoDismissMs?: number
}

function hasBlockingModalOutsideToastHost(hostEl: HTMLElement | null): boolean {
  if (typeof document === 'undefined') return false
  const modals = document.querySelectorAll('[role="dialog"][aria-modal="true"], dialog[open]')
  for (let i = 0; i < modals.length; i += 1) {
    const modal = modals[i]
    if (!hostEl || !hostEl.contains(modal)) {
      return true
    }
  }
  return false
}

export function PulseToastHost({
  client,
  autoDismissMs,
}: PulseToastHostProps): JSX.Element {
  const { t } = useI18n()
  const navigate = useNavigate()
  const { reduceMotion: themeReduceMotion } = useTheme()
  const osReduceMotion = useReducedMotion()
  const effectiveReducedMotion = Boolean(themeReduceMotion || osReduceMotion)
  const { slots } = useWorkspaceShellContext()
  const { pulses, primaryPulse } = usePulseLive()

  const hostRef = useRef<HTMLElement | null>(null)
  const activeConvId = slots.activeConversationId?.trim() || null
  const liveVoiceOpen = Boolean(slots.liveVoiceOpen)
  const visibleActiveConvId = liveVoiceOpen ? null : activeConvId
  const visibleActiveConvIdRef = useRef<string | null>(visibleActiveConvId)
  useEffect(() => {
    visibleActiveConvIdRef.current = visibleActiveConvId
  }, [visibleActiveConvId])

  const [toasts, setToasts] = useState<PulseToastItem[]>([])

  const dismissToast = useCallback((toastId: string) => {
    setToasts((prev) => prev.filter((item) => item.toastId !== toastId))
  }, [])

  // Subscribe to DOM event emitted by the central Pulse notice dispatcher
  useEffect(() => {
    if (typeof window === 'undefined') return

    const handlePulseMessage = (rawEvent: Event) => {
      const custom = rawEvent as CustomEvent<ParsedPulseMessageNotice | undefined>
      const detail = custom.detail
      if (!detail || !detail.messageId) return
      const currentVisibleConvId = visibleActiveConvIdRef.current
      if (currentVisibleConvId && detail.conversationId === currentVisibleConvId) {
        return
      }
      setToasts((prev) => upsertPulseToastStack(prev, detail, Date.now()))
    }

    window.addEventListener(PULSE_MESSAGE_EVENT, handlePulseMessage)
    return () => {
      window.removeEventListener(PULSE_MESSAGE_EVENT, handlePulseMessage)
    }
  }, [])

  // Permanently purge toasts belonging to the visible active conversation so stale notices never return
  if (
    visibleActiveConvId &&
    toasts.some((item) => item.conversationId === visibleActiveConvId)
  ) {
    setToasts((prev) => prev.filter((item) => item.conversationId !== visibleActiveConvId))
  }

  // Escape dismisses the top-most visible toast only when nothing else consumed Escape
  useEffect(() => {
    if (toasts.length === 0 || typeof window === 'undefined') return

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) return
      if (isKeyboardCaptureEvent(event)) return
      if (event.key !== 'Escape') return

      const hostEl = hostRef.current
      const focusInsideToast = Boolean(
        hostEl && document.activeElement && hostEl.contains(document.activeElement),
      )
      if (!focusInsideToast && hasBlockingModalOutsideToastHost(hostEl)) {
        return
      }

      const topId = toasts[0]?.toastId
      if (!topId) return
      event.preventDefault()
      setToasts((prev) => prev.filter((item) => item.toastId !== topId))
    }

    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [toasts])

  const handleOpenToast = useCallback(
    (item: PulseToastItem) => {
      dismissToast(item.toastId)

      const matchedById = item.pulseId
        ? pulses.find((p) => p.pulse_id === item.pulseId) ?? null
        : null
      const matchedByConv = item.conversationId
        ? pulses.find((p) => p.primary_conversation_id === item.conversationId) ?? null
        : null
      const matchedPulse = matchedById ?? matchedByConv

      const isNonPrimaryConversation = Boolean(
        matchedPulse?.primary_conversation_id &&
          item.conversationId &&
          matchedPulse.primary_conversation_id !== item.conversationId,
      )

      if (isNonPrimaryConversation && item.conversationId) {
        navigate(`/chats/${encodeURIComponent(item.conversationId)}`)
        return
      }

      const canonicalPulseId = matchedPulse?.pulse_id ?? item.pulseId ?? null
      if (canonicalPulseId) {
        navigate(`/pulse/${encodeURIComponent(canonicalPulseId)}`)
        return
      }

      if (item.conversationId) {
        navigate(`/chats/${encodeURIComponent(item.conversationId)}`)
        return
      }

      if (client) {
        void openPulseConversation(client, navigate, {
          pulseId: primaryPulse?.pulse_id,
        })
      }
    },
    [client, dismissToast, navigate, primaryPulse?.pulse_id, pulses],
  )

  return (
    <section
      ref={hostRef}
      role="status"
      aria-live="polite"
      aria-atomic="false"
      aria-label={t('pulse.toast.regionLabel')}
      className="pulse-toast-host"
      data-testid="pulse-toast-host"
    >
      <AnimatePresence initial={false}>
        {toasts.map((toast, idx) => {
          const matchedPulse =
            (toast.pulseId
              ? pulses.find((p) => p.pulse_id === toast.pulseId)
              : null) ??
            (toast.conversationId
              ? pulses.find((p) => p.primary_conversation_id === toast.conversationId)
              : null) ??
            primaryPulse

          const identity = matchedPulse
            ? resolvePulseAvatarIdentity(
                matchedPulse.mascot_family,
                matchedPulse.mascot_preset,
                matchedPulse.mascot_config,
              )
            : { family: 'plush' as const, preset: DEFAULT_PLUSH_PRESET }

          return (
            <PulseProactiveToast
              key={toast.toastId}
              item={toast}
              stackIndex={idx}
              family={identity.family}
              preset={identity.preset}
              mascotConfig={matchedPulse?.mascot_config ?? null}
              reducedMotion={effectiveReducedMotion}
              autoDismissMs={autoDismissMs}
              onOpen={handleOpenToast}
              onDismiss={dismissToast}
            />
          )
        })}
      </AnimatePresence>
    </section>
  )
}
