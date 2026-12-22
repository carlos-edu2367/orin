import { useEffect, useRef, useState } from 'react'
import { motion } from 'motion/react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { ApiError } from '../../api/errors'
import type {
  InitiativeDecisionInput,
  PulseInitiative,
  PulseInitiativeKind,
  PulseInitiativeState,
  PulseInitiativeUrgency,
} from '../../api/pulses'
import { useTheme } from '../../app/ThemeContext'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import { useUserPreferences } from '../../app/UserPreferencesContext'
import { useI18n, type TranslationKey } from '../../i18n'
import { motionTransition, ORIN_SPRING_SNAPPY } from '../../styles/motion'
import './pulseWorkspace.css'

export type PulseInitiativeCardProps = {
  initiative: PulseInitiative
  onDecide: (
    initiative: PulseInitiative,
    input: InitiativeDecisionInput,
  ) => Promise<void> | void
  onTalkAbout: (initiative: PulseInitiative) => void
  onOpenInCode?: (initiative: PulseInitiative) => void
  busy?: boolean
  className?: string
}

const KIND_LABEL_KEYS: Record<PulseInitiativeKind, TranslationKey> = {
  discovery: 'pulse.initiatives.kinds.discovery',
  proposal: 'pulse.initiatives.kinds.proposal',
  investigation: 'pulse.initiatives.kinds.investigation',
  code_preparation: 'pulse.initiatives.kinds.code_preparation',
  blocked_followup: 'pulse.initiatives.kinds.blocked_followup',
  objective_suggestion: 'pulse.initiatives.kinds.objective_suggestion',
  daily_digest: 'pulse.initiatives.kinds.daily_digest',
  feed_item: 'pulse.initiatives.kinds.feed_item',
}

const STATE_LABEL_KEYS: Record<PulseInitiativeState, TranslationKey> = {
  evaluating: 'pulse.initiatives.states.evaluating',
  running: 'pulse.initiatives.states.running',
  awaiting_approval: 'pulse.initiatives.states.awaiting_approval',
  ready: 'pulse.initiatives.states.ready',
  approved: 'pulse.initiatives.states.approved',
  rejected: 'pulse.initiatives.states.rejected',
  snoozed: 'pulse.initiatives.states.snoozed',
  cancelled: 'pulse.initiatives.states.cancelled',
  failed: 'pulse.initiatives.states.failed',
}

const URGENCY_META: Record<
  PulseInitiativeUrgency,
  { labelKey: TranslationKey; badgeClass: string }
> = {
  immediate: { labelKey: 'common.status.warning', badgeClass: 'pulse-badge--warn' },
  normal: { labelKey: 'pulse.objectives.priorities.normal', badgeClass: '' },
  digest: { labelKey: 'pulse.initiatives.kinds.daily_digest', badgeClass: 'pulse-badge--info' },
}

function stateBadgeClass(state: PulseInitiativeState): string {
  switch (state) {
    case 'awaiting_approval':
    case 'ready':
      return 'pulse-badge--accent'
    case 'running':
    case 'evaluating':
      return 'pulse-badge--info'
    case 'approved':
      return 'pulse-badge--success'
    case 'failed':
      return 'pulse-badge--danger'
    case 'snoozed':
      return 'pulse-badge--warn'
    default:
      return ''
  }
}

function sanitizeHref(href: string | undefined): string | undefined {
  if (!href) return undefined
  const trimmed = href.trim()
  if (!trimmed) return undefined
  if (!/^https?:\/\//i.test(trimmed)) return undefined
  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
      return undefined
    }
    if (parsed.username !== '' || parsed.password !== '') {
      return undefined
    }
    return parsed.toString()
  } catch {
    return undefined
  }
}

function resolveDecisionErrorKey(error: unknown): TranslationKey {
  if (error instanceof ApiError) {
    if (error.status === 409) {
      return 'pulse.initiatives.conflictError'
    }
    if (
      error.status === 403 ||
      error.code === 'pulse_taint_blocked' ||
      error.messageKey === 'pulse_taint_blocked'
    ) {
      return 'pulse.initiatives.taintBlockedError'
    }
  } else if (error && typeof error === 'object') {
    const rec = error as { status?: unknown; code?: unknown; messageKey?: unknown }
    if (rec.status === 409) {
      return 'pulse.initiatives.conflictError'
    }
    if (
      rec.status === 403 ||
      rec.code === 'pulse_taint_blocked' ||
      rec.messageKey === 'pulse_taint_blocked'
    ) {
      return 'pulse.initiatives.taintBlockedError'
    }
  }
  return 'common.errors.generic'
}

export function PulseInitiativeCard({
  initiative,
  onDecide,
  onTalkAbout,
  onOpenInCode,
  busy = false,
  className = '',
}: PulseInitiativeCardProps) {
  const { t } = useI18n()
  const { reduceMotion } = useTheme()
  const { resolvedExperienceMode } = useUserPreferences()

  const [submitting, setSubmitting] = useState<boolean>(false)
  const [errorKey, setErrorKey] = useState<TranslationKey | null>(null)
  const [snoozeOpen, setSnoozeOpen] = useState<boolean>(false)

  const snoozeTriggerRef = useRef<HTMLButtonElement | null>(null)
  const snoozeWrapRef = useRef<HTMLDivElement | null>(null)

  const isActionable =
    initiative.state === 'awaiting_approval' || initiative.state === 'ready'
  const isDisabled = busy || submitting

  useEffect(() => {
    if (!snoozeOpen) return

    const handleKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        setSnoozeOpen(false)
        snoozeTriggerRef.current?.focus()
      }
    }

    const handlePointerDown = (event: MouseEvent) => {
      if (
        snoozeWrapRef.current &&
        event.target instanceof Node &&
        !snoozeWrapRef.current.contains(event.target)
      ) {
        setSnoozeOpen(false)
      }
    }

    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('mousedown', handlePointerDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('mousedown', handlePointerDown)
    }
  }, [snoozeOpen])

  const executeDecision = async (input: InitiativeDecisionInput) => {
    if (isDisabled) return
    setSubmitting(true)
    setErrorKey(null)
    setSnoozeOpen(false)
    try {
      await onDecide(initiative, input)
    } catch (error) {
      setErrorKey(resolveDecisionErrorKey(error))
    } finally {
      setSubmitting(false)
    }
  }

  const approveLabelKey: TranslationKey =
    initiative.kind === 'code_preparation' || initiative.kind === 'investigation'
      ? 'pulse.initiatives.approveAndRun'
      : 'pulse.initiatives.approve'

  const urgencyMeta = URGENCY_META[initiative.urgency] ?? URGENCY_META.normal
  const protectedSurface = useProtectedSurface()

  return (
    <motion.article
      layout={!reduceMotion}
      initial={reduceMotion ? false : { opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      exit={reduceMotion ? { opacity: 0 } : { opacity: 0, y: -8 }}
      transition={motionTransition(ORIN_SPRING_SNAPPY, reduceMotion)}
      className={`pulse-initiative-card${className ? ` ${className}` : ''}`}
      data-testid={`pulse-initiative-card-${initiative.initiative_id}`}
      {...protectedSurface}
    >
      <header className="pulse-initiative-card__header">
        <div className="pulse-initiative-card__badges">
          <span className="pulse-badge">
            {t(KIND_LABEL_KEYS[initiative.kind] ?? 'pulse.initiatives.kinds.discovery')}
          </span>
          <span className={`pulse-badge ${stateBadgeClass(initiative.state)}`}>
            {t(STATE_LABEL_KEYS[initiative.state] ?? 'pulse.initiatives.states.ready')}
          </span>
          <span className={`pulse-badge ${urgencyMeta.badgeClass}`}>
            {t(urgencyMeta.labelKey)}
          </span>
        </div>

        {resolvedExperienceMode === 'developer' && initiative.tokens_spent > 0 ? (
          <span
            className="pulse-initiative-card__tokens"
            data-testid={`initiative-tokens-${initiative.initiative_id}`}
          >
            {t('pulse.initiatives.tokensLabel', { count: initiative.tokens_spent })}
          </span>
        ) : null}
      </header>

      <h3 className="pulse-initiative-card__title">{initiative.title}</h3>

      {initiative.tainted ? (
        <div
          className="pulse-initiative-card__taint"
          data-testid="initiative-taint-warning"
          role="note"
        >
          <svg
            className="pulse-initiative-card__taint-icon"
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z" />
            <line x1="12" y1="9" x2="12" y2="13" />
            <line x1="12" y1="17" x2="12.01" y2="17" />
          </svg>
          <span>{t('pulse.initiatives.taintedWarning')}</span>
        </div>
      ) : null}

      {initiative.summary_markdown ? (
        <div className="pulse-initiative-card__summary">
          <ReactMarkdown
            remarkPlugins={[remarkGfm]}
            components={{
              a: ({ href, children }) => {
                const safe = sanitizeHref(href)
                if (!safe) return <span>{children}</span>
                return (
                  <a href={safe} target="_blank" rel="noopener noreferrer">
                    {children}
                  </a>
                )
              },
            }}
          >
            {initiative.summary_markdown}
          </ReactMarkdown>
        </div>
      ) : null}

      {initiative.why_now ? (
        <div className="pulse-initiative-card__why-now">
          <span className="pulse-initiative-card__why-now-label">
            {t('pulse.initiatives.whyNowLabel')}
          </span>
          <p className="pulse-initiative-card__why-now-text">{initiative.why_now}</p>
        </div>
      ) : null}

      {initiative.agents_involved.length > 0 || initiative.worktree_branch ? (
        <div className="pulse-initiative-card__meta">
          {initiative.agents_involved.length > 0 ? (
            <>
              <span className="pulse-initiative-card__meta-label">
                {t('pulse.initiatives.agentsLabel')}
              </span>
              {initiative.agents_involved.map((agent) => (
                <span key={agent} className="pulse-badge">
                  {agent}
                </span>
              ))}
            </>
          ) : null}

          {initiative.worktree_branch ? (
            <span
              className="pulse-initiative-card__branch"
              data-testid={`initiative-worktree-${initiative.initiative_id}`}
            >
              <span>{t('pulse.initiatives.worktreeLabel')}</span>
              <code>{initiative.worktree_branch}</code>
            </span>
          ) : null}
        </div>
      ) : null}

      {errorKey ? (
        <div
          className="pulse-initiative-card__error"
          role="alert"
          data-testid={`initiative-error-${initiative.initiative_id}`}
        >
          {t(errorKey)}
        </div>
      ) : null}

      <footer className="pulse-initiative-card__actions">
        {isActionable ? (
          <>
            <button
              type="button"
              className="orin-glass-button orin-glass-button--primary pulse-initiative-card__action-btn"
              data-testid={`initiative-approve-${initiative.initiative_id}`}
              disabled={isDisabled}
              onClick={() => {
                void executeDecision({
                  decision: 'approve',
                  resolved_via: 'web',
                })
              }}
            >
              {t(approveLabelKey)}
            </button>

            <div className="pulse-initiative-card__snooze-wrap" ref={snoozeWrapRef}>
              <button
                ref={snoozeTriggerRef}
                type="button"
                className="orin-glass-button pulse-initiative-card__action-btn"
                data-testid={`initiative-snooze-${initiative.initiative_id}`}
                aria-expanded={snoozeOpen}
                aria-haspopup="menu"
                disabled={isDisabled}
                onClick={() => setSnoozeOpen((open) => !open)}
              >
                {t('pulse.initiatives.snooze')}
              </button>

              {snoozeOpen ? (
                <div
                  className="orin-glass-popover pulse-initiative-card__snooze-menu"
                  role="menu"
                  data-testid={`initiative-snooze-menu-${initiative.initiative_id}`}
                >
                  <button
                    type="button"
                    role="menuitem"
                    className="pulse-initiative-card__snooze-item"
                    data-testid={`initiative-snooze-60-${initiative.initiative_id}`}
                    onClick={() => {
                      void executeDecision({
                        decision: 'snooze',
                        snooze_minutes: 60,
                        resolved_via: 'web',
                      })
                    }}
                  >
                    {t('pulse.initiatives.snooze1h')}
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="pulse-initiative-card__snooze-item"
                    data-testid={`initiative-snooze-240-${initiative.initiative_id}`}
                    onClick={() => {
                      void executeDecision({
                        decision: 'snooze',
                        snooze_minutes: 240,
                        resolved_via: 'web',
                      })
                    }}
                  >
                    {t('pulse.initiatives.snooze4h')}
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="pulse-initiative-card__snooze-item"
                    data-testid={`initiative-snooze-1440-${initiative.initiative_id}`}
                    onClick={() => {
                      void executeDecision({
                        decision: 'snooze',
                        snooze_minutes: 1440,
                        resolved_via: 'web',
                      })
                    }}
                  >
                    {t('pulse.initiatives.snoozeTomorrow')}
                  </button>
                </div>
              ) : null}
            </div>

            <button
              type="button"
              className="orin-glass-button pulse-initiative-card__action-btn"
              data-testid={`initiative-reject-${initiative.initiative_id}`}
              disabled={isDisabled}
              onClick={() => {
                void executeDecision({
                  decision: 'reject',
                  signal_kind: 'not_relevant',
                  resolved_via: 'web',
                })
              }}
            >
              {t('pulse.initiatives.notRelevant')}
            </button>
          </>
        ) : null}

        {initiative.orchestrated_conversation_id ? (
          <button
            type="button"
            className="orin-glass-button pulse-initiative-card__action-btn"
            data-testid={`initiative-open-code-${initiative.initiative_id}`}
            disabled={isDisabled}
            onClick={() => onOpenInCode?.(initiative)}
          >
            {t('pulse.initiatives.openInCode')}
          </button>
        ) : null}

        <button
          type="button"
          className="orin-glass-button pulse-initiative-card__action-btn"
          data-testid={`initiative-talk-${initiative.initiative_id}`}
          disabled={isDisabled}
          onClick={() => onTalkAbout(initiative)}
        >
          {t('pulse.initiatives.talkAboutThis')}
        </button>

        <button
          type="button"
          className="orin-glass-button pulse-initiative-card__action-btn"
          data-testid={`initiative-helpful-${initiative.initiative_id}`}
          disabled={isDisabled}
          onClick={() => {
            void executeDecision({
              decision: 'feedback',
              signal_kind: 'helpful',
              resolved_via: 'web',
            })
          }}
        >
          {t('pulse.initiatives.helpful')}
        </button>
      </footer>
    </motion.article>
  )
}
