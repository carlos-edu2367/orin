import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react'
import type { ApiClient } from '../../../api/client'
import {
  exportTheme,
  getActiveThemes,
  getTheme,
  updateActiveThemes,
} from '../../../api/themes'
import { useTheme } from '../../../app/ThemeContext'
import { useI18n, type TranslationKey } from '../../../i18n'
import { isKeyboardCaptureEvent } from '../../keybindings/keyboardCapture'
import { buildSafeExportFilename, isValidThemeName } from '../gallery/helpers'
import type { ThemePartName, ThemeVariantName } from '../engine/types'
import { ThemeImagesTab } from '../images/ThemeImagesTab'
import { ThemeCssApprovalDialog } from '../css'
import { ThemeInspector } from '../inspector/ThemeInspector'
import { themeRuntimeStore } from '../runtime/store'
import {
  THEME_EDITOR_TABS,
  closeThemeEditor,
  consumeThemeEditorOpener,
  focusThemeEditor,
  notifyThemeListChanged,
  type ThemeEditorTab,
  type ThemeEditorTarget,
} from './contract'
import { createThemeDraftStore } from './draftStore'
import { ALL_PART_NAMES } from './editorHelpers'
import { ThemeColorsTab } from './ThemeColorsTab'
import { ThemeContrastPanel } from './ThemeContrastPanel'
import { ThemeCssTab } from './ThemeCssTab'
import { ThemeFontsTab } from './ThemeFontsTab'
import { ThemeLayoutTab } from './ThemeLayoutTab'
import { ThemePartsTab } from './ThemePartsTab'
import { ThemeStatesPreview } from './ThemeStatesPreview'
import './editor.css'

export interface ThemeEditorPanelProps {
  client: ApiClient
  themeId: string
  target: ThemeEditorTarget
  debounceMs?: number
  fetchImpl?: typeof fetch
  onRequestClose?: () => void
}

const TAB_LABEL_KEYS: Record<ThemeEditorTab, TranslationKey> = {
  colors: 'themeEditor.tabs.colors',
  parts: 'themeEditor.tabs.parts',
  images: 'themeEditor.tabs.images',
  fonts: 'themeEditor.tabs.fonts',
  layout: 'themeEditor.tabs.layout',
  css: 'themeEditor.tabs.css',
}

const TEXT_ENTRY_INPUT_TYPES = new Set([
  'text',
  'search',
  'url',
  'tel',
  'email',
  'password',
  'number',
])

function isEditableKeyboardTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (target instanceof HTMLTextAreaElement) return true
  if (target instanceof HTMLInputElement) {
    const type = (target.type || 'text').toLowerCase()
    return TEXT_ENTRY_INPUT_TYPES.has(type)
  }
  if (target.isContentEditable) return true
  return false
}

const EXTERNAL_MODAL_SELECTOR = [
  '[role="dialog"][aria-modal="true"]',
  '[role="alertdialog"][aria-modal="true"]',
  'dialog[open]',
  '[role="dialog"][data-orin-protected]',
  '[role="alertdialog"][data-orin-protected]',
  '.plugin-dialog__backdrop',
  '.palette-backdrop',
  '.session-dialog__backdrop',
  '.input-limit-dialog__backdrop',
  '.project-dialog',
].join(', ')

function hasVisibleExternalModal(): boolean {
  if (typeof document === 'undefined' || !document.body) return false
  const matches = document.body.querySelectorAll(EXTERNAL_MODAL_SELECTOR)
  for (const el of matches) {
    if (el.closest('[data-theme-editor]') || el.closest('[data-theme-inspector]')) {
      continue
    }
    if (el instanceof HTMLElement) {
      if (el.hidden || el.getAttribute('aria-hidden') === 'true') continue
      const style = window.getComputedStyle(el)
      if (style.display === 'none' || style.visibility === 'hidden') continue
    }
    return true
  }
  return false
}

function getFocusableElements(container: HTMLElement | null): HTMLElement[] {
  if (!container) return []
  const selector = [
    'button:not([disabled])',
    '[href]',
    'input:not([disabled])',
    'select:not([disabled])',
    'textarea:not([disabled])',
    '[tabindex]:not([tabindex="-1"])',
  ].join(', ')
  return Array.from(container.querySelectorAll<HTMLElement>(selector)).filter(
    (el) => !el.hidden && el.getAttribute('aria-hidden') !== 'true',
  )
}

function isPartName(value: string | undefined): value is ThemePartName {
  return Boolean(value && (ALL_PART_NAMES as readonly string[]).includes(value))
}

export function ThemeEditorPanel({
  client,
  themeId,
  target,
  debounceMs,
  fetchImpl,
  onRequestClose,
}: ThemeEditorPanelProps) {
  const { t } = useI18n()
  const { resolvedTheme } = useTheme()
  const headingId = useId()
  const tabIdPrefix = useId()

  const store = useMemo(
    () => createThemeDraftStore(client, themeId, { debounceMs, fetchImpl }),
    [client, debounceMs, fetchImpl, themeId],
  )

  useEffect(() => {
    store.reconnect()
    return () => {
      store.dispose()
      // Always clear live preview on unmount so exiting safe mode later can never resurrect a stale preview.
      themeRuntimeStore.setPreview(null)
    }
  }, [store])

  const snapshot = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    store.getSnapshot,
  )

  const runtimeSnapshot = useSyncExternalStore(
    themeRuntimeStore.subscribe,
    themeRuntimeStore.getSnapshot,
    themeRuntimeStore.getSnapshot,
  )

  const [activeTab, setActiveTab] = useState<ThemeEditorTab>(target.tab)
  const [selectedPart, setSelectedPart] = useState<ThemePartName>(
    isPartName(target.part) ? target.part : 'button',
  )
  const [syncedTarget, setSyncedTarget] = useState<ThemeEditorTarget>(target)
  if (syncedTarget !== target) {
    setSyncedTarget(target)
    setActiveTab(target.tab)
    if (isPartName(target.part)) {
      setSelectedPart(target.part)
    }
  }
  const [variantChoice, setVariantChoice] = useState<ThemeVariantName>(
    resolvedTheme === 'light' ? 'light' : 'dark',
  )
  const [inspectorActive, setInspectorActive] = useState(false)
  const [renaming, setRenaming] = useState(false)
  const [renameDraft, setRenameDraft] = useState('')
  const [renameInvalid, setRenameInvalid] = useState(false)
  const [publishing, setPublishing] = useState(false)
  const [busyFooter, setBusyFooter] = useState(false)
  const [liveMessage, setLiveMessage] = useState('')
  const [confirmDiscardOpen, setConfirmDiscardOpen] = useState(false)
  const [confirmCloseOpen, setConfirmCloseOpen] = useState(false)
  const [cssApprovalOpenThemeId, setCssApprovalOpenThemeId] = useState<string | null>(null)
  const cssApprovalOpen = cssApprovalOpenThemeId === themeId
  const [suppressedByDialog, setSuppressedByDialog] = useState(() => hasVisibleExternalModal())

  const panelRef = useRef<HTMLElement>(null)
  const discardDialogRef = useRef<HTMLDivElement>(null)
  const closeDialogRef = useRef<HTMLDivElement>(null)
  const discardBtnRef = useRef<HTMLButtonElement>(null)
  const closeBtnRef = useRef<HTMLButtonElement>(null)
  const renameInputRef = useRef<HTMLInputElement>(null)
  const tabRefs = useRef<Partial<Record<ThemeEditorTab, HTMLButtonElement | null>>>({})
  const mountedRef = useRef(true)
  const pendingCssHashRef = useRef<string | null>(null)
  const dismissedCssHashesRef = useRef(new Set<string>())

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  // Reset per-open dismissed CSS approval hash when switching theme
  useEffect(() => {
    pendingCssHashRef.current = null
    dismissedCssHashesRef.current = new Set()
  }, [themeId])

  // M5: Collapse panel whenever an app modal or protected dialog opens outside the editor
  useEffect(() => {
    if (typeof document === 'undefined' || !document.body) return
    const syncSuppressed = () => {
      const next = hasVisibleExternalModal()
      setSuppressedByDialog((prev) => (prev === next ? prev : next))
      if (next) {
        setInspectorActive(false)
      }
    }
    syncSuppressed()
    const observer = new MutationObserver(syncSuppressed)
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['open', 'aria-modal', 'role', 'data-orin-protected', 'hidden', 'aria-hidden', 'style', 'class'],
    })
    return () => {
      observer.disconnect()
    }
  }, [])

  useEffect(() => {
    if (typeof document === 'undefined' || !document.documentElement) return
    if (suppressedByDialog) {
      document.documentElement.setAttribute('data-theme-editor-suppressed', 'true')
    } else {
      document.documentElement.removeAttribute('data-theme-editor-suppressed')
    }
    return () => {
      document.documentElement.removeAttribute('data-theme-editor-suppressed')
    }
  }, [suppressedByDialog])

  // Minor 5: Trap Tab inside confirm alertdialogs and always close on Escape
  useEffect(() => {
    if (!confirmDiscardOpen && !confirmCloseOpen) return
    const activeDialogEl = confirmDiscardOpen ? discardDialogRef.current : closeDialogRef.current
    const closeFn = confirmDiscardOpen
      ? () => setConfirmDiscardOpen(false)
      : () => setConfirmCloseOpen(false)
    const returnFocusEl = confirmDiscardOpen ? discardBtnRef.current : closeBtnRef.current

    const handleModalKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        closeFn()
        returnFocusEl?.focus()
        return
      }
      if (event.key === 'Tab') {
        const focusables = getFocusableElements(activeDialogEl)
        if (focusables.length === 0) {
          event.preventDefault()
          return
        }
        const current = document.activeElement instanceof HTMLElement ? document.activeElement : null
        const currentIdx = current ? focusables.indexOf(current) : -1
        event.preventDefault()
        if (event.shiftKey) {
          const prevIdx = currentIdx <= 0 ? focusables.length - 1 : currentIdx - 1
          focusables[prevIdx].focus()
        } else {
          const nextIdx = currentIdx === -1 || currentIdx >= focusables.length - 1 ? 0 : currentIdx + 1
          focusables[nextIdx].focus()
        }
      }
    }

    window.addEventListener('keydown', handleModalKeyDown, true)
    return () => {
      window.removeEventListener('keydown', handleModalKeyDown, true)
    }
  }, [confirmCloseOpen, confirmDiscardOpen])

  // Move focus into the editor panel on open
  useEffect(() => {
    panelRef.current?.focus()
  }, [themeId])

  // Mark document root so the layout can reserve docked space without blocking the app
  useEffect(() => {
    if (typeof document === 'undefined' || !document.documentElement) return
    document.documentElement.setAttribute('data-theme-editor-open', 'true')
    return () => {
      document.documentElement.removeAttribute('data-theme-editor-open')
    }
  }, [])

  // Effective variant being edited (always exists in the current document)
  const effectiveVariant: ThemeVariantName = useMemo(() => {
    const doc = snapshot.theme
    if (!doc) return variantChoice
    if (doc.variants[variantChoice]) return variantChoice
    if (doc.variants.dark) return 'dark'
    return 'light'
  }, [snapshot.theme, variantChoice])

  // Push live preview whenever draft theme, assets, or edited variant changes
  useEffect(() => {
    if (!snapshot.theme) return
    themeRuntimeStore.setPreview({
      themeId,
      theme: snapshot.theme,
      assets: snapshot.assets,
      variant: effectiveVariant,
    })
  }, [effectiveVariant, snapshot.assets, snapshot.theme, themeId])

  // Warn on page unload while there are unpublished changes
  useEffect(() => {
    if (!snapshot.dirty || typeof window === 'undefined') return
    const handleBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', handleBeforeUnload)
    return () => {
      window.removeEventListener('beforeunload', handleBeforeUnload)
    }
  }, [snapshot.dirty])

  // Global Ctrl+Z / Ctrl+Shift+Z / Ctrl+Y without stealing native undo from text fields
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (isEditableKeyboardTarget(event.target)) return
      if (!(event.ctrlKey || event.metaKey) || event.altKey) return

      const key = event.key.toLowerCase()
      if (key === 'z' && !event.shiftKey) {
        if (store.getSnapshot().canUndo) {
          event.preventDefault()
          store.undo()
        }
      } else if ((key === 'z' && event.shiftKey) || (key === 'y' && !event.shiftKey)) {
        if (store.getSnapshot().canRedo) {
          event.preventDefault()
          store.redo()
        }
      }
    }
    window.addEventListener('keydown', handleKeyDown)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
    }
  }, [store])

  const finishClose = useCallback(() => {
    setInspectorActive(false)
    themeRuntimeStore.setPreview(null)
    if (onRequestClose) {
      onRequestClose()
    } else {
      closeThemeEditor()
    }
    const opener = consumeThemeEditorOpener()
    if (opener && opener.isConnected) {
      opener.focus()
    }
  }, [onRequestClose])

  const handleCloseClick = useCallback(() => {
    if (snapshot.dirty) {
      setConfirmCloseOpen(true)
      return
    }
    finishClose()
  }, [finishClose, snapshot.dirty])

  const refreshActiveThemes = useCallback(async () => {
    try {
      const fresh = await getActiveThemes(client)
      if (mountedRef.current) {
        themeRuntimeStore.syncFromServer(fresh)
      }
    } catch {
      // Ignore transient refresh failure; ThemeScopeBridge will reconcile.
    }
  }, [client])

  const checkPublishedPendingCss = useCallback(async (): Promise<{
    pending: boolean
    openedDialog: boolean
  }> => {
    try {
      const detail = await getTheme(client, themeId)
      if (detail.css === 'pending') {
        const hashKey = detail.css_sha256 ?? '__pending__'
        if (dismissedCssHashesRef.current.has(hashKey)) {
          return { pending: true, openedDialog: false }
        }
        pendingCssHashRef.current = hashKey
        if (mountedRef.current) {
          setCssApprovalOpenThemeId(themeId)
        }
        return { pending: true, openedDialog: true }
      }
      pendingCssHashRef.current = null
      return { pending: false, openedDialog: false }
    } catch {
      return { pending: false, openedDialog: false }
    }
  }, [client, themeId])

  const handlePublish = useCallback(async (): Promise<'published' | 'needs_approval' | 'failed'> => {
    setPublishing(true)
    setBusyFooter(true)
    try {
      await store.publish()
      const cssCheck = await checkPublishedPendingCss()
      notifyThemeListChanged()
      if (!mountedRef.current) return cssCheck.openedDialog ? 'needs_approval' : 'published'
      if (cssCheck.pending) {
        setLiveMessage(t('themeEditor.status.publishedCssPending'))
      } else if (!store.getSnapshot().dirty) {
        setLiveMessage(t('themeEditor.status.publishedSuccess'))
      } else {
        setLiveMessage('')
      }
      await refreshActiveThemes()
      return cssCheck.openedDialog ? 'needs_approval' : 'published'
    } catch {
      return 'failed'
    } finally {
      if (mountedRef.current) {
        setPublishing(false)
        setBusyFooter(false)
      }
    }
  }, [checkPublishedPendingCss, refreshActiveThemes, store, t])

  const handleApply = useCallback(async () => {
    setBusyFooter(true)
    try {
      let cssPending = false
      let checkedPublished = false
      if (store.getSnapshot().dirty) {
        await store.publish()
        const cssCheck = await checkPublishedPendingCss()
        cssPending = cssCheck.pending
        checkedPublished = true
        notifyThemeListChanged()
      }
      const updated = await updateActiveThemes(client, {
        refs: { general: `custom:${themeId}` },
      })
      themeRuntimeStore.syncFromServer(updated)
      const appliedDetail = updated.themes[`custom:${themeId}`]
      if (!checkedPublished) {
        if (appliedDetail?.css === 'pending') {
          cssPending = true
          const hashKey = appliedDetail.css_sha256 ?? '__pending__'
          if (!dismissedCssHashesRef.current.has(hashKey)) {
            pendingCssHashRef.current = hashKey
            if (mountedRef.current) {
              setCssApprovalOpenThemeId(themeId)
            }
          }
        } else if (appliedDetail) {
          pendingCssHashRef.current = null
        }
      }
      if (mountedRef.current) {
        setLiveMessage(
          cssPending
            ? t('themeEditor.status.publishedCssPending')
            : t('themeEditor.status.appliedSuccess'),
        )
      }
    } catch {
      if (mountedRef.current) {
        setLiveMessage(t('themeEditor.status.saveFailed'))
      }
    } finally {
      if (mountedRef.current) setBusyFooter(false)
    }
  }, [checkPublishedPendingCss, client, store, t, themeId])

  const handleExport = useCallback(async () => {
    setBusyFooter(true)
    try {
      const blob = await exportTheme(client, themeId, { fetchImpl })
      const url = URL.createObjectURL(blob)
      try {
        const anchor = document.createElement('a')
        anchor.href = url
        anchor.download = buildSafeExportFilename(snapshot.theme?.name ?? themeId, themeId)
        anchor.style.display = 'none'
        document.body.appendChild(anchor)
        anchor.click()
        document.body.removeChild(anchor)
      } finally {
        URL.revokeObjectURL(url)
      }
      if (mountedRef.current) {
        setLiveMessage(t('themeEditor.status.exportedSuccess'))
      }
    } catch {
      if (mountedRef.current) {
        setLiveMessage(t('themeEditor.status.saveFailed'))
      }
    } finally {
      if (mountedRef.current) setBusyFooter(false)
    }
  }, [client, fetchImpl, snapshot.theme?.name, t, themeId])

  const handleConfirmDiscard = useCallback(async () => {
    setConfirmDiscardOpen(false)
    setBusyFooter(true)
    try {
      await store.discard()
      pendingCssHashRef.current = null
      if (mountedRef.current) {
        setLiveMessage(t('themeEditor.status.discardedSuccess'))
      }
    } catch {
      // Error status is reflected in snapshot
    } finally {
      if (mountedRef.current) {
        setBusyFooter(false)
        discardBtnRef.current?.focus()
      }
    }
  }, [store, t])

  const handleCloseKeepDraft = useCallback(async () => {
    setConfirmCloseOpen(false)
    try {
      await store.flush()
    } catch {
      // M2: Never close and silently drop edits when saving the draft fails
      if (mountedRef.current) {
        setLiveMessage(t('themeEditor.status.closeKeepDraftFailed'))
        closeBtnRef.current?.focus()
      }
      return
    }
    if (mountedRef.current) {
      finishClose()
    }
  }, [finishClose, store, t])

  const handleSaveAndClose = useCallback(async () => {
    setConfirmCloseOpen(false)
    const outcome = await handlePublish()
    if (outcome === 'published' && !store.getSnapshot().dirty && mountedRef.current) {
      finishClose()
    }
  }, [finishClose, handlePublish, store])

  function startRename() {
    if (!snapshot.theme) return
    setRenameDraft(snapshot.theme.name)
    setRenameInvalid(false)
    setRenaming(true)
    requestAnimationFrame(() => renameInputRef.current?.focus())
  }

  function submitRename() {
    const trimmed = renameDraft.trim()
    if (!isValidThemeName(trimmed)) {
      setRenameInvalid(true)
      return
    }
    store.update((doc) => ({ ...doc, name: trimmed }))
    setRenaming(false)
    setRenameInvalid(false)
  }

  function handleTabKeyDown(event: ReactKeyboardEvent<HTMLButtonElement>, currentIndex: number) {
    let nextIndex: number | null = null
    if (event.key === 'ArrowRight') {
      nextIndex = (currentIndex + 1) % THEME_EDITOR_TABS.length
    } else if (event.key === 'ArrowLeft') {
      nextIndex = (currentIndex - 1 + THEME_EDITOR_TABS.length) % THEME_EDITOR_TABS.length
    } else if (event.key === 'Home') {
      nextIndex = 0
    } else if (event.key === 'End') {
      nextIndex = THEME_EDITOR_TABS.length - 1
    }
    if (nextIndex !== null) {
      event.preventDefault()
      const nextTab = THEME_EDITOR_TABS[nextIndex]
      setActiveTab(nextTab)
      focusThemeEditor({ tab: nextTab })
      tabRefs.current[nextTab]?.focus()
    }
  }

  function handleDialogKeyDown(
    event: ReactKeyboardEvent<HTMLDivElement>,
    closeFn: () => void,
    returnFocusEl: HTMLElement | null,
  ) {
    if (event.key === 'Escape') {
      event.preventDefault()
      event.stopPropagation()
      closeFn()
      returnFocusEl?.focus()
    }
  }

  const isAppliedGeneral = runtimeSnapshot.active?.refs.general === `custom:${themeId}`
  const useThemeLayoutEnabled = runtimeSnapshot.active?.use_theme_layout ?? true
  const previewError = runtimeSnapshot.previewError

  const statusText = useMemo(() => {
    if (snapshot.status === 'loading') return t('themeEditor.loading')
    if (snapshot.status === 'saving') return t('themeEditor.status.saving')
    if (snapshot.status === 'conflict') return t('themeEditor.status.conflict')
    if (snapshot.status === 'error') {
      if (snapshot.errorCode === 'theme_deleted') return t('themeEditor.status.deleted')
      if (snapshot.errorCode === 'theme_locked') return t('themeEditor.status.locked')
      if (snapshot.errorCode === 'draft_corrupted') return t('themeEditor.status.draftCorrupted')
      if (snapshot.errorCode === 'network_error') return t('themeEditor.status.networkError')
      return t('themeEditor.status.saveFailed')
    }
    if (snapshot.dirty) return t('themeEditor.status.draftSaved')
    return t('themeEditor.status.published')
  }, [snapshot.dirty, snapshot.errorCode, snapshot.status, t])

  const visibleLiveMessage =
    snapshot.status === 'saving' || snapshot.status === 'conflict' ? '' : liveMessage

  return (
    <>
      <ThemeInspector
        active={inspectorActive && !suppressedByDialog}
        onPick={(part) => {
          setInspectorActive(false)
          if (isPartName(part)) {
            setSelectedPart(part)
          }
          setActiveTab('parts')
          focusThemeEditor({ tab: 'parts', part })
        }}
        onCancel={() => setInspectorActive(false)}
      />

      <aside
        ref={panelRef}
        className={`theme-editor-panel${suppressedByDialog ? ' is-suppressed' : ''}`}
        aria-label={t('themeEditor.panelLabel')}
        aria-labelledby={headingId}
        aria-hidden={suppressedByDialog || undefined}
        tabIndex={-1}
        data-theme-editor=""
        data-testid="theme-editor-panel"
        data-theme-id={themeId}
      >
        <header className="theme-editor__header">
          <div className="theme-editor__header-top">
            <div className="theme-editor__title-wrap">
              {renaming ? (
                <div className="theme-editor__rename-form">
                  <input
                    ref={renameInputRef}
                    type="text"
                    className="theme-editor__text-input"
                    value={renameDraft}
                    maxLength={60}
                    aria-label={t('themeEditor.rename.label')}
                    placeholder={t('themeEditor.rename.placeholder')}
                    data-testid="theme-editor-rename-input"
                    onChange={(e) => {
                      setRenameDraft(e.target.value)
                      setRenameInvalid(false)
                    }}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault()
                        submitRename()
                      } else if (e.key === 'Escape') {
                        e.preventDefault()
                        e.stopPropagation()
                        setRenaming(false)
                      }
                    }}
                  />
                  <button
                    type="button"
                    className="button button--primary theme-editor__compact-btn"
                    data-testid="theme-editor-rename-confirm"
                    onClick={submitRename}
                  >
                    {t('themeEditor.actions.renameSave')}
                  </button>
                  <button
                    type="button"
                    className="button button--quiet theme-editor__compact-btn"
                    onClick={() => setRenaming(false)}
                  >
                    {t('themeEditor.actions.renameCancel')}
                  </button>
                  {renameInvalid && (
                    <span className="theme-editor__error-inline" role="alert">
                      {t('themeEditor.rename.invalid')}
                    </span>
                  )}
                </div>
              ) : (
                <div className="theme-editor__title-line">
                  <h2 id={headingId} className="theme-editor__title" data-testid="theme-editor-title">
                    {snapshot.theme?.name ?? t('themeEditor.title')}
                  </h2>
                  {snapshot.theme && (
                    <button
                      type="button"
                      className="onboarding-link-btn theme-editor__mini-link"
                      data-testid="theme-editor-rename-btn"
                      onClick={startRename}
                    >
                      {t('themeEditor.actions.rename')}
                    </button>
                  )}
                </div>
              )}

              <p
                className="theme-editor__status-line"
                role="status"
                aria-live="polite"
                data-testid="theme-editor-status"
              >
                {visibleLiveMessage || statusText}
              </p>
            </div>

            <button
              ref={closeBtnRef}
              type="button"
              className="icon-button theme-editor__close-btn"
              aria-label={t('themeEditor.actions.close')}
              title={t('themeEditor.actions.close')}
              data-testid="theme-editor-close"
              onClick={handleCloseClick}
            >
              <span aria-hidden="true">×</span>
            </button>
          </div>

          <div className="theme-editor__toolbar">
            <button
              type="button"
              className="button button--quiet theme-editor__compact-btn"
              disabled={!snapshot.canUndo || busyFooter}
              data-testid="theme-editor-undo"
              onClick={() => store.undo()}
            >
              {t('themeEditor.actions.undo')}
            </button>
            <button
              type="button"
              className="button button--quiet theme-editor__compact-btn"
              disabled={!snapshot.canRedo || busyFooter}
              data-testid="theme-editor-redo"
              onClick={() => store.redo()}
            >
              {t('themeEditor.actions.redo')}
            </button>
            <button
              type="button"
              className={`button button--quiet theme-editor__compact-btn${inspectorActive ? ' is-active' : ''}`}
              aria-pressed={inspectorActive}
              disabled={!snapshot.theme}
              data-testid="theme-editor-inspector-btn"
              onClick={() => setInspectorActive((v) => !v)}
            >
              {inspectorActive
                ? t('themeEditor.actions.pickingInApp')
                : t('themeEditor.actions.pickInApp')}
            </button>
            <button
              type="button"
              className="button button--quiet theme-editor__compact-btn"
              disabled={!snapshot.theme || busyFooter}
              data-testid="theme-editor-export"
              onClick={() => void handleExport()}
            >
              {t('themeEditor.actions.export')}
            </button>
          </div>

          {snapshot.status === 'conflict' && (
            <div className="theme-editor__banner is-warn" role="alert" data-testid="theme-editor-conflict-banner">
              <p>{t('themeEditor.status.conflict')}</p>
              <div className="theme-editor__row-gap">
                <button
                  type="button"
                  className="button button--quiet theme-editor__compact-btn"
                  data-testid="theme-editor-conflict-reload"
                  onClick={() => void store.reloadFromServer()}
                >
                  {t('themeEditor.actions.reloadFromServer')}
                </button>
                <button
                  type="button"
                  className="button button--primary theme-editor__compact-btn"
                  data-testid="theme-editor-conflict-overwrite"
                  onClick={() => void store.overwriteConflict().catch(() => {})}
                >
                  {t('themeEditor.actions.overwriteMine')}
                </button>
              </div>
            </div>
          )}

          {snapshot.status === 'error' && (
            <div className="theme-editor__banner is-danger" role="alert" data-testid="theme-editor-error-banner">
              <p>{statusText}</p>
              {snapshot.errorCode === 'draft_corrupted' ? (
                <div className="theme-editor__row-gap">
                  <button
                    type="button"
                    className="button button--primary theme-editor__compact-btn"
                    data-testid="theme-editor-discard-corrupted"
                    onClick={() => void handleConfirmDiscard()}
                  >
                    {t('themeEditor.actions.discard')}
                  </button>
                </div>
              ) : snapshot.errorCode !== 'theme_deleted' ? (
                <button
                  type="button"
                  className="button button--quiet theme-editor__compact-btn"
                  data-testid="theme-editor-retry"
                  onClick={() => {
                    if (!snapshot.theme) {
                      void store.reloadFromServer()
                    } else {
                      void store.retrySave().catch(() => {})
                    }
                  }}
                >
                  {t('themeEditor.actions.retry')}
                </button>
              ) : (
                <button
                  type="button"
                  className="button button--quiet theme-editor__compact-btn"
                  onClick={finishClose}
                >
                  {t('themeEditor.actions.close')}
                </button>
              )}
            </div>
          )}

          {previewError && (
            <div className="theme-editor__banner is-danger" role="alert" data-testid="theme-editor-preview-error">
              <p>
                {previewError.path
                  ? t('themeEditor.status.compileError', {
                      path: previewError.path,
                      message: previewError.message,
                    })
                  : t('themeEditor.status.compileErrorNoPath', {
                      message: previewError.message,
                    })}
              </p>
            </div>
          )}

          <div
            className="theme-editor__tablist"
            role="tablist"
            aria-label={t('themeEditor.tabs.label')}
          >
            {THEME_EDITOR_TABS.map((tab, idx) => {
              const selected = activeTab === tab
              return (
                <button
                  key={tab}
                  ref={(el) => {
                    tabRefs.current[tab] = el
                  }}
                  id={`${tabIdPrefix}-tab-${tab}`}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  aria-controls={`${tabIdPrefix}-panel-${tab}`}
                  tabIndex={selected ? 0 : -1}
                  className={`hub-page__tab theme-editor__tab${selected ? ' is-active' : ''}`}
                  data-testid={`theme-editor-tab-${tab}`}
                  onClick={() => {
                    setActiveTab(tab)
                    focusThemeEditor({ tab })
                  }}
                  onKeyDown={(e) => handleTabKeyDown(e, idx)}
                >
                  {t(TAB_LABEL_KEYS[tab])}
                </button>
              )
            })}
          </div>
        </header>

        <div className="theme-editor__body">
          {snapshot.status === 'loading' && !snapshot.theme ? (
            <p className="theme-editor__loading" role="status">
              {t('themeEditor.loading')}
            </p>
          ) : snapshot.theme ? (
            <>
              <div
                id={`${tabIdPrefix}-panel-${activeTab}`}
                role="tabpanel"
                aria-labelledby={`${tabIdPrefix}-tab-${activeTab}`}
                className="theme-editor__tabpanel"
              >
                {activeTab === 'colors' && (
                  <ThemeColorsTab
                    store={store}
                    theme={snapshot.theme}
                    variant={effectiveVariant}
                    onChangeVariant={setVariantChoice}
                  />
                )}
                {activeTab === 'parts' && (
                  <ThemePartsTab
                    store={store}
                    theme={snapshot.theme}
                    assets={snapshot.assets}
                    variant={effectiveVariant}
                    selectedPart={selectedPart}
                    inspectorActive={inspectorActive}
                    onSelectPart={setSelectedPart}
                    onToggleInspector={() => setInspectorActive((v) => !v)}
                  />
                )}
                {activeTab === 'images' && (
                  <ThemeImagesTab
                    store={store}
                    snapshot={snapshot}
                    variant={effectiveVariant}
                    focusSlot={target.image}
                  />
                )}
                {activeTab === 'fonts' && (
                  <ThemeFontsTab
                    store={store}
                    theme={snapshot.theme}
                    assets={snapshot.assets}
                  />
                )}
                {activeTab === 'layout' && (
                  <ThemeLayoutTab
                    store={store}
                    theme={snapshot.theme}
                    useThemeLayoutEnabled={useThemeLayoutEnabled}
                  />
                )}
                {activeTab === 'css' && (
                  <ThemeCssTab
                    store={store}
                    snapshot={snapshot}
                    client={client}
                    onReviewDismissed={(cssSha256) => dismissedCssHashesRef.current.add(cssSha256)}
                  />
                )}
              </div>

              <ThemeContrastPanel
                store={store}
                theme={snapshot.theme}
                assets={snapshot.assets}
                variant={effectiveVariant}
              />

              <ThemeStatesPreview />
            </>
          ) : null}
        </div>

        <footer className="theme-editor__footer">
          <div className="theme-editor__footer-left">
            <button
              ref={discardBtnRef}
              type="button"
              className="button button--quiet theme-editor__compact-btn"
              disabled={!snapshot.dirty || busyFooter}
              data-testid="theme-editor-discard"
              onClick={() => setConfirmDiscardOpen(true)}
            >
              {t('themeEditor.actions.discard')}
            </button>
          </div>

          <div className="theme-editor__footer-right">
            {!isAppliedGeneral ? (
              <button
                type="button"
                className="button button--secondary theme-editor__compact-btn"
                disabled={!snapshot.theme || busyFooter || runtimeSnapshot.safeMode}
                data-testid="theme-editor-apply"
                onClick={() => void handleApply()}
              >
                {t('themeEditor.actions.apply')}
              </button>
            ) : (
              <span className="status-label status-label--success" data-testid="theme-editor-applied-badge">
                {t('themeEditor.actions.applied')}
              </span>
            )}

            <button
              type="button"
              className="button button--primary theme-editor__compact-btn"
              disabled={
                !snapshot.theme ||
                busyFooter ||
                snapshot.status === 'conflict' ||
                snapshot.errorCode === 'theme_deleted'
              }
              data-testid="theme-editor-save"
              onClick={() => void handlePublish()}
            >
              {publishing
                ? t('themeEditor.actions.saving')
                : t('themeEditor.actions.save')}
            </button>
          </div>
        </footer>

        {confirmDiscardOpen && (
          <div
            className="theme-editor__dialog-backdrop"
            onKeyDown={(e) =>
              handleDialogKeyDown(e, () => setConfirmDiscardOpen(false), discardBtnRef.current)
            }
          >
            <div
              ref={discardDialogRef}
              className="theme-editor__dialog"
              role="alertdialog"
              aria-modal="true"
              aria-labelledby="theme-editor-discard-title"
              data-testid="theme-editor-discard-dialog"
            >
              <h3 id="theme-editor-discard-title">{t('themeEditor.dialogs.discard.title')}</h3>
              <p>{t('themeEditor.dialogs.discard.body')}</p>
              <div className="theme-editor__row-gap">
                <button
                  type="button"
                  className="button button--quiet theme-editor__compact-btn"
                  autoFocus
                  onClick={() => {
                    setConfirmDiscardOpen(false)
                    discardBtnRef.current?.focus()
                  }}
                >
                  {t('themeEditor.dialogs.discard.cancel')}
                </button>
                <button
                  type="button"
                  className="button button--primary theme-editor__compact-btn"
                  data-testid="theme-editor-discard-confirm"
                  onClick={() => void handleConfirmDiscard()}
                >
                  {t('themeEditor.dialogs.discard.confirm')}
                </button>
              </div>
            </div>
          </div>
        )}

        {confirmCloseOpen && (
          <div
            className="theme-editor__dialog-backdrop"
            onKeyDown={(e) =>
              handleDialogKeyDown(e, () => setConfirmCloseOpen(false), closeBtnRef.current)
            }
          >
            <div
              ref={closeDialogRef}
              className="theme-editor__dialog"
              role="alertdialog"
              aria-modal="true"
              aria-labelledby="theme-editor-close-title"
              data-testid="theme-editor-close-dialog"
            >
              <h3 id="theme-editor-close-title">{t('themeEditor.dialogs.closeUnsaved.title')}</h3>
              <p>{t('themeEditor.dialogs.closeUnsaved.body')}</p>
              <div className="theme-editor__dialog-actions">
                <button
                  type="button"
                  className="button button--quiet theme-editor__compact-btn"
                  autoFocus
                  onClick={() => {
                    setConfirmCloseOpen(false)
                    closeBtnRef.current?.focus()
                  }}
                >
                  {t('themeEditor.dialogs.closeUnsaved.cancel')}
                </button>
                <button
                  type="button"
                  className="button button--secondary theme-editor__compact-btn"
                  data-testid="theme-editor-close-keep-draft"
                  onClick={() => void handleCloseKeepDraft()}
                >
                  {t('themeEditor.dialogs.closeUnsaved.closeKeepDraft')}
                </button>
                <button
                  type="button"
                  className="button button--primary theme-editor__compact-btn"
                  data-testid="theme-editor-close-save"
                  onClick={() => void handleSaveAndClose()}
                >
                  {t('themeEditor.dialogs.closeUnsaved.saveAndClose')}
                </button>
              </div>
            </div>
          </div>
        )}
      </aside>
      {cssApprovalOpen && (
        <ThemeCssApprovalDialog
          client={client}
          themeId={themeId}
          themeName={snapshot.theme?.name ?? themeId}
          onClose={() => {
            if (pendingCssHashRef.current !== null) {
              dismissedCssHashesRef.current.add(pendingCssHashRef.current)
              pendingCssHashRef.current = null
            }
            setCssApprovalOpenThemeId(null)
          }}
          onApproved={() => {
            pendingCssHashRef.current = null
            setCssApprovalOpenThemeId(null)
            setLiveMessage(t('themeEditor.status.publishedSuccess'))
          }}
        />
      )}
    </>
  )
}
