import { useEffect, useRef, type RefObject } from 'react'
import type { LiveSttEngineId, LiveVoiceCapabilities } from '../../api/liveVoice'
import { browserRecognitionSupported } from './live/browserRecognition'
import {
  resolveStt,
  STT_LABELS,
  type DictationMode,
  type LiveVoicePrefs,
} from './live/liveVoicePrefs'

export type DictationQuickPopoverProps = {
  open: boolean
  onClose: () => void
  anchorRef?: RefObject<HTMLElement | null>
  prefs: LiveVoicePrefs
  onUpdatePrefs: (patch: Partial<LiveVoicePrefs>) => void
  activeProvider: LiveSttEngineId | 'browser' | null
  capabilities?: LiveVoiceCapabilities | null
  onOpenVoiceSettings?: () => void
}

function resolveDisplayedSttLabel(
  activeProvider: LiveSttEngineId | 'browser' | null,
  prefs: LiveVoicePrefs,
  capabilities?: LiveVoiceCapabilities | null,
): string {
  if (activeProvider) return STT_LABELS[activeProvider]
  if (prefs.stt !== 'auto') return STT_LABELS[prefs.stt]
  if (capabilities) {
    const resolved = resolveStt(prefs.stt, capabilities, browserRecognitionSupported())
    if (resolved) return STT_LABELS[resolved]
  }
  return browserRecognitionSupported() ? STT_LABELS.browser : 'Automático'
}

export function DictationQuickPopover({
  open,
  onClose,
  anchorRef,
  prefs,
  onUpdatePrefs,
  activeProvider,
  capabilities,
  onOpenVoiceSettings,
}: DictationQuickPopoverProps) {
  const panelRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    if (!open) return
    const firstControl = panelRef.current?.querySelector<HTMLElement>(
      'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    )
    firstControl?.focus()
  }, [open])

  useEffect(() => {
    if (!open) return
    function handlePointerDown(event: MouseEvent | PointerEvent) {
      const target = event.target as Node | null
      if (!target) return
      if (panelRef.current?.contains(target)) return
      if (anchorRef?.current?.contains(target)) return
      onClose()
    }
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        onClose()
      }
    }
    document.addEventListener('pointerdown', handlePointerDown, true)
    document.addEventListener('keydown', handleKeyDown, true)
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown, true)
      document.removeEventListener('keydown', handleKeyDown, true)
    }
  }, [open, onClose, anchorRef])

  if (!open) return null

  const engineLabel = resolveDisplayedSttLabel(activeProvider, prefs, capabilities)

  function setMode(mode: DictationMode) {
    if (prefs.dictationMode !== mode) {
      onUpdatePrefs({ dictationMode: mode })
    }
  }

  function handleOpenVoiceSettings() {
    onClose()
    if (onOpenVoiceSettings) {
      onOpenVoiceSettings()
    } else if (typeof window !== 'undefined') {
      window.dispatchEvent(new CustomEvent('orin:open-voice-settings'))
    }
  }

  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-label="Opções rápidas de ditado"
      data-testid="dictation-quick-popover"
      className="dictation-popover"
      onContextMenu={(event) => event.preventDefault()}
    >
      <div className="dictation-popover__head">
        <span className="dictation-popover__title">Ditado por voz</span>
        <span className="dictation-popover__shortcut" title="Atalho push-to-talk">
          Segure Alt+D para falar
        </span>
      </div>

      <div className="dictation-popover__body">
        <button
          type="button"
          role="switch"
          aria-checked={prefs.dictationAutoSend}
          data-testid="dictation-auto-send-toggle"
          className={`dictation-popover__switch${prefs.dictationAutoSend ? ' is-on' : ''}`}
          onClick={() => onUpdatePrefs({ dictationAutoSend: !prefs.dictationAutoSend })}
        >
          <span className="dictation-popover__switch-copy">
            <span className="dictation-popover__switch-label">Enviar automaticamente ao concluir</span>
            <span className="dictation-popover__switch-hint">Envia a mensagem assim que a fala terminar</span>
          </span>
          <span className="dictation-popover__track" aria-hidden="true">
            <span className="dictation-popover__thumb" />
          </span>
        </button>

        <button
          type="button"
          role="switch"
          aria-checked={prefs.dictationLivePreview}
          data-testid="dictation-live-preview-toggle"
          className={`dictation-popover__switch${prefs.dictationLivePreview ? ' is-on' : ''}`}
          onClick={() => onUpdatePrefs({ dictationLivePreview: !prefs.dictationLivePreview })}
        >
          <span className="dictation-popover__switch-copy">
            <span className="dictation-popover__switch-label">Preview ao vivo enquanto falo</span>
            <span className="dictation-popover__switch-hint">Exibe o texto parcial antes de finalizar</span>
          </span>
          <span className="dictation-popover__track" aria-hidden="true">
            <span className="dictation-popover__thumb" />
          </span>
        </button>

        <div className="dictation-popover__mode-row">
          <span className="dictation-popover__mode-label">Modo de transcrição</span>
          <div className="dictation-popover__segmented" role="group" aria-label="Modo de transcrição">
            <button
              type="button"
              data-testid="dictation-mode-clean"
              aria-pressed={prefs.dictationMode === 'clean'}
              className={`dictation-popover__seg-btn${prefs.dictationMode === 'clean' ? ' is-selected' : ''}`}
              onClick={() => setMode('clean')}
            >
              Limpo
            </button>
            <button
              type="button"
              data-testid="dictation-mode-verbatim"
              aria-pressed={prefs.dictationMode === 'verbatim'}
              className={`dictation-popover__seg-btn${prefs.dictationMode === 'verbatim' ? ' is-selected' : ''}`}
              onClick={() => setMode('verbatim')}
            >
              Literal
            </button>
          </div>
        </div>
      </div>

      <div className="dictation-popover__footer">
        <span className="dictation-popover__engine" data-testid="dictation-active-engine">
          <span className="dictation-popover__engine-dot" aria-hidden="true" />
          <span>{engineLabel}</span>
        </span>
        <button
          type="button"
          data-testid="dictation-open-voice-settings"
          className="dictation-popover__settings-link"
          onClick={handleOpenVoiceSettings}
        >
          Configurações de voz
        </button>
      </div>
    </div>
  )
}
