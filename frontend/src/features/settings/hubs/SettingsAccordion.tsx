import { useState, type ReactNode } from 'react'
import { useTheme } from '../../../app/ThemeContext'

export type SettingsAccordionProps = {
  id: string
  title: string
  description?: string
  defaultOpen?: boolean
  forceOpen?: boolean
  openSignal?: number
  testId?: string
  children: ReactNode
}

export function SettingsAccordion({
  id,
  title,
  description,
  defaultOpen = false,
  forceOpen = false,
  openSignal = 0,
  testId,
  children,
}: SettingsAccordionProps) {
  const { reduceMotion } = useTheme()
  const [userOpen, setUserOpen] = useState<boolean | null>(null)
  const [prevForceOpen, setPrevForceOpen] = useState(forceOpen)
  const [prevOpenSignal, setPrevOpenSignal] = useState(openSignal)

  if (forceOpen !== prevForceOpen) {
    setPrevForceOpen(forceOpen)
    if (forceOpen) {
      setUserOpen(true)
    }
  }

  if (openSignal !== prevOpenSignal) {
    const didIncrement = openSignal > prevOpenSignal
    setPrevOpenSignal(openSignal)
    if (didIncrement) {
      setUserOpen(true)
    }
  }

  const isOpen = userOpen !== null ? userOpen : defaultOpen || forceOpen || openSignal > 0
  const triggerId = `settings-accordion-trigger-${id}`
  const panelId = `settings-accordion-panel-${id}`

  return (
    <div
      className={`unified-settings-accordion orin-glass-card${isOpen ? ' is-open' : ''}${reduceMotion ? ' is-reduced-motion' : ''}`}
      data-testid={testId ?? `settings-accordion-${id}`}
    >
      <button
        id={triggerId}
        type="button"
        className="unified-settings-accordion__trigger"
        aria-expanded={isOpen}
        aria-controls={panelId}
        data-testid={`${testId ?? `settings-accordion-${id}`}-trigger`}
        onClick={() => setUserOpen(!isOpen)}
      >
        <span className="unified-settings-accordion__copy">
          <strong className="unified-settings-accordion__title">{title}</strong>
          {description && (
            <span className="unified-settings-accordion__description">{description}</span>
          )}
        </span>
        <span
          className={`unified-settings-accordion__chevron${isOpen ? ' is-open' : ''}`}
          aria-hidden="true"
        >
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
            <path
              d="M4 6L8 10L12 6"
              stroke="currentColor"
              strokeWidth="1.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
          </svg>
        </span>
      </button>

      {isOpen && (
        <div
          id={panelId}
          role="region"
          aria-labelledby={triggerId}
          className="unified-settings-accordion__panel"
          data-testid={`${testId ?? `settings-accordion-${id}`}-panel`}
        >
          {children}
        </div>
      )}
    </div>
  )
}
