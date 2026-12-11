import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useSession } from '../../app/useSession'
import { useI18n } from '../../i18n'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'

const LOCAL_DISPLAY_NAME_KEY = 'orin.user.displayName'

export function readLocalDisplayName(fallback = 'You'): string {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return fallback
    const stored = window.localStorage.getItem(LOCAL_DISPLAY_NAME_KEY)?.trim()
    return stored && stored.length > 0 ? stored.slice(0, 60) : fallback
  } catch {
    return fallback
  }
}

export type ProfileMenuProps = {
  showLocalFallback?: boolean
  onOpenPreferences?: () => void
}

export function ProfileMenu({ showLocalFallback = false, onOpenPreferences }: ProfileMenuProps = {}) {
  const session = useSession()
  const { t } = useI18n()
  const navigate = useNavigate()
  const [open, setOpen] = useState(false)
  const containerRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!open) return
    function handleKeyDown(event: KeyboardEvent) {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.stopPropagation()
        setOpen(false)
      }
    }
    function handlePointerDown(event: PointerEvent) {
      const target = event.target as Node | null
      if (containerRef.current && target && !containerRef.current.contains(target)) {
        setOpen(false)
      }
    }
    document.addEventListener('keydown', handleKeyDown)
    document.addEventListener('pointerdown', handlePointerDown)
    return () => {
      document.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('pointerdown', handlePointerDown)
    }
  }, [open])

  const isSessionUser = session.mode === 'session' && Boolean(session.user)
  if (!isSessionUser && !showLocalFallback) return null

  const name = isSessionUser && session.user
    ? session.user.displayName
    : readLocalDisplayName(t('common.auth.you'))
  const initial = (name.trim().slice(0, 1) || 'O').toUpperCase()

  return (
    <div ref={containerRef} className="profile-menu" data-testid="sidebar-profile-menu">
      <button
        type="button"
        className="profile-menu__button"
        data-testid="sidebar-profile-trigger"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={t('common.auth.profileTrigger', { name })}
        onClick={() => setOpen((value) => !value)}
      >
        <span className="profile-menu__avatar" aria-hidden="true">{initial}</span>
        <span className="profile-menu__name project-navigation__rail-hide">{name}</span>
        <span className="profile-menu__chevron project-navigation__rail-hide" aria-hidden="true">›</span>
      </button>
      {open && (
        <div className="profile-menu__list" role="menu" aria-label={t('common.auth.accountMenu')}>
          {onOpenPreferences && (
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setOpen(false)
                onOpenPreferences()
              }}
            >
              {t('common.auth.appearanceAndThemes')}
            </button>
          )}
          {isSessionUser ? (
            <>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setOpen(false)
                  navigate('/change-password')
                }}
              >
                {t('common.auth.changePasswordTitle')}
              </button>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  setOpen(false)
                  void session.signOut()
                }}
              >
                {t('common.auth.signOut')}
              </button>
            </>
          ) : (
            <button
              type="button"
              role="menuitem"
              onClick={() => {
                setOpen(false)
                navigate('/settings/general')
              }}
            >
              {t('common.nav.settings')}
            </button>
          )}
        </div>
      )}
    </div>
  )
}
