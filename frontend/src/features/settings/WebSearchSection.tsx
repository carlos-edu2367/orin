import { useEffect, useState, type FormEvent } from 'react'
import { ApiClient, createBrowserApiClient } from '../../api/client'
import {
  deleteWebSearchKey,
  getWebSearchSettings,
  updateWebSearchSettings,
  type WebSearchSettingsStatus,
} from '../../api/webBrowser'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { SettingsSection } from './SettingsSection'

const PROVIDER_LABELS: Record<string, string> = {
  native: 'Orin Nativo (Open Source — sem chave)',
  searxng: 'SearXNG (Self-hosted)',
  brave: 'Brave Search',
}

function keyStatusText(status: WebSearchSettingsStatus, selectedProvider: string): string {
  if (selectedProvider === 'native') return 'Sem chave necessária (motor nativo)'
  if (status.has_stored_key) return 'Salva no cofre'
  if (status.has_env_fallback) return 'Usando variável de ambiente'
  return 'Nenhuma chave configurada'
}

export function WebSearchSection({
  client: providedClient,
  embedded = false,
}: {
  client?: ApiClient
  embedded?: boolean
}) {
  const protectedForm = useProtectedSurface()
  const [client] = useState(() => providedClient ?? createBrowserApiClient())
  const [status, setStatus] = useState<WebSearchSettingsStatus | null>(null)
  const [provider, setProvider] = useState('native')
  const [enabled, setEnabled] = useState(true)
  const [apiKey, setApiKey] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [feedback, setFeedback] = useState<string | null>(null)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    getWebSearchSettings(client)
      .then((data) => {
        if (cancelled) return
        setStatus(data)
        setProvider(data.provider || 'brave')
        setEnabled(Boolean(data.enabled))
        setErrorMessage(null)
      })
      .catch(() => {
        if (!cancelled) {
          setErrorMessage('Não foi possível carregar as configurações de pesquisa web.')
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [client])

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (saving) return
    setSaving(true)
    setFeedback(null)
    setErrorMessage(null)
    try {
      const payload: { provider: string; enabled: boolean; api_key?: string } = {
        provider,
        enabled,
      }
      if (apiKey.trim()) {
        payload.api_key = apiKey.trim()
      }
      const next = await updateWebSearchSettings(client, payload)
      setStatus(next)
      setProvider(next.provider || 'brave')
      setEnabled(Boolean(next.enabled))
      setApiKey('')
      setFeedback('Configuração de pesquisa web salva.')
    } catch {
      setErrorMessage('Não foi possível salvar a configuração de pesquisa web.')
    } finally {
      setSaving(false)
    }
  }

  async function handleDeleteKey() {
    if (saving) return
    setSaving(true)
    setFeedback(null)
    setErrorMessage(null)
    try {
      const next = await deleteWebSearchKey(client)
      setStatus(next)
      setApiKey('')
      setFeedback('Chave removida do cofre.')
    } catch {
      setErrorMessage('Não foi possível remover a chave do cofre.')
    } finally {
      setSaving(false)
    }
  }

  const content = (
    <section className="installation-status web-search-settings" aria-labelledby="web-search-settings-title">
      <div className="installation-status__heading">
        <div>
          <p className="eyebrow">PESQUISA NA WEB</p>
          <h2 id="web-search-settings-title">Pesquisa web configurável</h2>
        </div>
        {status && (
          <span
            className={`settings-status-pill settings-status-pill--${status.effective_active ? 'active' : 'disabled'}`}
            data-testid="web-search-effective-status"
          >
            {status.effective_active ? 'Ativa' : 'Desativada'}
          </span>
        )}
      </div>

      <p className="browser-engine__lede">
        O Orin inclui pesquisa web nativa open source ativa por padrão (sem chave externa), além de suporte opcional a
        instâncias próprias do SearXNG ou chave do Brave Search para a ferramenta <code>web_search</code>.
      </p>

      {errorMessage && <p role="alert">{errorMessage}</p>}
      {feedback && <p role="status">{feedback}</p>}

      {!loading && status && (
        <form onSubmit={(event) => void handleSave(event)} {...protectedForm}>
          <div style={{ display: 'grid', gap: '0.75rem', marginTop: '0.75rem' }}>
            <label htmlFor="web-search-provider">
              <span>Provedor de pesquisa</span>
              <select
                id="web-search-provider"
                value={provider}
                onChange={(event) => setProvider(event.target.value)}
                disabled={saving}
              >
                {(status.available_providers.length ? status.available_providers : ['native', 'searxng', 'brave']).map(
                  (item) => (
                    <option key={item} value={item}>
                      {PROVIDER_LABELS[item] ?? item}
                    </option>
                  ),
                )}
              </select>
            </label>

            <label htmlFor="web-search-enabled" style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
              <input
                id="web-search-enabled"
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.target.checked)}
                disabled={saving}
              />
              <span>
                {provider === 'native'
                  ? 'Habilitar pesquisa web nativa'
                  : 'Habilitar pesquisa web com chave do cofre'}
              </span>
            </label>

            <div>
              <p data-testid="web-search-key-status">
                Estado da chave: <strong>{keyStatusText(status, provider)}</strong>
              </p>
              {provider !== 'native' && (
                <label htmlFor="web-search-api-key">
                  <span>
                    {provider === 'searxng'
                      ? 'URL da instância SearXNG (ex.: http://localhost:8080)'
                      : 'Nova chave de API (nunca exibida após salva)'}
                  </span>
                  <input
                    id="web-search-api-key"
                    type={provider === 'searxng' ? 'url' : 'password'}
                    autoComplete="off"
                    placeholder={
                      provider === 'searxng'
                        ? 'http://localhost:8080'
                        : status.has_stored_key
                          ? 'Digite para substituir a chave atual'
                          : 'BSA...'
                    }
                    value={apiKey}
                    onChange={(event) => setApiKey(event.target.value)}
                    disabled={saving}
                  />
                </label>
              )}
            </div>

            <div style={{ display: 'flex', flexWrap: 'wrap', gap: '0.5rem' }}>
              <button type="submit" className="button button--primary" disabled={saving}>
                {saving ? 'Salvando…' : 'Salvar pesquisa web'}
              </button>
              {status.has_stored_key && (
                <button
                  type="button"
                  className="button button--ghost"
                  disabled={saving}
                  onClick={() => void handleDeleteKey()}
                >
                  Remover chave
                </button>
              )}
            </div>
          </div>
        </form>
      )}
    </section>
  )

  if (embedded) return content

  return (
    <SettingsSection eyebrow="INTEGRAÇÕES / PESQUISA WEB" title="Pesquisa web">
      {content}
    </SettingsSection>
  )
}
