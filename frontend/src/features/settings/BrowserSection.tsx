import { useCallback, useEffect, useState } from 'react'
import { ApiClient, createBrowserApiClient } from '../../api/client'
import {
  approveMcpServer,
  createMcpServer,
  deleteMcpServer,
  listMcpServers,
  setMcpServerEnabled,
  testMcpServer,
  type McpServerSummary,
  type McpTestResult,
} from '../../api/mcp'
import {
  deleteBrowserProfile,
  getBrowserProfiles,
  setBrowserProfileMode,
  type BrowserProfileItem,
} from '../../api/webBrowser'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { SettingsSection } from './SettingsSection'

export const PINNED_PLAYWRIGHT_PACKAGE = '@playwright/mcp@0.0.28'

function findPlaywrightServer(servers: McpServerSummary[]): McpServerSummary | null {
  return (
    servers.find((item) => item.catalog_id === 'playwright' || item.slug === 'playwright') ?? null
  )
}

function stateBadgeLabel(state: McpServerSummary['state']): string {
  switch (state) {
    case 'active':
      return 'Ativo'
    case 'disabled':
      return 'Desativado'
    case 'pending_approval':
      return 'Pendente de aprovação'
    case 'error':
      return 'Erro'
  }
}

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

/**
 * Browser automation is provided exclusively through the official Playwright MCP
 * server pinned to a verified version, avoiding floating package drift while
 * giving agents full Playwright MCP capabilities in 1 click.
 */
export function BrowserSection({ client: providedClient }: { client?: ApiClient }) {
  const protectedSurface = useProtectedSurface()
  const [client] = useState(() => providedClient ?? createBrowserApiClient())
  const [server, setServer] = useState<McpServerSummary | null>(null)
  const [loading, setLoading] = useState(true)
  const [busyAction, setBusyAction] = useState<'install' | 'test' | 'toggle' | 'remove' | null>(null)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [testResult, setTestResult] = useState<McpTestResult | null>(null)

  const [playwrightPackage, setPlaywrightPackage] = useState(PINNED_PLAYWRIGHT_PACKAGE)
  const [profileMode, setProfileMode] = useState<'isolated' | 'persistent'>('isolated')
  const [profiles, setProfiles] = useState<BrowserProfileItem[]>([])
  const [profilesAvailable, setProfilesAvailable] = useState(false)
  const [profileBusy, setProfileBusy] = useState(false)
  const [profileMessage, setProfileMessage] = useState<string | null>(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null)

  const playwrightCommand = `npx -y ${playwrightPackage} ${profileMode === 'persistent' ? '--user-data-dir <perfil>' : '--isolated'}`

  const refresh = useCallback(async () => {
    setErrorMessage(null)
    try {
      const list = await listMcpServers(client)
      setServer(findPlaywrightServer(list))
    } catch {
      setErrorMessage('Não foi possível consultar os servidores MCP.')
    } finally {
      setLoading(false)
    }
  }, [client])

  useEffect(() => {
    let cancelled = false
    listMcpServers(client)
      .then((list) => {
        if (cancelled) return
        setErrorMessage(null)
        setServer(findPlaywrightServer(list))
      })
      .catch(() => {
        if (!cancelled) setErrorMessage('Não foi possível consultar os servidores MCP.')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    getBrowserProfiles(client)
      .then((data) => {
        if (cancelled) return
        if (data && typeof data === 'object' && Array.isArray(data.profiles)) {
          setProfilesAvailable(true)
          setProfiles(data.profiles)
          if (data.playwright_package) {
            setPlaywrightPackage(data.playwright_package)
          }
          setProfileMode(data.default_mode === 'persistent' ? 'persistent' : 'isolated')
        }
      })
      .catch(() => {
        // Host-local endpoint returns 404 in server mode; keep Playwright controls operational.
      })

    return () => {
      cancelled = true
    }
  }, [client])

  async function handleInstallAndActivate() {
    if (busyAction) return
    setBusyAction('install')
    setErrorMessage(null)
    setTestResult(null)
    try {
      let current = server
      if (!current) {
        current = await createMcpServer(client, {
          display_name: 'Playwright',
          catalog_id: 'playwright',
          slug: 'playwright',
          transport: 'stdio',
          command: 'npx',
          args: ['-y', playwrightPackage, '--isolated'],
          secret_names: [],
        })
        setServer(current)
      }
      const approved = await approveMcpServer(client, current.server_id, {})
      setServer(approved)
      try {
        const tested = await testMcpServer(client, approved.server_id)
        setTestResult(tested)
      } catch {
        // Approval already succeeded; connection test is advisory on first install.
      }
    } catch {
      setErrorMessage(
        'Não foi possível instalar ou ativar o Playwright MCP. Verifique se o Node.js (npx) está disponível no PATH.',
      )
    } finally {
      setBusyAction(null)
    }
  }

  async function handleTestConnection() {
    if (!server || busyAction) return
    setBusyAction('test')
    setErrorMessage(null)
    try {
      const result = await testMcpServer(client, server.server_id)
      setTestResult(result)
      if (!result.connected) {
        setErrorMessage(result.error ?? 'Não foi possível conectar ao servidor Playwright MCP.')
      }
      await refresh()
    } catch {
      setErrorMessage('Falha ao testar a conexão com o Playwright MCP.')
    } finally {
      setBusyAction(null)
    }
  }

  async function handleToggleEnabled(nextEnabled: boolean) {
    if (!server || busyAction) return
    setBusyAction('toggle')
    setErrorMessage(null)
    if (!nextEnabled) setTestResult(null)
    try {
      const updated = await setMcpServerEnabled(client, server.server_id, nextEnabled)
      setServer(updated)
    } catch {
      setErrorMessage('Não foi possível alterar o estado do servidor Playwright MCP.')
    } finally {
      setBusyAction(null)
    }
  }

  async function handleRemove() {
    if (!server || busyAction) return
    setBusyAction('remove')
    setErrorMessage(null)
    setTestResult(null)
    try {
      await deleteMcpServer(client, server.server_id)
      setServer(null)
    } catch {
      setErrorMessage('Não foi possível remover o servidor Playwright MCP.')
    } finally {
      setBusyAction(null)
    }
  }

  async function handleChangeProfileMode(nextMode: 'isolated' | 'persistent') {
    if (profileBusy) return
    setProfileBusy(true)
    setProfileMessage(null)
    setErrorMessage(null)
    try {
      const updated = await setBrowserProfileMode(client, nextMode)
      setProfileMode(updated.default_mode === 'persistent' ? 'persistent' : 'isolated')
      setProfiles(updated.profiles ?? [])
      setProfileMessage(
        nextMode === 'persistent'
          ? 'Modo persistente por workspace ativado.'
          : 'Modo isolado (padrão) restaurado.',
      )
    } catch {
      setErrorMessage('Não foi possível atualizar o modo de perfil do navegador.')
    } finally {
      setProfileBusy(false)
    }
  }

  async function handleDeleteProfile(profileId: string) {
    if (profileBusy) return
    setProfileBusy(true)
    setProfileMessage(null)
    setErrorMessage(null)
    try {
      await deleteBrowserProfile(client, profileId)
      setProfiles((prev) => prev.filter((item) => item.profile_id !== profileId))
      setConfirmDeleteId(null)
      setProfileMessage(`Perfil '${profileId}' removido.`)
    } catch {
      setErrorMessage(`Não foi possível remover o perfil '${profileId}'. Verifique se não está em uso.`)
    } finally {
      setProfileBusy(false)
    }
  }

  return (
    <SettingsSection eyebrow="SISTEMA / NAVEGADOR" title="Navegador">
      <section className="installation-status browser-engine" aria-labelledby="browser-engine-title" {...protectedSurface}>
        <div className="installation-status__heading">
          <div>
            <p className="eyebrow">NAVEGADOR VIA MCP</p>
            <h2 id="browser-engine-title">Playwright MCP</h2>
          </div>
          {server && (
            <span
              className={`settings-status-pill settings-status-pill--${server.state}`}
              data-testid="playwright-mcp-status"
            >
              {stateBadgeLabel(server.state)}
            </span>
          )}
        </div>

        <p className="browser-engine__lede">
          Permite que o agente abra páginas reais, clique, preencha formulários, inspecione o DOM e capture screenshots pelo servidor oficial do Playwright MCP.
        </p>

        <p className="browser-engine__hint" data-testid="playwright-command-preview">
          Comando oficial: <code>{playwrightCommand}</code>
        </p>

        {errorMessage && <p role="alert">{errorMessage}</p>}

        {!loading && !server && (
          <div className="installation-status__update">
            <button
              type="button"
              className="button button--primary"
              disabled={busyAction !== null}
              onClick={() => void handleInstallAndActivate()}
            >
              {busyAction === 'install' ? 'Instalando e ativando…' : 'Instalar e ativar Playwright MCP'}
            </button>
          </div>
        )}

        {server && server.state === 'active' && (
          <p role="status" className="browser-engine__ok">
            O agente já pode usar o Playwright MCP nas conversas e no Modo Code
            {server.tool_count > 0 ? ` (${server.tool_count} ferramentas disponíveis)` : ''}.
          </p>
        )}

        {server && server.state === 'disabled' && (
          <p role="status">O servidor Playwright MCP está instalado, mas desativado no momento.</p>
        )}

        {server && server.state === 'pending_approval' && (
          <p role="status">O servidor Playwright MCP foi registrado e aguarda ativação.</p>
        )}

        {testResult?.connected && (
          <p role="status" className="browser-engine__ok">
            Conexão verificada ({testResult.tools.length} ferramentas prontas).
          </p>
        )}

        {server && (
          <div className="installation-status__update" style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
            {server.state === 'pending_approval' ? (
              <button
                type="button"
                className="button button--primary"
                disabled={busyAction !== null}
                onClick={() => void handleInstallAndActivate()}
              >
                {busyAction === 'install' ? 'Ativando…' : 'Ativar Playwright MCP'}
              </button>
            ) : (
              <>
                <button
                  type="button"
                  className="button button--ghost"
                  disabled={busyAction !== null}
                  onClick={() => void handleTestConnection()}
                >
                  {busyAction === 'test' ? 'Testando…' : 'Testar conexão'}
                </button>
                {server.state === 'active' ? (
                  <button
                    type="button"
                    className="button button--ghost"
                    disabled={busyAction !== null}
                    onClick={() => void handleToggleEnabled(false)}
                  >
                    Desativar
                  </button>
                ) : (
                  <button
                    type="button"
                    className="button button--primary"
                    disabled={busyAction !== null}
                    onClick={() => void handleToggleEnabled(true)}
                  >
                    Ativar
                  </button>
                )}
              </>
            )}
            <button
              type="button"
              className="button button--ghost"
              disabled={busyAction !== null}
              onClick={() => void handleRemove()}
            >
              Remover
            </button>
          </div>
        )}
      </section>

      {profilesAvailable && (
        <section
          className="installation-status browser-profiles"
          aria-labelledby="browser-profiles-title"
          style={{ marginTop: '1rem' }}
        >
          <div className="installation-status__heading">
            <div>
              <p className="eyebrow">PERFIS DO NAVEGADOR</p>
              <h2 id="browser-profiles-title">Perfil do browser</h2>
            </div>
          </div>

          <label htmlFor="browser-profile-mode-select">
            <span>Modo padrão de sessão</span>
            <select
              id="browser-profile-mode-select"
              value={profileMode}
              disabled={profileBusy}
              onChange={(event) =>
                void handleChangeProfileMode(
                  event.target.value === 'persistent' ? 'persistent' : 'isolated',
                )
              }
            >
              <option value="isolated">Isolado (padrão)</option>
              <option value="persistent">Persistente por workspace</option>
            </select>
          </label>

          {profileMode === 'persistent' && (
            <p role="note" data-testid="browser-persistent-warning">
              Aviso: o modo persistente grava cookies e sessões autenticadas em disco fora do repositório Git, isolados
              por usuário. Apague o perfil abaixo sempre que quiser limpar as sessões salvas.
            </p>
          )}

          {profileMessage && <p role="status">{profileMessage}</p>}

          {profiles.length === 0 ? (
            <p>Nenhum perfil persistente salvo em disco ainda.</p>
          ) : (
            <ul data-testid="browser-profiles-list" style={{ listStyle: 'none', padding: 0, display: 'grid', gap: '0.5rem' }}>
              {profiles.map((item) => (
                <li
                  key={item.profile_id}
                  style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: '0.75rem' }}
                >
                  <div>
                    <code>{item.profile_id}</code> — {formatBytes(item.size_bytes)}
                    {item.locked ? ' (em uso)' : ''}
                  </div>
                  <div style={{ display: 'flex', gap: '0.5rem' }}>
                    {confirmDeleteId === item.profile_id ? (
                      <>
                        <button
                          type="button"
                          className="button button--primary"
                          disabled={profileBusy || item.locked}
                          onClick={() => void handleDeleteProfile(item.profile_id)}
                        >
                          Confirmar remoção
                        </button>
                        <button
                          type="button"
                          className="button button--ghost"
                          disabled={profileBusy}
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          Cancelar
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="button button--ghost"
                        disabled={profileBusy || item.locked}
                        onClick={() => setConfirmDeleteId(item.profile_id)}
                      >
                        Apagar perfil
                      </button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}
    </SettingsSection>
  )
}
