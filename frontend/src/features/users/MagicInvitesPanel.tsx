import { useCallback, useEffect, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import {
  createAdminInvite,
  listAdminInvites,
  revokeAdminInvite,
  type AdminInvite,
  type CreatedInvite,
} from '../../api/invites'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { QrCodeSvg } from '../../components/QrCodeSvg'
import { copyTextToClipboard } from '../../utils/clipboard'
import { authMessage } from '../auth/authErrors'

function formatDateShort(value: string): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' })
}

function inviteStatusLabel(invite: AdminInvite): string {
  if (invite.revoked) return 'Revogado'
  if (invite.remainingUses <= 0) return 'Esgotado'
  if (Date.parse(invite.expiresAt) <= Date.now()) return 'Expirado'
  return 'Ativo'
}

function resolveMagicLink(created: CreatedInvite): string {
  if (created.inviteUrl) return created.inviteUrl
  const origin = typeof window !== 'undefined' && window.location?.origin ? window.location.origin : ''
  return `${origin}/invite/${encodeURIComponent(created.token)}`
}

export function MagicInvitesPanel({ client }: { client: ApiClient }) {
  const protectedSecret = useProtectedSurface()
  const [invites, setInvites] = useState<AdminInvite[]>([])
  const [suggestedDisplayName, setSuggestedDisplayName] = useState('')
  const [role, setRole] = useState<'admin' | 'member'>('member')
  const [defaultUiLocale, setDefaultUiLocale] = useState('en')
  const [defaultPreferredLanguage, setDefaultPreferredLanguage] = useState('auto')
  const [useSharedAiPool, setUseSharedAiPool] = useState(true)
  const [dailyBudgetUsd, setDailyBudgetUsd] = useState('')
  const [maxUses, setMaxUses] = useState('1')

  const [created, setCreated] = useState<CreatedInvite | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null)

  const reload = useCallback(async (signal?: AbortSignal) => {
    try {
      const items = await listAdminInvites(client, signal)
      if (!signal?.aborted) setInvites(items)
    } catch (failure) {
      if (!signal?.aborted) setError(authMessage(failure))
    }
  }, [client])

  useEffect(() => {
    const controller = new AbortController()
    listAdminInvites(client, controller.signal)
      .then((items) => { if (!controller.signal.aborted) setInvites(items) })
      .catch((failure: unknown) => { if (!controller.signal.aborted) setError(authMessage(failure)) })
    return () => controller.abort()
  }, [client])

  async function handleCreate(event: FormEvent) {
    event.preventDefault()
    const parsedMaxUses = Number.parseInt(maxUses.trim() || '1', 10)
    if (!Number.isInteger(parsedMaxUses) || parsedMaxUses < 1 || parsedMaxUses > 1000) {
      setError('Máximo de usos deve estar entre 1 e 1000.')
      return
    }
    const parsedBudget = dailyBudgetUsd.trim() ? Number.parseFloat(dailyBudgetUsd.trim()) : null
    if (parsedBudget !== null && (!Number.isFinite(parsedBudget) || parsedBudget < 0)) {
      setError('Limite diário em USD inválido.')
      return
    }
    setBusy(true)
    setError(null)
    setCopiedNotice(null)
    try {
      const result = await createAdminInvite(client, {
        suggestedDisplayName: suggestedDisplayName.trim() || undefined,
        role,
        defaultUiLocale,
        defaultPreferredLanguage: defaultPreferredLanguage.trim() || 'auto',
        useSharedAiPool,
        dailyBudgetUsd: parsedBudget,
        maxUses: parsedMaxUses,
      })
      setCreated(result)
      setSuggestedDisplayName('')
      setDailyBudgetUsd('')
      setMaxUses('1')
      await reload()
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function handleRevoke(inviteId: string) {
    setBusy(true)
    setError(null)
    try {
      await revokeAdminInvite(client, inviteId)
      await reload()
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function copyMagicLink(link: string) {
    const ok = await copyTextToClipboard(link)
    setCopiedNotice(ok ? 'Link mágico copiado.' : null)
  }

  const createdLink = created ? resolveMagicLink(created) : null

  return (
    <div className="users-panel" data-testid="magic-invites-panel">
      {error && <p className="users-error" role="alert">{error}</p>}
      {copiedNotice && <p className="devices-access__notice" role="status">{copiedNotice}</p>}

      {created && createdLink && (
        <div className="users-reveal users-reveal--invite" role="status" data-testid="created-invite-banner" {...protectedSecret}>
          <div className="users-reveal__body">
            <p>
              Link Mágico gerado{created.invite.suggestedDisplayName ? ` para ${created.invite.suggestedDisplayName}` : ''}:
            </p>
            <code className="qr-code__payload">{createdLink}</code>
            <p>Envie este link ou peça para a pessoa escanear o QR Code. O token não será exibido novamente.</p>
            <div className="devices-access__actions">
              <button
                type="button"
                className="button button--secondary"
                onClick={() => void copyMagicLink(createdLink)}
              >
                Copiar link
              </button>
              <button
                type="button"
                className="button button--quiet"
                onClick={() => setCreated(null)}
              >
                Fechar
              </button>
            </div>
          </div>
          <QrCodeSvg
            value={created.qrPayload ?? createdLink}
            size={156}
            label="QR Code do Link Mágico de convite"
          />
        </div>
      )}

      <form className="users-invite-form" onSubmit={(event) => void handleCreate(event)}>
        <h2>Gerar Link Mágico</h2>
        <p className="devices-access__hint">
          Convide pessoas com um link de 1 passo. Com o Shared AI Pool ativo, elas já entram conversando no modo Auto (Smart).
        </p>
        <div className="users-form-grid">
          <label>
            Nome sugerido (opcional)
            <input
              name="suggested_display_name"
              value={suggestedDisplayName}
              onChange={(event) => setSuggestedDisplayName(event.target.value)}
              placeholder="Ex.: Maria Silva"
            />
          </label>

          <label>
            Papel do convite
            <select
              name="invite_role"
              value={role}
              onChange={(event) => setRole(event.target.value as 'admin' | 'member')}
            >
              <option value="member">Membro</option>
              <option value="admin">Admin</option>
            </select>
          </label>

          <label>
            Idioma da interface padrão
            <select
              name="default_ui_locale"
              value={defaultUiLocale}
              onChange={(event) => setDefaultUiLocale(event.target.value)}
            >
              <option value="en">English</option>
              <option value="pt-BR">Português (Brasil)</option>
            </select>
          </label>

          <label>
            Idioma de resposta padrão
            <input
              name="default_preferred_language"
              value={defaultPreferredLanguage}
              onChange={(event) => setDefaultPreferredLanguage(event.target.value)}
              placeholder="auto, pt-BR, en, es..."
            />
          </label>

          <label>
            Limite diário USD (opcional)
            <input
              name="daily_budget_usd"
              type="number"
              min={0}
              max={10000}
              step="0.5"
              value={dailyBudgetUsd}
              onChange={(event) => setDailyBudgetUsd(event.target.value)}
              placeholder="Usar padrão do pool"
            />
          </label>

          <label>
            Máximo de usos
            <input
              name="max_uses"
              type="number"
              min={1}
              max={1000}
              value={maxUses}
              onChange={(event) => setMaxUses(event.target.value)}
              required
            />
          </label>
        </div>

        <label className="auth-form__checkbox">
          <input
            type="checkbox"
            checked={useSharedAiPool}
            onChange={(event) => setUseSharedAiPool(event.target.checked)}
          />
          <span>Liberar Shared AI Pool da instância para este convite</span>
        </label>

        <div>
          <button type="submit" className="button button--primary" disabled={busy}>
            {busy ? 'Gerando…' : 'Gerar Link Mágico'}
          </button>
        </div>
      </form>

      <section className="users-subblock" aria-labelledby="active-invites-heading">
        <h2 id="active-invites-heading">Convites criados</h2>
        {invites.length === 0 ? (
          <p className="devices-access__hint">Nenhum convite mágico criado ainda.</p>
        ) : (
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">Destinatário</th>
                <th scope="col">Papel</th>
                <th scope="col">Usos</th>
                <th scope="col">Expira em</th>
                <th scope="col">Estado</th>
                <th scope="col"><span className="visually-hidden">Ações</span></th>
              </tr>
            </thead>
            <tbody>
              {invites.map((invite) => {
                const status = inviteStatusLabel(invite)
                return (
                  <tr key={invite.inviteId}>
                    <td>{invite.suggestedDisplayName ?? 'Convite aberto'}</td>
                    <td>{invite.role === 'admin' ? 'Admin' : 'Membro'}</td>
                    <td><code>{invite.usesCount}/{invite.maxUses}</code></td>
                    <td>{formatDateShort(invite.expiresAt)}</td>
                    <td>{status}</td>
                    <td className="users-table__actions">
                      {!invite.revoked && (
                        <button
                          type="button"
                          className="button button--quiet button--danger"
                          disabled={busy}
                          onClick={() => void handleRevoke(invite.inviteId)}
                        >
                          Revogar
                        </button>
                      )}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )
}
