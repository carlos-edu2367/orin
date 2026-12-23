import { useEffect, useRef, type KeyboardEvent } from 'react'

export interface ThemeNumericInputProps {
  value: number | undefined
  min: number
  max: number
  step?: number
  integer?: boolean
  allowEmpty?: boolean
  fallback?: number
  className?: string
  placeholder?: string
  ariaLabel?: string
  testId?: string
  onCommit: (next: number | undefined) => void
}

function formatNumericValue(value: number | undefined): string {
  return value === undefined || !Number.isFinite(value) ? '' : String(value)
}

/**
 * Numeric input that never mangles intermediate keystrokes (e.g. typing `-12` or clearing a field)
 * and commits clamped values on blur or Enter.
 */
export function ThemeNumericInput({
  value,
  min,
  max,
  step,
  integer = false,
  allowEmpty = false,
  fallback,
  className = 'theme-editor__num-input',
  placeholder,
  ariaLabel,
  testId,
  onCommit,
}: ThemeNumericInputProps) {
  const inputRef = useRef<HTMLInputElement>(null)
  const focusedRef = useRef(false)

  useEffect(() => {
    const el = inputRef.current
    if (!el || focusedRef.current) return
    const nextText = formatNumericValue(value)
    if (el.value !== nextText) {
      el.value = nextText
    }
  }, [value])

  function commitCurrentValue() {
    const el = inputRef.current
    if (!el) return
    const raw = el.value.trim()

    if (raw === '') {
      if (allowEmpty) {
        if (value !== undefined) {
          onCommit(undefined)
        }
        el.value = ''
        return
      }
      const restored = value ?? fallback ?? min
      el.value = formatNumericValue(restored)
      return
    }

    const parsed = Number(raw)
    if (!Number.isFinite(parsed)) {
      el.value = formatNumericValue(value ?? fallback)
      return
    }

    let clamped = Math.max(min, Math.min(max, parsed))
    if (integer) {
      clamped = Math.round(clamped)
    }
    el.value = String(clamped)
    if (clamped !== value) {
      onCommit(clamped)
    }
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Enter') {
      event.preventDefault()
      commitCurrentValue()
      return
    }
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      const el = inputRef.current
      if (el) {
        el.value = formatNumericValue(value)
      }
    }
  }

  return (
    <input
      ref={inputRef}
      type="number"
      min={min}
      max={max}
      step={step}
      className={className}
      defaultValue={formatNumericValue(value)}
      placeholder={placeholder}
      aria-label={ariaLabel}
      data-testid={testId}
      onFocus={() => {
        focusedRef.current = true
      }}
      onBlur={() => {
        focusedRef.current = false
        commitCurrentValue()
      }}
      onKeyDown={handleKeyDown}
    />
  )
}
