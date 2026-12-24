import { useEffect, useMemo, useState } from 'react'
import { Link, useInRouterContext } from 'react-router-dom'
import { createBrowserApiClient } from '../../../api/client'
import {
  PULSE_SESSION_PERMISSION_MODES,
  listPulses,
  parseSessionPermissionMode,
  updatePulse,
  type PulseInstance,
} from '../../../api/pulses'
import { usePulseLive } from '../../pulse/PulseLiveContext'
import {
  DEFAULT_ORB_PRESET,
  PULSE_MASCOT_PRESETS,
  PULSE_ORB_PRESETS,
  PulseAvatar,
  resolvePulseAvatarIdentity,
  type PulseAvatarFamily,
  type PulseAvatarPreset,
} from '../../../components/PulseAvatar'
import { useI18n, type TranslationKey } from '../../../i18n'
import { MemoryPage } from '../../memory/MemoryPage'
import { CharactersSection } from '../CharactersSection'
import { VoiceSettingsSection } from '../VoiceSettingsSection'
import type { SettingsHubSectionProps } from './GeneralHub'
import { SettingsAccordion } from './SettingsAccordion'

type ActivityPaceId = 'light' | 'balanced' | 'intensive'

const ACTIVITY_PACES: ReadonlyArray<{
  id: ActivityPaceId
  budget: number
  labelKey: TranslationKey
}> = [
  { id: 'light', budget: 80_000, labelKey: 'settings.pulse.paceLight' },
  { id: 'balanced', budget: 250_000, labelKey: 'settings.pulse.paceBalanced' },
  { id: 'intensive', budget: 600_000, labelKey: 'settings.pulse.paceIntensive' },
]

const AUTONOMY_LEVELS: ReadonlyArray<{
  level: number
  nameKey: TranslationKey
  descriptionKey: TranslationKey
}> = [
  { level: 0, nameKey: 'pulse.autonomy.level0.name', descriptionKey: 'pulse.autonomy.level0.description' },
  { level: 1, nameKey: 'pulse.autonomy.level1.name', descriptionKey: 'pulse.autonomy.level1.description' },
  { level: 2, nameKey: 'pulse.autonomy.level2.name', descriptionKey: 'pulse.autonomy.level2.description' },
  { level: 3, nameKey: 'pulse.autonomy.level3.name', descriptionKey: 'pulse.autonomy.level3.description' },
  { level: 4, nameKey: 'pulse.autonomy.level4.name', descriptionKey: 'pulse.autonomy.level4.description' },
]

function resolvePaceFromBudget(budget: number): ActivityPaceId {
  if (budget <= 120_000) return 'light'
  if (budget >= 450_000) return 'intensive'
  return 'balanced'
}

export function PulseVoiceHub({
  client,
  highlightedAnchor,
  accordionSignals,
  expandedAccordions,
}: SettingsHubSectionProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { t } = useI18n()
  const inRouter = useInRouterContext()
  const { upsertPulseLocal } = usePulseLive()

  const [primaryPulse, setPrimaryPulse] = useState<PulseInstance | null>(null)
  const [pulseUnavailable, setPulseUnavailable] = useState(false)
  const [pulseName, setPulseName] = useState('Pulse')
  const [nickname, setNickname] = useState('')
  const [mascotFamily, setMascotFamily] = useState<PulseAvatarFamily>('orb')
  const [mascotPreset, setMascotPreset] = useState<PulseAvatarPreset>(DEFAULT_ORB_PRESET)
  const [autonomyLevel, setAutonomyLevel] = useState(2)
  const [activityPace, setActivityPace] = useState<ActivityPaceId>('balanced')
  const [quietHoursEnabled, setQuietHoursEnabled] = useState(false)
  const [quietStart, setQuietStart] = useState('22:00')
  const [quietEnd, setQuietEnd] = useState('08:00')
  const [soulNotes, setSoulNotes] = useState('')
  const [saving, setSaving] = useState(false)
  const [savedNotice, setSavedNotice] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  useEffect(() => {
    let active = true
    const controller = new AbortController()

    listPulses(apiClient, { signal: controller.signal })
      .then((res) => {
        if (!active) return
        const found = res.items.find((item) => item.is_primary) ?? res.items[0] ?? null
        if (!found) {
          setPrimaryPulse(null)
          setPulseUnavailable(true)
          return
        }
        setPulseUnavailable(false)
        setSaveError(null)
        setPrimaryPulse(found)
        setPulseName(found.display_name || 'Pulse')
        setNickname(found.user_nickname ?? '')
        const resolved = resolvePulseAvatarIdentity(found.mascot_family, found.mascot_preset)
        setMascotFamily(resolved.family)
        setMascotPreset(resolved.preset)
        setAutonomyLevel(found.autonomy_level)
        setActivityPace(resolvePaceFromBudget(found.daily_token_budget))
        setSoulNotes(found.style_notes.join('\n'))
        const qh = found.quiet_hours
        if (qh && typeof qh === 'object') {
          setQuietHoursEnabled(Boolean(qh.enabled))
          if (typeof qh.start === 'string' && qh.start) setQuietStart(qh.start)
          if (typeof qh.end === 'string' && qh.end) setQuietEnd(qh.end)
        }
      })
      .catch(() => {
        if (!active) return
        setPrimaryPulse(null)
        setPulseUnavailable(true)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [apiClient])

  async function persistPulse(patch: Parameters<typeof updatePulse>[2]) {
    if (!primaryPulse) {
      setSavedNotice(false)
      setSaveError(t('settings.pulse.unavailable'))
      return
    }
    setSaving(true)
    setSavedNotice(false)
    setSaveError(null)
    try {
      const updated = await updatePulse(apiClient, primaryPulse.pulse_id, patch)
      setPrimaryPulse(updated)
      upsertPulseLocal(updated)
      setSavedNotice(true)
    } catch {
      setSavedNotice(false)
      setSaveError(t('settings.pulse.saveFailed'))
    } finally {
      setSaving(false)
    }
  }

  function handleSelectAvatar(family: PulseAvatarFamily, preset: PulseAvatarPreset) {
    setMascotFamily(family)
    setMascotPreset(preset)
    void persistPulse({ mascot_family: family, mascot_preset: preset })
  }

  function handleSelectAutonomy(level: number) {
    setAutonomyLevel(level)
    void persistPulse({ autonomy_level: level })
  }

  function handleSelectPace(pace: ActivityPaceId) {
    setActivityPace(pace)
    const entry = ACTIVITY_PACES.find((item) => item.id === pace)
    if (entry) {
      void persistPulse({ daily_token_budget: entry.budget })
    }
  }

  function handleSaveIdentity() {
    const notes = soulNotes
      .split('\n')
      .map((line) => line.trim())
      .filter(Boolean)
    void persistPulse({
      display_name: pulseName.trim() || 'Pulse',
      user_nickname: nickname.trim() || null,
      style_notes: notes,
    })
  }

  function handleToggleQuietHours() {
    const nextEnabled = !quietHoursEnabled
    setQuietHoursEnabled(nextEnabled)
    void persistPulse({
      quiet_hours: { enabled: nextEnabled, start: quietStart, end: quietEnd },
    })
  }

  return (
    <div className="unified-hub" data-testid="settings-hub-pulse-voice">
      <section
        id="section-pulse-identity"
        className={`unified-hub__card orin-glass-card${highlightedAnchor === 'pulse-identity' ? ' is-highlighted' : ''}`}
        aria-labelledby="pulse-identity-heading"
      >
        <div className="unified-hub__card-head unified-hub__pulse-hero">
          <PulseAvatar
            family={mascotFamily}
            preset={mascotPreset}
            config={primaryPulse?.mascot_config}
            size={68}
            name={pulseName || t('pulse.aria.defaultName')}
          />
          <div>
            <h3 id="pulse-identity-heading">{t('settings.pulseVoice.identityTitle')}</h3>
            <p>{t('settings.pulseVoice.identityDescription')}</p>
          </div>
          {inRouter ? (
            <Link
              to="/pulse"
              className="orin-glass-button"
              data-testid="pulse-voice-open-workspace"
            >
              {t('settings.pulse.openWorkspace')}
            </Link>
          ) : null}
        </div>

        <div className="unified-hub__form-row">
          <div className="unified-hub__field">
            <label className="unified-hub__label" htmlFor="pulse-name-input">
              {t('settings.pulseVoice.pulseNameLabel')}
            </label>
            <input
              id="pulse-name-input"
              type="text"
              className="unified-hub__input"
              data-testid="pulse-name-input"
              value={pulseName}
              placeholder={t('onboarding.step3.pulseNamePlaceholder')}
              onChange={(event) => setPulseName(event.target.value)}
            />
          </div>
          <div className="unified-hub__field">
            <label className="unified-hub__label" htmlFor="pulse-nickname-input">
              {t('settings.pulseVoice.nicknameLabel')}
            </label>
            <input
              id="pulse-nickname-input"
              type="text"
              className="unified-hub__input"
              data-testid="pulse-nickname-input"
              value={nickname}
              placeholder={t('settings.general.displayNamePlaceholder')}
              onChange={(event) => setNickname(event.target.value)}
            />
          </div>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('pulse.family.orb')}</span>
          <p className="unified-hub__hint">{t('pulse.family.orbDescription')}</p>
          <div className="unified-hub__avatar-grid">
            {PULSE_ORB_PRESETS.map((preset) => {
              const active = mascotFamily === 'orb' && mascotPreset === preset
              const nameKey = `pulse.orbs.${preset}.name` as TranslationKey
              return (
                <button
                  key={preset}
                  type="button"
                  data-testid={`pulse-avatar-orb-${preset}`}
                  aria-pressed={active}
                  className={`unified-hub__avatar-choice${active ? ' is-active' : ''}`}
                  onClick={() => handleSelectAvatar('orb', preset)}
                >
                  <PulseAvatar family="orb" preset={preset} size={36} reducedMotion decorative />
                  <span>{t(nameKey)}</span>
                </button>
              )
            })}
          </div>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('pulse.family.mascot')}</span>
          <p className="unified-hub__hint">{t('pulse.family.mascotDescription')}</p>
          <div className="unified-hub__avatar-grid">
            {PULSE_MASCOT_PRESETS.map((preset) => {
              const active = mascotFamily === 'mascot' && mascotPreset === preset
              const nameKey = `pulse.mascots.${preset}.name` as TranslationKey
              return (
                <button
                  key={preset}
                  type="button"
                  data-testid={`pulse-avatar-mascot-${preset}`}
                  aria-pressed={active}
                  className={`unified-hub__avatar-choice${active ? ' is-active' : ''}`}
                  onClick={() => handleSelectAvatar('mascot', preset)}
                >
                  <PulseAvatar family="mascot" preset={preset} size={36} reducedMotion decorative />
                  <span>{t(nameKey)}</span>
                </button>
              )
            })}
          </div>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('settings.pulseVoice.personalityTitle')}</span>
          <p className="unified-hub__hint">{t('settings.pulseVoice.personalityDescription')}</p>
          <SettingsAccordion
            id="pulse-soul"
            title={t('settings.pulseVoice.soulFileAdvanced')}
            description={t('settings.pulseVoice.openSoulEditor')}
            defaultOpen={false}
            openSignal={accordionSignals?.['pulse-soul'] ?? 0}
            forceOpen={Boolean(expandedAccordions?.has('pulse-soul'))}
            testId="accordion-pulse-soul"
          >
            <textarea
              className="unified-hub__textarea"
              rows={4}
              value={soulNotes}
              aria-label={t('settings.pulseVoice.soulFileAdvanced')}
              placeholder={t('settings.pulseVoice.personalityDescription')}
              onChange={(event) => setSoulNotes(event.target.value)}
            />
          </SettingsAccordion>
        </div>

        <div className="unified-hub__actions-row">
          <button
            type="button"
            className="button button--primary"
            disabled={saving || !primaryPulse}
            data-testid="pulse-save-identity-button"
            onClick={handleSaveIdentity}
          >
            {saving ? t('common.actions.saving') : t('common.actions.save')}
          </button>
          {savedNotice && !saveError && (
            <span className="unified-hub__status-pill" data-testid="pulse-saved-notice">
              {t('common.actions.saved')}
            </span>
          )}
          {saveError && (
            <span
              className="unified-hub__status-pill is-error"
              role="alert"
              data-testid="pulse-save-error"
            >
              {saveError}
            </span>
          )}
          {pulseUnavailable && !saveError && (
            <span className="unified-hub__hint" data-testid="pulse-unavailable-notice">
              {t('settings.pulse.unavailable')}
            </span>
          )}
        </div>
      </section>

      <section
        id="section-pulse-rhythm"
        className={`unified-hub__card orin-glass-card${highlightedAnchor === 'pulse-rhythm' ? ' is-highlighted' : ''}`}
        aria-labelledby="pulse-rhythm-heading"
      >
        <div className="unified-hub__card-head">
          <h3 id="pulse-rhythm-heading">{t('settings.pulseVoice.autonomyTitle')}</h3>
          <p>{t('settings.pulseVoice.autonomyDescription')}</p>
        </div>

        <div className="unified-hub__autonomy-list">
          {AUTONOMY_LEVELS.map((item) => {
            const active = autonomyLevel === item.level
            return (
              <button
                key={item.level}
                type="button"
                data-testid={`pulse-autonomy-level-${item.level}`}
                aria-pressed={active}
                className={`unified-hub__choice-card unified-hub__choice-card--stacked${active ? ' is-active' : ''}`}
                onClick={() => handleSelectAutonomy(item.level)}
              >
                <strong className="unified-hub__choice-title">{t(item.nameKey)}</strong>
                <span className="unified-hub__choice-desc">{t(item.descriptionKey)}</span>
              </button>
            )
          })}
        </div>

        <div className="unified-hub__group">
          <label className="unified-hub__label" htmlFor="pulse-session-mode">
            {t('pulse.sessionMode.label')}
          </label>
          <p className="unified-hub__hint">{t('pulse.sessionMode.description')}</p>
          <select
            id="pulse-session-mode"
            className="unified-hub__select"
            data-testid="pulse-session-mode"
            value={primaryPulse?.session_permission_mode ?? ''}
            disabled={saving || !primaryPulse}
            onChange={(event) =>
              void persistPulse({
                session_permission_mode: parseSessionPermissionMode(event.target.value),
              })
            }
          >
            <option value="">{t('pulse.sessionMode.automatic')}</option>
            {PULSE_SESSION_PERMISSION_MODES.map((mode) => (
              <option key={mode} value={mode}>
                {t(`pulse.sessionMode.${mode}` as TranslationKey)}
              </option>
            ))}
          </select>
        </div>

        <div className="unified-hub__group">
          <span className="unified-hub__label">{t('settings.pulse.activityPaceLabel')}</span>
          <p className="unified-hub__hint">{t('settings.pulse.activityPaceDescription')}</p>
          <div
            className="unified-hub__segmented"
            role="group"
            aria-label={t('settings.pulse.activityPaceLabel')}
          >
            {ACTIVITY_PACES.map((pace) => {
              const active = activityPace === pace.id
              return (
                <button
                  key={pace.id}
                  type="button"
                  data-testid={`pulse-activity-pace-${pace.id}`}
                  aria-pressed={active}
                  className={`unified-hub__segmented-btn${active ? ' is-active' : ''}`}
                  onClick={() => handleSelectPace(pace.id)}
                >
                  {t(pace.labelKey)}
                </button>
              )
            })}
          </div>
        </div>

        <div className="unified-hub__group">
          <button
            type="button"
            role="switch"
            aria-checked={quietHoursEnabled}
            data-testid="pulse-quiet-hours-toggle"
            className={`preferences-ambient-toggle${quietHoursEnabled ? ' is-active' : ''}`}
            onClick={handleToggleQuietHours}
          >
            <div className="preferences-ambient-toggle__copy">
              <strong>{t('settings.pulseVoice.quietHoursTitle')}</strong>
              <small>{t('settings.pulseVoice.quietHoursDescription')}</small>
            </div>
            <span className="preferences-ambient-toggle__pill" aria-hidden="true">
              <span className="preferences-ambient-toggle__thumb" />
            </span>
          </button>

          {quietHoursEnabled && (
            <div className="unified-hub__form-row">
              <input
                type="time"
                className="unified-hub__input"
                aria-label={t('settings.pulse.quietHoursStartLabel')}
                value={quietStart}
                onChange={(event) => {
                  const next = event.target.value
                  setQuietStart(next)
                  void persistPulse({
                    quiet_hours: { enabled: quietHoursEnabled, start: next, end: quietEnd },
                  })
                }}
              />
              <input
                type="time"
                className="unified-hub__input"
                aria-label={t('settings.pulse.quietHoursEndLabel')}
                value={quietEnd}
                onChange={(event) => {
                  const next = event.target.value
                  setQuietEnd(next)
                  void persistPulse({
                    quiet_hours: { enabled: quietHoursEnabled, start: quietStart, end: next },
                  })
                }}
              />
            </div>
          )}
        </div>
      </section>

      <section
        id="section-voice"
        className={`unified-hub__section${highlightedAnchor === 'voice' ? ' is-highlighted' : ''}`}
      >
        <VoiceSettingsSection client={apiClient} />
      </section>

      <section
        id="section-memory"
        className={`unified-hub__section${highlightedAnchor === 'memory' ? ' is-highlighted' : ''}`}
      >
        <MemoryPage embedded client={apiClient} />
      </section>

      <section
        id="section-characters"
        className={`unified-hub__section${highlightedAnchor === 'characters' ? ' is-highlighted' : ''}`}
      >
        <CharactersSection client={apiClient} />
      </section>
    </div>
  )
}
