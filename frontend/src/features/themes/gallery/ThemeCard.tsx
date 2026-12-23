import { useEffect, useId, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import type { ThemeRefs, ThemeSummary } from '../../../api/themes'
import { useI18n } from '../../../i18n'
import type { ThemeScope } from '../engine/types'
import {
  OVERRIDE_SCOPES,
  getScopeTranslationKey,
  getScopesUsingRef,
} from './helpers'
import { ThemeThumbnail } from './ThemeThumbnail'

export type ThemeCardProps = {
  theme: ThemeSummary
  isPreset: boolean
  refs: ThemeRefs
  safeMode: boolean
  busy: boolean
  atLimit: boolean
  onApplyGeneral: (theme: ThemeSummary) => void
  onSetScope: (scope: Exclude<ThemeScope, 'general'>, ref: string | null, themeName: string) => void
  onEdit: (theme: ThemeSummary, isPreset: boolean) => void
  onDuplicate: (theme: ThemeSummary, isPreset: boolean) => void
  onRequestRename: (theme: ThemeSummary, trigger: HTMLElement | null) => void
  onExport: (theme: ThemeSummary) => void
  onRequestDelete: (theme: ThemeSummary, trigger: HTMLElement | null) => void
  onReviewCss?: (theme: ThemeSummary, trigger: HTMLElement | null) => void
  onRetryLocked: () => void
}

export function ThemeCard({
  theme,
  isPreset,
  refs,
  safeMode,
  busy,
  atLimit,
  onApplyGeneral,
  onSetScope,
  onEdit,
  onDuplicate,
  onRequestRename,
  onExport,
  onRequestDelete,
  onReviewCss,
  onRetryLocked,
}: ThemeCardProps) {
  const { t } = useI18n()
  const [menuOpen, setMenuOpen] = useState(false)
  const menuId = useId()
  const moreBtnRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)

  const errorCode = theme.error?.code ?? null
  const isLocked = errorCode === 'theme_locked'
  const isCorrupted = errorCode === 'theme_corrupted'
  const hasError = isLocked || isCorrupted

  const activeScopes = getScopesUsingRef(refs, theme.ref)
  const isGeneralActive = refs.general === theme.ref
  const isInUse = activeScopes.length > 0
  const authorText = theme.author.trim()
  const descText = theme.description.trim()
  const activeModesText = activeScopes.map((scope) => t(getScopeTranslationKey(scope))).join(', ')

  useEffect(() => {
    if (!menuOpen) return

    const items = menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')
    items?.[0]?.focus()

    const handlePointerDown = (event: MouseEvent) => {
      const target = event.target as Node | null
      if (
        target &&
        !menuRef.current?.contains(target) &&
        !moreBtnRef.current?.contains(target)
      ) {
        setMenuOpen(false)
      }
    }

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        setMenuOpen(false)
        moreBtnRef.current?.focus()
      }
    }

    document.addEventListener('mousedown', handlePointerDown)
    document.addEventListener('keydown', handleKeyDown)
    return () => {
      document.removeEventListener('mousedown', handlePointerDown)
      document.removeEventListener('keydown', handleKeyDown)
    }
  }, [menuOpen])

  function handleMenuKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape') {
      // Stops here: the preferences modal around the gallery also closes on Escape
      event.preventDefault()
      event.stopPropagation()
      setMenuOpen(false)
      moreBtnRef.current?.focus()
      return
    }
    const items = Array.from(
      menuRef.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') ?? [],
    )
    if (items.length === 0) return
    const currentIndex = items.indexOf(document.activeElement as HTMLButtonElement)

    if (event.key === 'ArrowDown') {
      event.preventDefault()
      items[(currentIndex + 1 + items.length) % items.length]?.focus()
    } else if (event.key === 'ArrowUp') {
      event.preventDefault()
      items[(currentIndex - 1 + items.length) % items.length]?.focus()
    } else if (event.key === 'Home') {
      event.preventDefault()
      items[0]?.focus()
    } else if (event.key === 'End') {
      event.preventDefault()
      items[items.length - 1]?.focus()
    }
  }

  return (
    <article
      className={`orin-glass-card theme-gallery__card${isInUse ? ' is-active' : ''}${hasError ? ' is-error' : ''}`}
      data-testid={`theme-card-${theme.id}`}
    >
      <ThemeThumbnail preview={theme.preview} damaged={hasError} />

      <div className="theme-gallery__card-body">
        <div className="theme-gallery__card-header">
          <h4 className="theme-gallery__card-name" title={theme.name}>
            {theme.name}
          </h4>
          {authorText.length > 0 && (
            <p className="theme-gallery__card-author" data-testid="theme-card-author" title={authorText}>
              {t('themeGallery.card.byAuthor', { author: authorText })}
            </p>
          )}
          {descText.length > 0 && !hasError && (
            <p className="theme-gallery__card-desc" title={descText}>
              {descText}
            </p>
          )}
        </div>

        {(isInUse || (!hasError && (theme.css === 'pending' || theme.has_draft))) && (
          <div className="theme-gallery__badges">
            {isInUse && (
              <span
                className="unified-hub__badge theme-gallery__badge is-in-use"
                data-testid="theme-badge-in-use"
              >
                {t('themeGallery.badges.inUseModes', { modes: activeModesText })}
              </span>
            )}
            {!hasError && theme.css === 'pending' && (
              onReviewCss ? (
                <button
                  type="button"
                  className="button button--quiet theme-gallery__badge is-warn"
                  data-testid="theme-badge-css-pending"
                  disabled={busy}
                  onClick={(event) => onReviewCss(theme, event.currentTarget)}
                >
                  {t('themeGallery.badges.cssPending')}
                </button>
              ) : (
                <span
                  className="unified-hub__badge theme-gallery__badge is-warn"
                  data-testid="theme-badge-css-pending"
                >
                  {t('themeGallery.badges.cssPending')}
                </span>
              )
            )}
            {!hasError && theme.has_draft && (
              <span
                className="unified-hub__badge theme-gallery__badge"
                data-testid="theme-badge-draft"
              >
                {t('themeGallery.badges.draft')}
              </span>
            )}
          </div>
        )}

        {isLocked && (
          <div className="theme-gallery__card-alert is-warn" role="status">
            <p>{t('themeGallery.card.lockedMessage')}</p>
            <button
              type="button"
              className="button button--secondary"
              data-testid="theme-card-locked-retry"
              disabled={busy}
              onClick={onRetryLocked}
            >
              {t('themeGallery.actions.retry')}
            </button>
          </div>
        )}

        {isCorrupted && (
          <div className="theme-gallery__card-alert is-danger" role="status">
            <p>{t('themeGallery.card.corruptedMessage')}</p>
            <button
              type="button"
              className="button button--danger"
              data-testid="theme-card-corrupted-delete"
              disabled={busy}
              onClick={(event) => onRequestDelete(theme, event.currentTarget)}
            >
              {t('themeGallery.actions.delete')}
            </button>
          </div>
        )}
      </div>

      {!hasError && (
        <div className="theme-gallery__card-actions">
          <button
            type="button"
            className={isGeneralActive ? 'button button--secondary is-active' : 'button button--secondary'}
            data-testid="theme-card-apply"
            aria-pressed={isGeneralActive}
            disabled={safeMode || busy || isGeneralActive}
            onClick={() => onApplyGeneral(theme)}
          >
            {isGeneralActive ? t('themeGallery.actions.applied') : t('themeGallery.actions.apply')}
          </button>

          <button
            type="button"
            className="button button--quiet"
            data-testid="theme-card-edit"
            disabled={busy || (isPreset && atLimit)}
            onClick={() => onEdit(theme, isPreset)}
          >
            {t('themeGallery.actions.edit')}
          </button>

          <div className="theme-gallery__menu-wrap">
            <button
              ref={moreBtnRef}
              type="button"
              className="icon-button"
              data-testid="theme-card-more"
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              aria-controls={menuOpen ? menuId : undefined}
              aria-label={t('themeGallery.actions.more', { name: theme.name })}
              disabled={busy}
              onClick={() => setMenuOpen((prev) => !prev)}
            >
              <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true">
                <circle cx="3.5" cy="8" r="1.35" />
                <circle cx="8" cy="8" r="1.35" />
                <circle cx="12.5" cy="8" r="1.35" />
              </svg>
            </button>

            {menuOpen && (
              <div
                ref={menuRef}
                id={menuId}
                className="orin-glass-popover theme-gallery__menu"
                role="menu"
                tabIndex={-1}
                aria-label={t('themeGallery.actions.more', { name: theme.name })}
                onKeyDown={handleMenuKeyDown}
              >
                {OVERRIDE_SCOPES.map((scope) => {
                  const scopeLabel = t(getScopeTranslationKey(scope))
                  const assignedHere = refs[scope] === theme.ref
                  return (
                    <button
                      key={scope}
                      type="button"
                      role="menuitem"
                      className="chat-header-overflow__item"
                      data-testid={`theme-menu-scope-${scope}`}
                      disabled={busy || (!assignedHere && safeMode)}
                      onClick={() => {
                        setMenuOpen(false)
                        onSetScope(scope, assignedHere ? null : theme.ref, theme.name)
                        moreBtnRef.current?.focus()
                      }}
                    >
                      {assignedHere
                        ? t('themeGallery.actions.inheritScope', { scope: scopeLabel })
                        : t('themeGallery.actions.useInScope', { scope: scopeLabel })}
                    </button>
                  )
                })}

                <hr className="theme-gallery__menu-sep" />

                <button
                  type="button"
                  role="menuitem"
                  className="chat-header-overflow__item"
                  data-testid="theme-menu-duplicate"
                  disabled={busy || atLimit}
                  onClick={() => {
                    setMenuOpen(false)
                    onDuplicate(theme, isPreset)
                    moreBtnRef.current?.focus()
                  }}
                >
                  {t('themeGallery.actions.duplicate')}
                </button>

                {!isPreset && (
                  <>
                    <button
                      type="button"
                      role="menuitem"
                      className="chat-header-overflow__item"
                      data-testid="theme-menu-rename"
                      disabled={busy}
                      onClick={() => {
                        setMenuOpen(false)
                        onRequestRename(theme, moreBtnRef.current)
                      }}
                    >
                      {t('themeGallery.actions.rename')}
                    </button>

                    <button
                      type="button"
                      role="menuitem"
                      className="chat-header-overflow__item"
                      data-testid="theme-menu-export"
                      disabled={busy}
                      onClick={() => {
                        setMenuOpen(false)
                        onExport(theme)
                        moreBtnRef.current?.focus()
                      }}
                    >
                      {t('themeGallery.actions.export')}
                    </button>

                    <hr className="theme-gallery__menu-sep" />

                    <button
                      type="button"
                      role="menuitem"
                      className="chat-header-overflow__item is-danger"
                      data-testid="theme-menu-delete"
                      disabled={busy}
                      onClick={() => {
                        setMenuOpen(false)
                        onRequestDelete(theme, moreBtnRef.current)
                      }}
                    >
                      {t('themeGallery.actions.delete')}
                    </button>
                  </>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </article>
  )
}
