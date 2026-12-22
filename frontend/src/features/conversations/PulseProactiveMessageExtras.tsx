import { useCallback, useMemo, useRef, useState } from 'react'
import type { ApiClient } from '../../api/client'
import type { ConversationMessage } from '../../api/conversations'
import { ApiError } from '../../api/errors'
import {
  decidePulseInitiative,
  resolvePulseProactiveAction,
  type ProactiveActionGroup,
  type ProactiveActionOption,
  type PulseLinkPreviewItem,
  type ResolveProactiveActionResponse,
} from '../../api/pulses'
import { OrinProtectedSeal, useProtectedSurface } from '../../components/ProtectedSurface'
import { useI18n } from '../../i18n'
import './pulseChat.css'

const MAX_LINK_PREVIEWS = 3
const MAX_ACTION_OPTIONS = 3

export function sanitizeExternalHttpUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  if (!trimmed) return null
  if (!/^https?:\/\//i.test(trimmed)) return null
  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return null
    }
    if (parsed.username !== '' || parsed.password !== '') {
      return null
    }
    return parsed.toString()
  } catch {
    return null
  }
}

export function extractLinkPreviews(
  metadata: Record<string, unknown> | null | undefined,
): PulseLinkPreviewItem[] {
  if (!metadata || !Array.isArray(metadata.link_previews)) return []
  const items: PulseLinkPreviewItem[] = []
  const seen = new Set<string>()
  for (const rawEntry of metadata.link_previews) {
    if (items.length >= MAX_LINK_PREVIEWS) break
    if (!rawEntry || typeof rawEntry !== 'object' || Array.isArray(rawEntry)) continue
    const rec = rawEntry as Record<string, unknown>
    const safeUrl = sanitizeExternalHttpUrl(rec.url)
    if (!safeUrl || seen.has(safeUrl)) continue
    seen.add(safeUrl)
    let derivedDomain: string
    try {
      derivedDomain = new URL(safeUrl).hostname.replace(/^www\./i, '')
    } catch {
      derivedDomain = ''
    }
    const fallbackMetaDomain =
      typeof rec.domain === 'string' && rec.domain.trim().length > 0
        ? rec.domain.trim()
        : safeUrl
    const domain = derivedDomain || fallbackMetaDomain
    const title =
      typeof rec.title === 'string' && rec.title.trim().length > 0
        ? rec.title.trim()
        : domain
    const description =
      typeof rec.description === 'string' && rec.description.trim().length > 0
        ? rec.description.trim()
        : null
    const thumbnailId =
      typeof rec.thumbnail_library_item_id === 'string' &&
      rec.thumbnail_library_item_id.trim().length > 0
        ? rec.thumbnail_library_item_id.trim()
        : null
    items.push({
      url: safeUrl,
      domain,
      title,
      description,
      thumbnail_library_item_id: thumbnailId,
    })
  }
  return items
}

export function extractProactiveActionGroup(
  metadata: Record<string, unknown> | null | undefined,
): ProactiveActionGroup | null {
  if (!metadata) return null
  const raw = metadata.proactive_actions
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const rec = raw as Record<string, unknown>
  const groupId =
    typeof rec.action_group_id === 'string' && rec.action_group_id.trim().length > 0
      ? rec.action_group_id.trim()
      : ''
  if (!groupId) return null
  const rawOptions = Array.isArray(rec.options) ? rec.options : []
  const options: ProactiveActionOption[] = []
  for (const rawOpt of rawOptions) {
    if (options.length >= MAX_ACTION_OPTIONS) break
    if (!rawOpt || typeof rawOpt !== 'object' || Array.isArray(rawOpt)) continue
    const opt = rawOpt as Record<string, unknown>
    const id = typeof opt.id === 'string' ? opt.id.trim() : ''
    const label = typeof opt.label === 'string' ? opt.label.trim() : ''
    if (!id || !label) continue
    const decision =
      opt.decision === 'approve' || opt.decision === 'reject' || opt.decision === 'snooze'
        ? opt.decision
        : undefined
    const style =
      opt.style === 'primary' || opt.style === 'secondary' ? opt.style : undefined
    options.push({
      id,
      label,
      ...(decision ? { decision } : {}),
      ...(typeof opt.action_type === 'string' && opt.action_type
        ? { action_type: opt.action_type }
        : {}),
      ...(style ? { style } : {}),
      ...(opt.payload && typeof opt.payload === 'object' && !Array.isArray(opt.payload)
        ? { payload: opt.payload as Record<string, unknown> }
        : {}),
    })
  }
  if (options.length === 0) return null
  const rawExecStatus = rec.execution_status
  const executionStatus =
    rawExecStatus === 'approved' ||
    rawExecStatus === 'queued' ||
    rawExecStatus === 'running' ||
    rawExecStatus === 'failed'
      ? rawExecStatus
      : null
  return {
    action_group_id: groupId,
    initiative_id:
      typeof rec.initiative_id === 'string' && rec.initiative_id.trim()
        ? rec.initiative_id.trim()
        : null,
    objective_id:
      typeof rec.objective_id === 'string' && rec.objective_id.trim()
        ? rec.objective_id.trim()
        : null,
    prompt:
      typeof rec.prompt === 'string' && rec.prompt.trim().length > 0
        ? rec.prompt.trim()
        : null,
    options,
    resolved_option_id:
      typeof rec.resolved_option_id === 'string' && rec.resolved_option_id.trim()
        ? rec.resolved_option_id.trim()
        : null,
    resolved_at: typeof rec.resolved_at === 'string' ? rec.resolved_at : null,
    resolved_via: typeof rec.resolved_via === 'string' ? rec.resolved_via : null,
    resolved_by_message_id:
      typeof rec.resolved_by_message_id === 'string' ? rec.resolved_by_message_id : null,
    execution_status: executionStatus,
  }
}

export type PulseAnchorKind = 'objective' | 'interest' | 'task'

export type PulseMessageAnchor = {
  kind: PulseAnchorKind
  id: string | null
  label: string
}

export function extractPulseAnchor(
  metadata: Record<string, unknown> | null | undefined,
): PulseMessageAnchor | null {
  if (!metadata) return null
  const raw = metadata.pulse_anchor
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null
  const rec = raw as Record<string, unknown>
  const label = typeof rec.label === 'string' ? rec.label.trim() : ''
  if (!label) return null
  const rawKind = rec.kind
  const kind: PulseAnchorKind =
    rawKind === 'objective' || rawKind === 'interest' || rawKind === 'task'
      ? rawKind
      : 'objective'
  const id = typeof rec.id === 'string' && rec.id.trim() ? rec.id.trim() : null
  return { kind, id, label }
}

export function extractSourceInitiativeId(
  metadata: Record<string, unknown> | null | undefined,
): string | null {
  if (!metadata) return null
  const raw = metadata.source_initiative_id
  if (typeof raw !== 'string') return null
  const trimmed = raw.trim()
  return trimmed.length > 0 ? trimmed : null
}

export type PulseProactiveMessageExtrasProps = {
  message: Pick<ConversationMessage, 'message_id' | 'metadata'>
  pulseId?: string | null
  client?: ApiClient | null
  onActionResolved?: (
    option: ProactiveActionOption,
    response: ResolveProactiveActionResponse,
  ) => void
  onConflictReload?: () => void
}

export function PulseProactiveMessageExtras({
  message,
  pulseId,
  client,
  onActionResolved,
  onConflictReload,
}: PulseProactiveMessageExtrasProps) {
  const protectedSurface = useProtectedSurface()
  const protectedFeedback = useProtectedSurface({ backdrop: 'transparent' })
  const { t } = useI18n()
  const metadata = message.metadata

  const pulseAnchor = useMemo(() => extractPulseAnchor(metadata), [metadata])
  const linkPreviews = useMemo(() => extractLinkPreviews(metadata), [metadata])
  const actionGroup = useMemo(() => extractProactiveActionGroup(metadata), [metadata])
  const sourceInitiativeId = useMemo(() => extractSourceInitiativeId(metadata), [metadata])

  const [pendingOptionId, setPendingOptionId] = useState<string | null>(null)
  const [localResolvedOptionId, setLocalResolvedOptionId] = useState<string | null>(
    actionGroup?.resolved_option_id ?? null,
  )
  const [localExecutionStatus, setLocalExecutionStatus] = useState<string | null>(
    actionGroup?.execution_status ?? null,
  )
  const [actionNotice, setActionNotice] = useState<{
    tone: 'info' | 'error'
    text: string
  } | null>(null)
  const inFlightActionRef = useRef(false)

  const [feedbackBusy, setFeedbackBusy] = useState(false)
  const [feedbackChoice, setFeedbackChoice] = useState<'helpful' | 'not_relevant' | null>(null)
  const [feedbackError, setFeedbackError] = useState<string | null>(null)

  const resolvedOptionId = actionGroup?.resolved_option_id ?? localResolvedOptionId
  const effectiveExecutionStatus = actionGroup?.execution_status ?? localExecutionStatus
  const isActionResolved = Boolean(resolvedOptionId)
  const isActionBusy = pendingOptionId !== null

  const handleSelectOption = useCallback(
    async (option: ProactiveActionOption) => {
      if (!actionGroup || isActionResolved || isActionBusy || inFlightActionRef.current) return
      if (!client || !pulseId) {
        setActionNotice({ tone: 'error', text: t('pulse.chat.actionFailed') })
        return
      }

      inFlightActionRef.current = true
      setPendingOptionId(option.id)
      setActionNotice(null)

      try {
        const response = await resolvePulseProactiveAction(client, pulseId, {
          message_id: message.message_id,
          group_id: actionGroup.action_group_id,
          option_id: option.id,
          resolved_via: 'web',
        })
        setLocalResolvedOptionId(option.id)
        setLocalExecutionStatus(response.execution_status ?? null)
        onActionResolved?.(option, response)
      } catch (error) {
        if (error instanceof ApiError && error.status === 409) {
          const code = (error.code || '').toLowerCase()
          if (code === 'action_in_progress') {
            setActionNotice({ tone: 'info', text: t('pulse.chat.actionInProgress') })
          } else if (code === 'action_option_mismatch' || code === 'action_already_resolved') {
            const serverResolvedOptionId =
              typeof error.details.resolved_option_id === 'string' &&
              error.details.resolved_option_id.trim().length > 0
                ? error.details.resolved_option_id.trim()
                : null
            if (serverResolvedOptionId) {
              setLocalResolvedOptionId(serverResolvedOptionId)
            }
            setActionNotice({ tone: 'info', text: t('pulse.chat.actionAlreadyResolved') })
          } else {
            setActionNotice({ tone: 'error', text: t('pulse.chat.actionConflict') })
          }
          onConflictReload?.()
        } else {
          setActionNotice({ tone: 'error', text: t('pulse.chat.actionFailed') })
        }
      } finally {
        inFlightActionRef.current = false
        setPendingOptionId(null)
      }
    },
    [
      actionGroup,
      client,
      isActionBusy,
      isActionResolved,
      message.message_id,
      onActionResolved,
      onConflictReload,
      pulseId,
      t,
    ],
  )

  const handleFeedback = useCallback(
    async (kind: 'helpful' | 'not_relevant') => {
      if (!sourceInitiativeId || !client || feedbackBusy || feedbackChoice !== null) return
      setFeedbackBusy(true)
      setFeedbackError(null)
      try {
        await decidePulseInitiative(client, sourceInitiativeId, {
          decision: 'feedback',
          signal_kind: kind,
          resolved_via: 'web',
        })
        setFeedbackChoice(kind)
      } catch {
        setFeedbackError(t('pulse.chat.feedbackError'))
      } finally {
        setFeedbackBusy(false)
      }
    },
    [client, feedbackBusy, feedbackChoice, sourceInitiativeId, t],
  )

  if (!pulseAnchor && linkPreviews.length === 0 && !actionGroup && !sourceInitiativeId) {
    return null
  }

  const chosenOption =
    actionGroup && resolvedOptionId
      ? actionGroup.options.find((opt) => opt.id === resolvedOptionId) ?? null
      : null

  const executionStatusText =
    effectiveExecutionStatus === 'running'
      ? t('pulse.chat.actionStatusRunning')
      : effectiveExecutionStatus === 'queued'
        ? t('pulse.chat.actionStatusQueued')
        : effectiveExecutionStatus === 'failed'
          ? t('pulse.chat.actionStatusFailed')
          : null

  return (
    <div className="pulse-proactive-extras" data-testid="pulse-proactive-extras">
      {pulseAnchor && (
        <p
          className="pulse-proactive-anchor"
          data-testid="pulse-proactive-anchor"
          data-anchor-kind={pulseAnchor.kind}
        >
          {t('pulse.chat.anchorBecauseOf', { label: pulseAnchor.label })}
        </p>
      )}
      {linkPreviews.length > 0 && (
        <div
          className="pulse-link-previews"
          data-testid="pulse-link-previews"
          role="list"
          aria-label={t('pulse.chat.linkPreviewsLabel')}
        >
          {linkPreviews.map((preview) => (
            <div
              key={preview.url}
              role="listitem"
              className="pulse-link-preview-item"
            >
              <a
                href={preview.url}
                target="_blank"
                rel="noopener noreferrer"
                className="pulse-link-preview-card"
                data-testid="pulse-link-preview-card"
                aria-label={t('pulse.chat.openLinkExternal', { title: preview.title })}
              >
                <span className="pulse-link-preview-card__meta">
                  <svg
                    width="12"
                    height="12"
                    viewBox="0 0 16 16"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <circle cx="8" cy="8" r="6" />
                    <path d="M2.5 8h11" />
                    <path d="M8 2a9.5 9.5 0 0 1 0 12a9.5 9.5 0 0 1 0-12Z" />
                  </svg>
                  <span className="pulse-link-preview-card__domain">{preview.domain}</span>
                  <svg
                    className="pulse-link-preview-card__arrow"
                    width="11"
                    height="11"
                    viewBox="0 0 16 16"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.6"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    aria-hidden="true"
                  >
                    <path d="M5 11 11 5" />
                    <path d="M6 5h5v5" />
                  </svg>
                </span>
                <span className="pulse-link-preview-card__title">{preview.title}</span>
                {preview.description ? (
                  <span className="pulse-link-preview-card__desc">{preview.description}</span>
                ) : null}
              </a>
            </div>
          ))}
        </div>
      )}

      {actionGroup && (
        <div
          className="pulse-proactive-actions"
          data-testid="pulse-proactive-actions"
          role="region"
          aria-label={t('pulse.chat.proactiveActionsLabel')}
          {...protectedSurface}
        >
          <OrinProtectedSeal />
          {isActionResolved ? (
            <div
              className={`pulse-proactive-actions__resolved-pill${
                effectiveExecutionStatus === 'failed' ? ' is-failed' : ''
              }`}
              data-testid="proactive-action-resolved-pill"
              role="status"
            >
              <svg
                width="12"
                height="12"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
              </svg>
              <span>
                {chosenOption
                  ? t('pulse.chat.actionChosen', { label: chosenOption.label })
                  : t('pulse.chat.actionResolvedFallback')}
              </span>
              {executionStatusText ? (
                <span className="pulse-proactive-actions__exec-status">
                  {executionStatusText}
                </span>
              ) : null}
            </div>
          ) : (
            <>
              {actionGroup.prompt ? (
                <p className="pulse-proactive-actions__prompt" data-testid="proactive-action-prompt">
                  {actionGroup.prompt}
                </p>
              ) : null}
              <div
                className="pulse-proactive-actions__chips"
                role="group"
                aria-label={actionGroup.prompt ?? t('pulse.chat.proactiveActionsLabel')}
              >
                {actionGroup.options.map((option) => {
                  const isPrimary =
                    option.style === 'primary' ||
                    (option.style === undefined && option.decision === 'approve')
                  const isPending = pendingOptionId === option.id
                  return (
                    <button
                      key={option.id}
                      type="button"
                      className={`pulse-proactive-actions__chip${
                        isPrimary ? ' pulse-proactive-actions__chip--primary' : ''
                      }`}
                      data-testid={`proactive-action-chip-${option.id}`}
                      disabled={isActionBusy || !client || !pulseId}
                      aria-busy={isPending}
                      onClick={() => void handleSelectOption(option)}
                    >
                      <span>{option.label}</span>
                      {isPending ? (
                        <span
                          className="pulse-proactive-actions__spinner"
                          aria-hidden="true"
                        />
                      ) : null}
                    </button>
                  )
                })}
              </div>
            </>
          )}

          {actionNotice ? (
            <p
              className={`pulse-proactive-actions__notice${
                actionNotice.tone === 'error' ? ' is-error' : ''
              }`}
              role={actionNotice.tone === 'error' ? 'alert' : 'status'}
              data-testid="proactive-action-notice"
            >
              {actionNotice.text}
            </p>
          ) : null}
        </div>
      )}

      {sourceInitiativeId && client ? (
        <div
          className={`pulse-proactive-feedback${
            feedbackChoice || feedbackError ? ' is-visible' : ''
          }`}
          data-testid="pulse-proactive-feedback"
          {...protectedFeedback}
        >
          {feedbackChoice ? (
            <span
              className="pulse-proactive-feedback__ack"
              role="status"
              data-testid="proactive-feedback-ack"
            >
              {feedbackChoice === 'helpful'
                ? t('pulse.chat.feedbackThanks')
                : t('pulse.chat.feedbackNoted')}
            </span>
          ) : (
            <>
              <button
                type="button"
                className="pulse-proactive-feedback__btn"
                data-testid="proactive-feedback-helpful"
                disabled={feedbackBusy}
                onClick={() => void handleFeedback('helpful')}
              >
                <svg
                  width="12"
                  height="12"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M5.5 7.2V13H3a1 1 0 0 1-1-1V8.2a1 1 0 0 1 1-1h2.5Zm0 0 2.1-4.2a1.3 1.3 0 0 1 2.4.7V6h2.7a1.3 1.3 0 0 1 1.3 1.6l-.8 4.1a1.5 1.5 0 0 1-1.5 1.3H5.5" />
                </svg>
                <span>{t('pulse.chat.feedbackHelpful')}</span>
              </button>
              <button
                type="button"
                className="pulse-proactive-feedback__btn"
                data-testid="proactive-feedback-not-relevant"
                disabled={feedbackBusy}
                onClick={() => void handleFeedback('not_relevant')}
              >
                <svg
                  width="12"
                  height="12"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M4.5 4.5 11.5 11.5" />
                  <path d="M11.5 4.5 4.5 11.5" />
                </svg>
                <span>{t('pulse.chat.feedbackNotRelevant')}</span>
              </button>
            </>
          )}
          {feedbackError ? (
            <span
              className="pulse-proactive-feedback__error"
              role="alert"
              data-testid="proactive-feedback-error"
            >
              {feedbackError}
            </span>
          ) : null}
        </div>
      ) : null}
    </div>
  )
}
