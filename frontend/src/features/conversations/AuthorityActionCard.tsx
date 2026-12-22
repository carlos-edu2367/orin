import { FULL_AUTONOMY_LABEL } from '../../api/codeMode'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import type { ConversationActivityEvent } from './activityTypes'

/** True for the audit events of what ran without a card because of the person's authority ("Sem restrições"). */
export function isAuthorityActionEvent(event: Pick<ConversationActivityEvent, 'type'>): boolean {
  return event.type === 'permission.production_action' || event.type === 'permission.authority_action'
}

function labelsOf(event: ConversationActivityEvent): string[] {
  const raw = event.payload?.labels
  if (!Array.isArray(raw)) return []
  return raw.filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
}

/**
 * What ran without asking: deploys, publishes, pushes, destructive tools. The backend sends only labels (never a
 * command's arguments or a secret), so this card shows exactly that.
 */
export function AuthorityActionCard({ event }: { event: ConversationActivityEvent }) {
  const protectedSurface = useProtectedSurface()
  const production = event.type === 'permission.production_action'
  const labels = labelsOf(event)
  return (
    <article
      className="activity-card authority-action"
      data-state="completed"
      data-kind="lifecycle"
      data-testid={production ? 'production-action-card' : 'authority-action-card'}
      {...protectedSurface}
    >
      <span className="activity-card__glyph" aria-hidden="true">◈</span>
      <span className="activity-card__label">
        <span data-testid="authority-action-prefix">
          {production ? 'Ação de produção executada' : 'Executado sem confirmação'} · {FULL_AUTONOMY_LABEL} ·
        </span>{' '}
        <span>{labels.length > 0 ? labels.join('; ') : event.summary}</span>
      </span>
    </article>
  )
}
