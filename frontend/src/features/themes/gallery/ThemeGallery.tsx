import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
  type ChangeEvent,
  type DragEvent,
  type ReactNode,
} from 'react'
import type { ApiClient } from '../../../api/client'
import {
  createTheme,
  deleteTheme,
  duplicateTheme,
  duplicateThemePreset,
  exportTheme,
  getActiveThemes,
  getTheme,
  listThemes,
  updateActiveThemes,
  updateTheme,
  type ThemeRefs,
  type ThemeSummary,
} from '../../../api/themes'
import { useTheme } from '../../../app/ThemeContext'
import { useI18n } from '../../../i18n'
import { openThemeEditor, subscribeThemeListChanged } from '../editor/contract'
import { ThemeCssApprovalDialog } from '../css'
import type { ThemeScope, ThemeVariantName } from '../engine/types'
import { themeRuntimeStore } from '../runtime/store'
import { ThemeCard } from './ThemeCard'
import { DeleteThemeDialog, RenameThemeDialog } from './ThemeDialogs'
import {
  DEFAULT_THEME_LIMIT,
  ThemeImportFailure,
  buildMinimalThemeDocument,
  buildSafeExportFilename,
  getBuiltinScopes,
  getImportErrorTranslationKey,
  getScopeTranslationKey,
  getScopesUsingRef,
  importThemeWithProblems,
  isConflictError,
  isLockedError,
  type ThemeProblemItem,
} from './helpers'
import { ThemeModePanel } from './ThemeModePanel'
import './gallery.css'

const EMPTY_REFS: ThemeRefs = {
  general: null,
  chat: null,
  code: null,
  pulse: null,
}

type ImportErrorState = {
  code: string
  problems: readonly ThemeProblemItem[]
}

type DialogTarget = {
  theme: ThemeSummary
  trigger: HTMLElement | null
}

export type ThemeGalleryProps = {
  client: ApiClient
  fetchImpl?: typeof fetch
  /** Optional slot for the built-in modes & accents group rendered as group 1. */
  builtinSection?: ReactNode
}

export function ThemeGallery({ client, fetchImpl, builtinSection }: ThemeGalleryProps) {
  const { t } = useI18n()
  const { resolvedTheme, accent } = useTheme()

  const runtimeSnapshot = useSyncExternalStore(
    themeRuntimeStore.subscribe,
    themeRuntimeStore.getSnapshot,
    themeRuntimeStore.getSnapshot,
  )

  const [themes, setThemes] = useState<ThemeSummary[]>([])
  const [presets, setPresets] = useState<ThemeSummary[]>([])
  const [themeLimit, setThemeLimit] = useState<number>(DEFAULT_THEME_LIMIT)
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(false)
  const [busyAction, setBusyAction] = useState(false)
  const [creating, setCreating] = useState(false)
  const [importing, setImporting] = useState(false)
  const importingRef = useRef(false)
  const [dragActive, setDragActive] = useState(false)
  const [importError, setImportError] = useState<ImportErrorState | null>(null)
  const [pendingCssTheme, setPendingCssTheme] = useState<{ id: string; name: string } | null>(null)
  const [cssApprovalTarget, setCssApprovalTarget] = useState<{
    id: string
    name: string
    trigger: HTMLElement | null
  } | null>(null)
  const [conflictNotice, setConflictNotice] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [liveAnnouncement, setLiveAnnouncement] = useState('')
  const [deleteTarget, setDeleteTarget] = useState<DialogTarget | null>(null)
  const [renameTarget, setRenameTarget] = useState<DialogTarget | null>(null)

  const fileInputRef = useRef<HTMLInputElement>(null)
  const createBtnRef = useRef<HTMLButtonElement>(null)
  const dragDepthRef = useRef(0)
  const mountedRef = useRef(true)
  const seenRevisionRef = useRef<number>(runtimeSnapshot.revision)
  const initialLoadedRef = useRef(false)

  const active = runtimeSnapshot.active
  const refs: ThemeRefs = active?.refs ?? EMPTY_REFS
  const useThemeLayout = active?.use_theme_layout ?? true
  const safeMode = runtimeSnapshot.safeMode
  const atLimit = themes.length >= themeLimit
  const builtinScopes = getBuiltinScopes(refs)

  const announce = useCallback((message: string) => {
    setLiveAnnouncement(message)
  }, [])

  const applyListSuccess = useCallback((result: Awaited<ReturnType<typeof listThemes>>) => {
    if (!mountedRef.current) return
    setThemes(result.themes)
    setPresets(result.presets)
    setThemeLimit(result.limits.themes > 0 ? result.limits.themes : DEFAULT_THEME_LIMIT)
    setLoadError(false)
    setLoading(false)
    initialLoadedRef.current = true
  }, [])

  const applyListFailure = useCallback((error: unknown) => {
    if (!mountedRef.current) return
    if (error instanceof DOMException && error.name === 'AbortError') return
    setLoadError(true)
    setLoading(false)
    initialLoadedRef.current = true
  }, [])

  const loadList = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const result = await listThemes(client, signal)
        applyListSuccess(result)
      } catch (error) {
        applyListFailure(error)
      }
    },
    [applyListFailure, applyListSuccess, client],
  )

  const handleRetryLoad = useCallback(() => {
    setLoading(true)
    void loadList()
  }, [loadList])

  useEffect(() => {
    mountedRef.current = true
    const controller = new AbortController()
    void listThemes(client, controller.signal).then(applyListSuccess, applyListFailure)

    if (!themeRuntimeStore.getSnapshot().active) {
      void getActiveThemes(client, controller.signal)
        .then((res) => {
          if (mountedRef.current) {
            themeRuntimeStore.syncFromServer(res)
          }
        })
        .catch(() => {
          // Active state may be unavailable before auth or in isolated settings tests.
        })
    }

    return () => {
      mountedRef.current = false
      controller.abort()
    }
  }, [applyListFailure, applyListSuccess, client])

  // Refresh the gallery when the editor publishes, saves a first draft, or discards changes.
  useEffect(() => {
    return subscribeThemeListChanged(() => {
      void loadList()
    })
  }, [loadList])

  // Refresh the gallery when another window publishes a new theme revision.
  useEffect(() => {
    const rev = runtimeSnapshot.revision
    if (!initialLoadedRef.current) {
      seenRevisionRef.current = rev
      return
    }
    if (rev !== seenRevisionRef.current) {
      seenRevisionRef.current = rev
      const controller = new AbortController()
      void listThemes(client, controller.signal).then(applyListSuccess, applyListFailure)
      return () => {
        controller.abort()
      }
    }
    return undefined
  }, [applyListFailure, applyListSuccess, client, runtimeSnapshot.revision])

  const handleMutationError = useCallback(
    (error: unknown, fallbackMessage: string) => {
      if (isConflictError(error)) {
        setConflictNotice(true)
        setActionError(null)
        const msg = t('themeGallery.errors.conflict')
        announce(msg)
        void loadList()
        return
      }
      if (isLockedError(error)) {
        const msg = t('themeGallery.import.errors.theme_locked')
        setActionError(msg)
        announce(msg)
        return
      }
      setActionError(fallbackMessage)
      announce(fallbackMessage)
    },
    [announce, loadList, t],
  )

  const handleChangeScope = useCallback(
    async (scope: ThemeScope, nextRef: string | null, explicitName?: string) => {
      if (safeMode && nextRef !== null) {
        const msg = t('themeGallery.safeMode.blockedApply')
        setActionError(msg)
        announce(msg)
        return
      }
      setBusyAction(true)
      setActionError(null)
      setConflictNotice(false)
      try {
        const updated = await updateActiveThemes(client, { refs: { [scope]: nextRef } })
        seenRevisionRef.current = updated.revision
        themeRuntimeStore.syncFromServer(updated)

        const scopeLabel = t(getScopeTranslationKey(scope))
        if (nextRef === null) {
          announce(
            scope === 'general'
              ? t('themeGallery.live.builtinGeneral')
              : t('themeGallery.live.inheritedScope', { scope: scopeLabel }),
          )
        } else {
          const resolvedName =
            explicitName ??
            themes.find((item) => item.ref === nextRef)?.name ??
            presets.find((item) => item.ref === nextRef)?.name ??
            nextRef
          announce(
            scope === 'general'
              ? t('themeGallery.live.appliedGeneral', { name: resolvedName })
              : t('themeGallery.live.appliedScope', { name: resolvedName, scope: scopeLabel }),
          )
        }
      } catch (error) {
        handleMutationError(error, t('themeGallery.errors.actionFailed'))
      } finally {
        if (mountedRef.current) setBusyAction(false)
      }
    },
    [announce, client, handleMutationError, presets, safeMode, t, themes],
  )

  const handleApplyGeneral = useCallback(
    (theme: ThemeSummary) => {
      void handleChangeScope('general', theme.ref, theme.name)
    },
    [handleChangeScope],
  )

  const handleSetOverrideScope = useCallback(
    (scope: Exclude<ThemeScope, 'general'>, nextRef: string | null, themeName: string) => {
      void handleChangeScope(scope, nextRef, themeName)
    },
    [handleChangeScope],
  )

  const handleToggleLayout = useCallback(
    async (next: boolean) => {
      if (safeMode) return
      setBusyAction(true)
      setActionError(null)
      setConflictNotice(false)
      try {
        const updated = await updateActiveThemes(client, { use_theme_layout: next })
        seenRevisionRef.current = updated.revision
        themeRuntimeStore.syncFromServer(updated)
        announce(
          next ? t('themeGallery.live.layoutEnabled') : t('themeGallery.live.layoutDisabled'),
        )
      } catch (error) {
        handleMutationError(error, t('themeGallery.errors.actionFailed'))
      } finally {
        if (mountedRef.current) setBusyAction(false)
      }
    },
    [announce, client, handleMutationError, safeMode, t],
  )

  const handleCreateNew = useCallback(async () => {
    if (atLimit) {
      announce(t('themeGallery.limit.reached', { limit: String(themeLimit) }))
      return
    }
    setCreating(true)
    setBusyAction(true)
    setActionError(null)
    setConflictNotice(false)
    try {
      const variant: ThemeVariantName = resolvedTheme === 'light' ? 'light' : 'dark'
      const activeGeneralRef = active?.refs.general ?? null
      const activeDetail = activeGeneralRef ? active?.themes[activeGeneralRef] ?? null : null
      const doc = buildMinimalThemeDocument({
        name: t('themeGallery.create.defaultName'),
        variant,
        activeDetail,
        builtinMode: resolvedTheme,
        builtinAccent: accent,
      })
      const created = await createTheme(client, { theme: doc })
      if (!mountedRef.current) return
      await loadList()
      announce(t('themeGallery.live.created', { name: created.name }))
      openThemeEditor(created.id)
    } catch (error) {
      handleMutationError(error, t('themeGallery.errors.actionFailed'))
    } finally {
      if (mountedRef.current) {
        setCreating(false)
        setBusyAction(false)
      }
    }
  }, [accent, active, announce, atLimit, client, handleMutationError, loadList, resolvedTheme, t, themeLimit])

  const handleEdit = useCallback(
    async (theme: ThemeSummary, isPreset: boolean) => {
      if (!isPreset) {
        openThemeEditor(theme.id)
        return
      }
      if (atLimit) {
        announce(t('themeGallery.limit.reached', { limit: String(themeLimit) }))
        return
      }
      setBusyAction(true)
      setActionError(null)
      setConflictNotice(false)
      try {
        const copy = await duplicateThemePreset(client, theme.id)
        if (!mountedRef.current) return
        await loadList()
        announce(t('themeGallery.live.duplicated', { name: copy.name }))
        openThemeEditor(copy.id)
      } catch (error) {
        handleMutationError(error, t('themeGallery.errors.actionFailed'))
      } finally {
        if (mountedRef.current) setBusyAction(false)
      }
    },
    [announce, atLimit, client, handleMutationError, loadList, t, themeLimit],
  )

  const handleDuplicate = useCallback(
    async (theme: ThemeSummary, isPreset: boolean) => {
      if (atLimit) {
        announce(t('themeGallery.limit.reached', { limit: String(themeLimit) }))
        return
      }
      setBusyAction(true)
      setActionError(null)
      setConflictNotice(false)
      try {
        const copy = isPreset
          ? await duplicateThemePreset(client, theme.id)
          : await duplicateTheme(client, theme.id)
        if (!mountedRef.current) return
        await loadList()
        announce(t('themeGallery.live.duplicated', { name: copy.name }))
      } catch (error) {
        handleMutationError(error, t('themeGallery.errors.actionFailed'))
      } finally {
        if (mountedRef.current) setBusyAction(false)
      }
    },
    [announce, atLimit, client, handleMutationError, loadList, t, themeLimit],
  )

  const handleRenameSubmit = useCallback(
    async (nextName: string) => {
      if (!renameTarget) return
      const target = renameTarget.theme
      setBusyAction(true)
      setActionError(null)
      setConflictNotice(false)
      try {
        const detail = await getTheme(client, target.id)
        const updated = await updateTheme(
          client,
          target.id,
          { theme: { ...detail.theme, name: nextName } },
          detail.etag,
        )
        if (!mountedRef.current) return
        setRenameTarget(null)
        await loadList()
        announce(t('themeGallery.live.renamed', { name: updated.name }))
      } catch (error) {
        if (mountedRef.current) setRenameTarget(null)
        handleMutationError(error, t('themeGallery.errors.actionFailed'))
      } finally {
        if (mountedRef.current) setBusyAction(false)
      }
    },
    [announce, client, handleMutationError, loadList, renameTarget, t],
  )

  const handleExport = useCallback(
    async (theme: ThemeSummary) => {
      setBusyAction(true)
      setActionError(null)
      try {
        const blob = await exportTheme(client, theme.id, { fetchImpl })
        const url = URL.createObjectURL(blob)
        try {
          const anchor = document.createElement('a')
          anchor.href = url
          anchor.download = buildSafeExportFilename(theme.name, theme.id)
          anchor.style.display = 'none'
          document.body.appendChild(anchor)
          anchor.click()
          document.body.removeChild(anchor)
        } finally {
          URL.revokeObjectURL(url)
        }
        announce(t('themeGallery.live.exported', { name: theme.name }))
      } catch (error) {
        handleMutationError(error, t('themeGallery.errors.exportFailed'))
      } finally {
        if (mountedRef.current) setBusyAction(false)
      }
    },
    [announce, client, fetchImpl, handleMutationError, t],
  )

  const handleConfirmDelete = useCallback(async () => {
    if (!deleteTarget) return
    const target = deleteTarget.theme
    setBusyAction(true)
    setActionError(null)
    setConflictNotice(false)
    try {
      await deleteTheme(client, target.id)
      if (!mountedRef.current) return
      setDeleteTarget(null)
      await loadList()
      try {
        const nextActive = await getActiveThemes(client)
        if (mountedRef.current) {
          seenRevisionRef.current = nextActive.revision
          themeRuntimeStore.syncFromServer(nextActive)
        }
      } catch {
        // Ignore active refresh error if server already cleared state
      }
      announce(t('themeGallery.live.deleted', { name: target.name }))
    } catch (error) {
      if (mountedRef.current) setDeleteTarget(null)
      handleMutationError(error, t('themeGallery.errors.deleteFailed'))
    } finally {
      if (mountedRef.current) setBusyAction(false)
    }
  }, [announce, client, deleteTarget, handleMutationError, loadList, t])

  const handleImportFile = useCallback(
    async (file: File | null | undefined) => {
      // A file can be dropped while another one is still being imported
      if (!file || importingRef.current) return
      if (atLimit) {
        const msg = t('themeGallery.limit.reached', { limit: String(themeLimit) })
        setImportError({ code: 'theme_limit_exceeded', problems: [] })
        announce(msg)
        return
      }
      importingRef.current = true
      setImporting(true)
      setBusyAction(true)
      setImportError(null)
      setPendingCssTheme(null)
      setActionError(null)
      setConflictNotice(false)
      try {
        const created = await importThemeWithProblems(client, file, { fetchImpl })
        if (!mountedRef.current) return
        await loadList()
        if (created.css === 'pending') {
          setPendingCssTheme({ id: created.id, name: created.name })
        }
        announce(t('themeGallery.live.imported', { name: created.name }))
      } catch (error) {
        if (!mountedRef.current) return
        const failure = error instanceof ThemeImportFailure ? error : new ThemeImportFailure(error, [])
        setImportError({ code: failure.code, problems: failure.problems })
        const errorKey = getImportErrorTranslationKey(failure.code)
        announce(t(errorKey, { limit: String(themeLimit) }))
      } finally {
        importingRef.current = false
        if (mountedRef.current) {
          setImporting(false)
          setBusyAction(false)
        }
      }
    },
    [announce, atLimit, client, fetchImpl, loadList, t, themeLimit],
  )

  function handleFileInputChange(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0]
    event.target.value = ''
    void handleImportFile(file)
  }

  function handleDragEnter(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    dragDepthRef.current += 1
    setDragActive(true)
  }

  function handleDragOver(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
  }

  function handleDragLeave(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1)
    if (dragDepthRef.current === 0) {
      setDragActive(false)
    }
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    dragDepthRef.current = 0
    setDragActive(false)
    const file = event.dataTransfer?.files?.[0]
    void handleImportFile(file)
  }

  const builtinActiveModes = builtinScopes
    .map((scope) => t(getScopeTranslationKey(scope)))
    .join(', ')

  return (
    <div className="theme-gallery" data-testid="theme-gallery">
      <div
        className="theme-gallery__sr-only"
        role="status"
        aria-live="polite"
        aria-atomic="true"
        data-testid="theme-gallery-live-status"
      >
        {liveAnnouncement}
      </div>

      {safeMode && (
        <div
          className="theme-gallery__banner is-warn"
          role="alert"
          data-testid="theme-gallery-safe-mode-notice"
        >
          <div className="theme-gallery__banner-copy">
            <strong>{t('themeGallery.safeMode.title')}</strong>
            <p>{t('themeGallery.safeMode.description')}</p>
          </div>
        </div>
      )}

      {builtinSection && (
        <div className="theme-gallery__group" data-testid="theme-gallery-group-builtin">
          <div className="theme-gallery__group-head">
            <div className="theme-gallery__subhead">
              <div className="theme-gallery__title-row">
                <h4>{t('themeGallery.groups.builtinTitle')}</h4>
                {builtinScopes.length > 0 && (
                  <span className="unified-hub__badge theme-gallery__badge is-in-use">
                    {t('themeGallery.badges.inUseModes', { modes: builtinActiveModes })}
                  </span>
                )}
              </div>
              <p className="unified-hub__hint">{t('themeGallery.groups.builtinDescription')}</p>
            </div>
            {refs.general !== null && (
              <button
                type="button"
                className="button button--quiet"
                data-testid="theme-gallery-use-builtin"
                disabled={busyAction}
                onClick={() => void handleChangeScope('general', null)}
              >
                {t('themeGallery.groups.builtinUseDefault')}
              </button>
            )}
          </div>
          {builtinSection}
        </div>
      )}

      <ThemeModePanel
        themes={themes}
        presets={presets}
        refs={refs}
        useThemeLayout={useThemeLayout}
        safeMode={safeMode}
        busy={busyAction}
        onChangeScope={(scope, ref) => void handleChangeScope(scope, ref)}
        onToggleLayout={(next) => void handleToggleLayout(next)}
      />

      {presets.length > 0 && (
        <div className="theme-gallery__group" data-testid="theme-gallery-group-presets">
          <div className="theme-gallery__group-head">
            <div className="theme-gallery__subhead">
              <h4>{t('themeGallery.groups.examplesTitle')}</h4>
              <p className="unified-hub__hint">{t('themeGallery.groups.examplesDescription')}</p>
            </div>
          </div>

          <div className="theme-gallery__grid">
            {presets.map((preset) => (
              <ThemeCard
                key={preset.ref}
                theme={preset}
                isPreset
                refs={refs}
                safeMode={safeMode}
                busy={busyAction}
                atLimit={atLimit}
                onApplyGeneral={handleApplyGeneral}
                onSetScope={handleSetOverrideScope}
                onEdit={(item, isP) => void handleEdit(item, isP)}
                onDuplicate={(item, isP) => void handleDuplicate(item, isP)}
                onRequestRename={(item, trigger) => setRenameTarget({ theme: item, trigger })}
                onExport={(item) => void handleExport(item)}
                onRequestDelete={(item, trigger) => setDeleteTarget({ theme: item, trigger })}
                onRetryLocked={() => void loadList()}
              />
            ))}
          </div>
        </div>
      )}

      <div
        className={`theme-gallery__group theme-gallery__dropzone${dragActive ? ' is-drag-over' : ''}`}
        data-testid="theme-gallery-group-mine"
        onDragEnter={handleDragEnter}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        <div className="theme-gallery__group-head">
          <div className="theme-gallery__subhead">
            <div className="theme-gallery__title-row">
              <h4>{t('themeGallery.groups.mineTitle')}</h4>
              <span className="unified-hub__badge" data-testid="theme-gallery-count">
                {t('themeGallery.groups.count', {
                  count: String(themes.length),
                  limit: String(themeLimit),
                })}
              </span>
            </div>
            <p className="unified-hub__hint">{t('themeGallery.groups.mineDescription')}</p>
          </div>

          <div className="theme-gallery__toolbar" data-testid="theme-gallery-dropzone">
            <input
              ref={fileInputRef}
              type="file"
              accept=".orintheme,.zip"
              className="theme-gallery__file-input"
              data-testid="theme-import-input"
              aria-label={t('themeGallery.actions.import')}
              tabIndex={-1}
              onChange={handleFileInputChange}
            />
            <button
              type="button"
              className="button button--secondary"
              data-testid="theme-gallery-import-btn"
              disabled={busyAction || importing || atLimit}
              onClick={() => fileInputRef.current?.click()}
            >
              {importing ? t('themeGallery.actions.importing') : t('themeGallery.actions.import')}
            </button>
            <button
              ref={createBtnRef}
              type="button"
              className="button button--primary"
              data-testid="theme-gallery-create"
              disabled={busyAction || creating || atLimit}
              onClick={() => void handleCreateNew()}
            >
              {creating ? t('themeGallery.actions.creating') : t('themeGallery.actions.createNew')}
            </button>
          </div>
        </div>

        {atLimit && (
          <div
            className="theme-gallery__banner is-warn"
            role="status"
            data-testid="theme-gallery-limit-warning"
          >
            <div className="theme-gallery__banner-copy">
              <p>{t('themeGallery.limit.reached', { limit: String(themeLimit) })}</p>
            </div>
          </div>
        )}

        {conflictNotice && (
          <div
            className="theme-gallery__banner is-warn"
            role="alert"
            data-testid="theme-gallery-conflict-notice"
          >
            <div className="theme-gallery__banner-copy">
              <p>{t('themeGallery.errors.conflict')}</p>
            </div>
            <button
              type="button"
              className="icon-button"
              aria-label={t('themeGallery.actions.dismiss')}
              onClick={() => setConflictNotice(false)}
            >
              <svg width="14" height="14" viewBox="0 0 14 14" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
                <path d="M3 3l8 8M11 3l-8 8" />
              </svg>
            </button>
          </div>
        )}

        {actionError && (
          <div
            className="theme-gallery__banner is-danger"
            role="alert"
            data-testid="theme-gallery-action-error"
          >
            <div className="theme-gallery__banner-copy">
              <p>{actionError}</p>
            </div>
            <button
              type="button"
              className="icon-button"
              aria-label={t('themeGallery.actions.dismiss')}
              onClick={() => setActionError(null)}
            >
              <svg width="14" height="14" viewBox="0 0 14 14" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
                <path d="M3 3l8 8M11 3l-8 8" />
              </svg>
            </button>
          </div>
        )}

        {importing && (
          <div
            className="theme-gallery__banner"
            role="status"
            aria-busy="true"
            data-testid="theme-import-progress"
          >
            <div className="theme-gallery__banner-copy">
              <p>{t('themeGallery.import.progress')}</p>
            </div>
          </div>
        )}

        {importError && (
          <div
            className="theme-gallery__banner is-danger"
            role="alert"
            data-testid="theme-import-error"
          >
            <div className="theme-gallery__banner-copy">
              <strong>
                {t(getImportErrorTranslationKey(importError.code), { limit: String(themeLimit) })}
              </strong>
              {importError.problems.length > 0 && (
                <>
                  <p>{t('themeGallery.import.problemsHeading')}</p>
                  <ul className="theme-gallery__problems-list">
                    {importError.problems.map((problem, index) => (
                      <li key={`${problem.path}-${index}`}>
                        {problem.path ? `${problem.path}: ${problem.message}` : problem.message}
                      </li>
                    ))}
                  </ul>
                </>
              )}
            </div>
            <button
              type="button"
              className="icon-button"
              aria-label={t('themeGallery.actions.dismiss')}
              onClick={() => setImportError(null)}
            >
              <svg width="14" height="14" viewBox="0 0 14 14" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
                <path d="M3 3l8 8M11 3l-8 8" />
              </svg>
            </button>
          </div>
        )}

        {pendingCssTheme && (
          <div
            className="theme-gallery__banner is-warn"
            role="status"
            data-testid="theme-import-pending-css"
          >
            <div className="theme-gallery__banner-copy">
              <strong>{t('themeGallery.import.pendingCssTitle')}</strong>
              <p>{t('themeGallery.import.pendingCssDescription', { name: pendingCssTheme.name })}</p>
            </div>
            <button
              type="button"
              className="button button--secondary"
              data-testid="theme-import-review-css"
              onClick={(event) =>
                setCssApprovalTarget({
                  id: pendingCssTheme.id,
                  name: pendingCssTheme.name,
                  trigger: event.currentTarget,
                })
              }
            >
              {t('themeCss.approval.reviewAction')}
            </button>
            <button
              type="button"
              className="icon-button"
              aria-label={t('themeGallery.actions.dismiss')}
              onClick={() => setPendingCssTheme(null)}
            >
              <svg width="14" height="14" viewBox="0 0 14 14" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">
                <path d="M3 3l8 8M11 3l-8 8" />
              </svg>
            </button>
          </div>
        )}

        {loadError ? (
          <div
            className="theme-gallery__banner is-danger"
            role="alert"
            data-testid="theme-gallery-error"
          >
            <div className="theme-gallery__banner-copy">
              <p>{t('themeGallery.errors.loadFailed')}</p>
            </div>
            <button
              type="button"
              className="button button--secondary"
              data-testid="theme-gallery-retry"
              onClick={handleRetryLoad}
            >
              {t('themeGallery.actions.retry')}
            </button>
          </div>
        ) : loading ? (
          <p className="unified-hub__hint" role="status" data-testid="theme-gallery-loading">
            {t('themeGallery.loading')}
          </p>
        ) : themes.length === 0 ? (
          <div className="theme-gallery__empty" data-testid="theme-gallery-empty">
            <strong>{t('themeGallery.empty.title')}</strong>
            <p className="unified-hub__hint">{t('themeGallery.empty.description')}</p>
          </div>
        ) : (
          <div className="theme-gallery__grid">
            {themes.map((theme) => (
              <ThemeCard
                key={theme.ref}
                theme={theme}
                isPreset={false}
                refs={refs}
                safeMode={safeMode}
                busy={busyAction}
                atLimit={atLimit}
                onApplyGeneral={handleApplyGeneral}
                onSetScope={handleSetOverrideScope}
                onEdit={(item, isP) => void handleEdit(item, isP)}
                onDuplicate={(item, isP) => void handleDuplicate(item, isP)}
                onRequestRename={(item, trigger) => setRenameTarget({ theme: item, trigger })}
                onExport={(item) => void handleExport(item)}
                onRequestDelete={(item, trigger) => setDeleteTarget({ theme: item, trigger })}
                onReviewCss={(item, trigger) =>
                  setCssApprovalTarget({ id: item.id, name: item.name, trigger })
                }
                onRetryLocked={() => void loadList()}
              />
            ))}
          </div>
        )}

        <p className="theme-gallery__drop-hint">
          {dragActive ? t('themeGallery.dropzone.active') : t('themeGallery.dropzone.hint')}
        </p>
      </div>

      {deleteTarget && (
        <DeleteThemeDialog
          themeName={deleteTarget.theme.name}
          activeScopes={getScopesUsingRef(refs, deleteTarget.theme.ref)}
          busy={busyAction}
          returnFocusTo={deleteTarget.trigger}
          fallbackFocusRef={createBtnRef}
          onCancel={() => setDeleteTarget(null)}
          onConfirm={() => void handleConfirmDelete()}
        />
      )}

      {renameTarget && (
        <RenameThemeDialog
          initialName={renameTarget.theme.name}
          busy={busyAction}
          returnFocusTo={renameTarget.trigger}
          onCancel={() => setRenameTarget(null)}
          onSubmit={(nextName) => void handleRenameSubmit(nextName)}
        />
      )}

      {cssApprovalTarget && (
        <ThemeCssApprovalDialog
          client={client}
          themeId={cssApprovalTarget.id}
          themeName={cssApprovalTarget.name}
          returnFocusTo={cssApprovalTarget.trigger}
          onClose={() => setCssApprovalTarget(null)}
          onApproved={(approved) => {
            if (pendingCssTheme?.id === approved.id) {
              setPendingCssTheme(null)
            }
            announce(t('themeCss.approval.approvedSuccess', { name: approved.name }))
            void loadList()
          }}
        />
      )}
    </div>
  )
}
