import { useState, type FormEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { cancelBrowserControl, submitBrowserSecret } from '../../api/browserControl'
import { OrinProtectedSeal, useProtectedSurface } from '../../components/ProtectedSurface'
import type { ConversationActivityEvent } from './activityTypes'

export type BrowserHandoffCardInfo = {
  requestId: string
  kind: 'help' | 'secret'
  reason: string
  fieldLabel?: string
  fieldRef?: string
  snapshotId?: string
  status?: string
}

export function extractBrowserHandoffInfo(
  event: ConversationActivityEvent,
): BrowserHandoffCardInfo | null {
  const rawEvent = event as unknown as Record<string, unknown>
  const eventPayload =
    event.payload && typeof event.payload === 'object' && !Array.isArray(event.payload)
      ? (event.payload as Record<string, unknown>)
      : null

  const asObj = (value: unknown): Record<string, unknown> | null =>
    value && typeof value === 'object' && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null

  // B-10: read the real backend ConversationActivityEvent.payload format first
  // (payload.tool_payload / payload.browser_handoff / payload direct), keeping root fallbacks.
  const payload =
    asObj(eventPayload?.tool_payload) ??
    asObj(eventPayload?.toolPayload) ??
    asObj(eventPayload?.browser_handoff) ??
    asObj(eventPayload?.browserHandoff) ??
    asObj(rawEvent.toolPayload) ??
    asObj(rawEvent.tool_payload) ??
    asObj(rawEvent.browserHandoff) ??
    asObj(rawEvent.browser_handoff) ??
    eventPayload

  if (!payload) return null
  const nested = asObj(payload.browser_handoff) ?? asObj(payload.browserHandoff) ?? payload
  const waiting = Boolean(
    payload.waiting_human_handoff ||
      nested.waiting_human_handoff ||
      nested.handoff_request_id ||
      nested.request_id ||
      payload.handoff_request_id,
  )
  const kind = nested.kind === 'secret' || payload.handoff_kind === 'secret' || nested.handoff_kind === 'secret'
    ? 'secret'
    : nested.kind === 'help' || payload.handoff_kind === 'help' || nested.handoff_kind === 'help'
      ? 'help'
      : null
  if (!waiting || !kind) return null

  const topStatus =
    typeof eventPayload?.handoff_status === 'string' && eventPayload.handoff_status.trim()
      ? eventPayload.handoff_status.trim()
      : typeof payload.handoff_status === 'string' && payload.handoff_status.trim()
        ? payload.handoff_status.trim()
        : typeof nested.handoff_status === 'string' && nested.handoff_status.trim()
          ? nested.handoff_status.trim()
          : typeof nested.status === 'string' && nested.status.trim()
            ? nested.status.trim()
            : typeof payload.status === 'string' && payload.status.trim()
              ? payload.status.trim()
              : undefined

  return {
    requestId: String(nested.handoff_request_id ?? nested.request_id ?? payload.handoff_request_id ?? eventPayload?.handoff_request_id ?? ''),
    kind,
    reason: String(nested.reason ?? payload.reason ?? eventPayload?.reason ?? 'Ação humana necessária no navegador.'),
    fieldLabel: typeof (nested.field_label ?? payload.field_label ?? eventPayload?.field_label) === 'string'
      ? String(nested.field_label ?? payload.field_label ?? eventPayload?.field_label)
      : undefined,
    fieldRef: typeof (nested.field_ref ?? payload.field_ref ?? eventPayload?.field_ref) === 'string'
      ? String(nested.field_ref ?? payload.field_ref ?? eventPayload?.field_ref)
      : undefined,
    snapshotId: typeof (nested.snapshot_id ?? payload.snapshot_id ?? eventPayload?.snapshot_id) === 'string'
      ? String(nested.snapshot_id ?? payload.snapshot_id ?? eventPayload?.snapshot_id)
      : undefined,
    status: topStatus,
  }
}

const TERMINAL_HANDOFF_STATUSES = new Set([
  'released',
  'secret_submitted',
  'completed',
  'cancelled',
  'expired',
  'interrupted',
])

const TURN_TERMINAL_EVENT_TYPES = new Set([
  'turn.cancelled',
  'turn.failed',
  'turn.completed',
])

export function getPendingBrowserHandoffKey(
  events: readonly ConversationActivityEvent[],
): string | null {
  // Preserve insertion order: key -> turnId (R3-B02).
  const pendingByKey = new Map<string, string | null>()

  for (const event of events) {
    if (TURN_TERMINAL_EVENT_TYPES.has(event.type)) {
      if (event.turnId) {
        for (const [k, tId] of Array.from(pendingByKey.entries())) {
          if (tId === event.turnId || tId === null) {
            pendingByKey.delete(k)
          }
        }
      } else {
        pendingByKey.clear()
      }
      continue
    }

    const info = extractBrowserHandoffInfo(event)
    if (!info) continue
    const key = info.requestId || event.invocationId || event.eventId
    const eventPayload =
      event.payload && typeof event.payload === 'object' && !Array.isArray(event.payload)
        ? (event.payload as Record<string, unknown>)
        : null
    const toolPayload =
      eventPayload?.tool_payload &&
      typeof eventPayload.tool_payload === 'object' &&
      !Array.isArray(eventPayload.tool_payload)
        ? (eventPayload.tool_payload as Record<string, unknown>)
        : null
    const browserHandoff =
      eventPayload?.browser_handoff &&
      typeof eventPayload.browser_handoff === 'object' &&
      !Array.isArray(eventPayload.browser_handoff)
        ? (eventPayload.browser_handoff as Record<string, unknown>)
        : null
    const waitingFlag =
      eventPayload && 'waiting_human_handoff' in eventPayload
        ? eventPayload.waiting_human_handoff
        : toolPayload && 'waiting_human_handoff' in toolPayload
          ? toolPayload.waiting_human_handoff
          : browserHandoff && 'waiting_human_handoff' in browserHandoff
            ? browserHandoff.waiting_human_handoff
            : undefined
    const isResolved =
      (info.status !== undefined && TERMINAL_HANDOFF_STATUSES.has(info.status)) ||
      waitingFlag === false ||
      (event.type === 'tool.finished' && waitingFlag !== true)
    if (isResolved) {
      pendingByKey.delete(key)
    } else {
      pendingByKey.delete(key)
      pendingByKey.set(key, event.turnId ?? null)
    }
  }
  const remaining = Array.from(pendingByKey.keys())
  return remaining.length > 0 ? remaining[remaining.length - 1] : null
}

export function hasPendingBrowserHandoff(
  events: readonly ConversationActivityEvent[],
): boolean {
  return getPendingBrowserHandoffKey(events) !== null
}

export type BrowserHandoffCardProps = {
  info: BrowserHandoffCardInfo
  conversationId: string
  client?: ApiClient
  onOpenBrowserTab?: () => void
}

export function BrowserHandoffCard({
  info,
  conversationId,
  client,
  onOpenBrowserTab,
}: BrowserHandoffCardProps) {
  const protectedSurface = useProtectedSurface()
  const resolvedClient = client ?? createBrowserApiClient()
  const [secretValue, setSecretValue] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [optimisticResolvedStatus, setOptimisticResolvedStatus] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  // Always derive terminal status from live props/events so SSE updates and reloads never leave the card stuck pending (R3-B02).
  const propResolvedStatus =
    info.status && TERMINAL_HANDOFF_STATUSES.has(info.status) ? info.status : null
  const resolvedStatus = propResolvedStatus ?? optimisticResolvedStatus

  const handleSubmitSecret = async (event: FormEvent) => {
    event.preventDefault()
    if (!secretValue || submitting) return
    if (!info.fieldRef || !info.snapshotId) {
      setError('Referência do campo indisponível. Peça ao agente um novo snapshot.')
      return
    }
    setSubmitting(true)
    setError(null)
    const valueToSend = secretValue
    // Clear input immediately so secret never lingers in component state.
    setSecretValue('')
    try {
      await submitBrowserSecret(resolvedClient, conversationId, {
        requestId: info.requestId || null,
        fieldRef: info.fieldRef,
        snapshotId: info.snapshotId,
        secretValue: valueToSend,
      })
      setOptimisticResolvedStatus('completed')
    } catch {
      setError('Falha ao preencher o segredo no navegador. Tente novamente.')
    } finally {
      setSubmitting(false)
    }
  }

  const handleCancel = async () => {
    if (submitting) return
    setSubmitting(true)
    setError(null)
    try {
      await cancelBrowserControl(resolvedClient, conversationId, info.requestId || null)
      setOptimisticResolvedStatus('cancelled')
    } catch {
      setError('Não foi possível cancelar a solicitação.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div
      data-testid="browser-handoff-card"
      className="my-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-raised)] p-3 text-sm text-[var(--text-primary)]"
      {...protectedSurface}
    >
      <div className="flex items-start justify-between gap-2">
        <div>
          <p className="font-medium text-[var(--text-primary)]">
            {info.kind === 'secret'
              ? `Preenchimento seguro: ${info.fieldLabel ?? 'Credencial'}`
              : 'Ajuda humana solicitada no navegador'}
          </p>
          <p className="mt-1 text-xs text-[var(--text-secondary)]">{info.reason}</p>
        </div>
        <OrinProtectedSeal />
      </div>

      {resolvedStatus ? (
        <p data-testid="browser-handoff-resolved" className="mt-2 text-xs text-[var(--text-secondary)]">
          {(resolvedStatus === 'completed' || resolvedStatus === 'secret_submitted') &&
          info.kind === 'secret'
            ? 'Segredo enviado com segurança diretamente ao navegador (não gravado no chat).'
            : resolvedStatus === 'released' || resolvedStatus === 'completed'
              ? 'Controle devolvido ao Orin.'
              : resolvedStatus === 'expired'
                ? 'Solicitação expirada por tempo limite.'
                : resolvedStatus === 'interrupted'
                  ? 'Solicitação interrompida.'
                  : 'Solicitação cancelada.'}
        </p>
      ) : info.kind === 'help' ? (
        <div className="mt-3 flex flex-wrap items-center gap-2">
          <button
            type="button"
            data-testid="browser-handoff-open-tab"
            onClick={() => onOpenBrowserTab?.()}
            className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--surface-hover)]"
          >
            Abrir Navegador na Bancada
          </button>
          <button
            type="button"
            data-testid="browser-handoff-cancel"
            disabled={submitting}
            onClick={() => void handleCancel()}
            className="rounded border border-[var(--border-subtle)] px-3 py-1.5 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-50"
          >
            Cancelar
          </button>
        </div>
      ) : (
        <form className="mt-3 flex flex-col gap-2" onSubmit={(e) => void handleSubmitSecret(e)}>
          <label className="text-xs text-[var(--text-secondary)]">
            {info.fieldLabel ?? 'Segredo'} (enviado direto ao navegador, nunca gravado no histórico)
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="password"
              autoComplete="off"
              spellCheck={false}
              data-testid="browser-handoff-secret-input"
              aria-label={info.fieldLabel ?? 'Segredo'}
              value={secretValue}
              onChange={(e) => setSecretValue(e.target.value)}
              className="min-w-48 flex-1 rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
              placeholder="Digite o valor com segurança"
            />
            <button
              type="submit"
              data-testid="browser-handoff-secret-submit"
              disabled={submitting || !secretValue}
              className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--surface-hover)] disabled:opacity-50"
            >
              Enviar ao navegador
            </button>
            <button
              type="button"
              data-testid="browser-handoff-cancel"
              disabled={submitting}
              onClick={() => void handleCancel()}
              className="rounded border border-[var(--border-subtle)] px-2.5 py-1.5 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-50"
            >
              Cancelar
            </button>
          </div>
        </form>
      )}

      {error && (
        <p role="alert" className="mt-2 text-xs text-[var(--status-error)]">
          {error}
        </p>
      )}
    </div>
  )
}
