import { useMemo, useState } from 'react'
import { useI18n, type TranslationKey } from '../../../i18n'
import { deriveTokens } from '../engine/deriveTokens'
import type {
  ThemeColor,
  ThemeDocument,
  ThemePalette,
  ThemeVariantName,
} from '../engine/types'
import type { ThemeDraftStore } from './contract'
import {
  DEFAULT_ANSI_DARK,
  DEFAULT_ANSI_LIGHT,
  TOKEN_GROUPS,
  createDefaultVariantPalette,
  resolveColorToPickerHex,
  type TokenGroupId,
} from './editorHelpers'
import { ThemeColorInput } from './ThemeColorInput'

export interface ThemeColorsTabProps {
  store: ThemeDraftStore
  theme: ThemeDocument
  variant: ThemeVariantName
  onChangeVariant: (next: ThemeVariantName) => void
}

const SEED_KEYS: ReadonlyArray<{
  key: keyof ThemePalette
  labelKey: TranslationKey
}> = [
  { key: 'background', labelKey: 'themeEditor.colors.seedBackground' },
  { key: 'surface', labelKey: 'themeEditor.colors.seedSurface' },
  { key: 'text', labelKey: 'themeEditor.colors.seedText' },
  { key: 'accent', labelKey: 'themeEditor.colors.seedAccent' },
]

const GROUP_LABEL_KEYS: Record<TokenGroupId, TranslationKey> = {
  surfaces: 'themeEditor.colors.groups.surfaces',
  text: 'themeEditor.colors.groups.text',
  accent: 'themeEditor.colors.groups.accent',
  borders: 'themeEditor.colors.groups.borders',
  status: 'themeEditor.colors.groups.status',
  diff: 'themeEditor.colors.groups.diff',
  projects: 'themeEditor.colors.groups.projects',
  overlays: 'themeEditor.colors.groups.overlays',
}

export function ThemeColorsTab({
  store,
  theme,
  variant,
  onChangeVariant,
}: ThemeColorsTabProps) {
  const { t } = useI18n()
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({})
  const [terminalOpen, setTerminalOpen] = useState(false)

  const hasDark = Boolean(theme.variants.dark)
  const hasLight = Boolean(theme.variants.light)
  const variantCount = (hasDark ? 1 : 0) + (hasLight ? 1 : 0)
  const activeVariantData = theme.variants[variant] ?? theme.variants.dark ?? theme.variants.light
  const activeVariantName: ThemeVariantName = theme.variants[variant]
    ? variant
    : theme.variants.dark
      ? 'dark'
      : 'light'

  const baseDerivedTokens = useMemo(() => {
    if (!activeVariantData) return {}
    try {
      return deriveTokens(activeVariantName, { palette: activeVariantData.palette })
    } catch {
      return {}
    }
  }, [activeVariantData, activeVariantName])

  const effectiveTokens = useMemo(() => {
    if (!activeVariantData) return {}
    try {
      return deriveTokens(activeVariantName, activeVariantData)
    } catch {
      return baseDerivedTokens
    }
  }, [activeVariantData, activeVariantName, baseDerivedTokens])

  if (!activeVariantData) return null

  const overrides = activeVariantData.tokens ?? {}

  function handleSeedChange(key: keyof ThemePalette, nextHex: string | undefined, isDrag?: boolean) {
    if (!nextHex) return
    store.update(
      (doc) => {
        const current = doc.variants[activeVariantName]
        if (!current) return doc
        return {
          ...doc,
          variants: {
            ...doc.variants,
            [activeVariantName]: {
              ...current,
              palette: {
                ...current.palette,
                [key]: nextHex,
              },
            },
          },
        }
      },
      isDrag ? { group: `seed-${activeVariantName}-${key}` } : undefined,
    )
  }

  function handleAddVariant(target: ThemeVariantName) {
    const sourcePalette = theme.variants[activeVariantName]?.palette
    store.update((doc) => ({
      ...doc,
      variants: {
        ...doc.variants,
        [target]: {
          palette: createDefaultVariantPalette(target, sourcePalette),
        },
      },
    }))
    onChangeVariant(target)
  }

  function handleRemoveVariant(target: ThemeVariantName) {
    if (variantCount <= 1) return
    const fallback: ThemeVariantName = target === 'dark' ? 'light' : 'dark'
    store.update((doc) => {
      const nextVariants = { ...doc.variants }
      delete nextVariants[target]
      return { ...doc, variants: nextVariants }
    })
    onChangeVariant(fallback)
  }

  function handleTokenOverride(tokenName: string, nextHex: string | undefined, isDrag?: boolean) {
    store.update(
      (doc) => {
        const current = doc.variants[activeVariantName]
        if (!current) return doc
        const nextTokens = { ...(current.tokens ?? {}) }
        if (!nextHex) {
          delete nextTokens[tokenName]
        } else {
          nextTokens[tokenName] = nextHex
        }
        const nextVariant =
          Object.keys(nextTokens).length > 0
            ? { ...current, tokens: nextTokens }
            : { palette: current.palette }
        return {
          ...doc,
          variants: {
            ...doc.variants,
            [activeVariantName]: nextVariant,
          },
        }
      },
      isDrag ? { group: `token-${activeVariantName}-${tokenName}` } : undefined,
    )
  }

  function handleTerminalColor(
    field: 'background' | 'foreground' | 'cursor',
    next: ThemeColor | undefined,
    isDrag?: boolean,
  ) {
    store.update(
      (doc) => {
        const nextTerm = { ...(doc.terminal ?? {}) }
        if (next === undefined) {
          delete nextTerm[field]
        } else {
          nextTerm[field] = next
        }
        const hasAny =
          nextTerm.background !== undefined ||
          nextTerm.foreground !== undefined ||
          nextTerm.cursor !== undefined ||
          (nextTerm.ansi && nextTerm.ansi.length === 16)
        const nextDoc = { ...doc }
        if (hasAny) {
          nextDoc.terminal = nextTerm
        } else {
          delete nextDoc.terminal
        }
        return nextDoc
      },
      isDrag ? { group: `terminal-${field}` } : undefined,
    )
  }

  function handleEnableAnsi() {
    const defaults = activeVariantName === 'light' ? DEFAULT_ANSI_LIGHT : DEFAULT_ANSI_DARK
    store.update((doc) => ({
      ...doc,
      terminal: {
        ...(doc.terminal ?? {}),
        ansi: [...defaults],
      },
    }))
  }

  function handleAnsiChange(index: number, nextHex: string | undefined, isDrag?: boolean) {
    if (!nextHex) return
    store.update(
      (doc) => {
        const base =
          doc.terminal?.ansi && doc.terminal.ansi.length === 16
            ? [...doc.terminal.ansi]
            : [...(activeVariantName === 'light' ? DEFAULT_ANSI_LIGHT : DEFAULT_ANSI_DARK)]
        base[index] = nextHex
        return {
          ...doc,
          terminal: {
            ...(doc.terminal ?? {}),
            ansi: base,
          },
        }
      },
      isDrag ? { group: `terminal-ansi-${index}` } : undefined,
    )
  }

  function handleResetTerminal() {
    store.update((doc) => {
      const next = { ...doc }
      delete next.terminal
      return next
    })
  }

  return (
    <div className="theme-editor__section-stack" data-testid="theme-editor-colors-tab">
      <div className="theme-editor__card">
        <div className="theme-editor__row-between">
          <span className="theme-editor__group-title">{t('themeEditor.variants.label')}</span>
          {variantCount > 1 && (
            <button
              type="button"
              className="onboarding-link-btn theme-editor__mini-link"
              data-testid="theme-editor-remove-variant"
              onClick={() => handleRemoveVariant(activeVariantName)}
            >
              {t('themeEditor.variants.remove')}
            </button>
          )}
        </div>

        <div className="theme-editor__segmented--equal" role="group" aria-label={t('themeEditor.variants.label')}>
          {hasDark ? (
            <button
              type="button"
              className={`unified-hub__segmented-btn${activeVariantName === 'dark' ? ' is-active' : ''}`}
              aria-pressed={activeVariantName === 'dark'}
              data-testid="theme-editor-variant-dark"
              onClick={() => onChangeVariant('dark')}
            >
              {t('themeEditor.variants.dark')}
            </button>
          ) : (
            <button
              type="button"
              className="button button--quiet theme-editor__compact-btn"
              data-testid="theme-editor-add-dark"
              onClick={() => handleAddVariant('dark')}
            >
              {t('themeEditor.variants.addDark')}
            </button>
          )}

          {hasLight ? (
            <button
              type="button"
              className={`unified-hub__segmented-btn${activeVariantName === 'light' ? ' is-active' : ''}`}
              aria-pressed={activeVariantName === 'light'}
              data-testid="theme-editor-variant-light"
              onClick={() => onChangeVariant('light')}
            >
              {t('themeEditor.variants.light')}
            </button>
          ) : (
            <button
              type="button"
              className="button button--quiet theme-editor__compact-btn"
              data-testid="theme-editor-add-light"
              onClick={() => handleAddVariant('light')}
            >
              {t('themeEditor.variants.addLight')}
            </button>
          )}
        </div>
      </div>

      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeEditor.colors.seedsTitle')}</h4>
        <p className="theme-editor__hint">{t('themeEditor.colors.seedsHint')}</p>
        <div className="theme-editor__grid-2">
          {SEED_KEYS.map(({ key, labelKey }) => (
            <ThemeColorInput
              key={key}
              label={t(labelKey)}
              value={activeVariantData.palette[key]}
              derivedTokens={effectiveTokens}
              opaqueOnly
              testId={`theme-editor-seed-${key}`}
              onChange={(next, isDrag) => handleSeedChange(key, next, isDrag)}
            />
          ))}
        </div>
      </div>

      <div className="theme-editor__card">
        <h4 className="theme-editor__group-title">{t('themeEditor.colors.fineTokensTitle')}</h4>
        <p className="theme-editor__hint">{t('themeEditor.colors.fineTokensHint')}</p>
        <div className="theme-editor__accordion-list">
          {TOKEN_GROUPS.map((group) => {
            const isOpen = Boolean(openGroups[group.id])
            const overrideCount = group.tokens.filter((tok) => overrides[tok] !== undefined).length
            return (
              <div key={group.id} className="theme-editor__accordion-item">
                <button
                  type="button"
                  className="unified-settings-accordion__trigger theme-editor__accordion-trigger"
                  aria-expanded={isOpen}
                  data-testid={`theme-editor-token-group-${group.id}`}
                  onClick={() =>
                    setOpenGroups((prev) => ({ ...prev, [group.id]: !prev[group.id] }))
                  }
                >
                  <span>{t(GROUP_LABEL_KEYS[group.id])}</span>
                  <span className="theme-editor__accordion-meta">
                    {overrideCount > 0 ? `${overrideCount} · ` : ''}
                    {group.tokens.length}
                  </span>
                </button>
                {isOpen && (
                  <div className="theme-editor__accordion-body">
                    {group.tokens.map((tokenName) => {
                      const hasOverride = overrides[tokenName] !== undefined
                      const displayVal =
                        overrides[tokenName] ??
                        resolveColorToPickerHex(baseDerivedTokens[tokenName], baseDerivedTokens)
                      const tokenLabel = t(
                        `themeEditor.colors.tokenLabels.${tokenName}` as TranslationKey,
                      )
                      return (
                        <div key={tokenName} className="theme-editor__token-row">
                          <div className="theme-editor__token-head">
                            <span
                              className="theme-editor__token-name"
                              title={tokenName}
                            >
                              {tokenLabel}
                            </span>
                            {hasOverride && (
                              <button
                                type="button"
                                className="onboarding-link-btn theme-editor__mini-link"
                                data-testid={`theme-editor-reset-token-${tokenName}`}
                                onClick={() => handleTokenOverride(tokenName, undefined)}
                              >
                                {t('themeEditor.actions.resetToDerived')}
                              </button>
                            )}
                          </div>
                          <ThemeColorInput
                            label={tokenLabel}
                            value={displayVal}
                            derivedTokens={effectiveTokens}
                            hideLabel
                            onChange={(next, isDrag) =>
                              handleTokenOverride(tokenName, next, isDrag)
                            }
                          />
                        </div>
                      )
                    })}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>

      <div className="theme-editor__card">
        <button
          type="button"
          className="unified-settings-accordion__trigger theme-editor__accordion-trigger"
          aria-expanded={terminalOpen}
          data-testid="theme-editor-terminal-toggle"
          onClick={() => setTerminalOpen((v) => !v)}
        >
          <span>{t('themeEditor.colors.terminalTitle')}</span>
          <span className="theme-editor__accordion-meta">
            {theme.terminal ? t('themeEditor.colors.customBadge') : ''}
          </span>
        </button>

        {terminalOpen && (
          <div className="theme-editor__accordion-body">
            <p className="theme-editor__hint">{t('themeEditor.colors.terminalHint')}</p>
            <div className="theme-editor__grid-2">
              <ThemeColorInput
                label={t('themeEditor.colors.terminalBg')}
                value={theme.terminal?.background}
                derivedTokens={effectiveTokens}
                allowToken
                allowClear
                onChange={(next, isDrag) => handleTerminalColor('background', next, isDrag)}
              />
              <ThemeColorInput
                label={t('themeEditor.colors.terminalFg')}
                value={theme.terminal?.foreground}
                derivedTokens={effectiveTokens}
                allowToken
                allowClear
                onChange={(next, isDrag) => handleTerminalColor('foreground', next, isDrag)}
              />
              <ThemeColorInput
                label={t('themeEditor.colors.terminalCursor')}
                value={theme.terminal?.cursor}
                derivedTokens={effectiveTokens}
                allowToken
                allowClear
                onChange={(next, isDrag) => handleTerminalColor('cursor', next, isDrag)}
              />
            </div>

            {theme.terminal?.ansi && theme.terminal.ansi.length === 16 ? (
              <div className="theme-editor__ansi-block">
                <span className="theme-editor__field-label">{t('themeEditor.colors.terminalAnsi')}</span>
                <div className="theme-editor__ansi-grid">
                  {theme.terminal.ansi.map((ansiHex, idx) => (
                    <input
                      key={idx}
                      type="color"
                      className="theme-editor__color-native theme-editor__ansi-swatch"
                      value={resolveColorToPickerHex(ansiHex, effectiveTokens)}
                      aria-label={`${t('themeEditor.colors.terminalAnsi')} ${idx}`}
                      onChange={(e) => handleAnsiChange(idx, e.target.value, true)}
                    />
                  ))}
                </div>
              </div>
            ) : (
              <button
                type="button"
                className="button button--quiet theme-editor__compact-btn"
                onClick={handleEnableAnsi}
              >
                {t('themeEditor.colors.terminalEnableAnsi')}
              </button>
            )}

            {theme.terminal && (
              <button
                type="button"
                className="onboarding-link-btn theme-editor__mini-link"
                onClick={handleResetTerminal}
              >
                {t('themeEditor.colors.terminalReset')}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
