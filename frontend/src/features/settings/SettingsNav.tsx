import type { ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { useSession } from '../../app/useSession'
import { useI18n } from '../../i18n'
import { aggregateHubBadge, visibleSettingsHubs, type SettingsHubId } from './hubs'
import type { SettingsBadge } from './sections'

export type BadgeState = { value: string; pending?: boolean }
export type BadgeMap = Partial<Record<SettingsBadge, BadgeState>>

function renderHubIcon(hubId: SettingsHubId): ReactNode {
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

function isHubActive(pathname: string, hubId: SettingsHubId, hubPath: string): boolean {
  if (pathname === hubPath || pathname.startsWith(`${hubPath}/`)) return true
  if (hubId === 'ai-models' && (pathname === '/settings/providers' || pathname.startsWith('/settings/providers/'))) {
    return true
  }
  return false
}

export function SettingsNav({ badges }: { badges: BadgeMap }) {
  const { pathname } = useLocation()
  const session = useSession()
  const { t } = useI18n()
  const hubs = visibleSettingsHubs(session)

  return (
    <nav className="settings-nav" aria-label={t('settings.title')}>
      <div
        className="settings-nav__primary settings-nav__hubs"
        data-testid="settings-primary-categories"
      >
        {hubs.map((hub) => {
          const active = isHubActive(pathname, hub.id, hub.path)
          const badge = aggregateHubBadge(hub, badges)
          return (
            <Link
              key={hub.id}
              to={hub.path}
              data-testid={`settings-hub-tab-${hub.id}`}
              className={active ? 'settings-nav__primary-item is-active' : 'settings-nav__primary-item'}
              aria-current={active ? 'page' : undefined}
            >
              <span className="settings-nav__primary-icon" aria-hidden="true">
                {renderHubIcon(hub.id)}
              </span>
              <span className="settings-nav__primary-label">{t(hub.titleKey)}</span>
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
            </Link>
          )
        })}
      </div>
    </nav>
  )
}
