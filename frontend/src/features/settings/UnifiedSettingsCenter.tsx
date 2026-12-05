import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { useSession } from '../../app/useSession'
import { useI18n } from '../../i18n'
import type { BadgeMap } from './SettingsNav'
import { SettingsEmbeddedProvider } from './SettingsSection'
import {
  SETTINGS_HUBS,
  aggregateHubBadge,
  normalizeAnchorId,
  resolveAccordionForAnchor,
  searchSettingsEntries,
  visibleSettingsHubs,
  type SettingsHubId,
  type SettingsSearchEntry,
} from './hubs'
import {
  AiModelsHub,
  CapabilitiesHub,
  ChannelsMobileHub,
  GeneralHub,
  PrivacyServerHub,
  PulseVoiceHub,
} from './hubs/index'
import './unifiedSettings.css'

export type UnifiedSettingsCenterProps = {
  mode: 'modal' | 'page'
  activeHub?: SettingsHubId
  initialHub?: SettingsHubId
  initialAnchor?: string | null
  onSelectHub?: (hubId: SettingsHubId) => void
  onClose?: () => void
  badges?: BadgeMap
  client?: ApiClient
  hideRail?: boolean
}

function HubIcon({ hubId }: { hubId: SettingsHubId }): ReactNode {
  switch (hubId) {
    case 'general':
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path
            d="M2.5 4.5H13.5M2.5 8H13.5M2.5 11.5H13.5"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="round"
          />
        </svg>
      )
    case 'pulse-voice':
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <rect x="6" y="2.25" width="4" height="7" rx="2" stroke="currentColor" strokeWidth="1.4" />
          <path
            d="M3.75 7.5A4.25 4.25 0 0 0 12.25 7.5M8 11.75V13.75"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinecap="round"
          />
        </svg>
      )
    case 'ai-models':
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <circle cx="8" cy="8" r="5.25" stroke="currentColor" strokeWidth="1.4" />
          <circle cx="8" cy="8" r="1.75" fill="currentColor" />
        </svg>
      )
    case 'channels-mobile':
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <rect x="4.5" y="2" width="7" height="12" rx="1.6" stroke="currentColor" strokeWidth="1.4" />
          <circle cx="8" cy="11.5" r="0.8" fill="currentColor" />
        </svg>
      )
    case 'capabilities':
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path
            d="M3.25 4.5C3.25 3.67 3.92 3 4.75 3H11.25C12.08 3 12.75 3.67 12.75 4.5V11.5C12.75 12.33 12.08 13 11.25 13H4.75C3.92 13 3.25 12.33 3.25 11.5V4.5Z"
            stroke="currentColor"
            strokeWidth="1.4"
          />
          <path d="M5.5 6.25H10.5M5.5 9.25H8.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
        </svg>
      )
    case 'privacy-server':
      return (
        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
          <path
            d="M8 2.25L12.75 4.25V7.75C12.75 10.65 10.72 12.88 8 13.75C5.28 12.88 3.25 10.65 3.25 7.75V4.25L8 2.25Z"
            stroke="currentColor"
            strokeWidth="1.4"
            strokeLinejoin="round"
          />
        </svg>
      )
  }
}

export function UnifiedSettingsCenter({
  mode,
  activeHub: controlledHub,
  initialHub = 'general',
  initialAnchor = null,
  onSelectHub,
  onClose,
  badges = {},
  client,
  hideRail = false,
}: UnifiedSettingsCenterProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const session = useSession()
  const { t } = useI18n()
  const location = useLocation()
  const navigate = useNavigate()

  const hubs = useMemo(() => visibleSettingsHubs(session), [session])
  const [internalHub, setInternalHub] = useState<SettingsHubId>(initialHub)
  const [prevInitialHub, setPrevInitialHub] = useState<SettingsHubId>(initialHub)
  if (prevInitialHub !== initialHub) {
    setPrevInitialHub(initialHub)
    setInternalHub(initialHub)
  }

  const currentHub: SettingsHubId = controlledHub ?? internalHub
  const currentHubDef = useMemo(
    () => hubs.find((item) => item.id === currentHub) ?? SETTINGS_HUBS[0],
    [hubs, currentHub],
  )

  const [searchQuery, setSearchQuery] = useState('')
  const [activeResultIndex, setActiveResultIndex] = useState(0)
  const [highlightedAnchor, setHighlightedAnchor] = useState<string | null>(() =>
    initialAnchor ? normalizeAnchorId(initialAnchor) : null,
  )
  const [accordionSignals, setAccordionSignals] = useState<Record<string, number>>(() => {
    if (initialAnchor) {
      const acc = resolveAccordionForAnchor(initialAnchor)
      if (acc) return { [acc]: 1 }
    }
    return {}
  })

  const bumpAccordionSignal = useCallback((accordionId: string) => {
    setAccordionSignals((prev) => ({
      ...prev,
      [accordionId]: (prev[accordionId] ?? 0) + 1,
    }))
  }, [])

  const searchInputRef = useRef<HTMLInputElement>(null)

  const searchResults = useMemo(
    () => searchSettingsEntries(searchQuery, session, t),
    [searchQuery, session, t],
  )
  const hasSearchQuery = searchQuery.trim().length > 0
  const safeResultIndex =
    searchResults.length > 0 ? Math.min(activeResultIndex, searchResults.length - 1) : 0

  const scrollToAnchor = useCallback(
    (anchor: string, explicitAccordionId?: string) => {
      const normalized = normalizeAnchorId(anchor)
      setHighlightedAnchor(normalized)
      const accordion =
        explicitAccordionId ??
        resolveAccordionForAnchor(anchor) ??
        resolveAccordionForAnchor(normalized)
      if (accordion) {
        bumpAccordionSignal(accordion)
      }
      const scrollTarget = () => {
        const targetEl = document.getElementById(`section-${normalized}`)
        if (targetEl && typeof targetEl.scrollIntoView === 'function') {
          targetEl.scrollIntoView({ behavior: 'smooth', block: 'start' })
        }
      }
      if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
        window.requestAnimationFrame(scrollTarget)
      } else {
        scrollTarget()
      }
    },
    [bumpAccordionSignal],
  )

  // Sync URL hash anchor in page mode
  useEffect(() => {
    if (mode !== 'page') return
    const rawHash = location.hash
    if (!rawHash) return
    const normalized = normalizeAnchorId(rawHash)
    const accordion = resolveAccordionForAnchor(rawHash) ?? resolveAccordionForAnchor(normalized)
    const frame = window.requestAnimationFrame(() => {
      setHighlightedAnchor(normalized)
      if (accordion) {
        bumpAccordionSignal(accordion)
      }
      const targetEl = document.getElementById(`section-${normalized}`)
      if (targetEl && typeof targetEl.scrollIntoView === 'function') {
        targetEl.scrollIntoView({ behavior: 'smooth', block: 'start' })
      }
    })
    return () => window.cancelAnimationFrame(frame)
  }, [bumpAccordionSignal, mode, location.hash])

  const selectHub = useCallback(
    (hubId: SettingsHubId, anchor?: string, accordionId?: string) => {
      setInternalHub(hubId)
      onSelectHub?.(hubId)
      if (mode === 'page') {
        const hubDef = SETTINGS_HUBS.find((item) => item.id === hubId)
        if (hubDef) {
          const hashPart = anchor ? `#${normalizeAnchorId(anchor)}` : ''
          const nextUrl = `${hubDef.path}${location.search}${hashPart}`
          if (`${location.pathname}${location.search}${location.hash}` !== nextUrl) {
            navigate(nextUrl)
          }
        }
      }
      if (anchor) {
        scrollToAnchor(anchor, accordionId)
      } else if (accordionId) {
        bumpAccordionSignal(accordionId)
      }
    },
    [
      bumpAccordionSignal,
      location.hash,
      location.pathname,
      location.search,
      mode,
      navigate,
      onSelectHub,
      scrollToAnchor,
    ],
  )

  const handleSelectSearchEntry = useCallback(
    (entry: SettingsSearchEntry) => {
      setSearchQuery('')
      setActiveResultIndex(0)
      selectHub(entry.hubId, entry.anchor, entry.accordionId)
    },
    [selectHub],
  )

  function handleSearchKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'ArrowDown' && searchResults.length > 0) {
      event.preventDefault()
      setActiveResultIndex((prev) => (prev + 1) % searchResults.length)
      return
    }
    if (event.key === 'ArrowUp' && searchResults.length > 0) {
      event.preventDefault()
      setActiveResultIndex((prev) => (prev - 1 + searchResults.length) % searchResults.length)
      return
    }
    if (event.key === 'Enter' && searchResults.length > 0) {
      event.preventDefault()
      const selected = searchResults[safeResultIndex]
      if (selected) handleSelectSearchEntry(selected)
      return
    }
    if (event.key === 'Escape' && hasSearchQuery) {
      event.preventDefault()
      event.stopPropagation()
      setSearchQuery('')
      setActiveResultIndex(0)
    }
  }

  return (
    <div
      className={`unified-settings unified-settings--${mode}`}
      data-testid="unified-settings-center"
    >
      <header className="unified-settings__topbar">
        <div className="unified-settings__brand">
          {mode === 'page' ? (
            <h1
              id="unified-settings-heading"
              className="unified-settings__title"
              data-testid="unified-settings-title"
            >
              {t('settings.title')}
            </h1>
          ) : (
            <h2
              id="unified-settings-heading"
              className="unified-settings__title"
              data-testid="unified-settings-title"
            >
              {t('settings.title')}
            </h2>
          )}
          <p className="unified-settings__subtitle">{t('settings.subtitle')}</p>
        </div>

        <div className="unified-settings__topbar-actions">
          <div className="unified-settings__search-wrap">
            <div className="unified-settings__search-box orin-glass-pill">
              <span className="unified-settings__search-icon" aria-hidden="true">
                <svg width="15" height="15" viewBox="0 0 16 16" fill="none">
                  <circle cx="7" cy="7" r="4.75" stroke="currentColor" strokeWidth="1.4" />
                  <path
                    d="M10.75 10.75L13.75 13.75"
                    stroke="currentColor"
                    strokeWidth="1.4"
                    strokeLinecap="round"
                  />
                </svg>
              </span>
              <input
                ref={searchInputRef}
                type="search"
                role="combobox"
                aria-expanded={hasSearchQuery}
                aria-controls="settings-search-results"
                aria-activedescendant={
                  hasSearchQuery && searchResults[safeResultIndex]
                    ? `settings-search-option-${searchResults[safeResultIndex].id}`
                    : undefined
                }
                aria-label={t('common.a11y.search')}
                placeholder={t('settings.searchPlaceholder')}
                className="unified-settings__search-input"
                data-testid="settings-search-input"
                value={searchQuery}
                onChange={(event) => {
                  setSearchQuery(event.target.value)
                  setActiveResultIndex(0)
                }}
                onKeyDown={handleSearchKeyDown}
              />
              {hasSearchQuery && (
                <button
                  type="button"
                  className="unified-settings__search-clear"
                  data-testid="settings-search-clear"
                  aria-label={t('settings.clearSearch')}
                  onClick={() => {
                    setSearchQuery('')
                    setActiveResultIndex(0)
                    searchInputRef.current?.focus()
                  }}
                >
                  {t('common.actions.clear')}
                </button>
              )}
            </div>

            {hasSearchQuery && (
              <div
                id="settings-search-results"
                role="listbox"
                className="unified-settings__search-dropdown orin-glass-popover"
                data-testid="settings-search-results"
                aria-label={t('settings.title')}
              >
                {searchResults.length > 0 ? (
                  <>
                    <p className="unified-settings__search-count">
                      {t('settings.searchResultsCount', { count: searchResults.length })}
                    </p>
                    {searchResults.map((entry, idx) => {
                      const hubDef = SETTINGS_HUBS.find((h) => h.id === entry.hubId)
                      const isActive = idx === safeResultIndex
                      return (
                        <button
                          key={entry.id}
                          id={`settings-search-option-${entry.id}`}
                          type="button"
                          role="option"
                          aria-selected={isActive}
                          data-testid={`settings-search-result-${entry.id}`}
                          className={`unified-settings__search-result${isActive ? ' is-active' : ''}`}
                          onMouseEnter={() => setActiveResultIndex(idx)}
                          onClick={() => handleSelectSearchEntry(entry)}
                        >
                          <span className="unified-settings__search-result-copy">
                            <strong>{t(entry.titleKey)}</strong>
                            <span>{t(entry.descriptionKey)}</span>
                          </span>
                          {hubDef && (
                            <span className="unified-settings__search-hub-tag">
                              {t(hubDef.shortTitleKey)}
                            </span>
                          )}
                        </button>
                      )
                    })}
                  </>
                ) : (
                  <div
                    className="unified-settings__search-empty"
                    data-testid="settings-search-empty"
                  >
                    <strong>{t('settings.searchEmptyTitle')}</strong>
                    <p>{t('settings.searchEmptyDescription')}</p>
                  </div>
                )}
              </div>
            )}
          </div>

          {mode === 'modal' && onClose && (
            <button
              type="button"
              className="unified-settings__close-btn"
              data-testid="close-preferences-modal"
              aria-label={t('settings.closeModal')}
              onClick={onClose}
            >
              <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden="true">
                <path
                  d="M3 3L11 11M11 3L3 11"
                  stroke="currentColor"
                  strokeWidth="1.6"
                  strokeLinecap="round"
                />
              </svg>
            </button>
          )}
        </div>
      </header>

      <div
        className={`unified-settings__layout${hideRail ? ' unified-settings__layout--single' : ''}`}
      >
        {!hideRail && (
          <nav
            className="unified-settings__rail"
            role={mode === 'modal' ? 'tablist' : undefined}
            aria-label={t('settings.title')}
            data-testid="settings-hub-rail"
          >
            {hubs.map((hub) => {
              const isActive = hub.id === currentHub
              const badge = aggregateHubBadge(hub, badges)
              return (
                <button
                  key={hub.id}
                  type="button"
                  role={mode === 'modal' ? 'tab' : undefined}
                  aria-selected={mode === 'modal' ? isActive : undefined}
                  aria-current={mode === 'page' && isActive ? 'page' : undefined}
                  data-testid={`settings-hub-tab-${hub.id}`}
                  className={`unified-settings__hub-tab${isActive ? ' is-active' : ''}`}
                  onClick={() => selectHub(hub.id)}
                >
                  <span className="unified-settings__hub-tab-main">
                    <span className="unified-settings__hub-tab-icon">
                      <HubIcon hubId={hub.id} />
                    </span>
                    <span className="unified-settings__hub-tab-label">{t(hub.titleKey)}</span>
                  </span>
                  {badge && (
                    <span className="settings-nav__badge" data-testid="settings-nav-badge">
                      {badge.pending && (
                        <span
                          className="settings-nav__pending"
                          role="img"
                          aria-label={t('common.status.warning')}
                        />
                      )}
                      {badge.value}
                    </span>
                  )}
                </button>
              )
            })}
          </nav>
        )}

        <section
          className="unified-settings__content"
          aria-labelledby="unified-settings-hub-heading"
        >
          <div className="unified-settings__hub-header">
            <h2 id="unified-settings-hub-heading">{t(currentHubDef.titleKey)}</h2>
            <p>{t(currentHubDef.descriptionKey)}</p>
          </div>

          <SettingsEmbeddedProvider>
            {currentHub === 'general' && (
              <GeneralHub
                client={apiClient}
                highlightedAnchor={highlightedAnchor}
                accordionSignals={accordionSignals}
              />
            )}
            {currentHub === 'pulse-voice' && (
              <PulseVoiceHub
                client={apiClient}
                highlightedAnchor={highlightedAnchor}
                accordionSignals={accordionSignals}
              />
            )}
            {currentHub === 'ai-models' && (
              <AiModelsHub
                client={apiClient}
                highlightedAnchor={highlightedAnchor}
                accordionSignals={accordionSignals}
              />
            )}
            {currentHub === 'channels-mobile' && (
              <ChannelsMobileHub
                client={apiClient}
                highlightedAnchor={highlightedAnchor}
                accordionSignals={accordionSignals}
              />
            )}
            {currentHub === 'capabilities' && (
              <CapabilitiesHub
                client={apiClient}
                highlightedAnchor={highlightedAnchor}
                accordionSignals={accordionSignals}
              />
            )}
            {currentHub === 'privacy-server' && (
              <PrivacyServerHub
                client={apiClient}
                highlightedAnchor={highlightedAnchor}
                accordionSignals={accordionSignals}
              />
            )}
          </SettingsEmbeddedProvider>
        </section>
      </div>
    </div>
  )
}
