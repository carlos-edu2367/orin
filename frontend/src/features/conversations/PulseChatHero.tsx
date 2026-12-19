import { useEffect, useMemo, useRef, type JSX, type RefObject } from 'react'
import type { PulseLastCycle } from '../../api/pulses'
import { useTheme } from '../../app/ThemeContext'
import {
  PulseAvatar,
  type PulseAvatarFamily,
  type PulseSemanticState,
} from '../../components/PulseAvatar'
import { useI18n } from '../../i18n'
import './pulseChat.css'

export type PulseChatHeroProps = {
  displayName: string
  family?: PulseAvatarFamily
  preset?: string
  mascotConfig?: Record<string, unknown> | null
  state: PulseSemanticState
  lastCycle?: PulseLastCycle | null
  workingDetail?: string | null
  running?: boolean
  /** Initiatives waiting on the person; the Pulse lists them in this chat. */
  pendingCount?: number
  layoutId?: string
  scrollContainerRef?: RefObject<HTMLElement | null>
  onCollapsedChange?: (collapsed: boolean) => void
  onOpenStudio?: () => void
}

const SCROLL_COLLAPSE_RANGE_PX = 64
const COLLAPSE_ENTER_PX = 52
const COLLAPSE_EXIT_PX = 24

export function formatLastCycleTime(isoTimestamp: string, locale: string): string | null {
  if (!isoTimestamp) return null
  const parsed = new Date(isoTimestamp)
  if (Number.isNaN(parsed.getTime())) return null
  try {
    return new Intl.DateTimeFormat(locale, {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(parsed)
  } catch {
    const hh = String(parsed.getHours()).padStart(2, '0')
    const mm = String(parsed.getMinutes()).padStart(2, '0')
    return `${hh}:${mm}`
  }
}

export function PulseChatHero({
  displayName,
  family,
  preset,
  mascotConfig,
  state,
  lastCycle,
  workingDetail,
  running = false,
  pendingCount = 0,
  layoutId,
  scrollContainerRef,
  onCollapsedChange,
  onOpenStudio,
}: PulseChatHeroProps): JSX.Element {
  const { t, locale } = useI18n()
  const { reduceMotion } = useTheme()
  const heroRef = useRef<HTMLElement | null>(null)
  const collapsedRef = useRef<boolean>(false)
  const onCollapsedChangeRef = useRef(onCollapsedChange)

  useEffect(() => {
    onCollapsedChangeRef.current = onCollapsedChange
  }, [onCollapsedChange])

  useEffect(() => {
    const scroller = scrollContainerRef?.current
    if (!scroller) return

    let rafId: number | null = null

    const applyScroll = () => {
      rafId = null
      const top = Math.max(0, scroller.scrollTop)
      const progress = Math.min(1, top / SCROLL_COLLAPSE_RANGE_PX)
      if (heroRef.current) {
        heroRef.current.style.setProperty('--pulse-hero-progress', progress.toFixed(3))
      }

      const wasCollapsed = collapsedRef.current
      const nextCollapsed = wasCollapsed ? top > COLLAPSE_EXIT_PX : top >= COLLAPSE_ENTER_PX
      if (nextCollapsed !== wasCollapsed) {
        collapsedRef.current = nextCollapsed
        onCollapsedChangeRef.current?.(nextCollapsed)
      }
    }

    const onScroll = () => {
      if (rafId !== null) return
      rafId = window.requestAnimationFrame(applyScroll)
    }

    applyScroll()
    scroller.addEventListener('scroll', onScroll, { passive: true })
    return () => {
      scroller.removeEventListener('scroll', onScroll)
      if (rafId !== null) {
        window.cancelAnimationFrame(rafId)
      }
    }
  }, [scrollContainerRef])

  const resolvedName = displayName.trim() || t('pulse.aria.defaultName')

  const statusLine = useMemo((): string | null => {
    if (running) {
      if (state === 'working' || state === 'orchestrating') {
        const trimmedDetail = workingDetail?.trim()
        return trimmedDetail
          ? t('pulse.chat.hero.workingOn', { detail: trimmedDetail })
          : t('pulse.chat.hero.working')
      }
      if (state === 'speaking') {
        return t('pulse.chat.hero.speaking')
      }
      return t('pulse.chat.hero.thinking')
    }

    const pending = Math.max(0, Math.floor(pendingCount ?? 0))
    if (pending === 1) return t('pulse.chat.hero.pendingOne')
    if (pending > 1) return t('pulse.chat.hero.pendingMany', { count: String(pending) })

    if (!lastCycle || !lastCycle.at) {
      return null
    }

    const time = formatLastCycleTime(lastCycle.at, locale)
    if (!time) return null

    switch (lastCycle.outcome) {
      case 'delivered':
        return t('pulse.chat.hero.deliveredAt', { time })
      case 'skipped':
        return t('pulse.chat.hero.skippedAt', { time })
      case 'failed':
        return t('pulse.chat.hero.failedAt', { time })
      case 'silent':
      default:
        return t('pulse.chat.hero.silentAt', { time })
    }
  }, [lastCycle, locale, pendingCount, running, state, t, workingDetail])

  return (
    <header
      ref={heroRef}
      className={`pulse-chat-hero${reduceMotion ? ' pulse-chat-hero--reduced-motion' : ''}`}
      data-testid="pulse-chat-hero"
      data-pulse-hero-state={state}
    >
      <div className="pulse-chat-hero__inner">
        <div className="pulse-chat-hero__avatar-wrap">
          <PulseAvatar
            family={family}
            preset={preset}
            config={mascotConfig}
            state={state}
            size={72}
            name={resolvedName}
            layoutId={layoutId}
            reducedMotion={reduceMotion || undefined}
            testId="pulse-chat-hero-avatar"
          />
        </div>

        {onOpenStudio ? (
          <button
            type="button"
            className="pulse-chat-hero__name-btn"
            data-testid="pulse-chat-hero-trigger"
            aria-label={t('pulse.chat.hero.openStudioAria', { name: resolvedName })}
            onClick={onOpenStudio}
          >
            <span className="pulse-chat-hero__name-text">{resolvedName}</span>
            <span className="pulse-chat-hero__chevron" aria-hidden="true">
              ›
            </span>
          </button>
        ) : (
          <div className="pulse-chat-hero__name-static" data-testid="pulse-chat-hero-name">
            <span className="pulse-chat-hero__name-text">{resolvedName}</span>
          </div>
        )}

        <p
          className="pulse-chat-hero__status"
          data-testid="pulse-chat-hero-status"
          data-empty={statusLine ? 'false' : 'true'}
          aria-hidden="true"
        >
          {statusLine ?? ''}
        </p>
      </div>
    </header>
  )
}
