import { useCallback, useEffect, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import {
  deleteAdminSharedPoolProvider,
  getAdminSharedPool,
  SHARED_POOL_PROVIDERS,
  upsertAdminSharedPoolProvider,
  type AdminSharedPoolState,
  type SharedPoolProvider,
} from '../../api/sharedPool'
import { authMessage } from '../auth/authErrors'
import { useProtectedSurface } from '../../components/ProtectedSurface'

const PROVIDER_LABELS: Record<string, string> = {
  openrouter: 'OpenRouter',
  openai: 'OpenAI',
  anthropic: 'Anthropic',
  nvidia: 'NVIDIA NIM',
  brave_search: 'Brave Search',
}

export function SharedPoolPanel({ client }: { client: ApiClient }) {
  const protectedForm = useProtectedSurface()
  const [state, setState] = useState<AdminSharedPoolState>({
    providers: [],
    usageSummary: [],
    usageDate: '',
  })
  const [provider, setProvider] = useState<string>('openrouter')
  const [apiKey, setApiKey] = useState('')
  const [enabled, setEnabled] = useState(true)
  const [defaultFastModel, setDefaultFastModel] = useState('')
  const [defaultSmartModel, setDefaultSmartModel] = useState('')
  const [defaultVisionModel, setDefaultVisionModel] = useState('')
  const [memberDailyTokenLimit, setMemberDailyTokenLimit] = useState('500000')
  const [memberDailyCostLimitUsd, setMemberDailyCostLimitUsd] = useState('2')

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)

  const reload = useCallback(async (signal?: AbortSignal) => {
    try {
      const next = await getAdminSharedPool(client, undefined, signal)
      if (!signal?.aborted) setState(next)
    } catch (failure) {
      if (!signal?.aborted) setError(authMessage(failure))
    }
  }, [client])

  useEffect(() => {
    const controller = new AbortController()
    getAdminSharedPool(client, undefined, controller.signal)
      .then((next) => { if (!controller.signal.aborted) setState(next) })
      .catch((failure: unknown) => { if (!controller.signal.aborted) setError(authMessage(failure)) })
    return () => controller.abort()
  }, [client])

  function loadIntoForm(record: SharedPoolProvider) {
    setProvider(record.provider)
    setApiKey('')
    setEnabled(record.enabled)
    setDefaultFastModel(record.defaultFastModel ?? '')
    setDefaultSmartModel(record.defaultSmartModel ?? '')
    setDefaultVisionModel(record.defaultVisionModel ?? '')
    setMemberDailyTokenLimit(String(record.memberDailyTokenLimit))
    setMemberDailyCostLimitUsd(String(record.memberDailyCostLimitUsd))
    setNotice(null)
    setError(null)
  }

  async function handleSave(event: FormEvent) {
    event.preventDefault()
    const parsedTokens = Number.parseInt(memberDailyTokenLimit.trim() || '500000', 10)
    if (!Number.isInteger(parsedTokens) || parsedTokens < 0) {
      setError('Limite diário de tokens inválido.')
      return
    }
    const parsedCost = Number.parseFloat(memberDailyCostLimitUsd.trim() || '2')
    if (!Number.isFinite(parsedCost) || parsedCost < 0) {
      setError('Limite diário em USD inválido.')
      return
    }

    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      const cleanKey = apiKey.trim()
      await upsertAdminSharedPoolProvider(client, provider, {
        ...(cleanKey ? { apiKey: cleanKey } : {}),
        enabled,
        defaultFastModel: defaultFastModel.trim() || null,
        defaultSmartModel: defaultSmartModel.trim() || null,
        defaultVisionModel: defaultVisionModel.trim() || null,
        memberDailyTokenLimit: parsedTokens,
        memberDailyCostLimitUsd: parsedCost,
      })
      setApiKey('')
      setNotice(`Provedor ${PROVIDER_LABELS[provider] ?? provider} salvo no Shared AI Pool.`)
      await reload()
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  async function handleDelete(targetProvider: string) {
    setBusy(true)
    setError(null)
    setNotice(null)
    try {
      await deleteAdminSharedPoolProvider(client, targetProvider)
      setNotice(`Provedor ${PROVIDER_LABELS[targetProvider] ?? targetProvider} removido do Shared AI Pool.`)
      await reload()
    } catch (failure) {
      setError(authMessage(failure))
    } finally {
      setBusy(false)
    }
  }

  const existingForSelected = state.providers.find((item) => item.provider === provider)

  return (
    <div className="users-panel" data-testid="shared-pool-panel">
      {error && <p className="users-error" role="alert">{error}</p>}
      {notice && <p className="devices-access__notice" role="status">{notice}</p>}

      <section className="users-subblock" aria-labelledby="shared-pool-providers-heading">
        <h2 id="shared-pool-providers-heading">Provedores no Shared AI Pool</h2>
        {state.providers.length === 0 ? (
          <p className="devices-access__hint">
            Nenhum provedor compartilhado configurado. Adicione uma chave abaixo para ativar o modo Auto (Smart) para todos os perfis.
          </p>
        ) : (
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">Provedor</th>
                <th scope="col">Estado</th>
                <th scope="col">Chave</th>
                <th scope="col">Modelos padrão</th>
                <th scope="col">Fair-use diário</th>
                <th scope="col"><span className="visually-hidden">Ações</span></th>
              </tr>
            </thead>
            <tbody>
              {state.providers.map((item) => (
                <tr key={item.provider}>
                  <td><strong>{PROVIDER_LABELS[item.provider] ?? item.provider}</strong></td>
                  <td>{item.enabled ? 'Ativo' : 'Pausado'}</td>
                  <td>{item.hasKey ? 'Configurada' : 'Sem chave'}</td>
                  <td>
                    <code>
                      {[item.defaultFastModel, item.defaultSmartModel, item.defaultVisionModel]
                        .filter(Boolean)
                        .join(' · ') || 'Padrão do Orin'}
                    </code>
                  </td>
                  <td>
                    <code>{item.memberDailyTokenLimit.toLocaleString('pt-BR')} tok / ${item.memberDailyCostLimitUsd.toFixed(2)}</code>
                  </td>
                  <td className="users-table__actions">
                    <button
                      type="button"
                      className="button button--quiet"
                      disabled={busy}
                      onClick={() => loadIntoForm(item)}
                    >
                      Editar
                    </button>
                    <button
                      type="button"
                      className="button button--quiet button--danger"
                      disabled={busy}
                      onClick={() => void handleDelete(item.provider)}
                    >
                      Remover
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      <form className="users-pool-form" onSubmit={(event) => void handleSave(event)} {...protectedForm}>
        <h2>Configurar provedor compartilhado</h2>
        <p className="devices-access__hint">
          A chave é cifrada no servidor e nunca é reexibida após salvar.
        </p>

        <div className="users-form-grid">
          <label>
            Provedor compartilhado
            <select
              name="shared_provider"
              value={provider}
              onChange={(event) => setProvider(event.target.value)}
            >
              {SHARED_POOL_PROVIDERS.map((slug) => (
                <option key={slug} value={slug}>{PROVIDER_LABELS[slug] ?? slug}</option>
              ))}
            </select>
          </label>

          <label>
            Chave API
            <input
              name="shared_api_key"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={existingForSelected?.hasKey ? 'Deixe em branco para manter a chave atual' : 'Cole a chave API'}
            />
          </label>

          <label>
            Modelo rápido padrão (default_fast_model)
            <input
              name="default_fast_model"
              value={defaultFastModel}
              onChange={(event) => setDefaultFastModel(event.target.value)}
              placeholder="Ex.: google/gemini-2.5-flash"
            />
          </label>

          <label>
            Modelo inteligente padrão (default_smart_model)
            <input
              name="default_smart_model"
              value={defaultSmartModel}
              onChange={(event) => setDefaultSmartModel(event.target.value)}
              placeholder="Ex.: anthropic/claude-sonnet-4"
            />
          </label>

          <label>
            Modelo de visão padrão (default_vision_model)
            <input
              name="default_vision_model"
              value={defaultVisionModel}
              onChange={(event) => setDefaultVisionModel(event.target.value)}
              placeholder="Ex.: openai/gpt-4o"
            />
          </label>

          <label>
            Limite diário de tokens por membro
            <input
              name="member_daily_token_limit"
              type="number"
              min={0}
              max={100000000}
              value={memberDailyTokenLimit}
              onChange={(event) => setMemberDailyTokenLimit(event.target.value)}
              required
            />
          </label>

          <label>
            Limite diário USD por membro
            <input
              name="member_daily_cost_limit_usd"
              type="number"
              min={0}
              max={10000}
              step="0.25"
              value={memberDailyCostLimitUsd}
              onChange={(event) => setMemberDailyCostLimitUsd(event.target.value)}
              required
            />
          </label>
        </div>

        <label className="auth-form__checkbox">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(event) => setEnabled(event.target.checked)}
          />
          <span>Ativar provedor no Shared AI Pool</span>
        </label>

        <div>
          <button type="submit" className="button button--primary" disabled={busy}>
            {busy ? 'Salvando…' : 'Salvar provedor'}
          </button>
        </div>
      </form>

      <section className="users-subblock" aria-labelledby="shared-pool-usage-heading">
        <h2 id="shared-pool-usage-heading">
          Consumo diário por perfil{state.usageDate ? ` (${state.usageDate})` : ''}
        </h2>
        {state.usageSummary.length === 0 ? (
          <p className="devices-access__hint">Nenhum consumo registrado no Shared AI Pool hoje.</p>
        ) : (
          <table className="users-table">
            <thead>
              <tr>
                <th scope="col">Perfil</th>
                <th scope="col">Tokens usados</th>
                <th scope="col">Requisições</th>
                <th scope="col">Custo estimado (USD)</th>
              </tr>
            </thead>
            <tbody>
              {state.usageSummary.map((row) => (
                <tr key={`${row.userId}:${row.usageDate}`}>
                  <td><code>{row.userId}</code></td>
                  <td>{row.tokensUsed.toLocaleString('pt-BR')}</td>
                  <td>{row.requestCount}</td>
                  <td>${row.estimatedCostUsd.toFixed(4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  )
}
