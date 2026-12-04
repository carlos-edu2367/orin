import { useMemo, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import {
  createPulseObjective,
  updatePulseObjective,
  type PulseObjective,
  type UpdatePulseObjectiveInput,
} from '../../api/pulses'
import { useI18n, type TranslationKey } from '../../i18n'
import { emitPulseUpdatedEvent } from './pulseNavigation'
import './pulseWorkspace.css'

export type PulseObjectivesPanelProps = {
  client: ApiClient
  pulseId: string
  objectives: PulseObjective[]
  onObjectivesChange?: (objectives: PulseObjective[]) => void
  onObjectiveCreated?: (objective: PulseObjective) => void
  onObjectiveUpdated?: (objective: PulseObjective) => void
  className?: string
}

type ObjectivePriority = 'critical' | 'high' | 'normal' | 'low'

const PRIORITY_OPTIONS: ReadonlyArray<{ value: ObjectivePriority; labelKey: TranslationKey }> = [
  { value: 'critical', labelKey: 'pulse.objectives.priorities.critical' },
  { value: 'high', labelKey: 'pulse.objectives.priorities.high' },
  { value: 'normal', labelKey: 'pulse.objectives.priorities.normal' },
  { value: 'low', labelKey: 'pulse.objectives.priorities.low' },
]

const AUTONOMY_OVERRIDE_OPTIONS: ReadonlyArray<{ level: number; labelKey: TranslationKey }> = [
  { level: 0, labelKey: 'pulse.autonomy.level0.name' },
  { level: 1, labelKey: 'pulse.autonomy.level1.name' },
  { level: 2, labelKey: 'pulse.autonomy.level2.name' },
  { level: 3, labelKey: 'pulse.autonomy.level3.name' },
  { level: 4, labelKey: 'pulse.autonomy.level4.name' },
]

function formatTargetDate(raw: string | null, locale: string): string | null {
  if (!raw) return null
  const date = new Date(raw)
  if (Number.isNaN(date.getTime())) return raw
  try {
    return new Intl.DateTimeFormat(locale, {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
    }).format(date)
  } catch {
    return raw
  }
}

export function PulseObjectivesPanel({
  client,
  pulseId,
  objectives,
  onObjectivesChange,
  onObjectiveCreated,
  onObjectiveUpdated,
  className = '',
}: PulseObjectivesPanelProps) {
  const { t, locale } = useI18n()

  const [localOverlay, setLocalOverlay] = useState<{
    baseObjectives: PulseObjective[]
    patches: Record<string, PulseObjective>
    added: PulseObjective[]
  }>({
    baseObjectives: objectives,
    patches: {},
    added: [],
  })
  const [newTitle, setNewTitle] = useState<string>('')
  const [creating, setCreating] = useState<boolean>(false)
  const [busyIds, setBusyIds] = useState<Record<string, boolean>>({})
  const [showArchived, setShowArchived] = useState<boolean>(false)
  const [errorKey, setErrorKey] = useState<TranslationKey | null>(null)

  const isOverlayCurrent = localOverlay.baseObjectives === objectives
  const activePatches = useMemo(
    () => (isOverlayCurrent ? localOverlay.patches : {}),
    [isOverlayCurrent, localOverlay.patches],
  )
  const activeAdded = useMemo(
    () => (isOverlayCurrent ? localOverlay.added : []),
    [isOverlayCurrent, localOverlay.added],
  )

  const mergedObjectives = useMemo(() => {
    const byId = new Map<string, PulseObjective>()
    for (const item of objectives) {
      byId.set(item.objective_id, activePatches[item.objective_id] ?? item)
    }
    for (const added of activeAdded) {
      if (added.pulse_id === pulseId && !byId.has(added.objective_id)) {
        byId.set(added.objective_id, activePatches[added.objective_id] ?? added)
      }
    }
    return Array.from(byId.values())
  }, [objectives, activePatches, activeAdded, pulseId])

  const suggestedObjectives = useMemo(
    () => mergedObjectives.filter((item) => item.status === 'suggested'),
    [mergedObjectives],
  )
  const activeObjectives = useMemo(
    () => mergedObjectives.filter((item) => item.status === 'active'),
    [mergedObjectives],
  )
  const secondaryObjectives = useMemo(
    () =>
      mergedObjectives.filter(
        (item) =>
          item.status === 'paused' ||
          item.status === 'completed' ||
          item.status === 'archived',
      ),
    [mergedObjectives],
  )

  const applyObjectiveUpdate = async (
    objective: PulseObjective,
    patch: UpdatePulseObjectiveInput,
  ) => {
    if (busyIds[objective.objective_id]) return
    setBusyIds((prev) => ({ ...prev, [objective.objective_id]: true }))
    setErrorKey(null)
    try {
      const updated = await updatePulseObjective(client, objective.objective_id, patch)
      const nextList = mergedObjectives.map((item) =>
        item.objective_id === updated.objective_id ? updated : item,
      )
      if (!onObjectivesChange) {
        setLocalOverlay((prev) => {
          const sameBase = prev.baseObjectives === objectives
          return {
            baseObjectives: objectives,
            patches: { ...(sameBase ? prev.patches : {}), [updated.objective_id]: updated },
            added: sameBase ? prev.added : [],
          }
        })
      }
      onObjectiveUpdated?.(updated)
      onObjectivesChange?.(nextList)
      emitPulseUpdatedEvent({
        action: 'objective_updated',
        pulse_id: pulseId,
        objective_id: updated.objective_id,
      })
    } catch {
      setErrorKey('common.errors.saveFailed')
    } finally {
      setBusyIds((prev) => {
        const next = { ...prev }
        delete next[objective.objective_id]
        return next
      })
    }
  }

  const handleAddObjective = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const trimmed = newTitle.trim()
    if (!trimmed || creating) return

    setCreating(true)
    setErrorKey(null)
    try {
      const created = await createPulseObjective(client, {
        pulse_id: pulseId,
        title: trimmed,
      })
      setNewTitle('')
      const nextList = [
        ...mergedObjectives.filter((item) => item.objective_id !== created.objective_id),
        created,
      ]
      if (!onObjectivesChange) {
        setLocalOverlay((prev) => {
          const sameBase = prev.baseObjectives === objectives
          const existingAdded = sameBase ? prev.added : []
          return {
            baseObjectives: objectives,
            patches: sameBase ? prev.patches : {},
            added: [
              ...existingAdded.filter((item) => item.objective_id !== created.objective_id),
              created,
            ],
          }
        })
      }
      onObjectiveCreated?.(created)
      onObjectivesChange?.(nextList)
      emitPulseUpdatedEvent({
        action: 'objective_created',
        pulse_id: pulseId,
        objective_id: created.objective_id,
      })
    } catch {
      setErrorKey('common.errors.saveFailed')
    } finally {
      setCreating(false)
    }
  }

  return (
    <aside
      className={`orin-glass-card pulse-objectives${className ? ` ${className}` : ''}`}
      data-testid="pulse-objectives-panel"
      aria-label={t('pulse.objectives.title')}
    >
      <header className="pulse-objectives__header">
        <h2 className="pulse-objectives__title">{t('pulse.objectives.title')}</h2>
        <span className="pulse-badge pulse-badge--accent">
          {t('pulse.objectives.activeCount', { count: activeObjectives.length })}
        </span>
      </header>

      {errorKey ? (
        <div className="pulse-objectives__error" role="alert">
          {t(errorKey)}
        </div>
      ) : null}

      {suggestedObjectives.length > 0 ? (
        <section
          className="pulse-objectives__section pulse-objectives__section--suggested"
          data-testid="pulse-suggested-objectives"
          aria-label={t('pulse.objectives.suggestedTitle')}
        >
          <h3 className="pulse-objectives__section-title">
            {t('pulse.objectives.suggestedTitle')}
          </h3>
          <ul className="pulse-objectives__list">
            {suggestedObjectives.map((objective) => {
              const isBusy = Boolean(busyIds[objective.objective_id])
              return (
                <li
                  key={objective.objective_id}
                  className="pulse-objectives__item"
                  data-testid={`objective-item-${objective.objective_id}`}
                >
                  <p className="pulse-objectives__item-title">{objective.title}</p>
                  {objective.description ? (
                    <p className="pulse-objectives__item-desc">{objective.description}</p>
                  ) : null}
                  <div className="pulse-objectives__actions">
                    <button
                      type="button"
                      className="orin-glass-button orin-glass-button--primary pulse-objectives__action-btn"
                      data-testid={`objective-confirm-${objective.objective_id}`}
                      disabled={isBusy}
                      onClick={() => {
                        void applyObjectiveUpdate(objective, { confirm: true })
                      }}
                    >
                      {t('pulse.objectives.confirm')}
                    </button>
                    <button
                      type="button"
                      className="orin-glass-button pulse-objectives__action-btn"
                      data-testid={`objective-dismiss-${objective.objective_id}`}
                      disabled={isBusy}
                      onClick={() => {
                        void applyObjectiveUpdate(objective, { status: 'archived' })
                      }}
                    >
                      {t('pulse.objectives.dismiss')}
                    </button>
                  </div>
                </li>
              )
            })}
          </ul>
        </section>
      ) : null}

      <section
        className="pulse-objectives__section"
        aria-label={t('pulse.objectives.activeTitle')}
      >
        <h3 className="pulse-objectives__section-title">
          {t('pulse.objectives.activeTitle')}
        </h3>

        {activeObjectives.length === 0 ? (
          <p className="pulse-objectives__empty">{t('pulse.objectives.empty')}</p>
        ) : (
          <ul className="pulse-objectives__list">
            {activeObjectives.map((objective) => {
              const isBusy = Boolean(busyIds[objective.objective_id])
              const formattedDate = formatTargetDate(objective.target_date, locale)
              const autonomyValue =
                typeof objective.autonomy_override === 'number'
                  ? String(objective.autonomy_override)
                  : ''

              return (
                <li
                  key={objective.objective_id}
                  className="pulse-objectives__item"
                  data-testid={`objective-item-${objective.objective_id}`}
                >
                  <p className="pulse-objectives__item-title">{objective.title}</p>
                  {objective.description ? (
                    <p className="pulse-objectives__item-desc">{objective.description}</p>
                  ) : null}
                  {formattedDate ? (
                    <span className="pulse-objectives__target-date">
                      {t('pulse.objectives.targetDateLabel')}: {formattedDate}
                    </span>
                  ) : null}

                  <div className="pulse-objectives__controls">
                    <select
                      className="pulse-objectives__select"
                      data-testid={`objective-priority-${objective.objective_id}`}
                      aria-label={t('pulse.objectives.priorityLabel')}
                      value={objective.priority}
                      disabled={isBusy}
                      onChange={(event) => {
                        const nextPriority = event.target.value as ObjectivePriority
                        void applyObjectiveUpdate(objective, { priority: nextPriority })
                      }}
                    >
                      {PRIORITY_OPTIONS.map((opt) => (
                        <option key={opt.value} value={opt.value}>
                          {t(opt.labelKey)}
                        </option>
                      ))}
                    </select>

                    <select
                      className="pulse-objectives__select"
                      data-testid={`objective-autonomy-${objective.objective_id}`}
                      aria-label={t('pulse.objectives.autonomyOverrideLabel')}
                      value={autonomyValue}
                      disabled={isBusy}
                      onChange={(event) => {
                        const raw = event.target.value
                        const override = raw === '' ? null : Number(raw)
                        void applyObjectiveUpdate(objective, {
                          autonomy_override: override,
                        })
                      }}
                    >
                      <option value="">{t('pulse.objectives.inheritAutonomy')}</option>
                      {AUTONOMY_OVERRIDE_OPTIONS.map((opt) => (
                        <option key={opt.level} value={String(opt.level)}>
                          {t(opt.labelKey)}
                        </option>
                      ))}
                    </select>
                  </div>

                  <div className="pulse-objectives__actions">
                    <button
                      type="button"
                      className="orin-glass-button pulse-objectives__action-btn"
                      data-testid={`objective-complete-${objective.objective_id}`}
                      disabled={isBusy}
                      onClick={() => {
                        void applyObjectiveUpdate(objective, { status: 'completed' })
                      }}
                    >
                      {t('pulse.objectives.complete')}
                    </button>
                    <button
                      type="button"
                      className="orin-glass-button pulse-objectives__action-btn"
                      data-testid={`objective-pause-${objective.objective_id}`}
                      disabled={isBusy}
                      onClick={() => {
                        void applyObjectiveUpdate(objective, { status: 'paused' })
                      }}
                    >
                      {t('pulse.objectives.pause')}
                    </button>
                    <button
                      type="button"
                      className="orin-glass-button pulse-objectives__action-btn"
                      data-testid={`objective-archive-${objective.objective_id}`}
                      disabled={isBusy}
                      onClick={() => {
                        void applyObjectiveUpdate(objective, { status: 'archived' })
                      }}
                    >
                      {t('pulse.objectives.archive')}
                    </button>
                  </div>
                </li>
              )
            })}
          </ul>
        )}
      </section>

      <form
        className="pulse-objectives__form"
        data-testid="pulse-add-objective-form"
        onSubmit={(event) => {
          void handleAddObjective(event)
        }}
      >
        <input
          type="text"
          className="pulse-objectives__input"
          data-testid="pulse-add-objective-input"
          aria-label={t('pulse.objectives.addObjective')}
          placeholder={t('pulse.objectives.placeholder')}
          value={newTitle}
          disabled={creating}
          onChange={(event) => setNewTitle(event.target.value)}
        />
        <button
          type="submit"
          className="orin-glass-button orin-glass-button--primary pulse-objectives__action-btn"
          data-testid="pulse-add-objective-submit"
          disabled={creating || newTitle.trim().length === 0}
        >
          {t('pulse.objectives.addObjective')}
        </button>
      </form>

      {secondaryObjectives.length > 0 ? (
        <section className="pulse-objectives__section">
          <button
            type="button"
            className="orin-glass-button pulse-objectives__toggle-archived"
            data-testid="pulse-toggle-completed-objectives"
            aria-expanded={showArchived}
            onClick={() => setShowArchived((prev) => !prev)}
          >
            {showArchived
              ? t('pulse.objectives.hideCompleted')
              : t('pulse.objectives.showCompleted')}
          </button>

          {showArchived ? (
            <>
              <h3 className="pulse-objectives__section-title">
                {t('pulse.objectives.archivedTitle')}
              </h3>
              <ul className="pulse-objectives__list" data-testid="pulse-archived-objectives">
                {secondaryObjectives.map((objective) => {
                  const isBusy = Boolean(busyIds[objective.objective_id])
                  return (
                    <li
                      key={objective.objective_id}
                      className="pulse-objectives__item"
                      data-testid={`objective-item-${objective.objective_id}`}
                    >
                      <p className="pulse-objectives__item-title">{objective.title}</p>
                      <div className="pulse-objectives__actions">
                        <button
                          type="button"
                          className="orin-glass-button pulse-objectives__action-btn"
                          data-testid={`objective-resume-${objective.objective_id}`}
                          disabled={isBusy}
                          onClick={() => {
                            void applyObjectiveUpdate(objective, { status: 'active' })
                          }}
                        >
                          {t('pulse.objectives.resume')}
                        </button>
                      </div>
                    </li>
                  )
                })}
              </ul>
            </>
          ) : null}
        </section>
      ) : null}
    </aside>
  )
}
