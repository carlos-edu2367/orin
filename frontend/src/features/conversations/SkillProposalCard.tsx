import { useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { OrinProtectedSeal, useProtectedSurface } from '../../components/ProtectedSurface'
import type { ConversationActivityEvent } from './activityTypes'

export interface SkillProposalCardInfo {
  proposalId: string
  operation: 'create' | 'update' | 'remove'
  targetSkillId: string | null
  name: string
  description: string
  evidence: string[]
  status: string
}

export function extractSkillProposalInfo(
  event: ConversationActivityEvent,
): SkillProposalCardInfo | null {
  const raw =
    event.payload && typeof event.payload === 'object'
      ? (event.payload as Record<string, unknown>)
      : null
  const proposal =
    raw && raw.skill_proposal && typeof raw.skill_proposal === 'object'
      ? (raw.skill_proposal as Record<string, unknown>)
      : null
  if (!proposal || typeof proposal.proposal_id !== 'string' || !proposal.proposal_id.trim()) {
    return null
  }
  const opRaw = String(proposal.operation ?? proposal.action ?? 'create').toLowerCase()
  const operation: 'create' | 'update' | 'remove' =
    opRaw === 'remove' ? 'remove' : opRaw === 'update' || opRaw === 'edit' ? 'update' : 'create'
  const evidence = Array.isArray(proposal.evidence)
    ? proposal.evidence.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
    : []
  return {
    proposalId: proposal.proposal_id,
    operation,
    targetSkillId:
      typeof proposal.target_skill_id === 'string' && proposal.target_skill_id.trim()
        ? proposal.target_skill_id
        : null,
    name:
      typeof proposal.name === 'string' && proposal.name.trim()
        ? proposal.name
        : typeof proposal.target_skill_id === 'string'
          ? proposal.target_skill_id
          : 'Skill',
    description: typeof proposal.description === 'string' ? proposal.description : '',
    evidence,
    status: typeof proposal.status === 'string' ? proposal.status : 'pending',
  }
}

export interface SkillProposalCardProps {
  info: SkillProposalCardInfo
  client?: ApiClient
}

const OPERATION_LABELS: Record<'create' | 'update' | 'remove', string> = {
  create: 'Criar skill',
  update: 'Atualizar skill',
  remove: 'Remover skill',
}

export function SkillProposalCard({ info, client }: SkillProposalCardProps) {
  const protectedSurface = useProtectedSurface()
  const apiClient = client ?? createBrowserApiClient()
  const [status, setStatus] = useState<'pending' | 'approved' | 'dismissed'>(
    info.status === 'approved'
      ? 'approved'
      : info.status === 'dismissed'
        ? 'dismissed'
        : 'pending',
  )
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleAction(action: 'approve' | 'dismiss') {
    if (busy || status !== 'pending') return
    setBusy(true)
    setError(null)
    try {
      await apiClient.request({
        path: `/v1/skill-proposals/${encodeURIComponent(info.proposalId)}/${action}`,
        method: 'POST',
        body: action === 'approve' ? {} : undefined,
        intent: apiClient.createMutationIntent(),
        parse: (value) => value,
      })
      setStatus(action === 'approve' ? 'approved' : 'dismissed')
    } catch (caught) {
      setError(
        caught instanceof Error
          ? caught.message
          : 'Não foi possível concluir a decisão sobre a proposta de skill.',
      )
    } finally {
      setBusy(false)
    }
  }

  return (
    <section
      className="my-2 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-raised)] p-3 text-xs text-[var(--text-primary)] space-y-2"
      data-testid="skill-proposal-card"
      data-proposal-id={info.proposalId}
      aria-label={`Proposta de skill: ${info.name}`}
      {...protectedSurface}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold">
          {OPERATION_LABELS[info.operation]}: <span>{info.name}</span>
          {info.targetSkillId && info.targetSkillId !== info.name && (
            <span className="ml-1 text-[var(--text-secondary)]">({info.targetSkillId})</span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <OrinProtectedSeal />
          <span
            className="rounded border border-[var(--border-subtle)] px-2 py-0.5 text-xs text-[var(--text-secondary)]"
            data-testid="skill-proposal-status"
          >
            {status === 'approved'
              ? 'Aprovada'
              : status === 'dismissed'
                ? 'Descartada'
                : 'Aguardando aprovação'}
          </span>
        </div>
      </div>

      {info.description && <p className="text-[var(--text-secondary)]">{info.description}</p>}

      {info.evidence.length > 0 && (
        <div className="space-y-1">
          <div className="font-medium text-[var(--text-secondary)]">Evidências citadas:</div>
          <ul className="list-disc pl-4 space-y-0.5" data-testid="skill-proposal-evidence">
            {info.evidence.map((ev, index) => (
              <li key={`${info.proposalId}-ev-${index}`}>{ev}</li>
            ))}
          </ul>
        </div>
      )}

      {error && (
        <p role="alert" className="text-[var(--status-error)]">
          {error}
        </p>
      )}

      {status === 'pending' && (
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="button"
            disabled={busy}
            data-testid="skill-proposal-approve"
            onClick={() => void handleAction('approve')}
            className="rounded bg-[var(--accent-primary)] px-3 py-1 font-medium text-[var(--text-on-accent,white)] disabled:opacity-50"
          >
            Aprovar
          </button>
          <button
            type="button"
            disabled={busy}
            data-testid="skill-proposal-dismiss"
            onClick={() => void handleAction('dismiss')}
            className="rounded border border-[var(--border-subtle)] px-3 py-1 font-medium text-[var(--text-primary)] disabled:opacity-50"
          >
            Descartar
          </button>
        </div>
      )}
    </section>
  )
}
