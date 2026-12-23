import { useMemo, useState } from 'react'
import { useI18n } from '../../../i18n'
import {
  ALLOWED_COLOR_TOKENS,
  checkContrast,
  deriveTokens,
  fixContrast,
  type ContrastIssue,
} from '../engine'
import type {
  ThemeAssets,
  ThemeDocument,
  ThemePart,
  ThemePartName,
  ThemePartState,
  ThemeVariantName,
} from '../engine/types'
import type { ThemeDraftStore } from './contract'

export interface ThemeContrastPanelProps {
  store: ThemeDraftStore
  theme: ThemeDocument
  assets: ThemeAssets
  variant: ThemeVariantName
}

const CONTRAST_TOKEN_TARGET: Readonly<Record<string, string>> = {
  'text.primary-on-page': '--orin-text-primary',
  'text.primary-on-surface-1': '--orin-text-primary',
  'text.primary-on-surface-2': '--orin-text-primary',
  'text.secondary-on-surface-1': '--orin-text-secondary',
  'text.secondary-on-surface-2': '--orin-text-secondary',
  'text.muted-on-surface-1': '--orin-text-muted',
  'accent.ink-on-accent': '--orin-accent-ink',
  'accent.on-surface-1': '--orin-accent',
  'accent.on-surface-2': '--orin-accent',
  'status.danger-on-surface-1': '--orin-danger',
  'status.danger-on-danger-bg': '--orin-danger',
  'status.warn-on-surface-1': '--orin-warn',
  'status.success-on-surface-1': '--orin-success',
  'status.info-on-surface-1': '--orin-info',
  'ui.border-focus-on-surface-1': '--orin-border-focus',
  'ui.border-subtle-on-surface-1': '--orin-border-subtle',
}

export function ThemeContrastPanel({
  store,
  theme,
  assets,
  variant,
}: ThemeContrastPanelProps) {
  const { t } = useI18n()
  const [expanded, setExpanded] = useState(false)
  const [keptIds, setKeptIds] = useState<ReadonlySet<string>>(() => new Set())

  const activeVariantName: ThemeVariantName = theme.variants[variant]
    ? variant
    : theme.variants.dark
      ? 'dark'
      : 'light'
  const activeVariant = theme.variants[activeVariantName]

  const evaluation = useMemo(() => {
    if (!activeVariant) return null
    try {
      const tokens = deriveTokens(activeVariantName, activeVariant)
      const report = checkContrast(tokens, theme.parts, assets)
      return { tokens, report }
    } catch {
      return null
    }
  }, [activeVariant, activeVariantName, assets, theme.parts])

  if (!evaluation || !activeVariant) return null

  const failingIssues = evaluation.report.issues.filter((item) => item.status === 'fail')
  const skippedIssues = evaluation.report.issues.filter((item) => item.status === 'skipped')
  const totalIssues = failingIssues.length + skippedIssues.length

  function handleFixAll() {
    if (!evaluation || !activeVariant) return
    const result = fixContrast(evaluation.tokens, theme.parts, assets, {
      variantName: activeVariantName,
      variant: activeVariant,
    })

    store.update((doc) => {
      const currentVar = doc.variants[activeVariantName]
      if (!currentVar) return doc
      const baseDerived = deriveTokens(activeVariantName, { palette: currentVar.palette })
      const nextTokenOverrides: Record<string, string> = { ...(currentVar.tokens ?? {}) }

      for (const fix of result.fixes) {
        if (fix.target.startsWith('--orin-') && ALLOWED_COLOR_TOKENS.has(fix.target)) {
          if (result.tokens[fix.target] && result.tokens[fix.target] !== baseDerived[fix.target]) {
            nextTokenOverrides[fix.target] = fix.after
          }
        }
      }

      const nextVariant =
        Object.keys(nextTokenOverrides).length > 0
          ? { ...currentVar, tokens: nextTokenOverrides }
          : { palette: currentVar.palette }

      return {
        ...doc,
        variants: {
          ...doc.variants,
          [activeVariantName]: nextVariant,
        },
        ...(result.parts ? { parts: result.parts } : {}),
      }
    })
    setKeptIds(new Set())
  }

  function handleFixOne(issue: ContrastIssue) {
    if (!issue.suggestion) return
    const suggestion = issue.suggestion
    const tokenTarget = CONTRAST_TOKEN_TARGET[issue.id]
    if (tokenTarget && ALLOWED_COLOR_TOKENS.has(tokenTarget)) {
      store.update((doc) => {
        const currentVar = doc.variants[activeVariantName]
        if (!currentVar) return doc
        return {
          ...doc,
          variants: {
            ...doc.variants,
            [activeVariantName]: {
              ...currentVar,
              tokens: {
                ...(currentVar.tokens ?? {}),
                [tokenTarget]: suggestion,
              },
            },
          },
        }
      })
      return
    }

    // Handle part issues: part.<name>.color, part.<name>.<state>.color, part.field.border
    if (issue.id === 'part.field.border') {
      store.update((doc) => {
        const fieldPart = doc.parts?.field
        if (!fieldPart?.border) return doc
        return {
          ...doc,
          parts: {
            ...(doc.parts ?? {}),
            field: {
              ...fieldPart,
              border: { ...fieldPart.border, color: suggestion },
            },
          },
        }
      })
      return
    }

    const partsMatch = /^part\.([^.]+)\.(?:(hover|active|focus)\.)?color$/.exec(issue.id)
    if (partsMatch) {
      const partName = partsMatch[1] as ThemePartName
      const stateName = partsMatch[2] as ThemePartState | undefined
      store.update((doc) => {
        const prevPart: ThemePart = { ...(doc.parts?.[partName] ?? {}) }
        if (stateName) {
          prevPart.states = {
            ...(prevPart.states ?? {}),
            [stateName]: {
              ...(prevPart.states?.[stateName] ?? {}),
              color: suggestion,
            },
          }
        } else {
          prevPart.color = suggestion
        }
        return {
          ...doc,
          parts: {
            ...(doc.parts ?? {}),
            [partName]: prevPart,
          },
        }
      })
      return
    }

    handleFixAll()
  }

  function handleKeepWithWarning(issueId: string) {
    setKeptIds((prev) => {
      const next = new Set(prev)
      next.add(issueId)
      return next
    })
  }

  return (
    <section
      className={`theme-editor__collapsible${failingIssues.length > 0 ? ' is-warn' : ''}`}
      data-testid="theme-editor-contrast-panel"
    >
      <div className="theme-editor__collapsible-head">
        <button
          type="button"
          className="unified-settings-accordion__trigger theme-editor__accordion-trigger"
          aria-expanded={expanded}
          data-testid="theme-editor-contrast-toggle"
          onClick={() => setExpanded((v) => !v)}
        >
          <span>{t('themeEditor.contrast.title')}</span>
          <span
            className={`status-label${failingIssues.length > 0 ? ' status-label--waiting' : ' status-label--success'}`}
            data-testid="theme-editor-contrast-badge"
          >
            {totalIssues === 0
              ? t('themeEditor.contrast.allPassed')
              : t('themeEditor.contrast.issuesCount', { count: String(totalIssues) })}
          </span>
        </button>

        {failingIssues.length > 0 && (
          <button
            type="button"
            className="button button--quiet theme-editor__compact-btn"
            data-testid="theme-editor-contrast-fix-all"
            onClick={handleFixAll}
          >
            {t('themeEditor.contrast.fixAll')}
          </button>
        )}
      </div>

      {expanded && totalIssues > 0 && (
        <ul className="theme-editor__contrast-list">
          {failingIssues.map((issue) => {
            const kept = keptIds.has(issue.id)
            return (
              <li
                key={issue.id}
                className="theme-editor__contrast-item"
                data-testid={`theme-editor-contrast-issue-${issue.id}`}
              >
                <div className="theme-editor__contrast-info">
                  <span className="theme-editor__contrast-label">{issue.pair.label}</span>
                  <span className="theme-editor__hint">
                    {t('themeEditor.contrast.ratioDetail', {
                      ratio: issue.ratio.toFixed(2),
                      min: String(issue.minimum),
                    })}
                  </span>
                  {kept && (
                    <span className="theme-editor__warn-tag" data-testid="theme-editor-contrast-kept">
                      {t('themeEditor.contrast.keptWarning')}
                    </span>
                  )}
                </div>
                <div className="theme-editor__contrast-actions">
                  {issue.suggestion && (
                    <button
                      type="button"
                      className="button button--quiet theme-editor__compact-btn"
                      data-testid={`theme-editor-contrast-fix-${issue.id}`}
                      onClick={() => handleFixOne(issue)}
                    >
                      {t('themeEditor.contrast.fixOne')}
                    </button>
                  )}
                  {!kept && (
                    <button
                      type="button"
                      className="onboarding-link-btn theme-editor__mini-link"
                      data-testid={`theme-editor-contrast-keep-${issue.id}`}
                      onClick={() => handleKeepWithWarning(issue.id)}
                    >
                      {t('themeEditor.contrast.keepWithWarning')}
                    </button>
                  )}
                </div>
              </li>
            )
          })}

          {skippedIssues.map((issue) => (
            <li key={issue.id} className="theme-editor__contrast-item">
              <div className="theme-editor__contrast-info">
                <span className="theme-editor__contrast-label">{issue.pair.label}</span>
                <span className="theme-editor__hint">{t('themeEditor.contrast.textureSkipped')}</span>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
