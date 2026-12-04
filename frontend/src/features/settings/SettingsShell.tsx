import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { Brand } from '../../components/Brand'
import { useI18n } from '../../i18n'
import { SettingsNav, type BadgeMap } from './SettingsNav'

export function SettingsShell({
  badges,
  drawer,
  children,
}: {
  badges: BadgeMap
  drawer?: ReactNode
  children: ReactNode
}) {
  const { t } = useI18n()

  return (
    <main className="settings-shell settings-shell--liquid-glass">
      <header className="settings-shell__bar orin-glass-pill">
        <Brand to="/" />
        <span>{t('settings.title')}</span>
        <Link to="/">{t('common.actions.back')}</Link>
      </header>
      <div className="settings-shell__body">
        <SettingsNav badges={badges} />
        <section className="settings-content">
          {children}
          {drawer && (
            <div className="settings-content__drawer" data-testid="settings-drawer-slot">
              {drawer}
            </div>
          )}
        </section>
      </div>
    </main>
  )
}
