import { useId, useMemo, useState, type KeyboardEvent } from 'react'
import { useI18n } from '../../../i18n'
import type { ThemeColor } from '../engine/types'
import {
  COMMON_TOKEN_REFS,
  VALID_COLOR_TOKEN_SET,
  normalizeHexInput,
  normalizeOpaqueHexInput,
  resolveColorToPickerHex,
} from './editorHelpers'

export interface ThemeColorInputProps {
  label: string
  value: ThemeColor | undefined
  derivedTokens: Record<string, string>
  allowToken?: boolean
  opaqueOnly?: boolean
  allowClear?: boolean
  hideLabel?: boolean
  testId?: string
  onChange: (next: ThemeColor | undefined, isDrag?: boolean) => void
}

export function ThemeColorInput({
  label,
  value,
  derivedTokens,
  allowToken = false,
  opaqueOnly = false,
  allowClear = false,
  hideLabel = false,
  testId,
  onChange,
}: ThemeColorInputProps) {
  const { t } = useI18n()
  const inputId = useId()
  const isToken = typeof value === 'string' && value.startsWith('token:')
  const [draftText, setDraftText] = useState<string | null>(null)
  const [isEditingText, setIsEditingText] = useState(false)

  const pickerHex = resolveColorToPickerHex(value, derivedTokens)
  const textDisplay = draftText ?? (isToken ? value : (value ?? pickerHex))

  const tokenOptions = useMemo(() => {
    if (!isToken) return COMMON_TOKEN_REFS
    const currentName = value.slice('token:'.length)
    if (
      VALID_COLOR_TOKEN_SET.has(currentName) &&
      !COMMON_TOKEN_REFS.includes(currentName)
    ) {
      return [currentName, ...COMMON_TOKEN_REFS]
    }
    return COMMON_TOKEN_REFS
  }, [isToken, value])

  function handleColorPicker(nextHex: string) {
    setDraftText(null)
    onChange(nextHex.toLowerCase(), true)
  }

  function tryCommitText(raw: string): boolean {
    const trimmed = raw.trim()
    if (allowToken && trimmed.startsWith('token:')) {
      const tokenName = trimmed.slice('token:'.length).trim()
      if (VALID_COLOR_TOKEN_SET.has(tokenName)) {
        onChange(`token:${tokenName}`, false)
        return true
      }
      return false
    }
    const parsed = opaqueOnly ? normalizeOpaqueHexInput(trimmed) : normalizeHexInput(trimmed)
    if (parsed) {
      onChange(parsed, false)
      return true
    }
    return false
  }

  function handleTextChange(raw: string) {
    setDraftText(raw)
    tryCommitText(raw)
  }

  function handleTextBlur() {
    if (draftText !== null) {
      tryCommitText(draftText)
    }
    setIsEditingText(false)
    setDraftText(null)
  }

  function handleTextKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === 'Enter' && draftText !== null) {
      event.preventDefault()
      if (tryCommitText(draftText)) {
        setDraftText(null)
      }
    } else if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      setDraftText(null)
    }
  }

  function handleSwitchMode(mode: 'hex' | 'token') {
    setIsEditingText(false)
    setDraftText(null)
    if (mode === 'token') {
      onChange(`token:${COMMON_TOKEN_REFS[0]}`, false)
    } else {
      onChange(pickerHex, false)
    }
  }

  const showTokenSelect = isToken && !isEditingText

  return (
    <div className="theme-editor__color-field" data-testid={testId}>
      <div className={hideLabel && !allowToken && !allowClear ? 'theme-editor__sr-only' : 'theme-editor__color-head'}>
        <label className={hideLabel ? 'theme-editor__sr-only' : 'theme-editor__field-label'} htmlFor={inputId}>
          {label}
        </label>
        <div className="theme-editor__color-actions">
          {allowToken && (
            <button
              type="button"
              className="onboarding-link-btn theme-editor__mini-link"
              onClick={() => handleSwitchMode(isToken ? 'hex' : 'token')}
            >
              {isToken ? t('themeEditor.parts.colorModeHex') : t('themeEditor.parts.colorModeToken')}
            </button>
          )}
          {allowClear && value !== undefined && (
            <button
              type="button"
              className="onboarding-link-btn theme-editor__mini-link"
              onClick={() => {
                setIsEditingText(false)
                setDraftText(null)
                onChange(undefined, false)
              }}
            >
              {t('themeEditor.actions.clear')}
            </button>
          )}
        </div>
      </div>

      {showTokenSelect ? (
        <div className="theme-editor__color-row">
          <span
            className="theme-editor__color-preview"
            style={{ backgroundColor: pickerHex }}
            aria-hidden="true"
          />
          <select
            id={inputId}
            className="unified-hub__select theme-editor__select"
            value={value.slice('token:'.length)}
            aria-label={label}
            onChange={(e) => onChange(`token:${e.target.value}`, false)}
          >
            {tokenOptions.map((tokenName) => (
              <option key={tokenName} value={tokenName}>
                {tokenName}
              </option>
            ))}
          </select>
        </div>
      ) : (
        <div className="theme-editor__color-row">
          <input
            type="color"
            className="theme-editor__color-native"
            value={pickerHex}
            aria-label={label}
            onChange={(e) => handleColorPicker(e.target.value)}
          />
          <input
            id={inputId}
            type="text"
            className="theme-editor__text-input theme-editor__hex-input"
            value={textDisplay}
            spellCheck={false}
            onFocus={() => setIsEditingText(true)}
            onChange={(e) => handleTextChange(e.target.value)}
            onBlur={handleTextBlur}
            onKeyDown={handleTextKeyDown}
          />
        </div>
      )}
    </div>
  )
}
