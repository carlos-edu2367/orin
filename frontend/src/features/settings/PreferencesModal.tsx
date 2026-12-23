import { useEffect, useMemo, useRef, type JSX, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { useI18n } from '../../i18n'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import { UnifiedSettingsCenter } from './UnifiedSettingsCenter'
import { mapLegacyTabToHub, type SettingsHubId } from './hubs'
import { useSettingsBadges } from './useSettingsBadges'

export type PreferencesTab = 'appearance' | 'general' | 'system' | 'about'

export type PreferencesModalProps = {
  open: boolean
  initialTab?: PreferencesTab
  initialHub?: SettingsHubId
  onClose: () => void
  client?: ApiClient
}

function mapLegacyTabToAnchor(tab?: PreferencesTab): string | null {
  if (tab === 'general') return 'runtime'
  if (tab === 'about') return 'about'
  if (tab === 'system') return 'files-folders'
  return 'appearance'
}

export function PreferencesModal({
  open,
  initialTab = 'appearance',
  initialHub,
  onClose,
  client,
}: PreferencesModalProps): JSX.Element | null {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { t } = useI18n()
  const badges = useSettingsBadges(apiClient, { enabled: open })
  const dialogRef = useRef<HTMLDivElement>(null)
  const restoreFocusRef = useRef<HTMLElement | null>(null)

  const resolvedHub: SettingsHubId = initialHub ?? mapLegacyTabToHub(initialTab)
  const resolvedAnchor = initialHub ? null : mapLegacyTabToAnchor(initialTab)

  useEffect(() => {
    if (!open) return undefined
    restoreFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    dialogRef.current?.focus()
    return () => {
      restoreFocusRef.current?.focus()
    }
  }, [open])

  useEffect(() => {
    if (!open) return undefined
    const onDocumentKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key !== 'Escape') return
      if (
        dialogRef.current &&
        event.target instanceof Node &&
        dialogRef.current.contains(event.target)
      ) {
        return
      }
      // A dialog opened from inside the modal (portal on the body) closes first
      if (event.target instanceof Element && event.target.closest('[aria-modal="true"]')) return
      event.stopPropagation()
      event.stopImmediatePropagation()
      event.preventDefault()
      onClose()
    }
    document.addEventListener('keydown', onDocumentKeyDown, true)
    return () => {
      document.removeEventListener('keydown', onDocumentKeyDown, true)
    }
  }, [open, onClose])

  if (!open) return null

  function handleDialogKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    // React events also bubble out of portals: a dialog opened from here handles its own Escape
    if (event.target instanceof Node && !dialogRef.current?.contains(event.target)) return
    if (event.key === 'Escape') {
      event.stopPropagation()
      event.preventDefault()
      onClose()
    }
  }

  return (
    <div
      className="preferences-modal__backdrop"
      data-testid="preferences-modal"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div
        ref={dialogRef}
        className="preferences-modal__dialog preferences-modal__dialog--liquid-glass orin-glass-sheet"
        role="dialog"
        aria-modal="true"
        aria-label={t('settings.title')}
        tabIndex={-1}
        onKeyDown={handleDialogKeyDown}
      >
        <UnifiedSettingsCenter
          mode="modal"
          initialHub={resolvedHub}
          initialAnchor={resolvedAnchor}
          onClose={onClose}
          badges={badges}
          client={apiClient}
        />
      </div>
    </div>
  )
}
