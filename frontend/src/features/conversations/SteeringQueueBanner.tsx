import React from 'react'

export interface SteeringQueueBannerProps {
  running: boolean
  queuedCount: number
  queuedPreview?: string
  disabled?: boolean
  onInterruptAndResend?: () => void
}

export const SteeringQueueBanner: React.FC<SteeringQueueBannerProps> = ({
  running,
  queuedCount,
  queuedPreview,
  disabled = false,
  onInterruptAndResend,
}) => {
  if (!running || queuedCount <= 0) {
    return null
  }

  const label =
    queuedCount === 1
      ? '1 mensagem na fila — o Orin vai ler entre as etapas atuais.'
      : `${queuedCount} mensagens na fila — serão lidas em ordem entre as etapas atuais.`

  const previewText =
    queuedPreview && queuedPreview.trim().length > 0
      ? queuedPreview.trim().length > 90
        ? `${queuedPreview.trim().slice(0, 87)}…`
        : queuedPreview.trim()
      : null

  return (
    <div
      role="status"
      aria-live="polite"
      data-testid="steering-queue-banner"
      className="mb-1.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-raised)] px-3 py-1.5 text-xs text-[var(--text-primary)]"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="font-medium text-[var(--text-primary)]">{label}</span>
        {previewText && (
          <span className="truncate text-[var(--text-secondary)]" data-testid="steering-queue-preview">
            Próxima: {previewText}
          </span>
        )}
      </div>
      {onInterruptAndResend && (
        <button
          type="button"
          disabled={disabled}
          onClick={onInterruptAndResend}
          data-testid="steering-interrupt-and-resend"
          className="shrink-0 rounded-md border border-[var(--border-strong)] bg-[var(--surface-default)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] transition hover:bg-[var(--surface-hover)] disabled:opacity-50"
        >
          Interromper e reenviar
        </button>
      )}
    </div>
  )
}
