import { useState } from 'react'
import type { ConversationPermissionGrant } from '../../api/conversations'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import './conversationGrantsBar.css'

export interface ConversationGrantsBarProps {
  grants: readonly ConversationPermissionGrant[]
  onRevoke: (grantId: string) => Promise<void>
}

export function ConversationGrantsBar({ grants, onRevoke }: ConversationGrantsBarProps) {
  const protectedSurface = useProtectedSurface()
  const [revokingId, setRevokingId] = useState<string | null>(null)

  if (grants.length === 0) return null

  async function handleRevoke(grantId: string) {
    if (revokingId) return
    setRevokingId(grantId)
    try {
      await onRevoke(grantId)
    } finally {
      setRevokingId(null)
    }
  }

  return (
    <div
      className="conversation-grants-bar"
      data-testid="conversation-grants-bar"
      role="region"
      aria-label="Permissões ativas nesta conversa"
      {...protectedSurface}
    >
      <span className="conversation-grants-bar__label">Permitido nesta conversa:</span>
      <ul className="conversation-grants-bar__list">
        {grants.map((grant) => {
          const busy = revokingId === grant.grant_id
          return (
            <li
              key={grant.grant_id}
              className="conversation-grants-bar__item"
              data-testid={`conversation-grant-${grant.grant_id}`}
            >
              <code className="conversation-grants-bar__rule">
                {grant.rule_text || `${grant.tool_name}(${grant.specifier})`}
              </code>
              <button
                type="button"
                className="conversation-grants-bar__revoke"
                disabled={busy}
                onClick={() => {
                  void handleRevoke(grant.grant_id)
                }}
              >
                {busy ? 'Desativando…' : 'Desativar'}
              </button>
            </li>
          )
        })}
      </ul>
    </div>
  )
}
