import { useCallback, useEffect, useRef, useState } from 'react'
import type { ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import { getClaudeCliStatus, updateClaudeCli, type ClaudeCliStatus } from '../../api/providers'

const DISMISS_KEY_PREFIX = 'orin.claudeCliOutdated.dismissed.'

function readDismissed(version: string): boolean {
  try {
    return window.localStorage.getItem(DISMISS_KEY_PREFIX + version) === '1'
  } catch {
    return false
  }
}

function writeDismissed(version: string) {
  try {
    window.localStorage.setItem(DISMISS_KEY_PREFIX + version, '1')
  } catch {
    // Storage may be blocked; the in-memory dismissal still hides the banner for this view.
  }
}

function updateErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 429) return 'Muitos pedidos seguidos. Espere um instante e tente de novo.'
    if (error.serverMessage) return error.serverMessage
  }
  return 'Não foi possível atualizar. Rode "claude update" num terminal e reinicie o Orin.'
}

export interface ClaudeCliOutdatedBannerProps {
  client: ApiClient
  /** Provider of the model this conversation uses; the banner only matters for Anthropic (Claude CLI). */
  provider: string | null | undefined
}

/**
 * Warns that the installed Claude Code CLI is older than the range Orin validated. Below it Orin silently ran every
 * turn on the text protocol: no native tools (calls typed as text, often dropped), the whole history resent each step
 * and a prompt cache that barely holds. The button runs `claude update` through the API and checks again.
 */
export function ClaudeCliOutdatedBanner({ client, provider }: ClaudeCliOutdatedBannerProps) {
  const [status, setStatus] = useState<ClaudeCliStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<string | null>(null)
  const [dismissed, setDismissed] = useState(false)
  const alive = useRef(true)
  const relevant = (provider ?? '').trim().toLowerCase() === 'anthropic'

  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])

  useEffect(() => {
    if (!relevant) return
    const controller = new AbortController()
    getClaudeCliStatus(client, controller.signal)
      .then((next) => {
        if (alive.current) setStatus(next)
      })
      .catch(() => {
        // The status is a hint; without it there is nothing to warn about.
      })
    return () => controller.abort()
  }, [client, relevant])

  const onUpdate = useCallback(() => {
    setBusy(true)
    setMessage(null)
    updateClaudeCli(client)
      .then((result) => {
        if (!alive.current) return
        setStatus(result.status)
        if (result.status.supported) {
          setMessage(null)
        } else {
          setMessage(
            result.version
              ? `A atualização terminou, mas a versão ainda é ${result.version}. Rode "claude update" num terminal.`
              : 'A atualização terminou sem confirmar a nova versão. Rode "claude update" num terminal.',
          )
        }
      })
      .catch((error: unknown) => {
        if (alive.current) setMessage(updateErrorText(error))
      })
      .finally(() => {
        if (alive.current) setBusy(false)
      })
  }, [client])

  if (!relevant || !status || !status.installed || status.supported || !status.version) return null
  if (dismissed || readDismissed(status.version)) return null

  const range = status.validated_range ? ` (o Orin exige ${status.validated_range})` : ''

  return (
    <div
      role="alert"
      data-testid="claude-cli-outdated-banner"
      className="mb-1.5 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-strong)] bg-[var(--surface-raised)] px-3 py-1.5 text-xs text-[var(--text-primary)]"
    >
      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span className="font-medium text-[var(--text-primary)]">
          Claude Code CLI {status.version} desatualizado{range}.
        </span>
        <span className="text-[var(--text-secondary)]">
          Enquanto isso, o Orin roda o Claude em modo texto: sem ferramentas nativas, com o histórico inteiro reenviado a
          cada passo e quase sem cache.
        </span>
        {message && (
          <span className="text-[var(--text-secondary)]" data-testid="claude-cli-update-message">
            {message}
          </span>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        <button
          type="button"
          disabled={busy}
          onClick={onUpdate}
          data-testid="claude-cli-update"
          className="rounded-md border border-[var(--border-strong)] bg-[var(--surface-default)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] transition hover:bg-[var(--surface-hover)] disabled:opacity-50"
        >
          {busy ? 'Atualizando…' : 'Atualizar agora'}
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => {
            writeDismissed(status.version ?? '')
            setDismissed(true)
          }}
          data-testid="claude-cli-outdated-dismiss"
          className="rounded-md px-2 py-1 text-xs text-[var(--text-secondary)] transition hover:bg-[var(--surface-hover)] disabled:opacity-50"
        >
          Ignorar
        </button>
      </div>
    </div>
  )
}
