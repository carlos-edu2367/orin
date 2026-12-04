import { useEffect, useMemo, useState, type FormEvent } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import {
  createPairingCode,
  createPat,
  listDevices,
  listPats,
  revokeDevice,
  revokePat,
  type CreatedPat,
  type DeviceItem,
  type PairingCode,
  type PatItem,
} from '../../api/devices'
import { useSession } from '../../app/useSession'
import { QrCodeSvg } from '../../components/QrCodeSvg'
import { authMessage } from '../auth/authErrors'
import { SettingsSection } from './SettingsSection'

const SCOPE_META: ReadonlyArray<{ scope: string; label: string; description: string; adminOnly?: boolean }> = [
  { scope: 'pulse:read', label: 'pulse:read', description: 'Ler conversas, status e notificações.' },
  { scope: 'pulse:interact', label: 'pulse:interact', description: 'Enviar mensagens e interagir com sessões.' },
  { scope: 'pulse:approve', label: 'pulse:approve', description: 'Aprovar pedidos de permissão e ferramentas.' },
  { scope: 'code:full', label: 'code:full', description: 'Acesso completo ao Orin Code e API.' },
  { scope: 'admin', label: 'admin', description: 'Administrar perfis, convites e Shared AI Pool.', adminOnly: true },
]

function computeRemainingSeconds(expiresAt: string, nowMs: number): number {
  const target = Date.parse(expiresAt)
  if (!Number.isFinite(target)) return 0
  return Math.max(0, Math.ceil((target - nowMs) / 1000))
}

function formatCountdown(seconds: number): string {
  const mins = Math.floor(seconds / 60)
  const secs = seconds % 60
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`
}

function formatIsoShort(value: string | null): string {
  if (!value) return 'Nunca'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' })
}

export function DevicesAndKeysSection({ client: providedClient }: { client?: ApiClient }) {
  const client = useMemo(() => providedClient ?? createBrowserApiClient(), [providedClient])
  const session = useSession()

  const [pairing, setPairing] = useState<PairingCode | null>(null)
  const [nowMs, setNowMs] = useState(() => Date.now())
  const [devices, setDevices] = useState<DeviceItem[]>([])
  const [pats, setPats] = useState<PatItem[]>([])
  const [revealedPat, setRevealedPat] = useState<CreatedPat | null>(null)

  const [patName, setPatName] = useState('')
  const [selectedScopes, setSelectedScopes] = useState<string[]>(['pulse:read', 'pulse:interact'])
  const [expiresInDays, setExpiresInDays] = useState('')

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [copiedNotice, setCopiedNotice] = useState<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    void Promise.allSettled([
      listDevices(client, controller.signal),
      listPats(client, controller.signal),
    ]).then(([devicesRes, patsRes]) => {
      if (controller.signal.aborted) return
      if (devicesRes.status === 'fulfilled') setDevices(devicesRes.value)
      else setError(authMessage(devicesRes.reason))
      if (patsRes.status === 'fulfilled') setPats(patsRes.value)
      else setError(authMessage(patsRes.reason))
    })
    return () => controller.abort()
  }, [client])

  useEffect(() => {
    if (!pairing) return
    const timer = window.setInterval(() => {
      setNowMs(Date.now())
    }, 1000)
    return () => window.clearInterval(timer)
  }, [pairing])

  const pairingSecondsLeft = pairing ? computeRemainingSeconds(pairing.expiresAt, nowMs) : 0
  const availableScopes = useMemo(
    () => SCOPE_META.filter((item) => !item.adminOnly || session.isAdmin),
    [session.isAdmin],
  )

  async function copyText(text: string, label: string) {
    try {
      await navigator.clipboard?.writeText(text)
      setCopiedNotice(`${label} copiado.`)
    } catch {
      setCopiedNotice(null)
    }
  }

  async function handleGenerateQr() {
    setBusy(true)
    setError(null)
    setCopiedNotice(null)
    try {
      const issued = await createPairingCode(client)
      setPairing(issued)
      setNowMs(Date.now())
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function handleRevokeDevice(deviceId: string) {
    setBusy(true)
    setError(null)
    try {
      await revokeDevice(client, deviceId)
      setDevices((current) => current.filter((item) => item.deviceId !== deviceId))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  function toggleScope(scope: string) {
    setSelectedScopes((current) => (
      current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope]
    ))
  }

  async function handleCreatePat(event: FormEvent) {
    event.preventDefault()
    if (!patName.trim()) {
      setError('Informe um nome para a API Key.')
      return
    }
    if (selectedScopes.length === 0) {
      setError('Selecione pelo menos um escopo.')
      return
    }
    const parsedDays = expiresInDays.trim() ? Number.parseInt(expiresInDays.trim(), 10) : null
    if (parsedDays !== null && (!Number.isInteger(parsedDays) || parsedDays < 1 || parsedDays > 3650)) {
      setError('Validade em dias deve ser um inteiro entre 1 e 3650.')
      return
    }
    setBusy(true)
    setError(null)
    setCopiedNotice(null)
    try {
      const created = await createPat(client, {
        name: patName.trim(),
        scopes: selectedScopes,
        expiresInDays: parsedDays,
      })
      setRevealedPat(created)
      setPatName('')
      setExpiresInDays('')
      setPats(await listPats(client))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function handleRevokePat(credentialRef: string) {
    setBusy(true)
    setError(null)
    try {
      await revokePat(client, credentialRef)
      setPats((current) => current.filter((item) => item.credentialRef !== credentialRef))
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  return (
    <SettingsSection eyebrow="SISTEMA / DISPOSITIVOS E CHAVES">
      {error && <p className="users-error" role="alert">{error}</p>}
      {copiedNotice && <p className="devices-access__notice" role="status">{copiedNotice}</p>}

      <section className="devices-access__card" aria-labelledby="pair-mobile-heading">
        <div className="devices-access__card-header">
          <div>
            <h2 id="pair-mobile-heading">Parear dispositivo mobile (QR Code)</h2>
            <p className="devices-access__hint">
              Gere um código efêmero de uso único válido por 120 segundos para conectar o aplicativo Orin.
            </p>
          </div>
          <button
            type="button"
            className="button button--primary"
            disabled={busy}
            onClick={() => void handleGenerateQr()}
          >
            {pairing ? 'Gerar novo QR Code' : 'Gerar QR Code'}
          </button>
        </div>

        {pairing && (
          <div className="devices-access__pairing" data-testid="pairing-qr-panel">
            <QrCodeSvg value={pairing.qrPayload} size={184} label="QR Code de pareamento mobile" />
            <div className="devices-access__pairing-meta">
              <p className="devices-access__countdown" data-testid="pairing-countdown">
                {pairingSecondsLeft > 0
                  ? `Expira em ${formatCountdown(pairingSecondsLeft)} (${pairingSecondsLeft}s)`
                  : 'Código expirado. Gere um novo QR Code.'}
              </p>
              <p className="devices-access__hint">
                Escopos: <code>{pairing.scopes.join(', ')}</code>
              </p>
              <code className="qr-code__payload">{pairing.qrPayload}</code>
              <div className="devices-access__actions">
                <button
                  type="button"
                  className="button button--secondary"
                  onClick={() => void copyText(pairing.qrPayload, 'Payload do QR Code')}
                >
                  Copiar payload
                </button>
                <button
                  type="button"
                  className="button button--quiet"
                  onClick={() => void copyText(pairing.pairingCode, 'Código de pareamento')}
                >
                  Copiar código
                </button>
              </div>
            </div>
          </div>
        )}
      </section>

      <section className="devices-access__card" aria-labelledby="connected-devices-heading">
        <h2 id="connected-devices-heading">Dispositivos conectados</h2>
        {devices.length === 0 ? (
          <p className="devices-access__hint">Nenhum dispositivo conectado no momento.</p>
        ) : (
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">Dispositivo</th>
                <th scope="col">Plataforma</th>
                <th scope="col">Último acesso</th>
                <th scope="col">Escopos</th>
                <th scope="col"><span className="visually-hidden">Ações</span></th>
              </tr>
            </thead>
            <tbody>
              {devices.map((device) => (
                <tr key={device.deviceId}>
                  <td>{device.deviceName}</td>
                  <td><code>{device.platform}</code></td>
                  <td>{formatIsoShort(device.lastSeenAt)}</td>
                  <td><code>{device.scopes.join(', ')}</code></td>
                  <td className="users-table__actions">
                    <button
                      type="button"
                      className="button button--quiet button--danger"
                      disabled={busy}
                      onClick={() => void handleRevokeDevice(device.deviceId)}
                    >
                      Revogar
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <section className="devices-access__card" aria-labelledby="api-keys-heading">
        <h2 id="api-keys-heading">API Keys (orin_pat_...)</h2>
        <p className="devices-access__hint">
          Crie tokens pessoais com escopos granulares para integrações, CLI e automações.
        </p>

        {revealedPat && (
          <div className="users-reveal" role="status" data-testid="pat-reveal-banner">
            <p>
              Nova API Key <strong>{revealedPat.name}</strong>: <code>{revealedPat.token}</code>
            </p>
            <p>Copie agora. Este token não será exibido novamente.</p>
            <div className="devices-access__actions">
              <button
                type="button"
                className="button button--secondary"
                onClick={() => void copyText(revealedPat.token, 'Token PAT')}
              >
                Copiar token
              </button>
              <button
                type="button"
                className="button button--quiet"
                onClick={() => setRevealedPat(null)}
              >
                Fechar
              </button>
            </div>
          </div>
        )}

        <form className="devices-access__pat-form" onSubmit={(event) => void handleCreatePat(event)}>
          <div className="devices-access__pat-row">
            <label>
              Nome da chave
              <input
                name="pat_name"
                value={patName}
                onChange={(event) => setPatName(event.target.value)}
                placeholder="Ex.: CLI pessoal ou CI"
                required
              />
            </label>
            <label>
              Validade em dias (opcional)
              <input
                name="expires_in_days"
                type="number"
                min={1}
                max={3650}
                value={expiresInDays}
                onChange={(event) => setExpiresInDays(event.target.value)}
                placeholder="Sem expiração"
              />
            </label>
          </div>

          <fieldset className="devices-access__scopes">
            <legend>Escopos</legend>
            <div className="devices-access__scope-grid">
              {availableScopes.map((item) => (
                <label key={item.scope} className="devices-access__scope-item">
                  <input
                    type="checkbox"
                    checked={selectedScopes.includes(item.scope)}
                    onChange={() => toggleScope(item.scope)}
                  />
                  <span>
                    <code>{item.label}</code>
                    <small>{item.description}</small>
                  </span>
                </label>
              ))}
            </div>
          </fieldset>

          <button type="submit" className="button button--primary" disabled={busy}>
            Criar API Key
          </button>
        </form>

        {pats.length === 0 ? (
          <p className="devices-access__hint">Nenhuma API Key ativa.</p>
        ) : (
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">Nome</th>
                <th scope="col">Prefixo</th>
                <th scope="col">Escopos</th>
                <th scope="col">Último uso</th>
                <th scope="col">Expira em</th>
                <th scope="col"><span className="visually-hidden">Ações</span></th>
              </tr>
            </thead>
            <tbody>
              {pats.map((pat) => (
                <tr key={pat.credentialRef}>
                  <td>{pat.name}</td>
                  <td><code>{pat.tokenPrefix}</code></td>
                  <td><code>{pat.scopes.join(', ')}</code></td>
                  <td>{formatIsoShort(pat.lastUsedAt)}</td>
                  <td>{pat.expiresAt ? formatIsoShort(pat.expiresAt) : 'Sem expiração'}</td>
                  <td className="users-table__actions">
                    <button
                      type="button"
                      className="button button--quiet button--danger"
                      disabled={busy}
                      onClick={() => void handleRevokePat(pat.credentialRef)}
                    >
                      Revogar
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </SettingsSection>
  )
}
