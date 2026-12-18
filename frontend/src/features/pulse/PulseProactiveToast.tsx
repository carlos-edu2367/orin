import { useEffect, useId, useRef, useState, type JSX } from 'react'
import { motion } from 'motion/react'
import {
  DEFAULT_PLUSH_PRESET,
  PulseAvatar,
  type PulseAvatarFamily,
  type PulseSemanticState,
} from '../../components/PulseAvatar'
import { useI18n } from '../../i18n'
import {
  PULSE_TOAST_AUTO_DISMISS_MS,
  type PulseToastItem,
} from './pulseMessageNotice'
import './pulseToast.css'

export type PulseProactiveToastProps = {
  item: PulseToastItem
  stackIndex: number
  family?: PulseAvatarFamily
  preset?: string
  mascotConfig?: Record<string, unknown> | null
  reducedMotion?: boolean
  autoDismissMs?: number
  onOpen: (item: PulseToastItem) => void
  onDismiss: (toastId: string) => void
}

const HAPPY_ENTRANCE_BEAT_MS = 950

export function PulseProactiveToast({
  item,
  stackIndex,
  family = 'plush',
  preset = DEFAULT_PLUSH_PRESET,
  mascotConfig = null,
  reducedMotion = false,
  autoDismissMs = PULSE_TOAST_AUTO_DISMISS_MS,
  onOpen,
  onDismiss,
}: PulseProactiveToastProps): JSX.Element {
  const { t } = useI18n()
  const baseId = useId()
  const [paused, setPaused] = useState(false)
  const [settledUpdateKey, setSettledUpdateKey] = useState<number | null>(null)

  const remainingMsRef = useRef<number>(autoDismissMs)
  const startedAtMsRef = useRef<number>(0)

  // Reset remaining auto-dismiss timer when a coalesced update refreshes this toast
  useEffect(() => {
    remainingMsRef.current = autoDismissMs
    startedAtMsRef.current = Date.now()
  }, [autoDismissMs, item.lastUpdatedAtMs])

  // Avatar jumps in as `happy`, then transitions to `speaking` after entrance beat
  useEffect(() => {
    if (reducedMotion) {
      return
    }
    const targetKey = item.lastUpdatedAtMs
    const timer = setTimeout(() => {
      setSettledUpdateKey(targetKey)
    }, HAPPY_ENTRANCE_BEAT_MS)
    return () => clearTimeout(timer)
  }, [item.lastUpdatedAtMs, reducedMotion])

  const avatarState: PulseSemanticState = reducedMotion
    ? 'idle'
    : settledUpdateKey === item.lastUpdatedAtMs
      ? 'speaking'
      : 'happy'

  // Auto-dismiss after 8s with pause on hover / keyboard focus (WCAG 2.2.1)
  useEffect(() => {
    if (paused || autoDismissMs <= 0) return

    startedAtMsRef.current = Date.now()
    const delay = Math.max(250, remainingMsRef.current)
    const timer = setTimeout(() => {
      onDismiss(item.toastId)
    }, delay)

    return () => {
      clearTimeout(timer)
      const elapsed = Date.now() - startedAtMsRef.current
      remainingMsRef.current = Math.max(250, remainingMsRef.current - elapsed)
    }
  }, [autoDismissMs, item.lastUpdatedAtMs, item.toastId, onDismiss, paused])

  const extraCount = item.count > 1 ? item.count - 1 : 0
  const stackModifier =
    stackIndex === 1
      ? ' pulse-proactive-toast--stacked-1'
      : stackIndex >= 2
        ? ' pulse-proactive-toast--stacked-2'
        : ''

  const nameId = `${baseId}-name`
  const countId = `${baseId}-count`
  const previewId = `${baseId}-preview`
  const anchorId = `${baseId}-anchor`
  const actionId = `${baseId}-action`
  const labelledByIds = [
    nameId,
    extraCount > 0 ? countId : null,
    previewId,
    item.anchorLabel ? anchorId : null,
    actionId,
  ]
    .filter(Boolean)
    .join(' ')

  return (
    <motion.div
      layout={!reducedMotion}
      className={`pulse-proactive-toast${stackModifier}`}
      data-testid="pulse-proactive-toast"
      data-toast-id={item.toastId}
      data-message-id={item.messageId}
      initial={
        reducedMotion
          ? { opacity: 0 }
          : { opacity: 0, y: 20, scale: 0.94 }
      }
      animate={
        reducedMotion
          ? { opacity: 1 }
          : {
              opacity: 1,
              y: 0,
              scale: stackIndex === 0 ? 1 : Math.max(0.94, 1 - stackIndex * 0.025),
            }
      }
      exit={
        reducedMotion
          ? { opacity: 0, transition: { duration: 0.12 } }
          : {
              opacity: 0,
              y: 8,
              scale: 0.96,
              transition: { duration: 0.16, ease: [0.4, 0, 1, 1] },
            }
      }
      transition={
        reducedMotion
          ? { duration: 0.12 }
          : { type: 'spring', stiffness: 420, damping: 28, mass: 0.8 }
      }
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setPaused(false)
        }
      }}
    >
      <button
        type="button"
        className="pulse-proactive-toast__open-area"
        data-testid="pulse-toast-open"
        aria-labelledby={labelledByIds}
        onClick={() => onOpen(item)}
      >
        <motion.span
          className="pulse-proactive-toast__avatar-wrap"
          initial={reducedMotion ? false : { y: 12, scale: 0.72, opacity: 0 }}
          animate={{ y: 0, scale: 1, opacity: 1 }}
          transition={
            reducedMotion
              ? { duration: 0.12 }
              : { type: 'spring', stiffness: 460, damping: 18, delay: 0.04 }
          }
        >
          <PulseAvatar
            family={family}
            preset={preset}
            config={mascotConfig}
            state={avatarState}
            size={48}
            name={item.pulseName}
            reducedMotion={reducedMotion || undefined}
            decorative
            testId="pulse-toast-avatar"
          />
        </motion.span>

        <span className="pulse-proactive-toast__body">
          <span className="pulse-proactive-toast__header">
            <span id={nameId} className="pulse-proactive-toast__name" data-testid="pulse-toast-name">
              {item.pulseName}
            </span>
            {extraCount > 0 ? (
              <span id={countId} className="pulse-proactive-toast__count" data-testid="pulse-toast-count">
                {t('pulse.toast.batchedCount', { count: extraCount })}
              </span>
            ) : null}
          </span>

          <p id={previewId} className="pulse-proactive-toast__preview" data-testid="pulse-toast-preview">
            {item.preview}
          </p>

          {item.anchorLabel ? (
            <p id={anchorId} className="pulse-proactive-toast__anchor" data-testid="pulse-toast-anchor">
              {t('pulse.toast.becauseOf', { label: item.anchorLabel })}
            </p>
          ) : null}

          <span id={actionId} className="pulse-proactive-toast__sr-only">
            {t('pulse.toast.openAction')}
          </span>
        </span>
      </button>

      <button
        type="button"
        className="pulse-proactive-toast__close"
        data-testid="pulse-toast-dismiss"
        aria-label={t('pulse.toast.dismissAria')}
        onClick={() => onDismiss(item.toastId)}
      >
        <svg
          width="14"
          height="14"
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M4 4l8 8M12 4l-8 8" />
        </svg>
      </button>
    </motion.div>
  )
}
