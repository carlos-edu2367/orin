import { useState } from 'react'
import { OrinProtectedSeal, useProtectedSurface } from '../../components/ProtectedSurface'
import { approvalActionPhrase, humanizeToolName } from '../../lib/toolHumanizer'
import { StructuredDiffView } from './WorkspaceFileCard'
import {
  OPAQUE_LAUNCH_WARNING,
  type ToolPermissionDecision,
  type ToolPermissionRequest,
} from './activityTypes'
import './toolPermissionCard.css'

export type ToolPermissionCardProps = {
  request: ToolPermissionRequest
  active?: boolean
  onDecision?: (decision: ToolPermissionDecision) => Promise<void>
}

export function ToolPermissionCard({ request, active = true, onDecision }: ToolPermissionCardProps) {
  const protectedSurface = useProtectedSurface()
  const [busy, setBusy] = useState<ToolPermissionDecision | null>(null)
  const [resolved, setResolved] = useState<ToolPermissionDecision | null>(null)
  const [error, setError] = useState<string | null>(null)

  const canAct = active && resolved === null && Boolean(onDecision)
  const hasPatch = Boolean(request.structuredPatch && request.structuredPatch.length > 0)
  const hasStats = request.addedLines !== undefined || request.removedLines !== undefined
  // A production action (deploy, publish, DB write, push) is approved for this command only.
  const sensitive = request.sensitive && request.sensitive.labels.length > 0 ? request.sensitive : null
  const humanizedTool = humanizeToolName(request.toolName)
  const actionPhrase = approvalActionPhrase(request.toolName, {
    path: request.path,
    command: request.command,
  })

  async function decide(decision: ToolPermissionDecision) {
    if (!canAct || busy || !onDecision) return
    setBusy(decision)
    setError(null)
    try {
      await onDecision(decision)
      setResolved(decision)
    } catch {
      setError('Não foi possível registrar esta permissão. Tente novamente.')
    } finally {
      setBusy(null)
    }
  }

  return (
    <section
      className={sensitive ? 'approval-card tool-permission-card tool-permission-card--sensitive' : 'approval-card tool-permission-card'}
      data-testid="tool-permission-card"
      data-active={canAct}
      data-sensitive={sensitive ? 'true' : undefined}
      data-resolved={resolved ?? undefined}
      aria-label={sensitive ? 'Aprovação de ação em produção' : `Permissão para ${humanizedTool}`}
      {...protectedSurface}
    >
      <header className="approval-card__header">
        <span className="approval-card__glyph" aria-hidden="true">{sensitive ? '!' : '›_'}</span>
        <div>
          <strong title={request.toolName}>
            {sensitive ? 'Aprovação necessária · ação em produção' : `Permissão necessária · ${humanizedTool}`}
          </strong>
          <p>
            {sensitive
              ? 'Este comando só roda se você aprovar. A aprovação vale apenas para este comando.'
              : request.path
                ? `${actionPhrase} · Arquivo: ${request.path}`
                : actionPhrase}
            {!sensitive && request.ruleSuggestion ? ` · Regra: ${request.ruleSuggestion}` : ''}
          </p>
        </div>
        <OrinProtectedSeal />
        {hasStats && (
          <span className="tool-permission-card__stats" aria-label={`Diff +${request.addedLines ?? 0} -${request.removedLines ?? 0}`}>
            <span className="workspace-diff__stat-add">+{request.addedLines ?? 0}</span>
            {' '}
            <span className="workspace-diff__stat-del">-{request.removedLines ?? 0}</span>
          </span>
        )}
      </header>

      <div className="approval-card__form">
        {sensitive && (
          <ul className="tool-permission-card__effects" data-testid="tool-permission-effects">
            {sensitive.labels.map((label) => <li key={label}>{label}</li>)}
          </ul>
        )}

        {(request.command || request.launchSpec?.command) && (
          <pre className="tool-permission-card__command">
            <code>$ {request.command || request.launchSpec?.command}</code>
          </pre>
        )}

        {request.launchSpec && (
          <div className="tool-permission-card__launch-spec" data-testid="tool-permission-launch-spec">
            {request.launchSpec.source && (
              <div className="tool-permission-card__spec-row">
                <span className="tool-permission-card__spec-label">Origem:</span>{' '}
                <code>{request.launchSpec.source}</code>
              </div>
            )}
            {request.launchSpec.cwd && (
              <div className="tool-permission-card__spec-row" data-testid="tool-permission-launch-cwd">
                <span className="tool-permission-card__spec-label">Diretório:</span>{' '}
                <code>{request.launchSpec.cwd}</code>
              </div>
            )}
            {request.launchSpec.url && (
              <div className="tool-permission-card__spec-row" data-testid="tool-permission-launch-url">
                <span className="tool-permission-card__spec-label">URL:</span>{' '}
                <code>{request.launchSpec.url}</code>
              </div>
            )}
            {request.launchSpec.opaque && (
              <div
                className="tool-permission-card__opaque-warning"
                role="alert"
                data-testid="tool-permission-launch-opaque"
              >
                {request.launchSpec.opaqueWarning || OPAQUE_LAUNCH_WARNING}
              </div>
            )}
            {request.launchSpec.scripts && Object.keys(request.launchSpec.scripts).length > 0 ? (
              <div className="tool-permission-card__spec-block" data-testid="tool-permission-launch-script">
                <span className="tool-permission-card__spec-label">Scripts do repositório:</span>
                <pre className="tool-permission-card__command">
                  <code>
                    {Object.entries(request.launchSpec.scripts)
                      .map(([name, body]) => `${name}: ${body}`)
                      .join('\n')}
                  </code>
                </pre>
              </div>
            ) : request.launchSpec.scriptBody ? (
              <div className="tool-permission-card__spec-block" data-testid="tool-permission-launch-script">
                <span className="tool-permission-card__spec-label">Script resolvido:</span>
                <pre className="tool-permission-card__command">
                  <code>{request.launchSpec.scriptBody}</code>
                </pre>
              </div>
            ) : null}
            {request.launchSpec.env && Object.keys(request.launchSpec.env).length > 0 && (
              <div className="tool-permission-card__spec-block" data-testid="tool-permission-launch-env">
                <span className="tool-permission-card__spec-label">Variáveis de ambiente extras:</span>
                <pre className="tool-permission-card__command">
                  <code>
                    {Object.entries(request.launchSpec.env)
                      .map(([k, v]) => `${k}=${v}`)
                      .join('\n')}
                  </code>
                </pre>
              </div>
            )}
          </div>
        )}

        {hasPatch && request.structuredPatch && (
          <div className="tool-permission-card__diff">
            <StructuredDiffView hunks={request.structuredPatch} mode="unified" />
          </div>
        )}

        {resolved && (
          <p className="approval-card__hint" role="status">
            {resolved === 'allow_once' && (sensitive ? 'Aprovado. O comando vai rodar agora.' : 'Permissão concedida para esta ação.')}
            {resolved === 'allow_conversation' && `Permitido nesta conversa${request.ruleSuggestion ? ` (${request.ruleSuggestion})` : ''}.`}
            {resolved === 'allow_always' && `Sempre permitido neste projeto${request.ruleSuggestion ? ` (${request.ruleSuggestion})` : ''}.`}
            {resolved === 'deny' && (sensitive ? 'Negado. Nada foi executado.' : 'Ação negada.')}
          </p>
        )}

        {canAct && (() => {
          const isPreviewTool = (request.toolName || '').toLowerCase() === 'preview_start'
          const isPreviewPrompt = isPreviewTool || Boolean(request.launchSpec)
          const isUntrustedPreviewTrust =
            !sensitive &&
            (request.offersWorkspaceTrust === true ||
              (isPreviewPrompt && request.launchSpec?.workspaceTrusted !== true && !request.ruleSuggestion))
          const canOfferAllowConversation =
            request.offersStandingRule !== false &&
            !sensitive &&
            !(isPreviewTool && !request.ruleSuggestion) &&
            !(isPreviewPrompt && request.launchSpec?.workspaceTrusted === true && !request.ruleSuggestion)
          const canOfferAllowAlways =
            !sensitive &&
            (isUntrustedPreviewTrust ||
              (request.offersStandingRule !== false &&
                !(isPreviewPrompt && request.launchSpec?.workspaceTrusted === true && !request.ruleSuggestion)))
          const allowAlwaysLabel =
            isUntrustedPreviewTrust || isPreviewTool || (Boolean(request.launchSpec) && !request.ruleSuggestion)
              ? 'Confiar neste workspace (permanente)'
              : 'Sempre permitir no projeto'

          return (
            <footer className="approval-card__actions">
              <button
                type="button"
                className="approval-card__decline"
                onClick={() => void decide('deny')}
                disabled={busy !== null}
              >
                {busy === 'deny' ? 'Negando…' : 'Negar'}
              </button>
              {canOfferAllowConversation && (
                <button
                  type="button"
                  className="ghost-button"
                  data-testid="tool-permission-allow-conversation"
                  onClick={() => void decide('allow_conversation')}
                  disabled={busy !== null}
                >
                  {busy === 'allow_conversation' ? 'Salvando…' : 'Permitir nesta conversa'}
                </button>
              )}
              {canOfferAllowAlways && (
                <button
                  type="button"
                  className="ghost-button"
                  onClick={() => void decide('allow_always')}
                  disabled={busy !== null}
                >
                  {busy === 'allow_always' ? 'Salvando…' : allowAlwaysLabel}
                </button>
              )}
              <button
                type="button"
                className="approval-card__submit"
                onClick={() => void decide('allow_once')}
                disabled={busy !== null}
              >
                {busy === 'allow_once'
                  ? (sensitive ? 'Aprovando…' : 'Permitindo…')
                  : (sensitive ? 'Aprovar e executar' : 'Permitir')}
              </button>
            </footer>
          )
        })()}

        {error && <p className="approval-card__error" role="alert">{error}</p>}
      </div>
    </section>
  )
}
