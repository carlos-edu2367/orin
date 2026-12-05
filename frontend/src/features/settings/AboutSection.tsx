import { useEffect, useState } from 'react'
import { ApiClient, createBrowserApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import {
  compactInstallationDb,
  getInstallationDbStatus,
  getInstallationStatus,
  removeInstalledVersion,
  triggerInstallationRollback,
  type InstallationDbStatus,
  type InstallationStatus,
} from '../../api/installation'
import { applyPreparedUpdate } from '../../api/updateJob'
import { scheduleReloadAfterRestart } from '../../components/UpdateBanner'
import { formatMegabytes, useUpdateJob } from '../updates/useUpdateJob'
import { useSession } from '../../app/useSession'
import { SettingsSection } from './SettingsSection'

export function AboutSection({ client: providedClient }: { client?: ApiClient }) {
  // createBrowserApiClient() builds a new instance every call; falling back to
  // it inline here would give the effect below a new `client` identity on
  // every render (its own setStatus/setError already trigger one), looping
  // forever. The lazy useState initializer runs createBrowserApiClient() at
  // most once, on mount, so the fallback client stays stable across renders
  // exactly like an explicitly passed one.
  const [client] = useState(() => providedClient ?? createBrowserApiClient())
  const { capabilities } = useSession()
  const [status, setStatus] = useState<InstallationStatus | null>(null)
  const [error, setError] = useState(false)
  const [removeError, setRemoveError] = useState(false)
  const [busy, setBusy] = useState(false)
  const [exportingDiag, setExportingDiag] = useState(false)
  const [diagStatus, setDiagStatus] = useState<string | null>(null)
  const [diagError, setDiagError] = useState<string | null>(null)
  const [dbStatus, setDbStatus] = useState<InstallationDbStatus | null>(null)
  const [compactingDb, setCompactingDb] = useState(false)
  const [dbMessage, setDbMessage] = useState<string | null>(null)
  const [dbError, setDbError] = useState<string | null>(null)
  const [rollbackOpen, setRollbackOpen] = useState(false)
  const [rollbackRestoreDb, setRollbackRestoreDb] = useState(false)
  const [rollbackConfirmLoss, setRollbackConfirmLoss] = useState(false)
  const [rollingBack, setRollingBack] = useState(false)
  const [rollbackMessage, setRollbackMessage] = useState<string | null>(null)
  const [rollbackError, setRollbackError] = useState<string | null>(null)
  const job = useUpdateJob(client, capabilities.ui_updater)
  const [restarting, setRestarting] = useState(false)
  const [restartError, setRestartError] = useState<string | null>(null)

  const load = (refresh = false) => {
    setError(false)
    setRemoveError(false)
    void getInstallationStatus(client, undefined, refresh ? { refresh: true } : undefined)
      .then(setStatus)
      .catch(() => setError(true))
  }

  useEffect(() => {
    let active = true
    getInstallationStatus(client)
      .then((value) => { if (active) setStatus(value) })
      .catch(() => { if (active) setError(true) })
    return () => { active = false }
  }, [client])

  useEffect(() => {
    if (!capabilities.ui_updater) return
    let active = true
    getInstallationDbStatus(client)
      .then((value) => { if (active) setDbStatus(value) })
      .catch(() => { /* Optional endpoint on legacy/minimal mocks */ })
    return () => { active = false }
  }, [client, capabilities.ui_updater])

  async function remove(version: string) {
    if (busy || !status || !window.confirm(`Excluir a versão ${version}? A versão atual nunca é removida.`)) return
    setBusy(true)
    setRemoveError(false)
    try { await removeInstalledVersion(client, version); load() } catch { setRemoveError(true) } finally { setBusy(false) }
  }

  async function restart() {
    if (restarting) return
    setRestarting(true)
    setRestartError(null)
    if (window.orinDesktop?.applyUpdate) {
      if (!(await window.orinDesktop.applyUpdate())) {
        setRestarting(false)
        setRestartError('Não foi possível reiniciar para aplicar a atualização.')
      }
      return
    }
    try {
      const result = await applyPreparedUpdate(client)
      if (!result.scheduled) {
        setRestarting(false)
        setRestartError('Não foi possível agendar a atualização. Tente novamente ou rode `orin update` no terminal.')
        return
      }
      scheduleReloadAfterRestart()
    } catch {
      setRestarting(false)
      setRestartError('Não foi possível aplicar a atualização pelo navegador. Rode `orin update` no terminal.')
    }
  }

  async function handleConfirmRollback() {
    if (rollingBack || !status?.previous_version) return
    if (rollbackRestoreDb && !rollbackConfirmLoss) return
    setRollingBack(true)
    setRollbackMessage(null)
    setRollbackError(null)
    try {
      if (window.orinDesktop?.applyRollback) {
        const started = await window.orinDesktop.applyRollback({ restoreDb: rollbackRestoreDb })
        if (started) {
          setRollbackMessage(`Reversão para v${status.previous_version} iniciada. O Orin será reiniciado em instantes.`)
          setRollbackOpen(false)
          return
        }
      }
      const result = await triggerInstallationRollback(client, {
        restore_db: rollbackRestoreDb,
        confirm_data_loss: rollbackConfirmLoss,
      })
      setRollbackMessage(
        `Reversão para v${result.target_version} agendada fora do processo. O Orin será reiniciado automaticamente.`,
      )
      setRollbackOpen(false)
    } catch (err) {
      if (err instanceof ApiError && err.serverMessage) {
        setRollbackError(err.serverMessage)
      } else {
        setRollbackError('Não foi possível iniciar a reversão da versão.')
      }
    } finally {
      setRollingBack(false)
    }
  }

  async function handleCompactDb() {
    if (compactingDb) return
    setCompactingDb(true)
    setDbMessage(null)
    setDbError(null)
    try {
      const result = await compactInstallationDb(client)
      setDbMessage(
        `Banco compactado com integridade verificada (${formatMegabytes(result.before_bytes)} → ${formatMegabytes(result.after_bytes)}).`,
      )
      void getInstallationDbStatus(client).then(setDbStatus).catch(() => undefined)
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setDbError(
          'O banco está em uso no momento. Feche o Orin e execute `orin db compact` no terminal para compactar com segurança.',
        )
      } else if (err instanceof ApiError && err.serverMessage) {
        setDbError(err.serverMessage)
      } else {
        setDbError('Não foi possível compactar o banco de dados.')
      }
    } finally {
      setCompactingDb(false)
    }
  }

  async function handleExportDiagnostics() {
    if (exportingDiag) return
    setExportingDiag(true)
    setDiagStatus(null)
    setDiagError(null)
    try {
      if (window.orinDesktop?.exportDiagnostics) {
        const res = await window.orinDesktop.exportDiagnostics()
        if (res.ok) {
          setDiagStatus(res.path ? `Diagnóstico salvo em ${res.path}` : 'Diagnóstico exportado.')
        } else {
          setDiagError(res.error ?? 'Não foi possível exportar o diagnóstico.')
        }
        return
      }
      const headers: Record<string, string> = { Accept: 'application/zip' }
      const csrf = typeof document !== 'undefined'
        ? document.cookie.split(';').map((c) => c.trim()).find((c) => c.startsWith('agentos_csrf='))?.split('=').slice(1).join('=')
        : undefined
      if (csrf) headers['X-CSRF-Token'] = decodeURIComponent(csrf)
      const response = await fetch('/v1/installation/diagnostics', {
        method: 'POST',
        credentials: 'same-origin',
        headers,
      })
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`)
      }
      const blob = await response.blob()
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = 'orin-diagnostics.zip'
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
      setDiagStatus('Pacote de diagnóstico exportado.')
    } catch {
      setDiagError('Não foi possível exportar o diagnóstico.')
    } finally {
      setExportingDiag(false)
    }
  }

  const canInstall = status?.installation_kind === 'installed' && status?.update_available === true
  const canRollback = capabilities.ui_updater && status?.installation_kind === 'installed' && Boolean(status?.previous_version)

  return (
    <SettingsSection
      eyebrow="SISTEMA / INSTALAÇÃO"
      title="Sobre"
      lede="Versão instalada, atualização e remoção."
    >
      <section className="installation-status" aria-labelledby="about-installation-title">
        <div className="installation-status__heading">
          <div>
            <p className="eyebrow">SOBRE</p>
            <h2 id="about-installation-title">Estado do Orin</h2>
          </div>
          <div style={{ display: 'flex', gap: '0.5rem', flexWrap: 'wrap' }}>
            <button
              type="button"
              className="button button--quiet"
              onClick={() => void handleExportDiagnostics()}
              disabled={exportingDiag}
            >
              {exportingDiag ? 'Exportando…' : 'Exportar diagnóstico'}
            </button>
            <button
              type="button"
              className="button button--quiet"
              onClick={() => load(true)}
              disabled={busy}
            >
              Verificar release
            </button>
          </div>
        </div>
        {diagStatus && <p role="status">{diagStatus}</p>}
        {diagError && <p role="alert">{diagError}</p>}
        {error && <p role="alert">Não foi possível consultar a instalação.</p>}
        {removeError && <p role="alert">Não foi possível excluir essa versão.</p>}
        {status && (
          <>
            <dl className="installation-status__summary">
              <div>
                <dt>Versão atual</dt>
                <dd><code>v{status.current_version}</code></dd>
              </div>
              <div>
                <dt>Release mais recente</dt>
                <dd>
                  {status.latest_release
                    ? <a href={status.latest_release.url} target="_blank" rel="noreferrer"><code>v{status.latest_release.version}</code></a>
                    : 'Indisponível no momento'}
                </dd>
              </div>
            </dl>
            {!capabilities.ui_updater && (
              <div className="installation-status__managed">
                <p>
                  {status.update_available && status.latest_release
                    ? `Nova versão v${status.latest_release.version} disponível. Atualize o servidor com \`orin update\` ou fazendo redeploy da imagem Docker.`
                    : 'A atualização desta instância é feita por quem administra o servidor.'}
                </p>
              </div>
            )}
            {capabilities.ui_updater && (
              <UpdatePanel
                job={job}
                canInstall={canInstall}
                latest={status.latest_release?.version}
                restarting={restarting}
                restartError={restartError}
                onRestart={() => void restart()}
              />
            )}
            {canRollback && status.previous_version && (
              <div className="installation-status__rollback">
                <h3>Reverter versão</h3>
                <p>
                  Versão anterior disponível: <code>v{status.previous_version}</code>. A reversão executa fora do processo do backend e reinicia o Orin.
                </p>
                {!rollbackOpen ? (
                  <button
                    type="button"
                    className="button button--quiet"
                    onClick={() => {
                      setRollbackOpen(true)
                      setRollbackRestoreDb(false)
                      setRollbackConfirmLoss(false)
                      setRollbackError(null)
                      setRollbackMessage(null)
                    }}
                    disabled={rollingBack}
                  >
                    Reverter para v{status.previous_version}
                  </button>
                ) : (
                  <div className="installation-status__rollback-dialog" role="region" aria-label="Confirmação de reversão">
                    <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
                      <input
                        type="checkbox"
                        checked={rollbackRestoreDb}
                        onChange={(event) => {
                          setRollbackRestoreDb(event.target.checked)
                          if (!event.target.checked) setRollbackConfirmLoss(false)
                        }}
                      />
                      <span>Restaurar também o snapshot do banco de dados</span>
                    </label>
                    {rollbackRestoreDb && (
                      <div style={{ marginTop: '0.5rem' }}>
                        <p role="alert">
                          Atenção: restaurar o banco de dados apaga permanentemente conversas, memórias e configurações criadas após a atualização.
                        </p>
                        <label style={{ display: 'flex', gap: '0.5rem', alignItems: 'center' }}>
                          <input
                            type="checkbox"
                            checked={rollbackConfirmLoss}
                            onChange={(event) => setRollbackConfirmLoss(event.target.checked)}
                          />
                          <span>Confirmo que aceito a perda de dados posteriores ao snapshot</span>
                        </label>
                      </div>
                    )}
                    <div style={{ display: 'flex', gap: '0.5rem', marginTop: '0.75rem' }}>
                      <button
                        type="button"
                        className="button button--primary"
                        onClick={() => void handleConfirmRollback()}
                        disabled={rollingBack || (rollbackRestoreDb && !rollbackConfirmLoss)}
                      >
                        {rollingBack ? 'Revertendo…' : `Confirmar reversão para v${status.previous_version}`}
                      </button>
                      <button
                        type="button"
                        className="button button--quiet"
                        onClick={() => setRollbackOpen(false)}
                        disabled={rollingBack}
                      >
                        Cancelar
                      </button>
                    </div>
                  </div>
                )}
                {rollbackMessage && <p role="status">{rollbackMessage}</p>}
                {rollbackError && <p role="alert">{rollbackError}</p>}
              </div>
            )}
            {capabilities.ui_updater && dbStatus && (
              <div className="installation-status__db">
                <h3>Banco de dados local</h3>
                <p>
                  Tamanho atual: <strong>{formatMegabytes(dbStatus.total_bytes)}</strong>
                  {dbStatus.alert ? ' — acima do limite recomendado de 500 MB.' : '.'}
                </p>
                {dbStatus.alert && (
                  <p role="status">
                    O banco ultrapassou 500 MB. Compacte o banco para recuperar espaço em disco.
                  </p>
                )}
                <button
                  type="button"
                  className="button button--quiet"
                  onClick={() => void handleCompactDb()}
                  disabled={compactingDb}
                >
                  {compactingDb ? 'Compactando…' : 'Compactar banco'}
                </button>
                {dbMessage && <p role="status">{dbMessage}</p>}
                {dbError && <p role="alert">{dbError}</p>}
              </div>
            )}
            <div className="installation-status__versions">
              <h3>Versões instaladas</h3>
              {status.installed_versions.map((item) => (
                <div className={`installation-version${item.is_current ? ' is-current' : ''}`} key={item.version}>
                  <code>v{item.version}</code>
                  {item.removable && capabilities.ui_updater ? (
                    <button type="button" onClick={() => void remove(item.version)} disabled={busy}>
                      Excluir versão antiga
                    </button>
                  ) : (
                    <span className="installation-version__protected">Protegida</span>
                  )}
                </div>
              ))}
            </div>
          </>
        )}
      </section>
    </SettingsSection>
  )
}


type UpdatePanelProps = {
  job: ReturnType<typeof useUpdateJob>
  canInstall: boolean
  latest?: string
  restarting: boolean
  restartError: string | null
  onRestart: () => void
}

/** Download in the background, then restart onto it: works in both Desktop and Web. */
function UpdatePanel({ job, canInstall, latest, restarting, restartError, onRestart }: UpdatePanelProps) {
  const state = job.status?.state ?? 'idle'
  const working = ['checking', 'downloading', 'verifying', 'extracting', 'validating'].includes(state)
  if (state === 'ready') {
    return (
      <div className="installation-status__update" role="status">
        <p>Versão <code>v{job.status?.version}</code> baixada e verificada.</p>
        <button type="button" className="button button--primary" onClick={onRestart} disabled={restarting}>
          {restarting ? 'Reiniciando e atualizando…' : 'Reiniciar para atualizar'}
        </button>
        {restartError && <p role="alert">{restartError}</p>}
      </div>
    )
  }
  if (working) {
    const percent = job.status?.progress != null ? Math.round(job.status.progress * 100) : null
    const bytes = job.status?.bytes_total ? `${formatMegabytes(job.status.bytes_done)} de ${formatMegabytes(job.status.bytes_total)}` : null
    return (
      <div className="installation-status__update orin-progress-card" role="status">
        <div className="orin-progress-card__header">
          <span className="orin-progress-card__label">{job.status?.label ?? 'Preparando'}{percent !== null ? ` — ${percent}%` : ''}</span>
          {bytes && <span className="orin-progress-card__meta">{bytes}</span>}
        </div>
        <progress className="orin-progress" max={100} value={percent ?? undefined} aria-label="Progresso do download da atualização" />
      </div>
    )
  }
  if (state === 'failed') {
    return (
      <div className="installation-status__update">
        <p role="alert">{job.status?.error?.message ?? 'Não foi possível baixar a nova versão.'} {job.status?.error?.hint}</p>
        <button type="button" className="button button--primary" onClick={() => void job.start()}>Tentar novamente</button>
      </div>
    )
  }
  if (!canInstall) return null
  return (
    <div className="installation-status__update">
      <button type="button" className="button button--primary" onClick={() => void job.start()}>Baixar v{latest}</button>
      {job.requestFailed && <p role="alert">Não foi possível iniciar o download da nova versão.</p>}
    </div>
  )
}
