import type { PulseInstance } from '../../api/pulses'
import {
  PulseAvatar,
  resolvePulseAvatarIdentity,
} from '../../components/PulseAvatar'
import { useI18n, type TranslationKey } from '../../i18n'
import { derivePulseSemanticState } from './pulseNavigation'
import './pulseWorkspace.css'

const AUTONOMY_LEVEL_OPTIONS: ReadonlyArray<{ level: number; labelKey: TranslationKey }> = [
  { level: 0, labelKey: 'pulse.autonomy.level0.name' },
  { level: 1, labelKey: 'pulse.autonomy.level1.name' },
  { level: 2, labelKey: 'pulse.autonomy.level2.name' },
  { level: 3, labelKey: 'pulse.autonomy.level3.name' },
  { level: 4, labelKey: 'pulse.autonomy.level4.name' },
]

export type PulseSelectorBarProps = {
  pulses: PulseInstance[]
  activePulseId: string | null
  onSelectPulse: (pulseId: string) => void
  onNewPulse: () => void
  activeAutonomyLevel?: number
  onChangeAutonomy?: (level: number) => void | Promise<void>
  autonomyDisabled?: boolean
  className?: string
}

export function PulseSelectorBar({
  pulses,
  activePulseId,
  onSelectPulse,
  onNewPulse,
  activeAutonomyLevel,
  onChangeAutonomy,
  autonomyDisabled = false,
  className = '',
}: PulseSelectorBarProps) {
  const { t } = useI18n()

  const activePulse =
    pulses.find((item) => item.pulse_id === activePulseId) ?? pulses[0] ?? null
  const currentAutonomy =
    typeof activeAutonomyLevel === 'number'
      ? activeAutonomyLevel
      : (activePulse?.autonomy_level ?? 2)

  return (
    <div
      className={`pulse-selector-bar${className ? ` ${className}` : ''}`}
      data-testid="pulse-selector-bar"
    >
      <div className="pulse-selector-bar__pills" role="group" aria-label={t('pulse.workspace.title')}>
        {pulses.map((pulse) => {
          const isActive = pulse.pulse_id === activePulseId
          const identity = resolvePulseAvatarIdentity(
            pulse.mascot_family,
            pulse.mascot_preset,
          )
          const pending = pulse.pending_initiatives_count || 0
          return (
            <button
              key={pulse.pulse_id}
              type="button"
              className={`orin-glass-pill pulse-selector-bar__pill${
                isActive ? ' pulse-selector-bar__pill--active' : ''
              }`}
              data-testid={`pulse-selector-pill-${pulse.pulse_id}`}
              aria-pressed={isActive}
              onClick={() => onSelectPulse(pulse.pulse_id)}
            >
              <PulseAvatar
                family={identity.family}
                preset={identity.preset}
                config={pulse.mascot_config}
                state={derivePulseSemanticState(pulse)}
                size={18}
                decorative
              />
              <span className="pulse-selector-bar__pill-name">{pulse.display_name}</span>
              {pending > 0 ? (
                <span
                  className="pulse-selector-bar__pill-badge"
                  data-testid={`pulse-selector-badge-${pulse.pulse_id}`}
                  aria-label={t('common.nav.pulsePendingBadge', { count: pending })}
                >
                  {pending}
                </span>
              ) : null}
            </button>
          )
        })}

        <button
          type="button"
          className="orin-glass-button pulse-selector-bar__new-btn"
          data-testid="pulse-new-button"
          onClick={onNewPulse}
        >
          <svg
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <line x1="12" y1="5" x2="12" y2="19" />
            <line x1="5" y1="12" x2="19" y2="12" />
          </svg>
          <span>{t('pulse.workspace.newPulse')}</span>
        </button>
      </div>

      <label className="orin-glass-pill pulse-selector-bar__autonomy">
        <span className="pulse-selector-bar__autonomy-label">
          {t('pulse.autonomy.label')}
        </span>
        <select
          className="pulse-selector-bar__autonomy-select"
          data-testid="pulse-autonomy-select"
          aria-label={t('pulse.autonomy.label')}
          value={String(currentAutonomy)}
          disabled={autonomyDisabled || !onChangeAutonomy}
          onChange={(event) => {
            const parsed = Number(event.target.value)
            if (Number.isFinite(parsed) && onChangeAutonomy) {
              void onChangeAutonomy(parsed)
            }
          }}
        >
          {AUTONOMY_LEVEL_OPTIONS.map((option) => (
            <option key={option.level} value={String(option.level)}>
              {t(option.labelKey)}
            </option>
          ))}
        </select>
      </label>
    </div>
  )
}
