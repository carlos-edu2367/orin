import { createContext, useContext, type ReactNode } from 'react'
import { useLocation } from 'react-router-dom'
import { useI18n } from '../../i18n'
import { findSettingsItem } from './sections'

const SettingsEmbeddedContext = createContext(false)

export function SettingsEmbeddedProvider({ children }: { children: ReactNode }) {
  return <SettingsEmbeddedContext.Provider value={true}>{children}</SettingsEmbeddedContext.Provider>
}

export function useSettingsEmbedded(): boolean {
  return useContext(SettingsEmbeddedContext)
}

export function SettingsSection({ eyebrow, title, lede, actions, children }: {
  eyebrow: string
  title?: string
  lede?: string
  actions?: ReactNode
  children: ReactNode
}) {
  const { t } = useI18n()
  const item = findSettingsItem(useLocation().pathname)
  const embedded = useSettingsEmbedded()
  const heading = title ?? item?.label ?? t('settings.title')
  return <>
    <div className="settings-section__head">
      <div>
        <p className="eyebrow">{eyebrow}</p>
        {embedded ? (
          <h2 className="settings-section__title">{heading}</h2>
        ) : (
          <h1 className="settings-section__title">{heading}</h1>
        )}
        <p className="settings-content__lede">{lede ?? item?.lede ?? ''}</p>
      </div>
      {actions && <div className="settings-section__actions">{actions}</div>}
    </div>
    {children}
  </>
}
