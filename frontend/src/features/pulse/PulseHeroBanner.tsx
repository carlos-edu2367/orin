import type { PulseInstance, PulseStatus } from '../../api/pulses'
import { useTheme } from '../../app/ThemeContext'
import { useUserPreferences } from '../../app/UserPreferencesContext'
import {
  PulseAvatar,
  resolvePulseAvatarIdentity,
} from '../../components/PulseAvatar'
import { useI18n, type TranslationKey } from '../../i18n'
import { derivePulseSemanticState, pulseAvatarLayoutId } from './pulseNavigation'
import './pulseWorkspace.css'

export type PulseHeroBannerProps = {
  pulse: PulseInstance
  pendingCount?: number
  activeObjectivesCount?: number
  isReflecting?: boolean
  statusUpdating?: boolean
  onTalkByVoice: () => void
  onOpenChat: () => void
  onCheckInNow: () => void
  onToggleStatus: () => void
  onCustomize: () => void
  className?: string
}

const STATUS_META: Record<PulseStatus, { labelKey: TranslationKey; badgeClass: string }> = {
  active: { labelKey: 'pulse.workspace.statusActive', badgeClass: 'pulse-badge--success' },
  paused: { labelKey: 'pulse.workspace.statusPaused', badgeClass: 'pulse-badge--warn' },
  sleeping: { labelKey: 'pulse.workspace.statusSleeping', badgeClass: 'pulse-badge--info' },
  quota_limited: { labelKey: 'pulse.workspace.statusQuotaLimited', badgeClass: 'pulse-badge--danger' },
}

export function PulseHeroBanner({
  pulse,
  pendingCount: pendingCountProp,
  activeObjectivesCount: activeObjectivesCountProp,
  isReflecting = false,
  statusUpdating = false,
  onTalkByVoice,
  onOpenChat,
  onCheckInNow,
  onToggleStatus,
  onCustomize,
  className = '',
}: PulseHeroBannerProps) {
  const { t } = useI18n()
  const { reduceMotion } = useTheme()
  const { resolvedExperienceMode } = useUserPreferences()

  const identity = resolvePulseAvatarIdentity(pulse.mascot_family, pulse.mascot_preset)
  const avatarState = isReflecting ? 'reflecting' : derivePulseSemanticState(pulse)
  const statusInfo = STATUS_META[pulse.status] ?? STATUS_META.active

  const pendingCount = pendingCountProp ?? (pulse.pending_initiatives_count || 0)
  const activeObjectivesCount = activeObjectivesCountProp ?? (pulse.active_objectives_count || 0)

  const pendingSummary =
    pendingCount === 0
      ? t('pulse.workspace.heroSummaryEmpty')
      : pendingCount === 1
        ? t('pulse.workspace.heroSummarySingular', { count: pendingCount })
        : t('pulse.workspace.heroSummaryPlural', { count: pendingCount })

  const objectivesSummary = t('pulse.objectives.activeCount', {
    count: activeObjectivesCount,
  })

  const isPaused = pulse.status === 'paused'

  return (
    <section
      className={`orin-glass-card pulse-hero${className ? ` ${className}` : ''}`}
      data-testid="pulse-hero-banner"
      aria-label={pulse.display_name}
    >
      <div className="orin-ambient-halo pulse-hero__halo" aria-hidden="true" />

      <div className="pulse-hero__main">
        <div className="pulse-hero__identity">
          <div className="pulse-hero__avatar-wrap">
            <PulseAvatar
              family={identity.family}
              preset={identity.preset}
              config={pulse.mascot_config}
              state={avatarState}
              size={88}
              layoutId={pulseAvatarLayoutId(pulse.pulse_id)}
              reducedMotion={reduceMotion}
              decorative
            />
          </div>

          <div className="pulse-hero__info">
            <div className="pulse-hero__title-row">
              <h1 className="pulse-hero__name">{pulse.display_name}</h1>
              <span
                className={`pulse-badge ${
                  pulse.is_primary ? 'pulse-badge--accent' : ''
                }`}
                data-testid="pulse-hero-role-badge"
              >
                {pulse.is_primary
                  ? t('pulse.workspace.primaryBadge')
                  : t('pulse.workspace.specialistBadge')}
              </span>
              <span
                className={`pulse-badge ${statusInfo.badgeClass}`}
                data-testid="pulse-hero-status-badge"
              >
                {t(statusInfo.labelKey)}
              </span>
            </div>

            {pulse.role_summary ? (
              <p className="pulse-hero__role">{pulse.role_summary}</p>
            ) : null}

            <p className="pulse-hero__summary" data-testid="pulse-hero-summary">
              <span>{objectivesSummary}</span>
              <span className="pulse-hero__summary-sep" aria-hidden="true">
                /
              </span>
              <span>{pendingSummary}</span>
            </p>
          </div>
        </div>

        <div className="pulse-hero__actions">
          <button
            type="button"
            className="orin-glass-button orin-glass-button--primary pulse-hero__action-btn"
            data-testid="pulse-hero-voice-button"
            onClick={onTalkByVoice}
          >
            <svg
              width="15"
              height="15"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
              aria-hidden="true"
            >
              <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
              <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
              <line x1="12" y1="19" x2="12" y2="22" />
            </svg>
            <span>{t('pulse.workspace.talkByVoice')}</span>
          </button>

          <button
            type="button"
            className="orin-glass-button pulse-hero__action-btn"
            data-testid="pulse-hero-chat-button"
            onClick={onOpenChat}
          >
            <span>{t('pulse.workspace.openChat')}</span>
          </button>

          <button
            type="button"
            className="orin-glass-button pulse-hero__action-btn"
            data-testid="pulse-reflect-now-button"
            disabled={isReflecting}
            onClick={onCheckInNow}
          >
            <span>
              {isReflecting
                ? t('pulse.workspace.checkingIn')
                : t('pulse.workspace.checkInNow')}
            </span>
          </button>

          <button
            type="button"
            className="orin-glass-button pulse-hero__action-btn"
            data-testid="pulse-toggle-status-button"
            disabled={statusUpdating}
            onClick={onToggleStatus}
          >
            <span>
              {isPaused ? t('pulse.workspace.resume') : t('pulse.workspace.pause')}
            </span>
          </button>

          <button
            type="button"
            className="orin-glass-button pulse-hero__action-btn"
            data-testid="pulse-hero-customize-button"
            onClick={onCustomize}
          >
            <span>{t('pulse.workspace.customize')}</span>
          </button>
        </div>
      </div>

      {resolvedExperienceMode === 'developer' ? (
        <div className="pulse-hero__dev-bar" data-testid="pulse-hero-dev-metrics">
          <span className="pulse-hero__dev-item">
            {t('pulse.workspace.dailyBudgetSummary', {
              used: pulse.tokens_used_today,
              total: pulse.daily_token_budget,
            })}
          </span>
          <span className="pulse-hero__dev-item">
            {t('pulse.workspace.scopedProjectsCount', {
              count: pulse.scoped_project_ids.length,
            })}
          </span>
        </div>
      ) : null}
    </section>
  )
}
