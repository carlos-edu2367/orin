import { useMemo, useState } from 'react'
import { AnimatePresence } from 'motion/react'
import type {
  InitiativeDecisionInput,
  PulseInitiative,
} from '../../api/pulses'
import { useI18n, type TranslationKey } from '../../i18n'
import { PulseInitiativeCard } from './PulseInitiativeCard'
import './pulseWorkspace.css'

export type PulseFeedFilter =
  | 'needs_attention'
  | 'in_progress'
  | 'discoveries'
  | 'completed'
  | 'all'

const FEED_FILTERS: ReadonlyArray<{
  id: PulseFeedFilter
  labelKey: TranslationKey
  emptyKey: TranslationKey
}> = [
  {
    id: 'needs_attention',
    labelKey: 'pulse.workspace.filters.needsAttention',
    emptyKey: 'pulse.workspace.emptyStates.needsAttention',
  },
  {
    id: 'in_progress',
    labelKey: 'pulse.workspace.filters.inProgress',
    emptyKey: 'pulse.workspace.emptyStates.inProgress',
  },
  {
    id: 'discoveries',
    labelKey: 'pulse.workspace.filters.discoveries',
    emptyKey: 'pulse.workspace.emptyStates.discoveries',
  },
  {
    id: 'completed',
    labelKey: 'pulse.workspace.filters.completed',
    emptyKey: 'pulse.workspace.emptyStates.completed',
  },
  {
    id: 'all',
    labelKey: 'pulse.workspace.filters.all',
    emptyKey: 'pulse.workspace.emptyStates.all',
  },
]

export function filterPulseInitiatives(
  allItems: readonly PulseInitiative[],
  filter: PulseFeedFilter,
): PulseInitiative[] {
  // Task reports live only in the chat, as a message.
  const items = allItems.filter((item) => !item.chat_only)
  switch (filter) {
    case 'needs_attention':
      return items.filter(
        (item) =>
          item.state === 'awaiting_approval' ||
          (item.state === 'ready' &&
            item.kind !== 'feed_item' &&
            item.kind !== 'daily_digest'),
      )
    case 'in_progress':
      return items.filter(
        (item) => item.state === 'running' || item.state === 'evaluating',
      )
    case 'discoveries':
      return items.filter(
        (item) =>
          item.kind === 'feed_item' ||
          item.kind === 'discovery' ||
          item.kind === 'daily_digest',
      )
    case 'completed':
      return items.filter(
        (item) =>
          item.state === 'approved' ||
          item.state === 'rejected' ||
          item.state === 'snoozed' ||
          item.state === 'cancelled' ||
          item.state === 'failed',
      )
    case 'all':
    default:
      return items
  }
}

export type PulseInitiativeFeedProps = {
  initiatives: PulseInitiative[]
  filter?: PulseFeedFilter
  onFilterChange?: (filter: PulseFeedFilter) => void
  loading?: boolean
  loadingMore?: boolean
  nextCursor?: string | null
  onLoadMore?: () => void
  onDecide: (
    initiative: PulseInitiative,
    input: InitiativeDecisionInput,
  ) => Promise<void> | void
  onTalkAbout: (initiative: PulseInitiative) => void
  onOpenInCode?: (initiative: PulseInitiative) => void
  className?: string
}

export function PulseInitiativeFeed({
  initiatives,
  filter,
  onFilterChange,
  loading = false,
  loadingMore = false,
  nextCursor = null,
  onLoadMore,
  onDecide,
  onTalkAbout,
  onOpenInCode,
  className = '',
}: PulseInitiativeFeedProps) {
  const { t } = useI18n()
  const [internalFilter, setInternalFilter] = useState<PulseFeedFilter>('needs_attention')

  const activeFilter = filter ?? internalFilter

  const handleSelectFilter = (next: PulseFeedFilter) => {
    if (filter === undefined) {
      setInternalFilter(next)
    }
    onFilterChange?.(next)
  }

  const counts = useMemo<Record<PulseFeedFilter, number>>(
    () => ({
      needs_attention: filterPulseInitiatives(initiatives, 'needs_attention').length,
      in_progress: filterPulseInitiatives(initiatives, 'in_progress').length,
      discoveries: filterPulseInitiatives(initiatives, 'discoveries').length,
      completed: filterPulseInitiatives(initiatives, 'completed').length,
      all: filterPulseInitiatives(initiatives, 'all').length,
    }),
    [initiatives],
  )

  const filteredItems = useMemo(
    () => filterPulseInitiatives(initiatives, activeFilter),
    [initiatives, activeFilter],
  )

  const activeFilterMeta =
    FEED_FILTERS.find((item) => item.id === activeFilter) ?? FEED_FILTERS[0]

  return (
    <section
      className={`pulse-feed${className ? ` ${className}` : ''}`}
      data-testid="pulse-initiative-feed"
      aria-label={t('pulse.workspace.title')}
    >
      <div className="pulse-feed__filters" role="group" aria-label={t('pulse.workspace.title')}>
        {FEED_FILTERS.map((item) => {
          const isActive = item.id === activeFilter
          const count = counts[item.id]
          return (
            <button
              key={item.id}
              type="button"
              className={`orin-glass-pill pulse-feed__filter-pill${
                isActive ? ' pulse-feed__filter-pill--active' : ''
              }`}
              data-testid={`pulse-feed-filter-${item.id}`}
              aria-pressed={isActive}
              onClick={() => handleSelectFilter(item.id)}
            >
              <span>{t(item.labelKey)}</span>
              {count > 0 ? (
                <span className="pulse-feed__filter-count">{count}</span>
              ) : null}
            </button>
          )
        })}
      </div>

      {loading && filteredItems.length === 0 ? (
        <div
          className="orin-glass-card pulse-feed__empty"
          role="status"
          aria-label={t('common.a11y.loading')}
        >
          {t('common.status.loading')}
        </div>
      ) : filteredItems.length === 0 ? (
        <div className="orin-glass-card pulse-feed__empty" data-testid="pulse-feed-empty">
          {t(activeFilterMeta.emptyKey)}
        </div>
      ) : (
        <div className="pulse-feed__list">
          <AnimatePresence mode="popLayout">
            {filteredItems.map((initiative) => (
              <PulseInitiativeCard
                key={initiative.initiative_id}
                initiative={initiative}
                onDecide={onDecide}
                onTalkAbout={onTalkAbout}
                onOpenInCode={onOpenInCode}
              />
            ))}
          </AnimatePresence>
        </div>
      )}

      {nextCursor && onLoadMore ? (
        <div className="pulse-feed__load-more-wrap">
          <button
            type="button"
            className="orin-glass-button"
            data-testid="pulse-feed-load-more"
            disabled={loadingMore}
            onClick={onLoadMore}
          >
            {loadingMore ? t('common.status.loading') : t('pulse.workspace.loadMore')}
          </button>
        </div>
      ) : null}
    </section>
  )
}
