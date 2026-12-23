import { useEffect, useMemo, useRef, useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import {
  getTheme,
  getThemeDraft,
  publishThemeDraft,
  updateActiveThemes,
  type ThemeDetail,
} from '../../api/themes'
import { useI18n } from '../../i18n'
import { openThemeEditor, themeEditorOpenStore, type ThemePreview } from '../themes/editor/contract'
import type { ThemeScope } from '../themes/engine/types'
import { ThemeThumbnail } from '../themes/gallery/ThemeThumbnail'
import '../themes/gallery/gallery.css'
import { themeRuntimeStore, type ThemeRuntimeStore } from '../themes/runtime/store'
import type { ConversationActivityEvent, ThemeProposalInfo } from './activityTypes'
import './ThemeProposalCard.css'

type NonGeneralScope = Exclude<ThemeScope, 'general'>

type PreviewOwnershipEntry = {
  readonly ownerId: symbol
  readonly preview: ThemePreview
  readonly onSuperseded: () => void
  readonly restorablePreview: ThemePreview | null
}

const previewOwnersByStore = new WeakMap<ThemeRuntimeStore, PreviewOwnershipEntry>()

function isStoreHoldingPreview(store: ThemeRuntimeStore, preview: ThemePreview): boolean {
  return store.getSnapshot().previewActive && store.getPreview() === preview
}

function getOpenEditorPreview(store: ThemeRuntimeStore): ThemePreview | null {
  const current = store.getPreview()
  if (!current) return null
  const openEditor = themeEditorOpenStore.getSnapshot()
  if (!openEditor || openEditor.themeId !== current.themeId) {
    return null
  }
  return current
}

function claimOwnedPreview(
  store: ThemeRuntimeStore,
  ownerId: symbol,
  preview: ThemePreview,
  onSuperseded: () => void,
): boolean {
  const previous = previewOwnersByStore.get(store)
  let restorablePreview: ThemePreview | null
  if (previous) {
    restorablePreview = previous.restorablePreview
    if (previous.ownerId !== ownerId) {
      previewOwnersByStore.delete(store)
      previous.onSuperseded()
    }
  } else {
    restorablePreview = getOpenEditorPreview(store)
  }
  store.setPreview(preview)
  if (isStoreHoldingPreview(store, preview)) {
    previewOwnersByStore.set(store, { ownerId, preview, onSuperseded, restorablePreview })
    return true
  }
  return false
}

function releaseOwnedPreview(
  store: ThemeRuntimeStore,
  ownerId: symbol,
  preview: ThemePreview | null,
): void {
  const entry = previewOwnersByStore.get(store)
  if (!entry || entry.ownerId !== ownerId) {
    return
  }
  previewOwnersByStore.delete(store)
  if (preview && isStoreHoldingPreview(store, preview)) {
    const openEditor = themeEditorOpenStore.getSnapshot()
    if (
      entry.restorablePreview &&
      openEditor &&
      openEditor.themeId === entry.restorablePreview.themeId
    ) {
      store.setPreview(entry.restorablePreview)
    } else {
      store.setPreview(null)
    }
  }
}

export function extractThemeProposalInfo(
  event: ConversationActivityEvent,
): ThemeProposalInfo | null {
  if (event.themeProposal) return event.themeProposal
  const rawPayload =
    event.payload && typeof event.payload === 'object'
      ? (event.payload as Record<string, unknown>)
      : null
  const raw =
    rawPayload && rawPayload.theme_proposal && typeof rawPayload.theme_proposal === 'object'
      ? (rawPayload.theme_proposal as Record<string, unknown>)
      : null
  if (!raw || typeof raw.theme_id !== 'string' || !raw.theme_id.trim()) return null
  if (typeof raw.name !== 'string' || !raw.name.trim()) return null
  if (typeof raw.etag !== 'string' || !raw.etag.trim()) return null

  const preview: ThemeProposalInfo['preview'] = {}
  if (raw.preview && typeof raw.preview === 'object' && !Array.isArray(raw.preview)) {
    const p = raw.preview as Record<string, unknown>
    for (const v of ['dark', 'light'] as const) {
      const entry = p[v]
      if (entry && typeof entry === 'object' && !Array.isArray(entry)) {
        const pal = entry as Record<string, unknown>
        if (
          typeof pal.background === 'string' &&
          typeof pal.surface === 'string' &&
          typeof pal.text === 'string' &&
          typeof pal.accent === 'string'
        ) {
          preview[v] = {
            background: pal.background,
            surface: pal.surface,
            text: pal.text,
            accent: pal.accent,
          }
        }
      }
    }
  }

  return {
    theme_id: raw.theme_id,
    ref: typeof raw.ref === 'string' && raw.ref.trim() ? raw.ref : `custom:${raw.theme_id}`,
    name: raw.name,
    description: typeof raw.description === 'string' ? raw.description : '',
    action: raw.action === 'updated' ? 'updated' : 'created',
    etag: raw.etag,
    base_etag: typeof raw.base_etag === 'string' && raw.base_etag.trim() ? raw.base_etag : raw.etag,
    has_draft: raw.has_draft === true,
    draft_origin:
      raw.draft_origin === 'agent' ? 'agent' : raw.draft_origin === 'user' ? 'user' : null,
    has_pending_css: raw.has_pending_css === true,
    variants: Array.isArray(raw.variants)
      ? raw.variants.filter((v): v is 'dark' | 'light' => v === 'dark' || v === 'light')
      : [],
    preview,
  }
}

function isNotFoundError(error: unknown): boolean {
  if (error instanceof ApiError) {
    return error.status === 404 || error.code === 'theme_not_found'
  }
  return false
}

function isConflictError(error: unknown): boolean {
  if (error instanceof ApiError) {
    return error.status === 409 || error.code === 'theme_conflict'
  }
  return false
}

function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'AbortError'
}

type ApplyEvaluation = {
  readonly canApply: boolean
  readonly shouldPublishDraft: boolean
  readonly changedLater: boolean
}

function evaluateApplyState(detail: ThemeDetail, proposal: ThemeProposalInfo): ApplyEvaluation {
  const draftInfo = detail.draft && 'etag' in detail.draft ? detail.draft : null

  if (proposal.has_draft) {
    // Only publish the exact draft that THIS card proposed (never a user draft or a different ETag)
    if (
      detail.has_draft &&
      draftInfo &&
      draftInfo.etag === proposal.etag &&
      draftInfo.origin !== 'user' &&
      (!proposal.draft_origin || draftInfo.origin === proposal.draft_origin)
    ) {
      return { canApply: true, shouldPublishDraft: true, changedLater: false }
    }
    // If this card's draft was already published and the published version matches this card's ETag,
    // applying the published theme directly is still valid (without calling draft/publish)
    if (!detail.has_draft && detail.etag === proposal.etag) {
      return { canApply: true, shouldPublishDraft: false, changedLater: false }
    }
    return { canApply: false, shouldPublishDraft: false, changedLater: true }
  }

  // Created-theme card: NEVER publish any draft. Applying the published version remains allowed
  // only when the published ETag still matches this card exactly.
  if (detail.etag === proposal.etag) {
    return { canApply: true, shouldPublishDraft: false, changedLater: detail.has_draft }
  }
  return { canApply: false, shouldPublishDraft: false, changedLater: true }
}

function isNonGeneralScope(scope: ThemeScope): scope is NonGeneralScope {
  return scope === 'chat' || scope === 'code' || scope === 'pulse'
}

export interface ThemeProposalCardProps {
  proposal: ThemeProposalInfo
  client?: ApiClient
  runtimeStore?: ThemeRuntimeStore
  onOpenEditor?: (themeId: string) => void
}

export function ThemeProposalCard(props: ThemeProposalCardProps) {
  return (
    <ThemeProposalCardInner
      key={`${props.proposal.theme_id}:${props.proposal.etag}`}
      {...props}
    />
  )
}

function ThemeProposalCardInner({
  proposal,
  client,
  runtimeStore = themeRuntimeStore,
  onOpenEditor,
}: ThemeProposalCardProps) {
  const { t } = useI18n()
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])

  const [detail, setDetail] = useState<ThemeDetail | null>(null)
  const [deleted, setDeleted] = useState(false)
  const [changedLater, setChangedLater] = useState(false)
  const [applyBlocked, setApplyBlocked] = useState(false)
  const [hasPendingCss, setHasPendingCss] = useState(proposal.has_pending_css)
  const [previewing, setPreviewing] = useState(false)
  const [loadingPreview, setLoadingPreview] = useState(false)
  const [applying, setApplying] = useState(false)
  const [applyingScope, setApplyingScope] = useState(false)
  const [applied, setApplied] = useState(false)
  const [scopeOverride, setScopeOverride] = useState<NonGeneralScope | null>(null)
  const [error, setError] = useState<string | null>(null)

  const ownerIdRef = useRef<symbol>(Symbol('theme-proposal-card'))
  const activePreviewRef = useRef<ThemePreview | null>(null)
  const mountedRef = useRef(true)
  const previewReqIdRef = useRef(0)
  const previewAbortRef = useRef<AbortController | null>(null)
  const appliedByThisCardRef = useRef(false)
  const runtimeStoreRef = useRef(runtimeStore)

  useEffect(() => {
    runtimeStoreRef.current = runtimeStore
  }, [runtimeStore])

  // Track mount lifetime and release ONLY our own preview on unmount; also cancel any in-flight preview fetch
  useEffect(() => {
    mountedRef.current = true
    const ownerId = ownerIdRef.current
    return () => {
      mountedRef.current = false
      previewReqIdRef.current += 1
      previewAbortRef.current?.abort()
      previewAbortRef.current = null
      const owned = activePreviewRef.current
      activePreviewRef.current = null
      if (owned) {
        releaseOwnedPreview(runtimeStoreRef.current, ownerId, owned)
      }
    }
  }, [])

  // Subscribe to runtimeStore so if the editor, another card, logout, or safe-mode replaces/clears the preview,
  // this card immediately stops claiming ownership without clearing someone else's preview.
  useEffect(() => {
    const ownerId = ownerIdRef.current
    return runtimeStore.subscribe(() => {
      const owned = activePreviewRef.current
      if (!owned) return
      const currentEntry = previewOwnersByStore.get(runtimeStore)
      const stillMine =
        currentEntry?.ownerId === ownerId && isStoreHoldingPreview(runtimeStore, owned)
      if (!stillMine) {
        if (currentEntry?.ownerId === ownerId) {
          previewOwnersByStore.delete(runtimeStore)
        }
        activePreviewRef.current = null
        if (mountedRef.current) {
          setPreviewing(false)
        }
      }
    })
  }, [runtimeStore])

  // Read-only freshness check (never mutates app state or applies anything)
  useEffect(() => {
    const controller = new AbortController()
    let active = true

    getTheme(apiClient, proposal.theme_id, controller.signal)
      .then((fetched) => {
        if (!active || controller.signal.aborted || !mountedRef.current) return
        setDetail(fetched)
        setDeleted(false)
        if (fetched.css === 'pending') {
          setHasPendingCss(true)
        }
        if (!appliedByThisCardRef.current) {
          const evalState = evaluateApplyState(fetched, proposal)
          setChangedLater(evalState.changedLater)
          setApplyBlocked(!evalState.canApply)
        }
      })
      .catch((caught: unknown) => {
        if (!active || controller.signal.aborted || !mountedRef.current) return
        if (isNotFoundError(caught)) {
          setDeleted(true)
          const owned = activePreviewRef.current
          activePreviewRef.current = null
          if (owned) {
            releaseOwnedPreview(runtimeStoreRef.current, ownerIdRef.current, owned)
            setPreviewing(false)
          }
        }
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [apiClient, proposal])

  function cancelInFlightPreview(): void {
    previewReqIdRef.current += 1
    previewAbortRef.current?.abort()
    previewAbortRef.current = null
    if (mountedRef.current) {
      setLoadingPreview(false)
    }
  }

  function clearMyPreview(): void {
    const owned = activePreviewRef.current
    activePreviewRef.current = null
    if (owned) {
      releaseOwnedPreview(runtimeStoreRef.current, ownerIdRef.current, owned)
    }
    if (mountedRef.current) {
      setPreviewing(false)
    }
  }

  async function handleTogglePreview() {
    if (deleted || loadingPreview || applying) return
    setError(null)

    if (previewing) {
      cancelInFlightPreview()
      clearMyPreview()
      return
    }

    const reqId = ++previewReqIdRef.current
    previewAbortRef.current?.abort()
    const controller = new AbortController()
    previewAbortRef.current = controller
    setLoadingPreview(true)

    try {
      const shouldLoadDraft = proposal.has_draft
      let previewTheme = detail?.theme ?? null
      let previewAssets = detail?.assets ?? {}

      if (shouldLoadDraft) {
        try {
          const draft = await getThemeDraft(apiClient, proposal.theme_id, controller.signal)
          if (!mountedRef.current || previewReqIdRef.current !== reqId) return
          previewTheme = draft.theme
          previewAssets = draft.assets
          if (draft.etag !== proposal.etag && !appliedByThisCardRef.current) {
            setChangedLater(true)
            if (proposal.has_draft) {
              setApplyBlocked(true)
            }
          }
        } catch (draftError) {
          if (!mountedRef.current || previewReqIdRef.current !== reqId || isAbortError(draftError)) {
            return
          }
          if (isNotFoundError(draftError)) {
            const fresh = await getTheme(apiClient, proposal.theme_id, controller.signal)
            if (!mountedRef.current || previewReqIdRef.current !== reqId) return
            setDetail(fresh)
            previewTheme = fresh.theme
            previewAssets = fresh.assets
            if (!appliedByThisCardRef.current) {
              const evalState = evaluateApplyState(fresh, proposal)
              setChangedLater(evalState.changedLater)
              setApplyBlocked(!evalState.canApply)
            }
          } else {
            throw draftError
          }
        }
      } else {
        const fresh = await getTheme(apiClient, proposal.theme_id, controller.signal)
        if (!mountedRef.current || previewReqIdRef.current !== reqId) return
        setDetail(fresh)
        previewTheme = fresh.theme
        previewAssets = fresh.assets
        if (fresh.css === 'pending') {
          setHasPendingCss(true)
        }
        if (!appliedByThisCardRef.current) {
          const evalState = evaluateApplyState(fresh, proposal)
          setChangedLater(evalState.changedLater)
          setApplyBlocked(!evalState.canApply)
        }
      }

      if (!mountedRef.current || previewReqIdRef.current !== reqId) return
      if (!previewTheme) {
        setError(t('themeProposal.errors.loadFailed'))
        return
      }

      const nextPreview: ThemePreview = {
        themeId: proposal.theme_id,
        theme: previewTheme,
        assets: previewAssets,
      }
      const claimed = claimOwnedPreview(runtimeStore, ownerIdRef.current, nextPreview, () => {
        activePreviewRef.current = null
        if (mountedRef.current) {
          setPreviewing(false)
        }
      })
      if (!mountedRef.current || previewReqIdRef.current !== reqId) {
        if (claimed) {
          releaseOwnedPreview(runtimeStore, ownerIdRef.current, nextPreview)
        }
        return
      }
      if (claimed) {
        activePreviewRef.current = nextPreview
        setPreviewing(true)
      }
    } catch (caught) {
      if (!mountedRef.current || previewReqIdRef.current !== reqId || isAbortError(caught)) {
        return
      }
      if (isNotFoundError(caught)) {
        setDeleted(true)
        clearMyPreview()
      } else {
        setError(t('themeProposal.errors.loadFailed'))
      }
    } finally {
      if (previewAbortRef.current === controller) {
        previewAbortRef.current = null
      }
      if (mountedRef.current && previewReqIdRef.current === reqId) {
        setLoadingPreview(false)
      }
    }
  }

  async function handleApply() {
    if (deleted || applying || applyBlocked) return
    cancelInFlightPreview()
    setError(null)
    setApplying(true)
    try {
      // Always fetch fresh state before deciding whether to publish a draft or apply published
      const currentDetail = await getTheme(apiClient, proposal.theme_id)
      if (!mountedRef.current) return
      setDetail(currentDetail)

      const evalState = evaluateApplyState(currentDetail, proposal)
      if (!evalState.canApply) {
        setChangedLater(true)
        setApplyBlocked(true)
        return
      }

      let finalDetail = currentDetail
      let keepChangedLater = evalState.changedLater

      if (evalState.shouldPublishDraft) {
        try {
          finalDetail = await publishThemeDraft(apiClient, proposal.theme_id, proposal.etag)
          if (!mountedRef.current) return
          setDetail(finalDetail)
        } catch (publishErr) {
          if (!mountedRef.current) return
          if (isNotFoundError(publishErr)) {
            // Re-fetch theme to distinguish "draft already published/discarded" from "theme deleted"
            const refetched = await getTheme(apiClient, proposal.theme_id)
            if (!mountedRef.current) return
            setDetail(refetched)
            const recheck = evaluateApplyState(refetched, proposal)
            if (!recheck.canApply || recheck.shouldPublishDraft) {
              setChangedLater(true)
              setApplyBlocked(true)
              return
            }
            finalDetail = refetched
            keepChangedLater = recheck.changedLater
          } else if (isConflictError(publishErr)) {
            setChangedLater(true)
            setApplyBlocked(true)
            return
          } else {
            throw publishErr
          }
        }
      }

      if (finalDetail.css === 'pending') {
        setHasPendingCss(true)
      }

      const themeRef = `custom:${proposal.theme_id}`
      const activeResponse = await updateActiveThemes(apiClient, {
        refs: { general: themeRef },
      })
      if (!mountedRef.current) return
      runtimeStore.syncFromServer(activeResponse)

      clearMyPreview()
      appliedByThisCardRef.current = true
      setApplied(true)
      setApplyBlocked(false)
      setChangedLater(keepChangedLater)

      const currentScope = runtimeStore.getSnapshot().scope
      if (isNonGeneralScope(currentScope)) {
        const modeRef = activeResponse.refs[currentScope]
        if (modeRef !== null && modeRef !== themeRef) {
          setScopeOverride(currentScope)
        } else {
          setScopeOverride(null)
        }
      } else {
        setScopeOverride(null)
      }
    } catch (caught) {
      if (!mountedRef.current) return
      if (isNotFoundError(caught)) {
        setDeleted(true)
        clearMyPreview()
      } else if (isConflictError(caught)) {
        setChangedLater(true)
        setApplyBlocked(true)
      } else {
        setError(t('themeProposal.errors.applyFailed'))
      }
    } finally {
      if (mountedRef.current) {
        setApplying(false)
      }
    }
  }

  async function handleApplyCurrentScope() {
    if (deleted || !scopeOverride || applyingScope) return
    setError(null)
    setApplyingScope(true)
    try {
      const themeRef = `custom:${proposal.theme_id}`
      const activeResponse = await updateActiveThemes(apiClient, {
        refs: { [scopeOverride]: themeRef },
      })
      if (!mountedRef.current) return
      runtimeStore.syncFromServer(activeResponse)
      setScopeOverride(null)
    } catch (caught) {
      if (!mountedRef.current) return
      if (isNotFoundError(caught)) {
        setDeleted(true)
        setScopeOverride(null)
        clearMyPreview()
      } else {
        setError(t('themeProposal.errors.applyFailed'))
      }
    } finally {
      if (mountedRef.current) {
        setApplyingScope(false)
      }
    }
  }

  function handleEdit() {
    if (deleted) return
    cancelInFlightPreview()
    clearMyPreview()
    if (onOpenEditor) {
      onOpenEditor(proposal.theme_id)
    } else {
      openThemeEditor(proposal.theme_id)
    }
  }

  const cardClassName = [
    'theme-proposal-card',
    previewing ? 'is-previewing' : '',
    deleted ? 'is-deleted' : '',
  ]
    .filter(Boolean)
    .join(' ')

  const scopeLabel = scopeOverride ? t(`themeProposal.scopes.${scopeOverride}`) : ''

  return (
    <section
      className={cardClassName}
      data-testid="theme-proposal-card"
      data-theme-id={proposal.theme_id}
      aria-label={t('themeProposal.aria.card', { name: proposal.name })}
    >
      <div className="theme-proposal-card__main">
        <div className="theme-proposal-card__thumb">
          <ThemeThumbnail preview={proposal.preview} damaged={deleted} />
        </div>

        <div className="theme-proposal-card__info">
          <div className="theme-proposal-card__head">
            <h4 className="theme-proposal-card__name" data-testid="theme-proposal-name">
              {proposal.name}
            </h4>
            <span
              className={`theme-proposal-card__badge${applied ? ' is-applied' : ''}`}
              data-testid="theme-proposal-badge"
            >
              {applied
                ? t('themeProposal.actions.applied')
                : proposal.action === 'updated'
                  ? t('themeProposal.badge.updated')
                  : t('themeProposal.badge.created')}
            </span>
          </div>

          {proposal.description && (
            <p className="theme-proposal-card__desc">{proposal.description}</p>
          )}
        </div>
      </div>

      {(deleted || changedLater || hasPendingCss || previewing || applied || scopeOverride || error) && (
        <div className="theme-proposal-card__notices">
          {deleted && (
            <p
              className="theme-proposal-card__notice is-danger"
              data-testid="theme-proposal-deleted"
              role="status"
            >
              {t('themeProposal.status.deleted')}
            </p>
          )}

          {!deleted && changedLater && (
            <p
              className="theme-proposal-card__notice is-warn"
              data-testid="theme-proposal-changed"
              role="status"
            >
              {t('themeProposal.status.changedLater')}
            </p>
          )}

          {!deleted && hasPendingCss && (
            <p
              className="theme-proposal-card__notice is-warn"
              data-testid="theme-proposal-pending-css"
            >
              {t('themeProposal.status.pendingCss')}
            </p>
          )}

          {!deleted && previewing && (
            <p
              className="theme-proposal-card__notice is-info"
              data-testid="theme-proposal-preview-active"
              role="status"
            >
              {t('themeProposal.status.previewActive')}
            </p>
          )}

          {!deleted && applied && (
            <p
              className="theme-proposal-card__notice is-ok"
              data-testid="theme-proposal-applied"
              role="status"
            >
              {t('themeProposal.status.appliedOk')}
            </p>
          )}

          {!deleted && scopeOverride && (
            <p
              className="theme-proposal-card__notice is-warn"
              data-testid="theme-proposal-scope-override"
              role="status"
            >
              {t('themeProposal.status.scopeHasOwnTheme', { scope: scopeLabel })}
            </p>
          )}

          {error && (
            <p
              className="theme-proposal-card__notice is-danger"
              data-testid="theme-proposal-error"
              role="alert"
            >
              {error}
            </p>
          )}
        </div>
      )}

      <div className="theme-proposal-card__actions">
        <button
          type="button"
          className="button button--secondary theme-proposal-card__btn"
          disabled={deleted || loadingPreview || applying}
          data-testid="theme-proposal-preview-btn"
          aria-pressed={previewing}
          onClick={() => void handleTogglePreview()}
        >
          {loadingPreview
            ? t('themeProposal.actions.loadingPreview')
            : previewing
              ? t('themeProposal.actions.closePreview')
              : t('themeProposal.actions.preview')}
        </button>

        <button
          type="button"
          className="button theme-proposal-card__btn"
          disabled={deleted || applying || applyBlocked}
          data-testid="theme-proposal-apply-btn"
          onClick={() => void handleApply()}
        >
          {applying
            ? t('themeProposal.actions.applying')
            : t('themeProposal.actions.apply')}
        </button>

        {!deleted && scopeOverride && (
          <button
            type="button"
            className="button button--secondary theme-proposal-card__btn"
            disabled={applyingScope || applying}
            data-testid="theme-proposal-apply-scope-btn"
            onClick={() => void handleApplyCurrentScope()}
          >
            {applyingScope
              ? t('themeProposal.actions.applying')
              : t('themeProposal.actions.applyThisMode')}
          </button>
        )}

        <button
          type="button"
          className="button button--secondary theme-proposal-card__btn"
          disabled={deleted || applying}
          data-testid="theme-proposal-edit-btn"
          onClick={handleEdit}
        >
          {t('themeProposal.actions.edit')}
        </button>
      </div>
    </section>
  )
}
