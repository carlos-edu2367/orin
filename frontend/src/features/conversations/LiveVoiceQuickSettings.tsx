import { useEffect } from 'react'
import type { ApiClient } from '../../api/client'
import { VoiceConfigPanel } from '../voice/VoiceConfigPanel'
import { setLiveVoiceQuickSettingsOpen } from './live/wakeWord'

export type LiveVoiceQuickSettingsProps = {
  isOpen: boolean
  client?: ApiClient
  companionName?: string
  onClose: () => void
}

export function LiveVoiceQuickSettings(props: LiveVoiceQuickSettingsProps) {
  if (!props.isOpen) return null
  return <LiveVoiceQuickSettingsDrawer {...props} />
}

function LiveVoiceQuickSettingsDrawer({
  client,
  companionName = 'Orin',
  onClose,
}: LiveVoiceQuickSettingsProps) {
  useEffect(() => {
    setLiveVoiceQuickSettingsOpen(true)
    return () => setLiveVoiceQuickSettingsOpen(false)
  }, [])

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      const activeEl = document.activeElement
      if (
        activeEl instanceof HTMLInputElement &&
        (activeEl.dataset.testid === 'voice-pronunciation-term-input' ||
          activeEl.dataset.testid === 'voice-pronunciation-spoken-input') &&
        activeEl.value.length > 0
      ) {
        event.stopPropagation()
        activeEl.blur()
        return
      }
      event.stopPropagation()
      onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onClose])

  return (
    <div
      className="voice-settings"
      data-testid="live-voice-quick-settings"
      role="dialog"
      aria-modal="true"
      aria-labelledby="voice-settings-title"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose()
        }
      }}
    >
      <section className="voice-settings__panel">
        <header className="voice-settings__header">
          <div>
            <span className="voice-settings__eyebrow">Conversa por voz</span>
            <h2 id="voice-settings-title">Configurar voz de {companionName}</h2>
          </div>
          <button
            type="button"
            className="voice-button is-quiet"
            data-testid="live-quick-close-button"
            onClick={onClose}
            aria-label="Fechar configuração de voz"
          >
            Fechar
          </button>
        </header>

        <VoiceConfigPanel
          mode="drawer"
          client={client}
          companionName={companionName}
          onClose={onClose}
        />

        <footer className="voice-settings__footer">
          <span className="voice-settings__hint" data-testid="live-quick-saved-notice">
            Alterações aplicadas automaticamente neste dispositivo.
          </span>
          <button type="button" className="voice-button is-primary" onClick={onClose}>
            Pronto
          </button>
        </footer>
      </section>
    </div>
  )
}
